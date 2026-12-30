"""Season over Season daily tracking + downloads (Reports & Exports).

Lines each calendar date of this season up against the same calendar date last season.
Past seasons come from public.season_daily_harvest (daily club totals); seasons logged in
the app come from public.hunts rolled up per hunting day (season_history.hunts_days).

Same rules as the Year over Year section: "Birds" = ducks + geese; days hunted and
avg/day count regular-season days only (youth days shown separately) while birds include
youth birds. Per hunting day, never by hunter name. Hunt notes are not copied here.

Pure pandas (+ matplotlib for chart PNGs used by the PDF). No Streamlit, no database.
"""
from __future__ import annotations

import csv
import io

import pandas as pd

import season_history as yoy

WX = ["wind_mph", "wind_dir", "high", "low", "river_ft", "rain"]
PX = ["pressure", "pressure_trend", "pressure_change_24h", "pressure_phase"]


def _md(ts) -> str:
    ts = pd.Timestamp(ts)
    return f"{ts.strftime('%b')} {ts.day}"


def _fmt_date(ts) -> str:
    ts = pd.Timestamp(ts)
    return f"{ts.strftime('%a %b')} {ts.day}"


def season_pair(days: pd.DataFrame) -> tuple[str | None, str | None]:
    """(current season, previous season) labels, newest first."""
    seasons = sorted(days["season"].unique().tolist()) if days is not None and not days.empty else []
    if len(seasons) < 2:
        return (seasons[-1] if seasons else None), None
    return seasons[-1], seasons[-2]


def _aligned(ts, target_year_start: int) -> pd.Timestamp:
    """Move a date onto another season's calendar (same month/day)."""
    ts = pd.Timestamp(ts)
    year = target_year_start if ts.month >= 7 else target_year_start + 1
    try:
        return pd.Timestamp(year=year, month=ts.month, day=ts.day)
    except ValueError:  # Feb 29
        return pd.Timestamp(year=year, month=ts.month, day=28)


def _flags(row) -> list[str]:
    out = []
    if bool(row.get("youth")):
        out.append("Youth")
    if bool(row.get("corp")):
        out.append("Corp")
    if int(row.get("geese") or 0) > 0:
        sp = str(row.get("geese_species") or "").strip()
        out.append(f"{int(row['geese'])} goose" if int(row["geese"]) == 1 else f"{int(row['geese'])} geese")
        if sp:
            out[-1] += f" ({sp})"
    note = str(row.get("note") or "").strip()
    if note:
        out.append(note)
    return out


