# === START: scripts/urban_plan.py ===
"""
GridScout 6.6kV - 都市計画4分類（非線引き・市街化・調整区域・区域外）取得・キャッシュモジュール (v1.0)

【設計原則】
- 変電所魅力度スコア (M1〜M4 / bottleneckIndex / gridBottleneckIndex) には一切関与しない独立モジュール。
- 国土交通省「不動産情報ライブラリ」XKT001（都市計画区域/区域区分・GeoJSON）を z=15 タイル単位で取得し、
  変電所座標の包含判定および周辺1km圏内の4分類割合・ポリゴン情報を data/urban_plan_cache.json へ永続保存する。
- 4分類の定義（表示色・ダッシュボード共通）：
    1. non_line          : 非線引き区域（緑系 #10b981）
    2. urbanization_area : 市街化区域（青系 #2563eb）
    3. control_area      : 市街化調整区域（赤系 #ef4444）
    4. outside_area      : 都市計画区域外（灰系 #64748b）
"""

import json
import math
import os
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import requests

CACHE_VERSION = "v1.0"
DEFAULT_CACHE_PATH = os.path.join("data", "urban_plan_cache.json")
DEFAULT_ZOOM = 15
DEFAULT_MAX_TILES = 120
DEFAULT_MAX_SECONDS = 120

XKT001_ENDPOINT = "https://www.reinfolib.mlit.go.jp/ex-api/external/XKT001"

CATEGORY_META: Dict[str, Dict[str, str]] = {
    "non_line": {
        "code": "non_line",
        "label": "非線引き区域",
        "shortLabel": "非線引き",
        "color": "#10b981",
        "dcSuitability": "◎ 最優先（調整区域の建築制限なし・非線引き平地）",
    },
    "urbanization_area": {
        "code": "urbanization_area",
        "label": "市街化区域",
        "shortLabel": "市街化区域",
        "color": "#2563eb",
        "dcSuitability": "○ 用途地域次第（工業・準工業系なら有力／住居系は要確認）",
    },
    "control_area": {
        "code": "control_area",
        "label": "市街化調整区域",
        "shortLabel": "調整区域",
        "color": "#ef4444",
        "dcSuitability": "✕ 原則建築不可（DC建屋・建築確認は原則NG）",
    },
    "outside_area": {
        "code": "outside_area",
        "label": "都市計画区域外",
        "shortLabel": "区域外",
        "color": "#64748b",
        "dcSuitability": "△ 規制緩・光幹線や道路インフラを要確認",
    },
}

REQUEST_HEADERS = {
    "User-Agent": "GridScout-TEPCO/6.0 (+https://github.com/875tokaemta/gridscout-tepco)",
    "Accept": "application/json, */*",
}


def _log(msg: str) -> None:
    print(msg, flush=True)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _is_coord_confirmed(rec: Dict[str, Any]) -> bool:
    acc = str(rec.get("coordAccuracy") or rec.get("coordStatus") or "").strip()
    if acc in ("exact_osm", "manual_override"):
        return True
    if rec.get("infraEvaluated") is True and acc not in ("approx_geocoded", "unlocated"):
        return True
    return False


def _lat_lng_to_tile_xy(lat: float, lng: float, zoom: int) -> Tuple[int, int]:
    clamped_lat = max(-85.05112878, min(85.05112878, lat))
    n = 2 ** zoom
    x = int(math.floor((lng + 180.0) / 360.0 * n))
    lat_rad = math.radians(clamped_lat)
    y = int(math.floor((1.0 - math.log(math.tan(lat_rad) + 1.0 / math.cos(lat_rad)) / math.pi) / 2.0 * n))
    x = max(0, min(n - 1, x))
    y = max(0, min(n - 1, y))
    return x, y


def _tile_xy_to_lat_lng(x: int, y: int, zoom: int) -> Tuple[float, float]:
    n = 2 ** zoom
    lng = x / n * 360.0 - 180.0
    lat_rad = math.atan(math.sinh(math.pi * (1.0 - 2.0 * y / n)))
    lat = math.degrees(lat_rad)
    return lat, lng


def _haversine_m(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6371000.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return 2.0 * r * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))


