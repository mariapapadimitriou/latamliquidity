"""
bloomberg_client.py
Thin wrappers around Bloomberg's two Python interfaces:

  BQL  (bql library)     — used for ETF holdings via fund_holdings()
  BDH  (blpapi library)  — IntradayBarRequest is the API-level equivalent of
                           intraday BDH; returns OHLCV bars at any interval.

The client is usable as a context manager:

    with BloombergClient() as bbg:
        holdings = bbg.get_etf_holdings(["EWW US Equity", ...])
        bars     = bbg.get_intraday_bars("AMXL MM Equity", ...)
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Optional

import pandas as pd

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Optional imports — graceful degradation when Bloomberg is unavailable
# ---------------------------------------------------------------------------
try:
    import blpapi          # noqa: F401
    _HAS_BLPAPI = True
except ImportError:
    _HAS_BLPAPI = False
    logger.warning("blpapi not found — Bloomberg terminal / B-PIPE connection required.")

try:
    import bql as _bql_mod  # noqa: F401
    _HAS_BQL = True
except ImportError:
    _HAS_BQL = False
    logger.warning("bql not found — Bloomberg terminal / B-PIPE connection required.")


# ---------------------------------------------------------------------------
# BloombergClient
# ---------------------------------------------------------------------------

class BloombergClient:
    """
    Unified Bloomberg API client.

    Parameters
    ----------
    host : str
        Bloomberg server host (default: localhost for Desktop API).
    port : int
        Bloomberg server port (default: 8194).
    """

    def __init__(self, host: str = "localhost", port: int = 8194) -> None:
        self.host = host
        self.port = port
        self._session: Optional[object]  = None
        self._ref_data_svc: Optional[object] = None
        self._bql_svc: Optional[object]  = None

    # ------------------------------------------------------------------
    # Session management
    # ------------------------------------------------------------------

    def connect(self) -> "BloombergClient":
        """Open the blpapi session and BQL service."""
        if not _HAS_BLPAPI:
            raise RuntimeError(
                "blpapi is not installed.  Install it from the Bloomberg SDK:\n"
                "  pip install --index-url https://bcms.bloomberg.com/pip/simple blpapi"
            )

        import blpapi  # local import after guard

        opts = blpapi.SessionOptions()
        opts.setServerHost(self.host)
        opts.setServerPort(self.port)

        self._session = blpapi.Session(opts)
        if not self._session.start():
            raise ConnectionError(
                f"Bloomberg session failed to start at {self.host}:{self.port}"
            )

        if not self._session.openService("//blp/refdata"):
            raise ConnectionError("Could not open Bloomberg //blp/refdata service")

        self._ref_data_svc = self._session.getService("//blp/refdata")
        logger.info("Bloomberg blpapi session established (%s:%s)", self.host, self.port)

        if _HAS_BQL:
            import bql
            self._bql_svc = bql.Service()
            logger.info("BQL service connected")

        return self

    def disconnect(self) -> None:
        """Stop the blpapi session."""
        if self._session is not None:
            self._session.stop()
            self._session = None
            logger.info("Bloomberg session stopped")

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

        Uses the BQL query:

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

        # ------------------------------------------------------------------
        # Parse response.  bql.combined_df() flattens the multi-field result
        # into a single DataFrame; the index contains the ETF ticker.
        # ------------------------------------------------------------------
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
            # Merge on the ID column (ETF ticker)
            df = frames[0]
            for other in frames[1:]:
                merge_keys = [c for c in ["ID", "DATE"] if c in df.columns and c in other.columns]
                df = df.merge(other, on=merge_keys, how="outer") if merge_keys else pd.concat([df, other], axis=1)

        df = _normalise_columns(df)

        # Bloomberg column names from the BQL fund_holdings() response vary
        # slightly by terminal version.  Map any recognised variant to our
        # canonical names.
        col_map = {
            # ID column (ETF parent ticker)
            "id":                         "etf_ticker",
            # holding ticker
            "fund_holdings__ticker":      "holding_ticker",
            "fund_holdings_ticker":       "holding_ticker",
            "ticker":                     "holding_ticker",
            # holding name
            "fund_holdings__name":        "holding_name",
            "fund_holdings_name":         "holding_name",
            "name":                       "holding_name",
            # weight (decimal or percent — normalised below)
            "fund_holdings__weight":      "weight_pct",
            "fund_holdings_weight":       "weight_pct",
            "weight":                     "weight_pct",
        }
        df.rename(columns={k: v for k, v in col_map.items() if k in df.columns}, inplace=True)

        for col in ("etf_ticker", "holding_ticker", "holding_name", "weight_pct"):
            if col not in df.columns:
                df[col] = pd.NA

        # Normalise weight to percentage (Bloomberg sometimes returns decimals)
        w = pd.to_numeric(df["weight_pct"], errors="coerce")
        if w.dropna().max() <= 1.05:        # looks like a decimal → multiply
            df["weight_pct"] = (w * 100).round(4)
        else:
            df["weight_pct"] = w.round(4)

        df.dropna(subset=["holding_ticker"], inplace=True)
        df.reset_index(drop=True, inplace=True)

        logger.info("BQL holdings: %d rows returned", len(df))
        return df[["etf_ticker", "holding_ticker", "holding_name", "weight_pct"]].copy()

    # ------------------------------------------------------------------
    # BDH — intraday bars (IntradayBarRequest)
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
        Fetch intraday OHLCV bars via Bloomberg ``IntradayBarRequest``.

        This is the blpapi equivalent of the terminal's intraday BDH with
        ``BarSize=<interval>`` and ``BarType=T`` (TRADE).

        Bloomberg returns bars in UTC.  The ``time`` column in the output
        is a tz-naive UTC datetime.

        Parameters
        ----------
        security   : Bloomberg identifier, e.g. 'AMXL MM Equity'
        start_dt   : start of the requested window (UTC)
        end_dt     : end of the requested window (UTC)
        interval   : bar width in minutes (default 20)
        event_type : Bloomberg event type (default 'TRADE')

        Returns
        -------
        pd.DataFrame
            Columns: time | open | high | low | close | volume | num_events | security
        """
        if not _HAS_BLPAPI or self._ref_data_svc is None:
            raise RuntimeError("blpapi ref-data service is not available")

        import blpapi

        request = self._ref_data_svc.createRequest("IntradayBarRequest")
        request.set("security",      security)
        request.set("eventType",     event_type)
        request.set("interval",      interval)
        request.set("startDateTime", _py_dt_to_blp(start_dt))
        request.set("endDateTime",   _py_dt_to_blp(end_dt))

        logger.debug(
            "IntradayBarRequest: %s  %s → %s  (%d-min bars)",
            security, start_dt.date(), end_dt.date(), interval,
        )
        self._session.sendRequest(request)

        bars: list[dict] = []

        while True:
            event = self._session.nextEvent(timeout=10_000)  # 10 s timeout

            for msg in event:
                if msg.hasElement("responseError"):
                    err = str(msg.getElement("responseError"))
                    logger.error("Bloomberg responseError for %s: %s", security, err)
                    return _empty_bars(security)

                if not msg.hasElement("barData"):
                    continue

                bar_data = msg.getElement("barData")
                if not bar_data.hasElement("barTickData"):
                    continue

                tick_data = bar_data.getElement("barTickData")
                for i in range(tick_data.numValues()):
                    bar = tick_data.getValueAsElement(i)
                    bars.append({
                        "time":       bar.getElementAsDatetime("time"),
                        "open":       bar.getElementAsFloat("open"),
                        "high":       bar.getElementAsFloat("high"),
                        "low":        bar.getElementAsFloat("low"),
                        "close":      bar.getElementAsFloat("close"),
                        "volume":     bar.getElementAsInteger("volume"),
                        "num_events": bar.getElementAsInteger("numEvents"),
                    })

            if event.eventType() == blpapi.Event.RESPONSE:
                break

        if not bars:
            logger.warning(
                "No intraday data for %s  [%s → %s]",
                security, start_dt.date(), end_dt.date(),
            )
            return _empty_bars(security)

        df = pd.DataFrame(bars)
        df["time"]     = pd.to_datetime(df["time"])
        df["security"] = security
        return df


# ---------------------------------------------------------------------------
# Private helpers
# ---------------------------------------------------------------------------

def _py_dt_to_blp(dt: datetime):
    """Convert a Python datetime to a blpapi.Datetime."""
    import blpapi
    return blpapi.Datetime(dt.year, dt.month, dt.day, dt.hour, dt.minute, dt.second)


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
