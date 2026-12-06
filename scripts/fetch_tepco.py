#!/usr/bin/env python3
"""東京電力パワーグリッド 系統実データ自動取得・厳格評価司令塔 (v5.2 / M3･M4高精度化＋関東系統S確定検算版)"""
import csv
import json
import re
import sys
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from geo_coords import (
    HAS_OSMIUM, JST, OUT_DIR, PREF_META, haversine_km,
    infer_seismic_risk, load_gsi_approx_cache, load_or_build_osm_coords,
    load_or_build_pref_boundaries, load_substation_overrides, lookup_gsi_approx_coord,
    nfkc, normalize_equip_id, normalize_line_name, normalize_sub_name,
    pick_best_osm_coord_with_guardrail, pref_to_boundary_key, resolve_nearest_city, save_gsi_approx_cache,
)
from tepco_ingest import (
    BASE_URL, HAS_CFFI, aggregate_signed_hourly, fetch_tepco_links,
    ingest_forecast_bytes, load_actual_flow_zips, load_manual_overlays, smart_get,
)
from grid_scoring import apply_infra_bottleneck, compute_module_scores, run_hourly_2mw_simulation
from site_infra import evaluate_site_infra_batch

SCHEMA_VERSION = "1.5-phase1a-infra"
MODEL_VERSION = "v5.2_modular_infra"
RAW_DIR = Path("raw_csv")
OUT_JSON = OUT_DIR / "tepco_latest.json"
OUT_CSV = OUT_DIR / "tepco_latest.csv"


def resolve_upper(rec: dict, upper_equip_map: dict, flow_index: dict):
    pref, ueq = rec["pref"], rec["upper_eq"]
    upper_st = upper_meta = None
    pkey = ""
    resolved_names = []
    for seg in re.split(r"[,、\n/／]+", ueq or ""):
        sc = nfkc(seg).strip()
        if not sc or sc in ("-", "－", "―"):
            continue
        sid, lk, sk = normalize_equip_id(sc), normalize_line_name(sc), normalize_sub_name(sc)
        sm = (
            upper_equip_map.get(sid)
            or (upper_equip_map.get(lk) if len(lk) >= 2 and not lk.isdigit() else None)
            or (upper_equip_map.get(sk) if sk and not sk.isdigit() else None)
        )
        if sm and sm.get("name") and sm["name"] not in resolved_names:
            resolved_names.append(sm["name"])
        upper_meta = upper_meta or sm
        if sm and not upper_st:
            ul, us = normalize_line_name(sm["name"]), normalize_sub_name(sm["name"])
            upper_st = (
                flow_index["by_line"].get((pref, ul))
                or flow_index["by_line_any"].get(ul)
                or flow_index["by_sub"].get((pref, us))
                or flow_index["by_sub_any"].get(us)
            )
        if not upper_st and len(lk) >= 2 and not lk.isdigit() and not re.search(r"kV\d+$", lk, re.I):
            upper_st = flow_index["by_line"].get((pref, lk)) or flow_index["by_line_any"].get(lk)
        if not upper_st and sk and not sk.isdigit() and not re.search(r"kV\d+$", sk, re.I):
            upper_st = flow_index["by_sub"].get((pref, sk)) or flow_index["by_sub_any"].get(sk)
        if not pkey:
            pkey = f"eq:{sm['pref']}:{normalize_line_name(sm['name']) or sid}" if sm else (f"id:{sid}" if sid else "")
    if upper_st and upper_st.get("colLabel"):
        pkey = f"flow:{normalize_line_name(upper_st['colLabel']) or upper_st['colLabel']}"
    return upper_st, upper_meta, pkey, resolved_names


def build_primary_index(primary_raw: list, flow_index: dict, osm_coords: dict, boundaries: dict) -> dict:
    by_bp, seen = defaultdict(list), set()
    for p in primary_raw:
        nk, op = normalize_sub_name(p["name"]), float(p.get("opCapacity") or 0.0)
        if not nk or op <= 0:
            continue
        best, mp = None, p["pref"]
        for sp in ([p["pref"]] if p["pref"] in PREF_META else list(PREF_META.keys())):
            pt, _, _, _ = pick_best_osm_coord_with_guardrail(nk, sp, osm_coords, boundaries, raw_name=p["name"])
            if pt:
                best, mp = pt, sp
                break
        if not best:
            continue
        bp = pref_to_boundary_key(mp)
        if (bp, nk) in seen:
            continue
        seen.add((bp, nk))
        st = flow_index["by_sub"].get((mp, nk)) or flow_index["by_sub_any"].get(nk)
        util, exc = None, 0
        if st and st.get("p99ForwardMW") is not None:
            util = round(min(100.0, (st["p99ForwardMW"] / op) * 100.0), 1)
            if st.get("_hourly"):
                exc = sum(1 for v in st["_hourly"] if abs(v) <= op * 2.0 and max(0.0, v) + 2.0 > op)
        elif p.get("forecastFlow") is not None:
            util = round(min(100.0, (p["forecastFlow"] / op) * 100.0), 1)
        by_bp[bp].append({
            "name": p["name"] if p["name"].endswith(("変電所", "開閉所")) else f"{p['name']}変電所",
            "volt": p.get("volt", ""), "lat": float(best["lat"]), "lng": float(best["lng"]),
            "opCapacity": round(op, 1), "utilPct": util, "sim2mwExceedHours": exc,
        })
    print(f"[INFO] 一次変電所距離参照インデックス構築完了: {sum(len(v) for v in by_bp.values())}箇所")
    return dict(by_bp)


