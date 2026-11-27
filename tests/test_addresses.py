from bench_finder.addresses import address


ON = {
    "street": "Elandsgracht",
    "street_m": 6.0,
    "addresses": [{"street": "Elandsgracht", "number": 148, "letter": None, "m": 12.0}],
}
OFF = {
    "street": "Mauritskade",
    "street_m": 80.0,
    "addresses": [{"street": "Mauritskade", "number": 57, "letter": "C", "m": 90.0}],
}


def test_on_street_gets_number():
    assert address(ON, "Lauriergracht 146") == "Elandsgracht 148"


def test_off_street_named_after_park():
    assert address(OFF, "Mauritskade 57C", place="Oosterpark") == "Oosterpark"


def test_off_street_without_place_drops_number_and_google():
    assert address(OFF, "Mauritskade 57C") == "Mauritskade"


def test_no_street_falls_back_to_google_but_not_plus_code():
    assert address({"street": None}, "Vondelpark") == "Vondelpark"
    assert address({"street": None}, "9V5F+V2 Amsterdam") is None
