"""Active duck-season days for DD Hunt Tracker (Missouri South Zone).

The sunset reminder only fires on days listed here. To add next season, append
one (first_day, last_day) tuple to SEASON_WINDOWS - both ends are INCLUDED, in the
club's local (America/Chicago) calendar. Youth-only days are NOT included unless
they are written in the list on purpose.

2026-27 Missouri South Zone regular duck season (MDC):
  - Nov 26 - Nov 29, 2026
  - Dec 7, 2026 - Jan 31, 2027
Nov 30 - Dec 6, 2026 is the mid-season closure (no reminders).
"""
from __future__ import annotations

from datetime import date

SEASON_WINDOWS: list[tuple[date, date]] = [
    (date(2026, 11, 26), date(2026, 11, 29)),
    (date(2026, 12, 7), date(2027, 1, 31)),
]


def is_duck_season_day(d: date, windows: list[tuple[date, date]] | None = None) -> bool:
    """True when `d` falls inside any (first_day, last_day) window, inclusive."""
    for first, last in (SEASON_WINDOWS if windows is None else windows):
        if first <= d <= last:
            return True
    return False
