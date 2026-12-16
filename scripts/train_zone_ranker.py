#!/usr/bin/env python3
"""
GridScout 6.6kV - Phase 3-B 継続的学習パイプライン (v3.8: 座標検証＋2段階ML選抜)

2つの学習ループを提供:
1) 学習ループ①（座標照合済 7枚 Few-shot 自動強化）
   - data/zone_feedback.json のオーナー評価から、座標一致確認済の代表サンプル（◎有望2枚＋誤判定しやすい×ノイズ5枚）を抽出し、
     高解像度衛星アップ画像とともに data/vision_fewshot/manifest.json を自動更新。
2) 学習ループ②（2段階 ロジスティック回帰MLモデル訓練 + GroupKFold 交差検証）
   - Stage-1 (preModel): Vision AI呼び出し前の全GIS候補（300〜400件）から上位枠を機械学習で事前選抜。
   - Stage-2 (postModel): GIS特徴量 × Vision AI判定結果を統合して最終ランキング確率を算出。
   - 旧Z01..Z40順位ズレによる誤紐付けを完全に防止（必ず実座標距離<=38mで照合し、不一致時は保存済snapshotを使用）。
"""
import argparse
import io
import json
import math
import sys
from collections import Counter
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))

try:
    from sklearn.linear_model import LogisticRegression
    from sklearn.metrics import roc_auc_score
    from sklearn.model_selection import GroupKFold, StratifiedKFold
    from sklearn.preprocessing import StandardScaler
    HAS_SKLEARN = True
except Exception:
    HAS_SKLEARN = False

try:
    from PIL import Image
    HAS_PIL = True
except Exception:
    HAS_PIL = False

try:
    from vision_zone_screen import build_candidate_closeup_jpeg
    HAS_VISION_CROP = True
except Exception:
    HAS_VISION_CROP = False

JST = timezone(timedelta(hours=9))
DATA_DIR = Path("data")
FEEDBACK_FILE = DATA_DIR / "zone_feedback.json"
LAND_ZONES_DIR = DATA_DIR / "land_zones"
FEWSHOT_DIR = DATA_DIR / "vision_fewshot"
FEWSHOT_MANIFEST = FEWSHOT_DIR / "manifest.json"
MODEL_OUT = DATA_DIR / "zone_ranker_model.json"
REPORT_OUT = DATA_DIR / "zone_ml_report.json"

OWNER_LABEL_TO_VISION: Dict[str, str] = {
    "good": "UNUSED_LAND",
    "hold": "UNUSED_LAND",
    "ng_solar": "SOLAR_PLANT",
    "ng_parking": "ACTIVE_PARKING",
    "ng_factory_yard": "FACTORY_YARD",
    "ng_active_farm": "ACTIVE_FARM",
    "ng_forest_slope": "DENSE_FOREST",
    "ng_existing_bldg": "EXISTING_BUILDING",
    "ng_road_access": "UNUSED_LAND",
}

OWNER_LABEL_JA: Dict[str, str] = {
    "good": "◎有望(即検討)",
    "hold": "○保留",
    "ng_solar": "×太陽光",
    "ng_parking": "×駐車場",
    "ng_factory_yard": "×工場ヤード",
    "ng_active_farm": "×現役農地",
    "ng_forest_slope": "×森林/斜面",
    "ng_existing_bldg": "×民家の庭/公園広場/既存施設",
    "ng_road_access": "×接道不可/袋地",
}

NOISE_OWNER_LABELS = {"ng_solar", "ng_parking", "ng_factory_yard", "ng_existing_bldg", "ng_active_farm"}

PRE_FEATURE_NAMES = [
    "is_non_agri",
    "over_4500_tsubo",
    "max_diam_m",
    "rect_ratio",
    "fp_road_dist_m",
    "direct_road_front",
    "slope_p90_deg",
    "elev_diff_m",
    "bldg_50m",
    "nearest_large_bldg_m",
    "grass_ndvi_band",
    "low_ndvi_paved",
    "forest_soft_pct",
    "farm_pct",
    "is_std_road",
]

