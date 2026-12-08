# === START: scripts/urban_plan.py ===
"""GridScout 6.6kV - 国土交通省 不動産情報ライブラリAPI (XKT001) 都市計画4分類モジュール (v2.0 混色解消・穴くり抜き・z13広域版)"""
import json
import math
import os
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests

CACHE_VERSION = "v2.0"
DEFAULT_CACHE_PATH = Path("data") / "urban_plan_cache.json"
XKT001_URL = "https://www.reinfolib.mlit.go.jp/ex-api/external/XKT001"
DEFAULT_ZOOM = 13  # 1タイル約4km四方（XKT001はz=11〜15対応）
COVER_RADIUS_KM = 1.6  # 変電所から半径1.6kmを360度カバーするタイルを取得
POLY_KEEP_RADIUS_KM = 2.2  # 変電所から2.2km圏内に掛かるポリゴンを保持
DEFAULT_MAX_TILES = int(os.environ.get("URBAN_MAX_TILES", "250"))
DEFAULT_REQUEST_INTERVAL = float(os.environ.get("URBAN_REQUEST_INTERVAL", "0.22"))
DEFAULT_MAX_RUNTIME_SEC = int(os.environ.get("URBAN_MAX_RUNTIME_SEC", "240"))

CATEGORY_META: Dict[str, Dict[str, str]] = {
    "non_line": {
        "category": "non_line",
        "label": "非線引き区域",
        "shortLabel": "非線引き",
        "color": "#10b981",
        "dcSuitability": "◎ 建設OK（調整区域の建築禁止なし・農振青地と3,000㎡開発許可に注意）",
    },
    "urbanization_area": {
        "category": "urbanization_area",
        "label": "市街化区域",
        "shortLabel": "市街化",
        "color": "#2563eb",
        "dcSuitability": "○ 建設OK（工業・準工業なら大本命／住居系用途地域は不可・地価高め）",
    },
    "control_area": {
        "category": "control_area",
        "label": "市街化調整区域",
        "shortLabel": "調整区域",
        "color": "#ef4444",
        "dcSuitability": "✕ 原則建設NG（農地・自然保護エリアのためDC建屋は原則不可）",
    },
    "outside_area": {
        "category": "outside_area",
        "label": "都市計画区域外",
        "shortLabel": "区域外",
        "color": "#64748b",
        "dcSuitability": "△ 原則建設OK（建築規制は緩いが光幹線・道路幅員を要確認）",
    },
}


