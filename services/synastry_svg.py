"""Synastry bi-wheel SVG drawn from the synastry YAML document.

Inner ring: the requester (persons.a), with houses when they were calculated.
Outer ring: the partner (persons.b). Lines in the centre are synastry aspects:
solid for certain, dashed for possible. A body whose position is a range
(unknown or approximate birth time) is drawn as an arc over that range.
The wheel uses the same orientation as the personal horoscope SVG.
"""

from __future__ import annotations

import html
from typing import Any

from services.chart_svg import PLANET_SYMBOLS, SIGN_LABELS, _attrs, _circle, _line, _polar, _text

BODY_ORDER = ("Sun", "Moon", "Mercury", "Venus", "Mars", "Jupiter", "Saturn", "Uranus", "Neptune", "Pluto")
COLORS = {"a": "#8e6d44", "b": "#3f7380"}
ASPECT_COLORS = {
    "conjunction": "#8a6d3b",
    "sextile": "#4f8f7b",
    "square": "#b45b50",
    "trine": "#4b7da8",
    "opposition": "#9b5f9f",
}

LABELS = {
    "ja": {"title": "ふたりのシナストリーチャート", "inner": "内側", "outer": "外側",
           "certain": "実線：確定したアスペクト", "possible": "点線：出生時刻の幅の中で成立する可能性",
           "range": "弧：出生時刻が不明・推定のため位置に幅がある天体", "default_a": "依頼者", "default_b": "お相手"},
    "en": {"title": "Synastry chart", "inner": "Inner", "outer": "Outer",
           "certain": "Solid line: certain aspect", "possible": "Dashed line: possible within the birth-time window",
           "range": "Arc: position range (birth time unknown or approximate)", "default_a": "Requester", "default_b": "Partner"},
    "es": {"title": "Carta de sinastría", "inner": "Interior", "outer": "Exterior",
           "certain": "Línea continua: aspecto seguro", "possible": "Línea discontinua: posible dentro del margen horario",
           "range": "Arco: rango de posición (hora desconocida o aproximada)", "default_a": "Consultante", "default_b": "Otra persona"},
    "de": {"title": "Synastrie-Horoskop", "inner": "Innen", "outer": "Außen",
           "certain": "Durchgezogen: sicherer Aspekt", "possible": "Gestrichelt: möglich im Geburtszeit-Fenster",
           "range": "Bogen: Positionsbereich (Geburtszeit unbekannt oder ungefähr)", "default_a": "Fragende Person", "default_b": "Gegenüber"},
}


def _span(range_info: dict[str, Any]) -> tuple[float, float]:
    start = float(range_info["from"])
    width = (float(range_info["to"]) - start) % 360
    return start, width


def _body_points(person: dict[str, Any]) -> list[dict[str, Any]]:
    points: list[dict[str, Any]] = []
    for name in BODY_ORDER:
        body = (person.get("bodies") or {}).get(name) or {}
        if body.get("status") == "fixed":
            points.append({"name": name, "lon": float(body["absolute_longitude"]), "width": 0.0})
        elif body.get("status") == "range":
            start, width = _span(body["longitude_range"])
            points.append({"name": name, "lon": (start + width / 2) % 360, "start": start, "width": width})
    angles = person.get("angles") or {}
    if angles.get("available"):
        for name in ("ASC", "MC"):
            if isinstance(angles.get(name), dict):
                points.append({"name": name, "lon": float(angles[name]["absolute_longitude"]), "width": 0.0})
    for idx, point in enumerate(sorted(points, key=lambda item: item["lon"])):
        point["lane"] = idx % 2
    return points


def _arc(cx: float, cy: float, radius: float, start: float, width: float, **attrs: Any) -> str:
    steps = max(2, int(width) + 1)
    coords = [_polar(cx, cy, radius, start + width * i / steps) for i in range(steps + 1)]
    path = " ".join(f"{x:.2f},{y:.2f}" for x, y in coords)
    return f'<polyline points="{path}" fill="none" {_attrs(**attrs)}/>'