def _pt_in_ring(lng: float, lat: float, ring: List[List[float]]) -> bool:
    """GeoJSON座標配列 [lng, lat] の外周リングに対する Point-in-Polygon (Ray-casting)"""
    inside = False
    n = len(ring)
    if n < 3:
        return False
    j = n - 1
    for i in range(n):
        xi, yi = float(ring[i][0]), float(ring[i][1])
        xj, yj = float(ring[j][0]), float(ring[j][1])
        cond_y = (yi > lat) != (yj > lat)
        if cond_y:
            denom = (yj - yi) if abs(yj - yi) > 1e-15 else 1e-15
            x_intersect = (xj - xi) * (lat - yi) / denom + xi
            if lng < x_intersect:
                inside = not inside
        j = i
    return inside


def _pt_in_polygon_with_holes(lng: float, lat: float, rings: List[List[List[float]]]) -> bool:
    if not rings:
        return False
    if not _pt_in_ring(lng, lat, rings[0]):
        return False
    for hole in rings[1:]:
        if _pt_in_ring(lng, lat, hole):
            return False
    return True


def _pt_in_geometry(lng: float, lat: float, geom: Dict[str, Any]) -> bool:
    if not isinstance(geom, dict):
        return False
    gtype = geom.get("type")
    coords = geom.get("coordinates")
    if not coords:
        return False
    if gtype == "Polygon":
        return _pt_in_polygon_with_holes(lng, lat, coords)
    if gtype == "MultiPolygon":
        for poly_rings in coords:
            if _pt_in_polygon_with_holes(lng, lat, poly_rings):
                return True
    return False


def _classify_props(props: Dict[str, Any]) -> str:
    """
    国交省 XKT001 のプロパティ（区域区分名 / 都市計画区域名 等）から4分類へ正規化する。
    """
    if not isinstance(props, dict):
        return "outside_area"

    # 候補キーを優先順で探索
    kubun_vals: List[str] = []
    area_vals: List[str] = []
    for k, v in props.items():
        if v is None:
            continue
        ks = str(k).lower()
        vs = str(v).strip()
        if not vs or vs in ("-", "－", "該当なし", "不明", "null", "None"):
            continue
        if "区分" in ks or "kubun" in ks or "zone" in ks:
            kubun_vals.append(vs)
        elif "区域" in ks or "area" in ks or "city" in ks or "plan" in ks:
            area_vals.append(vs)
        else:
            kubun_vals.append(vs)

    joined_kubun = " ".join(kubun_vals)
    joined_area = " ".join(area_vals)
    joined_all = f"{joined_kubun} {joined_area}"

    # 1. 市街化調整区域（最優先で明示判定）
    if "調整区域" in joined_all or "市街化調整" in joined_all:
        return "control_area"

    # 2. 市街化区域
    if "市街化区域" in joined_all:
        return "urbanization_area"

    # 3. 非線引き区域（区域区分未設定・非線引き・用途地域のみ指定等の扱い）
    if "非線引き" in joined_all or "未線引き" in joined_all or "線引きなし" in joined_all:
        return "non_line"

    # 都市計画区域名が存在し、区域外ではない場合 → 非線引き区域
    if "区域外" in joined_all:
        return "outside_area"
    if joined_area:
        return "non_line"

    return "outside_area"


def _extract_feature_name(props: Dict[str, Any], cat_code: str) -> str:
    if not isinstance(props, dict):
        return CATEGORY_META[cat_code]["label"]
    parts: List[str] = []
    for k in ("都市計画区域名", "区域区分名", "市町村名", "名称", "name"):
        val = props.get(k)
        if val and str(val).strip() not in parts:
            parts.append(str(val).strip())
    if not parts:
        for _, v in props.items():
            if isinstance(v, str) and v.strip() and len(v.strip()) <= 40:
                parts.append(v.strip())
                break
    return " / ".join(parts) if parts else CATEGORY_META[cat_code]["label"]


