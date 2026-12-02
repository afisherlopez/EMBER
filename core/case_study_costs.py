"""Validation and CSV serialization for case-study economic impact inputs."""

from __future__ import annotations

import csv
import io
import json
import math
import re
from collections.abc import Iterator
from dataclasses import dataclass

from core.models import CaseStudyCost

CSV_COLUMNS = (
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
)
YEAR_COLUMN_ALIASES = ("Years Incurred", "Year", "Start Year", "Fiscal Years Incurred")
COST_COLUMN_ALIASES = (
    "Inflation-Adjusted Value",
    "Inflation-Adjusted Cost",
    "Cost",
    "Raw Value",
    "Raw Cost",
)


class CaseStudyCSVError(ValueError):
    """Raised when an uploaded case-study CSV does not match the expected schema."""


@dataclass(frozen=True)
class CaseStudyCostInput:
    """Validated CSV values before utility and wildfire identifiers are attached."""

    item_type: str
    start_year: int
    end_year: int
    description: str
    raw_cost: float | None
    inflation_adjusted_cost: float | None
    contributing_fires: str
    source: str
    method: str
    degree_of_causation: str
    description_and_notes: str
    extra_fields_json: str


def _required_text(row: dict[str, str | None], column: str, row_number: int) -> str:
    value = (row.get(column) or "").strip().strip('"')
    if not value:
        raise CaseStudyCSVError(f"Row {row_number}: `{column}` is required.")
    return value


def _optional_text(row: dict[str, str | None], column: str | None) -> str:
    if column is None:
        return ""
    return (row.get(column) or "").strip().strip('"')


def _find_column(columns: tuple[str, ...], aliases: tuple[str, ...]) -> str | None:
    normalized = {column.strip().casefold(): column for column in columns}
    for alias in aliases:
        if alias.casefold() in normalized:
            return normalized[alias.casefold()]
    return None


def _parse_year(value: str, column: str, row_number: int) -> int:
    try:
        year = int(value)
    except ValueError as exc:
        raise CaseStudyCSVError(
            f"Row {row_number}: `{column}` must be a four-digit year."
        ) from exc
    if year < 1000 or year > 9999:
        raise CaseStudyCSVError(f"Row {row_number}: `{column}` must be a four-digit year.")
    return year


def _parse_years_incurred(
    value: str, row_number: int, column: str = "Years Incurred"
) -> list[int]:
    year_values = [item.strip() for item in value.split(",")]
    if not year_values or any(
        not re.fullmatch(r"\d{4}", item) for item in year_values
    ):
        raise CaseStudyCSVError(
            f"Row {row_number}: `{column}` must be one year or a "
            "comma-separated list of years (for example, `2020` or "
            "`2020, 2021, 2022`), not a range such as `2020-2022`. Enclose a "
            "multi-year list in quotes in the CSV."
        )
    years = [_parse_year(item, column, row_number) for item in year_values]
    if any(current <= previous for previous, current in zip(years, years[1:])):
        raise CaseStudyCSVError(
            f"Row {row_number}: years in `{column}` must be unique and "
            "listed in ascending order."
        )
    return years


def parse_money(value: str, column: str, row_number: int) -> float:
    """Parse a finite numeric value from a CSV currency cell."""
    normalized = value.strip().replace("$", "").replace(",", "")
    is_parenthesized = normalized.startswith("(") and normalized.endswith(")")
    if is_parenthesized:
        normalized = f"-{normalized[1:-1]}"
    try:
        amount = float(normalized)
    except ValueError as exc:
        raise CaseStudyCSVError(
            f"Row {row_number}: `{column}` must be a numeric currency value."
        ) from exc
    if not math.isfinite(amount):
        raise CaseStudyCSVError(
            f"Row {row_number}: `{column}` must be a numeric currency value."
        )
    return amount


