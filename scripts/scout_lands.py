#!/usr/bin/env python3
"""GridScout 6.6kV v5.0 - 1.5km集中・公図×農地×GSI×OSM×高精細AI 統合スカウト"""
import argparse, base64, gc, gzip, io, json, math, os, re, subprocess, sys, time
from datetime import datetime, timezone, timedelta
from pathlib import Path
import requests

DATA_DIR = Path("data")
CACHE_DIR = Path(".osm_cache")
TEPCO_JSON = DATA_DIR / "tepco_latest.json"
OUT_JSON = DATA_DIR / "land_candidates.json"
JST = timezone(timedelta(hours=9))
SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "GridScout66kV-LandScout/5.0 (+https://github.com/875tokaemta/gridscout-tepco)"})

MAX_RADIUS_M = 1500.0
MIN_RADIUS_M = 150.0

PBF_URLS = {
    "kanto": "https://download.geofabrik.de/asia/japan/kanto-latest.osm.pbf",
    "chubu": "https://download.geofabrik.de/asia/japan/chubu-latest.osm.pbf",
    "tohoku": "https://download.geofabrik.de/asia/japan/tohoku-latest.osm.pbf",
}

MOJ_MVT_URLS = [
    "https://tiles.kmproj.com/mojxml/2025/{z}/{x}/{y}.mvt",
]
MOJ_PMTILES_URLS = [
    "https://habs.rad.naro.go.jp/spatial_data/amx/a.pmtiles",
    "https://data.source.coop/smartmaps/amx-2024-04/MojMap_amx_2024.pmtiles",
]
MAFF_PMTILES_URLS = [
    "https://zksdx.org/map/opendata/maff/fude_polygon/tiles/maff-fude-2026_z14-17.pmtiles",
    "https://zksdx.org/map/opendata/maff/fude_polygon/tiles/maff-fude-2025_z14-17.pmtiles",
    "https://zksdx.org/map/opendata/maff/fude_polygon/tiles/maff-fude-2024_z14-17.pmtiles",
]

