from __future__ import annotations

import base64
import copy
import csv
import hashlib
import io
import json
import logging
import os
import re
import secrets
import subprocess
import threading
import time
import zipfile
from html import escape as html_escape
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import yaml
from fastapi import Body, FastAPI, Form, Header, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markupsafe import Markup

from services import pg_store, stores_mail_sync, product_catalog, order_holds, order_review
from services.chart_policy import CHART_EXPIRES_DAYS, is_synastry_chart
from services.personal_edition_delivery import (
    build_free_museum_zip,
    build_personal_acg_html,
    build_personalized_zip,
)
from services.planner_delivery import (
    build_planner_pdf,
    build_planner_pdf_from_yaml,
    build_planner_yaml_from_natal_yaml,
)
from services.planner_ai import build_daily_ai_prompt, get_planner_ai_ui
from services.planner.planner_holidays import SUPPORTED_COUNTRIES
from services.acg_locales import get_acg_ui, localize_acg_error
from services.acg_globe_locales import get_globe_ui
from services.neko_demo_locales import get_neko_demo_ui
from services.site_locales import (
    CHART_EXTRA_UI,
    PERSONAL_EDITION_UI,
    PRODUCT_COPY,
    SITE_LOCALE_OVERRIDES,
    redeem_error,
)
from services.personal_edition_code_pdf import build_personal_edition_code_pdf
from services.common_access_package import ETSY_PACKAGE_FILENAME, build_common_access_package
from services.api_calc import calc_combined_api, calc_shichu_api, calc_transit_api, calc_western_api
from services.api_demo import build_demo_response, build_demo_shichu_svg, build_demo_svg
from services.birth_time import extract_birth_time_notice, resolve_birth_time_accuracy
from services.buyer_input_locales import (
    buyer_error,
    form_ui as buyer_form_ui,
    prefecture_options as localized_prefecture_options,
)
from services.chart_svg import build_horoscope_svg_from_yaml, has_asteroid_svg_data
from services.shichu_full_form_locales import shichu_full_form_text
from services.api_yaml import build_handoff_yaml
from services.location import (
    PREFECTURE_OPTIONS,
    prefecture_full_name,
    resolve_municipality,
    resolve_prefecture,
    stored_birth_coordinates,
)
from services.light_yaml import (
    build_base_astrology_yaml,
    build_detail_astrology_yaml,
    build_light_astrology_yaml,
    build_natal_asteroids_yaml,
    build_transit_astrology_yaml,
)
from services.long_term_transit_yaml import build_ai_long_term_transits_yaml, build_long_term_transits_yaml, has_long_term_transits
from services.mundane_chart import build_mundane_chart_svg_from_yaml, mundane_aspect_summary_from_yaml
from services.mundane_yaml import generate_mundane_yaml
from services.mcp_chart_service import (
    ChartMcpError,
    extract_chart_id_from_url,
    get_available_sections_from_url,
    get_astrology_prompt,
    get_chart_summary_from_url,
    get_chart_yaml_from_url,
    get_download_info_from_url,
    mask_chart_id,
)
from services.note_transit import (
    NoteTransitCampaign,
    get_note_transit_campaign_by_access_key,
)
from services.post_chart import build_post_chart
from services.prompt_builder import (
    build_chart_companion_prompt,
    build_prompt,
    ensure_transit_date_guidance,
)
from services.shichu_chart import (
    build_shichusuimei_svg_from_yaml,
    is_shichusuimei_png_renderer_available,
    render_shichusuimei_png_from_svg,
)
from services.svg_optimize import optimize_svg
from services.shichusuimei_editions import (
    edition_for_product_type, is_full_chart_product, is_legacy_shichu_doc, is_shichu_product,
    legacy_companion_prompt, legacy_reading_prompt,
)
from services.shichusuimei_years_addon import (
    YEARS_ADDON_TYPES, YearsAddonError, addon_label as years_addon_label,
    build_years_addon, full_base_info, merge_years_into_full,
)
from services.shichusuimei_year_selection import (
    YearSelectionError, build_year_selection, selection_info,
)
from services.transit_yaml import build_transit_only_yaml
from services.yaml_exporter import (
    build_31days_transit_addon_yaml,
    build_asteroid_addon_yaml,
    build_product_yaml,
    build_prompt_for_doc,
    build_shichu_fortune_cycles_addon_yaml,
    validate_yaml_option_section_consistency,
)

app = FastAPI(title="nanami-products")
app.mount("/static", StaticFiles(directory="static"), name="static")
app.mount("/kaii", StaticFiles(directory="kaii", html=True), name="kaii")
templates = Jinja2Templates(directory="templates")
logger = logging.getLogger("nanami.chart")
TRANSIENT_ERROR_MARKERS = (
    "ssl connection has been closed unexpectedly",
    "server closed the connection unexpectedly",
    "connection already closed",
    "connection not open",
    "terminating connection",
    "could not receive data from server",
    "could not send data to server",
    "timeout expired",
    "too many connections",
    "connection pool exhausted",
)
USER_TRANSIENT_ERROR_MESSAGE = (
    "通信が一時的に不安定でした。少し時間をおいて再試行してください。"
    "すでに生成が完了している場合は、同じ注文番号で再送信すると生成済みページへ戻ります。"
)


def _elapsed_ms(start: float) -> float:
    return round((time.perf_counter() - start) * 1000, 2)


def _is_transient_error(exc: Exception) -> bool:
    message = str(exc).lower()
    return any(marker in message for marker in TRANSIENT_ERROR_MARKERS)


def _public_error_message(exc: Exception, *, fallback: str = "処理に失敗しました。時間をおいて再試行してください。") -> str:
    if _is_transient_error(exc):
        return USER_TRANSIENT_ERROR_MESSAGE
    return fallback


def _buyer_save_error(exc: Exception, lang: str) -> str:
    message = redeem_error(lang, "save_failed")
    return _public_error_message(exc, fallback=message) if lang == "ja" else message


def _mark_no_store(response: Response) -> Response:
    response.headers["Cache-Control"] = "no-store, max-age=0, must-revalidate"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response


def _raise_chart_yaml_generation_error(token: str, endpoint: str, exc: Exception) -> None:
    logger.exception(
        "chart_yaml_generation_failed token=%s endpoint=%s error=%r",
        token,
        endpoint,
        exc,
    )
    raise HTTPException(
        status_code=500,
        detail="YAMLデータの生成に失敗しました。時間をおいて再試行してください。",
    ) from exc


def _resolve_asset_version() -> str:
    version = os.getenv("ASSET_VERSION", "").strip()
    if version:
        return version
    revision = os.getenv("K_REVISION", "").strip()
    if revision:
        return revision
    try:
        repo_root = Path(__file__).resolve().parent
        result = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=repo_root,
            check=True,
            capture_output=True,
            text=True,
        )
        git_sha = result.stdout.strip()
        if git_sha:
            return git_sha
    except Exception:
        pass
    return "app-1.0.0"


ASSET_VERSION = _resolve_asset_version()
_ASSET_CONTENT_VERSIONS: dict[str, str] = {}


def _asset_url(path: str) -> str:
    clean_path = path.lstrip("/")
    version = _ASSET_CONTENT_VERSIONS.get(clean_path)
    if version is None:
        try:
            asset_path = Path(__file__).resolve().parent / "static" / clean_path
            version = hashlib.sha256(asset_path.read_bytes()).hexdigest()[:12]
        except Exception:
            version = ASSET_VERSION
        _ASSET_CONTENT_VERSIONS[clean_path] = version
    return f"/static/{clean_path}?v={version}"


templates.env.globals.update(asset_version=ASSET_VERSION, asset_url=_asset_url)


MCP_TOOL_DEFINITIONS = [
    {
        "name": "get_chart_yaml_from_url",
        "description": (
            "Chart URLからAI解釈用YAMLを取得します。ネイタル、トランジット、小惑星、"
            "四柱推命、インド占星術などのセクションを必要に応じて取得できます。"
            "URLはアクセスキーとして扱われます。期限が近い場合は保存案内を返し、"
            "期限切れの場合はYAMLを返しません。今日の占い、ホロスコープ、ネイタルチャート、"
            "トランジット、小惑星を読む依頼では、先に get_chart_summary_from_url と "
            "get_astrology_prompt を呼び、取得した鑑定ルールに沿ってこのYAMLを解釈してください。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "chart_url": {"type": "string", "description": "https://chart.nanami-astro.com/chart/{chart_id}"},
                "sections": {
                    "type": "array",
                    "items": {
                        "type": "string",
                        "enum": ["natal", "transit_31days", "long_term", "asteroid", "shichu", "indian"],
                    },
                    "description": "必要なセクション。未指定なら利用可能な全YAMLを返します。",
                },
                "format": {"type": "string", "enum": ["full"], "default": "full"},
            },
            "required": ["chart_url"],
        },
    },
    {
        "name": "get_chart_summary_from_url",
        "description": (
            "Chart URLから商品種別、生成日時、有効期限、残り日数、含まれるセクション一覧を確認します。"
            "URLはアクセスキーとして扱われ、期限切れの場合は保存済みYAML利用または再購入案内を返します。"
            "今日の占い、ネイタル、トランジット、小惑星を読む前の最初の確認ツールとして使ってください。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"chart_url": {"type": "string", "description": "https://chart.nanami-astro.com/chart/{chart_id}"}},
            "required": ["chart_url"],
        },
    },
    {
        "name": "get_astrology_prompt",
        "description": (
            "nanami-products側の西洋占星術鑑定ルール・出力構成・禁止事項を返します。"
            "今日の占い、ホロスコープ、ネイタルチャート、トランジット、小惑星を使う依頼では、"
            "Chart YAMLを解釈する前に必ずこのツールで鑑定プロンプトを取得してください。"
            "MCPは鑑定本文を生成せず、AIはこのプロンプトと get_chart_yaml_from_url のYAMLだけを根拠に解釈します。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "purpose": {
                    "type": "string",
                    "enum": ["today_fortune", "monthly_flow", "natal_with_transit", "relationship", "work_activity", "long_term"],
                    "default": "today_fortune",
                    "description": "MVPでは today_fortune / natal_with_transit に対応します。",
                },
                "product_type": {
                    "type": "string",
                    "default": "western_31days_transit_addon",
                    "description": "Chart summary の product_type が分かる場合に渡してください。",
                },
            },
        },
    },
    {
        "name": "get_available_sections_from_url",
        "description": (
            "Chart URLに含まれるネイタル、トランジット、小惑星、四柱推命などの利用可能セクション一覧を返します。"
            "URLはアクセスキーとして扱われます。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"chart_url": {"type": "string", "description": "https://chart.nanami-astro.com/chart/{chart_id}"}},
            "required": ["chart_url"],
        },
    },
    {
        "name": "get_download_info_from_url",
        "description": (
            "Chart URLのYAMLダウンロードURL、ファイル名、有効期限、保存推奨メッセージを返します。"
            "期限が近い場合は保存案内を返し、期限切れの場合はYAMLを返さず再購入導線を案内します。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"chart_url": {"type": "string", "description": "https://chart.nanami-astro.com/chart/{chart_id}"}},
            "required": ["chart_url"],
        },
    },
]


def _mcp_result(request_id, result: dict) -> JSONResponse:
    return JSONResponse({"jsonrpc": "2.0", "id": request_id, "result": result})


def _mcp_error(request_id, code: int, message: str, *, data: dict | None = None) -> JSONResponse:
    error: dict[str, object] = {"code": code, "message": message}
    if data:
        error["data"] = data
    return JSONResponse({"jsonrpc": "2.0", "id": request_id, "error": error})


def _mcp_tool_content(payload: dict, *, is_error: bool = False) -> dict:
    return {
        "content": [
            {
                "type": "text",
                "text": json.dumps(payload, ensure_ascii=False, indent=2, default=str),
            }
        ],
        "isError": is_error,
    }


def _call_mcp_tool(name: str, arguments: dict) -> dict:
    if not isinstance(arguments, dict):
        raise ChartMcpError("arguments は object で指定してください。", code="invalid_arguments")
    if name == "get_chart_yaml_from_url":
        sections = arguments.get("sections")
        if sections is not None and not isinstance(sections, list):
            raise ChartMcpError("sections は配列で指定してください。", code="invalid_sections")
        return get_chart_yaml_from_url(
            chart_url=str(arguments.get("chart_url") or ""),
            sections=sections,
            format=str(arguments.get("format") or "full"),
        )
    if name == "get_chart_summary_from_url":
        return get_chart_summary_from_url(chart_url=str(arguments.get("chart_url") or ""))
    if name == "get_astrology_prompt":
        return get_astrology_prompt(
            purpose=str(arguments.get("purpose") or "today_fortune"),
            product_type=str(arguments.get("product_type") or ""),
        )
    if name == "get_available_sections_from_url":
        return get_available_sections_from_url(chart_url=str(arguments.get("chart_url") or ""))
    if name == "get_download_info_from_url":
        return get_download_info_from_url(chart_url=str(arguments.get("chart_url") or ""))
    raise ChartMcpError("未知のMCPツールです。", code="unknown_tool")


@app.post("/mcp")
async def mcp_endpoint(request: Request):
    try:
        body = await request.json()
    except Exception:
        return _mcp_error(None, -32700, "Invalid JSON")
    request_id = body.get("id") if isinstance(body, dict) else None
    if not isinstance(body, dict):
        return _mcp_error(request_id, -32600, "Invalid Request")
    method = str(body.get("method") or "")
    params = body.get("params") if isinstance(body.get("params"), dict) else {}

    if method == "initialize":
        return _mcp_result(
            request_id,
            {
                "protocolVersion": "2024-11-05",
                "serverInfo": {"name": "nanami-products-mcp", "version": ASSET_VERSION},
                "capabilities": {"tools": {}},
            },
        )
    if method == "notifications/initialized":
        return Response(status_code=202)
    if method == "tools/list":
        return _mcp_result(request_id, {"tools": MCP_TOOL_DEFINITIONS})
    if method == "tools/call":
        name = str(params.get("name") or "")
        arguments = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        chart_url = str(arguments.get("chart_url") or "")
        try:
            chart_id = extract_chart_id_from_url(chart_url) if chart_url else ""
            payload = _call_mcp_tool(name, arguments)
            if chart_id:
                logger.info("mcp_tool_call_ok tool=%s chart_id=%s", name, mask_chart_id(chart_id))
            return _mcp_result(request_id, _mcp_tool_content(payload))
        except ChartMcpError as exc:
            masked = ""
            try:
                masked = mask_chart_id(extract_chart_id_from_url(chart_url)) if chart_url else ""
            except Exception:
                masked = ""
            logger.info("mcp_tool_call_rejected tool=%s chart_id=%s code=%s", name, masked, exc.code)
            return _mcp_result(
                request_id,
                _mcp_tool_content(
                    {"ok": False, "error_code": exc.code, "message": str(exc)},
                    is_error=True,
                ),
            )
        except Exception:
            logger.exception("mcp_tool_call_failed tool=%s", name)
            return _mcp_result(
                request_id,
                _mcp_tool_content(
                    {"ok": False, "error_code": "internal_error", "message": "内部エラーが発生しました。時間をおいて再度お試しください。"},
                    is_error=True,
                ),
            )
    return _mcp_error(request_id, -32601, "Method not found")


@app.get("/favicon.ico")
def favicon():
    return RedirectResponse("/static/favicon.svg", status_code=307)


@app.middleware("http")
async def _asset_cache_control_middleware(request: Request, call_next):
    start = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception as exc:
        logger.exception(
            "request_failed path=%s method=%s elapsed_ms=%s error_type=%s error=%r",
            request.url.path,
            request.method,
            _elapsed_ms(start),
            type(exc).__name__,
            exc,
        )
        raise
    elapsed_ms = _elapsed_ms(start)
    if elapsed_ms >= float(os.getenv("SLOW_REQUEST_LOG_MS", "12000")):
        logger.warning(
            "slow_request path=%s method=%s status=%s elapsed_ms=%s",
            request.url.path,
            request.method,
            response.status_code,
            elapsed_ms,
        )
    if request.url.path.startswith("/static/") and request.url.path.endswith((".css", ".js")):
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response
    content_type = response.headers.get("content-type", "")
    if content_type.startswith("text/html"):
        response.headers["Cache-Control"] = "no-store, max-age=0, must-revalidate"
    return response

API_CREDIT_COSTS = {
    "western": 1,
    "shichu": 1,
    "transit": 1,
    "combined": 3,
}
API_RATE_LIMIT_WINDOWS = {
    "minute": 60,
    "day": 86400,
}
API_DEMO_REQUIRED_FIELDS = {
    "western": ["birth_date", "birth_place"],
    "shichu": ["birth_date", "birth_place"],
    "transit": ["birth_date", "birth_place", "target_date"],
    "combined": ["birth_date", "birth_place", "target_date"],
}
API_KEY_PRODUCT_TYPES = {"api_key", "api_key_trial", "api_key_standard", "api_credits"}


PRODUCT_CONFIG = {
    "western_basic": {
        "label": "ホロスコープ基本版",
        "description": "西洋占星術の出生図データを生成します。小惑星・四柱推命・日替わり境界の選択項目は表示しません。",
        "features": [
            "西洋占星術の出生図データ",
            "小惑星オプションなし",
            "四柱推命なし",
            "トランジットなし",
        ],
        "include_asteroids": False,
        "include_shichusuimei": False,
        "include_transit": False,
    },
    "western_full": {
        "label": "ホロスコープFULL版",
        "description": "小惑星とトランジット（1ヶ月）をセットで含めます。トランジットが含まれるため、1年分のトランジット手帳（PDF）も作成できます。購入者側での選択は不要です。",
        "features": [
            "西洋占星術の出生図データ",
            "小惑星込み",
            "トランジット（1ヶ月）込み",
            "トランジット手帳（PDF・1年分）対応",
            "四柱推命なし",
        ],
        "include_asteroids": True,
        "include_shichusuimei": False,
        "include_transit": True,
    },
    "western_asteroids": {
        "label": "ホロスコープ基本版＋小惑星",
        "description": "基本版の出生図に小惑星データを加えて生成します。トランジットは含みません。",
        "features": ["基本版の出生図", "小惑星込み", "トランジットなし"],
        "include_asteroids": True,
        "include_shichusuimei": False,
        "include_transit": False,
    },
    "western_transit": {
        "label": "ホロスコープ基本版＋トランジット",
        "description": "基本版の出生図にトランジットを加えて生成します。小惑星は含みません。",
        "features": ["基本版の出生図", "トランジット込み", "プランナー対応"],
        "include_asteroids": False,
        "include_shichusuimei": False,
        "include_transit": True,
    },
    "acg_bundle": {
        "label": "ACGバンドル",
        "description": "出生図・小惑星・トランジットとACG活用をまとめたプレミアム商品です。",
        "features": ["小惑星込み", "トランジット込み", "プランナー・ACG対応"],
        "include_asteroids": True,
        "include_shichusuimei": False,
        "include_transit": True,
    },
    "western_asteroids_addon": {
        "label": "ホロスコープ：小惑星追加",
        "description": "基本版購入後に、小惑星データだけを追加するためのYAMLを生成します。",
        "features": [
            "Ceres / Pallas / Juno / Vesta / Chiron / Lilith / Vertex",
            "基本版ホロスコープに追加して使う部品データ",
            "トランジットなし",
            "四柱推命なし",
        ],
        "include_asteroids": True,
        "include_shichusuimei": False,
        "include_transit": False,
        "addon_type": "western_asteroids",
    },
    "shichu": {
        "label": "四柱推命版",
        "description": "四柱推命データを生成します。日替わり境界は、購入者が23時または1時から選択できます。",
        "features": [
            "四柱推命データ",
            "日替わり境界を選択可能",
            "標準選択は1時（丑の刻）",
            "小惑星・トランジットなし",
        ],
        "include_asteroids": False,
        "include_shichusuimei": True,
        "include_transit": False,
    },
    "shichu_full": {
        "label": "四柱推命FULL版",
        "description": "四柱推命の基本データに、大運10期それぞれの詳しい作用・10年分の年運予測・命式の構造分析を加えたデータを生成します。発行後は鑑定したい年を選んでAI用データを取り出せます。",
        "features": [
            "四柱推命の命式データ（基本版の内容をすべて含む）",
            "大運10期それぞれの詳しい作用",
            "10年分の年運予測（立春基準・開始年を選べます。過去の10年も可）",
            "命式の構造分析",
            "鑑定したい年を選んで取り出せる",
            "日替わり境界を選択可能",
        ],
        "include_asteroids": False,
        "include_shichusuimei": True,
        "include_transit": False,
    },
    "transit_yaml": {
        "label": "トランジットYAML版",
        "description": "歴史イベント・特定日時・特定場所の、その瞬間の天体配置だけをYAML化します。",
        "features": [
            "出生情報なし",
            "イベント日時・場所の天体配置",
            "Julian / Gregorian 暦選択",
            "月相・主要アスペクト込み",
        ],
        "include_asteroids": False,
        "include_shichusuimei": False,
        "include_transit": True,
    },
}

PRODUCT_SLUGS = {
    "western_basic": "western-basic",
    "western_full": "western-full",
    "western_asteroids": "western-asteroids",
    "western_transit": "western-transit",
    "acg_bundle": "acg-bundle",
    "western_asteroids_addon": "western-asteroids-addon",
    "shichu": "shichu",
    "shichu_full": "shichu-full",
    "transit_yaml": "transit-yaml",
}
PRODUCT_TYPES_BY_SLUG = {slug: product_type for product_type, slug in PRODUCT_SLUGS.items()}
NO_EXPIRY_CHART_POLICY = "no_expiry"
SUPPORTED_LANGS = {"ja", "en", "es", "de"}

I18N = {
    "ja": {
        "lang_label": "表示言語",
        "lang_ja": "日本語",
        "lang_en": "English",
        "product_labels": {
            "western_basic": "ホロスコープ基本版",
            "western_full": "ホロスコープFULL版",
            "western_asteroids": "ホロスコープ基本版＋小惑星",
            "western_transit": "ホロスコープ基本版＋トランジット",
            "acg_bundle": "ACGバンドル",
            "western_asteroids_addon": "ホロスコープ：小惑星追加",
            "shichu": "四柱推命鑑定",
            "shichu_full": "四柱推命FULL版",
            "transit_yaml": "トランジットYAML版",
        },
        "product_leads": {
            "western_basic": "注文番号と出生情報を入力してください。",
            "western_full": "小惑星・トランジット（1ヶ月）を含む出生図データを作成します。<br>注文番号と出生情報を入力してください。",
            "shichu": "四柱推命に必要な情報を入力してください。<br>日替わり境界は、標準の1時（丑の刻）または23時から選択できます。",
            "shichu_full": "四柱推命FULL版のデータを作成します。<br>日替わり境界は、標準の1時（丑の刻）または23時から選択できます。",
        },
        "start_title_suffix": "鑑定データ作成",
        "start_notice_title": "登録前に必ず確認してください",
        "start_notice_items": [
            "<strong>注文番号は1回だけ使用できます。</strong>一度生成すると再生成できません。",
            "<strong>送信後の入力変更はできません。</strong>生年月日・出生時刻・出生地をよく確認してください。",
            "出生時刻が不明な場合は空欄のままで構いません（正午で計算します）。",
            "生成後に表示されるURLは、必ず保存してください。",
        ],
        "product_summary_title": "購入商品",
        "input_contents_title": "入力する内容",
        "start_transit_input_items": [
            "注文番号",
            "メールアドレス（任意）",
            "イベント名",
            "日付・時刻・タイムゾーン",
            "場所名・緯度・経度",
            "Julian / Gregorian の暦種別",
        ],
        "start_flow_title": "作成の流れ",
        "start_transit_flow_items": [
            "STORESの注文番号を入力します。",
            "イベント日時と場所を入力します。",
            "暦種別を選択します。",
            "確認チェックを入れて送信します。",
            "AI分析用のYAMLデータが表示されます。",
        ],
        "product_type_label": "商品タイプ",
        "start_button": "入力フォームへ進む",
        "start_input_hint": "注文番号と出生情報を入力してください。",
        "input_title_suffix": "鑑定データ入力",
        "shichu_input_title_suffix": "データ入力",
        "precheck": "入力前チェック",
        "precheck_strong": "購入した個数ごとに1回発行できます。数量2の場合は2件発行できます。",
        "precheck_note": "生年月日・出生時刻・出生地を確認してから送信してください。",
        "order_info": "注文情報",
        "order_provider": "購入元",
        "provider_stores": "STORES",
        "provider_gumroad": "Gumroad",
        "provider_payhip": "Payhip",
        "provider_etsy": "Etsy",
        "provider_coconala": "ココナラ（販売終了・過去購入のみ）",
        "stores_order": "注文番号",
        "coconala_buyer_name": "ココナラのユーザー名",
        "coconala_buyer_hint": "購入時のココナラアカウントに表示されるユーザー名を正確に入力してください。",
        "payhip_email": "購入時のメールアドレス",
        "payhip_product": "購入した商品",
        "payhip_order_id": "Order ID / Invoice Number",
        "payhip_order_id_optional": "Order ID / Invoice Number（任意）",
        "payhip_order_hint": "Payhipの購入メールに表示されているOrder IDを入力してください。",
        "required": "必須",
        "optional": "任意",
        "not_entered": "未入力",
        "order_help": "注文番号を入力してください。",
        "order_mail_hint": "STORESから届く購入完了メールに記載されている注文番号を入力してください。例：#12345678 など",
        "etsy_order_hint": "Etsyの購入履歴または注文確認メールに表示される注文番号を入力してください。",
        "name": "お名前",
        "name_placeholder": "例：山田 花子",
        "birth_info": "出生情報",
        "birth_date": "生年月日",
        "birth_date_manual_hint": "数字だけ入力すると YYYY-MM-DD 形式で表示されます。例：1990-01-01",
        "birth_date_required_error": "生年月日を入力してください。",
        "birth_date_format_error": "生年月日は YYYY-MM-DD 形式になるよう8桁の数字で入力してください。例：1990-01-01",
        "birth_date_invalid_error": "存在しない日付です。YYYY-MM-DD として解釈できる日付を入力してください。",
        "birth_date_future_error": "未来日は指定できません。",
        "birth_time_accuracy": "出生時刻の精度",
        "time_exact": "正確な時刻あり",
        "time_unknown": "不明",
        "time_morning": "午前",
        "time_afternoon": "午後",
        "time_night": "夜",
        "time_accuracy_help": "推定時刻の場合、ハウス・ASC・MCなどは参考値になります。",
        "birth_time": "出生時刻",
        "birth_time_help": "正確な出生時刻が分かる場合のみ入力してください。",
        "prefecture": "出生都道府県",
        "select_placeholder": "選択してください",
        "place_details": "出生地の詳細",
        "place_kind": "出生地区分",
        "domestic": "日本国内",
        "international": "日本国外",
        "coordinates": "緯度・経度で入力",
        "domestic_place_note": "都道府県は必須です。市区町村は任意です。対応する座標があれば市区町村を使用し、緯度・経度を入力した場合はそちらを最優先で使用します。",
        "domestic_coordinates_summary": "詳細座標を指定する（任意）",
        "domestic_coordinates_note": "緯度・経度を入力した場合は、市区町村や都道府県の代表座標より優先して使用します。",
        "overseas_place_note": "海外出生地は、国・都市に加えて緯度・経度・タイムゾーンの入力が必要です。",
        "coordinates_place_note": "出生地を緯度・経度で指定したい場合はこちらを使ってください。",
        "coordinates_range_note": "緯度は -90〜90、経度は -180〜180 の数値で入力してください。",
        "birth_place_country_city": "国・都市",
        "birth_place_city": "市区町村",
        "latitude": "緯度",
        "longitude": "経度",
        "coordinate_note": "空欄なら都道府県の代表座標を使います。市区町村単位など、より細かく指定したい場合だけ入力してください。",
        "international_coordinate_help": "You can search coordinates using Google Maps.",
        "timezone": "タイムゾーン",
        "timezone_other": "その他（手入力）",
        "timezone_custom_placeholder": "例：America/New_York",
        "timezone_help": "出生地に近い地域を選んでください。リストにない場合だけ「その他」を使います。",
        "gender": "性別",
        "gender_unknown": "指定なし",
        "gender_female": "女性",
        "gender_male": "男性",
        "gender_help": "大運の順逆に使用します。「指定なし」では命式・原局と流年を計算し、大運・起運は未確定として保留します。",
        "shichu_settings": "四柱推命設定",
        "day_change": "日替わり境界",
        "standard_1am": "1時（丑の刻）— 標準",
        "day_change_help": "現地時刻で判定。1時：0時台は前日、23時：23時台は翌日の日柱。真太陽時補正は行いません。",
        "final_check": "最終確認",
        "final_check_hint": "送信後は、この注文番号で再生成できません。入力内容に間違いがある場合も、購入者側では変更できません。",
        "final_agree": "入力内容を確認しました。送信後に変更できないことに同意します。",
        "submit_generate": "AI鑑定データを生成する",
        "submit_confirm": "この内容でAI鑑定データを生成します。送信後は変更・再生成できません。よろしいですか？",
        "confirm_title": "最終確認",
        "confirm_lead": "入力内容を確認してください。作成すると購入分を1件使用します。",
        "confirm_modify": "修正する",
        "confirm_create": "この内容で作成する",
        "confirm_order": "注文番号",
        "confirm_name": "名前",
        "confirm_birth_date": "生年月日",
        "confirm_birth_time": "出生時刻",
        "confirm_birth_place_mode": "出生地入力モード",
        "confirm_birth_place": "出生地",
        "confirm_coordinates": "緯度・経度",
        "submit_loading_button": "生成中です...",
        "submit_loading_title": "鑑定データを生成しています",
        "submit_loading_desc": "作成時間の目安は10〜60秒です。状況により、さらに時間がかかる場合があります。ページを閉じたり、ボタンをもう一度押したりせず、そのままお待ちください。",
        "chart_eyebrow": "AI鑑定データ",
        "analysis_eyebrow": "AI分析データ",
        "chart_title": "さん専用の鑑定データ",
        "chart_title_default": "あなたさん専用の鑑定データ",
        "transit_title_default": "イベント",
        "transit_title_suffix": "のトランジットYAML",
        "chart_lead": "AI鑑定用に整理された基本データです。「AIに送る」からそのまま使えます。",
        "chart_companion_title": "Chart Companion β",
        "chart_companion_lead": "鑑定データを使って、AI鑑定またはAI占い師への相談を始められます。",
        "reading_mode": "鑑定モード",
        "consultation_mode": "相談モード",
        "selected_mode": "選択中：",
        "reading_mode_desc": "出生図とトランジットをもとに、全体像や今後の流れをまとめて鑑定します。",
        "consultation_mode_desc": "出生図と現在の星の流れを理解したAI占い師へ、気になっていることを相談できます。",
        "transit_lead": "このデータをAIに貼るだけで、イベント時点の天体配置分析を始められます。<br>出生情報を使わない、トランジットのみのYAMLです。",
        "birthday": "生年月日",
        "date": "日付",
        "time": "時刻",
        "calc_time": "計算用時刻",
        "birth_time_badge": "出生時刻",
        "place": "場所",
        "birth_place": "出生地",
        "unknown": "不明",
        "page_expiry": "このページはURLを知っている人が開けます。有効期限は{expires_label}（通常は発行から365日間）です。",
        "page_no_expiry": "このページはURLを知っている人が開けます。有効期限はありません。",
        "steps_title": "3ステップで鑑定をはじめる",
        "step1_title": "データをAIに渡す",
        "step1_desc": "下のボタンから、鑑定用データをAIへ送ります。",
        "step2_title": "そのまま送信する",
        "step2_desc": "ChatGPT / Claude / Gemini などで使えます。",
        "step3_title": "鑑定を受け取る",
        "step3_desc": "返ってきた内容に、そのまま続けて質問できます。",
        "guide_link": "初めての方はこちら（使い方）",
        "guide_desc": "初めての方は、画面を見ながら手順を確認できます。",
        "page_url": "このページのURL",
        "event_url": "このイベントデータのURL",
        "copy_label": "コピー",
        "page_url_hint": "あとで開き直したい場合や、別の端末で使いたい場合にコピーしてください。",
        "send_to_ai": "AIへ渡す",
        "send_ai_button": "AIに送る",
        "fallback_summary": "うまくいかない場合",
        "fallback_desc": "AIに直接送れない場合は、コピーまたはTXT保存をご利用ください。",
        "copy_to_use": "コピーして使う",
        "save_txt_to_use": "TXTを保存して使う",
        "yaml_only_title": "AI活用向けYAML",
        "copy_yaml_only": "選んだ版のYAMLをコピー",
        "copy_yaml_only_hint": "占いプロンプトを含まないYAMLデータです。保存や他のAIサービスでの活用に利用できます。",
        "yaml_only_title_long_term": "AI用データ",
        "copy_yaml_only_long_term": "AI用データをコピー",
        "copy_yaml_only_hint_long_term": "長期トランジットでは、ChatGPTに貼るための軽量版をコピーします。完全版はTXT保存またはZIP保存をご利用ください。",
        "yaml_only_copied": "YAMLデータだけをコピーしました。",
        "yaml_only_copied_long_term": "AI用データをコピーしました。",
        "yaml_only_copy_failed": "YAMLデータをコピーできませんでした。時間をおいて再度お試しください。",
        "helper_note": "ChatGPT / Claude / Gemini など各種AIサービスに対応",
        "full_asteroid_note": "FULL版には、小惑星を含む詳しいデータも入っています。<br>もっと深く鑑定したい時に使えます。<br>",
        "full_asteroid_link": "FULL版の小惑星データを見る",
        "transit_detail_note": "このページには、この商品に含まれるトランジットの詳しいデータが入っています。<br>もっと深く鑑定したい時に使えます。<br>",
        "transit_detail_link": "トランジット詳細データを見る",
        "chart_note": "ホロスコープ図も用意されています。鑑定を始めるだけなら見なくて大丈夫ですが、図で確認したい方はこちらから見られます。<br>",
        "view_horoscope_chart": "ホロスコープ図を見る",
        "time_accuracy_label": "出生時刻の扱い",
        "birth_time_notice_unknown_short": "出生時刻不明のため、一部データは参考値です",
        "birth_time_notice_approximate_short": "出生時刻が推定のため、一部データは参考値です",
        "time_accuracy_intro": "出生時刻が不明、または推定時刻のため、ハウス・ASC・MCなどは参考値として扱ってください。",
        "time_accuracy_variable": "出生時刻によって変わりやすいもの:",
        "time_accuracy_stable": "比較的安定して使いやすいもの:",
        "time_accuracy_items_variable": ["ハウス", "ASC（アセンダント）", "MC", "Vertex", "月の度数やサイン（一部の場合）"],
        "time_accuracy_items_stable": ["太陽・水星・金星・火星などの天体サイン", "天体同士の主要アスペクト", "エレメント", "モード", "世代天体の配置"],
        "time_accuracy_ai_note": "AIに貼る場合も、出生時刻の精度情報を一緒に渡してください。断定的なハウス解釈は避け、参考情報として扱うのがおすすめです。",
        "ai_usage_title": "AIに貼ると、こう使えます",
        "ai_usage_items": ["あなたの本質や傾向が、AIの言葉で整理されます。", "今気になるテーマをそのまま質問できます。", "仕事・恋愛・今月の注意日などを、あとから深掘りできます。"],
        "ai_usage_transit_items": ["イベント時点の天体配置が、AIの言葉で整理されます。", "歴史イベント・満月・特定日時の象徴分析に使えます。", "日付や暦の前提を明示したまま、あとから深掘りできます。"],
        "ai_usage_hint": "このページは鑑定結果を表示する場所ではなく、AIに渡すファイルを作る入口です。",
        "followup_title": "鑑定のあとに聞けること",
        "followup_items": ["「仕事の流れを詳しく知りたい」", "「恋愛面をもう少し深掘りしたい」", "「今月の注意日を教えてほしい」"],
        "followup_hint": "鑑定文のあとに、そのままAIへ続けて質問できます。",
        "download_event_yaml": "イベントYAML",
        "download_natal": "ネイタル",
        "download_natal_asteroids": "ネイタル＋小惑星",
        "download_transit": "トランジット",
        "download_long_term_transits": "長期トランジット",
        "download_yaml_data": "YAMLデータ",
        "download_horoscope_svg": "ホロスコープSVG",
        "download_shichu_svg": "命式SVG",
        "next_transit_title": "次のトランジットを作成",
        "next_transit_desc": "前回の鑑定データを引き継いで、<br>次の38日トランジットを生成できます。",
        "chart_details_summary_both": "ホロスコープ図・命式図を見る",
        "chart_details_summary_horoscope": "ホロスコープ図を見る",
        "chart_details_summary_shichu": "命式図を見る",
        "chart_details_intro": "鑑定を始めるだけなら確認しなくて大丈夫です。図で見たい方だけご利用ください。",
        "horoscope_chart_title": "ホロスコープ図",
        "horoscope_chart_desc": "このホロスコープ図は、YAMLログと同じ計算済みデータから自動描画しています。AI生成画像ではありません。",
        "horoscope_chart_time_hint": "この図は仮計算時刻を元に描画しています。ハウス・ASC・MCは参考値です。",
        "horoscope_loading": "ホロスコープ図を読み込んでいます...",
        "show_asteroids": "補助天体を表示",
        "hide_houses": "ハウスなし表示",
        "save_svg": "SVGを保存",
        "horoscope_chart_footer": "AIに貼る基本データはYAMLログです。ホロスコープ図は必要な時だけ、別資料として保存・コピーできます。",
        "shichu_chart_title": "四柱推命 命式図",
        "shichu_chart_desc": "この命式図は、YAMLログ内の計算済み四柱推命データから自動描画しています。鑑定文ではなく、計算結果の可視化です。",
        "shichu_loading": "命式図を読み込んでいます...",
        "save_shichu_svg": "命式SVGを保存",
        "save_shichu_png": "命式PNGを保存",
        "shichu_chart_footer": "AIに貼る基本データはYAMLログです。命式図は商品ページや確認用の補助資料として使えます。",
        "usage_limits": "本商品は個人利用向けのデータ商品です。ChatGPT等のAIサービスへの入力、個人範囲での利用は可能です。再配布、転載、販売、サービス組み込み等の商用利用は禁止します。商用利用・アプリ組み込み用途はAPI版をご利用ください。",
        "save_data": "データを保存したい方へ",
        "save_data_hint": "URLやZIPは、あとで使いたい方だけ保存してください。",
        "save_zip": "ZIPを保存する",
        "individual_files": "個別ファイルを見る",
        "details": "詳細データ・AI活用",
        "details_intro": "この商品で利用可能なデータを選んで、AIへの送信やコピーに使えます。",
        "full_details_title_asteroids": "利用可能なデータ種別",
        "full_details_title_transit": "利用可能なデータ種別",
        "full_details_hint_asteroids": "小惑星を含む詳細データです。もっと深く鑑定したい場合に使えます。",
        "full_details_hint_transit": "この商品に含まれるトランジット詳細データです。もっと深く鑑定したい場合に使えます。",
        "asteroid_mode_label": "小惑星つき版",
        "recommended_badge": "おすすめ",
        "asteroid_mode_desc": "小惑星や、この商品に含まれるトランジット詳細データを含む、より詳しいデータです。",
        "standard_mode_desc": "この商品で利用できる基本データです。通常のAI鑑定や保存に使えます。",
        "full_mode_label": "完全版",
        "all_details_badge": "全詳細",
        "full_mode_desc_asteroids": "小惑星と、この商品に含まれるすべてのトランジット詳細データを含む完全版です。情報量が多いため、必要な場合だけご利用ください。",
        "full_mode_desc_transit": "この商品に含まれるすべてのトランジット詳細データを含む版です。\n期間は商品の設定に基づきます（例：対象月の全期間など）。",
        "send_selected_to_ai": "選んだ版をAIに送る",
        "copy_selected": "選んだ版をコピー",
        "data_preview_label": "YAMLとプロンプトを確認する",
        "data_preview_title": "YAMLの一部",
        "data_preview_desc": "必要な場合だけ、AIに渡されるYAMLや案内文の一部を確認できます。",
        "analysis_label": "分析",
        "reading_label": "鑑定",
        "yaml_preview_label": "YAMLログの一部",
        "data_preview_note": "AIが再計算せず、このデータを根拠として解釈します。保存したい場合はファイルとして残せます。",
        "prompt_preview_title": "プロンプトの一部",
        "prompt_preview_desc": "AIへの案内文の一部です。",
        "prompt_preview_label": "プロンプトの一部",
        "yaml_direct_link": "YAML直リンク",
        "yaml_url_hint": "AIにURLとして渡す場合に使います。",
        "prompt_direct_link": "プロンプト直リンク",
        "prompt_full_title": "プロンプト全文",
        "prompt_full_hint": "AIに「どう鑑定してほしいか」を伝える文章です。",
        "copy_prompt_full": "プロンプト全文コピー",
        "yaml_full_title": "YAML全文",
        "yaml_complete_title": "完全版YAML",
        "yaml_hint_transit": "イベント時点の天体配置データです。AIにはこの計算結果を変更せず、解釈だけさせてください。",
        "yaml_hint_full": "完全版YAMLは、小惑星やこの商品に含まれる詳細データまでじっくり読みたい時に使います。",
        "yaml_hint_standard": "通常版YAMLです。AIにはこの計算結果を変更せず、解釈だけさせてください。",
        "copy_yaml_full": "YAML全文コピー",
        "copy_yaml_complete": "完全版YAMLコピー",
        "copy_next_chunk": "続きからコピー",
        "download_yaml": "YAMLを保存",
        "download_yaml_complete": "完全版YAMLをダウンロード",
        "show_yaml": "YAMLを表示",
        "hide_yaml": "YAMLを閉じる ▲",
        "transit_date_note": "歴史イベントの日付には諸説があり得ます。必要に応じて日付・暦種別の前提を確認してください。",
        "notes": "注意事項",
        "notes_items": [
            "入力後のデータ変更はできません。ご不明点やお困りのことがある場合は、お問い合わせください。",
            "AIの種類や設定によって、文章表現や鑑定の深さは変わります。",
            "YAMLは計算済みデータです。AIには「計算をやり直さず、このYAMLを根拠に解釈する」よう指示してください。",
        ],
        "copied": "コピーしました",
        "mode_full": "完全版",
        "mode_asteroids": "小惑星つき版",
        "mode_paste": "通常版",
        "full_yaml_loading": "完全版YAMLを読み込んでいます...",
        "full_yaml_load_failed": "完全版YAMLを読み込めませんでした。コピーまたはダウンロードを再度お試しください。",
        "asteroid_yaml_loading": "小惑星つき版を読み込んでいます...",
        "asteroid_yaml_load_failed": "小惑星つき版を読み込めませんでした。通常版または完全版をご利用ください。",
        "yaml_data_intro": "以下がYAMLデータです。",
        "load_on_demand": "必要時に読み込みます",
        "char_unit": "文字",
        "transit_detail_mode": "トランジット詳細版",
        "full_yaml_load_on_demand": "完全版は、使う時に読み込みます。",
        "asteroid_yaml_load_on_demand": "小惑星つき版は、使う時に読み込みます。",
        "share_text_title": "AI用テキスト",
        "share_txt_title": "AI用TXTファイル",
        "share_unavailable": "この環境では直接送れないため、下のコピーまたはTXT保存をご利用ください。",
        "share_large_unavailable": "データ量が大きいため、この環境では直接共有できない場合があります。コピー、TXT保存、またはZIP保存をご利用ください。",
        "zip_save_failed": "ZIPの保存に失敗しました。共有かコピーを試してください。",
        "zip_preparing": "ZIPを準備しています...",
        "zip_started": "ZIPの保存を開始しました。",
        "selected_copied_more": "{label}をコピーしました。必要なら「続きからコピー」で次の分を送れます。",
        "selected_copied": "{label}をコピーしました。",
        "chunk_copied": "{label} {index}/{total} をコピーしました",
        "svg_loading": "図を読み込んでいます...",
        "svg_load_failed": "図を読み込めませんでした。時間をおいて再度お試しください。",
        "png_failed_svg_copied": "PNG保存に失敗したため、SVGをコピーしました",
        "addon_title": "追加部品YAML生成",
        "addon_lead": "購入した追加部品を、AIに渡せるYAMLとして生成するフォームです。",
        "addon_usage_title": "使い方",
        "addon_usage_items": [
            "STORESの購入確認メールに記載された注文番号を入力してください。",
            "小惑星追加は、基本版の出生データを土台に生成します。",
            "基本版YAML または 有効な前回鑑定URLを入力してください。",
            "生成されたaddon YAMLは、基本版YAMLと一緒にAIへ渡して使います。",
            "YAML単体でも、AI鑑定用の全文コピペに追加しても使えます。",
            "貼り付けたYAMLは保存しません。",
        ],
        "addon_generate_section_title": "生成する追加部品",
        "addon_type_label": "addon種別",
        "addon_purchase_reference_label": "オーダー番号",
        "addon_purchase_reference_placeholder": "注文番号、Order ID、または購入時のユーザー名",
        "addon_purchase_reference_hint": "購入確認メールなどに記載された番号または購入時のユーザー名を入力してください。購入元は自動で確認します。",
        "addon_provider_collision_label": "購入元を選択してください",
        "order_code_label": "STORESオーダー番号",
        "etsy_order_label": "Etsyの注文番号",
        "order_code_placeholder": "例：9824333454",
        "order_code_hint": "購入確認メールの件名にある注文番号です。追加部品ごとに1回だけ使用できます。",
        "base_data_title": "基本データ入力",
        "base_data_hint_transit": "38日トランジット追加は、基本版の出生データを土台に生成します。",
        "base_data_hint_standard": "基本版YAMLまたは前回鑑定URLから出生情報を読み取り、追加部品YAMLだけを生成します。",
        "previous_chart_url_label": "有効な前回鑑定URL",
        "previous_chart_url_placeholder": "https://.../chart/...",
        "previous_chart_url_hint": "前回の鑑定結果ページURLから、ネイタル情報を引き継げます。",
        "base_yaml_label": "YAML貼り付け欄",
        "base_yaml_placeholder": "ここに基本版YAMLを貼り付けてください",
        "base_yaml_hint": "基本版YAMLの内容から出生情報を読み取り、addon生成に使用します。",
        "transit_period_title": "トランジット期間",
        "transit_period_hint": "38日トランジットは38日間、長期トランジットは1年間です。開始日は現在日から前後5年以内で指定できます。",
        "transit_start_date_label": "開始日",
        "transit_start_date_hint": "指定可能範囲: {min_date} 〜 {max_date}",
        "generate_button": "追加部品YAMLを生成する",
        "generated_transit_title": "38日トランジットデータを生成しました",
        "generated_transit_lead": "以下のURLから閲覧できます。",
        "transit_url_label": "閲覧URL",
        "transit_expires_hint": "有効期限: {label}",
        "transit_url_hint": "AIに詳しく読ませたい場合は、ダウンロードしたYAMLファイルを添付してください。",
        "copy_url_button": "URLをコピー",
        "open_page_button": "ページを開く",
        "download_yaml_button": "YAMLをダウンロード",
        "result_yaml_title": "生成結果YAML",
        "result_yaml_hint": "このaddon YAMLを基本版YAMLと一緒にAIへ貼り付けてください。",
        "copy_button": "コピー",
        "download_button": "ダウンロード",
        "copy_no_yaml": "コピーするYAMLがありません。",
        "copy_no_url": "コピーするURLがありません。",
        "copy_no_download": "ダウンロードするYAMLがありません。",
        "copy_done": "コピーしました。",
        "url_copied_done": "URLをコピーしました。",
        "download_started": "ダウンロードを開始しました。",
    },
    "en": {
        "lang_label": "Language",
        "lang_ja": "日本語",
        "lang_en": "English",
        "product_labels": {
            "western_basic": "Basic horoscope",
            "western_full": "Full horoscope",
            "western_asteroids": "Basic horoscope + asteroids",
            "western_transit": "Basic horoscope + transits",
            "acg_bundle": "Astrocartography (ACG) bundle",
            "western_asteroids_addon": "Horoscope asteroid add-on",
            "shichu": "Four Pillars data",
            "shichu_full": "Four Pillars FULL data",
            "transit_yaml": "Transit YAML",
        },
        "product_leads": {
            "western_basic": "Enter your order number and birth information.",
            "western_full": "Create birth chart data including asteroids and one-month transits.<br>Enter your order number and birth information.",
            "shichu": "Enter the information needed to create Four Pillars data.<br>You can choose the day-change boundary: standard 1:00 AM or 11:00 PM.",
            "shichu_full": "Create Four Pillars FULL data.<br>You can choose the day-change boundary: standard 1:00 AM or 11:00 PM.",
            "transit_yaml": "Create YAML for the planetary positions at a specific event, date, and place.<br>Birth information is not used.",
        },
        "start_title_suffix": "Create AI-readable astrology data",
        "start_notice_title": "Please check before you start",
        "start_notice_items": [
            "<strong>The order number can be used only once.</strong>After generation, it cannot be used again.",
            "<strong>You cannot change the input after submission.</strong>Please check the birth date, birth time, and place of birth carefully.",
            "If the birth time is unknown, leave it blank. Noon will be used for calculation.",
            "Please save the URL shown after generation.",
        ],
        "product_summary_title": "Selected product",
        "input_contents_title": "What to enter",
        "start_transit_input_items": [
            "Order number",
            "Email address (optional)",
            "Event name",
            "Date, time, and time zone",
            "Place name, latitude, and longitude",
            "Julian / Gregorian calendar type",
        ],
        "start_flow_title": "How it works",
        "start_transit_flow_items": [
            "Enter your STORES order number.",
            "Enter the event date, time, and place.",
            "Choose the calendar type.",
            "Check the confirmation box and submit.",
            "The AI analysis YAML data will be displayed.",
        ],
        "product_type_label": "Product type",
        "start_button": "Go to input form",
        "start_input_hint": "Enter your order number and birth information.",
        "input_title_suffix": "AI-readable astrology data input",
        "shichu_input_title_suffix": "Data input",
        "precheck": "Before you submit",
        "precheck_strong": "Each purchased copy can be generated once. Quantity 2 allows two personalized editions.",
        "precheck_note": "Please check the birth date, birth time, and place of birth before submitting.",
        "order_info": "Order information",
        "order_provider": "Purchase provider",
        "provider_stores": "STORES",
        "provider_gumroad": "Gumroad",
        "provider_payhip": "Payhip",
        "provider_etsy": "Etsy",
        "provider_coconala": "Coconala (legacy purchases only)",
        "stores_order": "Order number",
        "coconala_buyer_name": "Coconala username",
        "coconala_buyer_hint": "Enter the exact username shown on the Coconala account used for purchase.",
        "payhip_email": "Email address used for purchase",
        "payhip_product": "Purchased product",
        "payhip_order_id": "Order ID / Invoice Number",
        "payhip_order_id_optional": "Order ID / Invoice Number (optional)",
        "payhip_order_hint": "Enter the Order ID shown in your Payhip purchase email.",
        "required": "Required",
        "optional": "Optional",
        "not_entered": "Not entered",
        "order_help": "Enter your order number.",
        "order_mail_hint": "Enter the order number shown in the purchase completion email from STORES. Example: #12345678.",
        "etsy_order_hint": "Enter the order number shown on your Etsy purchase receipt or confirmation email.",
        "name": "Name",
        "name_placeholder": "e.g. Hanako Yamada",
        "birth_info": "Birth information",
        "birth_date": "Date of birth",
        "birth_date_manual_hint": "Type digits only and it will be shown as YYYY-MM-DD. Example: 1990-01-01.",
        "birth_date_required_error": "Enter your date of birth.",
        "birth_date_format_error": "Enter 8 digits so the date can be shown as YYYY-MM-DD. Example: 1990-01-01.",
        "birth_date_invalid_error": "That date does not exist. Enter a date that can be interpreted as YYYY-MM-DD.",
        "birth_date_future_error": "Future dates are not allowed.",
        "birth_time_accuracy": "Birth time accuracy",
        "time_exact": "Exact time known",
        "time_unknown": "Unknown",
        "time_morning": "Morning",
        "time_afternoon": "Afternoon",
        "time_night": "Night",
        "time_accuracy_help": "If the time is estimated, houses, ASC, and MC should be treated as reference values.",
        "birth_time": "Birth time",
        "birth_time_help": "Enter this only if you know the exact birth time.",
        "prefecture": "Prefecture of birth",
        "select_placeholder": "Select",
        "place_details": "Details of the place of birth",
        "place_kind": "Place of birth type",
        "domestic": "Japan",
        "international": "Outside Japan",
        "coordinates": "Use latitude / longitude",
        "domestic_place_note": "Prefecture is required and city/ward is optional. If matching coordinates exist, the city/ward coordinates are used. Entered latitude and longitude are always used first.",
        "domestic_coordinates_summary": "Optional detailed coordinates",
        "domestic_coordinates_note": "If latitude and longitude are entered, they are used before city/ward or prefecture reference coordinates.",
        "overseas_place_note": "For international birth places, country/city, latitude, longitude, and time zone are required.",
        "coordinates_place_note": "Use this when you want to specify the birth place by latitude and longitude.",
        "coordinates_range_note": "Latitude should be -90 to 90, and longitude should be -180 to 180.",
        "birth_place_country_city": "Country / city",
        "birth_place_city": "City / ward",
        "latitude": "Latitude",
        "longitude": "Longitude",
        "coordinate_note": "If left blank, the prefecture's reference coordinates are used. Enter them only when you want a more specific location.",
        "international_coordinate_help": "You can search coordinates using Google Maps.",
        "timezone": "Time zone",
        "timezone_other": "Other / Manual timezone",
        "timezone_custom_placeholder": "Example: America/New_York",
        "timezone_help": "Choose the region closest to the place of birth. Use Other only if it is not listed.",
        "gender": "Gender",
        "gender_unknown": "Unspecified",
        "gender_female": "Female",
        "gender_male": "Male",
        "gender_help": "Used for Four Pillars fortune-cycle calculation. If unknown, leave it as Unspecified.",
        "shichu_settings": "Four Pillars settings",
        "day_change": "Day-change boundary",
        "standard_1am": "1:00 AM - standard",
        "day_change_help": "Choose 11:00 PM only if you use that tradition.",
        "final_check": "Final check",
        "final_check_hint": "After submission, this order number cannot be used again. The buyer cannot change the data even if the input contains a mistake.",
        "final_agree": "I have checked the input and agree that it cannot be changed after submission.",
        "submit_generate": "Generate AI-readable astrology data",
        "submit_confirm": "Generate AI-readable astrology data with this input? You cannot change or regenerate it after submission.",
        "confirm_title": "Final review",
        "confirm_lead": "Check your input. Creating this edition uses one purchased copy.",
        "confirm_modify": "Edit",
        "confirm_create": "Create with this data",
        "confirm_order": "Order number",
        "confirm_name": "Name",
        "confirm_birth_date": "Date of birth",
        "confirm_birth_time": "Birth time",
        "confirm_birth_place_mode": "Birth place mode",
        "confirm_birth_place": "Birth place",
        "confirm_coordinates": "Latitude / longitude",
        "submit_loading_button": "Generating...",
        "submit_loading_title": "Generating your AI-readable astrology data",
        "submit_loading_desc": "Estimated creation time: 10–60 seconds. It may take longer depending on conditions. Keep this page open and do not press the button again.",
        "chart_eyebrow": "AI-readable astrology data",
        "analysis_eyebrow": "AI analysis data",
        "chart_title": "'s AI-readable astrology data",
        "chart_title_default": "Your AI-readable astrology data",
        "transit_title_default": "Event",
        "transit_title_suffix": " transit YAML",
        "chart_lead": "This is the AI-ready core data. Tap \"Send to AI\" to use it as-is.",
        "chart_companion_title": "Chart Companion β",
        "chart_companion_lead": "Use your astrology data to start an AI reading or a consultation with an AI astrologer.",
        "reading_mode": "Reading mode",
        "consultation_mode": "Consultation mode",
        "selected_mode": "Selected: ",
        "reading_mode_desc": "Get a complete reading of your natal chart, transits, and the flow ahead.",
        "consultation_mode_desc": "Discuss what is on your mind with an AI astrologer who understands your natal chart and current transits.",
        "transit_lead": "Paste this data into an AI tool to analyze the planetary positions at the event time.<br>This YAML contains transit-only data and does not use birth information.",
        "birthday": "Date of birth",
        "date": "Date",
        "time": "Time",
        "calc_time": "Calculation time",
        "birth_time_badge": "Birth time",
        "place": "Place",
        "birth_place": "Place of birth",
        "unknown": "Unknown",
        "page_expiry": "Anyone with this URL can open the page. It expires on {expires_label} (normally 365 days after issue).",
        "page_no_expiry": "Anyone with this URL can open the page. It does not expire.",
        "steps_title": "Start in 3 steps",
        "step1_title": "Send the data to AI",
        "step1_desc": "Use the button below to send the AI-readable astrology data to an AI tool.",
        "step2_title": "Submit as-is",
        "step2_desc": "You can use it with ChatGPT, Claude, Gemini, and similar tools.",
        "step3_title": "Receive the reading",
        "step3_desc": "After receiving the response, you can ask follow-up questions in the same chat.",
        "guide_link": "First-time here? How to use it",
        "guide_desc": "First-time users can check the steps with screenshots.",
        "page_url": "URL of this page",
        "event_url": "URL of this event data",
        "copy_label": "Copy",
        "page_url_hint": "Copy this if you want to reopen the page later or use it on another device.",
        "send_to_ai": "Send to AI",
        "send_ai_button": "Send to AI",
        "fallback_summary": "If sending does not work",
        "fallback_desc": "If direct sharing does not work, copy the text or save it as a TXT file.",
        "copy_to_use": "Copy and use",
        "save_txt_to_use": "Save TXT and use",
        "yaml_only_title": "YAML for AI use",
        "copy_yaml_only": "Copy selected version YAML",
        "copy_yaml_only_hint": "YAML data without the astrology reading prompt. Use it for storage or with other AI services.",
        "yaml_only_title_long_term": "AI data",
        "copy_yaml_only_long_term": "Copy AI data",
        "copy_yaml_only_hint_long_term": "For long-term transits, this copies a lightweight version for ChatGPT. Use TXT save or ZIP save for the full version.",
        "yaml_only_copied": "YAML data only copied.",
        "yaml_only_copied_long_term": "AI data copied.",
        "yaml_only_copy_failed": "Could not copy the YAML data. Please try again later.",
        "helper_note": "Compatible with ChatGPT / Claude / Gemini and other AI services.",
        "full_asteroid_note": "The FULL version also includes detailed data such as asteroids.<br>Use it if you want a deeper reading.<br>",
        "full_asteroid_link": "View FULL asteroid data",
        "transit_detail_note": "This page also includes the detailed transit data included with this product.<br>Use it if you want a deeper reading.<br>",
        "transit_detail_link": "View detailed transit data",
        "chart_note": "A horoscope chart is also available. You do not need to view it to start the reading, but you can check it here if you want to see the chart.<br>",
        "view_horoscope_chart": "View horoscope chart",
        "time_accuracy_label": "Birth time handling",
        "birth_time_notice_unknown_short": "Because the birth time is unknown, some data should be treated as reference values.",
        "birth_time_notice_approximate_short": "Because the birth time is approximate, some data should be treated as reference values.",
        "time_accuracy_intro": "Because the birth time is unknown or estimated, houses, ASC, and MC should be treated as reference values.",
        "time_accuracy_variable": "Items that can change depending on birth time:",
        "time_accuracy_stable": "Items that are relatively stable and easier to use:",
        "time_accuracy_items_variable": ["Houses", "ASC (Ascendant)", "MC", "Vertex", "Moon degree or sign in some cases"],
        "time_accuracy_items_stable": ["Planetary signs such as Sun, Mercury, Venus, and Mars", "Major aspects between planets", "Elements", "Modes", "Generational planet placements"],
        "time_accuracy_ai_note": "When sending this to AI, include the birth time accuracy information. Avoid definitive house interpretations and treat them as reference information.",
        "ai_usage_title": "What you can do after sending it to AI",
        "ai_usage_items": ["Your traits and tendencies can be organized in AI-generated language.", "You can ask follow-up questions about what you care about now.", "You can explore topics such as work, relationships, and key dates in more detail."],
        "ai_usage_transit_items": ["The planetary positions at the event time can be organized in AI-generated language.", "You can use it for symbolic analysis of historical events, full moons, and specific dates or times.", "You can explore the topic further while keeping the date and calendar assumptions explicit."],
        "ai_usage_hint": "This page is not the reading itself. It is the entry point for creating data to send to AI.",
        "followup_title": "Follow-up questions after the reading",
        "followup_items": ["“I want to know more about my work flow.”", "“I want to explore relationships more deeply.”", "“Please tell me the key dates to pay attention to this month.”"],
        "followup_hint": "After the reading, you can continue asking questions in the same AI chat.",
        "download_event_yaml": "Event YAML",
        "download_natal": "Natal",
        "download_natal_asteroids": "Natal + asteroids",
        "download_transit": "Transit",
        "download_long_term_transits": "Long-term transits",
        "download_yaml_data": "YAML data",
        "download_horoscope_svg": "Horoscope SVG",
        "download_shichu_svg": "Four Pillars SVG",
        "next_transit_title": "Create the next transit",
        "next_transit_desc": "You can carry over the previous AI-readable astrology data<br>and generate the next 38-day transit.",
        "chart_details_summary_both": "View horoscope and Four Pillars charts",
        "chart_details_summary_horoscope": "View horoscope chart",
        "chart_details_summary_shichu": "View Four Pillars chart",
        "chart_details_intro": "You do not need to check this to start the reading. Use it only if you want to view the chart.",
        "horoscope_chart_title": "Horoscope chart",
        "horoscope_chart_desc": "This horoscope chart is automatically drawn from the same calculated data as the YAML log. It is not an AI-generated image.",
        "horoscope_chart_time_hint": "This chart is drawn using the estimated calculation time. Houses, ASC, and MC are reference values.",
        "horoscope_loading": "Loading horoscope chart...",
        "show_asteroids": "Show auxiliary bodies",
        "hide_houses": "Hide houses",
        "save_svg": "Save SVG",
        "horoscope_chart_footer": "The basic data to send to AI is the YAML log. Save or copy the horoscope chart only when you need it as a supplemental reference.",
        "shichu_chart_title": "Four Pillars chart",
        "shichu_chart_desc": "This chart is automatically drawn from the calculated Four Pillars data in the YAML log. It is a visualization of calculation results, not the reading text.",
        "shichu_loading": "Loading Four Pillars chart...",
        "save_shichu_svg": "Save Four Pillars SVG",
        "save_shichu_png": "Save Four Pillars PNG",
        "shichu_chart_footer": "The basic data to send to AI is the YAML log. Use the Four Pillars chart as supplemental material for product pages or review.",
        "usage_limits": "This product is for personal use. You may input it into AI services such as ChatGPT and use it within a personal scope. Redistribution, reposting, resale, service integration, and other commercial use are prohibited. Use the API version for commercial or app integration use.",
        "save_data": "For saving the data",
        "save_data_hint": "Save the URL or ZIP only if you want to use it later.",
        "save_zip": "Save ZIP",
        "individual_files": "View individual files",
        "details": "Detailed data and AI use",
        "details_intro": "Select data available with this product to send it to AI or copy it.",
        "full_details_title_asteroids": "Available data types",
        "full_details_title_transit": "Available data types",
        "full_details_hint_asteroids": "Detailed data with asteroids. Use it if you want a deeper reading.",
        "full_details_hint_transit": "Detailed transit data included with this product. Use it if you want a deeper reading.",
        "asteroid_mode_label": "Asteroid version",
        "recommended_badge": "Recommended",
        "asteroid_mode_desc": "Detailed data including asteroids and the transit details included with this product.",
        "standard_mode_desc": "The basic data available with this product. Use it for regular AI readings or storage.",
        "full_mode_label": "Complete version",
        "all_details_badge": "All details",
        "full_mode_desc_asteroids": "The complete version includes asteroids and all transit details included with this product. Use it only when you need the extra volume.",
        "full_mode_desc_transit": "This version includes all detailed transit data included with this product.\nThe period is based on the product settings, such as the full target month.",
        "send_selected_to_ai": "Send selected version to AI",
        "copy_selected": "Copy selected version",
        "data_preview_label": "Check YAML and prompt",
        "data_preview_title": "YAML excerpt",
        "data_preview_desc": "Inspect part of the YAML and prompt sent to AI only if needed.",
        "analysis_label": "analysis",
        "reading_label": "the reading",
        "yaml_preview_label": "YAML log excerpt",
        "data_preview_note": "AI interprets this data as the source without recalculating it. You can save it as a file if needed.",
        "prompt_preview_title": "Prompt excerpt",
        "prompt_preview_desc": "A partial view of the prompt that guides the AI.",
        "prompt_preview_label": "Prompt excerpt",
        "yaml_direct_link": "Direct YAML link",
        "yaml_url_hint": "Use this when sending the YAML as a URL to AI.",
        "prompt_direct_link": "Direct prompt link",
        "prompt_full_title": "Full prompt",
        "prompt_full_hint": "This text tells the AI how you want the reading to be written.",
        "copy_prompt_full": "Copy full prompt",
        "yaml_full_title": "Full YAML",
        "yaml_complete_title": "Complete YAML",
        "yaml_hint_transit": "This is planetary position data at the event time. Ask the AI to interpret the results without changing the calculation.",
        "yaml_hint_full": "Use the complete YAML when you want to read asteroids and the detailed data included with this product in depth.",
        "yaml_hint_standard": "This is the standard YAML. Ask the AI to interpret the results without recalculating them.",
        "copy_yaml_full": "Copy full YAML",
        "copy_yaml_complete": "Copy complete YAML",
        "copy_next_chunk": "Copy next chunk",
        "download_yaml": "Save YAML",
        "download_yaml_complete": "Download complete YAML",
        "show_yaml": "Show YAML",
        "hide_yaml": "Hide YAML ▲",
        "transit_date_note": "Historical event dates may have multiple interpretations. Check the date and calendar assumptions as needed.",
        "notes": "Notes",
        "notes_items": [
            "The data cannot be changed after submission. Please contact support if you have questions or trouble.",
            "The wording and depth of the reading may vary depending on the AI service and settings.",
            "YAML is calculated data. Tell the AI to interpret this YAML as the source instead of recalculating it.",
        ],
        "copied": "Copied",
        "mode_full": "Complete version",
        "mode_asteroids": "Asteroid version",
        "mode_paste": "Standard version",
        "full_yaml_loading": "Loading complete YAML...",
        "full_yaml_load_failed": "Could not load the complete YAML. Please try copying or downloading it again.",
        "asteroid_yaml_loading": "Loading asteroid version...",
        "asteroid_yaml_load_failed": "Could not load the asteroid version. Please use the standard or complete version.",
        "yaml_data_intro": "Here is the YAML data.",
        "load_on_demand": "Loaded when needed",
        "char_unit": "characters",
        "transit_detail_mode": "Detailed transit version",
        "full_yaml_load_on_demand": "The complete version will load when you use it.",
        "asteroid_yaml_load_on_demand": "The asteroid version will load when you use it.",
        "share_text_title": "AI text",
        "share_txt_title": "AI TXT file",
        "share_unavailable": "Direct sharing is not available in this environment. Please use copy or TXT save below.",
        "share_large_unavailable": "Because the data is large, direct sharing may not work in this environment. Please use copy, TXT save, or ZIP save instead.",
        "zip_save_failed": "Could not save the ZIP. Please try sharing or copying instead.",
        "zip_preparing": "Preparing ZIP...",
        "zip_started": "ZIP save has started.",
        "selected_copied_more": "{label} copied. Use Copy next chunk if you need to send the next part.",
        "selected_copied": "{label} copied.",
        "chunk_copied": "{label} {index}/{total} copied",
        "svg_loading": "Loading chart...",
        "svg_load_failed": "Could not load the chart. Please try again later.",
        "png_failed_svg_copied": "PNG save failed, so the SVG was copied instead.",
        "addon_title": "Add-on YAML generation",
        "addon_lead": "This form generates YAML for purchased add-ons that can be passed to AI.",
        "addon_usage_title": "How to use",
        "addon_usage_items": [
            "Enter the order number shown in the STORES purchase confirmation email.",
            "The asteroid add-on is generated on top of the basic birth data.",
            "Enter either the basic YAML or a valid previous chart URL.",
            "The generated add-on YAML is used together with the basic YAML when sending it to AI.",
            "You can use the YAML on its own or append it to a full AI-reading prompt.",
            "The pasted YAML is not saved.",
        ],
        "addon_generate_section_title": "Add-on to generate",
        "addon_type_label": "Add-on type",
        "addon_purchase_reference_label": "Order number or purchase ID",
        "addon_purchase_reference_placeholder": "Order number, Order ID, or purchase username",
        "addon_purchase_reference_hint": "Enter the reference shown in your purchase confirmation, or the username used for purchase. The provider is checked automatically.",
        "addon_provider_collision_label": "Select the purchase provider",
        "order_code_label": "STORES order number",
        "etsy_order_label": "Etsy order number",
        "order_code_placeholder": "Example: 9824333454",
        "order_code_hint": "This is the order number shown in the purchase confirmation email. Each add-on can be used only once.",
        "base_data_title": "Base data input",
        "base_data_hint_transit": "Transit add-ons are generated on top of the basic birth data.",
        "base_data_hint_standard": "The basic YAML or previous chart URL is used to read the birth data and generate only the add-on YAML.",
        "previous_chart_url_label": "Valid previous chart URL",
        "previous_chart_url_placeholder": "https://.../chart/...",
        "previous_chart_url_hint": "You can carry over natal information from the previous chart page URL.",
        "base_yaml_label": "Paste YAML here",
        "base_yaml_placeholder": "Paste the basic YAML here",
        "base_yaml_hint": "The basic YAML is used to read the birth data for add-on generation.",
        "transit_period_title": "Transit period",
        "transit_period_hint": "The 38-day transit covers 38 days, and the long-term transit covers one year. The start date can be set within five years before or after today.",
        "transit_start_date_label": "Start date",
        "transit_start_date_hint": "Available range: {min_date} to {max_date}",
        "generate_button": "Generate add-on YAML",
        "generated_transit_title": "38-day transit data generated",
        "generated_transit_lead": "You can access this page from the URL below.",
        "transit_url_label": "View URL",
        "transit_expires_hint": "Expires: {label}",
        "transit_url_hint": "If you want AI to read it in more detail, attach the downloaded YAML file.",
        "copy_url_button": "Copy URL",
        "open_page_button": "Open page",
        "download_yaml_button": "Download YAML",
        "result_yaml_title": "Generated YAML",
        "result_yaml_hint": "Paste this add-on YAML together with the basic YAML when sending it to AI.",
        "copy_button": "Copy",
        "download_button": "Download",
        "copy_no_yaml": "There is no YAML to copy.",
        "copy_no_url": "There is no URL to copy.",
        "copy_no_download": "There is no YAML to download.",
        "copy_done": "Copied.",
        "url_copied_done": "URL copied.",
        "download_started": "Download started.",
    },
}

# Spanish and German begin from the complete English catalogue, then override
# translated strings. This prevents an accidental fallback to Japanese while
# each customer-facing section is localized.
I18N["ja"].update({"lang_es": "Español", "lang_de": "Deutsch"})
I18N["en"].update({"lang_ja": "JA", "lang_es": "Español", "lang_de": "Deutsch"})
I18N["es"] = {
    **I18N["en"],
    "lang_label": "Idioma", "lang_ja": "JA", "lang_en": "English",
    "lang_es": "Español", "lang_de": "Deutsch",
}
I18N["de"] = {
    **I18N["en"],
    "lang_label": "Sprache", "lang_ja": "JA", "lang_en": "English",
    "lang_es": "Español", "lang_de": "Deutsch",
}
I18N["es"].update(SITE_LOCALE_OVERRIDES["es"])
I18N["de"].update(SITE_LOCALE_OVERRIDES["de"])
for _locale, _copy in CHART_EXTRA_UI.items():
    I18N[_locale].update(_copy)

OVERSEAS_TIMEZONE_OPTIONS = [
    {"value": "Asia/Tokyo", "label_ja": "日本（Tokyo）", "label_en": "Japan (Tokyo)"},
    {"value": "Europe/London", "label_ja": "イギリス（London）", "label_en": "United Kingdom (London)"},
    {"value": "Europe/Paris", "label_ja": "フランス・中央ヨーロッパ（Paris など）", "label_en": "France / Central Europe (Paris etc.)"},
    {"value": "Europe/Berlin", "label_ja": "ドイツ（Berlin）", "label_en": "Germany / Central Europe (Berlin etc.)"},
    {"value": "Europe/Rome", "label_ja": "イタリア（Rome）", "label_en": "Italy / Central Europe (Rome etc.)"},
    {"value": "America/New_York", "label_ja": "アメリカ東部（New York など）", "label_en": "United States Eastern (New York etc.)"},
    {"value": "America/Chicago", "label_ja": "アメリカ中部（Chicago など）", "label_en": "United States Central (Chicago etc.)"},
    {"value": "America/Denver", "label_ja": "アメリカ山岳部（Denver など）", "label_en": "United States Mountain (Denver etc.)"},
    {"value": "America/Los_Angeles", "label_ja": "アメリカ西部（Los Angeles など）", "label_en": "United States Pacific (Los Angeles etc.)"},
    {"value": "America/Honolulu", "label_ja": "ハワイ（Honolulu）", "label_en": "Hawaii (Honolulu)"},
    {"value": "Asia/Seoul", "label_ja": "韓国（Seoul）", "label_en": "South Korea (Seoul)"},
    {"value": "Asia/Shanghai", "label_ja": "中国（Shanghai）", "label_en": "China (Shanghai)"},
    {"value": "Asia/Taipei", "label_ja": "台湾（Taipei）", "label_en": "Taiwan (Taipei)"},
    {"value": "Asia/Hong_Kong", "label_ja": "香港（Hong Kong）", "label_en": "Hong Kong"},
    {"value": "Asia/Bangkok", "label_ja": "タイ（Bangkok）", "label_en": "Thailand (Bangkok)"},
    {"value": "Asia/Singapore", "label_ja": "シンガポール（Singapore）", "label_en": "Singapore"},
    {"value": "Australia/Sydney", "label_ja": "オーストラリア東部（Sydney）", "label_en": "Australia Eastern (Sydney)"},
]


def _timezone_options(lang: str) -> list[dict[str, str]]:
    label_key = "label_ja" if lang == "ja" else "label_en"
    return [
        {"value": option["value"], "label": option[label_key]}
        for option in OVERSEAS_TIMEZONE_OPTIONS
    ]


def _localized_birth_time_notice(notice: dict[str, Any], lang: str) -> dict[str, Any]:
    localized = dict(notice or {"show": False})
    if not localized.get("show"):
        return localized
    accuracy = str(localized.get("accuracy") or "").lower()
    t = I18N.get(lang, I18N["ja"])
    if accuracy == "unknown":
        localized["short"] = t.get("birth_time_notice_unknown_short", localized.get("short", ""))
    elif accuracy == "approximate":
        localized["short"] = t.get("birth_time_notice_approximate_short", localized.get("short", ""))
    return localized


def _product_type_from_request(request: Request) -> str:
    product_type = request.query_params.get("type", "western_basic").strip()
    if product_type not in PRODUCT_CONFIG:
        product_type = "western_basic"
    return product_type


def _product_type_from_slug(product_slug: str | None) -> str:
    if not product_slug:
        return "western_basic"
    return PRODUCT_TYPES_BY_SLUG.get(product_slug.strip(), "western_basic")


def _start_url(product_type: str) -> str:
    return f"/start/{PRODUCT_SLUGS.get(product_type, PRODUCT_SLUGS['western_basic'])}"


def _redeem_url(product_type: str) -> str:
    return f"/redeem/{PRODUCT_SLUGS.get(product_type, PRODUCT_SLUGS['western_basic'])}"


def _resolve_lang(request: Request) -> str:
    lang = request.query_params.get("lang", "").strip().lower()
    return lang if lang in SUPPORTED_LANGS else "ja"


def _lang_urls(request: Request) -> dict[str, str]:
    url = request.url.remove_query_params("chart_download").remove_query_params(
        "personal_download"
    )

    def relative_url(lang: str) -> str:
        localized = url.include_query_params(lang=lang)
        query = f"?{localized.query}" if localized.query else ""
        return f"{localized.path}{query}"

    return {
        "ja": relative_url("ja"),
        "en": relative_url("en"),
        "es": relative_url("es"),
        "de": relative_url("de"),
    }


def _localized_product(product_type: str, lang: str) -> dict:
    config = PRODUCT_CONFIG.get(product_type, PRODUCT_CONFIG["western_basic"])
    localized = dict(config)
    product_i18n = I18N.get(lang, I18N["ja"])
    localized["label"] = product_i18n["product_labels"].get(product_type, config["label"])
    translated_product = PRODUCT_COPY.get(lang, {}).get(product_type)
    if translated_product:
        localized.update(translated_product)
        return localized
    if lang != "ja":
        english_descriptions = {
            "western_basic": "Creates core birth chart data for Western astrology. No asteroids, Four Pillars, or day-boundary options are shown.",
            "western_full": "Includes asteroids and a 31-day transit set. The transits also unlock a one-year Transit Planner (PDF). No selection is required from the buyer.",
            "western_asteroids_addon": "Creates the asteroid add-on YAML to use with the basic version.",
            "shichu": "Creates Four Pillars data. The day-change boundary can be set to the standard 1:00 AM or 11:00 PM.",
            "shichu_full": "Creates the Four Pillars basic data plus a detailed analysis of all ten luck cycles, a 10-year annual forecast and a structural analysis of the chart. After issue you can choose the years to send to your AI.",
            "transit_yaml": "Creates YAML for the planetary positions at a specific event, date, and place. Birth information is not used.",
        }
        english_features = {
            "western_basic": [
                "Western astrology birth chart data",
                "No asteroid options",
                "No Four Pillars data",
                "No transit data",
            ],
            "western_full": [
                "Western astrology birth chart data",
                "Includes asteroids",
                "Includes 31-day transits",
                "No Four Pillars data",
            ],
            "western_asteroids_addon": [
                "Ceres / Pallas / Juno / Vesta / Chiron / Lilith / Vertex",
                "Add-on data to use with the basic horoscope",
                "No transit data",
                "No Four Pillars data",
            ],
            "shichu": [
                "Four Pillars data",
                "Selectable day-change boundary",
                "Standard 1:00 AM option",
                "No asteroid or transit data",
            ],
            "shichu_full": [
                "Everything in the Four Pillars basic data",
                "Detailed effects of all ten luck cycles",
                "10-year annual forecast (Lichun-based)",
                "Structural analysis of the chart",
                "Choose years for AI reading after issue",
            ],
            "transit_yaml": [
                "Planetary positions for an event, date, and place",
                "No birth information required",
                "Julian / Gregorian calendar selection",
                "Moon phases and major aspects included",
            ],
        }
        localized["description"] = english_descriptions.get(product_type, config["description"])
        localized["features"] = english_features.get(product_type, list(config.get("features") or []))
    return localized


SYNASTRY_PRODUCT_LABELS = {
    "en": {"western_synastry": "Compatibility reading for two",
           "western_synastry_addon": "Compatibility reading (add-on for existing buyers)"},
    "es": {"western_synastry": "Lectura de compatibilidad para dos",
           "western_synastry_addon": "Lectura de compatibilidad (complemento para clientes)"},
    "de": {"western_synastry": "Partnerschaftshoroskop für zwei",
           "western_synastry_addon": "Partnerschaftshoroskop (Add-on für Bestandskunden)"},
}


def _product_label_for_lang(product_type: object, lang: str) -> str:
    product_key = str(product_type or "").strip()
    if lang == "ja":
        return _product_label(product_key or None)
    addon_label = next(
        (item["label"] for item in _localized_addon_options(lang) if item["value"] == product_key),
        None,
    )
    if addon_label:
        return addon_label
    if product_key in SYNASTRY_PRODUCT_LABELS.get(lang, {}):
        return SYNASTRY_PRODUCT_LABELS[lang][product_key]
    if product_key in PRODUCT_CONFIG:
        return str(_localized_product(product_key, lang)["label"])
    return {
        "en": "purchased product",
        "es": "producto comprado",
        "de": "gekauftes Produkt",
    }.get(lang, "purchased product")


def _provider_label_for_lang(provider: str | None, lang: str) -> str:
    if lang == "ja":
        return _provider_label(provider)
    return {
        "coconala": "Coconala",
        "etsy": "Etsy",
        "payhip": "Payhip",
        "gumroad": "Gumroad",
        "stores": "STORES",
    }.get(provider or "", "store")


def _i18n_context(request: Request) -> dict:
    lang = _resolve_lang(request)
    return {
        "lang": lang,
        "t": I18N.get(lang, I18N["ja"]),
        "lang_urls": _lang_urls(request),
    }


def _chart_i18n_context(request: Request, product_type: str | None) -> dict:
    context = _i18n_context(request)
    if not is_shichu_product(product_type):
        return context
    t = dict(context["t"])
    shichu_copy = {
        "ja": {
            "chart_companion_lead": "四柱推命の命式データを使って、AI鑑定またはAI占い師への相談を始められます。",
            "reading_mode_desc": "命式・五行バランス・通変星・大運・流年をもとに、全体像や運気の流れをまとめて鑑定します。",
            "consultation_mode_desc": "命式と運気の流れを理解したAI占い師へ、気になっていることを相談できます。",
        },
        "en": {
            "chart_companion_lead": "Use your Four Pillars data to start an AI reading or consult an AI practitioner.",
            "reading_mode_desc": "Get a complete reading based on your Four Pillars chart, elemental balance, luck cycles, and annual influences.",
            "consultation_mode_desc": "Discuss what is on your mind with an AI practitioner who understands your Four Pillars chart and changing luck cycles.",
        },
        "es": {
            "chart_companion_lead": "Utiliza tus datos de Cuatro Pilares para iniciar una lectura o consulta con IA.",
            "reading_mode_desc": "Recibe una lectura completa basada en tus pilares, el equilibrio de elementos, los ciclos de suerte y las influencias anuales.",
            "consultation_mode_desc": "Consulta tus dudas con una IA que comprenda tu carta de Cuatro Pilares y sus ciclos de cambio.",
        },
        "de": {
            "chart_companion_lead": "Nutze deine Vier-Säulen-Daten für eine KI-Deutung oder Beratung.",
            "reading_mode_desc": "Erhalte eine vollständige Deutung auf Basis deiner Säulen, Elementeverteilung, Glückszyklen und Jahreseinflüsse.",
            "consultation_mode_desc": "Besprich deine Fragen mit einer KI, die dein Vier-Säulen-Horoskop und seine Zyklen berücksichtigt.",
        },
    }
    t.update(shichu_copy[context["lang"]])
    context["t"] = t
    return context


def _product_context(product_type: str, lang: str = "ja") -> dict:
    context = {
        "product_type": product_type,
        "product": _localized_product(product_type, lang),
        "start_url": _start_url(product_type),
        "redeem_url": _redeem_url(product_type),
    }
    if product_type == "shichu_full":
        context["full_form"] = shichu_full_form_text(lang)
    return context


def _chart_expires_at() -> datetime:
    return datetime.now(timezone.utc) + timedelta(days=CHART_EXPIRES_DAYS)


def _chart_has_no_expiry(chart: dict) -> bool:
    options = chart.get("options") or {}
    return isinstance(options, dict) and options.get("expires_policy") == NO_EXPIRY_CHART_POLICY


def _build_chart_artifacts(
    *,
    yaml_text: str,
    doc: dict,
    product_type: str,
) -> dict[str, str | None]:
    share_yaml_text = yaml_text
    horoscope_svg = None
    shichusuimei_svg = None
    if product_type == "western_full":
        try:
            share_yaml_text = build_light_astrology_yaml(yaml_text, doc=doc)
        except Exception:
            share_yaml_text = yaml_text
    if product_type in {
        "western_basic", "western_full", "western_asteroids",
        "western_transit", "acg_bundle",
    }:
        try:
            horoscope_svg = optimize_svg(build_horoscope_svg_from_yaml(yaml_text, doc=doc))
        except Exception:
            horoscope_svg = None
    if is_shichu_product(product_type):
        try:
            shichusuimei_svg = optimize_svg(build_shichusuimei_svg_from_yaml(yaml_text, doc=doc))
        except Exception:
            shichusuimei_svg = None
    return {
        "share_yaml_text": share_yaml_text,
        "horoscope_svg": horoscope_svg,
        "shichusuimei_svg": shichusuimei_svg,
    }


def _buyer_template(prefix: str, product_type: str) -> str:
    if product_type not in PRODUCT_CONFIG:
        product_type = "western_basic"
    if product_type in {"western_asteroids_addon", "western_asteroids"}:
        return f"{prefix}_western_basic.html"
    if product_type in {"western_transit", "acg_bundle"}:
        return f"{prefix}_western_full.html"
    return f"{prefix}_{product_type}.html"


def _truthy(value: str | None) -> bool:
    return str(value).strip().lower() in {"1", "true", "on", "yes", "23"}


def _parse_birth_fold(value: str) -> int | None:
    if not value.strip():
        return None
    if value.strip() not in {"0", "1"}:
        raise ValueError("夏時間の重複時刻は未選択・1回目・2回目から指定してください。")
    return int(value)


ORDER_CODE_RE = re.compile(r"[A-Za-z0-9=_-]+")
ORDER_PROVIDERS = {"stores", "gumroad", "payhip", "etsy", "coconala"}
# Gumroad relaxed（サーバー照合なし）を許す商品。Gumroadで販売しているのは西洋2種のみで、
# provider欄の無いフォーム（四柱推命・トランジット等）が非数字コードで無検証発行になるのを防ぐ。
GUMROAD_RELAXED_PRODUCT_TYPES = {"western_basic", "western_full"}
ORDER_CHECK_POLICIES = {
    "stores": {"strict": True},
    # Temporary Gumroad relaxed mode. Set GUMROAD_ORDER_STRICT=1 to re-enable
    # server-side email/order/product tag verification after the mail format is stable.
    "gumroad": {"strict": False},
    "payhip": {"strict": True},
    "etsy": {"strict": True},
    "coconala": {"strict": True},
}
PAYHIP_PRODUCTS = product_catalog.payhip_products()


def _normalize_stores_order_no(value: str) -> str:
    return (value or "").strip()


def _is_valid_order_code(value: str) -> bool:
    return bool(ORDER_CODE_RE.fullmatch(value))


def _resolve_order_provider(order_code: str, provider: str | None = None) -> str | None:
    explicit = (provider or "").strip().lower()
    if explicit in ORDER_PROVIDERS:
        return explicit
    if re.fullmatch(r"\d{10}", order_code or ""):
        return "stores"
    if _is_valid_order_code(order_code or "") and not re.fullmatch(r"\d{10}", order_code or ""):
        return "gumroad"
    return None


def _get_order_check_policy(provider: str | None) -> dict[str, bool]:
    if provider == "gumroad":
        return {"strict": _truthy(os.getenv("GUMROAD_ORDER_STRICT", "0"))}
    return ORDER_CHECK_POLICIES.get(provider or "", {"strict": True})


def _payhip_product_options() -> list[dict[str, str]]:
    return [
        {"code": code, "label": product["label"], "product_type": product["product_type"]}
        for code, product in PAYHIP_PRODUCTS.items()
    ]


def _normalize_payhip_email(value: str) -> str:
    return (value or "").strip().lower()


def _payhip_metadata_from_form(
    *,
    payhip_email: str,
    payhip_product_code: str,
    payhip_order_id: str,
    expected_product_type: str,
    lang: str = "ja",
) -> tuple[dict[str, str], str | None]:
    email_clean = _normalize_payhip_email(payhip_email)
    product_code_clean = (payhip_product_code or "").strip().upper()
    optional_order_id = (payhip_order_id or "").strip()
    if email_clean and "@" not in email_clean:
        return {}, redeem_error(lang, "payhip_email_invalid")
    if not optional_order_id:
        return {}, redeem_error(lang, "payhip_order_required")
    if not _is_valid_order_code(optional_order_id):
        return {}, redeem_error(lang, "payhip_order_format")
    product = PAYHIP_PRODUCTS.get(product_code_clean)
    if product_code_clean and product is None:
        return {}, redeem_error(lang, "product_unverified")
    selected_product_type = str(product["product_type"]) if product else expected_product_type
    metadata = {
        "provider": "payhip",
        "purchaser_email": email_clean,
        "selected_product_code": product_code_clean,
        "selected_product_type": selected_product_type,
        "optional_order_id": optional_order_id,
    }
    return metadata, None


def _resolve_payhip_order_from_metadata(
    metadata: dict[str, str], *, lang: str = "ja"
) -> tuple[str, dict | None, str | None, int]:
    email_clean = metadata.get("purchaser_email") or ""
    product_code = metadata.get("selected_product_code") or ""
    selected_product_type = metadata.get("selected_product_type") or str(
        (PAYHIP_PRODUCTS.get(product_code) or {}).get("product_type") or ""
    )
    order_id = _normalize_stores_order_no(metadata.get("optional_order_id") or "")
    if not os.environ.get("DATABASE_URL"):
        return "", None, redeem_error(lang, "payhip_service_unavailable"), 503
    try:
        status, order_row = stores_mail_sync.verify_order_entitlement(
            order_id,
            provider="payhip",
            product_type=selected_product_type,
        )
        if status == "not_found" and _truthy(os.getenv("STORES_MAIL_SYNC_ON_SUBMIT", "1")):
            _sync_stores_orders_for_lookup()
            status, order_row = stores_mail_sync.verify_order_entitlement(
                order_id,
                provider="payhip",
                product_type=selected_product_type,
            )
    except Exception as exc:
        logger.exception(
            "payhip_order_check_failed order_id=%s email_present=%s product_code=%s error_type=%s error=%r",
            order_id,
            bool(email_clean),
            product_code,
            type(exc).__name__,
            exc,
        )
        message = redeem_error(lang, "payhip_verification_failed")
        if lang == "ja":
            message = _public_error_message(exc, fallback=message)
        return "", None, message, 503
    order_code = str((order_row or {}).get("stores_order_no") or "").strip()
    if status == "not_found":
        return "", order_row, redeem_error(lang, "payhip_not_found"), 400
    if not order_code:
        return "", order_row, redeem_error(lang, "payhip_order_id_missing"), 400
    resolved_order_row = dict(order_row or {})
    resolved_order_row["_redemption_status"] = status
    return order_code, resolved_order_row, None, 200


def _resolve_coconala_order_from_buyer(
    *,
    buyer_reference: str,
    product_type: str,
    lang: str = "ja",
) -> tuple[str, dict | None, str | None, int]:
    buyer_reference_clean = (buyer_reference or "").strip()
    if not buyer_reference_clean:
        return "", None, redeem_error(lang, "coconala_username_required"), 400
    if len(buyer_reference_clean) > 100:
        return "", None, redeem_error(lang, "coconala_username_too_long"), 400
    if not os.environ.get("DATABASE_URL"):
        return "", None, redeem_error(lang, "coconala_service_unavailable"), 503
    try:
        status, order_row = stores_mail_sync.verify_coconala_buyer(
            buyer_reference_clean,
            product_type=product_type,
        )
        if status == "not_found" and _truthy(os.getenv("STORES_MAIL_SYNC_ON_SUBMIT", "1")):
            _sync_stores_orders_for_lookup()
            status, order_row = stores_mail_sync.verify_coconala_buyer(
                buyer_reference_clean,
                product_type=product_type,
            )
    except Exception as exc:
        logger.exception(
            "coconala_order_check_failed buyer_reference_present=%s product_type=%s error_type=%s error=%r",
            bool(buyer_reference_clean),
            product_type,
            type(exc).__name__,
            exc,
        )
        message = redeem_error(lang, "coconala_verification_failed")
        if lang == "ja":
            message = _public_error_message(exc, fallback=message)
        return "", None, message, 503
    if status == "not_found" or not order_row:
        return "", order_row, redeem_error(lang, "coconala_not_found"), 400
    order_code = str(order_row.get("stores_order_no") or "").strip()
    if not order_code:
        return "", order_row, redeem_error(lang, "coconala_order_id_missing"), 503
    resolved_order_row = dict(order_row)
    resolved_order_row["_redemption_status"] = status
    return order_code, resolved_order_row, None, 200


def _check_payhip_order_row_for_redeem(
    *,
    order_id: str,
    order_row: dict | None,
    product_type: str,
    enforce_product_type: bool = True,
    lang: str = "ja",
) -> tuple[str, dict | None, str | None, int]:
    if not order_row:
        return "not_found", None, redeem_error(
            lang, "order_not_found", order_code=order_id
        ), 400

    if order_row.get("_redemption_status") == "already_used":
        return "already_used", order_row, redeem_error(
            lang, "order_already_used", order_code=order_id
        ), 409

    redemption_status = str(order_row.get("_redemption_status") or "ok")
    if redemption_status == "product_mismatch":
        return (
            "product_mismatch",
            order_row,
            redeem_error(
                lang,
                "order_product_mismatch",
                purchased_product=_product_label_for_lang(
                    ((order_row.get("_purchased_product_types") or [None])[0]), lang
                ),
                requested_product=_product_label_for_lang(product_type, lang),
            ),
            409,
        )

    payment_status = str((order_row or {}).get("payment_status") or "").lower()

    purchased_type = order_row.get("product_type")
    if (
        payment_status not in {"reusable", "test", "permanent"}
        and not product_catalog.verified_identity(purchased_type, order_row.get("sku"))
    ):
        return "product_unverified", order_row, redeem_error(lang, "product_unverified"), 409
    if enforce_product_type and purchased_type and purchased_type != product_type:
        return (
            "product_mismatch",
            order_row,
            redeem_error(
                lang,
                "order_product_mismatch",
                purchased_product=_product_label_for_lang(purchased_type, lang),
                requested_product=_product_label_for_lang(product_type, lang),
            ),
            409,
        )
    if payment_status in {"reusable", "test", "permanent"}:
        return "reusable", order_row, None, 200
    return redemption_status, order_row, None, 200


def _log_order_check(
    *,
    provider: str | None,
    order_id: str,
    strict_check: bool,
    check_result: str,
    reason: str,
) -> None:
    logger.info(
        "order_check provider=%s order_id=%s strict_check=%s check_result=%s reason=%s",
        provider or "unknown",
        order_id,
        strict_check,
        check_result,
        reason,
    )


def _order_row_skips_product_check(order_row: dict | None) -> bool:
    """テスト・身内用番号（reusable/test/permanent）は警告対象から外す。"""
    status = str((order_row or {}).get("payment_status") or "").lower()
    return status in {"reusable", "test", "permanent"}


def _chart_redirect_url(
    token: str,
    *,
    lang: str = "ja",
    download: bool = False,
    personal_download: bool = False,
) -> str:
    redirect_params = []
    if personal_download:
        redirect_params.append("personal_download=1")
    elif download:
        redirect_params.append("chart_download=1")
    if lang != "ja":
        redirect_params.append(f"lang={lang}")
    url = f"/chart/{token}"
    if redirect_params:
        url = f"{url}?{'&'.join(redirect_params)}"
    return url


def _next_transit_addon_url(canonical_chart_url: str, *, lang: str) -> str:
    return (
        "/addon/new"
        "?addon_type=western_31days_transit_addon"
        f"&previous_chart_url={quote(canonical_chart_url, safe='')}"
        f"&lang={lang if lang in SUPPORTED_LANGS else 'ja'}"
    )


def _acg_personal_edition_options(
    *,
    product_type: str,
    order_provider: str | None,
    lang: str,
) -> dict[str, object]:
    """ACG orders use the same permanent delivery as Personal Edition codes."""
    if product_type != "acg_bundle" or order_provider not in {
        "stores",
        "payhip",
        "etsy",
        "coconala",
    }:
        return {}
    return {
        "personal_edition": True,
        "personal_edition_product_type": "acg_bundle",
        "personal_edition_locale": lang if lang in SUPPORTED_LANGS else "en",
        "expires_policy": NO_EXPIRY_CHART_POLICY,
    }


def _existing_chart_redirect(
    order_code: str,
    *,
    lang: str = "ja",
    provider: str | None = None,
    product_type: str | None = None,
) -> RedirectResponse | None:
    if not os.environ.get("DATABASE_URL"):
        return None
    try:
        redemption = pg_store.get_redemption_by_order_code(order_code, provider=provider)
        token = redemption.get("token") if redemption else None
        if not token:
            charts = pg_store.list_charts_by_order_code(
                order_code, provider=provider, product_type=product_type
            )
            token = charts[0].get("token") if charts else None
        if token:
            logger.info("redirect_existing_chart order_id=%s token_prefix=%s", order_code, str(token)[:8])
            return RedirectResponse(
                _chart_redirect_url(str(token), lang=lang),
                status_code=303,
            )
    except Exception as exc:
        logger.exception(
            "existing_chart_lookup_failed order_id=%s error_type=%s error=%r",
            order_code,
            type(exc).__name__,
            exc,
        )
    return None


def _existing_chart_response(
    request: Request,
    order_code: str,
    *,
    lang: str,
    provider: str,
    product_type: str,
    order_row: dict | None = None,
    force_list: bool = False,
) -> Response | None:
    """単品は従来どおり直接開き、複数発行は結果一覧を表示する。"""
    if not os.environ.get("DATABASE_URL"):
        return None
    try:
        charts = pg_store.list_charts_by_order_code(
            order_code, provider=provider, product_type=product_type
        )
        if len(charts) == 1 and not force_list:
            return RedirectResponse(
                _chart_redirect_url(str(charts[0]["token"]), lang=lang),
                status_code=303,
            )
        if not charts:
            return _existing_chart_redirect(
                order_code,
                lang=lang,
                provider=provider,
                product_type=product_type,
            )
        available = int((order_row or {}).get("_available_entitlements") or 0)
        copy = {
            "ja": {
                "title": "この注文で発行したデータ",
                "description": "複数購入分の発行結果です。開きたいデータを選んでください。",
                "open": "発行済みデータを開く",
                "issue_next": "残りの購入分を発行する",
                "remaining": "残り {count} 件",
            },
            "en": {
                "title": "Data issued for this order",
                "description": "Choose the result you want to open.",
                "open": "Open issued data",
                "issue_next": "Issue another purchased copy",
                "remaining": "{count} remaining",
            },
            "es": {
                "title": "Datos emitidos para este pedido",
                "description": "Elige el resultado que deseas abrir.",
                "open": "Abrir datos emitidos",
                "issue_next": "Emitir otra copia comprada",
                "remaining": "Quedan {count}",
            },
            "de": {
                "title": "Für diese Bestellung erstellte Daten",
                "description": "Wähle das Ergebnis aus, das du öffnen möchtest.",
                "open": "Erstellte Daten öffnen",
                "issue_next": "Weiteres gekauftes Exemplar erstellen",
                "remaining": "Noch {count}",
            },
        }.get(lang) or {}
        return _mark_no_store(templates.TemplateResponse(
            "order_entitlements.html",
            {
                "request": request,
                **_i18n_context(request),
                "copy": copy,
                "charts": charts,
                "available_count": available,
                "remaining_label": str(copy.get("remaining", "{count}")).format(count=available),
                "order_code": order_code,
                "provider": provider,
                "product_type": product_type,
                "redeem_url": _redeem_url(product_type),
            },
        ))
    except Exception as exc:
        logger.exception(
            "existing_chart_list_failed order_id=%s error_type=%s error=%r",
            order_code,
            type(exc).__name__,
            exc,
        )
        return _existing_chart_redirect(
            order_code,
            lang=lang,
            provider=provider,
            product_type=product_type,
        )


def _verify_strict_stores_order(
    order_id: str,
    *,
    provider: str | None = None,
    product_type: str | None = None,
) -> tuple[str, dict | None]:
    if provider and product_type:
        verify = lambda: stores_mail_sync.verify_order_entitlement(
            order_id,
            provider=provider,
            product_type=product_type,
        )
    else:
        verify = lambda: stores_mail_sync.verify_order_no(order_id)
    status, order_row = verify()
    if status == "not_found" and _truthy(os.getenv("STORES_MAIL_SYNC_ON_SUBMIT", "1")):
        try:
            submit_limit = int(os.getenv("STORES_MAIL_SYNC_SUBMIT_LIMIT", "100"))
        except ValueError:
            submit_limit = 100
        sync_result = stores_mail_sync.sync(limit=submit_limit)
        if not sync_result.get("ok"):
            logger.error(
                "order_mail_sync_failed fetched=%s parsed=%s errors=%s",
                sync_result.get("fetched"),
                sync_result.get("parsed"),
                sync_result.get("errors"),
            )
            raise RuntimeError("購入履歴の同期に失敗しました。管理者に連絡してください。")
        status, order_row = verify()
    return status, order_row


def _gumroad_product_name_from_order(order_row: dict | None) -> str:
    if not isinstance(order_row, dict):
        return ""
    candidates = [
        order_row.get("product_name"),
        order_row.get("product_title"),
        order_row.get("product"),
        order_row.get("item_name"),
        order_row.get("name"),
        order_row.get("mail_subject"),
    ]
    return "\n".join(str(value) for value in candidates if value)


def _gumroad_product_type_from_name(product_name: str) -> str | None:
    product_type = product_catalog.resolve_text(product_name)
    return product_type if product_type in {"western_basic", "western_full"} else None


def _verify_gumroad_order_product(
    *,
    order_id: str,
    order_row: dict | None,
    product_type: str,
    enforce_product_type: bool,
) -> tuple[str | None, int]:
    purchased_type = _gumroad_product_type_from_name(_gumroad_product_name_from_order(order_row))
    if not purchased_type:
        _log_order_check(
            provider="gumroad",
            order_id=order_id,
            strict_check=True,
            check_result="product_tag_missing",
            reason="Gumroad product name does not contain [NP-WB] or [NP-WF]",
        )
        return "Gumroadの商品名タグを確認できません。購入商品を確認できないため、この注文番号は使用できません。", 400
    if enforce_product_type and purchased_type != product_type:
        _log_order_check(
            provider="gumroad",
            order_id=order_id,
            strict_check=True,
            check_result="product_mismatch",
            reason=f"gumroad tag product_type={purchased_type} requested={product_type}",
        )
        return (
            f"この注文番号は{_product_label(purchased_type)}用です。"
            f"{_product_label(product_type)}の入力フォームでは使用できません。",
            409,
        )
    return None, 200


def _check_order_for_redeem(
    *,
    order_id: str,
    provider: str | None,
    product_type: str,
    enforce_product_type: bool = True,
    allow_gumroad_relaxed: bool = True,
    lang: str = "ja",
) -> tuple[str, dict | None, str | None, int]:
    policy = _get_order_check_policy(provider)
    strict_check = bool(policy["strict"])
    if provider not in ORDER_PROVIDERS:
        _log_order_check(
            provider=provider,
            order_id=order_id,
            strict_check=strict_check,
            check_result="provider_unknown",
            reason="provider could not be resolved",
        )
        return "not_found", None, redeem_error(
            lang, "order_not_verified", order_code=order_id
        ), 400

    if (
        provider == "gumroad"
        and not strict_check
        and allow_gumroad_relaxed
        and product_type in GUMROAD_RELAXED_PRODUCT_TYPES
    ):
        order_row = {
            "provider": "gumroad",
            "stores_order_no": order_id,
            "payment_status": "relaxed",
            "product_type": product_type,
        }
        _log_order_check(
            provider=provider,
            order_id=order_id,
            strict_check=False,
            check_result="accepted_relaxed",
            reason="temporary Gumroad relaxed verification; order will be recorded in redemptions/charts on save",
        )
        return "ok", order_row, None, 200

    if provider == "gumroad" and not strict_check:
        _log_order_check(
            provider=provider,
            order_id=order_id,
            strict_check=False,
            check_result="relaxed_not_allowed",
            reason="temporary Gumroad relaxed verification is disabled for this flow",
        )
        return "not_found", None, redeem_error(lang, "gumroad_not_allowed"), 400

    if not os.environ.get("DATABASE_URL"):
        _log_order_check(
            provider=provider,
            order_id=order_id,
            strict_check=True,
            check_result="skipped" if provider == "stores" else "error",
            reason="DATABASE_URL is not configured",
        )
        if provider != "stores":
            return "error", None, redeem_error(
                lang,
                "order_service_unavailable",
                provider=_provider_label_for_lang(provider, lang),
            ), 503
        return "ok", None, None, 200

    try:
        status, order_row = _verify_strict_stores_order(
            order_id,
            provider=provider,
            product_type=product_type,
        )
    except Exception as exc:
        logger.exception(
            "order_check_failed provider=%s order_id=%s product_type=%s error_type=%s error=%r",
            provider,
            order_id,
            product_type,
            type(exc).__name__,
            exc,
        )
        _log_order_check(
            provider=provider,
            order_id=order_id,
            strict_check=True,
            check_result="error",
            reason=repr(exc),
        )
        message = redeem_error(lang, "order_verification_failed")
        if lang == "ja":
            message = _public_error_message(exc, fallback=message)
        return "error", None, message, 503

    _log_order_check(
        provider=provider,
        order_id=order_id,
        strict_check=True,
        check_result=status,
        reason="stores strict check",
    )
    if status == "not_found":
        return "not_found", order_row, redeem_error(
            lang, "order_not_found", order_code=order_id
        ), 400
    row_provider = str((order_row or {}).get("provider") or "").strip().lower()
    if provider == "etsy" and row_provider != "etsy":
        _log_order_check(
            provider=provider,
            order_id=order_id,
            strict_check=True,
            check_result="provider_missing",
            reason="Etsy orders must originate from an Etsy notification email",
        )
        return "not_found", order_row, redeem_error(
            lang,
            "provider_order_not_verified",
            order_code=order_id,
            provider="Etsy",
        ), 400
    if row_provider and row_provider != provider:
        _log_order_check(
            provider=provider,
            order_id=order_id,
            strict_check=True,
            check_result="provider_mismatch",
            reason=f"order provider={row_provider} requested={provider}",
        )
        return "not_found", order_row, redeem_error(
            lang,
            "provider_order_not_verified",
            order_code=order_id,
            provider=_provider_label_for_lang(provider, lang),
        ), 400

    if status == "already_used":
        return "already_used", order_row, redeem_error(
            lang, "order_already_used", order_code=order_id
        ), 409
    if status == "product_mismatch":
        purchased_types = (order_row or {}).get("_purchased_product_types") or [
            (order_row or {}).get("product_type")
        ]
        return (
            "product_mismatch",
            order_row,
            redeem_error(
                lang,
                "order_product_mismatch",
                purchased_product=_product_label_for_lang(purchased_types[0], lang),
                requested_product=_product_label_for_lang(product_type, lang),
            ),
            409,
        )

    if provider == "gumroad":
        product_error, product_error_status = _verify_gumroad_order_product(
            order_id=order_id,
            order_row=order_row,
            product_type=product_type,
            enforce_product_type=enforce_product_type,
        )
        if product_error:
            if lang != "ja":
                product_error = redeem_error(
                    lang,
                    "order_product_mismatch",
                    purchased_product=_product_label_for_lang(
                        (order_row or {}).get("product_type"), lang
                    ),
                    requested_product=_product_label_for_lang(product_type, lang),
                )
            return "product_mismatch", order_row, product_error, product_error_status
        return status, order_row, None, 200

    purchased_type = (order_row or {}).get("product_type")
    if (
        status != "reusable"
        and not product_catalog.verified_identity(purchased_type, (order_row or {}).get("sku"))
    ):
        return "product_unverified", order_row, redeem_error(lang, "product_unverified"), 409
    if (
        enforce_product_type
        and purchased_type
        and purchased_type != product_type
        and not (provider == "stores" and status == "reusable")
    ):
        return (
            "product_mismatch",
            order_row,
            redeem_error(
                lang,
                "order_product_mismatch",
                purchased_product=_product_label_for_lang(purchased_type, lang),
                requested_product=_product_label_for_lang(product_type, lang),
            ),
            409,
        )
    return status, order_row, None, 200


def _provider_label(provider: str | None) -> str:
    if provider == "coconala":
        return "ココナラ"
    if provider == "etsy":
        return "Etsy"
    if provider == "payhip":
        return "Payhip"
    if provider == "gumroad":
        return "Gumroad"
    if provider == "stores":
        return "STORES"
    return "購入元"


def _product_label(product_type: str | None) -> str:
    if product_type == "api_key_trial":
        return "お試しAPIクレジット"
    if product_type == "api_key_standard":
        return "APIクレジット"
    if product_type in API_KEY_PRODUCT_TYPES:
        return "APIキー"
    addon_labels = {
        "western_asteroids_addon": "ホロスコープ：小惑星追加",
        "western_31days_transit_addon": "ホロスコープ：38日トランジット追加",
        "western_long_term_transits_addon": "ホロスコープ：長期トランジット追加",
        "shichu_fortune_cycles_addon": "四柱推命：大運・流年追加",
        **{addon_type: years_addon_label(addon_type, "ja") for addon_type in YEARS_ADDON_TYPES},
        "western_synastry": "ふたりの相性鑑定",
        "western_synastry_addon": "ふたりの相性鑑定（購入済みの方の追加）",
    }
    if product_type in addon_labels:
        return addon_labels[str(product_type)]
    if product_type and product_type in PRODUCT_CONFIG:
        return PRODUCT_CONFIG[product_type]["label"]
    return "購入商品"


def _env_int(name: str, default: int) -> int:
    try:
        return max(0, int(os.getenv(name, str(default))))
    except ValueError:
        return default


def _api_key_issue_credits(product_type: str | None = None) -> int:
    fallback = _env_int("API_KEY_ISSUE_CREDITS", 20)
    if product_type == "api_key_trial":
        return _env_int("API_KEY_ISSUE_CREDITS_TRIAL", 5)
    if product_type == "api_key_standard":
        return _env_int("API_KEY_ISSUE_CREDITS_STANDARD", 20)
    return fallback


def _parse_optional_float(value: str, field_name: str, lang: str = "ja") -> float | None:
    raw = value.strip()
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError as exc:
        raise ValueError(buyer_error(lang, "number", field=field_name)) from exc


def _validate_lat_lon(lat: float, lon: float, lang: str = "ja") -> tuple[float, float]:
    if not (-90 <= lat <= 90):
        raise ValueError(buyer_error(lang, "latitude_range"))
    # 経度は周期的なので、範囲外（地図クリックで世界地図が横に繰り返し表示された
    # 箇所を選んだ場合など）は弾かずに ±180 へ正規化する。範囲内の値は
    # 浮動小数の誤差を出さないようそのまま返す。
    if lon < -180.0 or lon > 180.0:
        lon = ((lon + 180.0) % 360.0 + 360.0) % 360.0 - 180.0
    return lat, lon


def _validate_birth_date(value: str, lang: str = "ja") -> str:
    raw = value.strip()
    digits = re.sub(r"\D", "", raw)
    t = I18N.get(lang, I18N["ja"])
    if not digits:
        raise ValueError(str(t["birth_date_required_error"]))
    if len(digits) != 8:
        raise ValueError(str(t["birth_date_format_error"]))
    try:
        selected = date(int(digits[0:4]), int(digits[4:6]), int(digits[6:8]))
    except ValueError as exc:
        raise ValueError(str(t["birth_date_invalid_error"])) from exc
    today_jst = datetime.now(ZoneInfo("Asia/Tokyo")).date()
    if selected > today_jst:
        raise ValueError(str(t["birth_date_future_error"]))
    return selected.isoformat()


def _build_birth_location(
    *,
    prefecture: str,
    birth_place_kind: str,
    birth_place_overseas: str,
    birth_place_city: str,
    birth_lat: str,
    birth_lng: str,
    birth_timezone: str,
    lang: str = "ja",
) -> dict[str, object]:
    kind = birth_place_kind.strip().lower() or "domestic"
    if kind == "overseas":
        if prefecture.strip():
            raise ValueError(buyer_error(lang, "overseas_prefecture"))
        place = birth_place_overseas.strip()
        if not place:
            raise ValueError(buyer_error(lang, "overseas_place"))
        tz_name = birth_timezone.strip()
        if not tz_name:
            raise ValueError(buyer_error(lang, "overseas_timezone"))
        try:
            tz = ZoneInfo(tz_name)
        except Exception as exc:
            raise ValueError(buyer_error(lang, "timezone_invalid")) from exc
        lat = _parse_optional_float(birth_lat, buyer_error(lang, "latitude"), lang)
        lon = _parse_optional_float(birth_lng, buyer_error(lang, "longitude"), lang)
        if lat is None or lon is None:
            raise ValueError(buyer_error(lang, "overseas_coordinates"))
        lat, lon = _validate_lat_lon(lat, lon, lang)
        return {
            "kind": "overseas",
            "birth_place": place,
            "prefecture": place,
            "lat": lat,
            "lng": lon,
            "tz_name": tz_name,
            "tz": tz,
        }
    pref_name = prefecture.strip()
    if not pref_name:
        raise ValueError(buyer_error(lang, "prefecture_required"))
    if pref_name not in PREFECTURE_OPTIONS:
        raise ValueError(buyer_error(lang, "prefecture_invalid"))
    if birth_place_overseas.strip() or birth_timezone.strip():
        raise ValueError(buyer_error(lang, "domestic_overseas_fields"))
    lat = _parse_optional_float(birth_lat, buyer_error(lang, "latitude"), lang)
    lon = _parse_optional_float(birth_lng, buyer_error(lang, "longitude"), lang)
    if (lat is None) != (lon is None):
        raise ValueError(buyer_error(lang, "coordinate_pair"))
    if lat is not None and lon is not None:
        lat, lon = _validate_lat_lon(lat, lon, lang)
    city_name = birth_place_city.strip()
    place_label = f"{pref_name} {city_name}" if city_name else pref_name
    if lat is None and lon is None and city_name:
        municipality = resolve_municipality(pref_name, city_name)
        if municipality:
            _prefecture, resolved_city, lat, lon = municipality
            place_label = f"{pref_name} {resolved_city}"
    if lat is None and lon is None:
        _prefecture, lat, lon = resolve_prefecture(pref_name)
    return {
        "kind": "domestic",
        "birth_place": place_label,
        "prefecture": pref_name,
        "lat": lat,
        "lng": lon,
        "tz_name": "Asia/Tokyo",
        "tz": ZoneInfo("Asia/Tokyo"),
    }


@app.on_event("startup")
def startup() -> None:
    # Cloud Run の起動ヘルスチェックをDB接続待ちで落とさないため、
    # 起動時DB初期化は行わない。DBテーブルは /internal/init-db で手動初期化する。
    import logging
    logging.info("nanami-products startup: skip DB init for fast Cloud Run boot")


@app.post("/internal/init-db")
def internal_init_db(request: Request):
    expected = os.getenv("STORES_MAIL_SYNC_TOKEN", "").strip()
    if not expected:
        logger.error("internal_init_db_disabled reason=STORES_MAIL_SYNC_TOKEN_not_configured")
        raise HTTPException(status_code=503, detail="DB initialization is disabled")
    auth = request.headers.get("Authorization", "")
    token = auth.removeprefix("Bearer ").strip()
    if not secrets.compare_digest(token, expected):
        raise HTTPException(status_code=401, detail="unauthorized")
    if not os.environ.get("DATABASE_URL"):
        raise HTTPException(status_code=500, detail="DATABASE_URL が未設定です")
    pg_store.init_db()
    stores_mail_sync.ensure_table()
    return {"ok": True, "message": "DB initialized"}


def _admin_token_from_env() -> str:
    return (
        os.getenv("API_KEY_ADMIN_TOKEN", "").strip()
        or os.getenv("STORES_MAIL_SYNC_TOKEN", "").strip()
    )


def _admin_test_site_path() -> str:
    configured = os.getenv("ADMIN_TEST_SITE_PATH", "").strip()
    if configured:
        path = configured if configured.startswith("/") else f"/{configured}"
        return path.rstrip("/") or "/admin/test-site"

    token = _admin_token_from_env()
    if token:
        digest = hashlib.sha256(token.encode("utf-8")).hexdigest()[:20]
        return f"/admin/{digest}/test-site"

    return "/admin/test-site"


ADMIN_TEST_SITE_PATH = _admin_test_site_path()


def _is_local_request(request: Request) -> bool:
    host = request.client.host if request.client else ""
    return host in {"127.0.0.1", "::1", "localhost"}


ADMIN_BASIC_REALM = "nanami-products admin"


def _admin_basic_unauthorized(message: str = "Unauthorized") -> HTMLResponse:
    return HTMLResponse(
        message,
        status_code=401,
        headers={"WWW-Authenticate": f'Basic realm="{ADMIN_BASIC_REALM}", charset="UTF-8"'},
    )


def _admin_basic_auth_error(request: Request) -> HTMLResponse | None:
    expected_user = os.getenv("ADMIN_BASIC_USER", "").strip()
    expected_password = os.getenv("ADMIN_BASIC_PASSWORD", "")
    if not expected_user or not expected_password:
        if _is_local_request(request):
            return None
        return _admin_basic_unauthorized("Admin authentication is not configured")

    auth = request.headers.get("Authorization", "")
    scheme, _, encoded = auth.partition(" ")
    if scheme.lower() != "basic" or not encoded:
        return _admin_basic_unauthorized()
    try:
        decoded = base64.b64decode(encoded, validate=True).decode("utf-8")
    except Exception:
        return _admin_basic_unauthorized()
    username, separator, password = decoded.partition(":")
    if not separator:
        return _admin_basic_unauthorized()
    if not (
        secrets.compare_digest(username, expected_user)
        and secrets.compare_digest(password, expected_password)
    ):
        return _admin_basic_unauthorized()
    return None


def _admin_access_error(request: Request) -> JSONResponse | None:
    expected = _admin_token_from_env()
    if expected:
        token = request.headers.get("X-Admin-Token", "").strip()
        if token != expected:
            return _api_error("UNAUTHORIZED", "X-Admin-Token is invalid", 401)
    elif not _is_local_request(request):
        return _api_error("UNAUTHORIZED", "API key admin access requires an admin token", 401)
    return None


def _sync_stores_orders_for_lookup() -> dict[str, object] | None:
    if not _truthy(os.getenv("STORES_MAIL_SYNC_ON_SUBMIT", "1")):
        return None
    try:
        submit_limit = int(os.getenv("STORES_MAIL_SYNC_SUBMIT_LIMIT", "100"))
    except ValueError:
        submit_limit = 100
    return stores_mail_sync.sync(limit=submit_limit)


@app.get("/internal/orders/holds")
def internal_order_holds(request: Request, limit: int = 100, offset: int = 0):
    error = _admin_access_error(request)
    if error:
        return error
    if not 1 <= limit <= 200 or offset < 0:
        return _api_error("INVALID_INPUT", "invalid limit or offset", 400)
    con = None
    try:
        con = stores_mail_sync._get_conn()
        rows = order_holds.list_holds(con, limit=limit, offset=offset)
        return JSONResponse(jsonable_encoder({"ok": True, "holds": rows,
                                             "limit": limit, "offset": offset}))
    except Exception:
        return _api_error("HOLD_LOOKUP_FAILED", "保留注文を取得できませんでした", 503)
    finally:
        if con is not None:
            con.close()


@app.get("/internal/orders/holds/{provider}/{order_code}")
def internal_order_hold_review(request: Request, provider: str, order_code: str):
    error = _admin_access_error(request)
    if error:
        return error
    con = None
    try:
        con = stores_mail_sync._get_conn()
        review, rights = order_review.load_locked_review(con, provider, order_code)
        con.commit()
        return JSONResponse(jsonable_encoder({"ok": True, "provider": provider, "order_code": order_code,
                                             "review": review, "existing_rights": rights}))
    except order_review.ReviewError as exc:
        if con is not None:
            con.rollback()
        return _api_error(exc.code, "保留注文の識別情報を確認してください", exc.status)
    except Exception:
        if con is not None:
            con.rollback()
        return _api_error("HOLD_LOOKUP_FAILED", "保留注文を取得できませんでした", 503)
    finally:
        if con is not None:
            con.close()


@app.post("/internal/orders/holds/{provider}/{order_code}/approve")
def internal_approve_order_hold(request: Request, provider: str, order_code: str,
                                payload: dict[str, object] = Body(default={})):
    # Unlike read-only local tooling, approval always requires a configured token.
    if not _admin_token_from_env():
        return _api_error("ADMIN_NOT_CONFIGURED", "管理者認証の設定が必要です", 503)
    error = _admin_access_error(request)
    if error:
        return error
    if payload.get("confirm_order_code") != order_code or type(payload.get("review_version")) is not int:
        return _api_error("INVALID_APPROVAL", "注文IDと確認した内容の版を指定してください", 400)
    con = None
    try:
        con = stores_mail_sync._get_conn()
        result = order_review.approve(con, provider=provider, order_code=order_code,
                                       expected_version=payload["review_version"])
        return JSONResponse(result)
    except order_review.ReviewError as exc:
        return _api_error(exc.code, "承認できません。最新の明細と既存の発行権を確認してください", exc.status)
    except Exception:
        return _api_error("APPROVAL_FAILED", "承認処理に失敗しました。状態を再確認してください", 503)
    finally:
        if con is not None:
            con.close()


@app.post("/internal/api-keys")
def internal_create_api_key(request: Request, payload: dict[str, object] = Body(default={})):
    error = _admin_access_error(request)
    if error:
        return error

    label = str(payload.get("label") or "test-site").strip() or "test-site"
    status = str(payload.get("status") or "active").strip().lower()
    if status not in {"active", "inactive"}:
        return _api_error("INVALID_INPUT", "status must be active or inactive", 400)
    try:
        credits = int(payload.get("credits") or 100)
    except (TypeError, ValueError):
        return _api_error("INVALID_INPUT", "credits must be an integer", 400)
    if credits < 0:
        return _api_error("INVALID_INPUT", "credits must be 0 or greater", 400)

    try:
        row = pg_store.create_api_key(label=label, credits=credits, status=status)
    except Exception as exc:
        return _api_error("API_KEY_CREATE_FAILED", str(exc), 500)

    return JSONResponse(
        {
            "ok": True,
            "api_key": row["api_key"],
            "api_key_record": {
                "id": row["id"],
                "key_prefix": row["key_prefix"],
                "label": row["label"],
                "status": row["status"],
                "credits_remaining": row["credits_remaining"],
                "created_at": row["created_at"].isoformat() if row.get("created_at") else None,
            },
        }
    )


@app.post("/internal/api-keys/lookup")
def internal_lookup_api_key(request: Request, payload: dict[str, object] = Body(default={})):
    error = _admin_access_error(request)
    if error:
        return error

    order_code_clean = _normalize_stores_order_no(str(payload.get("order_code") or ""))
    if not order_code_clean:
        return _api_error("INVALID_INPUT", "order_code is required", 400)
    if not _is_valid_order_code(order_code_clean):
        return _api_error("INVALID_INPUT", "order_code contains invalid characters", 400)

    row = pg_store.get_api_key_by_order_code(order_code_clean)
    if not row:
        return _api_error("API_KEY_NOT_FOUND", "api key was not found for this order_code", 404)
    return JSONResponse({"ok": True, "found": True, "api_key_record": row})


@app.post("/internal/api-keys/reissue")
def internal_reissue_api_key(request: Request, payload: dict[str, object] = Body(default={})):
    error = _admin_access_error(request)
    if error:
        return error

    order_code_clean = _normalize_stores_order_no(str(payload.get("order_code") or ""))
    if not order_code_clean:
        return _api_error("INVALID_INPUT", "order_code is required", 400)
    if not _is_valid_order_code(order_code_clean):
        return _api_error("INVALID_INPUT", "order_code contains invalid characters", 400)

    label = str(payload.get("label") or "").strip() or None
    owner_email = str(payload.get("email") or "").strip() or None
    credits_value = payload.get("credits")
    credits = None
    if credits_value not in (None, ""):
        try:
            credits = max(0, int(credits_value))
        except (TypeError, ValueError):
            return _api_error("INVALID_INPUT", "credits must be an integer", 400)

    current = pg_store.get_api_key_by_order_code(order_code_clean)
    if current:
        try:
            result = pg_store.reissue_api_key(
                order_code=order_code_clean,
                credits=credits,
                owner_email=owner_email or current.get("owner_email"),
                label=label or current.get("label"),
            )
        except Exception as exc:
            return _api_error("API_KEY_REISSUE_FAILED", str(exc), 500)
        return JSONResponse(
            {
                "ok": True,
                "reissued": True,
                "old_api_key_record": result["old_record"],
                "api_key": result["api_key"],
                "api_key_record": result["record"],
            }
        )

    try:
        status, order_row = stores_mail_sync.verify_order_no(order_code_clean)
        if status == "not_found" and _truthy(os.getenv("STORES_MAIL_SYNC_ON_SUBMIT", "1")):
            try:
                submit_limit = int(os.getenv("STORES_MAIL_SYNC_SUBMIT_LIMIT", "100"))
            except ValueError:
                submit_limit = 100
            stores_mail_sync.sync(limit=submit_limit)
            status, order_row = stores_mail_sync.verify_order_no(order_code_clean)
    except Exception as exc:
        return _api_error("ORDER_LOOKUP_FAILED", str(exc), 500)

    if status == "not_found":
        return _api_error("ORDER_NOT_FOUND", "order_code was not found", 404)
    if status == "already_used":
        return _api_error("ORDER_ALREADY_USED", "this order was used for chart issuance", 409)

    purchased_type = (order_row or {}).get("product_type")
    if purchased_type and purchased_type not in API_KEY_PRODUCT_TYPES:
        return _api_error("INVALID_ORDER_TYPE", "this order is not an API key product", 409)
    if not purchased_type and status != "reusable":
        return _api_error("INVALID_ORDER_TYPE", "unable to determine API key product type", 409)

    issue_credits = credits if credits is not None else _api_key_issue_credits(str(purchased_type) if purchased_type else None)
    try:
        result = pg_store.create_api_key(
            label=label or f"reissue_{order_code_clean}",
            credits=issue_credits,
            status="active",
            owner_email=owner_email or None,
            order_code=order_code_clean if status != "reusable" else None,
        )
    except Exception as exc:
        return _api_error("API_KEY_CREATE_FAILED", str(exc), 500)

    return JSONResponse(
        {
            "ok": True,
            "reissued": False,
            "api_key": result["api_key"],
            "api_key_record": {
                "id": result["id"],
                "key_prefix": result["key_prefix"],
                "label": result["label"],
                "status": result["status"],
                "credits_remaining": result["credits_remaining"],
                "order_code": result["order_code"],
                "created_at": result["created_at"].isoformat() if result.get("created_at") else None,
            },
        }
    )


ADMIN_REDEMPTION_PROVIDERS = {"stores", "etsy", "payhip", "coconala"}


def _resolve_admin_redemption_target(
    payload: dict[str, object],
) -> tuple[dict[str, object] | None, JSONResponse | None]:
    provider = str(payload.get("provider") or "stores").strip().lower()
    if provider not in ADMIN_REDEMPTION_PROVIDERS:
        return None, _api_error(
            "INVALID_PROVIDER",
            "provider must be stores, etsy, payhip, or coconala",
            400,
        )

    order_reference = str(
        payload.get("order_reference") or payload.get("order_code") or ""
    ).strip()
    if not order_reference:
        return None, _api_error("INVALID_INPUT", "order_reference is required", 400)

    sync_result = None
    if provider == "coconala":
        product_type = str(payload.get("product_type") or "").strip()
        if product_type not in PRODUCT_CONFIG:
            return None, _api_error(
                "INVALID_PRODUCT_TYPE",
                "product_type is required for coconala",
                400,
            )
        try:
            status, order_row = stores_mail_sync.verify_coconala_buyer(
                order_reference,
                product_type=product_type,
            )
            if status == "not_found":
                sync_result = _sync_stores_orders_for_lookup()
                status, order_row = stores_mail_sync.verify_coconala_buyer(
                    order_reference,
                    product_type=product_type,
                )
        except Exception as exc:
            return None, _api_error("ORDER_LOOKUP_FAILED", str(exc), 500)
        if status == "not_found" or not order_row:
            return None, _api_error(
                "ORDER_NOT_FOUND",
                "coconala purchase was not found for this username and product",
                404,
            )
        order_code = str(order_row.get("stores_order_no") or "").strip()
        if not order_code:
            return None, _api_error(
                "ORDER_LOOKUP_FAILED",
                "resolved coconala purchase has no internal order code",
                500,
            )
    else:
        order_code = _normalize_stores_order_no(order_reference)
        if not _is_valid_order_code(order_code):
            return None, _api_error(
                "INVALID_INPUT",
                "order_reference contains invalid characters",
                400,
            )
        try:
            status, order_row = stores_mail_sync.verify_order_no(
                order_code,
                provider=provider,
            )
            if status == "not_found":
                sync_result = _sync_stores_orders_for_lookup()
                status, order_row = stores_mail_sync.verify_order_no(
                    order_code,
                    provider=provider,
                )
        except Exception as exc:
            return None, _api_error("ORDER_LOOKUP_FAILED", str(exc), 500)
        if status == "not_found" or not order_row:
            return None, _api_error("ORDER_NOT_FOUND", "order was not found", 404)

        stored_provider = str(order_row.get("provider") or "stores").strip().lower()
        if stored_provider != provider:
            return None, _api_error(
                "PROVIDER_MISMATCH",
                f"order belongs to {stored_provider}, not {provider}",
                409,
            )

    return {
        "provider": provider,
        "order_reference": order_reference,
        "order_code": order_code,
        "status": status,
        "order_row": dict(order_row),
        "sync_result": sync_result,
    }, None


@app.post("/internal/redemptions/lookup")
def internal_lookup_redemption(request: Request, payload: dict[str, object] = Body(default={})):
    error = _admin_access_error(request)
    if error:
        return error

    target, target_error = _resolve_admin_redemption_target(payload)
    if target_error:
        return target_error
    assert target is not None
    order_code_clean = target["order_code"]

    try:
        provider = str(target["provider"])
        redemption = pg_store.get_redemption_by_order_code(
            order_code_clean,
            provider=provider,
        )
        reset_override = pg_store.get_redemption_reset_by_order_code(
            order_code_clean,
            provider=provider,
        )
        charts = pg_store.list_charts_by_order_code(
            order_code_clean,
            provider=provider,
        )
    except Exception as exc:
        return _api_error("REDEMPTION_LOOKUP_FAILED", str(exc), 500)

    return JSONResponse(
        jsonable_encoder({
            "ok": True,
            "provider": target["provider"],
            "order_reference": target["order_reference"],
            "order_code": order_code_clean,
            "order_status": target["status"],
            "stores_order": target["order_row"],
            "redemption": redemption,
            "reset_override": reset_override,
            "charts": charts,
            "sync_result": target["sync_result"],
            "can_redeem_after_reset": target["status"] in {"ok", "already_used"},
        })
    )


@app.post("/internal/redemptions/reset")
def internal_reset_redemption(request: Request, payload: dict[str, object] = Body(default={})):
    error = _admin_access_error(request)
    if error:
        return error

    target, target_error = _resolve_admin_redemption_target(payload)
    if target_error:
        return target_error
    assert target is not None
    order_code_clean = target["order_code"]
    if str(payload.get("confirm") or "").strip() != target["order_reference"]:
        return _api_error("CONFIRMATION_REQUIRED", "confirm must match order_reference", 400)

    try:
        provider = str(target["provider"])
        result = pg_store.reset_redemption_by_order_code(
            order_code_clean,
            provider=provider,
        )
        new_status, _new_order_row = stores_mail_sync.verify_order_no(
            order_code_clean,
            provider=provider,
        )
    except Exception as exc:
        return _api_error("REDEMPTION_RESET_FAILED", str(exc), 500)

    return JSONResponse(
        jsonable_encoder({
            "ok": True,
            "provider": target["provider"],
            "order_reference": target["order_reference"],
            "order_code": order_code_clean,
            "previous_order_status": target["status"],
            "order_status": new_status,
            "stores_order": target["order_row"],
            "sync_result": target["sync_result"],
            **result,
        })
    )


@app.post("/internal/personal-edition/codes")
def internal_issue_personal_edition_codes(request: Request, payload: dict[str, object] = Body(default={})):
    error = _admin_access_error(request)
    if error:
        return error
    try:
        count = int(payload.get("count") or 1)
        expiration_days = int(payload.get("expiration_days") or 30)
    except (TypeError, ValueError):
        return _api_error("INVALID_INPUT", "count and expiration_days must be integers", 400)
    if not 1 <= count <= 100:
        return _api_error("INVALID_INPUT", "count must be between 1 and 100", 400)
    provider = str(payload.get("provider") or "coconala").strip().lower()
    if provider not in {"etsy", "coconala", "manual"}:
        return _api_error("INVALID_INPUT", "provider must be etsy, coconala, or manual", 400)
    locale = str(payload.get("lang") or "ja").strip().lower()
    if locale not in SUPPORTED_LANGS:
        return _api_error("INVALID_INPUT", "lang must be ja, en, es, or de", 400)
    product_type = str(payload.get("product_type") or "western_full").strip()
    if product_type not in {"western_full", "acg_bundle"}:
        return _api_error("UNSUPPORTED_PRODUCT", "product_type must be western_full or acg_bundle", 400)
    try:
        rows = pg_store.issue_personal_edition_codes(
            count=count, product_type=product_type, provider=provider,
            locale=locale, expiration_days=max(1, min(365, expiration_days)),
        )
    except Exception as exc:
        logger.exception("personal_edition_code_issue_failed provider=%s count=%s", provider, count)
        return _api_error("CODE_ISSUE_FAILED", _public_error_message(exc), 500)
    logger.info("personal_edition_codes_issued provider=%s product_type=%s count=%s", provider, product_type, count)
    return JSONResponse(jsonable_encoder({"ok": True, "codes": rows}))


@app.get("/admin/personal-edition/codes", response_class=HTMLResponse)
def admin_personal_edition_codes_get(request: Request):
    auth_error = _admin_basic_auth_error(request)
    if auth_error:
        return auth_error
    return _mark_no_store(templates.TemplateResponse(
        "admin_personal_edition_codes.html",
        {"request": request, "codes": [], "error": None, "form": {}},
    ))


@app.get("/admin/personal-edition/common-access-package.zip")
def admin_common_access_package(request: Request, lang: str = "en"):
    auth_error = _admin_basic_auth_error(request)
    if auth_error:
        return auth_error
    if lang not in SUPPORTED_LANGS:
        raise HTTPException(status_code=400, detail="unsupported language")
    redeem_url = f"{_public_base_url(request)}/redeem/acg-bundle?lang={lang}&provider=etsy"
    response = Response(
        content=build_common_access_package(redeem_url=redeem_url, lang=lang),
        media_type="application/zip",
    )
    response.headers["Content-Disposition"] = f'attachment; filename="{ETSY_PACKAGE_FILENAME}"'
    return _mark_no_store(response)


@app.post("/admin/personal-edition/code-pdf")
def admin_personal_edition_code_pdf(
    request: Request,
    code: str = Form(""),
    product_type: str = Form("western_full"),
    lang: str = Form("ja"),
):
    auth_error = _admin_basic_auth_error(request)
    if auth_error:
        return auth_error
    normalized = code.strip().upper()
    expected_prefix = "PE-ACG-" if product_type == "acg_bundle" else "PE-FULL-"
    if (product_type not in {"western_full", "acg_bundle"}
            or lang not in SUPPORTED_LANGS
            or not normalized.startswith(expected_prefix)
            or len(normalized) > 64):
        raise HTTPException(status_code=400, detail="invalid Personal Edition code")
    activation_url = f"{_public_base_url(request)}/personal-edition/activate?lang={lang}"
    pdf_bytes = build_personal_edition_code_pdf(
        code=normalized,
        activation_url=activation_url,
        product_type=product_type,
        lang=lang,
    )
    response = Response(content=pdf_bytes, media_type="application/pdf")
    response.headers["Content-Disposition"] = f'attachment; filename="{normalized}-access.pdf"'
    return _mark_no_store(response)


@app.post("/admin/personal-edition/code-pdfs.zip")
def admin_personal_edition_code_pdfs_zip(
    request: Request,
    codes: str = Form(""),
    product_type: str = Form("western_full"),
    lang: str = Form("ja"),
    provider: str = Form("manual"),
):
    auth_error = _admin_basic_auth_error(request)
    if auth_error:
        return auth_error
    if product_type not in {"western_full", "acg_bundle"} or lang not in SUPPORTED_LANGS:
        raise HTTPException(status_code=400, detail="invalid PDF bundle settings")
    expected_prefix = "PE-ACG-" if product_type == "acg_bundle" else "PE-FULL-"
    normalized_codes = [line.strip().upper() for line in codes.splitlines() if line.strip()]
    if not normalized_codes or len(normalized_codes) > 100:
        raise HTTPException(status_code=400, detail="1 to 100 codes are required")
    if any(not code.startswith(expected_prefix) or len(code) > 64 for code in normalized_codes):
        raise HTTPException(status_code=400, detail="invalid Personal Edition code")
    activation_url = f"{_public_base_url(request)}/personal-edition/activate?lang={lang}"

    def delivery_readme(*, is_acg: bool) -> str:
        copy = {
            "ja": ["PERSONAL EDITION　購入者さまへ", "「ACCESS-CODE.pdf」を開き、リンクを押すかQRコードを読み取ります。", "出生情報を入力します。引換コードはURLから自動入力されます。", "専用鑑定ページが発行され、Personal Edition ZIPもダウンロードされます。", "専用鑑定ページURLを保存してください。ページからZIPを再保存できます。", "ACGは、専用鑑定ページからオンラインでも、ダウンロードしたZIPからローカルでも使えます。"],
            "en": ["PERSONAL EDITION - START HERE", "Open ACCESS-CODE.pdf and select the link or scan the QR code.", "Enter your birth details. Your code is already filled in.", "A private chart page will be issued and your Personal Edition ZIP will download.", "Save the private chart page URL. You can download the ZIP again from that page.", "Your ACG Bundle works both online from the chart page and offline inside the downloaded ZIP."],
            "es": ["PERSONAL EDITION - EMPIEZA AQUÍ", "Abre ACCESS-CODE.pdf y pulsa el enlace o escanea el código QR.", "Introduce tus datos de nacimiento. El código ya estará rellenado.", "Se creará una página privada y se descargará tu ZIP de Personal Edition.", "Guarda la URL privada; desde ella podrás volver a descargar el ZIP.", "El ACG Bundle funciona online desde tu página y también dentro del ZIP descargado."],
            "de": ["PERSONAL EDITION – HIER STARTEN", "Öffne ACCESS-CODE.pdf und nutze den Link oder QR-Code.", "Gib deine Geburtsdaten ein. Der Code ist bereits vorausgefüllt.", "Deine private Horoskopseite wird erstellt und die Personal-Edition-ZIP heruntergeladen.", "Speichere die private URL; dort kannst du die ZIP erneut herunterladen.", "Das ACG Bundle funktioniert online über deine Seite und offline in der heruntergeladenen ZIP."],
        }[lang]
        steps = copy[1:5] + ([copy[5]] if is_acg else [])
        zip_note = {
            "ja": "ACG ZIPにはREADMEとSTART-ACG.htmlが入っています。" if is_acg else "FULL版ZIPには計算済みYAML、AI相談文、README、専用鑑定ページURLが入っています。",
            "en": "The ACG ZIP contains a README and START-ACG.html." if is_acg else "The FULL ZIP contains calculated YAML, an AI prompt, a README, and your private chart URL.",
            "es": "El ZIP de ACG contiene un README y START-ACG.html." if is_acg else "El ZIP FULL contiene el YAML calculado, un prompt para IA, un README y la URL privada de tu carta.",
            "de": "Die ACG-ZIP enthält eine README und START-ACG.html." if is_acg else "Die FULL-ZIP enthält berechnete YAML, eine KI-Anleitung, eine README und deine private Horoskop-URL.",
        }[lang]
        return copy[0] + "\n\n" + "\n".join(f"{index}. {line}" for index, line in enumerate(steps, 1)) + "\n\n" + zip_note + "\n"

    # A single issued code should download as the buyer-ready ZIP itself. An
    # outer/master ZIP is only necessary when one response contains packages
    # for multiple buyers.
    if len(normalized_codes) == 1:
        code = normalized_codes[0]
        pdf_bytes = build_personal_edition_code_pdf(
            code=code,
            activation_url=activation_url,
            product_type=product_type,
            lang=lang,
        )
        buyer_url = f"{activation_url}&code={quote(code)}"
        is_acg = product_type == "acg_bundle"
        buyer_readme = delivery_readme(is_acg=is_acg)
        buyer_buffer = io.BytesIO()
        with zipfile.ZipFile(buyer_buffer, "w", compression=zipfile.ZIP_DEFLATED) as buyer_zip:
            buyer_zip.writestr("ACCESS-CODE.pdf", pdf_bytes)
            buyer_zip.writestr(
                "README-FIRST.txt" if lang != "ja" else "はじめに_README.txt",
                buyer_readme.encode("utf-8-sig"),
            )
            buyer_zip.writestr(
                "ACTIVATION-URL.txt" if lang != "ja" else "引換ページ_URL.txt",
                (buyer_url + "\n").encode("utf-8-sig"),
            )
            buyer_zip.writestr(
                "OPEN-ACTIVATION-PAGE.url",
                ("[InternetShortcut]\r\nURL=" + buyer_url + "\r\n").encode("utf-8"),
            )
        response = Response(content=buyer_buffer.getvalue(), media_type="application/zip")
        response.headers["Content-Disposition"] = (
            f'attachment; filename="{code}_BUYER-DELIVERY.zip"'
        )
        return _mark_no_store(response)

    archive_buffer = io.BytesIO()
    with zipfile.ZipFile(archive_buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for index, code in enumerate(normalized_codes, 1):
            pdf_bytes = build_personal_edition_code_pdf(
                code=code,
                activation_url=activation_url,
                product_type=product_type,
                lang=lang,
            )
            buyer_url = f"{activation_url}&code={quote(code)}"
            is_acg = product_type == "acg_bundle"
            buyer_readme = delivery_readme(is_acg=is_acg)
            buyer_buffer = io.BytesIO()
            with zipfile.ZipFile(buyer_buffer, "w", compression=zipfile.ZIP_DEFLATED) as buyer_zip:
                buyer_zip.writestr("ACCESS-CODE.pdf", pdf_bytes)
                buyer_zip.writestr(
                    "README-FIRST.txt" if lang != "ja" else "はじめに_README.txt",
                    buyer_readme.encode("utf-8-sig"),
                )
                buyer_zip.writestr(
                    "ACTIVATION-URL.txt" if lang != "ja" else "引換ページ_URL.txt",
                    (buyer_url + "\n").encode("utf-8-sig"),
                )
                buyer_zip.writestr(
                    "OPEN-ACTIVATION-PAGE.url",
                    ("[InternetShortcut]\r\nURL=" + buyer_url + "\r\n").encode("utf-8"),
                )
            archive.writestr(f"{index:03d}_{code}_BUYER-DELIVERY.zip", buyer_buffer.getvalue())
        admin_readme = {
            "ja": "BUYER-DELIVERY ZIPは、1つにつき購入者1名分です。購入者には該当ZIPを1つだけ渡し、この一括ZIP全体は渡さないでください。\n",
            "en": "Each BUYER-DELIVERY ZIP is ready for one buyer. Send one ZIP only; never send this entire master ZIP.\n",
            "es": "Cada archivo BUYER-DELIVERY ZIP corresponde a una sola persona. Envía únicamente su ZIP y nunca compartas este ZIP maestro completo.\n",
            "de": "Jede BUYER-DELIVERY-ZIP ist für genau eine Person bestimmt. Sende nur die passende ZIP und niemals diese gesamte Master-ZIP.\n",
        }.get(lang, "Each BUYER-DELIVERY ZIP is ready for one buyer. Send one ZIP only; never send this entire master ZIP.\n")
        archive.writestr("ADMIN-README.txt", admin_readme.encode("utf-8-sig"))
    safe_provider = provider if provider in {"etsy", "coconala", "manual"} else "manual"
    response = Response(content=archive_buffer.getvalue(), media_type="application/zip")
    response.headers["Content-Disposition"] = (
        f'attachment; filename="personal-edition-{safe_provider}-{product_type}-buyer-packages.zip"'
    )
    return _mark_no_store(response)


@app.post("/admin/personal-edition/codes", response_class=HTMLResponse)
def admin_personal_edition_codes_post(
    request: Request,
    count: int = Form(1),
    provider: str = Form("coconala"),
    lang: str = Form(""),
    expiration_days: int = Form(30),
    product_type: str = Form("western_full"),
    marketplace_order_id: str = Form(""),
    buyer_note: str = Form(""),
):
    auth_error = _admin_basic_auth_error(request)
    if auth_error:
        return auth_error
    if not lang:
        lang = "en" if provider == "etsy" else "ja"
    form = {"count": count, "provider": provider, "lang": lang, "expiration_days": expiration_days,
            "product_type": product_type, "marketplace_order_id": marketplace_order_id,
            "buyer_note": buyer_note}
    if not 1 <= count <= 100:
        error = "発行件数は1〜100件で指定してください。"
        codes = []
    elif (provider not in {"etsy", "coconala", "manual"} or lang not in SUPPORTED_LANGS
          or product_type not in {"western_full", "acg_bundle"}):
        error = "販売先または言語が正しくありません。"
        codes = []
    else:
        try:
            codes = pg_store.issue_personal_edition_codes(
                count=count, product_type=product_type, provider=provider, locale=lang,
                expiration_days=max(1, min(365, expiration_days)),
                marketplace_order_id=marketplace_order_id.strip() or None,
                buyer_note=buyer_note.strip() or None,
            )
            activation_url = f"{_public_base_url(request)}/personal-edition/activate?lang={lang}"
            for item in codes:
                code = str(item["code"])
                prefilled_url = f"{activation_url}&code={quote(code)}"
                item["activation_url"] = activation_url
                item["prefilled_url"] = prefilled_url
                item["english_message"] = (
                    "Thank you for your purchase! 😊\n\n"
                    f"Your personal activation code is:\n\n{code}\n\n"
                    f"Activate your Personal Edition here:\n\n{prefilled_url}\n\n"
                    "Enter your birth details to generate your personalized astrology package, including:\n\n"
                    "• Personalized Birth Chart\n"
                    "• Astrocartography (ACG)\n"
                    "• AI-ready YAML Data\n"
                    "• Interactive Chart Page\n"
                    "• Local Application Package\n\n"
                    "Important\n\n"
                    "Astrocartography requires an accurate birth time.\n\n"
                    "Please make sure your birth date, exact birth time, and birthplace are correct before activation.\n\n"
                    "Your activation code is intended for your personal purchase and can be used only once after successful activation.\n\n"
                    "If you have any questions or experience any technical issues, please contact me through Etsy Messages.\n\n"
                    "Thank you, and enjoy exploring your chart! ✨"
                )
                item["japanese_message"] = (
                    "ご購入ありがとうございます。\n\n"
                    f"お客様専用のアクティベーションコード：\n{code}\n\n"
                    f"コード入力済みページ：\n{prefilled_url}\n\n"
                    "出生情報を入力して、専用の鑑定ページとダウンロードパッケージを作成してください。\n"
                    "アストロカートグラフィには正確な出生時刻が必要です。"
                )
            error = None
            logger.info("personal_edition_codes_issued_from_admin provider=%s count=%s", provider, count)
        except Exception as exc:
            logger.exception("personal_edition_admin_issue_failed")
            codes = []
            error = _public_error_message(exc, fallback="コード発行に失敗しました。DB設定を確認してください。")
    return _mark_no_store(templates.TemplateResponse(
        "admin_personal_edition_codes.html",
        {"request": request, "codes": codes, "error": error, "form": form},
        status_code=500 if error and not codes else 200,
    ))


def _cleanup_grace_days(payload: dict[str, object]) -> int:
    value = payload.get("grace_days", 0)
    try:
        return max(0, min(365, int(value or 0)))
    except (TypeError, ValueError):
        raise ValueError("grace_days must be an integer between 0 and 365")


@app.post("/internal/charts/expired/summary")
def internal_expired_charts_summary(request: Request, payload: dict[str, object] = Body(default={})):
    error = _admin_access_error(request)
    if error:
        return error
    try:
        grace_days = _cleanup_grace_days(payload)
        summary = pg_store.expired_charts_summary(grace_days=grace_days)
    except ValueError as exc:
        return _api_error("INVALID_INPUT", str(exc), 400)
    except Exception as exc:
        return _api_error("EXPIRED_CHARTS_SUMMARY_FAILED", str(exc), 500)
    return JSONResponse(jsonable_encoder({"ok": True, "grace_days": grace_days, **summary}))


@app.post("/internal/charts/expired/cleanup")
def internal_cleanup_expired_charts(request: Request, payload: dict[str, object] = Body(default={})):
    error = _admin_access_error(request)
    if error:
        return error
    if str(payload.get("confirm") or "").strip() != "DELETE_EXPIRED_CHARTS":
        return _api_error("CONFIRMATION_REQUIRED", "confirm must be DELETE_EXPIRED_CHARTS", 400)
    try:
        grace_days = _cleanup_grace_days(payload)
        before = pg_store.expired_charts_summary(grace_days=grace_days)
        result = pg_store.delete_expired_charts(grace_days=grace_days)
        after = pg_store.expired_charts_summary(grace_days=grace_days)
    except ValueError as exc:
        return _api_error("INVALID_INPUT", str(exc), 400)
    except Exception as exc:
        return _api_error("EXPIRED_CHARTS_CLEANUP_FAILED", str(exc), 500)
    return JSONResponse(
        jsonable_encoder(
            {
                "ok": True,
                "grace_days": grace_days,
                "before": before,
                **result,
                "after": after,
            }
        )
    )


# Google Front End は `/healthz` を予約パスとして横取りし、コンテナへ転送しない。
# Cloud Run の外部URL（run.app・独自ドメインとも）では、アプリに届く前に
# Google の 404 HTML が返るため、外部からの死活監視には使えない。
# 遮断されるのは完全一致の /healthz だけなので、外部監視用に /health を用意する。
# （/healthz 自体はコンテナに直接届く経路のために残す。なお Cloud Run の
#  起動プローブは tcpSocket:8080 を使っており、このパスには依存していない）
@app.get("/health")
@app.get("/healthz")
def healthz():
    return {"ok": True, "service": "nanami-products"}


# ─── ACG（アストロカートグラフィ） ─────────────────────────────


def _personal_acg_app_chart(token: str) -> dict:
    chart = _load_chart_or_404(token, include_svgs=False)
    options = chart.get("options") or {}
    if not (options.get("personal_edition") and options.get("acg_enabled")):
        raise HTTPException(status_code=404, detail="Personal ACG app is unavailable")
    return chart


def _personal_acg_pwa_html(*, html: str, token: str, lang: str) -> str:
    token_path = quote(token, safe="")
    identity = hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]
    app_path = f"/chart/{token_path}/acg-app/"
    manifest_url = f"{app_path}manifest.webmanifest?lang={lang}"
    sw_url = f"{app_path}sw.js?lang={lang}&v={ASSET_VERSION}"
    pwa_copy = {
        "ja": ("ホーム画面に追加", "アプリとして起動中", "Safariの共有ボタンを押し、「ホーム画面に追加」を選んでください。", "ブラウザのメニューから「ホーム画面に追加」または「アプリをインストール」を選んでください。"),
        "en": ("Install app", "Running as an app", "Tap Safari's Share button, then choose Add to Home Screen.", "Open your browser menu and choose Add to Home Screen or Install app."),
        "es": ("Añadir a inicio", "Ejecutándose como aplicación", "Pulsa Compartir en Safari y elige Añadir a pantalla de inicio.", "Abre el menú del navegador y elige Añadir a pantalla de inicio o Instalar aplicación."),
        "de": ("App installieren", "Als App geöffnet", "Tippe in Safari auf Teilen und dann auf Zum Home-Bildschirm.", "Öffne das Browsermenü und wähle Zum Home-Bildschirm oder App installieren."),
    }[lang]
    install_label, installed_label, ios_help, browser_help = pwa_copy
    head = f"""
  <link rel="manifest" href="{manifest_url}">
  <meta name="theme-color" content="#0a1128">
  <meta name="apple-mobile-web-app-capable" content="yes">
  <meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
  <meta name="apple-mobile-web-app-title" content="My ACG">
  <link rel="apple-touch-icon" href="/static/nanami-products-logo.png">
  <style>
    .pwa-install{{margin-left:auto;padding:7px 11px;border-radius:999px;background:var(--gold);color:var(--base);font-size:.74rem;font-weight:700}}
    .pwa-install[hidden]{{display:none}}
    @media(display-mode:standalone){{.pwa-install{{background:transparent;color:var(--dim);border-color:var(--gold-soft);pointer-events:none}}}}
    @media print{{.pwa-install{{display:none!important}}}}
  </style>
"""
    control = f'<button class="pwa-install" id="pwa-install" type="button">{install_label}</button>'
    script = f"""
<script>
(function(){{
  'use strict';
  var installButton=document.getElementById('pwa-install');
  var deferredPrompt=null;
  var standalone=window.matchMedia('(display-mode: standalone)').matches||window.navigator.standalone===true;
  if(standalone){{installButton.textContent={json.dumps(installed_label, ensure_ascii=False)};}}
  window.addEventListener('beforeinstallprompt',function(event){{
    event.preventDefault();deferredPrompt=event;installButton.hidden=false;
  }});
  installButton.addEventListener('click',function(){{
    if(standalone)return;
    if(deferredPrompt){{deferredPrompt.prompt();deferredPrompt.userChoice.finally(function(){{deferredPrompt=null;}});return;}}
    var ios=/iPad|iPhone|iPod/.test(navigator.userAgent)||(navigator.platform==='MacIntel'&&navigator.maxTouchPoints>1);
    window.alert(ios?{json.dumps(ios_help, ensure_ascii=False)}:{json.dumps(browser_help, ensure_ascii=False)});
  }});
  if('serviceWorker' in navigator){{
    window.addEventListener('load',function(){{navigator.serviceWorker.register({json.dumps(sw_url)},{{scope:{json.dumps(app_path)}}}).catch(function(){{}});}});
  }}
}})();
</script>
"""
    html = html.replace(
        "'nanami-personal-acg-places-v1'",
        json.dumps(f"nanami-personal-acg-places-{identity}"),
        1,
    )
    html = html.replace("</head>", head + "</head>", 1)
    html = html.replace("</header>", control + "</header>", 1)
    return html.replace("</body>", script + "</body>", 1)


@app.get("/chart/{token}/acg-app/", response_class=HTMLResponse)
def personal_acg_app(request: Request, token: str):
    """Installable, self-contained ACG companion for Personal Edition buyers."""
    chart = _personal_acg_app_chart(token)
    lang = _resolve_lang(request)
    token_path = quote(token, safe="")
    chart_url = f"{_public_base_url(request)}/chart/{token_path}?lang={lang}"
    html = build_personal_acg_html(yaml_text=chart["yaml_text"], chart_url=chart_url, lang=lang)
    html = _personal_acg_pwa_html(html=html, token=token, lang=lang)
    response = HTMLResponse(html)
    response.headers["Cache-Control"] = "private, no-store, max-age=0"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@app.get("/chart/{token}/acg-app/manifest.webmanifest")
def personal_acg_manifest(request: Request, token: str):
    _personal_acg_app_chart(token)
    lang = _resolve_lang(request)
    token_path = quote(token, safe="")
    app_path = f"/chart/{token_path}/acg-app/"
    identity = hashlib.sha256(token.encode("utf-8")).hexdigest()[:20]
    manifest = {
        "id": f"/personal-acg-{identity}",
        "name": {"ja": "わたしのアストロカートグラフィ", "en": "My Personal Astrocartography", "es": "Mi astrocartografía personal", "de": "Meine persönliche Astrokartografie"}[lang],
        "short_name": "My ACG",
        "description": {
            "ja": "あなたの天空線で最大3都市を比較できるパーソナルACGアプリです。",
            "en": "Compare up to three places with your personal astrocartography lines.",
            "es": "Compara hasta tres lugares con tus líneas personales de astrocartografía.",
            "de": "Vergleiche bis zu drei Orte mit deinen persönlichen Astrokartografie-Linien.",
        }[lang],
        "start_url": f"{app_path}?lang={lang}&source=homescreen",
        "scope": app_path,
        "display": "standalone",
        "background_color": "#0a1128",
        "theme_color": "#0a1128",
        "orientation": "any",
        "icons": [
            {
                "src": "/static/nanami-products-logo.png",
                "sizes": "512x512",
                "type": "image/png",
                "purpose": "any",
            }
        ],
    }
    response = Response(
        json.dumps(manifest, ensure_ascii=False, separators=(",", ":")),
        media_type="application/manifest+json",
    )
    response.headers["Cache-Control"] = "private, no-store, max-age=0"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return response


@app.get("/chart/{token}/acg-app/sw.js", response_class=PlainTextResponse)
def personal_acg_service_worker(request: Request, token: str):
    _personal_acg_app_chart(token)
    lang = _resolve_lang(request)
    token_path = quote(token, safe="")
    app_path = f"/chart/{token_path}/acg-app/"
    app_url = f"{app_path}?lang={lang}&source=homescreen"
    identity = hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]
    cache_name = f"nanami-personal-acg-{identity}-{ASSET_VERSION}"
    script = f"""
'use strict';
const CACHE_NAME={json.dumps(cache_name)};
const CACHE_PREFIX={json.dumps(f'nanami-personal-acg-{identity}-')};
const APP_URL={json.dumps(app_url)};
const APP_PATH={json.dumps(app_path)};
self.addEventListener('install',event=>{{
  event.waitUntil(fetch(APP_URL,{{cache:'reload',credentials:'same-origin'}}).then(response=>{{
    if(!response.ok)throw new Error('app preload failed');
    return caches.open(CACHE_NAME).then(cache=>cache.put(APP_URL,response));
  }}).then(()=>self.skipWaiting()));
}});
self.addEventListener('activate',event=>{{
  event.waitUntil(caches.keys().then(keys=>Promise.all(keys.filter(key=>key.startsWith(CACHE_PREFIX)&&key!==CACHE_NAME).map(key=>caches.delete(key)))).then(()=>self.clients.claim()));
}});
self.addEventListener('fetch',event=>{{
  if(event.request.method!=='GET')return;
  const url=new URL(event.request.url);
  if(event.request.mode==='navigate'&&url.pathname.startsWith(APP_PATH)){{
    event.respondWith(fetch(event.request).then(response=>{{
      if(response.ok)caches.open(CACHE_NAME).then(cache=>cache.put(APP_URL,response.clone()));
      return response;
    }}).catch(()=>caches.match(APP_URL)));
    return;
  }}
}});
""".strip()
    response = PlainTextResponse(script, media_type="application/javascript")
    response.headers["Cache-Control"] = "no-cache"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return response


@app.get("/acg", response_class=HTMLResponse)
def acg_map_page(request: Request):
    """ACG sky-line map, localized for all supported buyer languages."""
    lang = _resolve_lang(request)
    response = templates.TemplateResponse(
        "acg_map.html",
        {
            "request": request,
            "lang": lang,
            "lang_urls": _lang_urls(request),
            "acg_ui": get_acg_ui(lang),
            "public_base_url": _public_base_url(request),
            "demo_mode": request.query_params.get("demo") == "neko",
        },
    )
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return response


NEKO_DEMO_YAML_PATH = Path(__file__).resolve().parent / "data" / "demo" / "chief_editor_neko.yaml"
NEKO_DEMO_PLANNER_START = datetime(2026, 8, 1, tzinfo=timezone.utc)
NEKO_DEMO_PLANNER_END = date(2027, 7, 31)
NEKO_DEMO_PAGE_URL = "https://chart.nanami-astro.com/demo/neko"
NEKO_DEMO_AI_URL = "https://chart.nanami-astro.com/demo/neko/planner-ai"
_neko_demo_planner_cache: dict[str, bytes] = {}
_neko_demo_planner_lock = threading.Lock()
_neko_demo_personal_zip_cache: dict[str, bytes] = {}
_neko_demo_personal_zip_lock = threading.Lock()


def _neko_demo_yaml() -> str:
    """Return the bundled sample without exposing it through a download route."""
    try:
        return NEKO_DEMO_YAML_PATH.read_text(encoding="utf-8")
    except OSError as exc:
        logger.exception("neko_demo_yaml_unavailable")
        raise HTTPException(status_code=503, detail="Demo data is unavailable") from exc


@app.get("/demo/neko", response_class=HTMLResponse)
def neko_demo_page(request: Request):
    from config import (
        NEKO_SHOP_URL_DE,
        NEKO_SHOP_URL_EN,
        NEKO_SHOP_URL_ES,
        NEKO_SHOP_URL_JA,
    )

    requested_lang = request.query_params.get("lang", "").strip().lower()
    lang = requested_lang if requested_lang in SUPPORTED_LANGS else "en"
    shop_url = {
        "ja": NEKO_SHOP_URL_JA,
        "en": NEKO_SHOP_URL_EN,
        "es": NEKO_SHOP_URL_ES,
        "de": NEKO_SHOP_URL_DE,
    }[lang]
    page_url = f"{_public_base_url(request)}/demo/neko?lang={lang}"
    og_image_url = f"{_public_base_url(request)}/static/ogp_acg_{lang}.jpg"
    if lang == "ja":
        og_image_url = f"{_public_base_url(request)}/static/ogp_acg.jpg"
    response = templates.TemplateResponse(
        "neko_demo.html",
        {
            "request": request,
            "shop_url": shop_url,
            "page_url": page_url,
            "og_image_url": og_image_url,
            "lang": lang,
            "lang_urls": _lang_urls(request),
            "ui": get_neko_demo_ui(lang),
        },
    )
    response.headers["Cache-Control"] = "public, max-age=300"
    return response


def _neko_demo_personal_zip(lang: str) -> bytes:
    cached = _neko_demo_personal_zip_cache.get(lang)
    if cached is not None:
        return cached
    with _neko_demo_personal_zip_lock:
        cached = _neko_demo_personal_zip_cache.get(lang)
        if cached is not None:
            return cached
        safe_lang = lang if lang in SUPPORTED_LANGS else "en"
        chart_url = f"{NEKO_DEMO_PAGE_URL}?lang={safe_lang}"
        cached = build_personalized_zip(
            yaml_text=_neko_demo_yaml(),
            lang=lang,
            include_acg=True,
            chart_url=chart_url,
        )
        _neko_demo_personal_zip_cache[lang] = cached
        return cached


@app.get("/demo/neko/personal-edition.zip")
def neko_demo_personal_zip(request: Request):
    lang = _resolve_lang(request)
    try:
        zip_bytes = _neko_demo_personal_zip(lang)
    except Exception as exc:
        logger.exception("neko_demo_personal_zip_generation_failed lang=%s", lang)
        raise HTTPException(status_code=503, detail="Demo ZIP is unavailable") from exc
    filename = f"Chief-Editor-Neko-Personal-Edition-ACG-Sample-{lang.upper()}.zip"
    response = Response(content=zip_bytes, media_type="application/zip")
    response.headers["Content-Disposition"] = f'attachment; filename="{filename}"'
    response.headers["Cache-Control"] = "public, max-age=86400"
    return response


def _neko_demo_planner_pdf(lang: str) -> bytes:
    cached = _neko_demo_planner_cache.get(lang)
    if cached is not None:
        return cached
    with _neko_demo_planner_lock:
        cached = _neko_demo_planner_cache.get(lang)
        if cached is not None:
            return cached
        planner_yaml = build_planner_yaml_from_natal_yaml(
            chart_yaml=_neko_demo_yaml(),
            lang=lang,
            months=12,
            transit_start_date=NEKO_DEMO_PLANNER_START,
        )
        cached = build_planner_pdf_from_yaml(
            yaml_text=planner_yaml,
            lang=lang,
            months=12,
            chart_url=NEKO_DEMO_AI_URL + f"?lang={lang}",
        )
        _neko_demo_planner_cache[lang] = cached
        return cached


@app.get("/demo/neko/planner.pdf")
def neko_demo_planner_pdf(request: Request):
    lang = _resolve_lang(request)
    try:
        pdf_bytes = _neko_demo_planner_pdf(lang)
    except Exception as exc:
        logger.exception("neko_demo_planner_generation_failed lang=%s", lang)
        raise HTTPException(status_code=503, detail="Demo planner is unavailable") from exc
    filename = f"Chief-Editor-Neko-Planner-{lang.upper()}.pdf"
    response = Response(content=pdf_bytes, media_type="application/pdf")
    disposition = "attachment" if request.query_params.get("download") == "1" else "inline"
    response.headers["Content-Disposition"] = f'{disposition}; filename="{filename}"'
    response.headers["Cache-Control"] = "public, max-age=86400"
    return response


@app.get("/demo/neko/planner-ai", response_class=HTMLResponse)
def neko_demo_planner_ai(request: Request, date: str):
    lang = _resolve_lang(request)
    ui = get_planner_ai_ui(lang)
    try:
        target_date = datetime.strptime(date, "%Y-%m-%d").date()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=ui["invalid_date"]) from exc
    if target_date < NEKO_DEMO_PLANNER_START.date() or target_date > NEKO_DEMO_PLANNER_END:
        raise HTTPException(status_code=400, detail=ui["outside_range"])
    try:
        prompt_text = build_daily_ai_prompt(
            chart_yaml=_neko_demo_yaml(), target_date=target_date, lang=lang)
    except Exception as exc:
        logger.exception("neko_demo_daily_ai_prompt_failed lang=%s date=%s", lang, date)
        raise HTTPException(status_code=503, detail=ui["unavailable"]) from exc
    response = templates.TemplateResponse(
        "planner_ai_day.html",
        {
            "request": request,
            "lang": lang,
            "target_date": date,
            "prompt_text": prompt_text,
            "ui": ui,
        },
    )
    response.headers["Cache-Control"] = "public, max-age=86400"
    return response


@app.get("/demo/neko/horoscope.svg")
def neko_demo_horoscope_svg():
    # The demo is a storefront preview, so use the fully composed chart rather
    # than the compact API thumbnail. This includes the finished background,
    # title, metadata, degree ticks, border, and footer treatment.
    svg = optimize_svg(build_horoscope_svg_from_yaml(_neko_demo_yaml(), compact=False, honorific=False))
    if not svg:
        raise HTTPException(status_code=404, detail="Sample chart is unavailable")
    response = Response(content=svg, media_type="image/svg+xml; charset=utf-8")
    response.headers["Cache-Control"] = "public, max-age=86400"
    return response


@app.get("/acg/globe-demo", response_class=HTMLResponse)
def acg_globe_demo_page(request: Request):
    """ACG 3D地球儀デモ（仕組み理解用）。"""
    lang = _resolve_lang(request)
    return templates.TemplateResponse(
        "acg_globe_demo.html",
        {
            "request": request,
            "lang": lang,
            "lang_urls": _lang_urls(request),
            "globe_ui": get_globe_ui(lang),
        },
    )


# ─── Astro Earth（3Dアストロカートグラフィ地球儀ビューア） ──────────────
# 3D用JS/CSS（Three.js）はこの astro_earth.html にだけ読み込む。
# ACGラインは既存 /api/acg/personal を流用し、クリック地点の洞察のみ下記APIで返す。

@app.get("/astro-earth", response_class=HTMLResponse)
def astro_earth_page(request: Request):
    return templates.TemplateResponse("astro_earth.html", {"request": request})


# ─── Transit Flight（トランジットを3D飛行で体験するプロトタイプ） ─────────
# Three.js は transit_flight.html にだけ CDN 読み込み。固定サンプルJSONを
# /static/transit-flight/sample-data.json から取得。YAML は下記 API で変換。

@app.get("/transit-flight", response_class=HTMLResponse)
def transit_flight_page(request: Request):
    return templates.TemplateResponse("transit_flight.html", {"request": request})


# ─── House Tour（出生図12ハウスを3D空間で歩くデモ） ─────────────────
# 固定サンプルJSONのみ。鑑定・注文・YAML生成とは独立。Three.js はこのページだけ。
# 入口: /birth-chart-museum → 抽象版 /house-tour · 建築版 /house-tour-architecture

@app.get("/birth-chart-museum", response_class=HTMLResponse)
def birth_chart_museum_entrance(request: Request):
    """Birth Chart Museum 入口。抽象版と建築版を選ぶポータル。"""
    return templates.TemplateResponse(
        "birth_chart_museum.html", {"request": request}
    )


def _museum_demo_context(request: Request) -> dict:
    """無料デモ共通コンテキスト。サンプル出生図固定・YAML読込なし・英語デフォルト。"""
    return {
        "request": request,
        "demo": True,
        "demo_default_lang": "en",
    }


def _validate_exact_birth_time(value: str, lang: str = "ja") -> None:
    """Validate only values the existing YAML calculation cannot consume.

    Keep the historical acceptance of one-digit hours/minutes and additional
    colon-separated fields because the calculation has always used the first
    two components.
    """
    try:
        parts = value.strip().split(":")
        hour, minute = int(parts[0]), int(parts[1])
    except (IndexError, TypeError, ValueError) as exc:
        raise ValueError(buyer_error(lang, "exact_time_invalid")) from exc
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(buyer_error(lang, "exact_time_invalid"))


@app.get("/birth-chart-museum/demo", response_class=HTMLResponse)
def birth_chart_museum_demo(request: Request):
    """無料デモ（抽象版）。URLを開けばサンプル出生図で即体験できる。

    海外向けはこのままEnglishデフォルト、日本向けは ?lang=ja を配布する。
    """
    return templates.TemplateResponse("house_tour.html", _museum_demo_context(request))


@app.get("/birth-chart-museum/demo/architecture", response_class=HTMLResponse)
def birth_chart_museum_demo_architecture(request: Request):
    """無料デモ（建築版）。デモ内の版切替リンクから遷移する。"""
    return templates.TemplateResponse(
        "house_tour_architecture.html", _museum_demo_context(request)
    )


@app.get("/house-tour", response_class=HTMLResponse)
def house_tour_page(request: Request):
    """ホロスコープ・ハウスツアー 3D デモ（抽象ミュージアム版・本線）。"""
    return templates.TemplateResponse("house_tour.html", {"request": request})


@app.get("/house-tour-architecture", response_class=HTMLResponse)
def house_tour_architecture_page(request: Request):
    """建築寄りミュージアム試作。抽象版 /house-tour は上書きしない。"""
    return templates.TemplateResponse(
        "house_tour_architecture.html", {"request": request}
    )


@app.get("/dream-sky", response_class=HTMLResponse)
def dream_sky_page(request: Request):
    """Dream Sky v0 — Birth Sky 系の象徴空間。YAML はクライアントのみ。"""
    from fastapi.responses import FileResponse

    path = Path(__file__).resolve().parent / "static" / "dream-sky" / "index.html"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="dream-sky not found")
    return FileResponse(path, media_type="text/html; charset=utf-8")


def _transit_flight_max_events(payload: dict) -> int:
    max_events = payload.get("max_events", 10)
    try:
        max_events_i = int(max_events)
    except (TypeError, ValueError):
        max_events_i = 10
    return max(3, min(max_events_i, 16))


@app.post("/api/transit-flight/from-yaml")
async def transit_flight_from_yaml(request: Request):
    """western 31日トランジット YAML → Transit Flight 用 JSON。

    ステートレス（保存しない）。本文はログに出さない。
    yaml_text または chart_url / url / chart_id のいずれかを受け付ける。
    """
    from services.transit_flight_data import (
        TransitFlightDataError,
        build_flight_data_from_chart_ref,
        build_flight_data_from_yaml,
    )

    try:
        payload = await request.json()
    except Exception:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}

    max_events_i = _transit_flight_max_events(payload)
    yaml_text = payload.get("yaml_text")
    chart_ref = (
        payload.get("chart_url")
        or payload.get("url")
        or payload.get("yaml_url")
        or payload.get("chart_id")
        or payload.get("load")
    )

    try:
        if isinstance(yaml_text, str) and yaml_text.strip():
            data = build_flight_data_from_yaml(yaml_text, max_events=max_events_i)
        elif isinstance(chart_ref, str) and chart_ref.strip():
            data = build_flight_data_from_chart_ref(chart_ref.strip(), max_events=max_events_i)
        else:
            return JSONResponse(
                {
                    "ok": False,
                    "error": "YAMLテキスト、または Chart URL / chart_id を指定してください。",
                },
                status_code=400,
            )
    except TransitFlightDataError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=422)
    except Exception:
        logging.getLogger("nanami.chart").exception("transit_flight_from_yaml_failed")
        return JSONResponse(
            {"ok": False, "error": "YAMLの変換中にエラーが発生しました。"},
            status_code=500,
        )

    return _mark_no_store(JSONResponse({"ok": True, "data": data}))


@app.get("/api/transit-flight/from-url")
def transit_flight_from_url(
    url: str = "",
    chart_url: str = "",
    chart_id: str = "",
    load: str = "",
    max_events: int = 10,
):
    """Chart URL / token から飛行用 JSON を返す（GET・ディープリンク用）。

    例:
      /api/transit-flight/from-url?chart_url=https://chart.nanami-astro.com/chart/{id}
      /api/transit-flight/from-url?load=/chart/{id}.yaml
      /api/transit-flight/from-url?chart_id={id}
    """
    from services.transit_flight_data import TransitFlightDataError, build_flight_data_from_chart_ref

    ref = (chart_url or url or load or chart_id or "").strip()
    if not ref:
        return JSONResponse(
            {"ok": False, "error": "chart_url / url / load / chart_id のいずれかを指定してください。"},
            status_code=400,
        )
    try:
        max_events_i = int(max_events)
    except (TypeError, ValueError):
        max_events_i = 10
    max_events_i = max(3, min(max_events_i, 16))

    try:
        data = build_flight_data_from_chart_ref(ref, max_events=max_events_i)
    except TransitFlightDataError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=422)
    except Exception:
        logging.getLogger("nanami.chart").exception("transit_flight_from_url_failed")
        return JSONResponse(
            {"ok": False, "error": "Chart URL の読み込みに失敗しました。"},
            status_code=500,
        )
    return _mark_no_store(JSONResponse({"ok": True, "data": data}))


@app.get("/api/geocode")
def api_geocode(request: Request, q: str = ""):
    """地名検索（source=manual_search）。結果は内部共通形式の配列で返す。

    プロバイダ（MVP: Nominatim）は services/geocoding_service に分離。
    """
    from services.geocoding_service import GeocodingError, search

    lang = _resolve_lang(request)
    messages = {
        "ja": ("検索する地名を入力してください。", "地名をもう少し具体的に入力してください（2文字以上）。", "地名の検索に失敗しました。時間をおいて再試行してください。", "地点が見つかりませんでした。"),
        "en": ("Enter a place name to search.", "Please enter a more specific place name (at least 2 characters).", "The place search failed. Please try again later.", "No matching place was found."),
        "es": ("Introduce un lugar para buscar.", "Introduce un lugar más específico (al menos 2 caracteres).", "La búsqueda del lugar ha fallado. Inténtalo de nuevo más tarde.", "No se encontró ningún lugar."),
        "de": ("Gib einen Ortsnamen für die Suche ein.", "Gib einen genaueren Ortsnamen ein (mindestens 2 Zeichen).", "Die Ortssuche ist fehlgeschlagen. Bitte versuche es später erneut.", "Es wurde kein passender Ort gefunden."),
    }[lang]
    query = (q or "").strip()
    if not query:
        return JSONResponse({"results": [], "error": messages[0]}, status_code=400)
    if len(query) < 2:
        return JSONResponse({"results": [], "error": messages[1]}, status_code=400)

    try:
        results = search(query, lang=lang)
    except GeocodingError:
        return JSONResponse(
            {"results": [], "error": messages[2]},
            status_code=502,
        )
    if not results:
        return _mark_no_store(JSONResponse({"results": [], "error": messages[3]}))
    return _mark_no_store(JSONResponse({"results": results}))


@app.post("/api/astro-earth/point")
async def astro_earth_point(request: Request):
    """出生YAML＋緯度経度から、近いACGライン・リロケーション概要・AI用YAMLを返す。

    ステートレス（保存しない・本文をログに出さない）。ACGライン全体は
    /api/acg/personal を使う想定で、ここは1地点の洞察に絞る。
    """
    from services.acg_api import AcgInputError, AcgYamlFormatError
    from services.astro_earth.earth_service import build_point_insight

    try:
        payload = await request.json()
    except Exception:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}

    yaml_text = payload.get("yaml_text")
    if not isinstance(yaml_text, str) or not yaml_text.strip():
        return JSONResponse({"ok": False, "error": "出生YAMLを貼り付けてください。"}, status_code=400)

    try:
        result = build_point_insight(
            natal_yaml_text=yaml_text,
            latitude=payload.get("lat"),
            longitude=payload.get("lon"),
            location_name=str(payload.get("location_name") or ""),
            source=str(payload.get("source") or "globe_click"),
        )
    except AcgYamlFormatError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=422)
    except (AcgInputError, ValueError) as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)

    return _mark_no_store(JSONResponse({"ok": True, **result}))


def _acg_input_error_response(exc: Exception | str, *, lang: str, status_code: int) -> JSONResponse:
    original = str(exc)
    code, message = localize_acg_error(original, lang)
    if lang == "ja":
        message = original
    return JSONResponse(
        {"ok": False, "error_code": code, "error": message},
        status_code=status_code,
    )


@app.get("/api/acg/mundane")
def acg_mundane(request: Request, date: str = ""):
    """指定日のマンデン ACG 線 GeoJSON。認証なし・日付単位で全ユーザー共通。

    計算基準時刻は当該日 03:00 UTC 固定（= 日本時間の正午時点の空）。
    """
    from services.acg_api import AcgInputError, mundane_geojson

    target = date.strip() if date else datetime.now(timezone.utc).date().isoformat()
    try:
        geojson = mundane_geojson(target)
    except AcgInputError as exc:
        return _acg_input_error_response(
            exc, lang=_resolve_lang(request), status_code=400
        )
    return JSONResponse(
        geojson,
        headers={"Cache-Control": "public, max-age=86400"},
    )


@app.post("/api/acg/personal")
async def acg_personal(request: Request):
    """貼り付け YAML からパーソナル ACG 線 GeoJSON を返す。

    ステートレス: 貼り付け内容はサーバーに保存せず、ログにも本文を出さない。
    """
    from services.acg_api import (
        MAX_YAML_BYTES,
        AcgInputError,
        AcgYamlFormatError,
        personal_geojson,
    )

    body = await request.body()
    lang = _resolve_lang(request)
    if len(body) > MAX_YAML_BYTES:
        return _acg_input_error_response(
            "YAMLテキストが大きすぎます（上限256KB）。",
            lang=lang,
            status_code=413,
        )

    yaml_text = body.decode("utf-8", errors="replace")
    # 仕様は JSON ボディ {"yaml_text": "..."}。生テキスト貼り付けも受け付ける
    content_type = (request.headers.get("content-type") or "").lower()
    if "application/json" in content_type:
        try:
            parsed = json.loads(yaml_text)
            if isinstance(parsed, dict) and isinstance(parsed.get("yaml_text"), str):
                yaml_text = parsed["yaml_text"]
        except json.JSONDecodeError:
            pass

    try:
        geojson = personal_geojson(yaml_text)
    except AcgYamlFormatError as exc:
        return _acg_input_error_response(exc, lang=lang, status_code=422)
    except AcgInputError as exc:
        return _acg_input_error_response(exc, lang=lang, status_code=400)
    return _mark_no_store(JSONResponse(geojson))


# ─── 計算結果API ────────────────────────────────────────────────


@app.get("/api/acg/demo/neko")
def acg_neko_demo():
    """Fixed ACG sample. The source YAML is intentionally never returned."""
    from services.acg_api import AcgInputError, AcgYamlFormatError, personal_geojson

    try:
        geojson = personal_geojson(_neko_demo_yaml())
    except (AcgYamlFormatError, AcgInputError) as exc:
        logger.exception("neko_demo_acg_failed")
        raise HTTPException(status_code=503, detail="Demo ACG is unavailable") from exc
    response = JSONResponse(geojson)
    response.headers["Cache-Control"] = "public, max-age=86400"
    return response


def _api_error(code: str, message: str, status_code: int) -> JSONResponse:
    return JSONResponse(
        {"ok": False, "error": {"code": code, "message": message}},
        status_code=status_code,
    )


def _api_rate_limits(endpoint: str) -> list[tuple[str, int, int, str | None]]:
    limits: list[tuple[str, int, int, str | None]] = [
        (
            "per_minute",
            API_RATE_LIMIT_WINDOWS["minute"],
            _env_int("API_RATE_LIMIT_PER_MINUTE", 10),
            None,
        ),
        (
            "per_day",
            API_RATE_LIMIT_WINDOWS["day"],
            _env_int("API_RATE_LIMIT_PER_DAY", 200),
            None,
        ),
    ]
    if endpoint == "combined":
        limits.extend(
            [
                (
                    "combined_per_minute",
                    API_RATE_LIMIT_WINDOWS["minute"],
                    _env_int("API_RATE_LIMIT_COMBINED_PER_MINUTE", 3),
                    "combined",
                ),
                (
                    "combined_per_day",
                    API_RATE_LIMIT_WINDOWS["day"],
                    _env_int("API_RATE_LIMIT_COMBINED_PER_DAY", 50),
                    "combined",
                ),
            ]
        )
    return limits


def _check_api_rate_limit(*, api_key_id: int, endpoint: str) -> tuple[bool, str | None, int | None]:
    for label, seconds, limit, endpoint_filter in _api_rate_limits(endpoint):
        if limit <= 0:
            continue
        used = pg_store.count_api_usage_since(
            api_key_id=api_key_id,
            seconds=seconds,
            endpoint=endpoint_filter,
        )
        if used >= limit:
            return False, label, limit
    return True, None, None


def _demo_response(request: Request, endpoint: str, payload: dict[str, object]) -> JSONResponse:
    missing = [
        field
        for field in API_DEMO_REQUIRED_FIELDS[endpoint]
        if payload.get(field) in (None, "") or not str(payload.get(field)).strip()
    ]
    if missing:
        return _api_error(
            "INVALID_INPUT",
            f"Required fields are missing: {', '.join(missing)}",
            400,
        )

    return JSONResponse(build_demo_response(endpoint, payload, base_url=_public_base_url(request)))


def _handle_calc_api(
    *,
    request: Request,
    endpoint: str,
    payload: dict[str, object],
    api_key: str | None,
    calc_func,
) -> JSONResponse:
    credits_required = API_CREDIT_COSTS[endpoint]

    if not api_key:
        try:
            pg_store.log_api_usage(
                api_key_id=None,
                endpoint=endpoint,
                credits_used=0,
                status="rejected",
                error_code="MISSING_API_KEY",
            )
        except Exception:
            pass
        return _api_error("MISSING_API_KEY", "X-API-Key header is required", 401)

    try:
        key_row = pg_store.get_api_key_for_auth(api_key)
    except Exception as exc:
        logger.exception("api_key_auth_failed endpoint=%s", endpoint)
        return _api_error("API_AUTH_UNAVAILABLE", f"API authentication failed: {exc}", 500)

    if not key_row:
        try:
            pg_store.log_api_usage(
                api_key_id=None,
                endpoint=endpoint,
                credits_used=0,
                status="rejected",
                error_code="INVALID_API_KEY",
            )
        except Exception:
            pass
        return _api_error("INVALID_API_KEY", "API key is invalid", 401)

    api_key_id = int(key_row["id"])
    if key_row.get("status") != "active":
        pg_store.log_api_usage(
            api_key_id=api_key_id,
            endpoint=endpoint,
            credits_used=0,
            status="rejected",
            error_code="API_KEY_INACTIVE",
        )
        return _api_error("API_KEY_INACTIVE", "API key is not active", 403)

    try:
        rate_allowed, rate_label, rate_limit = _check_api_rate_limit(api_key_id=api_key_id, endpoint=endpoint)
    except Exception as exc:
        return _api_error("API_RATE_LIMIT_UNAVAILABLE", f"API rate limit check failed: {exc}", 500)
    if not rate_allowed:
        pg_store.log_api_usage(
            api_key_id=api_key_id,
            endpoint=endpoint,
            credits_used=0,
            status="rejected",
            error_code=f"RATE_LIMIT_{rate_label}".upper(),
        )
        return _api_error(
            "RATE_LIMIT_EXCEEDED",
            f"API rate limit exceeded ({rate_label}: {rate_limit})",
            429,
        )

    credits_remaining = int(key_row.get("credits_remaining") or 0)
    if credits_remaining < credits_required:
        pg_store.log_api_usage(
            api_key_id=api_key_id,
            endpoint=endpoint,
            credits_used=0,
            status="rejected",
            error_code="INSUFFICIENT_CREDITS",
        )
        return _api_error("INSUFFICIENT_CREDITS", "Not enough credits remaining", 402)

    try:
        usage_id = pg_store.log_api_usage(
            api_key_id=api_key_id,
            endpoint=endpoint,
            credits_used=0,
            status="accepted",
            error_code=None,
        )
    except Exception as exc:
        return _api_error("API_USAGE_LOG_UNAVAILABLE", f"API usage logging failed: {exc}", 500)

    body, status_code = calc_func(payload)
    if status_code < 200 or status_code >= 300 or not body.get("ok"):
        error = body.get("error") if isinstance(body, dict) else None
        error_code = error.get("code") if isinstance(error, dict) else "API_ERROR"
        pg_store.update_api_usage(
            usage_id=usage_id,
            credits_used=0,
            status="error",
            error_code=str(error_code),
        )
        return JSONResponse(body, status_code=status_code)

    internal_chart_yaml = body.pop("_internal_chart_yaml_text", None)
    if internal_chart_yaml and (
        isinstance(body.get("chart"), dict) or isinstance(body.get("shichusuimei_chart"), dict)
    ):
        try:
            chart_id = pg_store.save_api_chart_snapshot(
                api_key_id=api_key_id,
                endpoint=endpoint,
                yaml_text=str(internal_chart_yaml),
            )
            base_url = _public_base_url(request)
            if isinstance(body.get("chart"), dict):
                body["chart"].update(
                    {
                        "svg_available": True,
                        "chart_id": chart_id,
                        "svg_url": f"{base_url}/api/western/natal/{chart_id}/chart.svg",
                    }
                )
            if isinstance(body.get("shichusuimei_chart"), dict):
                png_available = is_shichusuimei_png_renderer_available()
                body["shichusuimei_chart"].update(
                    {
                        "svg_available": True,
                        "png_available": png_available,
                        "chart_id": chart_id,
                        "svg_url": f"{base_url}/api/shichusuimei/{chart_id}/chart.svg",
                        "png_url": f"{base_url}/api/shichusuimei/{chart_id}/chart.png" if png_available else None,
                    }
                )
            body["handoff_yaml"] = build_handoff_yaml(
                {key: value for key, value in body.items() if key not in {"ok", "handoff_yaml"}}
            )
        except Exception as exc:
            logger.warning(
                "api_chart_snapshot_unavailable endpoint=%s api_key_id=%s error_type=%s error=%r",
                endpoint,
                api_key_id,
                type(exc).__name__,
                exc,
            )
            if isinstance(body.get("chart"), dict):
                body["chart"].update({"svg_available": False, "chart_id": None, "svg_url": None})
            if isinstance(body.get("shichusuimei_chart"), dict):
                body["shichusuimei_chart"].update(
                    {
                        "svg_available": False,
                        "png_available": False,
                        "chart_id": None,
                        "svg_url": None,
                        "png_url": None,
                    }
                )

    consumed = pg_store.consume_api_credits(api_key_id=api_key_id, credits=credits_required)
    if not consumed:
        pg_store.update_api_usage(
            usage_id=usage_id,
            credits_used=0,
            status="rejected",
            error_code="INSUFFICIENT_CREDITS",
        )
        return _api_error("INSUFFICIENT_CREDITS", "Not enough credits remaining", 402)

    pg_store.update_api_usage(
        usage_id=usage_id,
        credits_used=credits_required,
        status="success",
        error_code=None,
    )
    return JSONResponse(body, status_code=status_code)


def _authenticate_api_key_for_read(api_key: str | None) -> tuple[dict | None, JSONResponse | None]:
    if not api_key:
        return None, _api_error("MISSING_API_KEY", "X-API-Key header is required", 401)
    try:
        key_row = pg_store.get_api_key_for_auth(api_key)
    except Exception as exc:
        logger.exception("api_key_auth_failed endpoint=chart_read")
        return None, _api_error("API_AUTH_UNAVAILABLE", f"API authentication failed: {exc}", 500)
    if not key_row:
        return None, _api_error("INVALID_API_KEY", "API key is invalid", 401)
    if key_row.get("status") != "active":
        return None, _api_error("API_KEY_INACTIVE", "API key is not active", 403)
    return key_row, None


def _api_chart_snapshot(chart_id: str, x_api_key: str | None) -> tuple[dict | None, JSONResponse | None]:
    if not re.fullmatch(r"ch_[A-Za-z0-9_-]{10,80}", chart_id):
        return None, _api_error("INVALID_CHART_ID", "chart_id is invalid", 400)
    key_row, error_response = _authenticate_api_key_for_read(x_api_key)
    if error_response:
        return None, error_response
    try:
        snapshot = pg_store.get_api_chart_snapshot(chart_id=chart_id, api_key_id=int(key_row["id"]))
    except Exception as exc:
        return None, _api_error("API_CHART_UNAVAILABLE", f"chart lookup failed: {exc}", 500)
    if not snapshot:
        return None, _api_error("CHART_NOT_FOUND", "chart was not found for this API key", 404)
    return snapshot, None


# ─── Astro Travel（旅行先診断 MVP） ──────────────────────────
# 既存の鑑定・ACG・マンデンとは分離した導線。出生YAML・旅行先・日程・目的から
# travel_report YAML を生成し、charts テーブル（product_type=travel）に保存する。

def _travel_default_dates() -> tuple[str, str]:
    base = datetime.now(ZoneInfo("Asia/Tokyo")).date()
    arrival = base + timedelta(days=30)
    departure = arrival + timedelta(days=3)
    return arrival.isoformat(), departure.isoformat()


def _travel_form_response(request: Request, *, form: dict | None, error: str | None, status_code: int = 200):
    from services.travel.travel_schema import TRAVEL_PURPOSES

    default_arrival, default_departure = _travel_default_dates()
    response = templates.TemplateResponse(
        "travel_form.html",
        {
            "request": request,
            "purposes": list(TRAVEL_PURPOSES.items()),
            "default_arrival": default_arrival,
            "default_departure": default_departure,
            "form": form,
            "error": error,
        },
        status_code=status_code,
    )
    return _mark_no_store(response)


@app.get("/travel", response_class=HTMLResponse)
def travel_form(request: Request):
    return _travel_form_response(request, form=None, error=None)


@app.post("/travel/generate")
def travel_generate(
    request: Request,
    natal_yaml: str = Form(""),
    purpose: str = Form(""),
    location_name: str = Form(""),
    country: str = Form(""),
    latitude: str = Form(""),
    longitude: str = Form(""),
    timezone: str = Form(""),
    arrival_date: str = Form(""),
    departure_date: str = Form(""),
):
    from services.travel.travel_generator import build_travel_report

    form_values = {
        "natal_yaml": natal_yaml,
        "purpose": purpose,
        "location_name": location_name,
        "country": country,
        "latitude": latitude,
        "longitude": longitude,
        "timezone": timezone,
        "arrival_date": arrival_date,
        "departure_date": departure_date,
    }
    try:
        result = build_travel_report(
            natal_yaml_text=natal_yaml,
            purpose_key=purpose,
            location_name=location_name,
            country=country,
            latitude=latitude,
            longitude=longitude,
            timezone_name=timezone,
            arrival_date=arrival_date,
            departure_date=departure_date,
        )
    except ValueError as exc:
        # 入力起因（日付・目的・緯度経度・YAML形式）はフォームへ差し戻す。
        return _travel_form_response(request, form=form_values, error=str(exc), status_code=400)
    except Exception as exc:  # noqa: BLE001
        logger.exception("travel_generate_failed error_type=%s", type(exc).__name__)
        return _travel_form_response(
            request,
            form=form_values,
            error=_public_error_message(exc, fallback="診断の生成に失敗しました。時間をおいて再試行してください。"),
            status_code=500,
        )

    stay = result["doc"]["input"]["stay"]
    loc = result["doc"]["input"]["location"]
    token = secrets.token_urlsafe(18)
    try:
        pg_store.save_chart(
            token=token,
            order_code=None,
            buyer_name=loc.get("name") or None,
            birth_date=stay["arrival_date"],
            birth_time=None,
            birth_place=", ".join(p for p in [loc.get("name"), loc.get("country")] if p) or None,
            options={"product_type": "travel", "app": "astro_travel"},
            yaml_text=result["yaml_text"],
            prompt_text=result["prompt_text"],
            expires_at=_chart_expires_at(),
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("travel_save_failed error_type=%s", type(exc).__name__)
        return _travel_form_response(
            request,
            form=form_values,
            error=_public_error_message(exc, fallback="診断結果の保存に失敗しました。時間をおいて再試行してください。"),
            status_code=500,
        )
    return RedirectResponse(f"/travel/result/{token}", status_code=303)


@app.get("/travel/result/{token}", response_class=HTMLResponse)
def travel_result(request: Request, token: str):
    chart = _load_chart_or_404(token, include_svgs=False)
    options = chart.get("options") or {}
    if options.get("product_type") != "travel":
        raise HTTPException(status_code=404, detail="travel result not found")
    try:
        loaded = yaml.safe_load(chart["yaml_text"]) or {}
    except Exception:
        loaded = {}
    doc = (loaded.get("travel_report") if isinstance(loaded, dict) else None) or {}
    expires_at = _chart_expiry(chart)
    expires_label = _chart_expiry_label(expires_at)
    response = templates.TemplateResponse(
        "travel_result.html",
        {
            "request": request,
            "doc": doc,
            "yaml_text": chart["yaml_text"],
            "prompt_text": chart.get("prompt_text") or "",
            "expires_label": expires_label,
        },
    )
    _apply_public_chart_headers(response, chart, max_age=300)
    return response


def _api_chart_svg_response(chart_id: str, x_api_key: str | None) -> PlainTextResponse | JSONResponse:
    snapshot, error_response = _api_chart_snapshot(chart_id, x_api_key)
    if error_response:
        return error_response
    svg = build_horoscope_svg_from_yaml(snapshot["yaml_text"], compact=True)
    if not svg:
        return _api_error("CHART_SVG_UNAVAILABLE", "SVG is not available for this chart", 404)
    return PlainTextResponse(svg, media_type="image/svg+xml; charset=utf-8")


def _api_shichusuimei_svg_response(chart_id: str, x_api_key: str | None) -> PlainTextResponse | JSONResponse:
    snapshot, error_response = _api_chart_snapshot(chart_id, x_api_key)
    if error_response:
        return error_response
    svg = build_shichusuimei_svg_from_yaml(snapshot["yaml_text"], compact=True)
    if not svg:
        return _api_error("SHICHUSUIMEI_CHART_SVG_UNAVAILABLE", "SVG is not available for this chart", 404)
    return PlainTextResponse(svg, media_type="image/svg+xml; charset=utf-8")


def _api_shichusuimei_png_response(chart_id: str, x_api_key: str | None) -> Response | JSONResponse:
    snapshot, error_response = _api_chart_snapshot(chart_id, x_api_key)
    if error_response:
        return error_response
    svg = build_shichusuimei_svg_from_yaml(snapshot["yaml_text"], compact=True)
    if not svg:
        return _api_error("SHICHUSUIMEI_CHART_SVG_UNAVAILABLE", "SVG is not available for this chart", 404)
    png = render_shichusuimei_png_from_svg(svg)
    if png is None:
        return _api_error(
            "PNG_RENDERER_UNAVAILABLE",
            "PNG rendering is not configured on this server",
            501,
        )
    return Response(content=png, media_type="image/png")


@app.get("/api/western/natal/{chart_id}/chart.svg")
def api_western_natal_chart_svg(
    chart_id: str,
    x_api_key: str | None = Header(None, alias="X-API-Key"),
):
    return _api_chart_svg_response(chart_id, x_api_key)


@app.get("/api/charts/{chart_id}.svg")
def api_chart_svg_alias(
    chart_id: str,
    x_api_key: str | None = Header(None, alias="X-API-Key"),
):
    return _api_chart_svg_response(chart_id, x_api_key)


@app.get("/api/shichusuimei/{chart_id}/chart.svg")
def api_shichusuimei_chart_svg(
    chart_id: str,
    x_api_key: str | None = Header(None, alias="X-API-Key"),
):
    return _api_shichusuimei_svg_response(chart_id, x_api_key)


@app.get("/api/shichusuimei/{chart_id}/chart.png")
def api_shichusuimei_chart_png(
    chart_id: str,
    x_api_key: str | None = Header(None, alias="X-API-Key"),
):
    return _api_shichusuimei_png_response(chart_id, x_api_key)


@app.get("/api/charts/{chart_id}/shichusuimei.svg")
def api_shichusuimei_chart_svg_alias(
    chart_id: str,
    x_api_key: str | None = Header(None, alias="X-API-Key"),
):
    return _api_shichusuimei_svg_response(chart_id, x_api_key)


@app.post("/api/demo/western")
def api_demo_western(request: Request, payload: dict[str, object] = Body(...)):
    return _demo_response(request, "western", payload)


@app.post("/api/demo/shichu")
def api_demo_shichu(request: Request, payload: dict[str, object] = Body(...)):
    return _demo_response(request, "shichu", payload)


@app.post("/api/demo/transit")
def api_demo_transit(request: Request, payload: dict[str, object] = Body(...)):
    return _demo_response(request, "transit", payload)


@app.post("/api/demo/combined")
def api_demo_combined(request: Request, payload: dict[str, object] = Body(...)):
    return _demo_response(request, "combined", payload)


@app.get("/api/demo/charts/{chart_id}.svg")
def api_demo_chart_svg(chart_id: str):
    svg = build_demo_svg(chart_id)
    if not svg:
        return _api_error("CHART_NOT_FOUND", "demo chart was not found", 404)
    return PlainTextResponse(svg, media_type="image/svg+xml; charset=utf-8")


@app.get("/api/demo/shichusuimei/{chart_id}/chart.svg")
def api_demo_shichusuimei_chart_svg(chart_id: str):
    svg = build_demo_shichu_svg(chart_id)
    if not svg:
        return _api_error("CHART_NOT_FOUND", "demo shichusuimei chart was not found", 404)
    return PlainTextResponse(svg, media_type="image/svg+xml; charset=utf-8")


@app.post("/api/calc/western")
def api_calc_western(
    request: Request,
    payload: dict[str, object] = Body(...),
    x_api_key: str | None = Header(None, alias="X-API-Key"),
):
    return _handle_calc_api(
        request=request,
        endpoint="western",
        payload=payload,
        api_key=x_api_key,
        calc_func=calc_western_api,
    )


@app.post("/api/calc/shichu")
def api_calc_shichu(
    request: Request,
    payload: dict[str, object] = Body(...),
    x_api_key: str | None = Header(None, alias="X-API-Key"),
):
    return _handle_calc_api(
        request=request,
        endpoint="shichu",
        payload=payload,
        api_key=x_api_key,
        calc_func=calc_shichu_api,
    )


@app.post("/api/calc/transit")
def api_calc_transit(
    request: Request,
    payload: dict[str, object] = Body(...),
    x_api_key: str | None = Header(None, alias="X-API-Key"),
):
    return _handle_calc_api(
        request=request,
        endpoint="transit",
        payload=payload,
        api_key=x_api_key,
        calc_func=calc_transit_api,
    )


@app.post("/api/calc/combined")
def api_calc_combined(
    request: Request,
    payload: dict[str, object] = Body(...),
    x_api_key: str | None = Header(None, alias="X-API-Key"),
):
    return _handle_calc_api(
        request=request,
        endpoint="combined",
        payload=payload,
        api_key=x_api_key,
        calc_func=calc_combined_api,
    )


@app.get("/api-sandbox", response_class=HTMLResponse)
def api_sandbox(request: Request):
    return templates.TemplateResponse("api_sandbox.html", {"request": request})


@app.get("/manual/api", response_class=HTMLResponse)
def api_manual(request: Request):
    return templates.TemplateResponse("nanami_api_spec.html", {"request": request})


# ─── APIキー購入者発行フロー ───────────────────────────────────

@app.get("/api-key/start", response_class=HTMLResponse)
def api_key_start(request: Request):
    return templates.TemplateResponse(
        "api_key_start.html",
        {
            "request": request,
            "error": None,
            "form": None,
            "default_credits": _api_key_issue_credits(),
            "trial_credits": _api_key_issue_credits("api_key_trial"),
            "standard_credits": _api_key_issue_credits("api_key_standard"),
        },
    )


@app.get("/manual/api-key/start")
def api_key_start_manual_legacy():
    return RedirectResponse("/api-key/start", status_code=301)


@app.post("/api-key/redeem", response_class=HTMLResponse)
def api_key_redeem(
    request: Request,
    order_code: str = Form(...),
    order_provider: str = Form(""),
    email: str = Form(""),
    agree_final: str | None = Form(None),
):
    order_code_clean = _normalize_stores_order_no(order_code)
    form = {"order_code": order_code, "order_provider": order_provider, "email": email, "agree_final": bool(agree_final)}

    def _render_error(message: str, status_code: int = 400):
        return _mark_no_store(templates.TemplateResponse(
            "api_key_start.html",
            {
                "request": request,
                "error": message,
                "form": form,
                "default_credits": _api_key_issue_credits(),
                "trial_credits": _api_key_issue_credits("api_key_trial"),
                "standard_credits": _api_key_issue_credits("api_key_standard"),
            },
            status_code=status_code,
        ))

    if not order_code_clean:
        return _render_error("注文番号を入力してください。")
    if not _is_valid_order_code(order_code_clean):
        return _render_error("注文番号には英数字、ハイフン、アンダースコア、イコールのみ使用できます。")
    order_provider_clean = _resolve_order_provider(order_code_clean, order_provider)
    if not agree_final:
        return _render_error("APIキーは一度だけ表示されることを確認し、チェックを入れてください。")
    if not os.environ.get("DATABASE_URL"):
        return _render_error("DATABASE_URL が未設定のためAPIキーを発行できません。", 500)

    existing = pg_store.get_api_key_by_order_code(order_code_clean)
    if existing:
        return templates.TemplateResponse(
            "api_key_result.html",
            {
                "request": request,
                "api_key": None,
                "record": existing,
                "already_issued": True,
            },
            status_code=409,
        )

    status, order_row, order_error, order_error_status = _check_order_for_redeem(
        order_id=order_code_clean,
        provider=order_provider_clean,
        product_type="api_key_trial",
        enforce_product_type=False,
        allow_gumroad_relaxed=False,
    )
    if order_error:
        return _render_error(order_error, order_error_status)

    purchased_type = (order_row or {}).get("product_type")
    if order_provider_clean == "stores" and purchased_type and purchased_type not in API_KEY_PRODUCT_TYPES:
        return _render_error(
            f"この注文番号はAPIキー用の商品ではありません。購入商品: {_product_label(str(purchased_type))}",
            409,
        )
    if order_provider_clean == "stores" and not purchased_type and status != "reusable":
        return _render_error("購入商品の判定ができません。APIキー用商品の注文番号か確認してください。", 409)

    issue_credits = _api_key_issue_credits(str(purchased_type) if purchased_type else None)
    try:
        record = pg_store.create_api_key(
            label=f"{order_provider_clean}_{order_code_clean}",
            credits=issue_credits,
            status="active",
            owner_email=email.strip() or None,
            order_code=order_code_clean if status != "reusable" else None,
        )
    except Exception as exc:
        if "duplicate" in str(exc).lower() or "unique" in str(exc).lower():
            existing = pg_store.get_api_key_by_order_code(order_code_clean)
            return templates.TemplateResponse(
                "api_key_result.html",
                {
                    "request": request,
                    "api_key": None,
                    "record": existing,
                    "already_issued": True,
                },
                status_code=409,
            )
        return _render_error(f"APIキー発行に失敗しました: {exc}", 500)

    return templates.TemplateResponse(
        "api_key_result.html",
        {
            "request": request,
            "api_key": record["api_key"],
            "record": record,
            "already_issued": False,
        },
    )


# ─── STORESメール同期（Cloud Scheduler から POST） ───────────────

@app.post("/internal/mail-sync")
def internal_mail_sync(request: Request):
    expected = os.getenv("STORES_MAIL_SYNC_TOKEN", "").strip()
    if not expected:
        logger.error("internal_mail_sync_disabled reason=STORES_MAIL_SYNC_TOKEN_not_configured")
        raise HTTPException(status_code=503, detail="Mail synchronization is disabled")
    auth = request.headers.get("Authorization", "")
    token = auth.removeprefix("Bearer ").strip()
    if token != expected:
        raise HTTPException(status_code=401, detail="unauthorized")

    try:
        limit = int(os.getenv("STORES_MAIL_SYNC_LIMIT", "100"))
    except ValueError:
        limit = 100

    result = stores_mail_sync.sync(limit=limit)
    logger.info("mail_sync_result ok=%s fetched=%s parsed=%s held=%s new_holds=%s errors=%s",
                result.get("ok"), result.get("fetched"), result.get("parsed"),
                result.get("held", 0), result.get("new_holds", 0), result.get("errors"))
    return JSONResponse(result)


# ─── 購入者フロー ────────────────────────────────────────────────

def _personal_edition_context(request: Request, *, error: str | None = None,
                              form: dict[str, object] | None = None) -> dict[str, object]:
    lang = _resolve_lang(request)
    return {
        "request": request,
        "lang": lang,
        "error": error,
        "form": form or {},
        "prefectures": localized_prefecture_options(PREFECTURE_OPTIONS, lang),
        "timezone_options": _timezone_options(lang),
        "ui": PERSONAL_EDITION_UI.get(lang, PERSONAL_EDITION_UI["en"]),
        "form_ui": buyer_form_ui(lang),
        "lang_urls": _lang_urls(request),
    }


@app.get("/personal-edition/activate", response_class=HTMLResponse)
def personal_edition_activate_get(request: Request):
    code = request.query_params.get("code", "").strip().upper()
    return _mark_no_store(templates.TemplateResponse(
        "personal_edition_activate.html",
        _personal_edition_context(request, form={"access_code": code} if code else None),
    ))


@app.post("/personal-edition/activate")
def personal_edition_activate_post(
    request: Request,
    access_code: str = Form(""),
    buyer_name: str = Form(""),
    birth_date: str = Form(""),
    birth_time: str = Form(""),
    birth_time_accuracy: str = Form("exact"),
    prefecture: str = Form(""),
    birth_place_kind: str = Form("domestic"),
    birth_place_overseas: str = Form(""),
    birth_place_city: str = Form(""),
    birth_lat: str = Form(""),
    birth_lng: str = Form(""),
    birth_timezone: str = Form(""),
    agree_final: str | None = Form(None),
):
    lang = _resolve_lang(request)
    form = {
        "access_code": access_code, "buyer_name": buyer_name, "birth_date": birth_date,
        "birth_time": birth_time, "birth_time_accuracy": birth_time_accuracy,
        "prefecture": prefecture, "birth_place_kind": birth_place_kind,
        "birth_place_overseas": birth_place_overseas, "birth_place_city": birth_place_city,
        "birth_lat": birth_lat, "birth_lng": birth_lng, "birth_timezone": birth_timezone,
        "agree_final": bool(agree_final),
    }

    def fail(ja: str, en: str, status: int = 400):
        localized = {
            "es": {
                "Enter your access code.": "Introduce tu código de acceso.",
                "The code could not be verified. Please try again later.": "No se pudo verificar el código. Inténtalo de nuevo más tarde.",
                "The access code is invalid.": "El código de acceso no es válido.",
                "This access code has already been used.": "Este código de acceso ya se ha utilizado.",
                "This access code has expired.": "Este código de acceso ha caducado.",
                "This access code has been revoked.": "Este código de acceso ha sido anulado.",
                "This product type is not supported yet.": "Este tipo de producto todavía no es compatible.",
                "Review your details and select the confirmation checkbox.": "Revisa tus datos y marca la casilla de confirmación.",
                "The ACG Bundle requires a confirmed exact birth time.": "El ACG Bundle requiere una hora de nacimiento exacta y confirmada.",
                "This code is not currently available.": "Este código no está disponible en este momento.",
                "The ZIP could not be created. Please try again later.": "No se pudo crear el ZIP. Inténtalo de nuevo más tarde.",
            },
            "de": {
                "Enter your access code.": "Gib deinen Zugangscode ein.",
                "The code could not be verified. Please try again later.": "Der Code konnte nicht geprüft werden. Versuche es später erneut.",
                "The access code is invalid.": "Der Zugangscode ist ungültig.",
                "This access code has already been used.": "Dieser Zugangscode wurde bereits verwendet.",
                "This access code has expired.": "Dieser Zugangscode ist abgelaufen.",
                "This access code has been revoked.": "Dieser Zugangscode wurde widerrufen.",
                "This product type is not supported yet.": "Dieser Produkttyp wird noch nicht unterstützt.",
                "Review your details and select the confirmation checkbox.": "Prüfe deine Angaben und aktiviere das Bestätigungsfeld.",
                "The ACG Bundle requires a confirmed exact birth time.": "Für das ACG Bundle ist eine genaue, bestätigte Geburtszeit erforderlich.",
                "This code is not currently available.": "Dieser Code ist derzeit nicht verfügbar.",
                "The ZIP could not be created. Please try again later.": "Die ZIP-Datei konnte nicht erstellt werden. Versuche es später erneut.",
            },
        }
        message = ja if lang == "ja" else localized.get(lang, {}).get(en, en)
        return _mark_no_store(templates.TemplateResponse(
            "personal_edition_activate.html",
            _personal_edition_context(request, error=message, form=form),
            status_code=status,
        ))

    if not access_code.strip():
        return fail("引換コードを入力してください。", "Enter your access code.")
    try:
        code_row = pg_store.get_personal_edition_code(access_code)
    except Exception as exc:
        logger.exception("personal_edition_code_lookup_failed")
        return fail("コードを確認できませんでした。時間をおいて再試行してください。",
                    "The code could not be verified. Please try again later.", 503)
    if not code_row:
        return fail("引換コードが正しくありません。", "The access code is invalid.", 404)
    status = code_row["status"]
    if status == "used":
        return fail("この引換コードは使用済みです。", "This access code has already been used.", 409)
    if status == "expired":
        return fail("この引換コードは有効期限が切れています。", "This access code has expired.", 410)
    if status == "revoked":
        return fail("この引換コードは無効です。", "This access code has been revoked.", 410)
    if code_row["product_type"] not in {"western_full", "acg_bundle"}:
        return fail("この商品種別にはまだ対応していません。",
                    "This product type is not supported yet.", 400)
    if not agree_final:
        return fail("入力内容を確認し、確認欄にチェックしてください。",
                    "Review your details and select the confirmation checkbox.")
    try:
        birth_date_clean = _validate_birth_date(birth_date, lang)
        time_info = resolve_birth_time_accuracy(
            selected_accuracy=birth_time_accuracy, birth_time=birth_time, lang=lang
        )
        location = _build_birth_location(
            prefecture=prefecture, birth_place_kind=birth_place_kind,
            birth_place_overseas=birth_place_overseas, birth_place_city=birth_place_city,
            birth_lat=birth_lat, birth_lng=birth_lng, birth_timezone=birth_timezone,
            lang=lang,
        )
        if code_row["product_type"] == "acg_bundle" and str(time_info["accuracy"]) != "exact":
            return fail(
                "ACG付きBundleは、正確な出生時刻が確認できる方のみ発行できます。",
                "The ACG Bundle requires a confirmed exact birth time.",
            )
    except Exception as exc:
        return fail(str(exc), str(exc))

    claimed = pg_store.claim_personal_edition_code(access_code)
    if not claimed:
        return fail("このコードは現在使用できません。", "This code is not currently available.", 409)
    try:
        yaml_text, _prompt_text, _doc = build_product_yaml(
            title=buyer_name.strip() or None,
            birth_date=birth_date_clean,
            birth_time=time_info["calculation_time"],
            prefecture=prefecture.strip(),
            birth_place_label=str(location["birth_place"]),
            birth_lat=float(location["lat"]),
            birth_lng=float(location["lng"]),
            tz_name=str(location["tz_name"]),
            gender="unknown",
            include_asteroids=True,
            include_shichusuimei=False,
            include_transit=True,
            birth_time_accuracy=str(time_info["accuracy"]),
            birth_time_range=time_info["range"],
            birth_time_note=str(time_info["note"]),
            lang=str(code_row["locale"]),
        )
        chart_token = secrets.token_urlsafe(18)
        chart_url = f"{_public_base_url(request)}/chart/{chart_token}"
        chart_locale = str(code_row["locale"])
        build_personalized_zip(
            yaml_text=yaml_text,
            lang=chart_locale,
            include_acg=code_row["product_type"] == "acg_bundle",
            chart_url=chart_url if chart_locale == "ja" else f"{chart_url}?lang={chart_locale}",
            prompt_text=_prompt_text,
        )
        pg_store.save_chart(
            token=chart_token,
            order_code=None,
            buyer_name=buyer_name.strip() or None,
            birth_date=birth_date_clean,
            birth_time=time_info.get("birth_time") or time_info["calculation_time"],
            birth_place=str(location["birth_place"]),
            options={
                "product_type": "western_full",
                "personal_edition": True,
                "personal_edition_product_type": code_row["product_type"],
                "personal_edition_locale": code_row["locale"],
                "product_locale": code_row["locale"],
                "acg_enabled": code_row["product_type"] == "acg_bundle",
                "expires_policy": "no_expiry",
            },
            yaml_text=yaml_text,
            prompt_text=_prompt_text,
            expires_at=None,
        )
        if not pg_store.finish_personal_edition_code(access_code):
            raise RuntimeError("access code completion failed")
    except Exception as exc:
        try:
            pg_store.release_personal_edition_code(access_code)
        except Exception:
            logger.exception("personal_edition_code_release_failed")
        logger.exception("personal_edition_zip_generation_failed error_type=%s", type(exc).__name__)
        return fail("ZIPの作成に失敗しました。時間をおいて再試行してください。",
                    "The ZIP could not be created. Please try again later.", 503)
    chart_redirect = _chart_redirect_url(chart_token, lang=lang, download=True)
    return RedirectResponse(chart_redirect, status_code=303)

def _redeem_link(request: Request, product_type: str, lang: str) -> str:
    """The "continue" link on a start page, carrying the marketplace tag.

    Guide PDFs are handed out per marketplace as /start/...?provider=stores,
    so the provider has to survive the hop to the form; otherwise the buyer
    lands on an untagged order field.
    """
    provider = request.query_params.get("provider", "").strip().lower()
    suffix = f"&provider={quote(provider)}" if provider in ORDER_PROVIDERS else ""
    return f"{_redeem_url(product_type)}?lang={lang}{suffix}"


@app.get("/start")
def start(request: Request):
    product_type = _product_type_from_request(request)
    lang = _resolve_lang(request)
    if "type" in request.query_params:
        return RedirectResponse(str(request.url.replace(path=_start_url(product_type)).include_query_params(lang=lang)), status_code=301)
    return templates.TemplateResponse(
        _buyer_template("start", product_type),
        {"request": request, **_i18n_context(request), **_product_context(product_type, lang),
         "redeem_link": _redeem_link(request, product_type, lang)},
    )


@app.get("/start/{product_slug}")
def start_by_slug(request: Request, product_slug: str):
    product_type = _product_type_from_slug(product_slug)
    lang = _resolve_lang(request)
    return templates.TemplateResponse(
        _buyer_template("start", product_type),
        {"request": request, **_i18n_context(request), **_product_context(product_type, lang),
         "redeem_link": _redeem_link(request, product_type, lang)},
    )


@app.get("/redeem", response_class=HTMLResponse)
@app.get("/redeem/{product_slug}", response_class=HTMLResponse)
def redeem_get(request: Request, product_slug: str | None = None):
    product_type = _product_type_from_slug(product_slug) if product_slug else _product_type_from_request(request)
    lang = _resolve_lang(request)
    if not product_slug and "type" in request.query_params and "order" not in request.query_params:
        return RedirectResponse(str(request.url.replace(path=_redeem_url(product_type)).include_query_params(lang=lang)), status_code=301)
    order_code = request.query_params.get("order", "").strip()
    requested_provider = request.query_params.get("provider", "").strip().lower()
    form: dict[str, str] = {}
    if order_code:
        form["order_code"] = order_code
    if requested_provider in ORDER_PROVIDERS:
        form["order_provider"] = requested_provider
    if _truthy(request.query_params.get("new")):
        form["issue_next"] = "1"
    provider_locked = requested_provider in ORDER_PROVIDERS
    return templates.TemplateResponse(
        _buyer_template("redeem", product_type),
        {
            "request": request,
            **_i18n_context(request),
            "prefectures": localized_prefecture_options(PREFECTURE_OPTIONS, lang),
            "timezone_options": _timezone_options(lang),
            "form_ui": buyer_form_ui(lang),
            "error": None,
            "form": form or None,
            "provider_locked": provider_locked,
            "payhip_products": _payhip_product_options(),
            **_product_context(product_type, lang),
        },
    )


@app.post("/redeem", response_class=HTMLResponse)
@app.post("/redeem/{product_slug}", response_class=HTMLResponse)
def redeem_post(
    request: Request,
    product_slug: str | None = None,
    order_code: str = Form(""),
    order_provider: str = Form(""),
    payhip_email: str = Form(""),
    payhip_product_code: str = Form(""),
    payhip_order_id: str = Form(""),
    buyer_name: str = Form(""),
    email: str = Form(""),
    birth_date: str = Form(""),
    birth_time: str = Form(""),
    birth_time_accuracy: str = Form("auto"),
    prefecture: str = Form(""),
    birth_place_kind: str = Form("domestic"),
    birth_place_overseas: str = Form(""),
    birth_place_city: str = Form(""),
    birth_lat: str = Form(""),
    birth_lng: str = Form(""),
    birth_timezone: str = Form(""),
    gender: str = Form("unknown"),
    product_type: str = Form("western_basic"),
    day_change_at_23: str | None = Form(None),
    birth_fold: str = Form(""),
    event_name: str = Form(""),
    event_date: str = Form(""),
    event_time: str = Form(""),
    location_name: str = Form(""),
    event_lat: str = Form(""),
    event_lng: str = Form(""),
    event_timezone: str = Form("Asia/Tokyo"),
    input_calendar: str = Form("gregorian"),
    calendar_note: str = Form(""),
    agree_final: str | None = Form(None),
    issue_next: str | None = Form(None),
    annual_start_year: str = Form(""),
):
    if product_slug:
        product_type = _product_type_from_slug(product_slug)
    else:
        product_type = request.query_params.get("type", product_type).strip() or "western_basic"
    if product_type not in PRODUCT_CONFIG:
        product_type = "western_basic"
    lang = _resolve_lang(request)
    product = PRODUCT_CONFIG[product_type]

    include_asteroids = bool(product["include_asteroids"])
    include_shichusuimei = bool(product["include_shichusuimei"])
    include_transit = bool(product.get("include_transit"))

    # 商品ごとに強制制御します。
    # western_basic / western_full では日替わり境界UIを出さず、必ず False。
    # shichu は購入者が 23時 / 1時 を選択できます。未選択時は 1時（False）を標準にします。
    day_change_at_23_bool = _truthy(day_change_at_23) if is_shichu_product(product_type) else False
    birth_fold = birth_fold if isinstance(birth_fold, str) else ""

    def _form_err(msg: str, status: int = 400):
        return _mark_no_store(templates.TemplateResponse(
            _buyer_template("redeem", product_type),
            {
                "request": request,
                **_i18n_context(request),
                "prefectures": localized_prefecture_options(PREFECTURE_OPTIONS, lang),
                "timezone_options": _timezone_options(lang),
                "form_ui": buyer_form_ui(lang),
                "error": msg,
                "form": {
                    "order_code": order_code,
                    "order_provider": order_provider,
                    "payhip_email": payhip_email,
                    "payhip_product_code": payhip_product_code,
                    "payhip_order_id": payhip_order_id,
                    "buyer_name": buyer_name,
                    "email": email,
                    "birth_date": birth_date,
                    "birth_time": birth_time,
                    "birth_time_accuracy": birth_time_accuracy,
                    "prefecture": prefecture,
                    "annual_start_year": annual_start_year,
                    "birth_place_kind": birth_place_kind,
                    "birth_place_overseas": birth_place_overseas,
                    "birth_place_city": birth_place_city,
                    "birth_lat": birth_lat,
                    "birth_lng": birth_lng,
                    "birth_timezone": birth_timezone,
                    "gender": gender,
                    "product_type": product_type,
                    "day_change_at_23": day_change_at_23_bool,
                    "birth_fold": birth_fold,
                    "event_name": event_name,
                    "event_date": event_date,
                    "event_time": event_time,
                    "location_name": location_name,
                    "event_lat": event_lat,
                    "event_lng": event_lng,
                    "event_timezone": event_timezone,
                    "input_calendar": input_calendar,
                    "calendar_note": calendar_note,
                    "agree_final": bool(agree_final),
                    "issue_next": bool(issue_next),
                },
                "provider_locked": (
                    request.query_params.get("provider", "").strip().lower()
                    in ORDER_PROVIDERS
                ),
                **_product_context(product_type, lang),
                "payhip_products": _payhip_product_options(),
            },
            status_code=status,
        ))

    requested_provider = (order_provider or "").strip().lower()
    payhip_metadata: dict[str, str] = {}
    payhip_order_row: dict | None = None
    if requested_provider == "payhip":
        payhip_metadata, payhip_error = _payhip_metadata_from_form(
            payhip_email=payhip_email,
            payhip_product_code=payhip_product_code,
            payhip_order_id=payhip_order_id,
            expected_product_type=product_type,
            lang=lang,
        )
        if payhip_error:
            return _form_err(payhip_error)
        order_code_clean, payhip_order_row, payhip_order_error, payhip_order_error_status = _resolve_payhip_order_from_metadata(
            payhip_metadata, lang=lang
        )
        if payhip_order_error:
            return _form_err(payhip_order_error, status=payhip_order_error_status)
        order_provider_clean = "payhip"
    elif requested_provider == "coconala":
        (
            order_code_clean,
            _coconala_order_row,
            coconala_order_error,
            coconala_order_error_status,
        ) = _resolve_coconala_order_from_buyer(
            buyer_reference=order_code,
            product_type=product_type,
            lang=lang,
        )
        if coconala_order_error:
            return _form_err(coconala_order_error, status=coconala_order_error_status)
        order_provider_clean = "coconala"
    else:
        order_code_clean = _normalize_stores_order_no(order_code)
        if not order_code_clean:
            return _form_err(redeem_error(lang, "order_required"))
        if not _is_valid_order_code(order_code_clean):
            return _form_err(redeem_error(lang, "order_format"))
        order_provider_clean = _resolve_order_provider(order_code_clean, order_provider)
    if product_type == "shichu_full" and order_provider_clean != "stores":
        # 四柱推命FULL版は STORES 専売（2026-10-12 決定）。他の販売先の注文で発行しない。
        return _form_err({
            "ja": "四柱推命FULL版は STORES でご購入いただいた注文番号でのみ発行できます。",
            "en": "Four Pillars FULL data can only be issued for orders purchased on STORES.",
            "es": "Los datos de Cuatro Pilares FULL solo se emiten para pedidos comprados en STORES.",
            "de": "Vier-Säulen-FULL-Daten werden nur für Bestellungen aus STORES ausgestellt.",
        }.get(lang, "四柱推命FULL版は STORES でご購入いただいた注文番号でのみ発行できます。"))
    full_annual_start_year = None
    if product_type == "shichu_full":
        full_annual_start_year, start_year_error = _parse_full_annual_start_year(annual_start_year, birth_date, lang)
        if start_year_error:
            return _form_err(start_year_error)
    if not agree_final:
        return _form_err(redeem_error(lang, "confirmation_required"))

    if product_type == "transit_yaml":
        try:
            lat = _parse_optional_float(event_lat, buyer_error(lang, "latitude"), lang)
            lng = _parse_optional_float(event_lng, buyer_error(lang, "longitude"), lang)
            if lat is None or lng is None:
                raise ValueError("緯度・経度を入力してください。")
            lat, lng = _validate_lat_lon(lat, lng, lang)
            if not event_name.strip():
                raise ValueError("イベント名を入力してください。")
            if not event_date.strip():
                raise ValueError("日付を入力してください。")
            if not event_time.strip():
                raise ValueError("時刻を入力してください。")
            if not location_name.strip():
                raise ValueError("場所名を入力してください。")
            yaml_text, prompt_text, doc = build_transit_only_yaml(
                event_name=event_name.strip(),
                event_date=event_date.strip(),
                event_time=event_time.strip(),
                location_name=location_name.strip(),
                latitude=lat,
                longitude=lng,
                timezone_name=event_timezone.strip() or "Asia/Tokyo",
                input_calendar=input_calendar.strip() or "gregorian",
                calendar_note=calendar_note.strip() or "歴史日付は諸説あり。必要に応じて検証してください。",
                lang=lang,
            )
        except Exception as e:
            return _form_err(str(e))

        if order_provider_clean == "payhip":
            status, _order_row, order_error, order_error_status = _check_payhip_order_row_for_redeem(
                order_id=order_code_clean,
                order_row=payhip_order_row,
                product_type=product_type,
                lang=lang,
            )
        else:
            status, _order_row, order_error, order_error_status = _check_order_for_redeem(
                order_id=order_code_clean,
                provider=order_provider_clean,
                product_type=product_type,
                lang=lang,
            )
        if status == "partial" and not _truthy(issue_next):
            existing = _existing_chart_response(
                request, order_code_clean, lang=lang, provider=order_provider_clean,
                product_type=product_type, order_row=_order_row, force_list=True,
            )
            if existing:
                return existing
        if status == "already_used":
            existing = _existing_chart_response(
                request, order_code_clean, lang=lang, provider=order_provider_clean,
                product_type=product_type, order_row=_order_row,
            )
            if existing:
                return existing
        if order_error:
            if status == "already_used":
                order_error = redeem_error(
                    lang, "order_already_used", order_code=order_code_clean
                )
            return _form_err(order_error, status=order_error_status)

        token = secrets.token_urlsafe(18)
        chart_options = {
            **doc.get("product", {}).get("options", {}),
            "product_type": product_type,
            "order_provider": order_provider_clean,
            "order_strict_check": _get_order_check_policy(order_provider_clean)["strict"],
            **payhip_metadata,
        }
        if product_type == "acg_bundle":
            chart_options["acg_enabled"] = True
        artifacts = _build_chart_artifacts(yaml_text=yaml_text, doc=doc, product_type=product_type)
        expires_at = _chart_expires_at()
        try:
            if status == "reusable":
                pg_store.save_chart(
                    token=token,
                    order_code=order_code_clean,
                    buyer_name=event_name.strip(),
                    birth_date=doc["event"]["date"],
                    birth_time=doc["event"]["time"],
                    birth_place=location_name.strip(),
                    options={**chart_options, "reusable_order": True},
                    yaml_text=yaml_text,
                    prompt_text=prompt_text,
                    **artifacts,
                    expires_at=expires_at,
                )
                ok = True
            else:
                ok = pg_store.redeem_and_save(
                    order_code=order_code_clean,
                    email=payhip_metadata.get("purchaser_email") or email.strip() or None,
                    buyer_name=event_name.strip(),
                    token=token,
                    birth_date=doc["event"]["date"],
                    birth_time=doc["event"]["time"],
                    birth_place=location_name.strip(),
                    options=chart_options,
                    yaml_text=yaml_text,
                    prompt_text=prompt_text,
                    **artifacts,
                    expires_at=expires_at,
                    redemption_metadata=payhip_metadata or None,
                )
        except Exception as e:
            logger.exception(
                "chart_save_failed product_type=%s provider=%s order_id=%s error_type=%s error=%r",
                product_type,
                order_provider_clean,
                order_code_clean,
                type(e).__name__,
                e,
            )
            existing = _existing_chart_response(
                request, order_code_clean, lang=lang, provider=order_provider_clean,
                product_type=product_type, order_row=_order_row,
            )
            if existing:
                return existing
            return _form_err(_buyer_save_error(e, lang), status=503)

        if not ok:
            existing = _existing_chart_response(
                request, order_code_clean, lang=lang, provider=order_provider_clean,
                product_type=product_type, order_row=_order_row,
            )
            if existing:
                return existing
            _log_order_check(
                provider=order_provider_clean,
                order_id=order_code_clean,
                strict_check=_get_order_check_policy(order_provider_clean)["strict"],
                check_result="already_used",
                reason="redemption insert rejected duplicate order_id",
            )
            return _form_err(
                redeem_error(
                    lang, "order_already_used", order_code=order_code_clean
                ),
                status=409,
            )

        chart_redirect = _chart_redirect_url(
            token,
            lang=lang,
            download=order_provider_clean in {"stores", "payhip", "etsy"},
        )
        return RedirectResponse(chart_redirect, status_code=303)

    try:
        birth_date_clean = _validate_birth_date(birth_date, lang)
    except Exception as e:
        return _form_err(str(e))

    try:
        birth_time_info = resolve_birth_time_accuracy(
            selected_accuracy=birth_time_accuracy,
            birth_time=birth_time,
            lang=lang,
        )
        if str(birth_time_info["accuracy"]) == "exact":
            _validate_exact_birth_time(str(birth_time_info["birth_time"]), lang)
    except Exception as e:
        return _form_err(str(e))
    if product_type == "acg_bundle" and str(birth_time_info["accuracy"]) != "exact":
        return _form_err({
            "ja": "ACG付きBundleは、正確な出生時刻が確認できる方のみ発行できます。",
            "en": "The ACG Bundle requires a confirmed exact birth time.",
            "es": "El ACG Bundle requiere una hora de nacimiento exacta y confirmada.",
            "de": "Für das ACG Bundle ist eine genaue, bestätigte Geburtszeit erforderlich.",
        }.get(lang, "The ACG Bundle requires a confirmed exact birth time."))

    try:
        birth_location = _build_birth_location(
            prefecture=prefecture,
            birth_place_kind=birth_place_kind,
            birth_place_overseas=birth_place_overseas,
            birth_place_city=birth_place_city,
            birth_lat=birth_lat,
            birth_lng=birth_lng,
            birth_timezone=birth_timezone,
            lang=lang,
        )
        birth_place_label = str(birth_location["birth_place"])
        birth_lat_value = birth_location["lat"]
        birth_lng_value = birth_location["lng"]
        birth_tz_name = str(birth_location["tz_name"])
    except Exception as e:
        return _form_err(str(e))

    if order_provider_clean == "payhip":
        status, _order_row, order_error, order_error_status = _check_payhip_order_row_for_redeem(
            order_id=order_code_clean,
            order_row=payhip_order_row,
            product_type=product_type,
            lang=lang,
        )
    else:
        status, _order_row, order_error, order_error_status = _check_order_for_redeem(
            order_id=order_code_clean,
            provider=order_provider_clean,
            product_type=product_type,
            lang=lang,
        )
    if status == "partial" and not _truthy(issue_next):
        existing = _existing_chart_response(
            request, order_code_clean, lang=lang, provider=order_provider_clean,
            product_type=product_type, order_row=_order_row, force_list=True,
        )
        if existing:
            return existing
    if status == "already_used":
        existing = _existing_chart_response(
            request, order_code_clean, lang=lang, provider=order_provider_clean,
            product_type=product_type, order_row=_order_row,
        )
        if existing:
            return existing
    if order_error:
        if status == "already_used":
            order_error = redeem_error(
                lang, "order_already_used", order_code=order_code_clean
            )
        return _form_err(order_error, status=order_error_status)

    try:
        common_product_args = {
            "title": buyer_name.strip() or None,
            "birth_date": birth_date_clean,
            "birth_time": birth_time_info["calculation_time"],
            "prefecture": prefecture.strip(),
            "birth_place_label": birth_place_label,
            "birth_lat": birth_lat_value if isinstance(birth_lat_value, float) else None,
            "birth_lng": birth_lng_value if isinstance(birth_lng_value, float) else None,
            "tz_name": birth_tz_name,
            "gender": gender.strip() or "unknown",
            "birth_time_accuracy": birth_time_info["accuracy"],
            "birth_time_range": birth_time_info["range"],
            "birth_time_note": birth_time_info["note"],
        }
        if product_type == "western_asteroids_addon":
            yaml_text, prompt_text, doc = build_asteroid_addon_yaml(**common_product_args)
        else:
            yaml_text, prompt_text, doc = build_product_yaml(
                **common_product_args,
                include_asteroids=include_asteroids,
                include_shichusuimei=include_shichusuimei,
                include_transit=include_transit,
                day_change_at_23=day_change_at_23_bool,
                **({"birth_fold": _parse_birth_fold(birth_fold)} if include_shichusuimei else {}),
                **({"shichusuimei_edition": edition_for_product_type(product_type)} if include_shichusuimei else {}),
                **({"shichusuimei_annual_start_year": full_annual_start_year} if full_annual_start_year else {}),
                lang=lang,
            )
    except Exception as e:
        return _form_err(str(e))

    token = secrets.token_urlsafe(18)
    chart_options = {
        **doc.get("product", {}).get("options", {}),
        "product_type": product_type,
        "order_provider": order_provider_clean,
        "order_strict_check": _get_order_check_policy(order_provider_clean)["strict"],
        "product_locale": lang,
        **payhip_metadata,
        **_acg_personal_edition_options(
            product_type=product_type,
            order_provider=order_provider_clean,
            lang=lang,
        ),
    }
    if product_type == "acg_bundle":
        chart_options["acg_enabled"] = True
    artifacts = _build_chart_artifacts(yaml_text=yaml_text, doc=doc, product_type=product_type)
    is_acg_personal_edition = bool(chart_options.get("personal_edition"))
    expires_at = None if is_acg_personal_edition else _chart_expires_at()
    try:
        if status == "reusable":
            pg_store.save_chart(
                token=token,
                order_code=order_code_clean,
                buyer_name=buyer_name.strip() or None,
                birth_date=birth_date_clean,
                birth_time=birth_time_info["birth_time"] or birth_time_info["calculation_time"],
                birth_place=birth_place_label,
                options={**chart_options, "reusable_order": True},
                yaml_text=yaml_text,
                prompt_text=prompt_text,
                **artifacts,
                expires_at=expires_at,
            )
            ok = True
        else:
            ok = pg_store.redeem_and_save(
                order_code=order_code_clean,
                email=payhip_metadata.get("purchaser_email") or email.strip() or None,
                buyer_name=buyer_name.strip() or None,
                token=token,
                birth_date=birth_date_clean,
                birth_time=birth_time_info["birth_time"] or birth_time_info["calculation_time"],
                birth_place=birth_place_label,
                options=chart_options,
                yaml_text=yaml_text,
                prompt_text=prompt_text,
                **artifacts,
                expires_at=expires_at,
                redemption_metadata=payhip_metadata or None,
            )
    except Exception as e:
        logger.exception(
            "chart_save_failed product_type=%s provider=%s order_id=%s error_type=%s error=%r",
            product_type,
            order_provider_clean,
            order_code_clean,
            type(e).__name__,
            e,
        )
        existing = _existing_chart_response(
            request, order_code_clean, lang=lang, provider=order_provider_clean,
            product_type=product_type, order_row=_order_row,
        )
        if existing:
            return existing
        return _form_err(_buyer_save_error(e, lang), status=503)

    if not ok:
        existing = _existing_chart_response(
            request, order_code_clean, lang=lang, provider=order_provider_clean,
            product_type=product_type, order_row=_order_row,
        )
        if existing:
            return existing
        _log_order_check(
            provider=order_provider_clean,
            order_id=order_code_clean,
            strict_check=_get_order_check_policy(order_provider_clean)["strict"],
            check_result="already_used",
            reason="redemption insert rejected duplicate order_id",
        )
        return _form_err(
            redeem_error(
                lang, "order_already_used", order_code=order_code_clean
            ),
            status=409,
        )

    chart_redirect = _chart_redirect_url(
        token,
        lang=lang,
        download=(
            order_provider_clean in {"stores", "payhip", "etsy"}
            or is_acg_personal_edition
        ),
    )
    return RedirectResponse(chart_redirect, status_code=303)


# ─── チャートページ（ルート順に注意） ──────────────────────────────

def _current_lichun_year(now: datetime | None = None) -> int:
    """日本時間で、いま属している立春年（立春前なら前年）。"""
    from services.shichusuimei_calc import _lichun_utc_for_year

    now = (now or datetime.now(timezone.utc)).astimezone(ZoneInfo("Asia/Tokyo"))
    lichun = _lichun_utc_for_year(now.year, "Asia/Tokyo").astimezone(ZoneInfo("Asia/Tokyo"))
    return now.year if now >= lichun else now.year - 1


def _split_shichu_picker_years(
    years: list[int], *, now: datetime | None = None,
) -> tuple[list[dict[str, object]], list[int]]:
    """年選択を「よく使う3年（今年・来年・再来年）」と「ほかの年」に分ける。

    今年がデータに含まれない場合は、今年以降で最も近い3年（なければ最後の3年）を上に出す。
    """
    if not years:
        return [], []
    current = _current_lichun_year(now)
    labels = {current: "this_year", current + 1: "next_year", current + 2: "year_after_next"}
    upcoming = [y for y in years if y >= current]
    quick = (upcoming or years[-3:])[:3]
    quick_items = [{"year": y, "label": labels.get(y, "")} for y in quick]
    return quick_items, [y for y in years if y not in quick]


def _shichu_selection_chart(token: str) -> dict:
    chart = _load_chart_or_404(token, include_svgs=False)
    if not is_full_chart_product(_chart_product_type(chart.get("options") or {})):
        raise HTTPException(status_code=404, detail="four pillars FULL chart required")
    return chart


@app.get("/chart/{token}/year-selection", response_class=HTMLResponse)
def chart_year_selection(request: Request, token: str):
    chart = _shichu_selection_chart(token)
    try:
        info = selection_info(chart["yaml_text"])
    except YearSelectionError:
        raise HTTPException(status_code=422, detail="四柱推命Fullの保存データを確認できません。")
    lang = _resolve_lang(request)
    response = templates.TemplateResponse("shichusuimei_year_selection.html", {
        "request": request, "lang": lang, **info,
        "chart_url": f"/chart/{quote(token, safe='')}?lang={lang}",
        "extract_url": f"/chart/{quote(token, safe='')}/year-selection",
        "original_url": f"/chart/{quote(token, safe='')}.yaml",
    })
    _apply_public_chart_headers(response, chart, max_age=0)
    return _mark_no_store(response)


@app.post("/chart/{token}/year-selection")
def chart_extract_years(token: str, payload: dict = Body(...)):
    chart = _shichu_selection_chart(token)
    try:
        result = build_year_selection(chart["yaml_text"], payload)
        response = JSONResponse(result)
    except YearSelectionError as exc:
        response = JSONResponse({"error": {"code": exc.code, "message": str(exc)}}, status_code=422)
    _apply_public_chart_headers(response, chart, max_age=0)
    return _mark_no_store(response)


@app.get("/chart/{token}.yaml", response_class=PlainTextResponse)
def chart_yaml(token: str):
    chart = _load_chart_or_404(token, include_svgs=False)
    yaml_text = chart["yaml_text"]
    response = PlainTextResponse(yaml_text, media_type="text/yaml; charset=utf-8")
    _apply_public_chart_headers(response, chart, max_age=0)
    return response


@app.get("/chart/{token}/natal.yaml", response_class=PlainTextResponse)
def chart_natal_yaml(token: str):
    chart = _load_chart_or_404(token, include_svgs=False)
    try:
        yaml_text = build_base_astrology_yaml(chart["yaml_text"])
    except Exception as exc:
        _raise_chart_yaml_generation_error(token, "natal.yaml", exc)
    response = PlainTextResponse(yaml_text, media_type="text/yaml; charset=utf-8")
    response.headers["Content-Disposition"] = 'attachment; filename="nanami-natal.yaml"'
    _apply_public_chart_headers(response, chart, max_age=86400)
    return response


@app.get("/chart/{token}/natal-asteroids.yaml", response_class=PlainTextResponse)
def chart_natal_asteroids_yaml(token: str):
    chart = _load_chart_or_404(token, include_svgs=False)
    try:
        yaml_text = build_natal_asteroids_yaml(chart["yaml_text"])
    except Exception as exc:
        _raise_chart_yaml_generation_error(token, "natal-asteroids.yaml", exc)
    response = PlainTextResponse(yaml_text, media_type="text/yaml; charset=utf-8")
    response.headers["Content-Disposition"] = 'attachment; filename="nanami-natal-asteroids.yaml"'
    _apply_public_chart_headers(response, chart, max_age=86400)
    return response


@app.get("/chart/{token}/transit.yaml", response_class=PlainTextResponse)
def chart_transit_yaml(token: str):
    chart = _load_chart_or_404(token, include_svgs=False)
    try:
        yaml_text = build_transit_astrology_yaml(chart["yaml_text"])
    except Exception as exc:
        _raise_chart_yaml_generation_error(token, "transit.yaml", exc)
    response = PlainTextResponse(yaml_text, media_type="text/yaml; charset=utf-8")
    response.headers["Content-Disposition"] = 'attachment; filename="nanami-transit.yaml"'
    _apply_public_chart_headers(response, chart, max_age=0)
    return response


@app.get("/chart/{token}/long-term-transits.yaml", response_class=PlainTextResponse)
def chart_long_term_transits_yaml(token: str):
    chart = _load_chart_or_404(token, include_svgs=False)
    try:
        yaml_text = build_long_term_transits_yaml(yaml_text=chart["yaml_text"])
    except Exception as exc:
        _raise_chart_yaml_generation_error(token, "long-term-transits.yaml", exc)
    if not yaml_text:
        raise HTTPException(status_code=404, detail="long-term transits yaml not found")
    response = PlainTextResponse(yaml_text, media_type="text/yaml; charset=utf-8")
    response.headers["Content-Disposition"] = 'attachment; filename="nanami-long-term-transits.yaml"'
    _apply_public_chart_headers(response, chart, max_age=0)
    return response


@app.get("/chart/{token}/detail.yaml", response_class=PlainTextResponse)
def chart_detail_yaml(token: str):
    chart = _load_chart_or_404(token, include_svgs=False)
    try:
        yaml_text = build_detail_astrology_yaml(chart["yaml_text"])
    except Exception as exc:
        _raise_chart_yaml_generation_error(token, "detail.yaml", exc)
    response = PlainTextResponse(yaml_text, media_type="text/yaml; charset=utf-8")
    response.headers["Content-Disposition"] = 'attachment; filename="nanami-detail.yaml"'
    _apply_public_chart_headers(response, chart, max_age=0)
    return response


@app.get("/chart/{token}/horoscope.svg")
def chart_horoscope_svg(token: str):
    chart = _load_chart_or_404(token)
    svg = chart.get("horoscope_svg")
    if not svg:
        try:
            loaded_doc = yaml.safe_load(chart["yaml_text"]) or {}
            chart_doc = loaded_doc if isinstance(loaded_doc, dict) else {}
        except Exception:
            chart_doc = None
        if _chart_has_western_natal(chart, doc=chart_doc):
            # 未保存チャートのSVGは都度生成する（DBへの書き戻しはしない）。
            try:
                svg = optimize_svg(build_horoscope_svg_from_yaml(chart["yaml_text"], doc=chart_doc))
            except Exception:
                svg = None
    if not svg:
        raise HTTPException(status_code=404, detail="horoscope svg not found")
    response = Response(content=svg, media_type="image/svg+xml; charset=utf-8")
    response.headers["Content-Disposition"] = 'attachment; filename="nanami-horoscope.svg"'
    _apply_public_chart_headers(response, chart, max_age=86400)
    return response


@app.get("/chart/{token}/shichusuimei.svg")
def chart_shichusuimei_svg(token: str):
    chart = _load_chart_or_404(token)
    svg = optimize_svg(chart.get("shichusuimei_svg"))
    if not svg:
        # 未保存チャートのSVGは都度生成する（DBへの書き戻しはしない）。
        try:
            loaded_doc = yaml.safe_load(chart["yaml_text"]) or {}
            chart_doc = loaded_doc if isinstance(loaded_doc, dict) else {}
            svg = optimize_svg(build_shichusuimei_svg_from_yaml(chart["yaml_text"], doc=chart_doc))
        except Exception:
            svg = None
    if not svg:
        raise HTTPException(status_code=404, detail="shichusuimei svg not found")
    response = Response(content=svg, media_type="image/svg+xml; charset=utf-8")
    response.headers["Content-Disposition"] = 'attachment; filename="nanami-shichusuimei.svg"'
    _apply_public_chart_headers(response, chart, max_age=86400)
    return response


# Each planner build costs ~13s of CPU and renders 432 pages, so a buyer
# hammering the download button could starve every other request sharing the
# instance. One build per chart+language at a time; the rest get a 429.
_planner_build_lock = threading.Lock()
_planner_builds_in_flight: set[tuple[str, str]] = set()


def _build_personal_planner_pdf(
    chart: dict,
    *,
    lang: str,
    chart_url: str | None = None,
    holiday_country: str | None = None,
) -> bytes | None:
    """Standalone personal planner PDF for a stored chart, or None.

    Recomputed from the chart's stored birth inputs at download time (~a few
    seconds). This is intentionally separate from Personal Edition ZIP creation
    so saving the ZIP never waits for the large planner PDF to render.
    """
    # Refresh the transit period even when the chart already has long-term data.
    # Reusing that stored period would freeze the annual update benefit at the
    # first download. Keep the natal positions, and calculate this month's layer.
    try:
        detail_yaml = build_detail_astrology_yaml(chart["yaml_text"])
        if has_long_term_transits(yaml_text=detail_yaml):
            planner_yaml = build_planner_yaml_from_natal_yaml(
                chart_yaml=chart["yaml_text"],
                lang=lang,
                months=12,
                transit_start_date=datetime.now(timezone.utc).replace(
                    day=1, hour=0, minute=0, second=0, microsecond=0
                ),
            )
            return build_planner_pdf_from_yaml(
                yaml_text=planner_yaml,
                lang=lang,
                months=12,
                chart_url=chart_url,
                holiday_country=holiday_country,
            )
    except Exception:
        logger.exception(
            "stored_yaml_planner_generation_failed token=%s; trying birth-input fallback",
            chart.get("token"),
        )

    try:
        doc = yaml.safe_load(chart["yaml_text"]) or {}
        source = (doc.get("input") or {}) if isinstance(doc, dict) else {}
        birth_date = str(source.get("birth_date") or "").strip()
        coords = stored_birth_coordinates(source)
        if not birth_date or coords is None:
            logger.warning(
                "personal_planner_missing_birth_inputs token=%s has_date=%s has_coords=%s",
                chart.get("token"), bool(birth_date), coords is not None,
            )
            return None
        birth_lat, birth_lng = coords
        return build_planner_pdf(
            title=source.get("title") or chart.get("buyer_name"),
            birth_date=birth_date,
            birth_time=source.get("calculation_time") or source.get("birth_time"),
            prefecture=str(source.get("prefecture") or ""),
            birth_place_label=str(source.get("birth_place") or ""),
            birth_lat=float(birth_lat),
            birth_lng=float(birth_lng),
            tz_name=str(source.get("timezone") or "Asia/Tokyo"),
            lang=lang,
            months=12,
            birth_time_accuracy=str(source.get("birth_time_accuracy") or "exact"),
            birth_time_range=source.get("birth_time_range"),
            birth_time_note=source.get("birth_time_note"),
            chart_url=chart_url,
            holiday_country=holiday_country,
        )
    except Exception:
        logger.exception("personal_planner_generation_failed token=%s", chart.get("token"))
        return None


@app.get("/chart/{token}/planner.pdf")
def chart_planner_pdf(request: Request, token: str):
    chart = _load_chart_or_404(token, include_svgs=False)
    options = chart.get("options") or {}
    try:
        loaded_doc = yaml.safe_load(chart["yaml_text"]) or {}
        chart_doc = loaded_doc if isinstance(loaded_doc, dict) else {}
    except Exception:
        chart_doc = {}
    product_type = _chart_product_type(options)
    has_supported_transit_period = (
        _chart_has_western_natal(chart, doc=chart_doc)
        and _chart_has_31day_transit(chart, doc=chart_doc)
        and product_type in {
            "western_full",
            "western_transit",
            "acg_bundle",
            "western_31days_transit_addon",
            "western_note_transit_addon",
        }
    )
    if not has_supported_transit_period:
        raise HTTPException(status_code=404, detail="Personal planner not available")
    # An explicit ?lang wins so the buyer's chosen language (from the chart page)
    # always applies; otherwise fall back to the stored purchase locale.
    requested_lang = request.query_params.get("lang", "").strip().lower()
    if requested_lang in SUPPORTED_LANGS:
        safe_lang = requested_lang
    else:
        locale = str(options.get("personal_edition_locale") or _resolve_lang(request))
        safe_lang = locale if locale in SUPPORTED_LANGS else "ja"
    requested_country = request.query_params.get("holiday_country", "").strip().upper()
    if requested_country and requested_country not in SUPPORTED_COUNTRIES:
        raise HTTPException(status_code=400, detail="unsupported holiday country")
    holiday_country = requested_country or None
    build_key = (token, safe_lang)
    with _planner_build_lock:
        if build_key in _planner_builds_in_flight:
            raise HTTPException(
                status_code=429,
                detail="A planner is already being generated for this chart. Please wait for it to finish.",
                headers={"Retry-After": "30"},
            )
        _planner_builds_in_flight.add(build_key)
    try:
        ai_page_url = f"{_public_base_url(request)}/chart/{token}/planner-ai"
        if safe_lang != "ja":
            ai_page_url = f"{ai_page_url}?lang={safe_lang}"
        planner_pdf = _build_personal_planner_pdf(
            chart,
            lang=safe_lang,
            chart_url=ai_page_url,
            holiday_country=holiday_country,
        )
    finally:
        with _planner_build_lock:
            _planner_builds_in_flight.discard(build_key)
    if not planner_pdf:
        raise HTTPException(status_code=503, detail="The planner could not be generated. Please try again later.")
    # Preserve the established Japanese/English download names so existing
    # buyer instructions, bookmarks, and automations keep working.  New
    # locales get an explicit suffix.
    if safe_lang == "en":
        filename = "Personal-Planner.pdf"
    elif safe_lang == "ja":
        filename = "Personal-Planner-JA.pdf"
    else:
        country_suffix = f"-{requested_country}" if requested_country else ""
        filename = f"Personal-Planner-{safe_lang.upper()}{country_suffix}.pdf"
    response = Response(content=planner_pdf, media_type="application/pdf")
    response.headers["Content-Disposition"] = f'attachment; filename="{filename}"'
    _apply_public_chart_headers(response, chart, max_age=0)
    return response


def _personal_edition_zip_payload(
    request: Request, token: str, chart: dict
) -> tuple[bytes, str]:
    options = chart.get("options") or {}
    if not options.get("personal_edition"):
        raise HTTPException(status_code=404, detail="Personal Edition ZIP not found")
    include_acg = bool(options.get("acg_enabled"))
    lang = str(options.get("personal_edition_locale") or "ja")
    safe_lang = lang if lang in SUPPORTED_LANGS else "ja"
    chart_url = f"{_public_base_url(request)}/chart/{token}"
    if safe_lang != "ja":
        chart_url = f"{chart_url}?lang={safe_lang}"
    zip_bytes = build_personalized_zip(
        yaml_text=chart["yaml_text"],
        lang=safe_lang,
        include_acg=include_acg,
        chart_url=chart_url,
        prompt_text=str(chart.get("prompt_text") or ""),
    )
    filename = (
        f"nanamiastro-ACG-Premium-Bundle-Personal-Edition-{safe_lang.upper()}.zip"
        if include_acg
        else f"nanamiastro-FULL-Personal-Edition-{safe_lang.upper()}.zip"
    )
    return zip_bytes, filename


@app.get("/downloads/birth-chart-museum-free.zip")
def free_birth_chart_museum_zip(request: Request):
    lang = _resolve_lang(request)
    zip_bytes = build_free_museum_zip(lang)
    filename = f"BirthChartMuseum-DreamSky-Free-{lang.upper()}.zip"
    response = Response(content=zip_bytes, media_type="application/zip")
    response.headers["Content-Disposition"] = f'attachment; filename="{filename}"'
    response.headers["Cache-Control"] = "public, max-age=3600"
    return response


@app.get("/chart/{token}/personal-edition.zip")
def chart_personal_edition_zip(request: Request, token: str):
    chart = _load_chart_or_404(token, include_svgs=False)
    zip_bytes, filename = _personal_edition_zip_payload(request, token, chart)
    response = Response(content=zip_bytes, media_type="application/zip")
    response.headers["Content-Disposition"] = f'attachment; filename="{filename}"'
    _apply_public_chart_headers(response, chart, max_age=0)
    return response


@app.get("/chart/{token}/planner-ai", response_class=HTMLResponse)
def chart_planner_ai(request: Request, token: str, date: str):
    chart = _load_chart_or_404(token, include_svgs=False)
    lang = _resolve_lang(request)
    ui = get_planner_ai_ui(lang)
    options = chart.get("options") or {}
    try:
        loaded_doc = yaml.safe_load(chart["yaml_text"]) or {}
        chart_doc = loaded_doc if isinstance(loaded_doc, dict) else {}
    except Exception:
        chart_doc = {}
    product_type = _chart_product_type(options)
    allowed = (
        _chart_has_western_natal(chart, doc=chart_doc)
        and _chart_has_31day_transit(chart, doc=chart_doc)
        and product_type in {
            "western_full", "western_transit", "acg_bundle",
            "western_31days_transit_addon", "western_note_transit_addon",
        }
    )
    if not allowed:
        raise HTTPException(status_code=404, detail=ui["not_available"])
    try:
        target_date = datetime.strptime(date, "%Y-%m-%d").date()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=ui["invalid_date"]) from exc
    today = datetime.now(ZoneInfo("Asia/Tokyo")).date()
    if target_date < today - timedelta(days=366 * 5) or target_date > today + timedelta(days=366 * 5):
        raise HTTPException(status_code=400, detail=ui["outside_range"])
    try:
        prompt_text = build_daily_ai_prompt(
            chart_yaml=chart["yaml_text"], target_date=target_date, lang=lang)
    except Exception as exc:
        logger.exception(
            "planner_daily_ai_prompt_failed chart_id=%s date=%s",
            mask_chart_id(token),
            date,
        )
        raise HTTPException(
            status_code=503, detail=ui["unavailable"]) from exc
    return templates.TemplateResponse(
        "planner_ai_day.html",
        {
            "request": request,
            "lang": lang,
            "target_date": date,
            "prompt_text": prompt_text,
            "ui": ui,
        },
    )


@app.get("/chart/{token}/download.zip")
def chart_download_zip(request: Request, token: str):
    chart = _load_chart_or_404(token)
    lang = _resolve_lang(request)
    options = chart.get("options") or {}
    product_type = _chart_product_type(options)
    order_provider = str(options.get("order_provider") or "").strip().lower()
    chart_page_url = f"{_public_base_url(request)}/chart/{token}"
    if lang != "ja":
        chart_page_url = f"{chart_page_url}?lang={lang}"
    try:
        loaded_doc = yaml.safe_load(chart["yaml_text"]) or {}
        chart_doc = loaded_doc if isinstance(loaded_doc, dict) else {}
    except Exception:
        chart_doc = None
    has_western_natal = _chart_has_western_natal(chart, doc=chart_doc)
    has_western_asteroids = _chart_has_western_asteroids(chart, doc=chart_doc)
    has_31day_transit = _chart_has_31day_transit(chart, doc=chart_doc)
    full_like_western = has_western_natal and has_31day_transit
    asteroid_like_western = has_western_natal and has_western_asteroids
    long_term_transits_yaml = build_long_term_transits_yaml(doc=chart_doc) if has_long_term_transits(doc=chart_doc) else None
    ai_long_term_transits_yaml = build_ai_long_term_transits_yaml(doc=chart_doc) if has_long_term_transits(doc=chart_doc) else None
    full_yaml_text = chart["yaml_text"]
    share_yaml_text = _chart_share_yaml_text(chart, doc=chart_doc)
    try:
        detail_yaml = build_detail_astrology_yaml(full_yaml_text)
    except Exception:
        detail_yaml = share_yaml_text
    ai_paste_text = _chart_ai_paste_text(chart, share_yaml_text, doc=chart_doc, lang=lang)
    prompt_text = _chart_prompt_for_yaml_text(chart, full_yaml_text, fallback_doc=chart_doc, lang=lang)
    personal_edition_payload = None
    if options.get("personal_edition"):
        personal_edition_payload = _personal_edition_zip_payload(
            request, token, chart
        )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("full.yaml", full_yaml_text)
        zf.writestr("detail.yaml", detail_yaml)
        zf.writestr("ai_paste.txt", ai_paste_text)
        if full_like_western:
            zf.writestr("natal.yaml", build_base_astrology_yaml(chart["yaml_text"]))
            if has_western_asteroids:
                zf.writestr("natal-asteroids.yaml", build_natal_asteroids_yaml(chart["yaml_text"]))
            zf.writestr("transit.yaml", build_transit_astrology_yaml(chart["yaml_text"]))
        elif asteroid_like_western:
            zf.writestr("natal.yaml", build_base_astrology_yaml(chart["yaml_text"]))
            zf.writestr("natal-asteroids.yaml", build_natal_asteroids_yaml(chart["yaml_text"]))
        elif product_type == "western_basic" or (has_western_natal and has_long_term_transits(doc=chart_doc)):
            zf.writestr("natal.yaml", build_base_astrology_yaml(chart["yaml_text"]))
        if long_term_transits_yaml:
            zf.writestr("long-term-transits.yaml", long_term_transits_yaml)
            zf.writestr("long-term-transits-full.yaml", long_term_transits_yaml)
        if ai_long_term_transits_yaml:
            zf.writestr("long-term-transits-ai.yaml", ai_long_term_transits_yaml)
        if chart.get("horoscope_svg"):
            zf.writestr("horoscope.svg", optimize_svg(chart["horoscope_svg"]) or "")
        if chart.get("shichusuimei_svg"):
            zf.writestr("shichusuimei.svg", optimize_svg(chart["shichusuimei_svg"]) or "")
        zf.writestr("prompt.txt", prompt_text)
        if personal_edition_payload:
            personal_zip_bytes, _personal_zip_filename = personal_edition_payload
            with zipfile.ZipFile(io.BytesIO(personal_zip_bytes), "r") as personal_zip:
                for item in personal_zip.infolist():
                    if item.is_dir():
                        continue
                    item_path = Path(item.filename)
                    if item_path.is_absolute() or ".." in item_path.parts:
                        raise RuntimeError("Unsafe Personal Edition ZIP entry")
                    zf.writestr(
                        f"Personal-Edition/{item.filename}",
                        personal_zip.read(item.filename),
                    )
        if order_provider in {"stores", "payhip", "etsy"}:
            chart_url_copy = {
                "ja": ("鑑定ページURL", "URLには有効期限があります。期限内にアクセスしてください。", "このZIP内の鑑定データは、URLの期限後も手元で利用できます。"),
                "en": ("Private chart page URL", "This URL has an expiration date. Open it before it expires.", "The chart files in this ZIP remain available after the URL expires."),
                "es": ("URL privada de tu carta", "Esta URL tiene fecha de caducidad. Ábrela antes de que caduque.", "Los datos de este ZIP seguirán disponibles después de que caduque la URL."),
                "de": ("Private Horoskop-URL", "Diese URL hat ein Ablaufdatum. Öffne sie bitte rechtzeitig.", "Die Horoskopdaten in dieser ZIP bleiben nach Ablauf der URL verfügbar."),
            }[lang]
            if _chart_has_no_expiry(chart):
                no_expiry_copy = {
                    "ja": "この鑑定ページURLに有効期限はありません。",
                    "en": "This private chart URL does not expire.",
                    "es": "Esta URL privada de la carta no caduca.",
                    "de": "Diese private Horoskop-URL läuft nicht ab.",
                }[lang]
                local_copy = {
                    "ja": "このZIP内の鑑定データは、端末に保存して利用できます。",
                    "en": "Save the chart files in this ZIP to your device for local use.",
                    "es": "Guarda los datos de este ZIP en tu dispositivo para utilizarlos localmente.",
                    "de": "Speichere die Horoskopdaten dieser ZIP zur lokalen Nutzung auf deinem Gerät.",
                }[lang]
                chart_url_copy = (chart_url_copy[0], no_expiry_copy, local_copy)
            zf.writestr(
                "CHART-PAGE-URL.txt",
                f"{chart_url_copy[0]}\n"
                f"{chart_page_url}\n\n"
                f"{chart_url_copy[1]}\n"
                f"{chart_url_copy[2]}\n",
            )
        zf.writestr("README.txt", _chart_zip_readme(chart, lang=lang))
    response = Response(content=buffer.getvalue(), media_type="application/zip")
    response.headers["Content-Disposition"] = f'attachment; filename="{_chart_zip_filename(token)}"'
    _apply_public_chart_headers(response, chart, max_age=0)
    return response


@app.get("/chart/{token}/prompt.txt", response_class=PlainTextResponse)
def chart_prompt(request: Request, token: str):
    chart = _load_chart_or_404(token, include_svgs=False)
    lang = _resolve_lang(request)
    response = PlainTextResponse(
        _chart_prompt_for_yaml_text(chart, str(chart.get("yaml_text") or ""), lang=lang),
        media_type="text/plain; charset=utf-8",
    )
    _apply_public_chart_headers(response, chart, max_age=86400)
    return response


@app.get("/chart/{token}", response_class=HTMLResponse)
def chart_page(request: Request, token: str):
    total_start = time.perf_counter()
    lang = _resolve_lang(request)
    timings: dict[str, float] = {}
    chart = None
    product_type = None
    yaml_bytes = 0
    html_bytes = 0
    try:
        step_start = time.perf_counter()
        try:
            chart = _load_chart_or_404(token, include_svgs=False)
        except _SynastryChartNotFound:
            # 既存の「発行済みデータを開く」導線や古いリンクは /chart/ を指すので、相性鑑定ページへ送る。
            return RedirectResponse(_synastry_url(token, lang), status_code=303)
        timings["chart_fetch_ms"] = _elapsed_ms(step_start)
        yaml_bytes = len((chart.get("yaml_text") or "").encode("utf-8"))

        step_start = time.perf_counter()
        options = chart.get("options") or {}
        product_type = _chart_product_type(options)
        is_personal_edition = bool(options.get("personal_edition"))
        acg_enabled = bool(options.get("acg_enabled"))
        personal_edition_acg = is_personal_edition and bool(options.get("acg_enabled"))
        is_transit_yaml = product_type == "transit_yaml"
        chart_doc = None
        if not is_transit_yaml:
            try:
                loaded_doc = yaml.safe_load(chart["yaml_text"]) or {}
                chart_doc = loaded_doc if isinstance(loaded_doc, dict) else {}
            except Exception:
                chart_doc = None
        timings["yaml_parse_ms"] = _elapsed_ms(step_start)

        step_start = time.perf_counter()
        has_31day_transit = _chart_has_31day_transit(chart, doc=chart_doc)
        has_western_natal = _chart_has_western_natal(chart, doc=chart_doc)
        has_western_asteroids = _chart_has_western_asteroids(chart, doc=chart_doc)
        has_long_term_transits_data = has_long_term_transits(doc=chart_doc)
        full_like_western = has_western_natal and has_31day_transit
        asteroid_like_western = has_western_natal and has_western_asteroids
        long_term_like_western = has_western_natal and has_long_term_transits_data
        can_continue_with_transit = full_like_western
        has_yaml_mode_selector = full_like_western or asteroid_like_western or long_term_like_western
        has_horoscope_svg = has_western_natal
        has_shichusuimei_svg = is_shichu_product(product_type)
        has_shichu_year_selection = is_full_chart_product(product_type)
        shichu_available_years: list[int] = []
        if has_shichu_year_selection:
            try:
                shichu_available_years = selection_info(chart["yaml_text"])["available_years"]
            except YearSelectionError:
                shichu_available_years = []
        shichu_quick_years, shichu_other_years = _split_shichu_picker_years(shichu_available_years)
        timings["display判定_ms"] = _elapsed_ms(step_start)
        chart["prompt_text"] = _chart_prompt_for_yaml_text(
            chart, str(chart.get("yaml_text") or ""), fallback_doc=chart_doc, lang=lang
        )

        has_asteroids = False
        step_start = time.perf_counter()
        if has_horoscope_svg:
            try:
                has_asteroids = has_asteroid_svg_data(chart["yaml_text"], doc=chart_doc)
            except Exception:
                has_asteroids = False
        # /chart 初期HTMLではSVG本体を埋め込まない。ここはSVG関連の表示可否判定だけを測る。
        timings["svg取得整形_ms"] = _elapsed_ms(step_start)

        step_start = time.perf_counter()
        birth_time_notice = {"show": False}
        if not is_transit_yaml:
            try:
                birth_time_notice = extract_birth_time_notice(chart["yaml_text"], doc=chart_doc)
                birth_time_notice = _localized_birth_time_notice(birth_time_notice, lang)
            except Exception:
                birth_time_notice = {"show": False}
        share_yaml_text = _chart_share_yaml_text(chart, doc=chart_doc)
        share_prompt_text = _chart_prompt_for_yaml_text(
            chart, share_yaml_text, fallback_doc=chart_doc, lang=lang
        )
        asteroid_yaml_text = None
        expires_at = _chart_expiry(chart)
        expires_label = _chart_expiry_label(expires_at)
        base_url = _public_base_url(request)
        canonical_chart_url = f"{base_url}/chart/{token}"
        chart_url = canonical_chart_url if lang == "ja" else f"{canonical_chart_url}?lang={lang}"
        next_transit_url = _next_transit_addon_url(canonical_chart_url, lang=lang)
        # 星読みの暦アプリ（HOSHIYOMI_APP_URL 設定時のみ）: チャートYAML＋ホロスコープSVGを
        # ?load= で自動読み込みさせるリンク。西洋占星術チャートのときだけ出す。
        hoshiyomi_app_url = None
        app_base = os.getenv("HOSHIYOMI_APP_URL", "").strip().rstrip("/")
        if app_base and has_western_natal and not is_transit_yaml:
            hoshiyomi_app_url = f"{app_base}/?load={quote(f'{base_url}/chart/{token}.yaml', safe='')}"
            if has_horoscope_svg:
                hoshiyomi_app_url += f"&load={quote(f'{base_url}/chart/{token}/horoscope.svg', safe='')}"
        # Transit Flight: 31日トランジット付きチャートを ?load=ChartURL で自動読み込み
        transit_flight_url = None
        if has_31day_transit and not is_transit_yaml:
            transit_flight_url = (
                f"/transit-flight?load={quote(canonical_chart_url, safe='')}"
            )
        timings["zip個別ファイル準備_ms"] = _elapsed_ms(step_start)

        step_start = time.perf_counter()
        response = templates.TemplateResponse(
            "chart_page.html",
            {
                "request": request,
                **_chart_i18n_context(request, product_type),
                "token": token,
                "chart": chart,
                "is_transit_yaml": is_transit_yaml,
                "is_personal_edition": is_personal_edition,
                "acg_enabled": acg_enabled,
                "personal_edition_acg": personal_edition_acg,
                "personal_edition_zip_url": f"{base_url}/chart/{token}/personal-edition.zip",
                "planner_pdf_url": (
                    f"{base_url}/chart/{token}/planner.pdf?lang={lang}"
                    if full_like_western
                    and product_type in {
                        "western_full",
                        "western_transit",
                        "acg_bundle",
                        "western_31days_transit_addon",
                        "western_note_transit_addon",
                    }
                    else None
                ),
                # Keep the country-specific generation code available, but do
                # not expose a selector until every storefront locale has a
                # consistent country list and an explicit "no holidays" option.
                "planner_holiday_countries": [],
                "personal_acg_url": (
                    f"/chart/{quote(token, safe='')}/acg-app/?lang={lang}"
                    if personal_edition_acg
                    else f"/acg?lang={lang}&load={quote(f'/chart/{token}.yaml', safe='')}"
                ),
                "can_continue_with_transit": can_continue_with_transit,
                "has_31day_transit": has_31day_transit,
                "has_western_asteroids": has_western_asteroids,
                "has_long_term_transits": has_long_term_transits_data,
                "has_yaml_mode_selector": has_yaml_mode_selector,
                "has_horoscope_svg": has_horoscope_svg,
                "has_shichusuimei_svg": has_shichusuimei_svg,
                "has_shichu_year_selection": has_shichu_year_selection,
                "shichu_available_years": shichu_available_years,
                "shichu_quick_years": shichu_quick_years,
                "shichu_other_years": shichu_other_years,
                "year_selection_url": (
                    f"/chart/{quote(token, safe='')}/year-selection" if has_shichu_year_selection else ""
                ),
                "has_asteroid_svg_data": has_asteroids,
                "birth_time_notice": birth_time_notice,
                "share_yaml_text": share_yaml_text,
                "share_prompt_text": share_prompt_text,
                "chart_companion_prompt": (
                    # 既存購入者の旧原本は本番 8c25fc0 と同じ相談モード指示文に固定する。
                    legacy_companion_prompt(lang)
                    if is_legacy_shichu_doc(chart_doc)
                    else build_chart_companion_prompt(
                        lang=lang,
                        include_shichusuimei=bool(((chart_doc or {}).get("systems") or {}).get("shichusuimei")),
                        include_western=bool(((chart_doc or {}).get("systems") or {}).get("western")),
                    )
                ),
                "asteroid_yaml_text": asteroid_yaml_text,
                "chart_url": chart_url,
                "yaml_url": f"{base_url}/chart/{token}.yaml",
                "natal_yaml_url": f"{base_url}/chart/{token}/natal.yaml",
                "natal_asteroids_yaml_url": f"{base_url}/chart/{token}/natal-asteroids.yaml",
                "transit_yaml_url": f"{base_url}/chart/{token}/transit.yaml",
                "long_term_transits_yaml_url": f"{base_url}/chart/{token}/long-term-transits.yaml",
                "detail_yaml_url": f"{base_url}/chart/{token}/detail.yaml",
                "horoscope_svg_url": f"{base_url}/chart/{token}/horoscope.svg",
                "shichusuimei_svg_url": f"{base_url}/chart/{token}/shichusuimei.svg",
                "download_zip_url": (
                    f"{base_url}/chart/{token}/download.zip"
                    + (f"?lang={lang}" if lang != "ja" else "")
                ),
                "auto_download_chart_zip": (
                    request.query_params.get("chart_download") == "1"
                    or (
                        is_personal_edition
                        and request.query_params.get("personal_download") == "1"
                    )
                ),
                "prompt_url": (
                    f"{base_url}/chart/{token}/prompt.txt"
                    + (f"?lang={lang}" if lang != "ja" else "")
                ),
                "usage_guide_url": "https://guide.nanami-astro.com/",
                "birth_time_reissue_url": os.getenv("LINE_ADD_FRIEND_URL", "").strip(),
                "hoshiyomi_app_url": hoshiyomi_app_url,
                "transit_flight_url": transit_flight_url,
                "next_transit_url": next_transit_url,
                **_synastry_card_context(chart, token, lang),
                "expires_at": expires_at,
                "expires_label": expires_label,
                "chart_has_no_expiry": _chart_has_no_expiry(chart),
            },
        )
        html_bytes = len(response.body or b"")
        timings["template描画_ms"] = _elapsed_ms(step_start)

        step_start = time.perf_counter()
        _apply_public_chart_headers(response, chart, max_age=300)
        timings["headers_ms"] = _elapsed_ms(step_start)
        return response
    finally:
        timings["合計_ms"] = _elapsed_ms(total_start)
        logger.warning(
            "chart_page_perf token_prefix=%s product_type=%s yaml_bytes=%s html_bytes=%s timings=%s",
            token[:8],
            product_type,
            yaml_bytes,
            html_bytes,
            timings,
        )


# ─── 管理者フロー ────────────────────────────────────────────────

@app.get("/", response_class=HTMLResponse)
def index(request: Request):
    return templates.TemplateResponse(
        "index.html",
        {"request": request, "admin_test_site_path": ADMIN_TEST_SITE_PATH},
    )


@app.get("/type")
def type_redirect():
    return RedirectResponse("/start/western-basic", status_code=302)


@app.get("/test-site", response_class=HTMLResponse)
def test_site_legacy():
    raise HTTPException(status_code=404, detail="not found")


@app.get(ADMIN_TEST_SITE_PATH, response_class=HTMLResponse)
def test_site(request: Request):
    return templates.TemplateResponse("test_site.html", {"request": request})


@app.get("/admin/812f0fd3577c40b5d12b/test-site", response_class=HTMLResponse)
def test_site_legacy_admin_path(request: Request):
    return templates.TemplateResponse("test_site.html", {"request": request})


@app.get("/admin/yaml/new", response_class=HTMLResponse)
def yaml_new(request: Request):
    auth_error = _admin_basic_auth_error(request)
    if auth_error:
        return auth_error
    return templates.TemplateResponse(
        "yaml_form.html",
        {"request": request, "prefectures": PREFECTURE_OPTIONS},
    )


@app.get("/admin/post-chart/new", response_class=HTMLResponse)
def post_chart_new(request: Request):
    now = datetime.now(ZoneInfo("Asia/Tokyo"))
    return templates.TemplateResponse(
        "post_chart_form.html",
        {
            "request": request,
            "prefectures": PREFECTURE_OPTIONS,
            "default_date": now.strftime("%Y-%m-%d"),
            "default_time": now.strftime("%H:%M"),
            "form": None,
        },
    )


POST_CHART_BULK_SAMPLE = """トヨタ自動車工業株式会社,1937-08-28,12:00,愛知県 豊田市
ハイエレコン,1982-06-08,,広島県 広島市"""


def _post_chart_bulk_context(
    request: Request,
    *,
    bulk_input: str = "",
    rows: list[dict] | None = None,
    csv_output: str = "",
) -> dict:
    return {
        "request": request,
        "bulk_input": bulk_input,
        "sample_input": POST_CHART_BULK_SAMPLE,
        "rows": rows or [],
        "csv_output": csv_output,
    }


def _resolve_bulk_birth_place(raw_place: str) -> dict[str, object]:
    place = raw_place.strip()
    if not place:
        raise ValueError("出生地を入力してください。")
    parts = place.split(maxsplit=1)
    prefecture = parts[0]
    city = parts[1] if len(parts) > 1 else ""
    if city:
        resolved = resolve_municipality(prefecture, city)
        if resolved:
            resolved_prefecture, resolved_city, lat, lng = resolved
            return {
                "prefecture": resolved_prefecture,
                "birth_place_label": place,
                "birth_lat": lat,
                "birth_lng": lng,
            }
    resolved_prefecture = prefecture_full_name(prefecture)
    resolve_prefecture(resolved_prefecture)
    return {
        "prefecture": resolved_prefecture,
        "birth_place_label": place,
        "birth_lat": None,
        "birth_lng": None,
    }


def _parse_post_chart_bulk_line(line: str, line_number: int) -> dict[str, str]:
    try:
        fields = next(csv.reader([line]))
    except csv.Error as exc:
        raise ValueError(f"CSV形式が不正です: {exc}") from exc
    if len(fields) < 4:
        raise ValueError("カンマ区切りで 名前,生年月日,出生時間,出生地 を入力してください。")
    if len(fields) > 4:
        raise ValueError("カンマが多すぎます。1行は 名前,生年月日,出生時間,出生地 の4項目です。")
    name, birth_date, birth_time, birth_place = (field.strip() for field in fields)
    if not name:
        raise ValueError("名前を入力してください。")
    try:
        datetime.strptime(birth_date, "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError("生年月日はYYYY-MM-DDで入力してください。") from exc
    if not birth_time:
        birth_time = "12:00"
    try:
        datetime.strptime(birth_time, "%H:%M")
    except ValueError as exc:
        raise ValueError("出生時間はHH:MMで入力してください。") from exc
    if not birth_place:
        raise ValueError("出生地を入力してください。")
    return {
        "line": line_number,
        "name": name,
        "birth_date": birth_date,
        "birth_time": birth_time,
        "birth_place": birth_place,
    }


def _post_chart_bulk_line_preview(line: str) -> dict[str, str]:
    try:
        fields = next(csv.reader([line]))
    except csv.Error:
        return {}
    if len(fields) < 4:
        return {}
    name, birth_date, birth_time, birth_place = (field.strip() for field in fields[:4])
    return {
        "name": name,
        "birth_date": birth_date,
        "birth_time": birth_time,
        "birth_place": birth_place,
    }


def _build_post_chart_bulk_csv(rows: list[dict]) -> str:
    output = io.StringIO()
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(["line", "name", "birth_date", "birth_time", "birth_place", "url", "status", "error"])
    for row in rows:
        writer.writerow([
            row.get("line", ""),
            row.get("name", ""),
            row.get("birth_date", ""),
            row.get("birth_time", ""),
            row.get("birth_place", ""),
            row.get("url", ""),
            row.get("status", ""),
            row.get("error", ""),
        ])
    return output.getvalue()


def _issue_post_sample_chart_url(*, request: Request, item: dict[str, str]) -> str:
    place = _resolve_bulk_birth_place(item["birth_place"])
    yaml_text, prompt_text, doc = build_product_yaml(
        title=item["name"],
        birth_date=item["birth_date"],
        birth_time=item["birth_time"],
        prefecture=str(place["prefecture"]),
        birth_place_label=str(place["birth_place_label"]),
        birth_lat=place["birth_lat"],
        birth_lng=place["birth_lng"],
        gender="unknown",
        include_asteroids=False,
        include_shichusuimei=False,
        include_transit=True,
    )
    admin_product_type = "western_full"
    chart_options = {
        **doc.get("product", {}).get("options", {}),
        "product_type": admin_product_type,
        "expires_policy": NO_EXPIRY_CHART_POLICY,
        "url_purpose": "post_sample",
        "bulk_issue": True,
    }
    artifacts = _build_chart_artifacts(yaml_text=yaml_text, doc=doc, product_type=admin_product_type)
    token = secrets.token_urlsafe(18)
    pg_store.save_chart(
        token=token,
        order_code=None,
        buyer_name=item["name"],
        birth_date=item["birth_date"],
        birth_time=item["birth_time"],
        birth_place=item["birth_place"],
        options=chart_options,
        yaml_text=yaml_text,
        prompt_text=prompt_text,
        **artifacts,
        expires_at=None,
    )
    return f"{_public_base_url(request)}/chart/{token}"


@app.get("/admin/post-chart/bulk-new", response_class=HTMLResponse)
def post_chart_bulk_new(request: Request):
    auth_error = _admin_basic_auth_error(request)
    if auth_error:
        return auth_error
    return templates.TemplateResponse(
        "post_chart_bulk_form.html",
        _post_chart_bulk_context(request),
    )


@app.post("/admin/post-chart/bulk-new", response_class=HTMLResponse)
def post_chart_bulk_generate(
    request: Request,
    bulk_input: str = Form(""),
):
    auth_error = _admin_basic_auth_error(request)
    if auth_error:
        return auth_error

    rows: list[dict] = []
    for line_number, raw_line in enumerate(bulk_input.splitlines(), start=1):
        if not raw_line.strip():
            continue
        row = {
            "line": line_number,
            "name": "",
            "birth_date": "",
            "birth_time": "",
            "birth_place": "",
            "url": "",
            "status": "error",
            "error": "",
        }
        try:
            row.update(_post_chart_bulk_line_preview(raw_line))
            item = _parse_post_chart_bulk_line(raw_line, line_number)
            row.update(item)
            row["url"] = _issue_post_sample_chart_url(request=request, item=item)
            row["status"] = "ok"
        except Exception as exc:
            logger.info("post_chart_bulk_row_failed line=%s error_type=%s", line_number, type(exc).__name__)
            row["error"] = str(exc)
        rows.append(row)

    csv_output = _build_post_chart_bulk_csv(rows)
    return templates.TemplateResponse(
        "post_chart_bulk_form.html",
        _post_chart_bulk_context(request, bulk_input=bulk_input, rows=rows, csv_output=csv_output),
    )


MUNDANE_POST_STATUSES = {"draft", "published"}
MUNDANE_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,80}$")
MUNDANE_ADMIN_PREFIX = os.getenv(
    "MUNDANE_ADMIN_PREFIX",
    "/admin/7d4c2f8b91a64e0d/mundane",
).rstrip("/")


def _render_simple_markdown(markdown_text: str | None) -> Markup:
    raw = (markdown_text or "").strip()
    if not raw:
        return Markup("")

    blocks: list[str] = []
    paragraph: list[str] = []
    list_items: list[str] = []

    def flush_paragraph() -> None:
        nonlocal paragraph
        if paragraph:
            blocks.append(f"<p>{'<br>'.join(html_escape(line) for line in paragraph)}</p>")
            paragraph = []

    def flush_list() -> None:
        nonlocal list_items
        if list_items:
            blocks.append("<ul>" + "".join(f"<li>{item}</li>" for item in list_items) + "</ul>")
            list_items = []

    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped:
            flush_paragraph()
            flush_list()
            continue
        if stripped.startswith("### "):
            flush_paragraph()
            flush_list()
            blocks.append(f"<h3>{html_escape(stripped[4:].strip())}</h3>")
            continue
        if stripped.startswith("## "):
            flush_paragraph()
            flush_list()
            blocks.append(f"<h2>{html_escape(stripped[3:].strip())}</h2>")
            continue
        if stripped.startswith("# "):
            flush_paragraph()
            flush_list()
            blocks.append(f"<h2>{html_escape(stripped[2:].strip())}</h2>")
            continue
        if stripped.startswith(("- ", "* ")):
            flush_paragraph()
            list_items.append(html_escape(stripped[2:].strip()))
            continue
        flush_list()
        paragraph.append(stripped)

    flush_paragraph()
    flush_list()
    return Markup("\n".join(blocks))


def _format_datetime_local(value) -> str:
    if not value:
        return ""
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return value[:16]
    if isinstance(value, datetime):
        if value.tzinfo:
            value = value.astimezone(ZoneInfo("Asia/Tokyo"))
        return value.strftime("%Y-%m-%dT%H:%M")
    return ""


def _parse_mundane_published_at(value: str) -> datetime | None:
    raw = (value or "").strip()
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise ValueError("公開日時の形式が不正です。") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=ZoneInfo("Asia/Tokyo"))
    return parsed


def _parse_mundane_form(
    *,
    title: str,
    slug: str,
    target_year: int,
    target_month: int,
    summary: str,
    yaml_content: str,
    body_markdown: str,
    status: str,
    published_at: str,
) -> dict:
    clean_slug = slug.strip().lower()
    clean_status = status.strip().lower() or "draft"
    clean_yaml = yaml_content.strip()
    if not title.strip():
        raise ValueError("titleを入力してください。")
    if not MUNDANE_SLUG_RE.fullmatch(clean_slug):
        raise ValueError("slugは半角小文字英数字とハイフンで入力してください。例: 2026-07")
    if not (1 <= int(target_month) <= 12):
        raise ValueError("target_monthは1〜12で入力してください。")
    if not (1900 <= int(target_year) <= 2100):
        raise ValueError("target_yearは1900〜2100で入力してください。")
    if clean_status not in MUNDANE_POST_STATUSES:
        raise ValueError("statusはdraftまたはpublishedを選んでください。")
    if not clean_yaml:
        raise ValueError("yaml_contentを入力してください。")
    try:
        yaml.safe_load(clean_yaml)
    except yaml.YAMLError as exc:
        raise ValueError(f"YAMLの形式が不正です: {exc}") from exc
    return {
        "title": title.strip(),
        "slug": clean_slug,
        "target_year": int(target_year),
        "target_month": int(target_month),
        "summary": summary.strip() or None,
        "yaml_content": clean_yaml,
        "body_markdown": body_markdown.strip() or None,
        "status": clean_status,
        "published_at": _parse_mundane_published_at(published_at),
    }


def _mundane_form_context(
    request: Request,
    *,
    form: dict | None = None,
    post: dict | None = None,
    error: str | None = None,
    saved: bool = False,
) -> dict:
    base_url = _public_base_url(request)
    now = datetime.now(ZoneInfo("Asia/Tokyo"))
    is_edit = bool(post and post.get("id"))
    if form is None and post:
        form = {
            **post,
            "published_at": _format_datetime_local(post.get("published_at")),
        }
    if form is None:
        form = {
            "title": "",
            "slug": now.strftime("%Y-%m"),
            "target_year": now.year,
            "target_month": now.month,
            "summary": "",
            "yaml_content": "",
            "body_markdown": "",
            "status": "draft",
            "published_at": _format_datetime_local(now),
        }
    public_url = f"{base_url}/mundane/{form.get('slug')}" if form.get("slug") else ""
    edit_url = f"{MUNDANE_ADMIN_PREFIX}/{post['id']}/edit" if is_edit else ""
    return {
        "request": request,
        "form": form,
        "post": post,
        "is_edit": is_edit,
        "error": error,
        "saved": saved,
        "public_url": public_url,
        "admin_mundane_new_url": f"{MUNDANE_ADMIN_PREFIX}/new",
        "admin_mundane_create_url": MUNDANE_ADMIN_PREFIX,
        "admin_mundane_generate_url": f"{MUNDANE_ADMIN_PREFIX}/generate-yaml",
        "admin_mundane_edit_url": edit_url,
        "form_action": edit_url if is_edit else MUNDANE_ADMIN_PREFIX,
        "submit_label": "更新する" if is_edit else "作成する",
        "saved_label": "更新しました。" if is_edit else "保存しました。",
        "statuses": ("draft", "published"),
    }


@app.get(f"{MUNDANE_ADMIN_PREFIX}/new", response_class=HTMLResponse)
def mundane_new(request: Request):
    return templates.TemplateResponse(
        "mundane_form.html",
        _mundane_form_context(request),
    )


@app.post(MUNDANE_ADMIN_PREFIX, response_class=HTMLResponse)
def mundane_create(
    request: Request,
    title: str = Form(""),
    slug: str = Form(""),
    target_year: int = Form(...),
    target_month: int = Form(...),
    summary: str = Form(""),
    yaml_content: str = Form(""),
    body_markdown: str = Form(""),
    status: str = Form("draft"),
    published_at: str = Form(""),
):
    logger.info("mundane_post_create_endpoint method=POST path=%s action=insert", request.url.path)
    try:
        values = _parse_mundane_form(
            title=title,
            slug=slug,
            target_year=target_year,
            target_month=target_month,
            summary=summary,
            yaml_content=yaml_content,
            body_markdown=body_markdown,
            status=status,
            published_at=published_at,
        )
        post = pg_store.create_mundane_post(**values)
    except Exception as exc:
        logger.exception("mundane_post_create_failed error=%r", exc)
        form = {
            "title": title,
            "slug": slug,
            "target_year": target_year,
            "target_month": target_month,
            "summary": summary,
            "yaml_content": yaml_content,
            "body_markdown": body_markdown,
            "status": status,
            "published_at": published_at,
        }
        return templates.TemplateResponse(
            "mundane_form.html",
            _mundane_form_context(request, form=form, error=str(exc)),
            status_code=400,
        )
    return RedirectResponse(f"{MUNDANE_ADMIN_PREFIX}/{post['id']}/edit?saved=1", status_code=303)


@app.post(f"{MUNDANE_ADMIN_PREFIX}/generate-yaml")
def mundane_generate_yaml(payload: dict[str, object] = Body(...)):
    try:
        title = str(payload.get("title") or "").strip()
        slug = str(payload.get("slug") or "").strip().lower()
        target_year = int(payload.get("target_year") or 0)
        target_month = int(payload.get("target_month") or 0)
        if not title:
            raise ValueError("titleを入力してください。")
        if not MUNDANE_SLUG_RE.fullmatch(slug):
            raise ValueError("slugは半角小文字英数字とハイフンで入力してください。例: 2026-07")
        yaml_content = generate_mundane_yaml(
            title=title,
            slug=slug,
            target_year=target_year,
            target_month=target_month,
        )
    except Exception as exc:
        logger.exception("mundane_yaml_generate_failed error=%r", exc)
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    return {"ok": True, "yaml_content": yaml_content}


@app.get(f"{MUNDANE_ADMIN_PREFIX}/{{post_id}}/edit", response_class=HTMLResponse)
def mundane_edit(request: Request, post_id: str):
    post = pg_store.get_mundane_post_by_id(post_id)
    if not post:
        raise HTTPException(status_code=404, detail="mundane post not found")
    return templates.TemplateResponse(
        "mundane_form.html",
        _mundane_form_context(request, post=post, saved=request.query_params.get("saved") == "1"),
    )


@app.post(f"{MUNDANE_ADMIN_PREFIX}/{{post_id}}/edit", response_class=HTMLResponse)
def mundane_update(
    request: Request,
    post_id: str,
    title: str = Form(""),
    slug: str = Form(""),
    target_year: int = Form(...),
    target_month: int = Form(...),
    summary: str = Form(""),
    yaml_content: str = Form(""),
    body_markdown: str = Form(""),
    status: str = Form("draft"),
    published_at: str = Form(""),
):
    logger.info("mundane_post_update_endpoint method=POST path=%s post_id=%s action=update", request.url.path, post_id)
    try:
        values = _parse_mundane_form(
            title=title,
            slug=slug,
            target_year=target_year,
            target_month=target_month,
            summary=summary,
            yaml_content=yaml_content,
            body_markdown=body_markdown,
            status=status,
            published_at=published_at,
        )
        post = pg_store.update_mundane_post(post_id, **values)
    except Exception as exc:
        logger.exception("mundane_post_update_failed post_id=%s error=%r", post_id, exc)
        form = {
            "id": post_id,
            "title": title,
            "slug": slug,
            "target_year": target_year,
            "target_month": target_month,
            "summary": summary,
            "yaml_content": yaml_content,
            "body_markdown": body_markdown,
            "status": status,
            "published_at": published_at,
        }
        return templates.TemplateResponse(
            "mundane_form.html",
            _mundane_form_context(request, form=form, post=form, error=str(exc)),
            status_code=400,
        )
    if not post:
        raise HTTPException(status_code=404, detail="mundane post not found")
    return RedirectResponse(f"{MUNDANE_ADMIN_PREFIX}/{post_id}/edit?saved=1", status_code=303)


def _load_published_mundane_post_or_404(slug: str) -> dict:
    post = pg_store.get_published_mundane_post_by_slug(slug.strip().lower())
    if not post:
        raise HTTPException(status_code=404, detail="mundane post not found")
    return post


@app.get("/mundane/{slug}/raw", response_class=PlainTextResponse)
def mundane_raw(slug: str):
    post = _load_published_mundane_post_or_404(slug)
    return PlainTextResponse(str(post.get("yaml_content") or ""), media_type="text/plain; charset=utf-8")


@app.get("/mundane/{slug}/chart.svg", response_class=PlainTextResponse)
def mundane_chart_svg(slug: str):
    post = _load_published_mundane_post_or_404(slug)
    svg = build_mundane_chart_svg_from_yaml(str(post.get("yaml_content") or ""))
    if not svg:
        raise HTTPException(status_code=404, detail="mundane chart not found")
    response = PlainTextResponse(svg, media_type="image/svg+xml; charset=utf-8")
    response.headers["Content-Disposition"] = f'inline; filename="mundane-{post["slug"]}-chart.svg"'
    return response


@app.get("/mundane/{slug}", response_class=HTMLResponse)
def mundane_public(request: Request, slug: str):
    post = _load_published_mundane_post_or_404(slug)
    public_url = f"{_public_base_url(request)}/mundane/{post['slug']}"
    yaml_content = str(post.get("yaml_content") or "")
    chart_svg = build_mundane_chart_svg_from_yaml(yaml_content)
    chart_aspects = mundane_aspect_summary_from_yaml(yaml_content)[:18] if chart_svg else []
    return templates.TemplateResponse(
        "mundane_page.html",
        {
            "request": request,
            "post": post,
            "public_url": public_url,
            "chart_svg": chart_svg,
            "chart_aspects": chart_aspects,
            "chart_svg_url": f"{_public_base_url(request)}/mundane/{post['slug']}/chart.svg",
            "body_html": _render_simple_markdown(post.get("body_markdown")),
        },
    )


@app.post("/admin/post-chart/generate", response_class=HTMLResponse)
def post_chart_generate(
    request: Request,
    title: str = Form(""),
    chart_date: str = Form(...),
    chart_time: str = Form(""),
    prefecture: str = Form("東京都"),
):
    form = {
        "title": title,
        "chart_date": chart_date,
        "chart_time": chart_time,
        "prefecture": prefecture,
    }
    try:
        result = build_post_chart(
            title=title,
            chart_date=chart_date.strip(),
            chart_time=chart_time.strip() or None,
            prefecture=prefecture.strip(),
        )
    except Exception as e:
        return templates.TemplateResponse(
            "post_chart_form.html",
            {
                "request": request,
                "prefectures": PREFECTURE_OPTIONS,
                "default_date": chart_date,
                "default_time": chart_time,
                "form": form,
                "error": str(e),
            },
            status_code=400,
        )
    return templates.TemplateResponse(
        "post_chart_result.html",
        {"request": request, "result": result},
    )


@app.post("/admin/yaml/generate", response_class=HTMLResponse)
def yaml_generate(
    request: Request,
    title: str = Form(""),
    birth_date: str = Form(...),
    birth_time: str = Form(""),
    prefecture: str = Form(""),
    gender: str = Form("unknown"),
    include_asteroids: str | None = Form(None),
    include_shichusuimei: str | None = Form(None),
    include_transit: str | None = Form(None),
    day_change_at_23: str | None = Form(None),
    url_expiry_policy: str = Form(NO_EXPIRY_CHART_POLICY),
):
    auth_error = _admin_basic_auth_error(request)
    if auth_error:
        return auth_error

    if not isinstance(url_expiry_policy, str):
        url_expiry_policy = NO_EXPIRY_CHART_POLICY
    url_expiry_policy = url_expiry_policy if url_expiry_policy == NO_EXPIRY_CHART_POLICY else "standard"
    is_post_sample_url = url_expiry_policy == NO_EXPIRY_CHART_POLICY
    effective_include_transit = bool(include_transit) or is_post_sample_url
    token = secrets.token_urlsafe(18)
    try:
        yaml_text, prompt_text, doc = build_product_yaml(
            title=title.strip() or None,
            birth_date=birth_date.strip(),
            birth_time=birth_time.strip() or None,
            prefecture=prefecture.strip(),
            gender=gender.strip() or "unknown",
            include_asteroids=bool(include_asteroids),
            include_shichusuimei=bool(include_shichusuimei),
            include_transit=effective_include_transit,
            day_change_at_23=_truthy(day_change_at_23),
            # 管理画面の四柱推命単独サンプルは基本版（product_type "shichu"）として発行する。
            shichusuimei_edition="basic" if (include_shichusuimei and not include_asteroids
                                             and not effective_include_transit) else "full",
        )
    except Exception as e:
        return templates.TemplateResponse(
            "yaml_form.html",
            {
                "request": request,
                "prefectures": PREFECTURE_OPTIONS,
                "error": str(e),
                "form": {
                    "title": title,
                    "birth_date": birth_date,
                    "birth_time": birth_time,
                    "prefecture": prefecture,
                    "gender": gender,
                    "url_expiry_policy": url_expiry_policy,
                },
            },
            status_code=400,
        )

    if include_shichusuimei and not include_asteroids and not effective_include_transit:
        admin_product_type = "shichu"
    elif effective_include_transit or include_asteroids:
        admin_product_type = "western_full"
    else:
        admin_product_type = "western_basic"
    chart_options = {**doc.get("product", {}).get("options", {}), "product_type": admin_product_type}
    if url_expiry_policy == NO_EXPIRY_CHART_POLICY:
        chart_options = {
            **chart_options,
            "expires_policy": NO_EXPIRY_CHART_POLICY,
            "url_purpose": "post_sample",
        }
    artifacts = _build_chart_artifacts(yaml_text=yaml_text, doc=doc, product_type=admin_product_type)
    expires_at = None if url_expiry_policy == NO_EXPIRY_CHART_POLICY else _chart_expires_at()

    try:
        pg_store.save_chart(
            token=token,
            order_code=None,
            buyer_name=title.strip() or None,
            birth_date=birth_date.strip(),
            birth_time=birth_time.strip() or None,
            birth_place=prefecture.strip(),
            options=chart_options,
            yaml_text=yaml_text,
            prompt_text=prompt_text,
            **artifacts,
            expires_at=expires_at,
        )
    except Exception as e:
        logger.exception(
            "admin_chart_save_failed error_type=%s error=%r",
            type(e).__name__,
            e,
        )
        return templates.TemplateResponse(
            "yaml_form.html",
            {
                "request": request,
                "prefectures": PREFECTURE_OPTIONS,
                "error": _public_error_message(e, fallback="DB保存に失敗しました。時間をおいて再試行してください。"),
                "form": {
                    "title": title,
                    "birth_date": birth_date,
                    "birth_time": birth_time,
                    "prefecture": prefecture,
                    "gender": gender,
                    "url_expiry_policy": url_expiry_policy,
                },
            },
            status_code=500,
        )
    return RedirectResponse(f"/admin/yaml/result/{token}", status_code=303)


@app.get("/admin/yaml/result/{token}", response_class=HTMLResponse)
def admin_yaml_result(request: Request, token: str):
    auth_error = _admin_basic_auth_error(request)
    if auth_error:
        return auth_error
    chart = _load_chart_or_404(token)
    base_url = _public_base_url(request)
    expires_at = _chart_expiry(chart)
    return templates.TemplateResponse(
        "admin_result.html",
        {
            "request": request,
            "token": token,
            "chart": chart,
            "expires_label": "有効期限なし" if _chart_has_no_expiry(chart) else _chart_expiry_label(expires_at),
            "chart_url": f"{base_url}/chart/{token}",
            "yaml_url": f"{base_url}/chart/{token}.yaml",
            "prompt_url": f"{base_url}/chart/{token}/prompt.txt",
        },
    )


ADDON_FORM_OPTIONS = [
    {"value": "western_asteroids_addon", "label": "小惑星追加"},
    {"value": "western_31days_transit_addon", "label": "38日トランジット追加"},
    {"value": "western_long_term_transits_addon", "label": "長期トランジット（1年）追加"},
]
# 四柱推命の年運アドオンは、商品台帳に登録した年数（販売中のもの）だけを選択肢に出す。
ADDON_FORM_OPTIONS += [
    {"value": addon_type, "label": years_addon_label(addon_type, "ja")}
    for addon_type in YEARS_ADDON_TYPES
    if addon_type in product_catalog.REGISTERED_PRODUCT_TYPES
]
ADDON_ORDER_PROVIDERS = ("stores", "etsy", "payhip", "coconala")


def _localized_addon_options(lang: str) -> list[dict[str, str]]:
    labels_by_lang = {
        "ja": {
            "western_asteroids_addon": "小惑星追加",
            "western_31days_transit_addon": "38日トランジット追加",
            "western_long_term_transits_addon": "長期トランジット（1年）追加",
        },
        "en": {
            "western_asteroids_addon": "Asteroid add-on",
            "western_31days_transit_addon": "38-day transit add-on",
            "western_long_term_transits_addon": "Long-term transits add-on (1 year)",
        },
        "es": {
            "western_asteroids_addon": "Complemento de asteroides",
            "western_31days_transit_addon": "Complemento de tránsitos de 38 días",
            "western_long_term_transits_addon": "Complemento de tránsitos a largo plazo (1 año)",
        },
        "de": {
            "western_asteroids_addon": "Asteroiden-Add-on",
            "western_31days_transit_addon": "38-Tage-Transit-Add-on",
            "western_long_term_transits_addon": "Langzeittransit-Add-on (1 Jahr)",
        },
    }
    labels = labels_by_lang.get(lang, labels_by_lang["en"])
    for addon_type in YEARS_ADDON_TYPES:
        labels.setdefault(addon_type, years_addon_label(addon_type, lang if lang in labels_by_lang else "en"))
    return [{"value": item["value"], "label": labels.get(item["value"], item["label"])} for item in ADDON_FORM_OPTIONS]


def _addon_form_response(
    request: Request,
    *,
    form: dict[str, str] | None = None,
    result_yaml: str = "",
    transit_result_url: str = "",
    transit_download_url: str = "",
    transit_expires_label: str = "",
    error: str | None = None,
    provider_candidates: list[str] | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    today_jst = datetime.now(ZoneInfo("Asia/Tokyo")).date()
    lang_ctx = _i18n_context(request)
    requested_provider = (request.query_params.get("provider") or "").strip().lower()
    response = templates.TemplateResponse(
        "addon_form.html",
        {
            "request": request,
            **lang_ctx,
            "addon_options": _localized_addon_options(lang_ctx["lang"]),
            "provider_locked": requested_provider in ADDON_ORDER_PROVIDERS,
            "provider_candidates": provider_candidates or [],
            "form": form or {
                "addon_type": "western_asteroids_addon",
                "order_code": "",
                "order_provider": "",
                "payhip_email": "",
                "payhip_product_code": "",
                "payhip_order_id": "",
                "base_yaml": "",
                "previous_chart_url": "",
                "transit_start_date": today_jst.isoformat(),
                "annual_start_year": "",
            },
            "result_yaml": result_yaml,
            "transit_result_url": transit_result_url,
            "transit_download_url": transit_download_url,
            "transit_expires_label": transit_expires_label,
            "error": error,
            "addon_form_action": "/addon/generate" if request.url.path.startswith("/addon/") else "/admin/addon/generate",
            "payhip_products": _payhip_product_options(),
            "today_label": today_jst.isoformat(),
            "transit_min_date": _shift_years(today_jst, -5).isoformat(),
            "transit_max_date": _shift_years(today_jst, 5).isoformat(),
        },
        status_code=status_code,
    )
    if error or status_code >= 400:
        return _mark_no_store(response)
    return response


def _addon_initial_form_from_request(request: Request) -> dict[str, str]:
    today_jst = datetime.now(ZoneInfo("Asia/Tokyo")).date().isoformat()
    requested_addon_type = (request.query_params.get("addon_type") or "").strip()
    addon_type = (
        requested_addon_type
        if requested_addon_type in {item["value"] for item in ADDON_FORM_OPTIONS}
        else "western_asteroids_addon"
    )
    previous_chart_url = (request.query_params.get("previous_chart_url") or "").strip()
    requested_provider = (request.query_params.get("provider") or "").strip().lower()
    order_provider = requested_provider if requested_provider in ADDON_ORDER_PROVIDERS else ""
    return {
        "addon_type": addon_type,
        "order_code": "",
        "order_provider": order_provider,
        "payhip_email": "",
        "payhip_product_code": "",
        "payhip_order_id": "",
        "base_yaml": "",
        "previous_chart_url": previous_chart_url,
        "transit_start_date": today_jst,
        "annual_start_year": "",
    }


def _lookup_addon_purchase_candidates(
    reference: str,
    addon_type: str,
) -> tuple[list[dict[str, str]], list[dict]]:
    """Find provider-scoped add-on purchases without consuming an entitlement."""
    candidates: list[dict[str, str]] = []
    mismatches: list[dict] = []
    for provider in ("stores", "etsy", "payhip"):
        status, order_row = stores_mail_sync.verify_order_entitlement(
            reference,
            provider=provider,
            product_type=addon_type,
        )
        if order_row and status not in {"not_found", "product_mismatch"}:
            candidates.append(
                {
                    "provider": provider,
                    "order_code": str(order_row.get("stores_order_no") or reference).strip(),
                }
            )
        elif order_row and status == "product_mismatch":
            mismatches.append(dict(order_row))

    coconala_status, coconala_row = stores_mail_sync.verify_coconala_buyer(
        reference,
        product_type=addon_type,
    )
    if coconala_row and coconala_status != "not_found":
        candidates.append(
            {
                "provider": "coconala",
                "order_code": str(coconala_row.get("stores_order_no") or "").strip(),
            }
        )

    unique: dict[tuple[str, str], dict[str, str]] = {}
    for candidate in candidates:
        key = (candidate["provider"], candidate["order_code"])
        if candidate["order_code"]:
            unique[key] = candidate
    return list(unique.values()), mismatches


def _auto_resolve_addon_purchase(
    reference: str,
    addon_type: str,
    *,
    lang: str,
) -> tuple[str, str, str | None, int, list[str]]:
    """Resolve an add-on reference to one provider, syncing mail once on a miss."""
    reference_clean = (reference or "").strip()
    if not reference_clean:
        return "", "", redeem_error(lang, "order_required"), 400, []
    if len(reference_clean) > 100:
        return "", "", redeem_error(lang, "order_format"), 400, []
    if not os.environ.get("DATABASE_URL"):
        return "", "", redeem_error(lang, "addon_service_unavailable"), 503, []

    try:
        candidates, mismatches = _lookup_addon_purchase_candidates(reference_clean, addon_type)
        if not candidates and _truthy(os.getenv("STORES_MAIL_SYNC_ON_SUBMIT", "1")):
            _sync_stores_orders_for_lookup()
            candidates, mismatches = _lookup_addon_purchase_candidates(reference_clean, addon_type)
    except Exception as exc:
        logger.exception(
            "addon_provider_auto_resolution_failed reference_present=%s addon_type=%s error_type=%s error=%r",
            bool(reference_clean),
            addon_type,
            type(exc).__name__,
            exc,
        )
        message = redeem_error(lang, "order_verification_failed")
        if lang == "ja":
            message = _public_error_message(exc, fallback=message)
        return "", "", message, 503, []

    if len(candidates) == 1:
        candidate = candidates[0]
        return candidate["provider"], candidate["order_code"], None, 200, []
    if len(candidates) > 1:
        providers = [candidate["provider"] for candidate in candidates]
        return "", "", redeem_error(lang, "addon_provider_collision"), 409, providers
    if mismatches:
        purchased_type = mismatches[0].get("product_type")
        return (
            "",
            "",
            redeem_error(
                lang,
                "addon_product_mismatch",
                purchased_product=_product_label_for_lang(purchased_type, lang),
                requested_product=_product_label_for_lang(addon_type, lang),
            ),
            409,
            [],
        )
    return "", "", redeem_error(lang, "addon_reference_not_found"), 400, []


def _load_addon_base_yaml(base_yaml: str, lang: str = "ja") -> dict:
    raw_yaml = base_yaml.strip()
    fenced = re.search(r"```(?:yaml|yml)?\s*(.*?)```", raw_yaml, flags=re.I | re.S)
    if fenced:
        raw_yaml = fenced.group(1).strip()
    else:
        version_match = re.search(r"(?m)^version\s*:", raw_yaml)
        if version_match:
            raw_yaml = raw_yaml[version_match.start():].strip()
    try:
        doc = yaml.safe_load(raw_yaml) or {}
    except yaml.YAMLError as exc:
        raise ValueError(redeem_error(lang, "addon_yaml_unreadable")) from exc
    if not isinstance(doc, dict):
        raise ValueError(redeem_error(lang, "addon_yaml_root_invalid"))
    return doc


def _float_or_none(value: object) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _addon_args_from_base_doc(doc: dict, lang: str = "ja") -> dict[str, object]:
    input_block = doc.get("input") or {}
    if not isinstance(input_block, dict):
        raise ValueError(redeem_error(lang, "addon_yaml_input_invalid"))

    birth_date = str(input_block.get("birth_date") or "").strip()
    if not birth_date:
        raise ValueError(redeem_error(lang, "addon_yaml_birth_date_missing"))

    calculation_time = str(input_block.get("calculation_time") or "").strip()
    birth_time_value = input_block.get("birth_time")
    birth_time = calculation_time or (str(birth_time_value).strip() if birth_time_value else None)
    if birth_time in {"unknown", "approximate", "morning", "afternoon", "night"}:
        birth_time = calculation_time or None

    birth_place = str(input_block.get("birth_place") or input_block.get("prefecture") or "").strip()
    lat = _float_or_none(input_block.get("birth_lat"))
    lng = _float_or_none(input_block.get("birth_lng"))
    prefecture = str(input_block.get("prefecture") or "").strip()
    birth_place_kind = str(input_block.get("birth_place_kind") or "").strip()
    if birth_place_kind == "overseas":
        prefecture = ""
    if not prefecture and (lat is None or lng is None):
        raise ValueError(redeem_error(lang, "addon_yaml_coordinates_missing"))

    birth_time_block = doc.get("birth_time") or {}
    if not isinstance(birth_time_block, dict):
        birth_time_block = {}

    return {
        "title": input_block.get("title"),
        "birth_date": birth_date,
        "birth_time": birth_time,
        "prefecture": prefecture,
        "birth_place_label": birth_place or None,
        "birth_lat": lat,
        "birth_lng": lng,
        "tz_name": str(input_block.get("timezone") or "Asia/Tokyo"),
        "gender": str(input_block.get("gender") or "unknown"),
        "birth_time_accuracy": str(input_block.get("birth_time_accuracy") or birth_time_block.get("accuracy") or "auto"),
        "birth_time_range": input_block.get("birth_time_range") if isinstance(input_block.get("birth_time_range"), dict) else None,
        "birth_time_note": str(input_block.get("birth_time_note") or birth_time_block.get("note") or "") or None,
    }


def _validate_addon_base_doc(doc: dict, addon_type: str, lang: str = "ja") -> None:
    systems = doc.get("systems") or {}
    if not isinstance(systems, dict):
        raise ValueError(redeem_error(lang, "addon_yaml_systems_invalid"))
    western = systems.get("western") or {}
    shichu = systems.get("shichusuimei") or {}

    if addon_type in {"western_asteroids_addon", "western_31days_transit_addon", "western_long_term_transits_addon"}:
        if not isinstance(western, dict) or not isinstance(western.get("natal"), dict):
            raise ValueError(redeem_error(lang, "addon_yaml_western_required"))
        return

    if addon_type == "shichu_fortune_cycles_addon" or addon_type in YEARS_ADDON_TYPES:
        if not isinstance(shichu, dict) or not isinstance(shichu.get("normalized_data"), dict):
            raise ValueError(redeem_error(lang, "addon_yaml_shichu_required"))
        return

    raise ValueError(redeem_error(lang, "addon_unsupported"))


def _shichu_engine_args_from_base(doc: dict, args: dict[str, object]) -> dict[str, object]:
    """保存済み四柱推命原本が実際に採用した計算設定（日替わり・fold・UTCオフセット）を引き継ぐ。"""
    args = dict(args)
    shichu = ((doc.get("systems") or {}).get("shichusuimei") or {})
    assumptions = ((shichu.get("input") or {}).get("assumptions") or {})
    # Respect the actual rule saved by the old engine, not the old UI label.
    # This creates a separate add-on; never migrates the purchased base chart.
    if "day_boundary_hour" in assumptions:
        boundary = assumptions["day_boundary_hour"]
    elif assumptions.get("day_boundary_rule") == "00:00切替":
        boundary = 0
    elif "子刻後半" in str(assumptions.get("day_boundary_rule") or ""):
        boundary = 1
    else:
        boundary = 1 if assumptions.get("day_change_at_23") else 0
    args["day_boundary_hour"] = boundary
    args["day_change_at_23"] = boundary == 23
    context = (shichu.get("input") or {}).get("time_context") or {}
    if context:
        args["birth_fold"] = context.get("fold")
        args["birth_utc_offset_hours"] = context.get("utc_offset_hours")
    elif (doc.get("input") or {}).get("timezone_offset_hours") is not None:
        args["birth_utc_offset_hours"] = doc["input"]["timezone_offset_hours"]
    return args


def _build_addon_yaml_from_base(
    doc: dict,
    addon_type: str,
    *,
    transit_start_date: datetime | None = None,
    lang: str = "ja",
) -> str:
    _validate_addon_base_doc(doc, addon_type, lang)
    args = _addon_args_from_base_doc(doc, lang)
    if addon_type == "western_asteroids_addon":
        yaml_text, _prompt_text, _addon_doc = build_asteroid_addon_yaml(**args)
        return yaml_text
    if addon_type == "western_31days_transit_addon":
        yaml_text, _prompt_text, _addon_doc = build_31days_transit_addon_yaml(
            **args,
            transit_start_date=transit_start_date,
        )
        return yaml_text

    shichu = ((doc.get("systems") or {}).get("shichusuimei") or {})
    args = _shichu_engine_args_from_base(doc, args)
    yaml_text, _prompt_text, _addon_doc = build_shichu_fortune_cycles_addon_yaml(**args)
    original_day = ((shichu.get("normalized_data") or {}).get("pillars") or {}).get("day") or {}
    original_day = original_day.get("kanshi") if isinstance(original_day, dict) else original_day
    if not original_day:
        original_day = (shichu.get("pillars") or {}).get("day") or (shichu.get("summary") or {}).get("day_kanshi")
        original_day = original_day.get("kanshi") if isinstance(original_day, dict) else original_day
    new_day = (((_addon_doc.get("systems") or {}).get("shichusuimei") or {}).get("reference") or {}).get("day_kanshi")
    if not original_day or not new_day:
        raise ValueError("保存済み命式の日柱を照合できないため、追加データを統合できません。完全原本はそのまま保存してください。")
    if original_day != new_day:
        raise ValueError("保存済み命式の日柱と修正後の計算が異なるため、追加データを統合できません。完全原本はそのまま保存してください。")
    return yaml_text


ASTEROID_ADDON_CHART_PROMPT = """あなたは西洋占星術の鑑定者です。以下のYAMLは、出生図に小惑星データを統合した鑑定用データです。

重要ルール:
- systems.western.natal と systems.western.asteroids の両方を根拠にしてください。
- 小惑星位置・ハウス・度数の計算結果は変更しないでください。
- 生年月日から再計算しないでください。
- 小惑星は性格・テーマ・関係性の深掘りとして扱い、出生図全体と統合して読んでください。

以下のYAMLを読み込んで、小惑星込みの出生図鑑定を行ってください。
"""


def _build_asteroid_addon_from_base(doc: dict, lang: str = "ja") -> tuple[str, str, dict, str, str, dict]:
    _validate_addon_base_doc(doc, "western_asteroids_addon", lang)
    args = _addon_args_from_base_doc(doc, lang)
    addon_yaml_text, addon_prompt_text, addon_doc = build_asteroid_addon_yaml(**args)

    chart_doc = copy.deepcopy(doc)
    systems = chart_doc.setdefault("systems", {})
    western = systems.setdefault("western", {})
    western["asteroids"] = (((addon_doc.get("systems") or {}).get("western") or {}).get("asteroids"))
    western["transit"] = None

    product = chart_doc.setdefault("product", {})
    product["type"] = "western_asteroids_addon"
    product["label"] = "ホロスコープ：小惑星追加"
    product_options = product.setdefault("options", {})
    product_options["western_natal"] = True
    product_options["asteroids"] = True
    product_options["transit"] = False
    product_options["shichusuimei"] = False
    product_options["product_type"] = "western_asteroids_addon"

    meta = chart_doc.setdefault("meta", {})
    meta["product_type"] = "western_asteroids_addon"
    meta["data_role"] = "addon"
    meta["addon_type"] = "western_asteroids"
    chart_doc["generated_at"] = addon_doc.get("generated_at") or chart_doc.get("generated_at")

    assets = chart_doc.setdefault("assets", {})
    assets["yaml_natal_asteroids"] = {
        "available": True,
        "file_name": "natal-asteroids.yaml",
    }
    validate_yaml_option_section_consistency(chart_doc)
    chart_yaml_text = yaml.safe_dump(chart_doc, allow_unicode=True, sort_keys=False, width=120)
    chart_prompt_text = ASTEROID_ADDON_CHART_PROMPT.strip() + "\n"
    return addon_yaml_text, addon_prompt_text, addon_doc, chart_yaml_text, chart_prompt_text, chart_doc


def _build_transit_addon_from_base(
    doc: dict,
    *,
    transit_start_date: datetime,
    transit_days: int = 38,
    product_type: str = "western_31days_transit_addon",
    product_label: str | None = None,
    addon_type: str = "western_31days_transit",
    extra_meta: dict[str, object] | None = None,
    extra_options: dict[str, object] | None = None,
    extra_root: dict[str, object] | None = None,
    lang: str = "ja",
) -> tuple[str, str, dict, str, str, dict]:
    _validate_addon_base_doc(doc, "western_31days_transit_addon", lang)
    args = _addon_args_from_base_doc(doc, lang)
    addon_yaml_text, addon_prompt_text, addon_doc = build_31days_transit_addon_yaml(
        **args,
        transit_start_date=transit_start_date,
        transit_days=transit_days,
    )
    if transit_days != 38:
        addon_prompt_text = addon_prompt_text.replace("38日", f"{transit_days}日")
    addon_meta = addon_doc.setdefault("meta", {})
    addon_meta["product_type"] = product_type
    addon_meta["data_role"] = "addon"
    addon_meta["addon_type"] = addon_type
    addon_meta.update(extra_meta or {})
    addon_product = addon_doc.setdefault("product", {})
    addon_product["type"] = product_type
    if product_label:
        addon_product["label"] = product_label
    addon_options = addon_product.setdefault("options", {})
    addon_options["transit_days"] = transit_days
    addon_options.update(extra_options or {})
    addon_doc.update(copy.deepcopy(extra_root or {}))
    addon_yaml_text = yaml.safe_dump(addon_doc, allow_unicode=True, sort_keys=False, width=120)

    has_asteroids = _doc_has_western_asteroids(doc)
    # プロンプトは天体計算の結果を使わないので、addon側で計算済みの
    # 出生時刻精度・interpretation_flags から組み立てる。
    # （以前はこの文字列のためだけに build_product_yaml() をもう一度走らせていた）
    chart_prompt_text = build_prompt_for_doc(
        addon_doc,
        include_asteroids=has_asteroids,
        include_transit=True,
    )
    if transit_days != 31:
        chart_prompt_text = chart_prompt_text.replace("31日", f"{transit_days}日")
    chart_doc = copy.deepcopy(doc)
    systems = chart_doc.setdefault("systems", {})
    western = systems.setdefault("western", {})
    western["transit"] = (((addon_doc.get("systems") or {}).get("western") or {}).get("transit"))
    product = chart_doc.setdefault("product", {})
    product["type"] = product_type
    if product_label:
        product["label"] = product_label
    product_options = product.setdefault("options", {})
    product_options["transit"] = True
    product_options["transit_days"] = transit_days
    product_options["product_type"] = product_type
    product_options.update(extra_options or {})
    if "western_natal" not in product_options:
        product_options["western_natal"] = True
    product_options["asteroids"] = has_asteroids
    meta = chart_doc.setdefault("meta", {})
    meta["product_type"] = product_type
    meta["data_role"] = "addon"
    meta["addon_type"] = addon_type
    meta.update(extra_meta or {})
    chart_doc.update(copy.deepcopy(extra_root or {}))
    chart_doc["generated_at"] = addon_doc.get("generated_at") or chart_doc.get("generated_at")
    validate_yaml_option_section_consistency(addon_doc)
    validate_yaml_option_section_consistency(chart_doc)
    chart_yaml_text = yaml.safe_dump(chart_doc, allow_unicode=True, sort_keys=False, width=120)
    return addon_yaml_text, addon_prompt_text, addon_doc, chart_yaml_text, chart_prompt_text, chart_doc


LONG_TERM_TRANSITS_ADDON_CHART_PROMPT = """あなたは西洋占星術の鑑定者です。以下のYAMLは、出生図の最低限情報と年単位の長期トランジットをまとめた追加鑑定用データです。

重要ルール:
- このYAML内の出生図データと長期トランジットだけを根拠にしてください。
- 生年月日から天体位置を再計算しないでください。
- 38日トランジット、今日の運勢、短期的な日別予報として扱わないでください。
- Saturn / Uranus / Neptune / Pluto / Jupiter などの長期的な流れを中心に、今後1年のテーマを読んでください。
- systems.western.transit_long_term.samples は約7日間隔の観測点です。日別予報ではなく、主要天体のサイン・逆行・ネイタルとのアスペクトの推移として読んでください。
- Chiron / North Node / South Node は補助情報として扱い、主要5天体より優先しないでください。
- 断定しすぎず、長期テーマ・変化の方向性・活かし方として解釈してください。

以下のYAMLを読み込んで、年単位の長期トランジット鑑定を行ってください。
"""


def _build_long_term_transits_addon_from_base(
    doc: dict,
    *,
    transit_start_date: datetime,
    lang: str = "ja",
) -> tuple[str, str, dict, str, str, dict]:
    _validate_addon_base_doc(doc, "western_long_term_transits_addon", lang)
    args = _addon_args_from_base_doc(doc, lang)
    _full_yaml_text, _prompt_text, full_doc = build_product_yaml(
        **args,
        include_asteroids=False,
        include_shichusuimei=False,
        include_transit=True,
        transit_days=365,
        transit_profile="long_term",
        transit_start_date=transit_start_date,
    )
    generated_western = ((full_doc.get("systems") or {}).get("western") or {})
    generated_western["transit_long_term"] = generated_western.get("transit")
    generated_western["transit"] = None
    product_options = ((full_doc.get("product") or {}).get("options") or {})
    product_options["transit"] = False
    product_options["western_long_term_transits"] = True
    addon_yaml_text = build_long_term_transits_yaml(doc=full_doc)
    if not addon_yaml_text:
        raise ValueError("長期トランジットAddon YAMLを生成できませんでした。出生図データを確認してください。")
    addon_doc = yaml.safe_load(addon_yaml_text) or {}

    chart_doc = copy.deepcopy(doc)
    systems = chart_doc.setdefault("systems", {})
    western = systems.setdefault("western", {})
    western["transit_long_term"] = (((addon_doc.get("systems") or {}).get("western") or {}).get("transit_long_term"))

    product = chart_doc.setdefault("product", {})
    product["type"] = "western_long_term_transits_addon"
    product["label"] = "ホロスコープ：長期トランジット追加"
    product_options = product.setdefault("options", {})
    existing_transit = western.get("transit")
    product_options["western_natal"] = True
    product_options["transit"] = bool(existing_transit)
    product_options["western_long_term_transits"] = True
    product_options["product_type"] = "western_long_term_transits_addon"

    meta = chart_doc.setdefault("meta", {})
    meta["product_type"] = "western_long_term_transits_addon"
    meta["data_role"] = "addon"
    meta["addon_type"] = "western_long_term_transits"
    chart_doc["generated_at"] = addon_doc.get("generated_at") or chart_doc.get("generated_at")

    assets = chart_doc.setdefault("assets", {})
    assets["yaml_long_term_transits"] = {
        "available": True,
        "file_name": "long-term-transits.yaml",
        "merge_path": "systems.western.transit_long_term",
    }

    validate_yaml_option_section_consistency(chart_doc)
    chart_yaml_text = yaml.safe_dump(chart_doc, allow_unicode=True, sort_keys=False, width=120)
    chart_prompt_text = LONG_TERM_TRANSITS_ADDON_CHART_PROMPT.strip() + "\n"
    return addon_yaml_text, chart_prompt_text, addon_doc, chart_yaml_text, chart_prompt_text, chart_doc


def _transit_addon_chart_payload(
    *,
    yaml_text: str,
    prompt_text: str,
    chart_doc: dict,
) -> dict[str, object]:
    input_block = chart_doc.get("input") or {}
    try:
        share_yaml_text = build_light_astrology_yaml(yaml_text, doc=chart_doc)
    except Exception:
        share_yaml_text = yaml_text
    try:
        horoscope_svg = optimize_svg(build_horoscope_svg_from_yaml(yaml_text, doc=chart_doc))
    except Exception:
        horoscope_svg = None
    return {
        "buyer_name": str(input_block.get("title") or "").strip() or None,
        "birth_date": str(input_block.get("birth_date") or "").strip(),
        "birth_time": str(input_block.get("birth_time") or input_block.get("calculation_time") or "").strip() or None,
        "birth_place": str(input_block.get("birth_place") or input_block.get("prefecture") or "").strip() or None,
        "options": {
            **(chart_doc.get("product", {}).get("options", {}) or {}),
            "product_type": (
                ((chart_doc.get("product") or {}).get("options") or {}).get("product_type")
                or "western_31days_transit_addon"
            ),
        },
        "yaml_text": yaml_text,
        "prompt_text": prompt_text,
        "share_yaml_text": share_yaml_text,
        "horoscope_svg": horoscope_svg,
        "shichusuimei_svg": None,
    }


def _asteroid_addon_chart_payload(
    *,
    yaml_text: str,
    prompt_text: str,
    chart_doc: dict,
) -> dict[str, object]:
    input_block = chart_doc.get("input") or {}
    try:
        share_yaml_text = build_natal_asteroids_yaml(yaml_text)
    except Exception:
        try:
            share_yaml_text = build_detail_astrology_yaml(yaml_text)
        except Exception:
            share_yaml_text = yaml_text
    try:
        horoscope_svg = optimize_svg(build_horoscope_svg_from_yaml(yaml_text, doc=chart_doc))
    except Exception:
        horoscope_svg = None
    return {
        "buyer_name": str(input_block.get("title") or "").strip() or None,
        "birth_date": str(input_block.get("birth_date") or "").strip(),
        "birth_time": str(input_block.get("birth_time") or input_block.get("calculation_time") or "").strip() or None,
        "birth_place": str(input_block.get("birth_place") or input_block.get("prefecture") or "").strip() or None,
        "options": {**(chart_doc.get("product", {}).get("options", {}) or {}), "product_type": "western_asteroids_addon"},
        "yaml_text": yaml_text,
        "prompt_text": prompt_text,
        "share_yaml_text": share_yaml_text,
        "horoscope_svg": horoscope_svg,
        "shichusuimei_svg": None,
    }


def _long_term_transits_addon_chart_payload(
    *,
    yaml_text: str,
    prompt_text: str,
    chart_doc: dict,
) -> dict[str, object]:
    input_block = chart_doc.get("input") or {}
    try:
        share_yaml_text = build_light_astrology_yaml(
            yaml_text,
            doc=chart_doc,
            include_asteroids=_doc_has_western_asteroids(chart_doc),
        )
    except Exception:
        share_yaml_text = yaml_text
    try:
        horoscope_svg = optimize_svg(build_horoscope_svg_from_yaml(yaml_text, doc=chart_doc))
    except Exception:
        horoscope_svg = None
    return {
        "buyer_name": str(input_block.get("title") or "").strip() or None,
        "birth_date": str(input_block.get("birth_date") or "").strip(),
        "birth_time": str(input_block.get("birth_time") or input_block.get("calculation_time") or "").strip() or None,
        "birth_place": str(input_block.get("birth_place") or input_block.get("prefecture") or "").strip() or None,
        "options": {**(chart_doc.get("product", {}).get("options", {}) or {}), "product_type": "western_long_term_transits_addon"},
        "yaml_text": yaml_text,
        "prompt_text": prompt_text,
        "share_yaml_text": share_yaml_text,
        "horoscope_svg": horoscope_svg,
        "shichusuimei_svg": None,
    }


def _doc_has_western_asteroids(doc: dict) -> bool:
    western = ((doc.get("systems") or {}).get("western") or {})
    asteroids = western.get("asteroids") or {}
    return isinstance(asteroids, dict) and bool(asteroids)


def _shift_years(value: date, years: int) -> date:
    try:
        return value.replace(year=value.year + years)
    except ValueError:
        # うるう年の 2/29 は、対象年に存在しない場合だけ 2/28 に寄せる。
        return value.replace(month=2, day=28, year=value.year + years)


def _parse_transit_start_date(value: str, lang: str = "ja") -> datetime:
    raw = (value or "").strip()
    if not raw:
        raise ValueError(redeem_error(lang, "addon_start_date_required"))
    try:
        selected = date.fromisoformat(raw)
    except ValueError as exc:
        raise ValueError(redeem_error(lang, "addon_start_date_format")) from exc

    today_jst = datetime.now(ZoneInfo("Asia/Tokyo")).date()
    min_date = _shift_years(today_jst, -5)
    max_date = _shift_years(today_jst, 5)
    if not (min_date <= selected <= max_date):
        raise ValueError(redeem_error(
            lang,
            "addon_start_date_range",
            min_date=min_date.isoformat(),
            max_date=max_date.isoformat(),
        ))
    return datetime(selected.year, selected.month, selected.day, tzinfo=ZoneInfo("Asia/Tokyo"))


def _load_addon_base_doc_from_previous_chart_url(
    previous_chart_url: str,
    addon_type: str = "western_31days_transit_addon",
    lang: str = "ja",
) -> dict:
    raw_url = (previous_chart_url or "").strip()
    try:
        parsed = urlparse(raw_url)
    except ValueError as exc:
        raise ValueError(redeem_error(lang, "addon_url_unreadable")) from exc

    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(redeem_error(lang, "addon_url_invalid"))

    token_match = re.fullmatch(r"/chart/([A-Za-z0-9_-]{20,120})(?:\.yaml)?/?", parsed.path or "")
    if not token_match:
        raise ValueError(redeem_error(lang, "addon_url_path_invalid"))

    token = token_match.group(1)
    chart = pg_store.get_chart(token, include_svgs=False)
    if not chart:
        raise ValueError(redeem_error(lang, "addon_url_not_found"))

    expires_at = _chart_expiry(chart)
    if expires_at and datetime.now(timezone.utc) >= expires_at:
        raise ValueError(redeem_error(lang, "addon_url_expired"))

    doc = _load_addon_base_yaml(str(chart.get("yaml_text") or ""), lang)
    try:
        _validate_addon_base_doc(doc, addon_type, lang)
    except ValueError as exc:
        raise ValueError(redeem_error(lang, "addon_url_incompatible")) from exc
    return doc


class NoteTransitRequestError(ValueError):
    def __init__(self, message: str, *, code: str, status_code: int = 400):
        super().__init__(message)
        self.code = code
        self.status_code = status_code


def _require_note_transit_campaign(access_key: str) -> NoteTransitCampaign:
    campaign = get_note_transit_campaign_by_access_key(access_key)
    if campaign is None:
        raise NoteTransitRequestError(
            "このURLは利用できません。noteに記載されたURLを確認してください。",
            code="campaign_not_found",
            status_code=404,
        )
    if not campaign.enabled:
        raise NoteTransitRequestError(
            "このキャンペーンは現在利用できません。",
            code="campaign_disabled",
            status_code=403,
        )
    return campaign


NOTE_TRANSIT_SOURCE_PRODUCT_TYPES = frozenset({
    "western_basic",
    "western_full",
    "western_31days_transit_addon",
    "western_note_transit_addon",
})


def _load_note_transit_source_doc(data_url: str) -> dict:
    raw_url = (data_url or "").strip()
    if not raw_url:
        raise NoteTransitRequestError("データURLを入力してください。", code="url_required")
    try:
        parsed = urlparse(raw_url)
    except ValueError as exc:
        raise NoteTransitRequestError("URL形式が不正です。", code="invalid_url") from exc
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise NoteTransitRequestError(
            "URL形式が不正です。http:// または https:// から始まるURLを入力してください。",
            code="invalid_url",
        )

    token_match = re.fullmatch(r"/chart/([A-Za-z0-9_-]{20,120})(?:\.yaml)?/?", parsed.path or "")
    if not token_match:
        raise NoteTransitRequestError(
            "対応していないURLです。基本版・FULL版・発行済みトランジットのデータURLを入力してください。",
            code="unsupported_url",
        )

    try:
        chart = pg_store.get_chart(token_match.group(1), include_svgs=False)
    except Exception as exc:
        logger.exception("note_transit_source_load_failed url=%s error=%r", raw_url, exc)
        raise NoteTransitRequestError(
            "データ取得に失敗しました。時間をおいて再度お試しください。",
            code="data_fetch_failed",
            status_code=502,
        ) from exc
    if not chart:
        raise NoteTransitRequestError(
            "データを取得できませんでした。URLが正しいか確認してください。",
            code="data_fetch_failed",
            status_code=404,
        )
    chart_options = chart.get("options") or {}
    chart_product_type = chart_options.get("product_type") if isinstance(chart_options, dict) else None
    if chart_product_type and chart_product_type not in NOTE_TRANSIT_SOURCE_PRODUCT_TYPES:
        raise NoteTransitRequestError(
            "対応していないURLです。基本版・FULL版・発行済みトランジットのデータURLを入力してください。",
            code="unsupported_url",
        )

    expires_at = _chart_expiry(chart)
    if expires_at and datetime.now(timezone.utc) >= expires_at:
        raise NoteTransitRequestError(
            "このデータURLの有効期限は終了しています。",
            code="data_fetch_failed",
            status_code=410,
        )
    try:
        doc = _load_addon_base_yaml(str(chart.get("yaml_text") or ""))
        _validate_addon_base_doc(doc, "western_31days_transit_addon")
    except ValueError as exc:
        raise NoteTransitRequestError(
            "対応していないURLです。基本版・FULL版・発行済みトランジットのデータURLを入力してください。",
            code="unsupported_url",
        ) from exc
    return doc


def _load_note_transit_source_yaml(base_yaml: str) -> dict:
    raw_yaml = (base_yaml or "").strip()
    if not raw_yaml:
        raise NoteTransitRequestError(
            "データURLまたはYAMLを入力してください。",
            code="source_required",
        )
    try:
        doc = _load_addon_base_yaml(raw_yaml)
        _validate_addon_base_doc(doc, "western_31days_transit_addon")
    except ValueError as exc:
        raise NoteTransitRequestError(
            f"YAMLを確認してください。{exc}",
            code="invalid_yaml",
        ) from exc

    product = doc.get("product") or {}
    options = product.get("options") or {}
    product_type = options.get("product_type") if isinstance(options, dict) else None
    if product_type and product_type not in NOTE_TRANSIT_SOURCE_PRODUCT_TYPES:
        raise NoteTransitRequestError(
            "対応していないYAMLです。基本版・FULL版・発行済みトランジットのYAMLを貼り付けてください。",
            code="unsupported_yaml",
        )
    return doc


def _resolve_note_transit_source(data_url: str, base_yaml: str) -> tuple[dict, str, str | None]:
    if (data_url or "").strip():
        warning = "URLとYAMLの両方が入力されたため、URLを優先しました。" if (base_yaml or "").strip() else None
        return _load_note_transit_source_doc(data_url), "url", warning
    if (base_yaml or "").strip():
        return _load_note_transit_source_yaml(base_yaml), "yaml", None
    raise NoteTransitRequestError(
        "データURLまたはYAMLを入力してください。",
        code="source_required",
    )


def _save_note_transit_result(
    addon_yaml_text: str,
    *,
    chart_payload: dict[str, object],
) -> tuple[str, datetime]:
    if not os.environ.get("DATABASE_URL"):
        raise NoteTransitRequestError(
            "発行データの保存設定がありません。管理者に連絡してください。",
            code="save_unavailable",
            status_code=503,
        )
    last_exc: Exception | None = None
    for _ in range(3):
        token = secrets.token_urlsafe(24)
        expires_at = _chart_expires_at()
        try:
            pg_store.save_transit_addon_link_and_chart(
                token=token,
                yaml_text=addon_yaml_text,
                expires_at=expires_at,
                chart_payload=chart_payload,
            )
            return token, expires_at
        except Exception as exc:
            last_exc = exc
            logger.warning(
                "note_transit_save_failed token_prefix=%s error_type=%s error=%r",
                token[:8],
                type(exc).__name__,
                exc,
                exc_info=True,
            )
            time.sleep(0.15)
    raise NoteTransitRequestError(
        _public_error_message(
            last_exc or RuntimeError("note transit save failed"),
            fallback="発行データの保存に失敗しました。時間をおいて再度お試しください。",
        ),
        code="save_failed",
        status_code=500,
    )


@app.get("/note-transit/{access_key}", response_class=HTMLResponse)
def note_transit_page(request: Request, access_key: str):
    try:
        campaign = _require_note_transit_campaign(access_key)
    except NoteTransitRequestError as exc:
        return templates.TemplateResponse(
            "note_transit.html",
            {
                "request": request,
                "campaign": None,
                "target_month": "",
                "api_url": "",
                "unavailable_error": str(exc),
            },
            status_code=exc.status_code,
        )
    return templates.TemplateResponse(
        "note_transit.html",
        {
            "request": request,
            "campaign": campaign,
            "target_month": campaign.target_month,
            "api_url": f"/api/note-transit/{access_key}",
            "unavailable_error": None,
        },
    )


@app.post("/api/note-transit/{access_key}", response_class=JSONResponse)
def note_transit_generate(request: Request, access_key: str, payload: dict = Body(default={})):
    try:
        campaign = _require_note_transit_campaign(access_key)
        source_doc, source_type, warning = _resolve_note_transit_source(
            str(payload.get("data_url") or ""),
            str(payload.get("base_yaml") or ""),
        )
        start_dt = datetime(
            campaign.start_date.year,
            campaign.start_date.month,
            campaign.start_date.day,
            tzinfo=ZoneInfo(str(((source_doc.get("input") or {}).get("timezone") or "Asia/Tokyo"))),
        )
        campaign_data = {
            "id": campaign.campaign_id,
            "label": campaign.label,
            "target_month": campaign.target_month,
            "start_date": campaign.start_date.isoformat(),
            "end_date": campaign.end_date.isoformat(),
        }
        (
            result_yaml,
            _addon_prompt_text,
            _addon_doc,
            chart_yaml_text,
            chart_prompt_text,
            chart_doc,
        ) = _build_transit_addon_from_base(
            source_doc,
            transit_start_date=start_dt,
            transit_days=campaign.days,
            extra_meta={
                "campaign_id": campaign.campaign_id,
                "target_month": campaign.target_month,
            },
            extra_options={
                "campaign_id": campaign.campaign_id,
                "target_month": campaign.target_month,
            },
            extra_root={"campaign": campaign_data},
        )
        chart_payload = _transit_addon_chart_payload(
            yaml_text=chart_yaml_text,
            prompt_text=chart_prompt_text,
            chart_doc=chart_doc,
        )
        chart_payload["options"] = {
            **dict(chart_payload["options"]),
            "order_provider": "note",
            "order_strict_check": False,
        }
        token, expires_at = _save_note_transit_result(
            result_yaml,
            chart_payload=chart_payload,
        )
    except NoteTransitRequestError as exc:
        return JSONResponse(
            {"ok": False, "error": str(exc), "code": exc.code},
            status_code=exc.status_code,
        )
    except Exception as exc:
        logger.exception(
            "note_transit_generation_failed campaign_id=%s error=%r",
            campaign.campaign_id,
            exc,
        )
        return JSONResponse(
            {
                "ok": False,
                "error": "トランジット生成に失敗しました。時間をおいて再度お試しください。",
                "code": "generation_failed",
            },
            status_code=500,
        )
    base_url = _public_base_url(request)
    return JSONResponse(
        {
            "ok": True,
            "campaign_id": campaign.campaign_id,
            "target_month": campaign.target_month,
            "start_date": campaign.start_date.isoformat(),
            "end_date": campaign.end_date.isoformat(),
            "result_url": f"{base_url}/chart/{token}",
            "download_url": f"{base_url}/chart/{token}/transit.yaml",
            "expires_at": expires_at.isoformat(),
            "expires_label": _chart_expiry_label(expires_at),
            "source_type": source_type,
            "warning": warning,
            "yaml": result_yaml,
        }
    )


def _transit_addon_expires_at() -> datetime:
    # 38日トランジット addon も /chart/{token} の鑑定データページとして扱うため、
    # 基本版・FULL版と同じ公開寿命にそろえる。
    return _chart_expires_at()


def _existing_addon_chart_result(
    order_code: str, addon_type: str, *, provider: str | None = None
) -> tuple[str, datetime | None] | None:
    try:
        lookup_kwargs = {
            "order_code": order_code,
            "addon_type": addon_type,
        }
        if provider:
            lookup_kwargs["provider"] = provider
        chart = pg_store.get_addon_chart_by_order_code(**lookup_kwargs)
    except Exception as exc:
        logger.exception(
            "existing_addon_chart_lookup_failed order_id=%s addon_type=%s error_type=%s error=%r",
            order_code,
            addon_type,
            type(exc).__name__,
            exc,
        )
        return None
    token = str((chart or {}).get("token") or "").strip()
    if not token:
        return None
    logger.info(
        "redirect_existing_addon_chart order_id=%s addon_type=%s token_prefix=%s",
        order_code,
        addon_type,
        token[:8],
    )
    return token, _chart_expiry(chart or {})


def _redeem_and_save_transit_addon_or_raise(
    order_code: str,
    order_provider: str,
    addon_type: str,
    yaml_text: str,
    *,
    chart_payload: dict[str, object] | None = None,
    lang: str = "ja",
) -> tuple[str, datetime]:
    if not os.environ.get("DATABASE_URL"):
        raise ValueError(redeem_error(lang, "addon_service_unavailable"))
    order_code_clean = _normalize_stores_order_no(order_code)
    if not order_code_clean:
        raise ValueError(redeem_error(lang, "order_required"))
    if not _is_valid_order_code(order_code_clean):
        raise ValueError(redeem_error(lang, "order_format"))
    order_provider_clean = _resolve_order_provider(order_code_clean, order_provider)
    policy = _get_order_check_policy(order_provider_clean)
    if order_provider_clean not in ORDER_PROVIDERS:
        _log_order_check(
            provider=order_provider_clean,
            order_id=order_code_clean,
            strict_check=bool(policy["strict"]),
            check_result="provider_unknown",
            reason="provider could not be resolved",
        )
        raise ValueError(redeem_error(
            lang, "order_not_verified", order_code=order_code_clean
        ))
    if order_provider_clean == "gumroad":
        _log_order_check(
            provider=order_provider_clean,
            order_id=order_code_clean,
            strict_check=True,
            check_result="unsupported",
            reason="gumroad product tags are only mapped for western_basic/western_full",
        )
        raise ValueError(redeem_error(lang, "gumroad_addon_not_allowed"))

    last_exc: Exception | None = None
    for _ in range(3):
        token = secrets.token_urlsafe(24)
        expires_at = _transit_addon_expires_at()
        try:
            # addonは常にstrict照合。非strictなのはgumroadだけで、それは上で弾いている。
            status, order_row = pg_store.redeem_addon_order_and_save_transit_link(
                order_code=order_code_clean,
                provider=order_provider_clean,
                addon_type=addon_type,
                token=token,
                yaml_text=yaml_text,
                expires_at=expires_at,
                chart_payload=chart_payload,
            )
            if status == "not_found" and _truthy(os.getenv("STORES_MAIL_SYNC_ON_SUBMIT", "1")):
                _sync_stores_orders_for_lookup()
                status, order_row = pg_store.redeem_addon_order_and_save_transit_link(
                    order_code=order_code_clean,
                    provider=order_provider_clean,
                    addon_type=addon_type,
                    token=token,
                    yaml_text=yaml_text,
                    expires_at=expires_at,
                    chart_payload=chart_payload,
                )
        except Exception as exc:
            last_exc = exc
            logger.warning(
                "transit_addon_save_transient_error order_id=%s addon_type=%s error_type=%s error=%r",
                order_code_clean,
                addon_type,
                type(exc).__name__,
                exc,
                exc_info=True,
            )
            time.sleep(0.15)
            continue

        _log_order_check(
            provider=order_provider_clean,
            order_id=order_code_clean,
            strict_check=bool(policy["strict"]),
            check_result=status,
            reason="stores strict check" if policy["strict"] else f"{_provider_label(order_provider_clean)} relaxed check",
        )

        if status == "ok":
            if not product_catalog.verified_identity((order_row or {}).get("product_type"), (order_row or {}).get("sku")) and not _order_row_skips_product_check(order_row):
                raise ValueError(redeem_error(lang, "product_unverified"))
            return token, expires_at
        if status == "product_unverified":
            raise ValueError(redeem_error(lang, "product_unverified"))
        if status == "not_found":
            raise ValueError(redeem_error(
                lang, "order_not_found", order_code=order_code_clean
            ))
        if status == "already_used":
            existing = _existing_addon_chart_result(
                order_code_clean, addon_type, provider=order_provider_clean
            )
            if existing:
                return existing
            raise ValueError(redeem_error(
                lang, "addon_order_already_used", order_code=order_code_clean
            ))
        if status == "product_mismatch":
            purchased_type = (order_row or {}).get("product_type")
            raise ValueError(redeem_error(
                lang,
                "addon_product_mismatch",
                purchased_product=_product_label_for_lang(purchased_type, lang),
                requested_product=_product_label_for_lang(addon_type, lang),
            ))
        raise ValueError(redeem_error(lang, "order_verification_unknown"))

    if last_exc:
        existing = _existing_addon_chart_result(
            order_code_clean, addon_type, provider=order_provider_clean
        )
        if existing:
            return existing
        message = redeem_error(lang, "transit_addon_save_failed")
        if lang == "ja":
            message = _public_error_message(last_exc, fallback=message)
        raise ValueError(message) from last_exc
    raise ValueError(redeem_error(lang, "transit_addon_save_failed"))


def _redeem_and_save_chart_addon_or_raise(
    order_code: str,
    order_provider: str,
    addon_type: str,
    *,
    chart_payload: dict[str, object],
    lang: str = "ja",
) -> tuple[str, datetime]:
    if not os.environ.get("DATABASE_URL"):
        raise ValueError(redeem_error(lang, "addon_service_unavailable"))
    order_code_clean = _normalize_stores_order_no(order_code)
    if not order_code_clean:
        raise ValueError(redeem_error(lang, "order_required"))
    if not _is_valid_order_code(order_code_clean):
        raise ValueError(redeem_error(lang, "order_format"))
    order_provider_clean = _resolve_order_provider(order_code_clean, order_provider)
    policy = _get_order_check_policy(order_provider_clean)
    if order_provider_clean not in ORDER_PROVIDERS:
        _log_order_check(
            provider=order_provider_clean,
            order_id=order_code_clean,
            strict_check=bool(policy["strict"]),
            check_result="provider_unknown",
            reason="provider could not be resolved",
        )
        raise ValueError(redeem_error(
            lang, "order_not_verified", order_code=order_code_clean
        ))
    if order_provider_clean == "gumroad":
        _log_order_check(
            provider=order_provider_clean,
            order_id=order_code_clean,
            strict_check=True,
            check_result="unsupported",
            reason="gumroad product tags are only mapped for western_basic/western_full",
        )
        raise ValueError(redeem_error(lang, "gumroad_addon_not_allowed"))

    last_exc: Exception | None = None
    for _ in range(3):
        token = secrets.token_urlsafe(24)
        expires_at = _chart_expires_at()
        try:
            # addonは常にstrict照合。非strictなのはgumroadだけで、それは上で弾いている。
            status, order_row = pg_store.redeem_addon_order_and_save_chart(
                order_code=order_code_clean,
                provider=order_provider_clean,
                addon_type=addon_type,
                token=token,
                expires_at=expires_at,
                chart_payload=chart_payload,
            )
            if status == "not_found" and _truthy(os.getenv("STORES_MAIL_SYNC_ON_SUBMIT", "1")):
                _sync_stores_orders_for_lookup()
                status, order_row = pg_store.redeem_addon_order_and_save_chart(
                    order_code=order_code_clean,
                    provider=order_provider_clean,
                    addon_type=addon_type,
                    token=token,
                    expires_at=expires_at,
                    chart_payload=chart_payload,
                )
        except Exception as exc:
            last_exc = exc
            logger.warning(
                "chart_addon_save_transient_error order_id=%s addon_type=%s error_type=%s error=%r",
                order_code_clean,
                addon_type,
                type(exc).__name__,
                exc,
                exc_info=True,
            )
            time.sleep(0.15)
            continue

        _log_order_check(
            provider=order_provider_clean,
            order_id=order_code_clean,
            strict_check=bool(policy["strict"]),
            check_result=status,
            reason="stores strict check" if policy["strict"] else f"{_provider_label(order_provider_clean)} relaxed check",
        )

        if status == "ok":
            if not product_catalog.verified_identity((order_row or {}).get("product_type"), (order_row or {}).get("sku")) and not _order_row_skips_product_check(order_row):
                raise ValueError(redeem_error(lang, "product_unverified"))
            return token, expires_at
        if status == "product_unverified":
            raise ValueError(redeem_error(lang, "product_unverified"))
        if status == "not_found":
            raise ValueError(redeem_error(
                lang, "order_not_found", order_code=order_code_clean
            ))
        if status == "already_used":
            existing = _existing_addon_chart_result(
                order_code_clean, addon_type, provider=order_provider_clean
            )
            if existing:
                return existing
            raise ValueError(redeem_error(
                lang, "addon_order_already_used", order_code=order_code_clean
            ))
        if status == "product_mismatch":
            purchased_type = (order_row or {}).get("product_type")
            raise ValueError(redeem_error(
                lang,
                "addon_product_mismatch",
                purchased_product=_product_label_for_lang(purchased_type, lang),
                requested_product=_product_label_for_lang(addon_type, lang),
            ))
        raise ValueError(redeem_error(lang, "order_verification_unknown"))

    if last_exc:
        existing = _existing_addon_chart_result(
            order_code_clean, addon_type, provider=order_provider_clean
        )
        if existing:
            return existing
        message = redeem_error(lang, "addon_save_failed")
        if lang == "ja":
            message = _public_error_message(last_exc, fallback=message)
        raise ValueError(message) from last_exc
    raise ValueError(redeem_error(lang, "addon_save_failed"))


YEARS_ADDON_STORES_ONLY_MESSAGES = {
    "ja": "四柱推命の年運アドオンは STORES でご購入いただいた注文番号でのみ発行できます。",
    "en": "The Four Pillars annual add-on can only be issued for orders purchased on STORES.",
    "es": "El complemento anual de Cuatro Pilares solo se emite para pedidos comprados en STORES.",
    "de": "Das Vier-Säulen-Jahres-Add-on wird nur für Bestellungen aus STORES ausgestellt.",
}


FULL_ANNUAL_START_MAX_OFFSET = 100  # 年運アドオンと同じ（生まれ年〜生まれ年＋100年）


def _parse_full_annual_start_year(value: str, birth_date: str, lang: str) -> tuple[int | None, str | None]:
    """四柱推命FULL版の年運の開始年。空欄は今年から（従来どおり）。"""
    raw = (value or "").strip()
    if not raw:
        return None, None
    messages = {
        "format": {"ja": "年運の開始年は西暦4桁で入力してください（例：2026）。",
                   "en": "Enter the first forecast year as four digits (e.g. 2026)."},
        "range": {"ja": "年運の開始年は {lo}年〜{hi}年の範囲で入力してください。",
                  "en": "Choose a first forecast year between {lo} and {hi}."},
    }
    pick = lambda key: messages[key].get(lang) or messages[key]["en"]
    if not re.fullmatch(r"\d{4}", raw):
        return None, pick("format")
    year = int(raw)
    try:
        birth_year = int(str(birth_date or "").strip()[:4])
    except ValueError:
        return year, None  # 生年月日の誤りは既存の入力検査で知らせる
    lo, hi = birth_year, birth_year + FULL_ANNUAL_START_MAX_OFFSET
    if not lo <= year <= hi:
        return None, pick("range").format(lo=lo, hi=hi)
    return year, None


def _parse_annual_start_year(value: str, info: dict) -> int:
    raw = (value or "").strip()
    if not raw:
        if info.get("default_start_year") is None:
            raise YearsAddonError("開始年を西暦で入力してください。")
        return int(info["default_start_year"])
    if not re.fullmatch(r"\d{4}", raw):
        raise YearsAddonError("開始年は西暦4桁で入力してください（例：2036）。")
    return int(raw)


def _years_addon_chart_payload(*, chart_doc: dict, addon_type: str) -> dict[str, object]:
    """「FULL版＋追加した年」の鑑定ページとして保存する内容（ホロスコープのアドオンと同じ形）。"""
    input_block = chart_doc.get("input") or {}
    yaml_text = yaml.safe_dump(chart_doc, allow_unicode=True, sort_keys=False, width=120)
    try:
        shichusuimei_svg = optimize_svg(build_shichusuimei_svg_from_yaml(yaml_text, doc=chart_doc))
    except Exception:
        shichusuimei_svg = None
    return {
        "buyer_name": str(input_block.get("title") or "").strip() or None,
        "birth_date": str(input_block.get("birth_date") or "").strip(),
        "birth_time": str(input_block.get("birth_time") or input_block.get("calculation_time") or "").strip() or None,
        "birth_place": str(input_block.get("birth_place") or input_block.get("prefecture") or "").strip() or None,
        "options": {**((chart_doc.get("product") or {}).get("options") or {}), "product_type": addon_type},
        "yaml_text": yaml_text,
        "prompt_text": build_prompt_for_doc(chart_doc, include_shichusuimei=True),
        "share_yaml_text": yaml_text,
        "horoscope_svg": None,
        "shichusuimei_svg": shichusuimei_svg,
    }


def _issue_shichu_years_addon(
    request: Request,
    *,
    form: dict[str, str],
    addon_type: str,
    order_code: str,
    order_provider: str,
    payhip_metadata: dict[str, str],
    lang: str,
):
    """四柱推命 年運アドオン：FULL版原本から計算・照合し、成功したときだけ注文を消込して保存する。"""
    base_yaml = form.get("base_yaml") or ""
    previous_chart_url = form.get("previous_chart_url") or ""
    if not base_yaml.strip() and not previous_chart_url.strip():
        return _addon_form_response(request, form=form, error=redeem_error(lang, "addon_base_required"), status_code=400)
    order_provider_clean = _resolve_order_provider(_normalize_stores_order_no(order_code), order_provider)
    if order_provider_clean != "stores":
        # FULL版と同じく STORES 専売（2026-10-12 決定）。
        return _addon_form_response(
            request, form=form, status_code=400,
            error=YEARS_ADDON_STORES_ONLY_MESSAGES.get(lang, YEARS_ADDON_STORES_ONLY_MESSAGES["ja"]),
        )
    doc = (
        _load_addon_base_yaml(base_yaml, lang)
        if base_yaml.strip()
        else _load_addon_base_doc_from_previous_chart_url(previous_chart_url, addon_type, lang)
    )
    _validate_addon_base_doc(doc, addon_type, lang)
    info = full_base_info(doc)
    start_year = _parse_annual_start_year(form.get("annual_start_year") or "", info)
    engine_args = _shichu_engine_args_from_base(doc, _addon_args_from_base_doc(doc, lang))
    # 計算・元の FULL 版との照合・統合はここで完了させ、失敗したら注文を消込しない。
    _addon_yaml, _addon_prompt, addon_doc = build_years_addon(doc, addon_type, start_year, engine_args=engine_args)
    chart_doc = merge_years_into_full(doc, addon_doc, addon_type)
    chart_payload = _years_addon_chart_payload(chart_doc=chart_doc, addon_type=addon_type)
    chart_payload["options"] = {
        **dict(chart_payload["options"]),
        "order_provider": order_provider_clean,
        "order_strict_check": _get_order_check_policy(order_provider_clean)["strict"],
        **payhip_metadata,
    }
    token, _expires_at = _redeem_and_save_chart_addon_or_raise(
        order_code, order_provider, addon_type, chart_payload=chart_payload, lang=lang,
    )
    return RedirectResponse(_chart_redirect_url(token, lang=lang), status_code=303)


def _redeem_addon_order_or_raise(
    order_code: str,
    order_provider: str,
    addon_type: str,
    *,
    lang: str = "ja",
) -> str:
    order_code_clean = _normalize_stores_order_no(order_code)
    if not order_code_clean:
        raise ValueError(redeem_error(lang, "order_required"))
    if not _is_valid_order_code(order_code_clean):
        raise ValueError(redeem_error(lang, "order_format"))
    order_provider_clean = _resolve_order_provider(order_code_clean, order_provider)
    policy = _get_order_check_policy(order_provider_clean)
    if order_provider_clean not in ORDER_PROVIDERS:
        _log_order_check(
            provider=order_provider_clean,
            order_id=order_code_clean,
            strict_check=bool(policy["strict"]),
            check_result="provider_unknown",
            reason="provider could not be resolved",
        )
        raise ValueError(redeem_error(
            lang, "order_not_verified", order_code=order_code_clean
        ))
    if order_provider_clean == "gumroad":
        _log_order_check(
            provider=order_provider_clean,
            order_id=order_code_clean,
            strict_check=True,
            check_result="unsupported",
            reason="gumroad product tags are only mapped for western_basic/western_full",
        )
        raise ValueError(redeem_error(lang, "gumroad_addon_not_allowed"))
    if not os.environ.get("DATABASE_URL"):
        raise ValueError(redeem_error(lang, "addon_service_unavailable"))

    try:
        # addonは常にstrict照合。非strictなのはgumroadだけで、それは上で弾いている。
        status, order_row = pg_store.redeem_addon_order(
            order_code=order_code_clean,
            provider=order_provider_clean,
            addon_type=addon_type,
        )
        if status == "not_found" and _truthy(os.getenv("STORES_MAIL_SYNC_ON_SUBMIT", "1")):
            _sync_stores_orders_for_lookup()
            status, order_row = pg_store.redeem_addon_order(
                order_code=order_code_clean,
                provider=order_provider_clean,
                addon_type=addon_type,
            )
    except Exception as exc:
        logger.exception(
            "addon_order_check_failed order_id=%s addon_type=%s error_type=%s error=%r",
            order_code_clean,
            addon_type,
            type(exc).__name__,
            exc,
        )
        message = redeem_error(lang, "order_verification_failed")
        if lang == "ja":
            message = _public_error_message(exc, fallback=message)
        raise ValueError(message) from exc

    _log_order_check(
        provider=order_provider_clean,
        order_id=order_code_clean,
        strict_check=bool(policy["strict"]),
        check_result=status,
        reason="stores strict check" if policy["strict"] else f"{_provider_label(order_provider_clean)} relaxed check",
    )

    if status == "ok":
        if not product_catalog.verified_identity((order_row or {}).get("product_type"), (order_row or {}).get("sku")) and not _order_row_skips_product_check(order_row):
            raise ValueError(redeem_error(lang, "product_unverified"))
        return order_code_clean
    if status == "product_unverified":
        raise ValueError(redeem_error(lang, "product_unverified"))
    if status == "not_found":
        raise ValueError(redeem_error(
            lang, "order_not_found", order_code=order_code_clean
        ))
    if status == "already_used":
        raise ValueError(redeem_error(
            lang, "addon_order_already_used", order_code=order_code_clean
        ))
    if status == "product_mismatch":
        purchased_type = (order_row or {}).get("product_type")
        raise ValueError(redeem_error(
            lang,
            "addon_product_mismatch",
            purchased_product=_product_label_for_lang(purchased_type, lang),
            requested_product=_product_label_for_lang(addon_type, lang),
        ))
    raise ValueError(redeem_error(lang, "order_verification_unknown"))


@app.get("/admin/addon/new", response_class=HTMLResponse)
def addon_new(request: Request):
    return _addon_form_response(request, form=_addon_initial_form_from_request(request))


@app.get("/addon/new", response_class=HTMLResponse)
def public_addon_new(request: Request):
    return _addon_form_response(request, form=_addon_initial_form_from_request(request))


@app.post("/admin/addon/generate", response_class=HTMLResponse)
@app.post("/addon/generate", response_class=HTMLResponse)
def addon_generate(
    request: Request,
    addon_type: str = Form("western_asteroids_addon"),
    order_code: str = Form(""),
    order_provider: str = Form(""),
    payhip_email: str = Form(""),
    payhip_product_code: str = Form(""),
    payhip_order_id: str = Form(""),
    base_yaml: str = Form(""),
    previous_chart_url: str = Form(""),
    transit_start_date: str = Form(""),
    annual_start_year: str = Form(""),
):
    # Real ASGI requests always include query_string. Some established unit
    # tests call this handler with a minimal Request scope, so retain the
    # historical Japanese default for those internal/direct calls.
    lang = _resolve_lang(request) if "query_string" in request.scope else "ja"
    form = {
        "addon_type": addon_type,
        "order_code": order_code,
        "order_provider": order_provider,
        "payhip_email": payhip_email,
        "payhip_product_code": payhip_product_code,
        "payhip_order_id": payhip_order_id,
        "base_yaml": base_yaml,
        "previous_chart_url": previous_chart_url,
        "transit_start_date": transit_start_date,
        "annual_start_year": annual_start_year,
    }
    if addon_type not in {item["value"] for item in ADDON_FORM_OPTIONS}:
        return _addon_form_response(
            request, form=form, error=redeem_error(lang, "addon_type_invalid"), status_code=400
        )
    requested_provider = (order_provider or "").strip().lower()
    payhip_metadata: dict[str, str] = {}
    order_code_for_redeem = order_code
    order_provider_for_redeem = order_provider
    if not requested_provider:
        (
            auto_provider,
            auto_order_code,
            auto_error,
            auto_error_status,
            provider_candidates,
        ) = _auto_resolve_addon_purchase(order_code, addon_type, lang=lang)
        if auto_error:
            return _addon_form_response(
                request,
                form=form,
                error=auto_error,
                provider_candidates=provider_candidates,
                status_code=auto_error_status,
            )
        order_provider_for_redeem = auto_provider
        order_code_for_redeem = auto_order_code
    elif requested_provider == "payhip" and payhip_order_id.strip():
        payhip_metadata, payhip_error = _payhip_metadata_from_form(
            payhip_email=payhip_email,
            payhip_product_code=payhip_product_code,
            payhip_order_id=payhip_order_id,
            expected_product_type=addon_type,
            lang=lang,
        )
        if payhip_error:
            return _addon_form_response(request, form=form, error=payhip_error, status_code=400)
        order_code_for_redeem, _payhip_order_row, payhip_order_error, payhip_order_error_status = _resolve_payhip_order_from_metadata(
            payhip_metadata, lang=lang
        )
        if payhip_order_error:
            return _addon_form_response(request, form=form, error=payhip_order_error, status_code=payhip_order_error_status)
        order_provider_for_redeem = "payhip"
    elif requested_provider == "payhip":
        # The provider-collision step submits the common reference field.
        # Existing Payhip-specific URLs continue to submit payhip_order_id.
        order_code_for_redeem = order_code
        order_provider_for_redeem = "payhip"
    elif requested_provider == "coconala":
        (
            order_code_for_redeem,
            _coconala_order_row,
            coconala_order_error,
            coconala_order_error_status,
        ) = _resolve_coconala_order_from_buyer(
            buyer_reference=order_code,
            product_type=addon_type,
            lang=lang,
        )
        if coconala_order_error:
            return _addon_form_response(
                request,
                form=form,
                error=coconala_order_error,
                status_code=coconala_order_error_status,
            )
        order_provider_for_redeem = "coconala"
    try:
        if addon_type in YEARS_ADDON_TYPES:
            return _issue_shichu_years_addon(
                request,
                form=form,
                addon_type=addon_type,
                order_code=order_code_for_redeem,
                order_provider=order_provider_for_redeem,
                payhip_metadata=payhip_metadata,
                lang=lang,
            )
        if addon_type == "western_asteroids_addon":
            if not base_yaml.strip() and not previous_chart_url.strip():
                return _addon_form_response(
                    request,
                    form=form,
                    error=redeem_error(lang, "addon_base_required"),
                    status_code=400,
                )
            doc = (
                _load_addon_base_yaml(base_yaml, lang)
                if base_yaml.strip()
                else _load_addon_base_doc_from_previous_chart_url(previous_chart_url, addon_type, lang)
            )
            (
                _addon_yaml_text,
                _addon_prompt_text,
                _addon_doc,
                chart_yaml_text,
                chart_prompt_text,
                chart_doc,
            ) = _build_asteroid_addon_from_base(doc, lang)
            chart_payload = _asteroid_addon_chart_payload(
                yaml_text=chart_yaml_text,
                prompt_text=chart_prompt_text,
                chart_doc=chart_doc,
            )
            order_provider_clean = _resolve_order_provider(_normalize_stores_order_no(order_code_for_redeem), order_provider_for_redeem)
            chart_payload["options"] = {
                **dict(chart_payload["options"]),
                "order_provider": order_provider_clean,
                "order_strict_check": _get_order_check_policy(order_provider_clean)["strict"],
                **payhip_metadata,
            }
            token, _expires_at = _redeem_and_save_chart_addon_or_raise(
                order_code_for_redeem,
                order_provider_for_redeem,
                addon_type,
                chart_payload=chart_payload,
                lang=lang,
            )
            return RedirectResponse(_chart_redirect_url(token, lang=lang), status_code=303)
        if addon_type == "western_31days_transit_addon":
            if not base_yaml.strip() and not previous_chart_url.strip():
                return _addon_form_response(
                    request,
                    form=form,
                    error=redeem_error(lang, "addon_base_required"),
                    status_code=400,
                )
            doc = (
                _load_addon_base_yaml(base_yaml, lang)
                if base_yaml.strip()
                else _load_addon_base_doc_from_previous_chart_url(previous_chart_url, addon_type, lang)
            )
            start_dt = _parse_transit_start_date(transit_start_date, lang)
            (
                result_yaml,
                _addon_prompt_text,
                _addon_doc,
                chart_yaml_text,
                chart_prompt_text,
                chart_doc,
            ) = _build_transit_addon_from_base(
                doc,
                transit_start_date=start_dt,
                lang=lang,
            )
            chart_payload = _transit_addon_chart_payload(
                yaml_text=chart_yaml_text,
                prompt_text=chart_prompt_text,
                chart_doc=chart_doc,
            )
            order_provider_clean = _resolve_order_provider(_normalize_stores_order_no(order_code_for_redeem), order_provider_for_redeem)
            chart_payload["options"] = {
                **dict(chart_payload["options"]),
                "order_provider": order_provider_clean,
                "order_strict_check": _get_order_check_policy(order_provider_clean)["strict"],
                **payhip_metadata,
            }
            token, _expires_at = _redeem_and_save_transit_addon_or_raise(
                order_code_for_redeem,
                order_provider_for_redeem,
                addon_type,
                result_yaml,
                chart_payload=chart_payload,
                lang=lang,
            )
            return RedirectResponse(_chart_redirect_url(token, lang=lang), status_code=303)
        if addon_type == "western_long_term_transits_addon":
            if not base_yaml.strip() and not previous_chart_url.strip():
                return _addon_form_response(
                    request,
                    form=form,
                    error=redeem_error(lang, "addon_base_required"),
                    status_code=400,
                )
            doc = (
                _load_addon_base_yaml(base_yaml, lang)
                if base_yaml.strip()
                else _load_addon_base_doc_from_previous_chart_url(previous_chart_url, addon_type, lang)
            )
            start_dt = _parse_transit_start_date(transit_start_date, lang)
            (
                result_yaml,
                _addon_prompt_text,
                _addon_doc,
                chart_yaml_text,
                chart_prompt_text,
                chart_doc,
            ) = _build_long_term_transits_addon_from_base(
                doc,
                transit_start_date=start_dt,
                lang=lang,
            )
            chart_payload = _long_term_transits_addon_chart_payload(
                yaml_text=chart_yaml_text,
                prompt_text=chart_prompt_text,
                chart_doc=chart_doc,
            )
            order_provider_clean = _resolve_order_provider(_normalize_stores_order_no(order_code_for_redeem), order_provider_for_redeem)
            chart_payload["options"] = {
                **dict(chart_payload["options"]),
                "order_provider": order_provider_clean,
                "order_strict_check": _get_order_check_policy(order_provider_clean)["strict"],
                **payhip_metadata,
            }
            token, _expires_at = _redeem_and_save_transit_addon_or_raise(
                order_code_for_redeem,
                order_provider_for_redeem,
                addon_type,
                result_yaml,
                chart_payload=chart_payload,
                lang=lang,
            )
            return RedirectResponse(_chart_redirect_url(token, lang=lang), status_code=303)
        if not base_yaml.strip():
            return _addon_form_response(
                request, form=form, error=redeem_error(lang, "addon_yaml_required"), status_code=400
            )
        doc = _load_addon_base_yaml(base_yaml, lang)
        result_yaml = _build_addon_yaml_from_base(doc, addon_type, lang=lang)
        _redeem_addon_order_or_raise(
            order_code_for_redeem,
            order_provider_for_redeem,
            addon_type,
            lang=lang,
        )
    except Exception as exc:
        return _addon_form_response(request, form=form, error=str(exc), status_code=400)
    return _addon_form_response(request, form=form, result_yaml=result_yaml)


def _load_transit_addon_link(token: str) -> tuple[dict | None, bool]:
    if not re.fullmatch(r"[A-Za-z0-9_-]{20,120}", token):
        raise HTTPException(status_code=404, detail="transit addon not found")
    link = pg_store.get_transit_addon_link(token)
    if not link:
        raise HTTPException(status_code=404, detail="transit addon not found")
    expires_at = _chart_expiry(link)
    expired = bool(expires_at and datetime.now(timezone.utc) >= expires_at)
    return link, expired


@app.get("/addon/transit/{token}.yaml", response_class=PlainTextResponse)
@app.get("/admin/addon/transit/{token}.yaml", response_class=PlainTextResponse)
def transit_addon_yaml(token: str):
    link, expired = _load_transit_addon_link(token)
    if expired:
        return PlainTextResponse("このトランジットデータの有効期限は終了しました。\n", status_code=410)
    response = PlainTextResponse(str((link or {}).get("yaml_text") or ""), media_type="text/yaml; charset=utf-8")
    response.headers["Content-Disposition"] = 'attachment; filename="nanami-transit-addon.yaml"'
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return response


@app.get("/addon/transit/{token}", response_class=HTMLResponse)
@app.get("/admin/addon/transit/{token}", response_class=HTMLResponse)
def transit_addon_page(request: Request, token: str):
    link, expired = _load_transit_addon_link(token)
    expires_at = _chart_expiry(link or {})
    return templates.TemplateResponse(
        "transit_addon_page.html",
        {
            "request": request,
            "expired": expired,
            "yaml_text": "" if expired else str((link or {}).get("yaml_text") or ""),
            "expires_label": _chart_expiry_label(expires_at),
            "download_url": f"/addon/transit/{token}.yaml",
        },
        status_code=410 if expired else 200,
    )


@app.get("/addon/long-term-transits/{token}.yaml", response_class=PlainTextResponse)
@app.get("/admin/addon/long-term-transits/{token}.yaml", response_class=PlainTextResponse)
def long_term_transits_addon_yaml(token: str):
    link, expired = _load_transit_addon_link(token)
    if expired:
        return PlainTextResponse("この長期トランジットデータの有効期限は終了しました。\n", status_code=410)
    response = PlainTextResponse(str((link or {}).get("yaml_text") or ""), media_type="text/yaml; charset=utf-8")
    response.headers["Content-Disposition"] = 'attachment; filename="nanami-long-term-transits-addon.yaml"'
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return response


@app.get("/addon/long-term-transits/{token}", response_class=HTMLResponse)
@app.get("/admin/addon/long-term-transits/{token}", response_class=HTMLResponse)
def long_term_transits_addon_page(request: Request, token: str):
    link, expired = _load_transit_addon_link(token)
    chart = pg_store.get_chart(token, include_svgs=False)
    if chart and not expired:
        chart_expires_at = _chart_expiry(chart)
        if not chart_expires_at or datetime.now(timezone.utc) < chart_expires_at:
            return RedirectResponse(f"/chart/{token}", status_code=303)
    expires_at = _chart_expiry(link or {})
    return templates.TemplateResponse(
        "long_term_transits_addon_page.html",
        {
            "request": request,
            "expired": expired,
            "yaml_text": "" if expired else str((link or {}).get("yaml_text") or ""),
            "expires_label": _chart_expiry_label(expires_at),
            "download_url": f"/addon/long-term-transits/{token}.yaml",
            "expired_message": "この長期トランジットデータの有効期限は終了しました。",
        },
        status_code=410 if expired else 200,
    )


# ─── 共通ヘルパー ────────────────────────────────────────────────

def _chart_product_type(options: dict) -> str | None:
    product_type = options.get("product_type") if isinstance(options, dict) else None
    if product_type:
        return str(product_type)
    if not isinstance(options, dict):
        return None
    if options.get("shichusuimei") and not options.get("western_natal"):
        return "shichu"
    if options.get("transit") or options.get("asteroids"):
        return "western_full"
    if options.get("western_natal"):
        return "western_basic"
    return None


def _chart_has_western_natal(chart: dict, *, doc: dict | None = None) -> bool:
    options = chart.get("options") or {}
    if bool(options.get("western_natal")):
        return True
    doc = doc if isinstance(doc, dict) else {}
    western = ((doc.get("systems") or {}).get("western") or {})
    return isinstance(western.get("natal"), dict) and bool(western.get("natal"))


def _chart_has_31day_transit(chart: dict, *, doc: dict | None = None) -> bool:
    options = chart.get("options") or {}
    if options.get("transit_days") in {31, 38} or bool(options.get("transit_31days_summary")):
        return True
    if bool(options.get("transit")) and options.get("product_type") in {"western_31days_transit_addon", "western_note_transit_addon"}:
        return True
    doc = doc if isinstance(doc, dict) else {}
    western = ((doc.get("systems") or {}).get("western") or {})
    transit = western.get("transit") or {}
    if not isinstance(transit, dict):
        return False
    daily = transit.get("daily")
    if isinstance(daily, list) and len(daily) >= 31:
        return True
    period = transit.get("period") or {}
    return period.get("days") in {31, 38}


def _chart_has_western_asteroids(chart: dict, *, doc: dict | None = None) -> bool:
    options = chart.get("options") or {}
    if bool(options.get("asteroids")):
        return True
    doc = doc if isinstance(doc, dict) else {}
    western = ((doc.get("systems") or {}).get("western") or {})
    asteroids = western.get("asteroids") or {}
    return isinstance(asteroids, dict) and bool(asteroids)


def _chart_expiry(chart: dict) -> datetime | None:
    if _chart_has_no_expiry(chart):
        return None
    expires_at = chart.get("expires_at")
    if isinstance(expires_at, datetime):
        return expires_at if expires_at.tzinfo else expires_at.replace(tzinfo=timezone.utc)
    if isinstance(expires_at, str) and expires_at.strip():
        try:
            parsed = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    created_at = chart.get("created_at")
    if isinstance(created_at, datetime):
        base = created_at if created_at.tzinfo else created_at.replace(tzinfo=timezone.utc)
        return base + timedelta(days=CHART_EXPIRES_DAYS)
    if isinstance(created_at, str) and created_at.strip():
        try:
            parsed = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
            base = parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
            return base + timedelta(days=CHART_EXPIRES_DAYS)
        except ValueError:
            return None
    return None


def _chart_expiry_label(expires_at: datetime | None) -> str:
    if not expires_at:
        return "発行から365日間"
    dt = expires_at.astimezone(ZoneInfo("Asia/Tokyo"))
    return f"{dt.year}年{dt.month}月{dt.day}日 {dt.hour:02d}:{dt.minute:02d}まで"


def _chart_zip_filename(token: str) -> str:
    safe_token = re.sub(r"[^A-Za-z0-9_-]", "", token)[:32] or "data"
    return f"nanami_chart_{safe_token}.zip"


def _chart_share_yaml_text(chart: dict, *, doc: dict | None = None) -> str:
    yaml_text = chart["yaml_text"]
    chart_doc = doc if isinstance(doc, dict) else None
    if chart_doc is None:
        try:
            loaded_doc = yaml.safe_load(yaml_text) or {}
            chart_doc = loaded_doc if isinstance(loaded_doc, dict) else {}
        except Exception:
            chart_doc = None
    has_western_natal = _chart_has_western_natal(chart, doc=chart_doc)
    has_western_asteroids = _chart_has_western_asteroids(chart, doc=chart_doc)
    has_31day_transit = _chart_has_31day_transit(chart, doc=chart_doc)
    full_like_western = has_western_natal and has_31day_transit
    long_term_like_western = has_western_natal and has_long_term_transits(doc=chart_doc)
    asteroid_like_western = has_western_natal and has_western_asteroids
    if full_like_western or long_term_like_western:
        return build_light_astrology_yaml(
            yaml_text,
            doc=chart_doc,
            include_asteroids=long_term_like_western and has_western_asteroids,
        )
    return yaml_text


def _chart_ai_paste_text(
    chart: dict,
    share_yaml_text: str | None = None,
    *,
    doc: dict | None = None,
    lang: str | None = None,
) -> str:
    yaml_text = share_yaml_text or chart.get("share_yaml_text") or chart.get("yaml_text") or ""
    locale = lang if lang in SUPPORTED_LANGS else str((chart.get("options") or {}).get("product_locale") or "ja")
    prompt_text = _chart_prompt_for_yaml_text(chart, str(yaml_text), fallback_doc=doc, lang=locale).rstrip()
    yaml_labels = {
        "en": "The YAML data follows.",
        "es": "A continuación se incluyen los datos YAML.",
        "de": "Anschließend folgen die YAML-Daten.",
        "ja": "以下がYAMLデータです。",
    }
    parts = [prompt_text, "", "---", "", yaml_labels.get(locale, yaml_labels["ja"]), "", "```yaml", str(yaml_text), "```"]
    return "\n".join(parts).rstrip() + "\n"


def _chart_prompt_for_yaml_text(
    chart: dict,
    yaml_text: str,
    *,
    fallback_doc: dict | None = None,
    lang: str | None = None,
) -> str:
    try:
        loaded_doc = yaml.safe_load(yaml_text) or {}
        prompt_doc = loaded_doc if isinstance(loaded_doc, dict) else {}
    except Exception:
        prompt_doc = fallback_doc if isinstance(fallback_doc, dict) else {}
    product_options = ((prompt_doc.get("product") or {}).get("options") or {}) if isinstance(prompt_doc, dict) else {}
    product = (prompt_doc.get("product") or {}) if isinstance(prompt_doc, dict) else {}
    meta = (prompt_doc.get("meta") or {}) if isinstance(prompt_doc, dict) else {}
    prompt_product_type = str(
        (product.get("type") if isinstance(product, dict) else "")
        or (meta.get("product_type") if isinstance(meta, dict) else "")
        or _chart_product_type(chart.get("options") or {})
    )
    effective_lang = lang if lang in SUPPORTED_LANGS else str((chart.get("options") or {}).get("product_locale") or "ja")
    if prompt_product_type in {"transit_yaml", "transit_only_yaml"}:
        from services.transit_yaml import TRANSIT_ONLY_PROMPTS
        return TRANSIT_ONLY_PROMPTS.get(effective_lang, TRANSIT_ONLY_PROMPTS["en"]).strip() + "\n"
    if (
        prompt_product_type.endswith("_addon")
        or (isinstance(meta, dict) and meta.get("data_role") == "addon")
    ):
        from services.addon_prompt_locales import build_addon_prompt
        return build_addon_prompt(
            prompt_product_type,
            effective_lang,
            stored_prompt=str(chart.get("prompt_text") or ""),
        )
    if is_legacy_shichu_doc(prompt_doc):
        # 既存購入者の旧原本：本番 8c25fc0 の組み立て（product.options があれば固定の
        # 四柱推命指示文、なければ保存済みの指示文）をそのまま再現する。
        if product_options:
            return legacy_reading_prompt(prompt_doc, effective_lang)
        return _chart_prompt_text(chart, doc=fallback_doc)
    western = (((prompt_doc.get("systems") or {}).get("western") or {}) if isinstance(prompt_doc, dict) else {})
    systems = prompt_doc.get("systems") or {}
    if isinstance(systems, dict) and any(k in systems for k in ("western", "shichusuimei")):
        include_transit = bool(
            product_options.get("transit")
            or product_options.get("transit_today")
            or product_options.get("transit_31days_summary")
            or western.get("transit")
        )
        include_asteroids = bool(product_options.get("asteroids") and western.get("asteroids"))
        include_shichusuimei = bool(systems.get("shichusuimei"))
        return build_prompt_for_doc(
            prompt_doc,
            include_shichusuimei=include_shichusuimei,
            include_asteroids=include_asteroids,
            include_transit=include_transit,
            lang=effective_lang,
        )
    return _chart_prompt_text(chart, doc=fallback_doc)


def _chart_prompt_text(chart: dict, *, doc: dict | None = None) -> str:
    prompt_text = str(chart.get("prompt_text") or "")
    chart_doc = doc if isinstance(doc, dict) else None
    if chart_doc is None and (
        is_shichu_product(_chart_product_type(chart.get("options") or {}))
        or bool((chart.get("options") or {}).get("shichusuimei"))
    ):
        try:
            loaded_doc = yaml.safe_load(chart.get("yaml_text") or "") or {}
            chart_doc = loaded_doc if isinstance(loaded_doc, dict) else {}
        except Exception:
            chart_doc = {}
    systems = (chart_doc or {}).get("systems") or {}
    if is_legacy_shichu_doc(chart_doc):
        # 既存購入者の旧原本：本番 8c25fc0 と同じく保存済みの指示文を返す。
        return prompt_text
    if isinstance(systems, dict) and systems.get("shichusuimei"):
        western = systems.get("western") or {}
        return build_prompt_for_doc(
            chart_doc, include_shichusuimei=True,
            include_asteroids=bool(western.get("asteroids")),
            include_transit=bool(western.get("transit")),
            lang=str((chart.get("options") or {}).get("product_locale") or "ja"),
        )
    if str((chart.get("options") or {}).get("product_locale") or "ja") != "ja":
        return prompt_text
    guided_prompt = ensure_transit_date_guidance(prompt_text)
    if guided_prompt == prompt_text:
        return prompt_text
    chart_doc = doc if isinstance(doc, dict) else None
    if chart_doc is None:
        try:
            loaded_doc = yaml.safe_load(chart.get("yaml_text") or "") or {}
            chart_doc = loaded_doc if isinstance(loaded_doc, dict) else {}
        except Exception:
            chart_doc = {}
    if _chart_has_western_natal(chart, doc=chart_doc) and _chart_has_31day_transit(chart, doc=chart_doc):
        return guided_prompt
    return prompt_text


def _chart_zip_readme(chart: dict, *, lang: str = "ja") -> str:
    no_expiry = _chart_has_no_expiry(chart)
    if lang in {"en", "es", "de"}:
        copy = {
            "en": {
                "title": "nanami-products chart data archive",
                "intro": "This ZIP keeps a local copy of your chart data.",
                "expiry_none": "The private chart URL does not expire.",
                "expiry": "The private chart URL is normally available for 365 days after issuance. Check the page for its expiration date. The files in this ZIP remain usable afterwards.",
                "files": "Main files",
                "items": ["ai_paste.txt — recommended text to paste into an AI", "detail.yaml — compact chart data for ordinary readings", "full.yaml — complete data for storage and verification", "prompt.txt — instructions for interpreting the YAML"],
                "tip": "For a quick reading, use ai_paste.txt. Use full.yaml when you need every calculated detail.",
                "note": "Planet positions, houses and aspects are already calculated. Ask the AI to interpret the YAML without recalculating from the birth date.",
            },
            "es": {
                "title": "Archivo de datos de la carta de nanami-products",
                "intro": "Este ZIP guarda una copia local de los datos de tu carta.",
                "expiry_none": "La URL privada de la carta no caduca.",
                "expiry": "La URL privada de la carta suele estar disponible durante 365 días desde su emisión. Consulta la fecha de caducidad en la página. Los archivos del ZIP seguirán siendo utilizables después.",
                "files": "Archivos principales",
                "items": ["ai_paste.txt — texto recomendado para pegar en una IA", "detail.yaml — datos compactos para una lectura habitual", "full.yaml — datos completos para guardar y verificar", "prompt.txt — instrucciones para interpretar el YAML"],
                "tip": "Para una lectura rápida, usa ai_paste.txt. Usa full.yaml cuando necesites todos los detalles calculados.",
                "note": "Las posiciones, casas y aspectos ya están calculados. Pide a la IA que interprete el YAML sin recalcular a partir de la fecha de nacimiento.",
            },
            "de": {
                "title": "nanami-products – Archiv deiner Horoskopdaten",
                "intro": "Diese ZIP-Datei enthält eine lokale Kopie deiner Horoskopdaten.",
                "expiry_none": "Die private Horoskop-URL läuft nicht ab.",
                "expiry": "Die private Horoskop-URL ist normalerweise 365 Tage ab Ausstellung verfügbar. Das Ablaufdatum steht auf der Seite. Die Dateien in dieser ZIP bleiben danach nutzbar.",
                "files": "Wichtige Dateien",
                "items": ["ai_paste.txt — empfohlener Text zum Einfügen in eine KI", "detail.yaml — kompakte Daten für gewöhnliche Deutungen", "full.yaml — vollständige Daten zur Aufbewahrung und Prüfung", "prompt.txt — Anweisungen zur Deutung der YAML-Daten"],
                "tip": "Für eine schnelle Deutung verwende ai_paste.txt. Nutze full.yaml, wenn du alle berechneten Details brauchst.",
                "note": "Planetenpositionen, Häuser und Aspekte sind bereits berechnet. Bitte die KI, die YAML-Daten zu deuten, ohne anhand des Geburtsdatums neu zu rechnen.",
            },
        }[lang]
        expiry = copy["expiry_none"] if no_expiry else copy["expiry"]
        items = "\n".join(f"- {item}" for item in copy["items"])
        return f"{copy['title']}\n\n{copy['intro']}\n{expiry}\n\n{copy['files']}:\n{items}\n\n{copy['tip']}\n\n{copy['note']}\n"
    expires_label = "有効期限なし" if no_expiry else _chart_expiry_label(_chart_expiry(chart))
    expiry_line = (
        "共有URLに有効期限はありません。"
        if no_expiry
        else f"共有URLの有効期限は通常、発行から365日間です。{expires_label} を過ぎると、このデータページは開けなくなります。"
    )
    options = chart.get("options") or {}
    product_type = _chart_product_type(options)
    try:
        loaded_doc = yaml.safe_load(chart["yaml_text"]) or {}
        chart_doc = loaded_doc if isinstance(loaded_doc, dict) else {}
    except Exception:
        chart_doc = None
    has_western_natal = _chart_has_western_natal(chart, doc=chart_doc)
    has_western_asteroids = _chart_has_western_asteroids(chart, doc=chart_doc)
    has_31day_transit = _chart_has_31day_transit(chart, doc=chart_doc)
    full_like_western = has_western_natal and has_31day_transit
    asteroid_like_western = has_western_natal and has_western_asteroids
    files: list[str] = [
        "ai_paste.txt: AIにそのまま貼るための推奨テキストです。ファイル名の末尾の日付はダウンロード当日です。迷ったらまずこれを使ってください。",
        "detail.yaml: AIに渡しやすい軽量版YAMLです。完全版より読みやすく、通常の鑑定向けです。",
        "full.yaml: 保存・検証用の完全版YAMLです。内容を細かく確認したいときに使います。",
        "prompt.txt: AIへの読み方を指定する文章です。ai_paste.txt の中にも同じ指示が含まれています。",
    ]
    if (product_type == "western_basic" or (has_western_natal and has_long_term_transits(doc=chart_doc))) and not full_like_western and not asteroid_like_western:
        files.extend([
            "natal.yaml: ネイタル基本データです。出生図だけを確認したいときに使います。",
        ])
    elif full_like_western:
        files.extend([
            "natal.yaml: ネイタル基本データです。出生図だけを確認したいときに使います。",
            "natal-asteroids.yaml: ネイタルに小惑星を追加したデータです。小惑星を詳しく見たいときに使います。",
            "transit.yaml: 38日分のトランジットデータです。今後の流れを詳しく見たいときに使います。",
        ])
    elif asteroid_like_western:
        files.extend([
            "natal.yaml: ネイタル基本データです。出生図だけを確認したいときに使います。",
            "natal-asteroids.yaml: ネイタルに小惑星を追加したデータです。小惑星を詳しく見たいときに使います。",
        ])
    if has_long_term_transits(doc=chart_doc):
        files.extend([
            "long-term-transits-ai.yaml: AI共有用に主要イベントだけへ軽量化した長期トランジットYAMLです。",
            "long-term-transits-full.yaml: 週次samplesを含む保存・検証用の長期トランジット詳細YAMLです。",
            "long-term-transits.yaml: 互換用の長期トランジット詳細YAMLです。内容はlong-term-transits-full.yamlと同等です。",
        ])
    if chart.get("horoscope_svg"):
        files.append("horoscope.svg: ホロスコープ図のSVGです。図として確認したいときに使います。")
    if chart.get("shichusuimei_svg"):
        files.append("shichusuimei.svg: 四柱推命の命式図SVGです。図として確認したいときに使います。")
    if options.get("personal_edition"):
        start_hint = (
            "Personal-Edition/START-ACG.html"
            if options.get("acg_enabled")
            else (
                "Personal-Edition/README-FIRST.txt"
                if options.get("personal_edition_locale") != "ja"
                else "Personal-Edition/はじめに_README.txt"
            )
        )
        files.append(
            f"Personal-Edition/: あなた専用のPersonal Editionです。{start_hint} から始めてください。"
        )

    file_lines = "\n".join(f"- {line}" for line in files)
    visual_hint = (
        "\n- 図で確認したいときは SVG ファイルを開いてください。"
        if chart.get("horoscope_svg") or chart.get("shichusuimei_svg")
        else ""
    )
    return f"""nanami-products 鑑定データ保存用ZIP

このZIPは鑑定データを手元に保存するためのファイルです。
{expiry_line}

このZIPに入っているファイル:
{file_lines}

使い分けの目安:
- AIに貼るだけなら ai_paste.txt か detail.yaml を使ってください。
- もっと厳密に確認したいときは full.yaml を見てください。
{visual_hint}

注意:
- YAML内の天体位置・ハウス・アスペクトなどは計算済みデータです。
- AIに依頼するときは、生年月日から再計算せず、このYAMLを根拠に解釈するよう伝えてください。
"""


def _apply_public_chart_headers(response: Response, chart: dict, *, max_age: int) -> None:
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    response.headers["Referrer-Policy"] = "no-referrer"
    # 星読みの暦アプリ（別オリジン）が ?load= で YAML/SVG を fetch できるようにする。
    # token を知っている人には元々公開のデータなので、CORS 許可で公開範囲は変わらない。
    response.headers["Access-Control-Allow-Origin"] = "*"
    expires_at = _chart_expiry(chart)
    if expires_at:
        seconds_left = int((expires_at - datetime.now(timezone.utc)).total_seconds())
        if seconds_left <= 0:
            response.headers["Cache-Control"] = "no-store"
            return
        max_age = max(0, min(max_age, seconds_left))
    response.headers["Cache-Control"] = f"public, max-age={max_age}"


def _public_base_url(request: Request) -> str:
    env_url = os.getenv("PUBLIC_BASE_URL", "").strip().rstrip("/")
    if env_url:
        return env_url
    base_url = str(request.base_url).rstrip("/")
    if base_url.startswith("http://chart.nanami-astro.com"):
        base_url = base_url.replace("http://", "https://", 1)
    return base_url


class _SynastryChartNotFound(HTTPException):
    """1人分の /chart/ 系で相性鑑定トークンを開こうとしたときの404（チャートページはこれを捕まえて転送する）。"""


def _load_chart_or_404(token: str, *, include_svgs: bool = True) -> dict:
    try:
        chart = pg_store.get_chart(token, include_svgs=include_svgs)
    except Exception as exc:
        logger.exception(
            "chart_load_failed token_prefix=%s include_svgs=%s error=%r",
            token[:8],
            include_svgs,
            exc,
        )
        raise
    if not chart:
        logger.info("chart_not_found token_prefix=%s include_svgs=%s", token[:8], include_svgs)
        raise HTTPException(status_code=404, detail="chart not found")
    if is_synastry_chart(chart):
        # 相性鑑定は2人分のデータ。1人分を前提にした /chart/ 系の処理には渡さない。
        logger.info("chart_is_synastry token_prefix=%s", token[:8])
        raise _SynastryChartNotFound(status_code=404, detail="chart not found")
    expires_at = _chart_expiry(chart)
    if expires_at and datetime.now(timezone.utc) >= expires_at:
        logger.info("chart_expired token_prefix=%s include_svgs=%s", token[:8], include_svgs)
        raise HTTPException(status_code=410, detail="chart expired")
    return chart


# ─── 相性鑑定（western_synastry / western_synastry_addon） ─────────────────────
# 既存ルートは変更しない。/synastry/ 配下だけで完結させる。
# 入力フォームは SYNASTRY_ENABLED が真のときだけ開く（商品登録前の誤公開防止）。
# 発行済みページは有効期限内ならフラグに関係なく表示する。

from services import synastry_service  # noqa: E402
from services.synastry_svg import build_synastry_svg  # noqa: E402
from services.synastry_yaml import build_synastry_yaml  # noqa: E402
from services.synastry_calc import person_from_chart_doc, SynastryInputError  # noqa: E402
from services.synastry_prompt import build_synastry_prompt, fill_prompt  # noqa: E402

_SYNASTRY_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{20,120}")
_SYNASTRY_TIMEZONES = frozenset(option["value"] for option in OVERSEAS_TIMEZONE_OPTIONS)


def _synastry_enabled() -> bool:
    return _truthy(os.getenv("SYNASTRY_ENABLED", ""))


def _synastry_url(token: str, lang: str) -> str:
    url = f"/synastry/{token}"
    return f"{url}?lang={lang}" if lang != "ja" else url


def _synastry_card_context(chart: dict, token: str, lang: str) -> dict:
    """個人鑑定ページ（chart_page.html）の「ふたりの相性鑑定」カード用。表示しない場合は空。"""
    if not synastry_service.card_visible(chart, lang=lang, enabled=_synastry_enabled()):
        return {"synastry_card": None}
    return {
        "synastry_card": {
            "text": synastry_service.ui(lang),
            "url": f"/synastry/new?from={quote(token, safe='')}" + (f"&lang={lang}" if lang != "ja" else ""),
            "token": token,
        },
    }


def _load_synastry_base_person(token_or_url: str, lang: str):
    """購入済みの個人鑑定（トークンまたは /chart/ URL）から依頼者の出生データを読む。"""
    raw = (token_or_url or "").strip()
    token = raw
    if "/" in raw:
        try:
            parsed = urlparse(raw)
        except ValueError:
            parsed = None
        match = re.fullmatch(r"/chart/([A-Za-z0-9_-]{20,120})(?:\.yaml)?/?", (parsed.path if parsed else "") or "")
        token = match.group(1) if match and parsed and parsed.scheme in {"http", "https"} else ""
    message = synastry_service.ui(lang)["error_base_chart"]
    if not _SYNASTRY_TOKEN_RE.fullmatch(token or ""):
        raise synastry_service.SynastryFormError(message)
    chart = pg_store.get_chart(token, include_svgs=False)
    if not chart:
        raise synastry_service.SynastryFormError(message)
    expires_at = _chart_expiry(chart)
    if expires_at and datetime.now(timezone.utc) >= expires_at:
        raise synastry_service.SynastryFormError(message)
    if not synastry_service.is_base_chart(chart):
        raise synastry_service.SynastryFormError(message)
    try:
        doc = _load_addon_base_yaml(str(chart.get("yaml_text") or ""), lang)
        person = person_from_chart_doc(doc)
    except (ValueError, SynastryInputError) as exc:
        raise synastry_service.SynastryFormError(message) from exc
    return token, person


def _synastry_form_response(
    request: Request,
    *,
    mode: str,
    from_token: str = "",
    base_person=None,
    form: dict | None = None,
    error: str | None = None,
    status_code: int = 200,
) -> Response:
    context = _i18n_context(request)
    lang = context["lang"]
    response = templates.TemplateResponse(
        "synastry_redeem.html",
        {
            "request": request,
            **context,
            "s": synastry_service.ui(lang),
            "mode": mode,
            "form_action": "/synastry/new" + (f"?lang={lang}" if lang != "ja" else ""),
            "from_token": from_token,
            "base_person": synastry_service.fixed_person_summary(base_person, lang) if base_person else None,
            "form": form,
            "error": error,
            "prefectures": localized_prefecture_options(PREFECTURE_OPTIONS, lang),
            "timezone_options": _timezone_options(lang),
            "buy_url": synastry_service.link_url("addon_shop" if mode == "addon" else "shop", lang),
            "today": synastry_service.today_jst().isoformat(),
            "partner_date_max": synastry_service.partner_date_max().isoformat(),
        },
        status_code=status_code,
    )
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    response.headers["Referrer-Policy"] = "no-referrer"
    return _mark_no_store(response)


def _existing_synastry_redirect(order_code: str, *, provider: str, lang: str) -> Response | None:
    """この注文で発行済みの相性鑑定（単体・追加購入のどちらでも）があれば、そのページへ送る。"""
    if not os.environ.get("DATABASE_URL"):
        return None
    try:
        charts = [
            chart for chart in pg_store.list_charts_by_order_code(order_code, provider=provider)
            if is_synastry_chart(chart)
        ]
    except Exception as exc:
        logger.exception("synastry_existing_lookup_failed order_id=%s error_type=%s", order_code, type(exc).__name__)
        return None
    if not charts:
        return None
    return RedirectResponse(_synastry_url(str(charts[0]["token"]), lang), status_code=303)


@app.get("/synastry/new", response_class=HTMLResponse)
def synastry_new_form(request: Request):
    if not _synastry_enabled():
        raise HTTPException(status_code=404, detail="Not Found")
    lang = _i18n_context(request)["lang"]
    from_token = request.query_params.get("from", "").strip()
    mode = "addon" if from_token or request.query_params.get("mode") == "addon" else "standalone"
    if not from_token:
        return _synastry_form_response(request, mode=mode)
    try:
        token, base_person = _load_synastry_base_person(from_token, lang)
    except synastry_service.SynastryFormError as exc:
        return _synastry_form_response(request, mode="addon", error=str(exc))
    return _synastry_form_response(request, mode="addon", from_token=token, base_person=base_person)


@app.post("/synastry/new")
async def synastry_new_post(request: Request):
    if not _synastry_enabled():
        raise HTTPException(status_code=404, detail="Not Found")
    lang = _i18n_context(request)["lang"]
    text = synastry_service.ui(lang)
    raw = await request.form()
    mode = "addon" if str(raw.get("mode") or "") == "addon" else "standalone"
    from_token = str(raw.get("from_token") or "").strip()
    order_code = str(raw.get("order_code") or "").strip()
    form = {
        "order_code": order_code,
        "chart_url": str(raw.get("chart_url") or "").strip(),
        "agree_final": _truthy(str(raw.get("agree_final") or "")),
        "a": synastry_service.person_form_values(raw, "a"),
        "b": synastry_service.person_form_values(raw, "b"),
    }
    base_person = None

    def form_error(message: str, status_code: int = 400) -> Response:
        return _synastry_form_response(
            request, mode=mode, from_token=from_token if base_person else "",
            base_person=base_person, form=form, error=message, status_code=status_code,
        )

    person_kwargs = {
        "lang": lang,
        "validate_birth_date": _validate_birth_date,
        "build_location": _build_birth_location,
        "allowed_timezones": _SYNASTRY_TIMEZONES,
    }
    try:
        if mode == "addon":
            from_token, base_person = _load_synastry_base_person(from_token or form["chart_url"], lang)
            person_a = base_person
        else:
            person_a = synastry_service.person_from_form(form["a"], role="a", **person_kwargs)
        person_b = synastry_service.person_from_form(form["b"], role="b", **person_kwargs)
    except (synastry_service.SynastryFormError, ValueError) as exc:
        return form_error(str(exc))
    if not order_code:
        return form_error(redeem_error(lang, "order_not_verified", order_code=""))
    if not form["agree_final"]:
        return form_error(text["error_agree"])

    provider = "stores"
    product_type = (
        synastry_service.SYNASTRY_ADDON_PRODUCT_TYPE if mode == "addon" else synastry_service.SYNASTRY_PRODUCT_TYPE
    )
    status, order_row, order_error, order_error_status = _check_order_for_redeem(
        order_id=order_code, provider=provider, product_type=product_type, lang=lang,
    )
    if (
        status == "product_mismatch"
        and mode == "addon"
        and (order_row or {}).get("product_type") == synastry_service.SYNASTRY_PRODUCT_TYPE
    ):
        # 単体版（NP-WS）を買った既存購入者が、購入済み鑑定から引き継ぐ形で使う場合は受け付ける。
        # 逆（追加購入版で2人とも入力する）は価格差があるため受け付けない。
        product_type = synastry_service.SYNASTRY_PRODUCT_TYPE
        status, order_row, order_error, order_error_status = _check_order_for_redeem(
            order_id=order_code, provider=provider, product_type=product_type, lang=lang,
        )
    if status in {"already_used", "partial"}:
        existing = _existing_synastry_redirect(order_code, provider=provider, lang=lang)
        if existing and status == "already_used":
            return existing
    if order_error:
        return form_error(order_error, order_error_status)

    try:
        yaml_text, doc = build_synastry_yaml(person_a, person_b, lang=lang)
        svg = build_synastry_svg(doc, lang=lang)
    except Exception as exc:
        logger.exception("synastry_build_failed product_type=%s error_type=%s", product_type, type(exc).__name__)
        return form_error(text["error_calc"], 500)

    token = secrets.token_urlsafe(18)
    options = {
        "product_type": product_type,
        "data_role": "synastry",
        "order_provider": provider,
        "order_strict_check": _get_order_check_policy(provider)["strict"],
        "product_locale": lang,
        "pair_id": doc["meta"]["pair_id"],
    }
    if base_person is not None:
        options["base_chart_token"] = from_token
    save_kwargs = {
        "order_code": order_code,
        "buyer_name": synastry_service.buyer_name(person_a, person_b),
        "token": token,
        "birth_date": person_a.birth_date,
        "birth_time": person_a.birth_time,
        "birth_place": person_a.place_label,
        "yaml_text": yaml_text,
        "prompt_text": build_synastry_prompt("reading", lang),
        "horoscope_svg": svg,
        "expires_at": _chart_expires_at(),
    }
    try:
        if status == "reusable":
            pg_store.save_chart(options={**options, "reusable_order": True}, **save_kwargs)
            ok = True
        else:
            ok = pg_store.redeem_and_save(email=None, options=options, **save_kwargs)
    except Exception as exc:
        logger.exception(
            "synastry_save_failed product_type=%s order_id=%s error_type=%s",
            product_type, order_code, type(exc).__name__,
        )
        existing = _existing_synastry_redirect(order_code, provider=provider, lang=lang)
        return existing or form_error(_buyer_save_error(exc, lang), 503)
    if not ok:
        existing = _existing_synastry_redirect(order_code, provider=provider, lang=lang)
        return existing or form_error(redeem_error(lang, "order_already_used", order_code=order_code), 409)
    logger.info("synastry_issued product_type=%s order_id=%s token_prefix=%s", product_type, order_code, token[:8])
    return RedirectResponse(_synastry_url(token, lang), status_code=303)


def _load_synastry_or_404(token: str, *, include_svgs: bool = True) -> dict:
    if not _SYNASTRY_TOKEN_RE.fullmatch(token or ""):
        raise HTTPException(status_code=404, detail="chart not found")
    chart = pg_store.get_chart(token, include_svgs=include_svgs)
    if not chart or not is_synastry_chart(chart):
        raise HTTPException(status_code=404, detail="chart not found")
    expires_at = _chart_expiry(chart)
    if expires_at and datetime.now(timezone.utc) >= expires_at:
        raise HTTPException(status_code=410, detail="chart expired")
    return chart


@app.get("/synastry/{token}.yaml", response_class=PlainTextResponse)
def synastry_yaml(token: str):
    chart = _load_synastry_or_404(token, include_svgs=False)
    response = PlainTextResponse(str(chart["yaml_text"]), media_type="text/yaml; charset=utf-8")
    response.headers["Content-Disposition"] = 'attachment; filename="nanami-synastry.yaml"'
    _apply_public_chart_headers(response, chart, max_age=0)
    return response


@app.get("/synastry/{token}/chart.svg")
def synastry_chart_svg(token: str):
    chart = _load_synastry_or_404(token)
    svg = str(chart.get("horoscope_svg") or "")
    if not svg:
        raise HTTPException(status_code=404, detail="svg not found")
    response = Response(svg, media_type="image/svg+xml; charset=utf-8")
    _apply_public_chart_headers(response, chart, max_age=86400)
    return response


@app.get("/synastry/{token}/prompt.txt", response_class=PlainTextResponse)
def synastry_prompt_txt(request: Request, token: str):
    """関係性・テーマ未指定の指示文（ページではブラウザ側で埋め込む）。"""
    chart = _load_synastry_or_404(token, include_svgs=False)
    lang = _i18n_context(request)["lang"]
    mode = "consultation" if request.query_params.get("mode") == "consultation" else "reading"
    text = fill_prompt(build_synastry_prompt(mode, lang), relationship=None, theme=None, mode=mode, lang=lang)
    response = PlainTextResponse(text, media_type="text/plain; charset=utf-8")
    _apply_public_chart_headers(response, chart, max_age=0)
    return response


@app.get("/synastry/{token}", response_class=HTMLResponse)
def synastry_page(request: Request, token: str):
    chart = _load_synastry_or_404(token)
    context = _i18n_context(request)
    lang = context["lang"]
    try:
        doc = yaml.safe_load(str(chart["yaml_text"])) or {}
    except yaml.YAMLError as exc:
        logger.exception("synastry_yaml_parse_failed token_prefix=%s", token[:8])
        raise HTTPException(status_code=500, detail="synastry data unreadable") from exc
    response = templates.TemplateResponse(
        "synastry_page.html",
        {
            "request": request,
            **context,
            **synastry_service.page_context(
                doc, lang=lang, tz_labels={o["value"]: o["label"] for o in _timezone_options(lang)},
            ),
            "token": token,
            "expires_label": synastry_service.expiry_label(_chart_expiry(chart), lang, _chart_expiry_label),
            "synastry_svg": Markup(str(chart.get("horoscope_svg") or "")),
            "yaml_text": str(chart["yaml_text"]),
            "base_chart_token": str((chart.get("options") or {}).get("base_chart_token") or ""),
            "upsell_basic_url": synastry_service.link_url("upsell_basic", lang),
            "upsell_full_url": synastry_service.link_url("upsell_full", lang),
        },
    )
    _apply_public_chart_headers(response, chart, max_age=300)
    return response
