"""Synastry form, issue flow and pages, with the store and order check replaced in memory."""

from __future__ import annotations

from markupsafe import escape as html_escape
import logging
import re
from datetime import date, datetime, timedelta, timezone

import pytest
import yaml
from fastapi.testclient import TestClient

import routes
from services import synastry_service
from services.synastry_locales import UI
from services.synastry_prompt import RELATIONSHIP_PLACEHOLDER, THEME_PLACEHOLDER
from services.yaml_exporter import build_product_yaml

TOKYO = (35.6895, 139.6917)
CONFIRM_NOTICE = "相性鑑定は、登録したおふたり専用の鑑定データです。発行後は出生情報やお相手を変更することができません。入力内容をご確認ください。"
PARTNER_NOTE = "お相手の出生時刻が分からなくても相性鑑定は可能です。一部の鑑定項目は、判明している出生情報の範囲で読み解きます。"


class FakeStore:
    def __init__(self) -> None:
        self.charts: dict[str, dict] = {}
        self.saved: list[dict] = []
        self.used_orders: set[str] = set()

    def add(self, token: str, *, product_type: str, yaml_text: str, expires_at=None, order_code=None) -> None:
        self.charts[token] = {
            "token": token,
            "order_code": order_code,
            "options": {"product_type": product_type, "order_provider": "stores"},
            "yaml_text": yaml_text,
            "horoscope_svg": None,
            "created_at": datetime.now(timezone.utc),
            "expires_at": expires_at or datetime.now(timezone.utc) + timedelta(days=30),
        }

    def redeem_and_save(self, **kwargs):
        if kwargs["order_code"] in self.used_orders:
            return False
        self.used_orders.add(kwargs["order_code"])
        self._store(kwargs)
        return True

    def save_chart(self, **kwargs):
        self._store(kwargs)

    def _store(self, kwargs):
        self.saved.append(kwargs)
        self.charts[kwargs["token"]] = {**kwargs, "created_at": datetime.now(timezone.utc)}

    def get_chart(self, token, include_svgs=True):
        return self.charts.get(token)

    def list_charts_by_order_code(self, order_code, provider=None, product_type=None):
        return [
            chart for chart in self.charts.values()
            if chart.get("order_code") == order_code
            and (product_type is None or (chart.get("options") or {}).get("product_type") == product_type)
        ]


@pytest.fixture
def store(monkeypatch):
    fake = FakeStore()
    monkeypatch.setenv("SYNASTRY_ENABLED", "1")
    monkeypatch.setenv("DATABASE_URL", "postgresql://fictional.invalid:5432/never")
    for name in ("redeem_and_save", "save_chart", "get_chart", "list_charts_by_order_code"):
        monkeypatch.setattr(routes.pg_store, name, getattr(fake, name))
    order_status = {"value": ("ok", {}, None, 200)}

    def check_order(**kwargs):
        fake.last_order_check = kwargs
        return order_status["value"]

    monkeypatch.setattr(routes, "_check_order_for_redeem", check_order)
    fake.order_status = order_status
    return fake


client = TestClient(routes.app)


def _personal_chart_yaml(**overrides) -> str:
    args = dict(
        title="あおい", birth_date="1990-05-01", birth_time="14:30", prefecture="東京都",
        birth_place_label="東京都", birth_lat=TOKYO[0], birth_lng=TOKYO[1],
        tz_name="Asia/Tokyo", birth_time_accuracy="exact",
    )
    args.update(overrides)
    yaml_text, _prompt, _doc = build_product_yaml(**args)
    return yaml_text


def _standalone_form(**overrides) -> dict:
    data = {
        "mode": "standalone",
        "order_code": "ORDER-1",
        "agree_final": "1",
        "a_name": "あおい",
        "a_birth_date": "1990-05-01",
        "a_time_mode": "exact",
        "a_birth_time": "14:30",
        "a_place_kind": "domestic",
        "a_prefecture": "東京都",
        "b_name": "ひかる",
        "b_birth_date": "1992-11-20",
        "b_time_mode": "unknown",
        "b_place_kind": "domestic",
        "b_prefecture": "大阪府",
    }
    data.update(overrides)
    return {k: v for k, v in data.items() if v is not None}


