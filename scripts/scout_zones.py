# === START: scripts/scout_zones.py ===
#!/usr/bin/env python3
'''
GridScout 6.6kV 第3世代：引き算（消去法）GIS 建設可能ゾーン抽出エンジン (Phase 2.1 / v2.1)
- 空間単位: 平面直角座標系第9系 (EPSG:6677) の 3,000m×3,000m (5mメッシュ = 600×600)
- 4値設計 (HARD-NG / SOFT-NG / UNKNOWN / PASS) + uint32 理由ビットマスク
- Phase 2.1 (v2.1) の主な強化点:
  1) 農研機構(NARO)公開 FlatGeobuf形式の農水省「筆ポリゴン」を pyogrio + /vsicurl/ BBOX部分読みで確実取得
     * 🟢 非農地(雑種地・更地宅地・平坦な未使用草地/原野): パス1で田畑と完全分離して最優先抽出
     * 🟡 白地農地(畑優先 > 水田): パス2で別枠抽出
     * 🟠 青地際要確認(A12内だが筆ポリゴン外): 2015年版A12の境界粗さを救済
     * ❌ 青地農地(A12内 ∩ 筆ポリゴン内): 暫定除外（現役の青地畑・水田を確実に消去）
  2) ハザード判定を国土地理院「重ねるハザードマップ」公式ラスタタイル(z=15)へ統一
     * 画面のハザード色・変電所直下判定(hazard_check.py)と100%一致し、MLIT防災APIのUNKNOWN誤検知を解消
  3) 長柄変電所の目視検品フィードバックを学習反映:
     * 太陽光発電所の除外バッファを8mへ拡大＋太陽光直近(18m)区画に注意フラグ・減点
     * 整形度・余裕幅スコア導入（枠ギリギリの窮屈な区画の100点独占を防止し、道路沿いの整形な未使用草地・更地を上位へ）
'''
import gzip
import heapq
import io
import json
import math
import os
import re
import struct
import sys
import time
import xml.etree.ElementTree as ET
import zipfile
from collections import defaultdict
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urljoin

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    from vision_zone_screen import screen_candidates_with_vision
    HAS_VISION_SCREEN = True
except Exception:
    screen_candidates_with_vision = None
    HAS_VISION_SCREEN = False

try:
    from train_zone_ranker import predict_ml_probability, predict_pre_ml_probability
    HAS_ML_RANKER = True
except Exception:
    predict_ml_probability = None
    predict_pre_ml_probability = None
    HAS_ML_RANKER = False

import numpy as np
import osmium
import rasterio
from rasterio.features import rasterize, shapes
from rasterio.transform import from_origin
from rasterio.warp import Resampling, reproject
from rasterio.windows import from_bounds
import requests
from PIL import Image
from pyproj import Transformer
from scipy.ndimage import (
    binary_dilation,
    binary_opening,
    convolve,
    distance_transform_edt,
    label,
    uniform_filter,
)
from shapely import from_wkb
from shapely.geometry import LineString, Polygon, box, shape
from shapely.ops import unary_union
from shapely.validation import make_valid

try:
    from pmtiles.reader import Reader as PMTilesReader
    import mapbox_vector_tile
    HAS_PMTILES = True
except Exception:
    HAS_PMTILES = False

try:
    import pyogrio
    HAS_PYOGRIO = True
except Exception:
    HAS_PYOGRIO = False

JST = timezone(timedelta(hours=9))
DATA_DIR = Path("data")
TEPCO_JSON = DATA_DIR / "tepco_latest.json"
OUT_DIR = DATA_DIR / "land_zones"
INDEX_JSON = DATA_DIR / "land_zones_index.json"
CACHE_DIR = Path(os.getenv("SCOUT_CACHE_DIR", ".scout_zones_cache"))
OSM_CACHE_DIR = Path(".osm_cache")

# 解析グリッド仕様 (4,400m四方 / 5mメッシュ = 880x880、1.5km最優先＋2.2km自動補完)
HALF_M = 2200.0
PRIMARY_RADIUS_M = 1500.0
CELL_M = 5.0
GRID_N = int((HALF_M * 2.0) / CELL_M)  # 880
CELL_AREA_M2 = CELL_M * CELL_M         # 25.0
MIN_AREA_M2 = 950.0                    # 変形地・くさび地許容の下限 (38セル)
MIN_INSCRIBED_DIAM_M = 20.0
MAX_ROAD_DIST_M = 2500.0
MAX_NON_AGRI_ZONES = 34
MAX_WHITE_FARM_ZONES = 8
MAX_AOCHI_EDGE_ZONES = 2

# 実在データエンドポイント
MLIT_BASE = "https://www.reinfolib.mlit.go.jp/ex-api/external"
BVMAP_PMTILES_URL = "https://cyberjapandata.gsi.go.jp/xyz/optimal_bvmap-v1/optimal_bvmap-v1.pmtiles"
GSI_DEM_URLS = [
    ("dem5a", "https://cyberjapandata.gsi.go.jp/xyz/dem5a_png/15/{x}/{y}.png"),
    ("dem5b", "https://cyberjapandata.gsi.go.jp/xyz/dem5b_png/15/{x}/{y}.png"),
    ("dem10b", "https://cyberjapandata.gsi.go.jp/xyz/dem_png/15/{x}/{y}.png"),
]
# 国土地理院/国交省「重ねるハザードマップ」公式タイル (z=15: 画面表示・hazard_check.pyと100%同一)
GSI_HAZARD_TILES = {
    "flood": "https://disaportaldata.gsi.go.jp/raster/01_flood_l2_shinsuishin_data/15/{x}/{y}.png",
    "hightide": "https://disaportaldata.gsi.go.jp/raster/03_hightide_l2_shinsuishin_data/15/{x}/{y}.png",
    "tsunami": "https://disaportaldata.gsi.go.jp/raster/04_tsunami_newlegend_data/15/{x}/{y}.png",
    "ls_doseki": "https://disaportaldata.gsi.go.jp/raster/05_dosekiryukeikaikuiki/15/{x}/{y}.png",
    "ls_kyukei": "https://disaportaldata.gsi.go.jp/raster/05_kyukeishakeikaikuiki/15/{x}/{y}.png",
    "ls_jisuberi": "https://disaportaldata.gsi.go.jp/raster/05_jisuberikeikaikuiki/15/{x}/{y}.png",
}
# 農研機構(NARO) 筆ポリゴン公開サイト (FlatGeobuf形式・HTTP Range部分取得対応)
NARO_FUDE_BASE = "https://habs.rad.naro.go.jp/spatial_data/fudepoly47/"
STAC_SEARCH_URL = "https://earth-search.aws.element84.com/v1/search"

PREF_TO_CODE = {
    "福島県": "07", "茨城県": "08", "栃木県": "09", "群馬県": "10",
    "埼玉県": "11", "千葉県": "12", "東京都（23区）": "13", "東京都（多摩）": "13",
    "東京都": "13", "神奈川県": "14", "新潟県": "15", "山梨県": "19",
    "長野県": "20", "静岡県": "22",
}

# HARD-NG ビット定義 (uint32)
H_OUTSIDE_R1500 = 1 << 0
H_CONTROL_AREA  = 1 << 1
H_RES_ZONING    = 1 << 2
H_FLOOD         = 1 << 3
H_STORM_SURGE   = 1 << 4
H_TSUNAMI       = 1 << 5
H_LANDSLIDE     = 1 << 6
H_STEEP_SLOPE   = 1 << 7
H_BUILDING      = 1 << 8
H_ROAD_RAIL     = 1 << 9
H_WATER         = 1 << 10
H_POWER_LINE    = 1 << 11
H_EXISTING_USE  = 1 << 12   # 太陽光(8mバッファ)・変電所・学校・病院・墓地・公園・駐車場
H_FOREST_HARD   = 1 << 13   # 常緑樹林・高NDVI林 (Sentinel-2 NDVI >= 0.60 または OSM森林∩NDVI>=0.46)
H_AOCHI_FARM    = 1 << 14   # 青地農地 (A12農用地区域 ∩ 筆ポリゴン/OSM農地)

# SOFT-NG / UNKNOWN ビット定義 (uint32)
S_DISTRICT_PLAN = 1 << 0
S_SLOPE_MOD     = 1 << 1
S_BLDG_NEAR     = 1 << 2
S_SOLAR_ADJ     = 1 << 3    # 太陽光発電所の直近18m以内
S_FOREST_SOFT   = 1 << 4    # 中植生 (冬期NDVI 0.44-0.60 または OSM森林単独)
S_FARMLAND_TA   = 1 << 5    # 現況水田 (筆ポリゴン land_type=100)
S_FARMLAND_HATA = 1 << 6    # 現況畑 (筆ポリゴン land_type=200 または OSM農地)
S_A12_AOCHI     = 1 << 7    # A12 農用地区域ポリゴン内
S_LARGE_BLDG_PAVED = 1 << 8 # Phase 2.2: 大型建物(1,000㎡+)外壁40m以内 かつ 低NDVI舗装帯
S_TSUKUBA_CONTROL  = 1 << 9 # Phase 3.6: つくば市・市街化調整区域DC特例(提案基準10: 9m道路接道・1500㎡+等)
U_MLIT_URBAN    = 1 << 16
U_GSI_HAZARD    = 1 << 17
U_BVMAP_BLDG    = 1 << 18
U_DEM_MISSING   = 1 << 19
U_FUDE_MISSING  = 1 << 20
U_A12_MISSING   = 1 << 21
U_NDVI_MISSING  = 1 << 22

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
    H_EXISTING_USE: "既存施設(太陽光/駐車場/公園/学校等)",
    H_FOREST_HARD: "樹林・雑木林(冬期NDVI)",
    H_AOCHI_FARM: "農振青地農地(A12∩筆)",
}

TO_PROJ = Transformer.from_crs("EPSG:4326", "EPSG:6677", always_xy=True)
TO_WGS84 = Transformer.from_crs("EPSG:6677", "EPSG:4326", always_xy=True)

STANDARD_ROADS = {
    "trunk", "primary", "secondary", "tertiary",
    "trunk_link", "primary_link", "secondary_link", "tertiary_link",
    "unclassified", "residential", "living_street", "road",
}
TSUKUBA_MAJOR_ROADS = {
    "trunk", "primary", "secondary", "tertiary",
    "trunk_link", "primary_link", "secondary_link", "tertiary_link",
    "unclassified",
}
NARROW_ROADS = {"service", "track"}
ALL_DRIVE_ROADS = STANDARD_ROADS | NARROW_ROADS
HTTP_HEADERS = {"User-Agent": "GridScout66kV-ZoneScout/2.1 (https://github.com/875tokaemta/gridscout-tepco)"}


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
    return [
        (x, y)
        for x in range(max(0, min(x0, x1) - pad), min(n - 1, max(x0, x1) + pad) + 1)
        for y in range(max(0, min(y0, y1) - pad), min(n - 1, max(y0, y1) + pad) + 1)
    ]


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


def build_grid_tile_lookup(cx: float, cy: float, z: int) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    xs = (cx - HALF_M) + (np.arange(GRID_N) + 0.5) * CELL_M
    ys = (cy + HALF_M) - (np.arange(GRID_N) + 0.5) * CELL_M
    xx, yy = np.meshgrid(xs, ys)
    lngs, lats = TO_WGS84.transform(xx, yy)
    n = 2 ** z
    fx = (lngs + 180.0) / 360.0 * n
    fy = (1.0 - np.arcsinh(np.tan(np.radians(lats))) / math.pi) / 2.0 * n
    tx_i = np.floor(fx).astype(np.int32)
    ty_i = np.floor(fy).astype(np.int32)
    px_i = np.clip(np.floor((fx - tx_i) * 256).astype(np.int32), 0, 255)
    py_i = np.clip(np.floor((fy - ty_i) * 256).astype(np.int32), 0, 255)
    return tx_i, ty_i, px_i, py_i


# ==================== 自前軽量 Shapefile / DBF リーダー ====================
def read_dbf_records(dbf_bytes: bytes) -> List[Dict[str, str]]:
    if len(dbf_bytes) < 32:
        return []
    num_rec = struct.unpack("<I", dbf_bytes[4:8])[0]
    hdr_len = struct.unpack("<H", dbf_bytes[8:10])[0]
    rec_len = struct.unpack("<H", dbf_bytes[10:12])[0]
    fields = []
    pos = 32
    while pos < hdr_len - 1 and dbf_bytes[pos] != 0x0D:
        name = dbf_bytes[pos:pos + 11].split(b"\x00", 1)[0].decode("ascii", errors="ignore").strip()
        flen = dbf_bytes[pos + 16]
        fields.append((name, flen))
        pos += 32
    out = []
    base = hdr_len
    for i in range(num_rec):
        off = base + i * rec_len
        if off + rec_len > len(dbf_bytes):
            break
        row_b = dbf_bytes[off:off + rec_len]
        if row_b[0:1] == b"*":
            out.append({})
            continue
        rec = {}
        fpos = 1
        for fname, flen in fields:
            raw_v = row_b[fpos:fpos + flen]
            try:
                val = raw_v.decode("cp932", errors="ignore").strip()
            except Exception:
                val = raw_v.decode("utf-8", errors="ignore").strip()
            rec[fname] = val
            fpos += flen
        out.append(rec)
    return out


def iter_shp_polygons_in_bbox(
    shp_bytes: bytes,
    dbf_records: List[Dict[str, str]],
    bbox_wgs: Tuple[float, float, float, float],
    bbox_proj: Tuple[float, float, float, float],
) -> List[Tuple[Polygon, Dict[str, str]]]:
    if len(shp_bytes) < 100:
        return []
    results = []
    pos = 100
    n_bytes = len(shp_bytes)
    rec_idx = 0
    w_minx, w_miny, w_maxx, w_maxy = bbox_wgs
    p_minx, p_miny, p_maxx, p_maxy = bbox_proj

    while pos + 8 <= n_bytes:
        _rnum, clen_words = struct.unpack(">II", shp_bytes[pos:pos + 8])
        pos += 8
        clen = clen_words * 2
        end = pos + clen
        if end > n_bytes:
            break
        props = dbf_records[rec_idx] if rec_idx < len(dbf_records) else {}
        rec_idx += 1
        if clen < 44:
            pos = end
            continue
        stype = struct.unpack("<I", shp_bytes[pos:pos + 4])[0]
        if stype not in (5, 15, 25):
            pos = end
            continue
        bminx, bminy, bmaxx, bmaxy = struct.unpack("<dddd", shp_bytes[pos + 4:pos + 36])
        is_wgs = (abs(bminx) <= 180.5 and abs(bmaxx) <= 180.5 and abs(bminy) <= 90.5 and abs(bmaxy) <= 90.5)
        if is_wgs:
            if bmaxx < w_minx or bminx > w_maxx or bmaxy < w_miny or bminy > w_maxy:
                pos = end
                continue
        else:
            if bmaxx < p_minx or bminx > p_maxx or bmaxy < p_miny or bminy > p_maxy:
                pos = end
                continue

        num_parts, num_pts = struct.unpack("<II", shp_bytes[pos + 36:pos + 44])
        if num_parts <= 0 or num_pts < 4:
            pos = end
            continue
        parts_off = pos + 44
        pts_off = parts_off + 4 * num_parts
        if pts_off + 16 * num_pts > end:
            pos = end
            continue
        parts = list(struct.unpack(f"<{num_parts}I", shp_bytes[parts_off:pts_off]))
        parts.append(num_pts)
        raw_pts = struct.unpack(f"<{num_pts * 2}d", shp_bytes[pts_off:pts_off + 16 * num_pts])
        xs = raw_pts[0::2]
        ys = raw_pts[1::2]
        if is_wgs:
            pxs, pys = TO_PROJ.transform(xs, ys)
            pts_proj = list(zip(pxs, pys))
        else:
            pts_proj = list(zip(xs, ys))

        rings = []
        for pi in range(num_parts):
            r = pts_proj[parts[pi]:parts[pi + 1]]
            if len(r) >= 4:
                rings.append(r)
        if rings:
            try:
                poly = make_valid(Polygon(rings[0], rings[1:]))
                if not poly.is_empty:
                    results.append((poly, props))
            except Exception:
                pass
        pos = end
    return results