def daily_tracking(days: pd.DataFrame, cur: str, prev: str, as_of) -> pd.DataFrame:
    """One row per calendar date (month/day) hunted in either season.

    Window: from the first hunting date of either season through the end of last season,
    but this season's columns stop at as_of (today). Running totals are season-to-date
    birds through that calendar date; they carry forward on dates a season did not hunt.
    """
    as_of = pd.Timestamp(as_of).normalize()
    c = days[days["season"] == cur].sort_values("date").copy()
    p = days[days["season"] == prev].sort_values("date").copy()
    cy, py = yoy.season_start_year(cur), yoy.season_start_year(prev)
    c = c[c["date"] <= as_of]

    keys = {}
    for _, r in c.iterrows():
        keys[(r["date"].month, r["date"].day)] = None
    for _, r in p.iterrows():
        keys[(r["date"].month, r["date"].day)] = None
    # order by the season calendar (Nov ... Jan/Feb)
    ordered = sorted(keys, key=lambda md: _aligned(pd.Timestamp(year=2000 if md[0] >= 7 else 2001, month=md[0], day=md[1]), 2000))

    cmap = {(r["date"].month, r["date"].day): r for _, r in c.iterrows()}
    pmap = {(r["date"].month, r["date"].day): r for _, r in p.iterrows()}

    def run_through(df, d):
        return int(df.loc[df["date"] <= d, "birds"].sum())

    rows = []
    for md in ordered:
        cd = _aligned(pd.Timestamp(year=2000 if md[0] >= 7 else 2001, month=md[0], day=md[1]), cy)
        pdte = _aligned(pd.Timestamp(year=2000 if md[0] >= 7 else 2001, month=md[0], day=md[1]), py)
        cr, pr = cmap.get(md), pmap.get(md)
        future = cd > as_of
        row = {
            "month": md[0], "day": md[1],
            "cur_date": cd, "prev_date": pdte,
            "after_today": future,
            "is_today": cd == as_of,
            "cur_hunted": cr is not None and not future,
            "prev_hunted": pr is not None,
            "cur_birds": (int(cr["birds"]) if cr is not None else None) if not future else None,
            "cur_run": run_through(c, cd) if not future else None,
            "prev_birds": int(pr["birds"]) if pr is not None else None,
            "prev_run": run_through(p, pdte),
            "cur_youth": bool(cr["youth"]) if cr is not None and not future else False,
            "prev_youth": bool(pr["youth"]) if pr is not None else False,
            "cur_corp": bool(cr["corp"]) if cr is not None and not future else False,
            "prev_corp": bool(pr["corp"]) if pr is not None else False,
            "cur_flags": " · ".join(_flags(cr)) if cr is not None and not future else "",
            "prev_flags": " · ".join(_flags(pr)) if pr is not None else "",
        }
        row["diff"] = (row["cur_run"] - row["prev_run"]) if row["cur_run"] is not None else None
        for w in WX + PX:
            row[f"cur_{w}"] = cr[w] if cr is not None and not future and w in cr else None
            row[f"prev_{w}"] = pr[w] if pr is not None and w in pr else None
        rows.append(row)
    cols = ["month", "day", "cur_date", "prev_date", "after_today", "is_today", "cur_hunted", "prev_hunted",
            "cur_birds", "cur_run", "prev_birds", "prev_run", "diff", "cur_youth", "prev_youth", "cur_corp",
            "prev_corp", "cur_flags", "prev_flags"] + [f"{s}_{w}" for s in ("cur", "prev") for w in WX + PX]
    return pd.DataFrame(rows, columns=cols)


def today_line(days: pd.DataFrame, cur: str, prev: str, as_of) -> dict:
    """Today vs the same calendar day last year: season-to-date birds, regular-season days, difference."""
    a = yoy.through_same_date(days, cur, as_of)
    b = yoy.through_same_date(days, prev, as_of)
    diff = a["birds"] - b["birds"]
    pct = round(diff / b["birds"] * 100) if b["birds"] else None
    return {"as_of": pd.Timestamp(as_of).normalize(), "cur": cur, "prev": prev,
            "cur_birds": a["birds"], "prev_birds": b["birds"], "cur_days": a["days"], "prev_days": b["days"],
            "cur_youth_days": a["youth_days"], "prev_youth_days": b["youth_days"],
            "diff": diff, "pct": pct, "prev_cutoff": b["cutoff"],
            "status": "ahead" if diff > 0 else ("behind" if diff < 0 else "even")}


def today_text(t: dict) -> str:
    label = _md(t["as_of"])
    prev_label = _md(t["prev_cutoff"])
    if t["status"] == "even":
        gap = "even with last season"
    else:
        gap = f"{abs(t['diff'])} {t['status']}" + (f" ({t['pct']:+d}%)" if t["pct"] is not None else "")
    def yn(n):
        return f" (+{n} youth)" if n else ""
    return (f"Today ({label}) vs same day last year ({prev_label}): {t['cur']} {t['cur_birds']} birds over "
            f"{t['cur_days']} days{yn(t['cur_youth_days'])} · {t['prev']} {t['prev_birds']} birds over "
            f"{t['prev_days']} days{yn(t['prev_youth_days'])} — {gap}.")


def _n(v):
    if v is None:
        return ""
    try:
        if pd.isna(v):
            return ""
    except (TypeError, ValueError):
        pass
    return v


def _int(v):
    v = _n(v)
    return "" if v == "" else int(v)


