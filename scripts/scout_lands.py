#!/usr/bin/env python3
"""GridScout 6.6kV v6.0 (Step 1-B) - 1.5km実道路限定＋M6物理ルート交差判定＋土地ピン単位ボトルネック統合＋未スキャン自動スキップ"""
import argparse, base64, gc, gzip, heapq, io, json, math, os, re, subprocess, sys, time, warnings, zipfile
from collections import deque
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.parse import urljoin
import requests

SCOUT_VERSION = "v6.0"
DATA_DIR = Path("data")
CACHE_DIR = Path(".osm_cache")
TEPCO_JSON = DATA_DIR / "tepco_latest.json"
OUT_JSON = DATA_DIR / "land_candidates.json"
JST = timezone(timedelta(hours=9))
SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "GridScout66kV-LandScout/6.0 (+https://github.com/875tokaemta/gridscout-tepco)"})

MAX_RADIUS_M = 1500.0
ROUTE_CROP_RADIUS_M = 2000.0
MIN_RADIUS_M = 0.0
MIN_AREA_SQM = 1000.0  # 約303坪（コンテナ型DC最小規模）
TARGET_TOTAL_PINS = 10

PREF_CODES = {
    "北海道": "01", "青森県": "02", "岩手県": "03", "宮城県": "04", "秋田県": "05",
    "山形県": "06", "福島県": "07", "茨城県": "08", "栃木県": "09", "群馬県": "10",
    "埼玉県": "11", "千葉県": "12", "東京都": "13", "神奈川県": "14", "新潟県": "15",
    "富山県": "16", "石川県": "17", "福井県": "18", "山梨県": "19", "長野県": "20",
    "岐阜県": "21", "静岡県": "22", "愛知県": "23", "三重県": "24", "滋賀県": "25",
    "京都府": "26", "大阪府": "27", "兵庫県": "28", "奈良県": "29", "和歌山県": "30",
    "鳥取県": "31", "島根県": "32", "岡山県": "33", "広島県": "34", "山口県": "35",
    "徳島県": "36", "香川県": "37", "愛媛県": "38", "高知県": "39", "福岡県": "40",
    "佐賀県": "41", "長崎県": "42", "熊本県": "43", "大分県": "44", "宮崎県": "45",
    "鹿児島県": "46", "沖縄県": "47",
}

PBF_URLS = {
    "kanto": "https://download.geofabrik.de/asia/japan/kanto-latest.osm.pbf",
    "chubu": "https://download.geofabrik.de/asia/japan/chubu-latest.osm.pbf",
    "tohoku": "https://download.geofabrik.de/asia/japan/tohoku-latest.osm.pbf",
}

MOJ_MVT_URLS = [
    "https://tiles.kmproj.com/mojxml/2025/{z}/{x}/{y}.mvt",
]
MOJ_PMTILES_URLS = [
    "https://habs.rad.naro.jp/spatial_data/amx/a.pmtiles",
    "https://data.source.coop/smartmaps/amx-2024-04/MojMap_amx_2024.pmtiles",
]
MAFF_PMTILES_URLS = [
    "https://zksdx.org/map/opendata/maff/fude_polygon/tiles/maff-fude-2024_z14-17.pmtiles",
]
MAFF_FGB_LIST_URL = "https://www.maff.go.jp/j/tokei/census/shuraku_data/2025/mb/"
KSJ_A12_DIRECT_TMPL = "https://nlftp.mlit.go.jp/ksj/gml/data/A12/A12-15/A12-15_{code}_GML.zip"
KSJ_A12_LIST_URLS = [
    "https://nlftp.mlit.go.jp/ksj/gml/datalist/KsjTmplt-A12-2015.html",
    "https://nlftp.mlit.go.jp/ksj/gml/datalist/KsjTmplt-A12-v2_1.html",
]
KSJ_A29_DIRECT_TMPLS = [
    "https://nlftp.mlit.go.jp/ksj/gml/data/A29/A29-19/A29-19_{code}_GML.zip",
    "https://nlftp.mlit.go.jp/ksj/gml/data/A29/A29-11/A29-11_{code}_GML.zip",
]
KSJ_A29_LIST_URLS = [
    "https://nlftp.mlit.go.jp/ksj/gml/datalist/KsjTmplt-A29-v2_1.html",
    "https://nlftp.mlit.go.jp/ksj/gml/datalist/KsjTmplt-A29.html",
]
KSJ_A09_DIRECT_TMPLS = [
    "https://nlftp.mlit.go.jp/ksj/gml/data/A09/A09-18/A09-18_{code}_GML.zip",
    "https://nlftp.mlit.go.jp/ksj/gml/data/A09/A09-11/A09-11_{code}_GML.zip",
]
KSJ_A09_LIST_URLS = [
    "https://nlftp.mlit.go.jp/ksj/gml/datalist/KsjTmplt-A09.html",
]

A29_CODE_MAP = {
    "1": "第一種低層住居専用地域", "01": "第一種低層住居専用地域",
    "2": "第二種低層住居専用地域", "02": "第二種低層住居専用地域",
    "3": "第一種中高層住居専用地域", "03": "第一種中高層住居専用地域",
    "4": "第二種中高層住居専用地域", "04": "第二種中高層住居専用地域",
    "5": "第一種住居地域", "05": "第一種住居地域",
    "6": "第二種住居地域", "06": "第二種住居地域",
    "7": "準住居地域", "07": "準住居地域",
    "8": "近隣商業地域", "08": "近隣商業地域",
    "9": "商業地域", "09": "商業地域",
    "10": "準工業地域",
    "11": "工業地域",
    "12": "工業専用地域",
    "21": "田園住居地域",
}

GOOD_HW = {"trunk", "primary", "secondary", "tertiary", "unclassified", "residential"}
WIDE_HW = {"trunk", "primary", "secondary", "tertiary"}
# 6.6kV配電線ルート探索に使用する公道種別（motorway / steps / footway / path / cycleway等は厳格除外）
ROUTABLE_HW = {
    "trunk", "trunk_link", "primary", "primary_link", "secondary", "secondary_link",
    "tertiary", "tertiary_link", "unclassified", "residential", "living_street", "road", "service", "track",
}
PRIVATE_ACCESS = {"private", "no", "customers", "agricultural", "forestry"}
EXCLUDE_SERVICE_SUBTYPE = {"parking_aisle", "driveway", "drive-through", "emergency_access"}
RIVER_WATERWAYS = {"river", "canal"}
RAIL_TYPES = {"rail", "narrow_gauge", "light_rail", "monorail", "tram", "funicular"}
TUNNEL_YES_VALS = {"yes", "building_passage", "avalanche_protector", "culvert", "flooded"}

FARM_LU = {"farmland", "farmyard", "orchard", "vineyard", "greenhouse_horticulture", "meadow", "allotments"}
EX_LU = {
    "residential", "forest", "cemetery", "military", "reservoir", "basin", "railway",
    "education", "religious", "recreation_ground", "village_green", "garages", "commercial", "retail",
}
EX_NAT = {"wood", "water", "wetland", "cliff", "scrub"}
EX_LEIS = {"golf_course", "pitch", "stadium", "sports_centre", "park", "playground", "track", "swimming_pool", "garden", "nature_reserve", "marina", "ice_rink"}
EX_AMEN = {"parking", "parking_space", "school", "university", "college", "kindergarten", "hospital", "clinic", "place_of_worship", "grave_yard", "fuel", "community_centre", "townhall"}
TARGET_LU = {"brownfield", "construction", "quarry", "depot", "landfill", "greenfield"}

HAZARD_LAYERS = [
    ("洪水浸水想定", "https://disaportaldata.gsi.go.jp/raster/01_flood_l2_shinsuishin_data/{z}/{x}/{y}.png"),
    ("土砂(土石流)", "https://disaportaldata.gsi.go.jp/raster/05_dosekiryukeikaikuiki/{z}/{x}/{y}.png"),
    ("土砂(急傾斜)", "https://disaportaldata.gsi.go.jp/raster/05_kyukeishakeikaikuiki/{z}/{x}/{y}.png"),
    ("土砂(地すべり)", "https://disaportaldata.gsi.go.jp/raster/05_jisuberikeikaikuiki/{z}/{x}/{y}.png"),
    ("津波浸水想定", "https://disaportaldata.gsi.go.jp/raster/04_tsunami_newlegend_data/{z}/{x}/{y}.png"),
]
PREFERRED_GEMINI_MODELS = [
    "gemini-3.5-flash-lite",
    "gemini-3.6-flash",
    "gemini-3.8-flash",
    "gemini-3.1-flash-lite",
]


def ensure_deps():
    pkgs = []
    for mod, pkg in (
        ("osmium", "osmium"),
        ("mapbox_vector_tile", "mapbox-vector-tile"),
        ("PIL", "pillow"),
        ("pmtiles", "pmtiles"),
        ("shapely", "shapely"),
        ("pyogrio", "pyogrio"),
    ):
        try:
            __import__(mod)
        except ImportError:
            pkgs.append(pkg)
    if pkgs:
        print(f"[INFO] 依存パッケージをインストール中: {pkgs}")
        subprocess.check_call([sys.executable, "-m", "pip", "install", "-q", *pkgs])
    import osmium, mapbox_vector_tile
    from PIL import Image, ImageDraw, ImageFont
    from pmtiles.reader import Reader as PmReader
    from shapely import wkb as shapely_wkb
    from shapely.geometry import Point, Polygon, LineString, box
    from shapely.ops import unary_union, transform as shapely_transform
    from shapely.strtree import STRtree
    try:
        import pyogrio
    except Exception:
        pyogrio = None
    return {
        "osmium": osmium, "mvt": mapbox_vector_tile,
        "Image": Image, "ImageDraw": ImageDraw, "ImageFont": ImageFont,
        "PmReader": PmReader, "pyogrio": pyogrio, "wkb": shapely_wkb,
        "Point": Point, "Polygon": Polygon, "LineString": LineString,
        "box": box, "unary_union": unary_union, "transform": shapely_transform, "STRtree": STRtree,
    }


def sub_regions_for_pbf(sub):
    """osmRegionを優先しつつ、関東・中部境界帯の変電所は両PBFをマージして欠損防止"""
    pref = sub.get("pref", "")
    reg = sub.get("osmRegion")
    if reg not in ("kanto", "chubu", "tohoku"):
        if "福島" in pref:
            reg = "tohoku"
        elif any(k in pref for k in ("新潟", "長野", "山梨", "静岡")):
            reg = "chubu"
        else:
            reg = "kanto"
    regs = [reg]
    try:
        la, lo = float(sub.get("lat", 0)), float(sub.get("lng", 0))
        if reg in ("kanto", "chubu") and (34.80 <= la <= 36.20) and (138.80 <= lo <= 139.25):
            other = "chubu" if reg == "kanto" else "kanto"
            if other not in regs:
                regs.append(other)
    except Exception:
        pass
    return regs


def get_pref_code(pref_name):
    p = str(pref_name or "").strip()
    if p in PREF_CODES:
        return PREF_CODES[p]
    for k, v in PREF_CODES.items():
        if p and (p in k or k.rstrip("都府県") == p):
            return v
    return None


def download_pbf(region):
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    dst = CACHE_DIR / f"{region}-latest.osm.pbf"
    if dst.exists() and dst.stat().st_size > 10_000_000:
        print(f"[INFO] キャッシュ済み地図データを使用 ({region}): {dst.stat().st_size / (1024 * 1024):.1f} MB (0秒)")
        return dst
    url = PBF_URLS[region]
    tmp = CACHE_DIR / f"{region}-latest.osm.pbf.part"
    for attempt in range(1, 4):
        try:
            t0 = time.time()
            print(f"[INFO] 地図データ取得中 ({region}): {url}")
            downloaded, next_log = 0, 100 * 1024 * 1024
            with SESSION.get(url, stream=True, timeout=(15, 180)) as r:
                r.raise_for_status()
                with open(tmp, "wb") as f:
                    for chunk in r.iter_content(chunk_size=1024 * 1024):
                        if chunk:
                            f.write(chunk)
                            downloaded += len(chunk)
                            if downloaded >= next_log:
                                print(f"  ... {downloaded / (1024 * 1024):.0f} MB 取得済 ({time.time() - t0:.0f}秒)")
                                next_log += 100 * 1024 * 1024
            tmp.replace(dst)
            print(f"[INFO] 地図データ取得完了 ({region}): {dst.stat().st_size / (1024 * 1024):.1f} MB ({time.time() - t0:.1f}秒)")
            return dst
        except Exception as e:
            print(f"[WARN] PBFダウンロード失敗 (試行{attempt}): {e}")
            time.sleep(2)
    raise RuntimeError(f"PBFダウンロードに失敗しました: {url}")


def haversine_m(lat1, lng1, lat2, lng2):
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin(math.radians(lat2 - lat1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lng2 - lng1) / 2) ** 2
    return 2.0 * r * math.asin(math.sqrt(a))


def latlng_to_tile(lat, lng, z):
    n = 2 ** z
    xf = (lng + 180.0) / 360.0 * n
    lr = math.radians(lat)
    yf = (1.0 - math.log(math.tan(lr) + 1.0 / math.cos(lr)) / math.pi) / 2.0 * n
    tx, ty = int(xf), int(yf)
    return tx, ty, min(255, max(0, int((xf - tx) * 256))), min(255, max(0, int((yf - ty) * 256)))


def tile_range_for_radius(lat, lng, radius_m, z):
    dla = radius_m / 111320.0
    dlo = radius_m / (111320.0 * max(0.2, math.cos(math.radians(lat))))
    tx1, ty1, _, _ = latlng_to_tile(lat + dla, lng - dlo, z)
    tx2, ty2, _, _ = latlng_to_tile(lat - dla, lng + dlo, z)
    return range(min(tx1, tx2), max(tx1, tx2) + 1), range(min(ty1, ty2), max(ty1, ty2) + 1)


def tile_px_to_latlng(tx, ty, px, py, extent, z):
    n = 2 ** z
    xf, yf = tx + px / extent, ty + py / extent
    lng = xf / n * 360.0 - 180.0
    lat = math.degrees(math.atan(math.sinh(math.pi * (1.0 - 2.0 * yf / n))))
    return lat, lng


class LocalMetricProj:
    def __init__(self, lat0, lng0):
        self.lat0 = lat0
        self.lng0 = lng0
        self.m_lat = 111320.0
        self.m_lon = 111320.0 * max(0.2, math.cos(math.radians(lat0)))

    def to_m(self, lat, lng):
        return (lng - self.lng0) * self.m_lon, (lat - self.lat0) * self.m_lat

    def to_ll(self, x, y):
        return self.lat0 + y / self.m_lat, self.lng0 + x / self.m_lon


def decode_mvt_bytes(mvt_mod, raw):
    if not raw:
        return {}
    if len(raw) >= 2 and raw[0] == 0x1F and raw[1] == 0x8B:
        raw = gzip.decompress(raw)
    return mvt_mod.decode(raw, default_options={"y_coord_down": True})


def ring_to_m_poly(Polygon, proj, tx, ty, extent, z, coords):
    if not coords or len(coords[0]) < 3:
        return None
    ext = [proj.to_m(*tile_px_to_latlng(tx, ty, p[0], p[1], extent, z)) for p in coords[0]]
    holes = []
    for hr in coords[1:]:
        if len(hr) >= 3:
            holes.append([proj.to_m(*tile_px_to_latlng(tx, ty, p[0], p[1], extent, z)) for p in hr])
    try:
        g = Polygon(ext, holes)
        if not g.is_valid:
            g = g.buffer(0)
        return g if (not g.is_empty and g.area > 0) else None
    except Exception:
        return None