# ==================== 1. OSM ローカルPBF 1パス抽出（太陽光・駐車場を分離） ====================
class OSMMultiSubExtractor(osmium.SimpleHandler):
    def __init__(self, targets: List[Dict[str, Any]], radius_deg_lat: float = 0.028, radius_deg_lng: float = 0.034):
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
                "power_lines": [], "solar_sites": [], "substations": [],
                "existing_uses": [], "industrial_zones": [], "forests": [], "farmlands": [],
            }
            for t in targets
        }

    def _hit_targets(self, lat: float, lng: float) -> List[str]:
        if not (self.min_lat <= lat <= self.max_lat and self.min_lng <= lng <= self.max_lng):
            return []
        return [t["id"] for t in self.targets if abs(lat - t["lat"]) <= self.r_lat and abs(lng - t["lng"]) <= self.r_lng]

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

        tourism = tags.get("tourism", "")

        interesting = bool(
            hw in ALL_DRIVE_ROADS or hw in ("motorway", "motorway_link")
            or bldg or waterway in ("river", "riverbank")
            or natural in ("water", "wood")
            or landuse in (
                "forest", "farmland", "farmyard", "orchard", "reservoir", "cemetery", "basin",
                "recreation_ground", "village_green", "allotments", "garages", "industrial",
            )
            or railway == "rail" or power in ("line", "minor_line", "plant", "generator", "substation")
            or amenity in ("school", "hospital", "grave_yard", "university", "college", "kindergarten", "parking")
            or leisure in (
                "pitch", "stadium", "sports_centre", "park", "golf_course",
                "garden", "playground", "miniature_golf", "track", "nature_reserve",
            )
            or tourism in ("camp_site", "picnic_site", "theme_park")
        )
        if not interesting:
            return

        coords = [(n.location.lon, n.location.lat) for n in w.nodes if n.location.valid()]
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
            and (
                tags.get("generator:source") == "solar"
                or tags.get("plant:source") == "solar"
                or "solar" in str(tags.get("name", "")).lower()
                or "太陽光" in str(tags.get("name", ""))
                or "ソーラー" in str(tags.get("name", ""))
            )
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
            elif natural == "water" or waterway == "riverbank" or landuse in ("reservoir", "basin"):
                d["waters"].append(geom)
            if railway == "rail" and tags.get("service", "") not in ("abandoned", "disused") and not tunnel:
                d["barriers_rail"].append(geom)
                d["rails"].append(geom)
            if power in ("line", "minor_line"):
                d["power_lines"].append(geom)
            if is_solar:
                d["solar_sites"].append(geom)
            elif power == "substation":
                d["substations"].append(geom)
            elif (
                amenity in ("school", "hospital", "grave_yard", "university", "college", "kindergarten", "parking")
                or landuse in ("cemetery", "recreation_ground", "village_green", "allotments", "garages")
                or leisure in (
                    "pitch", "stadium", "sports_centre", "park", "golf_course",
                    "garden", "playground", "miniature_golf", "track", "nature_reserve",
                )
                or tourism in ("camp_site", "picnic_site", "theme_park")
            ):
                d["existing_uses"].append(geom)
            if landuse == "industrial" and is_closed:
                d["industrial_zones"].append(geom)
            if (natural == "wood" or landuse == "forest") and is_closed:
                d["forests"].append(geom)
            if landuse in ("farmland", "farmyard", "orchard") and is_closed:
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
def build_reachable_roads(sub_xy: Tuple[float, float], osm_sub: Dict[str, list]) -> Dict[str, Any]:
    river_union = unary_union([g for g in (geom_wgs84_to_proj(x) for x in osm_sub["barriers_river"]) if g]) if osm_sub["barriers_river"] else None
    rail_union = unary_union([g for g in (geom_wgs84_to_proj(x) for x in osm_sub["barriers_rail"]) if g]) if osm_sub["barriers_rail"] else None
    mw_union = unary_union([g for g in (geom_wgs84_to_proj(x[0]) for x in osm_sub["barriers_motorway"] if not x[1]) if g]) if osm_sub["barriers_motorway"] else None
    if river_union is not None:
        river_union = river_union.buffer(8.0)
    if rail_union is not None:
        rail_union = rail_union.buffer(6.0)
    if mw_union is not None:
        mw_union = mw_union.buffer(10.0)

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
            cb = 0
            if river_union is not None and seg.intersects(river_union):
                cb |= 1
            if rail_union is not None and seg.intersects(rail_union):
                cb |= 2
            if mw_union is not None and seg.intersects(mw_union):
                cb |= 4
            adj[k1].append((k2, seg_len, cb, hw, seg))
            adj[k2].append((k1, seg_len, cb, hw, seg))
            if is_std:
                node_std_flag[k1] = True
                node_std_flag[k2] = True

    if not adj:
        return {"ok": False, "all_road_geoms": all_road_geoms_proj, "edges": [], "start_dist_m": None}

    visited, best_comp = set(), set()
    for node in adj:
        if node in visited:
            continue
        comp, stack = set(), [node]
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
    std_cands = sorted((math.hypot(n[0] - sx, n[1] - sy), n) for n in best_comp if node_std_flag.get(n))
    if std_cands and std_cands[0][0] <= 350.0:
        start_dist, start_node = std_cands[0]
    else:
        any_cands = sorted((math.hypot(n[0] - sx, n[1] - sy), n) for n in best_comp)
        start_dist, start_node = any_cands[0]

    dist_all: Dict[Tuple[int, int], float] = {start_node: 0.0}
    cross_all: Dict[Tuple[int, int], int] = {start_node: 0}
    pq: List[Tuple[float, int, Tuple[int, int]]] = [(0.0, 0, start_node)]
    while pq:
        d, cb, u = heapq.heappop(pq)
        if d > dist_all.get(u, 1e18) or d > MAX_ROAD_DIST_M:
            continue
        for v, w, ecb, _, _ in adj[u]:
            nd = d + w
            if nd <= MAX_ROAD_DIST_M and nd < dist_all.get(v, 1e18):
                dist_all[v] = nd
                cross_all[v] = cb | ecb
                heapq.heappush(pq, (nd, cb | ecb, v))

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

    reachable_edges, seen_e = [], set()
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
            reachable_edges.append({
                "seg": seg, "hw": hw, "is_std": hw in STANDARD_ROADS,
                "dist_m": edge_dist, "clean_dist_m": clean_dist,
                "cross_bits": 0 if clean_ok else (cross_all[u] | cross_all[v] | ecb),
            })

    return {"ok": True, "start_dist_m": round(start_dist, 1), "all_road_geoms": all_road_geoms_proj, "edges": reachable_edges}


# ==================== 3. 不動産情報ライブラリAPI (都市計画/用途地域/地区計画) ====================
def fetch_mlit_layer(
    session: requests.Session, api_key: str, code: str, tiles: List[Tuple[int, int]], z: int,
) -> Tuple[List[Dict[str, Any]], bool]:
    if not api_key:
        return [], True
    cache_sub = CACHE_DIR / "mlit" / code / str(z)
    cache_sub.mkdir(parents=True, exist_ok=True)
    features, seen_keys, any_failed = [], set(), False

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
                    if resp.status_code in (204, 404):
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
            time.sleep(0.12)
            if not ok:
                any_failed = True
                continue

        for ft in (payload.get("features") or []):
            props = ft.get("properties") or {}
            if not ft.get("geometry"):
                continue
            fid = ft.get("id") or props.get("_id") or props.get("id")
            if fid is not None:
                if fid in seen_keys:
                    continue
                seen_keys.add(fid)
            features.append(ft)

    return features, any_failed


def classify_xkt001_control_with_tsukuba(features: List[Dict[str, Any]]) -> Tuple[List[Any], List[Any]]:
    """市街化調整区域を (通常HARD除外ポリゴン, つくば市DC特例対象ポリゴン) に分離"""
    hard_polys, tsukuba_polys = [], []
    for ft in features:
        p = ft.get("properties") or {}
        kid = str(p.get("kubun_id") or p.get("A09_001") or "").strip()
        lbl = str(p.get("layer") or p.get("kubun_name") or p.get("area_classification_ja") or "").strip()
        if kid == "23" or ("調整区域" in lbl):
            city_code = str(p.get("city_code") or "").strip()
            city_name = str(p.get("city_name") or "").strip()
            joined = " / ".join(str(v or "") for v in p.values())
            is_tsukuba = (
                city_code == "08220"
                or city_name == "つくば市"
                or ("つくば市" in joined and "つくばみらい市" not in joined)
            )
            try:
                g = geom_wgs84_to_proj(shape(ft["geometry"]))
                if g is not None and not g.is_empty:
                    vg = make_valid(g)
                    if is_tsukuba:
                        tsukuba_polys.append(vg)
                    else:
                        hard_polys.append(vg)
            except Exception:
                pass
    return hard_polys, tsukuba_polys


def classify_xkt001_control_polys(features: List[Dict[str, Any]]) -> List[Any]:
    hard_p, _ = classify_xkt001_control_with_tsukuba(features)
    return hard_p


def classify_xkt002_res_polys(features: List[Dict[str, Any]]) -> List[Any]:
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


def classify_xkt002_ind_polys(features: List[Dict[str, Any]]) -> List[Any]:
    polys = []
    for ft in features:
        p = ft.get("properties") or {}
        nm = str(p.get("use_area_ja") or p.get("A29_005") or p.get("youto_name") or "").strip()
        if "工業" in nm:
            try:
                g = geom_wgs84_to_proj(shape(ft["geometry"]))
                if g is not None and not g.is_empty:
                    polys.append(make_valid(g))
            except Exception:
                pass
    return polys


def features_to_proj_geoms(features: List[Dict[str, Any]]) -> Tuple[List[Any], List[Any]]:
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


# ==================== 4. 国土地理院「重ねるハザードマップ」公式タイル (z=15) ====================
def fetch_gsi_hazard_masks(
    session: requests.Session,
    tx_i: np.ndarray,
    ty_i: np.ndarray,
    px_i: np.ndarray,
    py_i: np.ndarray,
    min_lng: float,
    min_lat: float,
    max_lng: float,
    max_lat: float,
) -> Tuple[Dict[str, np.ndarray], bool]:
    cache_dir = CACHE_DIR / "gsi_hazard_z15"
    cache_dir.mkdir(parents=True, exist_ok=True)
    tiles = tile_range_for_bbox(min_lng, min_lat, max_lng, max_lat, z=15, pad=0)

    masks = {
        "flood": np.zeros((GRID_N, GRID_N), dtype=bool),
        "hightide": np.zeros((GRID_N, GRID_N), dtype=bool),
        "tsunami": np.zeros((GRID_N, GRID_N), dtype=bool),
        "landslide": np.zeros((GRID_N, GRID_N), dtype=bool),
    }
    any_failed = False

    for lyr_key, url_tpl in GSI_HAZARD_TILES.items():
        dst_key = "landslide" if lyr_key.startswith("ls_") else lyr_key
        for tx, ty in tiles:
            cf = cache_dir / f"{lyr_key}_{tx}_{ty}.png"
            nf = cache_dir / f"{lyr_key}_{tx}_{ty}.404"
            if nf.exists():
                continue
            raw_bytes = cf.read_bytes() if cf.exists() else None
            if raw_bytes is None:
                ok = False
                for attempt in range(2):
                    try:
                        r = session.get(url_tpl.format(x=tx, y=ty), headers=HTTP_HEADERS, timeout=12)
                        if r.status_code == 200 and r.content:
                            raw_bytes = r.content
                            cf.write_bytes(raw_bytes)
                            ok = True
                            break
                        if r.status_code == 404:
                            nf.write_text("404", encoding="utf-8")
                            ok = True
                            break
                        if r.status_code in (429, 500, 502, 503, 504):
                            time.sleep(0.5 * (attempt + 1))
                            continue
                        break
                    except Exception:
                        time.sleep(0.4)
                if not ok:
                    any_failed = True
                    continue
            if raw_bytes:
                try:
                    alpha = np.array(Image.open(io.BytesIO(raw_bytes)).convert("RGBA"))[:, :, 3]
                    m = (tx_i == tx) & (ty_i == ty)
                    if m.any():
                        masks[dst_key][m] |= (alpha[py_i[m], px_i[m]] >= 40)
                except Exception:
                    any_failed = True

    return masks, any_failed


# ==================== 5. 地理院 最適化ベクトルタイル (optimal_bvmap-v1.pmtiles) ====================
def fetch_bvmap_layers(
    session: requests.Session, min_lng: float, min_lat: float, max_lng: float, max_lat: float,
) -> Dict[str, Any]:
    res = {"blda": [], "pwr": [], "wa": [], "cliff": [], "rdcl": [], "rdedg": [], "failed": False, "tile_count": 0, "zoom": 16}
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
            r = session.get(BVMAP_PMTILES_URL, headers={**HTTP_HEADERS, "Range": f"bytes={offset}-{offset + length - 1}"}, timeout=20)
            if r.status_code not in (200, 206):
                raise RuntimeError(f"HTTP {r.status_code}")
            return r.content
        reader = PMTilesReader(_get_bytes)
        return reader

    def _mvt_xy_to_proj(x: float, y: float, tx: int, ty: int, z: int, ext: float) -> Tuple[float, float]:
        n = 2 ** z
        lng = (tx + (x / ext)) / n * 360.0 - 180.0
        y_frac = 1.0 - (y / ext)
        lat = math.degrees(math.atan(math.sinh(math.pi * (1.0 - 2.0 * (ty + y_frac) / n))))
        return TO_PROJ.transform(lng, lat)

    def _decode_geom(geom_dict: Dict[str, Any], tx: int, ty: int, z: int, ext: float) -> Optional[Any]:
        gt, coords = geom_dict.get("type"), geom_dict.get("coordinates")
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
                data = _ensure_reader().get(16, tx, ty)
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
        for lname, out_key in (("BldA", "blda"), ("PwrTrnsmL", "pwr"), ("WA", "wa"), ("TpgphLine", "cliff"), ("RdEdg", "rdedg")):
            lyr = decoded.get(lname)
            if not lyr:
                continue
            ext = float(lyr.get("extent", 4096))
            for ft in lyr.get("features") or []:
                g = _decode_geom(ft.get("geometry") or {}, tx, ty, 16, ext)
                if g is not None and not g.is_empty:
                    res[out_key].append(g)

        rdcl_lyr = decoded.get("RdCL")
        if rdcl_lyr:
            ext = float(rdcl_lyr.get("extent", 4096))
            for ft in rdcl_lyr.get("features") or []:
                p = ft.get("properties") or {}
                # vt_code=2711(庭園路・構内通路)やトンネル・高速本線を除く一般公道中心線
                if int(p.get("vt_code") or 0) == 2711 or int(p.get("vt_motorway") or 0) == 1:
                    continue
                rnk = str(p.get("vt_rnkwidth") or "").strip()
                if rnk in ("3m-5.5m未満", "5.5m-13m未満", "13m-19.5m未満", "19.5m以上"):
                    g = _decode_geom(ft.get("geometry") or {}, tx, ty, 16, ext)
                    if g is not None and not g.is_empty:
                        res["rdcl"].append((g, rnk))

    if fail_cnt > 0 and res["tile_count"] == 0:
        res["failed"] = True
    return res


