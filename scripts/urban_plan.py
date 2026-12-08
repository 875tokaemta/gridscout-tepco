# === START: scripts/urban_plan.py ===
"""GridScout 6.6kV - 国土交通省 不動産情報ライブラリAPI (XKT001) 都市計画4分類モジュール (v1.1 軽量キャッシュ・上位優先版)"""
import json
import math
import os
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests

CACHE_VERSION = "v1.1"
DEFAULT_CACHE_PATH = Path("data") / "urban_plan_cache.json"
XKT001_URL = "https://www.reinfolib.mlit.go.jp/ex-api/external/XKT001"
DEFAULT_ZOOM = 15
DEFAULT_MAX_TILES = int(os.environ.get("URBAN_MAX_TILES", "250"))
DEFAULT_REQUEST_INTERVAL = float(os.environ.get("URBAN_REQUEST_INTERVAL", "0.25"))
DEFAULT_MAX_RUNTIME_SEC = int(os.environ.get("URBAN_MAX_RUNTIME_SEC", "240"))

CATEGORY_META: Dict[str, Dict[str, str]] = {
    "non_line": {
        "category": "non_line",
        "label": "非線引き区域",
        "shortLabel": "非線引き",
        "color": "#10b981",
        "dcSuitability": "有望（用途地域・開発条件次第で検討しやすい）",
    },
    "urbanization_area": {
        "category": "urbanization_area",
        "label": "市街化区域",
        "shortLabel": "市街化",
        "color": "#2563eb",
        "dcSuitability": "要注意（用途地域・地価・周辺住環境を要確認）",
    },
    "control_area": {
        "category": "control_area",
        "label": "市街化調整区域",
        "shortLabel": "調整区域",
        "color": "#ef4444",
        "dcSuitability": "原則回避・慎重（開発許可・立地基準のハードル高）",
    },
    "outside_area": {
        "category": "outside_area",
        "label": "都市計画区域外",
        "shortLabel": "区域外",
        "color": "#64748b",
        "dcSuitability": "条件次第（接道・幅員・インフラ引き込みを要確認）",
    },
}


