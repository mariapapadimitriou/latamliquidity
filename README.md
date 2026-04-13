# LATAM ETF Liquidity Dashboard

Interactive Plotly Dash dashboard for intraday liquidity analysis of Mexico, Chile, and Brazil equity markets using Bloomberg data.

## Overview

The pipeline has two stages:

| Stage | API | What it does |
|-------|-----|--------------|
| 1 | **BQL** `fund_holdings()` | Fetches the constituent holdings of **EWW**, **ECH**, and **EWZ** |
| 2 | **BDH** `xbbg.blp.bdib()` | Fetches 20-min intraday `PX_VOLUME` bars for every constituent, March 2025 – March 2026 |

Data is cached locally as Parquet files so Bloomberg is only queried once.

## Project structure

```
latamliquidity/
├── config.py            # ETF universe, date range, colours, cache paths
├── bloomberg_client.py  # BQL wrapper + blpapi IntradayBarRequest wrapper
├── pipeline.py          # Orchestrates fetch → cache; chunked date splitting
├── run_pipeline.py      # CLI entry point (run this first)
├── dashboard.py         # Plotly Dash app (run this to view)
├── requirements.txt
└── cache/               # Created automatically
    ├── holdings.parquet
    └── volume/
        └── <ticker>.parquet
```

## Requirements

Standard packages (install from PyPI):
```
pip install xbbg pandas numpy pyarrow plotly dash dash-bootstrap-components tqdm python-dateutil
```

Bloomberg packages (require Bloomberg terminal / B-PIPE):
```
# blpapi is a dependency of xbbg; install from Bloomberg SDK if not auto-resolved:
pip install --index-url https://bcms.bloomberg.com/pip/simple blpapi
# bql is pre-installed in Bloomberg-connected Python environments
```

## Usage

### 1  Fetch data from Bloomberg

```bash
# First-time fetch (Bloomberg terminal must be running)
python run_pipeline.py

# Force full re-fetch, ignoring cached files
python run_pipeline.py --refresh

# Fetch holdings only (skip the large intraday volume download)
python run_pipeline.py --holdings-only
```

### 2  Launch the dashboard

```bash
python dashboard.py
# Open http://localhost:8050
```

## Dashboard tabs

| Tab | Description |
|-----|-------------|
| **Holdings** | Treemap + top-10 table for EWW (Mexico), ECH (Chile), EWZ (Brazil) |
| **Intraday Profile** | Average PX_VOLUME per 20-min bucket for each country |
| **Volume Heatmap** | Date × time-bucket heatmap — spot intraday seasonality at a glance |
| **Volume Trends** | Daily total volume trend line + distribution box plot |

## ETFs

| ETF | Country | Exchange |
|-----|---------|----------|
| EWW US Equity | Mexico | NYSE Arca |
| ECH US Equity | Chile  | NYSE Arca |
| EWZ US Equity | Brazil | NYSE Arca |

## Notes

- `xbbg.blp.bdib()` returns bars in **UTC**.  All time axes in the dashboard are UTC.
- `bdib()` accepts one trading day per call; the pipeline iterates over business days internally and concatenates the results.
- Each constituent's volume data is cached in a separate Parquet file under `cache/volume/`.  Re-running `run_pipeline.py` without `--refresh` skips any already-cached tickers.
