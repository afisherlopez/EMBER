"""Case-study cost chart, linked raw-data table, and CSV download."""

from __future__ import annotations

import json
from html import escape

import streamlit as st

from core.case_study_costs import (
    case_study_costs_to_csv,
    is_source_url,
    rows_excluded_from_totals,
    source_pdf_references,
    wildfire_cost_totals,
    yearly_wildfire_amounts,
)
from core.case_study_master import (
    REVENUE_COLUMN,
    REVENUE_SOURCE_COLUMN,
    TOTAL_REVENUE_COLUMN,
    CaseStudyMasterEntry,
)
from core.models import CaseStudyCost
from core.storage import LocalStorage, Storage


METHODS_PDF_KEY = "case_studies/EMBER_Report_Methods.pdf"


WILDFIRE_COLORS = [
    "#4e79a7",
    "#f28e2b",
    "#e15759",
    "#76b7b2",
    "#59a14f",
    "#edc948",
    "#b07aa1",
    "#ff9da7",
    "#9c755f",
    "#bab0ab",
    "#1f77b4",
    "#ff7f0e",
    "#2ca02c",
    "#d62728",
    "#9467bd",
    "#8c564b",
    "#e377c2",
    "#7f7f7f",
    "#bcbd22",
    "#17becf",
]
CAUSATION_HELP = (
    "A value of 1 means that 100% of the cost can be attributed to wildfires. "
    "A value of 2 means that there is a non-wildfire driver of the cost that "
    "cannot be fully separated from the wildfire-induced costs, e.g. costs are "
    "for a full fiscal year in the middle of which the wildfire occurred."
)


def _color_scale(wildfires: list[str]) -> dict[str, list[str]]:
    return {
        "domain": wildfires,
        "range": [
            WILDFIRE_COLORS[index % len(WILDFIRE_COLORS)]
            for index in range(len(wildfires))
        ],
    }


def _fire_marker_layer(
    markers: list[dict[str, str | int]], *,
    before_study: bool = False,
) -> dict:
    # Center each row within its fiscal-year band, including a partial last row.
    per_row = "max(1, floor(bandwidth('x') / 20))"
    row_index = f"floor(datum.Order / {per_row})"
    row_size = f"min({per_row}, datum.Count - {row_index} * {per_row})"
    y_position = f"height - 12 - 20 * {row_index}"
    mark = {
        "type": "text",
        "text": "🔥",
        "fontSize": 16,
        "align": "center",
        "baseline": "middle",
        "clip": False,
        "cursor": "help",
    }
    if before_study:
        y_position = "height + 14 - 20 * datum.Order"
    else:
        mark["dx"] = {"expr": f"20 * (datum.Order % {per_row} - ({row_size} - 1) / 2)"}
    encoding = {
        "y": {"value": {"expr": y_position}},
        "tooltip": [
            {"field": "Wildfire", "type": "nominal"},
            {"field": "Ignition date", "type": "nominal", "title": "Ignition Date (MM/YYYY)"},
            {"field": "Year", "type": "nominal", "title": "Fiscal Year"},
        ],
    }
    if before_study:
        encoding["x"] = {"value": -18}
    return {
        "data": {"values": markers},
        "mark": mark,
        "encoding": encoding,
    }


def _fire_marker_layers(
    timeline: dict[str, list[tuple[str, str]]], study_start: str,
) -> list[dict]:
    def ignition_order(fire: tuple[str, str]) -> tuple[int, int, str]:
        name, date = fire
        month, separator, year = date.partition("/")
        return (int(year), int(month), name) if separator else (9999, 13, name)

    in_plot = []
    early_markers = []
    for year, fires in sorted(timeline.items()):
        for index, (name, date) in enumerate(sorted(fires, key=ignition_order)):
            marker = {
                "Year": year, "Wildfire": name, "Ignition date": date,
                "Order": index, "Count": len(fires),
            }
            if year < study_start:
                early_markers.append(marker)
            else:
                in_plot.append(marker)
    layers = [_fire_marker_layer(in_plot)] if in_plot else []
    early_markers.sort(key=lambda marker: ignition_order((marker["Wildfire"], marker["Ignition date"])))
    for index, marker in enumerate(early_markers):
        marker["Order"] = index
    if early_markers:
        layers.append(_fire_marker_layer(early_markers, before_study=True))
    return layers


