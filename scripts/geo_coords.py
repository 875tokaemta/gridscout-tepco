#!/usr/bin/env python3
"""座標・ジオメトリ・PBF抽出・都県越境ガードレール・共通ユーティリティ (v5.3 括弧付き変電所名正規化補強版)"""
import json
import math
import os
import re
import time
import unicodedata
from collections import defaultdict
from datetime import datetime, timezone, timedelta
from pathlib import Path

import requests

try:
    import osmium
    HAS_OSMIUM = True
except Exception:
    HAS_OSMIUM = False

JST = timezone(timedelta(hours=9))
OUT_DIR = Path("data")
OSM_SUB_COORDS_FILE = OUT_DIR / "osm_substation_coords.json"
PREF_BOUNDARIES_FILE = OUT_DIR / "tepco_pref_boundaries.json"
SUB_OVERRIDES_FILE = OUT_DIR / "substation_coord_overrides.json"
GSI_APPROX_CACHE_FILE = OUT_DIR / "gsi_approx_coords.json"
JAPAN_PREF_GEOJSON_URL = "https://raw.githubusercontent.com/dataofjapan/land/master/japan.geojson"
GSI_ADDR_SEARCH_URL = "https://msearch.gsi.go.jp/address-search/AddressSearch"
CHUBU_BBOX = (34.50, 138.15, 36.20, 139.25)

PREF_META = {
    "東京都（23区）": {"center": (35.6895, 139.6917), "maxKm": 55,  "trend": "growing",   "urban": True,  "bess": "one",      "route": "underground", "pvPot": "low",    "seismic": "caution"},
    "東京都（多摩）": {"center": (35.6980, 139.4140), "maxKm": 65,  "trend": "flat",      "urban": True,  "bess": "one",      "route": "partial",     "pvPot": "low",    "seismic": "moderate"},
    "神奈川県":       {"center": (35.4437, 139.6380), "maxKm": 75,  "trend": "flat",      "urban": True,  "bess": "one",      "route": "partial",     "pvPot": "low",    "seismic": "caution"},
    "埼玉県":         {"center": (35.8617, 139.6455), "maxKm": 85,  "trend": "flat",      "urban": False, "bess": "one",      "route": "overhead",    "pvPot": "medium", "seismic": "moderate"},
    "千葉県":         {"center": (35.6073, 140.1063), "maxKm": 95,  "trend": "flat",      "urban": False, "bess": "multiple", "route": "overhead",    "pvPot": "high",   "seismic": "caution"},
    "茨城県":         {"center": (36.3418, 140.4468), "maxKm": 105, "trend": "declining", "urban": False, "bess": "one",      "route": "overhead",    "pvPot": "high",   "seismic": "moderate"},
    "栃木県":         {"center": (36.5657, 139.8836), "maxKm": 95,  "trend": "declining", "urban": False, "bess": "none",     "route": "overhead",    "pvPot": "high",   "seismic": "very_safe"},
    "群馬県":         {"center": (36.3911, 139.0608), "maxKm": 95,  "trend": "declining", "urban": False, "bess": "none",     "route": "overhead",    "pvPot": "high",   "seismic": "very_safe"},
    "福島県":         {"center": (37.3900, 140.3800), "maxKm": 130, "trend": "declining", "urban": False, "bess": "none",     "route": "overhead",    "pvPot": "high",   "seismic": "moderate"},
    "長野県":         {"center": (36.2300, 138.2500), "maxKm": 130, "trend": "declining", "urban": False, "bess": "none",     "route": "overhead",    "pvPot": "high",   "seismic": "very_safe"},
    "新潟県":         {"center": (37.4500, 138.8500), "maxKm": 130, "trend": "declining", "urban": False, "bess": "none",     "route": "overhead",    "pvPot": "medium", "seismic": "moderate"},
    "山梨県":         {"center": (35.6642, 138.5684), "maxKm": 85,  "trend": "declining", "urban": False, "bess": "one",      "route": "overhead",    "pvPot": "high",   "seismic": "high_risk"},
    "静岡県":         {"center": (35.1028, 138.8595), "maxKm": 115, "trend": "declining", "urban": False, "bess": "one",      "route": "overhead",    "pvPot": "medium", "seismic": "high_risk"},
}

TARGET_PREF_BOUNDARY_NAMES = {
    "東京都", "神奈川県", "埼玉県", "千葉県", "茨城県", "栃木県", "群馬県",
    "山梨県", "静岡県", "福島県", "長野県", "新潟県",
}