def latlng_to_tile(lat: float, lng: float, z: int = DEFAULT_ZOOM) -> Tuple[int, int, int]:
    lat_clamped = max(-85.05112878, min(85.05112878, float(lat)))
    n = 2 ** z
    xtile = int((float(lng) + 180.0) / 360.0 * n)
    lat_rad = math.radians(lat_clamped)
    ytile = int((1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n)
    xtile = max(0, min(n - 1, xtile))
    ytile = max(0, min(n - 1, ytile))
    return z, xtile, ytile


def _extract_rings(geometry: Optional[Dict[str, Any]]) -> List[List[Tuple[float, float]]]:
    """GeoJSON Polygon / MultiPolygon から外周リング（[(lat, lng), ...]）を抽出"""
    if not isinstance(geometry, dict):
        return []
    gtype = geometry.get("type")
    coords = geometry.get("coordinates")
    rings: List[List[Tuple[float, float]]] = []
    if gtype == "Polygon" and isinstance(coords, list) and coords:
        outer = coords[0]
        if isinstance(outer, list):
            rings.append([(float(pt[1]), float(pt[0])) for pt in outer if isinstance(pt, (list, tuple)) and len(pt) >= 2])
    elif gtype == "MultiPolygon" and isinstance(coords, list):
        for poly in coords:
            if isinstance(poly, list) and poly and isinstance(poly[0], list):
                outer = poly[0]
                rings.append([(float(pt[1]), float(pt[0])) for pt in outer if isinstance(pt, (list, tuple)) and len(pt) >= 2])
    return [r for r in rings if len(r) >= 3]


def _point_in_ring(lat: float, lng: float, ring: List[Tuple[float, float]]) -> bool:
    inside = False
    n = len(ring)
    j = n - 1
    for i in range(n):
        yi, xi = ring[i]
        yj, xj = ring[j]
        if ((yi > lat) != (yj > lat)) and (lng < (xj - xi) * (lat - yi) / ((yj - yi) or 1e-12) + xi):
            inside = not inside
        j = i
    return inside


def _classify_properties(props: Dict[str, Any]) -> Tuple[Optional[str], str]:
    """XKT001プロパティから4分類キーと区域名を返す"""
    raw_vals = [str(v or "") for v in props.values()]
    joined = " / ".join(raw_vals)
    zone_name = ""
    for k in ("都市計画区域名", "up_name", "区域区分名", "area_classification_name", "名称", "name"):
        val = props.get(k)
        if val and not zone_name:
            zone_name = str(val).strip()

    if "市街化調整区域" in joined or "調整区域" in joined:
        return "control_area", zone_name
    if "市街化区域" in joined:
        return "urbanization_area", zone_name
    if "非線引" in joined or "区域区分が定められていない" in joined or "未線引" in joined:
        return "non_line", zone_name
    if "都市計画区域外" in joined or ("区域外" in joined and "市街化" not in joined):
        return "outside_area", zone_name

    if zone_name or "都市計画区域" in joined:
        return "non_line", zone_name
    return None, zone_name


def _parse_geojson_features(payload: Dict[str, Any], lat: float, lng: float) -> Tuple[str, str, List[Dict[str, Any]]]:
    """タイル内GeoJSONから変電所座標の分類を判定し、軽量ポリゴン配列を返す"""
    features = payload.get("features") if isinstance(payload, dict) else None
    if not isinstance(features, list) or not features:
        return "outside_area", "", []

    matched_cats: List[str] = []
    all_cats: List[str] = []
    zone_name = ""
    polygons: List[Dict[str, Any]] = []

    for feat in features[:40]:
        if not isinstance(feat, dict):
            continue
        props = feat.get("properties") if isinstance(feat.get("properties"), dict) else {}
        cat, zname = _classify_properties(props)
        if zname and not zone_name:
            zone_name = zname
        if cat:
            all_cats.append(cat)
        rings = _extract_rings(feat.get("geometry"))
        if rings and cat:
            cmeta = CATEGORY_META[cat]
            for ring in rings[:3]:
                step = max(1, len(ring) // 48)
                coords_ll = [[round(p_lat, 5), round(p_lng, 5)] for p_lat, p_lng in ring[::step]]
                if len(coords_ll) >= 3:
                    polygons.append({
                        "category": cat,
                        "label": cmeta["label"],
                        "color": cmeta["color"],
                        "coords": coords_ll,
                    })
                if _point_in_ring(lat, lng, ring):
                    matched_cats.append(cat)

    prio = {"control_area": 4, "urbanization_area": 3, "non_line": 2, "outside_area": 1}
    if matched_cats:
        chosen = max(matched_cats, key=lambda c: prio.get(c, 0))
    elif all_cats:
        chosen = max(all_cats, key=lambda c: prio.get(c, 0))
    else:
        chosen = "outside_area"

    return chosen, zone_name, polygons[:10]


def _build_result(
    status: str,
    category: Optional[str],
    zone_name: str = "",
    polygons: Optional[List[Dict[str, Any]]] = None,
    from_cache: bool = False,
) -> Dict[str, Any]:
    meta = CATEGORY_META.get(category or "")
    return {
        "status": status,
        "category": category,
        "label": meta["label"] if meta else None,
        "shortLabel": meta["shortLabel"] if meta else None,
        "color": meta["color"] if meta else None,
        "dcSuitability": meta["dcSuitability"] if meta else "",
        "zoneName": zone_name,
        "polygons": polygons or [],
        "fromCache": from_cache,
    }


def load_urban_cache(cache_path: Path = DEFAULT_CACHE_PATH) -> Dict[str, Any]:
    """既存キャッシュから軽量 entries のみを読み込む（旧v1.0の重い生tilesは破棄して軽量化）"""
    if cache_path.exists():
        try:
            data = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("entries"), dict):
                return {
                    "version": CACHE_VERSION,
                    "updatedAt": data.get("updatedAt", ""),
                    "entries": data["entries"],
                    "_had_raw_tiles": bool(data.get("tiles")),
                }
        except Exception as e:
            print(f"[WARN] urban_plan キャッシュ読込失敗 ({cache_path}): {e}")
    return {
        "version": CACHE_VERSION,
        "updatedAt": "",
        "entries": {},
        "_had_raw_tiles": False,
    }


def save_urban_cache(cache: Dict[str, Any], cache_path: Path = DEFAULT_CACHE_PATH) -> None:
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    out = {
        "version": CACHE_VERSION,
        "updatedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "entries": cache.get("entries", {}),
    }
    cache_path.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def _fetch_xkt001_tile(z: int, x: int, y: int, api_key: str, session: requests.Session) -> Optional[Dict[str, Any]]:
    headers = {
        "Ocp-Apim-Subscription-Key": api_key,
        "Accept": "application/json",
        "User-Agent": "GridScout-UrbanPlan/1.1",
    }
    params = {"response_format": "geojson", "z": z, "x": x, "y": y}
    resp = session.get(XKT001_URL, params=params, headers=headers, timeout=25)
    if resp.status_code == 404:
        return {"type": "FeatureCollection", "features": []}
    resp.raise_for_status()
    data = resp.json()
    return data if isinstance(data, dict) else {"type": "FeatureCollection", "features": []}


def enrich_urban_plan(items: List[Dict[str, Any]], cache_path: Path = DEFAULT_CACHE_PATH) -> Dict[str, Any]:
    """確定座標の変電所レコードへ urbanPlan 属性を付与し、集計サマリを返す（総合BN上位から優先取得）"""
    t0 = time.time()
    api_key = (os.environ.get("MLIT_API_KEY") or "").strip()
    cache = load_urban_cache(cache_path)
    entry_cache: Dict[str, Any] = cache.setdefault("entries", {})
    had_raw_tiles = bool(cache.get("_had_raw_tiles"))

    eligible_items: List[Dict[str, Any]] = []
    for it in items:
        if (
            it.get("coordAccuracy") in ("exact_osm", "manual_override")
            and it.get("lat") is not None
            and it.get("lng") is not None
        ):
            eligible_items.append(it)
        else:
            it["urbanPlan"] = _build_result("not_eligible", None, from_cache=False)

    # 総合BN → 系統BN の上位変電所から優先的に取得する
    eligible_items.sort(
        key=lambda x: (
            -float(x.get("bottleneckIndex") or 0),
            -float(x.get("gridBottleneckIndex") or 0),
        )
    )

    mem_tile_cache: Dict[str, Any] = {}
    tiles_fetched = 0
    tiles_cached = 0
    completed = 0
    abort_reason = ""
    session = requests.Session()

    for it in eligible_items:
        lat = float(it["lat"])
        lng = float(it["lng"])
        z, x, y = latlng_to_tile(lat, lng, DEFAULT_ZOOM)
        tile_key = f"{z}/{x}/{y}"
        entry_key = f"{round(lat, 5)},{round(lng, 5)}@{tile_key}"

        if entry_key in entry_cache:
            cached_entry = entry_cache[entry_key]
            it["urbanPlan"] = _build_result(
                cached_entry.get("status", "ok"),
                cached_entry.get("category"),
                zone_name=cached_entry.get("zoneName", ""),
                polygons=cached_entry.get("polygons", []),
                from_cache=True,
            )
            completed += 1
            continue

        if not api_key:
            it["urbanPlan"] = _build_result("skipped_no_api_key", None, from_cache=False)
            continue

        if (time.time() - t0) > DEFAULT_MAX_RUNTIME_SEC:
            abort_reason = "runtime_limit"
            it["urbanPlan"] = _build_result("deferred_limit", None, from_cache=False)
            continue

        if tile_key in mem_tile_cache:
            payload = mem_tile_cache[tile_key]
            tiles_cached += 1
        else:
            if tiles_fetched >= DEFAULT_MAX_TILES:
                abort_reason = "tile_limit"
                it["urbanPlan"] = _build_result("deferred_limit", None, from_cache=False)
                continue
            try:
                payload = _fetch_xkt001_tile(z, x, y, api_key, session)
                mem_tile_cache[tile_key] = payload or {"type": "FeatureCollection", "features": []}
                tiles_fetched += 1
                if DEFAULT_REQUEST_INTERVAL > 0:
                    time.sleep(DEFAULT_REQUEST_INTERVAL)
            except Exception as e:
                print(f"  [WARN] XKT001 タイル取得失敗 ({tile_key}): {e}")
                it["urbanPlan"] = _build_result("api_error", None, from_cache=False)
                continue

        cat, zname, polys = _parse_geojson_features(payload or {}, lat, lng)
        entry_cache[entry_key] = {
            "status": "ok",
            "category": cat,
            "zoneName": zname,
            "polygons": polys,
        }
        it["urbanPlan"] = _build_result("ok", cat, zone_name=zname, polygons=polys, from_cache=False)
        completed += 1

    if tiles_fetched > 0 or had_raw_tiles or not cache_path.exists():
        save_urban_cache(cache, cache_path)

    counts = Counter()
    for it in items:
        up = it.get("urbanPlan") or {}
        cat = up.get("category")
        if cat in CATEGORY_META:
            counts[cat] += 1

    summary = {
        "eligible": len(eligible_items),
        "completed": completed,
        "tilesFetched": tiles_fetched,
        "tilesCached": tiles_cached,
        "apiKeyConfigured": bool(api_key),
        "elapsedSec": round(time.time() - t0, 1),
        "abortReason": abort_reason,
        "counts": {
            "non_line": counts["non_line"],
            "urbanization_area": counts["urbanization_area"],
            "control_area": counts["control_area"],
            "outside_area": counts["outside_area"],
        },
    }
    print(
        f"[URBAN] 都市計画4分類完了: 対象={summary['eligible']}件 / 完了={summary['completed']}件 "
        f"(APIキー={'あり' if api_key else '未設定'} / 新規タイル={tiles_fetched} / 同一実行内共有={tiles_cached}) | "
        f"非線引き={summary['counts']['non_line']} / 市街化={summary['counts']['urbanization_area']} / "
        f"調整区域={summary['counts']['control_area']} / 区域外={summary['counts']['outside_area']}"
    )
    return summary
# === END: scripts/urban_plan.py ===