_COST_LEGEND_TITLE = "Wildfires Contributing to Costs"


def _render_yearly_wildfire_chart(
    chart_rows: list[dict[str, object]],
    *,
    title: str,
    wildfires: list[str],
    height: int,
    show_legend: bool = True,
    legend_title: str = "Wildfire",
    fire_timeline: dict[str, list[tuple[str, str]]] | None = None,
    study_years: range = range(0),
) -> None:
    st.subheader(title)
    if not (chart_rows or study_years or fire_timeline):
        st.info("No rows meet this chart's criteria.")
        return
    bar = {
        "data": {"values": chart_rows},
        "height": height,
        "mark": {"type": "bar"},
        "encoding": {
            "x": {
                "field": "Year",
                "type": "ordinal",
                "title": "Fiscal Year",
                "sort": "ascending",
            },
            "y": {
                "field": "Amount",
                "type": "quantitative",
                "title": "Inflation-Adjusted Value (USD)",
                "stack": "zero",
                "axis": {"format": "$~s"},
            },
            "color": {
                "field": "Wildfire",
                "type": "nominal",
                "title": legend_title,
                "scale": _color_scale(wildfires),
                "legend": {"orient": "bottom", "columns": 2} if show_legend else None,
            },
            "order": {"field": "Wildfire", "sort": "ascending"},
            "tooltip": [
                {"field": "Year", "type": "ordinal", "title": "Fiscal Year"},
                {
                    "field": "Year total",
                    "type": "quantitative",
                    "title": "Fiscal Year Total",
                    "format": "$,.2f",
                },
                {
                    "field": "Wildfire",
                    "type": "nominal",
                    "title": "Wildfire",
                },
                {
                    "field": "Amount",
                    "type": "quantitative",
                    "title": "Attributed Amount",
                    "format": "$,.2f",
                },
            ],
        },
    }
    study_start = str(study_years.start) if study_years else ""
    if study_years or fire_timeline:
        years = {str(year) for year in study_years}
        years.update(str(row["Year"]) for row in chart_rows)
        years.update(year for year in (fire_timeline or {}) if year >= study_start)
        bar["encoding"]["x"]["scale"] = {"domain": sorted(years)}
    if fire_timeline:
        x = bar["encoding"].pop("x")
        del bar["height"]
        chart = {
            "height": height,
            "encoding": {"x": x},
            "layer": [bar, *_fire_marker_layers(fire_timeline, study_start)],
        }
    else:
        chart = bar
    st.vega_lite_chart(chart, width="stretch")


def _render_wildfire_pie_chart(
    chart_rows: list[dict[str, object]],
    *,
    wildfires: list[str],
) -> None:
    st.subheader("Cost per Wildfire")
    if not chart_rows:
        st.info("No rows meet this chart's criteria.")
        return
    st.vega_lite_chart(
        {
            "data": {"values": chart_rows},
            "height": 320,
            "mark": {"type": "arc", "innerRadius": 35},
            "encoding": {
                "theta": {
                    "field": "Amount",
                    "type": "quantitative",
                    "stack": True,
                },
                "color": {
                    "field": "Wildfire",
                    "type": "nominal",
                    "title": "Wildfire",
                    "scale": _color_scale(wildfires),
                    "legend": {"orient": "bottom", "columns": 2},
                },
                "tooltip": [
                    {"field": "Wildfire", "type": "nominal", "title": "Wildfire"},
                    {
                        "field": "Amount",
                        "type": "quantitative",
                        "title": "Attributed Cost",
                        "format": "$,.2f",
                    },
                    {
                        "field": "Total",
                        "type": "quantitative",
                        "title": "Total Cost",
                        "format": "$,.2f",
                    },
                ],
            },
        },
        width="stretch",
    )


def _source_links(source: str, storage: Storage) -> list[str]:
    links = []
    for label, target in source_pdf_references(source):
        url = target if is_source_url(target) else storage.public_url_for(target)
        links.append(
            f'<a href="{escape(url, quote=True)}" target="_blank" '
            f'rel="noopener noreferrer">{escape(label)}</a>'
        )
    return links