def mvt_layer_polygons(Polygon, proj, tx, ty, z, layer):
    out = []
    extent = float(layer.get("extent", 4096) or 4096)
    for feat in layer.get("features", []):
        geom = feat.get("geometry") or {}
        gtype, coords = geom.get("type"), geom.get("coordinates") or []
        props = feat.get("properties") or {}
        if gtype == "Polygon":
            g = ring_to_m_poly(Polygon, proj, tx, ty, extent, z, coords)
            if g is not None:
                out.append((g, props))
        elif gtype == "MultiPolygon":
            for poly_coords in coords:
                g = ring_to_m_poly(Polygon, proj, tx, ty, extent, z, poly_coords)
                if g is not None:
                    out.append((g, props))
    return out


def tree_hits(tree, geom_list, target_geom):
    if tree is None:
        return []
    hits = tree.query(target_geom)
    return [h if hasattr(h, "geom_type") else geom_list[int(h)] for h in hits]


def wgs_geom_to_metric(deps, g_wgs, proj):
    if g_wgs is None or g_wgs.is_empty:
        return []
    minx, miny, _, _ = g_wgs.bounds
    swap = (minx < 60.0 and miny > 100.0)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        if swap:
            g_m = deps["transform"](lambda x, y, z=None: proj.to_m(x, y), g_wgs)
        else:
            g_m = deps["transform"](lambda x, y, z=None: proj.to_m(y, x), g_wgs)
    if not g_m.is_valid:
        g_m = g_m.buffer(0)
    if g_m.is_empty:
        return []
    if g_m.geom_type == "Polygon":
        return [g_m]
    if g_m.geom_type == "MultiPolygon":
        return [sub for sub in g_m.geoms if not sub.is_empty]
    return []


class RemotePmtilesSource:
    def __init__(self, PmReader, url):
        self.url = url
        self.PmReader = PmReader
        self.range_cache = {}
        self.reader = None
        self.failed = False
        self.meta = None
        self.header = None
        self.logged_err = False

    def _get_bytes(self, offset, length):
        key = (offset, length)
        if key in self.range_cache:
            return self.range_cache[key]
        last_err = None
        for _ in range(2):
            try:
                r = SESSION.get(
                    self.url,
                    headers={"Range": f"bytes={offset}-{offset + length - 1}"},
                    timeout=18,
                )
                if r.status_code in (200, 206):
                    data = r.content
                    if len(self.range_cache) < 256 and length <= 512_000:
                        self.range_cache[key] = data
                    return data
                last_err = f"HTTP {r.status_code}"
            except Exception as e:
                last_err = str(e)
                time.sleep(0.5)
        raise RuntimeError(f"PMTiles range read failed ({last_err}): {self.url}")

    def init_reader(self):
        if self.reader is not None:
            return True
        if self.failed:
            return False
        try:
            rd = self.PmReader(self._get_bytes)
            self.header = rd.header() or {}
            self.meta = rd.metadata() or {}
            self.reader = rd
            return True
        except Exception as e:
            self.failed = True
            if not self.logged_err:
                self.logged_err = True
                print(f"    [WARN] PMTiles接続スキップ ({self.url.split('/')[-1]}): {e}")
            return False

    def get_tile(self, z, tx, ty):
        if not self.init_reader():
            return None
        try:
            return self.reader.get(z, tx, ty)
        except Exception:
            return None


class MojParcelClient:
    def __init__(self, deps):
        self.deps = deps
        self.mvt = deps["mvt"]
        self.Polygon = deps["Polygon"]
        self.unary_union = deps["unary_union"]
        self.pm_sources = [RemotePmtilesSource(deps["PmReader"], u) for u in MOJ_PMTILES_URLS]
        self.mvt_dead = set()
        self.tile_cache = {}

    def _fetch_mvt_tile(self, z, tx, ty):
        key = ("moj", z, tx, ty)
        if key in self.tile_cache:
            return self.tile_cache[key]
        decoded = None
        for tmpl in MOJ_MVT_URLS:
            if tmpl in self.mvt_dead:
                continue
            try:
                r = SESSION.get(tmpl.format(z=z, x=tx, y=ty), timeout=8)
                if r.status_code == 200 and r.content:
                    decoded = decode_mvt_bytes(self.mvt, r.content)
                    break
                elif r.status_code >= 500:
                    self.mvt_dead.add(tmpl)
            except Exception:
                self.mvt_dead.add(tmpl)
        if decoded is None:
            for src in self.pm_sources:
                raw = src.get_tile(z, tx, ty)
                if raw:
                    try:
                        decoded = decode_mvt_bytes(self.mvt, raw)
                        break
                    except Exception:
                        pass
        self.tile_cache[key] = decoded
        if len(self.tile_cache) > 600:
            self.tile_cache.clear()
        return decoded

    def get_parcels_in_radius(self, sub_lat, sub_lng, proj, radius_m=MAX_RADIUS_M):
        z = 16
        tx_rng, ty_rng = tile_range_for_radius(sub_lat, sub_lng, radius_m, z)
        grouped = {}
        anon_list = []
        seen_layers = set()
        for tx in tx_rng:
            for ty in ty_rng:
                dec = self._fetch_mvt_tile(z, tx, ty)
                if not dec:
                    continue
                for lname, layer in dec.items():
                    if lname in ("daihyo", "mesh", "label"):
                        continue
                    polys = mvt_layer_polygons(self.Polygon, proj, tx, ty, z, layer)
                    if polys:
                        seen_layers.add(lname)
                    for g, props in polys:
                        pid = props.get("global_id") or props.get("筆id") or props.get("筆ID") or props.get("id")
                        chiban = str(props.get("地番") or props.get("chiban") or "").strip()
                        oaza = str(props.get("大字名") or props.get("町丁目名") or "").strip()
                        label = f"{oaza}{chiban}".strip()
                        if pid is not None:
                            gk = (str(pid), label)
                            grouped.setdefault(gk, []).append(g)
                        else:
                            anon_list.append((g, label))

        parcels = []
        for (pid, label), geoms in grouped.items():
            try:
                g = self.unary_union(geoms) if len(geoms) > 1 else geoms[0]
                for sub_g in (list(g.geoms) if g.geom_type == "MultiPolygon" else [g]):
                    if sub_g.area >= 120:
                        parcels.append({"id": pid, "label": label, "geom": sub_g, "area": sub_g.area})
            except Exception:
                pass
        for idx, (g, label) in enumerate(anon_list):
            if g.area >= 120:
                parcels.append({"id": f"anon_{idx}", "label": label, "geom": g, "area": g.area})
        return parcels, sorted(seen_layers)


class MaffFudeClient:
    def __init__(self, deps):
        self.deps = deps
        self.mvt = deps["mvt"]
        self.Polygon = deps["Polygon"]
        self.pyogrio = deps["pyogrio"]
        self.wkb = deps["wkb"]
        self.pm_sources = [RemotePmtilesSource(deps["PmReader"], u) for u in MAFF_PMTILES_URLS]
        self.active_src = None
        self.pm_disabled = False
        self.tile_cache = {}
        self.fgb_list_html = None
        self.pref_fgb_ready = {}

    def _fetch_pm_tile(self, z, tx, ty):
        key = ("maff", z, tx, ty)
        if key in self.tile_cache:
            return self.tile_cache[key]
        decoded = None
        sources = [self.active_src] if self.active_src else self.pm_sources
        for src in sources:
            raw = src.get_tile(z, tx, ty)
            if raw:
                try:
                    decoded = decode_mvt_bytes(self.mvt, raw)
                    self.active_src = src
                    break
                except Exception:
                    pass
        self.tile_cache[key] = decoded
        if len(self.tile_cache) > 400:
            self.tile_cache.clear()
        return decoded

    def _ensure_official_fgb(self, pref_code):
        if not pref_code or not self.pyogrio:
            return []
        if pref_code in self.pref_fgb_ready:
            return self.pref_fgb_ready[pref_code]

        pdir = CACHE_DIR / "maff_fgb" / pref_code
        pdir.mkdir(parents=True, exist_ok=True)
        existing = sorted(list(pdir.rglob("*.fgb")) + list(pdir.rglob("*.geojson")))
        if existing:
            self.pref_fgb_ready[pref_code] = existing
            return existing

        try:
            if self.fgb_list_html is None:
                r = SESSION.get(MAFF_FGB_LIST_URL, timeout=20)
                r.raise_for_status()
                self.fgb_list_html = r.text
            hrefs = re.findall(r'href=["\']([^"\']+)["\']', self.fgb_list_html, re.I)
            matches = [
                urljoin(MAFF_FGB_LIST_URL, h)
                for h in hrefs
                if re.search(rf'(?:_|/){pref_code}(?:_[^/]*)?\.zip(?:\.\d{{3}})?$', h, re.I)
            ]
            if not matches:
                print(f"    [WARN] 農水省公式ページに県コード{pref_code}のZIPリンクが見つかりません")
                self.pref_fgb_ready[pref_code] = []
                return []

            groups = {}
            for u in matches:
                base = re.sub(r'\.\d{3}$', '', u)
                groups.setdefault(base, []).append(u)
            best_base = sorted(groups.keys())[-1]
            part_urls = sorted(groups[best_base])
            print(f"    [INFO] 農水省公式 筆ポリゴン取得中 (県コード{pref_code}, {len(part_urls)}ファイル)...")

            zip_path = pdir / f"maff_{pref_code}.zip"
            with open(zip_path, "wb") as out_f:
                for u in part_urls:
                    with SESSION.get(u, stream=True, timeout=(15, 120)) as resp:
                        resp.raise_for_status()
                        for ch in resp.iter_content(chunk_size=512 * 1024):
                            if ch:
                                out_f.write(ch)
            with zipfile.ZipFile(zip_path, "r") as zf:
                zf.extractall(pdir)
            zip_path.unlink(missing_ok=True)
            files = sorted(list(pdir.rglob("*.fgb")) + list(pdir.rglob("*.geojson")))
            print(f"    [INFO] 農水省公式 筆ポリゴン展開完了 (県コード{pref_code}): {len(files)}ファイル")
            self.pref_fgb_ready[pref_code] = files
            return files
        except Exception as e:
            print(f"    [WARN] 農水省公式 筆ポリゴン取得失敗 (県コード{pref_code}): {e}")
            self.pref_fgb_ready[pref_code] = []
            return []

    def get_farmlands_in_radius(self, sub_lat, sub_lng, pref_name, proj, radius_m=MAX_RADIUS_M):
        farms = []
        source_used = "none"

        if not self.pm_disabled:
            for z_try in (15, 14):
                tx_rng, ty_rng = tile_range_for_radius(sub_lat, sub_lng, radius_m, z_try)
                for tx in tx_rng:
                    for ty in ty_rng:
                        dec = self._fetch_pm_tile(z_try, tx, ty)
                        if not dec:
                            continue
                        for _, layer in dec.items():
                            for g, _ in mvt_layer_polygons(self.Polygon, proj, tx, ty, z_try, layer):
                                if g.area >= 50:
                                    farms.append(g)
                if farms:
                    source_used = f"pmtiles_z{z_try}"
                    break
            if not farms and all(s.failed for s in self.pm_sources):
                self.pm_disabled = True

        if not farms:
            pref_code = get_pref_code(pref_name)
            files = self._ensure_official_fgb(pref_code)
            if files and self.pyogrio:
                dla = (radius_m + 150.0) / 111320.0
                dlo = (radius_m + 150.0) / (111320.0 * max(0.2, math.cos(math.radians(sub_lat))))
                bbox = (sub_lng - dlo, sub_lat - dla, sub_lng + dlo, sub_lat + dla)
                for fp in files:
                    try:
                        _, _, geometries, _ = self.pyogrio.raw.read(str(fp), bbox=bbox)
                        for wb in geometries:
                            if wb is None:
                                continue
                            g_wgs = self.wkb.loads(bytes(wb))
                            for gm in wgs_geom_to_metric(self.deps, g_wgs, proj):
                                if gm.area >= 50:
                                    farms.append(gm)
                    except Exception:
                        pass
                if farms:
                    source_used = "maff_official_fgb"

        return farms, source_used


class KsjAgriZoneClient:
    """国土数値情報 A12（農業地域・農用地区域＝青地）取得クライアント"""
    def __init__(self, deps):
        self.deps = deps
        self.pyogrio = deps["pyogrio"]
        self.wkb = deps["wkb"]
        self.pref_ready = {}

    def _ensure_a12_files(self, pref_code):
        if not pref_code or not self.pyogrio:
            return []
        if pref_code in self.pref_ready:
            return self.pref_ready[pref_code]
        adir = CACHE_DIR / "ksj_a12" / pref_code
        adir.mkdir(parents=True, exist_ok=True)
        existing_shp = sorted(adir.rglob("*.shp"))
        existing = existing_shp if existing_shp else sorted(list(adir.rglob("*.gml")) + list(adir.rglob("*.geojson")))
        if existing:
            self.pref_ready[pref_code] = existing
            return existing

        urls = [KSJ_A12_DIRECT_TMPL.format(code=pref_code)]
        try:
            for lurl in KSJ_A12_LIST_URLS:
                try:
                    r = SESSION.get(lurl, timeout=15)
                    if r.status_code == 200 and r.text:
                        hrefs = re.findall(r'href=["\']([^"\']+)["\']', r.text, re.I)
                        for h in hrefs:
                            if re.search(rf'A12-\d+_{pref_code}(?:_GML)?\.zip$', h, re.I):
                                urls.append(urljoin(lurl, h))
                        break
                except Exception:
                    pass
        except Exception:
            pass

        for u in dict.fromkeys(urls):
            try:
                r = SESSION.get(u, timeout=30)
                if r.status_code != 200 or len(r.content) < 5000:
                    continue
                zp = adir / "a12.zip"
                zp.write_bytes(r.content)
                with zipfile.ZipFile(zp, "r") as zf:
                    zf.extractall(adir)
                zp.unlink(missing_ok=True)
                shps = sorted(adir.rglob("*.shp"))
                files = shps if shps else sorted(list(adir.rglob("*.gml")) + list(adir.rglob("*.geojson")))
                if files:
                    print(f"    [INFO] 国交省 農業地域(A12)取得完了 (県コード{pref_code}): {len(files)}ファイル")
                    self.pref_ready[pref_code] = files
                    return files
            except Exception:
                pass
        self.pref_ready[pref_code] = []
        return []

    def get_aoji_zones_in_radius(self, sub_lat, sub_lng, pref_name, proj, radius_m=MAX_RADIUS_M + 200.0):
        pref_code = get_pref_code(pref_name)
        files = self._ensure_a12_files(pref_code)
        if not files or not self.pyogrio:
            return [], False
        dla = radius_m / 111320.0
        dlo = radius_m / (111320.0 * max(0.2, math.cos(math.radians(sub_lat))))
        bbox = (sub_lng - dlo, sub_lat - dla, sub_lng + dlo, sub_lat + dla)

        aoji_polys = []
        all_recs = []
        for fp in files:
            for enc in (None, "cp932", "utf-8"):
                try:
                    kw = {"bbox": bbox}
                    if enc:
                        kw["encoding"] = enc
                    meta, _, geometries, fields = self.pyogrio.raw.read(str(fp), **kw)
                    fnames = list(meta.get("fields", []))
                    for i, wb in enumerate(geometries):
                        if wb is None:
                            continue
                        vals = [str(fields[c][i]) for c in range(len(fields))]
                        all_recs.append((wb, fnames, vals))
                    break
                except Exception:
                    continue

        if not all_recs:
            return [], True

        for wb, fnames, vals in all_recs:
            joined = " ".join(vals)
            is_aoji = ("農用" in joined)
            if not is_aoji:
                for fn, v in zip(fnames, vals):
                    if any(k in fn for k in ("003", "区分", "type", "Type", "layer")):
                        if str(v).strip() in ("2", "02", "12", "21"):
                            is_aoji = True
                            break
            if is_aoji:
                try:
                    g_wgs = self.wkb.loads(bytes(wb))
                    aoji_polys.extend(wgs_geom_to_metric(self.deps, g_wgs, proj))
                except Exception:
                    pass
        return aoji_polys, True


