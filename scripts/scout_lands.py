#!/usr/bin/env python3
"""
GridScout 6.6kV - Step 2 前半：変電所周辺(1.5km〜3.0km) 有望用地自動スカウトスクリプト
- 外部有料APIキー不要（OSM Overpass ＋ 国土地理院 公式標高タイル DEM10B を利用）
- 1筆 約900坪(約3,000㎡) ＆ 隣接5筆以下の合算で900坪になる塊を自動抽出
- 土地利用データが少ない田舎エリアでも「道路沿い×建物55m離隔×傾斜4.5度以下の平坦地」を発掘
- 出力: data/land_candidates.json
"""
import argparse
import json
import math
import time
from collections import defaultdict
from datetime import datetime, timezone, timedelta
from pathlib import Path

import requests

DATA_DIR = Path("data")
TEPCO_JSON = DATA_DIR / "tepco_latest.json"
OUT_JSON = DATA_DIR / "land_candidates.json"
JST = timezone(timedelta(hours=9))

OVERPASS_ENDPOINTS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://z.overpass-api.de/api/interpreter",
]

HEADERS = {
    "User-Agent": "GridScout66kV-LandScout/1.0 (https://github.com/gridscout-tepco)",
    "Accept": "application/json",
}

TARGET_LANDUSE = {"industrial", "commercial", "retail", "brownfield", "construction", "quarry", "depot", "landfill"}
TARGET_NATURAL = {"scrub", "grassland", "heath", "bare_rock", "sand"}
FARM_LANDUSE = {"farmland", "farmyard", "orchard", "vineyard", "greenhouse_horticulture", "meadow", "allotments"}
EXCLUDE_LANDUSE = {"residential", "forest", "cemetery", "military", "reservoir", "basin"}
EXCLUDE_NATURAL = {"wood", "water", "wetland", "cliff"}
GOOD_HIGHWAYS = {"trunk", "primary", "secondary", "tertiary", "unclassified", "residential"}

LANDUSE_JP = {
    "industrial": "工業地", "commercial": "商業地", "retail": "商業施設地",
    "brownfield": "空き地・跡地", "construction": "造成地", "quarry": "裸地・採石地",
    "depot": "資材・車庫", "landfill": "埋立地", "parking": "駐車場",
    "scrub": "草地・原野", "grassland": "草地", "heath": "荒地", "bare_rock": "裸地",
    "farmland": "田・畑", "farmyard": "農作業場", "orchard": "果樹園",
    "meadow": "牧草地", "greenhouse_horticulture": "ビニールハウス", "allotments": "農園",
}


