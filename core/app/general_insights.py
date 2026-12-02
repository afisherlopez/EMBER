"""Dashboard-wide summaries across utilities and wildfires."""

from __future__ import annotations

import streamlit as st

from core.catalog import Catalog

ACRES_PER_SQUARE_KILOMETER = 247.105381467165
_INSIGHTS_CACHE_KEY = "_ember_insights_cache"


def _memo(key: str, loader):
    store = st.session_state.setdefault(_INSIGHTS_CACHE_KEY, {})
    if key not in store:
        store[key] = loader()
    return store[key]


def _render_area_chart(
    *,
    title: str,
    value_field: str,
    yearly_totals: dict[int, float],
    year_bounds: tuple[int, int],
) -> None:
    st.subheader(title)
    chart_rows: list[dict[str, float | int | None]] = []
    values: list[float] = []
    for year in range(year_bounds[0], year_bounds[1] + 1):
        value = yearly_totals.get(year, 0.0)
        values.append(value)
        rolling_average = (
            sum(values[-5:]) / 5 if len(values) >= 5 else None
        )
        chart_rows.append(
            {
                "Year": year,
                value_field: value,
                "5-Year Rolling Average (acres)": rolling_average,
            }
        )
    st.vega_lite_chart(
        {
            "data": {"values": chart_rows},
            "layer": [
                {
                    "mark": {
                        "type": "line",
                        "point": {"filled": True, "size": 45},
                        "strokeWidth": 2.5,
                    },
                    "encoding": {
                        "x": {
                            "field": "Year",
                            "type": "quantitative",
                            "axis": {
                                "format": "d",
                                "title": "Fiscal Year of Wildfire Ignition",
                            },
                        },
                        "y": {
                            "field": value_field,
                            "type": "quantitative",
                            "axis": {"title": value_field},
                            "scale": {"zero": True},
                        },
                        "color": {
                            "datum": "Annual Area",
                            "type": "nominal",
                            "scale": {
                                "domain": [
                                    "Annual Area",
                                    "5-Year Rolling Average",
                                ],
                                "range": ["#111827", "#dc2626"],
                            },
                            "legend": {
                                "title": None,
                                "orient": "top",
                            },
                        },
                        "tooltip": [
                            {
                                "field": "Year",
                                "type": "quantitative",
                                "format": "d",
                                "title": "Fiscal Year",
                            },
                            {
                                "field": value_field,
                                "type": "quantitative",
                                "format": ",.2f",
                            },
                            {
                                "field": "5-Year Rolling Average (acres)",
                                "type": "quantitative",
                                "format": ",.2f",
                            },
                        ],
                    },
                },
                {
                    "mark": {
                        "type": "line",
                        "strokeWidth": 2.5,
                    },
                    "encoding": {
                        "x": {
                            "field": "Year",
                            "type": "quantitative",
                        },
                        "y": {
                            "field": "5-Year Rolling Average (acres)",
                            "type": "quantitative",
                        },
                        "color": {
                            "datum": "5-Year Rolling Average",
                            "type": "nominal",
                            "scale": {
                                "domain": [
                                    "Annual Area",
                                    "5-Year Rolling Average",
                                ],
                                "range": ["#111827", "#dc2626"],
                            },
                            "legend": {
                                "title": None,
                                "orient": "top",
                            },
                        },
                        "tooltip": [
                            {
                                "field": "Year",
                                "type": "quantitative",
                                "format": "d",
                                "title": "Fiscal Year",
                            },
                            {
                                "field": "5-Year Rolling Average (acres)",
                                "type": "quantitative",
                                "format": ",.2f",
                            },
                        ],
                    },
                },
            ],
            "height": 430,
        },
        width="stretch",
    )


def render_general_insights(catalog: Catalog) -> None:
    """Render aggregate wildfire and utility-intersection trends."""
    year_bounds = _memo("year_bounds", catalog.wildfire_year_bounds)
    if year_bounds is None:
        st.info("No wildfire data is available.")
        return
    st.caption("Red trendlines show the trailing five-year rolling average.")

    burned_totals = {
        year: area_km2 * ACRES_PER_SQUARE_KILOMETER
        for year, area_km2 in _memo("burned", catalog.list_yearly_burned_area)
    }
    _render_area_chart(
        title="Burned Area over Time",
        value_field="Burned Area (acres)",
        yearly_totals=burned_totals,
        year_bounds=year_bounds,
    )
    st.caption(
        "Annual totals include every wildfire in the catalog."
    )

    st.divider()
    intersected_totals = {
        year: area_km2 * ACRES_PER_SQUARE_KILOMETER
        for year, area_km2 in _memo(
            "intersected", catalog.list_yearly_intersected_area
        )
    }
    if intersected_totals:
        _render_area_chart(
            title="Intersected Area over Time",
            value_field="Intersected Area (acres)",
            yearly_totals=intersected_totals,
            year_bounds=year_bounds,
        )
    else:
        st.info("No source- or service-area wildfire intersections are available.")
    st.caption(
        "Annual totals sum the recorded overlap area for every wildfire–utility "
        "source- or service-area intersection. Point locations do not contribute area."
    )

    washington_col, oregon_col = st.columns(2, gap="large")
    state_charts = (
        (
            washington_col,
            "Washington Intersected Area over Time",
            "WA",
        ),
        (
            oregon_col,
            "Oregon Intersected Area over Time",
            "OR",
        ),
    )
    for column, title, state in state_charts:
        state_totals = {
            year: area_km2 * ACRES_PER_SQUARE_KILOMETER
            for year, area_km2 in _memo(
                f"intersected:{state}",
                lambda state=state: catalog.list_yearly_intersected_area(state),
            )
        }
        with column:
            if state_totals:
                _render_area_chart(
                    title=title,
                    value_field="Intersected Area (acres)",
                    yearly_totals=state_totals,
                    year_bounds=year_bounds,
                )
            else:
                st.subheader(title)
                st.info("No recorded intersections are available.")
    st.caption(
        "State charts are grouped by the state of the intersected utility boundary."
    )