class KsjZoningClient:
    """国土数値情報 A29(用途地域) & A09(都市地域/市街化調整区域) 照合クライアント"""
    def __init__(self, deps):
        self.deps = deps
        self.pyogrio = deps["pyogrio"]
        self.wkb = deps["wkb"]
        self.cache = {}

    def _ensure_files(self, kind, pref_code, direct_tmpls, list_urls, fname_pat):
        ckey = (kind, pref_code)
        if not pref_code or not self.pyogrio:
            return []
        if ckey in self.cache:
            return self.cache[ckey]

        zdir = CACHE_DIR / f"ksj_{kind}" / pref_code
        zdir.mkdir(parents=True, exist_ok=True)
        shps = sorted(zdir.rglob("*.shp"))
        existing = shps if shps else sorted(list(zdir.rglob("*.gml")) + list(zdir.rglob("*.geojson")))
        if existing:
            self.cache[ckey] = existing
            return existing

        urls = [t.format(code=pref_code) for t in direct_tmpls]
        for lurl in list_urls:
            try:
                r = SESSION.get(lurl, timeout=15)
                if r.status_code == 200 and r.text:
                    hrefs = re.findall(r'href=["\']([^"\']+)["\']', r.text, re.I)
                    found = [urljoin(lurl, h) for h in hrefs if re.search(fname_pat.format(code=pref_code), h, re.I)]
                    for u in sorted(found, reverse=True):
                        urls.append(u)
                    if found:
                        break
            except Exception:
                pass

        for u in dict.fromkeys(urls):
            try:
                r = SESSION.get(u, timeout=35)
                if r.status_code != 200 or len(r.content) < 5000:
                    continue
                zp = zdir / f"{kind}.zip"
                zp.write_bytes(r.content)
                with zipfile.ZipFile(zp, "r") as zf:
                    zf.extractall(zdir)
                zp.unlink(missing_ok=True)
                shps = sorted(zdir.rglob("*.shp"))
                files = shps if shps else sorted(list(zdir.rglob("*.gml")) + list(zdir.rglob("*.geojson")))
                if files:
                    print(f"    [INFO] 国交省 {kind.upper()}取得完了 (県コード{pref_code}): {len(files)}ファイル")
                    self.cache[ckey] = files
                    return files
            except Exception:
                pass
        self.cache[ckey] = []
        return []

    def _read_bbox(self, files, bbox):
        recs = []
        for fp in files:
            for enc in (None, "cp932", "utf-8"):
                try:
                    kw = {"bbox": bbox}
                    if enc:
                        kw["encoding"] = enc
                    meta, _, geometries, fields = self.pyogrio.raw.read(str(fp), **kw)
                    fnames = list(meta.get("fields", []))
                    for i, wb in enumerate(geometries):
                        if wb is None:
                            continue
                        vals = [str(fields[c][i]) if fields[c][i] is not None else "" for c in range(len(fields))]
                        recs.append((wb, fnames, vals))
                    break
                except Exception:
                    continue
        return recs

    def get_zoning_in_radius(self, sub_lat, sub_lng, pref_name, proj, radius_m=MAX_RADIUS_M + 200.0):
        pref_code = get_pref_code(pref_name)
        dla = radius_m / 111320.0
        dlo = radius_m / (111320.0 * max(0.2, math.cos(math.radians(sub_lat))))
        bbox = (sub_lng - dlo, sub_lat - dla, sub_lng + dlo, sub_lat + dla)

        yoto_items = []
        a29_files = self._ensure_files("a29", pref_code, KSJ_A29_DIRECT_TMPLS, KSJ_A29_LIST_URLS, r'A29-\d+_{code}(?:_GML)?\.zip$')
        if a29_files:
            for wb, fnames, vals in self._read_bbox(a29_files, bbox):
                yname = ""
                for v in vals:
                    if any(k in v for k in ("工業", "商業", "住居")):
                        yname = v.strip()
                        break
                if not yname:
                    for fn, v in zip(fnames, vals):
                        if any(k in fn for k in ("004", "Code", "code", "分類")):
                            yname = A29_CODE_MAP.get(v.strip(), "")
                            if yname:
                                break
                if yname:
                    try:
                        g_wgs = self.wkb.loads(bytes(wb))
                        for gm in wgs_geom_to_metric(self.deps, g_wgs, proj):
                            yoto_items.append((gm, yname))
                    except Exception:
                        pass

        a09_items = []
        a09_files = self._ensure_files("a09", pref_code, KSJ_A09_DIRECT_TMPLS, KSJ_A09_LIST_URLS, r'A09-\d+_{code}(?:_GML)?\.zip$')
        if a09_files:
            for wb, fnames, vals in self._read_bbox(a09_files, bbox):
                joined = " ".join(vals)
                u_type = ""
                if "調整" in joined:
                    u_type = "市街化調整区域"
                elif "市街化区域" in joined:
                    u_type = "市街化区域"
                else:
                    fn_lower = [f.lower() for f in fnames]
                    has_layer_no = ("layer_no" in fn_lower)
                    for fn, v in zip(fnames, vals):
                        fl = fn.lower()
                        vs = v.strip()
                        if has_layer_no and fl == "layer_no":
                            if vs in ("2", "02"):
                                u_type = "市街化調整区域"
                            elif vs in ("1", "01"):
                                u_type = "市街化区域"
                            elif vs in ("3", "03"):
                                u_type = "非線引き用途地域"
                            break
                        elif any(k in fl for k in ("003", "urban", "code", "区分")):
                            if vs in ("3", "03"):
                                u_type = "市街化調整区域"
                            elif vs in ("2", "02"):
                                u_type = "市街化区域"
                            elif vs in ("4", "04"):
                                u_type = "非線引き用途地域"
                            break
                if u_type:
                    try:
                        g_wgs = self.wkb.loads(bytes(wb))
                        for gm in wgs_geom_to_metric(self.deps, g_wgs, proj):
                            a09_items.append((gm, u_type))
                    except Exception:
                        pass

        return yoto_items, a09_items, bool(a29_files or a09_files)


class GsiVectorClient:
    """国土地理院 最適化ベクトルタイル(z=16) ＋ 従来ベクトルタイル(z=14) ハイブリッド"""
    def __init__(self, deps):
        self.mvt = deps["mvt"]
        self.Polygon = deps["Polygon"]
        self.LineString = deps["LineString"]
        self.tile_cache = {}

    def _get_tile(self, kind, tx, ty, z):
        key = (kind, z, tx, ty)
        if key in self.tile_cache:
            return self.tile_cache[key]
        url = (
            f"https://cyberjapandata.gsi.go.jp/xyz/optimal_bvmap-v1/{z}/{tx}/{ty}.pbf"
            if kind == "opt"
            else f"https://cyberjapandata.gsi.go.jp/xyz/experimental_bvmap/{z}/{tx}/{ty}.pbf"
        )
        dec = None
        try:
            r = SESSION.get(url, timeout=10)
            if r.status_code == 200 and r.content:
                dec = decode_mvt_bytes(self.mvt, r.content)
        except Exception:
            dec = None
        self.tile_cache[key] = dec
        if len(self.tile_cache) > 800:
            self.tile_cache.clear()
        return dec

    def _is_motorway(self, props):
        mw = str(props.get("vt_motorway") or props.get("motorway") or "").strip()
        rc = str(props.get("vt_rdctg") or props.get("rdCtg") or "").strip()
        return (mw == "1") or (rc in ("3", "高速自動車国道等"))

    def _is_wide_road(self, props):
        rw = str(props.get("vt_rnkwidth") or props.get("rnkWidth") or "").strip()
        rc = str(props.get("vt_rdctg") or props.get("rdCtg") or "").strip()
        if rw in ("2", "3", "4"):
            return True
        if any(k in rw for k in ("5.5m以上", "5.5m-", "13m以上", "13m-", "19.5m以上")):
            return True
        if rc in ("0", "1", "国道", "都道府県道"):
            return True
        return False

    def _extract_lines(self, dec, layer_names, proj, tx, ty, z, out_lines, buffer_to=None, wide_out=None, road_filter=False):
        for lname in layer_names:
            if lname not in dec:
                continue
            layer = dec[lname]
            ext = float(layer.get("extent", 4096) or 4096)
            for feat in layer.get("features", []):
                props = feat.get("properties") or {}
                if road_filter and self._is_motorway(props):
                    continue
                geom = feat.get("geometry") or {}
                gt, coords = geom.get("type"), geom.get("coordinates") or []
                lines = [coords] if gt == "LineString" else (coords if gt == "MultiLineString" else [])
                is_wide = self._is_wide_road(props) if wide_out is not None else False
                for ln in lines:
                    if len(ln) >= 2:
                        pts = [proj.to_m(*tile_px_to_latlng(tx, ty, p[0], p[1], ext, z)) for p in ln]
                        try:
                            ls = self.LineString(pts)
                            if not ls.is_empty:
                                g_out = ls.buffer(buffer_to) if buffer_to else ls
                                out_lines.append(g_out)
                                if is_wide:
                                    wide_out.append(g_out)
                        except Exception:
                            pass

    def get_features_in_radius(self, sub_lat, sub_lng, proj, radius_m=MAX_RADIUS_M + 200.0):
        bldgs, roads, wide_roads, ex_geoms, powers = [], [], [], [], []
        opt_ok = 0

        z_opt = 16
        tx_rng, ty_rng = tile_range_for_radius(sub_lat, sub_lng, radius_m, z_opt)
        for tx in tx_rng:
            for ty in ty_rng:
                dec = self._get_tile("opt", tx, ty, z_opt)
                if not dec:
                    continue
                opt_ok += 1
                if "BldA" in dec:
                    for g, _ in mvt_layer_polygons(self.Polygon, proj, tx, ty, z_opt, dec["BldA"]):
                        bldgs.append(g)
                if "StrctArea" in dec:
                    for g, _ in mvt_layer_polygons(self.Polygon, proj, tx, ty, z_opt, dec["StrctArea"]):
                        ex_geoms.append(g)
                for wname in ("WA", "WStrA"):
                    if wname in dec:
                        for g, _ in mvt_layer_polygons(self.Polygon, proj, tx, ty, z_opt, dec[wname]):
                            ex_geoms.append(g)
                self._extract_lines(dec, ("RdCL",), proj, tx, ty, z_opt, roads, wide_out=wide_roads, road_filter=True)
                self._extract_lines(dec, ("RailCL", "RailTrCL", "RvrCL"), proj, tx, ty, z_opt, ex_geoms, buffer_to=14.0)
                self._extract_lines(dec, ("PwrTrnsmL",), proj, tx, ty, z_opt, powers)

        if opt_ok == 0:
            z_exp = 14
            tx_rng, ty_rng = tile_range_for_radius(sub_lat, sub_lng, radius_m, z_exp)
            for tx in tx_rng:
                for ty in ty_rng:
                    dec = self._get_tile("exp", tx, ty, z_exp)
                    if not dec:
                        continue
                    if "building" in dec:
                        for g, _ in mvt_layer_polygons(self.Polygon, proj, tx, ty, z_exp, dec["building"]):
                            bldgs.append(g)
                    self._extract_lines(dec, ("road",), proj, tx, ty, z_exp, roads, wide_out=wide_roads, road_filter=True)
                    for lname in ("waterarea", "river", "lake", "railway"):
                        if lname not in dec:
                            continue
                        for g, _ in mvt_layer_polygons(self.Polygon, proj, tx, ty, z_exp, dec[lname]):
                            ex_geoms.append(g)
                        self._extract_lines(dec, (lname,), proj, tx, ty, z_exp, ex_geoms, buffer_to=14.0)

        return bldgs, roads, wide_roads, ex_geoms, powers, ("opt_z16" if opt_ok > 0 else "exp_z14")


class GsiDemClient:
    def __init__(self, pil_img_mod):
        self.Image = pil_img_mod
        self.cache = {}

    def _get_tile(self, tx, ty, z=14):
        if (z, tx, ty) in self.cache:
            return self.cache[(z, tx, ty)]
        grid = None
        try:
            r = SESSION.get(f"https://cyberjapandata.gsi.go.jp/xyz/dem_png/{z}/{tx}/{ty}.png", timeout=10)
            if r.status_code == 200 and r.content:
                im = self.Image.open(io.BytesIO(r.content)).convert("RGB")
                pxs = im.load()
                rows = []
                for y in range(256):
                    rw = []
                    for x in range(256):
                        R, G, B = pxs[x, y]
                        val = (R << 16) + (G << 8) + B
                        if val == 0x800000:
                            rw.append(None)
                        elif val < 0x800000:
                            rw.append(val * 0.01)
                        else:
                            rw.append((val - 0x1000000) * 0.01)
                    rows.append(rw)
                grid = rows
        except Exception:
            grid = None
        if grid is None:
            try:
                r = SESSION.get(f"https://cyberjapandata.gsi.go.jp/xyz/dem/{z}/{tx}/{ty}.txt", timeout=10)
                if r.status_code == 200:
                    rows = [[None if c == "e" else float(c) for c in line.split(",")] for line in r.text.strip().splitlines()]
                    if len(rows) == 256 and all(len(rw) == 256 for rw in rows):
                        grid = rows
            except Exception:
                grid = None
        self.cache[(z, tx, ty)] = grid
        return grid

    def get_elev_and_slope(self, lat, lng):
        tx, ty, px, py = latlng_to_tile(lat, lng, 14)
        grid = self._get_tile(tx, ty, 14)
        if not grid or grid[py][px] is None:
            return None, None
        elev = grid[py][px]
        x1, x2, y1, y2 = max(0, px - 2), min(255, px + 2), max(0, py - 2), min(255, py + 2)
        ex1, ex2, ey1, ey2 = grid[py][x1], grid[py][x2], grid[y1][px], grid[y2][px]
        if None in (ex1, ex2, ey1, ey2) or x1 == x2 or y1 == y2:
            return round(elev, 1), None
        dz_dx = (ex2 - ex1) / ((x2 - x1) * 9.55 * math.cos(math.radians(lat)))
        dz_dy = (ey2 - ey1) / ((y2 - y1) * 9.55)
        return round(elev, 1), round(math.degrees(math.atan(math.sqrt(dz_dx ** 2 + dz_dy ** 2))), 1)