ALL_PREF_KEYWORDS = [
    ("神奈川", "kanagawa"), ("埼玉", "saitama"), ("千葉", "chiba"),
    ("茨城", "ibaraki"), ("栃木", "tochigi"), ("群馬", "gunma"),
    ("山梨", "yamanashi"), ("静岡", "shizuoka"),
    ("福島", "fukushima"), ("長野", "nagano"), ("新潟", "niigata"),
]

SUB_PREFIX_RE = re.compile(
    r"^(?:東京電力パワーグリッド|東京電力PG|東京電力ホールディングス|東京電力|東電PG|東電|TEPCO(?:PG)?)(?:株式会社|\(株\)|（株）)?",
    re.I,
)
SUB_SUFFIX_RE = re.compile(r"(?:配電用変電所|変電所|開閉所|S/S|SS|変電|変|開|局)$", re.I)
PAREN_CONTENT_RE = re.compile(r"[\(（\[［][^\)）\]］]*[\)）\]］]")
TRAILING_QUALIFIER_RE = re.compile(r"(?:局配|配電|配|局|開閉|仮|旧)$")

NON_TEPCO_SUB_KEYWORDS = (
    "鉄道", "旅客", "JR", "東日本旅客", "東武", "西武", "小田急", "京王", "東急", "京成", "京急",
    "相鉄", "相模鉄道", "東京メトロ", "地下鉄", "都営", "交通局", "モノレール", "つくばエクスプレス",
    "首都圏新都市", "新京成", "東葉高速", "埼玉高速", "北総", "芝山", "ゆりかもめ", "りんかい",
    "東京臨海", "多摩都市", "江ノ電", "箱根登山", "伊豆急", "伊豆箱根", "富士急", "秩父鉄道",
    "上信電鉄", "上毛電気", "わたらせ", "真岡鐵道", "ひたちなか", "鹿島臨海", "関東鉄道", "銚子電鉄",
    "小湊", "いすみ", "流鉄", "湘南モノレール", "横浜シーサイド", "東北電力", "中部電力", "北陸電力", "関西電力",
)


def nfkc(s: str) -> str:
    return unicodedata.normalize("NFKC", str(s or ""))


def get_cell(row: list, idx: int) -> str:
    return row[idx].strip() if 0 <= idx < len(row) else ""


def parse_num(val, default: float = 0.0) -> float:
    if val is None:
        return default
    s = re.sub(r"[,，\s MWmw台バンク回線]", "", nfkc(val))
    m = re.search(r"-?\d+(?:\.\d+)?", s)
    return float(m.group(0)) if m else default


def decode_bytes(b: bytes) -> str:
    for enc in ("cp932", "shift_jis", "utf-8-sig", "utf-8"):
        try:
            return b.decode(enc)
        except UnicodeDecodeError:
            continue
    return b.decode("utf-8", errors="ignore")


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 12742.0 * math.asin(math.sqrt(a))


def detect_pref(text: str, default: str = "") -> str:
    if not text:
        return default
    t = nfkc(text)
    low = t.lower()
    for jp, en in ALL_PREF_KEYWORDS:
        if jp in t or en in low:
            return jp + "県"
    if "23区" in t or "tokyo23" in low or "_tokyo." in low or "_tokyo_" in low:
        return "東京都（23区）"
    if "多摩" in t or re.search(r"(?:^|[^a-z])tama(?:[^a-z]|$)", low):
        return "東京都（多摩）"
    clean = t.replace("東京電力パワーグリッド", "").replace("東京電力", "")
    return "東京都（23区）" if "東京" in clean else default


def pref_to_boundary_key(pref: str) -> str:
    return "東京都" if pref.startswith("東京都") else pref


def normalize_sub_name(name: str) -> str:
    s = nfkc(name).strip()
    if not s:
        return ""
    s = SUB_PREFIX_RE.sub("", s).strip()
    s = re.sub(r"^(?:株式会社|\(株\)|（株）)", "", s).strip()
    s = re.sub(r"[\s （）()［］\[\]・･\-ー−_]", "", s)
    s = SUB_PREFIX_RE.sub("", s)
    for _ in range(3):
        ns = SUB_SUFFIX_RE.sub("", s)
        if ns == s:
            break
        s = ns
    s = re.sub(r"(?:第?[0-9]+号?|[0-9]+B)$", "", s, flags=re.I)
    for _ in range(2):
        ns = SUB_SUFFIX_RE.sub("", s)
        if ns == s:
            break
        s = ns
    return s


