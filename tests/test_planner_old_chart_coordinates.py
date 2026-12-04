"""Charts created before 2026-05-14 stored only the prefecture, not birth_lat/lng.

Their planner download used to fail with a silent 503, so these tests pin the
prefecture fallback that the original chart calculation also used.
"""

from __future__ import annotations

from unittest.mock import patch

import yaml

import routes
from services.location import resolve_prefecture, stored_birth_coordinates


def _old_format_chart(**input_overrides) -> dict:
    source = {
        "title": "テスト",
        "birth_date": "1990-01-01",
        "birth_time": "12:00",
        "birth_place": "東京都",
        "birth_place_kind": "domestic",
        "prefecture": "東京都",
        "timezone": "Asia/Tokyo",
        "timezone_offset_hours": 9.0,
        "gender": "female",
    }
    source.update(input_overrides)
    doc = {
        "version": "nanami-products-yaml-v1",
        "input": source,
        "systems": {"western": {"natal": {"bodies": {"Sun": {}}}}},
    }
    return {"token": "old-token", "options": {}, "yaml_text": yaml.safe_dump(doc, allow_unicode=True)}


def test_stored_coordinates_are_used_when_present():
    assert stored_birth_coordinates({"birth_lat": 35.5, "birth_lng": 139.5, "prefecture": "大阪府"}) == (35.5, 139.5)


def test_old_chart_falls_back_to_prefecture_coordinates():
    _name, lat, lng = resolve_prefecture("東京都")
    assert stored_birth_coordinates({"prefecture": "東京都"}) == (lat, lng)


def test_no_coordinates_without_prefecture_or_unknown_prefecture():
    assert stored_birth_coordinates({}) is None
    assert stored_birth_coordinates({"prefecture": "存在しない県"}) is None


def test_old_format_chart_builds_planner_from_prefecture():
    chart = _old_format_chart()
    _name, lat, lng = resolve_prefecture("東京都")
    with patch("routes.build_planner_pdf", return_value=b"%PDF-old") as build:
        assert routes._build_personal_planner_pdf(chart, lang="ja") == b"%PDF-old"
    kwargs = build.call_args.kwargs
    assert (kwargs["birth_lat"], kwargs["birth_lng"]) == (lat, lng)
    assert kwargs["birth_date"] == "1990-01-01"


def test_chart_without_any_location_still_returns_none():
    chart = _old_format_chart(prefecture=None)
    with patch("routes.build_planner_pdf", return_value=b"%PDF") as build:
        assert routes._build_personal_planner_pdf(chart, lang="ja") is None
    build.assert_not_called()