def _issue(form: dict, *, lang: str = "ja"):
    url = "/synastry/new" + (f"?lang={lang}" if lang != "ja" else "")
    return client.post(url, data=form, follow_redirects=False)


# ── form ──────────────────────────────────────────────────────────────────


def test_form_is_hidden_until_enabled(monkeypatch):
    monkeypatch.delenv("SYNASTRY_ENABLED", raising=False)
    assert client.get("/synastry/new").status_code == 404
    assert client.post("/synastry/new", data=_standalone_form()).status_code == 404


def test_form_shows_the_required_notices(store):
    response = client.get("/synastry/new")
    assert response.status_code == 200
    body = response.text
    assert CONFIRM_NOTICE in body
    assert PARTNER_NOTE in body
    assert 'name="b_time_mode" value="unknown" checked' in body
    assert 'name="a_time_mode" value="exact" checked' in body
    assert response.headers["X-Robots-Tag"] == "noindex, nofollow"
    assert response.headers["Referrer-Policy"] == "no-referrer"
    assert "no-store" in response.headers["Cache-Control"]


@pytest.mark.parametrize("lang", ["en", "es", "de"])
def test_form_renders_in_every_language(store, lang):
    response = client.get(f"/synastry/new?lang={lang}")
    assert response.status_code == 200
    assert str(html_escape(UI[lang]["confirm_notice"])) in response.text
    assert str(html_escape(UI[lang]["partner_time_note"])) in response.text


# ── standalone issue ──────────────────────────────────────────────────────


def test_standalone_issue_saves_a_synastry_chart_and_opens_its_page(store, caplog):
    caplog.set_level(logging.DEBUG)
    response = _issue(_standalone_form())
    assert response.status_code == 303
    location = response.headers["location"]
    token = re.fullmatch(r"/synastry/([A-Za-z0-9_-]+)", location).group(1)

    saved = store.saved[-1]
    assert saved["options"]["product_type"] == "western_synastry"
    assert saved["options"]["data_role"] == "synastry"
    assert store.last_order_check["product_type"] == "western_synastry"
    assert store.last_order_check["provider"] == "stores"
    doc = yaml.safe_load(saved["yaml_text"])
    assert doc["meta"]["product_type"] == "western_synastry"
    assert doc["persons"]["a"]["birth_time"]["status"] == "exact"
    assert doc["persons"]["b"]["birth_time"]["status"] == "unknown"
    # A provisional noon must never be passed on as a known time.
    assert doc["persons"]["b"]["birth_time"].get("value") in (None, "")
    assert doc["persons"]["b"]["angles"]["available"] is False
    assert "systems" not in doc and "input" not in doc

    # Birth data is not written to the logs.
    logged = "\n".join(record.getMessage() for record in caplog.records)
    for secret in ("1990-05-01", "1992-11-20", "14:30", "ひかる", "あおい"):
        assert secret not in logged

    page = client.get(location)
    assert page.status_code == 200
    assert page.headers["X-Robots-Tag"] == "noindex, nofollow"
    assert page.headers["Referrer-Policy"] == "no-referrer"
    assert "<svg" in page.text and "synastry-svg" in page.text
    assert UI["ja"]["fixed_note"] in page.text
    assert "RELATIONSHIP COMPANION" in page.text
    assert "ひかるさん" in page.text

    data_yaml = client.get(f"/synastry/{token}.yaml")
    assert data_yaml.status_code == 200
    assert data_yaml.text == saved["yaml_text"]
    svg = client.get(f"/synastry/{token}/chart.svg")
    assert svg.status_code == 200 and svg.headers["content-type"].startswith("image/svg+xml")
    prompt = client.get(f"/synastry/{token}/prompt.txt?mode=consultation")
    assert prompt.status_code == 200
    assert RELATIONSHIP_PLACEHOLDER not in prompt.text and THEME_PLACEHOLDER not in prompt.text


