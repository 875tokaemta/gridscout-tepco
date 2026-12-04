#!/usr/bin/env python3
"""GridScout 6.6kV - 変電所周辺(1.5km〜3.0km) 有望用地自動スカウト"""
import argparse, json, math, time
from datetime import datetime, timezone, timedelta
from pathlib import Path
import requests

DATA_DIR = Path("data")
TEPCO_JSON = DATA_DIR / "tepco_latest.json"
OUT_JSON = DATA_DIR / "land_candidates.json"
JST = timezone(timedelta(hours=9))
OVERPASS_ENDPOINTS = [
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
    "https://overpass.openstreetmap.fr/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://overpass-api.de/api/interpreter",
]
HEADERS = {"User-Agent": "GridScout66kV-LandScout/1.1 (+https://github.com/875tokaemta/gridscout-tepco)", "Accept": "application/json"}
SESSION = requests.Session()
SESSION.headers.update(HEADERS)

TARGET_LU = {"industrial", "commercial", "retail", "brownfield", "construction", "quarry", "depot", "landfill"}
TARGET_NAT = {"scrub", "grassland", "heath", "bare_rock", "sand"}
FARM_LU = {"farmland", "farmyard", "orchard", "vineyard", "greenhouse_horticulture", "meadow", "allotments"}
EX_LU = {"residential", "forest", "cemetery", "military", "reservoir", "basin"}
EX_NAT = {"wood", "water", "wetland", "cliff"}
GOOD_HW = {"trunk", "primary", "secondary", "tertiary", "unclassified", "residential"}
LU_JP = {
    "industrial": "工業地", "commercial": "商業地", "retail": "商業施設地",
    "brownfield": "空き地・跡地", "construction": "造成地", "quarry": "裸地・採石地",
    "depot": "資材・車庫", "landfill": "埋立地", "parking": "駐車場",
    "scrub": "草地・原野", "grassland": "草地", "heath": "荒地", "bare_rock": "裸地",
    "farmland": "田・畑", "farmyard": "農作業場", "orchard": "果樹園",
    "meadow": "牧草地", "greenhouse_horticulture": "ビニールハウス", "allotments": "農園",
}


def haversine_m(lat1, lng1, lat2, lng2):
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin(math.radians(lat2 - lat1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lng2 - lng1) / 2) ** 2
    return 2.0 * r * math.asin(math.sqrt(a))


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

    def _tile_px(self, lat, lng, z=14):
        n = 2 ** z
        xf = (lng + 180.0) / 360.0 * n
        lr = math.radians(lat)
        yf = (1.0 - math.log(math.tan(lr) + 1.0 / math.cos(lr)) / math.pi) / 2.0 * n
        tx, ty = int(xf), int(yf)
        return tx, ty, min(255, max(0, int((xf - tx) * 256))), min(255, max(0, int((yf - ty) * 256)))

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
        tx, ty, px, py = self._tile_px(lat, lng, 14)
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


def fetch_osm_around(lat, lng, radius=2800):
    d_lat = radius / 111320.0
    d_lng = radius / (111320.0 * max(0.2, math.cos(math.radians(lat))))
    bbox = f"{lat - d_lat:.5f},{lng - d_lng:.5f},{lat + d_lat:.5f},{lng + d_lng:.5f}"
    q = (
        f"[out:json][timeout:25][bbox:{bbox}];"
        "("
        'way["landuse"~"^(industrial|commercial|retail|brownfield|construction|quarry|depot|landfill|farmland|farmyard|orchard|vineyard|greenhouse_horticulture|meadow|allotments|residential|forest|cemetery|military|reservoir|basin)$"];'
        'way["natural"~"^(scrub|grassland|heath|bare_rock|sand|wood|water|wetland|cliff)$"];'
        'way["amenity"="parking"];'
        'way["highway"~"^(trunk|primary|secondary|tertiary|unclassified|residential)$"];'
        'way["power"~"^(line|minor_line)$"];'
        ");"
        "out tags geom;"
        'way["building"];'
        "out center;"
    )
    for _ in range(len(OVERPASS_ENDPOINTS)):
        ep = OVERPASS_ENDPOINTS[0]
        try:
            r = SESSION.post(ep, data={"data": q}, timeout=(8, 28))
            if r.status_code == 200:
                try:
                    data = r.json()
                except Exception:
                    preview = r.text.strip().replace("\n", " ")[:100]
                    print(f"    [WARN] {ep} invalid JSON: {preview}")
                else:
                    elements = data.get("elements", [])
                    if not elements and data.get("remark"):
                        print(f"    [WARN] {ep} remark: {data['remark'][:100]}")
                    else:
                        print(f"    [OSM] {len(elements)}要素取得 ({ep.split('/')[2]})")
                        return elements
            else:
                print(f"    [WARN] {ep} HTTP {r.status_code}")
        except Exception as e:
            print(f"    [WARN] {ep} err: {e}")
        OVERPASS_ENDPOINTS.append(OVERPASS_ENDPOINTS.pop(0))
        time.sleep(1.0)
    return []


