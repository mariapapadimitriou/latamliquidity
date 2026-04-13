"""
run_pipeline.py
CLI entry point for the LATAM ETF Liquidity data pipeline.

Cache layout
------------
Each security's data is stored as one parquet file per trading day:

    cache/volume/<ticker>/2025-03-03.parquet
    cache/volume/<ticker>/2025-03-04.parquet
    ...

Before calling Bloomberg, the pipeline checks which dates are already
on disk and only requests the missing ones.  Empty files are written for
days with no data so they are never re-requested.

Usage
-----
    # Fetch anything not yet on disk
    python run_pipeline.py

    # Show cache coverage without fetching anything new
    python run_pipeline.py --status

    # Force full re-fetch, ignoring all cached files
    python run_pipeline.py --refresh

    # Fetch holdings only (skip volume)
    python run_pipeline.py --holdings-only

After the pipeline completes, launch the dashboard with:
    python dashboard.py
"""

import argparse
import logging
import sys

from bloomberg_client import BloombergClient
from pipeline import LiquidityPipeline
from config import HOLDINGS_CACHE

logging.basicConfig(
    level   = logging.INFO,
    format  = "%(levelname)-8s %(name)s  %(message)s",
    stream  = sys.stdout,
)
logger = logging.getLogger(__name__)


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description     = "Fetch LATAM ETF liquidity data from Bloomberg",
        formatter_class = argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument(
        "--refresh",
        action = "store_true",
        help   = "Ignore all cached files and re-fetch everything from Bloomberg",
    )
    p.add_argument(
        "--holdings-only",
        action = "store_true",
        dest   = "holdings_only",
        help   = "Only fetch ETF holdings; skip intraday volume",
    )
    p.add_argument(
        "--status",
        action = "store_true",
        help   = "Print cache coverage and exit without fetching",
    )
    return p.parse_args()


def print_status(pipe: LiquidityPipeline) -> None:
    """Print a per-security, per-country cache coverage table."""
    if not HOLDINGS_CACHE.exists():
        logger.warning("No holdings cache found — run without --status first.")
        return

    import pandas as pd
    holdings = pd.read_parquet(HOLDINGS_CACHE)
    cov = pipe.cache_coverage(holdings)

    print("\nCache coverage\n" + "─" * 62)
    print(f"  {'Ticker':<30} {'Country':<8} {'Cached':>8} {'Total':>7} {'%':>7}")
    print("─" * 62)
    for _, row in cov.iterrows():
        print(
            f"  {row['ticker']:<30} {row['country']:<8} "
            f"{row['cached_days']:>8} {row['total_days']:>7} "
            f"{row['pct_complete']:>6.1f}%"
        )
    total_cached = cov["cached_days"].sum()
    total_needed = cov["total_days"].sum()
    pct = 100 * total_cached / total_needed if total_needed else 0
    print("─" * 62)
    print(f"  {'TOTAL':<30} {'':8} {total_cached:>8} {total_needed:>7} {pct:>6.1f}%\n")


def main() -> None:
    args = parse_args()

    # --status needs no Bloomberg connection
    if args.status:
        pipe = LiquidityPipeline()
        print_status(pipe)
        return

    try:
        with BloombergClient() as bbg:
            pipe = LiquidityPipeline(client=bbg)

            holdings = pipe.load_holdings(force_refresh=args.refresh)
            logger.info(
                "Holdings: %d constituents across %d ETFs",
                len(holdings), holdings["etf_ticker"].nunique(),
            )

            if not args.holdings_only:
                volume = pipe.load_all_volumes(holdings, force_refresh=args.refresh)
                logger.info(
                    "Volume: %d bars for %d securities",
                    len(volume),
                    volume["security"].nunique() if not volume.empty else 0,
                )
            else:
                logger.info("--holdings-only set; skipping volume fetch.")

    except ConnectionError as exc:
        logger.error(
            "Could not connect to Bloomberg: %s\n"
            "Make sure the Bloomberg Terminal (or B-PIPE) is running.",
            exc,
        )
        sys.exit(1)
    except RuntimeError as exc:
        logger.error("Bloomberg API error: %s", exc)
        sys.exit(1)

    logger.info("Done.  Launch the dashboard with:  python dashboard.py")


if __name__ == "__main__":
    main()
