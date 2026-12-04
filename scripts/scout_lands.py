#!/usr/bin/env python3
"""GridScout 6.6kV - 変電所周辺(〜3.0km) 有望用地自動スカウト (GSI建物・ハザード完全対応版)"""
import argparse, gc, io, json, math, subprocess, sys, time
from datetime import datetime, timezone, timedelta
from pathlib import Path
import requests

DATA_DIR = Path("data")
CACHE_DIR = Path(".osm_cache")
TEPCO_JSON = DATA_DIR / "tepco_latest.json"
OUT_JSON = DATA_DIR / "land_candidates.json"
JST = timezone(timedelta(hours=9))
SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "GridScout66kV-LandScout/3.0 (+https://github.com/875tokaemta/gridscout-tepco)"})

PBF_URLS = {
    "kanto": "https://download.geofabrik.de/asia/japan/kanto-latest.osm.pbf",
    "chubu": "https://download.geofabrik.de/asia/japan/chubu-latest.osm.pbf",
    "tohoku": "https://download.geofabrik.de/asia/japan/tohoku-latest.osm.pbf",
}

TARGET_LU = {"industrial", "commercial", "retail", "brownfield", "construction", "quarry", "depot", "landfill"}
TARGET_NAT = {"scrub", "grassland", "heath", "bare_rock", "sand"}
FARM_LU = {"farmland", "farmyard", "orchard", "vineyard", "greenhouse_horticulture", "meadow", "allotments"}
EX_LU = {"residential", "forest", "cemetery", "military", "reservoir", "basin", "railway", "education", "religious"}
EX_NAT = {"wood", "water", "wetland", "cliff"}
ALL_LU = TARGET_LU | FARM_LU | EX_LU
ALL_NAT = TARGET_NAT | EX_NAT
GOOD_HW = {"trunk", "primary", "secondary", "tertiary", "unclassified", "residential"}
LU_JP = {
    "industrial": "工業地", "commercial": "商業地", "retail": "商業施設地",
    "brownfield": "空き地・跡地", "construction": "造成地", "quarry": "裸地・採石地",
    "depot": "資材・車庫", "landfill": "埋立地", "parking": "駐車場",
    "scrub": "草地・原野", "grassland": "草地", "heath": "荒地", "bare_rock": "裸地",
    "farmland": "田・畑※転用要確認", "farmyard": "農作業場※転用要確認", "orchard": "果樹園※転用要確認",
    "meadow": "牧草地", "greenhouse_horticulture": "ビニールハウス※転用要確認", "allotments": "農園※転用要確認",
}

HAZARD_LAYERS = [
    ("洪水浸水想定", "https://disaportaldata.gsi.go.jp/raster/01_flood_l2_shinsuishin_data/{z}/{x}/{y}.png"),
    ("土砂(土石流)", "https://disaportaldata.gsi.go.jp/raster/05_dosekiryukeikaikuiki/{z}/{x}/{y}.png"),
    ("土砂(急傾斜)", "https://disaportaldata.gsi.go.jp/raster/05_kyukeishakeikaikuiki/{z}/{x}/{y}.png"),
    ("土砂(地すべり)", "https://disaportaldata.gsi.go.jp/raster/05_jisuberikeikaikuiki/{z}/{x}/{y}.png"),
    ("津波浸水想定", "https://disaportaldata.gsi.go.jp/raster/04_tsunami_newlegend_data/{z}/{x}/{y}.png"),
]


def ensure_deps():
    pkgs = []
    try:
        import osmium
    except ImportError:
        pkgs.append("osmium")
    try:
        import mapbox_vector_tile
    except ImportError:
        pkgs.append("mapbox-vector-tile")
    try:
        from PIL import Image
    except ImportError:
        pkgs.append("pillow")
    if pkgs:
        print(f"[INFO] 依存パッケージをインストール中: {pkgs}")
        subprocess.check_call([sys.executable, "-m", "pip", "install", "-q", *pkgs])
    import osmium, mapbox_vector_tile
    from PIL import Image
    return osmium, mapbox_vector_tile, Image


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
        mb = dst.stat().st_size / (1024 * 1024)
        print(f"[INFO] キャッシュ済み地図データを使用 ({region}): {mb:.1f} MB (0秒)")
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
            mb = dst.stat().st_size / (1024 * 1024)
            print(f"[INFO] 地図データ取得完了 ({region}): {mb:.1f} MB ({time.time() - t0:.1f}秒)")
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


