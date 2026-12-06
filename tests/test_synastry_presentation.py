"""Prompts, bi-wheel SVG and buyer-facing text of the synastry product."""

from __future__ import annotations

import xml.etree.ElementTree as ET

import pytest

from services.synastry_calc import PersonInput
from services.synastry_locales import UI, uncertainty_notes
from services.synastry_prompt import (
    RELATIONSHIP_KEYS,
    RELATIONSHIP_LABELS,
    RELATIONSHIP_PLACEHOLDER,
    THEME_PLACEHOLDER,
    build_synastry_prompt,
    fill_prompt,
)
from services.synastry_svg import build_synastry_svg
from services.synastry_yaml import build_synastry_doc

LANGS = ("ja", "en", "es", "de")
A = PersonInput(birth_date="1990-05-01", time_accuracy="exact", birth_time="14:30", timezone="Asia/Tokyo",
                place_status="known", lat=35.6895, lng=139.6917, place_label="東京都", display_name="あおい")
B_UNKNOWN = PersonInput(birth_date="1992-11-20", time_accuracy="unknown", timezone="Asia/Tokyo",
                        place_status="timezone_only", display_name="ひかる")


@pytest.fixture(scope="module")
def doc_unknown():
    return build_synastry_doc(A, B_UNKNOWN, lang="ja")


@pytest.mark.parametrize("lang", LANGS)
@pytest.mark.parametrize("mode", ["reading", "consultation"])
def test_prompt_placeholders_are_filled_or_removed(lang, mode):
    template = build_synastry_prompt(mode, lang)
    assert template.count(RELATIONSHIP_PLACEHOLDER) == 1
    assert template.count(THEME_PLACEHOLDER) == 1

    plain = fill_prompt(template, relationship=None, theme=None, mode=mode, lang=lang)
    assert RELATIONSHIP_PLACEHOLDER not in plain and THEME_PLACEHOLDER not in plain
    assert RELATIONSHIP_LABELS[lang]["unspecified"] in plain

    filled = fill_prompt(template, relationship="dating", theme="  話し合い方\nのヒント ", mode=mode, lang=lang)
    assert RELATIONSHIP_LABELS[lang]["dating"] in filled
    assert "話し合い方 のヒント" in filled
    assert THEME_PLACEHOLDER not in filled


def test_relationship_labels_cover_every_language():
    for lang in LANGS:
        assert set(RELATIONSHIP_LABELS[lang]) == set(RELATIONSHIP_KEYS) | {"unspecified"}


def test_reading_prompt_has_no_purchase_prompts():
    for lang in LANGS:
        for mode in ("reading", "consultation"):
            text = build_synastry_prompt(mode, lang).lower()
            for word in ("http", "stores", "購入", "purchase"):
                assert word not in text


def test_locales_have_the_same_keys_in_every_language():
    keys = set(UI["ja"])
    for lang in LANGS:
        assert set(UI[lang]) == keys, lang
        assert len(UI[lang]["notes"]) == len(UI["ja"]["notes"])


def test_mandated_japanese_text():
    assert UI["ja"]["confirm_notice"] == (
        "相性鑑定は、登録したおふたり専用の鑑定データです。発行後は出生情報やお相手を変更することができません。入力内容をご確認ください。"
    )
    assert UI["ja"]["partner_time_note"] == (
        "お相手の出生時刻が分からなくても相性鑑定は可能です。一部の鑑定項目は、判明している出生情報の範囲で読み解きます。"
    )


def test_uncertainty_notes_name_the_partner_and_the_moon(doc_unknown):
    notes = uncertainty_notes(doc_unknown, "ja")
    assert any("ひかるさん" in note and "ハウス" in note for note in notes)
    assert any("月" in note and "乙女座" in note and "天秤座" in note for note in notes)
    assert not any("あおいさん" in note for note in notes)


@pytest.mark.parametrize("lang", LANGS)
def test_svg_is_well_formed(doc_unknown, lang):
    svg = build_synastry_svg(doc_unknown, lang=lang)
    root = ET.fromstring(svg)
    assert root.tag.endswith("svg")
    sides = {el.get("data-side") for el in root.iter() if el.get("data-side")}
    assert sides == {"a", "b"}


def test_svg_draws_ranges_and_possible_aspects(doc_unknown):
    svg = build_synastry_svg(doc_unknown, lang="ja")
    assert "<polyline" in svg  # the partner's Moon range
    assert 'stroke-dasharray="7 6"' in svg  # possible aspects
    # The partner has no houses or angles; only the requester's are drawn.
    root = ET.fromstring(svg)
    b_bodies = {el.get("data-body") for el in root.iter() if el.get("data-side") == "b"}
    assert "ASC" not in b_bodies and "MC" not in b_bodies


def test_svg_escapes_names():
    hostile = PersonInput(birth_date="1992-11-20", time_accuracy="unknown", timezone="Asia/Tokyo",
                          place_status="timezone_only", display_name='<script>alert("x")</script>')
    svg = build_synastry_svg(build_synastry_doc(A, hostile, lang="en"), lang="en")
    assert "<script>" not in svg
    ET.fromstring(svg)