def _ring(parts: list[str], cx: float, cy: float, points: list[dict[str, Any]], *, side: str, base_r: float, lane_step: float, tick_r: float) -> None:
    color = COLORS[side]
    for point in points:
        radius = base_r - point["lane"] * lane_step
        if point["width"] > 0:
            parts.append(_arc(cx, cy, tick_r, point["start"], point["width"], stroke=color, stroke_width="7",
                              stroke_linecap="round", opacity=".45"))
        else:
            parts.append(_line(cx, cy, tick_r - 6, tick_r + 6, point["lon"], stroke=color, stroke_width="2.4"))
        x, y = _polar(cx, cy, radius, point["lon"])
        is_angle = point["name"] in {"ASC", "MC"}
        label = PLANET_SYMBOLS.get(point["name"], point["name"])
        dashed = {"stroke_dasharray": "4 3"} if point["width"] > 0 else {}
        parts.append(f'<g class="synastry-body side-{side}" data-side="{side}" data-body="{html.escape(point["name"])}">')
        parts.append(_circle(x, y, 22, fill="#fffaf2", stroke=color, stroke_width="2", **dashed))
        parts.append(_text(x, y + (5 if is_angle else 9), label, fill=color, text_anchor="middle",
                           class_="angle" if is_angle else "planet"))
        if point["width"] > 0:
            title = f'{point["name"]} {point["start"]:.1f}°–{(point["start"] + point["width"]) % 360:.1f}°'
        else:
            title = f'{point["name"]} {point["lon"]:.2f}°'
        parts.append(f"<title>{html.escape(title)}</title></g>")