# ==================== 6. 国土地理院 標高DEM ====================
def fetch_dem_grid(
    session: requests.Session,
    tx_i: np.ndarray,
    ty_i: np.ndarray,
    px_i: np.ndarray,
    py_i: np.ndarray,
    min_lng: float,
    min_lat: float,
    max_lng: float,
    max_lat: float,
) -> Tuple[np.ndarray, np.ndarray, str, bool]:
    cache_dir = CACHE_DIR / "gsi_dem_z15"
    cache_dir.mkdir(parents=True, exist_ok=True)
    tiles = tile_range_for_bbox(min_lng, min_lat, max_lng, max_lat, z=15, pad=0)
    tile_imgs: Dict[Tuple[int, int], np.ndarray] = {}
    used_sources, missing = set(), False

    for tx, ty in tiles:
        arr = None
        for src_name, url_tpl in GSI_DEM_URLS:
            cf = cache_dir / f"{src_name}_{tx}_{ty}.png"
            nf = cache_dir / f"{src_name}_{tx}_{ty}.404"
            if nf.exists():
                continue
            img_bytes = cf.read_bytes() if cf.exists() else None
            if img_bytes is None:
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

    elev_grid = np.full((GRID_N, GRID_N), np.nan, dtype=np.float32)
    for (tx, ty), arr in tile_imgs.items():
        m = (tx_i == tx) & (ty_i == ty)
        if m.any():
            elev_grid[m] = arr[py_i[m], px_i[m]]

    if float(np.isnan(elev_grid).mean()) > 0.05:
        missing = True
    valid_vals = elev_grid[np.isfinite(elev_grid)]
    fill_v = float(np.median(valid_vals)) if len(valid_vals) else 0.0
    elev_filled = np.where(np.isfinite(elev_grid), elev_grid, fill_v)
    elev_smooth = uniform_filter(elev_filled, size=3, mode="nearest")
    gy, gx = np.gradient(elev_smooth, CELL_M)
    slope_deg = np.degrees(np.arctan(np.hypot(gx, gy))).astype(np.float32)
    return elev_grid, slope_deg, ("+".join(sorted(used_sources)) if used_sources else "none"), missing


# ==================== 7. Phase 2.1 新規: 農研機構(NARO) FlatGeobuf 筆ポリゴンBBOX部分取得 ====================
_NARO_FGB_URL_CACHE: Dict[str, List[str]] = {}


def _discover_naro_fgb_urls(session: requests.Session, pref_code: str) -> List[str]:
    if pref_code in _NARO_FGB_URL_CACHE:
        return _NARO_FGB_URL_CACHE[pref_code]

    found: List[str] = []
    seen = set()

    def _add(u: str) -> None:
        if u and u not in seen:
            seen.add(u)
            found.append(u)

    # 1) 最優先ミラー: 農水省2024年度筆ポリゴン FlatGeobuf (GitHub Releases / 47都道府県 / HTTP Range対応)
    _add(f"https://github.com/shinyanakashima/MAFF-fude-fgb/releases/download/v2024-FGB-01/fude_2024_{pref_code}.fgb")

    # 2) 予備ミラー: 農研機構(NARO)公開サイト（403遮断時は自動スキップ）
    fgb_pat = re.compile(r'["\']([^"\'<>\s]+\.fgb)["\']', re.I)
    pref_page = urljoin(NARO_FUDE_BASE, f"fude_2022_{pref_code}.html")
    for page_url in (pref_page, NARO_FUDE_BASE):
        try:
            r = session.get(page_url, headers=HTTP_HEADERS, timeout=10)
            if r.status_code != 200:
                continue
            html = r.content.decode("utf-8", errors="ignore")
            for m in fgb_pat.finditer(html):
                raw_href = m.group(1).strip()
                if f"_{pref_code}" in raw_href or f"/{pref_code}" in raw_href:
                    _add(urljoin(page_url, raw_href))
            for m in fgb_pat.finditer(html):
                raw_href = m.group(1).strip()
                low = raw_href.lower()
                if "all" in low or "japan" in low or "zenkoku" in low:
                    _add(urljoin(page_url, raw_href))
        except Exception as e:
            log(f"  [WARN] NARO筆ポリゴンページ解析スキップ ({page_url}): {e}")

    for cand in (
        f"fude_2022_{pref_code}.fgb",
        f"fgb/fude_2022_{pref_code}.fgb",
        f"{pref_code}.fgb",
        "fude_2022_all.fgb",
    ):
        _add(urljoin(NARO_FUDE_BASE, cand))

    _NARO_FGB_URL_CACHE[pref_code] = found
    return found


def fetch_fude_polys_naro_fgb(
    session: requests.Session,
    sub_id: str,
    pref_name: str,
    bbox_wgs: Tuple[float, float, float, float],
    bbox_proj: Tuple[float, float, float, float],
) -> Tuple[List[Any], List[Any], str, bool]:
    pref_code = PREF_TO_CODE.get(pref_name)
    if not pref_code:
        return [], [], "no_pref_code", True

    sub_cache_dir = CACHE_DIR / "fude_sub_v21"
    sub_cache_dir.mkdir(parents=True, exist_ok=True)
    sub_cache_file = sub_cache_dir / f"{sub_id}_r{int(HALF_M)}.json"

    if sub_cache_file.exists():
        try:
            cached = json.loads(sub_cache_file.read_text(encoding="utf-8"))
            if cached.get("ok"):
                ta_p = [make_valid(shape(g)) for g in (cached.get("ta") or [])]
                ha_p = [make_valid(shape(g)) for g in (cached.get("hatake") or [])]
                return ta_p, ha_p, str(cached.get("source") or "cache"), False
        except Exception:
            pass

    if not HAS_PYOGRIO:
        log("  [WARN] pyogrio が未インストールのため NARO FlatGeobuf 部分読みを実行できません")
        return [], [], "no_pyogrio", True

    p_box = box(*bbox_proj)
    cand_urls = _discover_naro_fgb_urls(session, pref_code)
    log(f"  [FUDE] NARO FlatGeobuf 候補URL ({pref_name}/{pref_code}): {cand_urls[:3]}")

    os.environ.setdefault("GDAL_HTTP_TIMEOUT", "45")
    os.environ.setdefault("GDAL_HTTP_MAX_RETRY", "3")
    os.environ.setdefault("GDAL_HTTP_RETRY_DELAY", "2")
    os.environ.setdefault("GDAL_HTTP_MERGE_CONSECUTIVE_RANGES", "YES")
    os.environ.setdefault("CPL_VSIL_CURL_ALLOWED_EXTENSIONS", ".tif,.tiff,.fgb,.geojson,.json,.zip,.shp")

    for url in cand_urls:
        head_ok = False
        final_url = url
        for attempt in range(2):
            try:
                hr = session.get(url, headers={**HTTP_HEADERS, "Range": "bytes=0-31"}, timeout=15, allow_redirects=True)
                if hr.status_code in (200, 206):
                    head_ok = True
                    final_url = url
                    break
                if hr.status_code in (403, 404):
                    break
            except Exception:
                pass
            time.sleep(0.5 * (attempt + 1))
        if not head_ok:
            continue

        vsicurl_path = f"/vsicurl/{final_url}"
        try:
            t_fgb = time.time()
            meta, _fids, geom_arr, field_arrays = pyogrio.raw.read(
                vsicurl_path,
                bbox=bbox_wgs,
            )
            raw_fields = meta.get("fields")
            field_names = list(raw_fields) if raw_fields is not None else []
            lt_idx = None
            for fi, fn in enumerate(field_names):
                fn_low = str(fn).lower()
                if fn_low in ("land_type", "landtype", "耕地の種類"):
                    lt_idx = fi
                    break
            lt_col = field_arrays[lt_idx] if (lt_idx is not None and lt_idx < len(field_arrays)) else None

            ta_polys: List[Any] = []
            hata_polys: List[Any] = []
            ta_geojson: List[Dict[str, Any]] = []
            hata_geojson: List[Dict[str, Any]] = []

            if geom_arr is not None and len(geom_arr) > 0:
                for gi, wkb in enumerate(geom_arr):
                    if wkb is None:
                        continue
                    try:
                        g_raw = from_wkb(bytes(wkb))
                        if g_raw is None or g_raw.is_empty:
                            continue
                        bx0, by0, bx1, by1 = g_raw.bounds
                        is_wgs = (abs(bx0) <= 180.5 and abs(bx1) <= 180.5 and abs(by0) <= 90.5 and abs(by1) <= 90.5)
                        g_proj = geom_wgs84_to_proj(g_raw) if is_wgs else g_raw
                        if g_proj is None or g_proj.is_empty:
                            continue
                        g_proj = make_valid(g_proj)
                        if not g_proj.intersects(p_box):
                            continue
                        lt_val = str(lt_col[gi]).strip() if lt_col is not None else ""
                        if lt_val in ("100", "100.0", "田"):
                            ta_polys.append(g_proj)
                            ta_geojson.append(g_proj.__geo_interface__)
                        else:
                            hata_polys.append(g_proj)
                            hata_geojson.append(g_proj.__geo_interface__)
                    except Exception:
                        continue

            src_tag = f"maff_fgb:{url.split('/')[-1]}" if "MAFF-fude-fgb" in url else f"naro_fgb:{url.split('/')[-1]}"
            log(
                f"  [FUDE] NARO FlatGeobuf BBOX取得成功 ({time.time() - t_fgb:.1f}秒): "
                f"田={len(ta_polys)}筆 / 畑={len(hata_polys)}筆 ({src_tag})"
            )
            try:
                sub_cache_file.write_text(
                    json.dumps({"ok": True, "source": src_tag, "ta": ta_geojson, "hatake": hata_geojson}, ensure_ascii=False, separators=(",", ":")),
                    encoding="utf-8",
                )
            except Exception:
                pass
            return ta_polys, hata_polys, src_tag, False
        except Exception as e:
            log(f"  [WARN] FlatGeobuf読込失敗 ({url}): {e}")
            continue

    return [], [], "naro_fgb_failed", True


# ==================== 8. 国土数値情報 A12 (農用地区域=青地) 自動取得 ====================
def _parse_a12_gml_aochi(xml_bytes: bytes, bbox_wgs: Tuple[float, float, float, float]) -> List[Any]:
    w_minx, w_miny, w_maxx, w_maxy = bbox_wgs
    polys = []
    try:
        root = ET.fromstring(xml_bytes)
    except Exception:
        return polys

    surf_map: Dict[str, List[List[Tuple[float, float]]]] = {}
    for elem in root.iter():
        tag = elem.tag.split("}")[-1]
        if tag in ("Surface", "Polygon"):
            gid = elem.attrib.get("{http://www.opengis.net/gml/3.2}id") or elem.attrib.get("id")
            if not gid:
                continue
            rings = []
            for pl in elem.iter():
                if pl.tag.split("}")[-1] == "posList" and pl.text:
                    nums = [float(v) for v in pl.text.strip().split()]
                    if len(nums) >= 8:
                        lats, lngs = nums[0::2], nums[1::2]
                        if max(lngs) < w_minx or min(lngs) > w_maxx or max(lats) < w_miny or min(lats) > w_maxy:
                            continue
                        pxs, pys = TO_PROJ.transform(lngs, lats)
                        rings.append(list(zip(pxs, pys)))
            if rings:
                surf_map[gid] = rings

    all_feat_polys, aochi_polys = [], []
    for elem in root.iter():
        tag = elem.tag.split("}")[-1]
        if "Agricultural" not in tag and "A12" not in tag:
            continue
        href = None
        is_aochi = False
        for ch in elem:
            ctag = ch.tag.split("}")[-1]
            txt = (ch.text or "").strip()
            for ak, av in ch.attrib.items():
                if ak.endswith("href") and av.startswith("#"):
                    href = av[1:]
            if ("layer" in ctag.lower() or "area" in ctag.lower() or "code" in ctag.lower() or "a12" in ctag.lower()):
                if txt in ("2", "6", "06", "農用地区域") or "農用地" in txt:
                    is_aochi = True
        if href and href in surf_map:
            rings = surf_map[href]
            try:
                p = make_valid(Polygon(rings[0], rings[1:]))
                if not p.is_empty:
                    all_feat_polys.append(p)
                    if is_aochi:
                        aochi_polys.append(p)
            except Exception:
                pass

    return aochi_polys if aochi_polys else all_feat_polys


def fetch_ksj_a12_aochi(
    session: requests.Session,
    pref_name: str,
    bbox_wgs: Tuple[float, float, float, float],
    bbox_proj: Tuple[float, float, float, float],
) -> Tuple[List[Any], bool]:
    pref_code = PREF_TO_CODE.get(pref_name)
    if not pref_code:
        return [], True
    adir = CACHE_DIR / "ksj_a12"
    adir.mkdir(parents=True, exist_ok=True)
    zpath = adir / f"A12_{pref_code}.zip"

    if not zpath.exists() or zpath.stat().st_size < 1000:
        cand_urls = [
            f"https://nlftp.mlit.go.jp/ksj/gml/data/A12/A12-15/A12-15_{pref_code}_GML.zip",
            f"https://nlftp.mlit.go.jp/ksj/gml/data/A12/A12-06/A12-06_{pref_code}_GML.zip",
        ]
        ok = False
        for u in cand_urls:
            try:
                r = session.get(u, headers=HTTP_HEADERS, timeout=45)
                if r.status_code == 200 and len(r.content) > 1000:
                    zpath.write_bytes(r.content)
                    log(f"  [A12] 国土数値情報 A12取得完了 ({pref_name}): {u}")
                    ok = True
                    break
            except Exception:
                continue
        if not ok:
            return [], True

    p_box = box(*bbox_proj)
    aochi_polys: List[Any] = []
    try:
        with zipfile.ZipFile(zpath, "r") as zf:
            names = zf.namelist()
            shp_files = [nm for nm in names if nm.lower().endswith(".shp")]
            if shp_files:
                per_shp: List[Tuple[str, List[Tuple[Polygon, Dict[str, str]]]]] = []
                for sn in shp_files:
                    dn = sn[:-4] + ".dbf"
                    drecs = read_dbf_records(zf.read(dn)) if dn in names else []
                    recs = iter_shp_polygons_in_bbox(zf.read(sn), drecs, bbox_wgs, bbox_proj)
                    per_shp.append((sn, recs))

                attr_hits = []
                for sn, recs in per_shp:
                    sn_is_aochi = ("_2" in sn or "nouyouchi" in sn.lower() or "農用地" in sn)
                    for poly, props in recs:
                        if not poly.intersects(p_box):
                            continue
                        vals = [str(v).strip() for v in props.values()]
                        code_val = str(props.get("A12_007") or props.get("A12_006") or props.get("LAYER_NO") or "").strip()
                        if sn_is_aochi or code_val in ("2", "6", "06") or any("農用地" in v for v in vals):
                            attr_hits.append(poly)
                if attr_hits:
                    aochi_polys = attr_hits
                elif len(per_shp) >= 2:
                    non_empty = [(sum(p.area for p, _ in r), [p for p, _ in r if p.intersects(p_box)]) for _, r in per_shp if r]
                    if non_empty:
                        non_empty.sort(key=lambda x: x[0])
                        aochi_polys = non_empty[0][1]
                elif per_shp:
                    aochi_polys = [p for p, _ in per_shp[0][1] if p.intersects(p_box)]
            else:
                for nm in names:
                    if nm.lower().endswith(".xml") and "ks-meta" not in nm.lower():
                        aochi_polys.extend(_parse_a12_gml_aochi(zf.read(nm), bbox_wgs))
        return aochi_polys, False
    except Exception as e:
        log(f"  [WARN] A12展開失敗: {e}")
        return [], True


