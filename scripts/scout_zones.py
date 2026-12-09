# === START: scripts/scout_zones.py ===
#!/usr/bin/env python3
"""
GridScout 6.6kV 第3世代：引き算（消去法）GIS 建設可能ゾーン抽出エンジン (Phase 1 v1.0)
- 対象: 指定した本命変電所（デフォルト: 長柄変電所 / 鉢形変電所 / 八郷変電所）
- 空間単位: 平面直角座標系第9系 (EPSG:6677) の 3,000m×3,000m (5mメッシュ = 600×600)
- 4値設計 (HARD-NG / SOFT-NG / UNKNOWN / PASS) + uint32 理由ビットマスク
- 複数筆合算ブロック（上限カットなし S/M/L区分）＋ 道路沿い優先 DC配置枠（回転矩形）
- 出力: data/land_zones/{sub_id}.geojson, data/land_zones_index.json
"""
import gzip
import heapq
import io
import json
import math
import os
import re
import time
from collections import defaultdict
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import osmium
import requests
from PIL import Image
from pyproj import Transformer
from rasterio.features import rasterize, shapes
from rasterio.transform import from_origin
from scipy.ndimage import (
    binary_dilation,
    binary_opening,
    convolve,
    distance_transform_edt,
    label,
    uniform_filter,
)
from shapely.geometry import LineString, Polygon, mapping, shape
from shapely.ops import unary_union
from shapely.validation import make_valid

try:
    from pmtiles.reader import Reader as PMTilesReader
    import mapbox_vector_tile
    HAS_PMTILES = True
except Exception:
    HAS_PMTILES = False

JST = timezone(timedelta(hours=9))
DATA_DIR = Path("data")
TEPCO_JSON = DATA_DIR / "tepco_latest.json"
OUT_DIR = DATA_DIR / "land_zones"
INDEX_JSON = DATA_DIR / "land_zones_index.json"
CACHE_DIR = Path(os.getenv("SCOUT_CACHE_DIR", ".scout_zones_cache"))
OSM_CACHE_DIR = Path(".osm_cache")

# 解析グリッド仕様 (3,000m四方 / 5mメッシュ = 600x600)
HALF_M = 1500.0
CELL_M = 5.0
GRID_N = int((HALF_M * 2.0) / CELL_M)  # 600
CELL_AREA_M2 = CELL_M * CELL_M         # 25.0
MIN_AREA_M2 = 1250.0                   # 5m端数吸収の下限 (50セル)
MIN_INSCRIBED_DIAM_M = 25.0
MAX_ROAD_DIST_M = 1500.0
MAX_ZONES_PER_SUB = 25

# API・タイル定数（実在エンドポイントのみ）
MLIT_BASE = "https://www.reinfolib.mlit.go.jp/ex-api/external"
BVMAP_PMTILES_URL = "https://cyberjapandata.gsi.go.jp/xyz/optimal_bvmap-v1/optimal_bvmap-v1.pmtiles"
GSI_DEM_URLS = [
    ("dem5a", "https://cyberjapandata.gsi.go.jp/xyz/dem5a_png/15/{x}/{y}.png"),
    ("dem5b", "https://cyberjapandata.gsi.go.jp/xyz/dem5b_png/15/{x}/{y}.png"),
    ("dem10b", "https://cyberjapandata.gsi.go.jp/xyz/dem_png/15/{x}/{y}.png"),
]

# HARD-NG ビット定義 (uint32)
H_OUTSIDE_R1500 = 1 << 0   # 半径1.5km円外
H_CONTROL_AREA  = 1 << 1   # 市街化調整区域 (XKT001)
H_RES_ZONING    = 1 << 2   # 住居系・低層住居用途地域 (XKT002)
H_FLOOD         = 1 << 3   # 洪水浸水想定 L2 (XKT026)
H_STORM_SURGE   = 1 << 4   # 高潮浸水想定 (XKT027)
H_TSUNAMI       = 1 << 5   # 津波浸水想定 (XKT028)
H_LANDSLIDE     = 1 << 6   # 土砂災害警戒・特別警戒 (XKT029)
H_STEEP_SLOPE   = 1 << 7   # 連続急斜面(15度超)・崖(TpgphLine)
H_BUILDING      = 1 << 8   # 建築物本体＋4mクリアランス (BldA ∪ OSM)
H_ROAD_RAIL     = 1 << 9   # 道路本体・鉄道敷
H_WATER         = 1 << 10  # 水域・河川敷 (WA ∪ OSM)
H_POWER_LINE    = 1 << 11  # 高圧送電線下 両側15m (PwrTrnsmL ∪ OSM)
H_EXISTING_USE  = 1 << 12  # 既登録太陽光・学校・病院・墓地・運動場

# SOFT-NG / UNKNOWN ビット定義 (uint32)
S_DISTRICT_PLAN = 1 << 0   # 地区計画あり (XKT023)
S_SLOPE_MOD     = 1 << 1   # 中傾斜 (5〜15度)
S_BLDG_NEAR     = 1 << 2   # 建物5〜15m近接帯
S_LANDSLIDE_LN  = 1 << 3   # XKT029 ライン形状の土砂警戒近接
S_FOREST_OSM    = 1 << 4   # OSM森林・雑木林タグ
S_FARMLAND_OSM  = 1 << 5   # OSM農地タグ（Phase2でA12×筆ポリゴンへ高度化）
U_MLIT_URBAN    = 1 << 16  # XKT001/002 取得欠損
U_MLIT_HAZARD   = 1 << 17  # XKT026〜029 いずれか取得失敗
U_BVMAP_BLDG    = 1 << 18  # 地理院optimal_bvmap取得失敗（OSM建物のみで継続）
U_DEM_MISSING   = 1 << 19  # 標高DEM欠損

HARD_LABELS = {
    H_CONTROL_AREA: "市街化調整区域",
    H_RES_ZONING: "住居系用途地域",
    H_FLOOD: "洪水浸水想定(L2)",
    H_STORM_SURGE: "高潮浸水想定",
    H_TSUNAMI: "津波浸水想定",
    H_LANDSLIDE: "土砂災害警戒区域",
    H_STEEP_SLOPE: "急斜面・崖",
    H_BUILDING: "既存建物",
    H_ROAD_RAIL: "道路・鉄道敷",
    H_WATER: "水域・河川",
    H_POWER_LINE: "高圧送電線下",
    H_EXISTING_USE: "既存施設(太陽光/学校/墓地等)",
}

# 座標変換（関東: JGD2011 平面直角第9系 EPSG:6677）
TO_PROJ = Transformer.from_crs("EPSG:4326", "EPSG:6677", always_xy=True)
TO_WGS84 = Transformer.from_crs("EPSG:6677", "EPSG:4326", always_xy=True)

STANDARD_ROADS = {
    "trunk", "primary", "secondary", "tertiary",
    "trunk_link", "primary_link", "secondary_link", "tertiary_link",
    "unclassified", "residential", "living_street", "road",
}
NARROW_ROADS = {"service", "track"}
ALL_DRIVE_ROADS = STANDARD_ROADS | NARROW_ROADS

HTTP_HEADERS = {"User-Agent": "GridScout66kV-ZoneScout/1.0 (contact: gridscout-internal)"}


def log(msg: str) -> None:
    print(msg, flush=True)


def norm_sub_name(s: str) -> str:
    return re.sub(r"(変電所|配電用変電所|\s+)", "", str(s or "")).strip()


def lnglat_to_tile(lng: float, lat: float, z: int) -> Tuple[int, int]:
    n = 2 ** z
    tx = int((lng + 180.0) / 360.0 * n)
    lat_r = math.radians(lat)
    ty = int((1.0 - math.asinh(math.tan(lat_r)) / math.pi) / 2.0 * n)
    return max(0, min(n - 1, tx)), max(0, min(n - 1, ty))


def tile_range_for_bbox(min_lng: float, min_lat: float, max_lng: float, max_lat: float, z: int, pad: int = 0) -> List[Tuple[int, int]]:
    x0, y1 = lnglat_to_tile(min_lng, min_lat, z)
    x1, y0 = lnglat_to_tile(max_lng, max_lat, z)
    n = 2 ** z
    tiles = []
    for x in range(max(0, min(x0, x1) - pad), min(n - 1, max(x0, x1) + pad) + 1):
        for y in range(max(0, min(y0, y1) - pad), min(n - 1, max(y0, y1) + pad) + 1):
            tiles.append((x, y))
    return tiles


