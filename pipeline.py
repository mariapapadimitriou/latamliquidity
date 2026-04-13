"""
pipeline.py
LATAM ETF Liquidity data pipeline.

Step 1 — BQL holdings
    Query Bloomberg BQL for the constituents of EWW, ECH, EWZ.
    Result cached to  cache/holdings.parquet.

Step 2 — BDH intraday volume  (xbbg.blp.bdib, one call per day)
    For every constituent, fetch 20-minute PX_VOLUME bars for each
    business day from 2025-03-01 to 2026-03-31.

    Cache layout — one parquet file per security per trading day:

        cache/volume/<ticker>/2025-03-03.parquet
        cache/volume/<ticker>/2025-03-04.parquet
        ...

    Before calling Bloomberg, the pipeline checks which dates are
    already on disk for each security and only fetches the missing ones.
    Empty parquet files are written for days with no data so they are
    never re-requested.

Usage:

    from bloomberg_client import BloombergClient
    from pipeline import LiquidityPipeline

    with BloombergClient() as bbg:
        pipe = LiquidityPipeline(client=bbg)
        holdings, volume = pipe.run()
"""

from __future__ import annotations

import logging
from datetime import date
from pathlib import Path
from typing import Optional

import pandas as pd
from tqdm import tqdm

from bloomberg_client import BloombergClient
from config import (
    ETF_UNIVERSE,
    START_DATE, END_DATE,
    BAR_INTERVAL_MINUTES,
    CACHE_DIR,
    HOLDINGS_CACHE,
    VOLUME_CACHE_DIR,
)

logger = logging.getLogger(__name__)

# All business days in the target window (computed once at import time)
_BUSINESS_DAYS: list[date] = [
    d.date() for d in pd.bdate_range(START_DATE, END_DATE)
]


