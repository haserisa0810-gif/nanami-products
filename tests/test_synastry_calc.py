"""Western synastry calculation: consistency with the personal chart, and
uncertainty handling when a birth time or place is not known."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
import yaml

from services.synastry_calc import (
    ORB,
    PersonChart,
    PersonInput,
    SynastryInputError,
    birth_window,
    body_summary,
    calc_person,
    calculate_synastry,
    person_from_chart_doc,
    synastry_aspects,
)
from services.synastry_yaml import build_synastry_doc, build_synastry_yaml, pair_id
from services.western_calc import calc_western_from_payload
from services.western_core import angle_diff
from services.yaml_exporter import build_product_yaml

TOKYO = (35.6895, 139.6917)

A_EXACT = PersonInput(
    birth_date="1990-05-01", time_accuracy="exact", birth_time="14:30",
    timezone="Asia/Tokyo", place_status="known", lat=TOKYO[0], lng=TOKYO[1],
    place_label="東京都", display_name="あおい",
)
B_EXACT = PersonInput(
    birth_date="1992-11-20", time_accuracy="exact", birth_time="05:10",
    timezone="Asia/Tokyo", place_status="known", lat=34.68639, lng=135.52,
    place_label="大阪府", display_name="ひかる",
)
# On 1992-11-20 (JST) the Moon moves from Virgo into Libra in the morning.
B_UNKNOWN = PersonInput(
    birth_date="1992-11-20", time_accuracy="unknown",
    timezone="Asia/Tokyo", place_status="timezone_only", display_name="ひかる",
)


def _moon_at(person: PersonInput, hhmm: str) -> float:
    hour, minute = (int(x) for x in hhmm.split(":"))
    y, m, d = (int(x) for x in person.birth_date.split("-"))
    offset = datetime(y, m, d, hour, minute, tzinfo=ZoneInfo(person.timezone)).utcoffset()
    raw = calc_western_from_payload({
        "year": y, "month": m, "day": d, "hour": hour, "minute": minute,
        "birth_time": hhmm, "lat": None, "lng": None,
        "tz_offset_hours": offset.total_seconds() / 3600,
        "include_chiron": False, "include_lilith": False, "include_vertex": False,
    })
    return next(p["lon"] for p in raw["planets"] if p["name"] == "Moon")


def test_exact_positions_match_the_personal_chart():
    _yaml, _prompt, doc = build_product_yaml(
        title="あおい", birth_date="1990-05-01", birth_time="14:30", prefecture="東京都",
        birth_place_label="東京都", birth_lat=TOKYO[0], birth_lng=TOKYO[1],
        tz_name="Asia/Tokyo", birth_time_accuracy="exact",
    )
    natal = doc["systems"]["western"]["natal"]["bodies"]
    chart = calc_person(A_EXACT)
    for name in ("Sun", "Moon", "Mercury", "Venus", "Mars", "Jupiter", "Saturn", "Uranus", "Neptune", "Pluto"):
        summary = body_summary(chart, name)
        assert summary["status"] == "fixed"
        assert summary["absolute_longitude"] == pytest.approx(natal[name]["absolute_longitude"], abs=1e-4)
        assert summary["house"] == natal[name]["house"]
    assert chart.first["angles"]["ASC"] == pytest.approx(natal["ASC"]["absolute_longitude"], abs=1e-4)
    assert chart.first["angles"]["MC"] == pytest.approx(natal["MC"]["absolute_longitude"], abs=1e-4)


def test_exact_pair_aspects_are_certain_and_within_the_natal_orbs():
    result = calculate_synastry(A_EXACT, B_EXACT)
    a_points = result["charts"]["a"].points()
    b_points = result["charts"]["b"].points()
    angles = {"conjunction": 0, "sextile": 60, "square": 90, "trine": 120, "opposition": 180}
    assert result["aspects"]
    for aspect in result["aspects"]:
        assert aspect["certainty"] == "certain"
        separation = angle_diff(a_points[aspect["a_body"]][0], b_points[aspect["b_body"]][0])
        assert aspect["orb"] == pytest.approx(abs(separation - angles[aspect["aspect"]]), abs=0.01)
        assert aspect["orb"] <= ORB[aspect["aspect"]]
        assert aspect["tier"] in {"tight", "medium", "wide"}
    # Both people have exact times and places: angles take part, overlays work both ways.
    assert any(a["a_body"] in {"ASC", "MC"} or a["b_body"] in {"ASC", "MC"} for a in result["aspects"])
    assert result["house_overlays"]["b_in_a_houses"]["available"]
    assert result["house_overlays"]["a_in_b_houses"]["available"]


def test_unknown_time_reports_the_moon_as_a_range_with_sign_candidates():
    chart = calc_person(B_UNKNOWN)
    moon = body_summary(chart, "Moon")
    assert moon["status"] == "range"
    assert 10 <= moon["degree_span"] <= 16
    assert moon["sign_certain"] is False
    assert "absolute_longitude" not in moon and "degree" not in moon and "sign" not in moon
    candidates = moon["sign_candidates"]
    assert [c["sign"] for c in candidates] == ["Vir", "Lib"]
    assert candidates[0]["local_from"] == "00:00" and candidates[-1]["local_to"] == "23:59"
    assert sum(c["share"] for c in candidates) == pytest.approx(1.0, abs=0.02)
    # The boundary minute is right: Virgo one minute before it, Libra at it.
    boundary = candidates[1]["local_from"]
    hour, minute = (int(x) for x in boundary.split(":"))
    before = f"{hour:02d}:{minute - 1:02d}" if minute else f"{hour - 1:02d}:59"
    assert 150 <= _moon_at(B_UNKNOWN, before) < 180
    assert 180 <= _moon_at(B_UNKNOWN, boundary) < 210


def test_unknown_time_has_no_angles_houses_or_reverse_overlay():
    result = calculate_synastry(A_EXACT, B_UNKNOWN)
    chart_b = result["charts"]["b"]
    assert chart_b.first["angles"] == {} and chart_b.first["cusps"] == []
    assert all(a["b_body"] not in {"ASC", "MC"} for a in result["aspects"])
    assert result["house_overlays"]["a_in_b_houses"] == {"available": False, "reason": "owner_birth_time_unknown"}
    overlay = result["house_overlays"]["b_in_a_houses"]
    assert overlay["available"]
    for placement in overlay["placements"].values():
        assert ("house" in placement) != ("house_candidates" in placement)
        assert placement["certainty"] == ("certain" if "house" in placement else "possible")


def test_possible_aspects_fail_at_one_end_of_the_window_and_certain_ones_hold_at_both():
    result = calculate_synastry(A_EXACT, B_UNKNOWN)
    a_points = result["charts"]["a"].points()
    angles = {"conjunction": 0, "sextile": 60, "square": 90, "trine": 120, "opposition": 180}
    moon_aspects = [a for a in result["aspects"] if a["b_body"] == "Moon"]
    assert any(a["certainty"] == "possible" for a in moon_aspects)
    start_moon, end_moon = _moon_at(B_UNKNOWN, "00:00"), _moon_at(B_UNKNOWN, "23:59")
    for aspect in moon_aspects:
        a_lon = a_points[aspect["a_body"]][0]
        orbs = [abs(angle_diff(a_lon, moon) - angles[aspect["aspect"]]) for moon in (start_moon, end_moon)]
        limit = ORB[aspect["aspect"]]
        if aspect["certainty"] == "certain":
            assert all(orb <= limit + 0.01 for orb in orbs)
            assert "uncertain_because" not in aspect
        else:
            assert any(orb > limit - 0.3 for orb in orbs)
            assert aspect["uncertain_because"] == ["b_birth_time_unknown"]
            assert aspect["tier"] is None


def test_approximate_time_uses_the_existing_morning_window():
    person = PersonInput(
        birth_date="1992-11-20", time_accuracy="approximate", time_range_label="morning",
        timezone="Asia/Tokyo", place_status="known", lat=34.68639, lng=135.52,
    )
    start, end = birth_window(person)
    assert (start.strftime("%H:%M"), end.strftime("%H:%M")) == ("06:00", "11:59")
    moon = body_summary(calc_person(person), "Moon")
    assert moon["status"] == "range" and 2 <= moon["degree_span"] <= 4.5
    # An approximate time never yields houses, even with a known place.
    assert calc_person(person).first["cusps"] == []


def test_timezone_only_with_exact_time_fixes_planets_but_not_houses():
    known = calc_person(B_EXACT)
    tz_only = calc_person(PersonInput(
        birth_date=B_EXACT.birth_date, time_accuracy="exact", birth_time=B_EXACT.birth_time,
        timezone="Asia/Tokyo", place_status="timezone_only",
    ))
    for name in ("Sun", "Moon", "Venus"):
        assert body_summary(tz_only, name)["absolute_longitude"] == body_summary(known, name)["absolute_longitude"]
        assert "house" not in body_summary(tz_only, name)
    assert tz_only.first["angles"] == {} and tz_only.first["cusps"] == []
    result = calculate_synastry(A_EXACT, tz_only.person)
    assert result["house_overlays"]["a_in_b_houses"]["reason"] == "owner_birth_place_unknown"


def test_dst_transition_day_window_is_handled():
    person = PersonInput(
        birth_date="2021-03-14", time_accuracy="unknown",
        timezone="America/New_York", place_status="timezone_only",
    )
    chart = calc_person(person)
    assert len(chart.samples) == 49
    assert body_summary(chart, "Moon")["status"] == "range"


def test_generational_aspects_are_flagged():
    result = calculate_synastry(A_EXACT, B_EXACT)
    outer = {"Uranus", "Neptune", "Pluto"}
    for aspect in result["aspects"]:
        assert aspect["generational"] == (aspect["a_body"] in outer and aspect["b_body"] in outer)


def test_both_unknown_completes_quickly():
    other = PersonInput(birth_date="1988-03-03", time_accuracy="unknown", timezone="Asia/Tokyo", place_status="timezone_only")
    started = datetime.now()
    result = calculate_synastry(B_UNKNOWN, other)
    assert (datetime.now() - started).total_seconds() < 10
    moon_moon = [a for a in result["aspects"] if a["a_body"] == "Moon" and a["b_body"] == "Moon"]
    for aspect in moon_moon:
        if aspect["certainty"] == "possible":
            assert sorted(aspect["uncertain_because"]) == ["a_birth_time_unknown", "b_birth_time_unknown"]


@pytest.mark.parametrize("kwargs", [
    {"birth_date": "1990-13-01"},
    {"time_accuracy": "exact", "birth_time": None},
    {"time_accuracy": "exact", "birth_time": "25:99"},
    {"time_accuracy": "approximate", "time_range_label": "dawn"},
    {"time_accuracy": "sometimes"},
    {"timezone": "Mars/Olympus"},
    {"place_status": "known", "lat": None, "lng": None},
    {"place_status": "known", "lat": 95.0, "lng": 10.0},
    {"place_status": "elsewhere"},
])
def test_invalid_input_is_rejected(kwargs):
    base = dict(birth_date="1990-05-01", time_accuracy="unknown", timezone="Asia/Tokyo", place_status="timezone_only")
    with pytest.raises(SynastryInputError):
        calc_person(PersonInput(**{**base, **kwargs}))


def test_requester_is_read_from_a_stored_personal_chart():
    _yaml, _prompt, doc = build_product_yaml(
        title="あおい", birth_date="1990-05-01", birth_time="14:30", prefecture="東京都",
        birth_place_label="東京都", birth_lat=TOKYO[0], birth_lng=TOKYO[1],
        tz_name="Asia/Tokyo", birth_time_accuracy="exact",
    )
    person = person_from_chart_doc(doc)
    assert (person.birth_date, person.time_accuracy, person.birth_time) == ("1990-05-01", "exact", "14:30")
    assert (person.lat, person.lng, person.place_status) == (pytest.approx(TOKYO[0]), pytest.approx(TOKYO[1]), "known")
    assert person.display_name == "あおい"


def test_requester_from_old_chart_without_coordinates_uses_the_prefecture():
    doc = {"input": {"birth_date": "1990-05-01", "birth_time": "14:30", "calculation_time": "14:30",
                     "birth_time_accuracy": "exact", "prefecture": "東京都", "timezone": "Asia/Tokyo"}}
    person = person_from_chart_doc(doc)
    assert person.place_status == "known" and person.lat is not None


def test_requester_with_approximate_time_keeps_the_range_label():
    _yaml, _prompt, doc = build_product_yaml(
        title=None, birth_date="1990-05-01", birth_time="15:00", prefecture="東京都",
        tz_name="Asia/Tokyo", birth_time_accuracy="approximate",
        birth_time_range={"label": "afternoon", "estimated_range": "12:00-17:59"},
    )
    person = person_from_chart_doc(doc)
    assert (person.time_accuracy, person.time_range_label, person.birth_time) == ("approximate", "afternoon", None)


def test_a_synastry_document_cannot_be_a_requester_chart():
    _text, doc = build_synastry_yaml(A_EXACT, B_UNKNOWN)
    with pytest.raises(SynastryInputError):
        person_from_chart_doc(doc)


def test_yaml_document_shape_and_ai_rules():
    text, doc = build_synastry_yaml(A_EXACT, B_UNKNOWN, lang="ja")
    assert yaml.safe_load(text) == doc
    assert doc["version"] == "nanami-products-synastry-v1"
    assert doc["meta"]["product_type"] == "western_synastry"
    # Not a personal chart: single-person tools look for systems.western and must not find it.
    assert "systems" not in doc and "input" not in doc
    assert doc["persons"]["a"]["role"] == "requester" and doc["persons"]["b"]["role"] == "partner"
    b = doc["persons"]["b"]
    assert b["birth_time"] == {"status": "unknown", "value": None, "range_label": None,
                               "window_local": {"from": "00:00", "to": "23:59"}}
    assert b["birth_place"]["lat"] is None and b["angles"]["available"] is False
    assert b["houses"] == {"available": False, "reason": "birth_time_unknown"}
    assert doc["data_availability"]["b"]["sign_uncertain_bodies"] == ["Moon"]
    assert doc["data_availability"]["a_in_b_houses"] == "not_calculated"
    assert b["bodies"]["Moon"]["sign_candidates"][0]["sign_ja"] == "乙女座"
    assert doc["persons"]["a"]["bodies"]["Sun"]["sign_ja"] == "牡牛座"
    assert doc["calculation_rules"]["aspects"]["conjunction"] == {"angle": 0, "orb": 8}
    assert any("possible" in rule for rule in doc["for_ai"])
    assert build_synastry_doc(A_EXACT, B_UNKNOWN, lang="es")["for_ai"][0].startswith("This YAML")
    # No assumed noon value for the unknown-time person anywhere in the text.
    assert "assumed" not in text and "calculation_time" not in text


def test_pair_id_is_stable_and_order_sensitive():
    assert pair_id(A_EXACT, B_UNKNOWN) == pair_id(A_EXACT, B_UNKNOWN)
    assert pair_id(A_EXACT, B_UNKNOWN) != pair_id(B_UNKNOWN, A_EXACT)
    renamed = PersonInput(**{**A_EXACT.__dict__, "display_name": "別名"})
    assert pair_id(renamed, B_UNKNOWN) == pair_id(A_EXACT, B_UNKNOWN)


def test_single_person_addon_flow_rejects_a_synastry_document():
    import routes

    _text, doc = build_synastry_yaml(A_EXACT, B_UNKNOWN)
    for addon_type in ("western_31days_transit_addon", "western_long_term_transits_addon", "western_asteroids_addon"):
        with pytest.raises(ValueError):
            routes._validate_addon_base_doc(doc, addon_type, "ja")


@pytest.mark.parametrize("lons,share", [
    ([7.99, 8.03, 7.99], 0.67),
    ([8.03, 7.99, 8.03], 0.33),
])
@pytest.mark.parametrize("ranged_side", ["a", "b"])
@pytest.mark.parametrize("accuracy", ["unknown", "approximate"])
def test_aspect_keeps_interior_samples_at_the_orb_boundary(lons, share, ranged_side, accuracy):
    person = PersonInput(
        birth_date="1992-11-20", time_accuracy=accuracy,
        time_range_label="morning" if accuracy == "approximate" else None,
        timezone="Asia/Tokyo", place_status="timezone_only",
    )
    start, end = birth_window(person)
    ranged = PersonChart(
        person=person, window=(start, end),
        samples=[(start, {"lons": {"Sun": lon}, "angles": {}}) for lon in lons],
    )
    exact_start, exact_end = birth_window(A_EXACT)
    exact = PersonChart(
        person=A_EXACT, window=(exact_start, exact_end),
        samples=[(exact_start, {"lons": {"Sun": 0.0}, "angles": {}})],
    )
    pair = (ranged, exact) if ranged_side == "a" else (exact, ranged)
    aspects = synastry_aspects(*pair)
    assert len(aspects) == 1
    aspect = aspects[0]
    assert aspect["aspect"] == "conjunction"
    assert aspect["certainty"] == "possible"
    assert aspect["orb_range"] == {"min": 7.99, "max": 8.03}
    assert aspect["in_orb_share"] == share
    assert aspect["tier"] is None
    assert aspect["uncertain_because"] == [f"{ranged_side}_birth_time_{accuracy}"]
