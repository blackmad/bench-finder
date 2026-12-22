import html
import json

import pytest

from bench_finder.scrape_maps import parse_de_buurt, parse_google_list


def test_de_buurt_markers_are_read_once_each():
    m = {
        "info_title": "BuurtBankje Kade 1",
        "info_address": "Kade 1, Utrecht",
        "info_link": "",
        "lat": 52.08,
        "lng": 5.14,
    }
    page = f'<div data-map-markers="{html.escape(json.dumps([m, m]))}">'
    (got,) = parse_de_buurt(page)
    assert (got["lat"], got["lng"], got["name"]) == (52.08, 5.14, "BuurtBankje Kade 1")
    assert got["external_id"] == "Kade 1, Utrecht@52.08,5.14"
    assert got["raw"]["info_address"] == "Kade 1, Utrecht"


def _list(entries, total):
    data = [None] * 13
    data[8], data[12] = entries, total
    return ")]}'\n" + json.dumps([data])


def _entry(ids):
    where = [None, None, "", None, "Kade 1", [None, None, 52.37, 4.86]]
    e = [None, [*where, ids] if ids else where, "Dropped pin", "sunny", None]
    return [
        *e,
        None,
        None,
        [],
        [],
        [1789315260, 0],
        [1789315260, 0],
        None,
        ["A Person"],
    ]


def test_google_list_keeps_the_entry_but_not_who_added_it():
    pin, place = parse_google_list(_list([_entry(None), _entry(["1", "2"])], 2))
    assert (pin["external_id"], place["external_id"]) == ("52.37,4.86", "1:2")
    assert pin["raw"]["note"] == "sunny"
    assert pin["raw"]["added_at"].startswith("2026-")
    assert "A Person" not in json.dumps([pin, place])


def test_google_list_refuses_a_partial_answer():
    with pytest.raises(ValueError, match="3 entries, got 1"):
        parse_google_list(_list([_entry(None)], 3))
