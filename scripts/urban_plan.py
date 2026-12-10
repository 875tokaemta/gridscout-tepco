# === START: scripts/urban_plan.py ===
"""GridScout 6.6kV - 国土交通省 不動産情報ライブラリAPI (XKT001:都市計画4分類 + XKT002:用途地域13分類) モジュール (v3.1 角欠け修正版)"""
import json
import math
import os
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests

CACHE_VERSION = "v3.1"
DEFAULT_CACHE_PATH = Path("data") / "urban_plan_cache.json"
XKT001_URL = "https://www.reinfolib.mlit.go.jp/ex-api/external/XKT001"
XKT002_URL = "https://www.reinfolib.mlit.go.jp/ex-api/external/XKT002"
DEFAULT_ZOOM = 13  # 1タイル約4km四方（XKT001 / XKT002 ともに z=11〜15 対応）
COVER_RADIUS_KM = 1.6  # 変電所から半径1.6kmを360度カバーするタイルを取得
POLY_KEEP_RADIUS_KM = 2.1  # 変電所から2.1km圏内に掛かるポリゴンを保持
DEFAULT_MAX_TILES = int(os.environ.get("URBAN_MAX_TILES", "250"))
DEFAULT_REQUEST_INTERVAL = float(os.environ.get("URBAN_REQUEST_INTERVAL", "0.18"))
DEFAULT_MAX_RUNTIME_SEC = int(os.environ.get("URBAN_MAX_RUNTIME_SEC", "240"))
TOKYO_LAT = 35.681236
TOKYO_LNG = 139.767125


def _haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6371.0
    dlat = math.radians(lat2 - lat1)
    dlng = math.radians(lng2 - lng1)
    a = math.sin(dlat / 2.0) ** 2 + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlng / 2.0) ** 2
    return 2.0 * r * math.asin(min(1.0, math.sqrt(a)))

