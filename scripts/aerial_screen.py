# === START: scripts/aerial_screen.py ===
"""
GridScout 6.6kV - 航空写真AI初期空き地スクリーニングモジュール (v6.0.2 高速並列・途中保存版)

【設計原則】
- 変電所魅力度スコア (M1〜M4 / bottleneckIndex / gridBottleneckIndex) には一切関与しない完全独立モジュール。
- 確定座標かつ min(M1, M2, M3) >= 70 の有望変電所のみを対象に、国土地理院 seamlessphoto タイルから
  2段階ズーム航空写真（600m圏 z=17 / 必要時のみ1,500m圏 z=16）を並列高速合成し、Gemini REST API で初期候補地を抽出する。
- 結果は data/aerial_screen_cache.json へ永続キャッシュし、1回あたり最大15件・最大4分で安全に途中保存して終了する。
"""

import base64
import io
import json
import math
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import requests
from PIL import Image, ImageDraw, ImageFont

CACHE_VERSION = "v6.0"
DEFAULT_CACHE_PATH = os.path.join("data", "aerial_screen_cache.json")
DEFAULT_MODEL = "gemini-3.5-flash-lite"
DEFAULT_MAX_CALLS = 15
DEFAULT_MAX_SECONDS = 240  # AI処理の安全タイムリミット（4分で途中保存して正常終了）
TILE_WORKERS = 10          # 国土地理院タイル並列取得数

GSI_TILE_URL = "https://cyberjapandata.gsi.go.jp/xyz/seamlessphoto/{z}/{x}/{y}.jpg"
GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"

# グリッド設計（奇数 31x31 にすることで中心セル P16 の真中心に変電所が配置される）
GRID_COUNT = 31
CENTER_IDX = 15  # 0-based (列: P, 行: 16)
CELL_PX = 38     # 31 * 38 = 1178px
MARGIN_PX = 38   # 上下左右の外周ラベル余白
CANVAS_PX = GRID_COUNT * CELL_PX + MARGIN_PX * 2  # 1254 x 1254 px

STAGE1_ZOOM = 17
STAGE1_CELL_M = 39.0   # 39m x 39m ≒ 1,521㎡ (約460坪), 2マス連続 ≒ 920坪

STAGE2_ZOOM = 16
STAGE2_CELL_M = 100.0  # 100m x 100m = 10,000㎡ (約3,025坪)

EARTH_CIRCUMFERENCE_M = 40075016.686

TYPE_PRIORITY = {"TypeA": 0, "TypeC": 1, "TypeB": 2}
DIST_PRIORITY = {"300m": 0, "600m": 1, "1500m": 2}
SIZE_PRIORITY = {"900tsubo": 0, "450tsubo": 1}

GSI_HEADERS = {
    "User-Agent": "GridScout-TEPCO/6.0 (+https://github.com/875tokaemta/gridscout-tepco)"
}

_THREAD_LOCAL = threading.local()


def _log(msg: str) -> None:
    print(msg, flush=True)


def _get_thread_session() -> requests.Session:
    sess = getattr(_THREAD_LOCAL, "session", None)
    if sess is None:
        sess = requests.Session()
        _THREAD_LOCAL.session = sess
    return sess


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _extract_numeric_score(val: Any) -> Optional[float]:
    if isinstance(val, (int, float)):
        return float(val)
    if isinstance(val, dict):
        for k in ("score", "value", "total"):
            if isinstance(val.get(k), (int, float)):
                return float(val[k])
    return None


def _get_m123_min(rec: Dict[str, Any]) -> Tuple[Optional[float], Optional[float], Optional[float], Optional[float]]:
    modules = rec.get("modules") or {}
    m1 = _extract_numeric_score(modules.get("m1"))
    m2 = _extract_numeric_score(modules.get("m2"))
    m3 = _extract_numeric_score(modules.get("m3"))
    if m1 is None or m2 is None or m3 is None:
        return m1, m2, m3, None
    return m1, m2, m3, min(m1, m2, m3)


def _is_coord_confirmed(rec: Dict[str, Any]) -> bool:
    coord_status = str(rec.get("coordAccuracy") or rec.get("coordStatus") or rec.get("coordSource") or "").strip()
    if coord_status in ("exact_osm", "manual_override"):
        return True
    if rec.get("infraEvaluated") is True and coord_status not in ("approx_geocoded", "unlocated"):
        return True
    return False


def _col_idx_to_label(idx: int) -> str:
    if idx < 26:
        return chr(65 + idx)
    return "A" + chr(65 + (idx - 26))


