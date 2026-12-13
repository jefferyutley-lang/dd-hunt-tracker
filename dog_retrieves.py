"""Dog retrieves — which club dogs were on a hunt and how many retrieves each made.

Stored per hunt as a small JSON object, e.g. {"Cheeka": 4, "Dolly": 2}.
A dog that is in the object was on the hunt (0 retrieves is valid); a dog that is
missing from it was not. No dogs on the hunt -> NULL / empty.

To add a dog later, add its name to CLUB_DOGS. Nothing else needs to change.
Dogs are not people, so per-dog totals are fine in reports.
"""
from __future__ import annotations

import json

CLUB_DOGS = ["Cheeka", "Dolly", "Meeka", "Livvy"]
MAX_RETRIEVES = 99
COLUMN = "dog_retrieves"


def parse_dog_retrieves(raw) -> dict[str, int]:
    """Any stored shape (dict, JSON text, None, NaN) -> {dog: int>=0}. Known dogs first, then any other names."""
    if raw is None:
        return {}
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", "ignore")
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return {}
        try:
            raw = json.loads(text)
        except ValueError:
            return {}
    if not isinstance(raw, dict):
        return {}
    out: dict[str, int] = {}
    for name, val in raw.items():
        name = str(name).strip()
        if not name:
            continue
        try:
            n = int(val)
        except (TypeError, ValueError):
            continue
        out[name] = max(0, min(MAX_RETRIEVES, n))
    known = {d: out[d] for d in CLUB_DOGS if d in out}
    known.update({k: v for k, v in out.items() if k not in known})
    return known


def to_db(dogs: dict | None) -> dict[str, int] | None:
    """What gets saved: the cleaned dict, or None when no dog was on the hunt."""
    cleaned = parse_dog_retrieves(dogs)
    return cleaned or None


def format_dogs(dogs, sep: str = " \u00b7 ") -> str:
    """'Cheeka 4 \u00b7 Dolly 2' (empty string when no dogs)."""
    d = parse_dog_retrieves(dogs)
    return sep.join(f"{name} {n}" for name, n in d.items())


def total_retrieves(dogs) -> int:
    return sum(parse_dog_retrieves(dogs).values())


def dog_totals(values) -> list[dict]:
    """Per-dog club totals over an iterable of stored values.

    Returns one row per dog (club dogs first, always listed) with
    {"Dog", "Retrieves", "Hunts"}; hunts = hunts the dog was on.
    """
    retrieves: dict[str, int] = {d: 0 for d in CLUB_DOGS}
    hunts: dict[str, int] = {d: 0 for d in CLUB_DOGS}
    for v in values:
        for name, n in parse_dog_retrieves(v).items():
            retrieves[name] = retrieves.get(name, 0) + n
            hunts[name] = hunts.get(name, 0) + 1
    return [{"Dog": d, "Retrieves": retrieves[d], "Hunts": hunts[d]} for d in retrieves]


def is_missing_column_error(exc: BaseException) -> bool:
    """True when a Supabase/Postgres error says the dog_retrieves column doesn't exist yet."""
    text = str(exc).lower()
    return COLUMN in text and (
        "column" in text or "pgrst204" in text or "42703" in text or "schema cache" in text
    )