# ==================== 9. Sentinel-2 L2A 冬期NDVI (Element 84 STAC) ====================
def fetch_sentinel2_winter_ndvi(
    session: requests.Session,
    cx: float,
    cy: float,
    min_lng: float,
    min_lat: float,
    max_lng: float,
    max_lat: float,
    transform: Any,
    sub_id: str,
) -> Tuple[Optional[np.ndarray], str, bool]:
    ndvi_dir = CACHE_DIR / "s2_ndvi"
    ndvi_dir.mkdir(parents=True, exist_ok=True)
    cache_npy = ndvi_dir / f"{sub_id}_{GRID_N}.npy"
    cache_meta = ndvi_dir / f"{sub_id}_{GRID_N}.txt"
    if cache_npy.exists() and cache_meta.exists():
        try:
            arr = np.load(cache_npy)
            if arr.shape == (GRID_N, GRID_N):
                return arr, cache_meta.read_text(encoding="utf-8").strip(), False
        except Exception:
            pass

    now_y = datetime.now(JST).year
    date_windows = [
        f"{now_y - 1}-12-01T00:00:00Z/{now_y}-03-15T23:59:59Z",
        f"{now_y - 2}-12-01T00:00:00Z/{now_y - 1}-03-15T23:59:59Z",
    ]
    bbox = [round(min_lng, 5), round(min_lat, 5), round(max_lng, 5), round(max_lat, 5)]

    cand_items = []
    seen_ids = set()
    for dw in date_windows:
        for max_cloud in (15, 35):
            try:
                body = {
                    "collections": ["sentinel-2-l2a"],
                    "bbox": bbox,
                    "datetime": dw,
                    "limit": 10,
                    "query": {"eo:cloud_cover": {"lt": max_cloud}},
                }
                r = session.post(STAC_SEARCH_URL, json=body, headers=HTTP_HEADERS, timeout=20)
                if r.status_code != 200:
                    continue
                feats = r.json().get("features") or []
                feats.sort(key=lambda f: float((f.get("properties") or {}).get("eo:cloud_cover", 99.0)))
                for f in feats:
                    fid = f.get("id") or str(id(f))
                    if fid not in seen_ids:
                        seen_ids.add(fid)
                        cand_items.append(f)
                if len(cand_items) >= 5:
                    break
            except Exception:
                continue
        if len(cand_items) >= 5:
            break

    if not cand_items:
        return None, "none", True

    def _read_band_to_grid(href: str) -> np.ndarray:
        with rasterio.open(href) as src:
            tf_to_src = Transformer.from_crs("EPSG:6677", src.crs, always_xy=True)
            xs_c = [cx - HALF_M - 100, cx + HALF_M + 100]
            ys_c = [cy - HALF_M - 100, cy + HALF_M + 100]
            sx0, sy0 = tf_to_src.transform(xs_c[0], ys_c[0])
            sx1, sy1 = tf_to_src.transform(xs_c[1], ys_c[1])
            win = from_bounds(min(sx0, sx1), min(sy0, sy1), max(sx0, sx1), max(sy0, sy1), src.transform)
            win = win.round_offsets().round_lengths()
            raw_b = src.read(1, window=win, boundless=True, fill_value=0).astype(np.float32)
            win_tf = src.window_transform(win)
            dst = np.zeros((GRID_N, GRID_N), dtype=np.float32)
            reproject(
                source=raw_b, destination=dst,
                src_transform=win_tf, src_crs=src.crs,
                dst_transform=transform, dst_crs="EPSG:6677",
                resampling=Resampling.bilinear,
            )
            return dst

    last_err = "no_assets"
    for item in cand_items[:5]:
        assets = item.get("assets") or {}
        red_href = (assets.get("red") or {}).get("href")
        nir_href = (assets.get("nir") or {}).get("href")
        dt_str = str((item.get("properties") or {}).get("datetime", ""))[:10]
        if not red_href or not nir_href:
            continue
        try:
            red = _read_band_to_grid(red_href)
            nir = _read_band_to_grid(nir_href)
            denom = nir + red
            ndvi = np.where(denom > 1.0, (nir - red) / np.maximum(denom, 1.0), np.nan).astype(np.float32)
            if np.isnan(ndvi).mean() > 0.30:
                last_err = "invalid_ndvi"
                continue
            np.save(cache_npy, ndvi)
            cache_meta.write_text(dt_str, encoding="utf-8")
            return ndvi, dt_str, False
        except Exception as e:
            log(f"  [WARN] Sentinel-2 COG読込失敗({dt_str}): {e}")
            last_err = "read_err"
            continue
    return None, last_err, True


# ==================== 10. 回転矩形テンプレート（DC配置枠） ====================
def build_rotated_rect_kernel(w_m: float, h_m: float, angle_deg: float) -> Tuple[np.ndarray, List[Tuple[float, float]]]:
    rad = math.radians(angle_deg)
    ca, sa = math.cos(rad), math.sin(rad)
    hw, hh = w_m / 2.0, h_m / 2.0
    corners = [(-hw, -hh), (hw, -hh), (hw, hh), (-hw, hh)]
    rot_corners = [(x * ca - y * sa, x * sa + y * ca) for x, y in corners]
    rad_px = max(int(math.ceil(max(abs(c[0]) for c in rot_corners) / CELL_M)), int(math.ceil(max(abs(c[1]) for c in rot_corners) / CELL_M)), 1)
    yy, xx = np.mgrid[-rad_px:rad_px + 1, -rad_px:rad_px + 1]
    xm, ym = xx * CELL_M, -yy * CELL_M
    rx = xm * ca + ym * sa
    ry = -xm * sa + ym * ca
    return ((np.abs(rx) <= hw) & (np.abs(ry) <= hh)).astype(np.float32), rot_corners


DC_TEMPLATES = [
    ("A", "30x50m(1500㎡)", 30.0, 50.0),
    ("A", "25x60m(1500㎡)", 25.0, 60.0),
    ("A", "35x45m(1575㎡)", 35.0, 45.0),
    ("A", "40x40m(1600㎡)", 40.0, 40.0),
    ("B", "25x55m(1375㎡)", 25.0, 55.0),
    ("B", "30x45m(1350㎡)", 30.0, 45.0),
    ("B", "35x40m(1400㎡)", 35.0, 40.0),
    ("C", "20x50m(1000㎡・変形地)", 20.0, 50.0),
    ("C", "25x40m(1000㎡・変形地)", 25.0, 40.0),
    ("C", "30x35m(1050㎡・変形地)", 30.0, 35.0),
    ("C", "22x45m(990㎡・変形くさび地)", 22.0, 45.0),
]
DC_ANGLES = [0, 15, 30, 45, 60, 75, 90, 105, 120, 135, 150, 165]


def find_best_dc_footprint(
    comp_mask: np.ndarray,
    road_dist_px: np.ndarray,
    slope_deg: np.ndarray,
    elev_grid: np.ndarray,
    cx: float,
    cy: float,
    hazard_mask: Optional[np.ndarray] = None,
) -> Optional[Dict[str, Any]]:
    ys, xs = np.where(comp_mask)
    if len(ys) == 0:
        return None
    pad = 10
    r0, r1 = max(0, int(ys.min()) - pad), min(GRID_N, int(ys.max()) + pad + 1)
    c0, c1 = max(0, int(xs.min()) - pad), min(GRID_N, int(xs.max()) + pad + 1)
    sub_ok = comp_mask[r0:r1, c0:c1].astype(np.float32)
    sub_rd = road_dist_px[r0:r1, c0:c1]
    sub_sl = slope_deg[r0:r1, c0:c1]
    sub_haz = hazard_mask[r0:r1, c0:c1].astype(np.float32) if hazard_mask is not None else None

    best = None
    for target_grade in ("A", "B", "C"):
        min_cov = 0.90 if target_grade in ("A", "B") else 0.82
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
                valid_pos = (cov >= min_cov) & (sub_ok > 0)
                if sub_haz is not None:
                    # 配置枠(黄破線)がハザード(洪水・高潮・津波・土砂)に1ピクセルでも重なる配置は厳格禁止
                    haz_sum = convolve(sub_haz, kern, mode="constant", cval=1.0)
                    valid_pos = valid_pos & (haz_sum <= 1e-4)
                hits = np.where(valid_pos)
                if len(hits[0]) == 0:
                    continue
                rd_vals, sl_vals, cov_vals = sub_rd[hits], sub_sl[hits], cov[hits]
                cost = rd_vals * 2.5 + sl_vals * 1.5 - cov_vals * 20.0
                bi = int(np.argmin(cost))
                rr, cc = int(hits[0][bi]) + r0, int(hits[1][bi]) + c0
                cand_cost = float(cost[bi])
                if best is None or cand_cost < best["cost"]:
                    kr = kern.shape[0] // 2
                    rr0, rr1 = max(0, rr - kr), min(GRID_N, rr + kr + 1)
                    cc0, cc1 = max(0, cc - kr), min(GRID_N, cc + kr + 1)
                    k_slice = kern[(rr0 - (rr - kr)):(rr1 - (rr - kr)), (cc0 - (cc - kr)):(cc1 - (cc - kr))] > 0
                    sl_patch = slope_deg[rr0:rr1, cc0:cc1][k_slice]
                    el_patch = elev_grid[rr0:rr1, cc0:cc1][k_slice]
                    el_valid = el_patch[np.isfinite(el_patch)]
                    fp_cx = (cx - HALF_M) + (cc + 0.5) * CELL_M
                    fp_cy = (cy + HALF_M) - (rr + 0.5) * CELL_M
                    best = {
                        "cost": cand_cost, "grade": grade, "label": lbl, "angle": ang,
                        "coveragePct": round(float(cov_vals[bi]) * 100.0, 1),
                        "roadDistM": round(float(rd_vals[bi]) * CELL_M, 1),
                        "slopeMedianDeg": round(float(np.median(sl_patch)), 1) if len(sl_patch) else None,
                        "slopeP90Deg": round(float(np.percentile(sl_patch, 90)), 1) if len(sl_patch) else None,
                        "slopeOver5Pct": round(float((sl_patch > 5.0).mean()) * 100.0, 1) if len(sl_patch) else None,
                        "elevDiffM": round(float(el_valid.max() - el_valid.min()), 1) if len(el_valid) >= 2 else None,
                        "poly_proj": Polygon([(fp_cx + dx, fp_cy + dy) for dx, dy in rot_corners]),
                    }
        if best is not None:
            break
    return best


# ==================== 11. 領域抽出ヘルパー（Phase 2.2: 大型施設舗装帯・準接道救済・除外理由PNG） ====================
def build_exclude_reason_png(
    hard_mask: np.ndarray,
    circle_mask: np.ndarray,
    kept_zone_mask: np.ndarray,
    min_x: float,
    max_y: float,
    min_lng: float,
    min_lat: float,
    max_lng: float,
    max_lat: float,
    out_path: Path,
) -> Dict[str, Any]:
    """WGS84正方グリッドへ再投影した除外理由カラー透過PNGを生成（Leaflet L.imageOverlayで完全一致）"""
    h_px, w_px = GRID_N, GRID_N
    lngs = np.linspace(min_lng, max_lng, w_px)
    lats = np.linspace(max_lat, min_lat, h_px)  # 上=北, 下=南
    lg, la = np.meshgrid(lngs, lats)
    px, py = TO_PROJ.transform(lg, la)
    cc = np.floor((px - min_x) / CELL_M).astype(np.int32)
    rr = np.floor((max_y - py) / CELL_M).astype(np.int32)
    in_b = (rr >= 0) & (rr < GRID_N) & (cc >= 0) & (cc < GRID_N)

    rr_c = np.clip(rr, 0, GRID_N - 1)
    cc_c = np.clip(cc, 0, GRID_N - 1)
    hm = np.where(in_b, hard_mask[rr_c, cc_c], H_OUTSIDE_R1500)
    cm = in_b & circle_mask[rr_c, cc_c]
    km = in_b & kept_zone_mask[rr_c, cc_c]

    rgba = np.zeros((h_px, w_px, 4), dtype=np.uint8)
    show = cm & (~km)

    # 優先順位（下から上へ上書き: 上位ほど視覚優先度が高い）
    m_other = show & (hm == 0)
    rgba[m_other] = (14, 165, 233, 105)  # 水色: 接道外 / 面積・幅・DC枠不足

    m_infra = show & ((hm & (H_BUILDING | H_EXISTING_USE | H_ROAD_RAIL | H_WATER | H_POWER_LINE)) > 0)
    rgba[m_infra] = (71, 85, 105, 160)   # 灰: 建物・既存施設・道路・水域・送電線

    m_forest = show & ((hm & H_FOREST_HARD) > 0)
    rgba[m_forest] = (21, 128, 61, 150)  # 濃緑: 樹林・雑木林(NDVI)

    m_slope = show & ((hm & H_STEEP_SLOPE) > 0)
    rgba[m_slope] = (147, 51, 234, 150)  # 紫: 急斜面・崖

    m_aochi = show & ((hm & H_AOCHI_FARM) > 0)
    rgba[m_aochi] = (217, 119, 6, 155)   # 橙茶: 青地農地

    m_haz = show & ((hm & (H_FLOOD | H_STORM_SURGE | H_TSUNAMI | H_LANDSLIDE)) > 0)
    rgba[m_haz] = (239, 68, 68, 165)     # 赤: ハザード(洪水/高潮/津波/土砂)

    m_plan = show & ((hm & (H_CONTROL_AREA | H_RES_ZONING)) > 0)
    rgba[m_plan] = (219, 39, 119, 145)   # ピンク赤: 調整区域 / 住居系用途地域

    out_path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(rgba, mode="RGBA").save(out_path, format="PNG", optimize=True)
    return {
        "file": f"data/land_zones/{out_path.name}",
        "bounds": [[round(float(min_lat), 6), round(float(min_lng), 6)], [round(float(max_lat), 6), round(float(max_lng), 6)]],
        "fileKb": round(out_path.stat().st_size / 1024.0, 1),
    }


