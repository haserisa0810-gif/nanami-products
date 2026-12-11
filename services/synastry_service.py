"""Form handling and page data for the synastry product.

Route handlers in ``routes.py`` stay thin: they pass the generic helpers they
own (birth-date validation, birthplace resolution) into these functions.
Nothing here logs birth data.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Callable, Mapping
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from services.chart_policy import SYNASTRY_PRODUCT_TYPES, is_synastry_chart  # noqa: F401  (re-exported)
from services.synastry_calc import PersonInput, SynastryInputError, validate_person
from services.synastry_locales import person_badges, person_display_name, ui, uncertainty_notes
from services.synastry_prompt import RELATIONSHIP_LABELS, build_synastry_prompt, relationship_options, theme_block_templates

SYNASTRY_PRODUCT_TYPE = "western_synastry"
SYNASTRY_ADDON_PRODUCT_TYPE = "western_synastry_addon"
# Personal charts whose YAML carries one person's natal input (same set the
# note transit flow accepts as a source).
SYNASTRY_BASE_PRODUCT_TYPES = frozenset({
    "western_basic",
    "western_asteroids",  # 基本版＋小惑星
    "western_transit",  # 基本版＋トランジット
    "western_full",
    "western_asteroids_addon",
    "western_31days_transit_addon",
    "western_long_term_transits_addon",
    "western_note_transit_addon",
})

TIME_MODES = ("unknown", "approximate", "exact")
PLACE_KINDS = ("domestic", "overseas", "unknown")
TIME_BANDS = ("morning", "afternoon", "night")
NAME_MAX = 40
# お相手には会社の設立予定日なども入力できるよう、この年数先までの日付を受け付ける。
PARTNER_FUTURE_YEARS = 10
PERSON_FIELDS = (
    "name", "birth_date", "time_mode", "time_band", "birth_time", "place_kind",
    "prefecture", "city", "overseas_place", "lat", "lng", "timezone", "timezone_custom",
)
CUSTOM_TIMEZONE = "__custom__"
WHO = {
    "ja": {"a": "あなた", "b": "お相手"},
    "en": {"a": "yourself", "b": "your partner"},
    "es": {"a": "ti", "b": "la otra persona"},
    "de": {"a": "dich", "b": "dein Gegenüber"},
}


class SynastryFormError(ValueError):
    """A buyer-facing message for a form entry that cannot be accepted."""


def _is_zone(name: str) -> bool:
    if not name or "/" not in name or len(name) > 64:
        return False
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return False
    return True


def person_form_values(form: Mapping[str, Any], prefix: str) -> dict[str, str]:
    """The raw strings of one person's fields, for re-rendering the form."""
    return {field: str(form.get(f"{prefix}_{field}") or "").strip() for field in PERSON_FIELDS}


def today_jst() -> date:
    return datetime.now(ZoneInfo("Asia/Tokyo")).date()


def partner_date_max(today: date | None = None) -> date:
    """The latest date accepted for the partner."""
    today = today or today_jst()
    try:
        return today.replace(year=today.year + PARTNER_FUTURE_YEARS)
    except ValueError:  # 2月29日
        return today.replace(year=today.year + PARTNER_FUTURE_YEARS, day=28)


def _future_partner_date(value: str, lang: str) -> str | None:
    """An upcoming date (e.g. a planned founding date), or None when it is not in the future."""
    digits = "".join(ch for ch in value if ch in "0123456789")
    if len(digits) != 8:
        return None
    try:
        selected = date(int(digits[:4]), int(digits[4:6]), int(digits[6:]))
    except ValueError:
        return None
    if selected <= today_jst():
        return None
    if selected > partner_date_max():
        raise SynastryFormError(ui(lang)["error_date_far"])
    return selected.isoformat()


