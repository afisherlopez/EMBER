"""Password-protected admin forms for updating EMBER Parquet fact tables."""

from __future__ import annotations

import hmac
from collections.abc import Callable
from datetime import date
from typing import TypeVar

import streamlit as st

from core.admin_data import (
    AdminWriteResult,
    replace_case_study_costs,
    upsert_case_study_master,
    upsert_case_study_point_utility,
    upsert_pair_summary,
    upsert_scalar_metric,
    upsert_utility_scalar_metric,
    utility_id_from_name,
)
from core.case_study_costs import CaseStudyCSVError, parse_case_study_csv
from core.case_study_master import (
    US_STATE_ABBREVIATIONS,
    CaseStudyMasterEntry,
    parse_case_study_master,
)
from core.catalog import Catalog
from core.models import CaseStudy, MetricDefinition, Utility, Wildfire
from core.settings import settings
from core.storage import is_gcs_auth_error

T = TypeVar("T")
# Called with the names of the tables an admin write just republished.
RefreshCallback = Callable[[tuple[str, ...]], None]

def _configured_password() -> str:
    if settings.ember_admin_password:
        return settings.ember_admin_password
    try:
        secret = st.secrets.get("EMBER_ADMIN_PASSWORD", "")
    except Exception:  # noqa: BLE001 - missing Streamlit secrets should just disable admin
        return ""
    return str(secret or "")


def admin_password_is_configured() -> bool:
    """Return whether admin editing has a configured password."""
    return bool(_configured_password())


def admin_password_matches(entered: str) -> bool:
    """Check a submitted admin password without leaking timing information."""
    configured = _configured_password()
    return bool(configured and hmac.compare_digest(entered, configured))


def _utility_options(utilities: list[Utility]) -> dict[str, Utility]:
    return {f"{utility.name} ({utility.state}) - {utility.utility_id}": utility for utility in utilities}


def _wildfire_options(wildfires: list[Wildfire]) -> dict[str, Wildfire]:
    return {
        f"{wildfire.name} ({wildfire.ignition_date or 'unknown'}, {wildfire.state}) - {wildfire.wildfire_id}": wildfire
        for wildfire in wildfires
    }


def _metric_options(
    metrics: dict[str, MetricDefinition], kind: str
) -> dict[str, MetricDefinition]:
    return {
        f"{metric.display_name} - {metric.key}": metric
        for metric in metrics.values()
        if metric.kind == kind
    }


def _exit_admin_mode() -> None:
    st.session_state["admin_mode"] = False
    st.session_state.pop("admin_last_write", None)
    st.session_state.pop("admin_last_write_detail", None)


def _clear_all_caches(_tables: tuple[str, ...]) -> None:
    """Fallback refresh used when the caller does not supply a targeted one."""
    st.cache_data.clear()
    st.cache_resource.clear()


def _exception_chain(exc: BaseException) -> list[BaseException]:
    chain: list[BaseException] = []
    current: BaseException | None = exc
    while current is not None and current not in chain:
        chain.append(current)
        current = current.__cause__ or current.__context__
    return chain


def describe_write_failure(exc: BaseException) -> str:
    """Explain a failed table write in terms an admin can act on."""
    if is_gcs_auth_error(exc):
        return (
            "EMBER could not sign in to Google Cloud Storage, so the update was not "
            "saved. The service-account key in the app's secrets is missing, expired, "
            "or has been revoked. Ask the app owner to replace `[gcp_service_account]` "
            "in the Streamlit secrets (see `docs/deployment.md`)."
        )
    error_names = {type(item).__name__ for item in _exception_chain(exc)}
    if "Forbidden" in error_names:
        return (
            "The update was not saved because the app's service account is not allowed "
            "to write to the data bucket. It needs object create, delete, and get "
            "permission under `tables/` (see step 1 of `docs/deployment.md`)."
        )
    if error_names & {"NotFound", "FileNotFoundError"}:
        return (
            "The update was not saved because a table it depends on could not be "
            f"found in storage: {exc}"
        )
    return f"The update was not saved. {type(exc).__name__}: {exc}"


def _attempt_write(action: Callable[[], T], *, context: str = "") -> T | None:
    """Run one table write, showing a readable error instead of crashing the app."""
    try:
        return action()
    except ValueError as exc:
        # Raised by the write helpers for input an admin can correct.
        st.error(str(exc))
        return None
    except Exception as exc:  # noqa: BLE001 - any storage failure must stay on the form
        message = describe_write_failure(exc)
        st.error(f"{context} {message}".strip())
        return None