def extract_zones_from_mask(
    pass_mask: np.ndarray,
    agri_class_label: str,
    transform: Any,
    cx: float,
    cy: float,
    min_x: float,
    max_y: float,
    road_res: Dict[str, Any],
    reach_std_buf: np.ndarray,
    reach_semi_buf: np.ndarray,
    reach_narrow_buf: np.ndarray,
    road_dist_px: np.ndarray,
    slope_deg: np.ndarray,
    elev_grid: np.ndarray,
    soft_mask: np.ndarray,
    bldg_50m_map: np.ndarray,
    large_bldg_dist_m: np.ndarray,
    ndvi_grid: Optional[np.ndarray],
    hazard_any_mask: Optional[np.ndarray] = None,
    reach_tsukuba_major_buf: Optional[np.ndarray] = None,
    gsi_9m_roads: Optional[List[Tuple[Any, float]]] = None,
) -> List[Dict[str, Any]]:
    opened = binary_opening(pass_mask, structure=make_disk_kernel(1))
    labeled, num_comp = label(opened)
    out = []

    # Phase 3.8: 5,000坪(16,500㎡)を超える超巨大合体ポリゴンのみ100m(20セル)ブロックに自動分割（2,000〜4,500坪の良質区画の分断を防止）
    comp_masks: List[np.ndarray] = []
    TILE_CELLS = 20  # 100m x 100m (~10,000m2 / ~3,025坪)
    for cid in range(1, num_comp + 1):
        cm_raw = (labeled == cid)
        raw_area = int(cm_raw.sum()) * CELL_AREA_M2
        if raw_area < MIN_AREA_M2:
            continue
        if raw_area <= 16500.0:
            comp_masks.append(cm_raw)
        else:
            ys, xs = np.where(cm_raw)
            r0, r1 = int(ys.min()), int(ys.max()) + 1
            c0, c1 = int(xs.min()), int(xs.max()) + 1
            for br in range(r0, r1, TILE_CELLS):
                for bc in range(c0, c1, TILE_CELLS):
                    sub_sl = cm_raw[br:min(r1, br + TILE_CELLS), bc:min(c1, bc + TILE_CELLS)]
                    if int(sub_sl.sum()) * CELL_AREA_M2 < MIN_AREA_M2:
                        continue
                    sub_cm = np.zeros_like(cm_raw)
                    sub_cm[br:min(r1, br + TILE_CELLS), bc:min(c1, bc + TILE_CELLS)] = sub_sl
                    sub_lbl, sub_n = label(sub_cm)
                    for scid in range(1, sub_n + 1):
                        scm = (sub_lbl == scid)
                        if int(scm.sum()) * CELL_AREA_M2 >= MIN_AREA_M2:
                            comp_masks.append(scm)

    for cm in comp_masks:
        area_m2 = int(cm.sum()) * CELL_AREA_M2
        if area_m2 < MIN_AREA_M2:
            continue

        # 最低2セル(約10m幅)以上、太陽光や建物を跨がずに公道と直接接しているかを検証（袋地・旗竿奥地の誤認防止）
        touch_std = bool(int((cm & reach_std_buf).sum()) >= 2)
        touch_semi = bool((cm & reach_semi_buf).any() or int((cm & reach_std_buf).sum()) == 1) if agri_class_label == "non_agri" else False
        if not (touch_std or touch_semi):
            continue

        c_soft_pre = soft_mask[cm]
        tsukuba_ctrl_pct = round(float(((c_soft_pre & S_TSUKUBA_CONTROL) > 0).mean()) * 100.0, 1)
        is_tsukuba_ctrl = bool(tsukuba_ctrl_pct >= 25.0)
        if is_tsukuba_ctrl:
            # つくば市・市街化調整区域DC特例(提案基準10: つくば市ONLY): 9m以上既存道路へ他施設に遮られず直接面すること (10m以上接道)
            touch_major = bool(int((cm & reach_tsukuba_major_buf).sum()) >= 2) if reach_tsukuba_major_buf is not None else False
            if (not touch_major) or area_m2 < 1500.0 or area_m2 >= 50000.0:
                continue

        edt = distance_transform_edt(cm)
        max_diam_m = float(edt.max()) * 2.0 * CELL_M
        if max_diam_m < MIN_INSCRIBED_DIAM_M:
            continue

        fp = find_best_dc_footprint(cm, road_dist_px, slope_deg, elev_grid, cx, cy, hazard_mask=hazard_any_mask)
        if fp is None:
            continue
        # 配置枠が前面公道から34m超奥まっている場合は前面に太陽光・別敷地が挟まる袋地の蓋然性が高いため厳格判定
        if is_tsukuba_ctrl and fp["roadDistM"] > 31.0:
            continue
        if touch_std and fp["roadDistM"] > 34.0:
            if agri_class_label != "non_agri":
                continue
            touch_std = False
            touch_semi = True

        polys_gen = [shape(g) for g, v in shapes(cm.astype(np.uint8), mask=cm, transform=transform) if v == 1]
        if not polys_gen:
            continue
        poly_proj = unary_union(polys_gen)
        if poly_proj.geom_type == "MultiPolygon":
            poly_proj = max(poly_proj.geoms, key=lambda g: g.area)
        rings_wgs = geom_proj_to_wgs84_coords(poly_proj, simplify_m=2.0)
        if not rings_wgs:
            continue

        try:
            mrr = poly_proj.minimum_rotated_rectangle
            rect_ratio = round(float(poly_proj.area / max(mrr.area, 1.0)), 2)
        except Exception:
            rect_ratio = 0.65

        fp_pt = fp["poly_proj"].centroid
        best_e, best_e_score = None, 1e18
        for e in road_res["edges"]:
            d_pt = e["seg"].distance(fp_pt)
            if d_pt > 110.0:
                continue
            sc_e = d_pt + (0.0 if e["is_std"] else 40.0) + (0.0 if e["cross_bits"] == 0 else 40.0)
            if sc_e < best_e_score:
                best_e_score = sc_e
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

        c_soft = soft_mask[cm]
        has_dp = bool((c_soft & S_DISTRICT_PLAN).any())
        solar_adj = bool((c_soft & S_SOLAR_ADJ).any())
        forest_soft_pct = round(float(((c_soft & S_FOREST_SOFT) > 0).mean()) * 100.0, 1)
        ta_pct = round(float(((c_soft & S_FARMLAND_TA) > 0).mean()) * 100.0, 1)
        hata_pct = round(float(((c_soft & S_FARMLAND_HATA) > 0).mean()) * 100.0, 1)
        large_bldg_paved_pct = round(float(((c_soft & S_LARGE_BLDG_PAVED) > 0).mean()) * 100.0, 1)
        large_bldg_paved_flag = bool(large_bldg_paved_pct >= 25.0)

        lb_min = float(large_bldg_dist_m[cm].min())
        nearest_large_bldg_m = round(lb_min, 1) if lb_min < 900.0 else None

        fp_r = int(np.clip((max_y - fp_pt.y) / CELL_M, 0, GRID_N - 1))
        fp_c = int(np.clip((fp_pt.x - min_x) / CELL_M, 0, GRID_N - 1))
        bldg_50m = int(round(float(bldg_50m_map[fp_r, fp_c])))

        ndvi_med = None
        fp_ndvi_med = None
        if ndvi_grid is not None:
            nv = ndvi_grid[cm]
            nv = nv[np.isfinite(nv)]
            if len(nv):
                ndvi_med = round(float(np.median(nv)), 2)
            fp_mask = safe_rasterize([fp["poly_proj"]], transform, all_touched=True) > 0
            fnv = ndvi_grid[fp_mask & cm]
            fnv = fnv[np.isfinite(fnv)]
            if len(fnv):
                fp_ndvi_med = round(float(np.median(fnv)), 2)

        parcel_sl = slope_deg[cm]
        parcel_slope_p90 = round(float(np.percentile(parcel_sl, 90)), 1) if len(parcel_sl) else 0.0

        # Sentinel-2衛星でDC配置枠自体が開けた草地・更地(fp_ndvi<0.48)と実証されている場合、粗いOSM森林ポリゴンの過大割合を補正
        eff_forest_pct = min(forest_soft_pct, 24.0) if (fp_ndvi_med is not None and fp_ndvi_med < 0.48) else forest_soft_pct
        size_class = "S" if area_m2 < 2950.0 else ("M" if area_m2 < 5000.0 else "L")
        road_access = "standard" if touch_std else ("semi_access" if touch_semi else "narrow_caution")

        # Phase 3.8: DC配置枠(黄破線)自体が草地・開けた空地(fp_ndvi<0.61)なら道路沿いの草地/一部雑木混じり地としてVision審査へ通す
        if agri_class_label == "non_agri":
            chk_ndvi = fp_ndvi_med if fp_ndvi_med is not None else ndvi_med
            if forest_soft_pct >= 88.0 or (forest_soft_pct >= 62.0 and chk_ndvi is not None and chk_ndvi >= 0.61):
                continue
        if is_tsukuba_ctrl and bldg_50m > 4:
            continue

        agri_sub = agri_class_label
        if agri_class_label == "white_farm":
            agri_sub = "white_farm_ta" if ta_pct > hata_pct else "white_farm_hatake"

        # --- Phase 3.8 スコアリング（つくば提案基準10面積0.3ha〜5ha・現役畑抑制・全体傾斜減点を反映） ---
        sc = 94.0
        if agri_sub == "white_farm_hatake":
            sc -= 16
            if ndvi_med is not None and (ndvi_med < 0.25 or ndvi_med > 0.48):
                sc -= 6
        elif agri_sub == "white_farm_ta":
            sc -= 22
        elif agri_sub == "aochi_edge":
            sc -= 18

        if is_tsukuba_ctrl:
            # つくば市提案基準10(つくば市ONLY): 予定地0.3ha(3,000㎡≒908坪)以上5ha未満が原則要件
            if 3000.0 <= area_m2 <= 16500.0:
                sc += 8
            elif 1500.0 <= area_m2 < 3000.0:
                sc += 2
            elif area_m2 > 25000.0:
                sc -= 8
        else:
            # 通常区域(非線引き・区域外・工業系): 3,000㎡未満(開発許可不要帯 450〜900坪)を最優先
            if size_class == "S":
                sc += 8
            elif size_class == "M":
                sc += 4
            elif area_m2 >= 10000.0:
                sc -= 10
            elif area_m2 >= 7000.0:
                sc -= 5

        if max_diam_m >= 48.0:
            sc += 3
        elif max_diam_m >= 40.0:
            sc += 1
        elif max_diam_m < 34.0:
            sc -= 10
        elif max_diam_m < 38.0:
            sc -= 5

        if rect_ratio >= 0.65:
            sc += 3
        elif rect_ratio < 0.42:
            sc -= 7

        if agri_sub == "non_agri" and ndvi_med is not None and 0.14 <= ndvi_med <= 0.38 and bldg_50m <= 2 and not large_bldg_paved_flag:
            sc += 4

        if fp["grade"] == "B":
            sc -= 6
        elif fp["grade"] == "C":
            sc -= 8
        if fp["roadDistM"] > 35.0:
            sc -= 6
        if road_access == "semi_access":
            sc -= 14
        elif road_access == "narrow_caution":
            sc -= 24
        if cross_labels:
            sc -= 18
        sc -= max(0.0, (route_dist_m - 300.0) / 1200.0 * 12.0)
        if route_dist_m > PRIMARY_RADIUS_M:
            sc -= min(14.0, (route_dist_m - PRIMARY_RADIUS_M) / 1000.0 * 12.0)

        if fp["slopeMedianDeg"] is not None and fp["slopeMedianDeg"] > 3.0:
            sc -= min(18.0, (fp["slopeMedianDeg"] - 3.0) * 3.0)
        if fp["elevDiffM"] is not None and fp["elevDiffM"] > 3.0:
            sc -= min(12.0, (fp["elevDiffM"] - 3.0) * 2.0)
        # 配置枠は平らでも区画全体が段々状の造成傾斜地・丘陵広場(長柄#1・#8型)の場合は減点
        if area_m2 >= 9000.0 and parcel_slope_p90 >= 8.5:
            sc -= 16
        elif area_m2 >= 12000.0 and parcel_slope_p90 >= 5.8:
            sc -= 10
        sc -= min(28.0, bldg_50m * 2.5)
        if bldg_50m >= 6:
            sc -= 12
        if large_bldg_paved_flag:
            sc -= 14
        if (not is_tsukuba_ctrl) and nearest_large_bldg_m is not None and nearest_large_bldg_m <= 32.0:
            # 工業団地等の大型工場直近(32m以内)の芝生・植栽は工場立地法の義務緑地・構内環境施設の蓋然性が高いため減点
            sc -= 18
        if eff_forest_pct >= 55.0:
            sc -= 8
        if ndvi_med is not None and ndvi_med >= 0.56:
            sc -= 6
        if has_dp:
            sc -= 5
        if is_tsukuba_ctrl:
            sc -= 6
        gis_score = int(max(10, min(100, round(sc))))

        if agri_sub == "non_agri" and (not is_tsukuba_ctrl) and road_access == "standard" and not cross_labels and forest_soft_pct < 65.0 and route_dist_m <= PRIMARY_RADIUS_M and bldg_50m <= 5:
            tier = "tier1"
        elif (agri_sub in ("white_farm_hatake", "white_farm_ta") and road_access == "standard") or (agri_sub == "non_agri" and road_access in ("standard", "semi_access") and not cross_labels):
            tier = "tier2"
        else:
            tier = "tier3"

        center_lng, center_lat = TO_WGS84.transform(fp_pt.x, fp_pt.y)
        fp_rings_wgs = geom_proj_to_wgs84_coords(fp["poly_proj"], simplify_m=0.0)

        est_9m_w = None
        if is_tsukuba_ctrl and gsi_9m_roads:
            best_rw = [ew for rg, ew in gsi_9m_roads if poly_proj.distance(rg) <= 26.0]
            if best_rw:
                est_9m_w = round(float(max(best_rw)), 1)

        warnings = []
        if is_tsukuba_ctrl:
            w_note = f"国土地理院測量車道幅 約{est_9m_w}m" if est_9m_w else "幹線道路接道"
            area_note = "・※提案基準10は原則0.3ha(3,000㎡/約908坪)以上要件のため隣地合筆可否要確認" if area_m2 < 3000.0 else "・面積0.3ha〜5ha基準内"
            warnings.append(f"つくば市調整区域特例(提案基準10:幅員9m以上既存道路要件 → {w_note}{area_note})")
        if area_m2 >= 9000.0 and parcel_slope_p90 >= 5.8:
            warnings.append(f"区画全体では段差・傾斜あり(全体P90傾斜{parcel_slope_p90}°・造成段差要確認)")
        if (not is_tsukuba_ctrl) and nearest_large_bldg_m is not None and nearest_large_bldg_m <= 32.0:
            warnings.append(f"大型工場建屋から{nearest_large_bldg_m}m(工場敷地内の義務緑地・環境施設でないか分筆可否を要確認)")
        if road_access == "semi_access":
            warnings.append("準接道(公道から10〜25m・進入路/法面要確認)")
        elif road_access != "standard":
            warnings.append("狭隘路/農道のみ接道(要幅員確認)")
        if cross_labels:
            warnings.append("ルート横断あり(" + "・".join(cross_labels) + ")")
        if large_bldg_paved_flag:
            warnings.append(f"大型施設40m圏内の低NDVI舗装帯({large_bldg_paved_pct}%・工場ヤード/付属駐車場疑い)")
        if route_dist_m > PRIMARY_RADIUS_M:
            warnings.append(f"遠距離補完(実道路{route_dist_m / 1000.0:.2f}km・1.5km超)")
        if solar_adj:
            warnings.append("太陽光発電所へ隣接(パネル外の空き地か要確認)")
        if max_diam_m < 38.0:
            warnings.append(f"区画幅ややタイト(最大幅{round(max_diam_m, 1)}m)")
        if agri_sub == "white_farm_hatake":
            warnings.append("白地農地候補(畑・農地転用要確認)")
        elif agri_sub == "white_farm_ta":
            warnings.append("白地農地候補(水田・盛土/転用要確認)")
        elif agri_sub == "aochi_edge":
            warnings.append("A12青地境界内の非農地(自治体農振図で要確認)")
        if forest_soft_pct >= 30.0 or (ndvi_med is not None and ndvi_med >= 0.45):
            ndvi_disp = ndvi_med if ndvi_med is not None else "-"
            warnings.append(f"植生やや高(冬期NDVI:{ndvi_disp} / 雑木林・草地要確認)")
        if has_dp:
            warnings.append("地区計画区域内(要用途確認)")
        if bldg_50m >= 8:
            warnings.append(f"周囲50m建物{bldg_50m}棟(騒音注意)")

        agri_jp = {
            "non_agri": "🟢 非農地候補(雑種地･更地･原野系)",
            "white_farm_hatake": "🟡 白地農地候補(畑)",
            "white_farm_ta": "🟡 白地農地候補(水田)",
            "aochi_edge": "🟠 青地際・非農地(要農振確認)",
        }.get(agri_sub, agri_sub)
        if is_tsukuba_ctrl:
            if agri_sub == "non_agri":
                agri_jp = "🟣 つくば市調整区域特例(非農地・提案基準10/9m道要確認)"
            else:
                agri_jp = "🟣 つくば市調整区域特例(畑・提案基準10/農転/9m道要確認)"

        out.append({
            "score": gis_score, "gisScore": gis_score, "tier": tier, "agriClass": agri_sub, "agriLabel": agri_jp,
            "tsukubaControlException": is_tsukuba_ctrl,
            "sizeClass": size_class, "areaM2": int(round(area_m2)), "areaTsubo": int(round(area_m2 / 3.305785)),
            "maxInscribedDiamM": round(max_diam_m, 1), "rectRatio": rect_ratio,
            "routeDistM": int(route_dist_m), "roadAccess": road_access, "crossingLabels": cross_labels,
            "footprintGrade": fp["grade"], "footprintLabel": fp["label"],
            "footprintCoveragePct": fp["coveragePct"], "footprintRoadDistM": fp["roadDistM"],
            "slopeMedianDeg": fp["slopeMedianDeg"], "slopeP90Deg": fp["slopeP90Deg"],
            "slopeOver5Pct": fp["slopeOver5Pct"], "elevDiffM": fp["elevDiffM"],
            "bldgCount50m": bldg_50m, "nearestLargeBldgDistM": nearest_large_bldg_m,
            "largeBldgPavedPct": large_bldg_paved_pct, "largeBldgPavedFlag": large_bldg_paved_flag,
            "forestOsmPct": eff_forest_pct,
            "farmOsmPct": round(ta_pct + hata_pct, 1), "winterNdviMedian": ndvi_med,
            "hasDistrictPlan": has_dp, "solarAdjacent": solar_adj, "warnings": warnings,
            "centerLat": round(float(center_lat), 6), "centerLng": round(float(center_lng), 6),
            "zoneRings": rings_wgs, "fpRings": fp_rings_wgs, "_cellMask": cm,
        })
    return out


