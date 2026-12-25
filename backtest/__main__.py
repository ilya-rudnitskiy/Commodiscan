"""Run the historical test: python -m backtest"""

import argparse

from backtest.collect import (
    CollectionStopped,
    collect,
    connect,
    coverage,
    load_prices,
    load_scores,
    trading_days,
    update_prices,
)
from backtest.evaluate import evaluate
from backtest.report import RESULTS_DIR, write_results
from llm.validate import check_ollama


def main():
    parser = argparse.ArgumentParser(prog="python -m backtest", description=__doc__)
    parser.add_argument("--report-only", action="store_true",
                        help="rebuild the report from saved data, without collecting more")
    parser.add_argument("--check", action="store_true",
                        help="collect the 3 newest days to check the setup, without a report")
    args = parser.parse_args()

    if not args.report_only and not check_ollama():
        raise SystemExit(1)

    conn = connect()
    if not args.report_only:
        update_prices(conn)
    opens, closes = load_prices(conn)
    days = trading_days(opens)

    if not args.report_only:
        chosen = days[-3:] if args.check else days
        print(f"Scoring {len(chosen)} days, newest first. Ctrl+C is safe; rerun to resume.")
        try:
            collect(conn, chosen)
        except CollectionStopped as e:
            print(f"\nStopped early: {e}.\nRerun the same command to resume.")
            if args.check:
                raise SystemExit(1)
        except KeyboardInterrupt:
            print("\nStopped. Rerun the same command to resume.")
            raise SystemExit(130)
        if args.check:
            print("Coverage:", coverage(conn, chosen))
            return

    result, daily = evaluate(load_scores(conn), opens, closes, days)
    result["coverage"] = coverage(conn, days)
    write_results(result, daily)
    print(f"\n{result['verdict']}\nSaved to {RESULTS_DIR} and README.md")


if __name__ == "__main__":
    main()