def score_candidate(kind, dist_m, tsubo, b_dist, r_dist, slope, pw_near):
    s = 40 + (22 if kind == "non_farm" else (16 if kind == "roadside_flat" else 8))
    s += 18 if dist_m <= 800 else (15 if dist_m <= 1500 else (8 if dist_m <= 2200 else 3))
    s += 10 if 600 <= tsubo <= 1300 else (6 if 350 <= tsubo <= 2000 else 2)
    s += 7 if b_dist >= 100 else (4 if b_dist >= 55 else (-15 if b_dist < 30 else 0))
    if slope is not None:
        s += 6 if slope <= 1.5 else (3 if slope <= 3.5 else (-12 if slope > 6.0 else 0))
    s += (4 if r_dist <= 40 else (-6 if r_dist > 120 else 0)) + (3 if pw_near else 0)
    return max(10, min(99, int(round(s))))


def analyze_substation_area(sub, dem):
    sub_lat, sub_lng = float(sub["lat"]), float(sub["lng"])
    elements = fetch_osm_around(sub_lat, sub_lng, 2800)
    if not elements:
        return []
    buildings, exclude_polys, road_pts, power_pts, raw_polys = [], [], [], [], []
    for el in elements:
        if "center" in el and "geometry" not in el:
            c = el["center"]
            buildings.append((c["lat"], c["lon"]))
            continue
        geom, tags = el.get("geometry") or [], el.get("tags") or {}
        if len(geom) < 2:
            continue
        if "building" in tags and len(geom) >= 3:
            buildings.append(poly_centroid(geom))
        elif "highway" in tags and tags["highway"] in GOOD_HW:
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
                if 120 <= sqm <= 15000:
                    clat, clng = poly_centroid(geom)
                    raw_polys.append({"id": el["id"], "kind": kind, "sub_label": LU_JP.get(key, key), "name": tags.get("name", ""), "sqm": sqm, "lat": clat, "lng": clng})

    b_grid = build_grid(buildings)
    r_grid = build_grid([(x[0], x[1]) for x in road_pts])
    pw_grid = build_grid(power_pts)
    sub_elev, _ = dem.get_elev_and_slope(sub_lat, sub_lng)
    cands = []

    def add_poly_cand(lat, lng, kind, title, name, lots, sqm):
        dm = haversine_m(sub_lat, sub_lng, lat, lng)
        if not (120 <= dm <= 2900):
            return
        bd = nearest_dist_grid(lat, lng, b_grid)
        if bd < 28:
            return
        rd, pwd = nearest_dist_grid(lat, lng, r_grid), nearest_dist_grid(lat, lng, pw_grid)
        elev, slope = dem.get_elev_and_slope(lat, lng)
        if slope is not None and slope > 7.5:
            return
        tsubo = round(sqm / 3.305785)
        cands.append({
            "lat": round(lat, 6), "lng": round(lng, 6), "kind": kind, "title": title, "detailName": name,
            "lotCount": lots, "sqm": round(sqm), "tsubo": tsubo, "distKm": round(dm / 1000.0, 2),
            "nearestBldgM": round(bd) if bd < 9000 else 300, "nearestRoadM": round(rd) if rd < 9000 else 150,
            "elevM": elev, "slopeDeg": slope, "powerNear": pwd <= 250,
            "score": score_candidate(kind, dm, tsubo, bd, rd, slope, pwd <= 250),
        })

    for p in raw_polys:
        if 450 <= p["sqm"] <= 5500:
            add_poly_cand(p["lat"], p["lng"], p["kind"], f"{'非農地' if p['kind']=='non_farm' else '農地'}({p['sub_label']}) 単筆", p["name"], 1, p["sqm"])

    small = [p for p in raw_polys if 120 <= p["sqm"] <= 1500]
    seen_c = set()
    for base in small:
        nbs = sorted([(haversine_m(base["lat"], base["lng"], o["lat"], o["lng"]), o) for o in small if o["id"] != base["id"] and o["kind"] == base["kind"]], key=lambda x: x[0])
        cl, tot = [base], base["sqm"]
        for d, nb in nbs[:4]:
            if d > 95:
                break
            cl.append(nb)
            tot += nb["sqm"]
            if 1800 <= tot <= 4500:
                break
        if len(cl) >= 2 and 1500 <= tot <= 4500:
            cid = frozenset(x["id"] for x in cl)
            if cid not in seen_c:
                seen_c.add(cid)
                add_poly_cand(sum(x["lat"] * x["sqm"] for x in cl) / tot, sum(x["lng"] * x["sqm"] for x in cl) / tot, base["kind"], f"{'非農地' if base['kind']=='non_farm' else '農地'}({base['sub_label']}) {len(cl)}筆合算", "", len(cl), tot)

    if len(cands) < 6 and road_pts:
        for (la1, lo1, la2, lo2, hw) in road_pts[::max(1, len(road_pts) // 65)]:
            norm = math.hypot(la2 - la1, lo2 - lo1) or 1e-9
            for side in (1, -1):
                plat, plng = la1 + side * (-(lo2 - lo1) / norm) * 0.00034, lo1 + side * ((la2 - la1) / norm) * 0.00034
                dm = haversine_m(sub_lat, sub_lng, plat, plng)
                bd = nearest_dist_grid(plat, plng, b_grid)
                if not (180 <= dm <= 2800) or bd < 55 or any(point_in_poly(plat, plng, g) for g in exclude_polys):
                    continue
                elev, slope = dem.get_elev_and_slope(plat, plng)
                if slope is None or slope > 4.5 or (sub_elev is not None and elev is not None and elev - sub_elev < -15.0):
                    continue
                pwd = nearest_dist_grid(plat, plng, pw_grid)
                cands.append({
                    "lat": round(plat, 6), "lng": round(plng, 6), "kind": "roadside_flat",
                    "title": f"道路沿い平坦空き地候補（建物離隔{round(bd)}m）", "detailName": f"沿道:{hw}",
                    "lotCount": 0, "sqm": 3000, "tsubo": 900, "distKm": round(dm / 1000.0, 2),
                    "nearestBldgM": round(bd) if bd < 9000 else 300, "nearestRoadM": 30,
                    "elevM": elev, "slopeDeg": slope, "powerNear": pwd <= 250,
                    "score": score_candidate("roadside_flat", dm, 900, bd, 30, slope, pwd <= 250),
                })

    cands.sort(key=lambda x: (-x["score"], x["distKm"]))
    picked = []
    for c in cands:
        if not any(haversine_m(c["lat"], c["lng"], p["lat"], p["lng"]) < 180 for p in picked):
            picked.append(c)
            if len(picked) >= 10:
                break
    return picked


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=30)
    parser.add_argument("--keyword", type=str, default="")
    args = parser.parse_args()
    subs = json.loads(TEPCO_JSON.read_text(encoding="utf-8")).get("substations", [])
    if args.keyword:
        targets = [s for s in subs if args.keyword in s.get("name", "") or args.keyword in s.get("pref", "")][: args.limit]
    else:
        targets = sorted([s for s in subs if s.get("coordSource") == "osm"], key=quick_sub_score, reverse=True)[: args.limit]

    print(f"[INFO] 周辺用地スカウト開始: 対象 {len(targets)} 変電所")
    by_key = json.loads(OUT_JSON.read_text(encoding="utf-8")).get("byKey", {}) if OUT_JSON.exists() else {}
    dem, sc_cnt, pin_cnt = GsiDemClient(), 0, 0
    for idx, sub in enumerate(targets, 1):
        key = f"{sub.get('pref', '')}::{sub.get('name', '')}"
        print(f"  [{idx}/{len(targets)}] {sub.get('name')} ({sub.get('pref')}) スキャン中...")
        cands = analyze_substation_area(sub, dem)
        if cands:
            by_key[key] = {"subId": sub.get("id", ""), "name": sub.get("name", ""), "pref": sub.get("pref", ""), "scannedAt": datetime.now(JST).strftime("%Y-%m-%d %H:%M JST"), "candidates": cands}
            sc_cnt += 1
            pin_cnt += len(cands)
            print(f"    -> 赤い候補ピン {len(cands)}件 抽出 (Top: {cands[0]['title']} / {cands[0]['score']}点)")
        else:
            print("    -> 候補なし（スキップ）")
        time.sleep(0.8)

    all_pins = sum(len(v.get("candidates", [])) for v in by_key.values())
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps({"updatedAt": datetime.now(JST).strftime("%Y-%m-%d %H:%M JST"), "scannedSubstationsCount": len(by_key), "totalCandidatePins": all_pins, "byKey": by_key}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[DONE] 完了: 今回更新 {sc_cnt}変電所({pin_cnt}ピン) / 累計 {len(by_key)}変電所({all_pins}ピン) を保存")


if __name__ == "__main__":
    main()