@pytest.mark.parametrize("lang", ["en", "es", "de"])
def test_issue_and_page_work_in_every_language(store, lang):
    response = _issue(_standalone_form(order_code=f"ORDER-{lang}"), lang=lang)
    assert response.status_code == 303
    assert response.headers["location"].endswith(f"?lang={lang}")
    page = client.get(response.headers["location"])
    assert page.status_code == 200
    assert str(html_escape(UI[lang]["companion_lead"])) in page.text


def test_partner_with_unknown_place_needs_a_timezone(store):
    response = _issue(_standalone_form(b_place_kind="unknown", b_prefecture=None))
    assert response.status_code == 400
    assert not store.saved
    ok = _issue(_standalone_form(b_place_kind="unknown", b_prefecture=None, b_timezone="America/New_York"))
    assert ok.status_code == 303
    doc = yaml.safe_load(store.saved[-1]["yaml_text"])
    assert doc["persons"]["b"]["birth_place"]["status"] == "timezone_only"
    assert doc["persons"]["b"]["birth_place"]["timezone"] == "America/New_York"
    assert doc["persons"]["b"]["houses"]["available"] is False
    page = client.get(ok.headers["location"])
    people = page.text.split('class="synastry-people"', 1)[1].split("synastry-fixed-note", 1)[0]
    assert "不明（アメリカ東部（New York など））" in people
    assert "America/New_York" not in people


def test_timezone_outside_the_list_can_be_typed(store):
    response = _issue(_standalone_form(
        b_place_kind="overseas", b_prefecture=None, b_overseas_place="Madrid, Spain",
        b_lat="40.4168", b_lng="-3.7038", b_timezone="__custom__", b_timezone_custom="Europe/Madrid",
    ))
    assert response.status_code == 303
    doc = yaml.safe_load(store.saved[-1]["yaml_text"])
    assert doc["persons"]["b"]["birth_place"]["timezone"] == "Europe/Madrid"
    unknown = _issue(_standalone_form(
        order_code="ORDER-2", b_place_kind="unknown", b_prefecture=None,
        b_timezone="__custom__", b_timezone_custom="America/Sao_Paulo",
    ))
    assert unknown.status_code == 303
    for bad in ("Tokyo", "Mars/Olympus", ""):
        rejected = _issue(_standalone_form(
            order_code="ORDER-3", b_place_kind="unknown", b_prefecture=None,
            b_timezone="__custom__", b_timezone_custom=bad,
        ))
        assert rejected.status_code == 400


def test_partner_with_approximate_time(store):
    response = _issue(_standalone_form(b_time_mode="approximate", b_time_band="night"))
    assert response.status_code == 303
    doc = yaml.safe_load(store.saved[-1]["yaml_text"])
    assert doc["persons"]["b"]["birth_time"]["status"] == "approximate"
    assert doc["persons"]["b"]["birth_time"]["range_label"] == "night"


def test_overseas_partner_uses_coordinates_and_timezone(store):
    response = _issue(_standalone_form(
        b_time_mode="exact", b_birth_time="09:15", b_place_kind="overseas", b_prefecture=None,
        b_overseas_place="New York, USA", b_lat="40.7128", b_lng="-74.006", b_timezone="America/New_York",
    ))
    assert response.status_code == 303
    doc = yaml.safe_load(store.saved[-1]["yaml_text"])
    assert doc["persons"]["b"]["birth_place"]["status"] == "known"
    assert doc["persons"]["b"]["angles"]["available"] is True


@pytest.mark.parametrize("overrides", [
    {"agree_final": None},
    {"a_birth_time": ""},
    {"b_time_mode": "approximate", "b_time_band": "dawn"},
    {"b_birth_date": "2999-01-01"},
    {"b_birth_date": ""},
    {"order_code": ""},
    {"b_name": "x" * 41},
    {"b_place_kind": "unknown", "b_prefecture": None, "b_timezone": "Mars/Olympus"},
])
def test_invalid_entries_are_rejected_without_saving(store, overrides):
    response = _issue(_standalone_form(**overrides))
    assert response.status_code in {400, 422}
    assert 'class="error"' in response.text
    assert not store.saved