def _signed(v):
    v = _int(v)
    return "" if v == "" else f"{v:+d}"


def _wind(mph, d):
    mph, d = _n(mph), _n(d)
    parts = []
    if mph != "":
        parts.append(f"{int(round(float(mph)))} mph")
    if d != "" and isinstance(d, str):
        parts.append(d)
    return " ".join(parts)


def _num(v, nd=1):
    v = _n(v)
    if v == "":
        return ""
    f = round(float(v), nd)
    return int(f) if f == int(f) else f


def display_table(track: pd.DataFrame, cur: str, prev: str) -> pd.DataFrame:
    """Compact table for the screen and the PDF."""
    out = []
    for _, r in track.iterrows():
        flags = []
        if r["cur_flags"]:
            flags.append(f"{cur}: {r['cur_flags']}" if r["prev_flags"] else r["cur_flags"])
        if r["prev_flags"]:
            flags.append(f"{prev}: {r['prev_flags']}" if r["cur_flags"] else r["prev_flags"])
        label = f"{pd.Timestamp(2000, int(r['month']), int(r['day'])).strftime('%b')} {int(r['day'])}"
        out.append({
            "Date": label + (" (today)" if r["is_today"] else ""),
            f"{cur} day": _int(r["cur_birds"]) if not r["after_today"] else "",
            f"{cur} total": _int(r["cur_run"]),
            f"{prev} day": _int(r["prev_birds"]),
            f"{prev} total": _int(r["prev_run"]),
            "+/−": _signed(r["diff"]),
            "Flags": " · ".join(flags),
        })
    return pd.DataFrame(out)


def csv_bytes(track: pd.DataFrame, cur: str, prev: str) -> bytes:
    """Day-by-day CSV with weather for both seasons."""
    heads = ["Calendar date", f"{cur} date", f"{cur} birds", f"{cur} running total",
             f"{prev} date", f"{prev} birds", f"{prev} running total", f"Difference ({cur} minus {prev})",
             f"{cur} youth", f"{cur} corp", f"{cur} flags / notes",
             f"{prev} youth", f"{prev} corp", f"{prev} flags / notes",
             f"{cur} wind", f"{cur} high F", f"{cur} low F", f"{cur} river ft", f"{cur} rain in",
             f"{prev} wind", f"{prev} high F", f"{prev} low F", f"{prev} river ft", f"{prev} rain in",
             f"{cur} pressure inHg", f"{cur} pressure trend", f"{cur} 24h change", f"{cur} pressure phase",
             f"{prev} pressure inHg", f"{prev} pressure trend", f"{prev} 24h change", f"{prev} pressure phase"]
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(heads)
    for _, r in track.iterrows():
        cal = f"{pd.Timestamp(2000, int(r['month']), int(r['day'])).strftime('%b')} {int(r['day'])}"
        w.writerow([
            cal,
            "" if r["after_today"] else pd.Timestamp(r["cur_date"]).strftime("%Y-%m-%d"),
            _int(r["cur_birds"]), _int(r["cur_run"]),
            pd.Timestamp(r["prev_date"]).strftime("%Y-%m-%d"), _int(r["prev_birds"]), _int(r["prev_run"]),
            _int(r["diff"]),
            "yes" if r["cur_youth"] else "", "yes" if r["cur_corp"] else "", r["cur_flags"],
            "yes" if r["prev_youth"] else "", "yes" if r["prev_corp"] else "", r["prev_flags"],
            _wind(r["cur_wind_mph"], r["cur_wind_dir"]), _num(r["cur_high"], 0), _num(r["cur_low"], 0),
            _num(r["cur_river_ft"], 2), _num(r["cur_rain"], 2),
            _wind(r["prev_wind_mph"], r["prev_wind_dir"]), _num(r["prev_high"], 0), _num(r["prev_low"], 0),
            _num(r["prev_river_ft"], 2), _num(r["prev_rain"], 2),
        ] + [x for s in ("cur", "prev") for x in (
            _num(r.get(f"{s}_pressure"), 2),
            r.get(f"{s}_pressure_trend") if isinstance(r.get(f"{s}_pressure_trend"), str) else "",
            _num(r.get(f"{s}_pressure_change_24h"), 2),
            r.get(f"{s}_pressure_phase") if isinstance(r.get(f"{s}_pressure_phase"), str) else "",
        )])
    return buf.getvalue().encode("utf-8-sig")


