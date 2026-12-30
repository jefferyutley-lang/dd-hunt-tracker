#!/usr/bin/env python3
"""
DD Hunt Tracker
Enhanced Streamlit app (Wildlife Survey + penick/river logins 2026-09-08) for duck club daily hunting logs.
Features: season tracking, multi-user roles, PDF reports, eBird export, PWA-ready UI.
Logo: DD Lodge Entrance Logo
"""

import streamlit as st
import pandas as pd
import plotly.express as px
import sqlite3
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from pathlib import Path
import os
import threading
import json
import secrets
import hashlib
import requests
import streamlit.components.v1 as components

import hunt_rollup as rollup
import weather_fill
import pressure as pressure_mod
import dog_retrieves as dogs_mod
import hunt_numbers
import season_history as yoy
import season_over_season as sos
from dog_retrieves import CLUB_DOGS

from club_auth import (
    AUTH_COOKIE,
    AUTH_DAYS,
    authenticate,
    CLUB_USERS,
    club_display_name as _club_display_name,
    failed_login_log_line as _failed_login_log_line,
    club_role as _club_role,
    issue_auth_session,
    lookup_auth_session,
    record_login,
    revoke_auth_session,
    touch_auth_session,
)

# ---------------- CONFIG ----------------
BASE_DIR = Path(__file__).parent
DB_PATH = BASE_DIR / "duck_hunt.db"
LOGO_PATH = BASE_DIR / "dd_logo.png"

st.set_page_config(
    page_title="DD Hunt Tracker",
    page_icon=str(LOGO_PATH) if LOGO_PATH.exists() else "🦆",
    layout="wide",
    initial_sidebar_state="expanded"
)

# Species exactly matching the paper form
SPECIES = [
    "Mallard", "Gadwall", "Teal", "Pintail", "Wood Duck",
    "Widgeon", "Shoveler", "Canvasback", "Redhead", "Divers", "Geese"
]
SPECIES_COLS = {sp: sp.lower().replace(" ", "_") + "_count" for sp in SPECIES}

# Canonical farm / hunt spots — keep spelling consistent
LOCATION_OPTIONS = [
    "South Block",
    "Money",
    "Old Money",
    "Train Wreck",
    "Refuge",
    "Willow",
    "Bar Pit",
    "Bar Plot",
    "Black Bayou",
    "Pool 1",
    "Other...",
]

# Wildlife Survey locations = hunt spots + farm plots
WILDLIFE_LOCATION_OPTIONS = [
    "South Block",
    "Money",
    "Old Money",
    "Train Wreck",
    "Refuge",
    "Willow",
    "Bar Pit",
    "Black Bayou",
    "Pool 1",
    "Bar Plot",
    "Bayou Plot",
    "Sunflower Patch",
    "Redneck Deer Blind",
    "Other...",
]

# Farm Plans locations (order matters for UI). No "Other...".
FARM_PLAN_LOCATIONS = [
    "Pool 1",
    "Money",
    "Willow",
    "Refuge",
    "South Block",
    "Bar Pit",
    "Black Bayou",
    "Bayou Plot",
    "Bar Plot",
    "Sunflower Patch",
]

# Location display name -> cutout PNG under farm_maps/
# Schematic Field cutouts only (white outline). Bar Pit has no schematic piece.
# Field numbers are GUESSED from layout — Jeff will correct.
FARM_PLAN_MAP_FILES = {
    "Bar Pit": "Bar_Pit.png",  # sketched from satellite (includes island)
    "Bar Plot": "Bar_Plot.png",  # was North Deer/Turkey / Field 1
    "Money": "Money.png",  # Field 2 guess
    "Pool 1": "Pool_1.png",  # Field 11 guess
    "Willow": "Willow.png",  # Field 3 guess
    "Refuge": "Refuge.png",  # Field 4 guess
    "Black Bayou": "Black_Bayou.png",  # Field 7 guess
    "Bayou Plot": "Bayou_Plot.png",  # Field 10 guess
    "South Block": "South_Block.png",  # Field 9 guess
    "Sunflower Patch": "Sunflower_Patch.png",  # Field 8 guess
}
FARM_MAPS_DIR = BASE_DIR / "farm_maps"

# Wildlife Survey: same ducks as Submit Report + deer/turkey. Presence only — no counts.
WILDLIFE_PRESET_SPECIES = SPECIES + ["Deer", "Turkey"]


def location_picker(label="Location / Blind *", current=None, key_prefix="loc", options=None):
    """Dropdown of known spots + Other free text. Returns stripped location or empty string."""
    options = list(options or LOCATION_OPTIONS)
    current = (current or "").strip()
    known = [o for o in options if o != "Other..."]
    if current and current not in known:
        default_choice = "Other..."
        default_other = current
    elif current in known:
        default_choice = current
        default_other = ""
    else:
        default_choice = options[0]
        default_other = ""

    try:
        idx = options.index(default_choice)
    except ValueError:
        idx = 0

    choice = st.selectbox(label, options, index=idx, key=f"{key_prefix}_select")
    other = ""
    if choice == "Other...":
        other = st.text_input(
            "Other location (required)",
            value=default_other,
            placeholder="Type the spot name…",
            key=f"{key_prefix}_other",
        )
        return (other or "").strip()
    return choice


CLUB_NAME = "DD"
APP_TITLE = f"🦆 {CLUB_NAME} Hunt Tracker"

# Supabase column names (species without _count; temps as high_temp/low_temp)
SPECIES_SB_COLS = {sp: sp.lower().replace(" ", "_") for sp in SPECIES}


def _supabase_env():
    """Return (url, key) if configured, else (None, None). Never log the key."""
    url = (os.environ.get("SUPABASE_URL") or "").strip()
    key = (os.environ.get("SUPABASE_KEY") or os.environ.get("SUPABASE_ANON_KEY") or "").strip()
    if url and key:
        return url, key
    return None, None


def use_supabase() -> bool:
    url, key = _supabase_env()
    return bool(url and key)


@st.cache_resource
def get_supabase_client():
    """Lazy process-level Supabase client when env is set (reused across Streamlit reruns)."""
    from supabase import create_client
    url, key = _supabase_env()
    if not url or not key:
        raise RuntimeError("Supabase env not configured")
    return create_client(url, key)


def _parse_hunters_field(raw) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, list):
        return [str(h).strip() for h in raw if str(h).strip()]
    text = str(raw).replace("\r\n", "\n").replace("\r", "\n")
    # Support newline-separated (Supabase) or " | " joined (legacy display)
    if "\n" in text:
        parts = text.split("\n")
    elif " | " in text:
        parts = text.split(" | ")
    else:
        parts = [text] if text.strip() else []
    return [p.strip() for p in parts if p.strip()]



def _hunter_count(raw) -> int:
    """Number of named hunters on a hunt row."""
    return len(_parse_hunters_field(raw))


def _birds_per_hunter(ducks, raw_hunters) -> float | None:
    """Birds per hunter for one hunt; None if no hunters listed."""
    n = _hunter_count(raw_hunters)
    if n <= 0:
        return None
    try:
        return round(float(ducks) / n, 2)
    except (TypeError, ValueError):
        return None


def build_hunt_history_table(df: pd.DataFrame) -> pd.DataFrame:
    """Flat hunt-history table for Reports — sortable in the UI."""
    if df is None or df.empty:
        return pd.DataFrame()
    out = df.copy()
    out["Date"] = pd.to_datetime(out["date"], errors="coerce").dt.strftime("%Y-%m-%d")
    out["Season"] = out.get("season", "")
    out["Location"] = out.get("location", "")
    out["Hunters"] = out.get("hunters", "")
    out["Hunter Count"] = out["hunters"].apply(_hunter_count)
    out["Ducks"] = out["daily_total"].fillna(0).astype(int)
    out["Birds / Hunter"] = [
        _birds_per_hunter(d, h) for d, h in zip(out["daily_total"], out["hunters"])
    ]
    out["Wind"] = out["wind"] if "wind" in out.columns else ""
    if "temp_high" in out.columns:
        out["High °F"] = out["temp_high"]
    elif "high_temp" in out.columns:
        out["High °F"] = out["high_temp"]
    else:
        out["High °F"] = None
    if "temp_low" in out.columns:
        out["Low °F"] = out["temp_low"]
    elif "low_temp" in out.columns:
        out["Low °F"] = out["low_temp"]
    else:
        out["Low °F"] = None
    out["River"] = out["river_level"] if "river_level" in out.columns else ""
    out["Rainfall"] = out["rainfall"] if "rainfall" in out.columns else 0
    if "pressure_inhg" in df.columns:
        out["Pressure inHg"] = [pressure_mod._num_or_none(v) for v in df["pressure_inhg"]]
        out["Pressure trend"] = [v if isinstance(v, str) else "" for v in df.get("pressure_trend", pd.Series([None] * len(df)))]
        out["Pressure phase"] = [v if isinstance(v, str) else "" for v in df.get("pressure_phase", pd.Series([None] * len(df)))]
    # Species columns (friendly names)
    for sp in SPECIES:
        col = SPECIES_COLS[sp]
        if col in out.columns:
            out[sp] = out[col].fillna(0).astype(int)
        else:
            out[sp] = 0
    cols = [
        "Date", "Season", "Location", "Hunters", "Hunter Count", "Ducks", "Birds / Hunter",
        "Wind", "High °F", "Low °F", "River", "Rainfall",
    ] + (["Pressure inHg", "Pressure trend", "Pressure phase"] if "Pressure inHg" in out.columns else []) + list(SPECIES)
    # Keep Notes at end if present
    if "notes" in out.columns:
        out["Notes"] = out["notes"].fillna("")
        cols.append("Notes")
    return out[cols]


def _hunters_to_sb(hunters: list[str]) -> str:
    return "\n".join(h.strip() for h in hunters if h and h.strip())


def _sb_row_to_app(row: dict, hunters_as_list: bool = False) -> dict:
    """Map a Supabase hunts row to the app's sqlite-shaped dict."""
    if not row:
        return {}
    out = {
        "id": row.get("id"),
        "date": row.get("date"),
        "location": row.get("location"),
        "wind": row.get("wind"),
        "temp_high": row.get("high_temp"),
        "temp_low": row.get("low_temp"),
        "river_level": row.get("river_level"),
        "rainfall": row.get("rainfall") if row.get("rainfall") is not None else 0,
        "notes": row.get("notes"),
        "season": row.get("season"),
        "created_at": row.get("created_at"),
        "created_by": row.get("created_by"),
        "dog_retrieves": dogs_mod.parse_dog_retrieves(row.get(dogs_mod.COLUMN)),
    }
    for _pc in pressure_mod.ALL_PRESSURE_COLUMNS:
        out[_pc] = row.get(_pc)
    for sp in SPECIES:
        sb_col = SPECIES_SB_COLS[sp]
        app_col = SPECIES_COLS[sp]
        val = row.get(sb_col)
        out[app_col] = int(val or 0)
    hunters_list = _parse_hunters_field(row.get("hunters"))
    if hunters_as_list:
        out["hunters"] = hunters_list
    else:
        out["hunters"] = " | ".join(hunters_list)
    count_cols = list(SPECIES_COLS.values())
    out["daily_total"] = int(sum(out.get(c, 0) or 0 for c in count_cols))
    return out


def _app_data_to_sb(data: dict, hunters: list[str] | None = None) -> dict:
    """Map app hunt dict (+ optional hunters list) to Supabase insert/update payload."""
    payload = {
        "date": data.get("date"),
        "location": data.get("location"),
        "wind": data.get("wind"),
        "high_temp": data.get("temp_high"),
        "low_temp": data.get("temp_low"),
        "river_level": data.get("river_level"),
        "rainfall": data.get("rainfall", 0.0),
        "notes": data.get("notes"),
        "season": data.get("season"),
    }
    for sp in SPECIES:
        payload[SPECIES_SB_COLS[sp]] = int(data.get(SPECIES_COLS[sp], 0) or 0)
    if hunters is not None:
        payload["hunters"] = _hunters_to_sb(hunters)
    if dogs_mod.COLUMN in data:
        payload[dogs_mod.COLUMN] = dogs_mod.to_db(data.get(dogs_mod.COLUMN))
    if "pressure_inhg" in data:   # only touch pressure when the caller worked it out
        for _pc in pressure_mod.ALL_PRESSURE_COLUMNS:
            payload[_pc] = data.get(_pc)
    return payload


def get_db_connection():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


CLUB_TZ = ZoneInfo("America/Chicago")


def club_today() -> date:
    """Today in the club's time zone (server runs on UTC)."""
    return datetime.now(CLUB_TZ).date()


def get_season_from_date(d: date) -> str:
    """Duck season: Sept–Feb typical. Returns 'YYYY-YYYY' string."""
    year = d.year
    if d.month >= 9:
        return f"{year}-{year + 1}"
    else:
        return f"{year - 1}-{year}"


def init_db():
    """Create tables + migrate schema safely."""
    conn = get_db_connection()
    c = conn.cursor()

    # Core hunts table
    c.execute("""
        CREATE TABLE IF NOT EXISTS hunts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            date TEXT NOT NULL,
            location TEXT,
            wind TEXT,
            temp_high INTEGER,
            temp_low INTEGER,
            river_level TEXT,
            mallard_count INTEGER DEFAULT 0,
            gadwall_count INTEGER DEFAULT 0,
            teal_count INTEGER DEFAULT 0,
            pintail_count INTEGER DEFAULT 0,
            wood_duck_count INTEGER DEFAULT 0,
            widgeon_count INTEGER DEFAULT 0,
            shoveler_count INTEGER DEFAULT 0,
            canvasback_count INTEGER DEFAULT 0,
            redhead_count INTEGER DEFAULT 0,
            divers_count INTEGER DEFAULT 0,
            geese_count INTEGER DEFAULT 0,
            notes TEXT,
            season TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # Hunters junction
    c.execute("""
        CREATE TABLE IF NOT EXISTS hunt_hunters (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            hunt_id INTEGER NOT NULL,
            hunter_name TEXT NOT NULL,
            FOREIGN KEY (hunt_id) REFERENCES hunts(id) ON DELETE CASCADE
        )
    """)

    # Add season column if missing (migration)
    try:
        c.execute("ALTER TABLE hunts ADD COLUMN season TEXT")
    except sqlite3.OperationalError:
        pass

    # Add rainfall column if missing (migration)
    try:
        c.execute("ALTER TABLE hunts ADD COLUMN rainfall REAL DEFAULT 0")
    except sqlite3.OperationalError:
        pass

    # Season history (past seasons kept as daily club totals) - local SQLite fallback
    c.execute("""
        CREATE TABLE IF NOT EXISTS season_daily_harvest (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            season TEXT NOT NULL,
            harvest_date TEXT NOT NULL,
            ducks INTEGER NOT NULL DEFAULT 0,
            geese INTEGER NOT NULL DEFAULT 0,
            geese_species TEXT,
            youth INTEGER NOT NULL DEFAULT 0,
            corp INTEGER NOT NULL DEFAULT 0,
            note TEXT NOT NULL DEFAULT '',
            wind TEXT, wind_mph REAL, wind_dir TEXT,
            high_temp INTEGER, low_temp INTEGER,
            river_level TEXT, river_ft REAL, rainfall REAL,
            UNIQUE (season, harvest_date)
        )
    """)
    try:
        if c.execute("SELECT COUNT(*) FROM season_daily_harvest").fetchone()[0] == 0:
            seed_path = BASE_DIR / "season_history_seed.json"
            if seed_path.exists():
                for r in json.loads(seed_path.read_text()):
                    c.execute("""INSERT OR IGNORE INTO season_daily_harvest
                        (season, harvest_date, ducks, geese, geese_species, youth, corp, note, wind, wind_mph, wind_dir,
                         high_temp, low_temp, river_level, river_ft, rainfall)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (r["season"], r["harvest_date"], r["ducks"], r["geese"], r.get("geese_species"),
                         int(bool(r.get("youth"))), int(bool(r.get("corp"))), r.get("note") or "", r.get("wind"),
                         r.get("wind_mph"), r.get("wind_dir"), r.get("high_temp"), r.get("low_temp"),
                         r.get("river_level"), r.get("river_ft"), r.get("rainfall")))
    except Exception:
        pass

    # Barometric pressure (migration; see supabase_pressure.sql)
    for _tbl in ("hunts", "wildlife_surveys", "season_daily_harvest"):
        for _pc, _pt in pressure_mod.SQLITE_COLUMN_TYPES.items():
            try:
                c.execute(f"ALTER TABLE {_tbl} ADD COLUMN {_pc} {_pt}")
            except sqlite3.OperationalError:
                pass
    c.execute("""
        CREATE TABLE IF NOT EXISTS pressure_hourly (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            observed_at TEXT NOT NULL,
            pressure_inhg REAL NOT NULL,
            source TEXT NOT NULL,
            UNIQUE (observed_at, source)
        )
    """)

    # Dog retrieves (JSON text) if missing (migration)
    try:
        c.execute("ALTER TABLE hunts ADD COLUMN dog_retrieves TEXT")
    except sqlite3.OperationalError:
        pass

    # Wildlife survey (scouting) — presence-based, separate from harvest hunts
    c.execute("""
        CREATE TABLE IF NOT EXISTS wildlife_surveys (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            survey_date TEXT NOT NULL,
            location TEXT NOT NULL,
            observers TEXT,
            notes TEXT,
            created_by TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS wildlife_survey_sightings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            survey_id INTEGER NOT NULL,
            species TEXT NOT NULL,
            FOREIGN KEY (survey_id) REFERENCES wildlife_surveys(id) ON DELETE CASCADE
        )
    """)

    # Farm plans — yearly notes per location (SQLite fallback)
    c.execute("""
        CREATE TABLE IF NOT EXISTS farm_plans (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            year INTEGER NOT NULL,
            location TEXT NOT NULL,
            notes TEXT DEFAULT '',
            updated_by TEXT,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(year, location)
        )
    """)

    c.execute("""
        CREATE TABLE IF NOT EXISTS auth_sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL,
            token_hash TEXT NOT NULL UNIQUE,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL,
            revoked INTEGER NOT NULL DEFAULT 0
        )
    """)

    conn.commit()

    # Backfill season for any existing rows
    c.execute("SELECT id, date FROM hunts WHERE season IS NULL OR season = ''")
    for row in c.fetchall():
        try:
            d = datetime.strptime(row[1], "%Y-%m-%d").date()
            season = get_season_from_date(d)
            c.execute("UPDATE hunts SET season = ? WHERE id = ?", (season, row[0]))
        except Exception:
            pass
    conn.commit()
    conn.close()


def get_all_hunts_df(season_filter: str | None = None) -> pd.DataFrame:
    """Return hunts with daily_total, hunters, and optional season filter."""
    if use_supabase():
        client = get_supabase_client()
        resp = client.table("hunts").select("*").order("date", desc=True).order("id", desc=True).execute()
        rows = resp.data or []
        if not rows:
            return pd.DataFrame()
        mapped = [_sb_row_to_app(r, hunters_as_list=False) for r in rows]
        df = pd.DataFrame(mapped)
        if "season" not in df.columns or df["season"].isna().all():
            df["season"] = df["date"].apply(
                lambda x: get_season_from_date(datetime.strptime(str(x)[:10], "%Y-%m-%d").date())
            )
        df = hunt_numbers.add_hunt_numbers(df)   # display Hunt # over ALL hunts, before any season filter
        if season_filter and season_filter != "All":
            df = df[df["season"] == season_filter]
        df["date"] = pd.to_datetime(df["date"], errors="coerce")
        return df

    conn = get_db_connection()
    query = """
        SELECT 
            h.*,
            GROUP_CONCAT(hh.hunter_name, ' | ') AS hunters
        FROM hunts h
        LEFT JOIN hunt_hunters hh ON h.id = hh.hunt_id
        GROUP BY h.id
        ORDER BY h.date DESC, h.id DESC
    """
    df = pd.read_sql_query(query, conn)
    conn.close()

    if df.empty:
        return df

    count_cols = [col for col in df.columns if col.endswith("_count")]
    df["daily_total"] = df[count_cols].sum(axis=1).astype(int)
    if dogs_mod.COLUMN in df.columns:
        df[dogs_mod.COLUMN] = df[dogs_mod.COLUMN].apply(dogs_mod.parse_dog_retrieves)

    if "season" not in df.columns or df["season"].isna().all():
        df["season"] = df["date"].apply(
            lambda x: get_season_from_date(datetime.strptime(x, "%Y-%m-%d").date())
        )

    df = hunt_numbers.add_hunt_numbers(df)   # display Hunt # over ALL hunts, before any season filter
    if season_filter and season_filter != "All":
        df = df[df["season"] == season_filter]

    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    return df


def get_season_history_df() -> pd.DataFrame:
    """Past-season daily club totals (season_daily_harvest). Empty if the table isn't there yet."""
    try:
        if use_supabase():
            rows = get_supabase_client().table("season_daily_harvest").select("*").order("harvest_date").execute().data or []
            return pd.DataFrame(rows)
        conn = get_db_connection()
        df = pd.read_sql_query("SELECT * FROM season_daily_harvest ORDER BY harvest_date", conn)
        conn.close()
        return df
    except Exception:
        return pd.DataFrame()