def _label_to_col_idx(label: str) -> Optional[int]:
    s = label.strip().upper()
    if len(s) == 1 and "A" <= s <= "Z":
        idx = ord(s) - 65
        return idx if 0 <= idx < GRID_COUNT else None
    if len(s) == 2 and s[0] == "A" and "A" <= s[1] <= "Z":
        idx = 26 + (ord(s[1]) - 65)
        return idx if 0 <= idx < GRID_COUNT else None
    return None


def _lat_lng_to_world_px(lat: float, lng: float, zoom: int) -> Tuple[float, float]:
    clamped_lat = max(-85.05112878, min(85.05112878, lat))
    n = 2 ** zoom
    world_size = 256.0 * n
    px = (lng + 180.0) / 360.0 * world_size
    lat_rad = math.radians(clamped_lat)
    py = (1.0 - math.log(math.tan(lat_rad) + 1.0 / math.cos(lat_rad)) / math.pi) / 2.0 * world_size
    return px, py


def _meters_per_pixel(lat: float, zoom: int) -> float:
    return EARTH_CIRCUMFERENCE_M * math.cos(math.radians(lat)) / (256.0 * (2 ** zoom))


def _haversine_m(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6371000.0
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lng2 - lng1)
    a = math.sin(dphi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    return 2.0 * r * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))


def _load_font(size: int) -> ImageFont.ImageFont:
    font_candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    ]
    for path in font_candidates:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size=size)
            except Exception:
                pass
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _fetch_tile_worker(zoom: int, tx: int, ty: int) -> Tuple[int, int, Optional[Image.Image]]:
    n = 2 ** zoom
    if ty < 0 or ty >= n:
        return tx, ty, None
    tx_wrapped = tx % n
    url = GSI_TILE_URL.format(z=zoom, x=tx_wrapped, y=ty)
    sess = _get_thread_session()
    for attempt in range(2):
        try:
            resp = sess.get(url, headers=GSI_HEADERS, timeout=8)
            if resp.status_code == 200 and resp.content:
                img = Image.open(io.BytesIO(resp.content)).convert("RGB")
                return tx, ty, img
            if resp.status_code == 404:
                return tx, ty, None
        except Exception:
            if attempt == 0:
                time.sleep(0.2)
    return tx, ty, None


def _draw_dashed_circle(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    radius_px: float,
    color: Tuple[int, int, int, int],
    width: int = 3,
    dash_px: float = 14.0,
    gap_px: float = 9.0,
) -> None:
    if radius_px <= 1:
        return
    circumference = 2.0 * math.pi * radius_px
    step_deg = 360.0 * (dash_px + gap_px) / max(circumference, 1.0)
    dash_deg = 360.0 * dash_px / max(circumference, 1.0)
    bbox = [cx - radius_px, cy - radius_px, cx + radius_px, cy + radius_px]
    angle = 0.0
    while angle < 360.0:
        end_angle = min(angle + dash_deg, 360.0)
        draw.arc(bbox, start=angle, end=end_angle, fill=color, width=width)
        angle += step_deg


