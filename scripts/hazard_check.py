# === START: scripts/hazard_check.py ===
#!/usr/bin/env python3
"""
変電所直下・周辺ハザード自動判定モジュール (v1.0)
- 使用データ: 国土交通省/国土地理院「重ねるハザードマップ」公式オープンデータタイル (z=15)
  * 洪水浸水想定区域(想定最大規模 L2): 01_flood_l2_shinsuishin_data
  * 土砂災害警戒区域(土石流/急傾斜/地すべり): 05_dosekiryukeikaikuiki / 05_kyukeishakeikaikuiki / 05_jisuberikeikaikuiki
  * 津波浸水想定: 04_tsunami_newlegend_data
- 判定項目:
  1) directHazard: 変電所直下(中心約12m四方)が洪水/土砂/津波のいずれかに該当するか
  2) around1kmFloodPct: 変電所周囲1.0km円内の洪水浸水想定面積率(%) ※除外せず参考情報として保持
- 特徴: 画面のハザードマップ表示と100%同一タイルで判定するためズレが発生しない。
        HTTP 404 = ハザード区域外(安全)、通信エラー/5xx = 未取得(UNKNOWN)として厳密分離。
"""
import io
import json
import math
import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests
from PIL import Image

JST = timezone(timedelta(hours=9))
DATA_DIR = Path("data")
HAZARD_CACHE_FILE = DATA_DIR / "hazard_cache.json"
CACHE_VERSION = "v1.0"

HAZARD_ZOOM = 15
TOKYO_LAT = 35.681236
TOKYO_LNG = 139.767125

TILE_URLS = {
    "flood": "https://disaportaldata.gsi.go.jp/raster/01_flood_l2_shinsuishin_data/{z}/{x}/{y}.png",
    "ls_doseki": "https://disaportaldata.gsi.go.jp/raster/05_dosekiryukeikaikuiki/{z}/{x}/{y}.png",
    "ls_kyukei": "https://disaportaldata.gsi.go.jp/raster/05_kyukeishakeikaikuiki/{z}/{x}/{y}.png",
    "ls_jisuberi": "https://disaportaldata.gsi.go.jp/raster/05_jisuberikeikaikuiki/{z}/{x}/{y}.png",
    "tsunami": "https://disaportaldata.gsi.go.jp/raster/04_tsunami_newlegend_data/{z}/{x}/{y}.png",
}

HTTP_HEADERS = {
    "User-Agent": "GridScout66kV-HazardCheck/1.0 (https://github.com/875tokaemta/gridscout-tepco)"
}

# 洪水浸水想定(想定最大規模) 公式凡例RGBの代表色
FLOOD_LEGEND_COLORS = [
    ("0.5m未満", (247, 245, 169)),
    ("0.5〜3m", (255, 216, 192)),
    ("3〜5m", (255, 183, 183)),
    ("5〜10m", (255, 145, 145)),
    ("10〜20m", (242, 133, 201)),
    ("20m以上", (220, 122, 220)),
]


def _haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6371.0
    dlat = math.radians(lat2 - lat1)
    dlng = math.radians(lng2 - lng1)
    a = math.sin(dlat / 2.0) ** 2 + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlng / 2.0) ** 2
    return 2.0 * r * math.asin(min(1.0, math.sqrt(a)))


def _latlng_to_tile_px(lat: float, lng: float, z: int) -> Tuple[int, int, int, int]:
    n = 2 ** z
    fx = (lng + 180.0) / 360.0 * n
    lat_r = math.radians(lat)
    fy = (1.0 - math.asinh(math.tan(lat_r)) / math.pi) / 2.0 * n
    tx = max(0, min(n - 1, int(math.floor(fx))))
    ty = max(0, min(n - 1, int(math.floor(fy))))
    px = max(0, min(255, int(math.floor((fx - tx) * 256.0))))
    py = max(0, min(255, int(math.floor((fy - ty) * 256.0))))
    return tx, ty, px, py


def _classify_flood_rgb(r: int, g: int, b: int) -> str:
    best_lbl = "浸水あり"
    best_d = 1e18
    for lbl, (cr, cg, cb) in FLOOD_LEGEND_COLORS:
        d = (r - cr) ** 2 + (g - cg) ** 2 + (b - cb) ** 2
        if d < best_d:
            best_d = d
            best_lbl = lbl
    return best_lbl


def _classify_landslide_rgb(r: int, g: int, b: int) -> str:
    # 特別警戒区域(レッドゾーン)は赤〜紫系、警戒区域(イエローゾーン)は黄〜橙系
    if r >= 150 and g <= 110:
        return "特別警戒"
    return "警戒"


