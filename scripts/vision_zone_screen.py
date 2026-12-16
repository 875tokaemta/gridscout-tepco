#!/usr/bin/env python3
"""
GridScout 6.6kV - Phase 3-A 候補ゾーン高解像度衛星画像 Vision AI 判定モジュール (v3.0)

特徴:
- 引き算GISを通過した候補（上位20〜30区画）ごとに、高解像度z=18の衛星画像を2ソース並列取得:
    [左] 国土地理院 seamlessphoto (z=18)
    [右] ESRI World Imagery (z=18)
  ※どちらかに新しく建設された太陽光・駐車場・工場ヤードが写っていれば確実に検知する。
- 候補ポリゴン枠（赤実線・内部透過）＋想定DC配置枠（黄破線）＋周囲90mコンテキストを描画。
- Gemini Vision API で7クラスに構造化JSON分類し、キャッシュ (data/zone_vision_cache.json) へ保存。
- Phase 3-B 連携: data/vision_fewshot/manifest.json が存在する場合、オーナーの◎/×正解例を自動組込。
- APIキー未設定や通信失敗時は絶対に安全(UNUSED_LAND)扱いにせず AI_UNKNOWN として厳格分離。
"""
import argparse
import base64
import hashlib
import io
import json
import math
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests
from PIL import Image, ImageDraw, ImageFont

JST = timezone(timedelta(hours=9))
DATA_DIR = Path("data")
DEFAULT_CACHE_PATH = DATA_DIR / "zone_vision_cache.json"
DEFAULT_FEWSHOT_MANIFEST = DATA_DIR / "vision_fewshot" / "manifest.json"
DEFAULT_TILE_CACHE_DIR = Path(os.getenv("SCOUT_CACHE_DIR", ".scout_zones_cache")) / "sat_z18"

CACHE_SCHEMA_VERSION = "v3.8"
SAT_ZOOM = 18
PANEL_PX = 512
HEADER_PX = 34
GAP_PX = 8
CONTEXT_PAD_M = 65.0
MIN_SPAN_M = 190.0
MAX_SPAN_M = 240.0

GSI_SAT_URL = "https://cyberjapandata.gsi.go.jp/xyz/seamlessphoto/18/{x}/{y}.jpg"
ESRI_SAT_URL = "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/18/{y}/{x}"
GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"

HTTP_HEADERS = {
    "User-Agent": "GridScout66kV-VisionScreen/3.0 (https://github.com/875tokaemta/gridscout-tepco)"
}

# 現行利用可能なGemini 3.x フルFlash系を最優先（視力の低いflash-liteは非常用フォールバックへ）
PREFERRED_VISION_MODELS = [
    "gemini-3.8-flash",
    "gemini-3.6-flash",
    "gemini-3-flash-preview",
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
]

VISION_CLASS_META: Dict[str, Dict[str, Any]] = {
    "UNUSED_LAND": {
        "labelJa": "◎ 未使用地(更地･草地･原野)",
        "shortJa": "未使用地",
        "autoExclude": False,
        "scoreDelta": 4,
    },
    "ACTIVE_FARM": {
        "labelJa": "× 現役農地(畝･ハウス･耕作中)",
        "shortJa": "現役農地",
        "autoExclude": True,
        "scoreDelta": -42,
    },
    "SOLAR_PLANT": {
        "labelJa": "× 太陽光発電所(パネル)",
        "shortJa": "太陽光",
        "autoExclude": True,
        "scoreDelta": -55,
    },
    "ACTIVE_PARKING": {
        "labelJa": "× 現役駐車場(白線･車両)",
        "shortJa": "駐車場",
        "autoExclude": True,
        "scoreDelta": -55,
    },
    "FACTORY_YARD": {
        "labelJa": "× 工場･倉庫の構内ヤード",
        "shortJa": "工場ヤード",
        "autoExclude": True,
        "scoreDelta": -55,
    },
    "DENSE_FOREST": {
        "labelJa": "× 密林･竹林(伐採大)",
        "shortJa": "密林",
        "autoExclude": True,
        "scoreDelta": -45,
    },
    "EXISTING_BUILDING": {
        "labelJa": "× 既存建物･施設等",
        "shortJa": "既存施設",
        "autoExclude": True,
        "scoreDelta": -55,
    },
    "AI_UNKNOWN": {
        "labelJa": "❓ AI未判定(要目視)",
        "shortJa": "AI未判定",
        "autoExclude": False,
        "scoreDelta": 0,
    },
}

VALID_CLASSES = set(VISION_CLASS_META.keys()) - {"AI_UNKNOWN"}
AUTO_EXCLUDE_CLASSES = {k for k, v in VISION_CLASS_META.items() if v["autoExclude"]}
AUTO_EXCLUDE_MIN_CONF = float(os.getenv("VISION_EXCLUDE_MIN_CONF", "0.65"))

_THREAD_LOCAL = threading.local()


def _log(msg: str) -> None:
    print(msg, flush=True)


def _get_session() -> requests.Session:
    sess = getattr(_THREAD_LOCAL, "session", None)
    if sess is None:
        sess = requests.Session()
        adapter = requests.adapters.HTTPAdapter(pool_connections=12, pool_maxsize=12)
        sess.mount("https://", adapter)
        _THREAD_LOCAL.session = sess
    return sess


def _load_font(size: int) -> ImageFont.ImageFont:
    for p in (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        "C:/Windows/Fonts/meiryob.ttc",
        "C:/Windows/Fonts/arialbd.ttf",
    ):
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, size=size)
            except Exception:
                pass
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _latlng_to_world_px(lat: float, lng: float, z: int) -> Tuple[float, float]:
    lat_c = max(-85.05112878, min(85.05112878, float(lat)))
    world = 256.0 * (2 ** z)
    px = (float(lng) + 180.0) / 360.0 * world
    rad = math.radians(lat_c)
    py = (1.0 - math.asinh(math.tan(rad)) / math.pi) / 2.0 * world
    return px, py