def add_hunt(data: dict, hunters: list[str]) -> int:
    """Insert hunt + hunters. Auto-computes season if missing."""
    if "season" not in data or not data.get("season"):
        d = datetime.fromisoformat(data["date"]).date()
        data["season"] = get_season_from_date(d)

    if use_supabase():
        client = get_supabase_client()
        payload = _app_data_to_sb(data, hunters)
        if payload.get(dogs_mod.COLUMN) is None:
            payload.pop(dogs_mod.COLUMN, None)  # no dogs: never send the column (works before the migration)
        for _attempt in range(3):
            try:
                resp = client.table("hunts").insert(payload).execute()
                break
            except Exception as ex:
                # The dog_retrieves / pressure columns may not exist yet: save the hunt without them rather than losing the report.
                if dogs_mod.COLUMN in payload and dogs_mod.is_missing_column_error(ex):
                    payload.pop(dogs_mod.COLUMN, None)
                    data["_dog_retrieves_skipped"] = True
                elif pressure_mod.is_missing_pressure_column_error(ex) and any(k in payload for k in pressure_mod.ALL_PRESSURE_COLUMNS):
                    payload = pressure_mod.strip_pressure(payload)
                    data["_pressure_skipped"] = True
                else:
                    raise
        if not resp.data:
            raise RuntimeError("Supabase insert returned no row")
        return int(resp.data[0]["id"])

    conn = get_db_connection()
    c = conn.cursor()

    count_cols = list(SPECIES_COLS.values())
    all_cols = ["date", "location", "wind", "temp_high", "temp_low", "river_level", "rainfall", "notes", "season", "dog_retrieves"] + count_cols
    values = [
        data.get("date"), data.get("location"), data.get("wind"),
        data.get("temp_high"), data.get("temp_low"), data.get("river_level"),
        data.get("rainfall", 0.0),
        data.get("notes"), data.get("season"),
        json.dumps(dogs_mod.to_db(data.get("dog_retrieves"))) if dogs_mod.to_db(data.get("dog_retrieves")) else None,
    ]
    for sp in SPECIES:
        values.append(int(data.get(SPECIES_COLS[sp], 0)))
    if "pressure_inhg" in data and _sqlite_has_pressure(c, "hunts"):
        for _pc in pressure_mod.ALL_PRESSURE_COLUMNS:
            all_cols.append(_pc)
            values.append(data.get(_pc))
    placeholders = ", ".join(["?"] * len(all_cols))
    col_names = ", ".join(all_cols)
    c.execute(f"INSERT INTO hunts ({col_names}) VALUES ({placeholders})", values)
    hunt_id = c.lastrowid

    for name in hunters:
        name = name.strip()
        if name:
            c.execute("INSERT INTO hunt_hunters (hunt_id, hunter_name) VALUES (?, ?)", (hunt_id, name))

    conn.commit()
    conn.close()
    return hunt_id


def notify_new_hunt_async(hunt_id: int, submitter: str) -> None:
    """Tell the in-container push service a hunt was saved (fire and forget; never blocks or fails the form).
    The service builds a name-free message, dedupes per hunt id and applies the audience flag."""
    if not use_supabase():
        return

    def _post():
        try:
            import json as _json
            import urllib.request as _rq

            req = _rq.Request("http://127.0.0.1:8502/internal/hunt-logged",
                              data=_json.dumps({"hunt_id": int(hunt_id), "submitter": submitter}).encode(),
                              headers={"Content-Type": "application/json"}, method="POST")
            _rq.urlopen(req, timeout=5).read()
        except Exception:
            pass

    threading.Thread(target=_post, daemon=True).start()


def notify_new_survey_async(survey_id: int, submitter: str) -> None:
    """Tell the in-container push service a wildlife survey was saved (fire and forget; never blocks
    or fails the form). Same audience flag, submitter rule and name-free wording as the hunt ping."""
    if not use_supabase():
        return

    def _post():
        try:
            import json as _json
            import urllib.request as _rq

            req = _rq.Request("http://127.0.0.1:8502/internal/survey-logged",
                              data=_json.dumps({"survey_id": int(survey_id), "submitter": submitter}).encode(),
                              headers={"Content-Type": "application/json"}, method="POST")
            _rq.urlopen(req, timeout=5).read()
        except Exception:
            pass

    try:
        threading.Thread(target=_post, daemon=True).start()
    except Exception:
        pass


def notify_new_pumping_async(run_id: int, submitter: str) -> None:
    """Tell the in-container push service a well run was saved (fire and forget; never blocks
    or fails the form). Same audience flag, submitter rule and name-free wording as the hunt ping."""
    if not use_supabase():
        return

    def _post():
        try:
            import json as _json
            import urllib.request as _rq

            req = _rq.Request("http://127.0.0.1:8502/internal/pumping-logged",
                              data=_json.dumps({"run_id": int(run_id), "submitter": submitter}).encode(),
                              headers={"Content-Type": "application/json"}, method="POST")
            _rq.urlopen(req, timeout=5).read()
        except Exception:
            pass

    try:
        threading.Thread(target=_post, daemon=True).start()
    except Exception:
        pass


def get_hunt_details(hunt_id: int) -> dict:
    if use_supabase():
        client = get_supabase_client()
        resp = client.table("hunts").select("*").eq("id", hunt_id).limit(1).execute()
        rows = resp.data or []
        if not rows:
            return {}
        return _sb_row_to_app(rows[0], hunters_as_list=True)

    conn = get_db_connection()
    c = conn.cursor()
    c.execute("SELECT * FROM hunts WHERE id = ?", (hunt_id,))
    hunt_row = c.fetchone()
    if not hunt_row:
        conn.close()
        return {}
    hunt = dict(hunt_row)

    c.execute("SELECT hunter_name FROM hunt_hunters WHERE hunt_id = ? ORDER BY id", (hunt_id,))
    hunt["hunters"] = [r[0] for r in c.fetchall()]

    conn.close()
    return hunt


def update_hunt(hunt_id: int, data: dict, hunters: list[str]):
    if "season" not in data or not data.get("season"):
        d = datetime.fromisoformat(data["date"]).date()
        data["season"] = get_season_from_date(d)

    if use_supabase():
        client = get_supabase_client()
        payload = _app_data_to_sb(data, hunters)
        for _attempt in range(3):
            try:
                client.table("hunts").update(payload).eq("id", hunt_id).execute()
                break
            except Exception as ex:
                if dogs_mod.COLUMN in payload and dogs_mod.is_missing_column_error(ex):
                    payload.pop(dogs_mod.COLUMN, None)
                    data["_dog_retrieves_skipped"] = True
                elif pressure_mod.is_missing_pressure_column_error(ex) and any(k in payload for k in pressure_mod.ALL_PRESSURE_COLUMNS):
                    payload = pressure_mod.strip_pressure(payload)
                    data["_pressure_skipped"] = True
                else:
                    raise
        return

    conn = get_db_connection()
    c = conn.cursor()

    count_cols = list(SPECIES_COLS.values())
    set_cols = ["date", "location", "wind", "temp_high", "temp_low", "river_level", "rainfall", "notes", "season"] + count_cols
    values = [
        data.get("date"), data.get("location"), data.get("wind"),
        data.get("temp_high"), data.get("temp_low"), data.get("river_level"),
        data.get("rainfall", 0.0),
        data.get("notes"), data.get("season")
    ]
    if "pressure_inhg" in data and _sqlite_has_pressure(c, "hunts"):
        for _pc in pressure_mod.ALL_PRESSURE_COLUMNS:
            set_cols.append(_pc)
            values.append(data.get(_pc))
    if dogs_mod.COLUMN in data:
        set_cols.insert(9, "dog_retrieves")
        _dogs = dogs_mod.to_db(data.get("dog_retrieves"))
        values.append(json.dumps(_dogs) if _dogs else None)
    set_clause = ", ".join([f"{col} = ?" for col in set_cols])
    for sp in SPECIES:
        values.append(int(data.get(SPECIES_COLS[sp], 0)))
    values.append(hunt_id)

    c.execute(f"UPDATE hunts SET {set_clause} WHERE id = ?", values)

    c.execute("DELETE FROM hunt_hunters WHERE hunt_id = ?", (hunt_id,))
    for name in hunters:
        name = name.strip()
        if name:
            c.execute("INSERT INTO hunt_hunters (hunt_id, hunter_name) VALUES (?, ?)", (hunt_id, name))

    conn.commit()
    conn.close()


def delete_hunt(hunt_id: int):
    if use_supabase():
        client = get_supabase_client()
        try:
            client.table("hunts").delete().eq("id", hunt_id).execute()
        except Exception as ex:
            # RLS may block anon delete — keep trying surface and re-raise
            raise RuntimeError(f"Supabase delete failed (RLS may block anon delete): {ex}") from ex
        return

    conn = get_db_connection()
    c = conn.cursor()
    c.execute("DELETE FROM hunt_hunters WHERE hunt_id = ?", (hunt_id,))
    c.execute("DELETE FROM hunts WHERE id = ?", (hunt_id,))
    conn.commit()
    conn.close()


def load_sample_data() -> bool:
    """Load demo hunts if DB empty."""
    conn = get_db_connection()
    c = conn.cursor()
    c.execute("SELECT COUNT(*) FROM hunts")
    if c.fetchone()[0] > 0:
        conn.close()
        return False

    samples = [
        {
            "date": "2025-11-15", "location": "North Levee - Club Lease",
            "wind": "NW 10-15 mph, gusty", "temp_high": 54, "temp_low": 39,
            "river_level": "Normal 7.2 ft - falling",
            "notes": "Excellent morning flight. Big mallards and gadwalls. Wood ducks late.",
            "counts": {"Mallard": 11, "Gadwall": 7, "Teal": 5, "Pintail": 3, "Wood Duck": 2,
                       "Widgeon": 1, "Shoveler": 4, "Canvasback": 0, "Redhead": 0, "Divers": 0, "Geese": 0},
            "hunters": ["Jeff Utley", "Mike Thompson", "Chris Reed"]
        },
        {
            "date": "2025-11-22", "location": "South Blind - Backwater",
            "wind": "SE 5-8 mph, light", "temp_high": 48, "temp_low": 32,
            "river_level": "Low 6.4 ft",
            "notes": "Slow start then teal and widgeon picked up. Divers in distance.",
            "counts": {"Mallard": 4, "Gadwall": 3, "Teal": 9, "Pintail": 1, "Wood Duck": 0,
                       "Widgeon": 4, "Shoveler": 2, "Canvasback": 0, "Redhead": 1, "Divers": 2, "Geese": 0},
            "hunters": ["Jeff Utley", "David Kline", "Sarah Patel"]
        },
        {
            "date": "2025-12-06", "location": "Club Main Pond",
            "wind": "N 15-20 mph, cold", "temp_high": 38, "temp_low": 22,
            "river_level": "Rising 8.1 ft - muddy",
            "notes": "Tough but limited on mallards. Canvasbacks and redheads with the wind. Memorable!",
            "counts": {"Mallard": 14, "Gadwall": 2, "Teal": 1, "Pintail": 0, "Wood Duck": 0,
                       "Widgeon": 0, "Shoveler": 0, "Canvasback": 3, "Redhead": 4, "Divers": 1, "Geese": 2},
            "hunters": ["Jeff Utley", "Mike Thompson", "Robert Hayes", "Tom Wilson"]
        },
        {
            "date": "2026-01-10", "location": "North Levee - Club Lease",
            "wind": "W 12 mph", "temp_high": 45, "temp_low": 28,
            "river_level": "Normal 7.0 ft",
            "notes": "Late season divers and redheads. Geese high. Nice mallard pairs to close strong.",
            "counts": {"Mallard": 6, "Gadwall": 5, "Teal": 0, "Pintail": 2, "Wood Duck": 1,
                       "Widgeon": 2, "Shoveler": 1, "Canvasback": 2, "Redhead": 5, "Divers": 7, "Geese": 3},
            "hunters": ["Jeff Utley", "Chris Reed"]
        }
    ]

    for s in samples:
        data = {k: s[k] for k in ["date", "location", "wind", "temp_high", "temp_low", "river_level", "notes"]}
        for sp in SPECIES:
            data[SPECIES_COLS[sp]] = s["counts"].get(sp, 0)
        add_hunt(data, s["hunters"])

    conn.close()
    return True


# ---------------- AUTO-FILL HELPERS (River + Weather) ----------------
def _sqlite_has_pressure(cursor, table: str) -> bool:
    try:
        return "pressure_inhg" in {r[1] for r in cursor.execute(f"PRAGMA table_info({table})").fetchall()}
    except Exception:
        return False


@st.cache_data(ttl=1800, show_spinner=False)
def lookup_pressure_cached(date_iso: str) -> dict | None:
    """Pressure for a record date at legal shooting time, with curve fields and the hourly curve. Cached 30 min."""
    try:
        res = pressure_mod.lookup_pressure_full(date.fromisoformat(str(date_iso)[:10]))
    except Exception:
        return None
    if res and res.get("curve"):
        res = dict(res)
        res["curve"] = [(t.isoformat(timespec="minutes"), v) for t, v in res["curve"]]
    return res


def pressure_fields_for_save(typed_text, date_iso: str, existing: dict | None = None) -> tuple[dict, str]:
    """Pressure columns to store for a hunt / survey.

    * blank -> looked up for the date (stays blank if both sources fail)
    * typed value equal to the automatic lookup for that date -> automatic value with trend, curve and source
    * any other typed value -> kept as 'manual' (no trend)
    * edit, same date, value unchanged -> the stored fields are kept as they are
    * edit, date changed, value unchanged and the stored value was automatic -> looked up again for the new date
    Returns (fields, status): 'auto', 'manual', 'kept' or 'missing'. Never raises.
    """
    raw = str(typed_text or "").strip()
    typed = pressure_mod.parse_pressure(raw)
    day = str(date_iso)[:10]
    try:
        if existing is not None:
            old = pressure_mod._num_or_none(existing.get("pressure_inhg"))
            old_day = str(existing.get("date") or existing.get("survey_date") or "")[:10]
            unchanged = old is not None and typed is not None and abs(old - typed) < 0.005
            if unchanged and old_day == day:
                return {c: existing.get(c) for c in pressure_mod.ALL_PRESSURE_COLUMNS}, "kept"
            if unchanged and old_day != day and existing.get("pressure_source") == pressure_mod.MANUAL_LABEL:
                return {c: existing.get(c) for c in pressure_mod.ALL_PRESSURE_COLUMNS}, "kept"
            if unchanged:
                raw, typed = "", None   # automatic value carried over to a new date: look it up again
        if raw and typed is None:
            return pressure_mod.db_fields_full(None), "missing"
        if typed is not None:
            res = lookup_pressure_cached(day)
            if res and abs(float(res["pressure_inhg"]) - typed) < 0.005:
                store_pressure_curve(res)
                return pressure_mod.db_fields_full(res), "auto"
            return pressure_mod.manual_fields_full(typed), "manual"
        res = lookup_pressure_cached(day)
        if res:
            store_pressure_curve(res)
            return pressure_mod.db_fields_full(res), "auto"
    except Exception:
        pass
    return pressure_mod.db_fields_full(None), "missing"


def store_pressure_curve(res: dict | None) -> None:
    """Save the hourly curve (upsert on observed_at + source). Never raises; skipped if the table isn't there yet."""
    try:
        rows = pressure_mod.curve_rows_iso(res)
        if not rows:
            return
        if use_supabase():
            get_supabase_client().table("pressure_hourly").upsert(rows, on_conflict="observed_at,source").execute()
            return
        conn = get_db_connection()
        conn.executemany("""INSERT INTO pressure_hourly (observed_at, pressure_inhg, source) VALUES (?, ?, ?)
                            ON CONFLICT(observed_at, source) DO UPDATE SET pressure_inhg = excluded.pressure_inhg""",
                         [(r["observed_at"], r["pressure_inhg"], r["source"]) for r in rows])
        conn.commit()
        conn.close()
    except Exception:
        pass


def load_pressure_hourly(start: datetime, end: datetime) -> list[dict]:
    """Stored hourly curve rows between start and end. Empty if the table isn't there yet."""
    try:
        if use_supabase():
            rows = (get_supabase_client().table("pressure_hourly").select("observed_at, pressure_inhg, source")
                    .gte("observed_at", start.isoformat()).lte("observed_at", end.isoformat())
                    .order("observed_at").execute().data or [])
            return rows
        conn = get_db_connection()
        rows = [dict(r) for r in conn.execute(
            "SELECT observed_at, pressure_inhg, source FROM pressure_hourly WHERE observed_at >= ? AND observed_at <= ? ORDER BY observed_at",
            (start.isoformat(timespec="minutes"), end.isoformat(timespec="minutes"))).fetchall()]
        conn.close()
        return rows
    except Exception:
        return []


def _pressure_curve_for_day(d: date, preferred: str | None = None):
    """(target shooting time, curve DataFrame) for a date, from stored hourly rows; fetches + stores if missing."""
    import pressure_analytics as pa
    target = pressure_mod.shooting_time_for(d)
    if target is None:
        return None, pd.DataFrame()
    a, b = pressure_mod.curve_window(target)
    rows = load_pressure_hourly(a - timedelta(hours=1), b + timedelta(hours=1))
    rows = pa.pick_curve(rows, preferred)
    df = pa.curve_frame(rows, target)
    if df.empty or df["hours"].max() < pressure_mod.CURVE_HOURS_AFTER - 1.5:
        if d + timedelta(days=1) < club_today() or df.empty:
            res = lookup_pressure_cached(d.isoformat())
            if res and res.get("curve"):
                store_pressure_curve(res)
                pts = [{"observed_at": t, "pressure_inhg": v, "source": res.get("curve_source")} for t, v in res["curve"]]
                df = pa.curve_frame(pts, target)
    return target, df


def finalize_pending_pressure() -> int:
    """Finalize 'Pending' phases once readings after the hunt exist (called when analytics are viewed).

    Recomputes curve fields from the stored hourly curve, refreshing that curve from the sources first.
    Writes only pressure columns. Never raises and never sends notifications.
    """
    changed = 0
    try:
        today = club_today()
        for table, date_col in (("hunts", "date"), ("wildlife_surveys", "observed_at"), ("season_daily_harvest", "harvest_date")):
            try:
                if use_supabase():
                    client = get_supabase_client()
                    recs = client.table(table).select(f"id, {date_col}, pressure_phase, pressure_source").eq("pressure_phase", "Pending").execute().data or []
                else:
                    conn = get_db_connection()
                    sqlite_col = "survey_date" if table == "wildlife_surveys" else date_col
                    recs = [dict(r) for r in conn.execute(
                        f"SELECT id, {sqlite_col} AS {date_col}, pressure_phase, pressure_source FROM {table} WHERE pressure_phase = 'Pending'").fetchall()]
                    conn.close()
            except Exception:
                continue
            for r in recs:
                try:
                    d = date.fromisoformat(str(r[date_col])[:10])
                    if d >= today:
                        continue
                    res = pressure_mod.lookup_pressure_full(d)
                    if not res or res.get("pressure_phase") in (None, "Pending"):
                        continue
                    store_pressure_curve(res)
                    upd = {c: res.get(c) for c in pressure_mod.CURVE_COLUMNS}
                    if r.get("pressure_source") != pressure_mod.MANUAL_LABEL and res.get("pressure_source") == r.get("pressure_source"):
                        pass
                    if use_supabase():
                        get_supabase_client().table(table).update(upd).eq("id", r["id"]).execute()
                    else:
                        conn = get_db_connection()
                        conn.execute(f"UPDATE {table} SET " + ", ".join(f"{c} = ?" for c in upd) + " WHERE id = ?",
                                     list(upd.values()) + [r["id"]])
                        conn.commit()
                        conn.close()
                    changed += 1
                except Exception:
                    continue
    except Exception:
        pass
    return changed


def get_river_level_usgs(target_date: date) -> str | None:
    """Gage height (ft) for New Madrid USGS site 07024175 (Mississippi River) on the hunt date.
    The daily-values service has no gage-height series for this site, so the instantaneous readings for
    that club-local day are averaged (the old daily-only lookup always came back empty)."""
    try:
        resp = requests.get(
            "https://waterservices.usgs.gov/nwis/dv/",
            params={"format": "json", "sites": "07024175", "parameterCd": "00065",
                    "startDT": target_date.isoformat(), "endDT": target_date.isoformat()},
            timeout=12,
        )
        val = weather_fill.usgs_mean_ft(resp.json()) if resp.status_code == 200 else None
        if val is None:
            start = datetime.combine(target_date, datetime.min.time(), tzinfo=CLUB_TZ)
            end = start + timedelta(days=1) - timedelta(minutes=1)
            resp = requests.get(
                "https://waterservices.usgs.gov/nwis/iv/",
                params={"format": "json", "sites": "07024175", "parameterCd": "00065",
                        "startDT": start.isoformat(timespec="minutes"), "endDT": end.isoformat(timespec="minutes")},
                timeout=15,
            )
            val = weather_fill.usgs_mean_ft(resp.json()) if resp.status_code == 200 else None
        return f"{val:.1f} ft" if val is not None else None
    except Exception:
        return None


def get_weather_open_meteo(target_date: date, lat: float = 36.68218, lon: float = -89.37869) -> dict | None:
    """
    Smart weather fetch:
    - If date == today: Use forecast API to get rainfall so far today + daily values
    - If date is in the past: Use historical archive API for accurate full-day rainfall
    """
    today = club_today()
    try:
        if target_date == today:
            # Today → use forecast for "rainfall so far today"
            url = (
                "https://api.open-meteo.com/v1/forecast"
                f"?latitude={lat}&longitude={lon}"
                "&current=precipitation"
                "&daily=temperature_2m_max,temperature_2m_min,wind_speed_10m_max,winddirection_10m_dominant"
                "&timezone=America/Chicago&temperature_unit=fahrenheit&wind_speed_unit=mph"
            )
            resp = requests.get(url, timeout=12)
            if resp.status_code != 200:
                return None
            data = resp.json()

            daily = data.get("daily", {})
            current = data.get("current", {})

            if not daily.get("temperature_2m_max"):
                return None

            wind_speed = int(round(daily['wind_speed_10m_max'][0]))
            wind_dir = int(round(daily.get('winddirection_10m_dominant', [0])[0]))
            directions = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
                          "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"]
            wind_dir_text = directions[int((wind_dir + 11.25) / 22.5) % 16]

            # Rainfall so far today (from current)
            rainfall_so_far = round(current.get("precipitation", 0.0), 2)

            return {
                "temp_high": int(round(daily["temperature_2m_max"][0])),
                "temp_low": int(round(daily["temperature_2m_min"][0])),
                "wind": f"{wind_speed} mph {wind_dir_text}",
                "rainfall": rainfall_so_far
            }

        else:
            # Past date → use historical archive for accurate full day rainfall
            url = (
                "https://archive-api.open-meteo.com/v1/archive"
                f"?latitude={lat}&longitude={lon}"
                f"&start_date={target_date.isoformat()}&end_date={target_date.isoformat()}"
                "&daily=temperature_2m_max,temperature_2m_min,wind_speed_10m_max,winddirection_10m_dominant,precipitation_sum"
                "&timezone=America/Chicago&temperature_unit=fahrenheit&wind_speed_unit=mph"
            )
            resp = requests.get(url, timeout=12)
            if resp.status_code != 200:
                return None
            data = resp.json()
            daily = data.get("daily", {})
            if not daily.get("temperature_2m_max"):
                return None

            wind_speed = int(round(daily['wind_speed_10m_max'][0]))
            wind_dir = int(round(daily.get('winddirection_10m_dominant', [0])[0]))
            directions = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
                          "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"]
            wind_dir_text = directions[int((wind_dir + 11.25) / 22.5) % 16]

            rainfall = round(daily.get("precipitation_sum", [0.0])[0], 2)

            return {
                "temp_high": int(round(daily["temperature_2m_max"][0])),
                "temp_low": int(round(daily["temperature_2m_min"][0])),
                "wind": f"{wind_speed} mph {wind_dir_text}",
                "rainfall": rainfall
            }

    except Exception:
        return None