FEATURE_NAMES = PRE_FEATURE_NAMES + [
    "vision_unused",
    "vision_noise",
    "vision_farm",
]


def _haversine_m(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lng2 - lng1)
    return 2.0 * r * math.asin(math.sqrt(math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2))


def extract_pre_feature_vector(props: Dict[str, Any]) -> List[float]:
    area = max(500.0, float(props.get("areaM2") or 2200.0))
    over_huge = 1.0 if area >= 15000.0 else 0.0
    diam = min(80.0, float(props.get("maxInscribedDiamM") or 42.0))
    rect = float(props.get("rectRatio") or 0.68)
    fp_rd = float(props.get("footprintRoadDistM") if props.get("footprintRoadDistM") is not None else 15.0)
    direct_front = 1.0 if fp_rd <= 24.0 else 0.0
    slope_med = float(props.get("slopeMedianDeg") if props.get("slopeMedianDeg") is not None else 2.0)
    slope_p90 = float(props.get("slopeP90Deg") if props.get("slopeP90Deg") is not None else (slope_med * 2.0))
    elev = float(props.get("elevDiffM") if props.get("elevDiffM") is not None else 1.5)
    bldg50 = min(12.0, float(props.get("bldgCount50m") or 0.0))
    lb_dist = min(250.0, float(props.get("nearestLargeBldgDistM") if props.get("nearestLargeBldgDistM") is not None else 180.0))
    ndvi = float(props.get("winterNdviMedian") if props.get("winterNdviMedian") is not None else 0.33)
    grass_band = 1.0 if 0.24 <= ndvi <= 0.48 else 0.0
    low_paved = 1.0 if ndvi < 0.22 else 0.0
    forest_pct = float(props.get("forestOsmPct") or 0.0) / 100.0
    farm_pct = float(props.get("farmOsmPct") or 0.0) / 100.0
    is_std = 1.0 if str(props.get("roadAccess") or "standard") == "standard" else 0.0
    is_non_agri = 1.0 if str(props.get("agriClass") or "") == "non_agri" else 0.0

    return [
        is_non_agri, over_huge, diam, rect,
        fp_rd, direct_front, slope_p90, elev,
        bldg50, lb_dist, grass_band, low_paved,
        forest_pct, farm_pct, is_std,
    ]


def extract_feature_vector(props: Dict[str, Any]) -> List[float]:
    base = extract_pre_feature_vector(props)
    v = props.get("visionAI") or {}
    vlbl = str(v.get("label") or props.get("visionLabel") or "AI_UNKNOWN")
    v_unused = 1.0 if vlbl == "UNUSED_LAND" else 0.0
    v_noise = 1.0 if vlbl in ("SOLAR_PLANT", "ACTIVE_PARKING", "FACTORY_YARD", "DENSE_FOREST", "EXISTING_BUILDING") else 0.0
    v_farm = 1.0 if vlbl == "ACTIVE_FARM" else 0.0
    return base + [v_unused, v_noise, v_farm]


def _load_all_zone_lookup() -> Dict[str, List[Dict[str, Any]]]:
    """subId ごとの GeoJSON フィーチャ一覧辞書（必ず実座標距離で照合する）"""
    by_sub: Dict[str, List[Dict[str, Any]]] = {}
    if not LAND_ZONES_DIR.exists():
        return by_sub
    for gp in sorted(LAND_ZONES_DIR.glob("*.geojson")):
        try:
            gj = json.loads(gp.read_text(encoding="utf-8"))
        except Exception:
            continue
        feats = gj.get("features") or []
        fp_by_zid = {
            (f.get("properties") or {}).get("zoneId"): (f.get("geometry") or {}).get("coordinates") or []
            for f in feats
            if (f.get("properties") or {}).get("featureType") == "dc_footprint"
        }
        for f in feats:
            p = f.get("properties") or {}
            if p.get("featureType") != "land_zone":
                continue
            sid = str(p.get("subId") or gp.stem)
            zid = p.get("zoneId") or ""
            if p.get("centerLat") is None or p.get("centerLng") is None:
                continue
            by_sub.setdefault(sid, []).append({
                "props": p,
                "zoneRings": (f.get("geometry") or {}).get("coordinates") or [],
                "fpRings": fp_by_zid.get(zid, []),
            })
    return by_sub