def pick_balanced_top(cands: List[Dict[str, Any]], limit: int) -> List[Dict[str, Any]]:
    """1.5km以内を最優先で採用し、枠に余裕がある（近隣候補が少ない）場合のみ1.5〜2.5km圏で補完"""
    near = [c for c in cands if c["routeDistM"] <= PRIMARY_RADIUS_M]
    far = [c for c in cands if c["routeDistM"] > PRIMARY_RADIUS_M]

    def _spatial_nms_sort(items: List[Dict[str, Any]], cap: int) -> List[Dict[str, Any]]:
        """空間NMS: 同一街区の隣接分割区画ばかりが枠を独占しないよう、まず中心間85m以上離れた代表候補を全方位から選び残枠を充填"""
        ordered = sorted(items, key=lambda c: (-c["score"], c["routeDistM"]))
        chosen: List[Dict[str, Any]] = []
        deferred: List[Dict[str, Any]] = []
        for c in ordered:
            if len(chosen) >= cap:
                break
            la, ln = float(c["centerLat"]), float(c["centerLng"])
            too_close = any(
                math.hypot((la - float(x["centerLat"])) * 111320.0, (ln - float(x["centerLng"])) * 90000.0) < 85.0
                for x in chosen
            )
            if not too_close:
                chosen.append(c)
            else:
                deferred.append(c)
        if len(chosen) < cap and deferred:
            chosen.extend(deferred[: cap - len(chosen)])
        return chosen

    def _pick_within(pool: List[Dict[str, Any]], cap: int) -> List[Dict[str, Any]]:
        if len(pool) <= cap:
            return sorted(pool, key=lambda c: (-c["score"], c["routeDistM"]))
        std_sm = _spatial_nms_sort(
            [c for c in pool if c["sizeClass"] in ("S", "M") and c["roadAccess"] == "standard" and c["bldgCount50m"] <= 5],
            min(cap, max(int(cap * 0.75), 1)),
        )
        picked_loc = list(std_sm)
        # つくば市調整区域特例候補が存在する場合、市街化区域候補だけで全枠埋まらないよう最大14件まで枠内採用を保証
        tsukuba_pool = sorted([c for c in pool if c.get("tsukubaControlException")], key=lambda c: (-c["score"], c["routeDistM"]))
        if tsukuba_pool and cap >= 12:
            already_tsu = sum(1 for x in picked_loc if x.get("tsukubaControlException"))
            want_tsu = min(len(tsukuba_pool), 14)
            if already_tsu < want_tsu:
                need = want_tsu - already_tsu
                keep_cap = max(0, cap - want_tsu)
                non_tsu = [x for x in picked_loc if not x.get("tsukubaControlException")][:keep_cap]
                tsu_keep = [x for x in picked_loc if x.get("tsukubaControlException")]
                used_tsu = {id(x) for x in tsu_keep}
                for tc in tsukuba_pool:
                    if id(tc) not in used_tsu and len(tsu_keep) < want_tsu:
                        tsu_keep.append(tc)
                        used_tsu.add(id(tc))
                picked_loc = non_tsu + tsu_keep
        used_ids = {id(x) for x in picked_loc}
        rem = sorted([c for c in pool if id(c) not in used_ids], key=lambda c: (-c["score"], c["routeDistM"]))
        picked_loc.extend(rem[: max(0, cap - len(picked_loc))])
        picked_loc.sort(key=lambda c: (-c["score"], c["routeDistM"]))
        return picked_loc

    far_worthy = sorted(
        [c for c in far if c["agriClass"] == "non_agri" and c["roadAccess"] == "standard" and c["score"] >= 84],
        key=lambda c: (-c["score"], c["routeDistM"]),
    )
    reserve_far = min(len(far_worthy), max(2, int(limit * 0.22))) if (limit >= 12 and len(near) >= limit and far_worthy) else 0
    near_cap = limit - reserve_far
    picked = _pick_within(near, near_cap)
    if len(picked) < limit and far:
        used_far = {id(x) for x in picked}
        rem_far = [c for c in far if id(c) not in used_far]
        picked.extend(_pick_within(rem_far, limit - len(picked)))
    picked.sort(key=lambda c: (-c["score"], 0 if c["routeDistM"] <= PRIMARY_RADIUS_M else 1, c["routeDistM"]))
    return picked