def _meters_per_pixel(lat: float, z: int) -> float:
    return 40075016.686 * math.cos(math.radians(lat)) / (256.0 * (2 ** z))


def _fetch_sat_tile(source: str, tx: int, ty: int, cache_dir: Path) -> Tuple[int, int, Optional[Image.Image]]:
    n = 2 ** SAT_ZOOM
    if ty < 0 or ty >= n:
        return tx, ty, None
    tx_w = tx % n
    sdir = cache_dir / source
    sdir.mkdir(parents=True, exist_ok=True)
    cf = sdir / f"{tx_w}_{ty}.jpg"
    nf = sdir / f"{tx_w}_{ty}.404"

    if nf.exists():
        return tx, ty, None
    if cf.exists():
        try:
            return tx, ty, Image.open(cf).convert("RGB")
        except Exception:
            pass

    url = GSI_SAT_URL.format(x=tx_w, y=ty) if source == "gsi" else ESRI_SAT_URL.format(x=tx_w, y=ty)
    sess = _get_session()
    for attempt in range(2):
        try:
            r = sess.get(url, headers=HTTP_HEADERS, timeout=10)
            if r.status_code == 200 and r.content and len(r.content) > 500:
                img = Image.open(io.BytesIO(r.content)).convert("RGB")
                try:
                    cf.write_bytes(r.content)
                except Exception:
                    pass
                return tx, ty, img
            if r.status_code == 404:
                try:
                    nf.write_text("404", encoding="utf-8")
                except Exception:
                    pass
                return tx, ty, None
            if r.status_code in (429, 500, 502, 503, 504):
                time.sleep(0.4 * (attempt + 1))
                continue
            break
        except Exception:
            if attempt == 0:
                time.sleep(0.3)
    return tx, ty, None


def _draw_dashed_polyline(
    draw: ImageDraw.ImageDraw,
    pts: List[Tuple[float, float]],
    color: Tuple[int, int, int, int],
    width: int = 2,
    dash_px: float = 8.0,
    gap_px: float = 5.0,
) -> None:
    if len(pts) < 2:
        return
    for i in range(len(pts) - 1):
        x0, y0 = pts[i]
        x1, y1 = pts[i + 1]
        seg_len = math.hypot(x1 - x0, y1 - y0)
        if seg_len < 1e-3:
            continue
        dx, dy = (x1 - x0) / seg_len, (y1 - y0) / seg_len
        pos = 0.0
        while pos < seg_len:
            end = min(pos + dash_px, seg_len)
            draw.line(
                [(x0 + dx * pos, y0 + dy * pos), (x0 + dx * end, y0 + dy * end)],
                fill=color,
                width=width,
            )
            pos += dash_px + gap_px