def _load_feedback_records(fb_path: Path) -> List[Dict[str, Any]]:
    if not fb_path.exists():
        return []
    try:
        raw = json.loads(fb_path.read_text(encoding="utf-8"))
        recs = raw.get("records") if isinstance(raw, dict) else raw
        return [r for r in recs if isinstance(r, dict) and r.get("ownerLabel")] if isinstance(recs, list) else []
    except Exception:
        return []


def _make_pin_box_rings(lat: float, lng: float, half_m_lat: float, half_m_lng: float) -> List[List[List[float]]]:
    dlat = half_m_lat / 111320.0
    dlng = half_m_lng / max(10000.0, 111320.0 * math.cos(math.radians(lat)))
    ring = [
        [round(lng - dlng, 6), round(lat - dlat, 6)],
        [round(lng + dlng, 6), round(lat - dlat, 6)],
        [round(lng + dlng, 6), round(lat + dlat, 6)],
        [round(lng - dlng, 6), round(lat + dlat, 6)],
        [round(lng - dlng, 6), round(lat - dlat, 6)],
    ]
    return [ring]


def _resolve_zone_obj(r: Dict[str, Any], zone_lookup: Dict[str, List[Dict[str, Any]]]) -> Optional[Dict[str, Any]]:
    """実座標距離 <= 38m のポリゴンのみを解決（過去のZ番号ズレによる誤紐付けを厳格防止）"""
    if r.get("source") == "owner_map_pin":
        return None
    snap = r.get("snapshot") or {}
    sid = str(r.get("subId") or snap.get("subId") or "")
    lat = r.get("centerLat") if r.get("centerLat") is not None else snap.get("centerLat")
    lng = r.get("centerLng") if r.get("centerLng") is not None else snap.get("centerLng")
    if not sid or lat is None or lng is None:
        return None
    la, ln = float(lat), float(lng)
    best_item = None
    best_d = 38.0
    for item in zone_lookup.get(sid, []):
        ip = item["props"]
        d = _haversine_m(la, ln, float(ip["centerLat"]), float(ip["centerLng"]))
        if d <= best_d:
            best_d = d
            best_item = item
    return best_item


