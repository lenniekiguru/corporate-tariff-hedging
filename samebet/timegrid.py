"""Trading days and the 5-minute time grid, all in New York time."""
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import pandas as pd

from . import config

NY = ZoneInfo("America/New_York")


def is_trading_day(d: date) -> bool:
    return d.weekday() < 5 and d.isoformat() not in config.HOLIDAYS


def close_time(d: date) -> time:
    return time(13, 0) if d.isoformat() in config.HALF_DAYS else time(16, 0)


def last_trading_days(n: int, now: datetime | None = None) -> list[date]:
    """The last n trading days whose close has already happened (plus 15 minutes for settlement)."""
    now = (now or datetime.now(timezone.utc)).astimezone(NY)
    d = now.date()
    days = []
    while len(days) < n:
        if is_trading_day(d):
            closed = datetime.combine(d, close_time(d), NY) + timedelta(minutes=15)
            if now >= closed:
                days.append(d)
        d -= timedelta(days=1)
    return sorted(days)


def previous_trading_day(d: date) -> date:
    d -= timedelta(days=1)
    while not is_trading_day(d):
        d -= timedelta(days=1)
    return d


def blocks(d: date) -> list[datetime]:
    """End times of the 5-minute blocks for day d, from 9:35 to the close, as UTC datetimes."""
    start = datetime.combine(d, time(9, 30), NY)
    end = datetime.combine(d, close_time(d), NY)
    out, t = [], start + timedelta(minutes=config.BLOCK_MIN)
    while t <= end:
        out.append(t.astimezone(timezone.utc))
        t += timedelta(minutes=config.BLOCK_MIN)
    return out


def session_utc(d: date) -> tuple[datetime, datetime]:
    return (datetime.combine(d, time(9, 30), NY).astimezone(timezone.utc),
            datetime.combine(d, close_time(d), NY).astimezone(timezone.utc))


def ns(x):
    """Times as nanosecond UTC, so every table lines up when merged (pandas is strict about units)."""
    return pd.to_datetime(x, utc=True).astype("datetime64[ns, UTC]")
