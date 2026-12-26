"""Run the historical test: python -m backtest"""

import argparse
import fcntl
import os
import shutil
import signal
import subprocess

from backtest.collect import (
    DB_PATH,
    CollectionStopped,
    collect,
    connect,
    coverage,
    load_prices,
    load_samples,
    load_scores,
    trading_days,
    update_prices,
)
from backtest.evaluate import evaluate
from backtest.quick import quick_check, show_status
from backtest.report import RESULTS_DIR, write_results
from llm.validate import check_ollama


def prepare_long_run():
    """One run at a time, no sleeping, and a Ctrl+C that always works. Returns the lock."""
    lock = open(DB_PATH.with_suffix(".lock"), "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit("A backtest is already running. Stop it first, or watch it with --status.")

    # Let Ctrl+C end the program at once, even if it is stuck in a network call or was
    # started by something that ignores it. Every result is saved in one step, so this is safe.
    signal.signal(signal.SIGINT, signal.SIG_DFL)

    if shutil.which("caffeinate"):  # macOS: stay awake for as long as this program runs
        subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())], start_new_session=True)
    return lock


def main():
    parser = argparse.ArgumentParser(prog="python -m backtest", description=__doc__)
    parser.add_argument("--report-only", action="store_true",
                        help="rebuild the report from saved data, without collecting more")
    parser.add_argument("--check", action="store_true",
                        help="collect the 3 newest days to check the setup, without a report")
    parser.add_argument("--quick", action="store_true",
                        help="send one request to each service, in about a minute, saving nothing")
    parser.add_argument("--status", action="store_true",
                        help="show the progress of a run (use a second terminal)")
    args = parser.parse_args()

    if args.quick:
        raise SystemExit(0 if quick_check() else 1)
    if args.status:
        show_status()
        return

    lock = None if args.report_only else prepare_long_run()  # held until the program ends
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
        if args.check:
            found = coverage(conn, chosen)
            print("Coverage:", found)
            if not found["scored"]:
                raise SystemExit("Nothing could be scored, so do not start the full run yet.")
            for row in load_scores(conn).sort_values(["day", "commodity"]).tail(8).itertuples():
                print(f"  {row.day} {row.commodity}: {row.sentiment} {row.confidence:.2f} - "
                      f"{row.reasoning}")
            return

    print("Replaying the live trading code over the scored days...", flush=True)
    samples, hourly_share = load_samples(conn, opens, closes)
    result, daily, trades = evaluate(load_scores(conn), opens, closes, samples, days)
    result["hourly_share"] = hourly_share
    result["coverage"] = coverage(conn, days)
    write_results(result, daily, trades)
    print(f"\n{result['verdict']}\nSaved to {RESULTS_DIR} and README.md")


if __name__ == "__main__":
    main()
