"""Western synastry (two-person compatibility) calculation.

Positions come from the existing engine (``calc_western_from_payload``), called
exactly as the personal chart does, so a person with a known birth time gets the
same positions as in their personal chart.

When a birth time is unknown or only approximate, the whole possible birth
window is sampled. Every value that can change inside that window is reported
as a range, never as a fixed fact: no assumed noon position is exposed, and an
aspect that only holds for part of the window is marked ``possible``.

Aspect angles and orbs are the existing natal rule set (``western_core``),
which is synced from nanami-astro and must not be edited here.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from services.birth_time import APPROXIMATE_TIME_RANGES
from services.location import stored_birth_coordinates
from services.western_calc import calc_western_from_payload
from services.western_core import (
    ASPECTS,
    ORB,
    WESTERN_CORE_VERSION,
    angle_diff,
    house_of,
    norm360,
    sign_of,
)

SYNASTRY_RULE_SET_ID = "synastry_v1"
HOUSE_SYSTEM = "P"
SAMPLE_INTERVAL_MINUTES = 30
# Aspect checks use samples at most this far apart (in degrees) per body.
ASPECT_SAMPLE_RESOLUTION_DEG = 0.25
SYNASTRY_BODIES = (
    "Sun", "Moon", "Mercury", "Venus", "Mars",
    "Jupiter", "Saturn", "Uranus", "Neptune", "Pluto",
)
ANGLE_NAMES = ("ASC", "MC")
GENERATIONAL_BODIES = frozenset({"Uranus", "Neptune", "Pluto"})
ORB_TIER_LIMITS = (("tight", 2.0), ("medium", 4.0))
TIME_ACCURACIES = frozenset({"exact", "approximate", "unknown"})
PLACE_STATUSES = frozenset({"known", "timezone_only"})

ELEMENT_BY_SIGN = {
    "Ari": "fire", "Leo": "fire", "Sag": "fire",
    "Tau": "earth", "Vir": "earth", "Cap": "earth",
    "Gem": "air", "Lib": "air", "Aqu": "air",
    "Can": "water", "Sco": "water", "Pis": "water",
}
MODE_BY_SIGN = {
    "Ari": "cardinal", "Can": "cardinal", "Lib": "cardinal", "Cap": "cardinal",
    "Tau": "fixed", "Leo": "fixed", "Sco": "fixed", "Aqu": "fixed",
    "Gem": "mutable", "Vir": "mutable", "Sag": "mutable", "Pis": "mutable",
}
COMPLEMENTARY_ELEMENTS = frozenset({frozenset({"fire", "air"}), frozenset({"earth", "water"})})
SIGN_COMPARISON_BODIES = ("Sun", "Moon", "Mercury", "Venus", "Mars", "ASC")

FOCUS_GROUPS = {
    "sun_moon": ({"Sun", "Moon"}, "both"),
    "venus_mars": ({"Venus", "Mars"}, "both"),
    "mercury": ({"Mercury"}, "either"),
    "jupiter_saturn": ({"Jupiter", "Saturn"}, "either"),
    "angles": (set(ANGLE_NAMES), "either"),
}


class SynastryInputError(ValueError):
    """Birth data that cannot be used for a synastry calculation."""


@dataclass(frozen=True)
class PersonInput:
    birth_date: str
    time_accuracy: str
    timezone: str
    place_status: str
    birth_time: str | None = None
    time_range_label: str | None = None
    lat: float | None = None
    lng: float | None = None
    place_label: str | None = None
    display_name: str | None = None

    @property
    def has_exact_time(self) -> bool:
        return self.time_accuracy == "exact"

    @property
    def has_houses(self) -> bool:
        """Houses and angles need both an exact time and a known place."""
        return self.has_exact_time and self.place_status == "known"


def _parse_hhmm(value: str) -> time:
    try:
        hour, minute = (int(part) for part in value.split(":")[:2])
        return time(hour, minute)
    except (ValueError, AttributeError) as exc:
        raise SynastryInputError(f"invalid time: {value!r}") from exc


def validate_person(person: PersonInput) -> None:
    try:
        date.fromisoformat(person.birth_date)
    except (TypeError, ValueError) as exc:
        raise SynastryInputError(f"invalid birth_date: {person.birth_date!r}") from exc
    if person.time_accuracy not in TIME_ACCURACIES:
        raise SynastryInputError(f"invalid time_accuracy: {person.time_accuracy!r}")
    if person.time_accuracy == "exact":
        if not person.birth_time:
            raise SynastryInputError("an exact birth time is required")
        _parse_hhmm(person.birth_time)
    if person.time_accuracy == "approximate" and person.time_range_label not in APPROXIMATE_TIME_RANGES:
        raise SynastryInputError(f"invalid time_range_label: {person.time_range_label!r}")
    try:
        ZoneInfo(person.timezone)
    except (ZoneInfoNotFoundError, ValueError, TypeError) as exc:
        raise SynastryInputError(f"invalid timezone: {person.timezone!r}") from exc
    if person.place_status not in PLACE_STATUSES:
        raise SynastryInputError(f"invalid place_status: {person.place_status!r}")
    if person.place_status == "known":
        if person.lat is None or person.lng is None:
            raise SynastryInputError("coordinates are required when the birth place is known")
        if not (-90 <= person.lat <= 90 and -180 <= person.lng <= 180):
            raise SynastryInputError("coordinates are out of range")


def birth_window(person: PersonInput) -> tuple[datetime, datetime]:
    """Local (naive) first and last possible birth minute."""
    day = date.fromisoformat(person.birth_date)
    if person.time_accuracy == "exact":
        moment = datetime.combine(day, _parse_hhmm(str(person.birth_time)))
        return moment, moment
    if person.time_accuracy == "approximate":
        start_text, end_text = APPROXIMATE_TIME_RANGES[str(person.time_range_label)]["estimated_range"].split("-")
        return datetime.combine(day, _parse_hhmm(start_text)), datetime.combine(day, _parse_hhmm(end_text))
    return datetime.combine(day, time(0, 0)), datetime.combine(day, time(23, 59))


def _sample_times(start: datetime, end: datetime) -> list[datetime]:
    times = [start]
    step = timedelta(minutes=SAMPLE_INTERVAL_MINUTES)
    while times[-1] + step < end:
        times.append(times[-1] + step)
    if times[-1] != end:
        times.append(end)
    return times


def _engine_positions(person: PersonInput, local: datetime) -> dict[str, Any]:
    """One engine call, with the payload built the way the personal chart builds it."""
    offset = local.replace(tzinfo=ZoneInfo(person.timezone)).utcoffset()
    tz_offset_hours = offset.total_seconds() / 3600 if offset is not None else 0.0
    with_place = person.has_houses
    payload = {
        "year": local.year, "month": local.month, "day": local.day,
        "hour": local.hour, "minute": local.minute,
        "birth_time": f"{local.hour:02d}:{local.minute:02d}",
        "lat": person.lat if with_place else None,
        "lng": person.lng if with_place else None,
        "city": person.place_label,
        "tz_offset_hours": tz_offset_hours,
        "house_system": HOUSE_SYSTEM,
        "include_asteroids": False,
        "include_chiron": False,
        "include_lilith": False,
        "include_vertex": False,
    }
    raw = calc_western_from_payload(payload)
    planets = {p["name"]: p for p in raw.get("planets", [])}
    return {
        "lons": {name: float(planets[name]["lon"]) for name in SYNASTRY_BODIES if name in planets},
        "retrograde": {name: bool(planets[name].get("retrograde")) for name in SYNASTRY_BODIES if name in planets},
        "angles": {
            name: float(planets[name]["lon"])
            for name in ANGLE_NAMES
            if with_place and name in planets
        },
        "cusps": [float(h["lon"]) for h in raw.get("houses", [])] if with_place else [],
        "core_mode": (raw.get("calc_engine") or {}).get("core_mode"),
    }


@dataclass
class PersonChart:
    person: PersonInput
    window: tuple[datetime, datetime]
    samples: list[tuple[datetime, dict[str, Any]]]
    summaries: dict[str, dict[str, Any]] = field(default_factory=dict)

    @property
    def ranged(self) -> bool:
        return len(self.samples) > 1

    @property
    def first(self) -> dict[str, Any]:
        return self.samples[0][1]

    def body_lons(self, name: str) -> list[float]:
        return [positions["lons"][name] for _local, positions in self.samples]

    def points(self) -> dict[str, list[float]]:
        """Positions used for aspects: planets, plus angles when computable."""
        points = {name: self.body_lons(name) for name in SYNASTRY_BODIES if name in self.first["lons"]}
        for name, lon in self.first["angles"].items():
            points[name] = [lon]
        return points


def calc_person(person: PersonInput) -> PersonChart:
    validate_person(person)
    start, end = birth_window(person)
    samples = [(local, _engine_positions(person, local)) for local in _sample_times(start, end)]
    return PersonChart(person=person, window=(start, end), samples=samples)


def _unwrap(lons: list[float]) -> list[float]:
    out = [lons[0]]
    for lon in lons[1:]:
        out.append(out[-1] + ((lon - out[-1] + 180) % 360) - 180)
    return out


def _sign_at(chart: PersonChart, local: datetime, name: str) -> str:
    return sign_of(_engine_positions(chart.person, local)["lons"][name])[0]


def _sign_boundary(chart: PersonChart, earlier: datetime, later: datetime, name: str) -> datetime:
    """First minute in (earlier, later] whose sign differs from ``earlier``'s."""
    before_sign = _sign_at(chart, earlier, name)
    lo, hi = earlier, later
    while (hi - lo) > timedelta(minutes=1):
        mid = lo + timedelta(minutes=((hi - lo).total_seconds() // 60) // 2)
        if _sign_at(chart, mid, name) == before_sign:
            lo = mid
        else:
            hi = mid
    return hi


def _sign_segments(chart: PersonChart, name: str) -> list[dict[str, Any]]:
    start, end = chart.window
    total_minutes = max(1.0, (end - start).total_seconds() / 60 + 1)
    segments: list[dict[str, Any]] = []
    seg_sign = sign_of(chart.samples[0][1]["lons"][name])[0]
    seg_start = start
    for (prev_local, prev_pos), (local, pos) in zip(chart.samples, chart.samples[1:]):
        sign = sign_of(pos["lons"][name])[0]
        if sign != sign_of(prev_pos["lons"][name])[0]:
            boundary = _sign_boundary(chart, prev_local, local, name)
            segments.append((seg_sign, seg_start, boundary - timedelta(minutes=1)))
            seg_sign, seg_start = sign, boundary
    segments.append((seg_sign, seg_start, end))
    return [
        {
            "sign": sign,
            "local_from": seg_from.strftime("%H:%M"),
            "local_to": seg_to.strftime("%H:%M"),
            "share": round(((seg_to - seg_from).total_seconds() / 60 + 1) / total_minutes, 2),
        }
        for sign, seg_from, seg_to in segments
    ]


def body_summary(chart: PersonChart, name: str) -> dict[str, Any]:
    if name not in chart.summaries:
        chart.summaries[name] = _body_summary(chart, name)
    return dict(chart.summaries[name])


def _body_summary(chart: PersonChart, name: str) -> dict[str, Any]:
    lons = chart.body_lons(name)
    retro = {positions["retrograde"][name] for _local, positions in chart.samples}
    if not chart.ranged:
        sign, degree = sign_of(lons[0])
        summary: dict[str, Any] = {
            "status": "fixed",
            "sign": sign,
            "degree": round(degree, 4),
            "absolute_longitude": round(norm360(lons[0]), 4),
            "retrograde": retro.pop(),
        }
        cusps = chart.first["cusps"]
        if cusps:
            summary["house"] = house_of(lons[0], cusps)
        return summary
    unwrapped = _unwrap(lons)
    low, high = min(unwrapped), max(unwrapped)
    segments = _sign_segments(chart, name)
    summary = {
        "status": "range",
        "sign_certain": len({segment["sign"] for segment in segments}) == 1,
        "longitude_range": {"from": round(norm360(low), 4), "to": round(norm360(high), 4)},
        "degree_span": round(high - low, 2),
        "retrograde": retro.pop() if len(retro) == 1 else "varies",
    }
    if summary["sign_certain"]:
        summary["sign"] = segments[0]["sign"]
    else:
        summary["sign_candidates"] = segments
    return summary


def angle_summary(chart: PersonChart) -> dict[str, Any]:
    angles = chart.first["angles"]
    if not angles:
        return {"available": False, "reason": _missing_house_reason(chart.person)}
    out: dict[str, Any] = {"available": True}
    for name, lon in angles.items():
        sign, degree = sign_of(lon)
        out[name] = {"sign": sign, "degree": round(degree, 4), "absolute_longitude": round(norm360(lon), 4)}
    return out


def house_cusps(chart: PersonChart) -> dict[str, Any]:
    cusps = chart.first["cusps"]
    if not cusps:
        return {"available": False, "reason": _missing_house_reason(chart.person)}
    out: dict[str, Any] = {"available": True, "system": HOUSE_SYSTEM, "cusps": {}}
    for number, lon in enumerate(cusps, 1):
        sign, degree = sign_of(lon)
        out["cusps"][str(number)] = {"sign": sign, "degree": round(degree, 4), "absolute_longitude": round(norm360(lon), 4)}
    return out


def _missing_house_reason(person: PersonInput) -> str:
    if not person.has_exact_time:
        return f"birth_time_{person.time_accuracy}"
    return "birth_place_unknown"


def _downsample(lons: list[float]) -> list[float]:
    if len(lons) <= 2:
        return lons
    unwrapped = _unwrap(lons)
    span = max(unwrapped) - min(unwrapped)
    count = min(len(lons), max(2, math.ceil(span / ASPECT_SAMPLE_RESOLUTION_DEG) + 1))
    if count >= len(lons):
        return lons
    step = (len(lons) - 1) / (count - 1)
    return [lons[round(i * step)] for i in range(count)]


def _orb_tier(orb: float) -> str:
    for tier, limit in ORB_TIER_LIMITS:
        if orb <= limit:
            return tier
    return "wide"


def synastry_aspects(chart_a: PersonChart, chart_b: PersonChart) -> list[dict[str, Any]]:
    points_a = {name: _downsample(lons) for name, lons in chart_a.points().items()}
    points_b = {name: _downsample(lons) for name, lons in chart_b.points().items()}
    aspects: list[dict[str, Any]] = []
    for name_a, lons_a in points_a.items():
        for name_b, lons_b in points_b.items():
            separations = [angle_diff(x, y) for x in lons_a for y in lons_b]
            for aspect, exact_angle in ASPECTS.items():
                limit = ORB[aspect]
                orbs = [abs(sep - exact_angle) for sep in separations]
                inside = sum(1 for orb in orbs if orb <= limit)
                if not inside:
                    continue
                certain = inside == len(orbs)
                item: dict[str, Any] = {
                    "id": f"A.{name_a}-B.{name_b}:{aspect}",
                    "a_body": name_a,
                    "b_body": name_b,
                    "aspect": aspect,
                    "certainty": "certain" if certain else "possible",
                }
                if len(orbs) == 1:
                    item["orb"] = round(orbs[0], 2)
                    item["tier"] = _orb_tier(orbs[0])
                else:
                    item["orb_range"] = {"min": round(min(orbs), 2), "max": round(max(orbs), 2)}
                    # A ranged aspect is graded by its widest possible orb.
                    item["tier"] = _orb_tier(max(orbs)) if certain else None
                    item["in_orb_share"] = round(inside / len(orbs), 2)
                    if not certain:
                        item["uncertain_because"] = [
                            f"{side}_birth_time_{chart.person.time_accuracy}"
                            for side, chart, lons in (("a", chart_a, lons_a), ("b", chart_b, lons_b))
                            if len(lons) > 1
                        ]
                item["orb_limit"] = limit
                item["generational"] = name_a in GENERATIONAL_BODIES and name_b in GENERATIONAL_BODIES
                aspects.append(item)
    order = {name: idx for idx, name in enumerate(SYNASTRY_BODIES + ANGLE_NAMES)}
    return sorted(
        aspects,
        key=lambda item: (
            item["certainty"] != "certain",
            item.get("orb", (item.get("orb_range") or {}).get("min", 99)),
            order[item["a_body"]],
            order[item["b_body"]],
        ),
    )


def house_overlay(owner: PersonChart, guest: PersonChart) -> dict[str, Any]:
    """Which of the owner's houses the guest's planets fall in."""
    cusps = owner.first["cusps"]
    if not cusps:
        return {"available": False, "reason": f"owner_{_missing_house_reason(owner.person)}"}
    placements: dict[str, Any] = {}
    for name in SYNASTRY_BODIES:
        houses: list[int] = []
        for lon in guest.body_lons(name):
            house = house_of(lon, cusps)
            if house is not None and house not in houses:
                houses.append(house)
        if len(houses) == 1:
            placements[name] = {"house": houses[0], "certainty": "certain"}
        else:
            placements[name] = {"house_candidates": houses, "certainty": "possible"}
    return {"available": True, "placements": placements}


def _possible_signs(chart: PersonChart, name: str) -> list[str]:
    if name in ANGLE_NAMES:
        lon = chart.first["angles"].get(name)
        return [sign_of(lon)[0]] if lon is not None else []
    summary = body_summary(chart, name)
    if summary.get("sign"):
        return [summary["sign"]]
    return [segment["sign"] for segment in summary["sign_candidates"]]


def _element_relation(sign_a: str, sign_b: str) -> str:
    element_a, element_b = ELEMENT_BY_SIGN[sign_a], ELEMENT_BY_SIGN[sign_b]
    if element_a == element_b:
        return "same"
    if frozenset({element_a, element_b}) in COMPLEMENTARY_ELEMENTS:
        return "complementary"
    return "different"


def sign_comparison(chart_a: PersonChart, chart_b: PersonChart) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for name in SIGN_COMPARISON_BODIES:
        signs_a, signs_b = _possible_signs(chart_a, name), _possible_signs(chart_b, name)
        if not signs_a or not signs_b:
            continue
        item: dict[str, Any] = {"a_signs": signs_a, "b_signs": signs_b}
        if len(signs_a) == 1 and len(signs_b) == 1:
            item["certainty"] = "certain"
            item["same_sign"] = signs_a[0] == signs_b[0]
            item["element_relation"] = _element_relation(signs_a[0], signs_b[0])
            item["same_mode"] = MODE_BY_SIGN[signs_a[0]] == MODE_BY_SIGN[signs_b[0]]
        else:
            item["certainty"] = "possible"
        out[name] = item
    return out


def focus_groups(aspects: list[dict[str, Any]]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for group, (names, rule) in FOCUS_GROUPS.items():
        if rule == "both":
            matches = [a["id"] for a in aspects if a["a_body"] in names and a["b_body"] in names]
        else:
            matches = [a["id"] for a in aspects if a["a_body"] in names or a["b_body"] in names]
        out[group] = matches
    return out


def calculate_synastry(person_a: PersonInput, person_b: PersonInput) -> dict[str, Any]:
    chart_a = calc_person(person_a)
    chart_b = calc_person(person_b)
    aspects = synastry_aspects(chart_a, chart_b)
    return {
        "charts": {"a": chart_a, "b": chart_b},
        "aspects": aspects,
        "focus": focus_groups(aspects),
        "sign_comparison": sign_comparison(chart_a, chart_b),
        "house_overlays": {
            "b_in_a_houses": house_overlay(chart_a, chart_b),
            "a_in_b_houses": house_overlay(chart_b, chart_a),
        },
        "engine": {
            "core_mode": chart_a.first["core_mode"],
            "western_core_version": WESTERN_CORE_VERSION,
        },
    }


def person_from_chart_doc(doc: dict[str, Any]) -> PersonInput:
    """The requester's birth data, read from a stored personal chart's YAML."""
    if not isinstance(doc, dict) or str(doc.get("version") or "").startswith("nanami-products-synastry"):
        raise SynastryInputError("a personal chart is required")
    input_block = doc.get("input") or {}
    birth_time_block = doc.get("birth_time") or {}
    accuracy = str(birth_time_block.get("accuracy") or input_block.get("birth_time_accuracy") or "exact")
    birth_time = None
    label = None
    if accuracy == "exact":
        birth_time = (
            birth_time_block.get("input_value")
            or input_block.get("calculation_time")
            or input_block.get("birth_time")
        )
    elif accuracy == "approximate":
        range_info = input_block.get("birth_time_range") or birth_time_block.get("range") or {}
        label = range_info.get("label")
    coordinates = stored_birth_coordinates(input_block)
    person = PersonInput(
        birth_date=str(input_block.get("birth_date") or ""),
        time_accuracy=accuracy,
        birth_time=str(birth_time) if birth_time else None,
        time_range_label=label,
        timezone=str(input_block.get("timezone") or "Asia/Tokyo"),
        place_status="known" if coordinates else "timezone_only",
        lat=coordinates[0] if coordinates else None,
        lng=coordinates[1] if coordinates else None,
        place_label=input_block.get("birth_place") or input_block.get("prefecture"),
        display_name=input_block.get("title"),
    )
    validate_person(person)
    return person
