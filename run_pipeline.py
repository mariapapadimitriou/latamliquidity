"""
run_pipeline.py
CLI entry point for the LATAM ETF Liquidity data pipeline.

This script:
  1. Connects to Bloomberg (requires a running terminal or B-PIPE session)
  2. Fetches ETF holdings via BQL  → cache/holdings.parquet
  3. Fetches intraday PX_VOLUME    → cache/volume/<ticker>.parquet
     (20-min bars, Mar 2025 – Mar 2026, chunked to respect Bloomberg limits)

Usage
-----
    # First-time fetch
    python run_pipeline.py

    # Force full re-fetch, bypassing any cached files
    python run_pipeline.py --refresh

    # Fetch holdings only (skip volume — useful for debugging)
    python run_pipeline.py --holdings-only

After the pipeline completes, launch the dashboard with:
    python dashboard.py
"""

import argparse
import logging
import sys

from bloomberg_client import BloombergClient
from pipeline import LiquidityPipeline

logging.basicConfig(
    level   = logging.INFO,
    format  = "%(levelname)-8s %(name)s  %(message)s",
    stream  = sys.stdout,
)
logger = logging.getLogger(__name__)


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description = "Fetch LATAM ETF liquidity data from Bloomberg",
        formatter_class = argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument(
        "--refresh",
        action  = "store_true",
        help    = "Ignore cached files and re-fetch everything from Bloomberg",
    )
    p.add_argument(
        "--holdings-only",
        action  = "store_true",
        dest    = "holdings_only",
        help    = "Only fetch ETF holdings (skip intraday volume)",
    )
    p.add_argument(
        "--host",
        default = "localhost",
        help    = "Bloomberg server host",
    )
    p.add_argument(
        "--port",
        type    = int,
        default = 8194,
        help    = "Bloomberg server port",
    )
    return p.parse_args()


def main() -> None:
    args = parse_args()

    logger.info("Connecting to Bloomberg at %s:%s ...", args.host, args.port)

    try:
        with BloombergClient(host=args.host, port=args.port) as bbg:
            pipe = LiquidityPipeline(client=bbg)

            holdings = pipe.load_holdings(force_refresh=args.refresh)
            logger.info("Holdings: %d constituents across %d ETFs", len(holdings), holdings["etf_ticker"].nunique())

            if not args.holdings_only:
                volume = pipe.load_all_volumes(holdings, force_refresh=args.refresh)
                logger.info(
                    "Volume: %d bars for %d securities",
                    len(volume),
                    volume["security"].nunique() if not volume.empty else 0,
                )
            else:
                logger.info("--holdings-only flag set; skipping volume fetch.")

    except ConnectionError as exc:
        logger.error(
            "Could not connect to Bloomberg: %s\n"
            "Make sure the Bloomberg Terminal (or B-PIPE) is running and accessible.",
            exc,
        )
        sys.exit(1)
    except RuntimeError as exc:
        logger.error("Bloomberg API error: %s", exc)
        sys.exit(1)

    logger.info("Pipeline complete.  Launch the dashboard with:  python dashboard.py")


if __name__ == "__main__":
    main()