def _fetch_tile_rgba(session: requests.Session, layer: str, z: int, tx: int, ty: int) -> Tuple[str, Optional[Image.Image]]:
    """
    戻り値:
      ("ok", PIL.Image RGBA) : タイルあり
      ("empty", None)        : HTTP 404（該当ハザード区域なし）
      ("error", None)        : 通信失敗・5xx（UNKNOWN扱い）
    """
    url = TILE_URLS[layer].format(z=z, x=tx, y=ty)
    for attempt in range(2):
        try:
            resp = session.get(url, headers=HTTP_HEADERS, timeout=10)
            if resp.status_code == 200 and resp.content:
                img = Image.open(io.BytesIO(resp.content)).convert("RGBA")
                return "ok", img
            if resp.status_code == 404:
                return "empty", None
            if resp.status_code in (429, 500, 502, 503, 504):
                time.sleep(0.4 * (attempt + 1))
                continue
            return "error", None
        except Exception:
            if attempt == 0:
                time.sleep(0.3)
    return "error", None


def _sample_direct_pixel(img: Optional[Image.Image], px: int, py: int) -> Tuple[bool, Optional[Tuple[int, int, int]]]:
    """中心3x3ピクセル(約12m四方)のアルファ値から直下該当を判定"""
    if img is None:
        return False, None
    pix = img.load()
    c_r, c_g, c_b, c_a = pix[px, py]
    if c_a >= 80:
        return True, (c_r, c_g, c_b)
    hit_rgbs = []
    for dy in (-1, 0, 1):
        ny = py + dy
        if not (0 <= ny <= 255):
            continue
        for dx in (-1, 0, 1):
            nx = px + dx
            if not (0 <= nx <= 255):
                continue
            r, g, b, a = pix[nx, ny]
            if a >= 40:
                hit_rgbs.append((r, g, b))
    if len(hit_rgbs) >= 2:
        return True, hit_rgbs[0]
    return False, None


def _calc_around_1km_ratio(
    tile_imgs: Dict[Tuple[int, int], Optional[Image.Image]],
    lat: float,
    tx_c: int,
    ty_c: int,
    px_c: int,
    py_c: int,
    z: int,
    step_px: int = 4,
) -> float:
    """変電所周囲1.0km円内のハザード着色割合(%)を高速サンプリング算出"""
    mpp = 156543.03392 * math.cos(math.radians(lat)) / (2 ** z)
    r_px = 1000.0 / max(mpp, 0.1)
    r_px_sq = r_px * r_px
    r_int = int(math.ceil(r_px))

    cx_abs = tx_c * 256 + px_c
    cy_abs = ty_c * 256 + py_c

    loaded = {k: (img.load() if img is not None else None) for k, img in tile_imgs.items()}
    total = 0
    hits = 0
    for dy in range(-r_int, r_int + 1, step_px):
        for dx in range(-r_int, r_int + 1, step_px):
            if dx * dx + dy * dy > r_px_sq:
                continue
            total += 1
            ax = cx_abs + dx
            ay = cy_abs + dy
            ttx, ppx = divmod(ax, 256)
            tty, ppy = divmod(ay, 256)
            pix = loaded.get((ttx, tty))
            if pix is not None and pix[ppx, ppy][3] >= 40:
                hits += 1
    if total == 0:
        return 0.0
    return round(hits / total * 100.0, 1)


