"""
dashboard.py
Plotly Dash dashboard for LATAM ETF Intraday Liquidity.

Tabs
----
1. Holdings        — Treemap + top-10 table for each ETF
2. Intraday Profile — Average PX_VOLUME per 20-min bucket (by country)
3. Volume Heatmap  — Date × time-bucket heatmap per country
4. Volume Trends   — Daily total volume trend + distribution box plot

Usage
-----
    python dashboard.py

Opens on http://localhost:8050
Cached parquet files in ./cache/ must exist (run run_pipeline.py first).
"""

from __future__ import annotations

import logging
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import plotly.express as px
import dash
from dash import dcc, html, Input, Output
import dash_bootstrap_components as dbc

from config import (
    ETF_UNIVERSE,
    COUNTRY_COLORS,
    DARK_THEME,
    HOLDINGS_CACHE,
    VOLUME_CACHE_DIR,
    BAR_INTERVAL_MINUTES,
    START_DATE,
    END_DATE,
)

logger = logging.getLogger(__name__)

T = DARK_THEME   # shorthand


# ---------------------------------------------------------------------------
# Data loading
# ---------------------------------------------------------------------------

def load_cached_data() -> tuple[pd.DataFrame, pd.DataFrame]:
    """Load pre-fetched holdings and volume data from local parquet cache."""
    holdings = pd.DataFrame()
    if HOLDINGS_CACHE.exists():
        holdings = pd.read_parquet(HOLDINGS_CACHE)
        logger.info("Holdings loaded: %d rows", len(holdings))
    else:
        logger.warning("No holdings cache found at %s", HOLDINGS_CACHE)

    volume_parts: list[pd.DataFrame] = []
    for f in sorted(Path(VOLUME_CACHE_DIR).rglob("*.parquet")):
        try:
            volume_parts.append(pd.read_parquet(f))
        except Exception as exc:
            logger.warning("Could not read %s: %s", f.name, exc)

    if not volume_parts:
        logger.warning("No volume cache files found in %s", VOLUME_CACHE_DIR)
        return holdings, pd.DataFrame()

    volume = pd.concat(volume_parts, ignore_index=True)
    volume["time"] = pd.to_datetime(volume["time"])
    volume["date"] = volume["time"].dt.date
    volume["time_bucket"] = volume["time"].dt.strftime("%H:%M")

    # Re-attach holdings metadata if it was not persisted in the volume files
    if "country" not in volume.columns and not holdings.empty:
        meta = holdings[
            ["holding_ticker", "holding_name", "etf_ticker", "country", "weight_pct"]
        ].drop_duplicates(subset=["holding_ticker"])
        volume = volume.merge(
            meta, left_on="security", right_on="holding_ticker", how="left"
        )

    if "country" in volume.columns:
        volume["country"].fillna("Unknown", inplace=True)

    logger.info("Volume loaded: %d rows", len(volume))
    return holdings, volume


# ---------------------------------------------------------------------------
# Chart builders
# ---------------------------------------------------------------------------

def _layout_defaults(title: str = "", height: int | None = None) -> dict:
    base = dict(
        title       = dict(text=title, font=dict(color=T["text"], size=14)),
        paper_bgcolor = T["card_bg"],
        plot_bgcolor  = T["plot_bg"],
        font          = dict(color=T["text"]),
        margin        = dict(t=50, l=60, r=20, b=60),
        showlegend    = True,
        legend        = dict(
            bgcolor     = T["card_bg"],
            bordercolor = T["card_border"],
            borderwidth = 1,
        ),
    )
    if height:
        base["height"] = height
    return base