@pytest.mark.parametrize("from_base", [False, True])
def test_partner_may_have_an_upcoming_date(store, from_base):
    upcoming = (synastry_service.today_jst() + timedelta(days=38)).isoformat()
    form = _standalone_form(b_name="設立予定の会社", b_birth_date=upcoming)
    if from_base:
        store.add(BASE_TOKEN, product_type="western_basic", yaml_text=_personal_chart_yaml())
        form.update(mode="addon", from_token=BASE_TOKEN)
    response = _issue(form)
    assert response.status_code == 303
    token = response.headers["location"].rsplit("/", 1)[1]
    persons = yaml.safe_load(store.charts[token]["yaml_text"])["persons"]
    assert persons["b"]["birth_date"] == upcoming
    assert persons["a"]["birth_date"] == "1990-05-01"
    assert client.get(f"/synastry/{token}").status_code == 200


def test_upcoming_dates_stay_limited(store):
    tomorrow = (synastry_service.today_jst() + timedelta(days=1)).isoformat()
    too_far = (synastry_service.partner_date_max() + timedelta(days=1)).isoformat()
    own = _issue(_standalone_form(a_birth_date=tomorrow))
    assert own.status_code == 400 and "未来日は指定できません。" in own.text
    far = _issue(_standalone_form(b_birth_date=too_far))
    assert far.status_code == 400 and "10年先" in far.text
    assert not store.saved


def test_upcoming_dates_are_still_rejected_for_personal_charts():
    tomorrow = (synastry_service.today_jst() + timedelta(days=1)).isoformat()
    with pytest.raises(ValueError):
        routes._validate_birth_date(tomorrow, "ja")


def test_the_limit_handles_leap_days():
    assert synastry_service.partner_date_max(date(2028, 2, 29)) == date(2038, 2, 28)


def test_form_explains_invalid_entries_next_to_the_button(store):
    html = client.get("/synastry/new").text
    assert html.index('id="synastry-form-error"') < html.index('class="submit-button">')


def test_order_check_errors_are_shown(store):
    store.order_status["value"] = ("not_found", None, "注文が見つかりません", 400)
    response = _issue(_standalone_form())
    assert response.status_code == 400
    assert "注文が見つかりません" in response.text
    assert not store.saved


def test_used_order_opens_the_issued_synastry(store):
    first = _issue(_standalone_form())
    store.charts[first.headers["location"].rsplit("/", 1)[1]]["order_code"] = "ORDER-1"
    store.order_status["value"] = ("already_used", {}, "使用済み", 409)
    second = _issue(_standalone_form(b_birth_date="1993-01-01"))
    assert second.status_code == 303
    assert second.headers["location"] == first.headers["location"]
    assert len(store.saved) == 1


# ── add-on (requester taken over from a purchased chart) ─────────────────


BASE_TOKEN = "base_chart_token_0000000001"


def test_addon_form_shows_the_requester_read_only(store):
    store.add(BASE_TOKEN, product_type="western_basic", yaml_text=_personal_chart_yaml())
    response = client.get(f"/synastry/new?from={BASE_TOKEN}")
    assert response.status_code == 200
    assert "1990-05-01" in response.text
    assert 'name="a_birth_date"' not in response.text
    assert f'name="from_token" value="{BASE_TOKEN}"' in response.text


def test_addon_issue_locks_the_requester_to_the_purchased_chart(store):
    store.add(BASE_TOKEN, product_type="western_basic", yaml_text=_personal_chart_yaml())
    form = _standalone_form(mode="addon", from_token=BASE_TOKEN, a_birth_date="2000-01-01", a_birth_time="01:00")
    response = _issue(form)
    assert response.status_code == 303
    saved = store.saved[-1]
    assert saved["options"]["product_type"] == "western_synastry_addon"
    assert saved["options"]["base_chart_token"] == BASE_TOKEN
    assert store.last_order_check["product_type"] == "western_synastry_addon"
    doc = yaml.safe_load(saved["yaml_text"])
    # Values posted for the requester are ignored; the purchased chart wins.
    assert doc["persons"]["a"]["birth_date"] == "1990-05-01"
    assert doc["persons"]["a"]["birth_time"]["value"] == "14:30"


