# === START: scripts/site_infra.py ===
#!/usr/bin/env python3
"""
GridScout 6.6kV - 確定座標変電所向け 立地インフラ評価モジュール (v6.0 地方市街地・民家密集検知強化版)
- 69点格子点(220m間隔・半径1.0km円内)の正確なPoint-in-Polygon包含判定でL字型森林誤爆・重複加算を100%解消
- 地方OSM建物未入力による不当降格を防ぐ「平地開発度」判定（道路密度＋平地土地利用＋建物）
- 地方でもOSM網羅率が高い「生活道路(residential / living_street)総延長(1km圏・500m圏)」＋「住宅地占有率(residentialPct)」で
  境野・桐生のような住工混在・民家密集市街地のM4を適切に上限キャップ（高度58点 / 中度70点）
- 外周リング(0.70〜1.15km)貫通による厳格な抜け方位判定＋平地市町村道(unclassified)補助評価
- 「眠れる容量★」フラグ厳格化（commercial除外、純工業地>=5ha または 工業・倉庫建物>=5棟 かつ低負荷のみ）
"""
import math
from pathlib import Path

from geo_coords import HAS_OSMIUM, OUT_DIR

try:
    import osmium
except Exception:
    osmium = None

FIBER_ROAD_HW = {"trunk", "primary", "secondary"}
MAJOR_ROUTE_HW = {"trunk", "primary", "secondary", "tertiary"}
AUX_ROUTE_HW = {"unclassified", "residential"}
RES_LIFE_ROAD_HW = {"residential", "living_street"}
ALL_ROAD_HW = MAJOR_ROUTE_HW | AUX_ROUTE_HW | {"service"}
RAIL_BACKBONE = {"rail", "narrow_gauge", "light_rail"}
IND_BLDG_TYPES = {"industrial", "warehouse", "factory", "manufacture"}
RES_BLDG_TYPES = {"house", "residential", "apartments", "detached", "terrace", "dormitory", "semidetached_house"}
FOREST_NATURAL = {"wood", "scrub", "cliff", "peak"}
FARM_LANDUSE = {"farmland", "meadow", "orchard", "greenhouse_horticulture", "allotments"}

RING_AREA_1KM_HA = math.pi * 100.0  # 半径1.0kmの円面積 ≈ 314.16 ha

# 半径1.0km円内に均等配置した69点の格子オフセット(m)
_GRID_OFFSETS_M = [
    (dx, dy)
    for dy in (-880.0, -660.0, -440.0, -220.0, 0.0, 220.0, 440.0, 660.0, 880.0)
    for dx in (-880.0, -660.0, -440.0, -220.0, 0.0, 220.0, 440.0, 660.0, 880.0)
    if (dx * dx + dy * dy) <= 1000000.0
]
_GRID_N = len(_GRID_OFFSETS_M)  # 69点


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


def _pt_in_poly_ll(lat: float, lng: float, pts: list) -> bool:
    """Ray-casting法による正確なPoint-in-Polygon判定"""
    inside = False
    n = len(pts)
    j = n - 1
    for i in range(n):
        yi, xi = pts[i]
        yj, xj = pts[j]
        if ((yi > lat) != (yj > lat)) and (lng < (xj - xi) * (lat - yi) / ((yj - yi) or 1e-12) + xi):
            inside = not inside
        j = i
    return inside


def _poly_area_ha_local(pts: list, cos_lat: float) -> float:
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


def _mark_grid_mask(mask: int, sub_lat: float, sub_lng: float, cos_lat: float, pts: list, min_la: float, max_la: float, min_lo: float, max_lo: float) -> int:
    """変電所周囲1.0kmの69格子点のうち、ポリゴン内に実際に包含される点だけをビットORで記録（重複加算・L字誤爆ゼロ）"""
    inv_lat = 1.0 / 111320.0
    inv_lng = 1.0 / (111320.0 * cos_lat)
    for gi, (dx, dy) in enumerate(_GRID_OFFSETS_M):
        bit = 1 << gi
        if mask & bit:
            continue
        gla = sub_lat + dy * inv_lat
        if gla < min_la or gla > max_la:
            continue
        glo = sub_lng + dx * inv_lng
        if glo < min_lo or glo > max_lo:
            continue
        if _pt_in_poly_ll(gla, glo, pts):
            mask |= bit
    return mask