def build_fewshot_manifest(records: List[Dict[str, Any]], zone_lookup: Dict[str, List[Dict[str, Any]]], fetch_images: bool = False) -> Dict[str, Any]:
    """学習ループ①: 座標検証済オーナー評価から精鋭7枚 Few-shot リファレンス集を自動生成"""
    buckets: Dict[str, List[Tuple[Any, ...]]] = {
        "good": [],
        "ng_solar": [],
        "ng_existing_bldg": [],
        "ng_parking": [],
        "ng_active_farm": [],
        "ng_factory_yard": [],
    }
    for idx_rec, r in enumerate(records):
        ol = str(r.get("ownerLabel") or "")
        if ol not in buckets:
            continue
        snap = r.get("snapshot") or {}
        la = r.get("centerLat") if r.get("centerLat") is not None else snap.get("centerLat")
        ln = r.get("centerLng") if r.get("centerLng") is not None else snap.get("centerLng")
        if la is None or ln is None:
            continue
        # 農振青地確認ピンは参考外にする
        if "農振青地" in str(r.get("reason") or ""):
            continue
        is_owner_pin = 0 if r.get("source") == "owner_map_pin" else 1
        ai_lbl = str(snap.get("visionLabel") or (snap.get("visionAI") or {}).get("label") or "")
        want_lbl = OWNER_LABEL_TO_VISION.get(ol, "")
        is_mismatch = 0 if (ai_lbl and want_lbl and ai_lbl != want_lbl) else 1
        has_rings = 0 if (_resolve_zone_obj(r, zone_lookup) is not None or snap.get("zoneRings") or r.get("source") == "owner_map_pin") else 1
        buckets[ol].append((is_owner_pin, is_mismatch, has_rings, -idx_rec, r))

    # 7枚構成 (540px JPEG q=74 で合計約220KBに圧縮し、TPM制限を避けつつ広場・内部道路・太陽光・現役畑を網羅)
    quotas = [
        ("good", 2),
        ("ng_solar", 1),
        ("ng_existing_bldg", 2),
        ("ng_parking", 1),
        ("ng_active_farm", 1),
    ]
    selected: List[Dict[str, Any]] = []
    seen_coords = set()

    for bk, lim in quotas:
        items = sorted(buckets[bk], key=lambda x: (x[0], x[1], x[2], x[3]))
        taken = 0
        used_subs_in_bucket = set()
        # 2件枠(good / ng_existing_bldg)は異なる変電所から優先採用して汎化性を高める
        for pass_no in (0, 1):
            for _, _, _, _, r in items:
                if taken >= lim or len(selected) >= 7:
                    break
                sid = str(r.get("subId") or "")
                if pass_no == 0 and lim >= 2 and sid in used_subs_in_bucket:
                    continue
                snap = r.get("snapshot") or {}
                la = float(r.get("centerLat") if r.get("centerLat") is not None else snap.get("centerLat"))
                ln = float(r.get("centerLng") if r.get("centerLng") is not None else snap.get("centerLng"))
                ck = (round(la, 4), round(ln, 4))
                if ck in seen_coords:
                    continue
                seen_coords.add(ck)
                used_subs_in_bucket.add(sid)
                selected.append(r)
                taken += 1

    FEWSHOT_DIR.mkdir(parents=True, exist_ok=True)
    for old_jpg in FEWSHOT_DIR.glob("ex_*.jpg"):
        try:
            old_jpg.unlink()
        except Exception:
            pass

    examples = []
    for idx, r in enumerate(selected[:7], start=1):
        ol = str(r.get("ownerLabel") or "")
        vl = OWNER_LABEL_TO_VISION.get(ol, "UNUSED_LAND")
        zkey = str(r.get("zoneKey") or f"{r.get('subId')}::{r.get('zoneId')}")
        snap = r.get("snapshot") or {}
        la = float(r.get("centerLat") if r.get("centerLat") is not None else snap.get("centerLat"))
        ln = float(r.get("centerLng") if r.get("centerLng") is not None else snap.get("centerLng"))
        img_rel = ""

        if fetch_images and HAS_VISION_CROP:
            zobj = _resolve_zone_obj(r, zone_lookup)
            if zobj:
                p = zobj["props"]
                jpg, _ = build_candidate_closeup_jpeg(
                    float(p["centerLat"]), float(p["centerLng"]), zobj["zoneRings"], zobj["fpRings"]
                )
            elif snap.get("zoneRings"):
                jpg, _ = build_candidate_closeup_jpeg(
                    la, ln, snap["zoneRings"], snap.get("fpRings") or _make_pin_box_rings(la, ln, 15.0, 22.0)
                )
            else:
                z_rings = _make_pin_box_rings(la, ln, 24.0, 24.0)
                f_rings = _make_pin_box_rings(la, ln, 15.0, 22.0)
                jpg, _ = build_candidate_closeup_jpeg(la, ln, z_rings, f_rings)

            if jpg:
                if HAS_PIL:
                    try:
                        im = Image.open(io.BytesIO(jpg)).convert("RGB")
                        if max(im.size) > 540:
                            ratio = 540.0 / float(max(im.size))
                            im = im.resize((max(1, int(round(im.width * ratio))), max(1, int(round(im.height * ratio)))), Image.Resampling.LANCZOS)
                        buf = io.BytesIO()
                        im.save(buf, format="JPEG", quality=74, optimize=True)
                        jpg = buf.getvalue()
                    except Exception:
                        pass
                img_path = FEWSHOT_DIR / f"ex_{idx:02d}_{ol}.jpg"
                img_path.write_bytes(jpg)
                img_rel = str(img_path).replace("\\", "/")

        examples.append({
            "zoneKey": zkey,
            "subName": r.get("subName") or "",
            "centerLat": round(la, 6),
            "centerLng": round(ln, 6),
            "ownerLabel": ol,
            "ownerLabelJa": OWNER_LABEL_JA.get(ol, ol),
            "visionLabel": vl,
            "reason": str(r.get("reason") or r.get("memo") or OWNER_LABEL_JA.get(ol, ol))[:105],
            "imageFile": img_rel,
        })

    manifest = {
        "updatedAt": datetime.now(JST).strftime("%Y-%m-%d %H:%M JST"),
        "count": len(examples),
        "examples": examples,
    }
    FEWSHOT_MANIFEST.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


