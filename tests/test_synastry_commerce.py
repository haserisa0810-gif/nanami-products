"""Synastry products in the catalog, isolation from single-person routes, and buyer links."""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

import pytest
import yaml

os.environ.setdefault("DATABASE_URL", "postgresql://user:pass@localhost/test")

import routes
from services import mcp_chart_service, product_catalog as catalog, stores_mail_sync as sync, transit_flight_data
from services.chart_policy import is_synastry_chart
from services.synastry_locales import UI
from services import synastry_service
from test_synastry_routes import (  # noqa: F401  (store is a fixture)
    BASE_TOKEN,
    _issue,
    _personal_chart_yaml,
    _standalone_form,
    client,
    store,
)

STORES_SUBJECT = "【STORES】アイテムが購入されました！（オーダー番号：9123456789）"
LINK_ENVS = (
    "SYNASTRY_SHOP_URL", "SYNASTRY_ADDON_SHOP_URL", "SYNASTRY_UPSELL_BASIC_URL", "SYNASTRY_UPSELL_FULL_URL",
)


@pytest.fixture(autouse=True)
def _no_links(monkeypatch):
    for prefix in LINK_ENVS:
        for lang in ("JA", "EN", "ES", "DE"):
            monkeypatch.delenv(f"{prefix}_{lang}", raising=False)


def _issued_token(store) -> str:
    response = _issue(_standalone_form())
    assert response.status_code == 303
    return response.headers["location"].rsplit("/", 1)[1]


# ── catalog ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize("code, product_type", [("NP-WS", "western_synastry"), ("NP-WSA", "western_synastry_addon")])
def test_synastry_codes_are_registered(code, product_type):
    assert catalog.product_for_sku(code).product_type == product_type
    assert catalog.resolve_text(f"[{code}] ふたりの相性鑑定") == product_type
    assert catalog.verified_identity(product_type, code)
    assert sync._guess_product_type(STORES_SUBJECT, f"商品名: [{code}] ふたりの相性鑑定\n数量: 1") == product_type


def test_synastry_codes_do_not_shadow_each_other_or_existing_codes():
    assert catalog.resolve_text("[NP-WSA] 追加購入") == "western_synastry_addon"
    assert catalog.resolve_text("[NP-WS] 単体") == "western_synastry"
    assert catalog.resolve_text("[NP-WSB] 不明") is None
    assert not catalog.verified_identity("western_synastry", "NP-WSA")
    assert catalog.resolve_text("[NP-WB] 基本版") == "western_basic"


def test_product_labels_for_order_messages():
    assert routes._product_label_for_lang("western_synastry", "ja") == "ふたりの相性鑑定"
    for lang in ("en", "es", "de"):
        assert routes._product_label_for_lang("western_synastry_addon", lang) == (
            routes.SYNASTRY_PRODUCT_LABELS[lang]["western_synastry_addon"]
        )


# ── isolation from single-person routes ──────────────────────────────────