def test_addon_accepts_the_chart_url_instead_of_a_token(store):
    store.add(BASE_TOKEN, product_type="western_full", yaml_text=_personal_chart_yaml())
    form = _standalone_form(mode="addon", chart_url=f"https://chart.nanami-astro.com/chart/{BASE_TOKEN}")
    assert _issue(form).status_code == 303
    assert store.saved[-1]["options"]["base_chart_token"] == BASE_TOKEN


@pytest.mark.parametrize("product_type, expired", [
    ("western_synastry", False),
    ("shichu_basic", False),
    ("western_basic", True),
])
def test_addon_rejects_unusable_base_charts(store, product_type, expired):
    expires_at = datetime.now(timezone.utc) - timedelta(days=1) if expired else None
    store.add(BASE_TOKEN, product_type=product_type, yaml_text=_personal_chart_yaml(), expires_at=expires_at)
    response = _issue(_standalone_form(mode="addon", from_token=BASE_TOKEN))
    assert response.status_code == 400
    assert UI["ja"]["error_base_chart"] in response.text
    assert not store.saved


@pytest.mark.parametrize("value", ["", "https://evil.example/chart/x", "not-a-token", "https://chart.nanami-astro.com/other/" + BASE_TOKEN])
def test_addon_rejects_bad_chart_urls(store, value):
    response = _issue(_standalone_form(mode="addon", chart_url=value))
    assert response.status_code == 400
    assert not store.saved


# ── pages ─────────────────────────────────────────────────────────────────


def test_synastry_routes_reject_other_charts(store):
    store.add(BASE_TOKEN, product_type="western_basic", yaml_text=_personal_chart_yaml())
    for path in ("", ".yaml", "/chart.svg", "/prompt.txt"):
        assert client.get(f"/synastry/{BASE_TOKEN}{path}").status_code == 404
    assert client.get("/synastry/short").status_code == 404
    assert client.get("/synastry/missing_token_000000000001").status_code == 404


def test_expired_synastry_returns_410(store):
    response = _issue(_standalone_form())
    token = response.headers["location"].rsplit("/", 1)[1]
    store.charts[token]["expires_at"] = datetime.now(timezone.utc) - timedelta(seconds=1)
    assert client.get(f"/synastry/{token}").status_code == 410


def test_issued_synastry_has_no_update_path(store):
    response = _issue(_standalone_form())
    token = response.headers["location"].rsplit("/", 1)[1]
    for method in ("post", "put", "patch", "delete"):
        assert getattr(client, method)(f"/synastry/{token}").status_code == 405
    paths = {route.path for route in routes.app.routes if hasattr(route, "path") and route.path.startswith("/synastry")}
    assert paths == {
        "/synastry/new",
        "/synastry/{token}.yaml",
        "/synastry/{token}/chart.svg",
        "/synastry/{token}/prompt.txt",
        "/synastry/{token}",
    }


def test_page_context_exposes_only_placeholder_prompts():
    from services.synastry_yaml import build_synastry_doc
    from services.synastry_calc import PersonInput

    a = PersonInput(birth_date="1990-05-01", time_accuracy="exact", birth_time="14:30", timezone="Asia/Tokyo",
                    place_status="known", lat=TOKYO[0], lng=TOKYO[1], place_label="東京都")
    b = PersonInput(birth_date="1992-11-20", time_accuracy="unknown", timezone="Asia/Tokyo", place_status="timezone_only")
    doc = build_synastry_doc(a, b, lang="ja")
    context = synastry_service.page_context(doc, lang="ja")
    assert context["page_title"] == "あなた と お相手 の相性鑑定"
    for mode in ("reading", "consultation"):
        assert RELATIONSHIP_PLACEHOLDER in context["prompts"][mode]
        assert THEME_PLACEHOLDER in context["prompts"][mode]
    assert context["relationship_labels"]["unspecified"]
    assert context["uncertainty_notes"]