def strip_paren_sub_name(name: str, norm_key: str = "") -> str:
    """'新富士(局配)' 等の括弧注記・末尾(局配/配電)を除いたOSM照合用ベースキーを返す"""
    candidates = []
    if name:
        no_paren = PAREN_CONTENT_RE.sub("", nfkc(name)).strip()
        k1 = normalize_sub_name(no_paren)
        if k1 and k1 != norm_key:
            candidates.append(k1)
    if norm_key:
        k2 = TRAILING_QUALIFIER_RE.sub("", norm_key)
        if k2 and k2 != norm_key and len(k2) >= 2:
            candidates.append(k2)
    return candidates[0] if candidates else ""


def normalize_line_name(name: str) -> str:
    s = re.sub(r"[\s （）()［］\[\]・･\-ー−_]", "", nfkc(name))
    s = re.sub(r"[0-9・、,]+L$", "", s)
    return re.sub(r"^(66kV|154kV|275kV|500kV)", "", s, flags=re.I)


def normalize_equip_id(s: str) -> str:
    return re.sub(r"[\s ]+", "", nfkc(s))


def infer_seismic_risk(pref: str, text: str) -> str:
    if "静岡" in pref or "山梨" in pref:
        return "high_risk"
    if "群馬" in pref or "栃木" in pref or "長野" in pref:
        return "very_safe"
    if "埼玉" in pref and re.search(r"秩父|寄居|本庄|小川|児玉|神川|嵐山|滑川|深谷|熊谷|飯能|越生", text):
        return "very_safe"
    if "23区" in pref or "神奈川" in pref or "千葉" in pref:
        return "caution"
    if "茨城" in pref and re.search(r"鹿島|鹿嶋|神栖|波崎|日立|北茨城|高萩|大洗|ひたちなか|那珂湊|東海|鉾田|磯原", text):
        return "caution"
    if "福島" in pref and re.search(r"いわき|相馬|南相馬|双葉|浪江|富岡|大熊|楢葉|広野|新地|小名浜|勿来", text):
        return "caution"
    if "新潟" in pref and re.search(r"柏崎|上越|直江津|糸魚川|聖籠|新潟|佐渡|村上|胎内", text):
        return "caution"
    return "moderate"


def is_non_tepco_substation(tags: dict, raw_name: str) -> bool:
    if nfkc(tags.get("substation", "")).lower() == "traction":
        return True
    op, nm = nfkc(tags.get("operator", "")), nfkc(raw_name)
    return any(k in op for k in NON_TEPCO_SUB_KEYWORDS) or any(k in nm for k in NON_TEPCO_SUB_KEYWORDS)


def is_tepco_operator(operator_str: str, raw_name: str) -> bool:
    txt = nfkc(f"{operator_str} {raw_name}")
    return any(k in txt for k in ("東京電力", "東電", "TEPCO"))


def _is_substation_tags(tags) -> bool:
    pwr = nfkc(tags.get("power", "")).lower()
    if pwr == "substation":
        return True
    if nfkc(tags.get("substation", "")).lower() in ("distribution", "minor_distribution", "transmission", "industrial", "converter", "switching"):
        return True
    return pwr == "transformer" and any("変電所" in nfkc(tags.get(tk, "")) for tk in ("name", "name:ja", "alt_name", "official_name"))


def _centroid(pts: list):
    if not pts:
        return None
    if len(pts) < 3:
        return (round(sum(p[0] for p in pts) / len(pts), 5), round(sum(p[1] for p in pts) / len(pts), 5))
    area2 = cx = cy = 0.0
    n = len(pts)
    for i in range(n):
        y0, x0 = pts[i]
        y1, x1 = pts[(i + 1) % n]
        c = x0 * y1 - x1 * y0
        area2 += c
        cx += (x0 + x1) * c
        cy += (y0 + y1) * c
    if abs(area2) > 1e-12:
        lng, lat = cx / (3.0 * area2), cy / (3.0 * area2)
        if -90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0:
            return (round(lat, 5), round(lng, 5))
    return (round(sum(p[0] for p in pts) / n, 5), round(sum(p[1] for p in pts) / n, 5))


def _simplify_ring(pts: list, step_km: float = 0.25) -> list:
    if len(pts) <= 12:
        return [[round(p[0], 4), round(p[1], 4)] for p in pts]
    out = [[round(pts[0][0], 4), round(pts[0][1], 4)]]
    ly, lx = pts[0]
    for y, x in pts[1:-1]:
        if abs(y - ly) * 111.32 + abs(x - lx) * 90.0 >= step_km:
            out.append([round(y, 4), round(x, 4)])
            ly, lx = y, x
    out.append([round(pts[-1][0], 4), round(pts[-1][1], 4)])
    if len(out) >= 3 and out[0] != out[-1]:
        out.append(out[0])
    return out


