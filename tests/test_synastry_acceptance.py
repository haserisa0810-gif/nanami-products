"""Release acceptance checks for synastry that the route and commerce tests do not already cover."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

from test_synastry_routes import (  # noqa: F401  (store is a fixture)
    BASE_TOKEN,
    _issue,
    _personal_chart_yaml,
    _standalone_form,
    client,
    store,
)

ROOT = Path(__file__).resolve().parents[1]


def _token(response) -> str:
    assert response.status_code == 303
    return response.headers["location"].split("?", 1)[0].rsplit("/", 1)[1]


def test_both_birth_times_unknown_can_be_issued(store):
    form = _standalone_form(a_time_mode="unknown", a_birth_time=None)
    token = _token(_issue(form))
    doc = yaml.safe_load(store.charts[token]["yaml_text"])

    for role in ("a", "b"):
        person = doc["persons"][role]
        assert person["birth_time"]["status"] == "unknown"
        assert person["birth_time"]["value"] is None
        assert doc["data_availability"][role]["angles"] == "not_calculated"
        assert doc["data_availability"][role]["houses"] == "not_calculated"
    for overlay in doc["synastry"]["house_overlays"].values():
        assert overlay["available"] is False

    aspects = doc["synastry"]["aspects"]
    assert aspects
    for aspect in aspects:
        assert not re.search(r"\b(ASC|MC|Asc|Mc)\b", aspect["id"])
        if aspect["certainty"] == "certain":
            assert aspect["in_orb_share"] == 1.0
    # The Moon moves too far in a day to treat its aspects as certain.
    moon = [a for a in aspects if "Moon" in a["id"]]
    assert moon and all(a["certainty"] == "possible" for a in moon)

    page = client.get(f"/synastry/{token}")
    assert page.status_code == 200


def test_reposting_a_used_order_never_changes_the_saved_pair(store):
    first = _issue(_standalone_form())
    token = _token(first)
    store.charts[token]["order_code"] = "ORDER-1"
    before = dict(store.charts[token])
    store.order_status["value"] = ("already_used", {}, "使用済み", 409)

    for overrides in (
        {"a_birth_date": "2001-01-01", "b_birth_date": "1993-01-01", "b_name": "べつのひと"},
        {"b_time_mode": "exact", "b_birth_time": "03:00", "b_prefecture": "北海道"},
    ):
        again = _issue(_standalone_form(**overrides))
        assert again.status_code == 303
        assert again.headers["location"] == first.headers["location"]

    assert len(store.saved) == 1
    assert store.charts[token]["yaml_text"] == before["yaml_text"]
    assert store.charts[token]["options"] == before["options"]


def test_reposting_a_used_addon_order_keeps_its_base_chart(store):
    store.add(BASE_TOKEN, product_type="western_basic", yaml_text=_personal_chart_yaml())
    other = "other_chart_token_000000001"
    store.add(other, product_type="western_basic", yaml_text=_personal_chart_yaml(birth_date="1985-03-03"))
    first = _issue(_standalone_form(mode="addon", from_token=BASE_TOKEN))
    token = _token(first)
    store.charts[token]["order_code"] = "ORDER-1"
    store.order_status["value"] = ("already_used", {}, "使用済み", 409)

    again = _issue(_standalone_form(mode="addon", from_token=other))
    assert again.headers["location"] == first.headers["location"]
    assert store.charts[token]["options"]["base_chart_token"] == BASE_TOKEN
    assert yaml.safe_load(store.charts[token]["yaml_text"])["persons"]["a"]["birth_date"] == "1990-05-01"


def test_relationship_and_theme_stay_in_the_browser(store):
    token = _token(_issue(_standalone_form()))
    body = client.get(f"/synastry/{token}").text
    # The page offers no way to submit them: no form, and the inputs carry no name.
    assert "<form" not in body
    for element_id in ("relationship-select", "theme-input"):
        tag = re.search(rf"<[^>]*id=\"{element_id}\"[^>]*>", body).group(0)
        assert " name=" not in tag
    script = (ROOT / "static" / "synastry_page.js").read_text(encoding="utf-8")
    for network_call in ("fetch(", "XMLHttpRequest", "sendBeacon", ".submit(", "WebSocket"):
        assert network_call not in script

    # Query parameters cannot push them into what the server returns or stores.
    saved_before = len(store.saved)
    prompt = client.get(f"/synastry/{token}/prompt.txt?mode=consultation&relationship=partner&theme=SECRET-THEME")
    assert "SECRET-THEME" not in prompt.text
    page = client.get(f"/synastry/{token}?theme=SECRET-THEME").text
    # The shared language switcher keeps the current query string in its links; nothing else may use it.
    assert "SECRET-THEME" not in re.sub(r'href="[^"]*"', "", page)
    assert len(store.saved) == saved_before


def test_relationship_and_theme_can_change_for_the_same_pair(store):
    token = _token(_issue(_standalone_form()))
    body = client.get(f"/synastry/{token}").text
    select = re.search(r"<select[^>]*id=\"relationship-select\"[^>]*>(.*?)</select>", body, re.S).group(1)
    assert len(re.findall(r"<option", select)) >= 4
    for mode in ("reading", "consultation"):
        assert f'data-mode="{mode}"' in body or f'value="{mode}"' in body