def get_rainfall_open_meteo(target_date: date, lat: float = 36.68218, lon: float = -89.37869) -> float | None:
    """
    Rain-only fetch for Submit auto-fill (inches):
    - Today: sum hourly precipitation from local midnight through the current hour
    - Past: full-day precipitation_sum from the historical archive
    Returns None on failure / future dates / API errors (including rate limits).
    """
    today = club_today()
    if target_date > today:
        return None
    try:
        if target_date == today:
            url = (
                "https://api.open-meteo.com/v1/forecast"
                f"?latitude={lat}&longitude={lon}"
                "&hourly=precipitation"
                "&timezone=America/Chicago"
                "&forecast_days=1"
                "&precipitation_unit=inch"
            )
            resp = requests.get(url, timeout=12)
            if resp.status_code != 200:
                return None
            data = resp.json()
            if data.get("error"):
                return None
            hourly = data.get("hourly") or {}
            times = hourly.get("time") or []
            precip = hourly.get("precipitation") or []
            if not times or not precip:
                return None
            now_local = datetime.now(ZoneInfo("America/Chicago")).strftime("%Y-%m-%dT%H:00")
            total_in = 0.0
            for t, p in zip(times, precip):
                if not t.startswith(target_date.isoformat()):
                    continue
                if t > now_local:
                    break
                if p is not None:
                    total_in += float(p)
            return round(total_in, 2)

        url = (
            "https://archive-api.open-meteo.com/v1/archive"
            f"?latitude={lat}&longitude={lon}"
            f"&start_date={target_date.isoformat()}&end_date={target_date.isoformat()}"
            "&daily=precipitation_sum"
            "&timezone=America/Chicago"
            "&precipitation_unit=inch"
        )
        resp = requests.get(url, timeout=12)
        if resp.status_code != 200:
            return None
        data = resp.json()
        if data.get("error"):
            return None
        daily = data.get("daily") or {}
        vals = daily.get("precipitation_sum") or []
        if not vals or vals[0] is None:
            return None
        return round(float(vals[0]), 2)
    except Exception:
        return None


DOG_CSS = """
<style>
[class*="st-key-"][class*="_dogbox"] {
    background: #F7F4EA; border: 1px solid #c5c0b0; border-radius: 14px;
    padding: 12px 14px 8px 14px; margin: 2px 0 14px 0; color: #1B3A2A;
}
[class*="st-key-"][class*="_dogbox"] h3, [class*="st-key-"][class*="_dogbox"] p,
[class*="st-key-"][class*="_dogbox"] label, [class*="st-key-"][class*="_dogbox"] label p,
[class*="st-key-"][class*="_dogbox"] [data-testid="stCaptionContainer"] { color: #1B3A2A !important; }
[class*="st-key-"][class*="_dogbox"] h3 { padding-top: 0; margin-top: 0; }
[class*="st-key-"][class*="_dogbox"] [data-testid="stHeaderActionElements"] { display: none; }
[class*="st-key-"][class*="_dogbox"] button[data-variant="pills"],
[class*="st-key-"][class*="_dogbox"] button[data-testid="stBaseButton-pills"] {
    background: #FFFFFF !important; border: 1px solid #1B3A2A !important; color: #1B3A2A !important;
    min-height: 2.6rem; padding: 0 1rem;
}
[class*="st-key-"][class*="_dogbox"] button[data-variant="pills"][aria-pressed="true"],
[class*="st-key-"][class*="_dogbox"] button[data-testid="stBaseButton-pillsActive"] {
    background: #1B3A2A !important; border: 1px solid #1B3A2A !important; color: #F7F4EA !important;
}
[class*="st-key-"][class*="_dogbox"] button[data-variant="pills"][aria-pressed="true"] p,
[class*="st-key-"][class*="_dogbox"] button[data-testid="stBaseButton-pillsActive"] p { color: #F7F4EA !important; }
[class*="st-key-"][class*="_dogbox"] [data-baseweb="input"],
[class*="st-key-"][class*="_dogbox"] [data-baseweb="base-input"] { border-color: #1B3A2A !important; }
[class*="st-key-"][class*="_dogbox"] [data-baseweb="input"]:focus-within { box-shadow: 0 0 0 1px #1B3A2A; }
/* keep two dogs side by side on a phone instead of stacking */
[class*="st-key-"][class*="_dogbox"] [data-testid="stHorizontalBlock"] { flex-direction: row !important; flex-wrap: wrap !important; gap: 0.75rem; }
[class*="st-key-"][class*="_dogbox"] [data-testid="stColumn"] { min-width: calc(50% - 0.5rem) !important; flex: 1 1 calc(50% - 0.5rem) !important; }
</style>
"""


FLYING_DUCKS_HTML = """
<style>
.duck-row {
    height: 95px;
    position: relative;
    overflow: hidden;
    margin: 8px 0 4px 0;
}
.duck {
    position: absolute;
    font-size: 44px;
    animation: fly-across 2.6s linear forwards;
    opacity: 0.92;
    filter: drop-shadow(1px 2px 2px rgba(0,0,0,0.15));
}
@keyframes fly-across {
    0%   { left: -70px; transform: translateY(12px) rotate(-7deg); }
    100% { left: 108%; transform: translateY(-18px) rotate(5deg); }
}
</style>
<div class="duck-row">
    <div class="duck" style="animation-delay: 0s; top: 5px;">🦆</div>
    <div class="duck" style="animation-delay: 0.5s; top: 35px; font-size: 36px;">🦆</div>
    <div class="duck" style="animation-delay: 1.05s; top: 15px; font-size: 40px;">🦆</div>
</div>
"""


def render_save_messages(msgs) -> None:
    for kind, text in msgs or []:
        getattr(st, kind)(text)
    if msgs:
        st.markdown(FLYING_DUCKS_HTML, unsafe_allow_html=True)


def render_dog_retrieves_input(defaults: dict | None = None, key_prefix: str = "dogs") -> dict:
    """Dogs card: tap the dogs that were on the hunt, then a retrieves stepper for each selected dog.
    Returns {dog: retrieves} for selected dogs only (0 = on the hunt, no retrieves). No dogs selected -> {}.
    Lives outside the st.form so the steppers can appear as soon as a dog is tapped."""
    defaults = dogs_mod.parse_dog_retrieves(defaults)
    options = list(CLUB_DOGS) + [d for d in defaults if d not in CLUB_DOGS]
    st.markdown(DOG_CSS, unsafe_allow_html=True)
    with st.container(key=f"{key_prefix}_dogbox"):
        st.markdown("### 🐕 Dogs")
        st.caption("Tap each dog that hunted, then enter its retrieves. No dog on this hunt? Leave them all off.")
        picked = st.pills(
            "Dogs on this hunt", options, selection_mode="multi",
            default=[d for d in options if d in defaults], key=f"{key_prefix}_pills",
            label_visibility="collapsed",
        ) or []
        picked = [d for d in options if d in picked]
        counts: dict = {}
        if picked:
            cols = st.columns(2)
            for i, dog in enumerate(picked):
                with cols[i % 2]:
                    counts[dog] = int(st.number_input(
                        f"{dog} retrieves", min_value=0, max_value=dogs_mod.MAX_RETRIEVES,
                        value=int(defaults.get(dog, 0)), step=1, key=f"{key_prefix}_n_{dog}",
                    ))
            if len(picked) > 1:
                st.caption(f"Total retrieves: {sum(counts.values())}")
    return counts


def render_species_input_grid(defaults: dict | None = None, key_prefix: str = "species") -> dict:
    if defaults is None:
        defaults = {sp: 0 for sp in SPECIES}
    counts = {}
    cols = st.columns(3)
    for i, sp in enumerate(SPECIES):
        with cols[i % 3]:
            counts[sp] = st.number_input(
                sp, min_value=0, max_value=200, value=int(defaults.get(sp, 0)),
                step=1, key=f"{key_prefix}_{sp}"
            )
    return counts


def _wildlife_species_category(species: str) -> str:
    """Map species name to Supabase wildlife_survey_sightings.category."""
    sp = (species or "").strip()
    if sp in ("Deer", "Turkey"):
        return "big_game"
    if sp in SPECIES:
        return "waterfowl"
    return "other"


def add_wildlife_survey(survey_date: str, location: str, species_list: list[str], observers: str = "", notes: str = "", created_by: str = "",
                        pressure: dict | None = None) -> int:
    """Quick scouting log — store which species were seen, no counts."""
    # Deduplicate while preserving order
    seen = []
    for sp in species_list:
        sp = (sp or "").strip()
        if sp and sp not in seen:
            seen.append(sp)

    if use_supabase():
        client = get_supabase_client()
        survey_payload = {
            "observed_at": survey_date,
            "location": location,
            "observers": (observers or "").strip(),
            "notes": (notes or "").strip(),
            "created_by": created_by or "",
            # observed_time / wind / weather omitted — UI does not collect them yet
        }
        if pressure:
            for _pc in pressure_mod.ALL_PRESSURE_COLUMNS:
                survey_payload[_pc] = pressure.get(_pc)
        try:
            resp = client.table("wildlife_surveys").insert(survey_payload).execute()
        except Exception as ex:
            # Pressure columns not migrated yet: save the survey without them.
            if pressure and pressure_mod.is_missing_pressure_column_error(ex):
                resp = client.table("wildlife_surveys").insert(pressure_mod.strip_pressure(survey_payload)).execute()
            else:
                raise
        if not resp.data:
            raise RuntimeError("Supabase wildlife survey insert returned no row")
        survey_id = int(resp.data[0]["id"])
        if seen:
            sighting_rows = [
                {
                    "survey_id": survey_id,
                    "category": _wildlife_species_category(sp),
                    "species": sp,
                    "count": 1,
                }
                for sp in seen
            ]
            client.table("wildlife_survey_sightings").insert(sighting_rows).execute()
        return survey_id

    conn = get_db_connection()
    c = conn.cursor()
    if pressure and _sqlite_has_pressure(c, "wildlife_surveys"):
        _pc_cols = list(pressure_mod.ALL_PRESSURE_COLUMNS)
        c.execute(
            f"""INSERT INTO wildlife_surveys (survey_date, location, observers, notes, created_by, {", ".join(_pc_cols)})
               VALUES (?, ?, ?, ?, ?, {", ".join(["?"] * len(_pc_cols))})""",
            (survey_date, location, observers.strip(), notes.strip(), created_by, *[pressure.get(k) for k in _pc_cols]),
        )
    else:
        c.execute(
            """INSERT INTO wildlife_surveys (survey_date, location, observers, notes, created_by)
               VALUES (?, ?, ?, ?, ?)""",
            (survey_date, location, observers.strip(), notes.strip(), created_by),
        )
    survey_id = c.lastrowid
    for sp in seen:
        c.execute(
            "INSERT INTO wildlife_survey_sightings (survey_id, species) VALUES (?, ?)",
            (survey_id, sp),
        )
    conn.commit()
    conn.close()
    return survey_id


def get_all_wildlife_surveys_df() -> pd.DataFrame:
    if use_supabase():
        client = get_supabase_client()
        # Embed sightings so we can build species_seen for the UI
        resp = (
            client.table("wildlife_surveys")
            .select("*, wildlife_survey_sightings(species)")
            .order("observed_at", desc=True)
            .order("id", desc=True)
            .execute()
        )
        rows = resp.data or []
        if not rows:
            return pd.DataFrame(
                columns=[
                    "id",
                    "survey_date",
                    "location",
                    "observers",
                    "notes",
                    "created_by",
                    "created_at",
                    "species_seen",
                ]
            )
        mapped = []
        for r in rows:
            sightings = r.get("wildlife_survey_sightings") or []
            species_names = []
            for s in sightings:
                sp = (s.get("species") or "").strip() if isinstance(s, dict) else ""
                if sp and sp not in species_names:
                    species_names.append(sp)
            mapped.append(
                {
                    "id": r.get("id"),
                    "survey_date": r.get("observed_at"),
                    "location": r.get("location"),
                    "observers": r.get("observers"),
                    "notes": r.get("notes"),
                    "created_by": r.get("created_by"),
                    "created_at": r.get("created_at"),
                    "species_seen": ", ".join(species_names),
                    **{_pc: r.get(_pc) for _pc in pressure_mod.ALL_PRESSURE_COLUMNS},
                }
            )
        return pd.DataFrame(mapped)

    conn = get_db_connection()
    query = """
        SELECT
            s.id,
            s.survey_date,
            s.location,
            s.observers,
            s.notes,
            s.created_by,
            s.created_at,
            GROUP_CONCAT(w.species, ', ') AS species_seen{pressure_cols}
        FROM wildlife_surveys s
        LEFT JOIN wildlife_survey_sightings w ON s.id = w.survey_id
        GROUP BY s.id
        ORDER BY s.survey_date DESC, s.id DESC
    """
    _have = {r[1] for r in conn.execute("PRAGMA table_info(wildlife_surveys)").fetchall()}
    _pc = [c for c in pressure_mod.ALL_PRESSURE_COLUMNS if c in _have]
    query = query.format(pressure_cols=("" if not _pc else ", " + ", ".join("s." + c for c in _pc)))
    df = pd.read_sql_query(query, conn)
    conn.close()
    return df


def delete_wildlife_survey(survey_id: int):
    if use_supabase():
        client = get_supabase_client()
        try:
            # No ON DELETE CASCADE on FK — delete children first
            client.table("wildlife_survey_sightings").delete().eq("survey_id", survey_id).execute()
            client.table("wildlife_surveys").delete().eq("id", survey_id).execute()
        except Exception as ex:
            raise RuntimeError(
                f"Supabase wildlife survey delete failed (RLS may block anon delete): {ex}"
            ) from ex
        return

    conn = get_db_connection()
    c = conn.cursor()
    c.execute("DELETE FROM wildlife_survey_sightings WHERE survey_id = ?", (survey_id,))
    c.execute("DELETE FROM wildlife_surveys WHERE id = ?", (survey_id,))
    conn.commit()
    conn.close()


def get_farm_plan(year: int, location: str) -> str:
    """Return notes for a single year+location farm plan (empty string if none)."""
    year = int(year)
    location = (location or "").strip()
    if use_supabase():
        client = get_supabase_client()
        resp = (
            client.table("farm_plans")
            .select("notes")
            .eq("year", year)
            .eq("location", location)
            .limit(1)
            .execute()
        )
        rows = resp.data or []
        if not rows:
            return ""
        return (rows[0].get("notes") or "") if isinstance(rows[0], dict) else ""

    conn = get_db_connection()
    c = conn.cursor()
    c.execute(
        "SELECT notes FROM farm_plans WHERE year = ? AND location = ?",
        (year, location),
    )
    row = c.fetchone()
    conn.close()
    if not row:
        return ""
    return row[0] or ""


def get_farm_plans_for_year(year: int) -> dict:
    """Return {location: notes} for all farm plans in a year."""
    year = int(year)
    if use_supabase():
        client = get_supabase_client()
        resp = (
            client.table("farm_plans")
            .select("location, notes")
            .eq("year", year)
            .execute()
        )
        rows = resp.data or []
        out = {}
        for r in rows:
            loc = (r.get("location") or "").strip()
            if loc:
                out[loc] = r.get("notes") or ""
        return out

    conn = get_db_connection()
    c = conn.cursor()
    c.execute("SELECT location, notes FROM farm_plans WHERE year = ?", (year,))
    out = {row[0]: (row[1] or "") for row in c.fetchall()}
    conn.close()
    return out


def upsert_farm_plan(year: int, location: str, notes: str, updated_by: str = ""):
    """Insert or update farm plan notes for year+location."""
    year = int(year)
    location = (location or "").strip()
    notes = notes if notes is not None else ""
    updated_by = updated_by or ""
    now = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")

    if use_supabase():
        client = get_supabase_client()
        payload = {
            "year": year,
            "location": location,
            "notes": notes,
            "updated_by": updated_by,
            "updated_at": datetime.utcnow().isoformat() + "Z",
        }
        try:
            client.table("farm_plans").upsert(payload, on_conflict="year,location").execute()
            return
        except Exception:
            # Fallback: select then update/insert
            existing = (
                client.table("farm_plans")
                .select("id")
                .eq("year", year)
                .eq("location", location)
                .limit(1)
                .execute()
            )
            rows = existing.data or []
            if rows:
                client.table("farm_plans").update(
                    {
                        "notes": notes,
                        "updated_by": updated_by,
                        "updated_at": datetime.utcnow().isoformat() + "Z",
                    }
                ).eq("year", year).eq("location", location).execute()
            else:
                client.table("farm_plans").insert(payload).execute()
            return

    conn = get_db_connection()
    c = conn.cursor()
    c.execute(
        """
        INSERT INTO farm_plans (year, location, notes, updated_by, updated_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(year, location) DO UPDATE SET
            notes = excluded.notes,
            updated_by = excluded.updated_by,
            updated_at = excluded.updated_at
        """,
        (year, location, notes, updated_by, now),
    )
    conn.commit()
    conn.close()


# ========== PUMPING (well runs + farm rainfall) ==========
WELLS = ["Main", "South Block"]
RAIN_MONTHS = {7: "Jul", 8: "Aug", 9: "Sep", 10: "Oct"}


FARM_ACTIVITIES = ["Planting", "Coffee Bean Spraying", "Brushing", "Farm Disking"]


def _fa_sqlite():
    conn = get_db_connection()
    conn.execute("""CREATE TABLE IF NOT EXISTS farm_activities (id INTEGER PRIMARY KEY AUTOINCREMENT,
        activity TEXT NOT NULL, activity_date TEXT NOT NULL, field TEXT DEFAULT '', notes TEXT DEFAULT '',
        created_by TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP, updated_at TEXT DEFAULT CURRENT_TIMESTAMP)""")
    return conn