def tile_px_to_latlng(tx, ty, px, py, extent, z):
    n = 2 ** z
    xf = tx + px / extent
    yf = ty + py / extent
    lng = xf / n * 360.0 - 180.0
    lat = math.degrees(math.atan(math.sinh(math.pi * (1.0 - 2.0 * yf / n))))
    return lat, lng


def poly_area_sqm(geom):
    if len(geom) < 3:
        return 0.0
    r, cos0, area = 6378137.0, math.cos(math.radians(geom[0]["lat"])), 0.0
    for i in range(len(geom)):
        p1, p2 = geom[i], geom[(i + 1) % len(geom)]
        area += math.radians(p1["lon"]) * r * cos0 * math.radians(p2["lat"]) * r - math.radians(p2["lon"]) * r * cos0 * math.radians(p1["lat"]) * r
    return abs(area) / 2.0


def poly_centroid(geom):
    n = len(geom)
    return sum(p["lat"] for p in geom) / n, sum(p["lon"] for p in geom) / n


def point_in_poly(lat, lng, geom):
    inside, n, j = False, len(geom), len(geom) - 1
    for i in range(n):
        yi, xi, yj, xj = geom[i]["lat"], geom[i]["lon"], geom[j]["lat"], geom[j]["lon"]
        if ((yi > lat) != (yj > lat)) and (lng < (xj - xi) * (lat - yi) / ((yj - yi) or 1e-12) + xi):
            inside = not inside
        j = i
    return inside


def build_grid(pts, cell=0.0035):
    g = {}
    for p in pts:
        g.setdefault((int(math.floor(p[0] / cell)), int(math.floor(p[1] / cell))), []).append(p)
    return g


def nearest_dist_grid(lat, lng, grid, cell=0.0035):
    cx, cy = int(math.floor(lat / cell)), int(math.floor(lng / cell))
    best = 9999.0
    for dx in (-1, 0, 1):
        for dy in (-1, 0, 1):
            for p in grid.get((cx + dx, cy + dy), ()):
                d = haversine_m(lat, lng, p[0], p[1])
                if d < best:
                    best = d
    return best


def count_near_grid(lat, lng, grid, radius_m=140.0, cell=0.0035):
    cx, cy = int(math.floor(lat / cell)), int(math.floor(lng / cell))
    cnt = 0
    for dx in (-1, 0, 1):
        for dy in (-1, 0, 1):
            for p in grid.get((cx + dx, cy + dy), ()):
                if haversine_m(lat, lng, p[0], p[1]) <= radius_m:
                    cnt += 1
    return cnt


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