def build_synastry_svg(doc: dict[str, Any], *, lang: str = "ja") -> str:
    labels = LABELS.get(lang, LABELS["en"])
    persons = doc.get("persons") or {}
    person_a, person_b = persons.get("a") or {}, persons.get("b") or {}
    name_a = str(person_a.get("display_name") or labels["default_a"])
    name_b = str(person_b.get("display_name") or labels["default_b"])

    width, height = 1080, 1240
    cx, cy = 540, 600
    outer, zodiac = 470, 428
    b_ring, a_ring = 400, 300
    divider, inner, aspect_r = 340, 248, 170

    parts: list[str] = [
        f'<svg class="synastry-svg" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{width}" height="{height}" role="img" aria-label="{html.escape(labels["title"])}">',
        '<defs><style>.synastry-svg text{font-family:"Segoe UI Symbol","Noto Sans Symbols 2","Noto Sans Symbols",Arial,"Noto Sans JP",sans-serif}'
        '.planet{font-size:26px}.angle{font-size:14px;font-weight:700}.sign{font-size:30px;paint-order:stroke fill;stroke:#fffaf2;stroke-width:9px;stroke-linejoin:round}'
        '.house-number{font-size:18px;font-weight:700}.small{font-size:20px}.legend{font-size:17px}</style></defs>',
        f'<rect width="{width}" height="{height}" fill="#fbf4e9"/>',
        f'<rect x="28" y="28" width="{width - 56}" height="{height - 56}" rx="32" fill="none" stroke="#b79b74" stroke-width="2"/>',
        _text(cx, 84, labels["title"], fill="#3b2b1d", text_anchor="middle", font_size="34", font_weight="700"),
        _text(cx, 118, f'{labels["inner"]}: {name_a}　/　{labels["outer"]}: {name_b}', fill="#80684a", text_anchor="middle", class_="small"),
        _circle(cx, cy, outer, fill="rgba(255,255,255,.35)", stroke="#9d7c54", stroke_width="3"),
        _circle(cx, cy, zodiac, fill="none", stroke="#c8aa82", stroke_width="1.5"),
        _circle(cx, cy, divider, fill="none", stroke="#d0b792", stroke_width="1.2"),
        _circle(cx, cy, inner, fill="rgba(255,255,255,.22)", stroke="#d0b792", stroke_width="1.2"),
        _circle(cx, cy, aspect_r, fill="rgba(255,255,255,.18)", stroke="#e0ccb0", stroke_width="1"),
    ]
    for lon in range(0, 360, 30):
        parts.append(_line(cx, cy, zodiac, outer, lon, stroke="#b89a72", stroke_width="1.4"))
    for lon in range(0, 360, 5):
        parts.append(_line(cx, cy, zodiac - (10 if lon % 10 == 0 else 5), zodiac, lon, stroke="#d8c4a7", stroke_width="1"))
    for i, label in enumerate(SIGN_LABELS):
        x, y = _polar(cx, cy, (zodiac + outer) / 2, i * 30 + 15)
        parts.append(_text(x, y, label, fill="#73593b", text_anchor="middle", dominant_baseline="central", class_="sign"))

    houses = person_a.get("houses") or {}
    if houses.get("available"):
        cusps = [(int(num), float(item["absolute_longitude"])) for num, item in (houses.get("cusps") or {}).items()]
        cusps.sort()
        for idx, (num, lon) in enumerate(cusps):
            strong = num in {1, 4, 7, 10}
            parts.append(_line(cx, cy, aspect_r, divider, lon, stroke="#c0a17a", stroke_width="2.2" if strong else "1"))
            next_lon = cusps[(idx + 1) % len(cusps)][1]
            mid = (lon + ((next_lon - lon) % 360) / 2) % 360
            x, y = _polar(cx, cy, (aspect_r + inner) / 2, mid)
            parts.append(_text(x, y + 6, str(num), fill="#7d603b", text_anchor="middle", class_="house-number"))

    points_a = _body_points(person_a)
    points_b = _body_points(person_b)
    by_side = {"a": {p["name"]: p for p in points_a}, "b": {p["name"]: p for p in points_b}}
    for aspect in (doc.get("synastry") or {}).get("aspects") or []:
        a_point = by_side["a"].get(aspect.get("a_body"))
        b_point = by_side["b"].get(aspect.get("b_body"))
        color = ASPECT_COLORS.get(str(aspect.get("aspect")))
        if not a_point or not b_point or not color:
            continue
        possible = aspect.get("certainty") != "certain"
        generational = bool(aspect.get("generational"))
        style: dict[str, Any] = {
            "stroke": color,
            "stroke_width": "1.2" if generational else ("1.6" if possible else "2.2"),
            "opacity": ".35" if generational else (".55" if possible else ".85"),
            "data_aspect": aspect.get("id", ""),
        }
        if possible:
            style["stroke_dasharray"] = "7 6"
        x1, y1 = _polar(cx, cy, aspect_r, a_point["lon"])
        x2, y2 = _polar(cx, cy, aspect_r, b_point["lon"])
        parts.append(f'<line x1="{x1:.2f}" y1="{y1:.2f}" x2="{x2:.2f}" y2="{y2:.2f}" {_attrs(**style)}/>')

    _ring(parts, cx, cy, points_b, side="b", base_r=b_ring, lane_step=40, tick_r=zodiac)
    _ring(parts, cx, cy, points_a, side="a", base_r=a_ring, lane_step=40, tick_r=divider)

    legend_y = height - 128
    parts.append(f'<line x1="120" y1="{legend_y}" x2="170" y2="{legend_y}" stroke="#4b7da8" stroke-width="2.2"/>')
    parts.append(_text(184, legend_y + 6, labels["certain"], fill="#5a4535", class_="legend"))
    parts.append(f'<line x1="120" y1="{legend_y + 34}" x2="170" y2="{legend_y + 34}" stroke="#4b7da8" stroke-width="1.6" stroke-dasharray="7 6"/>')
    parts.append(_text(184, legend_y + 40, labels["possible"], fill="#5a4535", class_="legend"))
    parts.append(f'<line x1="120" y1="{legend_y + 68}" x2="170" y2="{legend_y + 68}" stroke="#3f7380" stroke-width="7" stroke-linecap="round" opacity=".45"/>')
    parts.append(_text(184, legend_y + 74, labels["range"], fill="#5a4535", class_="legend"))
    parts.append("</svg>")
    return "\n".join(parts)
