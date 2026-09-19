import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parent.parent))

from data.database import get_last_trade_completion, init_db, insert_cooldown_log

COOLDOWN_HOURS = 24


def is_on_cooldown(commodity):
    init_db()

    last_completed_str = get_last_trade_completion(commodity)
    if last_completed_str is None:
        return False, f"No previous completed trades for {commodity}; not on cooldown."

    last_completed = datetime.fromisoformat(last_completed_str)
    if last_completed.tzinfo is None:
        last_completed = last_completed.replace(tzinfo=timezone.utc)

    expires_at = last_completed + timedelta(hours=COOLDOWN_HOURS)
    now = datetime.now(timezone.utc)

    if now < expires_at:
        remaining = expires_at - now
        hours, remainder = divmod(int(remaining.total_seconds()), 3600)
        minutes = remainder // 60
        return True, (
            f"{commodity} is on cooldown until {expires_at.isoformat()} "
            f"({hours}h {minutes}m remaining)."
        )

    return False, (
        f"Cooldown for {commodity} expired at {expires_at.isoformat()}; free to trade."
    )


def record_trade_completion(commodity):
    init_db()
    completed_at = datetime.now(timezone.utc).isoformat()
    insert_cooldown_log(commodity, completed_at)
    return completed_at


if __name__ == "__main__":
    print(is_on_cooldown("Gold"))
