#!/usr/bin/env python3
"""
GridScout 6.6kV - Phase 3-B 継続的学習パイプライン (v3.0)

2つの学習ループを提供:
1) 学習ループ①（少量データから即効: Few-shot 自動強化）
   - data/zone_feedback.json のオーナー評価 (◎有望 / ×太陽光 / ×駐車場 / ×工場ヤード / ×現役農地 / ×森林) から
     代表サンプルを抽出し、高解像度衛星アップ画像とともに data/vision_fewshot/manifest.json を自動更新。
   - 次回以降の vision_zone_screen.py が自動でリファレンス例としてプロンプトへ組み込む。
2) 学習ループ②（20件以上で検証開始 / 50件以上で本番適用推奨: 特徴量MLモデル再学習）
   - GIS特徴量 × Vision AI判定クラス × オーナー正解ラベルでロジスティック回帰モデルを訓練。
   - 変電所単位の GroupKFold 交差検証で Precision@10 と 太陽光/駐車場/工場ヤード誤通過率 を算出し、
     data/zone_ranker_model.json と data/zone_ml_report.json を出力する。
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
    "ng_existing_bldg": "×民家の庭/既存施設",
    "ng_road_access": "×接道不可",
}

NOISE_OWNER_LABELS = {"ng_solar", "ng_parking", "ng_factory_yard", "ng_existing_bldg"}

FEATURE_NAMES = [
    "area_log10",
    "max_diam_m",
    "rect_ratio",
    "route_dist_km",
    "fp_road_dist_m",
    "slope_med_deg",
    "elev_diff_m",
    "bldg_50m",
    "nearest_large_bldg_m",
    "large_bldg_paved",
    "winter_ndvi",
    "forest_soft_pct",
    "farm_pct",
    "solar_adjacent",
    "is_std_road",
    "is_semi_road",
    "is_non_agri",
    "vision_unused",
    "vision_noise",
    "vision_farm",
    "vision_conf",
]


def extract_feature_vector(props: Dict[str, Any]) -> List[float]:
    area = max(500.0, float(props.get("areaM2") or 2000.0))
    diam = float(props.get("maxInscribedDiamM") or 40.0)
    rect = float(props.get("rectRatio") or 0.65)
    route_km = float(props.get("routeDistM") or 800.0) / 1000.0
    fp_rd = float(props.get("footprintRoadDistM") or 15.0)
    slope = float(props.get("slopeMedianDeg") if props.get("slopeMedianDeg") is not None else 2.0)
    elev = float(props.get("elevDiffM") if props.get("elevDiffM") is not None else 1.5)
    bldg50 = float(props.get("bldgCount50m") or 0.0)
    lb_dist = float(props.get("nearestLargeBldgDistM") if props.get("nearestLargeBldgDistM") is not None else 150.0)
    lb_dist = min(lb_dist, 300.0)
    lb_paved = 1.0 if props.get("largeBldgPavedFlag") else 0.0
    ndvi = float(props.get("winterNdviMedian") if props.get("winterNdviMedian") is not None else 0.25)
    forest_pct = float(props.get("forestOsmPct") or 0.0) / 100.0
    farm_pct = float(props.get("farmOsmPct") or 0.0) / 100.0
    solar_adj = 1.0 if props.get("solarAdjacent") else 0.0
    ra = str(props.get("roadAccess") or "standard")
    is_std = 1.0 if ra == "standard" else 0.0
    is_semi = 1.0 if ra == "semi_access" else 0.0
    is_non_agri = 1.0 if str(props.get("agriClass") or "") == "non_agri" else 0.0

    v = props.get("visionAI") or {}
    vlbl = str(v.get("label") or "AI_UNKNOWN")
    v_unused = 1.0 if vlbl == "UNUSED_LAND" else 0.0
    v_noise = 1.0 if vlbl in ("SOLAR_PLANT", "ACTIVE_PARKING", "FACTORY_YARD", "DENSE_FOREST", "EXISTING_BUILDING") else 0.0
    v_farm = 1.0 if vlbl == "ACTIVE_FARM" else 0.0
    v_conf = float(v.get("confidence") if v.get("confidence") is not None else 0.0)

    return [
        math.log10(area), diam, rect, route_km, fp_rd, slope, elev,
        bldg50, lb_dist, lb_paved, ndvi, forest_pct, farm_pct,
        solar_adj, is_std, is_semi, is_non_agri,
        v_unused, v_noise, v_farm, v_conf,
    ]


def _load_all_zone_lookup() -> Dict[str, Dict[str, Any]]:
    """subId::zoneId および subId::lat,lng から GeoJSON フィーチャ属性＋ジオメトリを引ける辞書"""
    lookup: Dict[str, Dict[str, Any]] = {}
    if not LAND_ZONES_DIR.exists():
        return lookup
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
            sid = p.get("subId") or gp.stem
            zid = p.get("zoneId") or ""
            entry = {
                "props": p,
                "zoneRings": (f.get("geometry") or {}).get("coordinates") or [],
                "fpRings": fp_by_zid.get(zid, []),
            }
            lookup[f"{sid}::{zid}"] = entry
            if p.get("centerLat") is not None and p.get("centerLng") is not None:
                lookup[f"{sid}::{float(p['centerLat']):.4f},{float(p['centerLng']):.4f}"] = entry
    return lookup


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


def _resolve_zone_obj(r: Dict[str, Any], zone_lookup: Dict[str, Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    zkey = str(r.get("zoneKey") or f"{r.get('subId')}::{r.get('zoneId')}")
    zobj = zone_lookup.get(zkey)
    if zobj is not None:
        return zobj
    snap = r.get("snapshot") or {}
    sid = r.get("subId") or snap.get("subId")
    lat = snap.get("centerLat")
    lng = snap.get("centerLng")
    if sid and lat is not None and lng is not None:
        return zone_lookup.get(f"{sid}::{float(lat):.4f},{float(lng):.4f}")
    return None


def build_fewshot_manifest(records: List[Dict[str, Any]], zone_lookup: Dict[str, Dict[str, Any]], fetch_images: bool = False) -> Dict[str, Any]:
    """学習ループ①: オーナー評価から代表 Few-shot リファレンス集を自動生成"""
    # 優先抽出枠: 各カテゴリから最大11件を選定（オーナー地図指定ピンを最優先）
    buckets = {
        "good": [],
        "ng_solar": [],
        "ng_parking": [],
        "ng_factory_yard": [],
        "ng_active_farm": [],
        "ng_forest_slope": [],
        "ng_existing_bldg": [],
    }
    for idx_rec, r in enumerate(records):
        ol = str(r.get("ownerLabel") or "")
        if ol in buckets:
            # オーナー地図指定ピン(source=owner_map_pin)を最優先、次いでAI不一致・現GeoJSON解決可能かつ新しい例
            is_owner_pin = 0 if r.get("source") == "owner_map_pin" else 1
            snap = r.get("snapshot") or {}
            has_pin_coords = (r.get("source") == "owner_map_pin" or ol == "good") and snap.get("centerLat") is not None and snap.get("centerLng") is not None
            ai_lbl = str(snap.get("visionLabel") or "")
            want_lbl = OWNER_LABEL_TO_VISION.get(ol, "")
            is_mismatch = bool(ai_lbl and want_lbl and ai_lbl != want_lbl)
            has_geom = 0 if (_resolve_zone_obj(r, zone_lookup) is not None or has_pin_coords) else 1
            buckets[ol].append((is_owner_pin, has_geom, 0 if is_mismatch else 1, -idx_rec, r))

    selected: List[Dict[str, Any]] = []
    seen_coords = set()
    # トークン上限(TPM 429)によるflash-lite転落を防ぐため、最も学習効果の高い精鋭6枚に厳選
    quotas = [
        ("good", 2),
        ("ng_parking", 1),
        ("ng_factory_yard", 1),
        ("ng_existing_bldg", 1),
        ("ng_forest_slope", 1),
    ]
    for bk, lim in quotas:
        items = sorted(buckets[bk], key=lambda x: (x[0], x[1], x[2], x[3]))
        taken = 0
        for _, _, _, _, r in items:
            snap = r.get("snapshot") or {}
            ck = (round(float(snap.get("centerLat") or 0), 4), round(float(snap.get("centerLng") or 0), 4))
            if ck != (0.0, 0.0) and ck in seen_coords:
                continue
            seen_coords.add(ck)
            selected.append(r)
            taken += 1
            if taken >= lim or len(selected) >= 6:
                break
        if len(selected) >= 6:
            break

    FEWSHOT_DIR.mkdir(parents=True, exist_ok=True)
    examples = []
    for idx, r in enumerate(selected[:6], start=1):
        ol = str(r.get("ownerLabel") or "")
        vl = OWNER_LABEL_TO_VISION.get(ol, "UNUSED_LAND")
        zkey = str(r.get("zoneKey") or f"{r.get('subId')}::{r.get('zoneId')}")
        img_rel = ""

        if fetch_images and HAS_VISION_CROP:
            zobj = _resolve_zone_obj(r, zone_lookup)
            if zobj:
                p = zobj["props"]
                jpg, _ = build_candidate_closeup_jpeg(
                    float(p["centerLat"]), float(p["centerLng"]), zobj["zoneRings"], zobj["fpRings"]
                )
            else:
                snap = r.get("snapshot") or {}
                if snap.get("centerLat") is not None and snap.get("centerLng") is not None:
                    la, ln = float(snap["centerLat"]), float(snap["centerLng"])
                    z_rings = _make_pin_box_rings(la, ln, 24.0, 24.0)
                    f_rings = _make_pin_box_rings(la, ln, 15.0, 22.0)
                    jpg, _ = build_candidate_closeup_jpeg(la, ln, z_rings, f_rings)
                else:
                    jpg = None
            if jpg:
                if HAS_PIL:
                    try:
                        im = Image.open(io.BytesIO(jpg)).convert("RGB")
                        if max(im.size) > 640:
                            ratio = 640.0 / float(max(im.size))
                            im = im.resize((max(1, int(round(im.width * ratio))), max(1, int(round(im.height * ratio)))), Image.Resampling.LANCZOS)
                        buf = io.BytesIO()
                        im.save(buf, format="JPEG", quality=76, optimize=True)
                        jpg = buf.getvalue()
                    except Exception:
                        pass
                img_path = FEWSHOT_DIR / f"ex_{idx:02d}_{ol}.jpg"
                img_path.write_bytes(jpg)
                img_rel = str(img_path).replace("\\", "/")

        examples.append({
            "zoneKey": zkey,
            "subName": r.get("subName") or "",
            "ownerLabel": ol,
            "ownerLabelJa": OWNER_LABEL_JA.get(ol, ol),
            "visionLabel": vl,
            "reason": str(r.get("reason") or r.get("memo") or OWNER_LABEL_JA.get(ol, ol))[:100],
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


def train_ml_ranker(records: List[Dict[str, Any]], zone_lookup: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """学習ループ②: GroupKFold交差検証つき特徴量MLモデル訓練"""
    rows_x: List[List[float]] = []
    rows_y: List[int] = []
    rows_g: List[str] = []
    rows_ol: List[str] = []
    rows_gis_score: List[float] = []

    for r in records:
        ol = str(r.get("ownerLabel") or "")
        if ol == "hold":
            continue  # 保留は二値学習から除外
        y = 1 if ol == "good" else 0
        zobj = _resolve_zone_obj(r, zone_lookup)
        props = dict(zobj["props"]) if zobj else dict(r.get("snapshot") or {})
        if not props:
            continue
        rows_x.append(extract_feature_vector(props))
        rows_y.append(y)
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
        report["note"] = "学習開始には最低10件（◎有望3件以上・×NG3件以上）、本番反映には50件以上の評価蓄積を推奨します。"
        REPORT_OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        return report

    X = np.array(rows_x, dtype=np.float64)
    y = np.array(rows_y, dtype=np.int32)
    groups = np.array(rows_g)
    gis_arr = np.array(rows_gis_score, dtype=np.float64)

    # 交差検証 (変電所が2箇所以上ならGroupKFold、1箇所のみならStratifiedKFold)
    n_groups = len(set(rows_g))
    if n_groups >= 2:
        n_splits = min(5, n_groups)
        splitter = GroupKFold(n_splits=n_splits).split(X, y, groups)
        cv_name = f"GroupKFold({n_splits})"
    else:
        n_splits = min(3, int(min(y.sum(), (1 - y).sum())))
        splitter = StratifiedKFold(n_splits=n_splits, shuffle=True, random_state=42).split(X, y)
        cv_name = f"StratifiedKFold({n_splits})"

    oof_prob = np.zeros(len(y), dtype=np.float64)
    for tr_idx, va_idx in splitter:
        if len(set(y[tr_idx])) < 2:
            oof_prob[va_idx] = 0.5
            continue
        sc = StandardScaler()
        X_tr = sc.fit_transform(X[tr_idx])
        X_va = sc.transform(X[va_idx])
        clf = LogisticRegression(C=0.5, max_iter=500, class_weight="balanced")
        clf.fit(X_tr, y[tr_idx])
        oof_prob[va_idx] = clf.predict_proba(X_va)[:, 1]

    # 全データで最終モデル訓練
    scaler_full = StandardScaler()
    X_scaled = scaler_full.fit_transform(X)
    clf_full = LogisticRegression(C=0.5, max_iter=500, class_weight="balanced")
    clf_full.fit(X_scaled, y)

    p10_gis = _calc_precision_at_k(y, gis_arr, 10)
    p10_ml = _calc_precision_at_k(y, oof_prob, 10)
    noise_gis = _calc_noise_passthrough_rate(rows_ol, gis_arr, 10)
    noise_ml = _calc_noise_passthrough_rate(rows_ol, oof_prob, 10)
    try:
        auc_ml = round(float(roc_auc_score(y, oof_prob)), 3)
    except Exception:
        auc_ml = None

    # 2変電所以上・AUC>=0.55・ノイズ悪化なしを満たす場合のみ本番スコアへ反映（それ以外はshadow評価のみ）
    active = (
        len(rows_y) >= 20
        and n_groups >= 2
        and (auc_ml is not None and auc_ml >= 0.55)
        and p10_ml >= p10_gis
        and noise_ml <= noise_gis
    )
    model_payload = {
        "version": "v3.0_logreg",
        "trainedAt": datetime.now(JST).strftime("%Y-%m-%d %H:%M JST"),
        "active": active,
        "sampleCount": len(rows_y),
        "featureNames": FEATURE_NAMES,
        "mean": [round(float(v), 6) for v in scaler_full.mean_],
        "scale": [round(float(v if v > 1e-8 else 1.0), 6) for v in scaler_full.scale_],
        "coef": [round(float(v), 6) for v in clf_full.coef_[0]],
        "intercept": round(float(clf_full.intercept_[0]), 6),
        "metrics": {
            "cv": cv_name,
            "precisionAt10GisPct": p10_gis,
            "precisionAt10MlPct": p10_ml,
            "noisePassThroughGisPct": noise_gis,
            "noisePassThroughMlPct": noise_ml,
            "rocAuc": auc_ml,
        },
    }
    MODEL_OUT.write_text(json.dumps(model_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    # 特徴量重要度（上位5・下位5）
    coef_pairs = sorted(zip(FEATURE_NAMES, model_payload["coef"]), key=lambda x: -x[1])
    report.update({
        "status": "trained_active" if active else "trained_shadow",
        "metrics": model_payload["metrics"],
        "topPositiveFeatures": coef_pairs[:5],
        "topNegativeFeatures": coef_pairs[-5:],
        "modelFile": str(MODEL_OUT).replace("\\", "/"),
    })
    REPORT_OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def predict_ml_probability(props: Dict[str, Any], model_payload: Optional[Dict[str, Any]]) -> Optional[float]:
    """scout_zones.py から scikit-learn 非依存で推論できる軽量ヘルパー"""
    if not isinstance(model_payload, dict) or not model_payload.get("active"):
        return None
    feats = extract_feature_vector(props)
    mean = model_payload.get("mean") or []
    scale = model_payload.get("scale") or []
    coef = model_payload.get("coef") or []
    if not (len(feats) == len(mean) == len(scale) == len(coef)):
        return None
    z = float(model_payload.get("intercept") or 0.0)
    for x, m, s, w in zip(feats, mean, scale, coef):
        z += ((x - float(m)) / max(float(s), 1e-8)) * float(w)
    z = max(-20.0, min(20.0, z))
    return round(1.0 / (1.0 + math.exp(-z)), 3)


def main() -> None:
    parser = argparse.ArgumentParser(description="GridScout Phase 3-B 継続的学習パイプライン")
    parser.add_argument("--feedback", default=str(FEEDBACK_FILE), help="オーナー評価JSONパス")
    parser.add_argument("--fetch-fewshot-images", action="store_true", help="Few-shot代表例の衛星アップ画像を生成保存する")
    args = parser.parse_args()

    fb_path = Path(args.feedback)
    records = _load_feedback_records(fb_path)
    lookup = _load_all_zone_lookup()
    fs = build_fewshot_manifest(records, lookup, fetch_images=args.fetch_fewshot_images)
    rep = train_ml_ranker(records, lookup)

    print(f"[TRAIN] フィードバック件数={len(records)} / Few-shot登録={fs['count']}件 / ML状態={rep['status']}", flush=True)
    if rep.get("metrics"):
        m = rep["metrics"]
        print(
            f"[TRAIN] 検証({m['cv']}): Precision@10={m['precisionAt10GisPct']}% -> {m['precisionAt10MlPct']}% | "
            f"ノイズ誤通過率={m['noisePassThroughGisPct']}% -> {m['noisePassThroughMlPct']}% | AUC={m['rocAuc']}",
            flush=True,
        )
    else:
        print(f"[TRAIN] {rep.get('note', '')}", flush=True)


if __name__ == "__main__":
    main()