def get_farm_activities() -> list[dict]:
    if use_supabase():
        rows = get_supabase_client().table("farm_activities").select("*").execute().data or []
    else:
        conn = _fa_sqlite()
        cur = conn.execute("SELECT * FROM farm_activities")
        cols = [d[0] for d in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
        conn.close()
    for r in rows:
        r["year"] = int(str(r["activity_date"])[:4])
    rows.sort(key=lambda r: (str(r["activity_date"]), r.get("id") or 0), reverse=True)
    return rows


def save_farm_activity(data: dict, act_id: int | None = None):
    data = dict(data)
    data["updated_at"] = datetime.utcnow().isoformat() + "Z"
    if use_supabase():
        t = get_supabase_client().table("farm_activities")
        (t.update(data).eq("id", act_id) if act_id else t.insert(data)).execute()
        return
    conn = _fa_sqlite()
    if act_id:
        conn.execute(f"UPDATE farm_activities SET {', '.join(k + ' = ?' for k in data)} WHERE id = ?", (*data.values(), act_id))
    else:
        conn.execute(f"INSERT INTO farm_activities ({', '.join(data)}) VALUES ({', '.join('?' * len(data))})", tuple(data.values()))
    conn.commit()
    conn.close()


def delete_farm_activity(act_id: int):
    if use_supabase():
        get_supabase_client().table("farm_activities").delete().eq("id", act_id).execute()
        return
    conn = _fa_sqlite()
    conn.execute("DELETE FROM farm_activities WHERE id = ?", (act_id,))
    conn.commit()
    conn.close()


def farm_activity_form(prefix: str, cur: dict | None = None) -> dict:
    cur = cur or {}
    c1, c2 = st.columns(2)
    act = c1.selectbox("Activity", FARM_ACTIVITIES, key=f"{prefix}_act",
                       index=FARM_ACTIVITIES.index(cur["activity"]) if cur.get("activity") in FARM_ACTIVITIES else 0)
    d = c2.date_input("Date", key=f"{prefix}_date",
                      value=date.fromisoformat(str(cur["activity_date"])[:10]) if cur.get("activity_date") else club_today())
    field = st.text_input("Field / area (optional)", value=cur.get("field") or "", key=f"{prefix}_field")
    notes = st.text_area("Notes (optional)", value=cur.get("notes") or "", key=f"{prefix}_notes", height=80)
    return {"activity": act, "activity_date": d.isoformat(), "field": field.strip(), "notes": notes.strip()}


def _pump_sqlite():
    conn = get_db_connection()
    conn.execute("""CREATE TABLE IF NOT EXISTS well_runs (id INTEGER PRIMARY KEY AUTOINCREMENT,
        well TEXT NOT NULL, on_date TEXT, on_time TEXT, off_date TEXT, off_time TEXT,
        notes TEXT DEFAULT '', created_by TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        updated_at TEXT DEFAULT CURRENT_TIMESTAMP)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS farm_rainfall (id INTEGER PRIMARY KEY AUTOINCREMENT,
        year INTEGER NOT NULL, month INTEGER NOT NULL, inches REAL NOT NULL, updated_by TEXT,
        updated_at TEXT DEFAULT CURRENT_TIMESTAMP, UNIQUE(year, month))""")
    return conn


def get_well_runs() -> list[dict]:
    if use_supabase():
        rows = get_supabase_client().table("well_runs").select("*").execute().data or []
    else:
        conn = _pump_sqlite()
        cur = conn.execute("SELECT * FROM well_runs")
        cols = [d[0] for d in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
        conn.close()
    rows.sort(key=lambda r: (r.get("on_date") or "9999", r.get("id") or 0), reverse=True)
    return rows


def save_well_run(data: dict, run_id: int | None = None):
    """Insert (run_id None) or update a well run. Returns the new run's id on insert, else None."""
    data = dict(data)
    data["updated_at"] = datetime.utcnow().isoformat() + "Z"
    if use_supabase():
        t = get_supabase_client().table("well_runs")
        if run_id:
            t.update(data).eq("id", run_id).execute()
            return None
        resp = t.insert(data).execute()
        rows = resp.data or []
        return int(rows[0]["id"]) if rows and rows[0].get("id") is not None else None
    conn = _pump_sqlite()
    new_id = None
    if run_id:
        sets = ", ".join(f"{k} = ?" for k in data)
        conn.execute(f"UPDATE well_runs SET {sets} WHERE id = ?", (*data.values(), run_id))
    else:
        cur = conn.execute(f"INSERT INTO well_runs ({', '.join(data)}) VALUES ({', '.join('?' * len(data))})",
                           tuple(data.values()))
        new_id = cur.lastrowid
    conn.commit()
    conn.close()
    return new_id


def delete_well_run(run_id: int):
    if use_supabase():
        get_supabase_client().table("well_runs").delete().eq("id", run_id).execute()
        return
    conn = _pump_sqlite()
    conn.execute("DELETE FROM well_runs WHERE id = ?", (run_id,))
    conn.commit()
    conn.close()


def get_rainfall_overrides() -> dict:
    """{(year, month): inches} manual gauge overrides."""
    if use_supabase():
        rows = get_supabase_client().table("farm_rainfall").select("year, month, inches").execute().data or []
    else:
        conn = _pump_sqlite()
        rows = [dict(year=a, month=b, inches=c) for a, b, c in
                conn.execute("SELECT year, month, inches FROM farm_rainfall").fetchall()]
        conn.close()
    return {(int(r["year"]), int(r["month"])): float(r["inches"]) for r in rows}


def set_rainfall_override(year: int, month: int, inches: float | None, user: str = ""):
    if use_supabase():
        t = get_supabase_client().table("farm_rainfall")
        if inches is None:
            t.delete().eq("year", year).eq("month", month).execute()
        else:
            t.upsert({"year": year, "month": month, "inches": round(float(inches), 2), "updated_by": user,
                      "updated_at": datetime.utcnow().isoformat() + "Z"}, on_conflict="year,month").execute()
        return
    conn = _pump_sqlite()
    if inches is None:
        conn.execute("DELETE FROM farm_rainfall WHERE year = ? AND month = ?", (year, month))
    else:
        conn.execute("INSERT INTO farm_rainfall (year, month, inches, updated_by) VALUES (?, ?, ?, ?) "
                     "ON CONFLICT(year, month) DO UPDATE SET inches = excluded.inches, updated_by = excluded.updated_by",
                     (year, month, float(inches), user))
    conn.commit()
    conn.close()


@st.cache_data(ttl=6 * 3600, show_spinner=False)
def get_monthly_rainfall_open_meteo(year: int, lat: float = 36.68218, lon: float = -89.37869) -> dict:
    """{month: inches} for Jul-Oct of a year from Open-Meteo archive (same farm coords as hunt rainfall)."""
    import calendar
    start = date(year, 7, 1)
    end = min(date(year, 10, 31), club_today() - timedelta(days=1))
    if end < start:
        return {}
    try:
        r = requests.get(
            "https://archive-api.open-meteo.com/v1/archive"
            f"?latitude={lat}&longitude={lon}&start_date={start}&end_date={end}"
            "&daily=precipitation_sum&precipitation_unit=inch&timezone=America%2FChicago",
            timeout=15,
        )
        r.raise_for_status()
        daily = r.json().get("daily", {})
        out = {}
        for t, p in zip(daily.get("time") or [], daily.get("precipitation_sum") or []):
            m = int(t[5:7])
            out[m] = out.get(m, 0.0) + (p or 0.0)
        return {m: round(v, 2) for m, v in out.items()}
    except Exception:
        return {}


def _run_days(r: dict):
    try:
        if r.get("on_date") and r.get("off_date"):
            return (date.fromisoformat(str(r["off_date"])[:10]) - date.fromisoformat(str(r["on_date"])[:10])).days
    except Exception:
        pass
    return None


def _run_status(r: dict) -> str:
    d = _run_days(r)
    if d is not None:
        return f"{d} days"
    if r.get("on_date") and not r.get("off_date"):
        try:
            so_far = (club_today() - date.fromisoformat(str(r["on_date"])[:10])).days
            return f"running ({so_far} days so far)"
        except Exception:
            return "running"
    return "—"


def _fmt_t(v):
    return str(v)[:5] if v else ""


def _run_bounds(r: dict, now=None):
    """(start, end, running) datetimes for a well run. Missing on/off time -> midnight (date-only runs count days x 24).
    A run with no off date is still running and counts through now."""
    if not r.get("on_date"):
        return None
    def _dt(d, t):
        tt = str(t)[:5] if t else "00:00"
        return datetime.fromisoformat(f"{str(d)[:10]}T{tt}")
    try:
        start = _dt(r["on_date"], r.get("on_time"))
        if r.get("off_date"):
            return start, _dt(r["off_date"], r.get("off_time")), False
        return start, (now or datetime.now()), True
    except Exception:
        return None


def _run_hours(r: dict, since=None, now=None):
    b = _run_bounds(r, now)
    if not b:
        return None
    start, end, _ = b
    if since and start < since:
        start = since
    return max(0.0, (end - start).total_seconds() / 3600.0)


def _run_year(r: dict):
    for k in ("on_date", "off_date"):
        if r.get(k):
            return int(str(r[k])[:4])
    try:
        return int(str(r.get("created_at"))[:4])
    except Exception:
        return None


def well_run_form(prefix: str, existing: dict | None = None) -> dict | None:
    ex = existing or {}
    def _d(v):
        return date.fromisoformat(str(v)[:10]) if v else None
    def _t(v):
        return datetime.strptime(str(v)[:5], "%H:%M").time() if v else None
    well = st.selectbox("Well *", WELLS, index=WELLS.index(ex["well"]) if ex.get("well") in WELLS else 0, key=f"{prefix}_well")
    c1, c2 = st.columns(2)
    with c1:
        on_d = st.date_input("Turned on — date (optional)", value=_d(ex.get("on_date")), key=f"{prefix}_on_d")
        on_t = st.time_input("Turned on — time (optional)", value=_t(ex.get("on_time")), key=f"{prefix}_on_t")
    with c2:
        off_d = st.date_input("Turned off — date (optional)", value=_d(ex.get("off_date")), key=f"{prefix}_off_d")
        off_t = st.time_input("Turned off — time (optional)", value=_t(ex.get("off_time")), key=f"{prefix}_off_t")
    notes = st.text_area("Notes", value=ex.get("notes") or "", key=f"{prefix}_notes", height=80)
    return {
        "well": well,
        "on_date": on_d.isoformat() if on_d else None,
        "on_time": on_t.strftime("%H:%M") if on_t else None,
        "off_date": off_d.isoformat() if off_d else None,
        "off_time": off_t.strftime("%H:%M") if off_t else None,
        "notes": notes or "",
    }



# ========== MAINTENANCE (assets + maintenance log) ==========
SERVICE_TYPES = ["Oil change", "Filters", "Tires", "Battery", "Belt", "Grease/lube", "Inspection", "Repair", "Winterize", "Other"]
METER_UNITS = ["", "hours", "miles"]
DEFAULT_ASSETS = [("Yukon", None, "miles"), ("Power Unit", None, "hours"), ("Big Can-Am", 2023, "hours"),
                  ("Small Can-Am", 2025, "hours"), ("Boat Motor", None, "hours")]


def _maint_sqlite():
    conn = get_db_connection()
    conn.execute("""CREATE TABLE IF NOT EXISTS assets (id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL UNIQUE, model_year INTEGER, meter_unit TEXT, active INTEGER NOT NULL DEFAULT 1,
        notes TEXT DEFAULT '', purchase_date TEXT, purchase_price REAL,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP, updated_at TEXT DEFAULT CURRENT_TIMESTAMP)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS maintenance_log (id INTEGER PRIMARY KEY AUTOINCREMENT,
        asset_id INTEGER NOT NULL REFERENCES assets(id), service_date TEXT NOT NULL, service_type TEXT NOT NULL,
        meter_reading REAL, cost REAL, done_by TEXT, notes TEXT DEFAULT '', created_by TEXT,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP, updated_at TEXT DEFAULT CURRENT_TIMESTAMP)""")
    if conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0] == 0:
        conn.executemany("INSERT INTO assets (name, model_year, meter_unit) VALUES (?, ?, ?)", DEFAULT_ASSETS)
        conn.commit()
    return conn


def _maint_select(table: str) -> list[dict]:
    if use_supabase():
        return get_supabase_client().table(table).select("*").execute().data or []
    conn = _maint_sqlite()
    cur = conn.execute(f"SELECT * FROM {table}")
    cols = [d[0] for d in cur.description]
    rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    conn.close()
    return rows


def _maint_save(table: str, data: dict, row_id: int | None = None):
    data = dict(data)
    data["updated_at"] = datetime.utcnow().isoformat() + "Z"
    if use_supabase():
        t = get_supabase_client().table(table)
        (t.update(data).eq("id", row_id) if row_id else t.insert(data)).execute()
        return
    if "active" in data:
        data["active"] = 1 if data["active"] else 0
    conn = _maint_sqlite()
    if row_id:
        sets = ", ".join(f"{k} = ?" for k in data)
        conn.execute(f"UPDATE {table} SET {sets} WHERE id = ?", (*data.values(), row_id))
    else:
        conn.execute(f"INSERT INTO {table} ({', '.join(data)}) VALUES ({', '.join('?' * len(data))})", tuple(data.values()))
    conn.commit()
    conn.close()


def get_assets() -> list[dict]:
    rows = _maint_select("assets")
    for r in rows:
        r["active"] = bool(r.get("active"))
    return sorted(rows, key=lambda r: r.get("id") or 0)


def get_maintenance_log() -> list[dict]:
    rows = _maint_select("maintenance_log")
    rows.sort(key=lambda r: (str(r.get("service_date") or ""), r.get("id") or 0), reverse=True)
    return rows


def save_asset(data: dict, asset_id: int | None = None):
    _maint_save("assets", data, asset_id)


def save_maintenance(data: dict, log_id: int | None = None):
    _maint_save("maintenance_log", data, log_id)


def delete_maintenance(log_id: int):
    if use_supabase():
        get_supabase_client().table("maintenance_log").delete().eq("id", log_id).execute()
        return
    conn = _maint_sqlite()
    conn.execute("DELETE FROM maintenance_log WHERE id = ?", (log_id,))
    conn.commit()
    conn.close()


def _num(v):
    try:
        return float(v) if v is not None and str(v).strip() != "" else None
    except ValueError:
        return None


def _asset_label(a: dict) -> str:
    return f"{a['name']} ({a['model_year']})" if a.get("model_year") else a["name"]


def asset_form(prefix: str, existing: dict | None = None) -> dict:
    ex = existing or {}
    name = st.text_input("Asset name *", value=ex.get("name") or "", key=f"{prefix}_name")
    c1, c2, c3 = st.columns(3)
    my = c1.text_input("Model year (optional)", value=str(ex.get("model_year") or ""), key=f"{prefix}_my")
    unit = c2.selectbox("Meter unit", METER_UNITS, index=METER_UNITS.index(ex.get("meter_unit") or ""), key=f"{prefix}_unit")
    active = c3.checkbox("Active", value=ex.get("active", True), key=f"{prefix}_active")
    c4, c5 = st.columns(2)
    pd_v = ex.get("purchase_date")
    pdate = c4.date_input("Purchase date (optional)", value=date.fromisoformat(str(pd_v)[:10]) if pd_v else None, key=f"{prefix}_pdate")
    pprice = c5.text_input("Purchase price $ (optional)", value=str(ex.get("purchase_price") or ""), key=f"{prefix}_pprice")
    notes = st.text_area("Notes", value=ex.get("notes") or "", key=f"{prefix}_notes", height=70)
    my_v = _num(my)
    return {"name": name.strip(), "model_year": int(my_v) if my_v else None, "meter_unit": unit or None,
            "active": active, "purchase_date": pdate.isoformat() if pdate else None,
            "purchase_price": _num(pprice), "notes": notes or ""}


def maintenance_form(prefix: str, assets: list[dict], existing: dict | None = None) -> dict:
    ex = existing or {}
    ids = [a["id"] for a in assets]
    by_id = {a["id"]: a for a in assets}
    aid = st.selectbox("Asset *", ids, format_func=lambda i: _asset_label(by_id[i]),
                       index=ids.index(ex["asset_id"]) if ex.get("asset_id") in ids else 0, key=f"{prefix}_asset")
    c1, c2 = st.columns(2)
    sd = ex.get("service_date")
    sdate = c1.date_input("Service date *", value=date.fromisoformat(str(sd)[:10]) if sd else club_today(), key=f"{prefix}_date")
    stype = c2.selectbox("Service type *", SERVICE_TYPES,
                         index=SERVICE_TYPES.index(ex["service_type"]) if ex.get("service_type") in SERVICE_TYPES else 0, key=f"{prefix}_type")
    c3, c4, c5 = st.columns(3)
    unit = by_id[aid].get("meter_unit") or "hours/miles"
    meter = c3.text_input(f"Meter reading ({unit}, optional)", value=str(ex.get("meter_reading") or ""), key=f"{prefix}_meter")
    cost = c4.text_input("Cost $ (optional)", value=str(ex.get("cost") or ""), key=f"{prefix}_cost")
    by = c5.text_input("Done by (optional)", value=ex.get("done_by") or "", key=f"{prefix}_by")
    notes = st.text_area("Notes", value=ex.get("notes") or "", key=f"{prefix}_notes", height=70)
    return {"asset_id": aid, "service_date": sdate.isoformat(), "service_type": stype,
            "meter_reading": _num(meter), "cost": _num(cost), "done_by": by or None, "notes": notes or ""}


# Club users, stay-logged-in sessions, and login_events logging live in club_auth.py
# (shared with the native HTML login server).


def _read_auth_cookie() -> str | None:
    try:
        cookies = getattr(st.context, "cookies", None) or {}
        raw = cookies.get(AUTH_COOKIE)
    except Exception:
        raw = None
    if not raw:
        return None
    token = str(raw).strip()
    allowed = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_")
    if len(token) < 16 or any(c not in allowed for c in token):
        return None
    return token


def _inject_cookie_script(cookie: str) -> None:
    payload = json.dumps(cookie)
    components.html(
        f"""<!DOCTYPE html><html><body><script>
(function() {{
  var c = {payload};
  var secure = (window.location.protocol === 'https:') ? '; Secure' : '';
  c = c + secure;
  document.cookie = c;
  try {{ window.parent.document.cookie = c; }} catch (e) {{}}
}})();
</script></body></html>""",
        height=0,
        width=0,
    )


def _apply_pending_cookie_js() -> None:
    """Write or clear the stay-logged-in cookie in the browser (including iOS PWA)."""
    token = st.session_state.get("_pending_cookie_set")
    if token:
        max_age = AUTH_DAYS * 86400
        _inject_cookie_script(f"{AUTH_COOKIE}={token}; path=/; max-age={max_age}; SameSite=Lax")
        if _read_auth_cookie() == token:
            st.session_state.pop("_pending_cookie_set", None)
    if st.session_state.get("_pending_cookie_clear"):
        _inject_cookie_script(
            f"{AUTH_COOKIE}=; path=/; max-age=0; expires=Thu, 01 Jan 1970 00:00:00 GMT; SameSite=Lax"
        )
        if not _read_auth_cookie():
            st.session_state.pop("_pending_cookie_clear", None)


def _queue_cookie_set(token: str) -> None:
    st.session_state["_pending_cookie_set"] = token
    st.session_state.pop("_pending_cookie_clear", None)


def _queue_cookie_clear() -> None:
    st.session_state["_pending_cookie_clear"] = True
    st.session_state.pop("_pending_cookie_set", None)


def _establish_session(display: str, role: str, token: str | None = None) -> None:
    st.session_state.logged_in = True
    st.session_state.username = display
    st.session_state.role = role
    st.session_state.auth_token = token or ""


def try_restore_login_from_cookie() -> None:
    """Auto-login from a valid stay-logged-in cookie. Does not write login_events."""
    if st.session_state.get("logged_in"):
        return
    if st.session_state.get("_pending_cookie_clear"):
        return
    token = _read_auth_cookie()
    if not token:
        return
    row = lookup_auth_session(token)
    if not row:
        _queue_cookie_clear()
        return
    display = row["username"]
    role = _club_role(display)
    if not role:
        _queue_cookie_clear()
        return
    _establish_session(display, role, token)
    touch_auth_session(row.get("id"))


def logout_user() -> None:
    token = st.session_state.get("auth_token") or _read_auth_cookie()
    revoke_auth_session(token)
    _queue_cookie_clear()
    for k in ["logged_in", "username", "role", "auth_token"]:
        st.session_state[k] = "" if k != "logged_in" else False


def show_login():
    """Send unauthenticated visitors to the native HTML login page.

    The Streamlit form remains below as a fallback if /login is unreachable
    (for example, a raw `streamlit run` without nginx).
    """
    dest = "/logout" if _read_auth_cookie() else "/login"
    components.html(
        f"""<!DOCTYPE html><html><head>
<meta http-equiv="refresh" content="0;url={dest}">
</head><body>
<script>
(function () {{
  try {{
    if (window.top && window.top !== window.self) {{
      window.top.location.replace("{dest}");
    }} else {{
      window.location.replace("{dest}");
    }}
  }} catch (e) {{
    window.location.replace("{dest}");
  }}
}})();
</script>
<p><a href="{dest}">Continue to sign in</a></p>
</body></html>""",
        height=40,
    )
    st.markdown(f"Redirecting to [sign in]({dest})…")

    # Fallback Streamlit form (used only if the redirect above does not run)
    st.markdown("### Secure Club Access")
    with st.form("login"):
        u = st.text_input("Username", autocomplete="username")
        p = st.text_input("Password", type="password", autocomplete="current-password")
        stay = st.checkbox("Stay logged in", value=True)
        if st.form_submit_button("Login", use_container_width=True):
            result = authenticate(u, p)
            if result:
                key = result[0]
                rec = CLUB_USERS[key]
                display = _club_display_name(key)
                token = None
                if stay:
                    old = _read_auth_cookie()
                    if old:
                        revoke_auth_session(old)
                    token = issue_auth_session(display)
                    if token:
                        _queue_cookie_set(token)
                else:
                    old = _read_auth_cookie()
                    if old:
                        revoke_auth_session(old)
                    _queue_cookie_clear()
                _establish_session(display, rec["role"], token)
                record_login(display, login_key=key)
                st.rerun()
            else:
                print(_failed_login_log_line(u, "app fallback"), flush=True)
                st.error("Invalid login. Please use your assigned username and password.")
    st.caption("Sign in with your email or club username. Stay logged in keeps you signed in on this phone or computer for 30 days.")


# ---------------- MAIN APP ----------------
def render_today_numbers(df: pd.DataFrame) -> None:
    """Phone-first 'Today' card: today as ONE hunting day + season to date. Counts only, no names."""
    import html as _html

    today = club_today()
    t = rollup.today_summary(df, today)

    def cell(label: str, value, sub: str = "", wide: bool = False, big: bool = False) -> str:
        span = "grid-column: span 2;" if wide else ""
        size = "2.6rem" if big else "1.7rem"
        sub_html = f'<div style="font-size:.78rem;color:#84603A;margin-top:2px">{_html.escape(sub)}</div>' if sub else ""
        return (f'<div style="{span}background:#fff;border:1px solid #c5c0b0;border-left:4px solid #1B3A2A;'
                f'border-radius:10px;padding:8px 12px">'
                f'<div style="font-size:.75rem;color:#4a5c52;text-transform:uppercase;letter-spacing:.04em">{_html.escape(label)}</div>'
                f'<div style="font-size:{size};font-weight:700;color:#1B3A2A;line-height:1.15">{_html.escape(str(value))}</div>{sub_html}</div>')

    day_name = f"{today.strftime('%A, %b')} {today.day}"
    if t["has_today"]:
        hunts = t["today_hunts"]
        sub = f"{hunts} hunt{'s' if hunts != 1 else ''} · {t['today_locations']} · top: {t['today_top_species']}"
        cells = [cell("Ducks today", t["today_ducks"], sub, wide=True, big=True)]
    else:
        cells = [cell("Ducks today", 0, "No hunt logged yet today", wide=True, big=True)]
    best_day_sub = (f"{t['best_date'].strftime('%b')} {t['best_date'].day} — {t['best_locations']}"
                    if t["best_date"] is not None else "")
    best_hunt_sub = rollup.best_hunt_caption({"best_hunt_ducks": t["best_hunt_ducks"], "best_hunt_location": t["best_hunt_location"],
                                              "best_hunt_date": t["best_hunt_date"]})
    cells += [
        cell("Season total", f"{t['season_total']:,}", f"Season {t['season']}"),
        cell("Days hunted", t["season_days"]),
        cell("Avg birds / day", t["season_avg"]),
        cell("Best day", t["best_day"], best_day_sub),
        cell("Best hunt", t["best_hunt_ducks"], best_hunt_sub),
    ]
    st.markdown(
        f'<div id="dd-today" style="background:#F7F4EA;border:1px solid #c5c0b0;border-radius:14px;padding:12px 12px 14px 12px;margin:4px 0 14px 0">'
        f'<div style="font-size:1.15rem;font-weight:700;color:#1B3A2A;margin:0 2px 8px 2px">📅 Today — {_html.escape(day_name)}</div>'
        f'<div style="display:grid;grid-template-columns:1fr 1fr;gap:8px">{"".join(cells)}</div>'
        f'<div style="font-size:.78rem;color:#4a5c52;margin:8px 2px 0 2px">One date = one hunting day, however many places were hunted. '
        f'<a href="/notifications" target="_self" style="color:#1B3A2A;font-weight:600">🔔 Notifications</a></div></div>',
        unsafe_allow_html=True,
    )


def render_dog_retrieves_summary(df: pd.DataFrame) -> None:
    """Club-wide dog retrieves: one total plus per-dog totals (dogs, not people). Hidden until a hunt has dogs."""
    if df is None or df.empty or dogs_mod.COLUMN not in df.columns:
        return
    rows = dogs_mod.dog_totals(df[dogs_mod.COLUMN])
    total = sum(r["Retrieves"] for r in rows)
    if not any(r["Hunts"] for r in rows):
        return
    st.subheader("🐕 Dog Retrieves")
    c1, c2 = st.columns(2)
    c1.metric("Total Retrieves", f"{total:,}")
    c2.metric("Hunts With Dogs", int(sum(1 for v in df[dogs_mod.COLUMN] if v)))
    chart = pd.DataFrame(rows)
    fig = px.bar(chart, x="Dog", y="Retrieves", text_auto=True, hover_data=["Hunts"],
                 title="Retrieves by Dog", color_discrete_sequence=["#1B3A2A"])
    st.plotly_chart(fig, use_container_width=True)


YOY_COLORS = ["#1B3A2A", "#B5651D", "#3B6EA5", "#7A8450"]


def render_year_over_year(hunts_all: pd.DataFrame) -> None:
    """Year-over-year: past seasons (season_daily_harvest) vs seasons logged in the app. Per hunting day, no names."""
    hist = get_season_history_df()
    days = yoy.all_season_days(hunts_all, hist)
    try:
        import pressure_analytics as _pa
        days = _pa.season_days_with_pressure(days, hunts_all, hist)
    except Exception:
        pass
    seasons = sorted(days["season"].unique().tolist()) if not days.empty else []
    if len(seasons) < 2:
        return
    st.divider()
    st.subheader("📅 Year over Year")
    st.caption("Days hunted and average per day count regular-season days only; youth days are shown separately. Birds include youth birds. "
               "Club totals per hunting day (all blinds that day combined). Birds = ducks + geese. "
               "Past seasons come from the club's daily totals; this season comes from the hunt reports.")

    # ---- season summary: one cream card per season (fits an iPhone without sideways scrolling)
    cards = []
    for sname in seasons:
        sm = yoy.season_summary(days[days["season"] == sname])
        bd = sm["best_date"]
        best_txt = f"{sm['best']} ({bd.strftime('%b')} {bd.day})" if bd is not None else "—"
        youth_n = int(days.loc[days["season"] == sname, "youth"].sum())
        days_txt = f"{sm['days']}"
        youth_txt = f"<div style='font-size:.72rem;color:#5b5b52'>+{youth_n} youth day{'s' if youth_n != 1 else ''}</div>" if youth_n else ""
        cards.append(
            "<div style='background:#F7F4EA;border:1px solid #c5c0b0;border-radius:14px;padding:10px 12px;margin:0 0 10px 0;color:#1B3A2A'>"
            f"<div style='font-weight:700;font-size:1.05rem;margin-bottom:6px'>{sname}</div>"
            "<div style='display:grid;grid-template-columns:repeat(3,1fr);gap:6px 8px'>"
            f"<div><div style='font-size:.78rem'>Birds</div><div style='font-size:1.5rem;font-weight:700'>{sm['birds']:,}</div>"
            f"<div style='font-size:.72rem;color:#5b5b52'>{sm['ducks']} ducks + {sm['geese']} geese</div></div>"
            f"<div><div style='font-size:.78rem'>Days hunted</div><div style='font-size:1.5rem;font-weight:700'>{days_txt}</div>{youth_txt}</div>"
            f"<div><div style='font-size:.78rem'>Avg / day</div><div style='font-size:1.5rem;font-weight:700'>{sm['avg']}</div></div>"
            "</div>"
            f"<div style='font-size:.85rem;margin-top:6px'>Best day: <b>{best_txt}</b></div>"
            "</div>")
    st.markdown("".join(cards), unsafe_allow_html=True)

    cur, prev = seasons[-1], seasons[-2]
    cur_days = days[days["season"] == cur]
    prev_days = days[days["season"] == prev]

    # ---- same point last season
    as_of = pd.Timestamp(club_today())
    a = yoy.through_same_date(days, cur, as_of)
    b = yoy.through_same_date(days, prev, as_of)
    label = f"{pd.Timestamp(as_of).strftime('%b')} {pd.Timestamp(as_of).day}"
    st.markdown(f"**Same point last season — through {label}**")
    c1, c2, c3 = st.columns(3)
    c1.metric(f"{cur} birds", f"{a['birds']:,}", help=f"{a['days']} days hunted")
    diff = a["birds"] - b["birds"]
    c2.metric(f"{prev} birds", f"{b['birds']:,}", help=f"{b['days']} days hunted")
    pct = (diff / b["birds"] * 100) if b["birds"] else None
    c3.metric(f"{cur} vs {prev}", f"{diff:+,}", delta=(f"{pct:+.0f}%" if pct is not None else None), delta_color="normal")
    def _youth_note(x):
        return f" (+{x['youth_days']} youth)" if x.get("youth_days") else ""
    st.caption(f"Days hunted through {label} (regular season): {cur} {a['days']}{_youth_note(a)} · {prev} {b['days']}{_youth_note(b)}.")

    # ---- cumulative chart aligned by calendar (days since Nov 1)
    fig = px.line(title="Cumulative Birds by Season")
    for i, sname in enumerate(seasons):
        c = yoy.cumulative(days[days["season"] == sname])
        fig.add_scatter(x=c["idx"], y=c["cum"], mode="lines+markers", name=sname,
                        line=dict(color=YOY_COLORS[i % len(YOY_COLORS)], width=3),
                        customdata=[d.strftime("%b ") + str(d.day) for d in c["date"]],
                        hovertemplate="%{customdata}: %{y} birds<extra>" + sname + "</extra>")
    ticks = [(pd.Timestamp(2025, 11, 1) + pd.Timedelta(days=k)) for k in range(0, 93, 14)]
    fig.update_xaxes(tickvals=[k for k in range(0, 93, 14)],
                     ticktext=[t.strftime("%b ") + str(t.day) for t in ticks], title="Date")
    fig.update_yaxes(title="Birds (season to date)")
    fig.update_layout(legend_title_text="")
    st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": False})
    st.caption("Seasons are lined up by calendar date, so the same point of the season lines up across years.")

    # ---- monthly comparison
    m = yoy.monthly(days[days["season"].isin([prev, cur])])
    figm = px.bar(m, x="Month", y="Birds", color="Season", barmode="group", text_auto=True,
                  title="Birds by Month", color_discrete_sequence=YOY_COLORS,
                  category_orders={"Month": ["Nov", "Dec", "Jan"]})
    figm.update_layout(legend_title_text="")
    st.plotly_chart(figm, use_container_width=True, config={"displayModeBar": False})
    if pd.Timestamp(as_of).month == 12 or pd.Timestamp(as_of).month == 11:
        st.caption(f"{cur} is still in progress, so this month and later months are partial.")

    # ---- harvest vs weather across seasons
    st.markdown("**Harvest vs. weather, both seasons**")
    both = days[days["season"].isin([prev, cur])]
    wd = yoy.by_wind_direction(both)
    if not wd.empty:
        figw = px.bar(wd, x="Wind from", y="Avg birds / day", color="Season", barmode="group",
                      hover_data=["Days"], text="Days", title="Average Birds per Day by Wind Direction",
                      color_discrete_sequence=YOY_COLORS,
                      category_orders={"Wind from": yoy.DIR8_ORDER})
        figw.update_layout(legend_title_text="")
        st.plotly_chart(figw, use_container_width=True, config={"displayModeBar": False})
    tb = yoy.by_temp_band(both)
    if not tb.empty:
        figt = px.bar(tb, x="High temp", y="Avg birds / day", color="Season", barmode="group",
                      hover_data=["Days"], text="Days", title="Average Birds per Day by Daily High Temperature",
                      color_discrete_sequence=YOY_COLORS,
                      category_orders={"High temp": yoy.TEMP_BANDS})
        figt.update_layout(legend_title_text="")
        st.plotly_chart(figt, use_container_width=True, config={"displayModeBar": False})
    st.caption("Labels on the bars are the number of hunting days in that group. Weather for past seasons is the farm's weather for that date.")
    try:
        import pressure_analytics as _pa
        _pd = _pa.season_days_with_pressure(both, hunts_all, hist)
        _bp = _pa.by_phase_season(_pd)
        if not _bp.empty:
            st.plotly_chart(_phase_bar(_bp, "Average Birds per Day by Pressure Phase (label = days)", "Season"),
                            use_container_width=True, config={"displayModeBar": False})
            st.caption("Pressure phase at legal shooting time. Two seasons is a small sample.")
    except Exception:
        pass

    # ---- last season day by day
    with st.expander(f"{prev} day by day"):
        t = prev_days.copy()
        t["Date"] = t["date"].dt.strftime("%a %b ") + t["date"].dt.day.astype(str)
        t["Flags"] = [("Youth" if yy else "") + (" · " if yy and cc else "") + ("Corp" if cc else "")
                      for yy, cc in zip(t["youth"], t["corp"])]
        t["GeeseTxt"] = [f"{int(g)} {sp}".strip() if g else "" for g, sp in zip(t["geese"], t["geese_species"])]
        show = pd.DataFrame({
            "Date": t["Date"], "Birds": t["birds"],
            "Geese": t["GeeseTxt"],
            "Flags": [(f + (" · " if f and n else "") + n) for f, n in zip(t["Flags"], t["note"])],
            "Wind": [f"{int(v)} mph {d}" if pd.notna(v) and isinstance(d_, str) else "" for v, d_, d in zip(t["wind_mph"], t["wind_dir"], t["wind_dir"])],
            "Hi/Lo": [f"{int(h)}/{int(l)}" if pd.notna(h) and pd.notna(l) else "" for h, l in zip(t["high"], t["low"])],
            "River ft": t["river_ft"],
        })
        st.dataframe(show, hide_index=True, use_container_width=True)


def render_harvest_vs_weather(df: pd.DataFrame) -> None:
    """Harvest vs weather: per day (charts) and per hunt (table). Counts only, no hunter names.
    Hunts with missing / unverified weather are flagged and left out of the charts, never guessed."""
    st.subheader("🌤️ Harvest vs. Weather")
    h = rollup.weather_per_hunt(df)
    if "hunt_no" in df.columns and not h.empty:
        h["hunt_no"] = h["id"].map(dict(zip(df["id"], df["hunt_no"])))
    wd = rollup.weather_daily(df)
    if h.empty:
        st.info("No hunts to compare yet.")
        return
    st.caption("Each point is one hunting day (all hunts that day combined). Weather is the hunt report's own wind, "
               "high/low, river and rain, averaged across that day's hunts. The form's untouched 50°/35° counts as missing.")
    flagged = h[h["missing"] != ""]
    if len(flagged):
        with st.expander(f"⚠️ {len(flagged)} of {len(h)} hunts have missing or unverified weather (left out of those charts)"):
            fl = flagged.copy()
            fl["Date"] = fl["date"].dt.strftime("%b ") + fl["date"].dt.day.astype(str)
            _idc = "hunt_no" if "hunt_no" in fl.columns else "id"
            st.dataframe(fl[[_idc, "Date", "location", "ducks", "missing"]].rename(
                columns={_idc: "Hunt #", "location": "Location", "ducks": "Ducks", "missing": "Missing"}),
                hide_index=True, use_container_width=True)
            st.caption("Open View Hunt History to add or correct weather on a hunt.")
    show = wd.copy()
    show["Date"] = show["date"].dt.strftime("%b ") + show["date"].dt.day.astype(str)
    show = show[["Date", "locations", "hunts", "ducks", "high", "low", "wind_mph", "wind_dir", "river_ft", "rain", "missing"]]
    show.columns = ["Date", "Locations", "Hunts", "Ducks", "High °F", "Low °F", "Wind mph", "Wind dir", "River ft", "Rain in", "Missing"]
    st.dataframe(show, hide_index=True, use_container_width=True)

    metrics = [("🌡️ Temperature", "high", "High °F"), ("💨 Wind", "wind_mph", "Wind (mph)"),
               ("🌧️ Rain", "rain", "Rain (inches)"), ("🌊 River", "river_ft", "River (ft)")]
    tabs = st.tabs([m[0] for m in metrics] + ["🔵 Pressure"])
    with tabs[-1]:
        try:
            render_pressure_tab(df)
        except Exception as exc:
            st.caption(f"Pressure charts are unavailable right now ({type(exc).__name__}).")
    for tab, (_, col, label) in zip(tabs, metrics):
        with tab:
            d = wd.dropna(subset=[col]).copy()
            if d.empty:
                st.info(f"No days with a verified {label.split(' (')[0].lower()} reading yet.")
                continue
            d["Date"] = d["date"].dt.strftime("%b ") + d["date"].dt.day.astype(str)
            fig = px.scatter(d, x=col, y="ducks", text="Date", hover_data=["locations", "hunts"],
                             labels={col: label, "ducks": "Ducks (day total)"}, title=f"Ducks per day vs {label}")
            fig.update_traces(textposition="top center", marker={"size": 11, "color": "#1B3A2A"})
            st.plotly_chart(fig, use_container_width=True)
            st.caption(f"{len(d)} of {len(wd)} days have this reading. With only a handful of days, treat it as a hint, not a rule.")
            if col == "wind_mph":
                dd = wd.dropna(subset=["wind_dir"])
                if not dd.empty:
                    by = dd.groupby("wind_dir").agg(avg=("ducks", "mean"), days=("date", "count")).reset_index()
                    by["avg"] = by["avg"].round(1)
                    figd = px.bar(by, x="wind_dir", y="avg", text="days", labels={"wind_dir": "Wind direction", "avg": "Avg ducks / day"},
                                  title="Average ducks per day by wind direction (label = days)")
                    st.plotly_chart(figd, use_container_width=True)
    with st.expander("Per-hunt weather and ducks"):
        ph = h.copy()
        ph["Date"] = ph["date"].dt.strftime("%b ") + ph["date"].dt.day.astype(str)
        ph["High/Low"] = ph.apply(lambda r: f"{int(r['high'])}/{int(r['low'])}" if r["temps_ok"] else "—", axis=1)
        _idc = "hunt_no" if "hunt_no" in ph.columns else "id"
        st.dataframe(ph[[_idc, "Date", "location", "ducks", "wind_text", "High/Low", "river_ft", "rain", "missing"]].rename(
            columns={_idc: "Hunt #", "location": "Location", "ducks": "Ducks", "wind_text": "Wind", "river_ft": "River ft",
                     "rain": "Rain in", "missing": "Missing"}), hide_index=True, use_container_width=True)


def render_season_over_season(hunts_all: pd.DataFrame) -> None:
    """Reports tab: daily tracking year over year + Season over Season CSV / PDF downloads. Per hunting day, no names."""
    hist = get_season_history_df()
    days = yoy.all_season_days(hunts_all, hist)
    try:
        import pressure_analytics as _pa
        days = _pa.season_days_with_pressure(days, hunts_all, hist)
    except Exception:
        pass
    cur, prev = sos.season_pair(days)
    if not cur or not prev:
        return
    as_of = pd.Timestamp(club_today())
    st.divider()
    st.subheader("📆 Season over Season")
    st.caption(f"Daily tracking, year over year: each date of {cur} lined up with the same calendar date of {prev}. "
               "Club totals per hunting day (all blinds combined). Birds = ducks + geese. Days hunted and average per day "
               "count regular-season days only; youth days are shown separately.")
    t = sos.today_line(days, cur, prev, as_of)
    label = f"{as_of.strftime('%b')} {as_of.day}"
    pct = f" ({t['pct']:+d}%)" if t["pct"] is not None else ""
    status = "even with last year" if t["status"] == "even" else f"{abs(t['diff'])} {t['status']}{pct}"
    def _yn(n):
        return f" (+{n} youth)" if n else ""
    st.markdown(
        "<div style='background:#F7F4EA;border:1px solid #c5c0b0;border-left:5px solid #1B3A2A;border-radius:12px;"
        "padding:10px 12px;margin:4px 0 10px 0;color:#1B3A2A'>"
        f"<div style='font-size:.8rem'>Today ({label}) vs same day last year</div>"
        f"<div style='font-size:1.35rem;font-weight:700'>{t['cur_birds']} vs {t['prev_birds']} birds · {status}</div>"
        f"<div style='font-size:.78rem;color:#5b5b52'>{cur}: {t['cur_days']} days{_yn(t['cur_youth_days'])} · "
        f"{prev}: {t['prev_days']} days{_yn(t['prev_youth_days'])}</div></div>",
        unsafe_allow_html=True)

    track = sos.daily_tracking(days, cur, prev, as_of)
    # compact chart: daily bars for both seasons + running-total lines
    from plotly.subplots import make_subplots
    fig = make_subplots(specs=[[{"secondary_y": True}]])
    xs = [pd.Timestamp(d) for d in track["cur_date"]]
    fig.add_bar(x=xs, y=[v if pd.notna(v) else None for v in track["cur_birds"]], name=f"{cur} daily",
                marker_color=YOY_COLORS[0], secondary_y=False)
    fig.add_bar(x=xs, y=[v if pd.notna(v) else None for v in track["prev_birds"]], name=f"{prev} daily",
                marker_color="#E0B48A", secondary_y=False)
    fig.add_scatter(x=xs, y=[v if pd.notna(v) else None for v in track["cur_run"]], name=f"{cur} running total",
                    mode="lines+markers", line=dict(color=YOY_COLORS[0], width=2.5), marker=dict(size=4), secondary_y=True)
    fig.add_scatter(x=xs, y=[v if pd.notna(v) else None for v in track["prev_run"]], name=f"{prev} running total",
                    mode="lines+markers", line=dict(color=YOY_COLORS[1], width=2.5, dash="dash"), marker=dict(size=4),
                    secondary_y=True)
    fig.add_vline(x=(as_of + pd.Timedelta(hours=12)).timestamp() * 1000, line_dash="dot", line_color="#5b5b52")
    fig.add_annotation(x=as_of + pd.Timedelta(hours=12), y=1.0, yref="paper", text="today", showarrow=False,
                       font=dict(size=10, color="#5b5b52"), xanchor="left")
    fig.update_layout(barmode="group", height=400, bargap=0.15,
                      legend=dict(orientation="h", yanchor="top", y=-0.12, x=0, title_text="", font=dict(size=10)),
                      margin=dict(t=30, l=10, r=10, b=10), hovermode="x unified")
    fig.update_xaxes(tickformat="%b %-d")
    fig.update_yaxes(title_text="Birds / day", secondary_y=False, rangemode="tozero")
    fig.update_yaxes(title_text="Running total", secondary_y=True, showgrid=False, rangemode="tozero")
    st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": False})

    st.markdown("**Day by day**")
    st.caption("Each date shows that day's birds on the first line and the season running total underneath. "
               "+/− is this season's running total minus last season's on the same calendar date. "
               "– means that season did not hunt that date.")
    st.markdown(sos.table_html(track, cur, prev, as_of), unsafe_allow_html=True)

    st.markdown("**Downloads**")
    stamp = as_of.strftime("%Y%m%d")
    st.download_button("⬇️ Day-by-day CSV (with weather)", sos.csv_bytes(track, cur, prev),
                       f"DD_Season_over_Season_Daily_{cur}_vs_{prev}_{stamp}.csv", "text/csv",
                       use_container_width=True, key="sos_csv",
                       help="The day-by-day table plus wind, high/low, river and rain for both seasons")
    if st.button("📄 Build Season over Season PDF", key="sos_pdf_btn", use_container_width=True,
                 help="Summary cards, same-point comparison, cumulative, monthly and weather charts, daily tracking"):
        with st.spinner("Building PDF…"):
            try:
                import reports  # noqa: F401  (charts)
                st.session_state["sos_pdf"] = sos.build_sos_pdf(days, as_of)
            except Exception as e:
                st.error(f"Could not build the PDF: {e}")
    if st.session_state.get("sos_pdf"):
        st.download_button("⬇️ Download Season over Season PDF", st.session_state["sos_pdf"],
                           f"DD_Season_over_Season_{cur}_vs_{prev}_{stamp}.pdf", "application/pdf",
                           use_container_width=True, type="primary", key="sos_pdf_dl")


def gather_report_data() -> dict:
    """Live data for reports.py, from the same getters the pages use."""
    runs = get_well_runs()
    overrides = get_rainfall_overrides()
    this_year = club_today().year
    years = sorted({y for y in (_run_year(r) for r in runs) if y} | {y for y, _ in overrides}
                   | set(range(this_year - 2, this_year + 1)))
    rain = {}
    for y in years:
        auto = get_monthly_rainfall_open_meteo(y)
        vals, src = {}, {}
        for m in RAIN_MONTHS:
            if (y, m) in overrides:
                vals[m], src[m] = overrides[(y, m)], "gauge"
            elif m in auto:
                vals[m], src[m] = auto[m], "auto"
        rain[y] = {"vals": vals, "src": src}
    return {
        "surveys": get_all_wildlife_surveys_df(),
        "farm_activities": get_farm_activities(),
        "farm_plans": {this_year: get_farm_plans_for_year(this_year)},
        "farm_year": this_year,
        "well_runs": runs,
        "rainfall": rain,
        "assets": get_assets(),
        "maintenance_log": get_maintenance_log(),
    }


def build_report_file(kind: str, hunts: pd.DataFrame, season: str) -> tuple[bytes, str, str]:
    """Build one report on demand. reports.py (and matplotlib) load only here."""
    import gc
    import reports

    slug = "All_Seasons" if season == "All" else season
    stamp = club_today().strftime("%Y%m%d")
    pdf = "application/pdf"
    try:
        if kind == "master":
            data = gather_report_data()
            data["hunts"] = hunts
            out, _skipped = reports.build_master_report(data, season)
            return out, f"DD_Master_Report_{slug}_{stamp}.pdf", pdf
        if kind == "club":
            return reports.build_club_report(hunts, season), f"DD_Club_Report_{slug}_{stamp}.pdf", pdf
        if kind == "history_pdf":
            return reports.build_history_report(hunts, season), f"DD_Hunt_History_{slug}_{stamp}.pdf", pdf
        if kind == "history_xlsx":
            return (reports.build_excel_workbook(hunts, season), f"DD_Hunt_History_{slug}_{stamp}.xlsx",
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        if kind == "ebird_pdf":
            return reports.build_ebird_report(hunts, season), f"DD_eBird_Checklist_{slug}_{stamp}.pdf", pdf
        if kind == "ebird_csv":
            h = hunts if season == "All" else hunts[hunts["season"] == season]
            return reports.ebird_csv(h).encode("utf-8"), f"dd_lodge_ebird_checklist_{slug}_{stamp}.csv", "text/csv"
        raise ValueError(f"Unknown report: {kind}")
    finally:
        gc.collect()


def main():
    init_db()

    # Session state for auth
    if "logged_in" not in st.session_state:
        st.session_state.logged_in = False
        st.session_state.username = ""
        st.session_state.role = ""
        st.session_state.auth_token = ""

    try_restore_login_from_cookie()
    _apply_pending_cookie_js()

    if not st.session_state.logged_in:
        show_login()
        return

    # Sidebar
    st.sidebar.title("🦆 Navigation")
    pages = ["Dashboard", "Submit Hunting Report", "Season Analytics", "View Hunt History", "Wildlife Survey", "Farm Plans", "Pumping", "Maintenance", "Reports & Exports", "Manage Data"]
    page = st.sidebar.radio("Go to", pages, index=0)

    st.sidebar.divider()
    st.sidebar.success(f"👤 {st.session_state.username} ({st.session_state.role})")
    if st.sidebar.button("🔄 Refresh", use_container_width=True):
        try:
            st.cache_data.clear()
        except Exception:
            pass
        st.rerun()
    st.sidebar.markdown(
        '<a href="/logout" target="_self" style="display:block;text-align:center;'
        "background:#1B3A2A;color:#F7F4EA;padding:0.55rem 0.75rem;border-radius:0.5rem;"
        'text-decoration:none;font-weight:600;margin:0.25rem 0;">Logout</a>',
        unsafe_allow_html=True,
    )

    st.sidebar.caption("📱 Mobile-friendly • Install as PWA via browser menu for app-like experience on phone/tablet.")

    is_admin = st.session_state.role == "admin"

    # ========== DASHBOARD ==========
    if page == "Dashboard":
        # Header with logo on the right
        col1, col2 = st.columns([4, 1])
        with col1:
            st.title(APP_TITLE)
        with col2:
            if LOGO_PATH.exists():
                st.image(str(LOGO_PATH), width=90)
        st.caption("Your digital hunting journal • Track • Analyze • Remember every flight")

        df = get_all_hunts_df()
        try:
            render_today_numbers(df)
        except Exception as exc:  # never let the Today card take the dashboard down
            st.caption(f"Today's numbers are unavailable right now ({type(exc).__name__}).")
        if df.empty:
            st.info("No hunts yet. Submit your first report or load sample data in Manage Data.")
            return

        # Season filter
        seasons = sorted(df["season"].dropna().unique().tolist(), reverse=True)
        selected_season = st.selectbox("Filter by Season", ["All"] + seasons, index=0)
        if selected_season != "All":
            df = df[df["season"] == selected_season]

        # Club rollups are per hunting DAY (one date = one day, however many places were hunted)
        stats = rollup.period_stats(df)
        daily = rollup.daily_rollup(df)

        c1, c2, c3 = st.columns(3)
        c1.metric("Total Ducks", f"{stats['total']:,}")
        c2.metric("Days Hunted", stats["days"])
        c3.metric("Avg Birds / Day", f"{stats['avg_per_day']}")
        c4, c5 = st.columns(2)
        c4.metric("Best Day", stats["best_day"])
        if stats["best_date"] is not None:
            c4.caption(f"{stats['best_date'].strftime('%b')} {stats['best_date'].day} — {stats['best_locations']} (whole day)")
        c5.metric("Best Hunt", stats["best_hunt_ducks"])
        if stats["best_hunt_ducks"]:
            c5.caption(f"{rollup.best_hunt_caption(stats)} (one hunt)")
        st.caption("Days count a whole day, however many places were hunted. Best Hunt is the single biggest hunt report.")

        st.divider()
        st.subheader("📊 Species Distribution")
        species_totals = {sp: int(df[SPECIES_COLS[sp]].sum()) for sp in SPECIES if SPECIES_COLS[sp] in df.columns}
        species_totals = {k: v for k, v in species_totals.items() if v > 0}
        if species_totals:
            fig = px.pie(values=list(species_totals.values()), names=list(species_totals.keys()),
                         title="Harvest by Species", color_discrete_sequence=px.colors.sequential.Blues_r)
            fig.update_traces(textposition="inside", textinfo="percent+label")
            st.plotly_chart(fig, use_container_width=True)
        else:
            st.write("No species data.")

        st.subheader("🕒 Recent Activity")
        recent = rollup.recent_days(daily, 5).copy()
        recent["Top Species"] = recent.apply(rollup.top_species_label, axis=1)
        recent["Date"] = recent["date"].dt.strftime("%b ") + recent["date"].dt.day.astype(str)
        recent = recent[["Date", "locations", "hunts", "hunter_count", "ducks", "Top Species"]].copy()
        recent.columns = ["Date", "Locations", "Hunts", "Hunters", "Ducks", "Top Species"]
        st.dataframe(recent, use_container_width=True, hide_index=True)
        st.caption("One row per day. Ducks are the day's combined total; Hunters counts each person once per day.")

    # ========== SUBMIT ==========
    elif page == "Submit Hunting Report":
        if not is_admin:
            st.warning("🔒 Viewer mode — you can view but not submit new reports.")
            st.stop()

        st.title("📝 Submit Hunting Report")
        st.caption("Matches your original paper form.")

        # ==================== NEW AUTO-FILL SECTION ====================
        # Initialize session state keys before date-driven rain auto-fill
        if "auto_river_level" not in st.session_state:
            st.session_state.auto_river_level = ""
        if "auto_wind" not in st.session_state:
            st.session_state.auto_wind = ""
        if "auto_temp_high" not in st.session_state:
            st.session_state.auto_temp_high = 50
        if "auto_temp_low" not in st.session_state:
            st.session_state.auto_temp_low = 35
        if "auto_rainfall" not in st.session_state:
            st.session_state.auto_rainfall = 0.0
        if "rainfall_autofill_date" not in st.session_state:
            st.session_state.rainfall_autofill_date = None

        st.markdown("### 🌧️ Auto Weather")
        st.caption(
            "Rainfall fills automatically when you pick a hunt date "
            "(so far today, or the full day if the date is past). "
            "Use Auto Weather for river level, temp, and wind — you can still edit everything below."
        )

        st.caption("Wind, high/low and river level left blank (or high/low left at 50/35) are filled from the farm for the hunt date when you save.")
        col_date, col_btn = st.columns([1.8, 2.2])
        with col_date:
            hunt_date = st.date_input("Hunt Date *", value=club_today(), key="hunt_date_input")
        # A different hunt date starts from a clean slate so one day's weather is never carried onto another day
        if st.session_state.get("weather_form_date") != hunt_date:
            st.session_state.auto_wind = ""
            st.session_state.auto_river_level = ""
            st.session_state.auto_temp_high = 50
            st.session_state.auto_temp_low = 35
            st.session_state.weather_tapped_date = None
            st.session_state.weather_form_date = hunt_date
            st.session_state.auto_pressure = ""
            st.session_state.auto_pressure_note = ""
        with col_btn:
            if st.button("🔄 Auto Weather", use_container_width=True, type="secondary"):
                with st.spinner("Contacting New Madrid gauge + Open-Meteo for your farm..."):
                    river_val = get_river_level_usgs(hunt_date)
                    weather = get_weather_open_meteo(hunt_date)
                    rain_only = get_rainfall_open_meteo(hunt_date)

                    updated = []
                    if river_val:
                        st.session_state.auto_river_level = river_val
                        updated.append("River Level")
                    if weather:
                        st.session_state.auto_wind = weather["wind"]
                        st.session_state.auto_temp_high = weather["temp_high"]
                        st.session_state.auto_temp_low = weather["temp_low"]
                        st.session_state.weather_tapped_date = hunt_date
                        updated.append("Weather (temp + wind)")
                    # Prefer rain-only helper (correct inches); fall back to weather dict
                    if rain_only is not None:
                        st.session_state.auto_rainfall = rain_only
                        st.session_state.rainfall_autofill_date = hunt_date
                        updated.append("Rainfall")
                    elif weather and weather.get("rainfall") is not None:
                        st.session_state.auto_rainfall = weather.get("rainfall", 0.0)
                        st.session_state.rainfall_autofill_date = hunt_date
                        updated.append("Rainfall")
                    # Barometric pressure at legal shooting time (30 min before sunrise), Sikeston KSIK then Open-Meteo
                    _pres = lookup_pressure_cached(hunt_date.isoformat())
                    if _pres and _pres.get("pressure_inhg") is not None:
                        st.session_state.auto_pressure = f"{float(_pres['pressure_inhg']):.2f}"
                        st.session_state.auto_pressure_note = pressure_mod.describe_reading(_pres)
                        updated.append("Pressure")

                    if updated:
                        st.success(f"✅ {' + '.join(updated)} loaded from {hunt_date}. You can still edit the values below.")
                    else:
                        st.warning("No data available for this date yet. Please enter the fields manually.")

        # Rain-only auto-fill when the hunt date changes (not continuous live weather)
        if st.session_state.rainfall_autofill_date != hunt_date:
            rain_val = get_rainfall_open_meteo(hunt_date)
            if rain_val is not None:
                st.session_state.auto_rainfall = rain_val
            st.session_state.rainfall_autofill_date = hunt_date

        # ==================== DOGS (outside the form so a tapped dog shows its stepper right away) ====================
        # A fresh key version after each successful save makes the Dogs card start empty again
        # (so a second hunt that day doesn't re-save the previous hunt's dogs). Edit hunt is untouched.
        _dogs_gen = int(st.session_state.get("dogs_new_gen", 0))
        dog_counts = render_dog_retrieves_input(key_prefix=f"dogs_new_{_dogs_gen}")

        # ==================== SUBMIT FORM ====================
        with st.form("submit_form", clear_on_submit=False):
            c2, c3 = st.columns(2)
            with c2:
                location = location_picker(label="Location / Blind *", key_prefix="submit_loc")
            with c3:
                wind = st.text_input("Wind", value=st.session_state.auto_wind, placeholder="NW 10-15 mph gusty")

            c4, c5, c6 = st.columns(3)
            with c4:
                temp_high = st.number_input("High °F", -20, 110, value=st.session_state.auto_temp_high, step=1)
            with c5:
                temp_low = st.number_input("Low °F", -20, 110, value=st.session_state.auto_temp_low, step=1)
            with c6:
                river_level = st.text_input("River Level", value=st.session_state.auto_river_level, placeholder="Normal 7.2 ft - falling")

            # Rainfall row
            rainfall = st.number_input("Rainfall (inches)", min_value=0.0, max_value=20.0, value=float(st.session_state.auto_rainfall), step=0.1, format="%.2f")

            # Barometric pressure row (optional; blank is filled on save)
            pressure_text = st.text_input(
                "Barometric pressure (inHg)", value=st.session_state.get("auto_pressure", ""), placeholder="30.10",
                help="At legal shooting time (30 min before sunrise). Leave blank and it fills in when you save.",
            )
            if st.session_state.get("auto_pressure_note") and st.session_state.get("auto_pressure"):
                st.caption("⏱️ " + st.session_state.auto_pressure_note)
            else:
                st.caption("Pressure is read at legal shooting time (30 min before sunrise) from Sikeston airport, "
                           "or Open-Meteo if Sikeston is missing. Leave it blank to fill it when you save.")

            st.subheader("👥 Hunters (one per line)")
            hunters_text = st.text_area("Hunters", height=80, placeholder="Jeff Utley\nMike Thompson")

            st.subheader("🦆 Species Harvested")
            species_counts = render_species_input_grid(key_prefix="new")

            st.subheader("📝 Notes")
            notes = st.text_area("Notes / Comments", height=100, placeholder="Memorable moments, conditions...")

            submitted = st.form_submit_button("✅ SUBMIT HUNT REPORT", use_container_width=True, type="primary")

        render_save_messages(st.session_state.pop("_hunt_saved_msgs", None))

        if submitted:
            hunters_list = [h.strip() for h in hunters_text.split("\n") if h.strip()]
            if not location:
                st.error("Location is required — pick a spot from the list or choose Other and type one.")
                st.stop()
            data = {
                "date": st.session_state.hunt_date_input.isoformat(),
                "location": location,
                "wind": wind.strip(),
                "temp_high": int(temp_high),
                "temp_low": int(temp_low),
                "river_level": river_level.strip(),
                "rainfall": float(rainfall),
                "notes": notes.strip(),
                "dog_retrieves": dict(dog_counts),
            }
            for sp in SPECIES:
                data[SPECIES_COLS[sp]] = species_counts.get(sp, 0)

            # Same sources as the Auto Weather button, but only blank fields are filled (typed values are never overwritten).
            # A failed lookup never blocks the save.
            weather_filled, weather_missing = [], []
            _hd = st.session_state.hunt_date_input
            try:
                with st.spinner("Filling blank weather from the farm..."):
                    data, weather_filled, weather_missing = weather_fill.fill_blank_weather(
                        data,
                        lambda: get_weather_open_meteo(_hd),
                        lambda: get_river_level_usgs(_hd),
                        auto_weather_tapped=(st.session_state.get("weather_tapped_date") == _hd),
                    )
            except Exception:
                pass

            _p_status = "missing"
            try:
                _pf, _p_status = pressure_fields_for_save(pressure_text, data["date"])
                data.update(_pf)
            except Exception:
                data.update(pressure_mod.db_fields_full(None))

            try:
                new_id = add_hunt(data, hunters_list)
                notify_new_hunt_async(new_id, st.session_state.username)
                hunt_total = sum(species_counts.values())
                try:
                    _saved_no = hunt_numbers.hunt_no(get_all_hunts_df(), new_id, default=new_id)
                except Exception:
                    _saved_no = new_id
                _save_msgs = [("success", f"🎉 Hunt #{_saved_no} saved! Hunt total: {hunt_total} ducks")]
                if dog_counts and not data.get("_dog_retrieves_skipped"):
                    _save_msgs.append(("info", "🐕 Dog retrieves saved: " + dogs_mod.format_dogs(dog_counts)))
                if data.get("_dog_retrieves_skipped"):
                    _save_msgs.append(("warning", "The hunt saved, but dog retrieves couldn't be stored yet (the database update for dogs hasn't been applied)."))
                if weather_filled:
                    _save_msgs.append(("info", "Filled from the farm for " + data["date"] + ": " + ", ".join(weather_filled) + "."))
                if weather_missing:
                    _save_msgs.append(("caption", "Couldn't load " + ", ".join(weather_missing) + " for this date, so it was saved as entered. You can add it later from View Hunt History."))
                if data.get("pressure_inhg") is not None:
                    _save_msgs.append(("info", "Pressure: " + pressure_mod.format_pressure(data, with_source=True) + "."))
                elif _p_status == "missing":
                    _save_msgs.append(("caption", "Couldn't load barometric pressure for this date, so it was saved blank. You can add it later from View Hunt History."))
                try:
                    day_df = get_all_hunts_df()
                    day_df = day_df[day_df["date"].dt.strftime("%Y-%m-%d") == data["date"]]
                    if len(day_df) > 1:
                        _save_msgs.append(("info", f"Day total: {int(day_df['daily_total'].sum())} from {len(day_df)} hunts on {data['date']}"))
                except Exception:
                    pass
                if not dog_counts:
                    render_save_messages(_save_msgs)

                # Keep this hunt date's weather in the form so a second hunt starts with the day's wind / temps / river
                # (instead of blank wind + 50/35). A new hunt date resets it (see weather_form_date above).
                st.session_state.auto_wind = data.get("wind") or ""
                st.session_state.auto_river_level = data.get("river_level") or ""
                st.session_state.auto_temp_high = int(data.get("temp_high", 50))
                st.session_state.auto_temp_low = int(data.get("temp_low", 35))
                st.session_state.auto_rainfall = float(data.get("rainfall", 0.0) or 0.0)
                if data.get("pressure_inhg") is not None:
                    st.session_state.auto_pressure = f"{float(data['pressure_inhg']):.2f}"
                if "High/Low" in weather_filled:
                    st.session_state.weather_tapped_date = _hd   # temps now came from the farm (even if 50/35): not the untouched default
                # Dogs card: start empty on the next run (new widget keys), so a second hunt that day doesn't
                # re-save the previous hunt's dogs. The confirmations are kept in session state and shown
                # below the form after the rerun.
                if dog_counts:
                    st.session_state["dogs_new_gen"] = _dogs_gen + 1
                    for _k in [k for k in list(st.session_state.keys()) if str(k).startswith(f"dogs_new_{_dogs_gen}_")]:
                        st.session_state.pop(_k, None)
                    st.session_state["_hunt_saved_msgs"] = _save_msgs
                    st.rerun()
            except Exception as e:
                st.error(f"Save failed: {e}")

    # ========== WILDLIFE SURVEY ==========
    elif page == "Wildlife Survey":
        if not is_admin:
            st.warning("🔒 Viewer mode — you can view surveys but not submit.")
            st.stop()

        st.title("🦌 Wildlife Survey")
        st.caption("Quick scouting log — tap what you saw, no counts required. Separate from harvest reports.")

        with st.form("wildlife_survey_form", clear_on_submit=True):
            c1, c2 = st.columns(2)
            with c1:
                survey_date = st.date_input("Date", value=club_today(), key="survey_date")
            with c2:
                location = location_picker(
                    label="Location *",
                    key_prefix="survey_loc",
                    options=WILDLIFE_LOCATION_OPTIONS,
                )

            observers = st.text_input("Who was out (optional)", placeholder="Jeff, Adam…")

            st.subheader("What did you see?")
            st.caption("Same ducks as Submit Report, plus deer & turkey. Check anything that showed — totals don't matter.")
            ducks = st.multiselect("Ducks / geese", SPECIES, key="survey_ducks")
            big = st.multiselect("Big game", ["Deer", "Turkey"], key="survey_big")
            other_raw = st.text_input(
                "Other species (optional)",
                placeholder="Coyote, eagle, beaver… comma-separated",
                key="survey_other",
            )
            notes = st.text_area("Notes (optional)", height=80, placeholder="Activity, wind, anything worth remembering…")
            survey_pressure_text = st.text_input(
                "Barometric pressure (inHg, optional)", value="", placeholder="Leave blank to fill automatically",
                help="At legal shooting time (30 min before sunrise) on the survey date.",
            )
            st.caption("Pressure is read at legal shooting time (30 min before sunrise) and filled in when you save if left blank.")

            submitted = st.form_submit_button("✅ SAVE SURVEY", use_container_width=True, type="primary")

        if submitted:
            other_list = [x.strip() for x in other_raw.split(",") if x.strip()]
            species_list = list(ducks) + list(big) + other_list
            # No required counts — blank sighting list is fine; only location is required
            if not location:
                st.error("Pick a location (or Other and type one).")
            else:
                try:
                    _spf, _sp_status = pressure_fields_for_save(survey_pressure_text, survey_date.isoformat())
                    sid = add_wildlife_survey(
                        survey_date=survey_date.isoformat(),
                        location=location,
                        species_list=species_list,
                        observers=observers,
                        notes=notes,
                        created_by=st.session_state.username,
                        pressure=_spf,
                    )
                    seen = ", ".join(species_list) if species_list else "nothing tagged"
                    try:
                        notify_new_survey_async(sid, st.session_state.username)
                    except Exception:
                        pass
                    _p_txt = pressure_mod.format_pressure(_spf, with_source=True)
                    st.success(f"Survey #{sid} saved — {location}: {seen}" + (f" · Pressure {_p_txt}" if _p_txt else ""))
                except Exception as e:
                    st.error(f"Save failed: {e}")

        st.divider()
        st.subheader("Recent surveys")
        sdf = get_all_wildlife_surveys_df()
        if sdf.empty:
            st.info("No wildlife surveys yet.")
        else:
            show = sdf[["id", "survey_date", "location", "species_seen", "observers", "notes"]].copy()
            show.columns = ["ID", "Date", "Location", "Seen", "Who", "Notes"]
            if "pressure_inhg" in sdf.columns:
                show.insert(3, "Pressure", [pressure_mod.format_pressure(r) or "—" for _, r in sdf.iterrows()])
            st.dataframe(show, use_container_width=True, hide_index=True)
            if is_admin and not sdf.empty:
                del_id = st.selectbox(
                    "Delete a survey",
                    [None] + sdf["id"].tolist(),
                    format_func=lambda x: "—" if x is None else f"#{x} • {sdf[sdf.id==x].survey_date.values[0]} • {sdf[sdf.id==x].location.values[0]}",
                )
                if del_id and st.button("🗑️ Delete selected survey", type="secondary"):
                    delete_wildlife_survey(int(del_id))
                    st.success(f"Deleted survey #{del_id}")
                    st.rerun()

    # ========== FARM PLANS ==========
    elif page == "Farm Plans":
        st.title("🗺️ Farm Plans")
        st.caption("Yearly notes per spot — planting, water, food plots, and what to remember.")

        year = st.number_input(
            "Year",
            min_value=2000,
            max_value=2100,
            value=club_today().year,
            step=1,
            key="farm_plan_year",
        )
        year = int(year)

        # Master schematic — same every year (does not change with Year)
        overview_path = FARM_MAPS_DIR / "overview-labeled-key.png"
        if overview_path.exists():
            st.image(
                str(overview_path),
                caption="Master schematic (same every year)",
                use_container_width=True,
            )
        else:
            st.caption("Overview map not found in farm_maps/.")

        # Food-plot planting map — one file per year when available
        planting_path = None
        for ext in (".jpeg", ".jpg", ".png", ".webp"):
            candidate = FARM_MAPS_DIR / f"{year}-planting-map{ext}"
            if candidate.exists():
                planting_path = candidate
                break
        if planting_path is not None:
            st.image(
                str(planting_path),
                caption=f"{year} food plot planting map",
                use_container_width=True,
            )
        else:
            st.info(
                f"No food plot planting map for {year} yet "
                f"(add `farm_maps/{year}-planting-map.jpeg` when you have it)."
            )

        st.subheader("🚜 Field work log")
        st.caption("Planting, coffee bean spraying, brushing, and disking dates.")
        acts = get_farm_activities()
        this_year = club_today().year
        cols = st.columns(len(FARM_ACTIVITIES))
        for c, a in zip(cols, FARM_ACTIVITIES):
            ds = [str(r["activity_date"])[:10] for r in acts if r["activity"] == a and r["year"] == this_year]
            c.metric(f"Last {a} ({this_year})", max(ds) if ds else "—")
        with st.expander("➕ Log field work", expanded=False):
            with st.form("fa_add_form", clear_on_submit=True):
                new = farm_activity_form("fa_add")
                if st.form_submit_button("💾 Save", use_container_width=True):
                    try:
                        new["created_by"] = st.session_state.username
                        save_farm_activity(new)
                        st.success("Saved")
                        st.rerun()
                    except Exception as e:
                        st.error(f"Save failed: {e}")
        if not acts:
            st.info("No field work logged yet.")
        else:
            f1, f2 = st.columns(2)
            fa_years = sorted({r["year"] for r in acts} | {this_year}, reverse=True)
            fy = f1.selectbox("Year", ["All"] + fa_years, index=1, key="fa_filter_year")
            fact = f2.selectbox("Activity", ["All"] + FARM_ACTIVITIES, key="fa_filter_act")
            shown = [r for r in acts if (fy == "All" or r["year"] == fy) and (fact == "All" or r["activity"] == fact)]
            st.dataframe(pd.DataFrame([{"Date": str(r["activity_date"])[:10], "Activity": r["activity"],
                                        "Field / area": r.get("field") or "", "Notes": r.get("notes") or ""}
                                       for r in shown], columns=["Date", "Activity", "Field / area", "Notes"]),
                         use_container_width=True, hide_index=True)
            labels = {f"{str(r['activity_date'])[:10]} — {r['activity']} {r.get('field') or ''} (#{r['id']})": r for r in acts}
            pick = st.selectbox("Edit or delete an entry", list(labels), key="fa_pick")
            sel = labels[pick]
            t_e, t_d = st.tabs(["✏️ Edit", "🗑️ Delete"])
            with t_e:
                with st.form(f"fa_edit_{sel['id']}"):
                    upd = farm_activity_form(f"fa_edit_{sel['id']}", sel)
                    if st.form_submit_button("💾 Update", use_container_width=True):
                        try:
                            save_farm_activity(upd, act_id=sel["id"])
                            st.success("Updated")
                            st.rerun()
                        except Exception as e:
                            st.error(f"Update failed: {e}")
            with t_d:
                if st.button("🗑️ Delete this entry", key=f"fa_del_{sel['id']}", use_container_width=True):
                    try:
                        delete_farm_activity(sel["id"])
                        st.success("Deleted")
                        st.rerun()
                    except Exception as e:
                        st.error(f"Delete failed: {e}")
        st.divider()

        plans = get_farm_plans_for_year(year)

        st.subheader(f"Plot notes — {year}")
        st.caption(
            f"These notes are for {year} only. Change the year above to see other years. "
            "Save per plot as you go."
        )

        for loc in FARM_PLAN_LOCATIONS:
            st.markdown(f"**{loc}**")
            notes_key = f"farm_plan_notes_{year}_{loc}"
            if notes_key not in st.session_state:
                st.session_state[notes_key] = plans.get(loc, "")

            st.text_area(
                f"Notes — {loc}",
                key=notes_key,
                height=120,
                label_visibility="collapsed",
                placeholder="Planting, flooding, food plot mix, observations…",
            )
            if st.button("💾 Save", key=f"farm_plan_save_{year}_{loc}", use_container_width=True):
                try:
                    upsert_farm_plan(
                        year=year,
                        location=loc,
                        notes=st.session_state.get(notes_key, ""),
                        updated_by=st.session_state.username,
                    )
                    st.success(f"Saved {loc} for {year}")
                except Exception as e:
                    st.error(f"Save failed: {e}")
            st.divider()

    elif page == "Pumping":
        st.title("💧 Pumping")
        st.caption("Farm wells (Main and South Block) and Jul–Oct farm rainfall by year. Dates and times are optional.")
        tab_runs, tab_rain = st.tabs(["🚰 Farm Wells", "🌧️ Rainfall"])
        runs = get_well_runs()
        overrides = get_rainfall_overrides()
        run_years = {y for y in (_run_year(r) for r in runs) if y}
        years = sorted(run_years | {y for y, _ in overrides} | set(range(club_today().year - 2, club_today().year + 1)), reverse=True)

        def _rain_for(y):
            auto = get_monthly_rainfall_open_meteo(y)
            vals, src = {}, {}
            for m in RAIN_MONTHS:
                if (y, m) in overrides:
                    vals[m], src[m] = overrides[(y, m)], "gauge"
                elif m in auto:
                    vals[m], src[m] = auto[m], "auto"
            return vals, src


        with tab_runs:
            col_wells, col_strategy = st.columns([2, 1], gap="large")
            with col_strategy:
                with st.container(border=True):
                    st.subheader("Strategy")
                    st.markdown(
                        "- Once a field has reached the Top Board, you should consider it full unless you can stay overnight.\n"
                        "- Ideally, members should go every three days to check.\n"
                        "- Always pump into Pool 1 or Money. That gives you more options, as the well will produce more water than can go through the gate.\n"
                        "- Make sure all inner gates have all boards removed.\n"
                        "- Remember South Block does not need more than 12 days."
                    )
            with col_wells:
                with st.expander("➕ Add well run", expanded=False):
                    with st.form("pump_add_form", clear_on_submit=True):
                        new = well_run_form("pump_add")
                        if st.form_submit_button("💾 Save run", use_container_width=True):
                            try:
                                new["created_by"] = st.session_state.username
                                new_run_id = save_well_run(new)
                                if new_run_id is not None:
                                    try:
                                        notify_new_pumping_async(new_run_id, st.session_state.username)
                                    except Exception:
                                        pass
                                st.success("Well run saved")
                                st.rerun()
                            except Exception as e:
                                st.error(f"Save failed: {e}")
                if not runs:
                    st.info("No well runs yet.")
                else:
                    st.dataframe(pd.DataFrame([{
                        "Year": _run_year(r), "Well": r.get("well"),
                        "Turned on": f"{r.get('on_date') or ''} {_fmt_t(r.get('on_time'))}".strip(),
                        "Turned off": f"{r.get('off_date') or ''} {_fmt_t(r.get('off_time'))}".strip(),
                        "Days run": _run_status(r),
                        "Total Runtime (hrs)": (round(_run_hours(r), 1) if _run_hours(r) is not None else None),
                        "Notes": r.get("notes") or "",
                    } for r in runs]), use_container_width=True, hide_index=True)
                    labels = {f"{r.get('well')} — on {r.get('on_date') or '?'} (#{r['id']})": r for r in runs}
                    pick = st.selectbox("Edit or delete a run", list(labels), key="pump_pick")
                    sel = labels[pick]
                    t_edit, t_del = st.tabs(["✏️ Edit", "🗑️ Delete"])
                    with t_edit:
                        with st.form(f"pump_edit_{sel['id']}"):
                            upd = well_run_form(f"pump_edit_{sel['id']}", sel)
                            if st.form_submit_button("💾 Update run", use_container_width=True):
                                try:
                                    save_well_run(upd, run_id=sel["id"])
                                    st.success("Updated")
                                    st.rerun()
                                except Exception as e:
                                    st.error(f"Update failed: {e}")
                    with t_del:
                        if st.button("🗑️ Delete this run", key=f"pump_del_{sel['id']}", use_container_width=True):
                            try:
                                delete_well_run(sel["id"])
                                st.success("Deleted")
                                st.rerun()
                            except Exception as e:
                                st.error(f"Delete failed: {e}")

            st.subheader("Pumping by year")
            wrows = []
            for y in years:
                row = {"Year": y}
                for w in WELLS:
                    wr = [r for r in runs if r.get("well") == w and _run_year(r) == y]
                    days = 0
                    for r in wr:
                        d = _run_days(r)
                        if d is None and r.get("on_date") and not r.get("off_date"):
                            d = (club_today() - date.fromisoformat(str(r["on_date"])[:10])).days
                        days += d or 0
                    ons = sorted(str(r["on_date"])[:10] for r in wr if r.get("on_date"))
                    row[f"{w} days"] = days
                    row[f"{w} first on"] = ons[0] if ons else ""
                wrows.append(row)
            st.dataframe(pd.DataFrame(wrows), use_container_width=True, hide_index=True)
            st.caption("Pumping days include runs still going (counted through today). Total Runtime (hrs) = turned off minus turned on; a missing time counts as midnight, and a run with no off date counts through now.")

        with tab_rain:
            st.caption("Jul–Oct farm rainfall (inches). Auto-filled from Open-Meteo; gauge readings override. Current October is partial through yesterday.")
            rrows = []
            for y in years:
                vals, src = _rain_for(y)
                row = {"Year": y}
                for m, name in RAIN_MONTHS.items():
                    row[name] = round(vals[m], 2) if m in vals else None
                row["Total"] = round(sum(vals.values()), 2) if vals else None
                gauges = [RAIN_MONTHS[m] for m in src if src[m] == "gauge"]
                row["Gauge overrides"] = ", ".join(gauges)
                rrows.append(row)
            st.dataframe(pd.DataFrame(rrows), use_container_width=True, hide_index=True)
            st.markdown("**Enter or edit a gauge reading**")
            ry = int(st.number_input("Year", min_value=2000, max_value=2100, value=club_today().year, step=1, key="pump_rain_year"))
            vals, src = _rain_for(ry)
            st.caption("Auto-filled from Open-Meteo for the farm. Enter a gauge reading to override; clear it to go back to auto.")
            for m, name in RAIN_MONTHS.items():
                c1, c2, c3 = st.columns([2, 2, 1])
                auto_v = get_monthly_rainfall_open_meteo(ry).get(m)
                c1.metric(name, f'{vals[m]:.2f}"' if m in vals else "—", src.get(m, ""))
                ov = c2.text_input(f"Gauge override (in) — {name}", value=str(overrides.get((ry, m), "")),
                                   key=f"pump_ov_{ry}_{m}", placeholder=f"auto {auto_v}" if auto_v is not None else "")
                if c3.button("💾", key=f"pump_ov_save_{ry}_{m}"):
                    try:
                        set_rainfall_override(ry, m, float(ov) if ov.strip() else None, st.session_state.username)
                        st.success(f"Saved {name} {ry}")
                        st.rerun()
                    except ValueError:
                        st.error("Enter inches as a number, e.g. 2.4")
                    except Exception as e:
                        st.error(f"Save failed: {e}")
            if vals:
                st.markdown(f'**Jul–Oct total {ry}: {sum(vals.values()):.2f}"**')


    elif page == "Maintenance":
        st.title("🔧 Maintenance")
        st.caption("Service log for the club's equipment, last service per asset, and cost of ownership.")
        assets = get_assets()
        log = get_maintenance_log()
        by_id = {a["id"]: a for a in assets}
        active_assets = [a for a in assets if a["active"]] or assets
        t_log, t_last, t_cost, t_own, t_assets = st.tabs(["📋 Log", "🕒 Last Service", "💵 Costs by Year", "🏷️ Cost of Ownership", "🚜 Assets"])

        with t_log:
            if assets:
                with st.expander("➕ Add maintenance entry", expanded=False):
                    with st.form("maint_add_form", clear_on_submit=True):
                        new = maintenance_form("maint_add", active_assets)
                        if st.form_submit_button("💾 Save entry", use_container_width=True):
                            try:
                                new["created_by"] = st.session_state.username
                                save_maintenance(new)
                                st.success("Entry saved")
                                st.rerun()
                            except Exception as e:
                                st.error(f"Save failed: {e}")
            names = ["All assets"] + [_asset_label(a) for a in assets]
            filt = st.selectbox("Filter by asset", names, key="maint_filter")
            shown = log if filt == "All assets" else [r for r in log if _asset_label(by_id.get(r["asset_id"], {"name": "?"})) == filt]
            if not shown:
                st.info("No maintenance entries yet.")
            else:
                st.dataframe(pd.DataFrame([{
                    "Date": str(r["service_date"])[:10], "Asset": _asset_label(by_id[r["asset_id"]]) if r["asset_id"] in by_id else "?",
                    "Type": r["service_type"], "Meter": _num(r.get("meter_reading")), "Cost $": _num(r.get("cost")),
                    "Done by": r.get("done_by") or "", "Notes": r.get("notes") or "",
                } for r in shown]), use_container_width=True, hide_index=True)
                labels = {f"{str(r['service_date'])[:10]} — {by_id.get(r['asset_id'], {'name': '?'})['name']} — {r['service_type']} (#{r['id']})": r for r in shown}
                sel = labels[st.selectbox("Edit or delete an entry", list(labels), key="maint_pick")]
                te, td = st.tabs(["✏️ Edit", "🗑️ Delete"])
                with te:
                    with st.form(f"maint_edit_{sel['id']}"):
                        upd = maintenance_form(f"maint_edit_{sel['id']}", assets, sel)
                        if st.form_submit_button("💾 Update entry", use_container_width=True):
                            try:
                                save_maintenance(upd, log_id=sel["id"])
                                st.success("Updated")
                                st.rerun()
                            except Exception as e:
                                st.error(f"Update failed: {e}")
                with td:
                    if st.button("🗑️ Delete this entry", key=f"maint_del_{sel['id']}", use_container_width=True):
                        try:
                            delete_maintenance(sel["id"])
                            st.success("Deleted")
                            st.rerun()
                        except Exception as e:
                            st.error(f"Delete failed: {e}")

        with t_last:
            rows = []
            for a in assets:
                ar = [r for r in log if r["asset_id"] == a["id"]]
                last = ar[0] if ar else None
                rows.append({"Asset": _asset_label(a), "Active": "Yes" if a["active"] else "No",
                             "Last service": str(last["service_date"])[:10] if last else "—",
                             "Type": last["service_type"] if last else "",
                             "Meter": f"{_num(last.get('meter_reading')):g} {a.get('meter_unit') or ''}".strip() if last and _num(last.get("meter_reading")) is not None else "",
                             "Days since": (club_today() - date.fromisoformat(str(last["service_date"])[:10])).days if last else None})
            st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)
            pu = next((a for a in assets if a["name"].strip().lower() == "power unit"), None)
            if pu:
                pul = [r for r in log if r["asset_id"] == pu["id"]]
                runs_all = get_well_runs()
                if pul:
                    last_d = date.fromisoformat(str(pul[0]["service_date"])[:10])
                    since = datetime.combine(last_d, datetime.min.time())
                    hrs = sum(h for h in (_run_hours(r, since=since) for r in runs_all
                                          if _run_bounds(r) and _run_bounds(r)[1] > since) if h)
                    st.metric("Power Unit hours since last service", f"{hrs:,.1f} hrs",
                              f"since {last_d} ({pul[0]['service_type']})", delta_color="off")
                else:
                    hrs = sum(h for h in (_run_hours(r) for r in runs_all) if h)
                    st.metric("Power Unit hours (no service logged yet)", f"{hrs:,.1f} hrs", delta_color="off")
                st.caption("Power Unit hours = total well runtime (Main + South Block, from the Pumping tab) from the start of the last Power Unit service date, including any run still going.")

        with t_cost:
            if not log:
                st.info("No costs recorded yet.")
            else:
                df = pd.DataFrame([{"Asset": _asset_label(by_id[r["asset_id"]]) if r["asset_id"] in by_id else "?",
                                    "Year": int(str(r["service_date"])[:4]), "Cost": _num(r.get("cost")) or 0.0} for r in log])
                pv = df.pivot_table(index="Asset", columns="Year", values="Cost", aggfunc="sum", fill_value=0.0)
                pv.columns = [str(c) for c in pv.columns]
                pv["Total"] = pv.sum(axis=1)
                st.dataframe(pv.round(2), use_container_width=True)

        with t_own:
            rows = []
            for a in assets:
                ar = [r for r in log if r["asset_id"] == a["id"]]
                maint = sum(_num(r.get("cost")) or 0.0 for r in ar)
                price = _num(a.get("purchase_price"))
                rows.append({"Asset": _asset_label(a), "Purchased": str(a.get("purchase_date") or "")[:10],
                             "Purchase $": price, "Maintenance $": round(maint, 2),
                             "Total cost $": round((price or 0.0) + maint, 2)})
            st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)
            if assets:
                pick = st.selectbox("Per-year breakdown for", [a["id"] for a in assets],
                                    format_func=lambda i: _asset_label(by_id[i]), key="maint_own_pick")
                a = by_id[pick]
                price = _num(a.get("purchase_price")) or 0.0
                yearly = {}
                for r in log:
                    if r["asset_id"] == pick:
                        y = int(str(r["service_date"])[:4])
                        yearly[y] = yearly.get(y, 0.0) + (_num(r.get("cost")) or 0.0)
                py = int(str(a["purchase_date"])[:4]) if a.get("purchase_date") else None
                years = sorted(set(yearly) | ({py} if py else set()))
                run, out = price, []
                for y in years:
                    run += yearly.get(y, 0.0)
                    out.append({"Year": y, "Purchase $": price if y == py else None,
                                "Maintenance $": round(yearly.get(y, 0.0), 2), "Running total $": round(run, 2)})
                if out:
                    st.dataframe(pd.DataFrame(out), use_container_width=True, hide_index=True)
                else:
                    st.info("No purchase info or maintenance costs for this asset yet.")
                if not py and price:
                    st.caption("Add a purchase date to place the purchase price in a year; it's included in the running total from the start.")

        with t_assets:
            with st.expander("➕ Add asset", expanded=False):
                with st.form("asset_add_form", clear_on_submit=True):
                    na = asset_form("asset_add")
                    if st.form_submit_button("💾 Save asset", use_container_width=True):
                        if not na["name"]:
                            st.error("Name is required")
                        else:
                            try:
                                save_asset(na)
                                st.success("Asset added")
                                st.rerun()
                            except Exception as e:
                                st.error(f"Save failed: {e}")
            st.dataframe(pd.DataFrame([{"Asset": a["name"], "Model year": a.get("model_year"), "Meter": a.get("meter_unit") or "",
                                        "Purchased": str(a.get("purchase_date") or "")[:10], "Purchase $": _num(a.get("purchase_price")),
                                        "Active": "Yes" if a["active"] else "No", "Notes": a.get("notes") or ""} for a in assets]),
                         use_container_width=True, hide_index=True)
            if assets:
                aid = st.selectbox("Edit asset (uncheck Active to deactivate)", [a["id"] for a in assets],
                                   format_func=lambda i: _asset_label(by_id[i]), key="asset_pick")
                with st.form(f"asset_edit_{aid}"):
                    ua = asset_form(f"asset_edit_{aid}", by_id[aid])
                    if st.form_submit_button("💾 Update asset", use_container_width=True):
                        if not ua["name"]:
                            st.error("Name is required")
                        else:
                            try:
                                save_asset(ua, asset_id=aid)
                                st.success("Updated")
                                st.rerun()
                            except Exception as e:
                                st.error(f"Update failed: {e}")

    # ========== HISTORY ==========
    elif page == "View Hunt History":
        st.title("📜 Hunt History")
        st.caption("Browse, search, edit, or delete entries.")

        df = get_all_hunts_df()
        if df.empty:
            st.info("No hunts logged yet.")
            return

        # Filters
        with st.expander("🔍 Filters"):
            seasons = ["All"] + sorted(df["season"].dropna().unique().tolist(), reverse=True)
            sf = st.selectbox("Season", seasons, index=0)
            loc_q = st.text_input("Location contains...")
            if sf != "All":
                df = df[df["season"] == sf]
            if loc_q:
                df = df[df["location"].str.contains(loc_q, case=False, na=False)]

        _no = "hunt_no" if "hunt_no" in df.columns else "id"
        display_cols = [_no, "date", "season", "location", "daily_total", "hunters", "wind", "river_level"]
        disp = df[display_cols].copy()
        disp.columns = ["Hunt #", "Date", "Season", "Location", "Ducks", "Hunters", "Wind", "River"]
        if "pressure_inhg" in df.columns:
            disp["Pressure (inHg)"] = [f"{float(v):.2f}" if pressure_mod._num_or_none(v) is not None else "—"
                                      for v in df["pressure_inhg"]]
        disp["Date"] = pd.to_datetime(disp["Date"], errors="coerce").dt.strftime("%Y-%m-%d")
        if dogs_mod.COLUMN in df.columns:
            disp["Dogs"] = df[dogs_mod.COLUMN].apply(dogs_mod.format_dogs)
        st.dataframe(disp, use_container_width=True, hide_index=True)
        st.caption("Hunt # counts hunts in date order across all seasons, starting at 1 with the earliest hunt.")

        csv_df = df.copy()
        if dogs_mod.COLUMN in csv_df.columns:
            csv_df[dogs_mod.COLUMN] = csv_df[dogs_mod.COLUMN].apply(lambda d: json.dumps(d) if d else "")
        if "hunt_no" in csv_df.columns and "id" in csv_df.columns:
            # users see the chronological Hunt #; the internal database id is left out of the download
            csv_df = csv_df.drop(columns=["id"]).rename(columns={"hunt_no": "Hunt #"})
            csv_df = csv_df[["Hunt #"] + [c for c in csv_df.columns if c != "Hunt #"]]
        csv = csv_df.to_csv(index=False)
        st.download_button("⬇️ Download CSV", csv, f"hunt_log_{datetime.now().strftime('%Y%m%d')}.csv", "text/csv")

        st.divider()
        st.subheader("🔧 Manage Selected Hunt")

        if not df.empty:
            sel_id = st.selectbox("Select Hunt", df["id"].tolist(),
                                  format_func=lambda x: f"Hunt #{hunt_numbers.hunt_no(df, x, default=x)} • {pd.to_datetime(df[df.id==x].date.values[0]).strftime('%Y-%m-%d')} • {df[df.id==x].location.values[0] or 'No loc'} ({int(df[df.id==x].daily_total.values[0])} ducks)")
            sel_no = hunt_numbers.hunt_no(df, sel_id, default=sel_id)

            if sel_id:
                details = get_hunt_details(sel_id)
                tab1, tab2, tab3 = st.tabs(["📋 Details", "✏️ Edit", "🗑️ Delete"])

                with tab1:
                    st.markdown(f"**Hunt #{sel_no}** — {details.get('date')} ({details.get('season', 'N/A')})")
                    st.write(f"**Location:** {details.get('location') or '—'}")
                    st.write(f"**Weather:** {details.get('wind') or '—'} | High {details.get('temp_high')}° / Low {details.get('temp_low')}° | River: {details.get('river_level') or '—'}")
                    _p_line = pressure_mod.describe_reading(details)
                    st.write(f"**Pressure:** {_p_line or '—'}")
                    st.write(f"**Hunters:** {', '.join(details.get('hunters', [])) or '—'}")
                    _dog_line = dogs_mod.format_dogs(details.get("dog_retrieves"))
                    st.write(f"**🐕 Dog retrieves:** {_dog_line or '—'}")
                    if details.get("notes"):
                        st.info(details["notes"])

                with tab2:
                    if not is_admin:
                        st.warning("Viewers cannot edit.")
                    else:
                        e_dogs = render_dog_retrieves_input(details.get("dog_retrieves"), key_prefix=f"dogs_edit_{sel_id}")
                        with st.form(f"edit_{sel_id}"):
                            e_date = st.date_input("Date", value=datetime.strptime(details["date"], "%Y-%m-%d").date())
                            e_loc = location_picker(
                                label="Location *",
                                current=details.get("location") or "",
                                key_prefix=f"edit_loc_{sel_id}",
                            )
                            e_wind = st.text_input("Wind", value=details.get("wind") or "")
                            ec1, ec2, ec3 = st.columns(3)
                            with ec1: e_high = st.number_input("High °F", value=details.get("temp_high") or 50)
                            with ec2: e_low = st.number_input("Low °F", value=details.get("temp_low") or 35)
                            with ec3: e_river = st.text_input("River Level", value=details.get("river_level") or "")
                            _old_p = details.get("pressure_inhg")
                            e_pressure = st.text_input(
                                "Barometric pressure (inHg)",
                                value=(f"{float(_old_p):.2f}" if _old_p is not None and _old_p == _old_p else ""),
                                placeholder="Leave blank to fill automatically", key=f"edit_pressure_{sel_id}",
                                help="At legal shooting time (30 min before sunrise). Clear it to look it up again.",
                            )
                            e_hunters = st.text_area("Hunters (one per line)", value="\n".join(details.get("hunters", [])), height=70)
                            e_notes = st.text_area("Notes", value=details.get("notes") or "", height=80)

                            st.subheader("Species Counts")
                            curr_counts = {sp: details.get(SPECIES_COLS[sp], 0) for sp in SPECIES}
                            e_counts = render_species_input_grid(defaults=curr_counts, key_prefix=f"edit_{sel_id}")

                            if st.form_submit_button("💾 Save Changes"):
                                e_h_list = [h.strip() for h in e_hunters.split("\n") if h.strip()]
                                if not e_loc:
                                    st.error("Location is required — pick a spot or choose Other and type one.")
                                    st.stop()
                                edit_data = {
                                    "date": e_date.isoformat(), "location": e_loc, "wind": e_wind.strip(),
                                    "temp_high": int(e_high), "temp_low": int(e_low),
                                    "river_level": e_river.strip(), "notes": e_notes.strip(),
                                    "dog_retrieves": dict(e_dogs),
                                }
                                for sp in SPECIES:
                                    edit_data[SPECIES_COLS[sp]] = e_counts.get(sp, 0)
                                try:
                                    _epf, _ = pressure_fields_for_save(e_pressure, edit_data["date"], existing=details)
                                    edit_data.update(_epf)
                                except Exception:
                                    pass
                                try:
                                    update_hunt(sel_id, edit_data, e_h_list)
                                    st.success("Updated!")
                                    st.rerun()
                                except Exception as ex:
                                    st.error(f"Update error: {ex}")

                with tab3:
                    if not is_admin:
                        st.warning("Viewers cannot delete.")
                    else:
                        st.error("Permanent delete!")
                        if st.checkbox(f"Confirm delete Hunt #{sel_no}"):
                            if st.button("🗑️ DELETE HUNT", type="secondary"):
                                delete_hunt(sel_id)
                                st.success("Deleted.")
                                st.rerun()

    # ========== ANALYTICS ==========
    elif page == "Season Analytics":
        st.title("📈 Season Analytics & Trends")
        df = get_all_hunts_df()
        if df.empty:
            st.info("Add hunts to see trends.")
            return

        seasons = ["All"] + sorted(df["season"].dropna().unique().tolist(), reverse=True)
        sel_season = st.selectbox("Season", seasons, index=0)
        if sel_season != "All":
            df = df[df["season"] == sel_season]

        daily = rollup.daily_rollup(df)

        st.subheader("Daily Bag Trend")
        daily_plot = daily.rename(columns={"ducks": "Ducks", "date": "Date", "locations": "Locations", "hunts": "Hunts"})
        fig = px.line(daily_plot, x="Date", y="Ducks", markers=True, hover_data=["Locations", "Hunts"],
                      title="Ducks per Hunting Day")
        st.plotly_chart(fig, use_container_width=True)

        st.subheader("🏆 Top 5 Days")
        top = rollup.top_days(daily, 5).copy()
        top["date"] = top["date"].dt.strftime("%b. %d")
        top = top[["date", "locations", "hunts", "hunter_count", "ducks"]]
        top.columns = ["Date", "Locations", "Hunts", "Hunters", "Ducks"]
        st.dataframe(top, hide_index=True, use_container_width=True)

        st.subheader("Weekly Totals")
        weekly = rollup.weekly_rollup(daily).rename(columns={"ducks": "Ducks", "days": "Days Hunted"})
        fig_bar = px.bar(weekly, x="Week", y="Ducks", text_auto=True, hover_data=["Days Hunted"], title="Ducks by Week")
        st.plotly_chart(fig_bar, use_container_width=True)

        try:
            render_dog_retrieves_summary(df)
        except Exception as exc:
            st.caption(f"Dog retrieves are unavailable right now ({type(exc).__name__}).")

        try:
            render_year_over_year(get_all_hunts_df())
        except Exception as exc:
            st.caption(f"Year over year is unavailable right now ({type(exc).__name__}).")

        st.divider()
        try:
            render_harvest_vs_weather(df)
        except Exception as exc:
            st.caption(f"Harvest vs. weather is unavailable right now ({type(exc).__name__}).")

    # ========== REPORTS ==========
    elif page == "Reports & Exports":
        st.title("📊 Reports & Exports")
        st.caption("Reports with the app's charts, cards and tables — built from live data when you tap a button.")

        df = get_all_hunts_df()
        if df.empty:
            st.info("No data for reports yet.")
            return

        hunts_all = df
        seasons = ["All"] + sorted(df["season"].dropna().unique().tolist(), reverse=True)
        sel_s = st.selectbox("Season for report", seasons, index=0)
        if sel_s != "All":
            df = df[df["season"] == sel_s]

        period_label = sel_s if sel_s != "All" else "All Seasons"

        st.subheader("📄 Reports with charts")
        st.caption(
            f"Hunting sections use **{period_label}**. The Master Report also covers wildlife surveys, "
            "farm plans, pumping, rainfall and maintenance (all years)."
        )
        report_buttons = [
            ("master", "🗂️ Master Report (PDF)", "Everything in the app in one PDF"),
            ("club", "📄 Club Report (PDF)", "Dashboard, analytics, breakdowns and hunt log"),
            ("history_pdf", "📋 Hunt History (PDF)", "Pivot charts and tables plus the full hunt log"),
            ("history_xlsx", "📊 Hunt History (Excel, with charts)", "Spreadsheet with built-in charts"),
            ("ebird_pdf", "🐦 eBird Checklist (PDF)", "Species summary with charts"),
            ("ebird_csv", "🐦 eBird Checklist (CSV)", "For importing into eBird"),
        ]
        bcols = st.columns(2)
        for i, (rkey, rlabel, rhelp) in enumerate(report_buttons):
            if bcols[i % 2].button(rlabel, key=f"rep_btn_{rkey}", help=rhelp, use_container_width=True):
                st.session_state.pop("report_ready", None)
                with st.spinner("Building report…"):
                    try:
                        payload, fname, mime = build_report_file(rkey, hunts_all, sel_s)
                        st.session_state["report_ready"] = {
                            "season": sel_s, "label": rlabel, "data": payload, "name": fname, "mime": mime,
                        }
                    except Exception as e:
                        st.error(f"Could not build the report: {e}")
        ready = st.session_state.get("report_ready")
        if ready and ready.get("season") == sel_s:
            st.success(f"{ready['label']} is ready.")
            st.download_button(
                f"⬇️ Download {ready['name']}", ready["data"], ready["name"], ready["mime"],
                use_container_width=True, type="primary", key="rep_download",
            )

        render_season_over_season(hunts_all)

        st.info("**eBird tip:** The CSV is formatted for easy import into eBird. Adjust 'Protocol' or add exact location coordinates as needed before uploading.")

        st.divider()
        st.subheader("📋 Hunt History Pivot")
        st.caption("Full hunt log for the selected season — click any column header to sort. Use the pivot below to roll up by location or season (per hunting day).")

        history = build_hunt_history_table(df)
        st.dataframe(
            history,
            use_container_width=True,
            hide_index=True,
            height=min(520, 40 + 35 * max(len(history), 1)),
        )
        st.download_button(
            "⬇️ Download hunt history CSV",
            history.to_csv(index=False),
            f"dd_hunt_history_{datetime.now().strftime('%Y%m%d')}.csv",
            "text/csv",
            use_container_width=True,
            key="dl_hunt_history_pivot",
        )

        st.subheader("🔁 Pivot summary")
        st.caption("Rolled up per hunting day: Days Hunted counts distinct dates; Hunter-Days counts each person once per day.")
        group_by = st.selectbox("Group by", ["Location", "Season"], key="reports_pivot_group")
        pivot = rollup.location_pivot(df) if group_by == "Location" else rollup.season_pivot(df)
        st.dataframe(pivot, use_container_width=True, hide_index=True)

        st.subheader("Quick Period Stats")
        if not df.empty:
            qs = rollup.period_stats(df)
            m1, m2, m3 = st.columns(3)
            m1.metric("Ducks in Selected Period", qs["total"])
            m2.metric("Days Hunted", qs["days"])
            m3.metric("Avg Birds / Day", qs["avg_per_day"])
            m4, m5 = st.columns(2)
            m4.metric("Best Day", qs["best_day"])
            if qs["best_date"] is not None:
                m4.caption(f"{qs['best_date'].strftime('%b')} {qs['best_date'].day} — {qs['best_locations']}")
            m5.metric("Best Hunt", qs["best_hunt_ducks"])
            if qs["best_hunt_ducks"]:
                m5.caption(rollup.best_hunt_caption(qs))

    # ========== MANAGE ==========
    elif page == "Manage Data":
        if not is_admin:
            st.warning("🔒 Admin access required for data management.")
            st.stop()

        st.title("⚙️ Manage Data")
        st.subheader("Demo Data")
        if st.button("🧪 Load Sample Data (resets if exists)"):
            conn = get_db_connection()
            c = conn.cursor()
            c.execute("DELETE FROM hunt_hunters")
            c.execute("DELETE FROM hunts")
            conn.commit()
            conn.close()
            if load_sample_data():
                st.success("Sample data loaded with 4 hunts!")
            st.rerun()

        st.subheader("Danger Zone")
        if st.button("🗑️ Clear ALL Data (keeps tables)"):
            if st.checkbox("Type YES to confirm"):
                conn = get_db_connection()
                c = conn.cursor()
                c.execute("DELETE FROM hunt_hunters")
                c.execute("DELETE FROM hunts")
                conn.commit()
                conn.close()
                st.success("All data cleared.")
                st.rerun()

        st.subheader("Backup")
        st.code(f"Database: {DB_PATH}")
        st.info("Copy the duck_hunt_tracker folder (including the .db) to backup or share with club members.")

        st.subheader("About DD Hunt Tracker")
        st.write("""
        Built to replace paper logs with modern tracking, reports, and role-based access.

        - Matches your original form fields exactly  
        - Automatic season detection & filtering (2025-2026 etc.)  
        - Multi-user login (admin full control, viewer read-only)  
        - PDF club reports + eBird export  
        - Mobile-friendly PWA installable on phones/tablets  
        - 100% private — data stays in your shared folder / Supabase

        Logo proudly displayed: DD Lodge Entrance Logo.
        """)