class LiquidityPipeline:
    """
    Orchestrates BQL holdings fetch and BDH intraday volume fetch.

    Parameters
    ----------
    client : BloombergClient
        An already-connected BloombergClient.  If None, a new one is
        created but the caller must call ``.connect()`` before running.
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

        Reads from cache unless ``force_refresh=True``.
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
    # Step 2 — Intraday volume via xbbg BDH (bdib), per-day cache
    # ------------------------------------------------------------------

    def _day_cache_path(self, ticker: str, dt: date) -> Path:
        """
        Return the parquet path for one security on one date.

        Layout:  cache/volume/<safe_ticker>/<YYYY-MM-DD>.parquet
        """
        safe = ticker.replace(" ", "_").replace("/", "-").replace("\\", "-")
        return Path(VOLUME_CACHE_DIR) / safe / f"{dt}.parquet"

    def _cached_dates(self, ticker: str) -> set[date]:
        """Return the set of dates already stored on disk for ``ticker``."""
        safe = ticker.replace(" ", "_").replace("/", "-").replace("\\", "-")
        ticker_dir = Path(VOLUME_CACHE_DIR) / safe
        if not ticker_dir.exists():
            return set()
        return {
            date.fromisoformat(p.stem)
            for p in ticker_dir.glob("*.parquet")
        }

    def load_volume_for_security(
        self, ticker: str, force_refresh: bool = False
    ) -> pd.DataFrame:
        """
        Return intraday 20-min bars for ``ticker`` across the full date range.

        For each business day in the window:
          - If a cache file already exists → read from disk (no Bloomberg call).
          - If missing (or force_refresh) → call Bloomberg bdib, write to disk.

        An empty parquet file is written for days with no data so they are
        never re-fetched on subsequent runs.
        """
        cached = set() if force_refresh else self._cached_dates(ticker)
        missing = [d for d in _BUSINESS_DAYS if d not in cached]

        if missing:
            logger.debug("%s: %d days cached, %d to fetch", ticker, len(cached), len(missing))

        # Fetch only what Bloomberg hasn't seen yet
        for dt in missing:
            cache_path = self._day_cache_path(ticker, dt)
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            try:
                df = self.client.get_intraday_bars(
                    security   = ticker,
                    dt         = dt,
                    interval   = BAR_INTERVAL_MINUTES,
                    event_type = "TRADE",
                )
            except Exception as exc:
                logger.error("bdib failed — %s on %s: %s", ticker, dt, exc)
                df = pd.DataFrame()   # don't cache; will retry next run

            # Always write (even empty) so this date is not re-requested
            df.to_parquet(cache_path, index=False)

        # Read all cached days and concatenate
        frames: list[pd.DataFrame] = []
        for dt in _BUSINESS_DAYS:
            cache_path = self._day_cache_path(ticker, dt)
            if cache_path.exists():
                day_df = pd.read_parquet(cache_path)
                if not day_df.empty:
                    frames.append(day_df)

        if not frames:
            return pd.DataFrame()

        result = pd.concat(frames, ignore_index=True)
        result.sort_values("time", inplace=True, ignore_index=True)
        return result

    def load_all_volumes(
        self,
        holdings: pd.DataFrame,
        force_refresh: bool = False,
    ) -> pd.DataFrame:
        """
        Fetch intraday volume for every unique ticker in ``holdings``.

        Only dates not yet on disk are pulled from Bloomberg.  The result
        is enriched with holdings metadata (parent ETF, country, weight).

        Returns
        -------
        pd.DataFrame
            Columns: time | open | high | low | close | volume | num_events
                     | security | holding_name | etf_ticker | country | weight_pct
                     | date | time_bucket
        """
        tickers = holdings["holding_ticker"].dropna().unique().tolist()
        logger.info("Loading intraday volume for %d securities...", len(tickers))

        frames: list[pd.DataFrame] = []
        for ticker in tqdm(tickers, desc="BDH (bdib)", unit="sec"):
            try:
                df = self.load_volume_for_security(ticker, force_refresh=force_refresh)
                if not df.empty:
                    frames.append(df)
            except Exception as exc:
                logger.error("Volume load failed for %s: %s", ticker, exc)

        if not frames:
            logger.warning("No volume data was fetched.")
            return pd.DataFrame()

        volume = pd.concat(frames, ignore_index=True)

        # Enrich with holdings metadata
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

        volume["time"]        = pd.to_datetime(volume["time"])
        volume["date"]        = volume["time"].dt.date
        volume["time_bucket"] = volume["time"].dt.strftime("%H:%M")

        volume.sort_values(["country", "security", "time"], inplace=True, ignore_index=True)
        return volume

    # ------------------------------------------------------------------
    # Cache inspection
    # ------------------------------------------------------------------

    def cache_coverage(self, holdings: pd.DataFrame) -> pd.DataFrame:
        """
        Return a summary DataFrame showing how many days are cached per security.

        Useful for checking data completeness before running the dashboard.

        Returns
        -------
        pd.DataFrame
            Columns: ticker | country | cached_days | total_days | pct_complete
        """
        total = len(_BUSINESS_DAYS)
        rows = []
        for _, row in holdings.drop_duplicates("holding_ticker").iterrows():
            ticker  = row["holding_ticker"]
            country = row.get("country", "")
            n_cached = len(self._cached_dates(ticker))
            rows.append({
                "ticker":       ticker,
                "country":      country,
                "cached_days":  n_cached,
                "total_days":   total,
                "pct_complete": round(100 * n_cached / total, 1) if total else 0.0,
            })
        return pd.DataFrame(rows).sort_values(["country", "ticker"]).reset_index(drop=True)

    # ------------------------------------------------------------------
    # Main entry point
    # ------------------------------------------------------------------

    def run(self, force_refresh: bool = False) -> tuple[pd.DataFrame, pd.DataFrame]:
        """
        Execute the full pipeline.

        Returns
        -------
        holdings : pd.DataFrame   — ETF constituents with weights
        volume   : pd.DataFrame   — 20-min bars for all constituents
        """
        holdings = self.load_holdings(force_refresh=force_refresh)
        volume   = self.load_all_volumes(holdings, force_refresh=force_refresh)
        logger.info(
            "Pipeline complete — %d holdings, %d volume rows",
            len(holdings), len(volume),
        )
        return holdings, volume