def _new_raw_bucket():
    return {
        "min_major_road_km": 9.9,
        "min_rail_km": 9.9,
        "major_dir8_mask": 0,
        "major_quad4_mask": 0,
        "all_dir8_mask": 0,
        "all_quad4_mask": 0,
        "major_road_ways": 0,
        "aux_road_ways": 0,
        "road_pts_1km": 0,
        "res_road_1km_m": 0.0,
        "res_road_500m_m": 0.0,
        "forest_mask": 0,
        "ind_mask": 0,
        "comm_mask": 0,
        "res_mask": 0,
        "farm_mask": 0,
        "small_ind_ha": 0.0,
        "ind_bldg_cnt": 0,
        "res_bldg_cnt": 0,
        "total_bldg_cnt": 0,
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

    # 2) 外周リング(0.70〜1.15km)抜け方位による2ルート道路冗長性（満点50点）
    maj_dir8 = bin(b["major_dir8_mask"]).count("1")
    maj_quad4 = bin(b["major_quad4_mask"]).count("1")
    all_dir8 = bin(b["all_dir8_mask"]).count("1")
    all_quad4 = bin(b["all_quad4_mask"]).count("1")
    mways = b["major_road_ways"]
    aways = b["aux_road_ways"]

    # 主要道路リング方位を主軸にしつつ、平地市町村道(unclassified等)が放射状に広がる場合は補助評価
    eff_dir8 = max(maj_dir8, min(6, all_dir8 - 1) if (maj_dir8 >= 2 and all_dir8 >= 5 and all_quad4 >= 3) else maj_dir8)
    eff_quad4 = max(maj_quad4, all_quad4 if (maj_dir8 >= 2 and all_dir8 >= 5 and all_quad4 >= 3) else maj_quad4)

    if eff_dir8 >= 6 and eff_quad4 == 4:
        dir_pts = 38.0
    elif eff_dir8 == 5 and eff_quad4 >= 3:
        dir_pts = 33.0
    elif eff_dir8 == 4 and eff_quad4 >= 3:
        dir_pts = 28.0
    elif eff_dir8 == 3 and eff_quad4 >= 3:
        dir_pts = 22.0
    elif eff_dir8 == 3:
        dir_pts = 15.0
    elif eff_dir8 == 2:
        dir_pts = 8.0
    else:
        dir_pts = 0.0

    net_ways = mways + aways * 0.35
    net_pts = min(12.0, (math.log1p(net_ways) / math.log1p(28.0)) * 12.0)
    m3_route = dir_pts + net_pts
    m3_raw = m3_fiber + m3_route

    m3_cap_reason = ""
    single_route_risk = False
    if all_dir8 == 0:
        m3_raw = min(m3_raw, 35.0)
        m3_cap_reason = "外周1km圏に抜け道なし(光冗長・搬入困難)"
        single_route_risk = True
    elif maj_dir8 <= 2 and (all_dir8 <= 3 or all_quad4 <= 2):
        m3_raw = min(m3_raw, 55.0)
        m3_cap_reason = f"一本道・谷あい地形(外周主要道{maj_dir8}/8・全公道{all_dir8}/8方位・上限55点)"
        single_route_risk = True
    elif all_quad4 <= 1:
        m3_raw = min(m3_raw, 50.0)
        m3_cap_reason = f"片側偏在・袋小路地形(外周{all_quad4}/4象限・上限50点)"
        single_route_risk = True
    elif fiber_km is None or fiber_km > 1.50:
        m3_raw = min(m3_raw, 58.0)
        m3_cap_reason = f"光幹線(幹線道/鉄道)まで遠距離({fiber_km if fiber_km is not None else '>1.8'}km・上限58点)"

    m3 = int(round(max(0.0, min(100.0, m3_raw))))

    # === 新M4：工業適性・平地＆騒音離隔（0〜100点） ===
    forest_pct = round((bin(b["forest_mask"]).count("1") / _GRID_N) * 100.0, 1)
    forest_ha = round((forest_pct / 100.0) * RING_AREA_1KM_HA, 1)
    grid_ind_ha = (bin(b["ind_mask"]).count("1") / _GRID_N) * RING_AREA_1KM_HA
    ind_ha = round(max(grid_ind_ha, min(20.0, b["small_ind_ha"])), 1)
    comm_ha = round((bin(b["comm_mask"]).count("1") / _GRID_N) * RING_AREA_1KM_HA, 1)
    residential_pct = round((bin(b["res_mask"]).count("1") / _GRID_N) * 100.0, 1)
    res_ha = round((residential_pct / 100.0) * RING_AREA_1KM_HA, 1)
    farm_ha = round((bin(b["farm_mask"]).count("1") / _GRID_N) * RING_AREA_1KM_HA, 1)
    open_flat_pct = round(min(100.0, ((ind_ha + comm_ha + res_ha + farm_ha) / RING_AREA_1KM_HA) * 100.0), 1)

    res_road_1km_km = round(b["res_road_1km_m"] / 1000.0, 2)
    res_road_500m_km = round(b["res_road_500m_m"] / 1000.0, 2)

    ind_bldg = b["ind_bldg_cnt"]
    tot_bldg = b["total_bldg_cnt"]
    road_pts = b["road_pts_1km"]

    # 市街地・民家密集度判定（OSMポリゴン未入力の地方都市でも生活道路総延長で厳格検知）
    is_high_urban = (
        res_road_1km_km >= 22.0
        or res_road_500m_km >= 6.5
        or residential_pct >= 50.0
        or tot_bldg > 3000
    )
    is_mid_urban = (not is_high_urban) and (
        res_road_1km_km >= 13.0
        or res_road_500m_km >= 3.8
        or residential_pct >= 30.0
    )

    # 「眠れる容量★」厳格化：純工業地>=5.0ha または 工業・倉庫建物>=5棟 かつ 直接実測負荷<=55%のみ
    has_ind_cluster = (ind_ha >= 5.0) or (ind_bldg >= 5)
    sleeping_signal = bool(has_ind_cluster and m2_status == "measured" and actual_util_pct is not None and actual_util_pct <= 55.0)

    # 地方OSMの建物未入力に左右されない「平地開発度」(0〜100)
    road_dev = min(50.0, road_pts * 0.45 + mways * 2.5 + aways * 1.0)
    land_dev = min(30.0, open_flat_pct * 0.65)
    bldg_dev = min(20.0, math.log1p(tot_bldg) / math.log1p(300.0) * 20.0)
    flat_dev_index = round(min(100.0, road_dev + land_dev + bldg_dev), 1)

    # 1) 工業・倉庫適性＆眠れる系統容量シグナル（満点50点）
    if has_ind_cluster:
        ind_base = min(38.0, 20.0 + ind_ha * 0.9 + ind_bldg * 1.1)
        sleep_pts = 12.0 if sleeping_signal else (6.0 if (m2_status == "measured" and actual_util_pct is not None and actual_util_pct <= 68.0) else 0.0)
        m4_ind = min(50.0, ind_base + sleep_pts)
    else:
        if forest_pct >= 45.0:
            m4_ind = max(4.0, 16.0 - (forest_pct - 45.0) * 0.25 + ind_bldg * 1.5)
        elif flat_dev_index >= 45.0:
            # 平地・道路発達エリア（建物タグ未入力の地方平地も正当評価）
            m4_ind = min(36.0, 26.0 + ind_ha * 1.5 + ind_bldg * 1.8 + (4.0 if (farm_ha >= 15.0 or comm_ha >= 3.0) else 0.0))
        else:
            m4_ind = max(8.0, 14.0 + flat_dev_index * 0.25)

    # 2) 騒音離隔・住工混在回避（満点30点）
    is_tokyo23 = (pref == "東京都（23区）")
    if is_tokyo23 and (tot_bldg >= 2000 or res_ha >= 80.0):
        m4_noise = 8.0
    elif is_high_urban or tot_bldg >= 3200 or res_ha >= 130.0:
        m4_noise = 10.0
    elif is_mid_urban or tot_bldg >= 2000 or res_ha >= 90.0:
        m4_noise = 16.0
    elif has_ind_cluster and res_ha < 65.0:
        m4_noise = 30.0
    elif res_ha < 60.0 and tot_bldg <= 1400:
        m4_noise = 28.0
    else:
        m4_noise = 22.0

    # 3) 平地・開発余地（満点20点：森林率と平地開発度ベース）
    if is_high_urban or tot_bldg >= 3200:
        m4_flat = 6.0
    elif forest_pct <= 18.0 and flat_dev_index >= 45.0:
        m4_flat = 12.0 if is_mid_urban else 20.0
    elif forest_pct <= 32.0 and flat_dev_index >= 35.0:
        m4_flat = 12.0 if is_mid_urban else 16.0
    elif forest_pct <= 44.0 and flat_dev_index >= 25.0:
        m4_flat = 11.0 if is_mid_urban else 12.0
    else:
        m4_flat = max(2.0, 10.0 - max(0.0, forest_pct - 40.0) * 0.18)

    m4_raw = m4_ind + m4_noise + m4_flat
    m4_cap_reason = ""
    mountain_risk = False
    urban_cap_level = "none"

    if forest_pct >= 45.0 and not has_ind_cluster:
        m4_raw = min(m4_raw, 58.0)
        m4_cap_reason = f"純山間・森林優占(森林率{forest_pct}%・工業集積なし・上限58点)"
        mountain_risk = True
    elif flat_dev_index < 25.0 and tot_bldg < 30 and not has_ind_cluster:
        m4_raw = min(m4_raw, 55.0)
        m4_cap_reason = f"無開発エリア(平地開発度{flat_dev_index}・道路点{road_pts}・上限55点)"
        mountain_risk = True
    elif is_high_urban:
        m4_raw = min(m4_raw, 58.0)
        urban_cap_level = "high"
        m4_cap_reason = (
            f"高度市街地・民家過密(生活道1km={res_road_1km_km}km・500m={res_road_500m_km}km・"
            f"住宅地{residential_pct}%・建物{tot_bldg}棟・上限58点)"
        )
    elif is_tokyo23 and tot_bldg >= 2500 and not has_ind_cluster:
        m4_raw = min(m4_raw, 58.0)
        urban_cap_level = "high"
        m4_cap_reason = f"都心密集住宅地(1km建物{tot_bldg}棟・騒音/用地制約・上限58点)"
    elif is_mid_urban:
        m4_raw = min(m4_raw, 70.0)
        urban_cap_level = "mid"
        m4_cap_reason = (
            f"中度市街地・住工混在(生活道1km={res_road_1km_km}km・500m={res_road_500m_km}km・"
            f"住宅地{residential_pct}%・上限70点)"
        )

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
            "roadDirections8": eff_dir8,
            "majorRoadDirections8": maj_dir8,
            "allRoadDirections8": all_dir8,
            "roadQuadrants4": eff_quad4,
            "majorRoadWays1km": mways,
            "singleRouteRisk": single_route_risk,
            "capReason": m3_cap_reason,
        },
        "m4Detail": {
            "industrialPts": round(m4_ind, 1),
            "noiseBufferPts": round(m4_noise, 1),
            "flatDevPts": round(m4_flat, 1),
            "flatDevIndex": flat_dev_index,
            "resRoad1kmKm": res_road_1km_km,
            "resRoad500mKm": res_road_500m_km,
            "residentialPct": residential_pct,
            "urbanCapLevel": urban_cap_level,
            "sleepingCapacitySignal": sleeping_signal,
            "mountainForestRisk": mountain_risk,
            "capReason": m4_cap_reason,
        },
        "infraMetrics": {
            "nearestFiberBackboneKm": fiber_km,
            "nearestMajorRoadKm": round(min_road, 2) if min_road < 9.0 else None,
            "nearestRailKm": round(min_rail, 2) if min_rail < 9.0 else None,
            "roadDirections8": eff_dir8,
            "majorRoadDirections8": maj_dir8,
            "allRoadDirections8": all_dir8,
            "roadQuadrants4": eff_quad4,
            "majorRoadWays1km": mways,
            "auxRoadWays1km": aways,
            "roadNodes1km": road_pts,
            "resRoad1kmKm": res_road_1km_km,
            "resRoad500mKm": res_road_500m_km,
            "residentialPct": residential_pct,
            "urbanCapLevel": urban_cap_level,
            "flatDevIndex": flat_dev_index,
            "industrialAreaHa": ind_ha,
            "industrialBldgCount": ind_bldg,
            "commercialAreaHa": comm_ha,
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
    """確定座標(exact_osm / manual_override)変電所群をPBF 1パスで一括評価"""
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
        la, lo = float(sp["lat"]), float(sp["lng"])
        if 34.80 <= la <= 36.20 and 138.80 <= lo <= 139.25:
            other = "chubu" if reg == "kanto" else "kanto"
            by_reg[other].append(sp)

    buckets = {sp["id"]: _new_raw_bucket() for sp in target_specs}
    cell = 0.02

    for reg in ("kanto", "chubu"):
        reg_list = by_reg[reg]
        pbf_path = pbfs.get(reg)
        if not reg_list or not pbf_path:
            continue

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

        print(f"[INFO] site_infra v6.0 PBF 1パス走査中 ({reg}: {len(reg_list)}変電所): {pbf_path.name}")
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
            is_aux_route = hw in AUX_ROUTE_HW
            is_life_road = hw in RES_LIFE_ROAD_HW
            is_any_road = hw in ALL_ROAD_HW
            is_rail = (rl in RAIL_BACKBONE) and (tags.get("tunnel", "").lower() != "yes")
            is_ind_lu = (lu == "industrial")
            is_comm_lu = lu in ("commercial", "retail")
            is_res_lu = (lu == "residential")
            is_forest = (lu == "forest") or (nat in FOREST_NATURAL)
            is_farm = lu in FARM_LANDUSE
            is_bldg = bool(bldg)

            if not (is_any_road or is_life_road or is_rail or is_ind_lu or is_comm_lu or is_res_lu or is_forest or is_farm or is_bldg):
                continue

            nodes = ent.nodes
            if len(nodes) < 2:
                continue

            # 建物だけのウェイは先頭1点で高速判定
            if is_bldg and not (is_any_road or is_life_road or is_rail or is_ind_lu or is_comm_lu or is_res_lu or is_forest or is_farm):
                nd0 = nodes[0]
                if not nd0.location.valid():
                    continue
                la, lo = nd0.location.lat, nd0.location.lon
                cands = cell_map.get((int(math.floor(la / cell)), int(math.floor(lo / cell))))
                if not cands:
                    continue
                bl = bldg.lower()
                is_ind_b = bl in IND_BLDG_TYPES
                is_res_b = bl in RES_BLDG_TYPES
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

            lats = [p[0] for p in pts]
            lngs = [p[1] for p in pts]
            min_la, max_la, min_lo, max_lo = min(lats), max(lats), min(lngs), max(lngs)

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
                pad = 0.02
                for si, (_, sla, slo, _) in enumerate(sub_info):
                    if (min_la - pad) <= sla <= (max_la + pad) and (min_lo - pad) <= slo <= (max_lo + pad):
                        matched_idx.add(si)

            if not matched_idx:
                continue

            # 道路・鉄道のサンプリング点（長い直線区間は中点も補間して外周リング抜けを確実に捕捉）
            road_pts_eval = []
            if is_any_road or is_rail:
                step = max(1, len(pts) // 16)
                sampled = pts[::step]
                if sampled[-1] != pts[-1]:
                    sampled.append(pts[-1])
                for pi in range(len(sampled)):
                    road_pts_eval.append(sampled[pi])
                    if pi + 1 < len(sampled):
                        la1, lo1 = sampled[pi]
                        la2, lo2 = sampled[pi + 1]
                        if abs(la2 - la1) > 0.0022 or abs(lo2 - lo1) > 0.0026:
                            road_pts_eval.append(((la1 + la2) * 0.5, (lo1 + lo2) * 0.5))

            # 生活道路（residential / living_street）のセグメント事前計算
            life_segs = []
            if is_life_road:
                for pi in range(len(pts) - 1):
                    la1, lo1 = pts[pi]
                    la2, lo2 = pts[pi + 1]
                    life_segs.append(((la1 + la2) * 0.5, (lo1 + lo2) * 0.5, la2 - la1, lo2 - lo1))

            is_poly_lu = (is_ind_lu or is_comm_lu or is_res_lu or is_forest or is_farm) and len(pts) >= 3
            small_ind_ha = 0.0
            if is_ind_lu and len(pts) >= 3:
                mid_cos = max(0.2, math.cos(math.radians((min_la + max_la) * 0.5)))
                pa = _poly_area_ha_local(pts, mid_cos)
                if 0.2 <= pa < 6.0:
                    small_ind_ha = pa

            for si in matched_idx:
                sid, sla, slo, scl = sub_info[si]
                bk = buckets[sid]

                if is_any_road or is_rail:
                    best_d2 = 1e18
                    hit_maj_1km = False
                    hit_aux_1km = False
                    for la, lo in road_pts_eval:
                        dx_m = (lo - slo) * 111320.0 * scl
                        dy_m = (la - sla) * 111320.0
                        d2 = dx_m * dx_m + dy_m * dy_m
                        if d2 < best_d2:
                            best_d2 = d2
                        if d2 <= 1000000.0:
                            if is_any_road:
                                bk["road_pts_1km"] += 1
                            if is_major_route:
                                hit_maj_1km = True
                            elif is_aux_route:
                                hit_aux_1km = True
                        # 外周リング(0.70km〜1.15km)を貫通する方位を厳格計測
                        if 490000.0 <= d2 <= 1322500.0 and (is_major_route or is_aux_route):
                            deg = (math.degrees(math.atan2(dy_m, dx_m)) + 360.0) % 360.0
                            b8 = 1 << int(deg // 45.0)
                            b4 = 1 << int(deg // 90.0)
                            bk["all_dir8_mask"] |= b8
                            bk["all_quad4_mask"] |= b4
                            if is_major_route:
                                bk["major_dir8_mask"] |= b8
                                bk["major_quad4_mask"] |= b4
                    if hit_maj_1km:
                        bk["major_road_ways"] += 1
                    elif hit_aux_1km:
                        bk["aux_road_ways"] += 1
                    d_km = math.sqrt(best_d2) / 1000.0
                    if is_fiber_road and d_km < bk["min_major_road_km"]:
                        bk["min_major_road_km"] = d_km
                    if is_rail and d_km < bk["min_rail_km"]:
                        bk["min_rail_km"] = d_km

                if is_life_road:
                    for mla, mlo, dla, dlo in life_segs:
                        dx_m = (mlo - slo) * 111320.0 * scl
                        dy_m = (mla - sla) * 111320.0
                        d2 = dx_m * dx_m + dy_m * dy_m
                        if d2 <= 1000000.0:
                            seg_m = math.hypot(dlo * 111320.0 * scl, dla * 111320.0)
                            bk["res_road_1km_m"] += seg_m
                            if d2 <= 250000.0:
                                bk["res_road_500m_m"] += seg_m

                if is_poly_lu:
                    if is_forest:
                        bk["forest_mask"] = _mark_grid_mask(bk["forest_mask"], sla, slo, scl, pts, min_la, max_la, min_lo, max_lo)
                    if is_ind_lu:
                        bk["ind_mask"] = _mark_grid_mask(bk["ind_mask"], sla, slo, scl, pts, min_la, max_la, min_lo, max_lo)
                        if small_ind_ha > 0.0:
                            c_la, c_lo = (min_la + max_la) * 0.5, (min_lo + max_lo) * 0.5
                            dx_m = (c_lo - slo) * 111320.0 * scl
                            dy_m = (c_la - sla) * 111320.0
                            if dx_m * dx_m + dy_m * dy_m <= 1000000.0:
                                bk["small_ind_ha"] += small_ind_ha
                    if is_comm_lu:
                        bk["comm_mask"] = _mark_grid_mask(bk["comm_mask"], sla, slo, scl, pts, min_la, max_la, min_lo, max_lo)
                    if is_res_lu:
                        bk["res_mask"] = _mark_grid_mask(bk["res_mask"], sla, slo, scl, pts, min_la, max_la, min_lo, max_lo)
                    if is_farm:
                        bk["farm_mask"] = _mark_grid_mask(bk["farm_mask"], sla, slo, scl, pts, min_la, max_la, min_lo, max_lo)

                if is_bldg:
                    la0, lo0 = pts[0]
                    dx_m = (lo0 - slo) * 111320.0 * scl
                    dy_m = (la0 - sla) * 111320.0
                    if dx_m * dx_m + dy_m * dy_m <= 1000000.0:
                        bk["total_bldg_cnt"] += 1
                        bl = bldg.lower()
                        if bl in IND_BLDG_TYPES:
                            bk["ind_bldg_cnt"] += 1
                        elif bl in RES_BLDG_TYPES:
                            bk["res_bldg_cnt"] += 1

    results = {}
    for sp in target_specs:
        sid = sp["id"]
        results[sid] = compute_m3_m4_from_bucket(
            buckets[sid], sp.get("pref", ""), sp.get("m2Status", "unmeasured"), sp.get("actualUtilPct")
        )
    print(f"[INFO] site_infra v6.0 評価完了: 確定座標 {len(results)}変電所の M3/M4 を算出しました")
    return results
# === END: scripts/site_infra.py ===