class GsiBuildingClient:
    def __init__(self, mvt_mod):
        self.mvt = mvt_mod
        self.tile_cache = {}

    def _get_tile_pts(self, tx, ty, z=14):
        if (z, tx, ty) in self.tile_cache:
            return self.tile_cache[(z, tx, ty)]
        pts = []
        try:
            r = SESSION.get(f"https://cyberjapandata.gsi.go.jp/xyz/experimental_bvmap/{z}/{tx}/{ty}.pbf", timeout=10)
            if r.status_code == 200 and r.content:
                decoded = self.mvt.decode(r.content, default_options={"y_coord_down": True})
                layer = decoded.get("building")
                if layer:
                    extent = float(layer.get("extent", 4096) or 4096)
                    for feat in layer.get("features", []):
                        geom = feat.get("geometry") or {}
                        gtype = geom.get("type")
                        coords = geom.get("coordinates") or []
                        rings = []
                        if gtype == "Polygon" and coords:
                            rings = [coords[0]]
                        elif gtype == "MultiPolygon":
                            rings = [poly[0] for poly in coords if poly]
                        for ring in rings:
                            if not ring:
                                continue
                            step = max(1, len(ring) // 8)
                            prev = None
                            for px, py in ring[::step]:
                                la, lo = tile_px_to_latlng(tx, ty, px, py, extent, z)
                                pts.append((la, lo))
                                if prev is not None and haversine_m(prev[0], prev[1], la, lo) > 25:
                                    pts.append(((prev[0] + la) / 2.0, (prev[1] + lo) / 2.0))
                                prev = (la, lo)
        except Exception:
            pts = []
        self.tile_cache[(z, tx, ty)] = pts
        return pts

    def get_buildings_in_radius(self, lat, lng, radius_m=3000.0):
        dla = radius_m / 111320.0
        dlo = radius_m / (111320.0 * max(0.2, math.cos(math.radians(lat))))
        tx1, ty1, _, _ = latlng_to_tile(lat + dla, lng - dlo, 14)
        tx2, ty2, _, _ = latlng_to_tile(lat - dla, lng + dlo, 14)
        all_pts = []
        for tx in range(min(tx1, tx2), max(tx1, tx2) + 1):
            for ty in range(min(ty1, ty2), max(ty1, ty2) + 1):
                all_pts.extend(self._get_tile_pts(tx, ty, 14))
        return all_pts


class GsiHazardClient:
    def __init__(self, pil_image_mod):
        self.Image = pil_image_mod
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

    def check_hazard(self, lat, lng):
        tx, ty, px, py = latlng_to_tile(lat, lng, 15)
        offsets = ((0, 0), (-6, 0), (6, 0), (0, -6), (0, 6))
        for name, url_tmpl in HAZARD_LAYERS:
            img = self._get_tile_img(name, url_tmpl, tx, ty, 15)
            if img is None:
                continue
            for dx, dy in offsets:
                cx = min(255, max(0, px + dx))
                cy = min(255, max(0, py + dy))
                _, _, _, alpha = img.getpixel((cx, cy))
                if alpha > 20:
                    return name
        return None


def extract_region_osm(osmium_mod, pbf_path, subs_list, radius=3100.0):
    bboxes, cell_map = {}, {}
    sub_buildings = {idx: [] for idx in range(len(subs_list))}
    sub_elements = {idx: [] for idx in range(len(subs_list))}
    cell = 0.05
    for idx, sub in enumerate(subs_list):
        la, lo = float(sub["lat"]), float(sub["lng"])
        dla = radius / 111320.0
        dlo = radius / (111320.0 * max(0.2, math.cos(math.radians(la))))
        s, n, w, e = la - dla, la + dla, lo - dlo, lo + dlo
        bboxes[idx] = (s, n, w, e)
        for gx in range(int(math.floor(s / cell)), int(math.floor(n / cell)) + 1):
            for gy in range(int(math.floor(w / cell)), int(math.floor(e / cell)) + 1):
                cell_map.setdefault((gx, gy), []).append(idx)

    def handle_way(w):
        tags = w.tags
        is_bldg = "building" in tags
        lu, nat, am = tags.get("landuse", ""), tags.get("natural", ""), tags.get("amenity", "")
        hw, pw = tags.get("highway", ""), tags.get("power", "")
        keep_poly = (lu in ALL_LU) or (nat in ALL_NAT) or (am == "parking")
        keep_hw = hw in GOOD_HW
        keep_pw = pw in ("line", "minor_line")
        if not (is_bldg or keep_poly or keep_hw or keep_pw) or len(w.nodes) < 2:
            return
        if is_bldg:
            pts = [(nd.location.lat, nd.location.lon) for nd in w.nodes if nd.location.valid()]
            if not pts:
                return
            cands = cell_map.get((int(math.floor(pts[0][0] / cell)), int(math.floor(pts[0][1] / cell))))
            if not cands:
                return
            for i in cands:
                s, n, w_, e = bboxes[i]
                if s <= pts[0][0] <= n and w_ <= pts[0][1] <= e:
                    sub_buildings[i].extend(pts[::max(1, len(pts) // 4)])
            return

        pts = [(nd.location.lat, nd.location.lon) for nd in w.nodes if nd.location.valid()]
        if len(pts) < 2:
            return
        step = max(1, len(pts) // 8) if (keep_hw or keep_pw) else max(1, len(pts) // 3)
        matched = set()
        for la, lo in pts[::step] + [pts[-1]]:
            for i in cell_map.get((int(math.floor(la / cell)), int(math.floor(lo / cell))), ()):
                if i not in matched:
                    s, n, w_, e = bboxes[i]
                    if s <= la <= n and w_ <= lo <= e:
                        matched.add(i)
        if not matched:
            return
        geom = [{"lat": la, "lon": lo} for la, lo in pts]
        tdict = {"highway": hw} if keep_hw else ({"power": pw} if keep_pw else {"landuse": lu, "natural": nat, "amenity": am, "name": tags.get("name", "")})
        el = {"id": w.id, "tags": tdict, "geometry": geom}
        for i in matched:
            sub_elements[i].append(el)

    t0 = time.time()
    print(f"[INFO] PBF抽出スキャン中 ({len(subs_list)}変電所一括): {pbf_path.name}")
    fp = (
        osmium_mod.FileProcessor(str(pbf_path))
        .with_locations("flex_mem")
        .with_filter(osmium_mod.filter.EntityFilter(osmium_mod.osm.WAY))
        .with_filter(osmium_mod.filter.KeyFilter("building", "landuse", "natural", "amenity", "highway", "power"))
    )
    for w in fp:
        handle_way(w)
    print(f"[INFO] PBF抽出完了 ({time.time() - t0:.1f}秒)")
    return sub_buildings, sub_elements


def score_candidate(kind, dist_m, tsubo, b_dist, r_dist, slope, pw_near):
    s = 42 + (24 if kind == "non_farm" else (12 if kind == "farm" else 14))
    s += 16 if dist_m <= 1500 else (12 if dist_m <= 2200 else 6)
    s += 12 if 700 <= tsubo <= 1300 else (7 if 450 <= tsubo <= 2000 else 2)
    s += 8 if b_dist >= 100 else (4 if b_dist >= 60 else (-18 if b_dist < 40 else 0))
    if slope is not None:
        s += 6 if slope <= 1.5 else (3 if slope <= 3.5 else (-14 if slope > 6.0 else 0))
    s += (4 if r_dist <= 45 else (-8 if r_dist > 120 else 0)) + (3 if pw_near else 0)
    return max(10, min(99, int(round(s))))


def analyze_substation_area(sub, osm_bldgs, elements, dem, gsi_bldg, hazard):
    sub_lat, sub_lng = float(sub["lat"]), float(sub["lng"])
    gsi_pts = gsi_bldg.get_buildings_in_radius(sub_lat, sub_lng, 3100.0)
    all_bldgs = gsi_pts + osm_bldgs

    exclude_polys, road_pts, power_pts, raw_polys = [], [], [], []
    for el in elements:
        geom, tags = el.get("geometry") or [], el.get("tags") or {}
        if len(geom) < 2:
            continue
        if "highway" in tags and tags["highway"] in GOOD_HW:
            hw, step = tags["highway"], max(1, len(geom) // 6)
            for idx in range(0, len(geom) - 1, step):
                p1, p2 = geom[idx], geom[min(len(geom) - 1, idx + 1)]
                road_pts.append((p1["lat"], p1["lon"], p2["lat"], p2["lon"], hw))
        elif "power" in tags:
            for p in geom[::2]:
                power_pts.append((p["lat"], p["lon"]))
        elif len(geom) >= 3:
            lu, nat, am = tags.get("landuse", ""), tags.get("natural", ""), tags.get("amenity", "")
            if lu in EX_LU or nat in EX_NAT:
                exclude_polys.append(geom)
            elif lu in TARGET_LU or am == "parking" or nat in TARGET_NAT or lu in FARM_LU:
                kind = "non_farm" if (lu in TARGET_LU or am == "parking" or nat in TARGET_NAT) else "farm"
                key = "parking" if am == "parking" else (lu or nat)
                sqm = poly_area_sqm(geom)
                if 150 <= sqm <= 12000:
                    clat, clng = poly_centroid(geom)
                    raw_polys.append({"id": el["id"], "kind": kind, "sub_label": LU_JP.get(key, key), "name": tags.get("name", ""), "sqm": sqm, "lat": clat, "lng": clng})

    b_grid = build_grid(all_bldgs)
    r_grid = build_grid([(x[0], x[1]) for x in road_pts])
    pw_grid = build_grid(power_pts)
    sub_elev, _ = dem.get_elev_and_slope(sub_lat, sub_lng)
    cands = []
    hz_rejected = 0

    def try_add_cand(lat, lng, kind, title, lots, sqm, r_dist_override=None):
        nonlocal hz_rejected
        dm = haversine_m(sub_lat, sub_lng, lat, lng)
        if not (150 <= dm <= 3000):
            return
        bd = nearest_dist_grid(lat, lng, b_grid)
        if bd < 35:
            return
        if kind == "roadside_flat" and (bd < 65 or count_near_grid(lat, lng, b_grid, 140.0) >= 12):
            return
        rd = r_dist_override if r_dist_override is not None else nearest_dist_grid(lat, lng, r_grid)
        if rd > 220:
            return
        elev, slope = dem.get_elev_and_slope(lat, lng)
        if slope is not None and slope > 6.5:
            return
        if sub_elev is not None and elev is not None and (elev - sub_elev < -15.0):
            return
        hz = hazard.check_hazard(lat, lng)
        if hz:
            hz_rejected += 1
            return
        pwd = nearest_dist_grid(lat, lng, pw_grid)
        tsubo = round(sqm / 3.305785)
        b_disp = round(bd) if bd < 900 else 500
        r_disp = round(rd) if rd < 900 else 200
        b_txt = f"{b_disp}m" if bd < 900 else "500m以上"
        sl_txt = f"{slope}°" if slope is not None else "不明"
        cands.append({
            "lat": round(lat, 6), "lng": round(lng, 6), "kind": kind,
            "title": f"{title} [建物離隔{b_txt}]",
            "detailName": f"根拠: 道路{r_disp}m / 傾斜{sl_txt} / 洪水・土砂ハザード外",
            "lotCount": lots, "sqm": round(sqm), "tsubo": tsubo, "distKm": round(dm / 1000.0, 2),
            "nearestBldgM": b_disp, "nearestRoadM": r_disp,
            "elevM": elev, "slopeDeg": slope, "powerNear": pwd <= 250,
            "score": score_candidate(kind, dm, tsubo, bd, rd, slope, pwd <= 250),
        })

    for p in raw_polys:
        if 1400 <= p["sqm"] <= 5500:
            try_add_cand(p["lat"], p["lng"], p["kind"], f"{'非農地' if p['kind']=='non_farm' else '農地'}({p['sub_label']}) 単筆", 1, p["sqm"])

    small = [p for p in raw_polys if 180 <= p["sqm"] <= 1600]
    seen_c = set()
    for base in small:
        nbs = sorted([(haversine_m(base["lat"], base["lng"], o["lat"], o["lng"]), o) for o in small if o["id"] != base["id"] and o["kind"] == base["kind"]], key=lambda x: x[0])
        cl, tot = [base], base["sqm"]
        for d, nb in nbs[:4]:
            if d > 95:
                break
            cl.append(nb)
            tot += nb["sqm"]
            if 2000 <= tot <= 4500:
                break
        if len(cl) >= 2 and 1800 <= tot <= 4500:
            cid = frozenset(x["id"] for x in cl)
            if cid not in seen_c:
                seen_c.add(cid)
                clat = sum(x["lat"] * x["sqm"] for x in cl) / tot
                clng = sum(x["lng"] * x["sqm"] for x in cl) / tot
                try_add_cand(clat, clng, base["kind"], f"{'非農地' if base['kind']=='non_farm' else '農地'}({base['sub_label']}) {len(cl)}筆合算", len(cl), tot)

    if len(cands) < 4 and road_pts:
        for (la1, lo1, la2, lo2, hw) in road_pts[::max(1, len(road_pts) // 80)]:
            norm = math.hypot(la2 - la1, lo2 - lo1) or 1e-9
            for side in (1, -1):
                plat = la1 + side * (-(lo2 - lo1) / norm) * 0.00042
                plng = lo1 + side * ((la2 - la1) / norm) * 0.00042
                if any(point_in_poly(plat, plng, g) for g in exclude_polys):
                    continue
                try_add_cand(plat, plng, "roadside_flat", "[未分類空き地・要公図確認] 道路沿い平坦地", 0, 3000, r_dist_override=38)

    cands.sort(key=lambda x: (-x["score"], x["distKm"]))
    picked, rs_cnt = [], 0
    for c in cands:
        if c["kind"] == "roadside_flat":
            if rs_cnt >= 3:
                continue
        if not any(haversine_m(c["lat"], c["lng"], p["lat"], p["lng"]) < 200 for p in picked):
            picked.append(c)
            if c["kind"] == "roadside_flat":
                rs_cnt += 1
            if len(picked) >= 10:
                break
    return picked, len(gsi_pts), hz_rejected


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

    print(f"[INFO] 周辺用地スカウト開始: 対象 {len(targets)} 変電所")
    if not targets:
        print("[WARN] 対象変電所が0件です")
        return

    by_key = {} if (args.reset or not OUT_JSON.exists()) else json.loads(OUT_JSON.read_text(encoding="utf-8")).get("byKey", {})
    osmium_mod, mvt_mod, pil_image_mod = ensure_deps()
    dem = GsiDemClient()
    gsi_bldg = GsiBuildingClient(mvt_mod)
    hazard = GsiHazardClient(pil_image_mod)

    by_region = {}
    for s in targets:
        by_region.setdefault(sub_region(s), []).append(s)

    sc_cnt, pin_cnt, done_idx = 0, 0, 0
    for region, reg_subs in by_region.items():
        pbf_path = download_pbf(region)
        sub_buildings, sub_elements = extract_region_osm(osmium_mod, pbf_path, reg_subs)
        for i, sub in enumerate(reg_subs):
            done_idx += 1
            key = f"{sub.get('pref', '')}::{sub.get('name', '')}"
            osm_bldgs, elems = sub_buildings[i], sub_elements[i]
            cands, gsi_cnt, hz_rej = analyze_substation_area(sub, osm_bldgs, elems, dem, gsi_bldg, hazard)
            print(f"  [{done_idx}/{len(targets)}] {sub.get('name')} ({sub.get('pref')}) GSI建物点{gsi_cnt}/OSM建物{len(osm_bldgs)}/ハザード除外{hz_rej}件")
            if cands:
                by_key[key] = {
                    "subId": sub.get("id", ""), "name": sub.get("name", ""), "pref": sub.get("pref", ""),
                    "scannedAt": datetime.now(JST).strftime("%Y-%m-%d %H:%M JST"), "candidates": cands,
                }
                sc_cnt += 1
                pin_cnt += len(cands)
                print(f"    -> 赤い候補ピン {len(cands)}件 抽出 (Top: {cands[0]['title']} / {cands[0]['score']}点)")
            else:
                by_key.pop(key, None)
                print("    -> 有望候補なし（既存ピンがあれば削除）")
        del sub_buildings, sub_elements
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
