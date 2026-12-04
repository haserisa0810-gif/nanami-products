from __future__ import annotations

import csv
from functools import lru_cache
from pathlib import Path

PREFECTURE_COORDS: dict[str, tuple[float, float]] = {
    "北海道": (43.06417, 141.34694), "青森": (40.82444, 140.74000), "岩手": (39.70361, 141.15250),
    "宮城": (38.26889, 140.87194), "秋田": (39.71861, 140.10250), "山形": (38.24056, 140.36333),
    "福島": (37.75000, 140.46778), "茨城": (36.34139, 140.44667), "栃木": (36.56583, 139.88361),
    "群馬": (36.39111, 139.06083), "埼玉": (35.85694, 139.64889), "千葉": (35.60472, 140.12333),
    "東京": (35.68950, 139.69170), "神奈川": (35.44778, 139.64250), "新潟": (37.90222, 139.02361),
    "富山": (36.69528, 137.21139), "石川": (36.59444, 136.62556), "福井": (36.06528, 136.22194),
    "山梨": (35.66389, 138.56833), "長野": (36.65139, 138.18111), "岐阜": (35.39111, 136.72222),
    "静岡": (34.97694, 138.38306), "愛知": (35.18028, 136.90667), "三重": (34.73028, 136.50861),
    "滋賀": (35.00444, 135.86833), "京都": (35.02139, 135.75556), "大阪": (34.68639, 135.52000),
    "兵庫": (34.69139, 135.18306), "奈良": (34.68528, 135.83278), "和歌山": (34.22611, 135.16750),
    "鳥取": (35.50361, 134.23833), "島根": (35.47222, 133.05056), "岡山": (34.66167, 133.93500),
    "広島": (34.39639, 132.45944), "山口": (34.18583, 131.47139), "徳島": (34.06583, 134.55944),
    "香川": (34.34028, 134.04333), "愛媛": (33.84167, 132.76611), "高知": (33.55972, 133.53111),
    "福岡": (33.60639, 130.41806), "佐賀": (33.24944, 130.29889), "長崎": (32.74472, 129.87361),
    "熊本": (32.78972, 130.74167), "大分": (33.23806, 131.61250), "宮崎": (31.91111, 131.42389),
    "鹿児島": (31.56028, 130.55806), "沖縄": (26.21250, 127.68111),
}

PREFECTURE_OPTIONS = [
    "北海道", "青森県", "岩手県", "宮城県", "秋田県", "山形県", "福島県", "茨城県", "栃木県", "群馬県",
    "埼玉県", "千葉県", "東京都", "神奈川県", "新潟県", "富山県", "石川県", "福井県", "山梨県", "長野県",
    "岐阜県", "静岡県", "愛知県", "三重県", "滋賀県", "京都府", "大阪府", "兵庫県", "奈良県", "和歌山県",
    "鳥取県", "島根県", "岡山県", "広島県", "山口県", "徳島県", "香川県", "愛媛県", "高知県",
    "福岡県", "佐賀県", "長崎県", "熊本県", "大分県", "宮崎県", "鹿児島県", "沖縄県",
]

FULL_NAME_TO_BASE = {p: p.rstrip("都道府県") for p in PREFECTURE_OPTIONS}
FULL_NAME_TO_BASE.update({"東京都": "東京", "京都府": "京都", "大阪府": "大阪", "北海道": "北海道"})

ALIASES = {"tokyo": "東京", "osaka": "大阪", "kyoto": "京都", "hokkaido": "北海道", "kanagawa": "神奈川"}
MUNICIPALITY_COORDS_PATH = Path(__file__).resolve().parent.parent / "data" / "location" / "generated" / "municipality_coords.csv"

def normalize_prefecture_name(value: str | None) -> str:
    if not value:
        return ""
    v = value.strip()
    if v in FULL_NAME_TO_BASE:
        return FULL_NAME_TO_BASE[v]
    if v.lower() in ALIASES:
        return ALIASES[v.lower()]
    if v.endswith(("都", "府", "県")):
        v = v[:-1]
    return v

def normalize_city_name(value: str | None) -> str:
    if not value:
        return ""
    return "".join(str(value).strip().split())

def prefecture_full_name(value: str | None) -> str:
    name = normalize_prefecture_name(value)
    for full_name, base_name in FULL_NAME_TO_BASE.items():
        if base_name == name:
            return full_name
    return value.strip() if value else ""

@lru_cache(maxsize=1)
def load_municipality_coords() -> dict[tuple[str, str], tuple[float, float]]:
    if not MUNICIPALITY_COORDS_PATH.exists():
        return {}
    coords: dict[tuple[str, str], tuple[float, float]] = {}
    with MUNICIPALITY_COORDS_PATH.open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            prefecture = prefecture_full_name(row.get("prefecture"))
            city = normalize_city_name(row.get("city"))
            if not prefecture or not city:
                continue
            try:
                coords[(prefecture, city)] = (float(row["lat"]), float(row["lon"]))
            except (KeyError, TypeError, ValueError):
                continue
    return coords

def resolve_municipality(prefecture: str | None, city: str | None) -> tuple[str, str, float, float] | None:
    full_prefecture = prefecture_full_name(prefecture)
    city_name = normalize_city_name(city)
    if not full_prefecture or not city_name:
        return None
    coords = load_municipality_coords().get((full_prefecture, city_name))
    if not coords:
        return None
    return full_prefecture, city_name, coords[0], coords[1]

def resolve_prefecture(prefecture: str | None) -> tuple[str, float, float]:
    name = normalize_prefecture_name(prefecture)
    coords = PREFECTURE_COORDS.get(name)
    if not coords:
        raise ValueError(f"都道府県の座標が未登録です: {prefecture}")
    return name, coords[0], coords[1]


def stored_birth_coordinates(source: dict) -> tuple[float, float] | None:
    """Birth coordinates from a stored chart's ``input`` block, or None.

    Charts created before 2026-05-14 stored only the prefecture, and their
    natal chart was calculated from that prefecture's coordinates. Fall back
    to the same coordinates so those charts can still build a planner.
    """
    lat = source.get("birth_lat")
    lng = source.get("birth_lng")
    if lat is not None and lng is not None:
        return float(lat), float(lng)
    prefecture = source.get("prefecture")
    if not prefecture:
        return None
    try:
        _name, lat, lng = resolve_prefecture(str(prefecture))
    except ValueError:
        return None
    return lat, lng