def _load_cache() -> Dict[str, Any]:
    if not HAZARD_CACHE_FILE.exists():
        return {"version": CACHE_VERSION, "updatedAt": "", "byKey": {}}
    try:
        raw = json.loads(HAZARD_CACHE_FILE.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and raw.get("version") == CACHE_VERSION and isinstance(raw.get("byKey"), dict):
            return raw
    except Exception:
        pass
    return {"version": CACHE_VERSION, "updatedAt": "", "byKey": {}}


def _save_cache(cache: Dict[str, Any]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    cache["version"] = CACHE_VERSION
    cache["updatedAt"] = datetime.now(JST).strftime("%Y-%m-%d %H:%M JST")
    HAZARD_CACHE_FILE.write_text(json.dumps(cache, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def _sub_cache_key(item: Dict[str, Any]) -> str:
    lat = round(float(item.get("lat") or 0.0), 5)
    lng = round(float(item.get("lng") or 0.0), 5)
    return f"{item.get('pref', '')}::{item.get('name', '')}::{lat:.5f},{lng:.5f}"


def enrich_hazard(items: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    確定座標(exact_osm / manual_override)の変電所に対し、
    直下ハザード有無と周囲1.0km浸水率(%)を付与して統計サマリーを返す。
    """
    t0 = time.time()
    max_runtime = float(os.getenv("HAZARD_MAX_RUNTIME_SEC", "180"))
    max_new_subs = int(os.getenv("HAZARD_MAX_NEW_SUBS", "950"))

    cache = _load_cache()
    by_key: Dict[str, Dict[str, Any]] = cache.get("byKey", {})

    eligible: List[Dict[str, Any]] = []
    for it in items:
        if it.get("coordAccuracy") in ("exact_osm", "manual_override") and it.get("lat") is not None and it.get("lng") is not None:
            eligible.append(it)
        else:
            it["hazard"] = {
                "status": "not_eligible",
                "directHazard": False,
                "directFlood": False,
                "directFloodDepth": "",
                "directLandslide": False,
                "directLandslideType": "",
                "directTsunami": False,
                "directReasons": [],
                "around1kmFloodPct": None,
                "source": "gsi_disaportal_z15",
            }

    # キャッシュ未取得の変電所を抽出（東京100km圏内＋総合BN上位から優先）
    todo: List[Tuple[str, Dict[str, Any]]] = []
    cached_hits = 0
    for it in eligible:
        ck = _sub_cache_key(it)
        if ck in by_key and by_key[ck].get("status") == "ok":
            it["hazard"] = by_key[ck]
            cached_hits += 1
        else:
            todo.append((ck, it))

    def _priority_key(pair: Tuple[str, Dict[str, Any]]) -> Tuple[int, float]:
        it = pair[1]
        d_tok = _haversine_km(TOKYO_LAT, TOKYO_LNG, float(it["lat"]), float(it["lng"]))
        band = 0 if d_tok <= 105.0 else 1
        bn = float(it.get("bottleneckIndex") or 0)
        return (band, -bn)

    todo.sort(key=_priority_key)
    target_todo = todo[:max_new_subs]

    # 必要タイルを重複排除して一括収集
    needed_tiles = set()
    sub_tile_info: Dict[str, Tuple[int, int, int, int]] = {}
    for ck, it in target_todo:
        lat, lng = float(it["lat"]), float(it["lng"])
        tx, ty, px, py = _latlng_to_tile_px(lat, lng, HAZARD_ZOOM)
        sub_tile_info[ck] = (tx, ty, px, py)
        for lyr in TILE_URLS:
            needed_tiles.add((lyr, tx, ty))
        # 周囲1.0km浸水率計算用に洪水タイルのみ周囲3x3を追加
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                needed_tiles.add(("flood", tx + dx, ty + dy))

    tile_results: Dict[Tuple[str, int, int], Tuple[str, Optional[Image.Image]]] = {}
    if needed_tiles:
        session = requests.Session()
        adapter = requests.adapters.HTTPAdapter(pool_connections=12, pool_maxsize=12)
        session.mount("https://", adapter)

        def _worker(key: Tuple[str, int, int]) -> Tuple[Tuple[str, int, int], Tuple[str, Optional[Image.Image]]]:
            lyr, tx, ty = key
            return key, _fetch_tile_rgba(session, lyr, HAZARD_ZOOM, tx, ty)

        with ThreadPoolExecutor(max_workers=8) as ex:
            futs = [ex.submit(_worker, k) for k in needed_tiles]
            for fut in as_completed(futs):
                if (time.time() - t0) > max_runtime:
                    break
                try:
                    k, res = fut.result()
                    tile_results[k] = res
                except Exception:
                    pass

    new_done = 0
    new_err = 0
    for ck, it in target_todo:
        tx, ty, px, py = sub_tile_info[ck]
        # 中心5レイヤーの取得確認
        center_statuses = [tile_results.get((lyr, tx, ty), ("error", None)) for lyr in TILE_URLS]
        if any(st == "error" for st, _ in center_statuses):
            it["hazard"] = {
                "status": "unknown",
                "directHazard": False,
                "directFlood": False,
                "directFloodDepth": "",
                "directLandslide": False,
                "directLandslideType": "",
                "directTsunami": False,
                "directReasons": [],
                "around1kmFloodPct": None,
                "source": "gsi_disaportal_z15",
            }
            new_err += 1
            continue

        flood_img = tile_results.get(("flood", tx, ty), ("empty", None))[1]
        tsunami_img = tile_results.get(("tsunami", tx, ty), ("empty", None))[1]

        d_flood, f_rgb = _sample_direct_pixel(flood_img, px, py)
        f_depth = _classify_flood_rgb(*f_rgb) if (d_flood and f_rgb) else ""

        d_tsunami, _ = _sample_direct_pixel(tsunami_img, px, py)

        d_ls = False
        ls_types = []
        for lyr_k, jp_name in (("ls_doseki", "土石流"), ("ls_kyukei", "急傾斜"), ("ls_jisuberi", "地すべり")):
            ls_img = tile_results.get((lyr_k, tx, ty), ("empty", None))[1]
            hit, ls_rgb = _sample_direct_pixel(ls_img, px, py)
            if hit:
                d_ls = True
                grade = _classify_landslide_rgb(*ls_rgb) if ls_rgb else "警戒"
                ls_types.append(f"{jp_name}({grade})")

        reasons = []
        if d_flood:
            reasons.append(f"洪水浸水想定({f_depth})")
        if d_ls:
            reasons.append("土砂災害(" + "･".join(ls_types) + ")")
        if d_tsunami:
            reasons.append("津波浸水想定")

        # 周囲1.0km洪水浸水率(%)の算出
        flood_3x3: Dict[Tuple[int, int], Optional[Image.Image]] = {}
        around_ok = True
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                st, im = tile_results.get(("flood", tx + dx, ty + dy), ("error", None))
                if st == "error":
                    around_ok = False
                flood_3x3[(tx + dx, ty + dy)] = im
        around_flood_pct = (
            _calc_around_1km_ratio(flood_3x3, float(it["lat"]), tx, ty, px, py, HAZARD_ZOOM)
            if around_ok else None
        )

        rec = {
            "status": "ok",
            "directHazard": bool(d_flood or d_ls or d_tsunami),
            "directFlood": bool(d_flood),
            "directFloodDepth": f_depth,
            "directLandslide": bool(d_ls),
            "directLandslideType": "･".join(ls_types),
            "directTsunami": bool(d_tsunami),
            "directReasons": reasons,
            "around1kmFloodPct": around_flood_pct,
            "source": "gsi_disaportal_z15",
        }
        it["hazard"] = rec
        by_key[ck] = rec
        new_done += 1

    # 上限超で今回スキップされた未処理分
    for ck, it in todo[max_new_subs:]:
        it["hazard"] = {
            "status": "deferred",
            "directHazard": False,
            "directFlood": False,
            "directFloodDepth": "",
            "directLandslide": False,
            "directLandslideType": "",
            "directTsunami": False,
            "directReasons": [],
            "around1kmFloodPct": None,
            "source": "gsi_disaportal_z15",
        }

    if new_done > 0 or not HAZARD_CACHE_FILE.exists():
        cache["byKey"] = by_key
        _save_cache(cache)

    ok_items = [it for it in eligible if it.get("hazard", {}).get("status") == "ok"]
    direct_ng = sum(1 for it in ok_items if it["hazard"].get("directHazard"))
    direct_fl = sum(1 for it in ok_items if it["hazard"].get("directFlood"))
    direct_ls = sum(1 for it in ok_items if it["hazard"].get("directLandslide"))
    direct_ts = sum(1 for it in ok_items if it["hazard"].get("directTsunami"))
    around_high = sum(1 for it in ok_items if not it["hazard"].get("directHazard") and (it["hazard"].get("around1kmFloodPct") or 0) >= 50.0)

    stats = {
        "eligible": len(eligible),
        "completed": len(ok_items),
        "cached": cached_hits,
        "newlyEvaluated": new_done,
        "errors": new_err,
        "tilesFetched": len(tile_results),
        "directHazardCount": direct_ng,
        "directFloodCount": direct_fl,
        "directLandslideCount": direct_ls,
        "directTsunamiCount": direct_ts,
        "safeDirectButHighAroundFloodCount": around_high,
        "elapsedSec": round(time.time() - t0, 1),
    }
    print(
        f"[HAZARD] 変電所ハザード判定完了 ({stats['elapsedSec']}秒): "
        f"対象={stats['eligible']}件 / 完了={stats['completed']}件 (キャッシュ={cached_hits} / 新規={new_done} / エラー={new_err} / タイル={len(tile_results)}) | "
        f"直下ハザードあり={direct_ng}件 (洪水={direct_fl} / 土砂={direct_ls} / 津波={direct_ts}) | "
        f"直下安全＆周囲1km浸水50%超(残す対象)={around_high}件",
        flush=True,
    )
    return stats
# === END: scripts/hazard_check.py ===
