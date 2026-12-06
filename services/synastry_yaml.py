"""AI-readable YAML for the Western synastry (compatibility) product.

The document is deliberately not a personal chart: it has no top-level
``systems`` block, so tools built for one person's chart (transit add-ons,
planners, ACG, the MCP chart reader) reject it instead of misreading it.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any

import yaml

from services.synastry_calc import (
    ASPECT_SAMPLE_RESOLUTION_DEG,
    HOUSE_SYSTEM,
    ORB_TIER_LIMITS,
    SAMPLE_INTERVAL_MINUTES,
    SYNASTRY_BODIES,
    SYNASTRY_RULE_SET_ID,
    ANGLE_NAMES,
    PersonChart,
    PersonInput,
    angle_summary,
    body_summary,
    calculate_synastry,
    house_cusps,
)
from services.western_core import ASPECTS, ORB

SYNASTRY_YAML_VERSION = "nanami-products-synastry-v1"
SYNASTRY_PRODUCT_TYPE = "western_synastry"

SIGN_JA = {
    "Ari": "牡羊座", "Tau": "牡牛座", "Gem": "双子座", "Can": "蟹座", "Leo": "獅子座", "Vir": "乙女座",
    "Lib": "天秤座", "Sco": "蠍座", "Sag": "射手座", "Cap": "山羊座", "Aqu": "水瓶座", "Pis": "魚座",
}

FOR_AI_RULES = {
    "ja": [
        "このYAMLは、ふたりの出生情報から計算済みの相性データです。生年月日から再計算・訂正しないでください。",
        "persons.a は依頼者、persons.b はお相手です。synastry.aspects の a_body は a の天体、b_body は b の天体です。",
        "certainty: certain は確定した配置です。certainty: possible は、出生時刻の幅の中で成立する可能性がある配置です。possible を確定事項として述べないでください。",
        "status: range の天体は、出生時刻が不明または推定のため位置に幅があります。sign_certain: false の天体は星座を断定せず、sign_candidates の候補として扱ってください。",
        "available: false の項目（ハウス・ASC・MCなど）は計算していません。推測で補わないでください。",
        "generational: true のアスペクトは同世代に共通しやすい配置です。ふたり固有の特徴として強調しないでください。",
        "tier は orb の近さです。tight を優先し、wide は補助的に扱ってください。",
    ],
    "en": [
        "This YAML is pre-calculated compatibility data for two people. Do not recalculate or correct it from the birth dates.",
        "persons.a is the requester and persons.b is the partner. In synastry.aspects, a_body belongs to a and b_body belongs to b.",
        "certainty: certain means the aspect holds. certainty: possible means it may hold somewhere inside the possible birth-time window. Never state a possible aspect as fact.",
        "A body with status: range has a position range because the birth time is unknown or approximate. If sign_certain is false, do not assert one sign; treat sign_candidates as candidates.",
        "Items with available: false (houses, ASC, MC, etc.) were not calculated. Do not fill them in by guessing.",
        "Aspects with generational: true are shared by people of similar age. Do not present them as unique to this couple.",
        "tier shows how close the orb is. Prioritise tight; treat wide as supporting detail.",
    ],
}


def _with_sign_ja(value: Any) -> Any:
    if isinstance(value, dict):
        out = {key: _with_sign_ja(item) for key, item in value.items()}
        if isinstance(out.get("sign"), str) and out["sign"] in SIGN_JA:
            items = list(out.items())
            index = [key for key, _ in items].index("sign") + 1
            items.insert(index, ("sign_ja", SIGN_JA[out["sign"]]))
            out = dict(items)
        return out
    if isinstance(value, list):
        return [_with_sign_ja(item) for item in value]
    return value


def _person_block(role: str, chart: PersonChart) -> dict[str, Any]:
    person = chart.person
    start, end = chart.window
    return _with_sign_ja({
        "role": role,
        "display_name": person.display_name,
        "birth_date": person.birth_date,
        "birth_time": {
            "status": person.time_accuracy,
            "value": person.birth_time if person.has_exact_time else None,
            "range_label": person.time_range_label if person.time_accuracy == "approximate" else None,
            "window_local": {"from": start.strftime("%H:%M"), "to": end.strftime("%H:%M")},
        },
        "birth_place": {
            "status": person.place_status,
            "label": person.place_label,
            "timezone": person.timezone,
            "lat": round(person.lat, 6) if person.place_status == "known" and person.lat is not None else None,
            "lng": round(person.lng, 6) if person.place_status == "known" and person.lng is not None else None,
        },
        "bodies": {name: body_summary(chart, name) for name in SYNASTRY_BODIES},
        "angles": angle_summary(chart),
        "houses": house_cusps(chart),
    })


def _availability(chart: PersonChart) -> dict[str, Any]:
    person = chart.person
    sign_uncertain = [
        name for name in SYNASTRY_BODIES
        if body_summary(chart, name).get("sign_certain") is False
    ]
    return {
        "birth_time": person.time_accuracy,
        "birth_place": person.place_status,
        "planet_positions": "range" if chart.ranged else "fixed",
        "sign_uncertain_bodies": sign_uncertain,
        "angles": "available" if person.has_houses else "not_calculated",
        "houses": "available" if person.has_houses else "not_calculated",
    }


def pair_id(person_a: PersonInput, person_b: PersonInput) -> str:
    def key(person: PersonInput) -> dict[str, Any]:
        return {
            "birth_date": person.birth_date,
            "time_accuracy": person.time_accuracy,
            "birth_time": person.birth_time,
            "time_range_label": person.time_range_label,
            "timezone": person.timezone,
            "place_status": person.place_status,
            "lat": round(person.lat, 6) if person.lat is not None else None,
            "lng": round(person.lng, 6) if person.lng is not None else None,
        }
    raw = json.dumps({"a": key(person_a), "b": key(person_b)}, sort_keys=True)
    return "pair_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def build_synastry_doc(
    person_a: PersonInput,
    person_b: PersonInput,
    *,
    lang: str = "ja",
    generated_at: datetime | None = None,
) -> dict[str, Any]:
    result = calculate_synastry(person_a, person_b)
    chart_a: PersonChart = result["charts"]["a"]
    chart_b: PersonChart = result["charts"]["b"]
    overlays = result["house_overlays"]
    generated = (generated_at or datetime.now(timezone.utc)).isoformat()
    return {
        "version": SYNASTRY_YAML_VERSION,
        "meta": {
            "schema_version": "1.0",
            "product_type": SYNASTRY_PRODUCT_TYPE,
            "data_role": "synastry",
            "pair_id": pair_id(person_a, person_b),
            "generated_at": generated,
            "language": lang,
        },
        "calculation": {
            "engine": "Swiss Ephemeris",
            "core_mode": result["engine"]["core_mode"],
            "western_core_version": result["engine"]["western_core_version"],
            "rule_set_id": SYNASTRY_RULE_SET_ID,
            "zodiac": "tropical",
            "house_system": HOUSE_SYSTEM,
            "time_window_sample_minutes": SAMPLE_INTERVAL_MINUTES,
            "aspect_sample_resolution_deg": ASPECT_SAMPLE_RESOLUTION_DEG,
        },
        "calculation_rules": {
            "bodies": list(SYNASTRY_BODIES),
            "angles": list(ANGLE_NAMES),
            "angles_used_when": "birth_time exact and birth_place known",
            "aspects": {name: {"angle": angle, "orb": ORB[name]} for name, angle in ASPECTS.items()},
            "orb_tiers": {tier: f"orb <= {limit}" for tier, limit in ORB_TIER_LIMITS} | {"wide": "orb > 4.0"},
            "certainty": {
                "certain": "holds for every possible birth time of both people",
                "possible": "holds only for part of the possible birth-time window",
            },
        },
        "persons": {
            "a": _person_block("requester", chart_a),
            "b": _person_block("partner", chart_b),
        },
        "data_availability": {
            "a": _availability(chart_a),
            "b": _availability(chart_b),
            "b_in_a_houses": "available" if overlays["b_in_a_houses"]["available"] else "not_calculated",
            "a_in_b_houses": "available" if overlays["a_in_b_houses"]["available"] else "not_calculated",
        },
        "synastry": _with_sign_ja({
            "aspects": result["aspects"],
            "focus": result["focus"],
            "sign_comparison": result["sign_comparison"],
            "house_overlays": overlays,
        }),
        "for_ai": FOR_AI_RULES.get(lang, FOR_AI_RULES["en"]),
    }


def dump_synastry_yaml(doc: dict[str, Any]) -> str:
    return yaml.safe_dump(doc, allow_unicode=True, sort_keys=False, width=120)


def build_synastry_yaml(
    person_a: PersonInput,
    person_b: PersonInput,
    *,
    lang: str = "ja",
) -> tuple[str, dict[str, Any]]:
    doc = build_synastry_doc(person_a, person_b, lang=lang)
    return dump_synastry_yaml(doc), doc