def _find_pbfs() -> dict:
    res = {"kanto": None, "chubu": None}
    env_p = os.environ.get("OSM_PBF_PATH", "").strip()
    if env_p and Path(env_p).is_file():
        res["chubu" if "chubu" in env_p.lower() else "kanto"] = Path(env_p)
    for d in (Path(".osm_cache"), Path("."), OUT_DIR):
        if not d.exists():
            continue
        for reg in ("kanto", "chubu"):
            cand = d / f"{reg}-latest.osm.pbf"
            if res[reg] is None and cand.is_file():
                res[reg] = cand
    return res


def _extract_pbf(pbf_path: Path, bbox=None) -> dict:
    if not HAS_OSMIUM or not pbf_path or not pbf_path.exists():
        return {"records": [], "places": [], "admin_polys": {}}

    class Handler(osmium.SimpleHandler):
        def __init__(self, target_bbox):
            super().__init__()
            self.bbox = target_bbox
            self.nodes, self.areas, self.raw_ways, self.places = [], [], [], []
            self.area_way_ids = set()
            self.admin_polys = defaultdict(list)

        def _in_bbox(self, lat, lng):
            return not self.bbox or (self.bbox[0] <= lat <= self.bbox[2] and self.bbox[1] <= lng <= self.bbox[3])

        def _names(self, tags):
            names = []
            for tk in ("name", "name:ja", "official_name", "alt_name", "short_name", "loc_name", "old_name"):
                for p in re.split(r"[;；/／]+", tags.get(tk, "")):
                    if p.strip():
                        names.append(p.strip())
            if not names:
                for tk in ("description", "note"):
                    names.extend(re.findall(r"([^\s、。,()（）]{2,15}(?:変電所|開閉所))", nfkc(tags.get(tk, ""))))
            return names

        def node(self, n):
            if not n.location.valid():
                return
            lat, lng = round(n.location.lat, 5), round(n.location.lon, 5)
            if not self._in_bbox(lat, lng):
                return
            if n.tags.get("place", "") in ("city", "town", "village") and n.tags.get("name", ""):
                self.places.append([lat, lng, n.tags.get("name", "")])
            if _is_substation_tags(n.tags):
                names = self._names(n.tags)
                if names and not is_non_tepco_substation(n.tags, names[0]):
                    op = n.tags.get("operator", "")
                    self.nodes.append({"lat": lat, "lng": lng, "names": names, "operator": op, "isTepco": is_tepco_operator(op, names[0]), "geomType": "node"})

        def way(self, w):
            if not _is_substation_tags(w.tags):
                return
            names = self._names(w.tags)
            if not names or is_non_tepco_substation(w.tags, names[0]):
                return
            c = _centroid([(nd.lat, nd.lon) for nd in w.nodes if nd.location.valid()])
            if c and self._in_bbox(c[0], c[1]):
                op = w.tags.get("operator", "")
                self.raw_ways.append({"wayId": w.id, "lat": c[0], "lng": c[1], "names": names, "operator": op, "isTepco": is_tepco_operator(op, names[0]), "geomType": "way"})

        def area(self, a):
            if not self.bbox and a.tags.get("boundary") == "administrative" and a.tags.get("admin_level") == "4":
                nm = nfkc(a.tags.get("name", ""))
                if nm in TARGET_PREF_BOUNDARY_NAMES:
                    for outer in a.outer_rings():
                        pts = [(nd.lat, nd.lon) for nd in outer]
                        if len(pts) >= 4:
                            holes = [_simplify_ring([(nd.lat, nd.lon) for nd in hr], 0.35) for hr in a.inner_rings(outer)]
                            self.admin_polys[nm].append({"outer": _simplify_ring(pts, 0.35), "holes": [h for h in holes if len(h) >= 4]})
                return
            if not _is_substation_tags(a.tags):
                return
            names = self._names(a.tags)
            if not names or is_non_tepco_substation(a.tags, names[0]):
                return
            if a.from_way():
                self.area_way_ids.add(a.orig_id())
            pts = []
            for outer in a.outer_rings():
                pts.extend((nd.lat, nd.lon) for nd in outer)
                break
            c = _centroid(pts)
            if c and self._in_bbox(c[0], c[1]):
                op = a.tags.get("operator", "")
                self.areas.append({"lat": c[0], "lng": c[1], "names": names, "operator": op, "isTepco": is_tepco_operator(op, names[0]), "geomType": "area_way" if a.from_way() else "area_rel"})

    print(f"[INFO] ローカルPBF解析中: {pbf_path} ({pbf_path.stat().st_size / (1024*1024):.1f} MB, bbox={bbox or '全域'})")
    h = Handler(bbox)
    try:
        h.apply_file(str(pbf_path), locations=True, idx="flex_mem")
    except Exception as e:
        print(f"  [WARN] PBF解析警告 ({pbf_path.name}): {e}")
    return {"records": list(h.areas) + [w for w in h.raw_ways if w["wayId"] not in h.area_way_ids] + list(h.nodes), "places": h.places, "admin_polys": dict(h.admin_polys)}


