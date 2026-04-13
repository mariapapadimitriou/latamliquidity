"""
bloomberg_client.py
Thin wrappers around Bloomberg's two Python interfaces:

  BQL  (bql library)   — ETF holdings via fund_holdings()
  BDH  (xbbg library)  — intraday bars via xbbg.blp.bdib(), which wraps
                         Bloomberg's IntradayBarRequest with a clean Python API

The client is usable as a context manager:

    with BloombergClient() as bbg:
        holdings = bbg.get_etf_holdings(["EWW US Equity", ...])
        bars     = bbg.get_intraday_bars("AMXL MM Equity", ...)
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Optional

import pandas as pd

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Optional imports — graceful degradation when Bloomberg is unavailable
# ---------------------------------------------------------------------------
try:
    import bql as _bql_mod  # noqa: F401
    _HAS_BQL = True
except ImportError:
    _HAS_BQL = False
    logger.warning("bql not found — Bloomberg terminal / B-PIPE connection required.")

try:
    from xbbg import blp as _xblp  # noqa: F401
    _HAS_XBBG = True
except ImportError:
    _HAS_XBBG = False
    logger.warning("xbbg not found — install with: pip install xbbg")


# ---------------------------------------------------------------------------
# BloombergClient
# ---------------------------------------------------------------------------

class BloombergClient:
    """
    Unified Bloomberg API client.

    BQL (bql.Service) is used for cross-sectional queries (holdings).
    xbbg (blp.bdib) is used for intraday time-series; it manages its own
    Bloomberg connection so no manual session setup is required.
    """

    def __init__(self) -> None:
        self._bql_svc: Optional[object] = None

    # ------------------------------------------------------------------
    # Session management
    # ------------------------------------------------------------------

    def connect(self) -> "BloombergClient":
        """Initialise the BQL service. xbbg handles its own connection."""
        if not _HAS_BQL:
            raise RuntimeError(
                "bql is not installed.  It is available inside Bloomberg-connected "
                "Python environments (Bloomberg Terminal or B-PIPE)."
            )
        import bql
        self._bql_svc = bql.Service()
        logger.info("BQL service connected")
        return self

    def disconnect(self) -> None:
        """No-op: xbbg and bql each manage their own connections."""
        pass

    def __enter__(self) -> "BloombergClient":
        return self.connect()

    def __exit__(self, *_) -> None:
        self.disconnect()

    # ------------------------------------------------------------------
    # BQL — ETF holdings
    # ------------------------------------------------------------------

    def get_etf_holdings(self, etf_tickers: list[str]) -> pd.DataFrame:
        """
        Fetch ETF constituent holdings via BQL ``fund_holdings()``.

        BQL query issued:

            get(
                fund_holdings().ticker,
                fund_holdings().name,
                fund_holdings().weight
            )
            for(['EWW US Equity', 'ECH US Equity', 'EWZ US Equity'])

        Returns
        -------
        pd.DataFrame
            Columns: etf_ticker | holding_ticker | holding_name | weight_pct
        """
        if not _HAS_BQL or self._bql_svc is None:
            raise RuntimeError("BQL service is not available")

        import bql

        etf_list = "[" + ", ".join(f"'{t}'" for t in etf_tickers) + "]"
        query = f"""
            get(
                fund_holdings().ticker,
                fund_holdings().name,
                fund_holdings().weight
            )
            for({etf_list})
        """

        logger.info("Executing BQL holdings query for %s", etf_tickers)
        response = self._bql_svc.execute(query)

        # bql.combined_df() flattens the multi-field response; the index
        # carries the ETF ticker (ID column).
        try:
            df = bql.combined_df(response)
            df = df.reset_index()
        except Exception as exc:
            logger.warning("combined_df failed (%s); falling back to manual parse", exc)
            frames = []
            for item in response:
                try:
                    frames.append(item.df().reset_index())
                except Exception:
                    pass
            if not frames:
                return _empty_holdings()
            df = frames[0]
            for other in frames[1:]:
                merge_keys = [c for c in ["ID", "DATE"] if c in df.columns and c in other.columns]
                df = (
                    df.merge(other, on=merge_keys, how="outer")
                    if merge_keys
                    else pd.concat([df, other], axis=1)
                )

        df = _normalise_columns(df)

        # Map recognised BQL column name variants to canonical names.
        col_map = {
            "id":                      "etf_ticker",
            "fund_holdings__ticker":   "holding_ticker",
            "fund_holdings_ticker":    "holding_ticker",
            "ticker":                  "holding_ticker",
            "fund_holdings__name":     "holding_name",
            "fund_holdings_name":      "holding_name",
            "name":                    "holding_name",
            "fund_holdings__weight":   "weight_pct",
            "fund_holdings_weight":    "weight_pct",
            "weight":                  "weight_pct",
        }
        df.rename(columns={k: v for k, v in col_map.items() if k in df.columns}, inplace=True)

        for col in ("etf_ticker", "holding_ticker", "holding_name", "weight_pct"):
            if col not in df.columns:
                df[col] = pd.NA

        # Normalise weight to percentage (Bloomberg may return decimal fractions)
        w = pd.to_numeric(df["weight_pct"], errors="coerce")
        df["weight_pct"] = ((w * 100) if w.dropna().max() <= 1.05 else w).round(4)

        df.dropna(subset=["holding_ticker"], inplace=True)
        df.reset_index(drop=True, inplace=True)

        logger.info("BQL holdings: %d rows returned", len(df))
        return df[["etf_ticker", "holding_ticker", "holding_name", "weight_pct"]].copy()

    # ------------------------------------------------------------------
    # BDH — intraday bars via xbbg.blp.bdib()
    # ------------------------------------------------------------------

    def get_intraday_bars(
        self,
        security: str,
        start_dt: datetime,
        end_dt: datetime,
        interval: int = 20,
        event_type: str = "TRADE",
    ) -> pd.DataFrame:
        """
        Fetch intraday OHLCV bars using ``xbbg.blp.bdib()``.

        ``bdib`` wraps Bloomberg's IntradayBarRequest and accepts one
        trading day per call, so this method iterates over business days
        in [start_dt, end_dt] and concatenates the results.

        Bloomberg returns bar timestamps in UTC.

        Parameters
        ----------
        security   : Bloomberg identifier, e.g. 'AMXL MM Equity'
        start_dt   : start of the requested window
        end_dt     : end of the requested window
        interval   : bar width in minutes (default 20)
        event_type : Bloomberg event type — 'TRADE', 'BID', 'ASK', etc.

        Returns
        -------
        pd.DataFrame
            Columns: time | open | high | low | close | volume | num_events | security
        """
        if not _HAS_XBBG:
            raise RuntimeError(
                "xbbg is not installed.  Install it with: pip install xbbg"
            )

        from xbbg import blp

        business_days = pd.bdate_range(start_dt.date(), end_dt.date())
        frames: list[pd.DataFrame] = []

        for day in business_days:
            try:
                df = blp.bdib(
                    ticker   = security,
                    dt       = day,
                    typ      = event_type,
                    interval = interval,
                )
                if df is not None and not df.empty:
                    frames.append(df)
            except Exception as exc:
                logger.warning("bdib error — %s on %s: %s", security, day.date(), exc)

        if not frames:
            logger.warning(
                "No intraday data for %s  [%s → %s]",
                security, start_dt.date(), end_dt.date(),
            )
            return _empty_bars(security)

        result = pd.concat(frames)

        # xbbg returns a DatetimeIndex; promote it to a regular column
        result.index.name = "time"
        result = result.reset_index()

        # Normalise column names (xbbg may use camelCase for numEvents)
        result.columns = result.columns.str.lower()
        result.rename(columns={"numevents": "num_events"}, inplace=True, errors="ignore")

        result["time"]     = pd.to_datetime(result["time"])
        result["security"] = security

        return result


# ---------------------------------------------------------------------------
# Private helpers
# ---------------------------------------------------------------------------

def _normalise_columns(df: pd.DataFrame) -> pd.DataFrame:
    """Lower-case column names and replace punctuation with underscores."""
    df.columns = (
        df.columns
        .str.lower()
        .str.replace(r"[().\s]+", "_", regex=True)
        .str.strip("_")
    )
    return df


def _empty_holdings() -> pd.DataFrame:
    return pd.DataFrame(
        columns=["etf_ticker", "holding_ticker", "holding_name", "weight_pct"]
    )


def _empty_bars(security: str) -> pd.DataFrame:
    df = pd.DataFrame(
        columns=["time", "open", "high", "low", "close", "volume", "num_events", "security"]
    )
    df["security"] = security
    return df
