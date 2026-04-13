"""
config.py
Central configuration for the LATAM ETF Liquidity Dashboard.
"""

from datetime import date
from pathlib import Path

# ---------------------------------------------------------------------------
# ETF universe
# ---------------------------------------------------------------------------
ETF_UNIVERSE: dict[str, str] = {
    "EWW US Equity": "Mexico",
    "ECH US Equity": "Chile",
    "EWZ US Equity": "Brazil",
}

# ---------------------------------------------------------------------------
# Data fetch parameters
# ---------------------------------------------------------------------------
START_DATE = date(2025, 3, 1)
END_DATE   = date(2026, 3, 31)

# Bloomberg IntradayBarRequest: bar size in minutes
BAR_INTERVAL_MINUTES = 20

# Bloomberg limits intraday requests to ~140 calendar days per call.
# We chunk the full year-long range into segments of this size.
INTRADAY_CHUNK_DAYS = 130

# ---------------------------------------------------------------------------
# Cache layout  (created automatically by the pipeline)
# ---------------------------------------------------------------------------
CACHE_DIR        = Path("cache")
HOLDINGS_CACHE   = CACHE_DIR / "holdings.parquet"
VOLUME_CACHE_DIR = CACHE_DIR / "volume"

# ---------------------------------------------------------------------------
# Visualisation colours
# ---------------------------------------------------------------------------
COUNTRY_COLORS: dict[str, str] = {
    "Mexico": "#006847",   # green from Mexican flag
    "Chile":  "#D52B1E",   # red from Chilean flag
    "Brazil": "#009C3B",   # green from Brazilian flag
}

COUNTRY_ACCENT_COLORS: dict[str, str] = {
    "Mexico": "#CE1126",
    "Chile":  "#003087",
    "Brazil": "#FFDF00",
}

DARK_THEME = {
    "bg":          "#1a1a2e",
    "card_bg":     "#16213e",
    "card_border": "#0f3460",
    "plot_bg":     "#0f3460",
    "text":        "#e0e0e0",
    "muted":       "#a0a0a0",
    "grid":        "#1a3a5c",
}
