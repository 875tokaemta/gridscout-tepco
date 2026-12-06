#!/usr/bin/env python3
"""
GridScout 6.6kV - 確定座標変電所向け 立地インフラ評価モジュール (新M3通信・道路冗長 / 新M4工業・平地適性)
- 追加ライブラリ不要（手元の関東・中部OSM PBF + osmium + 標準ライブラリのみで完結）
- 確定座標(exact_osm / manual_override)変電所のみをグリッドハッシュ登録し、1パス高速走査で直線1.0km圏(参考1.5km)を集計
- M3: 光ファイバ幹線近接度(trunk/primary/secondary/rail) + 2ルート道路冗長性(0.25〜1.0km 8方位/4象限) + 一本道キャップ
- M4: 工業/倉庫集積 + 眠れる系統容量シグナル + 騒音離隔(住工混在回避) + 平地開発余地 + 純山間部キャップ
"""
import math
from pathlib import Path

from geo_coords import HAS_OSMIUM, OUT_DIR, haversine_km

try:
    import osmium
except Exception:
    osmium = None

FIBER_ROAD_HW = {"trunk", "primary", "secondary"}
MAJOR_ROUTE_HW = {"trunk", "primary", "secondary", "tertiary"}
RAIL_BACKBONE = {"rail", "narrow_gauge", "light_rail"}
IND_BLDG_TYPES = {"industrial", "warehouse", "factory", "manufacture", "commercial"}
RES_BLDG_TYPES = {"house", "residential", "apartments", "detached", "terrace", "dormitory", "semidetached_house"}
FOREST_NATURAL = {"wood", "scrub", "cliff", "peak"}
FARM_LANDUSE = {"farmland", "meadow", "orchard", "greenhouse_horticulture", "allotments"}

RING_AREA_1KM_HA = math.pi * 100.0  # 半径1.0kmの円面積 ≈ 314.16 ha


def _find_pbf_paths() -> dict:
    res = {"kanto": None, "chubu": None}
    for d in (Path(".osm_cache"), Path("."), OUT_DIR):
        if not d.exists():
            continue
        for reg in ("kanto", "chubu"):
            cand = d / f"{reg}-latest.osm.pbf"
            if res[reg] is None and cand.is_file():
                res[reg] = cand
    return res


def _poly_area_ha_local(pts: list, cos_lat: float) -> float:
    """緯度経度頂点列から簡易ポリゴン面積(ha)を算出"""
    if len(pts) < 3:
        return 0.0
    y0, x0 = pts[0]
    area2 = 0.0
    n = len(pts)
    for i in range(n):
        ya, xa = pts[i]
        yb, xb = pts[(i + 1) % n]
        ax = (xa - x0) * 111320.0 * cos_lat
        ay = (ya - y0) * 111320.0
        bx = (xb - x0) * 111320.0 * cos_lat
        by = (yb - y0) * 111320.0
        area2 += ax * by - bx * ay
    return abs(area2) * 0.5 / 10000.0


def _bbox_overlap_ha(sub_lat: float, sub_lng: float, cos_lat: float, w_min_la: float, w_max_la: float, w_min_lo: float, w_max_lo: float, radius_m: float = 1000.0) -> float:
    """変電所中心の±radius_m矩形と、ウェイ外接矩形の重なり面積(ha)を高速計算"""
    y1 = (w_min_la - sub_lat) * 111320.0
    y2 = (w_max_la - sub_lat) * 111320.0
    x1 = (w_min_lo - sub_lng) * 111320.0 * cos_lat
    x2 = (w_max_lo - sub_lng) * 111320.0 * cos_lat
    ox = max(0.0, min(x2, radius_m) - max(x1, -radius_m))
    oy = max(0.0, min(y2, radius_m) - max(y1, -radius_m))
    return (ox * oy) / 10000.0


def _new_raw_bucket():
    return {
        "min_major_road_km": 9.9,
        "min_rail_km": 9.9,
        "dir8_mask": 0,
        "quad4_mask": 0,
        "major_road_ways": 0,
        "road_pts_1km": 0,
        "ind_land_ha": 0.0,
        "ind_land_cnt": 0,
        "ind_bldg_cnt": 0,
        "res_land_ha": 0.0,
        "res_bldg_cnt": 0,
        "total_bldg_cnt": 0,
        "forest_ha": 0.0,
        "farm_ha": 0.0,
    }