def parse_case_study_csv(
    data: bytes, *, study_years: range | None = None,
) -> list[CaseStudyCostInput]:
    """Parse and validate one uploaded CSV using the published case-study schema."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        # Excel's plain "CSV (Comma delimited)" export on Windows is Windows-1252.
        try:
            text = data.decode("cp1252")
        except UnicodeDecodeError as exc:
            raise CaseStudyCSVError(
                "The CSV could not be read. Save it as `CSV UTF-8` and upload it again."
            ) from exc

    try:
        records = list(csv.reader(io.StringIO(text, newline="")))
    except csv.Error as exc:
        raise CaseStudyCSVError(f"The CSV is malformed: {exc}.") from exc
    # Spreadsheet exports pad rows with trailing commas and blank lines.
    header_index = next(
        (
            index
            for index, record in enumerate(records)
            if any(cell.strip() for cell in record)
        ),
        None,
    )
    if header_index is None:
        raise CaseStudyCSVError("The CSV must have a non-empty header row.")
    header = [column.strip() for column in records[header_index]]
    while header and not header[-1]:
        header.pop()
    if not header or any(not column for column in header):
        raise CaseStudyCSVError(
            "The CSV must have a non-empty header row with a name for every column."
        )
    actual_columns = tuple(header)
    year_column = _find_column(actual_columns, YEAR_COLUMN_ALIASES)
    cost_column = _find_column(actual_columns, COST_COLUMN_ALIASES)
    if year_column is None:
        raise CaseStudyCSVError(
            "Could not identify a year column. Use `Years Incurred`, `Year`, "
            "or `Start Year`."
        )
    if cost_column is None:
        raise CaseStudyCSVError(
            "Could not identify a cost column. Use `Inflation-Adjusted Value`, "
            "`Inflation-Adjusted Cost`, `Cost`, `Raw Value`, or `Raw Cost`."
        )
    amount_aliases = {alias.casefold() for alias in COST_COLUMN_ALIASES}
    amount_columns = [column for column in actual_columns if column.casefold() in amount_aliases]

    end_year_column = _find_column(actual_columns, ("End Year",))
    item_type_column = _find_column(actual_columns, ("Item Type",))
    summary_column = _find_column(actual_columns, ("Item Summary", "Description"))
    raw_value_column = _find_column(actual_columns, ("Raw Value", "Raw Cost"))
    adjusted_value_column = _find_column(
        actual_columns,
        ("Inflation-Adjusted Value", "Inflation-Adjusted Cost"),
    )
    fires_column = _find_column(actual_columns, ("Contributing Fire(s)",))
    source_column = _find_column(actual_columns, ("Source",))
    method_column = _find_column(actual_columns, ("Method",))
    causation_column = _find_column(actual_columns, ("Degree of Causation",))
    notes_column = _find_column(actual_columns, ("Description and Notes",))

    rows: list[CaseStudyCostInput] = []
    for row_number, record in enumerate(
        records[header_index + 1 :], start=header_index + 2
    ):
        if not any(cell.strip() for cell in record):
            continue
        if any(cell.strip() for cell in record[len(actual_columns):]):
            raise CaseStudyCSVError(
                f"Row {row_number}: found values beyond the declared CSV columns. "
                "If `Years Incurred` contains multiple years, enclose the entire "
                "comma-separated list in quotes."
            )
        row: dict[str, str | None] = dict(zip(actual_columns, record))
        if year_column.strip().casefold() == "start year":
            start_year = _parse_year(
                _required_text(row, year_column, row_number),
                year_column,
                row_number,
            )
            end_year = (
                _parse_year(
                    _required_text(row, end_year_column, row_number),
                    end_year_column,
                    row_number,
                )
                if end_year_column
                else start_year
            )
            if end_year < start_year:
                raise CaseStudyCSVError(
                    f"Row {row_number}: `End Year` cannot be earlier than `Start Year`."
                )
        else:
            years = _parse_years_incurred(
                _required_text(row, year_column, row_number),
                row_number,
                year_column,
            )
            start_year, end_year = years[0], years[-1]
        item_type = _optional_text(row, item_type_column) or "Cost"
        if study_years is not None and item_type.casefold() == "cost" and (
            start_year not in study_years or end_year not in study_years
        ):
            incurred = str(start_year) if start_year == end_year else f"{start_year}–{end_year}"
            raise CaseStudyCSVError(
                f"Row {row_number}: cost fiscal years {incurred} fall outside the "
                f"study interval {study_years.start}–{study_years.stop - 1}."
            )
        source = _optional_text(row, source_column)
        for source_label, source_item in _source_entries(source):
            if not _is_safe_source(source_item):
                raise CaseStudyCSVError(
                    f"Row {row_number}: `Source` value `{source_label}` is not "
                    "valid. Use a PDF name, a path inside `case_studies/` (for "
                    "example, `Pateros/Pateros_Report_2014`), or a web link. `..` "
                    "is not allowed."
                )
        amounts = {
            column: _parse_cost_amount(
                _required_text(row, column, row_number), column, row_number
            )
            for column in amount_columns
        }
        selected_cost = amounts[cost_column]
        rows.append(
            CaseStudyCostInput(
                item_type=item_type,
                start_year=start_year,
                end_year=end_year,
                description=_optional_text(row, summary_column),
                raw_cost=amounts[raw_value_column] if raw_value_column else selected_cost,
                inflation_adjusted_cost=(
                    amounts[adjusted_value_column] if adjusted_value_column else selected_cost
                ),
                contributing_fires=_optional_text(row, fires_column),
                source=source,
                method=_optional_text(row, method_column),
                degree_of_causation=_optional_text(row, causation_column),
                description_and_notes=_optional_text(row, notes_column),
                extra_fields_json=json.dumps(
                    {
                        column: (row.get(column) or "").strip()
                        for column in actual_columns
                    },
                    ensure_ascii=False,
                ),
            )
        )
    if not rows:
        raise CaseStudyCSVError("The CSV contains no data rows.")
    return rows


def _parse_cost_amount(value: str, column: str, row_number: int) -> float | None:
    if value.casefold() == "unspecified":
        return None
    return parse_money(value, column, row_number)


def case_study_costs_to_csv(rows: list[CaseStudyCost]) -> bytes:
    """Serialize stored rows back to the user-facing upload schema."""
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    uploaded_values: list[dict[str, str]] = []
    columns: list[str] = []
    for row in rows:
        try:
            values = json.loads(getattr(row, "extra_fields_json", "") or "{}")
        except (TypeError, json.JSONDecodeError):
            values = {}
        if not isinstance(values, dict):
            values = {}
        string_values = {str(key): str(value or "") for key, value in values.items()}
        uploaded_values.append(string_values)
        for column in string_values:
            if column not in columns:
                columns.append(column)

    if columns:
        writer.writerow(columns)
        for values in uploaded_values:
            writer.writerow([values.get(column, "") for column in columns])
    else:
        writer.writerow(CSV_COLUMNS)
        for row in rows:
            writer.writerow(
                [
                    row.item_type,
                    (
                        str(row.start_year)
                        if row.start_year == row.end_year
                        else ", ".join(
                            str(year)
                            for year in range(row.start_year, row.end_year + 1)
                        )
                    ),
                    row.description,
                    row.raw_cost,
                    row.inflation_adjusted_cost,
                    row.contributing_fires,
                    row.source,
                    row.method,
                    getattr(row, "degree_of_causation", ""),
                    row.description_and_notes,
                ]
            )
    return output.getvalue().encode("utf-8")


def yearly_cost_totals(rows: list[CaseStudyCost]) -> dict[int, float]:
    """Sum inflation-adjusted Cost rows by their start year."""
    totals: dict[int, float] = {}
    for row in rows:
        if row.item_type.strip().casefold() != "cost" or row.inflation_adjusted_cost is None:
            continue
        totals[row.start_year] = (
            totals.get(row.start_year, 0.0) + row.inflation_adjusted_cost
        )
    return dict(sorted(totals.items()))


def yearly_cost_breakdown(rows: list[CaseStudyCost]) -> list[dict[str, object]]:
    """Build yearly stacks where summed Cost is the total and other rows are components."""
    rows_by_year: dict[int, list[CaseStudyCost]] = {}
    for row in rows:
        if row.inflation_adjusted_cost is not None:
            rows_by_year.setdefault(row.start_year, []).append(row)

    chart_rows: list[dict[str, object]] = []
    for year, year_rows in sorted(rows_by_year.items()):
        cost_rows = [
            row
            for row in year_rows
            if row.item_type.strip().casefold() == "cost"
        ]
        component_rows = [
            row
            for row in year_rows
            if row.item_type.strip().casefold() != "cost"
        ]
        categories: dict[str, float] = {}
        for row in component_rows:
            category = row.description.strip() or "Uncategorized"
            categories[category] = (
                categories.get(category, 0.0) + row.inflation_adjusted_cost
            )

        if cost_rows:
            total = sum(row.inflation_adjusted_cost for row in cost_rows)
            remainder = total - sum(categories.values())
            if remainder > 0:
                cost_descriptions = {
                    row.description.strip() for row in cost_rows if row.description.strip()
                }
                category = (
                    next(iter(cost_descriptions))
                    if len(cost_descriptions) == 1
                    else "Other cost"
                )
                categories[category] = categories.get(category, 0.0) + remainder
        else:
            total = sum(categories.values())

        breakdown = "\n".join(
            f"{category}: ${amount:,.2f}"
            for category, amount in sorted(categories.items())
        )
        for category, amount in sorted(categories.items()):
            chart_rows.append(
                {
                    "Year": str(year),
                    "Category": category,
                    "Amount": amount,
                    "Total": total,
                    "Breakdown": breakdown,
                }
            )
    return chart_rows


def split_contributing_fires(value: str) -> list[str]:
    """Split one row's fire labels, preserving order and removing duplicates."""
    fires: list[str] = []
    seen: set[str] = set()
    for item in re.split(r"[,;\n]+", value):
        fire = item.strip().strip('"')
        key = fire.casefold()
        if fire and key not in seen:
            fires.append(fire)
            seen.add(key)
    return fires or ["Unspecified wildfire"]