def build_records(dist_rows, upper_equip_map, flow_index, osm_coords, places, boundaries, overrides, gsi_cache, primary_idx, manual_overlays):
    unique, dedup, ugroups, up_pop = [], set(), defaultdict(lambda: {"count": 0, "op_sum": 0.0, "urban": 0, "hi": 0}), 0
    for rec in dist_rows:
        nk = normalize_sub_name(rec["raw_name"])
        if (rec["pref"], nk) in dedup:
            continue
        dedup.add((rec["pref"], nk))
        up_pop += bool(rec["upper_eq"])
        ust, umeta, pkey, rnames = resolve_upper(rec, upper_equip_map, flow_index)
        rec.update({"_nk": nk, "_ust": ust, "_umeta": umeta, "_pkey": pkey, "_rnames": rnames})
        unique.append(rec)
        if pkey:
            g = ugroups[pkey]
            g["count"] += 1
            g["op_sum"] += rec["op_cap"]
            m = PREF_META.get(rec["pref"], PREF_META["群馬県"])
            g["urban"] += bool(m["urban"] or m["trend"] == "growing")
            sd = flow_index["by_sub"].get((rec["pref"], nk)) or flow_index["by_sub_any"].get(nk)
            g["hi"] += bool(sd and rec["op_cap"] > 0 and (sd["p99ForwardMW"] / rec["op_cap"]) >= 0.80)

    print(f"[INFO] 上位設備解析: 上位記載あり={up_pop}/{len(unique)}件 / 兄弟グループ(2件+)={sum(1 for g in ugroups.values() if g['count'] >= 2)}組")
    items, stats, gsi_budget = [], defaultdict(int), [600]
    stats.update({"upper_eq_populated": up_pop, "multi_sibling_groups": sum(1 for g in ugroups.values() if g["count"] >= 2)})

    for rec in unique:
        pref, rname, nk = rec["pref"], rec["raw_name"], rec["_nk"]
        dname = rname if rname.endswith(("変電所", "局", "変")) else f"{rname}変電所"
        meta = PREF_META.get(pref, PREF_META["群馬県"])
        bank, op_cap, rated = rec["bank"], rec["op_cap"], (rec["rated"] if rec["rated"] > 0 else rec["op_cap"])
        av_s, av_u, curtail, ueq = rec["avail_self"], rec["avail_up"], rec["curtail"], rec["upper_eq"]
        ueq_names = ", ".join(rec["_rnames"])
        ueq_disp = f"{ueq_names} ({ueq})" if (ueq_names and ueq and ueq_names != ueq) else (ueq_names or ueq)

        ov_pt = overrides.get((pref, dname)) or overrides.get((pref, rname)) or overrides.get((pref, nk))
        if ov_pt:
            lat, lng, c_acc, c_src, c_note = ov_pt[0], ov_pt[1], "manual_override", "manual_override", "手動補正辞書確定"
            stats["coord_manual_override"] += 1; stats["osm_coords"] += 1
        else:
            bosm, gst, rej, mk = pick_best_osm_coord_with_guardrail(nk, pref, osm_coords, boundaries, raw_name=rname)
            stats["border_rejected_count"] += rej
            if bosm:
                lat, lng, c_acc, c_src = float(bosm["lat"]), float(bosm["lng"]), "exact_osm", "osm"
                mk_tag = "/括弧除去一致" if mk == "paren_base" else ("/表記揺れ" if mk == "alias" else "")
                c_note = f"OSM実在({bosm.get('geomType', 'osm')}/{gst}{mk_tag})"
                stats["coord_exact_osm"] += 1; stats["osm_coords"] += 1
            else:
                gpt = lookup_gsi_approx_coord(pref, nk, boundaries, gsi_cache, gsi_budget)
                if gpt:
                    lat, lng, c_acc, c_src, c_note = gpt[0], gpt[1], "approx_geocoded", "gsi_approx", f"地理院地名推定({gpt[2]})"
                    stats["coord_approx_geocoded"] += 1
                else:
                    h = abs(hash(pref + rname))
                    lat, lng = round(meta["center"][0] + ((h % 120) - 60) * 0.0012, 5), round(meta["center"][1] + (((h // 120) % 120) - 60) * 0.0014, 5)
                    c_acc, c_src, c_note = "unlocated", "unlocated", ("座標特定不可(越境除外含む)" if rej else "座標特定不可(OSM未登録)")
                    stats["coord_unlocated"] += 1

        ncity = resolve_nearest_city(lat, lng, pref, places) if c_acc != "unlocated" else "特定不可"
        unit_cap = round(rated / bank, 1)
        n1_firm = 0.0 if bank <= 1 else round(min(op_cap, unit_cap * (bank - 1) * 1.05), 1)
        dst = flow_index["by_sub"].get((pref, nk)) or flow_index["by_sub_any"].get(nk)
        ust, umeta, pkey = rec["_ust"], rec["_umeta"], rec["_pkey"]
        grp = ugroups.get(pkey) if pkey else None
        sib_cnt = grp["count"] if grp else 1
        sib_op = round(grp["op_sum"], 1) if grp else round(op_cap, 1)

        valid_dir, clean_agg, bc_ratio, out_cnt, out_max = False, None, 1.0, 0, 0.0
        s_pk = s_p99 = s_p95 = s_p50 = s_ev_max = s_ev_p99 = 0.0
        if dst and dst.get("_hourly") is not None:
            cov = dst.get("coveredBanks")
            scale = min(3.0, bank / max(1, cov)) if (cov and cov < bank) else 1.0
            bc_ratio = round(cov / bank, 2) if (cov and cov < bank) else 1.0
            plim = min(x for x in (op_cap * 2.0 if op_cap > 0 else 9999.0, rated * 1.5 if rated > 0 else 9999.0))
            clean_agg = aggregate_signed_hourly(dst["_months"], dst["_hours"], dst["_hourly"], scale=scale, phys_limit_mw=plim)
            if clean_agg:
                out_cnt, out_max = clean_agg["outlierCount"], clean_agg["outlierMaxAbsMW"]
                oratio = out_cnt / max(1, clean_agg["totalRawHours"])
                if out_cnt:
                    stats["outlier_affected_subs"] += 1; stats["outlier_total_hours_removed"] += out_cnt
                if oratio > 0.10:
                    stats["outlier_series_rejected"] += 1; clean_agg = None
                else:
                    s_pk, s_p99, s_p95, s_p50, s_ev_max, s_ev_p99 = clean_agg["peakForwardMW"], clean_agg["p99ForwardMW"], clean_agg["p95ForwardMW"], clean_agg["p50ForwardMW"], clean_agg["eveningPeakMW"], clean_agg["eveningP99MW"]
                    valid_dir = (op_cap * 0.08) <= s_p99 <= (op_cap * 1.15)

        up_util = up_alloc = None
        up_sim2 = 0
        if ust or (umeta and umeta.get("opCapacity", 0) > 0 and umeta.get("forecastFlow") is not None):
            uop = umeta["opCapacity"] if (umeta and umeta.get("opCapacity", 0) > 0) else 0.0
            uflow = ust["p99ForwardMW"] if ust else umeta["forecastFlow"]
            up_util = round(min(100.0, (uflow / uop) * 100.0), 1) if uop > 0 else 82.0
            if ust and uop > 0 and ust.get("_hourly"):
                up_sim2 = sum(1 for v in ust["_hourly"] if abs(v) <= uop * 2.0 and max(0.0, v) + 2.0 > uop)
            uraw = max(0.0, uop - uflow * 1.10) if uop > 0 else max(0.0, uflow * 0.18)
            cf = (1.0 if sib_cnt <= 1 else (0.85 if sib_cnt == 2 else (0.70 if sib_cnt <= 4 else 0.55))) * (1.0 - 0.15 * ((grp["urban"] / sib_cnt) if grp and sib_cnt >= 2 else 0.0)) * (0.85 if (grp and grp["hi"] >= 2) else 1.0)
            up_alloc = round(uraw * (op_cap / max(op_cap, sib_op)) * cf, 1)

        up_inf_dist, inf_sub = False, None
        if not ueq and up_util is None and c_acc != "unlocated":
            cands = primary_idx.get(pref_to_boundary_key(pref), [])
            near = min(((haversine_km(lat, lng, c["lat"], c["lng"]), c) for c in cands), key=lambda x: x[0], default=(99.0, None))
            if near[1] and near[0] <= 25.0:
                up_inf_dist, inf_sub = True, {**near[1], "distKm": round(near[0], 1)}
                stats["upper_inferred_by_dist_count"] += 1

        sim_res = run_hourly_2mw_simulation(clean_agg["cleanHourly"] if (valid_dir and clean_agg) else None, op_cap, n1_firm, bank, s_p99, s_pk)
        if valid_dir:
            stats["sim2mw_exceed_sub_count"] += bool((sim_res["sim2mw_normal_exceed_hours"] or 0) > 0)
            stats["sim2mw_chronic80_100h_count"] += bool((sim_res["sim2mw_over80_hours"] or 0) >= 100)
            stats["sim2mw_n1_exceed_sub_count"] += bool((sim_res["sim2mw_n1_exceed_hours"] or 0) > 0)

        a_pk = a_p99 = a_p95 = a_p50 = a_ev_m = a_ev_p99 = a_rev = a_util = m_fwd = m_rev = m_avg = s_sum = None
        prof, rev_h, stress, sf, mcol = "day_summer", False, 1.15, 1.12, ""
        if valid_dir and clean_agg:
            dconf, mcol = "direct_actual", dst["colLabel"] + (f" [異常値{out_cnt}h除外済]" if out_cnt else "")
            a_pk, a_p99, a_p95, a_p50, a_ev_m, a_ev_p99, a_rev = s_pk, s_p99, s_p95, s_p50, s_ev_max, s_ev_p99, clean_agg["peakReverseMW"]
            stress, m_fwd, m_rev, m_avg, s_sum, prof, rev_h = clean_agg["seasonalStress"], clean_agg["monthlyForwardMax"], clean_agg["monthlyReverseMax"], clean_agg["monthlyAvgMW"], clean_agg["seasonalSummary"], clean_agg["peakProfile"], clean_agg["reverseHeavy"]
            sf = round(1.10 + (0.04 if stress >= 1.25 else 0.0) + (0.05 if bc_ratio < 1.0 else 0.0), 2)
            a_util = round(min(100.0, (s_p99 / max(1.0, op_cap)) * 100.0), 1)
            mn = max(0.0, min(op_cap, op_cap - max(s_p99 * 1.04, s_ev_p99 * 1.05) * sf))
            est_m = round(min(mn, 2.0) if bank <= 1 else mn, 1)
            if up_alloc is not None and ((up_util or 0) >= 75.0 or up_alloc < est_m):
                est_m = round(min(est_m, min(1.5, up_alloc) if (up_util or 0) >= 85.0 else up_alloc), 1)
            elif sib_cnt >= 4:
                est_m = round(est_m * (0.85 if sib_cnt == 4 else 0.75), 1)
            stats["direct_actual"] += 1
        elif ust or (dst and not valid_dir):
            dconf, ref = "upper_actual", (ust or dst)
            mcol = ref["colLabel"]
            a_pk, a_p99, a_p95, a_p50, a_ev_m, a_ev_p99, a_rev = ref["peakForwardMW"], ref["p99ForwardMW"], ref["p95ForwardMW"], ref["p50ForwardMW"], ref["eveningPeakMW"], ref["eveningP99MW"], ref["peakReverseMW"]
            stress, m_fwd, m_rev, m_avg, s_sum, prof, rev_h = ref["seasonalStress"], ref["monthlyForwardMax"], ref["monthlyReverseMax"], ref["monthlyAvgMW"], ref["seasonalSummary"], ref["peakProfile"], ref["reverseHeavy"]
            est_u = max(0.75, min(0.97, ((up_util / 100.0) if up_util is not None else 0.82) + 0.12))
            est_m = min(max(0.0, op_cap * (1.0 - est_u)), op_cap * 0.25, 6.0)
            est_m = min(est_m, 1.5) if bank <= 1 else est_m
            est_m = min(est_m, up_alloc) if up_alloc is not None else (est_m * (0.85 if sib_cnt <= 4 else 0.70) if sib_cnt >= 3 else est_m)
            est_m = round(max(0.0, min(op_cap, est_m)), 1)
            stats["upper_actual"] += 1
        else:
            dconf, sf = "csv_only", 1.15
            if rec["fc_flow"] is not None and op_cap > 0:
                est_m = min(max(0.0, op_cap - rec["fc_flow"] * 1.15), op_cap * 0.20, 4.0)
            else:
                gr = av_s / max(1.0, op_cap)
                disc = min(0.10, (0.04 if gr <= 0.10 and not meta["urban"] else 0.0) + (0.03 if "有" in curtail and not meta["urban"] else 0.0) + (0.03 if meta["trend"] == "declining" else 0.0))
                pen = (0.10 if meta["trend"] == "growing" else 0.0) + (0.08 if meta["bess"] == "multiple" else (0.03 if meta["bess"] == "one" else 0.0))
                est_m = min(max(0.0, op_cap * (1.0 - min(0.95, max(0.70, (0.86 if meta["urban"] else 0.80) - disc + pen)))), op_cap * 0.18, 3.5)
            est_m = min(est_m, 1.0) if bank <= 1 else est_m
            est_m = min(est_m, up_alloc) if up_alloc is not None else (est_m * (0.85 if sib_cnt <= 4 else 0.70) if sib_cnt >= 3 else est_m)
            est_m = round(max(0.0, min(op_cap, est_m)), 1)
            stats["csv_only"] += 1

        n1_m = 0.0 if bank <= 1 else round(max(0.0, min(est_m, n1_firm - (max(s_p99, s_ev_p99) * 1.05 if valid_dir else (op_cap - est_m)))), 1)
        up_st = ("tight" if (up_util >= 80.0 or (up_alloc is not None and up_alloc < 2.0)) else ("ample" if (up_util <= 65.0 and sib_cnt <= 3 and (up_alloc is None or up_alloc >= 4.0)) else "moderate")) if up_util is not None else (("tight" if a_util >= 85.0 else ("ample" if a_util <= 65.0 and sib_cnt <= 3 else "moderate")) if a_util is not None else ("tight" if pref == "東京都（23区）" else "moderate"))
        man_ov = manual_overlays.get((pref, nk)) or manual_overlays.get((pref_to_boundary_key(pref), nk))
        stats["manual_overlay_applied_count"] += bool(man_ov)
        wz = man_ov["welcomeZoneStatus"] if (man_ov and man_ov.get("welcomeZoneStatus") in ("early", "conditional", "tight")) else ("early" if (dconf == "direct_actual" and bc_ratio >= 0.9 and est_m >= 4.0 and n1_m >= 1.5 and (sim_res["sim2mw_normal_exceed_hours"] or 0) == 0 and (sim_res["sim2mw_over80_hours"] or 0) < 100 and up_st != "tight" and sib_cnt <= 4) else ("tight" if (up_st == "tight" or est_m < 2.0 or bank <= 1 or (sim_res["sim2mw_normal_exceed_hours"] or 0) >= 5 or sib_cnt >= 30) else "conditional"))
        stats[f"{wz}_count"] += 1

        mres = compute_module_scores(
            bank=bank, op_cap=op_cap, unit_bank_cap=unit_cap, n1_firm_cap=n1_firm, n1_margin=n1_m,
            est_fwd_margin=est_m, upper_status=up_st, upper_actual_util_pct=up_util, upper_sim2_exceed_hours=up_sim2,
            upper_inferred_by_distance=up_inf_dist, inferred_upper_util_pct=inf_sub["utilPct"] if inf_sub else None,
            sibling_count=sib_cnt, upper_allocated_margin=up_alloc, data_conf=dconf, bank_coverage_ratio=bc_ratio,
            scaled_p99_fwd=s_p99, scaled_evening_max=s_ev_max, scaled_evening_p99=s_ev_p99, scaled_p50_fwd=s_p50,
            actual_peak_rev=a_rev, seasonal_stress=stress, avail_self=av_s, curtail=curtail, sim_res=sim_res, manual_overlay=man_ov,
        )
        stats[f"m2_{mres['m2Status']}"] += 1
        stats["m2_capped_35_count"] += bool(mres["m2Capped35"])
        stats["spike_suspected_count"] += bool(mres["spikeSuspected"])
        seismic = infer_seismic_risk(pref, f"{dname} {ueq}")

        items.append({
            "id": f"tepco-{pref}-{nk}-{rec['row_i']}", "name": dname, "pref": pref, "area": "東京",
            "osmRegion": "chubu" if pref in ("山梨県", "静岡県") else "kanto",
            "address": f"{pref} {ncity}（座標:{c_acc} / {c_note}）", "nearestCity": ncity,
            "lat": lat, "lng": lng, "coordAccuracy": c_acc, "coordSource": c_src, "coordNote": c_note,
            "seismicRisk": seismic, "welcomeZone": wz, "bankCount": bank, "ratedCapacity": round(rated, 1),
            "opCapacity": round(op_cap, 1), "unitBankCapMW": unit_cap, "n1FirmCapMW": n1_firm, "n1MarginMW": n1_m,
            "n1Status": "none" if bank <= 1 else ("strong" if bank >= 3 else "standard"),
            "genAvailable": round(av_s, 1), "genAvailableUpper": round(av_u, 1), "curtailmentRisk": curtail,
            "upperEquip": ueq, "upperEquipNames": ueq_names, "upperEquipDisplay": ueq_disp,
            "upperInferredByDistance": up_inf_dist, "inferredUpperSub": inf_sub,
            "upperSim2mwExceedHours": up_sim2, "manualOverlay": man_ov, "dataConfidence": dconf, "matchedFlowCol": mcol,
            "outlierRemovedCount": out_cnt, "outlierMaxAbsMW": out_max if out_cnt else None,
            "actualPeakForwardMW": a_pk, "actualP99ForwardMW": a_p99, "actualP95ForwardMW": a_p95, "actualP50ForwardMW": a_p50,
            "actualEveningPeakMW": a_ev_p99, "actualEveningMaxMW": a_ev_m, "actualPeakReverseMW": a_rev,
            "actualUtilPct": a_util, "upperActualUtilPct": up_util, "seasonalStressRatio": stress, "safetyFactorUsed": sf,
            "bankCoverageRatio": bc_ratio, "upperSiblingCount": sib_cnt, "upperSiblingOpCapMW": sib_op,
            "upperAllocatedMarginMW": up_alloc, "estForwardMarginMW": est_m,
            **{k: sim_res[k] for k in sim_res if k != "simHours"},
            "monthlyForwardMax": m_fwd, "monthlyReverseMax": m_rev, "monthlyAvgMW": m_avg, "seasonalSummary": s_sum,
            "upperGridStatus": up_st, "feederSpace": "open" if bank >= 3 else ("check" if bank == 2 else "tight"),
            "bessCompetition": ("multiple" if man_ov and man_ov["competingBessCount"] >= 2 else ("one" if man_ov and man_ov["competingBessCount"] == 1 else meta["bess"])),
            "closureSignal": "no", "pvCongestion": "urban" if meta["urban"] else ("high" if (rev_h or av_s <= 3.0 or av_u == 0 or "有" in curtail) else "standard"),
            "demandTrend": meta["trend"], "peakProfile": prof, "roadDistance": 1.5, "lineRouteType": meta["route"],
            "hvReinforcementNeed": "minor", "zoning": "industrial", "hazardFiber": "good" if seismic == "very_safe" else "check",
            "pvPotential": meta["pvPot"], "modelVersion": MODEL_VERSION, **mres,
            "officialMemo": f"【{dconf} {MODEL_VERSION}】実質ピーク:{a_p99}MW / +2MW超過:{sim_res['sim2mw_normal_exceed_hours']}h / 厳格空き:{est_m}MW / 発電空:{av_s}MW / 上位:{ueq_disp or '-'}",
            "diffStatus": "unchanged", "diffDetail": "",
        })

    # === 新M3(通信・道路冗長) / 新M4(工業・平地適性) 一括算出（確定座標のみ） ===
    infra_targets = [
        {
            "id": it["id"], "lat": it["lat"], "lng": it["lng"], "pref": it["pref"],
            "osmRegion": it["osmRegion"], "m2Status": it["m2Status"], "actualUtilPct": it["actualUtilPct"],
        }
        for it in items if it["coordAccuracy"] in ("exact_osm", "manual_override")
    ]
    infra_map = evaluate_site_infra_batch(infra_targets)
    infra_eval_cnt = demoted_from_s = verified_s = unverified_grid_s = 0
    for it in items:
        res = infra_map.get(it["id"])
        if res:
            apply_infra_bottleneck(it, res)
            infra_eval_cnt += 1
            if it["gridBottleneckIndex"] >= 80 and it["bottleneckIndex"] < 80:
                demoted_from_s += 1
            if it["bottleneckIndex"] >= 80:
                verified_s += 1
        else:
            if it["gridBottleneckIndex"] >= 80:
                unverified_grid_s += 1
    stats["infra_evaluated_count"] = infra_eval_cnt
    stats["infra_demoted_from_s_count"] = demoted_from_s
    stats["verified_s_count"] = verified_s
    stats["unverified_grid_s_count"] = unverified_grid_s

    return items, dict(stats)


def apply_diff(new_items: list, old_items: list) -> dict:
    old_map = {(x.get("pref"), normalize_sub_name(x.get("name", ""))): x for x in old_items}
    s = {"added": 0, "improved": 0, "tightened": 0, "unchanged": 0}
    for it in new_items:
        old = old_map.get((it["pref"], normalize_sub_name(it["name"])))
        if not old:
            it["diffStatus"], it["diffDetail"] = "new", "新規追加"; s["added"] += 1
        else:
            d_s, d_o = round(it["genAvailable"] - float(old.get("genAvailable", 0)), 1), round(it["opCapacity"] - float(old.get("opCapacity", 0)), 1)
            if d_o > 0 or d_s > 0:
                it["diffStatus"], it["diffDetail"] = "improved", f"容量/空き増(運用{d_o:+.1f},空{d_s:+.1f})"; s["improved"] += 1
            elif d_o < 0 or d_s < 0:
                it["diffStatus"], it["diffDetail"] = "changed", f"変動(運用{d_o:+.1f},空{d_s:+.1f})"; s["tightened"] += 1
            else:
                s["unchanged"] += 1
    return s


def main():
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    now = datetime.now(JST)
    print(f"[INFO] 東電PG自動取得開始 {MODEL_VERSION} (osmium={HAS_OSMIUM}, curl_cffi={HAS_CFFI}): {BASE_URL}")

    osm_coords, places, pbf_polys, pbf_stats = load_or_build_osm_coords()
    boundaries = load_or_build_pref_boundaries(pbf_polys)
    overrides, overlays, gsi_cache = load_substation_overrides(), load_manual_overlays(), load_gsi_approx_cache()
    links = fetch_tepco_links()
    print(f"[INFO] リンク検出 -> 都県CSV:{len(links['forecast_pref'])} / 基幹:{len(links['forecast_trunk'])} / 潮流実績ZIP:{len(links['actual_zips'])}")

    upper_map, primary_raw, dist_rows = {}, [], []
    for is_tr, lst in ((True, links["forecast_trunk"]), (False, links["forecast_pref"])):
        for it in lst:
            try:
                ingest_forecast_bytes(smart_get(it["url"], timeout=60).content, it["label"], ".zip" in it["url"].lower(), is_tr, upper_map, primary_raw, dist_rows)
                time.sleep(0.15)
            except Exception as e:
                print(f"  [WARN] CSVスキップ ({it['label']}): {e}")
    if RAW_DIR.exists():
        for p in sorted(RAW_DIR.glob("*")):
            if p.suffix.lower() in (".zip", ".csv"):
                ingest_forecast_bytes(p.read_bytes(), p.name, p.suffix.lower() == ".zip", False, upper_map, primary_raw, dist_rows)
    if not dist_rows:
        raise RuntimeError("配電用変電所の抽出件数が0件でした。")

    flow_idx = load_actual_flow_zips(links["actual_zips"])
    primary_idx = build_primary_index(primary_raw, flow_idx, osm_coords, boundaries)
    items, stats = build_records(dist_rows, upper_map, flow_idx, osm_coords, places, boundaries, overrides, gsi_cache, primary_idx, overlays)
    save_gsi_approx_cache(gsi_cache)

    old_items = json.loads(OUT_JSON.read_text(encoding="utf-8")).get("substations", []) if OUT_JSON.exists() else []
    diff = apply_diff(items, old_items)
    OUT_JSON.write_text(json.dumps({
        "schemaVersion": SCHEMA_VERSION, "snapshotDate": now.strftime("%Y-%m-%d"), "updatedAt": now.strftime("%Y-%m-%d %H:%M JST"),
        "sourceUrl": BASE_URL, "area": "東京電力パワーグリッド", "modelVersion": MODEL_VERSION, "totalCount": len(items),
        "pbfStats": pbf_stats, "actualFlowStats": stats, "actualFlowMeta": flow_idx["meta"], "diffSummary": diff, "substations": items,
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    with OUT_CSV.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow([
            "都県", "変電所名", "連系判定", "総合BN(M1-4)", "系統BN(M1-2)", "BN要因", "M1", "M2", "M3通信道路", "M4工業平地",
            "M2状態", "立地評価済", "光幹線km", "外周主要方位/8", "外周全公道方位/8", "平地開発度", "森林率%", "工業面積ha", "工業建物数", "眠れる容量",
            "+2MW超過h", "+2MW_80%超h", "+2MW最小残MW", "異常値除外h", "バンク数", "運用MW", "実質ピークMW",
            "厳格空きMW", "発電空MW", "上位兄弟数", "上位設備", "緯度", "経度", "座標確度",
        ])
        for x in items:
            im = x.get("infraMetrics") or {}
            w.writerow([
                x["pref"], x["name"], x["welcomeZone"], x["bottleneckIndex"], x["gridBottleneckIndex"], x["bottleneckReason"],
                x["modules"]["m1"], x["modules"]["m2"], x["modules"]["m3"] if x["modules"]["m3"] is not None else "",
                x["modules"]["m4"] if x["modules"]["m4"] is not None else "",
                x["m2Status"], "YES" if x["infraEvaluated"] else "NO",
                im.get("nearestFiberBackboneKm", ""), im.get("majorRoadDirections8", ""), im.get("allRoadDirections8", ""),
                im.get("flatDevIndex", ""), im.get("forestRatioPct", ""), im.get("industrialAreaHa", ""),
                im.get("industrialBldgCount", ""), "YES" if im.get("sleepingCapacitySignal") else "NO",
                x["sim2mw_normal_exceed_hours"], x["sim2mw_over80_hours"], x["sim2mw_min_margin_mw"], x["outlierRemovedCount"],
                x["bankCount"], x["opCapacity"], x["actualP99ForwardMW"], x["estForwardMarginMW"], x["genAvailable"],
                x["upperSiblingCount"], x["upperEquipDisplay"], x["lat"], x["lng"], x["coordAccuracy"],
            ])

    # === 検算用コンソールログ ===
    eval_items = [x for x in items if x["infraEvaluated"]]
    ne_ev = max(1, len(eval_items))
    gs_total = sum(x["gridBottleneckIndex"] >= 80 for x in items)
    vs_90 = sum(x["bottleneckIndex"] >= 90 for x in eval_items)
    vs_80 = sum(80 <= x["bottleneckIndex"] < 90 for x in eval_items)
    vs_70 = sum(70 <= x["bottleneckIndex"] < 80 for x in eval_items)
    vs_60 = sum(60 <= x["bottleneckIndex"] < 70 for x in eval_items)
    ver_s = vs_90 + vs_80

    print("=" * 92)
    print(f"[SUMMARY] 実測={stats['direct_actual']} / 上位={stats['upper_actual']} / CSVのみ={stats['csv_only']} | M3/M4立地審査済(確定座標)={len(eval_items)}件 (うちmanual_override={stats['coord_manual_override']}件)")
    print(
        f"[SUMMARY] Sランク内訳 (純粋系統S計={gs_total}件): "
        f"★立地審査済S(確定座標・M1〜M4すべて80+)={ver_s}件 / "
        f"立地降格(系統S→M3/M4で80未満)={stats['infra_demoted_from_s_count']}件 / "
        f"系統S・座標確定待ち(M3/M4未審査)={stats['unverified_grid_s_count']}件"
    )
    print(
        f"[SUMMARY] 立地審査済(確定座標{len(eval_items)}件) 総合BN分布: "
        f"90+={vs_90} / 80-89={vs_80} [審査済S={ver_s}({ver_s/ne_ev*100:.1f}%)] / "
        f"70-79={vs_70} / 60-69={vs_60} / <60={len(eval_items)-ver_s-vs_70-vs_60}"
    )

    print("[VERIFY] 今回手動確定(manual_override) 関東系統Sランク3件の検算:")
    for tp, tn in (("群馬県", "荒砥変電所"), ("埼玉県", "千本桜変電所"), ("東京都（多摩）", "若葉町変電所")):
        for it in [x for x in items if x["pref"] == tp and normalize_sub_name(x["name"]) == normalize_sub_name(tn)]:
            im = it.get("infraMetrics") or {}
            slp = " [眠れる容量★]" if im.get("sleepingCapacitySignal") else ""
            print(
                f"  [OVERRIDE] {it['pref']} {it['name']} (coordAccuracy={it['coordAccuracy']}, lat={it['lat']}, lng={it['lng']}): "
                f"M1:{it['modules']['m1']}/M2:{it['modules']['m2']}/M3:{it['modules']['m3']}/M4:{it['modules']['m4']} | "
                f"系統BN:{it['gridBottleneckIndex']} -> 総合BN:{it['bottleneckIndex']} | "
                f"光:{im.get('nearestFiberBackboneKm','-')}km / 方位(主{im.get('majorRoadDirections8','-')}/全{im.get('allRoadDirections8','-')}) / "
                f"森:{im.get('forestRatioPct','-')}% / 開発度:{im.get('flatDevIndex','-')} / "
                f"工業:{im.get('industrialAreaHa','-')}ha･{im.get('industrialBldgCount','-')}棟{slp}"
            )

    top15 = sorted(eval_items, key=lambda x: (-x["bottleneckIndex"], -x["gridBottleneckIndex"], -x["potentialIndex"]))[:15]
    print("[VERIFY] 新 総合bottleneckIndex (M1〜M4・確定座標のみ) 上位15変電所:")
    for i, it in enumerate(top15, 1):
        im = it["infraMetrics"] or {}
        slp = " [眠れる容量★]" if im.get("sleepingCapacitySignal") else ""
        print(
            f"  #{i:02d} {it['name']} ({it['pref']}) {it['bankCount']}B×{it['unitBankCapMW']}MW | "
            f"M1:{it['modules']['m1']}/M2:{it['modules']['m2']}/M3:{it['modules']['m3']}/M4:{it['modules']['m4']} -> 総合BN:{it['bottleneckIndex']} (系統:{it['gridBottleneckIndex']}) | "
            f"光:{im.get('nearestFiberBackboneKm','-')}km / 方位(主{im.get('majorRoadDirections8','-')}/全{im.get('allRoadDirections8','-')}) / 森:{im.get('forestRatioPct','-')}% / 工業:{im.get('industrialAreaHa','-')}ha･{im.get('industrialBldgCount','-')}棟{slp}"
        )

    demoted = sorted(
        [x for x in eval_items if x["gridBottleneckIndex"] >= 80 and x["bottleneckIndex"] < 80],
        key=lambda x: (x["bottleneckIndex"] - x["gridBottleneckIndex"], -x["gridBottleneckIndex"]),
    )[:10]
    print(f"[VERIFY] 系統S(80+)だったがM3/M4(山間部・一本道等)でSから落とされた変電所 ({len(demoted)}件表示):")
    for it in demoted:
        im = it["infraMetrics"] or {}
        print(
            f"  - {it['name']} ({it['pref']}): 系統BN:{it['gridBottleneckIndex']} -> 総合BN:{it['bottleneckIndex']} "
            f"[M1:{it['modules']['m1']}/M2:{it['modules']['m2']}/M3:{it['modules']['m3']}/M4:{it['modules']['m4']}] "
            f"| 方位(主{im.get('majorRoadDirections8','-')}/全{im.get('allRoadDirections8','-')}) / 森:{im.get('forestRatioPct','-')}% / 開発度:{im.get('flatDevIndex','-')} | {it['bottleneckReason']}"
        )

    print("[VERIFY] 平地系 vs 山間部 ＋ 括弧除去マッチ ピンポイント検算:")
    for tp, tn in (
        ("群馬県", "赤城変電所"), ("栃木県", "上川井変電所"), ("栃木県", "豊原変電所"), ("埼玉県", "美九里変電所"),
        ("栃木県", "葉鹿変電所"), ("群馬県", "世良田変電所"), ("埼玉県", "吾野変電所"), ("群馬県", "下仁田変電所"),
        ("静岡県", "新富士(局配)変電所"),
    ):
        for it in [x for x in items if x["pref"] == tp and normalize_sub_name(x["name"]) == normalize_sub_name(tn)]:
            im = it.get("infraMetrics") or {}
            slp = " [眠れる容量★]" if im.get("sleepingCapacitySignal") else ""
            print(
                f"  [PINPOINT] {it['pref']} {it['name']} ({it['coordAccuracy']}): "
                f"M1:{it['modules']['m1']}/M2:{it['modules']['m2']}/M3:{it['modules']['m3']}/M4:{it['modules']['m4']} | "
                f"系統:{it['gridBottleneckIndex']} -> 総合:{it['bottleneckIndex']} | "
                f"光:{im.get('nearestFiberBackboneKm','-')}km / 方位(主{im.get('majorRoadDirections8','-')}/全{im.get('allRoadDirections8','-')}) / 森:{im.get('forestRatioPct','-')}% / 開発度:{im.get('flatDevIndex','-')} / 工業:{im.get('industrialAreaHa','-')}ha･{im.get('industrialBldgCount','-')}棟{slp}"
            )

    unloc_s = sorted(
        [x for x in items if x["gridBottleneckIndex"] >= 80 and x["coordAccuracy"] not in ("exact_osm", "manual_override")],
        key=lambda x: (-x["gridBottleneckIndex"], -x["estForwardMarginMW"]),
    )
    print(f"[VERIFY] 系統S(gridBN>=80) 座標確定待ち = {len(unloc_s)}件 (data/substation_coord_overrides.json コピペ用ひな形):")
    if not unloc_s:
        print("  なし（系統Sすべて座標確定済！）")
    else:
        tpl = {}
        for it in unloc_s:
            tpl[f"{it['pref']}:{it['name']}"] = {
                "lat": None,
                "lng": None,
                "note": f"系統S(系統BN:{it['gridBottleneckIndex']}, 厳格空き:{it['estForwardMarginMW']}MW, 発電空:{it['genAvailable']}MW, 現行:{it['coordAccuracy']})",
            }
        print(json.dumps(tpl, ensure_ascii=False, indent=2))

    unloc_a = sorted(
        [x for x in items if 70 <= x["gridBottleneckIndex"] < 80 and x["coordAccuracy"] not in ("exact_osm", "manual_override")],
        key=lambda x: (-x["gridBottleneckIndex"], -x["estForwardMarginMW"]),
    )
    a_top10_str = ", ".join(f"{x['name']}({x['pref']}:{x['gridBottleneckIndex']})" for x in unloc_a[:10])
    print(f"[VERIFY] 系統A(70-79) 座標未確定: {len(unloc_a)}件 | 上位10件: {a_top10_str or 'なし'}")
    print("=" * 92)
    print(f"[DONE] 合計 {len(items)} 変電所を保存しました (差分: {diff})")


if __name__ == "__main__":
    main()
