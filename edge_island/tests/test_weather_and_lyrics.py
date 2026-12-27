from __future__ import annotations

from edge_island.modules.lyrics import parse_lrc, validate_lyrics_payload
from edge_island.modules.weather import validate_weather_payload


def test_weather_payload_is_shape_checked_and_bounded() -> None:
    payload = {
        "current": {
            "temperature_2m": 22.5,
            "apparent_temperature": 23,
            "relative_humidity_2m": 61,
            "wind_speed_10m": 8,
            "weather_code": 2,
        },
        "daily": {
            "time": ["2026-12-08"],
            "temperature_2m_max": [25],
            "temperature_2m_min": [18],
            "weather_code": [2],
        },
    }
    normalized = validate_weather_payload(payload)
    assert normalized is not None
    assert len(normalized["daily"]["time"]) == 1
    payload["current"]["temperature_2m"] = "unexpected text"
    assert validate_weather_payload(payload) is None


def test_lyrics_payload_and_lrc_parser_reject_malformed_data() -> None:
    valid = validate_lyrics_payload({
        "trackName": "Example", "syncedLyrics": "[00:01.20]Line", "plainLyrics": None
    })
    assert valid is not None and valid["trackName"] == "Example"
    assert validate_lyrics_payload({"syncedLyrics": ["wrong type"]}) is None
    assert parse_lrc("[00:01.20]Line\n[999999999:99.99]Bad timestamp") == [(1.2, "Line")]