class GsiHazardClient:
    def __init__(self, pil_img_mod):
        self.Image = pil_img_mod
        self.cache = {}

    def _get_tile_img(self, name, url_tmpl, tx, ty, z=15):
        key = (name, z, tx, ty)
        if key in self.cache:
            return self.cache[key]
        img = None
        try:
            r = SESSION.get(url_tmpl.format(z=z, x=tx, y=ty), timeout=8)
            if r.status_code == 200 and r.content:
                img = self.Image.open(io.BytesIO(r.content)).convert("RGBA")
        except Exception:
            img = None
        self.cache[key] = img
        return img

    def check_hazard_box(self, lat, lng):
        d_la, d_lo = 26.0 / 111320.0, 26.0 / (111320.0 * max(0.2, math.cos(math.radians(lat))))
        pts = [(lat, lng), (lat + d_la, lng - d_lo), (lat + d_la, lng + d_lo), (lat - d_la, lng - d_lo), (lat - d_la, lng + d_lo)]
        for p_la, p_lo in pts:
            tx, ty, px, py = latlng_to_tile(p_la, p_lo, 15)
            for name, url_tmpl in HAZARD_LAYERS:
                img = self._get_tile_img(name, url_tmpl, tx, ty, 15)
                if img is None:
                    continue
                _, _, _, alpha = img.getpixel((px, py))
                if alpha > 20:
                    return name
        return None


class LocalRoadRouter:
    """
    半径2.0km局所クロップOSM道路ネットワーク＋最大連結成分スナップ＋1回ダイクストラ最短経路＆物理障壁交差判定
    """
    def __init__(self, sub, osm_d, proj, deps, yoto_items):
        self.sub = sub
        self.proj = proj
        self.Point = deps["Point"]
        self.LineString = deps["LineString"]
        self.STRtree = deps["STRtree"]

        self.nodes = {}       # nid -> (x, y)
        self.adj = {}         # nid -> [(v, length_m), ...]
        self.main_edges = []  # [(LineString, u, v, length_m), ...]
        self.main_edge_geoms = []
        self.main_edge_tree = None
        self.edge_idx_by_id = {}
        self.start_snap = None
        self.dist_map = {}
        self.prev_map = {}
        self.ready = False

        # 物理障壁ジオメトリ（OSM 2.0kmクロップ）
        self.river_lines = self._build_lines(osm_d.get("rivers", []))
        self.rail_lines = self._build_lines(osm_d.get("rails", []))
        self.highway_lines = self._build_lines(osm_d.get("highways", []))
        self.river_tree = self.STRtree(self.river_lines) if self.river_lines else None
        self.rail_tree = self.STRtree(self.rail_lines) if self.rail_lines else None
        self.highway_tree = self.STRtree(self.highway_lines) if self.highway_lines else None

        # 無電柱化代理用「主要・市街地駅」フィルタ（地方の無人ローカル駅誤爆防止）
        comm_polys = [g for g, yn in yoto_items if ("商業地域" in yn or "近隣商業" in yn)]
        comm_tree = self.STRtree(comm_polys) if comm_polys else None
        self.major_station_pts = self._select_major_stations(osm_d.get("stations", []), comm_tree, comm_polys)

        self._build_graph_and_dijkstra(osm_d.get("route_ways", []))

    def _build_lines(self, pts_list):
        out = []
        for pts in pts_list:
            if len(pts) >= 2:
                try:
                    ls = self.LineString([self.proj.to_m(la, lo) for la, lo in pts])
                    if not ls.is_empty:
                        out.append(ls)
                except Exception:
                    pass
        return out

    def _select_major_stations(self, stations_raw, comm_tree, comm_polys):
        """
        地方の無人駅まで無電柱化-30点と誤爆するのを防ぐため、
        ①商業/近隣商業地域(200m以内)にある駅、②新幹線/複数路線乗換(180m以内に複数駅ノード/異なる事業者)、③東京23区・主要都市駅のみ抽出
        """
        if not stations_raw:
            return []
        st_m = []
        for la, lo, nm, op, is_shinkansen in stations_raw:
            x, y = self.proj.to_m(la, lo)
            st_m.append((x, y, nm, op, is_shinkansen))

        major = []
        for i, (x, y, nm, op, is_shinkansen) in enumerate(st_m):
            pt = self.Point(x, y)
            in_comm = False
            if comm_tree is not None:
                hits = tree_hits(comm_tree, comm_polys, pt.buffer(220.0))
                if hits:
                    in_comm = True
            # 近接180m以内に別事業者または新幹線タグ
            multi_op = is_shinkansen
            if not multi_op:
                ops = {op} if op else set()
                near_cnt = 0
                for j, (ox, oy, onm, oop, _) in enumerate(st_m):
                    if i != j and math.hypot(x - ox, y - oy) <= 180.0:
                        near_cnt += 1
                        if oop:
                            ops.add(oop)
                if len(ops) >= 2 or near_cnt >= 2:
                    multi_op = True
            if in_comm or multi_op:
                major.append(pt)
        return major

    def _build_graph_and_dijkstra(self, route_ways):
        if not route_ways:
            return
        seen_edges = set()
        raw_edges = []
        for way_nodes in route_ways:
            if len(way_nodes) < 2:
                continue
            for idx in range(len(way_nodes) - 1):
                u, la1, lo1 = way_nodes[idx]
                v, la2, lo2 = way_nodes[idx + 1]
                if u == v:
                    continue
                if u not in self.nodes:
                    self.nodes[u] = self.proj.to_m(la1, lo1)
                if v not in self.nodes:
                    self.nodes[v] = self.proj.to_m(la2, lo2)
                x1, y1 = self.nodes[u]
                x2, y2 = self.nodes[v]
                d = math.hypot(x2 - x1, y2 - y1)
                if d <= 0.05:
                    continue
                ek = (u, v) if u < v else (v, u)
                if ek in seen_edges:
                    continue
                seen_edges.add(ek)
                self.adj.setdefault(u, []).append((v, d))
                self.adj.setdefault(v, []).append((u, d))
                raw_edges.append((u, v, d))

        if not raw_edges:
            return

        # 連結成分分解し、孤立私道・極小成分を排除した主道路網（最大連結成分優先）を選択
        visited = set()
        components = []
        for nid in self.adj:
            if nid in visited:
                continue
            comp = set()
            q = deque([nid])
            visited.add(nid)
            min_origin_d = 1e9
            while q:
                cur = q.popleft()
                comp.add(cur)
                cx, cy = self.nodes[cur]
                od = math.hypot(cx, cy)
                if od < min_origin_d:
                    min_origin_d = od
                for nxt, _ in self.adj.get(cur, ()):
                    if nxt not in visited:
                        visited.add(nxt)
                        q.append(nxt)
            components.append((len(comp), min_origin_d, comp))

        if not components:
            return
        max_size = max(c[0] for c in components)
        # 変電所から350m以内にあり、かつ十分な規模(最大成分の15%以上または25ノード以上)の成分を優先、無ければ純粋最大成分
        near_large = [c for c in components if c[1] <= 350.0 and c[0] >= max(15, int(max_size * 0.15))]
        if near_large:
            near_large.sort(key=lambda c: (-c[0], c[1]))
            main_nodes = near_large[0][2]
        else:
            components.sort(key=lambda c: (-c[0], c[1]))
            main_nodes = components[0][2]

        for u, v, d in raw_edges:
            if u in main_nodes and v in main_nodes:
                ls = self.LineString([self.nodes[u], self.nodes[v]])
                idx = len(self.main_edges)
                self.main_edges.append((ls, u, v, d))
                self.main_edge_geoms.append(ls)
                self.edge_idx_by_id[id(ls)] = idx

        if not self.main_edge_geoms:
            return
        self.main_edge_tree = self.STRtree(self.main_edge_geoms)

        # 始点（変電所中心 0,0）を主道路網の最寄り公道エッジへスナップ
        self.start_snap = self._snap_point(0.0, 0.0, max_snap_m=400.0)
        if not self.start_snap:
            return

        # 始点から1回のダイクストラ法で全主道路ノードへの最短距離を算出（上限3,500mで距離超過と到達不能を厳密分離）
        s_edge_idx, s_pt, s_snap_d, s_u, s_v, s_du, s_dv = self.start_snap
        pq = []
        self.dist_map = {s_u: s_snap_d + s_du, s_v: s_snap_d + s_dv}
        self.prev_map = {s_u: None, s_v: None}
        heapq.heappush(pq, (self.dist_map[s_u], s_u))
        heapq.heappush(pq, (self.dist_map[s_v], s_v))

        while pq:
            cur_d, u = heapq.heappop(pq)
            if cur_d > self.dist_map.get(u, 1e18):
                continue
            if cur_d > 3500.0:
                continue
            for v, w in self.adj.get(u, ()):
                if v not in main_nodes:
                    continue
                nd = cur_d + w
                if nd < self.dist_map.get(v, 1e18):
                    self.dist_map[v] = nd
                    self.prev_map[v] = u
                    heapq.heappush(pq, (nd, v))

        self.ready = True

    def _snap_point(self, x, y, max_snap_m=250.0):
        if self.main_edge_tree is None:
            return None
        pt = self.Point(x, y)
        hits = tree_hits(self.main_edge_tree, self.main_edge_geoms, pt.buffer(max_snap_m))
        if not hits:
            return None
        best = None
        best_d = max_snap_m + 1.0
        for g in hits:
            d = g.distance(pt)
            if d < best_d:
                best_d = d
                best = g
        if best is None or best_d > max_snap_m:
            return None
        eidx = self.edge_idx_by_id.get(id(best))
        if eidx is None:
            return None
        ls, u, v, edge_len = self.main_edges[eidx]
        proj_d = ls.project(pt)
        snap_p = ls.interpolate(proj_d)
        du = max(0.0, proj_d)
        dv = max(0.0, edge_len - proj_d)
        return (eidx, (snap_p.x, snap_p.y), best_d, u, v, du, dv)

    def _reconstruct_route_line(self, end_snap):
        s_eidx, s_pt, _, s_u, s_v, _, _ = self.start_snap
        e_eidx, e_pt, _, e_u, e_v, e_du, e_dv = end_snap

        if s_eidx == e_eidx:
            return self.LineString([s_pt, e_pt]), math.hypot(s_pt[0] - e_pt[0], s_pt[1] - e_pt[1]) + self.start_snap[2] + end_snap[2]

        cand_u = self.dist_map.get(e_u, 1e18) + e_du
        cand_v = self.dist_map.get(e_v, 1e18) + e_dv
        if min(cand_u, cand_v) >= 1e17:
            return None, None

        end_node = e_u if cand_u <= cand_v else e_v
        total_m = min(cand_u, cand_v) + end_snap[2]

        coords = [e_pt]
        cur = end_node
        seen = set()
        while cur is not None and cur not in seen:
            seen.add(cur)
            coords.append(self.nodes[cur])
            cur = self.prev_map.get(cur)
        coords.append(s_pt)
        coords.reverse()
        if len(coords) < 2:
            return None, total_m
        return self.LineString(coords), total_m

    def evaluate_candidate(self, cx, cy, zoning_label):
        """
        戻り値: (status, m6_dict_or_None)
          status: "ok" / "over_1500m" / "unreachable"
        """
        straight_m = round(math.hypot(cx, cy))
        if not self.ready:
            return "unreachable", None

        end_snap = self._snap_point(cx, cy, max_snap_m=250.0)
        if not end_snap:
            return "unreachable", None

        route_line, road_m_raw = self._reconstruct_route_line(end_snap)
        if route_line is None or road_m_raw is None:
            return "unreachable", None

        road_m = round(road_m_raw)
        if road_m > MAX_RADIUS_M:
            return "over_1500m", {"straightDistM": straight_m, "roadDistM": road_m}

        # 距離ベース点（区間内線形補間）
        if road_m <= 500.0:
            base_pts = 100.0
        elif road_m <= 1000.0:
            base_pts = 100.0 - (road_m - 500.0) / 500.0 * 15.0
        elif road_m <= 1250.0:
            base_pts = 85.0 - (road_m - 1000.0) / 250.0 * 15.0
        else:
            base_pts = 70.0 - (road_m - 1250.0) / 250.0 * 15.0

        # 最短道路ポリライン上の交差判定（河川・鉄道・高速）
        cross_river = False
        if self.river_tree is not None:
            for rv in tree_hits(self.river_tree, self.river_lines, route_line):
                if route_line.intersects(rv):
                    cross_river = True
                    break

        cross_rail = False
        if self.rail_tree is not None:
            for rl in tree_hits(self.rail_tree, self.rail_lines, route_line):
                if route_line.intersects(rl):
                    cross_rail = True
                    break

        cross_highway = False
        if self.highway_tree is not None:
            for hw in tree_hits(self.highway_tree, self.highway_lines, route_line):
                if route_line.intersects(hw):
                    cross_highway = True
                    break

        # 無電柱化（地中線強制）疑い（絞り込み版）
        pref = self.sub.get("pref", "")
        underground_suspected = (
            (pref == "東京都（23区）")
            or (self.sub.get("lineRouteType") == "underground")
            or ("商業地域" in zoning_label)
            or ("近隣商業" in zoning_label)
        )
        if not underground_suspected and self.major_station_pts:
            cand_pt = self.Point(cx, cy)
            for st_pt in self.major_station_pts:
                if cand_pt.distance(st_pt) <= 500.0 or route_line.distance(st_pt) <= 500.0:
                    underground_suspected = True
                    break

        penalty = 0
        risks = []
        if cross_river:
            penalty += 25
            risks.append("主要河川横断(-25)")
        if cross_rail:
            penalty += 25
            risks.append("鉄道横断(-25)")
        if cross_highway:
            penalty += 20
            risks.append("高速道路横断(-20)")
        if underground_suspected:
            penalty += 30
            risks.append("無電柱化疑い(-30)")

        m6 = int(max(0, min(100, round(base_pts - penalty))))
        return "ok", {
            "m6": m6,
            "m6BasePts": round(base_pts, 1),
            "m6Risks": risks,
            "routeMetrics": {
                "straightDistM": straight_m,
                "roadDistM": road_m,
                "crossRiver": cross_river,
                "crossRail": cross_rail,
                "crossHighway": cross_highway,
                "undergroundSuspected": underground_suspected,
            },
        }