def case_study_wildfire_names(rows: list[CaseStudyCost]) -> list[str]:
    """Return distinct named wildfires referenced anywhere in a utility case study."""
    names: list[str] = []
    seen: set[str] = set()
    for row in rows:
        for fire in split_contributing_fires(row.contributing_fires):
            key = fire.casefold()
            if fire != "Unspecified wildfire" and key not in seen:
                names.append(fire)
                seen.add(key)
    return names


def _has_full_wildfire_causation(row: CaseStudyCost) -> bool:
    try:
        return float(row.degree_of_causation.strip()) == 1.0
    except (AttributeError, ValueError):
        return False


def _allocated_row_amounts(row: CaseStudyCost) -> list[tuple[str, float]]:
    if row.inflation_adjusted_cost is None:
        return []
    fires = split_contributing_fires(row.contributing_fires)
    amount = row.inflation_adjusted_cost / len(fires)
    return [(fire, amount) for fire in fires]


def _incurred_years(row: CaseStudyCost) -> list[int] | range:
    """Recover the exact uploaded year list, or use the stored legacy interval."""
    if row.start_year >= row.end_year:
        return [row.start_year]
    try:
        fields = json.loads(row.extra_fields_json or "{}")
        if isinstance(fields, dict):
            column = _find_column(tuple(fields), YEAR_COLUMN_ALIASES)
            value = fields.get(column) if column else None
            if column and column.strip().casefold() != "start year" and isinstance(value, str):
                return _parse_years_incurred(value, 0, column)
    except (json.JSONDecodeError, CaseStudyCSVError):
        pass
    return range(row.start_year, row.end_year + 1)


