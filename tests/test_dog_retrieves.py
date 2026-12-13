import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import dog_retrieves as d


def test_club_dogs():
    assert d.CLUB_DOGS == ["Cheeka", "Dolly", "Meeka", "Livvy"]


def test_parse_shapes():
    assert d.parse_dog_retrieves(None) == {}
    assert d.parse_dog_retrieves("") == {}
    assert d.parse_dog_retrieves("not json") == {}
    assert d.parse_dog_retrieves(float("nan")) == {}
    assert d.parse_dog_retrieves(json.dumps({"Dolly": 1, "Cheeka": "3"})) == {"Cheeka": 3, "Dolly": 1}
    assert d.parse_dog_retrieves({"Meeka": -2, "Livvy": 500}) == {"Meeka": 0, "Livvy": d.MAX_RETRIEVES}
    assert d.parse_dog_retrieves({"Cheeka": "x"}) == {}


def test_known_dogs_first_and_unknown_kept():
    out = d.parse_dog_retrieves({"Rex": 2, "Livvy": 1, "Cheeka": 4})
    assert list(out) == ["Cheeka", "Livvy", "Rex"]


def test_to_db_none_when_empty_and_zero_is_valid():
    assert d.to_db({}) is None
    assert d.to_db(None) is None
    assert d.to_db({"Cheeka": 0}) == {"Cheeka": 0}


def test_format_and_total():
    assert d.format_dogs({"Dolly": 2, "Cheeka": 4}) == "Cheeka 4 \u00b7 Dolly 2"
    assert d.format_dogs(None) == ""
    assert d.total_retrieves({"Dolly": 2, "Cheeka": 4}) == 6


def test_dog_totals_lists_every_club_dog():
    rows = d.dog_totals([{"Cheeka": 4, "Dolly": 2}, None, {"Cheeka": 1}, {}])
    by = {r["Dog"]: r for r in rows}
    assert [r["Dog"] for r in rows][:4] == d.CLUB_DOGS
    assert by["Cheeka"] == {"Dog": "Cheeka", "Retrieves": 5, "Hunts": 2}
    assert by["Dolly"]["Retrieves"] == 2
    assert by["Meeka"] == {"Dog": "Meeka", "Retrieves": 0, "Hunts": 0}


def test_missing_column_error_detection():
    assert d.is_missing_column_error(Exception("{'code': 'PGRST204', 'message': \"Could not find the 'dog_retrieves' column of 'hunts' in the schema cache\"}"))
    assert d.is_missing_column_error(Exception('column "dog_retrieves" of relation "hunts" does not exist'))
    assert not d.is_missing_column_error(Exception("duplicate key value violates unique constraint"))