def geom_wgs84_to_proj(geom: Any) -> Any:
    if geom is None or geom.is_empty:
        return None
    gt = geom.geom_type
    if gt == "Point":
        x, y = TO_PROJ.transform(geom.x, geom.y)
        return shape({"type": "Point", "coordinates": (x, y)})
    if gt == "LineString":
        xs, ys = zip(*geom.coords)
        px, py = TO_PROJ.transform(xs, ys)
        return LineString(list(zip(px, py)))
    if gt == "Polygon":
        ex, ey = zip(*geom.exterior.coords)
        pex, pey = TO_PROJ.transform(ex, ey)
        holes = []
        for interior in geom.interiors:
            ix, iy = zip(*interior.coords)
            pix, piy = TO_PROJ.transform(ix, iy)
            holes.append(list(zip(pix, piy)))
        return Polygon(list(zip(pex, pey)), holes)
    if gt.startswith("Multi") or gt == "GeometryCollection":
        parts = [geom_wgs84_to_proj(g) for g in geom.geoms]
        parts = [p for p in parts if p is not None and not p.is_empty]
        return unary_union(parts) if parts else None
    return None


def geom_proj_to_wgs84_coords(poly: Polygon, simplify_m: float = 2.0) -> List[List[List[float]]]:
    p = poly.simplify(simplify_m, preserve_topology=True) if simplify_m > 0 else poly
    if p.is_empty:
        return []
    if p.geom_type == "MultiPolygon":
        p = max(p.geoms, key=lambda g: g.area)
    if p.geom_type != "Polygon":
        return []
    rings = []
    for ring in [p.exterior, *p.interiors]:
        xs, ys = zip(*ring.coords)
        lngs, lats = TO_WGS84.transform(xs, ys)
        pts = [[round(float(lo), 5), round(float(la), 5)] for lo, la in zip(lngs, lats)]
        if len(pts) >= 4:
            rings.append(pts)
    return rings


def make_disk_kernel(radius_px: int) -> np.ndarray:
    y, x = np.ogrid[-radius_px:radius_px + 1, -radius_px:radius_px + 1]
    return (x * x + y * y) <= (radius_px * radius_px)


def safe_rasterize(geoms: List[Any], transform: Any, all_touched: bool = True) -> np.ndarray:
    valid = []
    for g in geoms:
        if g is None or g.is_empty:
            continue
        if not g.is_valid:
            try:
                g = make_valid(g)
            except Exception:
                continue
        if not g.is_empty:
            valid.append((g, 1))
    if not valid:
        return np.zeros((GRID_N, GRID_N), dtype=np.uint8)
    return rasterize(valid, out_shape=(GRID_N, GRID_N), transform=transform, fill=0, dtype=np.uint8, all_touched=all_touched)