class GsiAerialAiReviewer:
    def __init__(self, Image, ImageDraw, ImageFont, api_key):
        self.Image, self.ImageDraw, self.ImageFont = Image, ImageDraw, ImageFont
        self.api_key = api_key
        self.tile_cache = {}
        try:
            self.font = ImageFont.load_default(size=20)
        except TypeError:
            self.font = ImageFont.load_default()
        self.models = self._resolve_models()

    def _resolve_models(self):
        if not self.api_key:
            return []
        try:
            r = SESSION.get(
                "https://generativelanguage.googleapis.com/v1beta/models?pageSize=200",
                headers={"x-goog-api-key": self.api_key},
                timeout=15,
            )
            if r.status_code == 200:
                avail = set()
                for m in r.json().get("models", []):
                    if "generateContent" in m.get("supportedGenerationMethods", []):
                        name = str(m.get("name", "")).replace("models/", "")
                        avail.add(name)
                picked = [m for m in PREFERRED_GEMINI_MODELS if m in avail]
                for m in sorted(avail):
                    if ("flash" in m) and ("tts" not in m) and ("image" not in m) and ("live" not in m) and ("2.0" not in m) and ("2.5" not in m) and (m not in picked):
                        picked.append(m)
                if picked:
                    print(f"[INFO] 利用可能なGeminiモデル順: {picked[:5]}")
                    return picked[:5]
        except Exception as e:
            print(f"[WARN] Geminiモデル一覧取得に失敗(デフォルト順を使用): {e}")
        return list(PREFERRED_GEMINI_MODELS)

    def _get_photo_tile(self, tx, ty, z):
        if (z, tx, ty) in self.tile_cache:
            return self.tile_cache[(z, tx, ty)]
        img = None
        try:
            r = SESSION.get(f"https://cyberjapandata.gsi.go.jp/xyz/seamlessphoto/{z}/{tx}/{ty}.jpg", timeout=8)
            if r.status_code == 200 and r.content:
                img = self.Image.open(io.BytesIO(r.content)).convert("RGB")
        except Exception:
            img = None
        self.tile_cache[(z, tx, ty)] = img
        return img

    def _render_view(self, lat, lng, z, crop_px, out_px):
        n = 2 ** z
        xf = (lng + 180.0) / 360.0 * n
        lr = math.radians(lat)
        yf = (1.0 - math.log(math.tan(lr) + 1.0 / math.cos(lr)) / math.pi) / 2.0 * n
        gpx, gpy = xf * 256.0, yf * 256.0
        ox0, oy0 = int(round(gpx - crop_px / 2.0)), int(round(gpy - crop_px / 2.0))
        canvas = self.Image.new("RGB", (crop_px, crop_px), (40, 40, 40))
        missing = 0
        for tx in range(int(math.floor(ox0 / 256.0)), int(math.floor((ox0 + crop_px - 1) / 256.0)) + 1):
            for ty in range(int(math.floor(oy0 / 256.0)), int(math.floor((oy0 + crop_px - 1) / 256.0)) + 1):
                tile = self._get_photo_tile(tx, ty, z)
                if tile is None:
                    missing += 1
                else:
                    canvas.paste(tile, (tx * 256 - ox0, ty * 256 - oy0))
        if missing > 0:
            return None
        if crop_px != out_px:
            canvas = canvas.resize((out_px, out_px), self.Image.Resampling.LANCZOS)
        return canvas

    def make_patch(self, lat, lng, num_label, sqm=3000, out_sz=320):
        lr = math.radians(lat)
        canvas = self._render_view(lat, lng, 18, 320, out_sz)
        z_used, scale = 18, out_sz / 320.0
        if canvas is None:
            canvas = self._render_view(lat, lng, 17, 160, out_sz)
            z_used, scale = 17, (out_sz / 320.0) * 2.0
        if canvas is None:
            canvas = self.Image.new("RGB", (out_sz, out_sz), (40, 40, 40))
        draw = self.ImageDraw.Draw(canvas)
        mpp = 156543.03392 * math.cos(lr) / (2 ** z_used)
        half_m = max(15.5, min(32.0, math.sqrt(max(1000.0, float(sqm))) / 2.0))
        hp = max(18, min(int(out_sz * 0.28), int(round((half_m / mpp) * scale))))
        c = out_sz // 2
        draw.rectangle([c - hp, c - hp, c + hp, c + hp], outline=(255, 45, 45), width=4)
        draw.line([(c - 8, c), (c + 8, c)], fill=(255, 255, 0), width=2)
        draw.line([(c, c - 8), (c, c + 8)], fill=(255, 255, 0), width=2)
        draw.rectangle([0, 0, 62, 30], fill=(0, 0, 0))
        draw.text((8, 4), f"#{num_label}", fill=(255, 255, 0), font=self.font)
        return canvas

    def _build_prompt(self, sub_name, cands, mode, has_maff_data):
        lines = [
            f"#{i}: {c['rawLabel']} / 約{c['tsubo']}坪 / 実道路{c['routeMetrics']['roadDistM']}m(直線{c['routeMetrics']['straightDistM']}m) / {c['roadNote']} / {c['zoneNote']}"
            for i, c in enumerate(cands, 1)
        ]
        if mode == "non_farm":
            if has_maff_data:
                farm_rule = (
                    "5. 【重要：農地マップ照合済の優遇ルール】この候補群は『農水省の農地データ(筆ポリゴン)』に載っていない非農地(雑種地等)です。"
                    "したがって、航空写真上で『ちょっとした畑・家庭菜園・休耕畑・草地・緑地・耕作跡』に見えても、"
                    "本格的な水田(水を張った田んぼや大型水田区画)・大型ビニールハウス・大規模果樹園でなければ、"
                    "『農地マップ外の平坦空き地(雑種地/開発可能性大)』として積極的に status: \"ok\" にし、"
                    "landType を「雑種地・草地」や「非農地(写真上は緑地/菜園風・可能性大)」のように明記してください。"
                )
            else:
                farm_rule = (
                    "5. 農地データ未取得エリアのため、赤枠内が明らかな水田・畝のある現役畑に見える場合は status: \"ng\"、休耕地や草地なら \"ok\" または \"near\" にしてください。"
                )
            forest_rule = (
                "\n■ status: \"forest\"（林地フォールバック専用）\n"
                "- 赤枠内の半分以上が森林・雑木林・山林で覆われているが、すぐ近くまたは周囲に道路が見えて比較的平坦そうな林地（伐採・造成での開発検討用）。\n"
                "（※ただし、急峻な山の斜面・崖・道路が全く見えない深い山奥は \"ng\" にしてください）"
            )
            status_choices = "\"ok\" / \"near\" / \"forest\" / \"ng\""
        else:
            farm_rule = (
                "5. 今回は非農地が無かった変電所向けの『白地農地(農転候補・青地除外済)』の審査です。"
                "重要：見渡す限り区画整理された広大な水田地帯(一面の田んぼ)は農振青地(転用不可)の恐れが高いため必ず status: \"ng\" にしてください。"
                "住宅地や建物・非農地に隣接した小規模な休耕地・草地・小さな畑のみ status: \"ok\" にしてください。"
            )
            forest_rule = ""
            status_choices = "\"ok\" / \"near\" / \"ng\""

        return (
            f"あなたは日本の高圧データセンター(2MW未満・コンテナ型含む約300〜900坪)の用地選定審査官です。\n"
            f"画像は{sub_name}変電所(実道路1.5km圏内)の候補地(#1〜#{len(cands)})の高精細航空写真です。\n"
            f"各パネル中央の【赤い四角枠が建設予定地】です。\n\n"
            f"【候補リスト】\n" + "\n".join(lines) + "\n\n"
            f"最優先で『雑種地・更地・空き地・資材置場』を探し出してください。また40ftコンテナ・大型クレーン・燃料ローリーが進入できる幅員の道路に繋がっているかも重視してください。\n"
            f"各候補を以下の基準で判定し、status に {status_choices} のいずれかを返してください:\n\n"
            f"■ status: \"ok\"（本命候補：雑種地・空き地・資材置場）\n"
            f"- 建物や駐車白線のない更地・雑種地・草地・砂利敷き・空き平地。\n"
            f"- 建屋のない資材置場（砂利敷きや空き地に資材・重機・パイプ・小さな仮設物置程度が置かれているだけで転用しやすそうなもの）も有望候補として \"ok\" にする。\n"
            f"- 工業団地・工業系用途地域内の建物も駐車場もない空いた更地区画も \"ok\" 可。\n\n"
            f"■ status: \"near\"（惜しい次点候補）\n"
            f"- 資材・コンテナ・重機・小さなプレハブ小屋等がかなり置かれている資材置場・作業場（大型倉庫や稼働中工場ではないもの）。\n"
            f"- 赤枠内の【7割以上が平坦な更地・草地・雑種地】で空いており、端の1〜2割だけに木や建物の影が掛かっている、あるいは前面道路が少し狭めだが進入余地がありそうな惜しい場所。\n"
            f"{forest_rule}\n\n"
            f"■ status: \"ng\"（完全除外：絶対に落選）\n"
            f"1. 赤枠内に民家・店舗・コンビニ・大型倉庫・工場建屋・変電所自身の変圧器設備構内・ビニールハウス・太陽光パネルがある\n"
            f"2. 駐車場の白線・駐車車両・大型トラックが並ぶ現役駐車場やトラックヤード、またはゴルフ場・野球場・サッカー場・競技場・公園・学校・商業店舗敷地である\n"
            f"3. 急斜面・崖・河川・池・湿地、または道路の真上・極端に狭い徒歩道しか見えない袋小路・周囲に道路が全く見えない孤立地である\n"
            f"{farm_rule}\n\n"
            f'出力は次のJSON形式のみ返してください:\n'
            f'{{"results":[{{"id":1,"status":"ok","landType":"雑種地・資材置場","reason":"建物や白線のない平坦な資材置場・空き地で大型車進入可の道路沿い"}}]}}'
        )

    def _call_once(self, sub_name, cands, mode, has_maff_data, patch_sz=320, cols=3, models_order=None, timeout_s=90):
        rows = math.ceil(len(cands) / cols)
        pad = 6
        sheet = self.Image.new("RGB", (cols * patch_sz + (cols - 1) * pad, rows * patch_sz + (rows - 1) * pad), (25, 25, 25))
        for idx, c in enumerate(cands, 1):
            patch = self.make_patch(c["lat"], c["lng"], idx, sqm=c.get("sqm", 3000), out_sz=patch_sz)
            r, col = (idx - 1) // cols, (idx - 1) % cols
            sheet.paste(patch, (col * (patch_sz + pad), r * (patch_sz + pad)))

        buf = io.BytesIO()
        sheet.save(buf, format="JPEG", quality=86)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        prompt = self._build_prompt(sub_name, cands, mode, has_maff_data)
        payload = {
            "contents": [{"role": "user", "parts": [{"text": prompt}, {"inlineData": {"mimeType": "image/jpeg", "data": b64}}]}],
            "generationConfig": {"responseMimeType": "application/json"},
        }
        headers = {"Content-Type": "application/json", "x-goog-api-key": self.api_key}
        for model in (models_order or self.models):
            for retry in range(2):
                try:
                    resp = SESSION.post(
                        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                        headers=headers, json=payload, timeout=timeout_s,
                    )
                    if resp.status_code in (429, 503):
                        wait_s = 8 * (retry + 1)
                        print(f"    [WARN] Gemini ({model}) HTTP {resp.status_code} -> {wait_s}秒待機リトライ")
                        time.sleep(wait_s)
                        continue
                    if resp.status_code != 200:
                        print(f"    [WARN] Gemini ({model}) HTTP {resp.status_code}: {resp.text[:140]}")
                        break
                    data = resp.json()
                    txt = data["candidates"][0]["content"]["parts"][0]["text"]
                    m = re.search(r"\{.*\}", txt, re.S)
                    parsed = json.loads(m.group(0) if m else txt)
                    verdicts = {int(x["id"]): x for x in parsed.get("results", []) if "id" in x}
                    ok_list, near_list, forest_list = [], [], []
                    for idx, c in enumerate(cands, 1):
                        v = verdicts.get(idx)
                        if not v:
                            continue
                        st = str(v.get("status", "")).strip().lower()
                        if not st:
                            st = "ok" if v.get("ok") is True else "ng"
                        lt = str(v.get("landType", "")).strip()
                        rs = str(v.get("reason", "")).strip()
                        if st == "ok":
                            c["aiVerdict"] = "OK"
                            c["aiLandType"] = lt or "雑種地・更地"
                            c["aiReason"] = rs
                            ok_list.append(c)
                        elif st == "near":
                            c["aiVerdict"] = "NEAR"
                            c["aiLandType"] = lt or "惜しい次点候補"
                            c["aiReason"] = rs
                            near_list.append(c)
                            print(f"      [AI次点 #{idx}] {lt}: {rs}")
                        elif st == "forest" and mode == "non_farm":
                            c["aiVerdict"] = "FOREST"
                            c["aiLandType"] = lt or "林地(開発余地)"
                            c["aiReason"] = rs
                            forest_list.append(c)
                        else:
                            print(f"      [AI除外 #{idx}] {lt}: {rs}")
                    return True, ok_list, near_list, forest_list, model
                except Exception as e:
                    print(f"    [WARN] Gemini ({model}) 例外(試行{retry + 1}): {e}")
                    time.sleep(4)
        return False, [], [], [], "failed"

    def review_batch(self, sub_name, cands, mode="non_farm", has_maff_data=True):
        if not self.api_key or not cands:
            return [], [], [], "no_key_rejected"

        ok, ok_list, near_list, forest_list, used_model = self._call_once(
            sub_name, cands, mode, has_maff_data, patch_sz=320, cols=3, models_order=self.models, timeout_s=90
        )
        if ok:
            return ok_list, near_list, forest_list, used_model

        print(f"    [INFO] 一括AI審査失敗のため、3枚ずつ分割・軽量画像で再チェックを実行します ({len(cands)}件)")
        fast_first = sorted(self.models, key=lambda m: (0 if "lite" in m else 1))
        split_ok, split_near, split_forest, split_models = [], [], [], []
        any_ok = False
        for start in range(0, len(cands), 3):
            chunk = cands[start: start + 3]
            ok2, o2, n2, f2, m2 = self._call_once(
                sub_name, chunk, mode, has_maff_data, patch_sz=256, cols=3, models_order=fast_first, timeout_s=60
            )
            if ok2:
                any_ok = True
                split_ok.extend(o2)
                split_near.extend(n2)
                split_forest.extend(f2)
                split_models.append(m2)
            time.sleep(1.5)

        if any_ok:
            return split_ok, split_near, split_forest, f"split/{split_models[0]}"

        print("    [WARN] 全AI再チェックが失敗したため、未確認通過を防ぐため0件として除外しました")
        return [], [], [], "ai_failed_rejected"


def new_empty_osm_bucket():
    return {
        "bldgs": [], "roads": [], "wide_roads": [], "powers": [],
        "ex_polys": [], "ex_pts": [], "farms": [], "targets": [],
        "route_ways": [], "rivers": [], "rails": [], "highways": [], "stations": [],
    }