def _show_write_result(
    result: AdminWriteResult,
    refresh: RefreshCallback,
    detail: str | None = None,
    *,
    also_changed: tuple[str, ...] = (),
) -> None:
    """Reload the rewritten tables, then rerun so the return button outlives the form."""
    refresh((result.table, *also_changed))
    st.session_state["admin_last_write"] = result
    if detail:
        st.session_state["admin_last_write_detail"] = detail
    else:
        st.session_state.pop("admin_last_write_detail", None)
    st.rerun()


def _render_pending_write_result() -> None:
    result = st.session_state.get("admin_last_write")
    if result is None:
        return
    detail = st.session_state.get("admin_last_write_detail")
    if detail:
        st.success(detail)
    st.success(f"Updated `{result.table}`.")
    if result.backup_uri:
        st.caption(f"Backup: `{result.backup_uri}`")
    else:
        st.caption("Created a new table; there was no previous version to back up.")
    st.caption(f"Published table: `{result.table_uri}`")
    st.info("Return to the dashboard to see the updated data.")
    if st.button("Return to dashboard with updated data", key="return_after_admin_write"):
        _exit_admin_mode()
        st.rerun()
    st.divider()


def _selected_pair(
    utility_labels: dict[str, Utility], wildfire_labels: dict[str, Wildfire]
) -> tuple[Utility, Wildfire]:
    utility_label = st.selectbox("Water utility", list(utility_labels.keys()))
    wildfire_label = st.selectbox("Wildfire", list(wildfire_labels.keys()))
    return utility_labels[utility_label], wildfire_labels[wildfire_label]


def _render_scalar_metric_form(
    utilities: list[Utility],
    wildfires: list[Wildfire],
    metrics: dict[str, MetricDefinition],
    refresh: RefreshCallback,
) -> None:
    st.subheader("Scalar Metric")
    st.caption("Add or replace a row in `scalar_metrics.parquet`.")
    utility_labels = _utility_options(utilities)
    wildfire_labels = _wildfire_options(wildfires)
    metric_labels = _metric_options(metrics, "scalar")
    metric_label = st.selectbox(
        "Metric",
        list(metric_labels.keys()),
        key="admin_scalar_metric_selection",
    )
    metric = metric_labels[metric_label]
    is_utility_metric = metric.scope == "utility"

    utility_label = st.selectbox(
        "Water utility",
        list(utility_labels.keys()),
        key="admin_scalar_utility",
    )
    utility = utility_labels[utility_label]
    wildfire = None
    if is_utility_metric:
        st.caption("This metric applies to the selected utility as a whole.")
    else:
        wildfire_label = st.selectbox(
            "Wildfire",
            list(wildfire_labels.keys()),
            key="admin_scalar_wildfire",
        )
        wildfire = wildfire_labels[wildfire_label]

    with st.form("admin_scalar_metric"):
        value = st.number_input("Value", value=0.0, format="%.6f")
        unit = st.text_input("Unit", value=metric.unit or "")
        method = st.text_input("Method", value="manual admin update")
        source_note = st.text_area("Source note", value="")
        as_of_date = st.date_input("As-of date", value=date.today())
        submitted = st.form_submit_button("Save scalar metric")

    if submitted:
        if is_utility_metric:
            result = _attempt_write(
                lambda: upsert_utility_scalar_metric(
                    utility_id=utility.utility_id,
                    metric_key=metric.key,
                    value=float(value),
                    unit=unit or None,
                    method=method or None,
                    source_note=source_note or None,
                    as_of_date=as_of_date,
                )
            )
        else:
            assert wildfire is not None
            result = _attempt_write(
                lambda: upsert_scalar_metric(
                    utility_id=utility.utility_id,
                    wildfire_id=wildfire.wildfire_id,
                    metric_key=metric.key,
                    value=float(value),
                    unit=unit or None,
                    method=method or None,
                    source_note=source_note or None,
                    as_of_date=as_of_date,
                )
            )
        if result is not None:
            _show_write_result(result, refresh)


def _render_pair_summary_form(
    utilities: list[Utility],
    wildfires: list[Wildfire],
    refresh: RefreshCallback,
) -> None:
    st.subheader("Pair Summary")
    st.caption("Add or replace a row in `pair_summary.parquet`.")
    utility_labels = _utility_options(utilities)
    wildfire_labels = _wildfire_options(wildfires)

    with st.form("admin_pair_summary"):
        utility, wildfire = _selected_pair(utility_labels, wildfire_labels)
        has_overlap = st.checkbox("Has overlap", value=True)
        overlap_area_km2 = st.number_input("Overlap area (km²)", value=0.0, format="%.6f")
        overlap_pct_of_source = st.number_input(
            "Overlap percent of source area", value=0.0, min_value=0.0, format="%.6f"
        )
        submitted = st.form_submit_button("Save pair summary")

    if submitted:
        result = _attempt_write(
            lambda: upsert_pair_summary(
                utility_id=utility.utility_id,
                wildfire_id=wildfire.wildfire_id,
                has_overlap=has_overlap,
                overlap_area_km2=float(overlap_area_km2) if has_overlap else None,
                overlap_pct_of_source=(
                    float(overlap_pct_of_source) if has_overlap else None
                ),
            )
        )
        if result is not None:
            _show_write_result(result, refresh)