def yearly_wildfire_amounts(
    rows: list[CaseStudyCost],
    *,
    item_type: str,
) -> list[dict[str, object]]:
    """Aggregate attributable amounts by fiscal year and wildfire, spreading costs and aid evenly."""
    totals: dict[tuple[int, str], float] = {}
    expected_type = item_type.strip().casefold()
    for row in rows:
        if not _has_full_wildfire_causation(row):
            continue
        if row.item_type.strip().casefold() != expected_type:
            continue
        years = _incurred_years(row) if expected_type in {"cost", "aid"} else [row.start_year]
        for fire, amount in _allocated_row_amounts(row):
            yearly_amount = amount / len(years)
            for year in years:
                key = (year, fire)
                totals[key] = totals.get(key, 0.0) + yearly_amount

    year_totals: dict[int, float] = {}
    for (year, _), amount in totals.items():
        year_totals[year] = year_totals.get(year, 0.0) + amount
    return [
        {
            "Year": str(year),
            "Wildfire": fire,
            "Amount": amount,
            "Year total": year_totals[year],
        }
        for (year, fire), amount in sorted(totals.items())
    ]


def wildfire_cost_totals(rows: list[CaseStudyCost]) -> list[dict[str, object]]:
    """Aggregate fully attributable non-Aid rows across all years by wildfire."""
    totals: dict[str, float] = {}
    for row in rows:
        if not _has_full_wildfire_causation(row):
            continue
        if row.item_type.strip().casefold() == "aid":
            continue
        for fire, amount in _allocated_row_amounts(row):
            totals[fire] = totals.get(fire, 0.0) + amount
    overall_total = sum(totals.values())
    return [
        {
            "Wildfire": fire,
            "Amount": amount,
            "Total": overall_total,
        }
        for fire, amount in sorted(totals.items())
    ]