# ---------------- chart (matplotlib, for the PDF) ----------------
GREEN = "#1B3A2A"
RUST = "#B5651D"


def daily_chart_png(track: pd.DataFrame, cur: str, prev: str, today_idx_label: str | None = None) -> io.BytesIO:
    import reports as rp
    rp._mpl()
    fig, ax = rp._fig(7.4, 3.4)
    labels = [f"{pd.Timestamp(2000, int(m), int(d)).strftime('%b')} {int(d)}" for m, d in zip(track["month"], track["day"])]
    x = list(range(len(track)))
    cb = [float(v) if _n(v) != "" else 0 for v in track["cur_birds"]]
    pb = [float(v) if _n(v) != "" else 0 for v in track["prev_birds"]]
    ax.bar([i - 0.2 for i in x], cb, width=0.4, color=GREEN, label=f"{cur} daily")
    ax.bar([i + 0.2 for i in x], pb, width=0.4, color="#E0B48A", label=f"{prev} daily")
    ax.set_ylabel("Birds per day", fontsize=8, color=rp.SLATE)
    ax2 = ax.twinx()
    cx = [i for i, v in zip(x, track["cur_run"]) if _n(v) != ""]
    cy = [float(v) for v in track["cur_run"] if _n(v) != ""]
    ax2.plot(cx, cy, color=GREEN, linewidth=2.2, marker="o", markersize=3, label=f"{cur} running total")
    ax2.plot(x, [float(v) for v in track["prev_run"]], color=RUST, linewidth=2.2, linestyle="--",
             marker="s", markersize=2.5, label=f"{prev} running total")
    ax2.set_ylabel("Running total", fontsize=8, color=rp.SLATE)
    ax2.spines["top"].set_visible(False)
    ax2.tick_params(colors=rp.SLATE, labelsize=8)
    step = max(1, len(x) // 12)
    ax.set_xticks(x[::step])
    ax.set_xticklabels(labels[::step], rotation=45, ha="right", fontsize=7)
    # "today" marker: after the last row on or before today
    if today_idx_label is not None:
        t_asof = pd.Timestamp(today_idx_label)
        before = [i for i, d in zip(x, track["cur_date"]) if pd.Timestamp(d) <= t_asof]
        if before and before[-1] < len(x) - 1:
            pos = before[-1] + 0.5
            ax.axvline(pos, color=rp.SLATE, linewidth=0.8, linestyle=":")
            ax.annotate("today", xy=(pos, 0.0), xycoords=("data", "axes fraction"), xytext=(0, -34),
                        textcoords="offset points", ha="center", va="top", fontsize=7, color=rp.SLATE,
                        annotation_clip=False)
    h1, l1 = ax.get_legend_handles_labels()
    h2, l2 = ax2.get_legend_handles_labels()
    ax.legend(h1 + h2, l1 + l2, fontsize=7, loc="lower left", bbox_to_anchor=(0, 1.01), frameon=False, ncol=4, borderaxespad=0)
    rp._style(ax, None)
    ax.set_title("Daily Birds and Running Totals, Season over Season", loc="left", fontsize=10.5, color=GREEN, fontweight="bold", pad=20)
    fig.subplots_adjust(bottom=0.22)
    return rp._png(fig)


# ---------------- PDF ----------------
def _youth_txt(n):
    n = int(n or 0)
    return f"+{n} youth day{'s' if n != 1 else ''}" if n else ""


def _cumulative_png(days, seasons):
    import reports as rp
    fig, ax = rp._fig(7.2, 3.0)
    for i, sname in enumerate(seasons):
        c = yoy.cumulative(days[days["season"] == sname])
        ax.plot(c["idx"], c["cum"], marker="o", markersize=3, linewidth=2.2,
                color=[GREEN, RUST, "#3B6EA5"][i % 3], label=sname)
    ticks = list(range(0, 93, 14))
    ax.set_xticks(ticks)
    ax.set_xticklabels([_md(pd.Timestamp(2025, 11, 1) + pd.Timedelta(days=k)) for k in ticks])
    ax.set_xlabel("Date", fontsize=8, color=rp.SLATE)
    ax.set_ylabel("Birds (season to date)", fontsize=8, color=rp.SLATE)
    ax.legend(frameon=False, fontsize=8)
    rp._style(ax, "Cumulative Birds by Season")
    return rp._png(fig)


def _monthly_png(days, prev, cur):
    import reports as rp
    m = yoy.monthly(days[days["season"].isin([prev, cur])])
    series = {s: [int(m[(m["Season"] == s) & (m["Month"] == mo)]["Birds"].sum()) for mo in ["Nov", "Dec", "Jan"]]
              for s in (prev, cur)}
    png = rp.chart_grouped(["Nov", "Dec", "Jan"], series, "Birds by Month", ylabel="Birds", fmt="{:.0f}")
    return png


def _weather_pngs(days, prev, cur):
    import reports as rp
    both = days[days["season"].isin([prev, cur])]
    out = []
    wd = yoy.by_wind_direction(both)
    if not wd.empty:
        series = {s: [float(wd[(wd["Season"] == s) & (wd["Wind from"] == d)]["Avg birds / day"].sum())
                      for d in yoy.DIR8_ORDER] for s in (prev, cur)}
        out.append(rp.chart_grouped(yoy.DIR8_ORDER, series, "Average Birds per Day by Wind Direction",
                                    ylabel="Avg birds / day", fmt="{:.0f}"))
    tb = yoy.by_temp_band(both)
    if not tb.empty:
        series = {s: [float(tb[(tb["Season"] == s) & (tb["High temp"] == b)]["Avg birds / day"].sum())
                      for b in yoy.TEMP_BANDS] for s in (prev, cur)}
        out.append(rp.chart_grouped([b.replace("°", "") for b in yoy.TEMP_BANDS], series,
                                    "Average Birds per Day by Daily High Temperature",
                                    ylabel="Avg birds / day", fmt="{:.0f}"))
    return out


def _pressure_png(days, prev, cur):
    """Average birds per hunting day by pressure phase, both seasons (None if no phases yet)."""
    import reports as rp
    import pressure as pm
    import pressure_analytics as pa
    both = days[days["season"].isin([prev, cur])]
    bp = pa.by_phase_season(both)
    if bp.empty:
        return None
    series = {s: [float(bp[(bp["Season"] == s) & (bp["Phase"] == p)]["Avg birds / day"].sum()) for p in pm.PHASES]
              for s in (prev, cur)}
    png = rp.chart_grouped(pm.PHASES, series, "Average Birds per Day by Pressure Phase",
                           ylabel="Avg birds / day", fmt="{:.0f}")
    return png


def add_sos_pages(pdf, days: pd.DataFrame, as_of, new_page=True):
    """Season over Season pages: summary cards, same-point comparison, charts, day-by-day table."""
    import reports as rp
    cur, prev = season_pair(days)
    if not cur or not prev:
        return False
    as_of = pd.Timestamp(as_of).normalize()
    pdf.section("Season over Season", new_page=new_page,
                caption="Club totals per hunting day (all blinds that day combined). Birds = ducks + geese. "
                        "Days hunted and average per day count regular-season days only; youth days are shown separately. "
                        "Birds include youth birds. Past seasons come from the club's daily totals; this season comes "
                        "from the hunt reports.")
    seasons = sorted(days["season"].unique().tolist())
    items = []
    for sname in seasons[-2:]:
        sm = yoy.season_summary(days[days["season"] == sname])
        bd = sm["best_date"]
        best = f"best {sm['best']} ({_md(bd)})" if bd is not None else ""
        sub = f"{sm['ducks']} ducks + {sm['geese']} " + ("goose" if sm['geese'] == 1 else "geese")
        items.append((f"{sname} birds", f"{sm['birds']:,}", sub))
        items.append((f"{sname} days hunted", f"{sm['days']}", _youth_txt(sm["youth_days"])))
        items.append((f"{sname} avg / day", f"{sm['avg']}", best))
    pdf.cards(items[:3])
    pdf.cards(items[3:])

    t = today_line(days, cur, prev, as_of)
    label = _md(as_of)
    pdf.section(f"Same point last season - through {label}", level=1, need=50)
    pct = f"{t['pct']:+d}%" if t["pct"] is not None else ""
    pdf.cards([
        (f"{cur} birds", f"{t['cur_birds']:,}", f"{t['cur_days']} days" + (f" (+{t['cur_youth_days']} youth)" if t["cur_youth_days"] else "")),
        (f"{prev} birds", f"{t['prev_birds']:,}", f"{t['prev_days']} days" + (f" (+{t['prev_youth_days']} youth)" if t["prev_youth_days"] else "")),
        (f"{cur} vs {prev}", f"{t['diff']:+,}", pct),
    ])
    pdf.callout("Today vs same day last year", [today_text(t)])

    pdf.chart(_cumulative_png(days, seasons[-2:]))
    pdf.note("Seasons are lined up by calendar date, so the same point of the season lines up across years.")
    pdf.chart(_monthly_png(days, prev, cur), w=pdf.cw * 0.8)
    if as_of.month in (11, 12):
        pdf.note(f"{cur} is still in progress, so this month and later months are partial.")

    wx = _weather_pngs(days, prev, cur)
    if wx:
        pdf.section("Harvest vs. weather, both seasons", level=1,
                    caption="Average birds per hunting day. Weather for past seasons is the farm's weather for that date.")
        if len(wx) == 2:
            pdf.chart_pair(wx[0], wx[1])
        else:
            pdf.chart(wx[0])

    try:
        _pp = _pressure_png(days, prev, cur)
    except Exception:
        _pp = None
    if _pp is not None:
        pdf.section("Harvest vs. pressure phase, both seasons", level=1,
                    caption="Average birds per hunting day by where the morning fell in a pressure swing, "
                            "read at legal shooting time (30 min before sunrise). Two seasons is a small sample.")
        pdf.chart(_pp)

    track = daily_tracking(days, cur, prev, as_of)
    pdf.section("Daily tracking, year over year", level=1, new_page=True,
                caption=f"Each row is a calendar date hunted in either season. Running totals are season to date. "
                        f"+/- is {cur} running total minus {prev} running total on the same calendar date. "
                        f"{cur} stops at {label}; later rows show how {prev} finished.")
    pdf.chart(daily_chart_png(track, cur, prev, as_of))
    pdf.note(today_text(t))
    disp = display_table(track, cur, prev)
    pdf.table(list(disp.columns), disp.values.tolist(),
              widths=(20, 17, 18, 17, 18, 14, 82),
              align=("LEFT", "CENTER", "CENTER", "CENTER", "CENTER", "CENTER", "LEFT"), size=7.2, line_h=4.8)
    pdf.note("A blank day means that season did not hunt on that date; its running total carries forward. "
             "Flags: Youth = youth season day, Corp = day marked Corp in the club note.")
    return True


def build_sos_pdf(days: pd.DataFrame, as_of) -> bytes:
    import reports as rp
    cur, prev = season_pair(days)
    pdf = rp.DDReport("Season over Season", f"{cur} vs {prev} - daily tracking through {_md(as_of)}, {pd.Timestamp(as_of).year}")
    pdf.add_page()
    add_sos_pages(pdf, days, as_of, new_page=False)
    return bytes(pdf.output())


# ---------------- app (HTML table for phones) ----------------
def _esc(v) -> str:
    import html
    return html.escape("" if v is None else str(v))


def table_html(track: pd.DataFrame, cur: str, prev: str, as_of=None) -> str:
    """Compact day-by-day table that fits an iPhone without sideways scrolling.
    Two lines per date: daily birds + flags, then running totals and the difference."""
    th = "padding:5px 4px;font-size:.72rem;font-weight:600;text-align:right;border-bottom:1px solid #c5c0b0"
    td = "padding:3px 4px;text-align:right;font-variant-numeric:tabular-nums"
    rows = []
    today_drawn = False
    for _, r in track.iterrows():
        label = f"{pd.Timestamp(2000, int(r['month']), int(r['day'])).strftime('%b')} {int(r['day'])}"
        after = bool(r["after_today"])
        if after and not today_drawn:
            today_drawn = True
            rows.append("<tr><td colspan='4' style='padding:4px;text-align:center;font-size:.72rem;color:#5b5b52;"
                        "border-top:2px dashed #84603A;border-bottom:1px dashed #84603A'>today"
                        + (f" ({_esc(_md(as_of))})" if as_of is not None else "")
                        + f" &middot; rows below show how {_esc(prev)} finished</td></tr>")
        cb = "" if after else (str(_int(r["cur_birds"])) if r["cur_hunted"] else "&ndash;")
        pb = str(_int(r["prev_birds"])) if r["prev_hunted"] else "&ndash;"
        flags = []
        if r["cur_flags"]:
            flags.append((f"{_esc(cur)}: " if r["prev_flags"] else "") + _esc(r["cur_flags"]))
        if r["prev_flags"]:
            flags.append((f"{_esc(prev)}: " if r["cur_flags"] else "") + _esc(r["prev_flags"]))
        flag_html = ("<div style='font-size:.68rem;color:#84603A;padding:0 4px 3px 4px'>" + " &middot; ".join(flags)
                     + "</div>") if flags else ""
        bg = "#F7F4EA" if (r["cur_hunted"] or after or r["prev_hunted"]) else "#fff"
        rows.append(
            f"<tr style='background:{bg}'>"
            f"<td style='padding:4px 4px 1px 4px;font-weight:600;white-space:nowrap'>{_esc(label)}</td>"
            f"<td style='{td};padding-bottom:1px'>{cb}</td><td style='{td};padding-bottom:1px'>{pb}</td><td></td></tr>")
        cr = "" if after else str(_int(r["cur_run"]))
        pr = str(_int(r["prev_run"]))
        d = _int(r["diff"])
        if d == "":
            dtxt, dcol = "", "#1B3A2A"
        else:
            dtxt = f"{d:+d}"
            dcol = "#1B3A2A" if d > 0 else ("#8B2E2E" if d < 0 else "#5b5b52")
        rows.append(
            f"<tr style='background:{bg};color:#5b5b52;font-size:.76rem'>"
            f"<td style='padding:0 4px 3px 10px;font-style:italic'>total</td>"
            f"<td style='{td}'>{cr}</td><td style='{td}'>{pr}</td>"
            f"<td style='{td};font-weight:700;color:{dcol}'>{dtxt}</td></tr>")
        if flag_html:
            rows.append(f"<tr style='background:{bg}'><td colspan='4'>{flag_html}</td></tr>")
    return (
        "<div style='border:1px solid #c5c0b0;border-radius:12px;overflow:hidden;color:#1B3A2A'>"
        "<table style='width:100%;border-collapse:collapse;font-size:.86rem'>"
        f"<thead><tr style='background:#1B3A2A;color:#F7F4EA'>"
        f"<th style='{th};text-align:left;color:#F7F4EA'>Date</th>"
        f"<th style='{th};color:#F7F4EA'>{_esc(cur)}</th><th style='{th};color:#F7F4EA'>{_esc(prev)}</th>"
        f"<th style='{th};color:#F7F4EA'>+/&minus;</th></tr></thead><tbody>" + "".join(rows) + "</tbody></table></div>")