def _render_case_study_master_form(refresh: RefreshCallback) -> None:
    st.subheader("Step 1 · Upload the master sheet")
    with st.form("admin_case_study_master"):
        uploaded_file = st.file_uploader("Master_Data_Sheet CSV", type=["csv"])
        submitted = st.form_submit_button("Save master data")
    if not submitted:
        return
    if uploaded_file is None:
        st.error("Choose the CSV exported from the Master_Data_Sheet tab.")
        return
    try:
        entries = parse_case_study_master(uploaded_file.getvalue())
    except CaseStudyCSVError as exc:
        st.error(str(exc))
        return
    result = _attempt_write(lambda: upsert_case_study_master(entries))
    if result is not None:
        _show_write_result(
            result, refresh,
            detail=f"Saved master data for {len(entries)} case studies. Open Case study costs to upload a case-study CSV.",
        )


def _render_case_study_cost_form(
    utilities: list[Utility],
    case_studies: list[CaseStudy],
    refresh: RefreshCallback,
    master_entries: list[CaseStudyMasterEntry],
    master_links: dict[str, str],
) -> None:
    st.subheader("Step 2 · Upload case-study cost data")
    st.caption("For a new case study, first upload Master_Data_Sheet in the Case study master tab.")
    st.caption(
        "If a catalog utility already has a case study, select the new master-sheet "
        "entry and choose **Enter coordinates (utility not on file)** to add it "
        "separately. For example, use this for EWEB Electric if EWEB Water is already linked."
    )
    st.caption(
        "Upload a CSV to replace the raw economic-impact rows for one utility. "
        "Source PDFs must be stored in `case_studies/` with names matching the Source "
        "column. A Source entry may also be a path inside that folder or a web link. "
        "Use `[Report title](https://example.org/report)` to give a web link a label."
    )
    st.caption(
        "All uploaded columns are preserved. EMBER only needs a recognizable year "
        "column and cost/value column for the economic-impact chart. In `Years "
        "Incurred`, enter multiple years as a quoted, comma-separated list such as "
        "`\"2021, 2022, 2023\"`. Fill in every amount cell. Cost years must fall "
        "within the study interval for case studies linked to the master sheet."
    )
    utility_labels = _utility_options(utilities)
    existing_utility_ids = {case_study.utility_id for case_study in case_studies}
    master_options = {
        f"{entry.case_study_id} · {entry.utility_name} ({entry.state})": entry
        for entry in master_entries
    }
    master_label = st.selectbox(
        "Case study from Master_Data_Sheet",
        list(master_options),
        index=None,
        key="admin_case_study_master_entry",
    )
    master_entry = master_options.get(master_label)
    master_id = master_entry.case_study_id if master_entry else None
    location_mode = st.radio(
        "Utility location",
        (
            "Choose from the utilities listed in EMBER",
            "Enter coordinates (utility not on file)",
        ),
        key="admin_case_study_location_mode",
        help=(
            "For a utility outside the catalog, EMBER uses the master sheet name "
            "and state and places a point at the coordinates you enter."
        ),
    )
    using_coordinates = location_mode.startswith("Enter coordinates")

    custom_name = ""
    custom_state = None
    latitude = None
    longitude = None
    utility = None
    if using_coordinates:
        if master_entry is None:
            st.info("Upload Master_Data_Sheet and choose its case study to enter coordinates.")
            return
        st.caption("This utility is not in the EMBER catalog. Enter a map point instead.")
        custom_name = master_entry.utility_name
        custom_state = master_entry.state
        st.write(f"{custom_name} ({custom_state})")
        latitude = st.number_input(
            "Latitude",
            min_value=-90.0,
            max_value=90.0,
            value=None,
            placeholder="e.g. 44.0521",
            format="%.6f",
            key="admin_case_study_latitude",
        )
        longitude = st.number_input(
            "Longitude",
            min_value=-180.0,
            max_value=180.0,
            value=None,
            placeholder="e.g. -123.0868",
            format="%.6f",
            key="admin_case_study_longitude",
        )
    else:
        # A newly selected master row must never inherit a different utility's selection.
        utility_key = f"admin_case_study_utility_{master_id}" if master_id else "admin_case_study_utility"
        matching_utility_id = master_links.get(master_id) if master_id else None
        default_index = next(
            (index for index, item in enumerate(utility_labels.values())
             if item.utility_id == matching_utility_id),
            None if master_id or not utility_labels else 0,
        )
        utility_label = st.selectbox(
            "Water utility",
            list(utility_labels),
            index=default_index,
            key=utility_key,
        )
        utility = utility_labels.get(utility_label)
        if utility and utility.utility_id in existing_utility_ids:
            st.write(f"Replacing all existing case-study rows for **{utility.name}**.")
        elif utility:
            st.write(f"Creating a case study for **{utility.name}**.")

    with st.form("admin_case_study_costs"):
        uploaded_file = st.file_uploader("Case-study CSV", type=["csv"])
        submitted = st.form_submit_button("Replace case-study cost data")

    if not submitted:
        return
    if uploaded_file is None:
        st.error("Choose a CSV file to upload.")
        return
    if using_coordinates:
        if custom_state not in US_STATE_ABBREVIATIONS:
            st.error("Use a two-letter state code in the master sheet.")
            return
        if latitude is None or longitude is None:
            st.error("Enter both latitude and longitude.")
            return
    if not using_coordinates and utility is None:
        st.error("Choose a utility or enter coordinates.")
        return
    utility_id = (
        utility_id_from_name(custom_name.strip()) if using_coordinates else utility.utility_id
    )
    if master_id is None and utility_id not in existing_utility_ids:
        st.error("Upload Master_Data_Sheet and choose its case study before adding a new case study.")
        return
    if master_id and master_links.get(master_id, utility_id) != utility_id:
        st.error(f"Case study {master_id} is already linked to another utility.")
        return
    if master_id and any(
        linked_id != master_id and linked_utility == utility_id
        for linked_id, linked_utility in master_links.items()
    ):
        st.error("This utility is already linked to a different case study.")
        return
    if master_entry is None:
        master_entry = next(
            (entry for entry in master_entries if master_links.get(entry.case_study_id) == utility_id),
            None,
        )
    study_years = master_entry.study_years() if master_entry else None
    if study_years is not None and not study_years:
        st.error("Enter a valid study start and end year in Master_Data_Sheet before uploading costs.")
        return
    try:
        rows = parse_case_study_csv(uploaded_file.getvalue(), study_years=study_years)
    except CaseStudyCSVError as exc:
        st.error(str(exc))
        return

    if using_coordinates:
        mapped = _attempt_write(
            lambda: upsert_case_study_point_utility(
                name=custom_name.strip(),
                state=custom_state,
                latitude=float(latitude),
                longitude=float(longitude),
            )
        )
        if mapped is None:
            return
        utility_id = mapped[0]
        result = _attempt_write(
            lambda: replace_case_study_costs(
                utility_id=utility_id, rows=rows, master_case_study_id=master_id
            ),
            context=(
                f"The map point for `{utility_id}` was saved, but its cost rows were "
                "not. Upload the CSV again once the problem below is resolved."
            ),
        )
        if result is None:
            # The utilities table did change, so reload it even though the upload failed.
            refresh(("utilities",))
            return
        _show_write_result(
            result,
            refresh,
            detail=(
                f"Saved {len(rows)} uploaded row(s) for `{utility_id}` and placed a "
                "point on the case-study map."
            ),
            also_changed=("utilities",),
        )
        return

    result = _attempt_write(
        lambda: replace_case_study_costs(
            utility_id=utility_id, rows=rows, master_case_study_id=master_id
        )
    )
    if result is None:
        return
    _show_write_result(
        result,
        refresh,
        detail=(
            f"Replaced the existing data with {len(rows)} uploaded row(s) for "
            f"`{utility_id}`."
        ),
    )