def person_from_form(
    values: Mapping[str, str],
    *,
    role: str,
    lang: str,
    validate_birth_date: Callable[[str, str], str],
    build_location: Callable[..., Mapping[str, Any]],
    allowed_timezones: frozenset[str],
) -> PersonInput:
    text = ui(lang)
    who = WHO.get(lang, WHO["en"])[role]

    name = values.get("name", "")
    if len(name) > NAME_MAX:
        raise SynastryFormError(text["error_name"])
    raw_date = values.get("birth_date", "")
    # 未来の日付を受け付けるのはお相手だけ。それ以外は共通の検証に任せる。
    birth_date = (_future_partner_date(raw_date, lang) if role == "b" else None) or validate_birth_date(raw_date, lang)

    time_mode = values.get("time_mode") or "unknown"
    if time_mode not in TIME_MODES:
        raise SynastryFormError(text["error_time"].format(who=who))
    birth_time = None
    band = None
    if time_mode == "exact":
        birth_time = values.get("birth_time", "")[:5]
        if len(birth_time) != 5 or birth_time[2] != ":":
            raise SynastryFormError(text["error_time"].format(who=who))
    elif time_mode == "approximate":
        band = values.get("time_band", "")
        if band not in TIME_BANDS:
            raise SynastryFormError(text["error_band"].format(who=who))

    tz_choice = values.get("timezone", "")
    if tz_choice == CUSTOM_TIMEZONE:
        # 一覧にない国・地域は、既存フォームと同じく IANA 名の手入力を受け付ける。
        tz_choice = values.get("timezone_custom", "")
        if not _is_zone(tz_choice):
            raise SynastryFormError(text["error_timezone"].format(who=who))
        allowed_timezones = allowed_timezones | {tz_choice}

    place_kind = values.get("place_kind") or "domestic"
    if place_kind not in PLACE_KINDS:
        raise SynastryFormError(text["error_timezone"].format(who=who))
    if place_kind == "unknown":
        tz_name = tz_choice
        if tz_name not in allowed_timezones:
            raise SynastryFormError(text["error_timezone"].format(who=who))
        place_status, lat, lng, label = "timezone_only", None, None, None
    else:
        overseas = place_kind == "overseas"
        try:
            location = build_location(
                prefecture="" if overseas else values.get("prefecture", ""),
                birth_place_kind=place_kind,
                birth_place_overseas=values.get("overseas_place", "") if overseas else "",
                birth_place_city="" if overseas else values.get("city", ""),
                birth_lat=values.get("lat", "") if overseas else "",
                birth_lng=values.get("lng", "") if overseas else "",
                birth_timezone=tz_choice if overseas else "",
                lang=lang,
            )
        except ValueError as exc:
            raise SynastryFormError(str(exc)) from exc
        place_status = "known"
        lat, lng = float(location["lat"]), float(location["lng"])
        label = str(location["birth_place"])
        tz_name = str(location["tz_name"])

    person = PersonInput(
        birth_date=birth_date,
        time_accuracy=time_mode,
        timezone=tz_name,
        place_status=place_status,
        birth_time=birth_time,
        time_range_label=band,
        lat=lat,
        lng=lng,
        place_label=label,
        display_name=name or None,
    )
    try:
        validate_person(person)
    except SynastryInputError as exc:
        raise SynastryFormError(text["error_calc"]) from exc
    return person


def fixed_person_summary(person: PersonInput, lang: str) -> dict[str, str]:
    """Read-only view of the requester taken over from a purchased chart."""
    text = ui(lang)
    if person.time_accuracy == "exact":
        time_label = str(person.birth_time or "")
    elif person.time_accuracy == "approximate":
        time_label = text.get(f"band_{person.time_range_label}", text["unknown"])
    else:
        time_label = text["unknown"]
    if person.place_status == "known":
        place_label = str(person.place_label or "")
    else:
        place_label = text["place_tz_only"].format(tz=person.timezone)
    return {
        "name": str(person.display_name or ""),
        "birth_date": person.birth_date,
        "birth_time": time_label,
        "birth_place": place_label,
    }


def buyer_name(person_a: PersonInput, person_b: PersonInput) -> str | None:
    names = [str(p.display_name or "").strip() for p in (person_a, person_b)]
    if not any(names):
        return None
    return " × ".join(name or "-" for name in names)