def compute_m3_m4_from_bucket(b: dict, pref: str, m2_status: str, actual_util_pct) -> dict:
    """集計済み生指標から 新M3(通信・道路冗長) と 新M4(工業・平地・騒音離隔) を算出"""
    # === 新M3：通信（光ファイバ引きやすさ）＆ 2ルート道路冗長性（0〜100点） ===
    min_road = b["min_major_road_km"]
    min_rail = b["min_rail_km"]
    min_fiber = min(min_road, min_rail)
    fiber_km = round(min_fiber, 2) if min_fiber < 9.0 else None

    # 1) 光ファイバ幹線への近接度（満点50点）
    if fiber_km is None:
        m3_fiber = 0.0
    elif fiber_km <= 0.30:
        m3_fiber = 50.0
    elif fiber_km <= 1.00:
        m3_fiber = 50.0 - ((fiber_km - 0.30) / 0.70) * 14.0
    elif fiber_km <= 1.50:
        m3_fiber = 36.0 - ((fiber_km - 1.00) / 0.50) * 20.0
    else:
        m3_fiber = max(0.0, 16.0 - (fiber_km - 1.50) * 24.0)

    # 2) 2ルート道路冗長性・山間部一本道検出（満点50点）
    dir8 = bin(b["dir8_mask"]).count("1")
    quad4 = bin(b["quad4_mask"]).count("1")
    mways = b["major_road_ways"]

    if dir8 >= 6 and quad4 == 4:
        dir_pts = 38.0
    elif dir8 == 5 and quad4 >= 3:
        dir_pts = 33.0
    elif dir8 == 4 and quad4 >= 3:
        dir_pts = 28.0
    elif dir8 == 3 and quad4 >= 3:
        dir_pts = 22.0
    elif dir8 == 3:
        dir_pts = 14.0
    elif dir8 == 2:
        dir_pts = 8.0
    else:
        dir_pts = 0.0

    net_pts = min(12.0, (math.log1p(mways) / math.log1p(24.0)) * 12.0)
    m3_route = dir_pts + net_pts
    m3_raw = m3_fiber + m3_route

    m3_cap_reason = ""
    single_route_risk = False
    if dir8 == 0:
        m3_raw = min(m3_raw, 35.0)
        m3_cap_reason = "1km圏内に主要道路なし(光冗長・搬入困難)"
        single_route_risk = True
    elif dir8 <= 2 or quad4 <= 1:
        m3_raw = min(m3_raw, 55.0)
        m3_cap_reason = f"一本道・谷あい地形(抜け方位{dir8}/8・{quad4}/4象限・上限55点)"
        single_route_risk = True
    elif fiber_km is None or fiber_km > 1.50:
        m3_raw = min(m3_raw, 58.0)
        m3_cap_reason = f"光幹線(幹線道/鉄道)まで遠距離({fiber_km if fiber_km is not None else '>1.8'}km・上限58点)"

    m3 = int(round(max(0.0, min(100.0, m3_raw))))

    # === 新M4：工業適性・平地＆騒音離隔（0〜100点） ===
    ind_ha = round(min(RING_AREA_1KM_HA, b["ind_land_ha"]), 1)
    ind_bldg = b["ind_bldg_cnt"]
    res_ha = round(min(RING_AREA_1KM_HA, b["res_land_ha"]), 1)
    tot_bldg = b["total_bldg_cnt"]
    forest_ha = round(min(RING_AREA_1KM_HA, b["forest_ha"]), 1)
    farm_ha = round(min(RING_AREA_1KM_HA, b["farm_ha"]), 1)
    forest_pct = round(min(100.0, (forest_ha / RING_AREA_1KM_HA) * 100.0), 1)
    road_pts = b["road_pts_1km"]

    has_ind_cluster = (ind_ha >= 3.0) or (ind_bldg >= 5)
    sleeping_signal = bool(has_ind_cluster and m2_status == "measured" and actual_util_pct is not None and actual_util_pct <= 55.0)

    # 1) 工業・倉庫適性＆眠れる系統容量シグナル（満点50点）
    if has_ind_cluster:
        ind_base = min(38.0, 18.0 + ind_ha * 1.1 + ind_bldg * 1.2)
        sleep_pts = 12.0 if sleeping_signal else (6.0 if (m2_status == "measured" and actual_util_pct is not None and actual_util_pct <= 68.0) else 0.0)
        m4_ind = min(50.0, ind_base + sleep_pts)
    else:
        # 工業タグ少なめでも平地・郊外開発余地があれば適正基礎点、純山間部は低く評価
        if forest_pct >= 45.0 or tot_bldg < 45:
            m4_ind = max(4.0, 14.0 - max(0.0, forest_pct - 40.0) * 0.25 + ind_bldg * 1.5)
        else:
            m4_ind = min(36.0, 24.0 + ind_ha * 2.0 + ind_bldg * 2.0 + (4.0 if farm_ha >= 10.0 else 0.0))

    # 2) 騒音離隔・住工混在回避（満点30点）
    is_tokyo23 = (pref == "東京都（23区）")
    if is_tokyo23 and (tot_bldg >= 2000 or res_ha >= 80.0):
        m4_noise = 8.0
    elif tot_bldg >= 3200 or res_ha >= 130.0:
        m4_noise = 11.0
    elif tot_bldg >= 2000 or res_ha >= 90.0:
        m4_noise = 17.0
    elif tot_bldg < 40 and not has_ind_cluster:
        m4_noise = 16.0
    elif has_ind_cluster and res_ha < 60.0:
        m4_noise = 30.0
    elif res_ha < 55.0 and tot_bldg <= 1300:
        m4_noise = 27.0
    else:
        m4_noise = 22.0

    # 3) 平地・開発余地（満点20点）
    if tot_bldg >= 3200:
        m4_flat = 6.0
    elif forest_pct <= 15.0 and 60 <= tot_bldg <= 1800 and road_pts >= 25:
        m4_flat = 20.0
    elif forest_pct <= 28.0 and 50 <= tot_bldg <= 2400 and road_pts >= 15:
        m4_flat = 16.0
    elif forest_pct <= 42.0 and road_pts >= 10:
        m4_flat = 11.0
    else:
        m4_flat = max(2.0, 9.0 - max(0.0, forest_pct - 42.0) * 0.18)

    m4_raw = m4_ind + m4_noise + m4_flat
    m4_cap_reason = ""
    mountain_risk = False
    if forest_pct >= 45.0 and not has_ind_cluster:
        m4_raw = min(m4_raw, 58.0)
        m4_cap_reason = f"純山間・森林優占(森林率{forest_pct}%・工業集積なし・上限58点)"
        mountain_risk = True
    elif tot_bldg < 45 and ind_bldg < 3 and road_pts < 25:
        m4_raw = min(m4_raw, 55.0)
        m4_cap_reason = f"無開発・極少建物エリア(1km建物{tot_bldg}棟・上限55点)"
        mountain_risk = True
    elif is_tokyo23 and tot_bldg >= 2500 and not has_ind_cluster:
        m4_raw = min(m4_raw, 58.0)
        m4_cap_reason = f"都心密集住宅地(1km建物{tot_bldg}棟・騒音/用地制約・上限58点)"

    m4 = int(round(max(0.0, min(100.0, m4_raw))))

    return {
        "m3": m3,
        "m4": m4,
        "m3CapReason": m3_cap_reason,
        "m4CapReason": m4_cap_reason,
        "m3Detail": {
            "fiberPts": round(m3_fiber, 1),
            "routePts": round(m3_route, 1),
            "nearestFiberKm": fiber_km,
            "roadDirections8": dir8,
            "roadQuadrants4": quad4,
            "majorRoadWays1km": mways,
            "singleRouteRisk": single_route_risk,
            "capReason": m3_cap_reason,
        },
        "m4Detail": {
            "industrialPts": round(m4_ind, 1),
            "noiseBufferPts": round(m4_noise, 1),
            "flatDevPts": round(m4_flat, 1),
            "sleepingCapacitySignal": sleeping_signal,
            "mountainForestRisk": mountain_risk,
            "capReason": m4_cap_reason,
        },
        "infraMetrics": {
            "nearestFiberBackboneKm": fiber_km,
            "nearestMajorRoadKm": round(min_road, 2) if min_road < 9.0 else None,
            "nearestRailKm": round(min_rail, 2) if min_rail < 9.0 else None,
            "roadDirections8": dir8,
            "roadQuadrants4": quad4,
            "majorRoadWays1km": mways,
            "roadNodes1km": road_pts,
            "industrialAreaHa": ind_ha,
            "industrialBldgCount": ind_bldg,
            "residentialAreaHa": res_ha,
            "totalBldgCount1km": tot_bldg,
            "forestAreaHa": forest_ha,
            "forestRatioPct": forest_pct,
            "farmlandAreaHa": farm_ha,
            "singleRouteRisk": single_route_risk,
            "mountainForestRisk": mountain_risk,
            "sleepingCapacitySignal": sleeping_signal,
        },
    }