def total_wildfire_cost(rows: list[CaseStudyCost]) -> float | None:
    """Sum the inflation-adjusted costs fully attributed to wildfire.

    This is the same set of rows the "Cost per wildfire" chart shows: every non-Aid
    row whose Degree of Causation is 1. Returns None when no row qualifies.
    """
    per_wildfire = wildfire_cost_totals(rows)
    if not per_wildfire:
        return None
    return sum(float(row["Amount"]) for row in per_wildfire)


def rows_excluded_from_totals(rows: list[CaseStudyCost]) -> int:
    """Count uploaded rows left out of totals and charts by their Degree of Causation."""
    return sum(1 for row in rows if not _has_full_wildfire_causation(row))


def is_source_url(value: str) -> bool:
    """Return whether a Source entry is a web link instead of a stored PDF."""
    return value.strip().casefold().startswith(("http://", "https://"))


_LABELED_SOURCE = re.compile(r"\s*\[([^\]\r\n]+)\]\(\s*(?=https?://)", re.IGNORECASE)


def _source_entries(source: str) -> Iterator[tuple[str, str]]:
    """Split comma-separated sources, allowing commas and parentheses in labeled links."""
    remaining = source
    while remaining:
        match = _LABELED_SOURCE.match(remaining)
        if match and match[1].strip():
            depth = 1
            for index in range(match.end(), len(remaining)):
                char = remaining[index]
                if char == "(":
                    depth += 1
                elif char == ")":
                    depth -= 1
                    if depth == 0:
                        break
            if depth == 0:
                tail = remaining[index + 1:].lstrip()
                if not tail or tail.startswith(","):
                    yield match[1].strip(), remaining[match.end():index].strip()
                    remaining = tail[1:]
                    continue
        entry, _, remaining = remaining.partition(",")
        if entry.strip():
            yield entry.strip(), entry.strip()


def _source_path_parts(source: str) -> list[str]:
    """Split a stored-PDF Source entry into folder and file-name segments."""
    parts = [part.strip() for part in re.split(r"[\\/]+", source.strip())]
    parts = [part for part in parts if part]
    if parts and parts[0].casefold() == "case_studies":
        parts = parts[1:]
    return parts


def _is_safe_source(source: str) -> bool:
    """Accept web links and PDF names or paths that stay inside ``case_studies/``."""
    if is_source_url(source):
        return True
    return all(part not in {".", ".."} for part in _source_path_parts(source))


def source_pdf_key(source: str) -> str:
    """Map a Source value to its PDF under the case_studies folder.

    A bare name such as ``EWEB_Report 2020`` is filed under the folder named by its
    prefix (``case_studies/EWEB/``). A value that already includes folders, such as
    ``Pateros/Report 2014``, is used as written.
    """
    parts = [part for part in _source_path_parts(source) if part not in {".", ".."}]
    folders, name = parts[:-1], (parts[-1] if parts else "")
    filename = re.sub(r"\s+", "_", name)
    if not filename.lower().endswith(".pdf"):
        filename += ".pdf"
    if folders:
        return "/".join(["case_studies", *folders, filename])
    folder = filename.split("_", 1)[0] if "_" in filename else ""
    return f"case_studies/{folder}/{filename}" if folder else f"case_studies/{filename}"


def source_pdf_references(source: str) -> list[tuple[str, str]]:
    """Split a Source cell into display labels and their link targets.

    The target is the web link itself for a URL, otherwise a PDF object key.
    """
    return [
        (label, target if is_source_url(target) else source_pdf_key(target))
        for label, target in _source_entries(source)
    ]