def render_master_revenue(entry: CaseStudyMasterEntry, storage: Storage) -> None:
    """Show the two master-sheet revenue metrics with their shared sources."""
    utility_label = REVENUE_COLUMN
    service = "water"
    if entry.fields.get("Utility Type", "").casefold() == "electric":
        utility_label = utility_label.replace("Water", "Electric")
        service = "electricity"

    st.metric(
        utility_label,
        f"${entry.pre_fire_revenue:,.0f}"
        if entry.pre_fire_revenue is not None else "Data not yet available",
        help=(
            f"Annual revenue from {service} service before the wildfire, including service "
            "fees and usage charges. Excludes investment earnings, taxes, grants, and "
            "revenue from other lines of business."
        ),
    )
    total_revenue = entry.total_revenue
    st.metric(
        TOTAL_REVENUE_COLUMN,
        f"${total_revenue:,.0f}" if total_revenue is not None else "Data not yet available",
        help=(
            "Annual revenue across the entire entity before the wildfire, including "
            f"business that does not involve {service} services. Still excludes debt "
            "proceeds, bond premiums, interfund transfers, beginning balances, and "
            "asset sale proceeds."
        ),
    )
    links = _source_links(entry.fields.get(REVENUE_SOURCE_COLUMN, ""), storage)
    if links:
        st.caption("**Revenue Sources** · " + " · ".join(links), unsafe_allow_html=True)


