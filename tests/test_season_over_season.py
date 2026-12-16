import json
import os
import sys

import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import season_history as yoy
import season_over_season as sos
from test_season_history import hist, hunts


def days():
    return yoy.all_season_days(hunts(), hist())


def track(as_of="2026-12-15"):
    d = days()
    cur, prev = sos.season_pair(d)
    return d, cur, prev, sos.daily_tracking(d, cur, prev, as_of)


def row(t, month, day):
    return t[(t["month"] == month) & (t["day"] == day)].iloc[0]


def test_pair_is_current_then_previous():
    assert sos.season_pair(days()) == ("2026-27", "2025-26")


def test_rows_align_by_calendar_date_and_cover_full_last_season():
    _, _, _, t = track()
    # union of hunting dates in either season, by month/day
    assert (11, 21) in set(zip(t["month"], t["day"]))   # current season only
    assert (11, 23) in set(zip(t["month"], t["day"]))   # last season only
    assert (t["month"].iloc[-1], t["day"].iloc[-1]) == (1, 31)
    assert list(zip(t["month"], t["day"]))[:3] == [(11, 21), (11, 22), (11, 23)]
    # last season rows carry last season's dates
    assert row(t, 1, 31)["prev_date"] == pd.Timestamp("2026-01-31")


def test_running_totals_and_difference():
    _, _, _, t = track()
    r = row(t, 11, 21)
    assert r["cur_birds"] == 19 and r["cur_run"] == 19
    assert pd.isna(r["prev_birds"]) and r["prev_run"] == 0 and r["diff"] == 19
    r = row(t, 11, 23)  # current season did not hunt: running total carries forward
    assert pd.isna(r["cur_birds"]) and r["cur_run"] == 19
    assert r["prev_birds"] == 30 and r["prev_run"] == 46 and r["diff"] == 19 - 46
    r = row(t, 12, 14)
    assert r["cur_run"] == 89 and r["prev_run"] == 254 and r["diff"] == 89 - 254


def test_current_season_stops_at_today_and_last_season_continues():
    _, _, _, t = track()
    after = t[t["after_today"]]
    assert not after.empty
    assert after["cur_run"].isna().all() and after["diff"].isna().all()
    assert after["cur_date"].min() > pd.Timestamp("2026-12-15")
    assert int(t["prev_run"].iloc[-1]) == 799
    assert (after["prev_birds"].notna()).all()


def test_flags_youth_corp_and_notes():
    _, _, _, t = track()
    assert row(t, 11, 21)["cur_youth"] and not row(t, 11, 21)["prev_youth"]
    assert row(t, 11, 22)["prev_youth"] and "Youth" in row(t, 11, 22)["prev_flags"]
    assert "Youth" in row(t, 11, 23)["prev_flags"]
    assert row(t, 12, 11)["prev_corp"] and "Corp" in row(t, 12, 11)["prev_flags"]
    assert "WE DID IT" in row(t, 1, 22)["prev_flags"]
    assert "1 goose (snow)" in row(t, 12, 8)["prev_flags"]


def test_today_line_uses_yoy_rules():
    d = days()
    t = sos.today_line(d, "2026-27", "2025-26", "2026-12-15")
    assert t["prev_birds"] == 254 and t["prev_days"] == 9 and t["prev_youth_days"] == 2
    assert t["cur_birds"] == 89 and t["cur_days"] == 3 and t["cur_youth_days"] == 1
    assert t["diff"] == 89 - 254 and t["status"] == "behind"
    txt = sos.today_text(t)
    assert "Today (Dec 15) vs same day last year (Dec 15)" in txt and "behind" in txt


def test_csv_has_weather_for_both_seasons_and_no_names():
    _, cur, prev, t = track()
    text = sos.csv_bytes(t, cur, prev).decode("utf-8-sig")
    header = text.splitlines()[0].split(",")
    for col in ["2026-27 wind", "2026-27 high F", "2026-27 low F", "2026-27 river ft", "2026-27 rain in",
                "2025-26 wind", "2025-26 high F", "2025-26 low F", "2025-26 river ft", "2025-26 rain in"]:
        assert col in header
    assert "hunters" not in text.lower()
    line = [l for l in text.splitlines() if l.startswith("Nov 22,")][0]
    assert "10 mph N" in line and ",61,46," in line
    assert len(text.splitlines()) == len(t) + 1


def test_display_and_html_table():
    _, cur, prev, t = track()
    disp = sos.display_table(t, cur, prev)
    assert list(disp.columns) == ["Date", "2026-27 day", "2026-27 total", "2025-26 day", "2025-26 total", "+/−", "Flags"]
    html = sos.table_html(t, cur, prev, "2026-12-15")
    assert "today (Dec 15)" in html and "rows below show how 2025-26 finished" in html
    assert "Youth" in html and "Corp" in html


def test_pdf_builds():
    pdf = sos.build_sos_pdf(days(), "2026-12-15")
    assert pdf[:4] == b"%PDF" and len(pdf) > 20000


def test_dockerfile_copies_module():
    assert "season_over_season.py" in open(os.path.join(ROOT, "Dockerfile")).read()
