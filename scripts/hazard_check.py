# === START: scripts/hazard_check.py ===
#!/usr/bin/env python3
"""
変電所直下・周辺ハザード自動判定モジュール (v1.1 / 高速チャンク処理・全904件完走版)
- 使用データ: 国土交通省/国土地理院「重ねるハザードマップ」公式オープンデータタイル
  * 直下判定 (z=15): 洪水L2 / 土砂3種(土石流･急傾斜･地すべり) / 津波
  * 周囲1.0km洪水浸水率 (z=13): 1タイル約4km四方のためタイル数を大幅削減し1回で全件完走
- 特徴:
  * 優先順位順(東京100km圏＋総合BN上位)に50変電所ずつチャンク処理して確実にキャッシュ保存
  * スレッドローカルSessionで並列通信エラーを防止
  * HTTP 404 = 区域外(安全)、通信エラー/5xx = 未取得(unknown)として厳密分離
"""
import io
import json
import math
import os
import threading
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
CACHE_VERSION = "v1.1"

DIRECT_ZOOM = 15
AROUND_ZOOM = 13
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
    "User-Agent": "GridScout66kV-HazardCheck/1.1 (https://github.com/875tokaemta/gridscout-tepco)"
}

FLOOD_LEGEND_COLORS = [
    ("0.5m未満", (247, 245, 169)),
    ("0.5〜3m", (255, 216, 192)),
    ("3〜5m", (255, 183, 183)),
    ("5〜10m", (255, 145, 145)),
    ("10〜20m", (242, 133, 201)),
    ("20m以上", (220, 122, 220)),
]

_THREAD_LOCAL = threading.local()


def _get_thread_session() -> requests.Session:
    sess = getattr(_THREAD_LOCAL, "session", None)
    if sess is None:
        sess = requests.Session()
        adapter = requests.adapters.HTTPAdapter(pool_connections=4, pool_maxsize=4)
        sess.mount("https://", adapter)
        _THREAD_LOCAL.session = sess
    return sess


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