def _build_grid_aerial_image(
    lat: float,
    lng: float,
    zoom: int,
    cell_m: float,
    rings: List[Tuple[float, Tuple[int, int, int, int], str]],
) -> Optional[bytes]:
    """
    指定座標を中心に 31x31 セル (1セル = cell_m x cell_m) の国土地理院航空写真を並列取得・合成し、
    グリッド・番地・距離リング・変電所ピンを焼き込んだ JPEG バイト列を返す。
    """
    cx_world, cy_world = _lat_lng_to_world_px(lat, lng, zoom)
    mpp = _meters_per_pixel(lat, zoom)
    total_m = GRID_COUNT * cell_m
    half_px = (total_m / 2.0) / mpp

    left_px = cx_world - half_px
    right_px = cx_world + half_px
    top_px = cy_world - half_px
    bottom_px = cy_world + half_px

    tx_min = math.floor(left_px / 256.0)
    tx_max = math.floor(right_px / 256.0)
    ty_min = math.floor(top_px / 256.0)
    ty_max = math.floor(bottom_px / 256.0)

    tiles_w = (tx_max - tx_min + 1) * 256
    tiles_h = (ty_max - ty_min + 1) * 256
    stitched = Image.new("RGB", (tiles_w, tiles_h), (64, 70, 76))

    tile_coords = [(tx, ty) for ty in range(ty_min, ty_max + 1) for tx in range(tx_min, tx_max + 1)]
    fetched_count = 0
    with ThreadPoolExecutor(max_workers=TILE_WORKERS) as ex:
        futs = [ex.submit(_fetch_tile_worker, zoom, tx, ty) for tx, ty in tile_coords]
        for fut in as_completed(futs):
            tx, ty, tile = fut.result()
            if tile is not None:
                fetched_count += 1
                stitched.paste(tile, ((tx - tx_min) * 256, (ty - ty_min) * 256))

    if fetched_count == 0:
        return None

    crop_box = (
        left_px - tx_min * 256.0,
        top_px - ty_min * 256.0,
        right_px - tx_min * 256.0,
        bottom_px - ty_min * 256.0,
    )
    map_size_px = GRID_COUNT * CELL_PX
    cropped = stitched.crop(crop_box).resize((map_size_px, map_size_px), Image.Resampling.LANCZOS)

    canvas = Image.new("RGBA", (CANVAS_PX, CANVAS_PX), (24, 28, 34, 255))
    canvas.paste(cropped.convert("RGBA"), (MARGIN_PX, MARGIN_PX))

    overlay = Image.new("RGBA", (CANVAS_PX, CANVAS_PX), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    font_hdr = _load_font(13)
    font_hint = _load_font(12)

    for i in range(GRID_COUNT + 1):
        pos = MARGIN_PX + i * CELL_PX
        is_major = (i % 5 == 0)
        line_col = (255, 255, 255, 130) if is_major else (255, 255, 255, 62)
        line_w = 2 if is_major else 1
        draw.line([(pos, MARGIN_PX), (pos, MARGIN_PX + map_size_px)], fill=line_col, width=line_w)
        draw.line([(MARGIN_PX, pos), (MARGIN_PX + map_size_px, pos)], fill=line_col, width=line_w)

    for c in range(GRID_COUNT):
        lbl = _col_idx_to_label(c)
        cx_lbl = MARGIN_PX + c * CELL_PX + CELL_PX // 2
        draw.text((cx_lbl, MARGIN_PX // 2), lbl, fill=(245, 248, 255, 255), font=font_hdr, anchor="mm")
        draw.text((cx_lbl, CANVAS_PX - MARGIN_PX // 2), lbl, fill=(245, 248, 255, 255), font=font_hdr, anchor="mm")

    for r in range(GRID_COUNT):
        lbl = str(r + 1)
        cy_lbl = MARGIN_PX + r * CELL_PX + CELL_PX // 2
        draw.text((MARGIN_PX // 2, cy_lbl), lbl, fill=(245, 248, 255, 255), font=font_hdr, anchor="mm")
        draw.text((CANVAS_PX - MARGIN_PX // 2, cy_lbl), lbl, fill=(245, 248, 255, 255), font=font_hdr, anchor="mm")

    for r in (3, 9, 15, 21, 27):
        for c in (3, 9, 15, 21, 27):
            ref = f"{_col_idx_to_label(c)}{r + 1}"
            tx = MARGIN_PX + c * CELL_PX + CELL_PX // 2
            ty = MARGIN_PX + r * CELL_PX + CELL_PX // 2
            draw.rectangle([tx - 15, ty - 8, tx + 15, ty + 8], fill=(0, 0, 0, 105))
            draw.text((tx, ty), ref, fill=(255, 240, 150, 210), font=font_hint, anchor="mm")

    center_px = MARGIN_PX + (CENTER_IDX + 0.5) * CELL_PX
    px_per_meter = CELL_PX / cell_m
    for radius_m, ring_color, ring_label in rings:
        r_px = radius_m * px_per_meter
        _draw_dashed_circle(draw, center_px, center_px, r_px, ring_color, width=3)
        lbl_y = max(MARGIN_PX + 10, center_px - r_px - 2)
        draw.rectangle([center_px - 28, lbl_y - 9, center_px + 28, lbl_y + 9], fill=(0, 0, 0, 170))
        draw.text((center_px, lbl_y), ring_label, fill=ring_color, font=font_hint, anchor="mm")

    draw.ellipse(
        [center_px - 10, center_px - 10, center_px + 10, center_px + 10],
        fill=(255, 215, 0, 235),
        outline=(20, 20, 20, 255),
        width=2,
    )
    draw.line([(center_px - 14, center_px), (center_px + 14, center_px)], fill=(20, 20, 20, 255), width=2)
    draw.line([(center_px, center_px - 14), (center_px, center_px + 14)], fill=(20, 20, 20, 255), width=2)

    merged = Image.alpha_composite(canvas, overlay).convert("RGB")
    buf = io.BytesIO()
    merged.save(buf, format="JPEG", quality=86, optimize=True)
    return buf.getvalue()


def _build_prompt(stage: str, pref: str, name: str) -> str:
    if stage == "stage1":
        scale_note = (
            "この画像は変電所（中心P16の黄色ピン）を中心とした半径600m（1.2km四方）の航空写真です。\n"
            "・赤破線＝半径300m、青破線＝半径600m。\n"
            "・グリッド1マス＝約39m×39m（約450坪 / 約1,500㎡）。2マス連続＝約900坪（約3,000㎡）。"
        )
        distance_note = 'distanceBand は中心からの距離に応じて "300m"（赤破線内）または "600m"（赤〜青破線内）を指定してください。'
    else:
        scale_note = (
            "この画像は変電所（中心P16の黄色ピン）を中心とした半径1,500m（3.0km四方）の広域航空写真です。\n"
            "・青破線＝半径600m、紫破線＝半径1,500m。\n"
            "・グリッド1マス＝100m×100m（約3,000坪 / 10,000㎡）。1/3マス程度＝約900坪、1/6マス程度＝約450坪です。"
        )
        distance_note = 'distanceBand は中心からの距離に応じて "300m", "600m", "1500m" のいずれかを指定してください（主に600m〜1,500mの紫破線内を探索）。'

    return f"""あなたは産業用データセンター（必要用地：約450坪〜900坪以上、平坦地）の航空写真スクリーニング担当です。
対象変電所：{pref} {name}
{scale_note}

【ミッション】
6.6kV高圧受電データセンター用地候補となり得る「未利用地・空閑地・造成可能な平坦地」を最大5件まで抽出してください。

【完全除外対象（絶対に候補に入れない）】
- 住宅、民家、集合住宅
- 道路、鉄道、駅前広場、河川、水路、池、調整池
- **すでに稼働中の建物・施設が建っている区画（工場、物流倉庫、大型商業施設、店舗駐車場、学校、公共施設、太陽光発電パネルが敷き詰められた区画）**
- 急峻な山地・崖・山林斜面

【面積区分（sizeClass）】
- "900tsubo"：約3,000㎡（900坪）以上のまとまった平坦区画
- "450tsubo"：約1,500〜2,999㎡（450坪クラス）の平坦区画

【土地種別（landType：厳格に分類）】
- "TypeA"（最優先・即戦力）：更地、砂利敷きの雑種地、資材置場、解体跡地、未利用の空地・遊休駐車場
- "TypeC"（2番手・造成可）：平坦な雑木林、草地、原野・未利用緑地
- "TypeB"（3番手・農転リスク大）：田、畑、水田、耕作地、耕作放棄地（農地と明確に分かるもの）

【出力ルール】
- {distance_note}
- gridRef は画像外周および画像内の番地（列 A〜AE、行 1〜31。例："M14" や "K18-L18"）を正確に読み取って指定してください。
- surroundedByHouses は候補区画の四方すぐ隣が住宅に囲まれている場合 true、そうでない場合 false。
- urbanSummary は変電所周辺の街並みの特徴を50文字以内の日本語で要約してください。
- 候補が見つからない場合は candidates を空配列 [] にしてください。無理に建物や道路を拾わないでください。

必ず以下のJSON形式のみを出力してください：
{{
  "urbanSummary": "周辺環境50文字以内",
  "candidates": [
    {{
      "sizeClass": "900tsubo",
      "distanceBand": "300m",
      "landType": "TypeA",
      "gridRef": "M14",
      "surroundedByHouses": false,
      "reason": "資材置場風の平坦な更地（約2マス分）"
    }}
  ]
}}"""


def _parse_gemini_json(resp_json: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    try:
        candidates = resp_json.get("candidates") or []
        if not candidates:
            return None
        parts = candidates[0].get("content", {}).get("parts") or []
        non_thought_texts = [str(p.get("text", "")) for p in parts if not p.get("thought") and p.get("text")]
        raw_text = "".join(non_thought_texts).strip()
        if not raw_text:
            raw_text = "".join(str(p.get("text", "")) for p in parts if p.get("text")).strip()
        if not raw_text:
            return None
        cleaned = re.sub(r"^```(?:json)?\s*", "", raw_text)
        cleaned = re.sub(r"\s*```$", "", cleaned).strip()
        try:
            parsed = json.loads(cleaned)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            m = re.search(r"\{.*\}", cleaned, re.S)
            if m:
                parsed = json.loads(m.group(0))
                if isinstance(parsed, dict):
                    return parsed
    except Exception:
        return None
    return None


def _call_gemini_vision(
    session: requests.Session,
    api_key: str,
    model: str,
    image_bytes: bytes,
    prompt: str,
) -> Tuple[Optional[Dict[str, Any]], int]:
    """戻り値: (parsed_json_or_None, http_status_code)"""
    url = f"{GEMINI_API_BASE}/{model}:generateContent"
    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": api_key,
    }
    b64_img = base64.b64encode(image_bytes).decode("ascii")
    payload = {
        "contents": [
            {
                "parts": [
                    {"inlineData": {"mimeType": "image/jpeg", "data": b64_img}},
                    {"text": prompt},
                ]
            }
        ],
        "generationConfig": {
            "temperature": 0.1,
            "responseMimeType": "application/json",
        },
    }

    last_code = 0
    for attempt in range(2):
        try:
            resp = session.post(url, headers=headers, json=payload, timeout=35)
            last_code = resp.status_code
            if resp.status_code == 200:
                parsed = _parse_gemini_json(resp.json())
                if parsed is not None:
                    return parsed, 200
                _log("[AERIAL] Gemini JSONパース失敗")
                return None, 200
            if resp.status_code == 429:
                if attempt == 0:
                    _log("[AERIAL] レート制限(429)のため5秒待機して1回だけ再試行します...")
                    time.sleep(5.0)
                    continue
                _log(f"[AERIAL] レート制限(429)継続: {resp.text[:220]}")
                return None, 429
            if resp.status_code in (500, 502, 503, 504):
                if attempt == 0:
                    time.sleep(2.0)
                    continue
                return None, resp.status_code
            _log(f"[AERIAL] Gemini API HTTP {resp.status_code}: {resp.text[:260]}")
            return None, resp.status_code
        except Exception as e:
            if attempt == 0:
                time.sleep(2.0)
            else:
                _log(f"[AERIAL] Gemini API exception: {e}")
    return None, last_code


def _parse_grid_ref_to_lat_lng(
    grid_ref: str,
    sub_lat: float,
    sub_lng: float,
    cell_m: float,
) -> Optional[Tuple[float, float, str]]:
    if not grid_ref:
        return None
    matches = re.findall(r"([A-Za-z]{1,2})\s*[-:]?\s*(\d{1,2})", str(grid_ref).upper())
    coords: List[Tuple[int, int, str]] = []
    for col_lbl, row_str in matches:
        c = _label_to_col_idx(col_lbl)
        try:
            r_1based = int(row_str)
        except ValueError:
            continue
        if c is not None and 1 <= r_1based <= GRID_COUNT:
            coords.append((c, r_1based - 1, f"{_col_idx_to_label(c)}{r_1based}"))

    if not coords:
        return None

    avg_c = sum(x[0] for x in coords) / len(coords)
    avg_r = sum(x[1] for x in coords) / len(coords)

    east_m = (avg_c - CENTER_IDX) * cell_m
    north_m = -(avg_r - CENTER_IDX) * cell_m

    cand_lat = sub_lat + north_m / 111320.0
    cos_lat = max(0.2, math.cos(math.radians(sub_lat)))
    cand_lng = sub_lng + east_m / (111320.0 * cos_lat)
    normalized_ref = "-".join(dict.fromkeys(x[2] for x in coords))
    return round(cand_lat, 6), round(cand_lng, 6), normalized_ref


def _normalize_candidates(
    raw_candidates: Any,
    sub_lat: float,
    sub_lng: float,
    cell_m: float,
    zoom_stage: str,
) -> List[Dict[str, Any]]:
    if not isinstance(raw_candidates, list):
        return []
    out: List[Dict[str, Any]] = []
    for item in raw_candidates:
        if not isinstance(item, dict):
            continue
        land_type = str(item.get("landType") or "").strip()
        if land_type not in ("TypeA", "TypeB", "TypeC"):
            continue
        size_class = str(item.get("sizeClass") or "450tsubo").strip()
        if size_class not in ("900tsubo", "450tsubo"):
            size_class = "450tsubo"

        parsed = _parse_grid_ref_to_lat_lng(str(item.get("gridRef") or ""), sub_lat, sub_lng, cell_m)
        if parsed is None:
            continue
        cand_lat, cand_lng, norm_ref = parsed
        dist_m = _haversine_m(sub_lat, sub_lng, cand_lat, cand_lng)

        max_allow_m = 630.0 if zoom_stage == "600m" else 1560.0
        if dist_m > max_allow_m:
            continue

        if dist_m <= 300.0:
            dist_band = "300m"
        elif dist_m <= 600.0:
            dist_band = "600m"
        else:
            dist_band = "1500m"

        out.append({
            "sizeClass": size_class,
            "distanceBand": dist_band,
            "distanceM": int(round(dist_m)),
            "landType": land_type,
            "gridRef": norm_ref,
            "lat": cand_lat,
            "lng": cand_lng,
            "surroundedByHouses": bool(item.get("surroundedByHouses", False)),
            "reason": str(item.get("reason") or "")[:80],
            "zoomStage": zoom_stage,
        })
    return out


def _deduplicate_and_sort_candidates(candidates: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    sorted_list = sorted(
        candidates,
        key=lambda c: (
            TYPE_PRIORITY.get(c["landType"], 9),
            DIST_PRIORITY.get(c["distanceBand"], 9),
            c.get("distanceM", 9999),
            SIZE_PRIORITY.get(c["sizeClass"], 9),
        ),
    )
    deduped: List[Dict[str, Any]] = []
    for cand in sorted_list:
        is_dup = False
        for kept in deduped:
            if _haversine_m(cand["lat"], cand["lng"], kept["lat"], kept["lng"]) < 55.0:
                is_dup = True
                break
        if not is_dup:
            deduped.append(cand)
        if len(deduped) >= 5:
            break
    return deduped


def _evaluate_rank(candidates: List[Dict[str, Any]], urban_summary: str, stages: List[str], from_cache: bool) -> Dict[str, Any]:
    if not candidates:
        return {
            "status": "completed",
            "landTier": "NONE",
            "badgeLabel": "AI未検出(要目視)",
            "bestCandidate": None,
            "hasNonAgri": False,
            "urbanSummary": urban_summary,
            "candidates": [],
            "checkedZoomStages": stages,
            "fromCache": from_cache,
            "checkedAt": _utc_now_iso(),
        }

    best = candidates[0]
    has_non_agri = any(c["landType"] in ("TypeA", "TypeC") for c in candidates)
    band = best["distanceBand"]
    if band == "300m":
        tier = "A"
        base_label = "有望地A"
    elif band == "600m":
        tier = "B"
        base_label = "有望地B"
    else:
        tier = "C"
        base_label = "有望地C"

    badge_label = base_label if has_non_agri else f"{base_label}(農地)"
    return {
        "status": "completed",
        "landTier": tier,
        "badgeLabel": badge_label,
        "bestCandidate": best,
        "hasNonAgri": has_non_agri,
        "urbanSummary": urban_summary,
        "candidates": candidates,
        "checkedZoomStages": stages,
        "fromCache": from_cache,
        "checkedAt": _utc_now_iso(),
    }


def _load_cache(cache_path: str) -> Dict[str, Any]:
    if not os.path.exists(cache_path):
        return {}
    try:
        with open(cache_path, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_cache(cache_path: str, cache: Dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(cache_path) or ".", exist_ok=True)
    tmp_path = cache_path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False, indent=2)
    os.replace(tmp_path, cache_path)


def _coords_match(cached_entry: Dict[str, Any], lat: float, lng: float) -> bool:
    try:
        c_lat = float(cached_entry.get("lat"))
        c_lng = float(cached_entry.get("lng"))
    except (TypeError, ValueError):
        return False
    return abs(c_lat - lat) < 1e-5 and abs(c_lng - lng) < 1e-5


def _screen_single_substation(
    session: requests.Session,
    api_key: str,
    model: str,
    pref: str,
    name: str,
    lat: float,
    lng: float,
) -> Tuple[Optional[Dict[str, Any]], int]:
    # Stage 1: 半径600m (z=17, 1マス=39m)
    img1 = _build_grid_aerial_image(
        lat=lat,
        lng=lng,
        zoom=STAGE1_ZOOM,
        cell_m=STAGE1_CELL_M,
        rings=[
            (300.0, (255, 50, 50, 235), "300m"),
            (600.0, (40, 125, 255, 235), "600m"),
        ],
    )
    if img1 is None:
        return None, 0

    res1, code1 = _call_gemini_vision(session, api_key, model, img1, _build_prompt("stage1", pref, name))
    if res1 is None:
        return None, code1

    cands1 = _normalize_candidates(res1.get("candidates"), lat, lng, STAGE1_CELL_M, "600m")
    urban_summary = str(res1.get("urbanSummary") or "")[:50]
    stages = ["600m"]

    has_good_stage1 = any(c["landType"] in ("TypeA", "TypeC") for c in cands1)
    all_cands = list(cands1)

    # Stage 2: Stage1 で TypeA/TypeC が見つからなかった場合のみ 1,500m 広域実行
    if not has_good_stage1:
        time.sleep(0.4)
        img2 = _build_grid_aerial_image(
            lat=lat,
            lng=lng,
            zoom=STAGE2_ZOOM,
            cell_m=STAGE2_CELL_M,
            rings=[
                (600.0, (40, 125, 255, 220), "600m"),
                (1500.0, (175, 65, 255, 235), "1500m"),
            ],
        )
        if img2 is not None:
            res2, code2 = _call_gemini_vision(session, api_key, model, img2, _build_prompt("stage2", pref, name))
            if res2 is not None:
                stages.append("1500m")
                cands2 = _normalize_candidates(res2.get("candidates"), lat, lng, STAGE2_CELL_M, "1500m")
                all_cands.extend(cands2)
                if not urban_summary:
                    urban_summary = str(res2.get("urbanSummary") or "")[:50]
            elif code2 == 429:
                # Stage1分は正常取得できているのでStage1結果のみ保存し、呼び出し元へ429も伝えない
                pass

    merged_cands = _deduplicate_and_sort_candidates(all_cands)
    return _evaluate_rank(merged_cands, urban_summary, stages, from_cache=False), 200


def screen_substations(
    records: List[Dict[str, Any]],
    cache_path: str = DEFAULT_CACHE_PATH,
    max_calls: Optional[int] = None,
) -> Dict[str, Any]:
    """
    全変電所レコードへ aerialScreen フィールドを付与する。
    ※点数 (modules / bottleneckIndex / gridBottleneckIndex) は一切変更しない。
    """
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    model = os.environ.get("GEMINI_MODEL", DEFAULT_MODEL).strip() or DEFAULT_MODEL
    if max_calls is None:
        try:
            max_calls = int(os.environ.get("AERIAL_MAX_CALLS", str(DEFAULT_MAX_CALLS)))
        except ValueError:
            max_calls = DEFAULT_MAX_CALLS
    try:
        max_seconds = int(os.environ.get("AERIAL_MAX_SECONDS", str(DEFAULT_MAX_SECONDS)))
    except ValueError:
        max_seconds = DEFAULT_MAX_SECONDS

    t_start = time.monotonic()
    _log(f"[AERIAL] 開始: model={model} / max_calls={max_calls} / limit={max_seconds}秒 / api_key={'あり' if api_key else '未設定'}")
    cache = _load_cache(cache_path)
    eligible_targets: List[Tuple[float, float, Dict[str, Any]]] = []

    for rec in records:
        lat = rec.get("lat")
        lng = rec.get("lng")
        _, _, _, min_m123 = _get_m123_min(rec)
        if (
            _is_coord_confirmed(rec)
            and isinstance(lat, (int, float))
            and isinstance(lng, (int, float))
            and min_m123 is not None
            and min_m123 >= 70.0
        ):
            bn = float(rec.get("bottleneckIndex") or 0.0)
            eligible_targets.append((min_m123, bn, rec))
        else:
            rec["aerialScreen"] = {
                "status": "not_eligible",
                "landTier": None,
                "badgeLabel": None,
                "bestCandidate": None,
                "hasNonAgri": False,
                "urbanSummary": "",
                "candidates": [],
                "checkedZoomStages": [],
                "fromCache": False,
            }

    # 有望度が高い順（総合BN降順 -> M123下限降順）に処理
    eligible_targets.sort(key=lambda x: (-x[1], -x[0]))

    session = requests.Session()
    api_executed = 0
    cache_hits = 0
    cache_dirty = False
    abort_reason = ""
    consecutive_err = 0

    for _, _, rec in eligible_targets:
        pref = str(rec.get("pref") or "")
        name = str(rec.get("name") or "")
        lat = float(rec["lat"])
        lng = float(rec["lng"])
        cache_key = f"{pref}:{name}"

        cached = cache.get(cache_key)
        if (
            isinstance(cached, dict)
            and cached.get("version") == CACHE_VERSION
            and _coords_match(cached, lat, lng)
            and isinstance(cached.get("result"), dict)
            and cached["result"].get("status") == "completed"
        ):
            res_copy = dict(cached["result"])
            res_copy["fromCache"] = True
            rec["aerialScreen"] = res_copy
            cache_hits += 1
            continue

        if not api_key:
            rec["aerialScreen"] = {
                "status": "skipped_no_api_key",
                "landTier": None,
                "badgeLabel": None,
                "bestCandidate": None,
                "hasNonAgri": False,
                "urbanSummary": "",
                "candidates": [],
                "checkedZoomStages": [],
                "fromCache": False,
            }
            continue

        if not abort_reason and (time.monotonic() - t_start) >= max_seconds:
            abort_reason = f"安全時間上限({max_seconds}秒)に到達"
            _log(f"[AERIAL] {abort_reason}したため、ここまでの成功分をキャッシュ保存して正常終了します")

        if abort_reason or api_executed >= max_calls:
            rec["aerialScreen"] = {
                "status": "skipped_max_calls",
                "landTier": None,
                "badgeLabel": None,
                "bestCandidate": None,
                "hasNonAgri": False,
                "urbanSummary": "",
                "candidates": [],
                "checkedZoomStages": [],
                "fromCache": False,
            }
            continue

        api_executed += 1
        t0 = time.monotonic()
        _log(f"[AERIAL] ({api_executed}/{max_calls}) 解析中: {cache_key} ({lat:.5f}, {lng:.5f})")
        result, status_code = _screen_single_substation(session, api_key, model, pref, name, lat, lng)
        elapsed = time.monotonic() - t0
        if result is not None:
            consecutive_err = 0
            rec["aerialScreen"] = result
            cache[cache_key] = {
                "version": CACHE_VERSION,
                "model": model,
                "lat": lat,
                "lng": lng,
                "result": result,
            }
            cache_dirty = True
            _save_cache(cache_path, cache)
            bc = result.get("bestCandidate")
            bc_txt = f"{bc['distanceBand']}/{bc['sizeClass']}/{bc['landType']}({bc['distanceM']}m)" if bc else "候補なし"
            _log(f"[AERIAL]   -> 完了({elapsed:.1f}秒): {result.get('badgeLabel')} [{bc_txt}] ({len(result.get('candidates') or [])}件)")
        else:
            rec["aerialScreen"] = {
                "status": "error",
                "landTier": None,
                "badgeLabel": None,
                "bestCandidate": None,
                "hasNonAgri": False,
                "urbanSummary": "",
                "candidates": [],
                "checkedZoomStages": [],
                "fromCache": False,
            }
            _log(f"[AERIAL]   -> 失敗({elapsed:.1f}秒 / HTTP {status_code})")
            if status_code in (400, 401, 403, 404, 429):
                consecutive_err += 1
                if consecutive_err >= 2:
                    abort_reason = f"HTTP {status_code} が2回連続"
                    _log(f"[AERIAL] {abort_reason}したため、ここまでの成功分をキャッシュ保存して安全終了します")
        time.sleep(0.5)

    if cache_dirty or not os.path.exists(cache_path):
        _save_cache(cache_path, cache)

    counts = {"A": 0, "B": 0, "C": 0, "NONE": 0, "NON_AGRI_HIT": 0, "UNCHECKED": 0}
    for _, _, rec in eligible_targets:
        tier = (rec.get("aerialScreen") or {}).get("landTier")
        if tier in ("A", "B", "C", "NONE"):
            counts[tier] += 1
            if (rec.get("aerialScreen") or {}).get("hasNonAgri"):
                counts["NON_AGRI_HIT"] += 1
        else:
            counts["UNCHECKED"] += 1

    total_sec = time.monotonic() - t_start
    summary = {
        "eligible": len(eligible_targets),
        "cacheHits": cache_hits,
        "apiExecuted": api_executed,
        "apiKeyConfigured": bool(api_key),
        "model": model,
        "elapsedSec": round(total_sec, 1),
        "abortReason": abort_reason,
        "counts": counts,
    }
    _log(
        f"[AERIAL] 完了({total_sec:.1f}秒): 対象={summary['eligible']}件 / キャッシュ={cache_hits}件 / 新規AI={api_executed}件 "
        f"/ 有望地A={counts['A']} B={counts['B']} C={counts['C']} 未検出={counts['NONE']} (うち非農地あり={counts['NON_AGRI_HIT']})"
    )
    return summary
# === END: scripts/aerial_screen.py ===
