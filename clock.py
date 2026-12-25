"""The current time, in one place so that the historical replay can wind it back."""

from datetime import datetime, timezone


def now():
    return datetime.now(timezone.utc)