def render_admin_view(
    catalog: Catalog,
    metrics: dict[str, MetricDefinition],
    refresh: RefreshCallback | None = None,
) -> None:
    """Render the admin data editor.

    ``refresh`` receives the names of the tables a write just republished and must
    reload them. Without it, every Streamlit cache is cleared.
    """
    refresh = refresh or _clear_all_caches
    st.subheader("Admin Data Editor")
    _render_pending_write_result()

    st.warning(
        "These forms rewrite Parquet tables and create a timestamped backup first. "
        "Use ingest scripts for utility/wildfire geometry changes."
    )

    utilities = catalog.list_utilities()
    wildfires = catalog.list_wildfires()
    case_studies = catalog.list_case_studies()
    scalar_tab, master_tab, costs_tab, pair_tab = st.tabs(
        ["Scalar metrics", "Case study master", "Case study costs", "Pair summaries"]
    )
    with scalar_tab:
        _render_scalar_metric_form(utilities, wildfires, metrics, refresh)
    with master_tab:
        _render_case_study_master_form(refresh)
    with costs_tab:
        _render_case_study_cost_form(
            utilities, case_studies, refresh,
            catalog.list_case_study_master(), catalog.case_study_master_links(),
        )
    with pair_tab:
        _render_pair_summary_form(utilities, wildfires, refresh)