def _simplify_ring(ring: List[List[float]], max_pts: int = 120) -> List[List[float]]:
    if not isinstance(ring, list) or len(ring) <= max_pts:
        return [[round(float(p[0]), 6), round(float(p[1]), 6)] for p in ring if isinstance(p, (list, tuple)) and len(p) >= 2]
    step = max(1, len(ring) // max_pts)
    out = [[round(float(ring[i][0]), 6), round(float(ring[i][1]), 6)] for i in range(0, len(ring), step) if isinstance(ring[i], (list, tuple)) and len(ring[i]) >= 2]
    last = ring[-1]
    if isinstance(last, (list, tuple)) and len(last) >= 2:
        out.append([round(float(last[0]), 6), round(float(last[1]), 6)])
    return out


def _geometry_to_simple_polygons(geom: Dict[str, Any], max_polys: int = 8) -> List[Dict[str, Any]]:
    """地図描画用に軽量化したポリゴン配列 [[lat, lng], ...] を返す"""
    if not isinstance(geom, dict):
        return []
    gtype = geom.get("type")
    coords = geom.get("coordinates")
    polys: List[Dict[str, Any]] = []

    def _add_rings(rings_list: Any) -> None:
        if len(polys) >= max_polys or not isinstance(rings_list, list) or not rings_list:
            return
        outer = _simplify_ring(rings_list[0], max_pts=100)
        if len(outer) >= 3:
            latlngs = [[pt[1], pt[0]] for pt in outer]
            polys.append({"coords": latlngs})

    if gtype == "Polygon":
        _add_rings(coords)
    elif gtype == "MultiPolygon" and isinstance(coords, list):
        for poly_rings in coords:
            _add_rings(poly_rings)
            if len(polys) >= max_polys:
                break
    return polys


def _fetch_xkt001_tile(
    session: requests.Session,
    api_key: str,
    zoom: int,
    x: int,
    y: int,
) -> Tuple[Optional[List[Dict[str, Any]]], int]:
    """
    国交省 XKT001 タイルを取得し、分類済みの地物リストを返す。
    戻り値: (features_or_None, http_status)
    """
    params = {
        "response_format": "geojson",
        "z": str(zoom),
        "x": str(x),
        "y": str(y),
    }
    headers = dict(REQUEST_HEADERS)
    headers["Ocp-Apim-Subscription-Key"] = api_key

    for attempt in range(2):
        try:
            resp = session.get(XKT001_ENDPOINT, params=params, headers=headers, timeout=20)
            code = resp.status_code
            if code == 200:
                try:
                    data = resp.json()
                except Exception:
                    return [], 200
                feats = data.get("features") if isinstance(data, dict) else []
                if not isinstance(feats, list):
                    feats = []
                parsed: List[Dict[str, Any]] = []
                for feat in feats:
                    if not isinstance(feat, dict):
                        continue
                    props = feat.get("properties") if isinstance(feat.get("properties"), dict) else {}
                    geom = feat.get("geometry") if isinstance(feat.get("geometry"), dict) else {}
                    cat = _classify_props(props)
                    parsed.append({
                        "category": cat,
                        "label": CATEGORY_META[cat]["label"],
                        "color": CATEGORY_META[cat]["color"],
                        "name": _extract_feature_name(props, cat),
                        "geometry": geom,
                        "simplePolygons": _geometry_to_simple_polygons(geom),
                    })
                return parsed, 200
            if code == 204 or code == 404:
                return [], code
            if code == 429:
                if attempt == 0:
                    time.sleep(3.0)
                    continue
                return None, 429
            if code >= 500 and attempt == 0:
                time.sleep(1.5)
                continue
            _log(f"[URBAN] XKT001 HTTP {code} (z={zoom}, x={x}, y={y}): {resp.text[:200]}")
            return None, code
        except Exception as e:
            if attempt == 0:
                time.sleep(1.0)
            else:
                _log(f"[URBAN] XKT001 通信例外 (z={zoom}, x={x}, y={y}): {e}")
    return None, 0


def _evaluate_substation_urban_plan(
    lat: float,
    lng: float,
    tile_features_map: Dict[str, List[Dict[str, Any]]],
    zoom: int,
    from_cache: bool,
) -> Dict[str, Any]:
    """
    変電所座標（＋周囲1km内サンプリング点）に対して都市計画4分類を判定し、
    フロントエンド描画用の軽量サマリー＋ポリゴンを返す。
    """
    tx, ty = _lat_lng_to_tile_xy(lat, lng, zoom)
    cand_feats: List[Dict[str, Any]] = []
    seen_keys = set()

    # 中心タイル＋隣接タイルから1km以内の地物を収集
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            tkey = f"{zoom}/{tx + dx}/{ty + dy}"
            for f in tile_features_map.get(tkey, []):
                fkey = (f["category"], f["name"], len(f.get("simplePolygons") or []))
                if fkey not in seen_keys:
                    seen_keys.add(fkey)
                    cand_feats.append(f)

    # 1. 変電所ピン直下の分類を判定
    point_cat: Optional[str] = None
    matched_name = ""
    for f in cand_feats:
        if _pt_in_geometry(lng, lat, f.get("geometry") or {}):
            point_cat = f["category"]
            matched_name = f["name"]
            break

    # 2. 変電所中心＋周囲1kmの8方位・リング（計17点）で4分類の比率を推定
    sample_pts: List[Tuple[float, float]] = [(lat, lng)]
    cos_lat = max(0.2, math.cos(math.radians(lat)))
    for rad_m in (450.0, 950.0):
        for deg in range(0, 360, 45):
            r = math.radians(deg)
            dlat = (rad_m * math.cos(r)) / 111320.0
            dlng = (rad_m * math.sin(r)) / (111320.0 * cos_lat)
            sample_pts.append((lat + dlat, lng + dlng))

    cat_hits: Dict[str, int] = {k: 0 for k in CATEGORY_META.keys()}
    for slat, slng in sample_pts:
        hit_c = "outside_area"
        for f in cand_feats:
            if _pt_in_geometry(slng, slat, f.get("geometry") or {}):
                hit_c = f["category"]
                break
        cat_hits[hit_c] += 1

    total_pts = max(1, len(sample_pts))
    ratios = {
        k: round((cat_hits[k] / total_pts) * 100.0, 1)
        for k in CATEGORY_META.keys()
    }

    if point_cat is None:
        # ポリゴン外の場合は周辺多数決、あるいは都市計画区域外
        dominant = max(cat_hits.keys(), key=lambda c: cat_hits[c])
        point_cat = dominant if cat_hits[dominant] > total_pts * 0.5 else "outside_area"

    meta = CATEGORY_META[point_cat]

    # 地図表示用に半径1.8km以内の軽量ポリゴンを最大18個まで抽出
    map_polys: List[Dict[str, Any]] = []
    for f in cand_feats:
        for sp in (f.get("simplePolygons") or []):
            coords = sp.get("coords") or []
            if not coords:
                continue
            c_lat = sum(p[0] for p in coords) / len(coords)
            c_lng = sum(p[1] for p in coords) / len(coords)
            if _haversine_m(lat, lng, c_lat, c_lng) <= 1800.0:
                map_polys.append({
                    "category": f["category"],
                    "label": f["label"],
                    "color": f["color"],
                    "name": f["name"],
                    "coords": coords,
                })
                if len(map_polys) >= 18:
                    break
        if len(map_polys) >= 18:
            break

    return {
        "status": "completed",
        "category": point_cat,
        "label": meta["label"],
        "shortLabel": meta["shortLabel"],
        "color": meta["color"],
        "dcSuitability": meta["dcSuitability"],
        "zoneName": matched_name or meta["label"],
        "ratiosPct": ratios,
        "polygons": map_polys,
        "fromCache": from_cache,
        "checkedAt": _utc_now_iso(),
    }


def _load_cache(cache_path: str) -> Dict[str, Any]:
    if not os.path.exists(cache_path):
        return {"tiles": {}, "substations": {}}
    try:
        with open(cache_path, "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, dict):
                data.setdefault("tiles", {})
                data.setdefault("substations", {})
                return data
    except Exception:
        pass
    return {"tiles": {}, "substations": {}}


def _save_cache(cache_path: str, cache: Dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(cache_path) or ".", exist_ok=True)
    tmp_path = cache_path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False, indent=2)
    os.replace(tmp_path, cache_path)


def _coords_match(entry: Dict[str, Any], lat: float, lng: float) -> bool:
    try:
        return abs(float(entry.get("lat")) - lat) < 1e-5 and abs(float(entry.get("lng")) - lng) < 1e-5
    except (TypeError, ValueError):
        return False


def enrich_urban_plan(
    records: List[Dict[str, Any]],
    cache_path: str = DEFAULT_CACHE_PATH,
    zoom: int = DEFAULT_ZOOM,
    max_tiles: Optional[int] = None,
) -> Dict[str, Any]:
    """
    全変電所レコードへ urbanPlan（都市計画4分類：非線引き・市街化・調整区域・区域外）を付与する。
    ※点数 (modules / bottleneckIndex / gridBottleneckIndex) は一切変更しない。
    """
    api_key = (
        os.environ.get("MLIT_API_KEY", "").strip()
        or os.environ.get("REINFOLIB_API_KEY", "").strip()
    )
    if max_tiles is None:
        try:
            max_tiles = int(os.environ.get("URBAN_MAX_TILES", str(DEFAULT_MAX_TILES)))
        except ValueError:
            max_tiles = DEFAULT_MAX_TILES
    try:
        max_seconds = int(os.environ.get("URBAN_MAX_SECONDS", str(DEFAULT_MAX_SECONDS)))
    except ValueError:
        max_seconds = DEFAULT_MAX_SECONDS

    t_start = time.monotonic()
    cache = _load_cache(cache_path)
    tile_cache: Dict[str, Any] = cache.get("tiles") or {}
    sub_cache: Dict[str, Any] = cache.get("substations") or {}

    # タイルキャッシュから軽量化済み地物リストを復元
    tile_features_map: Dict[str, List[Dict[str, Any]]] = {}
    for tkey, tentry in tile_cache.items():
        if isinstance(tentry, dict) and tentry.get("version") == CACHE_VERSION and isinstance(tentry.get("features"), list):
            tile_features_map[tkey] = tentry["features"]

    # 対象変電所（確定座標のみ。未確定は not_eligible）
    eligible_recs: List[Dict[str, Any]] = []
    for rec in records:
        lat = rec.get("lat")
        lng = rec.get("lng")
        if _is_coord_confirmed(rec) and isinstance(lat, (int, float)) and isinstance(lng, (int, float)):
            eligible_recs.append(rec)
        else:
            rec["urbanPlan"] = {
                "status": "not_eligible",
                "category": None,
                "label": None,
                "shortLabel": None,
                "color": None,
                "dcSuitability": "",
                "zoneName": "",
                "ratiosPct": None,
                "polygons": [],
                "fromCache": False,
            }

    # 有望度が高い順（総合BN降順 -> 系統BN降順）に並べて優先取得
    eligible_recs.sort(key=lambda r: (-(float(r.get("bottleneckIndex") or 0.0)), -(float(r.get("gridBottleneckIndex") or 0.0))))

    session = requests.Session()
    tiles_fetched = 0
    tiles_cached = 0
    cache_dirty = False
    abort_reason = ""
    consecutive_err = 0

    if not api_key:
        _log("[URBAN] MLIT_API_KEY 未設定のため国交省 XKT001 取得をスキップします（キャッシュ済みがあれば利用）")
    else:
        _log(f"[URBAN] 開始: XKT001 z={zoom} / max_tiles={max_tiles} / limit={max_seconds}秒 / api_key=あり")

    for rec in eligible_recs:
        pref = str(rec.get("pref") or "")
        name = str(rec.get("name") or "")
        lat = float(rec["lat"])
        lng = float(rec["lng"])
        skey = f"{pref}:{name}"

        # すでに変電所単位でキャッシュ済みかつ座標一致なら即適用
        cached_sub = sub_cache.get(skey)
        if (
            isinstance(cached_sub, dict)
            and cached_sub.get("version") == CACHE_VERSION
            and _coords_match(cached_sub, lat, lng)
            and isinstance(cached_sub.get("result"), dict)
            and cached_sub["result"].get("status") == "completed"
        ):
            res_copy = dict(cached_sub["result"])
            res_copy["fromCache"] = True
            rec["urbanPlan"] = res_copy
            continue

        # 必要タイル（中心タイル）を優先取得
        tx, ty = _lat_lng_to_tile_xy(lat, lng, zoom)
        tkey = f"{zoom}/{tx}/{ty}"
        if tkey not in tile_features_map:
            if not api_key:
                rec["urbanPlan"] = {
                    "status": "skipped_no_api_key",
                    "category": None,
                    "label": None,
                    "shortLabel": None,
                    "color": None,
                    "dcSuitability": "",
                    "zoneName": "",
                    "ratiosPct": None,
                    "polygons": [],
                    "fromCache": False,
                }
                continue

            if not abort_reason and (time.monotonic() - t_start) >= max_seconds:
                abort_reason = f"安全時間上限({max_seconds}秒)到達"
                _log(f"[URBAN] {abort_reason}のため、ここまでのキャッシュを保存して終了します")

            if abort_reason or tiles_fetched >= max_tiles:
                rec["urbanPlan"] = {
                    "status": "skipped_max_tiles",
                    "category": None,
                    "label": None,
                    "shortLabel": None,
                    "color": None,
                    "dcSuitability": "",
                    "zoneName": "",
                    "ratiosPct": None,
                    "polygons": [],
                    "fromCache": False,
                }
                continue

            tiles_fetched += 1
            feats, code = _fetch_xkt001_tile(session, api_key, zoom, tx, ty)
            if feats is not None:
                consecutive_err = 0
                tile_features_map[tkey] = feats
                tile_cache[tkey] = {
                    "version": CACHE_VERSION,
                    "fetchedAt": _utc_now_iso(),
                    "features": feats,
                }
                cache_dirty = True
            else:
                consecutive_err += 1
                rec["urbanPlan"] = {
                    "status": "error",
                    "category": None,
                    "label": None,
                    "shortLabel": None,
                    "color": None,
                    "dcSuitability": "",
                    "zoneName": "",
                    "ratiosPct": None,
                    "polygons": [],
                    "fromCache": False,
                }
                if code in (401, 403) or consecutive_err >= 3:
                    abort_reason = f"APIエラー継続(HTTP {code})"
                    _log(f"[URBAN] {abort_reason}のため残りのタイル取得を中断します")
                continue
            time.sleep(0.25)
        else:
            tiles_cached += 1

        evaluated = _evaluate_substation_urban_plan(lat, lng, tile_features_map, zoom, from_cache=(tiles_fetched == 0))
        rec["urbanPlan"] = evaluated
        sub_cache[skey] = {
            "version": CACHE_VERSION,
            "lat": lat,
            "lng": lng,
            "result": evaluated,
        }
        cache_dirty = True

    if cache_dirty or not os.path.exists(cache_path):
        cache["tiles"] = tile_cache
        cache["substations"] = sub_cache
        _save_cache(cache_path, cache)

    counts = {k: 0 for k in CATEGORY_META.keys()}
    completed_cnt = 0
    for rec in eligible_recs:
        up = rec.get("urbanPlan") or {}
        if up.get("status") == "completed":
            completed_cnt += 1
            cat = up.get("category")
            if cat in counts:
                counts[cat] += 1

    elapsed_sec = round(time.monotonic() - t_start, 1)
    summary = {
        "eligible": len(eligible_recs),
        "completed": completed_cnt,
        "tilesFetched": tiles_fetched,
        "tilesCached": tiles_cached,
        "apiKeyConfigured": bool(api_key),
        "elapsedSec": elapsed_sec,
        "abortReason": abort_reason,
        "counts": counts,
    }
    _log(
        f"[URBAN] 完了({elapsed_sec}秒): 対象={len(eligible_recs)}件 / 判定済={completed_cnt}件 "
        f"(新規タイル={tiles_fetched} / タイルキャッシュ={tiles_cached}) | "
        f"非線引き={counts['non_line']} / 市街化={counts['urbanization_area']} / "
        f"調整区域={counts['control_area']} / 区域外={counts['outside_area']}"
    )
    return summary
# === END: scripts/urban_plan.py ===