def _render_linked_table(rows: list[CaseStudyCost], storage: Storage) -> None:
    fallback_headers = [
        "Item Type",
        "Years Incurred",
        "Item Summary",
        "Raw Value",
        "Inflation-Adjusted Value",
        "Contributing Fire(s)",
        "Source",
        "Method",
        "Degree of Causation",
        "Description and Notes",
    ]
    display_rows: list[dict[str, str]] = []
    headers: list[str] = []
    for row in rows:
        try:
            uploaded_values = json.loads(getattr(row, "extra_fields_json", "") or "{}")
        except (TypeError, json.JSONDecodeError):
            uploaded_values = {}
        if not isinstance(uploaded_values, dict) or not uploaded_values:
            uploaded_values = {
                "Item Type": row.item_type,
                "Years Incurred": (
                    str(row.start_year)
                    if row.start_year == row.end_year
                    else f"{row.start_year}-{row.end_year}"
                ),
                "Item Summary": row.description,
                "Raw Value": f"${row.raw_cost:,.2f}" if row.raw_cost is not None else "",
                "Inflation-Adjusted Value": (
                    f"${row.inflation_adjusted_cost:,.2f}"
                    if row.inflation_adjusted_cost is not None else ""
                ),
                "Contributing Fire(s)": row.contributing_fires,
                "Source": row.source,
                "Method": row.method,
                "Degree of Causation": getattr(row, "degree_of_causation", ""),
                "Description and Notes": row.description_and_notes,
            }
        values = {
            str(column): str(value or "")
            for column, value in uploaded_values.items()
        }
        display_rows.append(values)
        for column in values:
            if column not in headers:
                headers.append(column)
    if not headers:
        headers = fallback_headers

    body_rows = []
    for row_values in display_rows:
        values = []
        for header in headers:
            raw_value = row_values.get(header, "")
            if header.strip().casefold() == "source":
                values.append(", ".join(_source_links(raw_value, storage)))
            elif header.strip().casefold() == "description and notes":
                escaped_notes = escape(raw_value)
                values.append(
                    '<span class="ember-description-tooltip" tabindex="0">'
                    f"{escaped_notes}"
                    '<span class="ember-description-tooltip-content" role="tooltip">'
                    f"{escaped_notes}"
                    "</span></span>"
                )
            else:
                values.append(escape(raw_value))
        body_rows.append(
            "<tr>" + "".join(f"<td>{value}</td>" for value in values) + "</tr>"
        )

    header_cells = []
    for header in headers:
        escaped_header = escape(header)
        if header.strip().casefold() == "degree of causation":
            header_cells.append(
                '<th><span class="ember-header-tooltip" tabindex="0">'
                f"{escaped_header}"
                '<span class="ember-header-tooltip-content" role="tooltip">'
                f"{escape(CAUSATION_HELP)}"
                "</span></span></th>"
            )
        else:
            header_cells.append(f"<th>{escaped_header}</th>")
    header_html = "".join(header_cells)
    st.markdown(
        f"""
        <div class="ember-cost-table">
          <table>
            <thead><tr>{header_html}</tr></thead>
            <tbody>{''.join(body_rows)}</tbody>
          </table>
        </div>
        <style>
          .ember-cost-table {{ overflow-x: auto; width: 100%; }}
          .ember-cost-table table {{
            border-collapse: collapse;
            font-size: 0.85rem;
            width: max-content;
            min-width: 100%;
          }}
          .ember-cost-table th, .ember-cost-table td {{
            border: 1px solid rgba(128, 128, 128, 0.35);
            padding: 0.45rem 0.6rem;
            text-align: left;
            vertical-align: top;
          }}
          .ember-cost-table th {{ background: rgba(128, 128, 128, 0.12); }}
          .ember-header-tooltip {{
            position: relative;
            display: inline-block;
            cursor: help;
            text-decoration: underline dotted;
            text-underline-offset: 3px;
          }}
          .ember-header-tooltip-content {{
            visibility: hidden;
            opacity: 0;
            position: absolute;
            z-index: 10000;
            top: calc(100% + 0.4rem);
            left: 0;
            width: min(420px, 75vw);
            padding: 0.75rem;
            border: 1px solid #d0d0d0;
            border-radius: 0.5rem;
            background: #fff;
            color: #222;
            box-shadow: 0 4px 14px rgba(0, 0, 0, 0.18);
            font-size: 0.9rem;
            font-weight: normal;
            line-height: 1.45;
            text-align: left;
            white-space: normal;
            pointer-events: none;
            transition: opacity 120ms ease-in-out;
          }}
          .ember-header-tooltip:hover .ember-header-tooltip-content,
          .ember-header-tooltip:focus .ember-header-tooltip-content {{
            visibility: visible;
            opacity: 1;
          }}
          .ember-description-tooltip {{
            position: relative;
            display: inline-block;
            cursor: help;
            text-decoration: underline dotted;
            text-underline-offset: 3px;
          }}
          .ember-description-tooltip-content {{
            visibility: hidden;
            opacity: 0;
            position: absolute;
            z-index: 10000;
            top: calc(100% + 0.4rem);
            left: 0;
            width: min(360px, 70vw);
            padding: 0.75rem;
            border: 1px solid #d0d0d0;
            border-radius: 0.5rem;
            background: #fff;
            color: #222;
            box-shadow: 0 4px 14px rgba(0, 0, 0, 0.18);
            font-size: 0.9rem;
            font-weight: normal;
            line-height: 1.45;
            text-align: left;
            white-space: normal;
            pointer-events: none;
            transition: opacity 120ms ease-in-out;
          }}
          .ember-description-tooltip:hover .ember-description-tooltip-content,
          .ember-description-tooltip:focus .ember-description-tooltip-content {{
            visibility: visible;
            opacity: 1;
          }}
        </style>
        """,
        unsafe_allow_html=True,
    )


def _render_cost_chart_footer(wildfires: list[str], calendar: str) -> None:
    items = "".join(
        f'<span class="ember-cost-legend-item"><span aria-hidden="true" '
        f'style="background:{color}"></span>{escape(wildfire)}</span>'
        for wildfire, color in zip(wildfires, _color_scale(wildfires)["range"], strict=True)
    )
    st.html("""
        <style>
          .ember-cost-footer {
            display: flex;
            flex-wrap: wrap;
            justify-content: space-between;
            align-items: start;
            gap: .35rem 1rem;
            padding-left: clamp(0px, 7vw, 5rem);
          }
          .ember-cost-legend-items {
            display: grid;
            grid-template-columns: repeat(2, auto);
            gap: .15rem .7rem;
          }
          .ember-cost-legend-item { display: flex; align-items: center; gap: .35rem; }
          .ember-cost-legend-item > span { width: .65rem; height: .65rem; flex: none; }
          .ember-cost-calendar { margin-left: auto; opacity: .65; }
        </style>
        """ + f"""
        <div class="ember-cost-footer">
          <small>{_COST_LEGEND_TITLE}<span class="ember-cost-legend-items">{items}</span></small>
          <small class="ember-cost-calendar">Fiscal Year Timeline: {escape(calendar)}</small>
        </div>
        """)