def _calc_precision_at_k(y_true: np.ndarray, scores: np.ndarray, k: int = 10) -> float:
    if len(y_true) == 0:
        return 0.0
    kk = min(k, len(y_true))
    order = np.argsort(-scores)[:kk]
    return round(float(y_true[order].mean()) * 100.0, 1)


def _calc_noise_passthrough_rate(owner_labels: List[str], scores: np.ndarray, k: int = 10) -> float:
    noise_total = sum(1 for ol in owner_labels if ol in NOISE_OWNER_LABELS)
    if noise_total == 0:
        return 0.0
    kk = min(k, len(owner_labels))
    order = np.argsort(-scores)[:kk]
    noise_in_top = sum(1 for i in order if owner_labels[int(i)] in NOISE_OWNER_LABELS)
    return round(noise_in_top / max(1, noise_total) * 100.0, 1)


def _fit_stage_logreg(X: np.ndarray, y: np.ndarray, groups: np.ndarray, c_reg: float = 0.25) -> Tuple[np.ndarray, StandardScaler, LogisticRegression, Optional[float], str]:
    n_groups = len(set(groups))
    if n_groups >= 2:
        n_splits = min(5, n_groups)
        splitter = list(GroupKFold(n_splits=n_splits).split(X, y, groups))
        cv_name = f"GroupKFold({n_splits})"
    else:
        n_splits = min(3, int(min(y.sum(), (1 - y).sum())))
        splitter = list(StratifiedKFold(n_splits=n_splits, shuffle=True, random_state=42).split(X, y))
        cv_name = f"StratifiedKFold({n_splits})"

    oof_prob = np.zeros(len(y), dtype=np.float64)
    for tr_idx, va_idx in splitter:
        if len(set(y[tr_idx])) < 2:
            oof_prob[va_idx] = 0.5
            continue
        sc = StandardScaler()
        X_tr = sc.fit_transform(X[tr_idx])
        X_va = sc.transform(X[va_idx])
        clf = LogisticRegression(C=c_reg, max_iter=500, class_weight="balanced")
        clf.fit(X_tr, y[tr_idx])
        oof_prob[va_idx] = clf.predict_proba(X_va)[:, 1]

    scaler_full = StandardScaler()
    X_scaled = scaler_full.fit_transform(X)
    clf_full = LogisticRegression(C=c_reg, max_iter=500, class_weight="balanced")
    clf_full.fit(X_scaled, y)
    try:
        auc_val = round(float(roc_auc_score(y, oof_prob)), 3)
    except Exception:
        auc_val = None
    return oof_prob, scaler_full, clf_full, auc_val, cv_name