CATEGORY_META: Dict[str, Dict[str, str]] = {
    "non_line": {
        "category": "non_line",
        "label": "非線引き区域",
        "shortLabel": "非線引き",
        "color": "#10b981",
        "dcSuitability": "◎ 建設OK（調整区域の建築禁止なし・用途指定なし白地や工業系が狙い目）",
    },
    "urbanization_area": {
        "category": "urbanization_area",
        "label": "市街化区域",
        "shortLabel": "市街化",
        "color": "#2563eb",
        "dcSuitability": "○ 建設OK（準工業・工業・工業専用なら大本命／住居系用途地域は回避）",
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

ZONING_GROUP_META: Dict[str, Dict[str, str]] = {
    "ind": {
        "group": "ind",
        "groupLabel": "工業系(準工･工業･工専)",
        "color": "#4f46e5",
        "suitability": "◎ 最有力（DC建屋・空調室外機の立地適性が高い）",
    },
    "comm": {
        "group": "comm",
        "groupLabel": "商業系(近商･商業)",
        "color": "#d97706",
        "suitability": "△ 条件次第（建築可だが地価高め・無電柱化エリアに注意）",
    },
    "res": {
        "group": "res",
        "groupLabel": "住居系(一種/二種住居･中高層)",
        "color": "#ec4899",
        "suitability": "⚠ 原則回避（騒音規制・周辺民家リスク大・建築制限あり）",
    },
    "low_res": {
        "group": "low_res",
        "groupLabel": "低層住居･田園住居",
        "color": "#9f1239",
        "suitability": "✕ 建築不可（建築基準法上DCの建築不可）",
    },
    "white": {
        "group": "white",
        "groupLabel": "用途指定なし(白地)",
        "color": "#059669",
        "suitability": "○ 建設OK（非線引き白地・農振青地と3,000㎡開発許可に注意）",
    },
}

ZONING_CODE_MAP: Dict[int, Tuple[str, str, str]] = {
    1:  ("第一種低層住居専用地域", "一種低層", "low_res"),
    2:  ("第二種低層住居専用地域", "二種低層", "low_res"),
    3:  ("第一種中高層住居専用地域", "一種中高層", "res"),
    4:  ("第二種中高層住居専用地域", "二種中高層", "res"),
    5:  ("第一種住居地域", "一種住居", "res"),
    6:  ("第二種住居地域", "二種住居", "res"),
    7:  ("準住居地域", "準住居", "res"),
    8:  ("近隣商業地域", "近隣商業", "comm"),
    9:  ("商業地域", "商業", "comm"),
    10: ("準工業地域", "準工業", "ind"),
    11: ("工業地域", "工業", "ind"),
    12: ("工業専用地域", "工業専用", "ind"),
    21: ("田園住居地域", "田園住居", "low_res"),
}

ZONING_NAME_PATTERNS: List[Tuple[str, str, str, str]] = [
    ("第一種低層住居専用地域", "第一種低層住居専用地域", "一種低層", "low_res"),
    ("第二種低層住居専用地域", "第二種低層住居専用地域", "二種低層", "low_res"),
    ("田園住居地域", "田園住居地域", "田園住居", "low_res"),
    ("第一種中高層住居専用地域", "第一種中高層住居専用地域", "一種中高層", "res"),
    ("第二種中高層住居専用地域", "第二種中高層住居専用地域", "二種中高層", "res"),
    ("第一種住居地域", "第一種住居地域", "一種住居", "res"),
    ("第二種住居地域", "第二種住居地域", "二種住居", "res"),
    ("準住居地域", "準住居地域", "準住居", "res"),
    ("近隣商業地域", "近隣商業地域", "近隣商業", "comm"),
    ("商業地域", "商業地域", "商業", "comm"),
    ("準工業地域", "準工業地域", "準工業", "ind"),
    ("工業専用地域", "工業専用地域", "工業専用", "ind"),
    ("工業地域", "工業地域", "工業", "ind"),
]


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
    """GeoJSON Polygon / MultiPolygon から穴（holes）を保持したままポリゴン一覧を抽出"""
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


def _perp_dist_sq(pt: Tuple[float, float], a: Tuple[float, float], b: Tuple[float, float]) -> float:
    ay, ax = a
    by, bx = b
    py, px = pt
    dy, dx = by - ay, bx - ax
    if dx == 0.0 and dy == 0.0:
        return (py - ay) ** 2 + (px - ax) ** 2
    t = ((py - ay) * dy + (px - ax) * dx) / (dy * dy + dx * dx)
    t = max(0.0, min(1.0, t))
    return (py - (ay + t * dy)) ** 2 + (px - (ax + t * dx)) ** 2


def _rdp_indices(pts: List[Tuple[float, float]], tol_sq: float) -> List[int]:
    n = len(pts)
    if n <= 2:
        return list(range(n))
    keep = [False] * n
    keep[0] = True
    keep[n - 1] = True
    stack = [(0, n - 1)]
    while stack:
        s, e = stack.pop()
        max_d = -1.0
        idx = -1
        a, b = pts[s], pts[e]
        for i in range(s + 1, e):
            d = _perp_dist_sq(pts[i], a, b)
            if d > max_d:
                max_d = d
                idx = i
        if max_d > tol_sq and idx != -1:
            keep[idx] = True
            stack.append((s, idx))
            stack.append((idx, e))
    return [i for i, k in enumerate(keep) if k]


def _simplify_ring(ring: List[Tuple[float, float]], max_pts: int = 96) -> List[List[float]]:
    """Douglas-Peucker法で角（タイル境界の四隅や折れ点）を100%保持しつつ軽量化"""
    if len(ring) <= 3:
        return [[round(p[0], 5), round(p[1], 5)] for p in ring]
    pts = list(ring)
    if pts[0] != pts[-1]:
        pts.append(pts[0])
    if len(pts) <= 4:
        return [[round(p[0], 5), round(p[1], 5)] for p in pts[:-1]]

    p0 = pts[0]
    far_idx = max(range(1, len(pts) - 1), key=lambda i: (pts[i][0] - p0[0]) ** 2 + (pts[i][1] - p0[1]) ** 2)
    seg1 = pts[: far_idx + 1]
    seg2 = pts[far_idx:]

    tol = 0.00010  # 約11m
    best_out = pts[:-1]
    for _ in range(8):
        tol_sq = tol * tol
        i1 = _rdp_indices(seg1, tol_sq)
        i2 = _rdp_indices(seg2, tol_sq)
        merged = [seg1[i] for i in i1[:-1]] + [seg2[i] for i in i2[:-1]]
        if len(merged) >= 3:
            best_out = merged
        if len(best_out) <= max_pts:
            break
        tol *= 1.6
    return [[round(p[0], 5), round(p[1], 5)] for p in best_out]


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


def _inspect_xkt001_props(props: Dict[str, Any]) -> Tuple[Optional[int], Optional[str], str, str]:
    """XKT001（都市計画区域/区域区分）から (kubun_id, raw_cat, city_key, zone_name) を返す"""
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


def _inspect_xkt002_props(props: Dict[str, Any]) -> Optional[Tuple[str, str, str]]:
    """XKT002（用途地域）から (正式用途地域名, 短縮名, グループキー) を返す"""
    joined = " / ".join(str(v or "") for v in props.values())
    for pat, full_name, short_name, grp in ZONING_NAME_PATTERNS:
        if pat in joined:
            return full_name, short_name, grp

    for k in ("A29_004", "use_area_code", "youto_id", "code", "kubun_id"):
        val = props.get(k)
        if val is not None and str(val).strip().isdigit():
            c = int(str(val).strip())
            if c in ZONING_CODE_MAP:
                return ZONING_CODE_MAP[c]
    return None


def _parse_xkt001_features(
    features: List[Dict[str, Any]],
    lat: float,
    lng: float,
) -> Tuple[str, str, List[Dict[str, Any]]]:
    """XKT001フィーチャ群を統合解析（線引き自治体の親枠21を除外＋穴くり抜き維持）"""
    if not features:
        return "outside_area", "", []

    lined_cities = set()
    has_any_lined_feature = False
    parsed_feats = []

    for feat in features:
        if not isinstance(feat, dict):
            continue
        props = feat.get("properties") if isinstance(feat.get("properties"), dict) else {}
        kid, raw_cat, city_key, zname = _inspect_xkt001_props(props)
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
        if raw_cat == "urbanization_area":
            final_cat = "urbanization_area"
        elif raw_cat == "control_area":
            final_cat = "control_area"
        elif raw_cat == "non_line_explicit":
            final_cat = "non_line"
        elif raw_cat == "planning_area_21":
            if city_key and city_key in lined_cities:
                final_cat = None
            elif not city_key and has_any_lined_feature:
                final_cat = None
            else:
                final_cat = "non_line"
        else:
            final_cat = "outside_area"

        for rings in polys:
            if _point_in_poly_with_holes(lat, lng, rings):
                if raw_cat in ("urbanization_area", "control_area"):
                    hit_22_23.append((raw_cat, zname))
                elif raw_cat in ("non_line_explicit", "planning_area_21"):
                    hit_21.append(("non_line", zname))

            if not final_cat or final_cat == "outside_area":
                continue

            b_min_lat, b_max_lat, b_min_lng, b_max_lng = _ring_bbox(rings[0])
            if b_max_lat < keep_min_lat or b_min_lat > keep_max_lat or b_max_lng < keep_min_lng or b_min_lng > keep_max_lng:
                continue

            area = _ring_area_deg2(rings[0])
            cmeta = CATEGORY_META[final_cat]
            simp_rings = [_simplify_ring(rings[0], max_pts=96)]
            holes_sorted = sorted(rings[1:], key=_ring_area_deg2, reverse=True)
            for h in holes_sorted[:10]:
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

    zone_name = ""
    if hit_22_23:
        prio = {"control_area": 2, "urbanization_area": 3}
        chosen, zone_name = max(hit_22_23, key=lambda x: prio.get(x[0], 0))
    elif hit_21:
        chosen, zone_name = hit_21[0]
    else:
        chosen = "outside_area"

    out_polys.sort(key=lambda x: -x[0])
    return chosen, zone_name, [p for _, p in out_polys[:20]]


def _parse_xkt002_features(
    features: List[Dict[str, Any]],
    lat: float,
    lng: float,
) -> Dict[str, Any]:
    """XKT002（用途地域）フィーチャ群を解析し、変電所直下の用途地域と周辺2.1kmポリゴンを返す"""
    dlat_keep = POLY_KEEP_RADIUS_KM / 111.0
    dlng_keep = POLY_KEEP_RADIUS_KM / max(20.0, 111.0 * math.cos(math.radians(lat)))
    keep_min_lat, keep_max_lat = lat - dlat_keep, lat + dlat_keep
    keep_min_lng, keep_max_lng = lng - dlng_keep, lng + dlng_keep

    hit_zones: List[Tuple[str, str, str]] = []
    nearby_ind_names: List[str] = []
    out_polys: List[Tuple[float, Dict[str, Any]]] = []

    for feat in features:
        if not isinstance(feat, dict):
            continue
        props = feat.get("properties") if isinstance(feat.get("properties"), dict) else {}
        parsed = _inspect_xkt002_props(props)
        if not parsed:
            continue
        full_name, short_name, grp = parsed
        gmeta = ZONING_GROUP_META[grp]
        polys = _extract_polygons_with_holes(feat.get("geometry"))
        if not polys:
            continue

        for rings in polys:
            if _point_in_poly_with_holes(lat, lng, rings):
                hit_zones.append((full_name, short_name, grp))

            b_min_lat, b_max_lat, b_min_lng, b_max_lng = _ring_bbox(rings[0])
            if b_max_lat < keep_min_lat or b_min_lat > keep_max_lat or b_max_lng < keep_min_lng or b_min_lng > keep_max_lng:
                continue

            if grp == "ind" and full_name not in nearby_ind_names:
                nearby_ind_names.append(full_name)

            area = _ring_area_deg2(rings[0])
            simp_rings = [_simplify_ring(rings[0], max_pts=84)]
            holes_sorted = sorted(rings[1:], key=_ring_area_deg2, reverse=True)
            for h in holes_sorted[:8]:
                if _ring_area_deg2(h) >= 1e-8:
                    simp_rings.append(_simplify_ring(h, max_pts=40))

            lbl_pos = _find_label_pos(rings, lat, lng)
            out_polys.append((
                area,
                {
                    "group": grp,
                    "name": full_name,
                    "shortName": short_name,
                    "color": gmeta["color"],
                    "rings": simp_rings,
                    "labelPos": lbl_pos,
                },
            ))

    if hit_zones:
        grp_prio = {"ind": 4, "comm": 3, "res": 2, "low_res": 1}
        z_full, z_short, z_grp = max(hit_zones, key=lambda x: grp_prio.get(x[2], 0))
    else:
        z_full, z_short, z_grp = "用途指定なし(白地)", "白地(指定無)", "white"

    gmeta = ZONING_GROUP_META[z_grp]
    out_polys.sort(key=lambda x: -x[0])
    return {
        "status": "ok",
        "group": z_grp,
        "name": z_full,
        "shortName": z_short,
        "color": gmeta["color"],
        "suitability": gmeta["suitability"],
        "hasIndustrialNearby": bool(nearby_ind_names or z_grp == "ind"),
        "nearbyIndustrialNames": nearby_ind_names,
        "polygons": [p for _, p in out_polys[:22]],
    }


def _build_default_zoning(status: str = "not_applicable") -> Dict[str, Any]:
    return {
        "status": status,
        "group": None,
        "name": None,
        "shortName": None,
        "color": None,
        "suitability": "",
        "hasIndustrialNearby": False,
        "nearbyIndustrialNames": [],
        "polygons": [],
    }


def _build_result(
    status: str,
    category: Optional[str],
    zone_name: str = "",
    polygons: Optional[List[Dict[str, Any]]] = None,
    zoning: Optional[Dict[str, Any]] = None,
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
        "zoning": zoning if isinstance(zoning, dict) else _build_default_zoning("not_applicable"),
        "fromCache": from_cache,
    }


def load_urban_cache(cache_path: Path = DEFAULT_CACHE_PATH) -> Dict[str, Any]:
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


def _fetch_mlit_tile(url: str, z: int, x: int, y: int, api_key: str, session: requests.Session) -> List[Dict[str, Any]]:
    headers = {
        "Ocp-Apim-Subscription-Key": api_key,
        "Accept": "application/json",
        "User-Agent": "GridScout-UrbanPlan/3.1",
    }
    params = {"response_format": "geojson", "z": z, "x": x, "y": y}
    for attempt in range(3):
        resp = session.get(url, params=params, headers=headers, timeout=25)
        if resp.status_code in (204, 404):
            return []
        if resp.status_code in (429, 500, 502, 503, 504) and attempt < 2:
            time.sleep(1.2 * (attempt + 1))
            continue
        resp.raise_for_status()
        data = resp.json()
        feats = data.get("features") if isinstance(data, dict) else None
        return feats if isinstance(feats, list) else []
    return []


def enrich_urban_plan(items: List[Dict[str, Any]], cache_path: Path = DEFAULT_CACHE_PATH) -> Dict[str, Any]:
    """確定座標の変電所レコードへ urbanPlan（XKT001 都市計画4分類 + XKT002 用途地域13分類）を付与"""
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
            it["urbanPlan"] = _build_result("not_eligible", None, zoning=_build_default_zoning("not_eligible"), from_cache=False)

    max_tiles = int(os.environ.get("URBAN_MAX_TILES", str(DEFAULT_MAX_TILES)))
    max_runtime_sec = int(os.environ.get("URBAN_MAX_RUNTIME_SEC", str(DEFAULT_MAX_RUNTIME_SEC)))
    req_interval = float(os.environ.get("URBAN_REQUEST_INTERVAL", str(DEFAULT_REQUEST_INTERVAL)))

    # 優先順位: ①東京105km圏内＆直下ハザード安全 -> ②圏外＆直下ハザード安全 -> ③直下ハザードあり（各帯内は総合BN降順）
    def _urban_priority(x: Dict[str, Any]) -> Tuple[int, float, float]:
        hz = x.get("hazard") if isinstance(x.get("hazard"), dict) else {}
        is_ng = bool(hz.get("directHazard"))
        d_tok = _haversine_km(TOKYO_LAT, TOKYO_LNG, float(x["lat"]), float(x["lng"]))
        band = 2 if is_ng else (0 if d_tok <= 105.0 else 1)
        return (band, -float(x.get("bottleneckIndex") or 0), -float(x.get("gridBottleneckIndex") or 0))

    eligible_items.sort(key=_urban_priority)

    mem_xkt001_cache: Dict[str, List[Dict[str, Any]]] = {}
    mem_xkt002_cache: Dict[str, List[Dict[str, Any]]] = {}
    tiles_fetched = 0
    tiles_cached = 0
    completed = 0
    newly_completed = 0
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
                zoning=ce.get("zoning"),
                from_cache=True,
            )
            completed += 1
            continue

        if not api_key:
            it["urbanPlan"] = _build_result("skipped_no_api_key", None, zoning=_build_default_zoning("skipped_no_api_key"), from_cache=False)
            continue

        if (time.time() - t0) > max_runtime_sec:
            abort_reason = "runtime_limit"
            it["urbanPlan"] = _build_result("deferred_limit", None, zoning=_build_default_zoning("deferred_limit"), from_cache=False)
            continue

        req_tiles = tiles_covering_radius(lat, lng, COVER_RADIUS_KM, DEFAULT_ZOOM)
        missing_001 = [t for t in req_tiles if f"{t[0]}/{t[1]}/{t[2]}" not in mem_xkt001_cache]
        if tiles_fetched + len(missing_001) > max_tiles:
            abort_reason = "tile_limit"
            it["urbanPlan"] = _build_result("deferred_limit", None, zoning=_build_default_zoning("deferred_limit"), from_cache=False)
            continue

        feats_001: List[Dict[str, Any]] = []
        fetch_failed = False
        for z, x, y in req_tiles:
            tkey = f"{z}/{x}/{y}"
            if tkey in mem_xkt001_cache:
                feats_001.extend(mem_xkt001_cache[tkey])
                tiles_cached += 1
            else:
                try:
                    feats = _fetch_mlit_tile(XKT001_URL, z, x, y, api_key, session)
                    mem_xkt001_cache[tkey] = feats
                    feats_001.extend(feats)
                    tiles_fetched += 1
                    if req_interval > 0:
                        time.sleep(req_interval)
                except Exception as e:
                    print(f"  [WARN] XKT001 タイル取得失敗 ({tkey}): {e}", flush=True)
                    fetch_failed = True
                    break

        if fetch_failed:
            it["urbanPlan"] = _build_result("api_error", None, zoning=_build_default_zoning("api_error"), from_cache=False)
            continue

        cat, zname, polys = _parse_xkt001_features(feats_001, lat, lng)

        has_urb_or_nl = (cat in ("urbanization_area", "non_line")) or any(
            p.get("category") in ("urbanization_area", "non_line") for p in polys
        )
        if has_urb_or_nl:
            missing_002 = [t for t in req_tiles if f"{t[0]}/{t[1]}/{t[2]}" not in mem_xkt002_cache]
            if tiles_fetched + len(missing_002) > max_tiles:
                abort_reason = "tile_limit"
                it["urbanPlan"] = _build_result("deferred_limit", None, zoning=_build_default_zoning("deferred_limit"), from_cache=False)
                continue

            feats_002: List[Dict[str, Any]] = []
            zoning_failed = False
            for z, x, y in req_tiles:
                tkey = f"{z}/{x}/{y}"
                if tkey in mem_xkt002_cache:
                    feats_002.extend(mem_xkt002_cache[tkey])
                    tiles_cached += 1
                else:
                    try:
                        feats = _fetch_mlit_tile(XKT002_URL, z, x, y, api_key, session)
                        mem_xkt002_cache[tkey] = feats
                        feats_002.extend(feats)
                        tiles_fetched += 1
                        if req_interval > 0:
                            time.sleep(req_interval)
                    except Exception as e:
                        print(f"  [WARN] XKT002 タイル取得失敗 ({tkey}): {e}", flush=True)
                        zoning_failed = True
                        break
            zoning_res = _build_default_zoning("api_error") if zoning_failed else _parse_xkt002_features(feats_002, lat, lng)
        else:
            zoning_res = _build_default_zoning("not_applicable")

        entry_cache[entry_key] = {
            "status": "ok",
            "category": cat,
            "zoneName": zname,
            "polygons": polys,
            "zoning": zoning_res,
        }
        it["urbanPlan"] = _build_result("ok", cat, zone_name=zname, polygons=polys, zoning=zoning_res, from_cache=False)
        completed += 1
        newly_completed += 1
        if newly_completed % 50 == 0:
            save_urban_cache(cache, cache_path)
            print(f"  [URBAN] 途中保存: 累計完了={completed}/{len(eligible_items)}件 (新規タイル={tiles_fetched}, 経過={round(time.time() - t0, 1)}秒)", flush=True)

    if tiles_fetched > 0 or not cache_path.exists():
        save_urban_cache(cache, cache_path)

    counts = Counter()
    z_counts = Counter()
    for it in items:
        up = it.get("urbanPlan") or {}
        cat = up.get("category")
        if cat in CATEGORY_META:
            counts[cat] += 1
        zn = up.get("zoning") or {}
        zg = zn.get("group")
        if zg in ZONING_GROUP_META:
            z_counts[zg] += 1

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
        "zoningCounts": {
            "ind": z_counts["ind"],
            "comm": z_counts["comm"],
            "res": z_counts["res"],
            "low_res": z_counts["low_res"],
            "white": z_counts["white"],
        },
    }
    print(
        f"[URBAN] 都市計画4分類＋用途地域完了 (v3.1 z={DEFAULT_ZOOM}): 対象={summary['eligible']}件 / 完了={summary['completed']}件 "
        f"(新規タイル={tiles_fetched} / 共有={tiles_cached}) | "
        f"都計[非線引き={counts['non_line']} / 市街化={counts['urbanization_area']} / 調整={counts['control_area']} / 区域外={counts['outside_area']}] | "
        f"用途[工業系={z_counts['ind']} / 商業系={z_counts['comm']} / 住居系={z_counts['res']} / 低層住={z_counts['low_res']} / 白地={z_counts['white']}]",
        flush=True,
    )
    return summary


def run_backfill_on_latest_json(latest_json_path: Path = Path("data") / "tepco_latest.json") -> Dict[str, Any]:
    """既存の data/tepco_latest.json に対して都市計画 XKT001/XKT002 の未取得分のみを高速バックフィル"""
    if not latest_json_path.exists():
        raise FileNotFoundError(f"{latest_json_path} が見つかりません")
    payload = json.loads(latest_json_path.read_text(encoding="utf-8"))
    subs = payload.get("substations") if isinstance(payload, dict) else None
    if not isinstance(subs, list):
        raise ValueError("tepco_latest.json の substations 配列が不正です")
    summary = enrich_urban_plan(subs)
    payload["urbanPlanStats"] = summary
    latest_json_path.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"[URBAN BACKFILL] tepco_latest.json 更新完了: 完了={summary['completed']}/{summary['eligible']}件 (abort={summary['abortReason'] or 'none'})", flush=True)
    return summary


if __name__ == "__main__":
    run_backfill_on_latest_json()
# === END: scripts/urban_plan.py ===