def _render_single_source_panel(
    source: str,
    left_px: float,
    top_px: float,
    right_px: float,
    bottom_px: float,
    zone_rings_wgs: List[List[List[float]]],
    fp_rings_wgs: List[List[List[float]]],
    tile_cache_dir: Path,
) -> Optional[Image.Image]:
    tx0 = math.floor(left_px / 256.0)
    tx1 = math.floor(right_px / 256.0)
    ty0 = math.floor(top_px / 256.0)
    ty1 = math.floor(bottom_px / 256.0)

    tw = (tx1 - tx0 + 1) * 256
    th = (ty1 - ty0 + 1) * 256
    stitched = Image.new("RGB", (tw, th), (45, 50, 56))
    coords = [(tx, ty) for ty in range(ty0, ty1 + 1) for tx in range(tx0, tx1 + 1)]

    fetched = 0
    with ThreadPoolExecutor(max_workers=8) as ex:
        futs = [ex.submit(_fetch_sat_tile, source, tx, ty, tile_cache_dir) for tx, ty in coords]
        for fut in as_completed(futs):
            tx, ty, tile = fut.result()
            if tile is not None:
                fetched += 1
                stitched.paste(tile, ((tx - tx0) * 256, (ty - ty0) * 256))

    if fetched == 0:
        return None

    crop_box = (
        left_px - tx0 * 256.0,
        top_px - ty0 * 256.0,
        right_px - tx0 * 256.0,
        bottom_px - ty0 * 256.0,
    )
    panel = stitched.crop(crop_box).resize((PANEL_PX, PANEL_PX), Image.Resampling.LANCZOS).convert("RGBA")
    overlay = Image.new("RGBA", (PANEL_PX, PANEL_PX), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    span_w = max(1e-6, right_px - left_px)
    span_h = max(1e-6, bottom_px - top_px)

    def _to_panel_xy(lng: float, lat: float) -> Tuple[float, float]:
        wx, wy = _latlng_to_world_px(lat, lng, SAT_ZOOM)
        return (wx - left_px) / span_w * PANEL_PX, (wy - top_px) / span_h * PANEL_PX

    # 候補ポリゴン輪郭（内部を隠さず赤実線でくっきり表示）
    for ridx, ring in enumerate(zone_rings_wgs or []):
        if len(ring) < 3:
            continue
        pts = [_to_panel_xy(pt[0], pt[1]) for pt in ring]
        if pts[0] != pts[-1]:
            pts.append(pts[0])
        col = (255, 42, 42, 245) if ridx == 0 else (255, 160, 0, 220)
        draw.line(pts, fill=(0, 0, 0, 160), width=5)
        draw.line(pts, fill=col, width=3)

    # 想定DC配置枠（黄破線）
    for ring in (fp_rings_wgs or [])[:1]:
        if len(ring) < 3:
            continue
        pts = [_to_panel_xy(pt[0], pt[1]) for pt in ring]
        if pts[0] != pts[-1]:
            pts.append(pts[0])
        _draw_dashed_polyline(draw, pts, (255, 235, 0, 250), width=3)

    return Image.alpha_composite(panel, overlay).convert("RGB")


def build_candidate_closeup_jpeg(
    center_lat: float,
    center_lng: float,
    zone_rings_wgs: List[List[List[float]]],
    fp_rings_wgs: List[List[List[float]]],
    tile_cache_dir: Path = DEFAULT_TILE_CACHE_DIR,
) -> Tuple[Optional[bytes], List[str]]:
    """
    候補ポリゴン＋周囲90mコンテキストを含む高解像度z=18衛星画像（左:地理院 / 右:ESRI）のJPEGバイト列を生成。
    """
    all_lngs: List[float] = []
    all_lats: List[float] = []
    for ring in (zone_rings_wgs or [])[:1]:
        for pt in ring:
            if len(pt) >= 2:
                all_lngs.append(float(pt[0]))
                all_lats.append(float(pt[1]))

    mpp = _meters_per_pixel(center_lat, SAT_ZOOM)
    if all_lngs and all_lats:
        wxs, wys = [], []
        for lo, la in zip(all_lngs, all_lats):
            wx, wy = _latlng_to_world_px(la, lo, SAT_ZOOM)
            wxs.append(wx)
            wys.append(wy)
        min_x, max_x = min(wxs), max(wxs)
        min_y, max_y = min(wys), max(wys)
        cx_px = (min_x + max_x) * 0.5
        cy_px = (min_y + max_y) * 0.5
        raw_span_m = max(max_x - min_x, max_y - min_y) * mpp + CONTEXT_PAD_M * 2.0
    else:
        cx_px, cy_px = _latlng_to_world_px(center_lat, center_lng, SAT_ZOOM)
        raw_span_m = MIN_SPAN_M

    # 常に黄色い破線(DC配置枠: center_lat, center_lng)のど真ん中をドアップ(190〜240m四方)で撮影し、太陽光パネル等の縮小見逃しを防止
    cx_px, cy_px = _latlng_to_world_px(center_lat, center_lng, SAT_ZOOM)
    span_m = min(MAX_SPAN_M, max(MIN_SPAN_M, raw_span_m))

    half_px = (span_m * 0.5) / max(mpp, 0.05)
    left_px, right_px = cx_px - half_px, cx_px + half_px
    top_px, bottom_px = cy_px - half_px, cy_px + half_px

    gsi_img = _render_single_source_panel("gsi", left_px, top_px, right_px, bottom_px, zone_rings_wgs, fp_rings_wgs, tile_cache_dir)
    esri_img = _render_single_source_panel("esri", left_px, top_px, right_px, bottom_px, zone_rings_wgs, fp_rings_wgs, tile_cache_dir)

    used_sources: List[str] = []
    if gsi_img is not None:
        used_sources.append("gsi_z18")
    if esri_img is not None:
        used_sources.append("esri_z18")
    if not used_sources:
        return None, []

    font = _load_font(13)
    if gsi_img is not None and esri_img is not None:
        w = PANEL_PX * 2 + GAP_PX
        h = PANEL_PX + HEADER_PX
        canvas = Image.new("RGB", (w, h), (15, 23, 42))
        canvas.paste(gsi_img, (0, HEADER_PX))
        canvas.paste(esri_img, (PANEL_PX + GAP_PX, HEADER_PX))
        draw = ImageDraw.Draw(canvas)
        draw.text((10, 9), f"LEFT: GSI Aerial z=18 (~{int(round(span_m))}m) | Red=Zone, Yellow=DC", fill=(248, 250, 252), font=font)
        draw.text((PANEL_PX + GAP_PX + 10, 9), f"RIGHT: ESRI Satellite z=18 (~{int(round(span_m))}m) | Check newer state", fill=(253, 224, 71), font=font)
    else:
        only = gsi_img if gsi_img is not None else esri_img
        lbl = "GSI Aerial z=18" if gsi_img is not None else "ESRI Satellite z=18"
        canvas = Image.new("RGB", (PANEL_PX, PANEL_PX + HEADER_PX), (15, 23, 42))
        canvas.paste(only, (0, HEADER_PX))
        draw = ImageDraw.Draw(canvas)
        draw.text((10, 9), f"{lbl} (~{int(round(span_m))}m) | Red=Zone, Yellow=DC", fill=(248, 250, 252), font=font)

    buf = io.BytesIO()
    canvas.save(buf, format="JPEG", quality=86, optimize=True)
    return buf.getvalue(), used_sources


def discover_gemini_vision_models(session: requests.Session, api_key: str, override_model: str = "") -> List[str]:
    if override_model:
        return [override_model] + [m for m in PREFERRED_VISION_MODELS if m != override_model]
    try:
        r = session.get(
            f"{GEMINI_API_BASE}?pageSize=200",
            headers={"x-goog-api-key": api_key, **HTTP_HEADERS},
            timeout=15,
        )
        if r.status_code == 200:
            avail = set()
            for m in r.json().get("models") or []:
                if "generateContent" in (m.get("supportedGenerationMethods") or []):
                    avail.add(str(m.get("name") or "").replace("models/", ""))
            picked = [m for m in PREFERRED_VISION_MODELS if m in avail]
            for m in sorted(avail, reverse=True):
                low = m.lower()
                if (
                    "flash" in low
                    and not any(x in low for x in ("2.0", "2.5", "tts", "image", "live", "audio", "embedding", "thinking", "001"))
                    and m not in picked
                ):
                    picked.append(m)
            if picked:
                _log(f"[VISION] 利用可能なGeminiモデル優先順: {picked[:5]}")
                return picked[:5]
    except Exception as e:
        _log(f"[VISION] モデル一覧取得スキップ（既定リストを使用）: {e}")
    return list(PREFERRED_VISION_MODELS[:5])


def _load_fewshot_examples(manifest_path: Path = DEFAULT_FEWSHOT_MANIFEST) -> Tuple[List[Dict[str, Any]], str]:
    if not manifest_path.exists():
        return [], "none"
    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
        exs = raw.get("examples") if isinstance(raw, dict) else []
        if not isinstance(exs, list) or not exs:
            return [], "none"
        valid = []
        for ex in exs[:8]:
            if not isinstance(ex, dict) or not ex.get("visionLabel"):
                continue
            item = dict(ex)
            img_rel = ex.get("imageFile")
            if img_rel:
                p = Path(img_rel)
                if p.exists() and p.stat().st_size > 500:
                    raw_b = p.read_bytes()
                    try:
                        im = Image.open(io.BytesIO(raw_b)).convert("RGB")
                        if max(im.size) > 660:
                            ratio = 640.0 / float(max(im.size))
                            im = im.resize((max(1, int(round(im.width * ratio))), max(1, int(round(im.height * ratio)))), Image.Resampling.LANCZOS)
                            buf = io.BytesIO()
                            im.save(buf, format="JPEG", quality=76, optimize=True)
                            raw_b = buf.getvalue()
                    except Exception:
                        pass
                    item["_imageBytes"] = raw_b
            valid.append(item)
        sig = hashlib.sha1(json.dumps([
            (e.get("zoneKey"), e.get("visionLabel"), e.get("ownerLabel"), e.get("reason", ""))
            for e in valid
        ], ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:8]
        return valid, f"fs_{len(valid)}_{sig}"
    except Exception:
        return [], "none"


def _build_vision_prompt(zone_props: Dict[str, Any], sources: List[str], fewshot_examples: List[Dict[str, Any]]) -> str:
    dual_note = (
        "画像は左右2パネル構成です。左＝国土地理院航空写真(z=18)、右＝ESRI衛星画像(z=18)で同一地点です。\n"
        "撮影時期が異なるため、**左右どちらか新しい方（開発・設置が進んだ状態）に太陽光パネル・駐車場・工場ヤード・建物・現役農地が写っていれば、必ずその利用中クラスとして判定**してください。"
        if len(sources) == 2
        else f"画像は高解像度衛星画像({sources[0]})です。"
    )

    fude_missing_note = (
        "\n- ⚠️【重要】農水省の田畑ポリゴンが未取得のため、GIS上の分類が non_agri であっても実際は冬枯れの畑・水田・休耕田である可能性が高いです。必ず衛星画像から畝・耕作跡・畦畔・矩形区画を厳格に見抜いて `ACTIVE_FARM` と判定してください。"
        if zone_props.get("fudeDataMissing")
        else ""
    )
    hatake_hint = (
        "\n- ⚠️【重要】この区画は農水省の畑ポリゴン（white_farm_hatake）に登録されています。長年放置されて雑草や低木に覆われた完全な休耕荒地でない限り、耕起された土・畝（うね）・作物・周囲の畑と一体の綺麗な農地区画が見えれば `UNUSED_LAND` にせず必ず `ACTIVE_FARM` と判定してください。"
        if str(zone_props.get("agriClass") or "") == "white_farm_hatake"
        else ""
    )
    gis_hints = (
        f"- GIS参考値: 面積={zone_props.get('areaM2')}㎡({zone_props.get('areaTsubo')}坪) / "
        f"農地分類={zone_props.get('agriClass')} / 冬期NDVI={zone_props.get('winterNdviMedian')} / "
        f"大型建物(1000㎡+)外壁距離={zone_props.get('nearestLargeBldgDistM', '-')}m / "
        f"大型施設舗装帯フラグ={zone_props.get('largeBldgPavedFlag', False)} / "
        f"太陽光隣接フラグ={zone_props.get('solarAdjacent', False)}{fude_missing_note}{hatake_hint}"
    )

    fs_text = ""
    if fewshot_examples:
        lines = ["【オーナー正解フィードバック学習例（重要・判断基準に反映すること）】"]
        for i, ex in enumerate(fewshot_examples, start=1):
            lines.append(
                f"例{i}: 正解クラス={ex.get('visionLabel')} (オーナー評価={ex.get('ownerLabel')}) / "
                f"理由={ex.get('reason') or ex.get('memo') or '-'}"
            )
        fs_text = "\n" + "\n".join(lines) + "\n"

    return f"""あなたは小型データセンター（6.6kV・450〜900坪）用地ソーシング専門の衛星画像検品AIです。
{dual_note}
赤い実線＝判定対象の候補ポリゴン、黄色い破線＝想定DC配置枠(約30m×50m)です。
**特に赤線内および黄破線（DC配置枠）の土地現況**と、周囲80〜100mの施設との一体性を厳格に目視判定してください。

{gis_hints}
{fs_text}
【7クラス分類定義（必ず1つを選択）】
1. `UNUSED_LAND`（◎本命）: 未利用の更地、草地（背の低い草・地面が見える平坦地）、原野、雑種地、空き地、解体跡地。
   - 隣接工場の構内や現役駐車場と物理的に一体ではなく、赤線・黄破線の**内部**に太陽光パネル・駐車白線・多数の車両・大型コンテナ/荷捌き設備・整然とした耕作畝・密集した樹冠（森）がない土地。
   - 道路沿いの三角形・台形・くさび形の空き地や、草地・まばらな低木が混じる独立した未利用地も積極的に `UNUSED_LAND` として拾うこと。
   - ※**すぐ隣に太陽光発電所がある場合でも、赤線・黄破線の内部が空地・草地・雑種地であれば絶好の候補地なので必ず `UNUSED_LAND`** にする。
2. `SOLAR_PLANT`（×除外）: 太陽光発電所・メガソーラー・小規模野立て太陽光。
   - まず最初に**黄色い破線（DC配置枠）の内部を拡大注視**してください。黒〜濃紺〜青灰色の規則的なパネル列・横縞/縦縞の架台ストライプが**黄色い破線の内部に2〜4列でも入っている、または一部でも重なっている場合は100%必ず `SOLAR_PLANT`（`hasSolar: true`）として除外**すること（左右どちらか片方の画像だけに写っている場合も必ず `SOLAR_PLANT`）。
3. `ACTIVE_PARKING`（×除外）: 現役の駐車場（会社の社員駐車場・社用車置場・店舗駐車場・トラック駐車場・月極駐車場）。
   - アスファルトや砂利敷きの駐車区画、白線枠、整列した乗用車・トラックが写っている。
   - ※**重要（休日空車の見抜き）**: 会社の駐車場や月極駐車場は、休日や時間帯によって片方の画像で車両が0台（空っぽ）に見えることがあります。**左右どちらか一方の画像にでも複数車両の整列駐車や駐車区画・隣接事業所の駐車スペースが写っていれば、明らかな建物建設や農地化がない限り「更地化された」と誤認せず必ず `ACTIVE_PARKING`（または `FACTORY_YARD`）として除外**すること。
4. `FACTORY_YARD`（×除外）: 隣接する工場・物流倉庫・運送会社・土建屋・解体屋・プラント等の構内ヤード、資材置場、重機置場、および**工業団地内の工場敷地と一体の環境緑地・義務緑地・芝生帯**。
   - すぐ隣に大型工場・倉庫・事業所があり、同一敷地・同一フェンス内の舗装/砂利ヤード、または**工場立地法の緑地率義務で整備された工場横の手入れされた芝生・緩衝緑地帯・構内植栽林**は切り売り・伐採不可のため必ず `FACTORY_YARD` にする。
5. `ACTIVE_FARM`（×除外）: 現役の農地（畑の畝・マルチシート・耕作土・整然とした水田・ビニールハウス・果樹園・畦畔で区切られた田畑・冬期の耕起畑や田んぼ）。
   - ※周囲を田畑に囲まれ、畦（あぜ）や矩形の農地区画・茶色く耕された土や作物の縞模様が見える土地は、冬期で収穫後でも `UNUSED_LAND` にせず必ず `ACTIVE_FARM` にする。
6. `DENSE_FOREST`（×除外）: 森林・雑木林・竹林（もこもことした濃緑の樹冠が黄色い破線（DC配置枠）の過半数を覆っている密林）。
   - ※道路沿いの過半が草地・土の開けた空き地であり、敷地端や奥に1列の樹木や冬期の長い木の影がかかっている程度の土地は `DENSE_FOREST` にせず `UNUSED_LAND` として拾うこと（配置枠の半分以上が背の高い密集樹冠そのもので覆われている場合のみ `DENSE_FOREST`）。
7. `EXISTING_BUILDING`（×除外）: GIS未登録の現役建物・倉庫や住宅の屋根・民家の庭・**工業団地内の公園広場・池/調整池まわりの遊歩道（親水公園）・グラウンドゴルフ場/運動広場・敷地内を道路が横切る分断地**など。
   - ※**公園・団地内広場・遊歩道・グラウンドゴルフ場の除外**: 池や湖畔の周囲で白い遊歩道（園路）・歩道ライン・植栽・東屋が整備された親水公園、工業団地内の共有緑地広場、綺麗に芝が刈り込まれたグラウンドゴルフ場・運動場・公園は開発不可のため絶対に `UNUSED_LAND` にせず必ず `EXISTING_BUILDING` にする。
   - ※**敷地内の道路分断の除外**: 赤線や黄色い破線（DC配置枠）の内部に、舗装道路・ガードレール付き進入路・砂利道・水路が入り込んで敷地を横切り分断している場合も必ず `EXISTING_BUILDING` にする。
   - ※民家のすぐ隣で生垣・塀・庭木で一体になっている「民家の庭・家庭菜園・裏庭」も必ず `EXISTING_BUILDING` にする。

【判定の鉄則】
- 工業地域・工場横の「舗装された空地」「砂利の資材ヤード」「白線付き駐車場」、および枠内の「太陽光パネル」を絶対に `UNUSED_LAND` と誤認しないこと（迷ったら `FACTORY_YARD` / `ACTIVE_PARKING` / `SOLAR_PLANT` を厳格に選ぶ）。
- 一方で、独立した更地・草地・原野・雑種地・平坦な疎林・太陽光発電所の隣接地を過剰に除外しないこと。
- `confidence` は 0.00〜1.00 の数値で出力。
- `reason` は左右の画像から見えた具体的な特徴を日本語55文字以内で簡潔に記載すること。

必ず以下のJSONオブジェクトのみを出力してください：
{{
  "label": "UNUSED_LAND",
  "confidence": 0.88,
  "surfaceType": "grass",
  "hasSolar": false,
  "hasParking": false,
  "hasFactoryYard": false,
  "reason": "左右とも独立した平坦な草地・更地で、パネルや駐車車両なし"
}}"""


def _parse_gemini_json(resp_json: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    try:
        cands = resp_json.get("candidates") or []
        if not cands:
            return None
        parts = cands[0].get("content", {}).get("parts") or []
        texts = [str(p.get("text", "")) for p in parts if not p.get("thought") and p.get("text")]
        raw = "".join(texts).strip()
        if not raw:
            raw = "".join(str(p.get("text", "")) for p in parts if p.get("text")).strip()
        if not raw:
            return None
        cleaned = re.sub(r"^```(?:json)?\s*", "", raw)
        cleaned = re.sub(r"\s*```$", "", cleaned).strip()
        try:
            obj = json.loads(cleaned)
            return obj if isinstance(obj, dict) else None
        except Exception:
            m = re.search(r"\{.*\}", cleaned, re.S)
            if m:
                obj = json.loads(m.group(0))
                return obj if isinstance(obj, dict) else None
    except Exception:
        return None
    return None


def _call_gemini_vision_with_fallback(
    session: requests.Session,
    api_key: str,
    models: List[str],
    image_bytes: bytes,
    prompt: str,
    fewshot_examples: List[Dict[str, Any]],
    dead_models: Optional[set] = None,
    cooldown_until: Optional[Dict[str, float]] = None,
) -> Tuple[Optional[Dict[str, Any]], str, str]:
    """戻り値: (parsed_json, model_used, err_reason) — 404モデルは恒久除外・429モデルはクールダウン付きで即時切替"""
    parts: List[Dict[str, Any]] = []
    for i, ex in enumerate(fewshot_examples, start=1):
        img_b = ex.get("_imageBytes")
        if img_b:
            parts.append({"text": f"[参考正解例{i}] 正解={ex.get('visionLabel')} / 理由={ex.get('reason') or ex.get('memo') or ''}"})
            parts.append({"inlineData": {"mimeType": "image/jpeg", "data": base64.b64encode(img_b).decode("ascii")}})
    parts.append({"text": "【今回の判定対象画像】"})
    parts.append({"inlineData": {"mimeType": "image/jpeg", "data": base64.b64encode(image_bytes).decode("ascii")}})
    parts.append({"text": prompt})

    payload = {
        "contents": [{"parts": parts}],
        "generationConfig": {
            "temperature": 0.1,
            "responseMimeType": "application/json",
        },
    }
    headers = {"Content-Type": "application/json", "x-goog-api-key": api_key, **HTTP_HEADERS}

    dead = dead_models if dead_models is not None else set()
    cd = cooldown_until if cooldown_until is not None else {}

    now = time.time()
    live = [m for m in models if m not in dead]
    if not live:
        return None, "", "all_models_dead"

    # フルFlash系("lite"を含まない上位モデル)を最優先維持し、短時間クールダウンなら少し待ってlite転落を防ぐ
    full_live = [m for m in live if "lite" not in m.lower()]
    full_ready = [m for m in full_live if cd.get(m, 0.0) <= now]
    if not full_ready and full_live:
        soonest_full = min(full_live, key=lambda m: cd.get(m, 0.0))
        rem_full = cd.get(soonest_full, now) - now
        if 0.0 < rem_full <= 8.0:
            time.sleep(rem_full + 0.2)
            now = time.time()

    ready = [m for m in live if cd.get(m, 0.0) <= now]
    if not ready:
        soonest_m = min(live, key=lambda m: cd.get(m, 0.0))
        wait_s = max(0.5, min(12.0, cd.get(soonest_m, now) - now))
        time.sleep(wait_s)
        order = [soonest_m] + [m for m in live if m != soonest_m]
    else:
        order = ready + [m for m in live if m not in ready]

    last_err = "no_models"
    for model in order:
        url = f"{GEMINI_API_BASE}/{model}:generateContent"
        try:
            resp = session.post(url, headers=headers, json=payload, timeout=30)
            if resp.status_code == 200:
                parsed = _parse_gemini_json(resp.json())
                if parsed is not None:
                    return parsed, model, ""
                last_err = f"{model}:json_parse_failed"
                continue
            if resp.status_code == 404:
                dead.add(model)
                last_err = f"{model}:http_404"
                _log(f"    [VISION] {model} は利用不可(404)のため候補から除外します")
                continue
            if resp.status_code == 429:
                cd[model] = time.time() + 12.0
                last_err = f"{model}:http_429"
                continue
            if resp.status_code in (500, 502, 503, 504):
                cd[model] = time.time() + 10.0
                last_err = f"{model}:http_{resp.status_code}"
                continue
            last_err = f"{model}:http_{resp.status_code}"
            _log(f"    [VISION WARN] {model} HTTP {resp.status_code}: {resp.text[:140]}")
        except Exception as e:
            cd[model] = time.time() + 10.0
            last_err = f"{model}:{type(e).__name__}"
    return None, "", last_err


def _normalize_vision_result(
    raw: Optional[Dict[str, Any]],
    model_used: str,
    sources: List[str],
    fewshot_sig: str,
    err_reason: str = "",
    from_cache: bool = False,
) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        meta = VISION_CLASS_META["AI_UNKNOWN"]
        return {
            "status": "unknown",
            "label": "AI_UNKNOWN",
            "labelJa": meta["labelJa"],
            "shortJa": meta["shortJa"],
            "confidence": None,
            "reason": err_reason or "画像AI未判定（API未設定または取得失敗）",
            "surfaceType": "unknown",
            "hasSolar": False,
            "hasParking": False,
            "hasFactoryYard": False,
            "autoExclude": False,
            "scoreDelta": 0,
            "model": model_used or "",
            "imagerySources": sources,
            "fewshotSig": fewshot_sig,
            "fromCache": from_cache,
            "checkedAt": datetime.now(JST).strftime("%Y-%m-%d %H:%M JST"),
        }

    lbl = str(raw.get("label") or "").strip().upper()
    if lbl not in VALID_CLASSES:
        # フォールバック補正
        if raw.get("hasSolar"):
            lbl = "SOLAR_PLANT"
        elif raw.get("hasParking"):
            lbl = "ACTIVE_PARKING"
        elif raw.get("hasFactoryYard"):
            lbl = "FACTORY_YARD"
        else:
            lbl = "AI_UNKNOWN"

    try:
        conf = round(max(0.0, min(1.0, float(raw.get("confidence", 0.75)))), 2)
    except Exception:
        conf = 0.75

    has_solar = bool(raw.get("hasSolar", False)) or lbl == "SOLAR_PLANT"
    has_parking = bool(raw.get("hasParking", False)) or lbl == "ACTIVE_PARKING"
    has_yard = bool(raw.get("hasFactoryYard", False)) or lbl == "FACTORY_YARD"

    # UNUSED_LANDと答えつつ明確なノイズフラグや理由文の自己矛盾がある場合の安全側ガード
    reason_txt = str(raw.get("reason") or "")
    if lbl == "UNUSED_LAND":
        if has_solar or ("枠内に太陽光" in reason_txt) or ("SOLAR_PLANT" in reason_txt):
            lbl = "SOLAR_PLANT"
            has_solar = True
        elif has_parking or ("駐車場として利用" in reason_txt) or ("ACTIVE_PARKING" in reason_txt):
            lbl = "ACTIVE_PARKING"
            has_parking = True
        elif has_yard or ("FACTORY_YARD" in reason_txt):
            lbl = "FACTORY_YARD"
            has_yard = True
        elif any(k in reason_txt for k in ("遊歩道", "親水公園", "グラウンドゴルフ", "公園広場", "道路が横切")):
            lbl = "EXISTING_BUILDING"
        elif any(k in reason_txt for k in ("耕作中", "畑の畝", "現役の畑", "現役の農地")):
            lbl = "ACTIVE_FARM"

    meta = VISION_CLASS_META.get(lbl, VISION_CLASS_META["AI_UNKNOWN"])
    auto_ex = bool(lbl in AUTO_EXCLUDE_CLASSES and conf >= AUTO_EXCLUDE_MIN_CONF)

    return {
        "status": "ok" if lbl != "AI_UNKNOWN" else "unknown",
        "label": lbl,
        "labelJa": meta["labelJa"],
        "shortJa": meta["shortJa"],
        "confidence": conf if lbl != "AI_UNKNOWN" else None,
        "reason": str(raw.get("reason") or "")[:90],
        "surfaceType": str(raw.get("surfaceType") or "unknown")[:30],
        "hasSolar": has_solar,
        "hasParking": has_parking,
        "hasFactoryYard": has_yard,
        "autoExclude": auto_ex,
        "scoreDelta": meta["scoreDelta"] if auto_ex or lbl in ("UNUSED_LAND", "ACTIVE_FARM") else 0,
        "model": model_used,
        "imagerySources": sources,
        "fewshotSig": fewshot_sig,
        "fromCache": from_cache,
        "checkedAt": datetime.now(JST).strftime("%Y-%m-%d %H:%M JST"),
    }


def _load_cache(cache_path: Path) -> Dict[str, Any]:
    if cache_path.exists():
        try:
            d = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(d, dict) and d.get("version") == CACHE_SCHEMA_VERSION and isinstance(d.get("entries"), dict):
                return d
        except Exception:
            pass
    return {"version": CACHE_SCHEMA_VERSION, "updatedAt": "", "entries": {}}


def _save_cache(cache: Dict[str, Any], cache_path: Path) -> None:
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache["version"] = CACHE_SCHEMA_VERSION
    cache["updatedAt"] = datetime.now(JST).strftime("%Y-%m-%d %H:%M JST")
    tmp = cache_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cache, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, cache_path)


def make_zone_vision_key(sub_id: str, lat: float, lng: float, area_m2: int, fewshot_sig: str) -> str:
    area_bucket = int(round(area_m2 / 250.0) * 250)
    return f"{sub_id}::{lat:.4f},{lng:.4f}::{area_bucket}::{fewshot_sig}"


def screen_candidates_with_vision(
    sub_id: str,
    candidates: List[Dict[str, Any]],
    session: Optional[requests.Session] = None,
    cache_path: Path = DEFAULT_CACHE_PATH,
    tile_cache_dir: Path = DEFAULT_TILE_CACHE_DIR,
    max_zones: Optional[int] = None,
    save_crops_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    scout_zones.py で抽出された候補リスト (candidates) へ visionAI 判定を付与する。
    """
    t0 = time.time()
    enabled = os.getenv("VISION_SCREEN_ENABLED", "1").strip().lower() not in ("0", "false", "no")
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    override_model = os.getenv("GEMINI_VISION_MODEL", "").strip()
    force_refresh = os.getenv("VISION_FORCE_REFRESH", "0").strip() in ("1", "true", "yes")
    if max_zones is None:
        max_zones = int(os.getenv("VISION_MAX_ZONES_PER_SUB", "50"))
    call_interval = float(os.getenv("VISION_CALL_INTERVAL_SEC", "2.3"))
    dead_models: set = set()
    cooldown_until: Dict[str, float] = {}

    fewshot_examples, fewshot_sig = _load_fewshot_examples()
    cache = _load_cache(cache_path)
    entries: Dict[str, Any] = cache.setdefault("entries", {})

    if not enabled or not api_key:
        reason = "Vision AI無効設定" if not enabled else "GEMINI_API_KEY未設定"
        for c in candidates:
            c["visionAI"] = _normalize_vision_result(None, "", [], fewshot_sig, err_reason=reason)
        return {
            "enabled": enabled, "apiKeyConfigured": bool(api_key),
            "evaluated": 0, "cached": 0, "apiCalled": 0, "unknown": len(candidates),
            "autoExcluded": 0, "counts": {"AI_UNKNOWN": len(candidates)},
            "fewshotSig": fewshot_sig, "elapsedSec": round(time.time() - t0, 1),
        }

    sess = session or requests.Session()
    models = discover_gemini_vision_models(sess, api_key, override_model=override_model)

    cached_cnt = 0
    api_cnt = 0
    err_cnt = 0
    dirty = False

    if save_crops_dir is not None:
        save_crops_dir.mkdir(parents=True, exist_ok=True)

    for idx, c in enumerate(candidates):
        if idx >= max_zones:
            c["visionAI"] = _normalize_vision_result(None, "", [], fewshot_sig, err_reason=f"上限({max_zones}件)超過のため未判定")
            continue

        lat = float(c["centerLat"])
        lng = float(c["centerLng"])
        area_m2 = int(c.get("areaM2") or 0)
        ckey = make_zone_vision_key(sub_id, lat, lng, area_m2, fewshot_sig)

        if not force_refresh and ckey in entries and entries[ckey].get("status") == "ok":
            res = dict(entries[ckey])
            res["fromCache"] = True
            c["visionAI"] = res
            cached_cnt += 1
            continue

        img_bytes, sources = build_candidate_closeup_jpeg(
            lat, lng, c.get("zoneRings") or [], c.get("fpRings") or [], tile_cache_dir=tile_cache_dir
        )
        if img_bytes is None:
            c["visionAI"] = _normalize_vision_result(None, "", [], fewshot_sig, err_reason="高解像度衛星タイル取得失敗")
            err_cnt += 1
            continue

        if save_crops_dir is not None:
            crop_fn = save_crops_dir / f"{sub_id}_cand{idx + 1:02d}.jpg"
            try:
                crop_fn.write_bytes(img_bytes)
            except Exception:
                pass

        prompt = _build_vision_prompt(c, sources, fewshot_examples)
        parsed, used_model, err = _call_gemini_vision_with_fallback(
            sess, api_key, models, img_bytes, prompt, fewshot_examples,
            dead_models=dead_models, cooldown_until=cooldown_until,
        )
        res = _normalize_vision_result(parsed, used_model, sources, fewshot_sig, err_reason=err, from_cache=False)
        c["visionAI"] = res
        api_cnt += 1

        if res["status"] == "ok":
            entries[ckey] = res
            dirty = True
        else:
            err_cnt += 1

        if call_interval > 0 and idx + 1 < min(len(candidates), max_zones):
            time.sleep(call_interval)

    if dirty:
        _save_cache(cache, cache_path)

    counts: Dict[str, int] = {}
    auto_ex_cnt = 0
    for c in candidates:
        v = c.get("visionAI") or {}
        lbl = v.get("label", "AI_UNKNOWN")
        counts[lbl] = counts.get(lbl, 0) + 1
        if v.get("autoExclude"):
            auto_ex_cnt += 1

    summary = {
        "enabled": True,
        "apiKeyConfigured": True,
        "evaluated": sum(1 for c in candidates if (c.get("visionAI") or {}).get("status") == "ok"),
        "cached": cached_cnt,
        "apiCalled": api_cnt,
        "unknown": counts.get("AI_UNKNOWN", 0),
        "autoExcluded": auto_ex_cnt,
        "counts": counts,
        "modelsTried": models[:3],
        "fewshotSig": fewshot_sig,
        "elapsedSec": round(time.time() - t0, 1),
    }
    _log(
        f"  [VISION] 完了 ({summary['elapsedSec']}秒): 判定済={summary['evaluated']}/{len(candidates)} "
        f"(新規={api_cnt}, キャッシュ={cached_cnt}, 未判定={summary['unknown']}) | "
        f"AI自動除外={auto_ex_cnt}件 | 内訳={counts}"
    )
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="既存GeoJSONへPhase 3-A Vision AI判定を適用する単体CLI")
    parser.add_argument("--geojson", required=True, help="対象GeoJSONファイルパス")
    parser.add_argument("--save-crops", default="", help="デバッグ用アップ画像保存先フォルダ")
    args = parser.parse_args()

    gp = Path(args.geojson)
    gj = json.loads(gp.read_text(encoding="utf-8"))
    meta = gj.get("metadata") or {}
    sub_id = meta.get("subId") or gp.stem
    zone_feats = [f for f in (gj.get("features") or []) if (f.get("properties") or {}).get("featureType") == "land_zone"]
    fp_by_zid = {
        (f.get("properties") or {}).get("zoneId"): (f.get("geometry") or {}).get("coordinates") or []
        for f in (gj.get("features") or [])
        if (f.get("properties") or {}).get("featureType") == "dc_footprint"
    }

    cands = []
    for f in zone_feats:
        p = f["properties"]
        cands.append({
            **p,
            "zoneRings": (f.get("geometry") or {}).get("coordinates") or [],
            "fpRings": fp_by_zid.get(p.get("zoneId"), []),
        })

    crops_dir = Path(args.save_crops) if args.save_crops else None
    summary = screen_candidates_with_vision(sub_id, cands, save_crops_dir=crops_dir)
    for f, c in zip(zone_feats, cands):
        f["properties"]["visionAI"] = c["visionAI"]
    meta["visionSummary"] = summary
    gj["metadata"] = meta
    gp.write_text(json.dumps(gj, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    _log(f"[VISION CLI] 更新完了: {gp}")


if __name__ == "__main__":
    main()
