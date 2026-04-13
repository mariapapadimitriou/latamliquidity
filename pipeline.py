"""
pipeline.py
LATAM ETF Liquidity data pipeline.

Step 1 — BQL holdings
    Query Bloomberg BQL for the constituents of EWW, ECH, EWZ.
    Result is cached to  cache/holdings.parquet.

Step 2 — BDH intraday volume  (IntradayBarRequest)
    For every constituent retrieved above, fetch 20-minute PX_VOLUME
    bars from 2025-03-01 to 2026-03-31.
    Bloomberg limits each IntradayBarRequest to ~130 calendar days, so
    the full range is automatically split into chunks.
    Each security's data is cached to  cache/volume/<ticker>.parquet.

Usage:

    from bloomberg_client import BloombergClient
    from pipeline import LiquidityPipeline

    with BloombergClient() as bbg:
        pipe = LiquidityPipeline(client=bbg)
        holdings, volume = pipe.run()
"""

from __future__ import annotations

import logging
from datetime import datetime, date, timedelta
from pathlib import Path
from typing import Optional

import pandas as pd
from tqdm import tqdm

from bloomberg_client import BloombergClient
from config import (
    ETF_UNIVERSE,
    START_DATE, END_DATE,
    BAR_INTERVAL_MINUTES,
    INTRADAY_CHUNK_DAYS,
    CACHE_DIR,
    HOLDINGS_CACHE,
    VOLUME_CACHE_DIR,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Date chunking helper
# ---------------------------------------------------------------------------

def _date_chunks(
    start: date, end: date, chunk_days: int = INTRADAY_CHUNK_DAYS
) -> list[tuple[date, date]]:
    """
    Split [start, end] into non-overlapping segments of at most
    ``chunk_days`` calendar days (Bloomberg IntradayBarRequest limit).
    """
    chunks = []
    cur = start
    while cur <= end:
        chunk_end = min(cur + timedelta(days=chunk_days - 1), end)
        chunks.append((cur, chunk_end))
        cur = chunk_end + timedelta(days=1)
    return chunks


# ---------------------------------------------------------------------------
# Pipeline
# ---------------------------------------------------------------------------

class LiquidityPipeline:
    """
    Orchestrates BQL holdings fetch and BDH intraday volume fetch.

    Parameters
    ----------
    client : BloombergClient
        An already-connected BloombergClient.  If None, a new one is
        created and the caller is responsible for connecting it.
    """

    def __init__(self, client: Optional[BloombergClient] = None) -> None:
        self.client = client or BloombergClient()
        CACHE_DIR.mkdir(exist_ok=True)
        Path(VOLUME_CACHE_DIR).mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------
    # Step 1 — Holdings via BQL
    # ------------------------------------------------------------------

    def load_holdings(self, force_refresh: bool = False) -> pd.DataFrame:
        """
        Return a DataFrame of ETF holdings.

        Columns
        -------
        etf_ticker | holding_ticker | holding_name | weight_pct | country

        If ``force_refresh`` is False and a cache file exists, the cache
        is returned without querying Bloomberg.
        """
        if not force_refresh and HOLDINGS_CACHE.exists():
            logger.info("Holdings loaded from cache: %s", HOLDINGS_CACHE)
            return pd.read_parquet(HOLDINGS_CACHE)

        etf_list = list(ETF_UNIVERSE.keys())
        logger.info("Fetching BQL holdings for: %s", etf_list)

        df = self.client.get_etf_holdings(etf_list)
        df["country"] = df["etf_ticker"].map(ETF_UNIVERSE)

        df.dropna(subset=["holding_ticker"], inplace=True)
        df.drop_duplicates(subset=["etf_ticker", "holding_ticker"], inplace=True)
        df.reset_index(drop=True, inplace=True)

        df.to_parquet(HOLDINGS_CACHE, index=False)
        logger.info("Holdings cached (%d rows) → %s", len(df), HOLDINGS_CACHE)
        return df

    # ------------------------------------------------------------------
    # Step 2 — Intraday volume via BDH (IntradayBarRequest)
    # ------------------------------------------------------------------

    def _cache_path(self, ticker: str) -> Path:
        safe_name = (
            ticker
            .replace(" ", "_")
            .replace("/", "-")
            .replace("\\", "-")
        )
        return Path(VOLUME_CACHE_DIR) / f"{safe_name}.parquet"

    def load_volume_for_security(
        self, ticker: str, force_refresh: bool = False
    ) -> pd.DataFrame:
        """
        Fetch intraday 20-minute PX_VOLUME bars for a single security
        over the full date range defined in config.py.

        Bloomberg's IntradayBarRequest only accepts one security at a
        time, so we loop per-ticker.  The full date range is split into
        ``INTRADAY_CHUNK_DAYS``-day chunks to respect Bloomberg limits.
        """
        cache_path = self._cache_path(ticker)

        if not force_refresh and cache_path.exists():
            return pd.read_parquet(cache_path)

        chunks = _date_chunks(START_DATE, END_DATE, INTRADAY_CHUNK_DAYS)
        frames: list[pd.DataFrame] = []

        for chunk_start, chunk_end in chunks:
            # Use full calendar-day window; Bloomberg returns bars within
            # actual exchange trading hours automatically.
            start_dt = datetime(chunk_start.year, chunk_start.month, chunk_start.day,  0,  0, 0)
            end_dt   = datetime(chunk_end.year,   chunk_end.month,   chunk_end.day,   23, 59, 59)

            try:
                chunk_df = self.client.get_intraday_bars(
                    security  = ticker,
                    start_dt  = start_dt,
                    end_dt    = end_dt,
                    interval  = BAR_INTERVAL_MINUTES,
                    event_type= "TRADE",
                )
                if not chunk_df.empty:
                    frames.append(chunk_df)
            except Exception as exc:
                logger.error(
                    "IntradayBarRequest failed for %s [%s–%s]: %s",
                    ticker, chunk_start, chunk_end, exc,
                )

        if not frames:
            return pd.DataFrame()

        df = pd.concat(frames, ignore_index=True)
        df.drop_duplicates(subset=["time", "security"], inplace=True)
        df.sort_values("time", inplace=True, ignore_index=True)

        df.to_parquet(cache_path, index=False)
        return df

    def load_all_volumes(
        self,
        holdings: pd.DataFrame,
        force_refresh: bool = False,
    ) -> pd.DataFrame:
        """
        Fetch intraday volume for every unique ticker in ``holdings``.

        After fetching, the volume DataFrame is enriched with holdings
        metadata (ETF parent, country, constituent weight).

        Returns
        -------
        pd.DataFrame
            Columns: time | open | high | low | close | volume | num_events
                     | security | holding_name | etf_ticker | country | weight_pct
                     | date | time_bucket
        """
        tickers = holdings["holding_ticker"].dropna().unique().tolist()
        logger.info("Fetching intraday volume for %d securities...", len(tickers))

        frames: list[pd.DataFrame] = []
        for ticker in tqdm(tickers, desc="BDH volume", unit="sec"):
            try:
                df = self.load_volume_for_security(ticker, force_refresh=force_refresh)
                if not df.empty:
                    frames.append(df)
            except Exception as exc:
                logger.error("Volume fetch failed for %s: %s", ticker, exc)

        if not frames:
            logger.warning("No volume data was fetched.")
            return pd.DataFrame()

        volume = pd.concat(frames, ignore_index=True)

        # ------------------------------------------------------------------
        # Enrich with holdings metadata
        # ------------------------------------------------------------------
        meta = (
            holdings[["holding_ticker", "holding_name", "etf_ticker", "country", "weight_pct"]]
            .drop_duplicates(subset=["holding_ticker"])
        )
        volume = volume.merge(
            meta,
            left_on  = "security",
            right_on = "holding_ticker",
            how      = "left",
        )

        # Derived time columns used by the dashboard
        volume["time"]        = pd.to_datetime(volume["time"])
        volume["date"]        = volume["time"].dt.date
        volume["time_bucket"] = volume["time"].dt.strftime("%H:%M")

        volume.sort_values(["country", "security", "time"], inplace=True, ignore_index=True)
        return volume

    # ------------------------------------------------------------------
    # Main entry point
    # ------------------------------------------------------------------

    def run(
        self, force_refresh: bool = False
    ) -> tuple[pd.DataFrame, pd.DataFrame]:
        """
        Execute the full pipeline.

        Returns
        -------
        holdings : pd.DataFrame
            ETF constituents with weights.
        volume   : pd.DataFrame
            Intraday 20-min bars for all constituents, Mar 2025 – Mar 2026.
        """
        holdings = self.load_holdings(force_refresh=force_refresh)
        volume   = self.load_all_volumes(holdings, force_refresh=force_refresh)
        logger.info(
            "Pipeline complete — %d holdings, %d volume rows",
            len(holdings), len(volume),
        )
        return holdings, volume