def expiry_label(expires_at: datetime | None, lang: str, ja_label: Callable[[datetime | None], str]) -> str:
    if lang == "ja" or not expires_at:
        return ja_label(expires_at)
    return expires_at.date().isoformat()


def page_context(doc: dict[str, Any], *, lang: str, tz_labels: dict[str, str] | None = None) -> dict[str, Any]:
    """Template variables for the synastry page, derived from the stored YAML."""
    text = ui(lang)
    persons = doc.get("persons") or {}
    people = []
    for role, title_key in (("a", "person_a_title"), ("b", "person_b_title")):
        person = persons.get(role) or {}
        people.append({
            "role": role,
            "title": text[title_key],
            "name": person_display_name(person, role, lang),
            "badges": person_badges(person, lang, tz_labels),
        })
    labels = RELATIONSHIP_LABELS.get(lang, RELATIONSHIP_LABELS["en"])
    return {
        "s": text,
        "people": people,
        "page_title": text["page_title"].format(a=people[0]["name"], b=people[1]["name"]),
        "uncertainty_notes": uncertainty_notes(doc, lang),
        "prompts": {
            "reading": build_synastry_prompt("reading", lang),
            "consultation": build_synastry_prompt("consultation", lang),
        },
        "theme_templates": theme_block_templates(lang),
        "relationship_options": relationship_options(lang),
        "relationship_labels": dict(labels),
    }


# 販売・案内URLは環境変数で言語ごとに設定する（未確定のURLをコードに書かない）。
# 未設定の言語ではリンク自体を出さない。
#   SYNASTRY_SHOP_URL_JA            単体版（NP-WS）の商品ページ
#   SYNASTRY_ADDON_SHOP_URL_JA      追加購入版（NP-WSA）の商品ページ
#   SYNASTRY_UPSELL_BASIC_URL_JA    個人鑑定 基本版の商品ページ
#   SYNASTRY_UPSELL_FULL_URL_JA     個人鑑定 FULL版の商品ページ
# （_EN / _ES / _DE も同様）
LINK_ENV_PREFIXES = {
    "shop": "SYNASTRY_SHOP_URL",
    "addon_shop": "SYNASTRY_ADDON_SHOP_URL",
    "upsell_basic": "SYNASTRY_UPSELL_BASIC_URL",
    "upsell_full": "SYNASTRY_UPSELL_FULL_URL",
}


def link_url(kind: str, lang: str) -> str:
    """https:// で始まる設定値だけを返す。それ以外（未設定・誤設定）は空文字。"""
    import os

    value = os.getenv(f"{LINK_ENV_PREFIXES[kind]}_{(lang or 'ja').upper()}", "").strip()
    return value if value.startswith("https://") else ""


def is_base_chart(chart: Mapping[str, Any]) -> bool:
    """相性鑑定の依頼者として引き継げる、1人分の西洋占星術の鑑定か。"""
    options = chart.get("options") or {}
    if not isinstance(options, Mapping):
        return False
    product_type = options.get("product_type")
    if not product_type:
        # 商品種別を記録していなかった頃の鑑定は、出生図を含むものだけを対象にする。
        return bool(options.get("western_natal"))
    return product_type in SYNASTRY_BASE_PRODUCT_TYPES


def card_visible(chart: Mapping[str, Any], *, lang: str, enabled: bool) -> bool:
    """個人鑑定ページに「ふたりの相性鑑定」カードを出すか。

    - 受付が有効（SYNASTRY_ENABLED）で、その言語の追加購入版の商品URLが設定されていること
    - 1人分の西洋占星術データ（追加購入の元にできる商品）であること
    - STORES の注文であること（Etsy・ココナラ等の購入者に外部販売への導線を出さない）
    """
    if not enabled or not link_url("addon_shop", lang):
        return False
    if not is_base_chart(chart):
        return False
    options = chart.get("options") or {}
    if options.get("personal_edition"):
        return False
    provider = str(options.get("order_provider") or "stores").strip().lower()
    return provider == "stores"