def render_economic_impact_data(
    rows: list[CaseStudyCost],
    storage: Storage,
    utility_id: str,
    *,
    master_entry: CaseStudyMasterEntry | None = None,
) -> None:
    """Render utility-wide wildfire-attributed economic-impact evidence."""
    if not rows:
        return

    excluded = rows_excluded_from_totals(rows)
    if excluded:
        st.caption(
            f"{excluded} of {len(rows)} uploaded rows are not counted in the total or "
            "the charts because their Degree of Causation is not 1. They still appear "
            "in the source data table below."
        )
    if any(row.inflation_adjusted_cost is None for row in rows):
        st.caption("Rows with an unspecified amount appear in the source data and are excluded from totals.")
    cost_rows = yearly_wildfire_amounts(rows, item_type="Cost")
    cost_per_fire = wildfire_cost_totals(rows)
    aid_rows = yearly_wildfire_amounts(rows, item_type="Aid")
    wildfires = sorted(
        {
            str(row["Wildfire"])
            for chart_rows in (cost_rows, cost_per_fire, aid_rows)
            for row in chart_rows
        }
    )
    calendar = master_entry.fields.get("Fiscal Year", "") if master_entry else ""
    use_footer = bool(cost_rows and calendar)
    with st.container(gap=None):
        _render_yearly_wildfire_chart(
            cost_rows,
            title="Wildfire-Induced Costs per Fiscal Year",
            wildfires=wildfires,
            height=360,
            show_legend=not use_footer,
            legend_title=_COST_LEGEND_TITLE,
            fire_timeline=master_entry.contributing_fire_timeline() if master_entry else None,
            study_years=master_entry.study_years() if master_entry else range(0),
        )
        if use_footer:
            _render_cost_chart_footer(wildfires, calendar)

    pie_col, aid_col = st.columns(2, gap="large")
    with pie_col:
        _render_wildfire_pie_chart(cost_per_fire, wildfires=wildfires)
    with aid_col:
        if aid_rows:
            aid_total = sum(float(row["Amount"]) for row in aid_rows)
            st.metric("Total Wildfire Aid Received (2026 USD)", f"${aid_total:,.0f}")
        _render_yearly_wildfire_chart(
            aid_rows,
            title="Aid Received per Fiscal Year",
            wildfires=wildfires,
            height=320,
        )

    st.html("""
        <style>
          .st-key-economic_source_heading h3 { padding-bottom: 0; }
          .ember-economic-source-heading {
            display: flex;
            align-items: baseline;
            flex-wrap: wrap;
            gap: 0 1rem;
          }
          .ember-economic-source-heading h3 { margin: 0; padding-bottom: 0; }
          .ember-economic-source-heading a,
          .st-key-economic_source_heading [data-testid="stDownloadButton"] button {
            color: var(--st-link-color, #4295e8);
            text-decoration: underline;
          }
          .st-key-economic_source_heading [data-testid="stDownloadButton"] button {
            padding: 0;
            min-height: 0;
          }
        </style>
        """)
    if isinstance(storage, LocalStorage):
        with st.container(
            key="economic_source_heading", horizontal=True, vertical_alignment="bottom"
        ):
            st.subheader("Economic Impact Source Data", width="content")
            if storage.exists(METHODS_PDF_KEY):
                st.download_button(
                    "How do we get these numbers?",
                    data=storage.read_bytes(METHODS_PDF_KEY),
                    file_name="EMBER_Report_Methods.pdf",
                    mime="application/pdf",
                    type="tertiary",
                )
    else:
        methods_url = escape(storage.public_url_for(METHODS_PDF_KEY), quote=True)
        st.html(
            '<div class="ember-economic-source-heading">'
            '<h3 id="economic-impact-source-data">Economic Impact Source Data</h3>'
            f'<a href="{methods_url}" target="_blank" rel="noopener noreferrer">'
            'How do we get these numbers?</a></div>'
        )
    _render_linked_table(rows, storage)
    st.download_button(
        "Download Source Data as CSV",
        data=case_study_costs_to_csv(rows),
        file_name=f"{utility_id}_economic_impact.csv",
        mime="text/csv",
    )