def evaluate_site_infra_batch(target_specs: list) -> dict:
    """
    確定座標(exact_osm / manual_override)変電所群を一括でPBF 1パス評価する。
    target_specs: [{"id", "lat", "lng", "pref", "osmRegion", "m2Status", "actualUtilPct"}, ...]
    戻り値: {sub_id: compute_m3_m4_from_bucket(...)結果}
    """
    if not HAS_OSMIUM or osmium is None or not target_specs:
        print(f"[WARN] site_infra評価スキップ (HAS_OSMIUM={HAS_OSMIUM}, targets={len(target_specs)})")
        return {}

    pbfs = _find_pbf_paths()
    by_reg = {"kanto": [], "chubu": []}
    for sp in target_specs:
        reg = sp.get("osmRegion", "kanto")
        if reg not in by_reg:
            reg = "kanto"
        by_reg[reg].append(sp)
        # 関東・中部境界帯は両PBFから補完
        la, lo = float(sp["lat"]), float(sp["lng"])
        if 34.80 <= la <= 36.20 and 138.80 <= lo <= 139.25:
            other = "chubu" if reg == "kanto" else "kanto"
            by_reg[other].append(sp)

    buckets = {sp["id"]: _new_raw_bucket() for sp in target_specs}
    cell = 0.02  # 約2.2kmグリッド

    for reg in ("kanto", "chubu"):
        reg_list = by_reg[reg]
        pbf_path = pbfs.get(reg)
        if not reg_list or not pbf_path:
            continue

        # 対象変電所のグリッドインデックス作成
        sub_info = []
        cell_map = {}
        for idx, sp in enumerate(reg_list):
            la, lo = float(sp["lat"]), float(sp["lng"])
            cl = max(0.2, math.cos(math.radians(la)))
            sub_info.append((sp["id"], la, lo, cl))
            gx0, gy0 = int(math.floor(la / cell)), int(math.floor(lo / cell))
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    cell_map.setdefault((gx0 + dx, gy0 + dy), []).append(idx)

        print(f"[INFO] site_infra PBF 1パス走査中 ({reg}: {len(reg_list)}変電所): {pbf_path.name}")
        fp = (
            osmium.FileProcessor(str(pbf_path))
            .with_locations("flex_mem")
            .with_filter(osmium.filter.EntityFilter(osmium.osm.WAY))
            .with_filter(osmium.filter.KeyFilter("highway", "railway", "landuse", "building", "natural"))
        )

        for ent in fp:
            tags = ent.tags
            hw = tags.get("highway", "")
            rl = tags.get("railway", "")
            lu = tags.get("landuse", "")
            bldg = tags.get("building", "")
            nat = tags.get("natural", "")

            is_fiber_road = hw in FIBER_ROAD_HW
            is_major_route = hw in MAJOR_ROUTE_HW
            is_any_road = hw in ("trunk", "primary", "secondary", "tertiary", "unclassified", "residential", "service")
            is_rail = (rl in RAIL_BACKBONE) and (tags.get("tunnel", "").lower() != "yes")
            is_ind_lu = lu in ("industrial", "commercial")
            is_res_lu = lu == "residential"
            is_forest = (lu == "forest") or (nat in FOREST_NATURAL)
            is_farm = lu in FARM_LANDUSE
            is_bldg = bool(bldg)

            if not (is_any_road or is_rail or is_ind_lu or is_res_lu or is_forest or is_farm or is_bldg):
                continue

            nodes = ent.nodes
            n_len = len(nodes)
            if n_len < 2:
                continue

            # 建物だけのウェイは先頭1点で爆速判定（数百万件の高速処理）
            if is_bldg and not (is_any_road or is_rail or is_ind_lu or is_res_lu or is_forest or is_farm):
                nd0 = nodes[0]
                if not nd0.location.valid():
                    continue
                la, lo = nd0.location.lat, nd0.location.lon
                cands = cell_map.get((int(math.floor(la / cell)), int(math.floor(lo / cell))))
                if not cands:
                    continue
                is_ind_b = bldg.lower() in IND_BLDG_TYPES
                is_res_b = bldg.lower() in RES_BLDG_TYPES
                for si in cands:
                    sid, sla, slo, scl = sub_info[si]
                    dx_m = (lo - slo) * 111320.0 * scl
                    dy_m = (la - sla) * 111320.0
                    if dx_m * dx_m + dy_m * dy_m <= 1000000.0:
                        bk = buckets[sid]
                        bk["total_bldg_cnt"] += 1
                        if is_ind_b:
                            bk["ind_bldg_cnt"] += 1
                        elif is_res_b:
                            bk["res_bldg_cnt"] += 1
                continue

            pts = [(nd.location.lat, nd.location.lon) for nd in nodes if nd.location.valid()]
            if len(pts) < 2:
                continue

            # サンプリングして近傍変電所を抽出
            lats = [p[0] for p in pts]
            lngs = [p[1] for p in pts]
            min_la, max_la = min(lats), max(lats)
            min_lo, max_lo = min(lngs), max(lngs)

            gx1, gx2 = int(math.floor(min_la / cell)), int(math.floor(max_la / cell))
            gy1, gy2 = int(math.floor(min_lo / cell)), int(math.floor(max_lo / cell))
            n_cells = (gx2 - gx1 + 1) * (gy2 - gy1 + 1)

            matched_idx = set()
            if n_cells <= 49:
                for gx in range(gx1, gx2 + 1):
                    for gy in range(gy1, gy2 + 1):
                        for si in cell_map.get((gx, gy), ()):
                            matched_idx.add(si)
            else:
                # 広大な山林・長距離幹線等は変電所リストとBBOX直接照合（取りこぼしゼロ）
                pad = 0.02
                for si, (_, sla, slo, _) in enumerate(sub_info):
                    if (min_la - pad) <= sla <= (max_la + pad) and (min_lo - pad) <= slo <= (max_lo + pad):
                        matched_idx.add(si)

            if not matched_idx:
                continue

            step = max(1, len(pts) // 12)
            sample_pts = pts[::step]
            if sample_pts[-1] != pts[-1]:
                sample_pts.append(pts[-1])

            poly_ha = None
            if (is_ind_lu or is_res_lu or is_forest or is_farm) and len(pts) >= 3:
                mid_cos = max(0.2, math.cos(math.radians((min_la + max_la) * 0.5)))
                poly_ha = _poly_area_ha_local(pts, mid_cos)

            for si in matched_idx:
                sid, sla, slo, scl = sub_info[si]
                bk = buckets[sid]

                if is_any_road or is_rail:
                    best_d2 = 1e18
                    hit_major_1km = False
                    for la, lo in sample_pts:
                        dx_m = (lo - slo) * 111320.0 * scl
                        dy_m = (la - sla) * 111320.0
                        d2 = dx_m * dx_m + dy_m * dy_m
                        if d2 < best_d2:
                            best_d2 = d2
                        if d2 <= 1000000.0:
                            if is_any_road:
                                bk["road_pts_1km"] += 1
                            if is_major_route:
                                hit_major_1km = True
                                if d2 >= 62500.0:  # 0.25km〜1.0kmリング帯で抜け方位を計測
                                    ang = math.atan2(dy_m, dx_m)
                                    deg = (math.degrees(ang) + 360.0) % 360.0
                                    bk["dir8_mask"] |= (1 << int(deg // 45.0))
                                    bk["quad4_mask"] |= (1 << int(deg // 90.0))
                    if hit_major_1km:
                        bk["major_road_ways"] += 1
                    d_km = math.sqrt(best_d2) / 1000.0
                    if is_fiber_road and d_km < bk["min_major_road_km"]:
                        bk["min_major_road_km"] = d_km
                    if is_rail and d_km < bk["min_rail_km"]:
                        bk["min_rail_km"] = d_km

                if poly_ha is not None and poly_ha > 0.0:
                    ov_ha = _bbox_overlap_ha(sla, slo, scl, min_la, max_la, min_lo, max_lo, 1000.0)
                    if ov_ha > 0.0:
                        eff_ha = min(poly_ha, ov_ha)
                        if is_ind_lu:
                            bk["ind_land_ha"] += eff_ha
                            bk["ind_land_cnt"] += 1
                        elif is_res_lu:
                            bk["res_land_ha"] += eff_ha
                        elif is_forest:
                            bk["forest_ha"] += eff_ha
                        elif is_farm:
                            bk["farm_ha"] += eff_ha

                if is_bldg:
                    la0, lo0 = pts[0]
                    dx_m = (lo0 - slo) * 111320.0 * scl
                    dy_m = (la0 - sla) * 111320.0
                    if dx_m * dx_m + dy_m * dy_m <= 1000000.0:
                        bk["total_bldg_cnt"] += 1
                        if bldg.lower() in IND_BLDG_TYPES:
                            bk["ind_bldg_cnt"] += 1
                        elif bldg.lower() in RES_BLDG_TYPES:
                            bk["res_bldg_cnt"] += 1

    results = {}
    for sp in target_specs:
        sid = sp["id"]
        results[sid] = compute_m3_m4_from_bucket(
            buckets[sid], sp.get("pref", ""), sp.get("m2Status", "unmeasured"), sp.get("actualUtilPct")
        )
    print(f"[INFO] site_infra 評価完了: 確定座標 {len(results)}変電所の M3/M4 を算出しました")
    return results