GOOD_HW = {"trunk", "primary", "secondary", "tertiary", "unclassified", "residential"}
FARM_LU = {"farmland", "farmyard", "orchard", "vineyard", "greenhouse_horticulture", "meadow", "allotments"}
EX_LU = {
    "residential", "forest", "cemetery", "military", "reservoir", "basin", "railway",
    "education", "religious", "recreation_ground", "village_green", "garages", "commercial", "retail", "industrial",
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
GEMINI_MODELS = ["gemini-3.8-flash", "gemini-3.5-flash-lite", "gemini-2.5-flash-lite"]


def ensure_deps():
    pkgs = []
    for mod, pkg in (
        ("osmium", "osmium"),
        ("mapbox_vector_tile", "mapbox-vector-tile"),
        ("PIL", "pillow"),
        ("pmtiles", "pmtiles"),
        ("shapely", "shapely"),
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
    from shapely.geometry import Point, Polygon, LineString, box
    from shapely.ops import unary_union
    from shapely.strtree import STRtree
    return {
        "osmium": osmium, "mvt": mapbox_vector_tile,
        "Image": Image, "ImageDraw": ImageDraw, "ImageFont": ImageFont,
        "PmReader": PmReader, "Point": Point, "Polygon": Polygon,
        "LineString": LineString, "box": box, "unary_union": unary_union, "STRtree": STRtree,
    }


def sub_region(sub):
    pref = sub.get("pref", "")
    if "福島" in pref:
        return "tohoku"
    if any(k in pref for k in ("新潟", "長野", "山梨", "静岡")):
        return "chubu"
    return "kanto"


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


class RemotePmtilesSource:
    def __init__(self, PmReader, url):
        self.url = url
        self.PmReader = PmReader
        self.range_cache = {}
        self.reader = None
        self.failed = False
        self.meta = None

    def _get_bytes(self, offset, length):
        key = (offset, length)
        if key in self.range_cache:
            return self.range_cache[key]
        for _ in range(2):
            try:
                r = SESSION.get(
                    self.url,
                    headers={"Range": f"bytes={offset}-{offset + length - 1}"},
                    timeout=15,
                )
                if r.status_code in (200, 206):
                    data = r.content
                    if len(self.range_cache) < 256 and length <= 512_000:
                        self.range_cache[key] = data
                    return data
            except Exception:
                time.sleep(0.5)
        raise RuntimeError(f"PMTiles range read failed: {self.url}")

    def init_reader(self):
        if self.reader is not None:
            return True
        if self.failed:
            return False
        try:
            rd = self.PmReader(self._get_bytes)
            self.meta = rd.metadata() or {}
            self.reader = rd
            return True
        except Exception:
            self.failed = True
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
        self.pm_sources = [RemotePmtilesSource(deps["PmReader"], u) for u in MAFF_PMTILES_URLS]
        self.active_src = None
        self.tile_cache = {}

    def _fetch_tile(self, z, tx, ty):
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

    def get_farmlands_in_radius(self, sub_lat, sub_lng, proj, radius_m=MAX_RADIUS_M):
        z = 15
        tx_rng, ty_rng = tile_range_for_radius(sub_lat, sub_lng, radius_m, z)
        farms = []
        for tx in tx_rng:
            for ty in ty_rng:
                dec = self._fetch_tile(z, tx, ty)
                if not dec:
                    continue
                for lname, layer in dec.items():
                    for g, props in mvt_layer_polygons(self.Polygon, proj, tx, ty, z, layer):
                        if g.area >= 50:
                            farms.append(g)
        return farms


class GsiVectorClient:
    def __init__(self, deps):
        self.mvt = deps["mvt"]
        self.Polygon = deps["Polygon"]
        self.LineString = deps["LineString"]
        self.tile_cache = {}

    def _get_tile(self, tx, ty, z=14):
        if (z, tx, ty) in self.tile_cache:
            return self.tile_cache[(z, tx, ty)]
        dec = None
        try:
            r = SESSION.get(f"https://cyberjapandata.gsi.go.jp/xyz/experimental_bvmap/{z}/{tx}/{ty}.pbf", timeout=10)
            if r.status_code == 200 and r.content:
                dec = decode_mvt_bytes(self.mvt, r.content)
        except Exception:
            dec = None
        self.tile_cache[(z, tx, ty)] = dec
        return dec

    def get_features_in_radius(self, sub_lat, sub_lng, proj, radius_m=MAX_RADIUS_M + 200.0):
        z = 14
        tx_rng, ty_rng = tile_range_for_radius(sub_lat, sub_lng, radius_m, z)
        bldgs, roads, ex_geoms = [], [], []
        for tx in tx_rng:
            for ty in ty_rng:
                dec = self._get_tile(tx, ty, z)
                if not dec:
                    continue
                if "building" in dec:
                    for g, _ in mvt_layer_polygons(self.Polygon, proj, tx, ty, z, dec["building"]):
                        bldgs.append(g)
                if "road" in dec:
                    layer = dec["road"]
                    ext = float(layer.get("extent", 4096) or 4096)
                    for feat in layer.get("features", []):
                        geom = feat.get("geometry") or {}
                        gt, coords = geom.get("type"), geom.get("coordinates") or []
                        lines = [coords] if gt == "LineString" else (coords if gt == "MultiLineString" else [])
                        for ln in lines:
                            if len(ln) >= 2:
                                pts = [proj.to_m(*tile_px_to_latlng(tx, ty, p[0], p[1], ext, z)) for p in ln]
                                try:
                                    ls = self.LineString(pts)
                                    if not ls.is_empty:
                                        roads.append(ls)
                                except Exception:
                                    pass
                for lname in ("waterarea", "river", "lake", "railway"):
                    if lname not in dec:
                        continue
                    layer = dec[lname]
                    ext = float(layer.get("extent", 4096) or 4096)
                    for feat in layer.get("features", []):
                        geom = feat.get("geometry") or {}
                        gt, coords = geom.get("type"), geom.get("coordinates") or []
                        if gt == "Polygon":
                            g = ring_to_m_poly(self.Polygon, proj, tx, ty, ext, z, coords)
                            if g is not None:
                                ex_geoms.append(g)
                        elif gt == "MultiPolygon":
                            for pc in coords:
                                g = ring_to_m_poly(self.Polygon, proj, tx, ty, ext, z, pc)
                                if g is not None:
                                    ex_geoms.append(g)
                        elif gt in ("LineString", "MultiLineString"):
                            lines = [coords] if gt == "LineString" else coords
                            for ln in lines:
                                if len(ln) >= 2:
                                    pts = [proj.to_m(*tile_px_to_latlng(tx, ty, p[0], p[1], ext, z)) for p in ln]
                                    try:
                                        ex_geoms.append(self.LineString(pts).buffer(14.0))
                                    except Exception:
                                        pass
        return bldgs, roads, ex_geoms


class GsiDemClient:
    def __init__(self):
        self.cache = {}

    def _get_tile(self, tx, ty, z=14):
        if (z, tx, ty) in self.cache:
            return self.cache[(z, tx, ty)]
        grid = None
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


class GsiAerialAiReviewer:
    def __init__(self, Image, ImageDraw, ImageFont, api_key):
        self.Image, self.ImageDraw, self.ImageFont = Image, ImageDraw, ImageFont
        self.api_key = api_key
        self.tile_cache = {}
        try:
            self.font = ImageFont.load_default(size=20)
        except TypeError:
            self.font = ImageFont.load_default()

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

    def make_patch(self, lat, lng, num_label):
        out_sz = 320
        lr = math.radians(lat)
        canvas = self._render_view(lat, lng, 18, 320, out_sz)
        z_used, scale = 18, 1.0
        if canvas is None:
            canvas = self._render_view(lat, lng, 17, 160, out_sz)
            z_used, scale = 17, 2.0
        if canvas is None:
            canvas = self.Image.new("RGB", (out_sz, out_sz), (40, 40, 40))
        draw = self.ImageDraw.Draw(canvas)
        mpp = 156543.03392 * math.cos(lr) / (2 ** z_used)
        hp = max(32, min(75, int(round((27.3 / mpp) * scale))))
        c = out_sz // 2
        draw.rectangle([c - hp, c - hp, c + hp, c + hp], outline=(255, 45, 45), width=4)
        draw.line([(c - 8, c), (c + 8, c)], fill=(255, 255, 0), width=2)
        draw.line([(c, c - 8), (c, c + 8)], fill=(255, 255, 0), width=2)
        draw.rectangle([0, 0, 62, 30], fill=(0, 0, 0))
        draw.text((8, 4), f"#{num_label}", fill=(255, 255, 0), font=self.font)
        return canvas

    def review_batch(self, sub_name, cands, mode="non_farm"):
        if not self.api_key or not cands:
            return cands, "no_key"
        cols, pad, sz = 3, 6, 320
        rows = math.ceil(len(cands) / cols)
        sheet = self.Image.new("RGB", (cols * sz + (cols - 1) * pad, rows * sz + (rows - 1) * pad), (25, 25, 25))
        lines = []
        for idx, c in enumerate(cands, 1):
            patch = self.make_patch(c["lat"], c["lng"], idx)
            r, col = (idx - 1) // cols, (idx - 1) % cols
            sheet.paste(patch, (col * (sz + pad), r * (sz + pad)))
            lines.append(f"#{idx}: {c['rawLabel']} / 約{c['tsubo']}坪 / 距離{c['distKm']}km")

        buf = io.BytesIO()
        sheet.save(buf, format="JPEG", quality=88)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        if mode == "non_farm":
            farm_rule = (
                "5. 赤枠内が、明らかに耕作中の水田・畝のある畑・果樹園（現役農地）に見える場合は、"
                "非農地候補としては不適合のため ok: false（landTypeは「現役農地」）にしてください。\n\n"
                "逆に、建物・駐車車両・白線・農作物・深い森のない更地、雑種地、資材置場、砂利敷き空き地、荒地、休耕草地で赤枠900坪が収まるなら ok: true にしてください。"
            )
        else:
            farm_rule = (
                "5. 今回は非農地が見つからなかった変電所向けの「農地転用候補」の最終確認です。平地農地でも、赤枠内や直近に建物・ビニールハウス・ソーラーパネルが無ければ ok: true にしてください。"
            )
        prompt = (
            f"あなたは日本の高圧データセンター(約900坪=55m×55m)の用地選定審査官です。\n"
            f"画像は{sub_name}変電所(1.5km圏内)の候補地(#1〜#{len(cands)})の高精細航空写真です。\n"
            f"各パネル中央の【赤い四角枠が約900坪の建設予定地】です。\n\n"
            f"【候補リスト】\n" + "\n".join(lines) + "\n\n"
            f"次のNG条件に1つでも該当する場合は厳格に ok: false にしてください:\n"
            f"1. 赤枠内または枠のすぐ横に建物・民家・倉庫・工場建屋・ビニールハウス・太陽光パネルがある\n"
            f"2. 駐車場の白線や駐車車両がある現役駐車場、またはゴルフ場・野球場・サッカー場・陸上競技場・テニスコート・公園・学校・商業/工場敷地である\n"
            f"3. 赤枠内の大部分が深い森林・山林・崖・河川・池・湿地である\n"
            f"4. 道路の真上、または住宅街の狭い隙間、あるいは周囲に道路が全く見えない孤立地である\n"
            f"{farm_rule}\n\n"
            f'出力は次のJSON形式のみ返してください:\n'
            f'{{"results":[{{"id":1,"ok":true,"landType":"更地・雑種地","reason":"建物や白線のない平坦な砂利/空き地で前面道路あり"}}]}}'
        )
        payload = {
            "contents": [{"role": "user", "parts": [{"text": prompt}, {"inlineData": {"mimeType": "image/jpeg", "data": b64}}]}],
            "generationConfig": {"responseMimeType": "application/json"},
        }
        headers = {"Content-Type": "application/json", "x-goog-api-key": self.api_key}
        for model in GEMINI_MODELS:
            try:
                resp = SESSION.post(
                    f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                    headers=headers, json=payload, timeout=50,
                )
                if resp.status_code in (429, 503):
                    print(f"    [WARN] Gemini ({model}) HTTP {resp.status_code} -> 次モデル試行")
                    time.sleep(4)
                    continue
                if resp.status_code != 200:
                    print(f"    [WARN] Gemini ({model}) HTTP {resp.status_code}: {resp.text[:140]}")
                    continue
                data = resp.json()
                txt = data["candidates"][0]["content"]["parts"][0]["text"]
                m = re.search(r"\{.*\}", txt, re.S)
                parsed = json.loads(m.group(0) if m else txt)
                verdicts = {int(x["id"]): x for x in parsed.get("results", []) if "id" in x}
                approved = []
                for idx, c in enumerate(cands, 1):
                    v = verdicts.get(idx)
                    if not v:
                        continue
                    lt = str(v.get("landType", "")).strip()
                    rs = str(v.get("reason", "")).strip()
                    if v.get("ok") is True:
                        c["aiVerdict"] = "OK"
                        c["aiLandType"] = lt or "AI確認済適地"
                        c["aiReason"] = rs
                        c["title"] = f"[AI承認:{c['aiLandType']}] {c['rawLabel']} [離隔{c['bDisp']}]"
                        c["detailName"] = f"{c['metaTxt']} / AI所見: {rs}"
                        approved.append(c)
                    else:
                        print(f"      [AI除外 #{idx}] {lt}: {rs}")
                return approved, model
            except Exception as e:
                print(f"    [WARN] Gemini ({model}) 例外: {e}")
                time.sleep(2)
        return cands, "fallback"


def extract_region_osm(osmium_mod, pbf_path, subs_list, radius=MAX_RADIUS_M + 250.0):
    bboxes, cell_map = {}, {}
    sub_data = {idx: {"bldgs": [], "roads": [], "powers": [], "ex_polys": [], "ex_pts": [], "farms": [], "targets": []} for idx in range(len(subs_list))}
    cell = 0.03
    for idx, sub in enumerate(subs_list):
        la, lo = float(sub["lat"]), float(sub["lng"])
        dla = radius / 111320.0
        dlo = radius / (111320.0 * max(0.2, math.cos(math.radians(la))))
        s, n, w, e = la - dla, la + dla, lo - dlo, lo + dlo
        bboxes[idx] = (s, n, w, e)
        for gx in range(int(math.floor(s / cell)), int(math.floor(n / cell)) + 1):
            for gy in range(int(math.floor(w / cell)), int(math.floor(e / cell)) + 1):
                cell_map.setdefault((gx, gy), []).append(idx)

    def match_subs_pts(pts):
        matched = set()
        step = max(1, len(pts) // 8)
        for la, lo in pts[::step] + [pts[-1]]:
            for i in cell_map.get((int(math.floor(la / cell)), int(math.floor(lo / cell))), ()):
                if i not in matched:
                    s, n, w_, e = bboxes[i]
                    if s <= la <= n and w_ <= lo <= e:
                        matched.add(i)
        return matched

    t0 = time.time()
    print(f"[INFO] PBF抽出スキャン中 ({len(subs_list)}変電所一括, 1.5km圏): {pbf_path.name}")
    fp = (
        osmium_mod.FileProcessor(str(pbf_path))
        .with_locations("flex_mem")
        .with_filter(osmium_mod.filter.EntityFilter(osmium_mod.osm.WAY | osmium_mod.osm.NODE))
        .with_filter(osmium_mod.filter.KeyFilter("building", "landuse", "natural", "amenity", "leisure", "tourism", "highway", "power"))
    )
    for ent in fp:
        tags = ent.tags
        lu, nat = tags.get("landuse", ""), tags.get("natural", "")
        am, leis, tour = tags.get("amenity", ""), tags.get("leisure", ""), tags.get("tourism", "")
        hw, pw = tags.get("highway", ""), tags.get("power", "")
        is_bldg = "building" in tags
        is_solar = pw in ("plant", "generator")
        is_ex = bool(tour) or (leis in EX_LEIS) or (am in EX_AMEN) or (lu in EX_LU) or (nat in EX_NAT) or is_solar

        if not hasattr(ent, "nodes"):
            if not ent.location.valid():
                continue
            la, lo = ent.location.lat, ent.location.lon
            if is_ex:
                for i in cell_map.get((int(math.floor(la / cell)), int(math.floor(lo / cell))), ()):
                    s, n, w_, e = bboxes[i]
                    if s <= la <= n and w_ <= lo <= e:
                        sub_data[i]["ex_pts"].append((la, lo, leis or am or lu or pw))
            continue

        if len(ent.nodes) < 2:
            continue
        pts = [(nd.location.lat, nd.location.lon) for nd in ent.nodes if nd.location.valid()]
        if len(pts) < 2:
            continue
        matched = match_subs_pts(pts)
        if not matched:
            continue

        if is_bldg:
            for i in matched:
                sub_data[i]["bldgs"].append(pts)
        elif hw in GOOD_HW:
            for i in matched:
                sub_data[i]["roads"].append(pts)
        elif pw in ("line", "minor_line"):
            for i in matched:
                sub_data[i]["powers"].append(pts)
        elif len(pts) >= 3:
            if is_ex:
                for i in matched:
                    sub_data[i]["ex_polys"].append(pts)
            elif lu in FARM_LU:
                for i in matched:
                    sub_data[i]["farms"].append(pts)
            elif lu in TARGET_LU:
                for i in matched:
                    sub_data[i]["targets"].append((lu, pts))

    print(f"[INFO] PBF抽出完了 ({time.time() - t0:.1f}秒)")
    return sub_data


def quick_sub_score(s):
    pref, sr = s.get("pref", ""), s.get("seismicRisk", "moderate")
    if sr == "high_risk" or "静岡" in pref or "山梨" in pref:
        return -100.0
    sc = 30.0 if s.get("coordSource") == "osm" else 0.0
    conf = s.get("dataConfidence", "csv_only")
    sc += 15.0 if conf == "direct_actual" else (8.0 if conf == "upper_actual" else 0.0)
    bk = int(s.get("bankCount", 1) or 1)
    sc += 12.0 if bk >= 3 else (8.0 if bk == 2 else 0.0)
    sc += min(25.0, float(s.get("estForwardMarginMW", 0) or 0) * 1.2) + min(10.0, float(s.get("opCapacity", 0) or 0) * 0.15)
    sc += 12.0 if sr == "very_safe" else (-8.0 if sr == "caution" else 0.0)
    return sc - (20.0 if s.get("upperGridStatus") == "tight" else 0.0)


def score_candidate(kind, has_kozu, dist_m, tsubo, b_dist, r_dist, slope, pw_near):
    s = 42 + (24 if kind == "non_farm" else 8)
    s += 6 if has_kozu else 0
    s += 12 if dist_m <= 800 else (8 if dist_m <= 1200 else 4)
    s += 10 if 720 <= tsubo <= 1250 else (6 if 550 <= tsubo <= 1600 else 2)
    s += 6 if b_dist >= 100 else (4 if b_dist >= 60 else 1)
    if slope is not None:
        s += 4 if slope <= 1.5 else (2 if slope <= 3.5 else (-10 if slope > 5.0 else 0))
    s += (4 if r_dist <= 45 else (-6 if r_dist > 100 else 0)) + (2 if pw_near else 0)
    cap = 99 if kind == "non_farm" else 76
    return max(10, min(cap, int(round(s))))


def is_buildable_shape(geom, min_width_m=24.0):
    try:
        if geom.area < 1650:
            return False
        return not geom.buffer(-(min_width_m / 2.0)).is_empty
    except Exception:
        return False


def analyze_substation_area(sub, osm_d, deps, dem, gsi_vec, moj_client, maff_client, hazard, ai_reviewer):
    Polygon, LineString, Point = deps["Polygon"], deps["LineString"], deps["Point"]
    box, unary_union, STRtree = deps["box"], deps["unary_union"], deps["STRtree"]

    sub_lat, sub_lng = float(sub["lat"]), float(sub["lng"])
    proj = LocalMetricProj(sub_lat, sub_lng)

    # 1. GSIベクトル（建物・道路・線路・河川水域）
    gsi_bldgs, gsi_roads, gsi_ex = gsi_vec.get_features_in_radius(sub_lat, sub_lng, proj)

    # 2. OSM（建物・道路・除外施設・農地）をメートル空間へ変換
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

    power_lines = []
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
        rad = 100.0 if tag in ("golf_course", "stadium", "sports_centre", "school", "university", "hospital") else 55.0
        ex_geoms.append(Point(x, y).buffer(rad))
    ex_tree = STRtree(ex_geoms) if ex_geoms else None

    # 3. 農水省 筆ポリゴン ＋ OSM農地
    maff_farms = maff_client.get_farmlands_in_radius(sub_lat, sub_lng, proj)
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

    # 4. 法務省 公図（筆ポリゴン）
    moj_parcels, moj_layers = moj_client.get_parcels_in_radius(sub_lat, sub_lng, proj)
    has_kozu_area = len(moj_parcels) >= 15

    sub_elev, _ = dem.get_elev_and_slope(sub_lat, sub_lng)
    non_farm_cands, farm_cands, hz_rej = [], [], 0

    def evaluate_geom(geom, kind_forced, raw_label, lots, has_kozu):
        nonlocal hz_rej
        rep = geom.representative_point()
        if not geom.contains(rep):
            rep = geom.centroid
        cx, cy = rep.x, rep.y
        dm = math.hypot(cx, cy)
        if not (MIN_RADIUS_M <= dm <= MAX_RADIUS_M):
            return
        lat, lng = proj.to_ll(cx, cy)

        # 建物干渉＆離隔
        check_zone = geom.buffer(3.0) if has_kozu else Point(cx, cy).buffer(35.0)
        if b_tree:
            near_b = tree_hits(b_tree, all_bldgs, Point(cx, cy).buffer(160.0))
            if any(b.intersects(check_zone) for b in near_b):
                return
            if len(near_b) >= 10:
                return
            bd = min((b.distance(geom) if has_kozu else b.distance(Point(cx, cy)) for b in near_b), default=500.0)
            if bd < (22.0 if has_kozu else 38.0):
                return
        else:
            bd = 500.0

        # 除外施設・河川・線路・公園・ゴルフ場・駐車場
        if ex_tree:
            hits = tree_hits(ex_tree, ex_geoms, geom)
            if any(h.intersection(geom).area > min(250.0, geom.area * 0.15) for h in hits):
                return

        # 道路チェック（真上を除外＆120m以内アクセス担保）
        if r_tree:
            near_r = tree_hits(r_tree, all_roads, Point(cx, cy).buffer(130.0))
            rd = min((r.distance(Point(cx, cy)) for r in near_r), default=999.0)
            if rd < 14.0 or rd > 125.0:
                return
        else:
            return

        # 標高・傾斜
        elev, slope = dem.get_elev_and_slope(lat, lng)
        if slope is not None and slope > 5.5:
            return
        if sub_elev is not None and elev is not None and (elev - sub_elev < -15.0):
            return

        # ハザード（中心＋四隅）
        if hazard.check_hazard_box(lat, lng):
            hz_rej += 1
            return

        # 農地照合＆青地/白地推定
        farm_ratio = 0.0
        if f_tree:
            f_hits = tree_hits(f_tree, all_farms, geom)
            if f_hits:
                inter_area = sum(f.intersection(geom).area for f in f_hits)
                farm_ratio = min(1.0, inter_area / max(1.0, geom.area))
        kind = kind_forced if kind_forced else ("farm" if farm_ratio >= 0.25 else "non_farm")

        ao_shiro = ""
        if kind == "farm":
            around_farms = tree_hits(f_tree, all_farms, Point(cx, cy).buffer(250.0)) if f_tree else []
            around_area = sum(f.area for f in around_farms)
            if around_area > 85000 and bd >= 60:
                ao_shiro = "農地(青地濃厚・農転要確認)"
            else:
                ao_shiro = "農地(白地/縁辺候補・農転要確認)"
            farm_txt = ao_shiro
        else:
            farm_txt = f"非農地(筆ポリゴン重複{int(round(farm_ratio*100))}%)"

        pwd = min((pw.distance(Point(cx, cy)) for pw in tree_hits(pw_tree, power_lines, Point(cx, cy).buffer(260.0))), default=999.0) if pw_tree else 999.0
        sqm = geom.area
        tsubo = round(sqm / 3.305785)
        b_disp = round(bd)
        r_disp = round(rd)
        sl_txt = f"{slope}°" if slope is not None else "不明"
        kozu_txt = "公図筆確定" if has_kozu else "公図未整備域(空きブロック)"
        meta = f"{kozu_txt} / {farm_txt} / 道路{r_disp}m / 建物{b_disp}m / 傾斜{sl_txt} / ハザード外"

        item = {
            "lat": round(lat, 6), "lng": round(lng, 6), "kind": kind,
            "rawLabel": f"{raw_label} [{ao_shiro or '非農地'}]",
            "bDisp": f"{b_disp}m", "metaTxt": meta,
            "title": f"{raw_label} [{farm_txt} / 建物{b_disp}m]",
            "detailName": meta,
            "lotCount": lots, "sqm": round(sqm), "tsubo": tsubo, "distKm": round(dm / 1000.0, 2),
            "nearestBldgM": b_disp, "nearestRoadM": r_disp,
            "elevM": elev, "slopeDeg": slope, "powerNear": pwd <= 250.0,
            "score": score_candidate(kind, has_kozu, dm, tsubo, bd, rd, slope, pwd <= 250.0),
        }
        if kind == "non_farm":
            non_farm_cands.append(item)
        else:
            farm_cands.append(item)

    # 5A. 公図ありモード：単筆＋隣接合算（最大5筆）
    if has_kozu_area:
        valid_parcels = []
        for p in moj_parcels:
            g = p["geom"]
            dm = math.hypot(g.centroid.x, g.centroid.y)
            if not (MIN_RADIUS_M - 80 <= dm <= MAX_RADIUS_M + 80):
                continue
            # 道路・水路・細長法面の筆を除外
            if g.area > 12000 or g.area < 200:
                continue
            if g.buffer(-4.5).is_empty:
                continue
            # 建物・除外施設が乗っている筆は事前除外
            if b_tree and any(b.intersects(g) for b in tree_hits(b_tree, all_bldgs, g)):
                continue
            if ex_tree and any(h.intersection(g).area > min(150.0, g.area * 0.2) for h in tree_hits(ex_tree, ex_geoms, g)):
                continue
            f_ratio = 0.0
            if f_tree:
                fh = tree_hits(f_tree, all_farms, g)
                if fh:
                    f_ratio = min(1.0, sum(f.intersection(g).area for f in fh) / g.area)
            p["kind"] = "farm" if f_ratio >= 0.25 else "non_farm"
            valid_parcels.append(p)

        # 単筆（1,800〜5,200㎡）
        for p in valid_parcels:
            if 1800 <= p["area"] <= 5200 and is_buildable_shape(p["geom"], 24.0):
                lbl = f"公図単筆({p['label']})" if p["label"] else "公図単筆"
                evaluate_geom(p["geom"], p["kind"], lbl, 1, True)

        # 隣接合算（250〜1,799㎡、最大5筆）
        small = [p for p in valid_parcels if 250 <= p["area"] < 1800]
        if small:
            sm_geoms = [p["geom"] for p in small]
            sm_tree = STRtree(sm_geoms)
            idx_by_id = {id(g): i for i, g in enumerate(sm_geoms)}
            seen_sets = set()
            for i, base in enumerate(small):
                cluster_idx = [i]
                cur_geom = base["geom"]
                cur_area = base["area"]
                for _ in range(4):
                    hits = tree_hits(sm_tree, sm_geoms, cur_geom.buffer(3.5))
                    best_j, best_area = None, 0.0
                    for h in hits:
                        j = idx_by_id.get(id(h))
                        if j is None or j in cluster_idx or small[j]["kind"] != base["kind"]:
                            continue
                        if cur_area + small[j]["area"] <= 4600:
                            if small[j]["area"] > best_area:
                                best_area = small[j]["area"]
                                best_j = j
                    if best_j is None:
                        break
                    cluster_idx.append(best_j)
                    cur_geom = unary_union([cur_geom, small[best_j]["geom"]])
                    cur_area = cur_geom.area
                    if 2300 <= cur_area <= 4400:
                        break
                if len(cluster_idx) >= 2 and 2100 <= cur_area <= 4600:
                    fkey = frozenset(cluster_idx)
                    if fkey not in seen_sets:
                        seen_sets.add(fkey)
                        if cur_geom.geom_type == "Polygon" and is_buildable_shape(cur_geom, 24.0):
                            evaluate_geom(cur_geom, base["kind"], f"公図{len(cluster_idx)}筆合算", len(cluster_idx), True)

    # 5B. 公図未整備エリア補完（または公図で非農地が見つからなかった場合）：空きブロック探索
    if (not has_kozu_area) or (len(non_farm_cands) < 2):
        for tag, pts in osm_d["targets"]:
            try:
                g = Polygon([proj.to_m(la, lo) for la, lo in pts])
                if not g.is_valid:
                    g = g.buffer(0)
                if 1800 <= g.area <= 6500 and is_buildable_shape(g, 24.0):
                    evaluate_geom(g, None, f"非農地候補({tag})", 1, False)
            except Exception:
                pass

        # 道路沿いの空き平地ブロック（55m×55m枠）をグリッド走査
        step = 65
        seen_pts = []
        for gx in range(-int(MAX_RADIUS_M), int(MAX_RADIUS_M) + 1, step):
            for gy in range(-int(MAX_RADIUS_M), int(MAX_RADIUS_M) + 1, step):
                dm = math.hypot(gx, gy)
                if not (MIN_RADIUS_M <= dm <= MAX_RADIUS_M):
                    continue
                if any(math.hypot(gx - sx, gy - sy) < 120 for sx, sy in seen_pts):
                    continue
                blk = box(gx - 27.5, gy - 27.5, gx + 27.5, gy + 27.5)
                # 道路の真上はすぐ弾く / 建物・除外施設も即弾く
                if b_tree and tree_hits(b_tree, all_bldgs, blk.buffer(10.0)):
                    continue
                if ex_tree and tree_hits(ex_tree, ex_geoms, blk):
                    continue
                if r_tree:
                    nr = tree_hits(r_tree, all_roads, Point(gx, gy).buffer(110.0))
                    if not nr:
                        continue
                    rd = min(r.distance(Point(gx, gy)) for r in nr)
                    if rd < 28.0 or rd > 110.0:
                        continue
                seen_pts.append((gx, gy))
                evaluate_geom(blk, None, "空き平地900坪枠", 0, False)

    def dedup_pick(lst, limit_n):
        lst.sort(key=lambda x: (-x["score"], x["distKm"]))
        picked = []
        for c in lst:
            if not any(haversine_m(c["lat"], c["lng"], p["lat"], p["lng"]) < 180 for p in picked):
                picked.append(c)
                if len(picked) >= limit_n:
                    break
        return picked

    # 6. パターンB：まず非農地だけでAI審査 → 0件の場合のみ農地(転用候補)を審査
    pre_nf = dedup_pick(non_farm_cands, 12)
    final, ai_model, used_mode = [], "skip", "non_farm"
    if pre_nf:
        final, ai_model = ai_reviewer.review_batch(sub.get("name", ""), pre_nf, mode="non_farm")

    pre_f_cnt = 0
    if not final:
        pre_f = dedup_pick(farm_cands, 8)
        pre_f_cnt = len(pre_f)
        if pre_f:
            used_mode = "farm_fallback"
            final, ai_model = ai_reviewer.review_batch(sub.get("name", ""), pre_f, mode="farm")

    final = final[:10]
    for c in final:
        c.pop("rawLabel", None)
        c.pop("bDisp", None)
        c.pop("metaTxt", None)

    stats = {
        "kozuParcels": len(moj_parcels), "maffFarms": len(maff_farms),
        "bldgs": len(all_bldgs), "hzRej": hz_rej,
        "preNf": len(pre_nf), "preF": pre_f_cnt, "mode": used_mode,
        "aiModel": ai_model, "mojLayers": moj_layers,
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
    if args.keyword:
        targets = [s for s in subs if (args.keyword in s.get("name", "") or args.keyword in s.get("pref", "")) and s.get("lat") and s.get("lng")][: args.limit]
    else:
        targets = sorted([s for s in subs if s.get("coordSource") == "osm" and s.get("lat") and s.get("lng")], key=quick_sub_score, reverse=True)[: args.limit]

    print(f"[INFO] 周辺用地スカウト v5.0 (1.5km集中・公図×農地×高精細AI): 対象 {len(targets)} 変電所")
    if not targets:
        print("[WARN] 対象変電所が0件です")
        return

    by_key = {} if (args.reset or not OUT_JSON.exists()) else json.loads(OUT_JSON.read_text(encoding="utf-8")).get("byKey", {})
    deps = ensure_deps()
    dem = GsiDemClient()
    gsi_vec = GsiVectorClient(deps)
    moj_client = MojParcelClient(deps)
    maff_client = MaffFudeClient(deps)
    hazard = GsiHazardClient(deps["Image"])
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    print(f"[INFO] Gemini AI高精細航空写真判定: {'有効' if api_key else '無効(キー未設定)'}")
    ai_reviewer = GsiAerialAiReviewer(deps["Image"], deps["ImageDraw"], deps["ImageFont"], api_key)

    by_region = {}
    for s in targets:
        by_region.setdefault(sub_region(s), []).append(s)

    sc_cnt, pin_cnt, done_idx = 0, 0, 0
    for region, reg_subs in by_region.items():
        pbf_path = download_pbf(region)
        sub_osm = extract_region_osm(deps["osmium"], pbf_path, reg_subs)
        for i, sub in enumerate(reg_subs):
            done_idx += 1
            key = f"{sub.get('pref', '')}::{sub.get('name', '')}"
            cands, st = analyze_substation_area(sub, sub_osm[i], deps, dem, gsi_vec, moj_client, maff_client, hazard, ai_reviewer)
            print(
                f"  [{done_idx}/{len(targets)}] {sub.get('name')} ({sub.get('pref')}) "
                f"公図{st['kozuParcels']}筆/農地{st['maffFarms']}筆/建物{st['bldgs']}/Hz除外{st['hzRej']} "
                f"一次(非農{st['preNf']}/農{st['preF']}) -> [{st['mode']}/{st['aiModel']}] 承認{len(cands)}件"
            )
            if cands:
                by_key[key] = {
                    "subId": sub.get("id", ""), "name": sub.get("name", ""), "pref": sub.get("pref", ""),
                    "scannedAt": datetime.now(JST).strftime("%Y-%m-%d %H:%M JST"), "candidates": cands,
                }
                sc_cnt += 1
                pin_cnt += len(cands)
                print(f"    -> Top: {cands[0]['title']} / {cands[0]['score']}点")
            else:
                by_key.pop(key, None)
                print("    -> 有望候補なし（既存ピンがあれば削除）")
        del sub_osm
        gc.collect()

    all_pins = sum(len(v.get("candidates", [])) for v in by_key.values())
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps({
        "updatedAt": datetime.now(JST).strftime("%Y-%m-%d %H:%M JST"),
        "scannedSubstationsCount": len(by_key), "totalCandidatePins": all_pins, "byKey": by_key,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[DONE] 完了: 今回更新 {sc_cnt}変電所({pin_cnt}ピン) / 累計 {len(by_key)}変電所({all_pins}ピン) を保存")


if __name__ == "__main__":
    main()