def train_ml_ranker(records: List[Dict[str, Any]], zone_lookup: Dict[str, List[Dict[str, Any]]]) -> Dict[str, Any]:
    """学習ループ②: Stage-1(GIS事前選抜) + Stage-2(Vision統合) 2段階MLモデル訓練"""
    rows_x_pre: List[List[float]] = []
    rows_x_post: List[List[float]] = []
    rows_y: List[int] = []
    rows_g: List[str] = []
    rows_ol: List[str] = []
    rows_gis_score: List[float] = []

    for r in records:
        ol = str(r.get("ownerLabel") or "")
        if ol == "hold":
            continue
        if "農振青地" in str(r.get("reason") or ""):
            continue
        y_val = 1 if ol == "good" else 0
        # 過去評価時点の正確な特徴量スナップショットを最優先し、未保存キーのみ同一座標GeoJSONで補完
        snap = dict(r.get("snapshot") or {})
        zobj = _resolve_zone_obj(r, zone_lookup)
        if zobj:
            merged = dict(zobj["props"])
            merged.update({k: v for k, v in snap.items() if v is not None})
            props = merged
        else:
            props = snap
        if not props:
            continue

        rows_x_pre.append(extract_pre_feature_vector(props))
        rows_x_post.append(extract_feature_vector(props))
        rows_y.append(y_val)
        rows_g.append(str(r.get("subId") or props.get("subId") or "unknown"))
        rows_ol.append(ol)
        rows_gis_score.append(float(props.get("gisScore") or props.get("score") or 50.0))

    label_counts = dict(Counter(str(r.get("ownerLabel") or "") for r in records))
    report: Dict[str, Any] = {
        "updatedAt": datetime.now(JST).strftime("%Y-%m-%d %H:%M JST"),
        "totalFeedbackRecords": len(records),
        "usableBinarySamples": len(rows_y),
        "positiveCount": int(sum(rows_y)),
        "negativeCount": int(len(rows_y) - sum(rows_y)),
        "uniqueSubstations": len(set(rows_g)),
        "labelCounts": label_counts,
        "sklearnAvailable": HAS_SKLEARN,
        "status": "collecting_data",
        "recommendedMinSamples": 50,
    }

    if not HAS_SKLEARN:
        report["status"] = "sklearn_missing"
        REPORT_OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        return report

    if len(rows_y) < 10 or sum(rows_y) < 3 or (len(rows_y) - sum(rows_y)) < 3:
        report["note"] = "学習開始には最低10件（◎有望3件以上・×NG3件以上）の評価蓄積が必要です。"
        REPORT_OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        return report

    X_pre = np.array(rows_x_pre, dtype=np.float64)
    X_post = np.array(rows_x_post, dtype=np.float64)
    y = np.array(rows_y, dtype=np.int32)
    groups = np.array(rows_g)
    gis_arr = np.array(rows_gis_score, dtype=np.float64)
    n_groups = len(set(rows_g))

    oof_pre, sc_pre, clf_pre, auc_pre, cv_name = _fit_stage_logreg(X_pre, y, groups, c_reg=0.25)
    oof_post, sc_post, clf_post, auc_post, _ = _fit_stage_logreg(X_post, y, groups, c_reg=0.25)

    p10_gis = _calc_precision_at_k(y, gis_arr, 10)
    p10_pre = _calc_precision_at_k(y, oof_pre, 10)
    p10_ml = _calc_precision_at_k(y, oof_post, 10)
    noise_gis = _calc_noise_passthrough_rate(rows_ol, gis_arr, 10)
    noise_ml = _calc_noise_passthrough_rate(rows_ol, oof_post, 10)

    pre_active = bool(len(rows_y) >= 30 and n_groups >= 3 and auc_pre is not None and auc_pre >= 0.55)
    active = bool(
        len(rows_y) >= 20
        and n_groups >= 2
        and (auc_post is not None and auc_post >= 0.55)
        and p10_ml >= p10_gis
        and noise_ml <= noise_gis
    )

    model_payload = {
        "version": "v3.8_twostage_logreg",
        "trainedAt": datetime.now(JST).strftime("%Y-%m-%d %H:%M JST"),
        "active": active,
        "preActive": pre_active,
        "sampleCount": len(rows_y),
        "uniqueSubstations": n_groups,
        "preModel": {
            "active": pre_active,
            "featureNames": PRE_FEATURE_NAMES,
            "mean": [round(float(v), 6) for v in sc_pre.mean_],
            "scale": [round(float(v if v > 1e-8 else 1.0), 6) for v in sc_pre.scale_],
            "coef": [round(float(v), 6) for v in clf_pre.coef_[0]],
            "intercept": round(float(clf_pre.intercept_[0]), 6),
            "rocAuc": auc_pre,
            "precisionAt10Pct": p10_pre,
        },
        "featureNames": FEATURE_NAMES,
        "mean": [round(float(v), 6) for v in sc_post.mean_],
        "scale": [round(float(v if v > 1e-8 else 1.0), 6) for v in sc_post.scale_],
        "coef": [round(float(v), 6) for v in clf_post.coef_[0]],
        "intercept": round(float(clf_post.intercept_[0]), 6),
        "metrics": {
            "cv": cv_name,
            "preStageRocAuc": auc_pre,
            "preStagePrecisionAt10Pct": p10_pre,
            "precisionAt10GisPct": p10_gis,
            "precisionAt10MlPct": p10_ml,
            "noisePassThroughGisPct": noise_gis,
            "noisePassThroughMlPct": noise_ml,
            "rocAuc": auc_post,
        },
    }
    MODEL_OUT.write_text(json.dumps(model_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    coef_pairs = sorted(zip(FEATURE_NAMES, model_payload["coef"]), key=lambda x: -x[1])
    report.update({
        "status": "trained_active" if active else "trained_shadow",
        "preStageActive": pre_active,
        "metrics": model_payload["metrics"],
        "topPositiveFeatures": coef_pairs[:6],
        "topNegativeFeatures": coef_pairs[-6:],
        "modelFile": str(MODEL_OUT).replace("\\", "/"),
    })
    REPORT_OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def _eval_linear_logreg(feats: List[float], sub_model: Dict[str, Any]) -> Optional[float]:
    mean = sub_model.get("mean") or []
    scale = sub_model.get("scale") or []
    coef = sub_model.get("coef") or []
    if not (len(feats) == len(mean) == len(scale) == len(coef)):
        return None
    z = float(sub_model.get("intercept") or 0.0)
    for x, m, s, w in zip(feats, mean, scale, coef):
        z += ((x - float(m)) / max(float(s), 1e-8)) * float(w)
    z = max(-20.0, min(20.0, z))
    return round(1.0 / (1.0 + math.exp(-z)), 3)


def predict_pre_ml_probability(props: Dict[str, Any], model_payload: Optional[Dict[str, Any]]) -> Optional[float]:
    """Stage-1: Vision AI 呼び出し前の全GIS候補（300〜400件）に対する事前ML確率推論"""
    if not isinstance(model_payload, dict):
        return None
    pre = model_payload.get("preModel")
    if not isinstance(pre, dict) or not pre.get("active"):
        return None
    return _eval_linear_logreg(extract_pre_feature_vector(props), pre)


def predict_ml_probability(props: Dict[str, Any], model_payload: Optional[Dict[str, Any]]) -> Optional[float]:
    """Stage-2: Vision AI 判定後の最終ML確率推論"""
    if not isinstance(model_payload, dict) or not model_payload.get("active"):
        return None
    return _eval_linear_logreg(extract_feature_vector(props), model_payload)


def main() -> None:
    parser = argparse.ArgumentParser(description="GridScout Phase 3-B 継続的学習パイプライン (v3.8)")
    parser.add_argument("--feedback", default=str(FEEDBACK_FILE), help="オーナー評価JSONパス")
    parser.add_argument("--fetch-fewshot-images", action="store_true", help="Few-shot代表例の衛星アップ画像を生成保存する")
    args = parser.parse_args()

    fb_path = Path(args.feedback)
    records = _load_feedback_records(fb_path)
    lookup = _load_all_zone_lookup()
    fs = build_fewshot_manifest(records, lookup, fetch_images=args.fetch_fewshot_images)
    rep = train_ml_ranker(records, lookup)

    print(
        f"[TRAIN] フィードバック件数={len(records)} / Few-shot登録={fs['count']}件 / "
        f"Pre-ML={'ACTIVE' if rep.get('preStageActive') else 'SHADOW'} / Post-ML={rep['status']}",
        flush=True,
    )
    if rep.get("metrics"):
        m = rep["metrics"]
        print(
            f"[TRAIN] 検証({m['cv']}): Pre-AUC={m['preStageRocAuc']} | Post-AUC={m['rocAuc']} | "
            f"Precision@10={m['precisionAt10GisPct']}% -> {m['precisionAt10MlPct']}% | "
            f"ノイズ誤通過率={m['noisePassThroughGisPct']}% -> {m['noisePassThroughMlPct']}%",
            flush=True,
        )
    else:
        print(f"[TRAIN] {rep.get('note', '')}", flush=True)


if __name__ == "__main__":
    main()