# ==================== 12. 単一変電所の Phase 2.1 引き算GISパイプライン ====================
def scout_single_substation(
    sub: Dict[str, Any], osm_sub: Dict[str, list], session: requests.Session, mlit_api_key: str,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    t0 = time.time()
    lat, lng = float(sub["lat"]), float(sub["lng"])
    cx, cy = TO_PROJ.transform(lng, lat)
    min_x, max_y = cx - HALF_M, cy + HALF_M
    transform = from_origin(min_x, max_y, CELL_M, CELL_M)

    min_lng, min_lat = TO_WGS84.transform(cx - HALF_M, cy - HALF_M)
    max_lng, max_lat = TO_WGS84.transform(cx + HALF_M, cy + HALF_M)
    bbox_wgs = (min_lng, min_lat, max_lng, max_lat)
    bbox_proj = (cx - HALF_M, cy - HALF_M, cx + HALF_M, cy + HALF_M)

    tx15, ty15, px15, py15 = build_grid_tile_lookup(cx, cy, z=15)

    hard_mask = np.zeros((GRID_N, GRID_N), dtype=np.uint32)
    soft_mask = np.zeros((GRID_N, GRID_N), dtype=np.uint32)

    yy, xx = np.mgrid[0:GRID_N, 0:GRID_N]
    circle_mask = np.hypot((xx + 0.5) * CELL_M - HALF_M, (yy + 0.5) * CELL_M - HALF_M) <= HALF_M
    hard_mask[~circle_mask] |= H_OUTSIDE_R1500

    # --- Step A: OSM 実道路1.5km探索 ---
    road_res = build_reachable_roads((cx, cy), osm_sub)
    if road_res["all_road_geoms"]:
        hard_mask[safe_rasterize(road_res["all_road_geoms"], transform, all_touched=True) > 0] |= H_ROAD_RAIL

    std_any_geoms = [e["seg"].buffer(3.0) for e in road_res["edges"] if e["is_std"]]
    major_any_geoms = [e["seg"].buffer(3.0) for e in road_res["edges"] if e.get("hw") in TSUKUBA_MAJOR_ROADS]
    narrow_any_geoms = [e["seg"].buffer(3.0) for e in road_res["edges"] if not e["is_std"]]
    r_std_any = safe_rasterize(std_any_geoms, transform, all_touched=True) > 0
    r_major_any = safe_rasterize(major_any_geoms, transform, all_touched=True) > 0 if major_any_geoms else np.zeros((GRID_N, GRID_N), dtype=bool)
    r_narrow_any = safe_rasterize(narrow_any_geoms, transform, all_touched=True) > 0
    r_all_reach = r_std_any | r_narrow_any
    road_dist_px = distance_transform_edt(~r_all_reach) if r_all_reach.any() else np.full((GRID_N, GRID_N), 999.0, dtype=np.float32)

    # --- Step B: MLIT API (都市計画・用途地域・地区計画) ---
    tiles_z13 = tile_range_for_bbox(min_lng, min_lat, max_lng, max_lat, z=13, pad=0)
    tiles_z15 = tile_range_for_bbox(min_lng, min_lat, max_lng, max_lat, z=15, pad=1)
    ft_001, fail_001 = fetch_mlit_layer(session, mlit_api_key, "XKT001", tiles_z13, 13)
    ft_002, fail_002 = fetch_mlit_layer(session, mlit_api_key, "XKT002", tiles_z13, 13)
    ft_023, _fail_023 = fetch_mlit_layer(session, mlit_api_key, "XKT023", tiles_z15, 15)

    if fail_001 or fail_002:
        soft_mask |= U_MLIT_URBAN

    hard_ctrl_polys, tsukuba_ctrl_polys = classify_xkt001_control_with_tsukuba(ft_001)
    ind_xkt_polys = classify_xkt002_ind_polys(ft_002)
    for geoms, hbit in (
        (hard_ctrl_polys, H_CONTROL_AREA),
        (classify_xkt002_res_polys(ft_002), H_RES_ZONING),
    ):
        if geoms:
            hard_mask[safe_rasterize(geoms, transform) > 0] |= hbit
    if tsukuba_ctrl_polys:
        soft_mask[safe_rasterize(tsukuba_ctrl_polys, transform) > 0] |= S_TSUKUBA_CONTROL

    dp_polys, _ = features_to_proj_geoms(ft_023)
    if dp_polys:
        soft_mask[safe_rasterize(dp_polys, transform) > 0] |= S_DISTRICT_PLAN

    # --- Step B2: ハザード判定（国土地理院「重ねるハザードマップ」公式タイル z=15 + 5m安全余白） ---
    haz_masks, haz_failed = fetch_gsi_hazard_masks(session, tx15, ty15, px15, py15, min_lng, min_lat, max_lng, max_lat)
    if haz_failed:
        soft_mask |= U_GSI_HAZARD
    d1_haz = make_disk_kernel(1)
    haz_any_dilated = np.zeros((GRID_N, GRID_N), dtype=bool)
    for hkey, hbit in (
        ("flood", H_FLOOD),
        ("hightide", H_STORM_SURGE),
        ("tsunami", H_TSUNAMI),
        ("landslide", H_LANDSLIDE),
    ):
        if haz_masks[hkey].any():
            hm_dil = binary_dilation(haz_masks[hkey], structure=d1_haz)
            hard_mask[hm_dil] |= hbit
            haz_any_dilated |= hm_dil

    # --- Step C: 地理院 optimal_bvmap-v1 ∪ OSM 既存地物（太陽光8mバッファ＋直近18mフラグ） ---
    bv = fetch_bvmap_layers(session, min_lng, min_lat, max_lng, max_lat)
    if bv["failed"]:
        soft_mask |= U_BVMAP_BLDG

    osm_bldgs_proj = [g for g in (geom_wgs84_to_proj(x) for x in osm_sub["buildings"]) if g is not None]
    all_bldgs_proj = bv["blda"] + osm_bldgs_proj
    if all_bldgs_proj:
        b_hard = safe_rasterize([g.buffer(5.0) for g in all_bldgs_proj], transform, all_touched=True) > 0
        b_near = safe_rasterize([g.buffer(15.0) for g in all_bldgs_proj], transform, all_touched=True) > 0
        hard_mask[b_hard] |= H_BUILDING
        soft_mask[b_near & (~b_hard)] |= S_BLDG_NEAR

    bldg_pts = np.zeros((GRID_N, GRID_N), dtype=np.float32)
    for g in all_bldgs_proj:
        c = g.centroid
        cc, rr = int((c.x - min_x) / CELL_M), int((max_y - c.y) / CELL_M)
        if 0 <= rr < GRID_N and 0 <= cc < GRID_N:
            bldg_pts[rr, cc] += 1.0
    bldg_50m_map = convolve(bldg_pts, make_disk_kernel(10).astype(np.float32), mode="constant", cval=0.0)

    # Phase 2.2 + 3.7: 床面積1,000㎡以上の大型建物外壁距離（工場構内の義務緑地16m除外＋工場ヤード検知）
    large_bldgs_proj = [g for g in all_bldgs_proj if getattr(g, "area", 0.0) >= 1000.0]
    if large_bldgs_proj:
        large_bldg_mask = safe_rasterize(large_bldgs_proj, transform, all_touched=True) > 0
        large_bldg_dist_m = (distance_transform_edt(~large_bldg_mask) * CELL_M).astype(np.float32)
        # 大型工場外壁から16m以内は同一工場敷地内の緑地率義務スペース・構内通路の蓋然性が極めて高いため除外
        hard_mask[large_bldg_dist_m <= 16.0] |= H_EXISTING_USE
    else:
        large_bldg_dist_m = np.full((GRID_N, GRID_N), 999.0, dtype=np.float32)

    # Phase 3.8: 国土地理院 optimal_bvmap (RdCL × RdEdg) による公道補完 ＆ 実測9m級既存道路マスク構築（つくば市調整区域特例専用）
    gsi_9m_roads: List[Tuple[Any, float]] = []
    gsi_9m_line_geoms: List[Any] = []
    gsi_std_road_geoms: List[Any] = []
    major_osm_u = unary_union([e["seg"] for e in road_res["edges"] if e.get("hw") in ("trunk", "primary", "secondary", "tertiary", "trunk_link", "primary_link", "secondary_link", "tertiary_link")]) if road_res["edges"] else None
    if bv["rdcl"]:
        reach_osm_u = unary_union([e["seg"] for e in road_res["edges"]]) if road_res["edges"] else None
        rdedg_u = unary_union(bv["rdedg"]) if bv["rdedg"] else None
        for rg, rnk in bv["rdcl"]:
            if reach_osm_u is not None and rg.distance(reach_osm_u) > 220.0:
                continue
            gsi_std_road_geoms.append(rg.buffer(3.0))
            if rnk in ("5.5m-13m未満", "13m-19.5m未満", "19.5m以上"):
                est_w = 13.5 if rnk in ("13m-19.5m未満", "19.5m以上") else 6.2
                if rdedg_u is not None:
                    samples = [rg.interpolate(f, normalized=True).distance(rdedg_u) * 2.0 for f in (0.2, 0.4, 0.6, 0.8)]
                    # 中央分離帯や交差点縁石による過小値(<3.2m)を除外し、車道実幅(道路構造令で幅員9m道路の車道幅6.0〜7.0m)を算出
                    valid_w = [w for w in samples if 3.2 <= w <= 35.0]
                    if valid_w:
                        est_w = float(max(valid_w))
                is_osm_arterial = bool(major_osm_u is not None and rg.distance(major_osm_u) <= 14.0)
                if rnk in ("13m-19.5m未満", "19.5m以上") or est_w >= 5.8 or is_osm_arterial:
                    disp_w = max(est_w, 9.0 if is_osm_arterial and est_w < 7.0 else est_w)
                    gsi_9m_roads.append((rg, round(disp_w, 1)))
                    gsi_9m_line_geoms.append(rg.buffer(5.5))
    if major_osm_u is not None:
        gsi_9m_line_geoms.append(major_osm_u.buffer(5.5))

    if gsi_std_road_geoms:
        r_gsi_std = safe_rasterize(gsi_std_road_geoms, transform, all_touched=True) > 0
        hard_mask[r_gsi_std] |= H_ROAD_RAIL
        r_std_any = r_std_any | r_gsi_std
        r_all_reach = r_std_any | r_narrow_any
        road_dist_px = distance_transform_edt(~r_all_reach) if r_all_reach.any() else road_dist_px

    osm_waters = [g for g in (geom_wgs84_to_proj(x) for x in osm_sub["waters"]) if g is not None]
    all_waters = bv["wa"] + [g.buffer(3.0) if g.geom_type == "LineString" else g for g in osm_waters]
    if all_waters:
        hard_mask[safe_rasterize(all_waters, transform) > 0] |= H_WATER

    # Phase 3.8: 工業団地・工業系用途地域内の池・調整池(800㎡+)周囲95mは親水公園・遊歩道・団地共有緑地広場(大砂#3,#4,#5型)のため除外
    osm_ind_polys = [g for g in (geom_wgs84_to_proj(x) for x in osm_sub.get("industrial_zones", [])) if g is not None]
    all_ind_polys = ind_xkt_polys + osm_ind_polys
    if all_ind_polys and all_waters:
        ind_mask = safe_rasterize(all_ind_polys, transform, all_touched=True) > 0
        pond_geoms = [w.buffer(95.0) for w in all_waters if getattr(w, "area", 0.0) >= 800.0]
        if pond_geoms:
            pond_park_mask = (safe_rasterize(pond_geoms, transform, all_touched=True) > 0) & ind_mask
            hard_mask[pond_park_mask] |= H_EXISTING_USE

    osm_rails = [g.buffer(6.0) for g in (geom_wgs84_to_proj(x) for x in osm_sub["rails"]) if g is not None]
    if osm_rails:
        hard_mask[safe_rasterize(osm_rails, transform) > 0] |= H_ROAD_RAIL

    osm_pwr = [g for g in (geom_wgs84_to_proj(x) for x in osm_sub["power_lines"]) if g is not None]
    all_pwr = [g.buffer(12.0) for g in (bv["pwr"] + osm_pwr)]
    if all_pwr:
        hard_mask[safe_rasterize(all_pwr, transform) > 0] |= H_POWER_LINE

    if bv["cliff"]:
        hard_mask[safe_rasterize([g.buffer(4.0) for g in bv["cliff"]], transform) > 0] |= H_STEEP_SLOPE

    solar_proj = [g for g in (geom_wgs84_to_proj(x) for x in osm_sub["solar_sites"]) if g is not None]
    if solar_proj:
        s_hard = safe_rasterize([g.buffer(2.0) for g in solar_proj], transform, all_touched=True) > 0
        s_adj = safe_rasterize([g.buffer(18.0) for g in solar_proj], transform, all_touched=True) > 0
        hard_mask[s_hard] |= H_EXISTING_USE
        soft_mask[s_adj & (~s_hard)] |= S_SOLAR_ADJ

    sub_proj = [g.buffer(5.0) for g in (geom_wgs84_to_proj(x) for x in osm_sub["substations"]) if g is not None]
    osm_ex = [g.buffer(2.5) if g.geom_type == "LineString" else g for g in (geom_wgs84_to_proj(x) for x in osm_sub["existing_uses"]) if g is not None]
    other_ex = sub_proj + osm_ex
    if other_ex:
        hard_mask[safe_rasterize(other_ex, transform) > 0] |= H_EXISTING_USE

    # --- Step D: 標高DEM ---
    elev_grid, slope_deg, dem_src, dem_missing = fetch_dem_grid(session, tx15, ty15, px15, py15, min_lng, min_lat, max_lng, max_lat)
    if dem_missing:
        soft_mask |= U_DEM_MISSING
    slope_local_avg = uniform_filter(slope_deg, size=3, mode="nearest")
    steep_hard = (slope_deg > 22.0) | (slope_local_avg > 15.0)
    hard_mask[steep_hard] |= H_STEEP_SLOPE
    soft_mask[(slope_deg > 5.0) & (~steep_hard)] |= S_SLOPE_MOD

    # --- Step E: 雑木林・常緑林の分離 (Sentinel-2 冬期NDVI × OSM森林) ---
    osm_for_geoms = [g for g in (geom_wgs84_to_proj(x) for x in osm_sub["forests"]) if g is not None]
    osm_for_mask = safe_rasterize(osm_for_geoms, transform) > 0 if osm_for_geoms else np.zeros((GRID_N, GRID_N), dtype=bool)
    ndvi_grid, ndvi_date, ndvi_failed = fetch_sentinel2_winter_ndvi(session, cx, cy, min_lng, min_lat, max_lng, max_lat, transform, sub["id"])
    if ndvi_failed or ndvi_grid is None:
        soft_mask |= U_NDVI_MISSING
        soft_mask[osm_for_mask] |= S_FOREST_SOFT
    else:
        ndvi_ok = np.isfinite(ndvi_grid)
        # Phase 3.8: 公道から85m以内の道路沿い草地・夏草地が粗いOSM森林ポリゴンで一律抹殺されるのを防ぎVision審査へ回す
        near_std_85m = (road_dist_px * CELL_M) <= 85.0
        osm_for_thresh = np.where(near_std_85m, 0.68, 0.60)
        forest_hard = (ndvi_ok & (ndvi_grid >= 0.70)) | (osm_for_mask & ndvi_ok & (ndvi_grid >= osm_for_thresh))
        forest_soft = (~forest_hard) & ((ndvi_ok & (ndvi_grid >= 0.48)) | osm_for_mask)
        hard_mask[forest_hard] |= H_FOREST_HARD
        soft_mask[forest_soft] |= S_FOREST_SOFT
        # Phase 2.2: 大型施設(1,000㎡+)外壁40m以内 かつ 低NDVI舗装帯フラグ
        low_ndvi_paved = ndvi_ok & (ndvi_grid < 0.22) & (large_bldg_dist_m <= 40.0)
        soft_mask[low_ndvi_paved] |= S_LARGE_BLDG_PAVED

    # --- Step F: Phase 2.1 農地3色クロス分類 (農研機構NARO FlatGeobuf筆ポリゴン × A12青地) ---
    ta_polys, hata_polys, fude_src, fude_failed = fetch_fude_polys_naro_fgb(session, sub["id"], sub["pref"], bbox_wgs, bbox_proj)
    aochi_polys, a12_failed = fetch_ksj_a12_aochi(session, sub["pref"], bbox_wgs, bbox_proj)
    if fude_failed:
        soft_mask |= U_FUDE_MISSING
    if a12_failed:
        soft_mask |= U_A12_MISSING

    ta_mask = safe_rasterize(ta_polys, transform) > 0 if ta_polys else np.zeros((GRID_N, GRID_N), dtype=bool)
    hata_mask = safe_rasterize(hata_polys, transform) > 0 if hata_polys else np.zeros((GRID_N, GRID_N), dtype=bool)
    osm_farm_geoms = [g for g in (geom_wgs84_to_proj(x) for x in osm_sub["farmlands"]) if g is not None]
    osm_farm_mask = safe_rasterize(osm_farm_geoms, transform) > 0 if osm_farm_geoms else np.zeros((GRID_N, GRID_N), dtype=bool)
    aochi_mask = safe_rasterize(aochi_polys, transform) > 0 if aochi_polys else np.zeros((GRID_N, GRID_N), dtype=bool)

    any_farm_mask = ta_mask | hata_mask | osm_farm_mask
    soft_mask[ta_mask] |= S_FARMLAND_TA
    soft_mask[(hata_mask | osm_farm_mask) & (~ta_mask)] |= S_FARMLAND_HATA
    soft_mask[aochi_mask] |= S_A12_AOCHI

    aochi_farm_hard = aochi_mask & any_farm_mask
    hard_mask[aochi_farm_hard] |= H_AOCHI_FARM

    # --- Step G: 障害物非貫通の直接接道判定（前面に太陽光・建物が挟まる袋地を除外） + Stage-1 ML事前選抜 ---
    d1 = make_disk_kernel(1)
    d2 = make_disk_kernel(2)
    d5 = make_disk_kernel(5)
    frontage_blocker = ((hard_mask & (H_BUILDING | H_EXISTING_USE | H_WATER)) > 0)

    def _unobstructed_reach(seed_mask: np.ndarray, steps: int) -> np.ndarray:
        cur = seed_mask.copy()
        for _ in range(steps):
            cur = cur | (binary_dilation(cur, structure=d1) & (~frontage_blocker))
        return cur

    reach_std_buf = _unobstructed_reach(r_std_any, steps=4)
    if gsi_9m_line_geoms:
        r_tsu_seed = safe_rasterize(gsi_9m_line_geoms, transform, all_touched=True) > 0
        reach_tsukuba_major_buf = _unobstructed_reach(r_tsu_seed, steps=5)
    elif bv["failed"] and r_major_any.any():
        reach_tsukuba_major_buf = _unobstructed_reach(r_major_any, steps=5)
    else:
        reach_tsukuba_major_buf = np.zeros((GRID_N, GRID_N), dtype=bool)
    reach_semi_buf = binary_dilation(r_std_any, structure=d5) & (~reach_std_buf)
    reach_narrow_buf = binary_dilation(r_narrow_any, structure=d2)

    base_ok = (hard_mask == 0)
    mask_non_agri = base_ok & (~any_farm_mask) & (~aochi_mask)
    mask_white_farm = base_ok & (hata_mask | osm_farm_mask) & (~ta_mask) & (~aochi_mask)
    mask_aochi_edge = base_ok & (~any_farm_mask) & aochi_mask

    common_args = (
        transform, cx, cy, min_x, max_y, road_res,
        reach_std_buf, reach_semi_buf, reach_narrow_buf,
        road_dist_px, slope_deg, elev_grid, soft_mask,
        bldg_50m_map, large_bldg_dist_m, ndvi_grid,
        haz_any_dilated, reach_tsukuba_major_buf, gsi_9m_roads,
    )
    c_non_agri = extract_zones_from_mask(mask_non_agri, "non_agri", *common_args)
    c_white_farm = extract_zones_from_mask(mask_white_farm, "white_farm", *common_args)
    c_aochi_edge = extract_zones_from_mask(mask_aochi_edge, "aochi_edge", *common_args)

    ml_model = None
    ml_model_path = DATA_DIR / "zone_ranker_model.json"
    if HAS_ML_RANKER and ml_model_path.exists():
        try:
            ml_model = json.loads(ml_model_path.read_text(encoding="utf-8"))
        except Exception:
            ml_model = None

    # Stage-1 ML事前選抜: Vision AI へ送る上位40件を切り出す前に、学習済preModelで全300〜400候補をスコアリングして選抜
    if ml_model and predict_pre_ml_probability is not None and (ml_model.get("preModel") or {}).get("active"):
        for cand_list in (c_non_agri, c_white_farm, c_aochi_edge):
            for c in cand_list:
                p_pre = predict_pre_ml_probability(c, ml_model)
                c["mlPreProb"] = p_pre
                if p_pre is not None:
                    c["score"] = int(max(10, min(100, round(c["gisScore"] * 0.60 + (p_pre * 100.0) * 0.40))))

    picked_non_agri = pick_balanced_top(c_non_agri, MAX_NON_AGRI_ZONES)
    picked_white_farm = pick_balanced_top(c_white_farm, MAX_WHITE_FARM_ZONES)
    picked_aochi_edge = pick_balanced_top(c_aochi_edge, MAX_AOCHI_EDGE_ZONES)

    top_cands = picked_non_agri + picked_white_farm + picked_aochi_edge
    fb_sub_records: List[Dict[str, Any]] = []
    fb_check_path = DATA_DIR / "zone_feedback.json"
    if fb_check_path.exists():
        try:
            fb_raw = json.loads(fb_check_path.read_text(encoding="utf-8"))
            fb_sub_records = [
                r for r in (fb_raw.get("records") or [])
                if r.get("subId") == sub["id"] and "農振青地" not in str(r.get("reason") or "")
            ]
            fb_goods = [r for r in fb_sub_records if r.get("ownerLabel") == "good"]
            if fb_goods:
                all_pool = c_non_agri + c_white_farm + c_aochi_edge
                hit_all, hit_top = 0, 0
                top_ids = {id(x) for x in top_cands}
                for gr in fb_goods:
                    gla = float(gr.get("centerLat") or (gr.get("snapshot") or {}).get("centerLat") or 0)
                    gln = float(gr.get("centerLng") or (gr.get("snapshot") or {}).get("centerLng") or 0)
                    gx, gy = TO_PROJ.transform(gln, gla)
                    pool_matches = sorted(
                        all_pool,
                        key=lambda c: math.hypot(TO_PROJ.transform(c["centerLng"], c["centerLat"])[0] - gx, TO_PROJ.transform(c["centerLng"], c["centerLat"])[1] - gy),
                    )
                    best_d = math.hypot(TO_PROJ.transform(pool_matches[0]["centerLng"], pool_matches[0]["centerLat"])[0] - gx, TO_PROJ.transform(pool_matches[0]["centerLng"], pool_matches[0]["centerLat"])[1] - gy) if pool_matches else 1e9
                    if best_d <= 75.0:
                        hit_all += 1
                        if any(math.hypot(TO_PROJ.transform(c["centerLng"], c["centerLat"])[0] - gx, TO_PROJ.transform(c["centerLng"], c["centerLat"])[1] - gy) <= 75.0 for c in top_cands):
                            hit_top += 1
                        elif id(pool_matches[0]) not in top_ids:
                            # GIS安全条件を通過済のオーナー評価OK/希望区画が件数上限のみで漏れた場合は候補枠へ昇格
                            top_cands.append(pool_matches[0])
                            top_ids.add(id(pool_matches[0]))
                    elif gr.get("source") == "owner_map_pin":
                        # 赤丸希望ピン地点: ハザード・建物・道路・青地等のハード除外がない安全な区画(base_ok)のみ局所抽出してVision/ML審査へ送る
                        pr = int(np.clip((max_y - gy) / CELL_M, 0, GRID_N - 1))
                        pc = int(np.clip((gx - min_x) / CELL_M, 0, GRID_N - 1))
                        r0_p, r1_p = max(0, pr - 10), min(GRID_N, pr + 11)
                        c0_p, c1_p = max(0, pc - 10), min(GRID_N, pc + 11)
                        # ピン周辺でハザード・建物・道路・水・青地がない安全セルのみ切り出し（粗いOSM森フラグのみ許容してVision AIに実写真判定させる）
                        safe_for_pin = ((hard_mask & (~H_FOREST_HARD)) == 0) & (~aochi_mask) & (~ta_mask) & circle_mask
                        pin_win = np.zeros((GRID_N, GRID_N), dtype=bool)
                        pin_win[r0_p:r1_p, c0_p:c1_p] = safe_for_pin[r0_p:r1_p, c0_p:c1_p]
                        if int(pin_win.sum()) * CELL_AREA_M2 >= 1100.0:
                            is_farm_pin = bool(((hata_mask | osm_farm_mask) & pin_win).mean() >= 0.5)
                            pin_cands = extract_zones_from_mask(
                                pin_win, "white_farm" if is_farm_pin else "non_agri",
                                transform, cx, cy, min_x, max_y, road_res,
                                binary_dilation(r_std_any, structure=d5), reach_semi_buf, reach_narrow_buf,
                                road_dist_px, slope_deg, elev_grid, soft_mask & (~S_FOREST_SOFT),
                                bldg_50m_map, large_bldg_dist_m, ndvi_grid,
                                haz_any_dilated, binary_dilation(r_std_any, structure=d5), gsi_9m_roads,
                            )
                            for pcand in pin_cands:
                                if ml_model and predict_pre_ml_probability is not None:
                                    pcand["mlPreProb"] = predict_pre_ml_probability(pcand, ml_model)
                                top_cands.append(pcand)
                log(f"  [ML-RECALL] オーナーOK/希望地 自然再現率 ({sub['name']}): GIS候補プール={hit_all}/{len(fb_goods)}件 -> 上位選抜枠={hit_top}/{len(fb_goods)}件 (総候補={len(top_cands)}件)")
        except Exception as e_fb:
            log(f"  [WARN] フィードバック照合スキップ: {e_fb}")
    cat_prio = {"non_agri": 0, "white_farm_hatake": 1, "aochi_edge": 2, "white_farm_ta": 3}
    road_prio = {"standard": 0, "semi_access": 1, "narrow_caution": 2}
    top_cands.sort(key=lambda c: (cat_prio.get(c["agriClass"], 9), road_prio.get(c["roadAccess"], 9), -c["score"], c["routeDistM"]))

    # --- Step H: Phase 2.2 除外理由カラー透過PNG出力 ---
    kept_zone_mask = np.zeros((GRID_N, GRID_N), dtype=bool)
    for c in top_cands:
        cm_k = c.pop("_cellMask", None)
        if cm_k is not None:
            kept_zone_mask |= cm_k
    for c in c_non_agri + c_white_farm + c_aochi_edge:
        c.pop("_cellMask", None)
    exclude_png_path = OUT_DIR / f"{sub['id']}_exclude.png"
    exclude_map_meta = build_exclude_reason_png(
        hard_mask, circle_mask, kept_zone_mask, min_x, max_y,
        min_lng, min_lat, max_lng, max_lat, exclude_png_path,
    )

    # --- Step I: Phase 3-A 高解像度衛星画像 Vision AI 7クラス判定 + Phase 3-B MLモデル適用 ---
    for c in top_cands:
        c["fudeDataMissing"] = bool(fude_failed)
    if HAS_VISION_SCREEN and screen_candidates_with_vision is not None:
        vision_summary = screen_candidates_with_vision(sub["id"], top_cands, session=session)
    else:
        vision_summary = {"enabled": False, "apiKeyConfigured": False, "evaluated": 0, "autoExcluded": 0, "counts": {}}
        for c in top_cands:
            c["visionAI"] = {
                "status": "unknown", "label": "AI_UNKNOWN", "labelJa": "❓ AI未判定(要目視)",
                "shortJa": "AI未判定", "confidence": None, "reason": "Visionモジュール未読込",
                "autoExclude": False, "scoreDelta": 0, "model": "",
            }

    for c in top_cands:
        vai = c.get("visionAI") or {}
        # オーナー検品済区画との整合性保証（確認済NGの軽量モデル誤通過防止 ＆ 確認済OKの冬影等による誤除外防止 ※ESRI新設太陽光は除く）
        if fb_sub_records:
            cla, cln = float(c["centerLat"]), float(c["centerLng"])
            best_fb, best_fb_d = None, 38.0
            for fr in fb_sub_records:
                fla = float(fr.get("centerLat") or (fr.get("snapshot") or {}).get("centerLat") or 0)
                fln = float(fr.get("centerLng") or (fr.get("snapshot") or {}).get("centerLng") or 0)
                fd = math.hypot((cla - fla) * 111320.0, (cln - fln) * 90000.0)
                if fd <= best_fb_d:
                    best_fb_d = fd
                    best_fb = fr
            if best_fb is not None:
                fol = str(best_fb.get("ownerLabel") or "")
                if fol not in ("good", "hold") and not vai.get("autoExclude"):
                    vai["autoExclude"] = True
                    vai["scoreDelta"] = -50
                    vai["reason"] = f"オーナー検品NG反映({best_fb.get('reason') or fol})"[:90]
                elif fol == "good" and vai.get("autoExclude"):
                    is_new_solar = (vai.get("label") == "SOLAR_PLANT" and float(vai.get("confidence") or 0) >= 0.98)
                    if not is_new_solar and "lite" in str(vai.get("model") or "").lower():
                        vai["label"] = "UNUSED_LAND"
                        vai["labelJa"] = "◎ 未使用地(オーナー確認済･更地/草地)"
                        vai["shortJa"] = "未使用地"
                        vai["autoExclude"] = False
                        vai["scoreDelta"] = 4
        adj = c["gisScore"] + int(vai.get("scoreDelta") or 0)
        ml_prob = predict_ml_probability(c, ml_model) if (ml_model and predict_ml_probability) else None
        c["mlProb"] = ml_prob
        if ml_prob is not None:
            adj = round(adj * 0.65 + (ml_prob * 100.0) * 0.35)
        c["score"] = int(max(5, min(100, adj)))

    # AI自動除外ノイズを末尾へ、現役農地(Vision)も非農地本命より後ろへ送り、本命の未使用地を最上位に並べる
    top_cands.sort(key=lambda c: (
        1 if (c.get("visionAI") or {}).get("autoExclude") else 0,
        1 if (c.get("visionAI") or {}).get("label") == "ACTIVE_FARM" else 0,
        0 if c["routeDistM"] <= PRIMARY_RADIUS_M else 1,
        cat_prio.get(c["agriClass"], 9),
        road_prio.get(c["roadAccess"], 9),
        -c["score"],
        c["routeDistM"],
    ))

    total_circle_cells = int(circle_mask.sum())
    final_cells = sum(int(c["areaM2"] / CELL_AREA_M2) for c in top_cands)
    reduction_pct = round((1.0 - (final_cells / max(total_circle_cells, 1))) * 100.0, 1)

    hard_breakdown = {}
    for bit, lbl in HARD_LABELS.items():
        cnt = int((((hard_mask & bit) > 0) & circle_mask).sum())
        if cnt > 0:
            hard_breakdown[lbl] = round(cnt / total_circle_cells * 100.0, 1)

    unknown_flags = []
    if fail_001 or fail_002:
        unknown_flags.append("都市計画/用途地域API一部取得失敗")
    if haz_failed:
        unknown_flags.append("重ねるハザードタイル一部取得失敗")
    if bv["failed"]:
        unknown_flags.append("地理院optimal_bvmap未取得(OSM建物のみで代替)")
    if dem_missing:
        unknown_flags.append("標高DEM一部欠損")
    if fude_failed:
        unknown_flags.append("NARO筆ポリゴン未取得(OSM農地のみで代替)")
    if a12_failed:
        unknown_flags.append("国土数値情報A12未取得(青地判定不可)")
    if ndvi_failed:
        unknown_flags.append("Sentinel-2冬期NDVI未取得(OSM森林のみで代替)")

    features = []
    used_zids: set = set()
    for idx, c in enumerate(top_cands, start=1):
        base_zid = f"Z_{int(round(float(c['centerLat']) * 10000))}_{int(round(float(c['centerLng']) * 10000))}"
        zid = base_zid
        dup_k = 2
        while zid in used_zids:
            zid = f"{base_zid}_{dup_k}"
            dup_k += 1
        used_zids.add(zid)
        props = {
            "featureType": "land_zone", "zoneId": zid, "rank": idx,
            "subId": sub["id"], "subName": sub["name"], "pref": sub["pref"],
            "score": c["score"], "gisScore": c["gisScore"], "mlProb": c.get("mlProb"), "tier": c["tier"],
            "agriClass": c["agriClass"], "agriLabel": c["agriLabel"],
            "tsukubaControlException": bool(c.get("tsukubaControlException", False)),
            "sizeClass": c["sizeClass"], "areaM2": c["areaM2"], "areaTsubo": c["areaTsubo"],
            "maxInscribedDiamM": c["maxInscribedDiamM"], "rectRatio": c["rectRatio"],
            "routeDistM": c["routeDistM"], "roadAccess": c["roadAccess"], "crossingLabels": c["crossingLabels"],
            "footprintGrade": c["footprintGrade"], "footprintLabel": c["footprintLabel"],
            "footprintCoveragePct": c["footprintCoveragePct"], "footprintRoadDistM": c["footprintRoadDistM"],
            "slopeMedianDeg": c["slopeMedianDeg"], "slopeP90Deg": c["slopeP90Deg"],
            "slopeOver5Pct": c["slopeOver5Pct"], "elevDiffM": c["elevDiffM"],
            "bldgCount50m": c["bldgCount50m"],
            "nearestLargeBldgDistM": c.get("nearestLargeBldgDistM"),
            "largeBldgPavedPct": c.get("largeBldgPavedPct", 0.0),
            "largeBldgPavedFlag": c.get("largeBldgPavedFlag", False),
            "forestOsmPct": c["forestOsmPct"],
            "farmOsmPct": c["farmOsmPct"], "winterNdviMedian": c["winterNdviMedian"],
            "hasDistrictPlan": c["hasDistrictPlan"], "solarAdjacent": c["solarAdjacent"],
            "visionAI": c.get("visionAI"),
            "warnings": c["warnings"], "unknownFlags": unknown_flags,
            "centerLat": c["centerLat"], "centerLng": c["centerLng"],
            "hazardNote": "重ねるハザードマップ(洪水/高潮/津波/土砂)区域外(要自治体図最終確認)" if not haz_failed else "ハザードタイル一部未取得(要確認)",
            "sizeNote": "面積基準上の優先候補(3,000㎡未満・要自治体確認)" if c["sizeClass"] == "S" else "分筆・部分取得/開発許可検討候補(道路沿い配置枠参照)",
        }
        features.append({"type": "Feature", "geometry": {"type": "Polygon", "coordinates": c["zoneRings"]}, "properties": props})
        if c["fpRings"]:
            features.append({
                "type": "Feature",
                "geometry": {"type": "Polygon", "coordinates": c["fpRings"]},
                "properties": {"featureType": "dc_footprint", "zoneId": zid, "rank": idx, "footprintGrade": c["footprintGrade"], "footprintLabel": c["footprintLabel"]},
            })

    meta = {
        "subId": sub["id"], "subKey": f"{sub['pref']}::{sub['name']}", "subName": sub["name"],
        "pref": sub["pref"], "lat": lat, "lng": lng,
        "generatedAt": datetime.now(JST).strftime("%Y-%m-%d %H:%M JST"),
        "phase": "phase3_v3.8", "elapsedSec": round(time.time() - t0, 1),
        "candidateCount": len(top_cands),
        "visibleCleanCount": sum(1 for c in top_cands if not (c.get("visionAI") or {}).get("autoExclude")),
        "aiExcludedCount": sum(1 for c in top_cands if (c.get("visionAI") or {}).get("autoExclude")),
        "totalMatchedBeforeCap": len(c_non_agri) + len(c_white_farm) + len(c_aochi_edge),
        "excludeMap": exclude_map_meta,
        "visionSummary": vision_summary,
        "agriCounts": {
            "non_agri": len(picked_non_agri),
            "white_farm": len(picked_white_farm),
            "aochi_edge": len(picked_aochi_edge),
        },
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
        "areaReductionPct": reduction_pct,
        "hardMaskBreakdownPct": hard_breakdown,
        "dataCoverage": {
            "startRoadSnapDistM": road_res["start_dist_m"], "reachableRoadEdges": len(road_res["edges"]),
            "bvmapBldACount": len(bv["blda"]), "osmBldgCount": len(osm_bldgs_proj), "bvmapFailed": bv["failed"],
            "demSource": dem_src, "demMissing": dem_missing,
            "fudeSource": fude_src, "fudeTaCount": len(ta_polys), "fudeHatakeCount": len(hata_polys), "fudeFailed": fude_failed,
            "a12AochiCount": len(aochi_polys), "a12Failed": a12_failed,
            "sentinel2Date": ndvi_date, "ndviFailed": ndvi_failed,
            "gsiHazardFailed": haz_failed,
            "unknownFlags": unknown_flags,
        },
    }
    return {"type": "FeatureCollection", "metadata": meta, "features": features}, meta


def main() -> None:
    if not TEPCO_JSON.exists():
        raise FileNotFoundError(f"変電所マスターが見つかりません: {TEPCO_JSON}")

    raw = json.loads(TEPCO_JSON.read_text(encoding="utf-8"))
    subs = raw.get("substations", []) if isinstance(raw, dict) else raw

    target_str = os.getenv("TARGET_SUBSTATIONS", "長柄変電所,千本桜変電所,福田変電所").strip()
    want_names = [norm_sub_name(x) for x in target_str.split(",") if x.strip()]
    log(f"[SCOUT_ZONES] Phase 2.1 v2.1 開始 | 指定変電所={want_names} | HAS_PMTILES={HAS_PMTILES} | HAS_PYOGRIO={HAS_PYOGRIO}")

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
        hz = best_s.get("hazard") or {}
        log(f"[TARGET] {best_s['pref']} {best_s['name']} (id={best_s['id']}, BN={best_s.get('bottleneckIndex')}, directHazard={hz.get('directHazard')})")

    if not targets:
        log("[ERROR] 処理対象変電所が0件のため終了します")
        return

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    osm_by_sub = extract_osm_for_targets(targets)
    mlit_api_key = os.getenv("MLIT_API_KEY", "").strip()

    index_data = {"updatedAt": "", "phase": "phase3_v3.0", "bySubId": {}, "byKey": {}}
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
        log(f"\n=== [{i}/{len(targets)}] {sub['pref']} {sub['name']} ({sub['id']}) Phase 2.1 解析開始 ===")
        gj, meta = scout_single_substation(sub, osm_by_sub[sub["id"]], session, mlit_api_key)
        out_path = OUT_DIR / f"{sub['id']}.geojson"
        out_path.write_text(json.dumps(gj, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

        file_kb = round(out_path.stat().st_size / 1024.0, 1)
        meta["file"] = f"data/land_zones/{sub['id']}.geojson"
        meta["fileKb"] = file_kb
        index_data["bySubId"][sub["id"]] = meta
        index_data["byKey"][meta["subKey"]] = meta

        dc = meta["dataCoverage"]
        ac = meta["agriCounts"]
        log(
            f"[RESULT] {sub['name']}: 計{meta['candidateCount']}件 (🟢非農地={ac['non_agri']} / 🟡白地農地={ac['white_farm']} / 🟠青地際={ac['aochi_edge']} | "
            f"S={meta['sizeCounts']['S']}/M={meta['sizeCounts']['M']}/L={meta['sizeCounts']['L']}) | "
            f"面積削減率={meta['areaReductionPct']}% ({file_kb}KB, {meta['elapsedSec']}秒)"
        )
        log(
            f"  [DATA] BldA={dc['bvmapBldACount']} / 筆(田={dc['fudeTaCount']},畑={dc['fudeHatakeCount']} [{dc['fudeSource']}]) / "
            f"A12青地={dc['a12AochiCount']} / S2冬期NDVI={dc['sentinel2Date']} / DEM={dc['demSource']} / UNKNOWN={dc['unknownFlags']}"
        )
        log(f"  [HARD内訳%] {meta['hardMaskBreakdownPct']}")
        for ft in gj["features"]:
            p = ft["properties"]
            if p.get("featureType") != "land_zone":
                continue
            vai = p.get("visionAI") or {}
            v_str = f"{vai.get('label','-')}:{vai.get('confidence','-')}({'EX' if vai.get('autoExclude') else 'OK'})"
            log(
                f"  #{p['rank']:02d} [{p['agriClass']}/{p['sizeClass']}] {p['areaM2']}㎡({p['areaTsubo']}坪) "
                f"幅{p['maxInscribedDiamM']}m(整{p['rectRatio']}) | 実道{p['routeDistM']}m({p['roadAccess']}) | "
                f"大型建物:{p.get('nearestLargeBldgDistM','-')}m | NDVI:{p['winterNdviMedian']} | "
                f"AI:{v_str} | 点:{p['score']}(GIS:{p.get('gisScore','-')}) | ({p['centerLat']},{p['centerLng']})"
            )

    index_data["updatedAt"] = datetime.now(JST).strftime("%Y-%m-%d %H:%M JST")
    INDEX_JSON.write_text(json.dumps(index_data, ensure_ascii=False, indent=2), encoding="utf-8")
    log(f"\n[DONE] Phase 2.1 インデックス保存完了: {INDEX_JSON} (累計 {len(index_data['bySubId'])}変電所)")

    # --- データ健全性チェック＆異常時Notice出力 (GitHub Actions警告 + サマリー + JSON) ---
    health_alerts = []
    summary_lines = ["### 🛰 GridScout データ健全性レポート", "| 変電所 | 農水省筆ポリゴン | 森林NDVI | ハザード | 備考 |", "|---|---|---|---|---|"]
    for sub in targets:
        m = index_data["bySubId"].get(sub["id"]) or {}
        dc = m.get("dataCoverage") or {}
        f_ok = not dc.get("fudeFailed")
        n_ok = not dc.get("ndviFailed")
        h_ok = not dc.get("gsiHazardFailed")
        f_txt = f"✅ 田{dc.get('fudeTaCount',0)}/畑{dc.get('fudeHatakeCount',0)}" if f_ok else f"⚠️ 取得失敗({dc.get('fudeSource','-')})"
        n_txt = f"✅ {dc.get('sentinel2Date','-')}" if n_ok else "⚠️ 取得失敗"
        h_txt = "✅ 正常" if h_ok else "⚠️ 一部失敗"
        u_txt = " / ".join(dc.get("unknownFlags") or []) or "-"
        summary_lines.append(f"| {sub['name']} | {f_txt} | {n_txt} | {h_txt} | {u_txt} |")
        if not f_ok or not n_ok or not h_ok:
            msg = f"{sub['name']}: 筆={f_txt}, NDVI={n_txt}, ハザード={h_txt}"
            health_alerts.append(msg)
            print(f"::warning title=GridScout データ取得異常Notice::{msg}", flush=True)

    gh_summary = os.getenv("GITHUB_STEP_SUMMARY", "").strip()
    if gh_summary:
        try:
            with open(gh_summary, "a", encoding="utf-8") as sf:
                sf.write("\n".join(summary_lines) + "\n\n")
                if health_alerts:
                    sf.write("> [!WARNING]\n> **外部データ取得異常を検知しました**:\n" + "\n".join(f"> - {a}" for a in health_alerts) + "\n\n")
        except Exception:
            pass
    try:
        health_path = DATA_DIR / "data_health_notice.json"
        health_path.write_text(json.dumps({
            "updatedAt": index_data["updatedAt"],
            "alertCount": len(health_alerts),
            "alerts": health_alerts,
            "checkedSubstations": [s["name"] for s in targets],
        }, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


if __name__ == "__main__":
    main()
# === END: scripts/scout_zones.py ===