def load_or_build_osm_coords() -> tuple:
    cached_subs, cached_places = {}, []
    if OSM_SUB_COORDS_FILE.exists():
        try:
            raw = json.loads(OSM_SUB_COORDS_FILE.read_text(encoding="utf-8"))
            cached_subs = raw.get("substations", raw) if isinstance(raw, dict) else {}
            cached_places = raw.get("places", []) if isinstance(raw, dict) else []
            print(f"[INFO] 既存OSM座標キャッシュ読込: {len(cached_subs)}キー")
        except Exception:
            pass

    pbfs = _find_pbfs()
    merged = defaultdict(list)
    places = list(cached_places)
    admin_polys = {}
    stats = {"kanto_keys": 0, "kanto_pts": 0, "chubu_keys": 0, "chubu_pts": 0, "overpass_skipped": False}
    prio = {"area_rel": 3, "area_way": 3, "way": 2, "node": 1}

    def add_cand(nk, item):
        lst = merged[nk]
        for idx, ex in enumerate(lst):
            if haversine_km(ex["lat"], ex["lng"], item["lat"], item["lng"]) <= 0.5:
                if (10 if item.get("isTepco") else 0) + prio.get(item.get("geomType", "node"), 1) > (10 if ex.get("isTepco") else 0) + prio.get(ex.get("geomType", "node"), 1):
                    lst[idx] = item
                return
        lst.append(item)

    has_k, has_c = bool(pbfs["kanto"] and HAS_OSMIUM), bool(pbfs["chubu"] and HAS_OSMIUM)
    if not (has_k and has_c):
        for k, lst in cached_subs.items():
            nk = normalize_sub_name(k)
            if nk and isinstance(lst, list):
                for it in lst:
                    if isinstance(it, dict) and "lat" in it and "lng" in it and not is_non_tepco_substation({"operator": it.get("operator", "")}, it.get("rawName", "")):
                        add_cand(nk, it)

    raw_places = []
    for reg, bbox in (("kanto", None), ("chubu", CHUBU_BBOX)):
        if pbfs[reg] and HAS_OSMIUM:
            ext = _extract_pbf(pbfs[reg], bbox=bbox)
            keys = set()
            for rec in ext["records"]:
                for nm in rec["names"]:
                    nk = normalize_sub_name(nm)
                    if nk:
                        keys.add(nk)
                        item_obj = {"lat": rec["lat"], "lng": rec["lng"], "rawName": nm, "operator": rec["operator"], "isTepco": rec["isTepco"], "geomType": rec["geomType"]}
                        add_cand(nk, item_obj)
                        # OSM名側にも括弧注記があれば括弧除去キーでも登録
                        pk_alt = strip_paren_sub_name(nm, nk)
                        if pk_alt:
                            add_cand(pk_alt, item_obj)
            stats[f"{reg}_keys"], stats[f"{reg}_pts"] = len(keys), len(ext["records"])
            raw_places.extend(ext["places"])
            if reg == "kanto":
                admin_polys = ext["admin_polys"]

    if raw_places:
        seen, uniq = set(), []
        for lat, lng, nm in raw_places:
            pk = (nm, round(lat, 2), round(lng, 2))
            if pk not in seen:
                seen.add(pk)
                uniq.append([lat, lng, nm])
        places = uniq

    if has_k and has_c:
        stats["overpass_skipped"] = True
        print("[INFO] 関東・中部両PBFをローカル取得済のため Overpass Web API をスキップしました")

    final_subs = dict(merged)
    if final_subs:
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        OSM_SUB_COORDS_FILE.write_text(json.dumps({
            "updatedAt": datetime.now(JST).strftime("%Y-%m-%d %H:%M JST"),
            "pbfSources": [p.name for p in pbfs.values() if p],
            "keyCount": len(final_subs), "places": places, "substations": final_subs,
        }, ensure_ascii=False), encoding="utf-8")
    return final_subs, places, admin_polys, stats


