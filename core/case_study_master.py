"""Read case-study metadata exported from Master_Data_Sheet."""

from __future__ import annotations

import csv
import io
import json
import re
from dataclasses import dataclass
from functools import cached_property

from core.case_study_costs import CaseStudyCSVError, parse_money

CASE_STUDY_MASTER_TABLE = "case_study_master"
REVENUE_COLUMN = "Pre-Fire Annual Water Revenue (2026 USD)"
TOTAL_REVENUE_COLUMN = "Pre-Fire Annual Total Revenue for Entity (2026 USD)"
REVENUE_SOURCE_COLUMN = "Pre-Fire Operating Revenue Source"
MASTER_AMOUNT_COLUMNS = (
    "Estimate of Total Economic Cost for Utility (2026 USD)",
    REVENUE_COLUMN,
    TOTAL_REVENUE_COLUMN,
)
US_STATE_ABBREVIATIONS = frozenset("""
    AK AL AR AZ CA CO CT DC DE FL GA HI IA ID IL IN KS KY LA MA MD ME MI MN MO MS
    MT NC ND NE NH NJ NM NV NY OH OK OR PA RI SC SD TN TX UT VA VT WA WI WV WY
""".split())


@dataclass(frozen=True)
class CaseStudyMasterEntry:
    case_study_id: str
    utility_name: str
    state: str
    pre_fire_revenue: float | None
    fields_json: str

    @cached_property
    def fields(self) -> dict[str, str]:
        return json.loads(self.fields_json)

    @property
    def total_revenue(self) -> float | None:
        value = self.fields.get(TOTAL_REVENUE_COLUMN, "")
        if not value:
            return None
        try:
            return parse_money(value, TOTAL_REVENUE_COLUMN, 0)
        except CaseStudyCSVError:
            # Older master uploads preserved this field without validating it.
            return None

    def contributing_fire_timeline(self) -> dict[str, list[tuple[str, str]]]:
        """Group fire names and reported ignition dates by their reported fiscal year."""
        dates = {
            " ".join(name.casefold().split()): date
            for name, date in re.findall(
                r"(?:^|,\s*)([^,]+?)\s*\(((?:0?[1-9]|1[0-2])/\d{4})\)",
                self.fields.get("Contributing Wildfires (Ignition Date MM/YYYY)", ""),
            )
        }
        timeline: dict[str, list[tuple[str, str]]] = {}
        for year, names in re.findall(
            r"\b(\d{4})\s*\(([^()]*)\)",
            self.fields.get("Contributing Fire Fiscal Years", ""),
        ):
            for name in names.split(","):
                name = name.strip()
                if not name:
                    continue
                date = dates.get(" ".join(name.casefold().split()))
                timeline.setdefault(year, []).append((name, date or "Not reported"))
        return timeline

    def study_years(self) -> range:
        """Return the inclusive fiscal-year interval reported in the master sheet."""
        start = self.fields.get("Time Interval Studied (Start)", "")
        end = self.fields.get("Time Interval Studied (End)", "")
        if not (re.fullmatch(r"[1-9]\d{3}", start) and re.fullmatch(r"[1-9]\d{3}", end)):
            return range(0)
        return range(int(start), int(end) + 1)


def parse_case_study_master(data: bytes) -> list[CaseStudyMasterEntry]:
    """Validate the master CSV while retaining columns reserved for future use."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise CaseStudyCSVError("Upload the UTF-8 CSV exported from Master_Data_Sheet.") from exc

    reader = csv.DictReader(io.StringIO(text, newline=""), strict=True)
    required = ("Case Study ID", "Utility Name", "State")
    entries: dict[str, CaseStudyMasterEntry] = {}
    try:
        headers = [header.strip() for header in (reader.fieldnames or [])]
        named_headers = [header for header in headers if header]
        if not all(column in headers for column in required):
            raise CaseStudyCSVError(
                "Master_Data_Sheet needs Case Study ID, Utility Name, and State columns."
            )
        if len(named_headers) != len(set(named_headers)):
            raise CaseStudyCSVError("Master_Data_Sheet contains duplicate column names.")
        reader.fieldnames = headers
        for row in reader:
            values = {name: (row.get(name) or "").strip() for name in named_headers}
            if any(cell.strip() for cell in row.get(None, [])) or (row.get("") or "").strip():
                raise CaseStudyCSVError(
                    f"Row {reader.line_num}: found values without a column name."
                )
            if not any(values.values()):
                continue
            if not all(values[key] for key in required):
                raise CaseStudyCSVError(
                    f"Row {reader.line_num}: Case Study ID, Utility Name, and State are required."
                )
            case_study_id = values["Case Study ID"].upper()
            state = values["State"].upper()
            if state not in US_STATE_ABBREVIATIONS:
                raise CaseStudyCSVError(
                    f"Row {reader.line_num}: use a two-letter postal abbreviation in State."
                )
            if case_study_id in entries:
                raise CaseStudyCSVError(f"Row {reader.line_num}: duplicate Case Study ID {case_study_id}.")
            for column in MASTER_AMOUNT_COLUMNS:
                if column in values and not values[column]:
                    raise CaseStudyCSVError(f"Row {reader.line_num}: `{column}` is required.")
            revenue = values.get(REVENUE_COLUMN, "")
            total_revenue = values.get(TOTAL_REVENUE_COLUMN, "")
            if total_revenue:
                parse_money(total_revenue, TOTAL_REVENUE_COLUMN, reader.line_num)
            entries[case_study_id] = CaseStudyMasterEntry(
                case_study_id,
                values["Utility Name"],
                state,
                parse_money(revenue, REVENUE_COLUMN, reader.line_num) if revenue else None,
                json.dumps(values, ensure_ascii=False),
            )
    except csv.Error as exc:
        raise CaseStudyCSVError(f"Master_Data_Sheet CSV is malformed: {exc}.") from exc
    if not entries:
        raise CaseStudyCSVError("Master_Data_Sheet contains no case studies.")
    return list(entries.values())