def test_chart_page_sends_synastry_tokens_to_the_synastry_page(store):
    token = _issued_token(store)
    response = client.get(f"/chart/{token}?lang=en", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == f"/synastry/{token}?lang=en"


@pytest.mark.parametrize("suffix", [".yaml", "/natal.yaml", "/transit.yaml", "/prompt.txt", "/year-selection"])
def test_single_person_endpoints_refuse_synastry_tokens(store, suffix):
    token = _issued_token(store)
    assert client.get(f"/chart/{token}{suffix}").status_code == 404


def test_shared_loaders_refuse_synastry_tokens(store):
    token = _issued_token(store)
    assert is_synastry_chart(store.charts[token])
    with pytest.raises(routes.HTTPException) as exc:
        routes._load_chart_or_404(token)
    assert exc.value.status_code == 404
    assert routes._load_synastry_or_404(token)["token"] == token
    with pytest.raises(mcp_chart_service.ChartMcpError):
        mcp_chart_service._load_chart(token)
    with pytest.raises(transit_flight_data.TransitFlightDataError):
        transit_flight_data.load_chart_yaml_text(token)


def test_addon_and_note_flows_refuse_synastry_urls(store):
    token = _issued_token(store)
    url = f"https://chart.nanami-astro.com/chart/{token}"
    for addon_type in ("western_31days_transit_addon", "western_asteroids_addon", "western_long_term_transits_addon"):
        with pytest.raises(ValueError):
            routes._load_addon_base_doc_from_previous_chart_url(url, addon_type, "ja")
    with pytest.raises(routes.NoteTransitRequestError):
        routes._load_note_transit_source_doc(url)


def test_personal_chart_page_still_opens(store):
    store.add(BASE_TOKEN, product_type="western_basic", yaml_text=_personal_chart_yaml())
    response = client.get(f"/chart/{BASE_TOKEN}")
    assert response.status_code == 200
    assert "synastry-card" not in response.text  # no shop URL configured


# ── buying from the add-on form ───────────────────────────────────────────


def test_addon_form_accepts_a_standalone_order(store):
    store.add(BASE_TOKEN, product_type="western_basic", yaml_text=_personal_chart_yaml())
    answers = iter([
        ("product_mismatch", {"product_type": "western_synastry"}, "mismatch", 409),
        ("ok", {"product_type": "western_synastry"}, None, 200),
    ])
    checked = []

    def check(**kwargs):
        checked.append(kwargs["product_type"])
        return next(answers)

    routes_check = routes._check_order_for_redeem
    try:
        routes._check_order_for_redeem = check
        response = _issue(_standalone_form(mode="addon", from_token=BASE_TOKEN))
    finally:
        routes._check_order_for_redeem = routes_check
    assert response.status_code == 303
    assert checked == ["western_synastry_addon", "western_synastry"]
    assert store.saved[-1]["options"]["product_type"] == "western_synastry"
    assert store.saved[-1]["options"]["base_chart_token"] == BASE_TOKEN


def test_standalone_form_rejects_an_addon_order(store):
    store.order_status["value"] = ("product_mismatch", {"product_type": "western_synastry_addon"}, "商品が違います", 409)
    response = _issue(_standalone_form())
    assert response.status_code == 409
    assert not store.saved


def test_used_addon_order_reopens_its_page_from_either_form(store):
    store.add(BASE_TOKEN, product_type="western_basic", yaml_text=_personal_chart_yaml())
    first = _issue(_standalone_form(mode="addon", from_token=BASE_TOKEN))
    store.order_status["value"] = ("already_used", {}, "使用済み", 409)
    again = _issue(_standalone_form())
    assert again.status_code == 303
    assert again.headers["location"] == first.headers["location"]


# ── card on the personal chart page ───────────────────────────────────────


def _chart(product_type="western_basic", provider="stores", **options):
    return {"options": {"product_type": product_type, "order_provider": provider, **options}}


def test_card_visibility_rules(monkeypatch):
    monkeypatch.setenv("SYNASTRY_ADDON_SHOP_URL_JA", "https://shop.example/np-wsa")
    visible = synastry_service.card_visible
    assert visible(_chart(), lang="ja", enabled=True)
    assert visible(_chart("western_full"), lang="ja", enabled=True)
    assert visible({"options": {"product_type": "western_basic"}}, lang="ja", enabled=True)  # legacy STORES
    assert not visible(_chart(), lang="ja", enabled=False)
    assert not visible(_chart(), lang="en", enabled=True)  # no English URL yet
    for provider in ("etsy", "coconala", "payhip", "gumroad", "note"):
        assert not visible(_chart(provider=provider), lang="ja", enabled=True)
    for product_type in ("shichu", "acg_bundle", "western_synastry", "western_synastry_addon", "transit_yaml"):
        assert not visible(_chart(product_type), lang="ja", enabled=True)
    assert not visible(_chart(personal_edition=True), lang="ja", enabled=True)
    monkeypatch.setenv("SYNASTRY_ADDON_SHOP_URL_JA", "javascript:alert(1)")
    assert not visible(_chart(), lang="ja", enabled=True)


BASIC_FAMILY = (
    "western_basic", "western_asteroids", "western_transit",
    "western_asteroids_addon", "western_31days_transit_addon", "western_long_term_transits_addon",
)


@pytest.mark.parametrize("product_type", [*BASIC_FAMILY, None])
def test_every_basic_chart_can_start_a_synastry(store, monkeypatch, product_type):
    """The card and the form agree for the basic chart, its variants, and charts from before product types."""
    monkeypatch.setenv("SYNASTRY_ADDON_SHOP_URL_JA", "https://shop.example/np-wsa")
    built = {
        "western_asteroids": {"include_asteroids": True},
        "western_transit": {"include_transit": True},
    }.get(product_type, {})
    yaml_text = _personal_chart_yaml(**built)
    if product_type == "western_asteroids_addon":
        yaml_text = routes._build_asteroid_addon_from_base(yaml.safe_load(yaml_text))[3]
    elif product_type in {"western_31days_transit_addon", "western_long_term_transits_addon"}:
        build = (
            routes._build_transit_addon_from_base if product_type == "western_31days_transit_addon"
            else routes._build_long_term_transits_addon_from_base
        )
        yaml_text = build(yaml.safe_load(yaml_text), transit_start_date=datetime(2026, 12, 7), lang="ja")[3]
    store.add(BASE_TOKEN, product_type=product_type, yaml_text=yaml_text)
    if product_type is None:
        store.charts[BASE_TOKEN]["options"] = {"western_natal": True}

    assert 'id="synastry-card"' in client.get(f"/chart/{BASE_TOKEN}").text
    response = _issue(_standalone_form(mode="addon", from_token=BASE_TOKEN, a_birth_date="2000-01-01"))
    assert response.status_code == 303
    requester = yaml.safe_load(store.saved[-1]["yaml_text"])["persons"]["a"]
    assert requester["birth_date"] == "1990-05-01"
    assert requester["birth_time"]["value"] == "14:30"


@pytest.mark.parametrize("product_type", BASIC_FAMILY)
def test_basic_variants_bought_elsewhere_show_no_card(monkeypatch, product_type):
    monkeypatch.setenv("SYNASTRY_ADDON_SHOP_URL_JA", "https://shop.example/np-wsa")
    assert not synastry_service.card_visible(_chart(product_type, provider="etsy"), lang="ja", enabled=True)


def test_untyped_charts_without_a_natal_chart_are_not_a_base():
    for options in ({}, None, {"shichusuimei": True, "western_natal": False}, {"transit": True}):
        assert not synastry_service.is_base_chart({"options": options})


def test_card_on_the_personal_chart_page(store, monkeypatch):
    monkeypatch.setenv("SYNASTRY_ADDON_SHOP_URL_JA", "https://shop.example/np-wsa")
    store.add(BASE_TOKEN, product_type="western_basic", yaml_text=_personal_chart_yaml())
    body = client.get(f"/chart/{BASE_TOKEN}").text
    card_at = body.index('id="synastry-card"')
    assert body.index("chart-companion-title") < card_at < body.index('id="detail-box"')
    for key in ("card_title", "card_lead", "card_body", "card_button"):
        assert UI["ja"][key] in body
    assert f'href="/synastry/new?from={BASE_TOKEN}"' in body
    # The card links inside the site only; the shop URL appears on the form, not on the chart page.
    assert "shop.example" not in body

    store.charts[BASE_TOKEN]["options"]["order_provider"] = "etsy"
    assert 'id="synastry-card"' not in client.get(f"/chart/{BASE_TOKEN}").text


def test_buy_link_on_the_form_only_when_configured(store, monkeypatch):
    assert "STORESで購入する" not in client.get("/synastry/new").text
    monkeypatch.setenv("SYNASTRY_SHOP_URL_JA", "https://shop.example/np-ws")
    monkeypatch.setenv("SYNASTRY_ADDON_SHOP_URL_JA", "https://shop.example/np-wsa")
    standalone = client.get("/synastry/new").text
    assert 'href="https://shop.example/np-ws"' in standalone and 'rel="noopener noreferrer"' in standalone
    store.add(BASE_TOKEN, product_type="western_basic", yaml_text=_personal_chart_yaml())
    addon = client.get(f"/synastry/new?from={BASE_TOKEN}").text
    assert 'href="https://shop.example/np-wsa"' in addon


# ── upsell on the synastry page ──────────────────────────────────────────


def test_upsell_only_when_configured(store, monkeypatch):
    token = _issued_token(store)
    assert UI["ja"]["upsell_title"] not in client.get(f"/synastry/{token}").text
    monkeypatch.setenv("SYNASTRY_UPSELL_BASIC_URL_JA", "https://shop.example/np-wb")
    monkeypatch.setenv("SYNASTRY_UPSELL_FULL_URL_JA", "https://shop.example/np-wf")
    body = client.get(f"/synastry/{token}").text
    assert UI["ja"]["upsell_title"] in body
    assert 'href="https://shop.example/np-wb"' in body and 'href="https://shop.example/np-wf"' in body
    # The upsell comes after the reading tools, never before them.
    assert body.index("RELATIONSHIP COMPANION") < body.index(UI["ja"]["upsell_title"])


def test_upsell_text_stays_out_of_the_ai_prompts(store, monkeypatch):
    monkeypatch.setenv("SYNASTRY_UPSELL_BASIC_URL_JA", "https://shop.example/np-wb")
    token = _issued_token(store)
    for mode in ("reading", "consultation"):
        prompt = client.get(f"/synastry/{token}/prompt.txt?mode={mode}").text
        assert "shop.example" not in prompt and "個人鑑定" not in prompt


def test_addon_page_records_its_base_for_the_card(store):
    store.add(BASE_TOKEN, product_type="western_basic", yaml_text=_personal_chart_yaml())
    response = _issue(_standalone_form(mode="addon", from_token=BASE_TOKEN))
    body = client.get(response.headers["location"]).text
    assert f'"base_token": "{BASE_TOKEN}"' in body
    standalone = client.get(_issue(_standalone_form(order_code="ORDER-9")).headers["location"]).text
    assert '"base_token": ""' in standalone