def load_or_build_pref_boundaries(pbf_admin_polys: dict) -> dict:
    if PREF_BOUNDARIES_FILE.exists():
        try:
            data = json.loads(PREF_BOUNDARIES_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict) and len(data) >= 10:
                print(f"[INFO] 都県境界ポリゴンキャッシュ読込: {len(data)}都県")
                return data
        except Exception:
            pass
    boundaries = {}
    try:
        r = requests.get(JAPAN_PREF_GEOJSON_URL, timeout=60)
        r.raise_for_status()
        for ft in r.json().get("features", []):
            props = ft.get("properties", {})
            nm = nfkc(props.get("nam_ja") or props.get("name_ja") or props.get("name") or "").strip()
            if nm not in TARGET_PREF_BOUNDARY_NAMES:
                continue
            geom = ft.get("geometry", {})
            coords = geom.get("coordinates", [])
            polys = [coords] if geom.get("type") == "Polygon" else (coords if geom.get("type") == "MultiPolygon" else [])
            plist = []
            for poly in polys:
                if not poly or len(poly[0]) < 4:
                    continue
                so = _simplify_ring([(pt[1], pt[0]) for pt in poly[0]], 0.25)
                holes = [_simplify_ring([(pt[1], pt[0]) for pt in hr], 0.25) for hr in poly[1:] if len(hr) >= 4]
                lats, lngs = [p[0] for p in so], [p[1] for p in so]
                plist.append({"bbox": [min(lats), min(lngs), max(lats), max(lngs)], "outer": so, "holes": holes})
            if plist:
                boundaries[nm] = plist
    except Exception as e:
        print(f"  [WARN] GeoJSON境界取得失敗: {e}")
    for nm, plist in pbf_admin_polys.items():
        if nm not in boundaries and plist:
            boundaries[nm] = [{"bbox": [min(p[0] for p in x["outer"]), min(p[1] for p in x["outer"]), max(p[0] for p in x["outer"]), max(p[1] for p in x["outer"])], "outer": x["outer"], "holes": x.get("holes", [])} for x in plist]
    if boundaries:
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        PREF_BOUNDARIES_FILE.write_text(json.dumps(boundaries, ensure_ascii=False), encoding="utf-8")
    return boundaries


def _pt_in_ring(lat: float, lng: float, ring: list) -> bool:
    inside, j = False, len(ring) - 1
    for i in range(len(ring)):
        yi, xi, yj, xj = ring[i][0], ring[i][1], ring[j][0], ring[j][1]
        if ((yi > lat) != (yj > lat)) and (lng < (xj - xi) * (lat - yi) / ((yj - yi) or 1e-12) + xi):
            inside = not inside
        j = i
    return inside


def _pt_to_ring_km(lat: float, lng: float, ring: list) -> float:
    cos_lat, min_d2 = max(0.2, math.cos(math.radians(lat))), 1e18
    for i in range(len(ring) - 1):
        ax, ay = (ring[i][1] - lng) * 111.32 * cos_lat, (ring[i][0] - lat) * 111.32
        bx, by = (ring[i + 1][1] - lng) * 111.32 * cos_lat, (ring[i + 1][0] - lat) * 111.32
        dx, dy = bx - ax, by - ay
        seg2 = dx * dx + dy * dy
        t = 0.0 if seg2 <= 1e-12 else max(0.0, min(1.0, -(ax * dx + ay * dy) / seg2))
        px, py = ax + t * dx, ay + t * dy
        d2 = px * px + py * py
        if d2 < min_d2:
            min_d2 = d2
    return math.sqrt(min_d2)


def _pt_in_polys(lat: float, lng: float, plist: list) -> tuple:
    min_d = 9999.0
    for poly in plist or []:
        b0, b1, b2, b3 = poly["bbox"]
        if (b0 - 0.1) <= lat <= (b2 + 0.1) and (b1 - 0.1) <= lng <= (b3 + 0.1):
            outer = poly["outer"]
            if _pt_in_ring(lat, lng, outer) and not any(_pt_in_ring(lat, lng, hr) for hr in poly.get("holes", [])):
                return True, round(_pt_to_ring_km(lat, lng, outer), 2)
            min_d = min(min_d, _pt_to_ring_km(lat, lng, outer))
    return False, round(min_d, 2)