if __name__ == "__main__":
    main()


def _phase_bar(pa_df, title, color_col=None):
    import pressure as _pm
    if color_col:
        fig = px.bar(pa_df, x="Phase", y="Avg birds / day", color=color_col, barmode="group", text="Days",
                     hover_data=["Days"], title=title, category_orders={"Phase": _pm.PHASES},
                     color_discrete_sequence=YOY_COLORS)
        fig.update_layout(legend_title_text="")
    else:
        fig = px.bar(pa_df, x="Phase", y="Avg birds / day", text="Days", hover_data=["Days"], title=title,
                     category_orders={"Phase": _pm.PHASES})
        fig.update_traces(marker_color="#1B3A2A", texttemplate="%{y} (%{text} d)")
    fig.update_xaxes(tickvals=_pm.PHASES, ticktext=["Falling<br>(front approaching)", "Bottom<br>(front passing)",
                                                   "Rising<br>(behind front)", "Peak<br>(high overhead)", "Steady"])
    return fig


def render_pressure_tab(df: pd.DataFrame) -> None:
    """Pressure tab: per hunting day, no names. Includes both seasons."""
    import pressure_analytics as pa

    finalize_pending_pressure()
    hunts_all = get_all_hunts_df()
    hist = get_season_history_df()
    days = yoy.all_season_days(hunts_all if hunts_all is not None and not hunts_all.empty else df, hist)
    days = pa.season_days_with_pressure(days, hunts_all, hist)
    if days.empty:
        st.info("No hunting days yet.")
        return
    have = days[days["pressure"].notna()] if "pressure" in days.columns else days.iloc[0:0]
    st.caption("Each point or bar is one hunting day (all hunts that day combined), both seasons together. "
               "Pressure is read at legal shooting time (30 min before sunrise). "
               "Phase describes where in a pressure swing the morning fell.")
    if have.empty:
        st.info("No pressure readings stored yet.")
        return
    phased = have[have["pressure_phase"].isin(pressure_mod.PHASES)]
    pending = int((have["pressure_phase"] == pressure_mod.PHASE_PENDING).sum())
    st.caption(f"{len(have)} of {len(days)} hunting days have pressure; {len(phased)} have a finished phase"
               + (f"; {pending} pending until readings after the hunt are in" if pending else "") + ". "
               "Two seasons is a small sample — treat these as hints, not rules.")

    bp = pa.by_phase(have, "birds")
    if not bp.empty:
        st.plotly_chart(_phase_bar(bp, "Average Birds per Day by Pressure Phase (label = days)"),
                        use_container_width=True, config={"displayModeBar": False})
        bps = pa.by_phase_season(have)
        if bps["Season"].nunique() > 1:
            st.plotly_chart(_phase_bar(bps, "Average Birds per Day by Pressure Phase, by Season (label = days)", "Season"),
                            use_container_width=True, config={"displayModeBar": False})

    c = have.dropna(subset=["pressure_change_24h"]).copy()
    if not c.empty:
        c["Date"] = c["date"].dt.strftime("%b ") + c["date"].dt.day.astype(str) + c["date"].dt.strftime(", %Y")
        fig = px.scatter(c, x="pressure_change_24h", y="birds", color="season", hover_data=["Date", "pressure", "pressure_phase"],
                         labels={"pressure_change_24h": "Pressure change over 24 h before shooting time (inHg)",
                                 "birds": "Birds (day total)", "season": "Season"},
                         title="Birds per day vs 24-hour pressure change", color_discrete_sequence=YOY_COLORS)
        fig.update_traces(marker={"size": 11})
        fig.add_vline(x=0, line_dash="dot", line_color="#5b5b52")
        st.plotly_chart(fig, use_container_width=True)
        st.caption(f"{len(c)} days. Left of 0 = pressure fell over the day before; right = it rose.")

    lo = have.dropna(subset=["pressure_low_48h_hours"]).copy()
    lo = lo[lo["pressure_phase"] != pressure_mod.PHASE_PENDING]
    if not lo.empty:
        lo["Date"] = lo["date"].dt.strftime("%b ") + lo["date"].dt.day.astype(str) + lo["date"].dt.strftime(", %Y")
        fig = px.scatter(lo, x="pressure_low_48h_hours", y="birds", color="season", hover_data=["Date", "pressure", "pressure_phase"],
                         labels={"pressure_low_48h_hours": "Hours from shooting time to the nearest low (negative = low was before)",
                                 "birds": "Birds (day total)", "season": "Season"},
                         title="Birds per day vs hours from the nearest pressure low", color_discrete_sequence=YOY_COLORS)
        fig.update_traces(marker={"size": 11})
        fig.add_vline(x=0, line_dash="dot", line_color="#5b5b52")
        st.plotly_chart(fig, use_container_width=True)
        st.caption(f"{len(lo)} days. Near 0 = the low (front passing) was around shooting time.")

    gs = pa.good_vs_slow(have)
    if not gs.empty:
        fig = px.bar(gs.melt(id_vars=["Phase", "Good %"], value_vars=["Good days", "Slow days"],
                             var_name="Day", value_name="Days"),
                     x="Phase", y="Days", color="Day", barmode="group", text="Days",
                     title="Good vs slow days by pressure phase", category_orders={"Phase": pressure_mod.PHASES},
                     color_discrete_map={"Good days": "#1B3A2A", "Slow days": "#C9B98A"})
        st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": False})
        st.caption("Good = at or above that season's average birds per hunting day; slow = below. "
                   + "; ".join(f"{r['Phase']}: {int(r['Good %'])}% good of {int(r['Good days'] + r['Slow days'])}" for _, r in gs.iterrows()) + ".")

    # ---- pressure curve for a selected day
    st.markdown("**Pressure curve for a hunt day**")
    opts = list(have.sort_values("date", ascending=False)["date"])
    pick = st.selectbox("Hunt day", opts, format_func=lambda d: pd.Timestamp(d).strftime("%a %b ") + str(pd.Timestamp(d).day) + pd.Timestamp(d).strftime(", %Y"),
                        key="pressure_curve_day")
    if pick is not None:
        row = have[have["date"] == pick].iloc[0]
        d = pd.Timestamp(pick).date()
        target, cdf = _pressure_curve_for_day(d)
        if target is None or cdf.empty:
            st.info("No hourly pressure curve stored for this day yet.")
        else:
            import plotly.graph_objects as go
            fig = go.Figure()
            fig.add_scatter(x=cdf["hours"], y=cdf["pressure"], mode="lines+markers", name="Pressure",
                            line=dict(color="#1B3A2A", width=3), marker=dict(size=4))
            fig.add_vline(x=0, line_dash="dash", line_color="#B5651D")
            fig.add_annotation(x=0, y=1.0, yref="paper", text="shooting time", showarrow=False, xanchor="left",
                               font=dict(size=11, color="#B5651D"))
            phase = row.get("pressure_phase")
            phase_txt = pressure_mod.PHASE_LABELS.get(phase, phase) if isinstance(phase, str) else "—"
            fig.update_layout(title=f"{pd.Timestamp(d).strftime('%b')} {d.day}, {d.year}: {int(row['birds'])} birds · "
                                    f"{float(row['pressure']):.2f} inHg · {phase_txt}",
                              xaxis_title="Hours from legal shooting time", yaxis_title="Pressure (inHg)",
                              height=400, margin=dict(t=80, l=10, r=10, b=10))
            st.plotly_chart(fig, use_container_width=True)
            src = cdf["source"].iloc[0] if "source" in cdf.columns and len(cdf) else ""
            st.caption(f"Hourly pressure from 48 h before to 24 h after shooting time ({src}).")

    show = have.sort_values("date", ascending=False).copy()
    show["Date"] = show["date"].dt.strftime("%Y-%m-%d")
    show["Phase"] = show["pressure_phase"].map(lambda x: pressure_mod.PHASE_LABELS.get(x, x) if isinstance(x, str) else "—")
    tbl = show[["Date", "season", "birds", "pressure", "pressure_trend", "pressure_change_24h", "pressure_low_48h_hours", "Phase"]].copy()
    tbl.columns = ["Date", "Season", "Birds", "Pressure inHg", "Trend vs yesterday", "24 h change", "Hours to low", "Phase"]
    with st.expander("Pressure by hunting day"):
        st.dataframe(tbl, hide_index=True, use_container_width=True)