def fig_holdings_treemap(holdings: pd.DataFrame, etf: str) -> go.Figure:
    """Treemap of top-50 holdings coloured by weight."""
    df = holdings[holdings["etf_ticker"] == etf].nlargest(50, "weight_pct").copy()
    country = ETF_UNIVERSE.get(etf, "")
    color   = COUNTRY_COLORS.get(country, "#4c9be8")

    if df.empty:
        return go.Figure(layout=go.Layout(**_layout_defaults(f"{etf} — no data")))

    fig = px.treemap(
        df,
        path   = ["holding_name"],
        values = "weight_pct",
        color  = "weight_pct",
        color_continuous_scale = [[0, T["card_bg"]], [1, color]],
        custom_data = ["holding_ticker", "weight_pct"],
    )
    fig.update_traces(
        hovertemplate=(
            "<b>%{label}</b><br>"
            "Ticker: %{customdata[0]}<br>"
            "Weight: %{customdata[1]:.2f}%<extra></extra>"
        ),
        texttemplate = "%{label}<br>%{customdata[1]:.2f}%",
        textfont_size = 11,
    )
    fig.update_layout(
        **_layout_defaults(height=360),
        coloraxis_showscale = False,
        margin = dict(t=10, l=5, r=5, b=5),
    )
    return fig


def fig_intraday_profile(volume: pd.DataFrame, country: str) -> go.Figure:
    """
    Bar chart: average PX_VOLUME per 20-min bucket for one country.
    Aggregates across all constituents and the full date range.
    """
    df = volume[volume["country"] == country] if "country" in volume.columns else pd.DataFrame()

    if df.empty:
        return go.Figure(layout=go.Layout(**_layout_defaults(f"{country} — no data")))

    profile = (
        df.groupby("time_bucket")["volume"]
        .mean()
        .reset_index()
        .sort_values("time_bucket")
    )

    color = COUNTRY_COLORS.get(country, "#4c9be8")
    fig   = go.Figure()
    fig.add_trace(go.Bar(
        x         = profile["time_bucket"],
        y         = profile["volume"],
        marker_color = color,
        name      = country,
        hovertemplate = "<b>%{x}</b><br>Avg Volume: %{y:,.0f}<extra></extra>",
    ))
    layout = _layout_defaults(
        title  = f"{country} — Average Intraday Volume Profile ({BAR_INTERVAL_MINUTES}-min bars, UTC)",
        height = 350,
    )
    layout.update(
        xaxis = dict(title="Time of Day (UTC)", tickangle=-45, gridcolor=T["grid"]),
        yaxis = dict(title="Avg PX_VOLUME",     gridcolor=T["grid"]),
        showlegend = False,
    )
    fig.update_layout(**layout)
    return fig


def fig_volume_heatmap(volume: pd.DataFrame, country: str) -> go.Figure:
    """
    Heatmap: trading date (Y) × 20-min bucket (X), intensity = total volume.
    """
    df = volume[volume["country"] == country] if "country" in volume.columns else pd.DataFrame()

    if df.empty:
        return go.Figure(layout=go.Layout(**_layout_defaults(f"{country} — no data")))

    pivot = (
        df.groupby(["date", "time_bucket"])["volume"]
        .sum()
        .reset_index()
        .pivot(index="date", columns="time_bucket", values="volume")
        .fillna(0)
    )
    # Sort columns (time buckets) chronologically
    pivot = pivot.reindex(sorted(pivot.columns), axis=1)

    color = COUNTRY_COLORS.get(country, "#4c9be8")
    colorscale = [[0, T["card_bg"]], [0.5, color], [1.0, "#ffffff"]]

    fig = go.Figure(go.Heatmap(
        z              = pivot.values,
        x              = pivot.columns.tolist(),
        y              = [str(d) for d in pivot.index],
        colorscale     = colorscale,
        hovertemplate  = "Date: %{y}<br>Time: %{x}<br>Volume: %{z:,.0f}<extra></extra>",
        colorbar       = dict(
            title      = "Volume",
            tickfont   = dict(color=T["text"]),
            titlefont  = dict(color=T["text"]),
        ),
    ))
    layout = _layout_defaults(
        title  = f"{country} — Volume Heatmap: Date × 20-min Bucket (UTC)",
        height = 620,
    )
    layout.update(
        xaxis = dict(title="Time of Day (UTC)", tickangle=-45),
        yaxis = dict(title="Date", autorange="reversed"),
        margin = dict(t=50, l=110, r=20, b=80),
    )
    fig.update_layout(**layout)
    return fig