def evaluate_pref_guardrail(lat: float, lng: float, target_pref: str, boundaries: dict) -> tuple:
    bkey = pref_to_boundary_key(target_pref)
    polys = boundaries.get(bkey)
    if not polys:
        meta = PREF_META.get(target_pref, PREF_META["群馬県"])
        d = haversine_km(meta["center"][0], meta["center"][1], lat, lng)
        return ("inside" if d <= meta["maxKm"] else "rejected_outside", round(d, 2))
    is_in, d_km = _pt_in_polys(lat, lng, polys)
    if is_in:
        return ("inside", 0.0)
    if d_km > 5.0:
        return ("rejected_outside", d_km)
    if d_km > 1.5:
        for ok, op in boundaries.items():
            if ok != bkey:
                o_in, o_d = _pt_in_polys(lat, lng, op)
                if o_in and o_d >= 1.5:
                    return ("rejected_other_pref", d_km)
    return ("border_buffer", d_km)


def pick_best_osm_coord_with_guardrail(norm_key: str, pref: str, osm_coords: dict, boundaries: dict, raw_name: str = "") -> tuple:
    def filt(cands):
        ins, buf, rej = [], [], 0
        for it in cands:
            if is_non_tepco_substation({"operator": it.get("operator", "")}, it.get("rawName", "")):
                continue
            st, _ = evaluate_pref_guardrail(float(it["lat"]), float(it["lng"]), pref, boundaries)
            (ins if st == "inside" else (buf if st == "border_buffer" else [])).append(it) if st in ("inside", "border_buffer") else None
            if st not in ("inside", "border_buffer"):
                rej += 1
        return ins, buf, rej

    ins, buf, rej = filt(osm_coords.get(norm_key, []))
    mkind = "exact"

    # 第2段：括弧内注記・末尾(局配/配電)を除去したキーで完全一致を試行（例: 新富士(局配) -> 新富士）
    if not ins and not buf:
        alt_key = strip_paren_sub_name(raw_name, norm_key)
        if alt_key:
            ci, cb, cr = filt(osm_coords.get(alt_key, []))
            rej += cr
            if ci or cb:
                ins, buf, mkind = ci, cb, "paren_base"

    # 第3段：都県内ユニークかつ厳格表記揺れ（例：仙石→仙石原）
    if not ins and not buf and len(norm_key) >= 2:
        search_keys = [norm_key]
        ak = strip_paren_sub_name(raw_name, norm_key)
        if ak and len(ak) >= 2:
            search_keys.append(ak)
        sub_c = []
        for sk in search_keys:
            for ck, lst in osm_coords.items():
                if ck == sk + "原" or (ck.endswith(sk) and len(ck) <= len(sk) + 4):
                    ci, cb, cr = filt(lst)
                    rej += cr
                    sub_c.extend(ci or cb)
        uniq = []
        for sc in sub_c:
            if all(haversine_km(float(sc["lat"]), float(sc["lng"]), float(u["lat"]), float(u["lng"])) > 0.5 for u in uniq):
                uniq.append(sc)
        if len(uniq) == 1:
            ins, mkind = sub_c, "alias"

    pool = ins or buf
    if not pool:
        return None, ("rejected_all" if rej > 0 else "no_candidate"), rej, mkind
    clat, clng = PREF_META.get(pref, PREF_META["群馬県"])["center"]
    best = min(pool, key=lambda it: (
        -(1 if it.get("isTepco") else 0),
        -(1 if ((pref == "東京都（23区）" and float(it["lng"]) >= 139.56) or (pref == "東京都（多摩）" and float(it["lng"]) < 139.58)) else 0),
        -(3 if it.get("geomType") in ("area_rel", "area_way") else (2 if it.get("geomType") == "way" else 1)),
        haversine_km(clat, clng, float(it["lat"]), float(it["lng"])),
    ))
    return best, ("inside" if ins else "border_buffer"), rej, mkind


def load_substation_overrides() -> dict:
    if not SUB_OVERRIDES_FILE.exists():
        return {}
    try:
        raw = json.loads(SUB_OVERRIDES_FILE.read_text(encoding="utf-8"))
        out = {}
        for k, v in (raw.items() if isinstance(raw, dict) else []):
            if str(k).startswith(("_", "#")) or ":" not in str(k):
                continue
            pp, np = [x.strip() for x in str(k).split(":", 1)]
            if isinstance(v, dict) and v.get("lat") is not None and v.get("lng") is not None:
                pt = (round(float(v["lat"]), 5), round(float(v["lng"]), 5))
            elif isinstance(v, (list, tuple)) and len(v) >= 2 and v[0] is not None and v[1] is not None:
                pt = (round(float(v[0]), 5), round(float(v[1]), 5))
            else:
                continue
            out[(pp, np)] = pt
            if normalize_sub_name(np):
                out[(pp, normalize_sub_name(np))] = pt
        print(f"[INFO] 手動座標補正辞書読込: {len(out)}キー")
        return out
    except Exception as e:
        print(f"  [WARN] 手動座標補正辞書読込失敗: {e}")
        return {}