# ==================== 1. OSM ローカルPBF 1パス抽出 ====================
class OSMMultiSubExtractor(osmium.SimpleHandler):
    def __init__(self, targets: List[Dict[str, Any]], radius_deg_lat: float = 0.020, radius_deg_lng: float = 0.025):
        super().__init__()
        self.targets = targets
        self.r_lat = radius_deg_lat
        self.r_lng = radius_deg_lng
        self.min_lat = min(t["lat"] for t in targets) - radius_deg_lat
        self.max_lat = max(t["lat"] for t in targets) + radius_deg_lat
        self.min_lng = min(t["lng"] for t in targets) - radius_deg_lng
        self.max_lng = max(t["lng"] for t in targets) + radius_deg_lng
        self.data: Dict[str, Dict[str, list]] = {
            t["id"]: {
                "roads": [], "buildings": [], "waters": [], "rails": [],
                "barriers_river": [], "barriers_rail": [], "barriers_motorway": [],
                "power_lines": [], "existing_uses": [], "forests": [], "farmlands": [],
            }
            for t in targets
        }

    def _hit_targets(self, lat: float, lng: float) -> List[str]:
        if not (self.min_lat <= lat <= self.max_lat and self.min_lng <= lng <= self.max_lng):
            return []
        hits = []
        for t in self.targets:
            if abs(lat - t["lat"]) <= self.r_lat and abs(lng - t["lng"]) <= self.r_lng:
                hits.append(t["id"])
        return hits

    def way(self, w: Any) -> None:
        if len(w.nodes) < 2:
            return
        tags = {t.k: t.v for t in w.tags}
        if not tags:
            return
        hw = tags.get("highway", "")
        bldg = tags.get("building", "")
        waterway = tags.get("waterway", "")
        natural = tags.get("natural", "")
        landuse = tags.get("landuse", "")
        railway = tags.get("railway", "")
        power = tags.get("power", "")
        amenity = tags.get("amenity", "")
        leisure = tags.get("leisure", "")

        interesting = bool(
            hw in ALL_DRIVE_ROADS or hw in ("motorway", "motorway_link")
            or bldg or waterway == "river" or waterway == "riverbank"
            or natural in ("water", "wood")
            or landuse in ("forest", "farmland", "farmyard", "orchard", "reservoir", "cemetery")
            or railway == "rail" or power in ("line", "minor_line", "plant", "generator", "substation")
            or amenity in ("school", "hospital", "grave_yard", "university", "college", "kindergarten")
            or leisure in ("pitch", "stadium", "sports_centre", "park", "golf_course")
        )
        if not interesting:
            return

        coords = []
        for n in w.nodes:
            if n.location.valid():
                coords.append((n.location.lon, n.location.lat))
        if len(coords) < 2:
            return

        mid_lng, mid_lat = coords[len(coords) // 2]
        hits = self._hit_targets(mid_lat, mid_lng)
        if not hits:
            return

        is_closed = len(coords) >= 4 and coords[0] == coords[-1]
        geom = Polygon(coords) if is_closed else LineString(coords)
        tunnel = tags.get("tunnel", "") in ("yes", "building_passage", "avalanche_protector")
        bridge = tags.get("bridge", "") in ("yes", "viaduct", "aqueduct")
        is_solar = (
            power in ("plant", "generator")
            and (tags.get("generator:source") == "solar" or tags.get("plant:source") == "solar" or "solar" in str(tags.get("name", "")).lower())
        )

        for sid in hits:
            d = self.data[sid]
            if hw in ALL_DRIVE_ROADS:
                d["roads"].append({"coords": coords, "hw": hw, "bridge": bridge, "tunnel": tunnel})
            elif hw in ("motorway", "motorway_link"):
                d["barriers_motorway"].append((geom, tunnel))
            if bldg and bldg != "no":
                d["buildings"].append(geom)
            if waterway == "river" or (natural == "water" and tags.get("water") == "river"):
                d["barriers_river"].append(geom)
                d["waters"].append(geom)
            elif natural == "water" or waterway == "riverbank" or landuse == "reservoir":
                d["waters"].append(geom)
            if railway == "rail" and tags.get("service", "") not in ("abandoned", "disused") and not tunnel:
                d["barriers_rail"].append(geom)
                d["rails"].append(geom)
            if power in ("line", "minor_line"):
                d["power_lines"].append(geom)
            if is_solar or power == "substation" or amenity in ("school", "hospital", "grave_yard", "university", "college", "kindergarten") or landuse == "cemetery" or leisure in ("pitch", "stadium", "sports_centre", "park", "golf_course"):
                d["existing_uses"].append(geom)
            if natural == "wood" or landuse == "forest":
                if is_closed:
                    d["forests"].append(geom)
            if landuse in ("farmland", "farmyard", "orchard"):
                if is_closed:
                    d["farmlands"].append(geom)


def extract_osm_for_targets(targets: List[Dict[str, Any]]) -> Dict[str, Dict[str, list]]:
    pbf = OSM_CACHE_DIR / "kanto-latest.osm.pbf"
    if not pbf.exists():
        raise FileNotFoundError(f"OSM PBFキャッシュが見つかりません: {pbf}")
    t0 = time.time()
    log(f"[OSM] ローカルPBF 1パス抽出開始 ({len(targets)}変電所): {pbf.name}")
    handler = OSMMultiSubExtractor(targets)
    handler.apply_file(str(pbf), locations=True)
    log(f"[OSM] 抽出完了 ({time.time() - t0:.1f}秒)")
    return handler.data


# ==================== 2. OSM 実道路1.5km探索 & 横断判定 ====================
def build_reachable_roads(
    sub_xy: Tuple[float, float],
    osm_sub: Dict[str, list],
) -> Dict[str, Any]:
    """
    変電所から最大連結公道網へ安全にスナップし、Dijkstraで実道路1,500m以内の到達可能道路を抽出。
    横断障害なし距離と横断あり許容距離の両方を算出する。
    """
    river_union = unary_union([g for g in (geom_wgs84_to_proj(x) for x in osm_sub["barriers_river"]) if g]) if osm_sub["barriers_river"] else None
    rail_union = unary_union([g for g in (geom_wgs84_to_proj(x) for x in osm_sub["barriers_rail"]) if g]) if osm_sub["barriers_rail"] else None
    mw_union = unary_union([g for g in (geom_wgs84_to_proj(x[0]) for x in osm_sub["barriers_motorway"] if not x[1]) if g]) if osm_sub["barriers_motorway"] else None
    if river_union is not None:
        river_union = river_union.buffer(8.0)
    if rail_union is not None:
        rail_union = rail_union.buffer(6.0)
    if mw_union is not None:
        mw_union = mw_union.buffer(10.0)

    # ノード量子化 (1m丸めで接続)
    adj: Dict[Tuple[int, int], List[Tuple[Tuple[int, int], float, int, str, Any]]] = defaultdict(list)
    node_std_flag: Dict[Tuple[int, int], bool] = {}
    all_road_geoms_proj: List[Any] = []

    for r in osm_sub["roads"]:
        xs, ys = zip(*r["coords"])
        px, py = TO_PROJ.transform(xs, ys)
        pts = list(zip(px, py))
        if len(pts) < 2:
            continue
        hw = r["hw"]
        is_std = hw in STANDARD_ROADS
        line_full = LineString(pts)
        buf_w = 5.0 if hw in ("trunk", "primary", "secondary") else (3.5 if is_std else 2.2)
        all_road_geoms_proj.append(line_full.buffer(buf_w))

        for i in range(len(pts) - 1):
            p1, p2 = pts[i], pts[i + 1]
            seg_len = math.hypot(p2[0] - p1[0], p2[1] - p1[1])
            if seg_len < 0.5:
                continue
            k1 = (int(round(p1[0])), int(round(p1[1])))
            k2 = (int(round(p2[0])), int(round(p2[1])))
            if k1 == k2:
                continue
            seg = LineString([p1, p2])
            cross_bits = 0
            if river_union is not None and seg.intersects(river_union):
                cross_bits |= 1
            if rail_union is not None and seg.intersects(rail_union):
                cross_bits |= 2
            if mw_union is not None and seg.intersects(mw_union):
                cross_bits |= 4
            adj[k1].append((k2, seg_len, cross_bits, hw, seg))
            adj[k2].append((k1, seg_len, cross_bits, hw, seg))
            if is_std:
                node_std_flag[k1] = True
                node_std_flag[k2] = True

    if not adj:
        return {"ok": False, "all_road_geoms": all_road_geoms_proj, "edges": [], "start_dist_m": None}

    # 最大連結成分（公道網本体）を特定し、孤立私道スナップを防止
    visited = set()
    best_comp = set()
    for node in adj:
        if node in visited:
            continue
        comp = set()
        stack = [node]
        while stack:
            cur = stack.pop()
            if cur in visited:
                continue
            visited.add(cur)
            comp.add(cur)
            for nb, *_ in adj[cur]:
                if nb not in visited:
                    stack.append(nb)
        if len(comp) > len(best_comp):
            best_comp = comp

    sx, sy = sub_xy
    std_cands = [(math.hypot(n[0] - sx, n[1] - sy), n) for n in best_comp if node_std_flag.get(n)]
    std_cands.sort(key=lambda x: x[0])
    if std_cands and std_cands[0][0] <= 350.0:
        start_dist, start_node = std_cands[0]
    else:
        any_cands = [(math.hypot(n[0] - sx, n[1] - sy), n) for n in best_comp]
        any_cands.sort(key=lambda x: x[0])
        start_dist, start_node = any_cands[0]

    # Dijkstra 1: 全到達可能道路（横断ありも含む）
    dist_all: Dict[Tuple[int, int], float] = {start_node: 0.0}
    cross_all: Dict[Tuple[int, int], int] = {start_node: 0}
    pq: List[Tuple[float, int, Tuple[int, int]]] = [(0.0, 0, start_node)]
    while pq:
        d, cb, u = heapq.heappop(pq)
        if d > dist_all.get(u, 1e18):
            continue
        if d > MAX_ROAD_DIST_M:
            continue
        for v, w, ecb, _, _ in adj[u]:
            nd = d + w
            if nd <= MAX_ROAD_DIST_M and nd < dist_all.get(v, 1e18):
                dist_all[v] = nd
                cross_all[v] = cb | ecb
                heapq.heappush(pq, (nd, cb | ecb, v))

    # Dijkstra 2: 横断障害ゼロ限定
    dist_clean: Dict[Tuple[int, int], float] = {start_node: 0.0}
    pq2: List[Tuple[float, Tuple[int, int]]] = [(0.0, start_node)]
    while pq2:
        d, u = heapq.heappop(pq2)
        if d > dist_clean.get(u, 1e18) or d > MAX_ROAD_DIST_M:
            continue
        for v, w, ecb, _, _ in adj[u]:
            if ecb != 0:
                continue
            nd = d + w
            if nd <= MAX_ROAD_DIST_M and nd < dist_clean.get(v, 1e18):
                dist_clean[v] = nd
                heapq.heappush(pq2, (nd, v))

    reachable_edges = []
    seen_e = set()
    for u, d_u in dist_all.items():
        for v, w, ecb, hw, seg in adj[u]:
            if v not in dist_all:
                continue
            ek = (min(u, v), max(u, v))
            if ek in seen_e:
                continue
            seen_e.add(ek)
            edge_dist = min(d_u, dist_all[v]) + w * 0.5
            clean_ok = (u in dist_clean and v in dist_clean and ecb == 0)
            clean_dist = (min(dist_clean[u], dist_clean[v]) + w * 0.5) if clean_ok else None
            cb_path = cross_all[u] | cross_all[v] | ecb
            reachable_edges.append({
                "seg": seg,
                "hw": hw,
                "is_std": hw in STANDARD_ROADS,
                "dist_m": edge_dist,
                "clean_dist_m": clean_dist,
                "cross_bits": 0 if clean_ok else cb_path,
            })

    return {
        "ok": True,
        "start_dist_m": round(start_dist, 1),
        "all_road_geoms": all_road_geoms_proj,
        "edges": reachable_edges,
    }


# ==================== 3. 不動産情報ライブラリAPI (MLIT) 取得＆キャッシュ ====================
def fetch_mlit_layer(
    session: requests.Session,
    api_key: str,
    code: str,
    tiles: List[Tuple[int, int]],
    z: int,
) -> Tuple[List[Dict[str, Any]], bool]:
    """
    戻り値: (重複排除済みGeoJSON Featureリスト, any_failed: TrueならUNKNOWNフラグ対象)
    """
    if not api_key:
        return [], True
    cache_sub = CACHE_DIR / "mlit" / code / str(z)
    cache_sub.mkdir(parents=True, exist_ok=True)

    features: List[Dict[str, Any]] = []
    seen_keys = set()
    any_failed = False

    for tx, ty in tiles:
        cf = cache_sub / f"{tx}_{ty}.json"
        payload = None
        if cf.exists():
            try:
                payload = json.loads(cf.read_text(encoding="utf-8"))
            except Exception:
                payload = None

        if payload is None:
            url = f"{MLIT_BASE}/{code}"
            params = {"response_format": "geojson", "z": z, "x": tx, "y": ty}
            headers = {**HTTP_HEADERS, "Ocp-Apim-Subscription-Key": api_key}
            ok = False
            for attempt in range(2):
                try:
                    resp = session.get(url, params=params, headers=headers, timeout=18)
                    if resp.status_code == 200:
                        payload = resp.json() if resp.content else {"features": []}
                        cf.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
                        ok = True
                        break
                    if resp.status_code == 404:
                        payload = {"features": []}
                        cf.write_text(json.dumps(payload), encoding="utf-8")
                        ok = True
                        break
                    if resp.status_code in (429, 500, 502, 503, 504):
                        time.sleep(1.2 * (attempt + 1))
                        continue
                    break
                except Exception:
                    time.sleep(0.8)
            time.sleep(0.15)
            if not ok:
                any_failed = True
                continue

        for ft in (payload.get("features") or []):
            props = ft.get("properties") or {}
            geom = ft.get("geometry")
            if not geom:
                continue
            fid = ft.get("id") or props.get("_id") or props.get("id")
            if fid is not None:
                if fid in seen_keys:
                    continue
                seen_keys.add(fid)
            features.append(ft)

    return features, any_failed


def classify_xkt001_control_polys(features: List[Dict[str, Any]]) -> List[Any]:
    """XKT001から市街化調整区域ポリゴンのみ抽出（線引き親枠kubun_id=21は除外）"""
    polys = []
    for ft in features:
        p = ft.get("properties") or {}
        kid = str(p.get("kubun_id") or p.get("A09_001") or "").strip()
        lbl = str(p.get("layer") or p.get("kubun_name") or p.get("area_classification_ja") or "").strip()
        if kid == "23" or ("調整区域" in lbl):
            try:
                g = geom_wgs84_to_proj(shape(ft["geometry"]))
                if g is not None and not g.is_empty:
                    polys.append(make_valid(g))
            except Exception:
                pass
    return polys


def classify_xkt002_res_polys(features: List[Dict[str, Any]]) -> List[Any]:
    """XKT002から住居系・低層住居用途地域ポリゴンのみ抽出（工業・準工・工専・商業は残す）"""
    polys = []
    for ft in features:
        p = ft.get("properties") or {}
        nm = str(p.get("use_area_ja") or p.get("A29_005") or p.get("youto_name") or "").strip()
        if "住居" in nm:
            try:
                g = geom_wgs84_to_proj(shape(ft["geometry"]))
                if g is not None and not g.is_empty:
                    polys.append(make_valid(g))
            except Exception:
                pass
    return polys


def features_to_proj_geoms(features: List[Dict[str, Any]]) -> Tuple[List[Any], List[Any]]:
    """ポリゴン系とライン系（XKT029の一部等）を分離して平面直角座標へ変換"""
    polys, lines = [], []
    for ft in features:
        try:
            g = geom_wgs84_to_proj(shape(ft["geometry"]))
            if g is None or g.is_empty:
                continue
            g = make_valid(g)
            if g.geom_type in ("Polygon", "MultiPolygon"):
                polys.append(g)
            elif g.geom_type in ("LineString", "MultiLineString"):
                lines.append(g)
            elif g.geom_type == "GeometryCollection":
                for sub in g.geoms:
                    if sub.geom_type in ("Polygon", "MultiPolygon"):
                        polys.append(sub)
                    elif sub.geom_type in ("LineString", "MultiLineString"):
                        lines.append(sub)
        except Exception:
            continue
    return polys, lines


# ==================== 4. 地理院 最適化ベクトルタイル (optimal_bvmap-v1.pmtiles) ====================
def fetch_bvmap_layers(
    session: requests.Session,
    min_lng: float,
    min_lat: float,
    max_lng: float,
    max_lat: float,
) -> Dict[str, Any]:
    """
    試験公開 optimal_bvmap-v1.pmtiles の z=16 から BldA / PwrTrnsmL / WA / TpgphLine を HTTP Range 部分取得。
    取得失敗時は全体を止めず failed=True (UNKNOWN_BVMAP) で安全継続。
    """
    res = {"blda": [], "pwr": [], "wa": [], "cliff": [], "failed": False, "tile_count": 0, "zoom": 16}
    if not HAS_PMTILES:
        res["failed"] = True
        return res

    cache_dir = CACHE_DIR / "bvmap_z16"
    cache_dir.mkdir(parents=True, exist_ok=True)
    tiles = tile_range_for_bbox(min_lng, min_lat, max_lng, max_lat, z=16, pad=0)

    reader = None
    def _ensure_reader() -> Optional[Any]:
        nonlocal reader
        if reader is not None:
            return reader
        def _get_bytes(offset: int, length: int) -> bytes:
            r = session.get(
                BVMAP_PMTILES_URL,
                headers={**HTTP_HEADERS, "Range": f"bytes={offset}-{offset + length - 1}"},
                timeout=20,
            )
            if r.status_code not in (200, 206):
                raise RuntimeError(f"HTTP {r.status_code}")
            return r.content
        reader = PMTilesReader(_get_bytes)
        return reader

    def _mvt_xy_to_proj(x: float, y: float, tx: int, ty: int, z: int, ext: float) -> Tuple[float, float]:
        n = 2 ** z
        lng = (tx + (x / ext)) / n * 360.0 - 180.0
        # mapbox_vector_tile.decode のデフォルトは左下原点 (y=0が下端, y=extが上端)
        y_frac = 1.0 - (y / ext)
        lat = math.degrees(math.atan(math.sinh(math.pi * (1.0 - 2.0 * (ty + y_frac) / n))))
        return TO_PROJ.transform(lng, lat)

    def _decode_geom(geom_dict: Dict[str, Any], tx: int, ty: int, z: int, ext: float) -> Optional[Any]:
        gt = geom_dict.get("type")
        coords = geom_dict.get("coordinates")
        if not coords:
            return None
        try:
            if gt == "LineString":
                pts = [_mvt_xy_to_proj(px, py, tx, ty, z, ext) for px, py in coords]
                return LineString(pts) if len(pts) >= 2 else None
            if gt == "MultiLineString":
                parts = [LineString([_mvt_xy_to_proj(px, py, tx, ty, z, ext) for px, py in ln]) for ln in coords if len(ln) >= 2]
                return unary_union(parts) if parts else None
            if gt == "Polygon":
                rings = [[_mvt_xy_to_proj(px, py, tx, ty, z, ext) for px, py in r] for r in coords if len(r) >= 4]
                return make_valid(Polygon(rings[0], rings[1:])) if rings else None
            if gt == "MultiPolygon":
                polys = []
                for poly_c in coords:
                    rings = [[_mvt_xy_to_proj(px, py, tx, ty, z, ext) for px, py in r] for r in poly_c if len(r) >= 4]
                    if rings:
                        polys.append(make_valid(Polygon(rings[0], rings[1:])))
                return unary_union(polys) if polys else None
        except Exception:
            return None
        return None

    fail_cnt = 0
    for tx, ty in tiles:
        cf = cache_dir / f"{tx}_{ty}.mvt"
        raw = None
        if cf.exists():
            raw = cf.read_bytes()
        else:
            try:
                rdr = _ensure_reader()
                data = rdr.get(16, tx, ty)
                if data is None:
                    cf.write_bytes(b"")
                    raw = b""
                else:
                    raw = gzip.decompress(data) if data[:2] == b"\x1f\x8b" else data
                    cf.write_bytes(raw)
            except Exception:
                fail_cnt += 1
                continue

        if not raw:
            continue
        res["tile_count"] += 1
        try:
            decoded = mapbox_vector_tile.decode(raw)
        except Exception:
            fail_cnt += 1
            continue

        for lname, out_key in (("BldA", "blda"), ("PwrTrnsmL", "pwr"), ("WA", "wa"), ("TpgphLine", "cliff")):
            lyr = decoded.get(lname)
            if not lyr:
                continue
            ext = float(lyr.get("extent", 4096))
            for ft in lyr.get("features") or []:
                g = _decode_geom(ft.get("geometry") or {}, tx, ty, 16, ext)
                if g is not None and not g.is_empty:
                    res[out_key].append(g)

    if fail_cnt > 0 and res["tile_count"] == 0:
        res["failed"] = True
    return res


# ==================== 5. 国土地理院 標高DEM (dem5a → dem5b → dem10b) ====================
def fetch_dem_grid(
    session: requests.Session,
    cx: float,
    cy: float,
    min_lng: float,
    min_lat: float,
    max_lng: float,
    max_lat: float,
) -> Tuple[np.ndarray, np.ndarray, str, bool]:
    """
    600x600 の標高(m)配列と傾斜角(度)配列を返す。
    戻り値: (elev_grid, slope_deg_grid, dem_source, any_missing)
    """
    cache_dir = CACHE_DIR / "gsi_dem_z15"
    cache_dir.mkdir(parents=True, exist_ok=True)
    tiles = tile_range_for_bbox(min_lng, min_lat, max_lng, max_lat, z=15, pad=0)

    tile_imgs: Dict[Tuple[int, int], np.ndarray] = {}
    used_sources = set()
    missing = False

    for tx, ty in tiles:
        arr = None
        for src_name, url_tpl in GSI_DEM_URLS:
            cf = cache_dir / f"{src_name}_{tx}_{ty}.png"
            nf = cache_dir / f"{src_name}_{tx}_{ty}.404"
            if nf.exists():
                continue
            img_bytes = None
            if cf.exists():
                img_bytes = cf.read_bytes()
            else:
                try:
                    r = session.get(url_tpl.format(x=tx, y=ty), headers=HTTP_HEADERS, timeout=12)
                    if r.status_code == 200 and r.content:
                        img_bytes = r.content
                        cf.write_bytes(img_bytes)
                    elif r.status_code == 404:
                        nf.write_text("404", encoding="utf-8")
                        continue
                except Exception:
                    continue
            if img_bytes:
                try:
                    rgb = np.array(Image.open(io.BytesIO(img_bytes)).convert("RGB"), dtype=np.int32)
                    val = rgb[:, :, 0] * 65536 + rgb[:, :, 1] * 256 + rgb[:, :, 2]
                    elev = np.where(val == 8388608, np.nan, np.where(val < 8388608, val * 0.01, (val - 16777216) * 0.01))
                    if np.isfinite(elev).any():
                        arr = elev.astype(np.float32)
                        used_sources.add(src_name)
                        break
                except Exception:
                    continue
        if arr is not None:
            tile_imgs[(tx, ty)] = arr
        else:
            missing = True

    # 600x600 各セル中心の投影座標 -> WGS84 -> z=15タイル画素サンプリング
    xs = (cx - HALF_M) + (np.arange(GRID_N) + 0.5) * CELL_M
    ys = (cy + HALF_M) - (np.arange(GRID_N) + 0.5) * CELL_M
    xx, yy = np.meshgrid(xs, ys)
    lngs, lats = TO_WGS84.transform(xx, yy)

    n = 2 ** 15
    fx = (lngs + 180.0) / 360.0 * n
    fy = (1.0 - np.arcsinh(np.tan(np.radians(lats))) / math.pi) / 2.0 * n
    tx_i = np.floor(fx).astype(np.int32)
    ty_i = np.floor(fy).astype(np.int32)
    px_i = np.clip(np.floor((fx - tx_i) * 256).astype(np.int32), 0, 255)
    py_i = np.clip(np.floor((fy - ty_i) * 256).astype(np.int32), 0, 255)

    elev_grid = np.full((GRID_N, GRID_N), np.nan, dtype=np.float32)
    for (tx, ty), arr in tile_imgs.items():
        m = (tx_i == tx) & (ty_i == ty)
        if m.any():
            elev_grid[m] = arr[py_i[m], px_i[m]]

    nan_ratio = float(np.isnan(elev_grid).mean())
    if nan_ratio > 0.05:
        missing = True

    # 欠損セルを近傍中央値で仮埋めして勾配計算（欠損自体はmissingで記録）
    valid_vals = elev_grid[np.isfinite(elev_grid)]
    fill_v = float(np.median(valid_vals)) if len(valid_vals) else 0.0
    elev_filled = np.where(np.isfinite(elev_grid), elev_grid, fill_v)
    elev_smooth = uniform_filter(elev_filled, size=3, mode="nearest")
    gy, gx = np.gradient(elev_smooth, CELL_M)
    slope_deg = np.degrees(np.arctan(np.hypot(gx, gy))).astype(np.float32)
    dem_src = "+".join(sorted(used_sources)) if used_sources else "none"
    return elev_grid, slope_deg, dem_src, missing


# ==================== 6. 回転矩形テンプレート（DC配置枠）評価 ====================
def build_rotated_rect_kernel(w_m: float, h_m: float, angle_deg: float) -> Tuple[np.ndarray, List[Tuple[float, float]]]:
    rad = math.radians(angle_deg)
    ca, sa = math.cos(rad), math.sin(rad)
    hw, hh = w_m / 2.0, h_m / 2.0
    corners = [(-hw, -hh), (hw, -hh), (hw, hh), (-hw, hh)]
    rot_corners = [(x * ca - y * sa, x * sa + y * ca) for x, y in corners]
    max_r = int(math.ceil(max(abs(c[0]) for c in rot_corners) / CELL_M))
    max_c = int(math.ceil(max(abs(c[1]) for c in rot_corners) / CELL_M))
    rad_px = max(max_r, max_c, 1)
    size = rad_px * 2 + 1
    yy, xx = np.mgrid[-rad_px:rad_px + 1, -rad_px:rad_px + 1]
    xm = xx * CELL_M
    ym = -yy * CELL_M
    # 逆回転して矩形内判定
    rx = xm * ca + ym * sa
    ry = -xm * sa + ym * ca
    kernel = ((np.abs(rx) <= hw) & (np.abs(ry) <= hh)).astype(np.float32)
    return kernel, rot_corners


DC_TEMPLATES = [
    # (grade, label, w_m, h_m)
    ("A", "30x50m(1500㎡)", 30.0, 50.0),
    ("A", "25x60m(1500㎡)", 25.0, 60.0),
    ("A", "35x45m(1575㎡)", 35.0, 45.0),
    ("A", "40x40m(1600㎡)", 40.0, 40.0),
    ("B", "25x55m(1375㎡)", 25.0, 55.0),
    ("B", "30x45m(1350㎡)", 30.0, 45.0),
    ("B", "35x40m(1400㎡)", 35.0, 40.0),
]
DC_ANGLES = [0, 15, 30, 45, 60, 75, 90, 105, 120, 135, 150, 165]


def find_best_dc_footprint(
    comp_mask: np.ndarray,
    road_dist_px: np.ndarray,
    slope_deg: np.ndarray,
    elev_grid: np.ndarray,
    cx: float,
    cy: float,
) -> Optional[Dict[str, Any]]:
    """
    連結成分内でDC配置枠(回転矩形)を探索。
    5mメッシュ量子化誤差を吸収し(92%以上内包で合格)、道路沿い(road_dist最小)＋低傾斜を優先選択。
    """
    ys, xs = np.where(comp_mask)
    if len(ys) == 0:
        return None
    pad = 10
    r0, r1 = max(0, int(ys.min()) - pad), min(GRID_N, int(ys.max()) + pad + 1)
    c0, c1 = max(0, int(xs.min()) - pad), min(GRID_N, int(xs.max()) + pad + 1)

    sub_ok = comp_mask[r0:r1, c0:c1].astype(np.float32)
    sub_rd = road_dist_px[r0:r1, c0:c1]
    sub_sl = slope_deg[r0:r1, c0:c1]

    best = None
    for target_grade in ("A", "B"):
        for grade, lbl, w_m, h_m in DC_TEMPLATES:
            if grade != target_grade:
                continue
            angles = [0, 15, 30, 45, 60, 75] if abs(w_m - h_m) < 1.0 else DC_ANGLES
            for ang in angles:
                kern, rot_corners = build_rotated_rect_kernel(w_m, h_m, ang)
                ksum = float(kern.sum())
                if ksum <= 0:
                    continue
                cov = convolve(sub_ok, kern, mode="constant", cval=0.0) / ksum
                hits = np.where((cov >= 0.92) & (sub_ok > 0))
                if len(hits[0]) == 0:
                    continue
                # 道路に最も近く、かつ平坦で内包率が高い中心点を選ぶ
                rd_vals = sub_rd[hits]
                sl_vals = sub_sl[hits]
                cov_vals = cov[hits]
                cost = rd_vals * 2.0 + sl_vals * 1.5 - cov_vals * 20.0
                bi = int(np.argmin(cost))
                rr, cc = int(hits[0][bi]) + r0, int(hits[1][bi]) + c0
                cand_cost = float(cost[bi])
                if best is None or cand_cost < best["cost"]:
                    # 配置枠内の傾斜・標高統計を計算
                    kr = kern.shape[0] // 2
                    rr0, rr1 = max(0, rr - kr), min(GRID_N, rr + kr + 1)
                    cc0, cc1 = max(0, cc - kr), min(GRID_N, cc + kr + 1)
                    k_slice = kern[(rr0 - (rr - kr)):(rr1 - (rr - kr)), (cc0 - (cc - kr)):(cc1 - (cc - kr))] > 0
                    sl_patch = slope_deg[rr0:rr1, cc0:cc1][k_slice]
                    el_patch = elev_grid[rr0:rr1, cc0:cc1][k_slice]
                    el_valid = el_patch[np.isfinite(el_patch)]
                    fp_cx = (cx - HALF_M) + (cc + 0.5) * CELL_M
                    fp_cy = (cy + HALF_M) - (rr + 0.5) * CELL_M
                    fp_poly = Polygon([(fp_cx + dx, fp_cy + dy) for dx, dy in rot_corners])
                    best = {
                        "cost": cand_cost,
                        "grade": grade,
                        "label": lbl,
                        "angle": ang,
                        "coveragePct": round(float(cov_vals[bi]) * 100.0, 1),
                        "roadDistM": round(float(rd_vals[bi]) * CELL_M, 1),
                        "slopeMedianDeg": round(float(np.median(sl_patch)), 1) if len(sl_patch) else None,
                        "slopeP90Deg": round(float(np.percentile(sl_patch, 90)), 1) if len(sl_patch) else None,
                        "slopeOver5Pct": round(float((sl_patch > 5.0).mean()) * 100.0, 1) if len(sl_patch) else None,
                        "elevDiffM": round(float(el_valid.max() - el_valid.min()), 1) if len(el_valid) >= 2 else None,
                        "poly_proj": fp_poly,
                    }
        if best is not None:
            break
    return best


# ==================== 7. 単一変電所の引き算GISパイプライン ====================
def scout_single_substation(
    sub: Dict[str, Any],
    osm_sub: Dict[str, list],
    session: requests.Session,
    mlit_api_key: str,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    t0 = time.time()
    lat, lng = float(sub["lat"]), float(sub["lng"])
    cx, cy = TO_PROJ.transform(lng, lat)
    min_x, max_y = cx - HALF_M, cy + HALF_M
    transform = from_origin(min_x, max_y, CELL_M, CELL_M)

    min_lng, min_lat = TO_WGS84.transform(cx - HALF_M, cy - HALF_M)
    max_lng, max_lat = TO_WGS84.transform(cx + HALF_M, cy + HALF_M)

    hard_mask = np.zeros((GRID_N, GRID_N), dtype=np.uint32)
    soft_mask = np.zeros((GRID_N, GRID_N), dtype=np.uint32)

    # 半径1.5km円外マスク
    yy, xx = np.mgrid[0:GRID_N, 0:GRID_N]
    dist_center_m = np.hypot((xx + 0.5) * CELL_M - HALF_M, (yy + 0.5) * CELL_M - HALF_M)
    circle_mask = dist_center_m <= HALF_M
    hard_mask[~circle_mask] |= H_OUTSIDE_R1500

    # --- Step A: OSM 実道路1.5km探索 ---
    road_res = build_reachable_roads((cx, cy), osm_sub)
    if road_res["all_road_geoms"]:
        rm = safe_rasterize(road_res["all_road_geoms"], transform, all_touched=True)
        hard_mask[rm > 0] |= H_ROAD_RAIL

    # 到達可能道路ラスタ（公道標準 / 狭隘路 / 横断なし）
    std_clean_geoms = [e["seg"].buffer(3.0) for e in road_res["edges"] if e["is_std"] and e["cross_bits"] == 0]
    std_any_geoms = [e["seg"].buffer(3.0) for e in road_res["edges"] if e["is_std"]]
    narrow_any_geoms = [e["seg"].buffer(3.0) for e in road_res["edges"] if not e["is_std"]]
    r_std_clean = safe_rasterize(std_clean_geoms, transform, all_touched=True) > 0
    r_std_any = safe_rasterize(std_any_geoms, transform, all_touched=True) > 0
    r_narrow_any = safe_rasterize(narrow_any_geoms, transform, all_touched=True) > 0
    r_all_reach = r_std_any | r_narrow_any
    road_dist_px = distance_transform_edt(~r_all_reach) if r_all_reach.any() else np.full((GRID_N, GRID_N), 999.0, dtype=np.float32)

    # --- Step B: MLIT API (都市計画・用途地域・地区計画・ハザード4種) ---
    tiles_z13 = tile_range_for_bbox(min_lng, min_lat, max_lng, max_lat, z=13, pad=0)
    tiles_z15 = tile_range_for_bbox(min_lng, min_lat, max_lng, max_lat, z=15, pad=1)

    ft_001, fail_001 = fetch_mlit_layer(session, mlit_api_key, "XKT001", tiles_z13, 13)
    ft_002, fail_002 = fetch_mlit_layer(session, mlit_api_key, "XKT002", tiles_z13, 13)
    ft_023, fail_023 = fetch_mlit_layer(session, mlit_api_key, "XKT023", tiles_z15, 15)
    ft_026, fail_026 = fetch_mlit_layer(session, mlit_api_key, "XKT026", tiles_z15, 15)
    ft_027, fail_027 = fetch_mlit_layer(session, mlit_api_key, "XKT027", tiles_z15, 15)
    ft_028, fail_028 = fetch_mlit_layer(session, mlit_api_key, "XKT028", tiles_z15, 15)
    ft_029, fail_029 = fetch_mlit_layer(session, mlit_api_key, "XKT029", tiles_z15, 15)

    if fail_001 or fail_002:
        soft_mask |= U_MLIT_URBAN
    if fail_026 or fail_027 or fail_028 or fail_029:
        soft_mask |= U_MLIT_HAZARD

    ctrl_polys = classify_xkt001_control_polys(ft_001)
    if ctrl_polys:
        hard_mask[safe_rasterize(ctrl_polys, transform) > 0] |= H_CONTROL_AREA

    res_polys = classify_xkt002_res_polys(ft_002)
    if res_polys:
        hard_mask[safe_rasterize(res_polys, transform) > 0] |= H_RES_ZONING

    dp_polys, _ = features_to_proj_geoms(ft_023)
    if dp_polys:
        soft_mask[safe_rasterize(dp_polys, transform) > 0] |= S_DISTRICT_PLAN

    for fts, hbit in ((ft_026, H_FLOOD), (ft_027, H_STORM_SURGE), (ft_028, H_TSUNAMI)):
        hpolys, _ = features_to_proj_geoms(fts)
        if hpolys:
            hard_mask[safe_rasterize(hpolys, transform) > 0] |= hbit

    ls_polys, ls_lines = features_to_proj_geoms(ft_029)
    if ls_polys:
        hard_mask[safe_rasterize(ls_polys, transform) > 0] |= H_LANDSLIDE
    if ls_lines:
        soft_mask[safe_rasterize([ln.buffer(10.0) for ln in ls_lines], transform) > 0] |= S_LANDSLIDE_LN

    # --- Step C: 地理院 optimal_bvmap-v1 (z=16) ∪ OSM 既存地物 ---
    bv = fetch_bvmap_layers(session, min_lng, min_lat, max_lng, max_lat)
    if bv["failed"]:
        soft_mask |= U_BVMAP_BLDG

    osm_bldgs_proj = [g for g in (geom_wgs84_to_proj(x) for x in osm_sub["buildings"]) if g is not None]
    all_bldgs_proj = bv["blda"] + osm_bldgs_proj
    if all_bldgs_proj:
        # 誤殺防止: 建物HARD-NGは本体＋4mのみ、5〜15m帯はSOFT-NG
        b_hard = safe_rasterize([g.buffer(4.0) for g in all_bldgs_proj], transform, all_touched=True) > 0
        b_near = safe_rasterize([g.buffer(15.0) for g in all_bldgs_proj], transform, all_touched=True) > 0
        hard_mask[b_hard] |= H_BUILDING
        soft_mask[b_near & (~b_hard)] |= S_BLDG_NEAR

    # 周囲50m建物棟数マップ（建物重心ラスタ）
    bldg_pts = np.zeros((GRID_N, GRID_N), dtype=np.float32)
    for g in all_bldgs_proj:
        c = g.centroid
        cc = int((c.x - min_x) / CELL_M)
        rr = int((max_y - c.y) / CELL_M)
        if 0 <= rr < GRID_N and 0 <= cc < GRID_N:
            bldg_pts[rr, cc] += 1.0
    bldg_50m_map = convolve(bldg_pts, make_disk_kernel(10).astype(np.float32), mode="constant", cval=0.0)

    # 水域・鉄道・送電線・崖・既存施設
    osm_waters = [g for g in (geom_wgs84_to_proj(x) for x in osm_sub["waters"]) if g is not None]
    all_waters = bv["wa"] + [g.buffer(3.0) if g.geom_type == "LineString" else g for g in osm_waters]
    if all_waters:
        hard_mask[safe_rasterize(all_waters, transform) > 0] |= H_WATER

    osm_rails = [g.buffer(6.0) for g in (geom_wgs84_to_proj(x) for x in osm_sub["rails"]) if g is not None]
    if osm_rails:
        hard_mask[safe_rasterize(osm_rails, transform) > 0] |= H_ROAD_RAIL

    osm_pwr = [g for g in (geom_wgs84_to_proj(x) for x in osm_sub["power_lines"]) if g is not None]
    all_pwr = [g.buffer(15.0) for g in (bv["pwr"] + osm_pwr)]
    if all_pwr:
        hard_mask[safe_rasterize(all_pwr, transform) > 0] |= H_POWER_LINE

    if bv["cliff"]:
        hard_mask[safe_rasterize([g.buffer(5.0) for g in bv["cliff"]], transform) > 0] |= H_STEEP_SLOPE

    osm_ex = [g.buffer(3.0) if g.geom_type == "LineString" else g for g in (geom_wgs84_to_proj(x) for x in osm_sub["existing_uses"]) if g is not None]
    if osm_ex:
        hard_mask[safe_rasterize(osm_ex, transform) > 0] |= H_EXISTING_USE

    osm_for = [g for g in (geom_wgs84_to_proj(x) for x in osm_sub["forests"]) if g is not None]
    if osm_for:
        soft_mask[safe_rasterize(osm_for, transform) > 0] |= S_FOREST_OSM

    osm_farm = [g for g in (geom_wgs84_to_proj(x) for x in osm_sub["farmlands"]) if g is not None]
    if osm_farm:
        soft_mask[safe_rasterize(osm_farm, transform) > 0] |= S_FARMLAND_OSM

    # --- Step D: 標高DEM（15度超の連続急斜面のみHARD-NG、5〜15度はSOFT） ---
    elev_grid, slope_deg, dem_src, dem_missing = fetch_dem_grid(session, cx, cy, min_lng, min_lat, max_lng, max_lat)
    if dem_missing:
        soft_mask |= U_DEM_MISSING
    slope_local_avg = uniform_filter(slope_deg, size=5, mode="nearest")
    steep_hard = (slope_deg > 15.0) | (slope_local_avg > 10.0)
    hard_mask[steep_hard] |= H_STEEP_SLOPE
    soft_mask[(slope_deg > 5.0) & (~steep_hard)] |= S_SLOPE_MOD

    # --- Step E: 連続領域抽出・幾何評価・DC配置枠 ---
    pass_raw = (hard_mask == 0)
    # 半径2セル(=10m) Openingで幅20m未満の細長帯・隙間を一掃
    opened = binary_opening(pass_raw, structure=make_disk_kernel(2))
    labeled, num_comp = label(opened)

    # 到達可能道路バッファ（接道判定: 道路端から15m以内）
    d3 = make_disk_kernel(3)
    reach_std_clean_buf = binary_dilation(r_std_clean, structure=d3)
    reach_std_any_buf = binary_dilation(r_std_any, structure=d3)
    reach_narrow_buf = binary_dilation(r_narrow_any, structure=d3)

    candidates = []
    for cid in range(1, num_comp + 1):
        cm = (labeled == cid)
        cell_cnt = int(cm.sum())
        area_m2 = cell_cnt * CELL_AREA_M2
        if area_m2 < MIN_AREA_M2:
            continue

        # 接道チェック
        touch_std_clean = bool((cm & reach_std_clean_buf).any())
        touch_std_any = bool((cm & reach_std_any_buf).any())
        touch_narrow = bool((cm & reach_narrow_buf).any())
        if not (touch_std_any or touch_narrow):
            continue

        # 最大内接円直径
        edt = distance_transform_edt(cm)
        max_diam_m = float(edt.max()) * 2.0 * CELL_M
        if max_diam_m < MIN_INSCRIBED_DIAM_M:
            continue

        # DC配置枠(回転矩形)探索
        fp = find_best_dc_footprint(cm, road_dist_px, slope_deg, elev_grid, cx, cy)
        if fp is None:
            continue

        # ポリゴン化
        polys_gen = [shape(g) for g, v in shapes(cm.astype(np.uint8), mask=cm, transform=transform) if v == 1]
        if not polys_gen:
            continue
        poly_proj = unary_union(polys_gen)
        if poly_proj.geom_type == "MultiPolygon":
            poly_proj = max(poly_proj.geoms, key=lambda g: g.area)
        rings_wgs = geom_proj_to_wgs84_coords(poly_proj, simplify_m=2.0)
        if not rings_wgs:
            continue

        # 最近接到達道路エッジから実道路距離・横断状況を取得
        fp_pt = fp["poly_proj"].centroid
        best_e = None
        best_e_score = 1e18
        for e in road_res["edges"]:
            d_pt = e["seg"].distance(fp_pt)
            if d_pt > 120.0:
                continue
            sc = d_pt + (0.0 if e["is_std"] else 30.0) + (0.0 if e["cross_bits"] == 0 else 40.0)
            if sc < best_e_score:
                best_e_score = sc
                best_e = e

        route_dist_m = round(best_e["clean_dist_m"] if (best_e and best_e["clean_dist_m"] is not None) else (best_e["dist_m"] if best_e else 1500.0))
        cross_bits = best_e["cross_bits"] if best_e else 0
        cross_labels = []
        if cross_bits & 1:
            cross_labels.append("河川横断")
        if cross_bits & 2:
            cross_labels.append("鉄道横断")
        if cross_bits & 4:
            cross_labels.append("高速横断")

        # 各種SOFT・周囲指標
        c_soft = soft_mask[cm]
        has_dp = bool((c_soft & S_DISTRICT_PLAN).any())
        forest_pct = round(float(((c_soft & S_FOREST_OSM) > 0).mean()) * 100.0, 1)
        farm_pct = round(float(((c_soft & S_FARMLAND_OSM) > 0).mean()) * 100.0, 1)
        near_bldg_pct = round(float(((c_soft & S_BLDG_NEAR) > 0).mean()) * 100.0, 1)
        ls_line_warn = bool((c_soft & S_LANDSLIDE_LN).any())
        fp_rc_r = int(np.clip((max_y - fp_pt.y) / CELL_M, 0, GRID_N - 1))
        fp_rc_c = int(np.clip((fp_pt.x - min_x) / CELL_M, 0, GRID_N - 1))
        bldg_50m = int(round(float(bldg_50m_map[fp_rc_r, fp_rc_c])))

        size_class = "S" if area_m2 < 2950.0 else ("M" if area_m2 < 5000.0 else "L")
        road_access = "standard" if touch_std_any else "narrow_caution"

        # 総合スコア (0-100)
        sc = 100.0
        if fp["grade"] == "B":
            sc -= 6
        if road_access != "standard":
            sc -= 15
        if cross_labels:
            sc -= 18
        sc -= max(0.0, (route_dist_m - 300.0) / 1200.0 * 16.0)
        if fp["slopeMedianDeg"] is not None and fp["slopeMedianDeg"] > 3.0:
            sc -= min(18.0, (fp["slopeMedianDeg"] - 3.0) * 3.0)
        if fp["elevDiffM"] is not None and fp["elevDiffM"] > 3.0:
            sc -= min(12.0, (fp["elevDiffM"] - 3.0) * 2.0)
        sc -= min(15.0, bldg_50m * 1.5)
        if forest_pct >= 50.0:
            sc -= 12
        if has_dp:
            sc -= 5
        if ls_line_warn:
            sc -= 10
        score = int(max(10, min(100, round(sc))))

        tier = "tier1" if (road_access == "standard" and not cross_labels and forest_pct < 50.0 and score >= 70) else ("tier2" if score >= 50 else "tier3")
        center_lng, center_lat = TO_WGS84.transform(fp_pt.x, fp_pt.y)
        fp_rings_wgs = geom_proj_to_wgs84_coords(fp["poly_proj"], simplify_m=0.0)

        warnings = []
        if road_access != "standard":
            warnings.append("狭隘路/農道のみ接道(要幅員確認)")
        if cross_labels:
            warnings.append("ルート横断あり(" + "・".join(cross_labels) + ")")
        if has_dp:
            warnings.append("地区計画区域内(要用途確認)")
        if ls_line_warn:
            warnings.append("土砂警戒ライン近接(要確認)")
        if forest_pct >= 30.0:
            warnings.append(f"OSM林地重複{forest_pct}%")
        if farm_pct >= 30.0:
            warnings.append(f"OSM農地重複{farm_pct}%(Phase2で青地判定)")
        if bldg_50m >= 8:
            warnings.append(f"周囲50m建物{bldg_50m}棟(騒音注意)")

        candidates.append({
            "score": score,
            "tier": tier,
            "sizeClass": size_class,
            "areaM2": int(round(area_m2)),
            "areaTsubo": int(round(area_m2 / 3.305785)),
            "maxInscribedDiamM": round(max_diam_m, 1),
            "routeDistM": int(route_dist_m),
            "roadAccess": road_access,
            "crossingLabels": cross_labels,
            "footprintGrade": fp["grade"],
            "footprintLabel": fp["label"],
            "footprintCoveragePct": fp["coveragePct"],
            "footprintRoadDistM": fp["roadDistM"],
            "slopeMedianDeg": fp["slopeMedianDeg"],
            "slopeP90Deg": fp["slopeP90Deg"],
            "slopeOver5Pct": fp["slopeOver5Pct"],
            "elevDiffM": fp["elevDiffM"],
            "bldgCount50m": bldg_50m,
            "nearBldgPct": near_bldg_pct,
            "forestOsmPct": forest_pct,
            "farmOsmPct": farm_pct,
            "hasDistrictPlan": has_dp,
            "warnings": warnings,
            "centerLat": round(float(center_lat), 6),
            "centerLng": round(float(center_lng), 6),
            "zoneRings": rings_wgs,
            "fpRings": fp_rings_wgs,
        })

    candidates.sort(key=lambda c: (-c["score"], c["routeDistM"], -c["areaM2"]))
    top_cands = candidates[:MAX_ZONES_PER_SUB]

    # 面積削減率・理由別内訳サマリー
    total_circle_cells = int(circle_mask.sum())
    pass_cells = int(pass_raw.sum())
    final_cells = sum(int(c["areaM2"] / CELL_AREA_M2) for c in top_cands)
    reduction_pct = round((1.0 - (final_cells / max(total_circle_cells, 1))) * 100.0, 1)

    hard_breakdown = {}
    for bit, lbl in HARD_LABELS.items():
        cnt = int(((hard_mask & bit) > 0 & circle_mask).sum())
        if cnt > 0:
            hard_breakdown[lbl] = round(cnt / total_circle_cells * 100.0, 1)

    unknown_flags = []
    if fail_001 or fail_002:
        unknown_flags.append("都市計画/用途地域API一部取得失敗")
    if fail_026 or fail_027 or fail_028 or fail_029:
        unknown_flags.append("ハザードAPI一部取得失敗")
    if bv["failed"]:
        unknown_flags.append("地理院optimal_bvmap未取得(OSM建物のみで代替)")
    if dem_missing:
        unknown_flags.append("標高DEM一部欠損")

    # GeoJSON 組み立て
    features = []
    for idx, c in enumerate(top_cands, start=1):
        zid = f"Z{idx:02d}"
        props = {
            "featureType": "land_zone",
            "zoneId": zid,
            "rank": idx,
            "subId": sub["id"],
            "subName": sub["name"],
            "pref": sub["pref"],
            "score": c["score"],
            "tier": c["tier"],
            "sizeClass": c["sizeClass"],
            "areaM2": c["areaM2"],
            "areaTsubo": c["areaTsubo"],
            "maxInscribedDiamM": c["maxInscribedDiamM"],
            "routeDistM": c["routeDistM"],
            "roadAccess": c["roadAccess"],
            "crossingLabels": c["crossingLabels"],
            "footprintGrade": c["footprintGrade"],
            "footprintLabel": c["footprintLabel"],
            "footprintCoveragePct": c["footprintCoveragePct"],
            "footprintRoadDistM": c["footprintRoadDistM"],
            "slopeMedianDeg": c["slopeMedianDeg"],
            "slopeP90Deg": c["slopeP90Deg"],
            "slopeOver5Pct": c["slopeOver5Pct"],
            "elevDiffM": c["elevDiffM"],
            "bldgCount50m": c["bldgCount50m"],
            "forestOsmPct": c["forestOsmPct"],
            "farmOsmPct": c["farmOsmPct"],
            "hasDistrictPlan": c["hasDistrictPlan"],
            "warnings": c["warnings"],
            "unknownFlags": unknown_flags,
            "centerLat": c["centerLat"],
            "centerLng": c["centerLng"],
            "hazardNote": "公開ハザード区域との交差なし(要自治体ハザードマップ最終確認)" if not (fail_026 or fail_027 or fail_028 or fail_029) else "ハザードAPI一部未取得(要確認)",
            "sizeNote": "面積基準上の優先候補(3,000㎡未満・要自治体確認)" if c["sizeClass"] == "S" else "分筆・部分取得/開発許可検討候補(道路沿い配置枠参照)",
        }
        features.append({"type": "Feature", "geometry": {"type": "Polygon", "coordinates": c["zoneRings"]}, "properties": props})
        if c["fpRings"]:
            features.append({
                "type": "Feature",
                "geometry": {"type": "Polygon", "coordinates": c["fpRings"]},
                "properties": {
                    "featureType": "dc_footprint",
                    "zoneId": zid,
                    "rank": idx,
                    "footprintGrade": c["footprintGrade"],
                    "footprintLabel": c["footprintLabel"],
                },
            })

    meta = {
        "subId": sub["id"],
        "subKey": f"{sub['pref']}::{sub['name']}",
        "subName": sub["name"],
        "pref": sub["pref"],
        "lat": lat,
        "lng": lng,
        "generatedAt": datetime.now(JST).strftime("%Y-%m-%d %H:%M JST"),
        "phase": "phase1_v1.0",
        "elapsedSec": round(time.time() - t0, 1),
        "candidateCount": len(top_cands),
        "totalMatchedBeforeCap": len(candidates),
        "tierCounts": {
            "tier1": sum(1 for c in top_cands if c["tier"] == "tier1"),
            "tier2": sum(1 for c in top_cands if c["tier"] == "tier2"),
            "tier3": sum(1 for c in top_cands if c["tier"] == "tier3"),
        },
        "sizeCounts": {
            "S": sum(1 for c in top_cands if c["sizeClass"] == "S"),
            "M": sum(1 for c in top_cands if c["sizeClass"] == "M"),
            "L": sum(1 for c in top_cands if c["sizeClass"] == "L"),
        },
        "rawPassAreaPct": round(pass_cells / max(total_circle_cells, 1) * 100.0, 1),
        "finalCandidateAreaPct": round(final_cells / max(total_circle_cells, 1) * 100.0, 1),
        "areaReductionPct": reduction_pct,
        "hardMaskBreakdownPct": hard_breakdown,
        "dataCoverage": {
            "startRoadSnapDistM": road_res["start_dist_m"],
            "reachableRoadEdges": len(road_res["edges"]),
            "bvmapZoom": bv["zoom"],
            "bvmapTiles": bv["tile_count"],
            "bvmapBldACount": len(bv["blda"]),
            "osmBldgCount": len(osm_bldgs_proj),
            "bvmapFailed": bv["failed"],
            "demSource": dem_src,
            "demMissing": dem_missing,
            "mlitHazardFailed": bool(fail_026 or fail_027 or fail_028 or fail_029),
            "unknownFlags": unknown_flags,
        },
    }
    geojson = {"type": "FeatureCollection", "metadata": meta, "features": features}
    return geojson, meta


def main() -> None:
    if not TEPCO_JSON.exists():
        raise FileNotFoundError(f"変電所マスターが見つかりません: {TEPCO_JSON}")

    raw = json.loads(TEPCO_JSON.read_text(encoding="utf-8"))
    subs = raw.get("substations", []) if isinstance(raw, dict) else raw

    target_str = os.getenv("TARGET_SUBSTATIONS", "長柄変電所,鉢形変電所,八郷変電所").strip()
    want_names = [norm_sub_name(x) for x in target_str.split(",") if x.strip()]
    log(f"[SCOUT_ZONES] Phase 1 v1.0 開始 | 指定変電所={want_names} | HAS_PMTILES={HAS_PMTILES}")

    targets = []
    for wn in want_names:
        hits = [s for s in subs if norm_sub_name(s.get("name", "")) == wn and s.get("coordAccuracy") in ("exact_osm", "manual_override")]
        if not hits:
            hits = [s for s in subs if wn in norm_sub_name(s.get("name", "")) and s.get("coordAccuracy") in ("exact_osm", "manual_override")]
        if not hits:
            log(f"[WARN] 指定変電所が見つかりません(または座標未確定): {wn}")
            continue
        best_s = max(hits, key=lambda x: float(x.get("bottleneckIndex") or 0))
        targets.append(best_s)
        log(f"[TARGET] {best_s['pref']} {best_s['name']} (id={best_s['id']}, lat={best_s['lat']}, lng={best_s['lng']}, BN={best_s.get('bottleneckIndex')})")

    if not targets:
        log("[ERROR] 処理対象変電所が0件のため終了します")
        return

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    osm_by_sub = extract_osm_for_targets(targets)

    mlit_api_key = os.getenv("MLIT_API_KEY", "").strip()
    log(f"[MLIT] APIキー={'あり' if mlit_api_key else '未設定(UNKNOWN扱い)'}")

    # 既存インデックス読込（過去スキャン済み変電所を保持しつつ更新）
    index_data = {"updatedAt": "", "phase": "phase1_v1.0", "bySubId": {}, "byKey": {}}
    if INDEX_JSON.exists():
        try:
            old = json.loads(INDEX_JSON.read_text(encoding="utf-8"))
            if isinstance(old, dict):
                index_data["bySubId"] = old.get("bySubId") or {}
                index_data["byKey"] = old.get("byKey") or {}
        except Exception:
            pass

    session = requests.Session()
    for i, sub in enumerate(targets, start=1):
        log(f"\n=== [{i}/{len(targets)}] {sub['pref']} {sub['name']} ({sub['id']}) 解析開始 ===")
        gj, meta = scout_single_substation(sub, osm_by_sub[sub["id"]], session, mlit_api_key)
        out_path = OUT_DIR / f"{sub['id']}.geojson"
        out_path.write_text(json.dumps(gj, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

        file_kb = round(out_path.stat().st_size / 1024.0, 1)
        meta["file"] = f"data/land_zones/{sub['id']}.geojson"
        meta["fileKb"] = file_kb
        index_data["bySubId"][sub["id"]] = meta
        index_data["byKey"][meta["subKey"]] = meta

        dc = meta["dataCoverage"]
        log(
            f"[RESULT] {sub['name']}: 候補={meta['candidateCount']}件 (全抽出{meta['totalMatchedBeforeCap']}件 | "
            f"Tier1={meta['tierCounts']['tier1']}/Tier2={meta['tierCounts']['tier2']}/Tier3={meta['tierCounts']['tier3']} | "
            f"S={meta['sizeCounts']['S']}/M={meta['sizeCounts']['M']}/L={meta['sizeCounts']['L']}) | "
            f"面積削減率={meta['areaReductionPct']}% (出力={file_kb}KB, {meta['elapsedSec']}秒)"
        )
        log(
            f"  [DATA] BldA={dc['bvmapBldACount']}棟 / OSM建物={dc['osmBldgCount']}棟 / DEM={dc['demSource']} / "
            f"開始道路スナップ={dc['startRoadSnapDistM']}m (到達エッジ={dc['reachableRoadEdges']}) / UNKNOWN={dc['unknownFlags']}"
        )
        log(f"  [HARD内訳%] {meta['hardMaskBreakdownPct']}")
        for ft in gj["features"][:10]:
            p = ft["properties"]
            if p.get("featureType") != "land_zone":
                continue
            log(
                f"  #{p['rank']:02d} [{p['tier'].upper()}/{p['sizeClass']}] {p['areaM2']}㎡({p['areaTsubo']}坪) "
                f"幅{p['maxInscribedDiamM']}m | 実道{p['routeDistM']}m({p['roadAccess']}) | "
                f"枠{p['footprintGrade']}:{p['footprintLabel']} | 傾斜中央{p['slopeMedianDeg']}°(高低差{p['elevDiffM']}m) | "
                f"周囲50m建物{p['bldgCount50m']}棟 | 点:{p['score']} | 注意:{p['warnings']}"
            )

    index_data["updatedAt"] = datetime.now(JST).strftime("%Y-%m-%d %H:%M JST")
    INDEX_JSON.write_text(json.dumps(index_data, ensure_ascii=False, indent=2), encoding="utf-8")
    log(f"\n[DONE] インデックス保存完了: {INDEX_JSON} (累計 {len(index_data['bySubId'])}変電所)")


if __name__ == "__main__":
    main()
# === END: scripts/scout_zones.py ===