def fig_daily_volume_trend(volume: pd.DataFrame) -> go.Figure:
    """Line chart: total daily PX_VOLUME per country over the full period."""
    if volume.empty or "country" not in volume.columns:
        return go.Figure(layout=go.Layout(**_layout_defaults("No volume data")))

    daily = (
        volume.groupby(["date", "country"])["volume"]
        .sum()
        .reset_index()
    )
    daily["date"] = pd.to_datetime(daily["date"])

    fig = go.Figure()
    for country, color in COUNTRY_COLORS.items():
        cdf = daily[daily["country"] == country].sort_values("date")
        if cdf.empty:
            continue
        fig.add_trace(go.Scatter(
            x    = cdf["date"],
            y    = cdf["volume"],
            name = country,
            mode = "lines",
            line = dict(color=color, width=1.5),
            hovertemplate = (
                f"<b>{country}</b><br>%{{x|%Y-%m-%d}}<br>"
                "Volume: %{y:,.0f}<extra></extra>"
            ),
        ))

    layout = _layout_defaults(
        title  = f"Total Daily PX_VOLUME by Country  ({START_DATE} – {END_DATE})",
        height = 380,
    )
    layout.update(
        xaxis = dict(title="Date",        gridcolor=T["grid"]),
        yaxis = dict(title="Total Volume", gridcolor=T["grid"]),
    )
    fig.update_layout(**layout)
    return fig


def fig_volume_box(volume: pd.DataFrame) -> go.Figure:
    """Box plot: daily total volume distribution per country."""
    if volume.empty or "country" not in volume.columns:
        return go.Figure(layout=go.Layout(**_layout_defaults("No volume data")))

    daily = (
        volume.groupby(["date", "country"])["volume"]
        .sum()
        .reset_index()
    )

    fig = go.Figure()
    for country, color in COUNTRY_COLORS.items():
        cdf = daily[daily["country"] == country]
        if cdf.empty:
            continue
        fig.add_trace(go.Box(
            y       = cdf["volume"],
            name    = country,
            marker_color = color,
            boxmean = True,
            hovertemplate = (
                f"<b>{country}</b><br>Volume: %{{y:,.0f}}<extra></extra>"
            ),
        ))

    layout = _layout_defaults(
        title  = "Daily Volume Distribution",
        height = 380,
    )
    layout.update(
        yaxis = dict(title="Total Daily Volume", gridcolor=T["grid"]),
        xaxis = dict(gridcolor=T["grid"]),
        showlegend = False,
    )
    fig.update_layout(**layout)
    return fig


# ---------------------------------------------------------------------------
# Helper widgets
# ---------------------------------------------------------------------------

def _card(children, border_color: str = T["card_border"], class_name: str = "") -> dbc.Card:
    return dbc.Card(
        dbc.CardBody(children),
        style     = {"backgroundColor": T["card_bg"], "border": f"1px solid {border_color}"},
        className = class_name,
    )


def _empty_notice(msg: str) -> html.Div:
    return _card(html.P(
        msg,
        style={"color": T["muted"], "textAlign": "center", "padding": "40px 0", "margin": 0},
    ))


def _country_badge(country: str, etf: str) -> html.Div:
    color = COUNTRY_COLORS[country]
    return html.Div([
        html.Span(country, style={"color": color, "fontWeight": "700", "fontSize": "0.85rem", "display": "block"}),
        html.Span(etf,     style={"color": T["muted"], "fontSize": "0.75rem"}),
    ], style={
        "border":          f"1px solid {color}",
        "borderRadius":    "6px",
        "padding":         "6px 16px",
        "textAlign":       "center",
        "backgroundColor": T["card_bg"],
    })


def _tab_style() -> dict:
    return {"color": T["muted"], "backgroundColor": T["card_bg"], "border": "none"}