def _is_valid_gsi_title(title: str, pref: str, norm_key: str) -> bool:
    b_pref = pref_to_boundary_key(pref)
    t = nfkc(title).strip()
    if not t.startswith(b_pref):
        return False
    rest = t[len(b_pref):]
    if not norm_key or norm_key not in rest:
        return False
    if pref == "東京都（23区）" and "区" not in rest:
        return False
    if pref == "東京都（多摩）" and "区" in rest:
        return False
    return True


def load_gsi_approx_cache() -> dict:
    if not GSI_APPROX_CACHE_FILE.exists():
        return {}
    try:
        raw = json.loads(GSI_APPROX_CACHE_FILE.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return {}
    except Exception:
        return {}

    cleaned, purged = {}, []
    for ck, val in raw.items():
        if val is None:
            cleaned[ck] = None
            continue
        if isinstance(val, dict) and ":" in str(ck):
            pref_p, nk_p = str(ck).split(":", 1)
            title_c = val.get("title", "")
            if _is_valid_gsi_title(title_c, pref_p, nk_p):
                cleaned[ck] = val
            else:
                purged.append((ck, title_c))
        else:
            purged.append((str(ck), str(val)))

    if purged:
        print(f"[INFO] GSI誤キャッシュ自動クレンジング: {len(purged)}件を破棄 (有効残={len(cleaned)}件)")
        for ck, bad_title in purged[:5]:
            print(f"  [CLEANSE] {ck} -> 破棄='{bad_title}'")
    else:
        print(f"[INFO] GSIキャッシュ検証完了: 誤キャッシュ=0件 (読込={len(cleaned)}件)")
    return cleaned


def save_gsi_approx_cache(cache: dict):
    if cache is not None:
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        GSI_APPROX_CACHE_FILE.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")


def lookup_gsi_approx_coord(pref: str, norm_key: str, boundaries: dict, gsi_cache: dict, budget: list):
    ck = f"{pref}:{norm_key}"
    if ck in gsi_cache:
        e = gsi_cache[ck]
        if not e:
            return None
        title_c = e.get("title", "")
        if _is_valid_gsi_title(title_c, pref, norm_key):
            st, _ = evaluate_pref_guardrail(float(e["lat"]), float(e["lng"]), pref, boundaries)
            if st in ("inside", "border_buffer"):
                return (float(e["lat"]), float(e["lng"]), title_c)
        gsi_cache.pop(ck, None)

    if budget[0] <= 0 or len(norm_key) < 2:
        return None
    b_pref = pref_to_boundary_key(pref)
    budget[0] -= 1
    try:
        r = requests.get(GSI_ADDR_SEARCH_URL, params={"q": f"{b_pref} {norm_key}"}, timeout=6)
        r.raise_for_status()
        time.sleep(0.12)
        feats = r.json()
        valid_cands = []
        if isinstance(feats, list):
            for ft in feats:
                coords = ft.get("geometry", {}).get("coordinates", [])
                title = nfkc(ft.get("properties", {}).get("title", ""))
                if len(coords) >= 2 and _is_valid_gsi_title(title, pref, norm_key):
                    lng, lat = round(float(coords[0]), 5), round(float(coords[1]), 5)
                    g_st, _ = evaluate_pref_guardrail(lat, lng, pref, boundaries)
                    if g_st in ("inside", "border_buffer"):
                        rest = title[len(b_pref):]
                        exact_end = 0 if (rest.endswith(norm_key) or rest.endswith(norm_key + "町")) else 1
                        in_prio = 0 if g_st == "inside" else 1
                        valid_cands.append((in_prio, exact_end, len(title), lat, lng, title))
        if valid_cands:
            valid_cands.sort(key=lambda x: (x[0], x[1], x[2]))
            _, _, _, lat, lng, title = valid_cands[0]
            gsi_cache[ck] = {"lat": lat, "lng": lng, "title": title}
            return (lat, lng, title)
        gsi_cache[ck] = None
    except Exception:
        pass
    return None


def resolve_nearest_city(lat: float, lng: float, pref: str, places: list) -> str:
    best_nm, best_d = "", 20.0
    for plat, plng, nm in places:
        d = haversine_km(lat, lng, plat, plng)
        if d < best_d:
            best_d, best_nm = d, nm
    return f"{best_nm}付近" if best_nm else f"{pref}内"