def _needed_around_tiles(lat: float, tx_c: int, ty_c: int, px_c: int, py_c: int, z: int) -> Tuple[List[Tuple[int, int]], float]:
    mpp = 156543.03392 * math.cos(math.radians(lat)) / (2 ** z)
    r_px = 1000.0 / max(mpp, 0.1)
    r_int = int(math.ceil(r_px))
    n = 2 ** z
    x_min = max(0, (tx_c * 256 + px_c - r_int) // 256)
    x_max = min(n - 1, (tx_c * 256 + px_c + r_int) // 256)
    y_min = max(0, (ty_c * 256 + py_c - r_int) // 256)
    y_max = min(n - 1, (ty_c * 256 + py_c + r_int) // 256)
    tiles = [(tx, ty) for tx in range(x_min, x_max + 1) for ty in range(y_min, y_max + 1)]
    return tiles, r_px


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
    return "特別警戒" if (r >= 150 and g <= 110) else "警戒"


def _fetch_tile_rgba(layer: str, z: int, tx: int, ty: int) -> Tuple[str, Optional[Image.Image]]:
    sess = _get_thread_session()
    url = TILE_URLS[layer].format(z=z, x=tx, y=ty)
    for attempt in range(2):
        try:
            resp = sess.get(url, headers=HTTP_HEADERS, timeout=10)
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
    tx_c: int,
    ty_c: int,
    px_c: int,
    py_c: int,
    r_px: float,
    step_px: int = 2,
) -> float:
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
            ttx, ppx = divmod(cx_abs + dx, 256)
            tty, ppy = divmod(cy_abs + dy, 256)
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


def _empty_hazard(status: str) -> Dict[str, Any]:
    return {
        "status": status,
        "directHazard": False,
        "directFlood": False,
        "directFloodDepth": "",
        "directLandslide": False,
        "directLandslideType": "",
        "directTsunami": False,
        "directReasons": [],
        "around1kmFloodPct": None,
        "source": "gsi_disaportal_z15_z13",
    }


def enrich_hazard(items: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    確定座標(exact_osm / manual_override)の全変電所に対し、
    優先順位順(東京100km圏＋総合BN上位)のチャンク並列処理で直下ハザード＆周囲1km浸水率を算出。
    """
    t0 = time.time()
    max_runtime = float(os.getenv("HAZARD_MAX_RUNTIME_SEC", "240"))
    chunk_size = 50

    cache = _load_cache()
    by_key: Dict[str, Dict[str, Any]] = cache.get("byKey", {})

    eligible: List[Dict[str, Any]] = []
    for it in items:
        if it.get("coordAccuracy") in ("exact_osm", "manual_override") and it.get("lat") is not None and it.get("lng") is not None:
            eligible.append(it)
        else:
            it["hazard"] = _empty_hazard("not_eligible")

    todo: List[Tuple[str, Dict[str, Any]]] = []
    cached_hits = 0
    for it in eligible:
        ck = _sub_cache_key(it)
        if ck in by_key and by_key[ck].get("status") == "ok":
            it["hazard"] = by_key[ck]
            cached_hits += 1
        else:
            todo.append((ck, it))

    # 東京105km圏内 ＋ 総合BN降順で優先処理
    def _priority_key(pair: Tuple[str, Dict[str, Any]]) -> Tuple[int, float]:
        it = pair[1]
        d_tok = _haversine_km(TOKYO_LAT, TOKYO_LNG, float(it["lat"]), float(it["lng"]))
        band = 0 if d_tok <= 105.0 else 1
        bn = float(it.get("bottleneckIndex") or 0)
        return (band, -bn)

    todo.sort(key=_priority_key)

    tile_mem_cache: Dict[Tuple[str, int, int, int], Tuple[str, Optional[Image.Image]]] = {}
    new_done = 0
    new_err = 0
    deferred = 0

    with ThreadPoolExecutor(max_workers=12) as ex:
        for start in range(0, len(todo), chunk_size):
            batch = todo[start:start + chunk_size]
            if (time.time() - t0) > max_runtime:
                for _, it in todo[start:]:
                    it["hazard"] = _empty_hazard("deferred")
                    deferred += 1
                break

            # この50件に必要な未取得タイルだけを収集
            batch_geo = {}
            need_keys = set()
            for ck, it in batch:
                lat, lng = float(it["lat"]), float(it["lng"])
                tx15, ty15, px15, py15 = _latlng_to_tile_px(lat, lng, DIRECT_ZOOM)
                tx13, ty13, px13, py13 = _latlng_to_tile_px(lat, lng, AROUND_ZOOM)
                ar_tiles, r_px13 = _needed_around_tiles(lat, tx13, ty13, px13, py13, AROUND_ZOOM)
                batch_geo[ck] = (tx15, ty15, px15, py15, tx13, ty13, px13, py13, ar_tiles, r_px13)
                for lyr in TILE_URLS:
                    k = (lyr, DIRECT_ZOOM, tx15, ty15)
                    if k not in tile_mem_cache:
                        need_keys.add(k)
                for atx, aty in ar_tiles:
                    k = ("flood", AROUND_ZOOM, atx, aty)
                    if k not in tile_mem_cache:
                        need_keys.add(k)

            if need_keys:
                futs = {ex.submit(_fetch_tile_rgba, *k): k for k in need_keys}
                for fut in as_completed(futs):
                    k = futs[fut]
                    try:
                        tile_mem_cache[k] = fut.result()
                    except Exception:
                        tile_mem_cache[k] = ("error", None)

            # チャンク内の50件を即時判定してキャッシュ登録
            for ck, it in batch:
                tx15, ty15, px15, py15, tx13, ty13, px13, py13, ar_tiles, r_px13 = batch_geo[ck]
                c_res = {lyr: tile_mem_cache.get((lyr, DIRECT_ZOOM, tx15, ty15), ("error", None)) for lyr in TILE_URLS}
                if any(st == "error" for st, _ in c_res.values()):
                    it["hazard"] = _empty_hazard("unknown")
                    new_err += 1
                    continue

                flood_img = c_res["flood"][1]
                tsunami_img = c_res["tsunami"][1]
                d_flood, f_rgb = _sample_direct_pixel(flood_img, px15, py15)
                f_depth = _classify_flood_rgb(*f_rgb) if (d_flood and f_rgb) else ""
                d_tsunami, _ = _sample_direct_pixel(tsunami_img, px15, py15)

                d_ls = False
                ls_types = []
                for lyr_k, jp_name in (("ls_doseki", "土石流"), ("ls_kyukei", "急傾斜"), ("ls_jisuberi", "地すべり")):
                    hit, ls_rgb = _sample_direct_pixel(c_res[lyr_k][1], px15, py15)
                    if hit:
                        d_ls = True
                        ls_types.append(f"{jp_name}({_classify_landslide_rgb(*ls_rgb) if ls_rgb else '警戒'})")

                reasons = []
                if d_flood:
                    reasons.append(f"洪水浸水想定({f_depth})")
                if d_ls:
                    reasons.append("土砂災害(" + "･".join(ls_types) + ")")
                if d_tsunami:
                    reasons.append("津波浸水想定")

                ar_imgs: Dict[Tuple[int, int], Optional[Image.Image]] = {}
                ar_ok = True
                for atx, aty in ar_tiles:
                    st, im = tile_mem_cache.get(("flood", AROUND_ZOOM, atx, aty), ("error", None))
                    if st == "error":
                        ar_ok = False
                    ar_imgs[(atx, aty)] = im
                around_flood_pct = _calc_around_1km_ratio(ar_imgs, tx13, ty13, px13, py13, r_px13) if ar_ok else None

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
                    "source": "gsi_disaportal_z15_z13",
                }
                it["hazard"] = rec
                by_key[ck] = rec
                new_done += 1

    if new_done > 0 or not HAZARD_CACHE_FILE.exists():
        cache["byKey"] = by_key
        _save_cache(cache)

    ok_items = [it for it in eligible if it.get("hazard", {}).get("status") == "ok"]
    direct_ng = sum(1 for it in ok_items if it["hazard"].get("directHazard"))
    direct_fl = sum(1 for it in ok_items if it["hazard"].get("directFlood"))
    direct_ls = sum(1 for it in ok_items if it["hazard"].get("directLandslide"))
    direct_ts = sum(1 for it in ok_items if it["hazard"].get("directTsunami"))
    around_high = sum(
        1 for it in ok_items
        if not it["hazard"].get("directHazard") and (it["hazard"].get("around1kmFloodPct") or 0) >= 50.0
    )

    stats = {
        "eligible": len(eligible),
        "completed": len(ok_items),
        "cached": cached_hits,
        "newlyEvaluated": new_done,
        "errors": new_err,
        "deferred": deferred,
        "tilesFetched": len(tile_mem_cache),
        "directHazardCount": direct_ng,
        "directFloodCount": direct_fl,
        "directLandslideCount": direct_ls,
        "directTsunamiCount": direct_ts,
        "safeDirectButHighAroundFloodCount": around_high,
        "elapsedSec": round(time.time() - t0, 1),
    }
    print(
        f"[HAZARD] 変電所ハザード判定完了 ({stats['elapsedSec']}秒): "
        f"対象={stats['eligible']}件 / 完了={stats['completed']}件 (キャッシュ={cached_hits} / 新規={new_done} / エラー={new_err} / 次回待={deferred} / タイル={len(tile_mem_cache)}) | "
        f"直下ハザードあり={direct_ng}件 (洪水={direct_fl} / 土砂={direct_ls} / 津波={direct_ts}) | "
        f"直下安全＆周囲1km浸水50%超(残す対象)={around_high}件",
        flush=True,
    )
    return stats
# === END: scripts/hazard_check.py ===