def _holdings_table(df: pd.DataFrame) -> html.Table:
    if df.empty:
        return html.P("No data", style={"color": T["muted"]})

    header = html.Thead(html.Tr([
        html.Th("Name",   style={"color": T["muted"], "padding": "4px 8px", "fontWeight": "400"}),
        html.Th("Ticker", style={"color": T["muted"], "padding": "4px 8px", "fontWeight": "400"}),
        html.Th("Weight", style={"color": T["muted"], "padding": "4px 8px", "fontWeight": "400", "textAlign": "right"}),
    ]))
    rows = []
    for _, row in df.iterrows():
        name   = str(row.get("holding_name",   ""))[:32]
        ticker = str(row.get("holding_ticker", ""))
        weight = row.get("weight_pct", 0)
        rows.append(html.Tr([
            html.Td(name,              style={"color": T["text"],  "padding": "3px 8px"}),
            html.Td(ticker,            style={"color": T["muted"], "padding": "3px 8px", "fontSize": "0.8rem"}),
            html.Td(f"{weight:.2f}%",  style={"color": "#4c9be8", "padding": "3px 8px", "textAlign": "right"}),
        ]))

    return html.Table(
        [header, html.Tbody(rows)],
        style={"width": "100%", "fontSize": "0.85rem", "borderCollapse": "collapse"},
    )


# ---------------------------------------------------------------------------
# Tab content renderers
# ---------------------------------------------------------------------------

def _tab_holdings(holdings: pd.DataFrame) -> html.Div:
    if holdings.empty:
        return _empty_notice("No holdings data. Run:  python run_pipeline.py")

    cols = []
    for etf, country in ETF_UNIVERSE.items():
        df  = holdings[holdings["etf_ticker"] == etf]
        top = df.nlargest(10, "weight_pct")
        color = COUNTRY_COLORS[country]

        cols.append(dbc.Col([
            dbc.Card([
                dbc.CardHeader(
                    html.H6(
                        f"{etf}  ·  {country}",
                        style={"color": color, "margin": 0, "fontWeight": "700"},
                    ),
                    style={"backgroundColor": T["card_border"], "padding": "10px 16px"},
                ),
                dbc.CardBody([
                    dcc.Graph(
                        figure  = fig_holdings_treemap(holdings, etf),
                        config  = {"displayModeBar": False},
                        style   = {"height": "360px"},
                    ),
                    html.Hr(style={"borderColor": T["card_border"], "margin": "8px 0"}),
                    html.P("Top 10 constituents", style={"color": T["muted"], "fontSize": "0.8rem", "marginBottom": "6px"}),
                    _holdings_table(top),
                ]),
            ], style={"backgroundColor": T["card_bg"], "border": f"1px solid {color}"}),
        ], md=4))

    return html.Div(dbc.Row(cols, className="g-3"))


def _tab_profile(volume: pd.DataFrame) -> html.Div:
    if volume.empty or "country" not in volume.columns:
        return _empty_notice("No volume data. Run:  python run_pipeline.py")

    cols = []
    for country, color in COUNTRY_COLORS.items():
        cols.append(dbc.Col([
            _card(
                dcc.Graph(
                    figure = fig_intraday_profile(volume, country),
                    config = {"displayModeBar": False},
                ),
                border_color = color,
            )
        ], md=4))

    return html.Div(dbc.Row(cols, className="g-3"))


def _tab_heatmap(volume: pd.DataFrame) -> html.Div:
    if volume.empty or "country" not in volume.columns:
        return _empty_notice("No volume data. Run:  python run_pipeline.py")

    rows = []
    for country, color in COUNTRY_COLORS.items():
        rows.append(dbc.Row([
            dbc.Col(
                _card(
                    dcc.Graph(
                        figure = fig_volume_heatmap(volume, country),
                        config = {"displayModeBar": False},
                    ),
                    border_color = color,
                ),
                md=12,
            )
        ], className="mb-4"))

    return html.Div(rows)