def haversine_m(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2.0 * r * math.asin(math.sqrt(a))


def poly_area_sqm(geom: list) -> float:
    if len(geom) < 3:
        return 0.0
    r = 6378137.0
    lat0 = math.radians(geom[0]["lat"])
    cos0 = math.cos(lat0)
    area = 0.0
    for i in range(len(geom)):
        p1 = geom[i]
        p2 = geom[(i + 1) % len(geom)]
        x1 = math.radians(p1["lon"]) * r * cos0
        y1 = math.radians(p1["lat"]) * r
        x2 = math.radians(p2["lon"]) * r * cos0
        y2 = math.radians(p2["lat"]) * r
        area += x1 * y2 - x2 * y1
    return abs(area) / 2.0


def poly_centroid(geom: list) -> tuple:
    n = len(geom)
    return sum(p["lat"] for p in geom) / n, sum(p["lon"] for p in geom) / n


def point_in_poly(lat: float, lng: float, geom: list) -> bool:
    inside = False
    n = len(geom)
    j = n - 1
    for i in range(n):
        yi, xi = geom[i]["lat"], geom[i]["lon"]
        yj, xj = geom[j]["lat"], geom[j]["lon"]
        if ((yi > lat) != (yj > lat)) and (lng < (xj - xi) * (lat - yi) / ((yj - yi) or 1e-12) + xi):
            inside = not inside
        j = i
    return inside


def quick_sub_score(s: dict) -> float:
    """変電所の上位抽出用スコア（実測・N-1・地震BCP・OSM実在座標重視）"""
    pref = s.get("pref", "")
    sr = s.get("seismicRisk", "moderate")
    if sr == "high_risk" or "静岡" in pref or "山梨" in pref:
        return -100.0
    score = 0.0
    if s.get("coordSource") == "osm":
        score += 30.0
    conf = s.get("dataConfidence", "csv_only")
    score += 15.0 if conf == "direct_actual" else (8.0 if conf == "upper_actual" else 0.0)
    bank = int(s.get("bankCount", 1) or 1)
    score += 12.0 if bank >= 3 else (8.0 if bank == 2 else 0.0)
    op = float(s.get("opCapacity", 0) or 0)
    margin = float(s.get("estForwardMarginMW", 0) or 0)
    score += min(25.0, margin * 1.2) + min(10.0, op * 0.15)
    if sr == "very_safe":
        score += 12.0
    elif sr == "caution":
        score -= 8.0
    if s.get("upperGridStatus") == "tight":
        score -= 20.0
    return score


class GsiDemClient:
    """国土地理院 公式標高タイル(DEM10B z=14)キャッシュクライアント"""

    def __init__(self):
        self.cache = {}

    def _latlng_to_tile_px(self, lat: float, lng: float, z: int = 14):
        n = 2 ** z
        xf = (lng + 180.0) / 360.0 * n
        lr = math.radians(lat)
        yf = (1.0 - math.log(math.tan(lr) + 1.0 / math.cos(lr)) / math.pi) / 2.0 * n
        tx, ty = int(xf), int(yf)
        px = min(255, max(0, int((xf - tx) * 256)))
        py = min(255, max(0, int((yf - ty) * 256)))
        return tx, ty, px, py

    def _get_tile(self, tx: int, ty: int, z: int = 14):
        key = (z, tx, ty)
        if key in self.cache:
            return self.cache[key]
        url = f"https://cyberjapandata.gsi.go.jp/xyz/dem/{z}/{tx}/{ty}.txt"
        grid = None
        try:
            r = requests.get(url, headers=HEADERS, timeout=12)
            if r.status_code == 200:
                rows = []
                for line in r.text.strip().splitlines():
                    vals = [None if c == "e" else float(c) for c in line.split(",")]
                    if len(vals) == 256:
                        rows.append(vals)
                if len(rows) == 256:
                    grid = rows
        except Exception:
            grid = None
        self.cache[key] = grid
        return grid

    def get_elev_and_slope(self, lat: float, lng: float) -> tuple:
        """(標高m, 傾斜角deg) を返す。取得不可時は (None, None)"""
        tx, ty, px, py = self._latlng_to_tile_px(lat, lng, 14)
        grid = self._get_tile(tx, ty, 14)
        if not grid:
            return None, None
        elev = grid[py][px]
        if elev is None:
            return None, None

        # 上下左右2px(約17m)の差から傾斜角を計算
        x1, x2 = max(0, px - 2), min(255, px + 2)
        y1, y2 = max(0, py - 2), min(255, py + 2)
        ex1, ex2 = grid[py][x1], grid[py][x2]
        ey1, ey2 = grid[y1][px], grid[y2][px]
        if None in (ex1, ex2, ey1, ey2) or x1 == x2 or y1 == y2:
            return round(elev, 1), None

        px_m = 9.55 * math.cos(math.radians(lat))
        py_m = 9.55
        dz_dx = (ex2 - ex1) / ((x2 - x1) * px_m)
        dz_dy = (ey2 - ey1) / ((y2 - y1) * py_m)
        slope_deg = math.degrees(math.atan(math.sqrt(dz_dx ** 2 + dz_dy ** 2)))
        return round(elev, 1), round(slope_deg, 1)


def fetch_osm_around(lat: float, lng: float, radius: int = 2800) -> list:
    query = f"""[out:json][timeout:35];
(
  way["landuse"](around:{radius},{lat},{lng});
  way["natural"~"scrub|grassland|heath|bare_rock|sand|wood|water"](around:{radius},{lat},{lng});
  way["amenity"="parking"](around:{radius},{lat},{lng});
  way["building"](around:{radius},{lat},{lng});
  way["highway"~"trunk|primary|secondary|tertiary|unclassified|residential"](around:{radius},{lat},{lng});
  way["power"~"line|minor_line"](around:{radius},{lat},{lng});
);
out body geom;"""
    for ep in OVERPASS_ENDPOINTS:
        try:
            r = requests.post(ep, data={"data": query}, headers=HEADERS, timeout=42)
            if r.status_code == 200:
                return r.json().get("elements", [])
            print(f"    [WARN] {ep} HTTP {r.status_code}")
        except Exception as e:
            print(f"    [WARN] {ep} err: {e}")
        time.sleep(1.5)
    return []


def score_candidate(kind: str, dist_m: float, tsubo: int, bldg_dist_m: float, road_dist_m: float, slope_deg, power_near: bool) -> int:
    s = 40
    # 1) 土地種別
    if kind == "non_farm":
        s += 22
    elif kind == "roadside_flat":
        s += 16
    elif kind == "farm":
        s += 8

    # 2) 変電所からの距離 (1.5km圏最優先)
    if dist_m <= 800:
        s += 18
    elif dist_m <= 1500:
        s += 15
    elif dist_m <= 2200:
        s += 8
    else:
        s += 3

    # 3) 900坪(約3,000㎡)フィット度
    if 600 <= tsubo <= 1300:
        s += 10
    elif 350 <= tsubo <= 2000:
        s += 6
    elif tsubo > 0:
        s += 2

    # 4) 建物からの離隔（騒音クレーム防止）
    if bldg_dist_m >= 100:
        s += 7
    elif bldg_dist_m >= 55:
        s += 4
    elif bldg_dist_m < 30:
        s -= 15

    # 5) 傾斜の平坦さ
    if slope_deg is not None:
        if slope_deg <= 1.5:
            s += 6
        elif slope_deg <= 3.5:
            s += 3
        elif slope_deg > 6.0:
            s -= 12

    # 6) 接道＆電線近接
    if road_dist_m <= 40:
        s += 4
    elif road_dist_m > 120:
        s -= 6
    if power_near:
        s += 3

    return max(10, min(99, int(round(s))))


def analyze_substation_area(sub: dict, dem: GsiDemClient) -> list:
    sub_lat = float(sub["lat"])
    sub_lng = float(sub["lng"])
    elements = fetch_osm_around(sub_lat, sub_lng, radius=2800)
    if not elements:
        return []

    buildings = []
    exclude_polys = []
    road_pts = []
    power_pts = []
    raw_polys = []

    for el in elements:
        geom = el.get("geometry") or []
        if len(geom) < 2:
            continue
        tags = el.get("tags") or {}

        if "building" in tags and len(geom) >= 3:
            clat, clng = poly_centroid(geom)
            buildings.append((clat, clng))
            continue

        if "highway" in tags and tags["highway"] in GOOD_HIGHWAYS:
            hw = tags["highway"]
            step = max(1, len(geom) // 6)
            for idx in range(0, len(geom) - 1, step):
                p1, p2 = geom[idx], geom[min(len(geom) - 1, idx + 1)]
                road_pts.append((p1["lat"], p1["lon"], p2["lat"], p2["lon"], hw))
            continue

        if "power" in tags:
            for p in geom[::2]:
                power_pts.append((p["lat"], p["lon"]))
            continue

        if len(geom) < 3:
            continue

        lu = tags.get("landuse", "")
        nat = tags.get("natural", "")
        am = tags.get("amenity", "")

        if lu in EXCLUDE_LANDUSE or nat in EXCLUDE_NATURAL:
            exclude_polys.append(geom)
            continue

        kind = None
        sub_label = ""
        if lu in TARGET_LANDUSE or am == "parking" or nat in TARGET_NATURAL:
            kind = "non_farm"
            key = "parking" if am == "parking" else (lu or nat)
            sub_label = LANDUSE_JP.get(key, key)
        elif lu in FARM_LANDUSE:
            kind = "farm"
            sub_label = LANDUSE_JP.get(lu, lu)

        if kind:
            sqm = poly_area_sqm(geom)
            if 120 <= sqm <= 15000:
                clat, clng = poly_centroid(geom)
                raw_polys.append({
                    "id": el["id"],
                    "kind": kind,
                    "sub_label": sub_label,
                    "name": tags.get("name", ""),
                    "sqm": sqm,
                    "lat": clat,
                    "lng": clng,
                    "geom": geom,
                })

    def nearest_dist(lat, lng, pts, threshold_deg=0.004):
        best = 9999.0
        for p in pts:
            if abs(p[0] - lat) < threshold_deg and abs(p[1] - lng) < threshold_deg:
                d = haversine_m(lat, lng, p[0], p[1])
                if d < best:
                    best = d
        return best

    def in_excluded(lat, lng):
        for g in exclude_polys:
            if point_in_poly(lat, lng, g):
                return True
        return False

    sub_elev, _ = dem.get_elev_and_slope(sub_lat, sub_lng)
    candidates = []

    # 1) ルートA-1：単筆で理想サイズ（500〜5,500㎡ / 約150〜1,660坪）
    for p in raw_polys:
        if 450 <= p["sqm"] <= 5500:
            dist_m = haversine_m(sub_lat, sub_lng, p["lat"], p["lng"])
            if dist_m < 120 or dist_m > 2900:
                continue
            b_dist = nearest_dist(p["lat"], p["lng"], buildings, 0.002)
            if b_dist < 28:
                continue
            r_pts = [(x[0], x[1]) for x in road_pts]
            r_dist = nearest_dist(p["lat"], p["lng"], r_pts, 0.003)
            pw_dist = nearest_dist(p["lat"], p["lng"], power_pts, 0.003)
            elev, slope = dem.get_elev_and_slope(p["lat"], p["lng"])
            if slope is not None and slope > 7.5:
                continue
            tsubo = round(p["sqm"] / 3.305785)
            sc = score_candidate(p["kind"], dist_m, tsubo, b_dist, r_dist, slope, pw_dist <= 250)
            candidates.append({
                "lat": round(p["lat"], 6),
                "lng": round(p["lng"], 6),
                "kind": p["kind"],
                "title": f"{'非農地' if p['kind']=='non_farm' else '農地'}({p['sub_label']}) 単筆",
                "detailName": p["name"],
                "lotCount": 1,
                "sqm": round(p["sqm"]),
                "tsubo": tsubo,
                "distKm": round(dist_m / 1000.0, 2),
                "nearestBldgM": round(b_dist) if b_dist < 9000 else 300,
                "nearestRoadM": round(r_dist) if r_dist < 9000 else 150,
                "elevM": elev,
                "slopeDeg": slope,
                "powerNear": pw_dist <= 250,
                "score": sc,
            })

    # 2) ルートA-2：小規模筆（120〜1,500㎡）を最大5筆まで隣接合算して900坪帯（1,500〜4,500㎡）を作成
    small_polys = [p for p in raw_polys if 120 <= p["sqm"] <= 1500]
    seen_clusters = set()
    for base in small_polys:
        neighbors = []
        for other in small_polys:
            if other["id"] == base["id"] or other["kind"] != base["kind"]:
                continue
            d = haversine_m(base["lat"], base["lng"], other["lat"], other["lng"])
            if d <= 95:
                neighbors.append((d, other))
        neighbors.sort(key=lambda x: x[0])

        cluster = [base]
        tot_sqm = base["sqm"]
        for _, nb in neighbors[:4]:
            cluster.append(nb)
            tot_sqm += nb["sqm"]
            if 1800 <= tot_sqm <= 4500:
                break

        if len(cluster) >= 2 and 1500 <= tot_sqm <= 4500:
            cid = frozenset(x["id"] for x in cluster)
            if cid in seen_clusters:
                continue
            seen_clusters.add(cid)

            clat = sum(x["lat"] * x["sqm"] for x in cluster) / tot_sqm
            clng = sum(x["lng"] * x["sqm"] for x in cluster) / tot_sqm
            dist_m = haversine_m(sub_lat, sub_lng, clat, clng)
            if dist_m < 120 or dist_m > 2900:
                continue
            b_dist = nearest_dist(clat, clng, buildings, 0.002)
            if b_dist < 30:
                continue
            r_pts = [(x[0], x[1]) for x in road_pts]
            r_dist = nearest_dist(clat, clng, r_pts, 0.003)
            pw_dist = nearest_dist(clat, clng, power_pts, 0.003)
            elev, slope = dem.get_elev_and_slope(clat, clng)
            if slope is not None and slope > 7.5:
                continue
            tsubo = round(tot_sqm / 3.305785)
            sc = score_candidate(base["kind"], dist_m, tsubo, b_dist, r_dist, slope, pw_dist <= 250)
            candidates.append({
                "lat": round(clat, 6),
                "lng": round(clng, 6),
                "kind": base["kind"],
                "title": f"{'非農地' if base['kind']=='non_farm' else '農地'}({base['sub_label']}) {len(cluster)}筆合算",
                "detailName": "",
                "lotCount": len(cluster),
                "sqm": round(tot_sqm),
                "tsubo": tsubo,
                "distKm": round(dist_m / 1000.0, 2),
                "nearestBldgM": round(b_dist) if b_dist < 9000 else 300,
                "nearestRoadM": round(r_dist) if r_dist < 9000 else 150,
                "elevM": elev,
                "slopeDeg": slope,
                "powerNear": pw_dist <= 250,
                "score": sc,
            })

    # 3) ルートB：田舎の空白エリア補完（道路沿い×建物55m離隔×森林/川外×傾斜4.5度以下の平坦地）
    if len(candidates) < 6 and road_pts:
        sampled = road_pts[::max(1, len(road_pts) // 65)]
        for (la1, lo1, la2, lo2, hw) in sampled:
            dlat, dlng = la2 - la1, lo2 - lo1
            norm = math.hypot(dlat, dlng) or 1e-9
            # 道路から左右約35mの地点をチェック
            offset = 0.00034
            for side in (1, -1):
                plat = la1 + side * (-dlng / norm) * offset
                plng = lo1 + side * (dlat / norm) * offset
                dist_m = haversine_m(sub_lat, sub_lng, plat, plng)
                if dist_m < 180 or dist_m > 2800:
                    continue
                b_dist = nearest_dist(plat, plng, buildings, 0.0015)
                if b_dist < 55:
                    continue
                if in_excluded(plat, plng):
                    continue
                elev, slope = dem.get_elev_and_slope(plat, plng)
                if slope is None or slope > 4.5:
                    continue
                if sub_elev is not None and elev is not None and (elev - sub_elev) < -15.0:
                    # 変電所より15m以上低い川沿い窪地はリスク回避
                    continue
                pw_dist = nearest_dist(plat, plng, power_pts, 0.003)
                sc = score_candidate("roadside_flat", dist_m, 900, b_dist, 30, slope, pw_dist <= 250)
                candidates.append({
                    "lat": round(plat, 6),
                    "lng": round(plng, 6),
                    "kind": "roadside_flat",
                    "title": f"道路沿い平坦空き地候補（建物離隔{round(b_dist)}m）",
                    "detailName": f"沿道種別:{hw}",
                    "lotCount": 0,
                    "sqm": 3000,
                    "tsubo": 900,
                    "distKm": round(dist_m / 1000.0, 2),
                    "nearestBldgM": round(b_dist) if b_dist < 9000 else 300,
                    "nearestRoadM": 30,
                    "elevM": elev,
                    "slopeDeg": slope,
                    "powerNear": pw_dist <= 250,
                    "score": sc,
                })

    # 近すぎる重複候補（180m以内）を間引いて上位10件に厳選
    candidates.sort(key=lambda x: (-x["score"], x["distKm"]))
    picked = []
    for c in candidates:
        if any(haversine_m(c["lat"], c["lng"], p["lat"], p["lng"]) < 180 for p in picked):
            continue
        picked.append(c)
        if len(picked) >= 10:
            break

    return picked


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=30, help="スキャンする上位変電所数")
    parser.add_argument("--keyword", type=str, default="", help="特定変電所名のみテストしたい場合に指定")
    args = parser.parse_args()

    if not TEPCO_JSON.exists():
        raise FileNotFoundError(f"{TEPCO_JSON} が見つかりません。")

    data = json.loads(TEPCO_JSON.read_text(encoding="utf-8"))
    subs = data.get("substations", [])

    if args.keyword:
        targets = [s for s in subs if args.keyword in s.get("name", "") or args.keyword in s.get("pref", "")]
        targets = targets[: args.limit]
    else:
        # OSM実在座標がある有望変電所を優先
        osm_subs = [s for s in subs if s.get("coordSource") == "osm"]
        osm_subs.sort(key=quick_sub_score, reverse=True)
        targets = osm_subs[: args.limit]

    print(f"[INFO] 周辺用地スカウト開始: 対象 {len(targets)} 変電所")

    existing_by_key = {}
    if OUT_JSON.exists():
        try:
            old = json.loads(OUT_JSON.read_text(encoding="utf-8"))
            existing_by_key = old.get("byKey", {})
        except Exception:
            pass

    dem = GsiDemClient()
    by_key = dict(existing_by_key)
    scanned_count = 0
    total_pins = 0

    for idx, sub in enumerate(targets, 1):
        key = f"{sub.get('pref', '')}::{sub.get('name', '')}"
        print(f"  [{idx}/{len(targets)}] {sub.get('name')} ({sub.get('pref')}) スキャン中...")
        cands = analyze_substation_area(sub, dem)
        if cands:
            by_key[key] = {
                "subId": sub.get("id", ""),
                "name": sub.get("name", ""),
                "pref": sub.get("pref", ""),
                "scannedAt": datetime.now(JST).strftime("%Y-%m-%d %H:%M JST"),
                "candidates": cands,
            }
            scanned_count += 1
            total_pins += len(cands)
            print(f"    -> 赤い候補ピン {len(cands)}件 抽出 (Top: {cands[0]['title']} / {cands[0]['score']}点)")
        else:
            print("    -> 候補なし（スキップ）")
        time.sleep(2.2)

    all_pins = sum(len(v.get("candidates", [])) for v in by_key.values())
    payload = {
        "updatedAt": datetime.now(JST).strftime("%Y-%m-%d %H:%M JST"),
        "scannedSubstationsCount": len(by_key),
        "totalCandidatePins": all_pins,
        "byKey": by_key,
    }
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[DONE] 完了: 今回更新 {scanned_count}変電所({total_pins}ピン) / 累計 {len(by_key)}変電所({all_pins}ピン) を保存")


if __name__ == "__main__":
    main()