def extract_region_osm_into(osmium_mod, pbf_path, keyed_subs, sub_data_by_key, radius=ROUTE_CROP_RADIUS_M):
    """
    1パス一括スキャンで半径2.0km内の従来地物＋道路ネットワーク＋河川/鉄道/高速/駅を同時抽出
    keyed_subs: [(sub_key, sub_dict), ...]
    """
    bboxes, cell_map = {}, {}
    cell = 0.03
    for idx, (skey, sub) in enumerate(keyed_subs):
        sub_data_by_key.setdefault(skey, new_empty_osm_bucket())
        la, lo = float(sub["lat"]), float(sub["lng"])
        dla = radius / 111320.0
        dlo = radius / (111320.0 * max(0.2, math.cos(math.radians(la))))
        s, n, w, e = la - dla, la + dla, lo - dlo, lo + dlo
        bboxes[idx] = (s, n, w, e, skey)
        for gx in range(int(math.floor(s / cell)), int(math.floor(n / cell)) + 1):
            for gy in range(int(math.floor(w / cell)), int(math.floor(e / cell)) + 1):
                cell_map.setdefault((gx, gy), []).append(idx)

    def match_subs_pts(pts):
        matched = set()
        step = max(1, len(pts) // 8)
        for la, lo in pts[::step] + [pts[-1]]:
            for i in cell_map.get((int(math.floor(la / cell)), int(math.floor(lo / cell))), ()):
                s, n, w_, e, skey = bboxes[i]
                if skey not in matched and s <= la <= n and w_ <= lo <= e:
                    matched.add(skey)
        return matched

    t0 = time.time()
    print(f"[INFO] PBF 1パス一括抽出中 ({len(keyed_subs)}変電所, 半径{int(radius)}m道路+障壁+地物): {pbf_path.name}")
    fp = (
        osmium_mod.FileProcessor(str(pbf_path))
        .with_locations("flex_mem")
        .with_filter(osmium_mod.filter.EntityFilter(osmium_mod.osm.WAY | osmium_mod.osm.NODE))
        .with_filter(osmium_mod.filter.KeyFilter(
            "building", "landuse", "natural", "amenity", "leisure", "tourism",
            "highway", "power", "shop", "waterway", "railway", "motorroad",
        ))
    )
    for ent in fp:
        tags = ent.tags
        lu, nat = tags.get("landuse", ""), tags.get("natural", "")
        am, leis, tour = tags.get("amenity", ""), tags.get("leisure", ""), tags.get("tourism", "")
        hw, pw, shop = tags.get("highway", ""), tags.get("power", ""), tags.get("shop", "")
        ww, rl = tags.get("waterway", ""), tags.get("railway", "")
        tunnel = tags.get("tunnel", "").lower()
        motorroad = tags.get("motorroad", "").lower()
        access = tags.get("access", "").lower()
        service_sub = tags.get("service", "").lower()
        is_tunnel = tunnel in TUNNEL_YES_VALS

        is_bldg = "building" in tags
        is_power_fac = pw in ("plant", "generator", "substation", "transformer")
        is_ex = bool(tour) or bool(shop) or (leis in EX_LEIS) or (am in EX_AMEN) or (lu in EX_LU) or (nat in EX_NAT) or is_power_fac

        if not hasattr(ent, "nodes"):
            if not ent.location.valid():
                continue
            la, lo = ent.location.lat, ent.location.lon
            is_station = (rl == "station")
            if is_ex or is_station:
                for i in cell_map.get((int(math.floor(la / cell)), int(math.floor(lo / cell))), ()):
                    s, n, w_, e, skey = bboxes[i]
                    if s <= la <= n and w_ <= lo <= e:
                        if is_ex:
                            sub_data_by_key[skey]["ex_pts"].append((la, lo, shop or leis or am or lu or pw))
                        if is_station:
                            st_nm = tags.get("name", "")
                            st_op = tags.get("operator", "") or tags.get("network", "")
                            is_shink = ("shinkansen" in tags.get("station", "").lower()) or ("新幹線" in st_nm) or ("新幹線" in st_op)
                            sub_data_by_key[skey]["stations"].append((la, lo, st_nm, st_op, is_shink))
            continue

        if len(ent.nodes) < 2:
            continue
        nd_tuples = [(nd.ref, nd.location.lat, nd.location.lon) for nd in ent.nodes if nd.location.valid()]
        if len(nd_tuples) < 2:
            continue
        pts = [(t[1], t[2]) for t in nd_tuples]
        matched = match_subs_pts(pts)
        if not matched:
            continue

        # 1) 高速道路・自動車専用道（N06相当・トンネル除外）
        is_highway_barrier = (hw in ("motorway", "motorway_link") or motorroad == "yes") and (not is_tunnel)
        if is_highway_barrier:
            for skey in matched:
                sub_data_by_key[skey]["highways"].append(pts)

        # 2) 主要河川（W05相当・暗渠除外）
        if ww in RIVER_WATERWAYS and (not is_tunnel):
            for skey in matched:
                sub_data_by_key[skey]["rivers"].append(pts)

        # 3) 鉄道（N02相当・subwayおよびtunnel=yesを厳格除外）
        if rl in RAIL_TYPES and rl != "subway" and (not is_tunnel):
            for skey in matched:
                sub_data_by_key[skey]["rails"].append(pts)

        # 4) 駅ポリゴン重心
        if rl == "station":
            la_c = sum(p[0] for p in pts) / len(pts)
            lo_c = sum(p[1] for p in pts) / len(pts)
            st_nm = tags.get("name", "")
            st_op = tags.get("operator", "") or tags.get("network", "")
            is_shink = ("shinkansen" in tags.get("station", "").lower()) or ("新幹線" in st_nm) or ("新幹線" in st_op)
            for skey in matched:
                sub_data_by_key[skey]["stations"].append((la_c, lo_c, st_nm, st_op, is_shink))

        # 5) ルーティング用公道ネットワーク（高速本線・歩道・階段・access=private等を厳格除外）
        if hw in ROUTABLE_HW and motorroad != "yes" and access not in PRIVATE_ACCESS:
            if not (hw == "service" and service_sub in EXCLUDE_SERVICE_SUBTYPE):
                for skey in matched:
                    sub_data_by_key[skey]["route_ways"].append(nd_tuples)

        # 6) 従来の土地探索用レイヤ
        if is_bldg:
            for skey in matched:
                sub_data_by_key[skey]["bldgs"].append(pts)
        elif hw in GOOD_HW and motorroad != "yes":
            is_wide = hw in WIDE_HW
            for skey in matched:
                sub_data_by_key[skey]["roads"].append(pts)
                if is_wide:
                    sub_data_by_key[skey]["wide_roads"].append(pts)
        elif pw in ("line", "minor_line"):
            for skey in matched:
                sub_data_by_key[skey]["powers"].append(pts)
        elif len(pts) >= 3:
            if is_ex:
                for skey in matched:
                    sub_data_by_key[skey]["ex_polys"].append(pts)
            elif lu in FARM_LU:
                for skey in matched:
                    sub_data_by_key[skey]["farms"].append(pts)
            elif lu in TARGET_LU:
                for skey in matched:
                    sub_data_by_key[skey]["targets"].append((lu, pts))

    print(f"[INFO] PBF一括抽出完了 ({time.time() - t0:.1f}秒)")


def is_eligible_substation(s):
    """Step 1-B 座標確度ガード: exact_osm または manual_override のみ許可"""
    if not (s.get("lat") and s.get("lng")):
        return False
    acc = s.get("coordAccuracy")
    if acc is not None:
        return acc in ("exact_osm", "manual_override")
    return s.get("coordSource") in ("osm", "manual_override")


def sub_priority_key(s):
    """Phase 1-A bottleneckIndex主軸でソート（同点時は地震BCP・potentialIndex・厳格空き優先）"""
    bn = float(s.get("bottleneckIndex") if s.get("bottleneckIndex") is not None else -1)
    pot = float(s.get("potentialIndex") if s.get("potentialIndex") is not None else 0)
    margin = float(s.get("estForwardMarginMW") or 0)
    sr = s.get("seismicRisk", "moderate")
    sr_rank = 2 if sr == "very_safe" else (1 if sr == "moderate" else (0 if sr == "caution" else -1))
    return (bn, sr_rank, pot, margin)


def score_candidate(kind, has_kozu, dist_m, tsubo, b_dist, r_dist, wide_ok, slope, pw_near, zone_bonus):
    s = 40 + (22 if kind == "non_farm" else 6)
    s += 6 if has_kozu else 0
    s += 14 if dist_m <= 300 else (11 if dist_m <= 800 else (7 if dist_m <= 1200 else 3))
    if 750 <= tsubo <= 1350:
        s += 10
    elif 500 <= tsubo < 750:
        s += 6
    elif 1350 < tsubo <= 2400:
        s += 6
    elif 300 <= tsubo < 500:
        s += 2
    else:
        s += 1
    s += 2 if b_dist >= 100 else (3 if b_dist >= 50 else 1)
    if slope is not None:
        s += 4 if slope <= 1.5 else (2 if slope <= 3.5 else (-10 if slope > 5.0 else 0))
    s += (5 if r_dist <= 50 else (2 if r_dist <= 80 else -4))
    s += (5 if wide_ok else -3) + (2 if pw_near else 0) + zone_bonus
    cap = 99 if kind == "non_farm" else 76
    return max(10, min(cap, int(round(s))))


def is_buildable_shape(geom, min_width_m=18.0):
    try:
        if geom.area < MIN_AREA_SQM:
            return False
        return not geom.buffer(-(min_width_m / 2.0)).is_empty
    except Exception:
        return False


def build_final_bottleneck(sub, m6_res):
    """変電所(M1/M2)と土地ピン(M6)の2段ボトルネック統合"""
    sub_mods = sub.get("modules") or {}
    m1 = int(sub_mods.get("m1") if sub_mods.get("m1") is not None else 50)
    m2 = int(sub_mods.get("m2") if sub_mods.get("m2") is not None else 45)
    m6 = int(m6_res["m6"])
    m2_status = sub.get("m2Status", "unmeasured")
    rm = m6_res["routeMetrics"]
    risks = m6_res["m6Risks"]

    final_bn = min(m1, m2, m6)
    sub_bn = min(m1, m2)
    if m6 <= sub_bn:
        bn_mod = "M6"
        road_km = rm["roadDistM"] / 1000.0
        if risks:
            bn_reason = f"M6: {'・'.join(risks)} / 実道路{road_km:.2f}km"
        else:
            bn_reason = f"M6: 実道路{road_km:.2f}km制約"
    else:
        bn_mod = sub.get("bottleneckModule") or ("M1" if m1 <= m2 else "M2")
        bn_reason = sub.get("bottleneckReason") or f"{bn_mod}: 変電所側制約({sub_bn}点)"

    return {
        "modules": {"m1": m1, "m2": m2, "m3": None, "m4": None, "m5": None, "m6": m6},
        "m2Status": m2_status,
        "finalBottleneckIndex": final_bn,
        "finalBottleneckModule": bn_mod,
        "finalBottleneckReason": bn_reason,
        "m6Risks": risks,
        "routeMetrics": rm,
    }


def analyze_substation_area(sub, osm_d, deps, dem, gsi_vec, moj_client, maff_client, ksj_a12, ksj_zoning, hazard, ai_reviewer):
    Polygon, LineString, Point = deps["Polygon"], deps["LineString"], deps["Point"]
    box, unary_union, STRtree = deps["box"], deps["unary_union"], deps["STRtree"]

    sub_lat, sub_lng = float(sub["lat"]), float(sub["lng"])
    sub_pref = sub.get("pref", "")
    proj = LocalMetricProj(sub_lat, sub_lng)

    gsi_bldgs, gsi_roads, gsi_wide_roads, gsi_ex, gsi_powers, gsi_ver = gsi_vec.get_features_in_radius(sub_lat, sub_lng, proj)

    all_bldgs = list(gsi_bldgs)
    for pts in osm_d["bldgs"]:
        if len(pts) >= 3:
            try:
                g = Polygon([proj.to_m(la, lo) for la, lo in pts])
                if g.is_valid and not g.is_empty:
                    all_bldgs.append(g)
            except Exception:
                pass
    b_tree = STRtree(all_bldgs) if all_bldgs else None

    all_roads = list(gsi_roads)
    for pts in osm_d["roads"]:
        try:
            ls = LineString([proj.to_m(la, lo) for la, lo in pts])
            if not ls.is_empty:
                all_roads.append(ls)
        except Exception:
            pass
    r_tree = STRtree(all_roads) if all_roads else None

    wide_roads = list(gsi_wide_roads)
    for pts in osm_d["wide_roads"]:
        try:
            ls = LineString([proj.to_m(la, lo) for la, lo in pts])
            if not ls.is_empty:
                wide_roads.append(ls)
        except Exception:
            pass
    wr_tree = STRtree(wide_roads) if wide_roads else None

    power_lines = list(gsi_powers)
    for pts in osm_d["powers"]:
        try:
            ls = LineString([proj.to_m(la, lo) for la, lo in pts])
            if not ls.is_empty:
                power_lines.append(ls)
        except Exception:
            pass
    pw_tree = STRtree(power_lines) if power_lines else None

    ex_geoms = list(gsi_ex)
    for pts in osm_d["ex_polys"]:
        try:
            g = Polygon([proj.to_m(la, lo) for la, lo in pts])
            if not g.is_valid:
                g = g.buffer(0)
            if not g.is_empty:
                ex_geoms.append(g)
        except Exception:
            pass
    for la, lo, tag in osm_d["ex_pts"]:
        x, y = proj.to_m(la, lo)
        if tag in ("substation", "transformer"):
            rad = 25.0
        elif tag in ("golf_course", "stadium", "sports_centre", "school", "university", "hospital"):
            rad = 100.0
        else:
            rad = 55.0
        ex_geoms.append(Point(x, y).buffer(rad))
    ex_geoms.append(Point(0.0, 0.0).buffer(20.0))
    ex_tree = STRtree(ex_geoms) if ex_geoms else None

    maff_farms, maff_src = maff_client.get_farmlands_in_radius(sub_lat, sub_lng, sub_pref, proj)
    has_maff_data = len(maff_farms) > 0
    all_farms = list(maff_farms)
    for pts in osm_d["farms"]:
        try:
            g = Polygon([proj.to_m(la, lo) for la, lo in pts])
            if not g.is_valid:
                g = g.buffer(0)
            if not g.is_empty:
                all_farms.append(g)
        except Exception:
            pass
    f_tree = STRtree(all_farms) if all_farms else None

    aoji_polys, _ = ksj_a12.get_aoji_zones_in_radius(sub_lat, sub_lng, sub_pref, proj)
    aoji_tree = STRtree(aoji_polys) if aoji_polys else None

    yoto_items, a09_items, zoning_ok = ksj_zoning.get_zoning_in_radius(sub_lat, sub_lng, sub_pref, proj)
    yoto_geoms = [it[0] for it in yoto_items]
    yoto_tree = STRtree(yoto_geoms) if yoto_geoms else None
    yoto_idx_by_id = {id(g): i for i, g in enumerate(yoto_geoms)}
    a09_geoms = [it[0] for it in a09_items]
    a09_tree = STRtree(a09_geoms) if a09_geoms else None
    a09_idx_by_id = {id(g): i for i, g in enumerate(a09_geoms)}

    # Step 1-B: 半径2.0km局所道路グラフ＆物理障壁ルーターを1回初期化
    router = LocalRoadRouter(sub, osm_d, proj, deps, yoto_items)

    moj_parcels, moj_layers = moj_client.get_parcels_in_radius(sub_lat, sub_lng, proj)
    has_kozu_area = len(moj_parcels) >= 15

    sub_elev, _ = dem.get_elev_and_slope(sub_lat, sub_lng)
    non_farm_cands, farm_cands, hz_rej, aoji_rej = [], [], 0, 0
    m6_stats = {
        "straightPass": 0, "roadPass": 0, "roadOverExcl": 0, "roadUnreach": 0,
        "crossRiver": 0, "crossRail": 0, "crossHighway": 0, "underground": 0,
    }

    def classify_zoning(geom, cx, cy):
        pt = Point(cx, cy)
        yoto_name = ""
        if yoto_tree:
            hits = tree_hits(yoto_tree, yoto_geoms, pt.buffer(5.0))
            best_a = 0.0
            for h in hits:
                idx = yoto_idx_by_id.get(id(h))
                if idx is not None:
                    inter_a = h.intersection(geom).area if h.intersects(geom) else 1.0
                    if inter_a >= best_a:
                        best_a = inter_a
                        yoto_name = yoto_items[idx][1]

        if yoto_name:
            if any(k in yoto_name for k in ("工業専用", "工業地域", "準工業")):
                return yoto_name, 10, f"{yoto_name}(DC最適)"
            if any(k in yoto_name for k in ("近隣商業", "商業地域")):
                return yoto_name, 2, yoto_name
            if any(k in yoto_name for k in ("低層住居専用", "田園住居")):
                return yoto_name, -25, f"{yoto_name}(建築制限/騒音注意)"
            return yoto_name, -6, f"{yoto_name}(住居近接注意)"

        if a09_tree:
            hits = tree_hits(a09_tree, a09_geoms, pt.buffer(5.0))
            a09_types = []
            for h in hits:
                idx = a09_idx_by_id.get(id(h))
                if idx is not None:
                    a09_types.append(a09_items[idx][1])
            if "市街化調整区域" in a09_types:
                return "市街化調整区域", -5, "市街化調整区域(許認可要確認)"
            if "市街化区域" in a09_types:
                return "市街化区域(用途未設定)", 0, "市街化区域"
            if a09_types:
                return "非線引き都市計画区域", 1, "非線引き都計域"

        if zoning_ok:
            return "都市計画区域外/白地", 0, "都計外・白地(規制緩)"
        return "用途地域未照合", 0, "用途地域(未取得/要確認)"

    def is_aoji_zone(geom, cx, cy):
        if aoji_tree:
            hits = tree_hits(aoji_tree, aoji_polys, geom)
            if any(h.intersection(geom).area > min(150.0, geom.area * 0.2) for h in hits):
                return True
        if f_tree:
            around_farms = tree_hits(f_tree, all_farms, Point(cx, cy).buffer(250.0))
            around_area = sum(f.area for f in around_farms)
            if around_area > 80000:
                return True
        return False

    def evaluate_geom(geom, kind_forced, raw_label, lots, has_kozu):
        nonlocal hz_rej, aoji_rej
        rep = geom.representative_point()
        if not geom.contains(rep):
            rep = geom.centroid
        cx, cy = rep.x, rep.y
        dm = math.hypot(cx, cy)
        if not (MIN_RADIUS_M <= dm <= MAX_RADIUS_M):
            return
        lat, lng = proj.to_ll(cx, cy)

        check_zone = geom.buffer(4.0) if has_kozu else Point(cx, cy).buffer(22.0 if geom.area < 1650 else 32.0)
        if b_tree:
            near_b = tree_hits(b_tree, all_bldgs, Point(cx, cy).buffer(160.0))
            big_b_hit = any(b.intersects(check_zone) and b.area >= 45.0 for b in near_b)
            small_b_cnt = sum(1 for b in near_b if b.intersects(check_zone) and b.area < 45.0)
            if big_b_hit or small_b_cnt >= 2:
                return
            big_near_b = [b for b in near_b if b.area >= 45.0]
            if len(big_near_b) >= 12:
                return
            bd = min((b.distance(geom) if has_kozu else b.distance(Point(cx, cy)) for b in big_near_b), default=500.0)
            if bd < (22.0 if has_kozu else 30.0):
                return
        else:
            bd = 500.0

        if ex_tree:
            hits = tree_hits(ex_tree, ex_geoms, geom)
            if any(h.intersection(geom).area > min(200.0, geom.area * 0.12) for h in hits):
                return

        if r_tree:
            near_r = tree_hits(r_tree, all_roads, Point(cx, cy).buffer(130.0))
            rd = min((r.distance(Point(cx, cy)) for r in near_r), default=999.0)
            if rd < 14.0 or rd > 125.0:
                return
        else:
            return

        wide_ok = False
        if wr_tree:
            near_wr = tree_hits(wr_tree, wide_roads, Point(cx, cy).buffer(95.0))
            wrd = min((r.distance(Point(cx, cy)) for r in near_wr), default=999.0)
            wide_ok = (wrd <= 90.0)

        elev, slope = dem.get_elev_and_slope(lat, lng)
        if slope is not None and slope > 5.5:
            return
        if sub_elev is not None and elev is not None and (elev - sub_elev < -15.0):
            return

        if hazard.check_hazard_box(lat, lng):
            hz_rej += 1
            return

        farm_ratio = 0.0
        if f_tree:
            f_hits = tree_hits(f_tree, all_farms, geom)
            if f_hits:
                inter_area = sum(f.intersection(geom).area for f in f_hits)
                farm_ratio = min(1.0, inter_area / max(1.0, geom.area))
        kind = kind_forced if kind_forced else ("farm" if farm_ratio >= 0.25 else "non_farm")

        ao_shiro = ""
        if kind == "farm":
            if is_aoji_zone(geom, cx, cy):
                aoji_rej += 1
                return
            ao_shiro = "白地農地(農転候補)"
            farm_txt = ao_shiro
        else:
            farm_txt = f"非農地(筆ポリゴン重複{int(round(farm_ratio * 100))}%)" if has_maff_data else "非農地推定(農地ポリゴン未整備)"

        zoning_label, zone_bonus, zone_note = classify_zoning(geom, cx, cy)

        # === Step 1-B: AI目視の【前】に実道路1.5kmハードフィルタ＆M6算出を実行 ===
        m6_stats["straightPass"] += 1
        r_status, m6_res = router.evaluate_candidate(cx, cy, zoning_label)
        if r_status == "over_1500m":
            m6_stats["roadOverExcl"] += 1
            return
        if r_status != "ok" or m6_res is None:
            m6_stats["roadUnreach"] += 1
            return

        m6_stats["roadPass"] += 1
        rm = m6_res["routeMetrics"]
        if rm["crossRiver"]:
            m6_stats["crossRiver"] += 1
        if rm["crossRail"]:
            m6_stats["crossRail"] += 1
        if rm["crossHighway"]:
            m6_stats["crossHighway"] += 1
        if rm["undergroundSuspected"]:
            m6_stats["underground"] += 1

        bn_pack = build_final_bottleneck(sub, m6_res)
        road_note = "幅員5.5m以上(大型進入○)" if wide_ok else "幅員要確認(5.5m未満道路)"

        pwd = min((pw.distance(Point(cx, cy)) for pw in tree_hits(pw_tree, power_lines, Point(cx, cy).buffer(260.0))), default=999.0) if pw_tree else 999.0
        sqm = geom.area
        tsubo = round(sqm / 3.305785)
        b_disp = round(bd)
        r_disp = round(rd)
        sl_txt = f"{slope}°" if slope is not None else "不明"
        kozu_txt = "公図筆確定" if has_kozu else "公図未整備域(空きブロック)"
        if tsubo < 500:
            size_note = "コンテナ小型300坪級"
        elif tsubo < 750:
            size_note = "中型500坪級"
        elif tsubo > 1350:
            size_note = "大型1400坪超"
        else:
            size_note = "標準900坪級"

        risk_disp = "・".join(bn_pack["m6Risks"]) if bn_pack["m6Risks"] else "横断リスクなし"
        m6_txt = f"実道路{rm['roadDistM']}m(直線{rm['straightDistM']}m) / M6:{bn_pack['modules']['m6']}({risk_disp}) / 最終BN:{bn_pack['finalBottleneckIndex']}"
        meta = f"{m6_txt} / {kozu_txt} / {size_note} / {zone_note} / {road_note} / {farm_txt} / 道路{r_disp}m / 建物{b_disp}m / 傾斜{sl_txt} / ハザード外"

        item = {
            "lat": round(lat, 6), "lng": round(lng, 6), "kind": kind,
            "rawLabel": f"{raw_label} [{ao_shiro or ('非農地・農地台帳外' if has_maff_data else '非農地推定')}]",
            "bDisp": f"{b_disp}m", "metaTxt": meta,
            "roadNote": road_note, "zoneNote": zone_note,
            "roadWidthOk": wide_ok, "zoning": zoning_label,
            "title": f"{raw_label} [{farm_txt} / 建物{b_disp}m]",
            "detailName": meta,
            "lotCount": lots, "sqm": round(sqm), "tsubo": tsubo,
            "distKm": round(dm / 1000.0, 2),
            "roadDistKm": round(rm["roadDistM"] / 1000.0, 2),
            "nearestBldgM": b_disp, "nearestRoadM": r_disp,
            "elevM": elev, "slopeDeg": slope, "powerNear": pwd <= 250.0,
            "score": score_candidate(kind, has_kozu, rm["roadDistM"], tsubo, bd, rd, wide_ok, slope, pwd <= 250.0, zone_bonus),
            "modules": bn_pack["modules"],
            "m2Status": bn_pack["m2Status"],
            "finalBottleneckIndex": bn_pack["finalBottleneckIndex"],
            "finalBottleneckModule": bn_pack["finalBottleneckModule"],
            "finalBottleneckReason": bn_pack["finalBottleneckReason"],
            "m6Risks": bn_pack["m6Risks"],
            "routeMetrics": bn_pack["routeMetrics"],
        }
        if kind == "non_farm":
            non_farm_cands.append(item)
        else:
            farm_cands.append(item)

    if has_kozu_area:
        valid_parcels = []
        for p in moj_parcels:
            g = p["geom"]
            dm = math.hypot(g.centroid.x, g.centroid.y)
            if dm > MAX_RADIUS_M + 80:
                continue
            if g.area > 12000 or g.area < 180:
                continue
            if g.buffer(-4.0).is_empty:
                continue
            if b_tree and any(b.area >= 45.0 and b.intersects(g.buffer(2.0)) for b in tree_hits(b_tree, all_bldgs, g.buffer(2.0))):
                continue
            if ex_tree and any(h.intersection(g).area > min(120.0, g.area * 0.15) for h in tree_hits(ex_tree, ex_geoms, g)):
                continue
            f_ratio = 0.0
            if f_tree:
                fh = tree_hits(f_tree, all_farms, g)
                if fh:
                    f_ratio = min(1.0, sum(f.intersection(g).area for f in fh) / g.area)
            p["kind"] = "farm" if f_ratio >= 0.25 else "non_farm"
            valid_parcels.append(p)

        for p in valid_parcels:
            if MIN_AREA_SQM <= p["area"] <= 8000 and is_buildable_shape(p["geom"], 18.0):
                lbl = f"公図単筆({p['label']})" if p["label"] else "公図単筆"
                evaluate_geom(p["geom"], p["kind"], lbl, 1, True)

        small = [p for p in valid_parcels if 180 <= p["area"] < 1650]
        if small:
            sm_geoms = [p["geom"] for p in small]
            sm_tree = STRtree(sm_geoms)
            idx_by_id = {id(g): i for i, g in enumerate(sm_geoms)}
            seen_sets = set()
            for i, base in enumerate(small):
                cluster_idx = [i]
                cur_geom = base["geom"]
                cur_area = base["area"]
                for _ in range(5):
                    hits = tree_hits(sm_tree, sm_geoms, cur_geom.buffer(3.5))
                    best_j, best_area = None, 0.0
                    for h in hits:
                        j = idx_by_id.get(id(h))
                        if j is None or j in cluster_idx or small[j]["kind"] != base["kind"]:
                            continue
                        if cur_area + small[j]["area"] <= 5500:
                            if small[j]["area"] > best_area:
                                best_area = small[j]["area"]
                                best_j = j
                    if best_j is None:
                        break
                    cluster_idx.append(best_j)
                    cur_geom = unary_union([cur_geom, small[best_j]["geom"]])
                    cur_area = cur_geom.area
                    if 2500 <= cur_area <= 4400:
                        break
                if len(cluster_idx) >= 2 and MIN_AREA_SQM <= cur_area <= 5500:
                    fkey = frozenset(cluster_idx)
                    if fkey not in seen_sets:
                        seen_sets.add(fkey)
                        if cur_geom.geom_type == "Polygon" and is_buildable_shape(cur_geom, 18.0):
                            evaluate_geom(cur_geom, base["kind"], f"公図{len(cluster_idx)}筆合算", len(cluster_idx), True)

    if (not has_kozu_area) or (len(non_farm_cands) < 12):
        for tag, pts in osm_d["targets"]:
            try:
                g = Polygon([proj.to_m(la, lo) for la, lo in pts])
                if not g.is_valid:
                    g = g.buffer(0)
                if MIN_AREA_SQM <= g.area <= 8000 and is_buildable_shape(g, 18.0):
                    evaluate_geom(g, None, f"雑種地等({tag})", 1, False)
            except Exception:
                pass

        step = 65
        seen_lg = []
        for gx in range(-int(MAX_RADIUS_M), int(MAX_RADIUS_M) + 1, step):
            for gy in range(-int(MAX_RADIUS_M), int(MAX_RADIUS_M) + 1, step):
                dm = math.hypot(gx, gy)
                if not (MIN_RADIUS_M <= dm <= MAX_RADIUS_M):
                    continue
                if any(math.hypot(gx - sx, gy - sy) < 120 for sx, sy in seen_lg):
                    continue
                blk = box(gx - 27.5, gy - 27.5, gx + 27.5, gy + 27.5)
                if b_tree and any(b.area >= 45.0 for b in tree_hits(b_tree, all_bldgs, blk.buffer(10.0))):
                    continue
                if ex_tree and tree_hits(ex_tree, ex_geoms, blk):
                    continue
                if r_tree:
                    nr = tree_hits(r_tree, all_roads, Point(gx, gy).buffer(110.0))
                    if not nr:
                        continue
                    rd = min(r.distance(Point(gx, gy)) for r in nr)
                    if rd < 26.0 or rd > 110.0:
                        continue
                seen_lg.append((gx, gy))
                evaluate_geom(blk, None, "空き平地900坪枠", 0, False)

        seen_sm = list(seen_lg)
        for gx in range(-int(MAX_RADIUS_M), int(MAX_RADIUS_M) + 1, step):
            for gy in range(-int(MAX_RADIUS_M), int(MAX_RADIUS_M) + 1, step):
                dm = math.hypot(gx, gy)
                if not (MIN_RADIUS_M <= dm <= MAX_RADIUS_M):
                    continue
                if any(math.hypot(gx - sx, gy - sy) < 120 for sx, sy in seen_sm):
                    continue
                blk_sm = box(gx - 21.5, gy - 21.5, gx + 21.5, gy + 21.5)
                if b_tree and any(b.area >= 45.0 for b in tree_hits(b_tree, all_bldgs, blk_sm.buffer(8.0))):
                    continue
                if ex_tree and tree_hits(ex_tree, ex_geoms, blk_sm):
                    continue
                if r_tree:
                    nr = tree_hits(r_tree, all_roads, Point(gx, gy).buffer(115.0))
                    if not nr:
                        continue
                    rd = min(r.distance(Point(gx, gy)) for r in nr)
                    if rd < 18.0 or rd > 115.0:
                        continue
                seen_sm.append((gx, gy))
                evaluate_geom(blk_sm, None, "空き平地560坪枠", 0, False)

        seen_xs = list(seen_sm)
        for gx in range(-int(MAX_RADIUS_M), int(MAX_RADIUS_M) + 1, step):
            for gy in range(-int(MAX_RADIUS_M), int(MAX_RADIUS_M) + 1, step):
                dm = math.hypot(gx, gy)
                if not (MIN_RADIUS_M <= dm <= MAX_RADIUS_M):
                    continue
                if any(math.hypot(gx - sx, gy - sy) < 120 for sx, sy in seen_xs):
                    continue
                blk_xs = box(gx - 16.5, gy - 16.5, gx + 16.5, gy + 16.5)
                if b_tree and any(b.area >= 45.0 for b in tree_hits(b_tree, all_bldgs, blk_xs.buffer(6.0))):
                    continue
                if ex_tree and tree_hits(ex_tree, ex_geoms, blk_xs):
                    continue
                if r_tree:
                    nr = tree_hits(r_tree, all_roads, Point(gx, gy).buffer(115.0))
                    if not nr:
                        continue
                    rd = min(r.distance(Point(gx, gy)) for r in nr)
                    if rd < 16.0 or rd > 115.0:
                        continue
                seen_xs.append((gx, gy))
                evaluate_geom(blk_xs, None, "コンテナ用330坪枠", 0, False)

    def dedup_pick(lst, limit_n, min_sep=140):
        lst.sort(key=lambda x: (-x["finalBottleneckIndex"], -x["modules"]["m6"], -x["score"], x["routeMetrics"]["roadDistM"]))
        picked = []
        for c in lst:
            if not any(haversine_m(c["lat"], c["lng"], p["lat"], p["lng"]) < min_sep for p in picked):
                picked.append(c)
                if len(picked) >= limit_n:
                    break
        return picked

    # 第1段階: 雑種地・空き地・資材置場(非農地・実道路1.5km以内確定済)を最優先で最大18件AI審査
    pre_nf = dedup_pick(non_farm_cands, 18, min_sep=140)
    nf_ok, nf_near, nf_forest, ai_model_nf = [], [], [], "skip"
    if pre_nf:
        nf_ok, nf_near, nf_forest, ai_model_nf = ai_reviewer.review_batch(
            sub.get("name", ""), pre_nf, mode="non_farm", has_maff_data=has_maff_data
        )

    final, primary_list, near_list = [], [], []
    f_ok, f_near, ai_model_f, pre_f_cnt = [], [], "skip", 0

    if nf_ok or nf_near:
        used_mode = "non_farm"
        for c in nf_ok:
            c["tier"] = "primary"
            if c["tsubo"] < 500:
                c["title"] = f"[本命・300坪級約{c['tsubo']}坪:{c['aiLandType']}] {c['rawLabel']} [実道{c['routeMetrics']['roadDistM']}m]"
            elif c["tsubo"] < 750:
                c["title"] = f"[本命・小型約{c['tsubo']}坪:{c['aiLandType']}] {c['rawLabel']} [実道{c['routeMetrics']['roadDistM']}m]"
            else:
                c["title"] = f"[AI承認:{c['aiLandType']}] {c['rawLabel']} [実道{c['routeMetrics']['roadDistM']}m]"
            c["detailName"] = f"{c['metaTxt']} / AI所見: {c['aiReason']}"
            primary_list.append(c)
        for c in nf_near:
            c["tier"] = "near"
            c["score"] = min(74, max(35, c["score"] - 14))
            c["title"] = f"[次点:{c['aiLandType']}] {c['rawLabel']} [実道{c['routeMetrics']['roadDistM']}m]"
            c["detailName"] = f"【惜しい次点候補】{c['metaTxt']} / AI所見: {c['aiReason']}"
            near_list.append(c)
    else:
        pre_f = dedup_pick(farm_cands, 8, min_sep=150)
        pre_f_cnt = len(pre_f)
        if pre_f:
            f_ok, f_near, _, ai_model_f = ai_reviewer.review_batch(
                sub.get("name", ""), pre_f, mode="farm", has_maff_data=has_maff_data
            )
        if f_ok or f_near:
            used_mode = "farm_shiroji"
            for c in f_ok:
                c["tier"] = "primary"
                c["title"] = f"[AI承認:{c['aiLandType']}] {c['rawLabel']} [実道{c['routeMetrics']['roadDistM']}m]"
                c["detailName"] = f"【白地農地(非農地0件のため参考)】{c['metaTxt']} / AI所見: {c['aiReason']}"
                primary_list.append(c)
            for c in f_near:
                c["tier"] = "near"
                c["score"] = min(62, max(25, c["score"] - 15))
                c["title"] = f"[次点・白地:{c['aiLandType']}] {c['rawLabel']} [実道{c['routeMetrics']['roadDistM']}m]"
                c["detailName"] = f"【次点・白地農地】{c['metaTxt']} / AI所見: {c['aiReason']}"
                near_list.append(c)
        elif nf_forest:
            used_mode = "forest_fallback"
            nf_forest.sort(key=lambda x: (-x["finalBottleneckIndex"], -x["score"], x["routeMetrics"]["roadDistM"]))
            for c in nf_forest[:3]:
                c["tier"] = "near"
                c["score"] = min(55, max(20, c["score"] - 25))
                c["title"] = f"[参考・林地:{c['aiLandType']}] {c['rawLabel']} [実道{c['routeMetrics']['roadDistM']}m]"
                c["detailName"] = f"【参考・林地(空き地/白地農地0件のため)】{c['metaTxt']} / AI所見: {c['aiReason']}"
                near_list.append(c)
        else:
            used_mode = "non_farm"

    primary_list.sort(key=lambda x: (-x["finalBottleneckIndex"], -x["modules"]["m6"], -x["score"], x["routeMetrics"]["roadDistM"]))
    near_list.sort(key=lambda x: (-x["finalBottleneckIndex"], -x["modules"]["m6"], -x["score"], x["routeMetrics"]["roadDistM"]))

    for c in primary_list:
        if not any(haversine_m(c["lat"], c["lng"], p["lat"], p["lng"]) < 120 for p in final):
            final.append(c)
            if len(final) >= TARGET_TOTAL_PINS:
                break
    if len(final) < TARGET_TOTAL_PINS:
        for c in near_list:
            if not any(haversine_m(c["lat"], c["lng"], p["lat"], p["lng"]) < 120 for p in final):
                final.append(c)
                if len(final) >= TARGET_TOTAL_PINS:
                    break

    for c in final:
        c.pop("rawLabel", None)
        c.pop("bDisp", None)
        c.pop("metaTxt", None)
        c.pop("roadNote", None)
        c.pop("zoneNote", None)

    ai_model = ai_model_nf if ai_model_nf != "skip" else ai_model_f
    ok_cnt = sum(1 for c in final if c.get("tier") == "primary")
    near_cnt = sum(1 for c in final if c.get("tier") == "near")
    stats = {
        "kozuParcels": len(moj_parcels), "maffFarms": len(maff_farms), "maffSrc": maff_src,
        "gsiVer": gsi_ver, "bldgs": len(all_bldgs), "hzRej": hz_rej, "aojiRej": aoji_rej,
        "yotoCnt": len(yoto_items), "a09Cnt": len(a09_items),
        "preNf": len(pre_nf), "preF": pre_f_cnt, "mode": used_mode,
        "aiModel": ai_model, "mojLayers": moj_layers,
        "okCnt": ok_cnt, "nearCnt": near_cnt,
        "m6Stats": m6_stats,
        "routerReady": router.ready,
    }
    return final, stats


def main():
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except Exception:
        pass
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=30)
    parser.add_argument("--keyword", type=str, default="")
    parser.add_argument("--reset", action="store_true")
    args = parser.parse_args()

    subs = json.loads(TEPCO_JSON.read_text(encoding="utf-8")).get("substations", [])
    eligible_subs = [s for s in subs if is_eligible_substation(s)]
    print(
        f"[INFO] 座標確度フィルタ (exact_osm / manual_override限定): "
        f"全{len(subs)}変電所 -> 通過 {len(eligible_subs)}変電所 (除外 {len(subs) - len(eligible_subs)}変電所)"
    )

    if args.reset or not OUT_JSON.exists():
        by_key = {}
        scanned_meta = {}
        if args.reset:
            print("[INFO] --reset 指定のため既存データを全消去して最初から作成します")
    else:
        raw_out = json.loads(OUT_JSON.read_text(encoding="utf-8"))
        raw_by_key = raw_out.get("byKey", {})
        by_key = {k: v for k, v in raw_by_key.items() if v.get("scoutVersion") == SCOUT_VERSION}
        raw_meta = raw_out.get("scannedMeta", {})
        scanned_meta = {k: v for k, v in raw_meta.items() if v.get("scoutVersion") == SCOUT_VERSION}
        # 旧形式互換：by_keyにある最新バージョンもscanned_metaへ補完
        for k, v in by_key.items():
            if k not in scanned_meta:
                scanned_meta[k] = {
                    "scoutVersion": SCOUT_VERSION,
                    "scannedAt": v.get("scannedAt", ""),
                    "pinCount": len(v.get("candidates", [])),
                }
        dropped = len(raw_by_key) - len(by_key)
        if dropped > 0:
            print(f"[INFO] 旧バージョンの古い候補データを自動除外しました: {dropped}変電所")

    if args.keyword:
        kw_hits = [s for s in eligible_subs if (args.keyword in s.get("name", "") or args.keyword in s.get("pref", ""))]
        kw_hits.sort(key=sub_priority_key, reverse=True)
        targets = kw_hits[: args.limit]
        skipped_already = 0
    else:
        ordered = sorted(eligible_subs, key=sub_priority_key, reverse=True)
        unscanned = []
        skipped_already = 0
        for s in ordered:
            k = f"{s.get('pref', '')}::{s.get('name', '')}"
            if k in scanned_meta and scanned_meta[k].get("scoutVersion") == SCOUT_VERSION:
                skipped_already += 1
                continue
            unscanned.append(s)
        targets = unscanned[: args.limit]

    print(
        f"[INFO] 周辺用地スカウト {SCOUT_VERSION} (Step 1-B: 実道路1.5km限定＋M6物理ルート交差＋未スキャン自動スキップ): "
        f"既スキャン自動スキップ={skipped_already}変電所 / 今回対象={len(targets)}変電所"
    )
    if not targets:
        print("[WARN] 今回のスキャン対象変電所が0件です（全対象スキャン済または該当なし）")
        return

    deps = ensure_deps()
    dem = GsiDemClient(deps["Image"])
    gsi_vec = GsiVectorClient(deps)
    moj_client = MojParcelClient(deps)
    maff_client = MaffFudeClient(deps)
    ksj_a12 = KsjAgriZoneClient(deps)
    ksj_zoning = KsjZoningClient(deps)
    hazard = GsiHazardClient(deps["Image"])
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    print(f"[INFO] Gemini AI高精細航空写真判定: {'有効' if api_key else '無効(キー未設定)'}")
    ai_reviewer = GsiAerialAiReviewer(deps["Image"], deps["ImageDraw"], deps["ImageFont"], api_key)

    # 1パス一括PBF抽出（県境帯の変電所は関東・中部両PBFを自動マージ）
    region_buckets = {}
    for s in targets:
        skey = f"{s.get('pref', '')}::{s.get('name', '')}"
        for reg in sub_regions_for_pbf(s):
            region_buckets.setdefault(reg, []).append((skey, s))

    sub_osm_by_key = {}
    for reg, keyed_subs in region_buckets.items():
        pbf_path = download_pbf(reg)
        extract_region_osm_into(deps["osmium"], pbf_path, keyed_subs, sub_osm_by_key, radius=ROUTE_CROP_RADIUS_M)
        gc.collect()

    tot_m6 = {
        "straightPass": 0, "roadPass": 0, "roadOverExcl": 0, "roadUnreach": 0,
        "crossRiver": 0, "crossRail": 0, "crossHighway": 0, "underground": 0,
    }
    sc_cnt, pin_cnt, done_idx = 0, 0, 0
    now_str = datetime.now(JST).strftime("%Y-%m-%d %H:%M JST")

    for sub in targets:
        done_idx += 1
        key = f"{sub.get('pref', '')}::{sub.get('name', '')}"
        osm_d = sub_osm_by_key.get(key) or new_empty_osm_bucket()
        cands, st = analyze_substation_area(
            sub, osm_d, deps, dem, gsi_vec, moj_client, maff_client, ksj_a12, ksj_zoning, hazard, ai_reviewer
        )
        ms = st["m6Stats"]
        for k_m in tot_m6:
            tot_m6[k_m] += ms[k_m]

        print(
            f"  [{done_idx}/{len(targets)}] {sub.get('name')} ({sub.get('pref')}) "
            f"直線1.5km:{ms['straightPass']}->実道1.5km:{ms['roadPass']}(超:{ms['roadOverExcl']}/不能:{ms['roadUnreach']}) "
            f"| 一次(非農{st['preNf']}/白地{st['preF']}) -> [{st['mode']}/{st['aiModel']}] 本命{st['okCnt']}件/次点{st['nearCnt']}件"
        )
        scanned_meta[key] = {
            "scoutVersion": SCOUT_VERSION,
            "scannedAt": now_str,
            "pinCount": len(cands),
            "subId": sub.get("id", ""),
        }
        if cands:
            by_key[key] = {
                "subId": sub.get("id", ""), "name": sub.get("name", ""), "pref": sub.get("pref", ""),
                "osmRegion": sub.get("osmRegion", "kanto"),
                "coordAccuracy": sub.get("coordAccuracy", "exact_osm"),
                "subBottleneckIndex": sub.get("bottleneckIndex"),
                "subModules": sub.get("modules"),
                "m2Status": sub.get("m2Status"),
                "scoutVersion": SCOUT_VERSION,
                "scannedAt": now_str,
                "candidates": cands,
            }
            sc_cnt += 1
            pin_cnt += len(cands)
            top0 = cands[0]
            print(
                f"    -> Top: {top0['title']} | BN:{top0['finalBottleneckIndex']} "
                f"(M1:{top0['modules']['m1']}/M2:{top0['modules']['m2']}/M6:{top0['modules']['m6']}) "
                f"| 土地点:{top0['score']}点"
            )
        else:
            by_key.pop(key, None)
            print("    -> 有望候補なし（既存ピンがあれば削除）")

    del sub_osm_by_key
    gc.collect()

    all_pins_list = []
    for k, entry in by_key.items():
        for c in entry.get("candidates", []):
            all_pins_list.append((entry.get("name", ""), entry.get("pref", ""), c))

    all_pins = len(all_pins_list)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps({
        "updatedAt": now_str,
        "scoutVersion": SCOUT_VERSION,
        "scannedSubstationsCount": len(by_key),
        "totalScannedMetaCount": len(scanned_meta),
        "totalCandidatePins": all_pins,
        "byKey": by_key,
        "scannedMeta": scanned_meta,
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    # === Step 1-B 検算用コンソールログ出力 ===
    print("=" * 72)
    print(f"[VERIFY Step 1-B] 座標確度フィルタ通過変電所数: {len(eligible_subs)} / {len(subs)} 変電所 (今回スキャン: {len(targets)}件)")
    print(
        f"[VERIFY Step 1-B] 1次(直線1.5km)通過土地: {tot_m6['straightPass']}件 -> "
        f"実道路1.5km以内通過: {tot_m6['roadPass']}件 "
        f"(実道路1.5km超除外: {tot_m6['roadOverExcl']}件 / 到達不能除外: {tot_m6['roadUnreach']}件)"
    )
    print(
        f"[VERIFY Step 1-B] 交差リスク検出件数(実道路通過ベース): "
        f"主要河川横断={tot_m6['crossRiver']}件 / 鉄道横断(地下鉄・トンネル除外)={tot_m6['crossRail']}件 / "
        f"高速道路横断={tot_m6['crossHighway']}件 / 無電柱化疑い={tot_m6['underground']}件"
    )
    all_pins_list.sort(
        key=lambda item: (
            -(item[2].get("finalBottleneckIndex") or 0),
            -((item[2].get("modules") or {}).get("m6") or 0),
            -(item[2].get("score") or 0),
            (item[2].get("routeMetrics") or {}).get("roadDistM", 9999),
        )
    )
    print(f"[VERIFY Step 1-B] finalBottleneckIndex 上位10件の土地候補サマリー (全{all_pins}ピン中):")
    for rank_i, (sname, spref, c) in enumerate(all_pins_list[:10], 1):
        mods = c.get("modules") or {}
        rm = c.get("routeMetrics") or {}
        risks = c.get("m6Risks") or []
        risk_str = ", ".join(risks) if risks else "なし"
        print(
            f"  #{rank_i:02d} {sname} ({spref}) | "
            f"直線:{rm.get('straightDistM', '-')}m / 実道路:{rm.get('roadDistM', '-')}m | "
            f"M1:{mods.get('m1', '-')} / M2:{mods.get('m2', '-')} / M6:{mods.get('m6', '-')} | "
            f"finalBN:{c.get('finalBottleneckIndex', '-')} | リスク:[{risk_str}]"
        )
    print("=" * 72)
    print(f"[DONE] 完了: 今回更新 {sc_cnt}変電所({pin_cnt}ピン) / 累計 {len(by_key)}変電所({all_pins}ピン) を保存")


if __name__ == "__main__":
    main()