def _tab_trends(volume: pd.DataFrame) -> html.Div:
    if volume.empty or "country" not in volume.columns:
        return _empty_notice("No volume data. Run:  python run_pipeline.py")

    return html.Div(dbc.Row([
        dbc.Col(
            _card(dcc.Graph(
                figure = fig_daily_volume_trend(volume),
                config = {"displayModeBar": False},
            )),
            md=8,
        ),
        dbc.Col(
            _card(dcc.Graph(
                figure = fig_volume_box(volume),
                config = {"displayModeBar": False},
            )),
            md=4,
        ),
    ], className="g-3"))


# ---------------------------------------------------------------------------
# App builder
# ---------------------------------------------------------------------------

def build_app(holdings: pd.DataFrame, volume: pd.DataFrame) -> dash.Dash:
    app = dash.Dash(
        __name__,
        external_stylesheets = [dbc.themes.SLATE],
        title                = "LATAM ETF Liquidity Dashboard",
        meta_tags            = [{"name": "viewport", "content": "width=device-width, initial-scale=1"}],
        suppress_callback_exceptions = True,
    )

    # Pre-render tab content (data is static after load)
    tab_content = {
        "tab-holdings": _tab_holdings(holdings),
        "tab-profile":  _tab_profile(volume),
        "tab-heatmap":  _tab_heatmap(volume),
        "tab-trends":   _tab_trends(volume),
    }

    app.layout = dbc.Container(
        fluid    = True,
        style    = {"backgroundColor": T["bg"], "minHeight": "100vh", "padding": "20px 28px"},
        children = [

            # ── Header ────────────────────────────────────────────────────
            dbc.Row([
                dbc.Col([
                    html.H2(
                        "LATAM ETF Liquidity Dashboard",
                        style={"color": T["text"], "fontWeight": "700", "margin": "0 0 4px"},
                    ),
                    html.P(
                        f"Intraday PX_VOLUME · {BAR_INTERVAL_MINUTES}-min bars · "
                        f"{START_DATE} – {END_DATE}  |  Source: Bloomberg",
                        style={"color": T["muted"], "fontSize": "0.88rem", "margin": 0},
                    ),
                ], md=7, style={"paddingBottom": "12px"}),

                dbc.Col([
                    html.Div(
                        [_country_badge(country, etf) for etf, country in ETF_UNIVERSE.items()],
                        style={
                            "display":        "flex",
                            "gap":            "10px",
                            "justifyContent": "flex-end",
                            "paddingTop":     "8px",
                        },
                    )
                ], md=5),
            ], className="mb-3"),

            html.Hr(style={"borderColor": T["card_border"], "marginBottom": "18px"}),

            # ── Navigation tabs ───────────────────────────────────────────
            dbc.Tabs(
                id           = "main-tabs",
                active_tab   = "tab-holdings",
                style        = {"borderBottom": f"1px solid {T['card_border']}"},
                children     = [
                    dbc.Tab(label="Holdings",         tab_id="tab-holdings", tab_style=_tab_style()),
                    dbc.Tab(label="Intraday Profile", tab_id="tab-profile",  tab_style=_tab_style()),
                    dbc.Tab(label="Volume Heatmap",   tab_id="tab-heatmap",  tab_style=_tab_style()),
                    dbc.Tab(label="Volume Trends",    tab_id="tab-trends",   tab_style=_tab_style()),
                ],
            ),

            html.Div(id="tab-content", style={"paddingTop": "20px"}),
        ],
    )

    @app.callback(Output("tab-content", "children"), Input("main-tabs", "active_tab"))
    def render_tab(active_tab: str):
        return tab_content.get(active_tab, html.Div("Unknown tab"))

    return app


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    logging.basicConfig(
        level  = logging.INFO,
        format = "%(levelname)-8s %(name)s  %(message)s",
    )

    holdings, volume = load_cached_data()

    if holdings.empty and volume.empty:
        logger.warning(
            "\n"
            "No cached data found.  Fetch data first:\n"
            "  python run_pipeline.py\n\n"
            "The dashboard will still launch but tabs will show empty notices.\n"
        )

    app = build_app(holdings, volume)
    logger.info("Dashboard running at http://localhost:8050")
    app.run(debug=False, host="0.0.0.0", port=8050)