def latlng_to_tile(lat: float, lng: float, z: int = DEFAULT_ZOOM) -> Tuple[int, int, int]:
    lat_clamped = max(-85.05112878, min(85.05112878, float(lat)))
    n = 2 ** z
    xtile = int((float(lng) + 180.0) / 360.0 * n)
    lat_rad = math.radians(lat_clamped)
    ytile = int((1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n)
    xtile = max(0, min(n - 1, xtile))
    ytile = max(0, min(n - 1, ytile))
    return z, xtile, ytile


def tiles_covering_radius(lat: float, lng: float, radius_km: float = COVER_RADIUS_KM, z: int = DEFAULT_ZOOM) -> List[Tuple[int, int, int]]:
    """変電所を中心とする半径radius_kmの矩形に重なるzタイル一覧（通常1〜4枚）を返す"""
    dlat = radius_km / 111.0
    dlng = radius_km / max(20.0, 111.0 * math.cos(math.radians(lat)))
    _, x_min, y_min = latlng_to_tile(lat + dlat, lng - dlng, z)
    _, x_max, y_max = latlng_to_tile(lat - dlat, lng + dlng, z)
    tiles: List[Tuple[int, int, int]] = []
    for x in range(min(x_min, x_max), max(x_min, x_max) + 1):
        for y in range(min(y_min, y_max), max(y_min, y_max) + 1):
            tiles.append((z, x, y))
    return tiles


def _extract_polygons_with_holes(geometry: Optional[Dict[str, Any]]) -> List[List[List[Tuple[float, float]]]]:
    """
    GeoJSON Polygon / MultiPolygon から、穴（holes）を保持したままポリゴン一覧を抽出する。
    戻り値: [ [outer_ring, hole1, hole2, ...], ... ]（各点は (lat, lng)）
    """
    if not isinstance(geometry, dict):
        return []
    gtype = geometry.get("type")
    coords = geometry.get("coordinates")
    raw_polys: List[Any] = []
    if gtype == "Polygon" and isinstance(coords, list):
        raw_polys = [coords]
    elif gtype == "MultiPolygon" and isinstance(coords, list):
        raw_polys = coords

    result: List[List[List[Tuple[float, float]]]] = []
    for poly in raw_polys:
        if not isinstance(poly, list) or not poly:
            continue
        rings: List[List[Tuple[float, float]]] = []
        for ring in poly:
            if not isinstance(ring, list):
                continue
            pts = [
                (float(pt[1]), float(pt[0]))
                for pt in ring
                if isinstance(pt, (list, tuple)) and len(pt) >= 2
            ]
            if len(pts) >= 3:
                rings.append(pts)
        if rings:
            result.append(rings)
    return result


def _point_in_ring(lat: float, lng: float, ring: List[Tuple[float, float]]) -> bool:
    inside = False
    n = len(ring)
    j = n - 1
    for i in range(n):
        yi, xi = ring[i]
        yj, xj = ring[j]
        if ((yi > lat) != (yj > lat)) and (lng < (xj - xi) * (lat - yi) / ((yj - yi) or 1e-12) + xi):
            inside = not inside
        j = i
    return inside


def _point_in_poly_with_holes(lat: float, lng: float, rings: List[List[Tuple[float, float]]]) -> bool:
    """外周リング内にあり、かつどの穴リング内にも入っていない場合のみ True"""
    if not rings or not _point_in_ring(lat, lng, rings[0]):
        return False
    for hole in rings[1:]:
        if _point_in_ring(lat, lng, hole):
            return False
    return True


def _ring_bbox(ring: List[Tuple[float, float]]) -> Tuple[float, float, float, float]:
    lats = [p[0] for p in ring]
    lngs = [p[1] for p in ring]
    return min(lats), max(lats), min(lngs), max(lngs)


def _ring_area_deg2(ring: List[Tuple[float, float]]) -> float:
    area = 0.0
    n = len(ring)
    for i in range(n):
        y1, x1 = ring[i]
        y2, x2 = ring[(i + 1) % n]
        area += x1 * y2 - x2 * y1
    return abs(area) * 0.5


def _simplify_ring(ring: List[Tuple[float, float]], max_pts: int = 72) -> List[List[float]]:
    n = len(ring)
    step = max(1, n // max_pts)
    sampled = ring[::step]
    if len(sampled) < 3:
        sampled = ring[:3]
    return [[round(p[0], 5), round(p[1], 5)] for p in sampled]


def _find_label_pos(
    rings: List[List[Tuple[float, float]]],
    center_lat: float,
    center_lng: float,
    radius_km: float = 1.45,
) -> Optional[List[float]]:
    """ポリゴン内（かつ穴の外）で変電所1.45km圏内に収まる見やすいラベル座標を探索"""
    min_lat, max_lat, min_lng, max_lng = _ring_bbox(rings[0])
    dlat = radius_km / 111.0
    dlng = radius_km / max(20.0, 111.0 * math.cos(math.radians(center_lat)))

    lo_lat = max(min_lat, center_lat - dlat)
    hi_lat = min(max_lat, center_lat + dlat)
    lo_lng = max(min_lng, center_lng - dlng)
    hi_lng = min(max_lng, center_lng + dlng)
    if lo_lat >= hi_lat or lo_lng >= hi_lng:
        lo_lat, hi_lat, lo_lng, hi_lng = min_lat, max_lat, min_lng, max_lng

    best_pt: Optional[Tuple[float, float]] = None
    best_dist = 1e9
    grid = 7
    for i in range(1, grid):
        la = lo_lat + (hi_lat - lo_lat) * (i / grid)
        for j in range(1, grid):
            ln = lo_lng + (hi_lng - lo_lng) * (j / grid)
            if _point_in_poly_with_holes(la, ln, rings):
                d = (la - center_lat) ** 2 + (ln - center_lng) ** 2
                if d < best_dist:
                    best_dist = d
                    best_pt = (la, ln)
    if best_pt:
        return [round(best_pt[0], 5), round(best_pt[1], 5)]
    return None


def _inspect_feature_props(props: Dict[str, Any]) -> Tuple[Optional[int], Optional[str], str, str]:
    """
    XKT001プロパティから (kubun_id, raw_cat, city_key, zone_name) を返す。
    kubun_id: 21=都市計画区域（親枠／非線引き）, 22=市街化区域, 23=市街化調整区域
    """
    kid_raw = props.get("kubun_id")
    kid: Optional[int] = None
    if kid_raw is not None and str(kid_raw).strip().isdigit():
        kid = int(str(kid_raw).strip())

    city_key = str(props.get("city_code") or props.get("city_name") or "").strip()
    zone_name = ""
    for k in ("area_classification", "都市計画区域名", "up_name", "city_name", "区域区分名", "名称", "name"):
        val = props.get(k)
        if val and not zone_name:
            zone_name = str(val).strip()

    joined = " / ".join(str(v or "") for v in props.values())

    if kid == 23 or "市街化調整区域" in joined or "調整区域" in joined:
        return 23, "control_area", city_key, zone_name
    if kid == 22 or "市街化区域" in joined:
        return 22, "urbanization_area", city_key, zone_name
    if "非線引" in joined or "区域区分が定められていない" in joined or "未線引" in joined:
        return 21, "non_line_explicit", city_key, zone_name
    if kid == 21 or "都市計画区域" in joined:
        return 21, "planning_area_21", city_key, zone_name
    if "区域外" in joined:
        return None, "outside_area", city_key, zone_name
    return kid, None, city_key, zone_name


def _parse_combined_features(
    features: List[Dict[str, Any]],
    lat: float,
    lng: float,
) -> Tuple[str, str, List[Dict[str, Any]]]:
    """
    複数タイルのXKT001フィーチャを統合解析し、
    1) 線引き自治体（22/23が存在するcity_code）の親枠（kubun_id=21）を完全除外して混色を防止
    2) 穴くり抜き（holes）を保持したまま変電所周辺2.2km圏のポリゴンを構築
    3) 変電所座標自身の4分類を穴考慮の厳格判定で返す
    """
    if not features:
        return "outside_area", "", []

    # 1) どの自治体（city_code）に線引き（22:市街化 / 23:調整区域）があるか先に把握
    lined_cities = set()
    has_any_lined_feature = False
    parsed_feats = []

    for feat in features:
        if not isinstance(feat, dict):
            continue
        props = feat.get("properties") if isinstance(feat.get("properties"), dict) else {}
        kid, raw_cat, city_key, zname = _inspect_feature_props(props)
        if not raw_cat:
            continue
        if raw_cat in ("urbanization_area", "control_area"):
            has_any_lined_feature = True
            if city_key:
                lined_cities.add(city_key)
        polys = _extract_polygons_with_holes(feat.get("geometry"))
        if not polys:
            continue
        parsed_feats.append((kid, raw_cat, city_key, zname, polys))

    dlat_keep = POLY_KEEP_RADIUS_KM / 111.0
    dlng_keep = POLY_KEEP_RADIUS_KM / max(20.0, 111.0 * math.cos(math.radians(lat)))
    keep_min_lat, keep_max_lat = lat - dlat_keep, lat + dlat_keep
    keep_min_lng, keep_max_lng = lng - dlng_keep, lng + dlng_keep

    hit_22_23: List[Tuple[str, str]] = []
    hit_21: List[Tuple[str, str]] = []
    out_polys: List[Tuple[float, Dict[str, Any]]] = []

    for kid, raw_cat, city_key, zname, polys in parsed_feats:
        # 最終分類の決定（線引き自治体の親枠21は描画対象から除外！）
        if raw_cat == "urbanization_area":
            final_cat = "urbanization_area"
        elif raw_cat == "control_area":
            final_cat = "control_area"
        elif raw_cat == "non_line_explicit":
            final_cat = "non_line"
        elif raw_cat == "planning_area_21":
            # 同一自治体に22または23があるなら線引き区域の親枠なので重複塗りを禁止
            if city_key and city_key in lined_cities:
                final_cat = None
            elif not city_key and has_any_lined_feature:
                final_cat = None
            else:
                final_cat = "non_line"
        else:
            final_cat = "outside_area"

        for rings in polys:
            # 変電所座標自身の包含判定（穴も厳格に考慮）
            if _point_in_poly_with_holes(lat, lng, rings):
                if raw_cat in ("urbanization_area", "control_area"):
                    hit_22_23.append((raw_cat, zname))
                elif raw_cat in ("non_line_explicit", "planning_area_21"):
                    hit_21.append(("non_line", zname))

            if not final_cat or final_cat == "outside_area":
                continue

            # 変電所から2.2km圏と交差するポリゴンだけ軽量化して出力
            b_min_lat, b_max_lat, b_min_lng, b_max_lng = _ring_bbox(rings[0])
            if b_max_lat < keep_min_lat or b_min_lat > keep_max_lat or b_max_lng < keep_min_lng or b_min_lng > keep_max_lng:
                continue

            area = _ring_area_deg2(rings[0])
            cmeta = CATEGORY_META[final_cat]
            simp_rings = [_simplify_ring(rings[0], max_pts=84)]
            # 穴（くり抜き）も最大12個まで面積の大きい順に保持（工業団地等のくり抜きを完全再現）
            holes_sorted = sorted(rings[1:], key=_ring_area_deg2, reverse=True)
            for h in holes_sorted[:12]:
                if _ring_area_deg2(h) >= 1e-8:
                    simp_rings.append(_simplify_ring(h, max_pts=48))

            lbl_pos = _find_label_pos(rings, lat, lng)
            out_polys.append((
                area,
                {
                    "category": final_cat,
                    "label": cmeta["label"],
                    "shortLabel": cmeta["shortLabel"],
                    "color": cmeta["color"],
                    "rings": simp_rings,
                    "labelPos": lbl_pos,
                },
            ))

    # 変電所座標の最終判定：22/23を最優先 → どちらにも入らず21のみなら非線引き → どれにも入らなければ区域外
    zone_name = ""
    if hit_22_23:
        prio = {"control_area": 2, "urbanization_area": 3}  # 境界ギリギリで両方ヒット時は市街化側を優先
        chosen, zone_name = max(hit_22_23, key=lambda x: prio.get(x[0], 0))
    elif hit_21:
        chosen, zone_name = hit_21[0]
    else:
        chosen = "outside_area"

    # 面積の大きい重要ポリゴン優先で最大24個まで保持
    out_polys.sort(key=lambda x: -x[0])
    polygons = [p for _, p in out_polys[:24]]
    return chosen, zone_name, polygons


def _build_result(
    status: str,
    category: Optional[str],
    zone_name: str = "",
    polygons: Optional[List[Dict[str, Any]]] = None,
    from_cache: bool = False,
) -> Dict[str, Any]:
    meta = CATEGORY_META.get(category or "")
    return {
        "status": status,
        "category": category,
        "label": meta["label"] if meta else None,
        "shortLabel": meta["shortLabel"] if meta else None,
        "color": meta["color"] if meta else None,
        "dcSuitability": meta["dcSuitability"] if meta else "",
        "zoneName": zone_name,
        "polygons": polygons or [],
        "fromCache": from_cache,
    }


def load_urban_cache(cache_path: Path = DEFAULT_CACHE_PATH) -> Dict[str, Any]:
    """CACHE_VERSION が一致するキャッシュのみ再利用（旧v1.xの混色データは自動破棄して再取得）"""
    if cache_path.exists():
        try:
            data = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("version") == CACHE_VERSION and isinstance(data.get("entries"), dict):
                return data
            print(f"[URBAN] キャッシュ版更新のため再構築します (旧={data.get('version')} -> 新={CACHE_VERSION})")
        except Exception as e:
            print(f"[WARN] urban_plan キャッシュ読込失敗 ({cache_path}): {e}")
    return {
        "version": CACHE_VERSION,
        "updatedAt": "",
        "entries": {},
    }


def save_urban_cache(cache: Dict[str, Any], cache_path: Path = DEFAULT_CACHE_PATH) -> None:
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    out = {
        "version": CACHE_VERSION,
        "updatedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "entries": cache.get("entries", {}),
    }
    cache_path.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def _fetch_xkt001_tile(z: int, x: int, y: int, api_key: str, session: requests.Session) -> List[Dict[str, Any]]:
    headers = {
        "Ocp-Apim-Subscription-Key": api_key,
        "Accept": "application/json",
        "User-Agent": "GridScout-UrbanPlan/2.0",
    }
    params = {"response_format": "geojson", "z": z, "x": x, "y": y}
    resp = session.get(XKT001_URL, params=params, headers=headers, timeout=25)
    if resp.status_code == 404:
        return []
    resp.raise_for_status()
    data = resp.json()
    feats = data.get("features") if isinstance(data, dict) else None
    return feats if isinstance(feats, list) else []


def enrich_urban_plan(items: List[Dict[str, Any]], cache_path: Path = DEFAULT_CACHE_PATH) -> Dict[str, Any]:
    """確定座標の変電所レコードへ urbanPlan 属性を付与（z=13広域カバー・穴くり抜き・混色解消）"""
    t0 = time.time()
    api_key = (os.environ.get("MLIT_API_KEY") or "").strip()
    cache = load_urban_cache(cache_path)
    entry_cache: Dict[str, Any] = cache.setdefault("entries", {})

    eligible_items: List[Dict[str, Any]] = []
    for it in items:
        if (
            it.get("coordAccuracy") in ("exact_osm", "manual_override")
            and it.get("lat") is not None
            and it.get("lng") is not None
        ):
            eligible_items.append(it)
        else:
            it["urbanPlan"] = _build_result("not_eligible", None, from_cache=False)

    # 総合BN → 系統BN の上位変電所から優先的に取得する
    eligible_items.sort(
        key=lambda x: (
            -float(x.get("bottleneckIndex") or 0),
            -float(x.get("gridBottleneckIndex") or 0),
        )
    )

    mem_tile_cache: Dict[str, List[Dict[str, Any]]] = {}
    tiles_fetched = 0
    tiles_cached = 0
    completed = 0
    abort_reason = ""
    session = requests.Session()

    for it in eligible_items:
        lat = float(it["lat"])
        lng = float(it["lng"])
        entry_key = f"{round(lat, 5)},{round(lng, 5)}@z{DEFAULT_ZOOM}"

        if entry_key in entry_cache:
            ce = entry_cache[entry_key]
            it["urbanPlan"] = _build_result(
                ce.get("status", "ok"),
                ce.get("category"),
                zone_name=ce.get("zoneName", ""),
                polygons=ce.get("polygons", []),
                from_cache=True,
            )
            completed += 1
            continue

        if not api_key:
            it["urbanPlan"] = _build_result("skipped_no_api_key", None, from_cache=False)
            continue

        if (time.time() - t0) > DEFAULT_MAX_RUNTIME_SEC:
            abort_reason = "runtime_limit"
            it["urbanPlan"] = _build_result("deferred_limit", None, from_cache=False)
            continue

        req_tiles = tiles_covering_radius(lat, lng, COVER_RADIUS_KM, DEFAULT_ZOOM)
        missing = [t for t in req_tiles if f"{t[0]}/{t[1]}/{t[2]}" not in mem_tile_cache]
        if tiles_fetched + len(missing) > DEFAULT_MAX_TILES:
            abort_reason = "tile_limit"
            it["urbanPlan"] = _build_result("deferred_limit", None, from_cache=False)
            continue

        combined_feats: List[Dict[str, Any]] = []
        fetch_failed = False
        for z, x, y in req_tiles:
            tkey = f"{z}/{x}/{y}"
            if tkey in mem_tile_cache:
                combined_feats.extend(mem_tile_cache[tkey])
                tiles_cached += 1
            else:
                try:
                    feats = _fetch_xkt001_tile(z, x, y, api_key, session)
                    mem_tile_cache[tkey] = feats
                    combined_feats.extend(feats)
                    tiles_fetched += 1
                    if DEFAULT_REQUEST_INTERVAL > 0:
                        time.sleep(DEFAULT_REQUEST_INTERVAL)
                except Exception as e:
                    print(f"  [WARN] XKT001 タイル取得失敗 ({tkey}): {e}")
                    fetch_failed = True
                    break

        if fetch_failed:
            it["urbanPlan"] = _build_result("api_error", None, from_cache=False)
            continue

        cat, zname, polys = _parse_combined_features(combined_feats, lat, lng)
        entry_cache[entry_key] = {
            "status": "ok",
            "category": cat,
            "zoneName": zname,
            "polygons": polys,
        }
        it["urbanPlan"] = _build_result("ok", cat, zone_name=zname, polygons=polys, from_cache=False)
        completed += 1

    if tiles_fetched > 0 or not cache_path.exists():
        save_urban_cache(cache, cache_path)

    counts = Counter()
    for it in items:
        up = it.get("urbanPlan") or {}
        cat = up.get("category")
        if cat in CATEGORY_META:
            counts[cat] += 1

    summary = {
        "eligible": len(eligible_items),
        "completed": completed,
        "tilesFetched": tiles_fetched,
        "tilesCached": tiles_cached,
        "apiKeyConfigured": bool(api_key),
        "elapsedSec": round(time.time() - t0, 1),
        "abortReason": abort_reason,
        "counts": {
            "non_line": counts["non_line"],
            "urbanization_area": counts["urbanization_area"],
            "control_area": counts["control_area"],
            "outside_area": counts["outside_area"],
        },
    }
    print(
        f"[URBAN] 都市計画4分類完了 (v2.0 z={DEFAULT_ZOOM}): 対象={summary['eligible']}件 / 完了={summary['completed']}件 "
        f"(APIキー={'あり' if api_key else '未設定'} / 新規タイル={tiles_fetched} / 同一実行内共有={tiles_cached}) | "
        f"非線引き={summary['counts']['non_line']} / 市街化={summary['counts']['urbanization_area']} / "
        f"調整区域={summary['counts']['control_area']} / 区域外={summary['counts']['outside_area']}"
    )
    return summary
# === END: scripts/urban_plan.py ===
