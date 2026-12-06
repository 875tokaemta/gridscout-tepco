#!/usr/bin/env python3
"""
東京電力パワーグリッド 系統実データ完全紐づけ自動取得スクリプト (v4.8 / 異常値完全駆除＋厳格スコアリング完全版)
- 全13都県 予想潮流CSV＋基幹系統の完全抽出（2〜3行見出し統合＆対象設備(上位系)完全対応）
- ローカルOSM PBF（kanto-latest + chubu-latest山梨/静岡東部BBOX）直接抽出 ＋ 所属都県越境ガードレール
- 物理的サニティチェック：1時間値 |v| > min(運用容量×2.0, 設備容量×1.5) の計測異常・桁ズレを自動除外＆[WARN]ログ出力＋クリーン再集計
- 8,760hクリーンデータの +2.0MW / +2.5MW 直接上乗せシミュレーション ＋ LDC厚み(80%超/70%超時間数) ＋ 12ヶ月統計出力
- スコア・インフレ解消：連続関数（滑らかな1点刻み）＋上位兄弟厳格キャップ(10件+:74点 / 30件+:64点)によりSランク(80+)を約1.5〜3%へ厳選
- 上位系統2段チェック（CSV記載上位の+2MW耐性連動 ＋ 未記載時の同都県内最寄り一次変電所距離参考紐づけ）
- 需要側公式情報＋先行BESS競合の統合手動マスタCSV (data/grid_manual_overlays.csv) 連携
"""
from array import array
import csv
import io
import json
import math
import os
import re
import time
import unicodedata
import urllib.parse
import zipfile
from collections import defaultdict
from datetime import datetime, timezone, timedelta
from pathlib import Path

import requests
from bs4 import BeautifulSoup

try:
    import osmium
    HAS_OSMIUM = True
except Exception:
    HAS_OSMIUM = False

try:
    from curl_cffi import requests as cffi_requests
    HAS_CFFI = True
except Exception:
    HAS_CFFI = False

SCHEMA_VERSION = "1.3-phase1a-strict"
BASE_URL = "https://www.tepco.co.jp/pg/consignment/system/"
OUT_DIR = Path("data")
RAW_DIR = Path("raw_csv")
OUT_JSON = OUT_DIR / "tepco_latest.json"
OUT_CSV = OUT_DIR / "tepco_latest.csv"
OSM_SUB_COORDS_FILE = OUT_DIR / "osm_substation_coords.json"
PREF_BOUNDARIES_FILE = OUT_DIR / "tepco_pref_boundaries.json"
SUB_OVERRIDES_FILE = OUT_DIR / "substation_coord_overrides.json"
GSI_APPROX_CACHE_FILE = OUT_DIR / "gsi_approx_coords.json"
MANUAL_OVERLAYS_CSV = OUT_DIR / "grid_manual_overlays.csv"
JAPAN_PREF_GEOJSON_URL = "https://raw.githubusercontent.com/dataofjapan/land/master/japan.geojson"
GSI_ADDR_SEARCH_URL = "https://msearch.gsi.go.jp/address-search/AddressSearch"

# 山梨県全域＋静岡県富士川以東を包含する中部PBF用軽量バウンディングボックス
CHUBU_BBOX = (34.50, 138.15, 36.20, 139.25)

JST = timezone(timedelta(hours=9))

BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ja,en-US;q=0.9,en;q=0.8",
    "Referer": "https://www.tepco.co.jp/pg/",
    "Connection": "keep-alive",
}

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

DATE_RE = re.compile(r"^\s*(?:20\d{2}[/\-]\d{1,2}[/\-]\d{1,2}|\d{4}年\d{1,2}月\d{1,2}日)")
TIME_RE = re.compile(r"(\d{1,2})\s*[:：時]")
BANK_TOKEN_RE = re.compile(r"(?:^|[\s\-－ー_(（])(\d+(?:\s*[・･,、\-－]\s*\d+)*)\s*B(?:\s*[)）]?)$", re.I)
UPPER_EQUIP_CELL_RE = re.compile(r"(?:66kV|154kV|275kV|500kV)", re.I)
SUB_PREFIX_RE = re.compile(
    r"^(?:東京電力パワーグリッド|東京電力PG|東京電力ホールディングス|東京電力|東電PG|東電|TEPCO(?:PG)?)(?:株式会社|\(株\)|（株）)?",
    re.I,
)
SUB_SUFFIX_RE = re.compile(r"(?:配電用変電所|変電所|開閉所|S/S|SS|変電|変|開|局)$", re.I)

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
    if idx >= 0 and idx < len(row):
        return row[idx].strip()
    return ""


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def smart_get(url: str, timeout: int = 90):
    if HAS_CFFI:
        for imp in ("chrome124", "chrome120", "chrome"):
            try:
                r = cffi_requests.get(url, headers=BROWSER_HEADERS, impersonate=imp, timeout=timeout)
                if r.status_code == 200:
                    return r
            except Exception:
                pass
    s = requests.Session()
    s.headers.update(BROWSER_HEADERS)
    r = s.get(url, timeout=timeout)
    r.raise_for_status()
    return r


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
    if "東京" in clean:
        return "東京都（23区）"
    return default


def normalize_sub_name(name: str) -> str:
    s = nfkc(name).strip()
    if not s:
        return ""
    s = SUB_PREFIX_RE.sub("", s).strip()
    s = re.sub(r"^(?:株式会社|\(株\)|（株）)", "", s).strip()
    s = re.sub(r"[\s　（）()［］\[\]・･\-ー−_]", "", s)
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


def normalize_line_name(name: str) -> str:
    s = nfkc(name)
    s = re.sub(r"[\s　（）()［］\[\]・･\-ー−_]", "", s)
    s = re.sub(r"[0-9・、,]+L$", "", s)
    s = re.sub(r"^(66kV|154kV|275kV|500kV)", "", s, flags=re.I)
    return s


def normalize_equip_id(s: str) -> str:
    return re.sub(r"[\s　]+", "", nfkc(s))


def extract_bank_set(lbl: str):
    m = BANK_TOKEN_RE.search(nfkc(lbl))
    if not m:
        return None
    nums = [int(x) for x in re.findall(r"\d+", m.group(1)) if 1 <= int(x) <= 20]
    return frozenset(nums) if nums else None


def parse_num(val, default: float = 0.0) -> float:
    if val is None:
        return default
    s = re.sub(r"[,，\s　MWmw台バンク回線]", "", nfkc(val))
    m = re.search(r"-?\d+(?:\.\d+)?", s)
    return float(m.group(0)) if m else default


def decode_bytes(b: bytes) -> str:
    for enc in ("cp932", "shift_jis", "utf-8-sig", "utf-8"):
        try:
            return b.decode(enc)
        except UnicodeDecodeError:
            continue
    return b.decode("utf-8", errors="ignore")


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
    sub_type = nfkc(tags.get("substation", "")).lower()
    if sub_type == "traction":
        return True
    op = nfkc(tags.get("operator", ""))
    nm = nfkc(raw_name)
    return any(k in op for k in NON_TEPCO_SUB_KEYWORDS) or any(k in nm for k in NON_TEPCO_SUB_KEYWORDS)


def is_tepco_operator(operator_str: str, raw_name: str) -> bool:
    txt = nfkc(f"{operator_str} {raw_name}")
    return any(k in txt for k in ("東京電力", "東電", "TEPCO"))


def is_substation_tags(tags) -> bool:
    pwr = nfkc(tags.get("power", "")).lower()
    if pwr == "substation":
        return True
    sub_tag = nfkc(tags.get("substation", "")).lower()
    if sub_tag in ("distribution", "minor_distribution", "transmission", "industrial", "converter", "switching"):
        return True
    if pwr == "transformer":
        for tk in ("name", "name:ja", "alt_name", "official_name"):
            if "変電所" in nfkc(tags.get(tk, "")):
                return True
    return False


def compute_ring_centroid(pts: list):
    if not pts:
        return None
    if len(pts) < 3:
        return (round(sum(p[0] for p in pts) / len(pts), 5), round(sum(p[1] for p in pts) / len(pts), 5))
    area2, cx, cy, n = 0.0, 0.0, 0.0, len(pts)
    for i in range(n):
        y0, x0 = pts[i]
        y1, x1 = pts[(i + 1) % n]
        cross = x0 * y1 - x1 * y0
        area2 += cross
        cx += (x0 + x1) * cross
        cy += (y0 + y1) * cross
    if abs(area2) > 1e-12:
        lng, lat = cx / (3.0 * area2), cy / (3.0 * area2)
        if -90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0:
            return (round(lat, 5), round(lng, 5))
    return (round(sum(p[0] for p in pts) / len(pts), 5), round(sum(p[1] for p in pts) / len(pts), 5))


def simplify_ring_km(ring_pts: list, min_step_km: float = 0.25) -> list:
    if len(ring_pts) <= 12:
        return [[round(p[0], 4), round(p[1], 4)] for p in ring_pts]
    out = [[round(ring_pts[0][0], 4), round(ring_pts[0][1], 4)]]
    last_lat, last_lng = ring_pts[0]
    for lat, lng in ring_pts[1:-1]:
        if abs(lat - last_lat) * 111.32 + abs(lng - last_lng) * 90.0 >= min_step_km:
            out.append([round(lat, 4), round(lng, 4)])
            last_lat, last_lng = lat, lng
    out.append([round(ring_pts[-1][0], 4), round(ring_pts[-1][1], 4)])
    if len(out) >= 3 and out[0] != out[-1]:
        out.append(out[0])
    return out


def find_local_pbf_files() -> dict:
    res = {"kanto": None, "chubu": None}
    search_dirs = [Path(".osm_cache"), Path("."), OUT_DIR]
    env_pbf = os.environ.get("OSM_PBF_PATH", "").strip()
    if env_pbf:
        p = Path(env_pbf)
        if p.exists() and p.is_file():
            res["chubu" if "chubu" in p.name.lower() else "kanto"] = p
    for d in search_dirs:
        if not d.exists():
            continue
        if res["kanto"] is None and (d / "kanto-latest.osm.pbf").is_file():
            res["kanto"] = d / "kanto-latest.osm.pbf"
        if res["chubu"] is None and (d / "chubu-latest.osm.pbf").is_file():
            res["chubu"] = d / "chubu-latest.osm.pbf"
    return res


def extract_single_pbf(pbf_path: Path, bbox=None) -> dict:
    if not HAS_OSMIUM or not pbf_path or not pbf_path.exists():
        return {"records": [], "places": [], "admin_polys": {}}

    class SinglePbfExtractor(osmium.SimpleHandler):
        def __init__(self, target_bbox):
            super().__init__()
            self.bbox = target_bbox
            self.nodes, self.areas, self.raw_ways = [], [], []
            self.area_way_ids = set()
            self.places = []
            self.admin_polys = defaultdict(list)

        def _in_bbox(self, lat: float, lng: float) -> bool:
            if not self.bbox:
                return True
            return self.bbox[0] <= lat <= self.bbox[2] and self.bbox[1] <= lng <= self.bbox[3]

        def _extract_names(self, tags) -> list:
            names = []
            for tk in ("name", "name:ja", "official_name", "alt_name", "short_name", "loc_name", "old_name"):
                val = tags.get(tk, "")
                if val:
                    for part in re.split(r"[;；/／]+", val):
                        part = part.strip()
                        if part:
                            names.append(part)
            if not names:
                for tk in ("description", "note"):
                    val = nfkc(tags.get(tk, ""))
                    for m in re.findall(r"([^\s、。,()（）]{2,15}(?:変電所|開閉所))", val):
                        names.append(m)
            return names

        def node(self, n):
            if not n.location.valid():
                return
            lat, lng = round(n.location.lat, 5), round(n.location.lon, 5)
            if not self._in_bbox(lat, lng):
                return
            if n.tags.get("place", "") in ("city", "town", "village"):
                nm = n.tags.get("name", "")
                if nm:
                    self.places.append([lat, lng, nm])
            if is_substation_tags(n.tags):
                names = self._extract_names(n.tags)
                if names and not is_non_tepco_substation(n.tags, names[0]):
                    op = n.tags.get("operator", "")
                    self.nodes.append({
                        "lat": lat, "lng": lng, "names": names,
                        "operator": op, "isTepco": is_tepco_operator(op, names[0]), "geomType": "node",
                    })

        def way(self, w):
            if not is_substation_tags(w.tags):
                return
            names = self._extract_names(w.tags)
            if not names or is_non_tepco_substation(w.tags, names[0]):
                return
            pts = [(nd.lat, nd.lon) for nd in w.nodes if nd.location.valid()]
            c = compute_ring_centroid(pts)
            if c and self._in_bbox(c[0], c[1]):
                op = w.tags.get("operator", "")
                self.raw_ways.append({
                    "wayId": w.id, "lat": c[0], "lng": c[1], "names": names,
                    "operator": op, "isTepco": is_tepco_operator(op, names[0]), "geomType": "way",
                })

        def area(self, a):
            if not self.bbox and a.tags.get("boundary") == "administrative" and a.tags.get("admin_level") == "4":
                nm = nfkc(a.tags.get("name", ""))
                if nm in TARGET_PREF_BOUNDARY_NAMES:
                    for outer in a.outer_rings():
                        pts = [(nd.lat, nd.lon) for nd in outer]
                        if len(pts) >= 4:
                            holes = [
                                simplify_ring_km([(nd.lat, nd.lon) for nd in inner], 0.35)
                                for inner in a.inner_rings(outer)
                            ]
                            self.admin_polys[nm].append({
                                "outer": simplify_ring_km(pts, 0.35),
                                "holes": [h for h in holes if len(h) >= 4],
                            })
                return
            if not is_substation_tags(a.tags):
                return
            names = self._extract_names(a.tags)
            if not names or is_non_tepco_substation(a.tags, names[0]):
                return
            if a.from_way():
                self.area_way_ids.add(a.orig_id())
            ring_pts = []
            for outer in a.outer_rings():
                ring_pts.extend((nd.lat, nd.lon) for nd in outer)
                break
            c = compute_ring_centroid(ring_pts)
            if c and self._in_bbox(c[0], c[1]):
                op = a.tags.get("operator", "")
                self.areas.append({
                    "lat": c[0], "lng": c[1], "names": names, "operator": op,
                    "isTepco": is_tepco_operator(op, names[0]),
                    "geomType": "area_way" if a.from_way() else "area_rel",
                })

    print(f"[INFO] ローカルPBF解析中: {pbf_path} ({pbf_path.stat().st_size / (1024*1024):.1f} MB, bbox={bbox or '全域'})")
    h = SinglePbfExtractor(bbox)
    try:
        h.apply_file(str(pbf_path), locations=True, idx="flex_mem")
    except Exception as e:
        print(f"  [WARN] PBF解析警告 ({pbf_path.name}): {e}")

    combined = list(h.areas) + [w for w in h.raw_ways if w["wayId"] not in h.area_way_ids] + list(h.nodes)
    return {"records": combined, "places": h.places, "admin_polys": dict(h.admin_polys)}


def fetch_overpass_substation_coords(bboxes: list) -> dict:
    endpoints = [
        "https://overpass-api.de/api/interpreter",
        "https://overpass.kumi.systems/api/interpreter",
        "https://lz4.overpass-api.de/api/interpreter",
    ]
    osm_headers = {"User-Agent": "GridScout66kV/1.2 (https://github.com/875tokaemta/gridscout-tepco)", "Accept": "application/json"}
    coords = defaultdict(list)
    for bbox in bboxes:
        query = (
            f'[out:json][timeout:45];(node["power"="substation"]["name"]({bbox});'
            f'way["power"="substation"]["name"]({bbox});relation["power"="substation"]["name"]({bbox}););out center;'
        )
        for ep in endpoints:
            try:
                res = requests.post(ep, data={"data": query}, headers=osm_headers, timeout=50)
                res.raise_for_status()
                for el in res.json().get("elements", []):
                    tags = el.get("tags", {})
                    name = tags.get("name", "")
                    lat = el.get("lat") or el.get("center", {}).get("lat")
                    lng = el.get("lon") or el.get("center", {}).get("lon")
                    if not (name and lat and lng) or is_non_tepco_substation(tags, name):
                        continue
                    op = tags.get("operator", "")
                    pt = {
                        "lat": round(float(lat), 5), "lng": round(float(lng), 5),
                        "rawName": name, "operator": op,
                        "isTepco": is_tepco_operator(op, name), "geomType": f"overpass_{el.get('type', 'node')}",
                    }
                    for tk in ("name", "alt_name", "official_name", "short_name"):
                        for part in re.split(r"[;；/／]+", tags.get(tk, "")):
                            nk = normalize_sub_name(part)
                            if nk and all(haversine_km(pt["lat"], pt["lng"], c["lat"], c["lng"]) > 0.5 for c in coords[nk]):
                                coords[nk].append(pt)
                break
            except Exception as e:
                print(f"  [WARN] Overpassフォールバック失敗 ({ep}): {e}")
        time.sleep(1.0)
    return dict(coords)


def load_or_build_osm_coords() -> tuple:
    cached_subs, cached_places = {}, []
    if OSM_SUB_COORDS_FILE.exists():
        try:
            raw = json.loads(OSM_SUB_COORDS_FILE.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and "substations" in raw:
                cached_subs = raw.get("substations", {})
                cached_places = raw.get("places", [])
            elif isinstance(raw, dict):
                cached_subs = raw
            print(f"[INFO] 既存OSM座標キャッシュ読込: {len(cached_subs)}キー")
        except Exception as e:
            print(f"  [WARN] OSMキャッシュ読込失敗: {e}")

    pbfs = find_local_pbf_files()
    merged_subs = defaultdict(list)
    places = list(cached_places)
    pbf_admin_polys = {}
    pbf_stats = {"kanto_keys": 0, "kanto_pts": 0, "chubu_keys": 0, "chubu_pts": 0, "overpass_skipped": False}
    prio_map = {"area_rel": 3, "area_way": 3, "way": 2, "node": 1}

    def add_candidate(target_dict, norm_key: str, item: dict):
        lst = target_dict[norm_key]
        for idx, ex in enumerate(lst):
            if haversine_km(ex["lat"], ex["lng"], item["lat"], item["lng"]) <= 0.5:
                ex_sc = (10 if ex.get("isTepco") else 0) + prio_map.get(ex.get("geomType", "node"), 1)
                nw_sc = (10 if item.get("isTepco") else 0) + prio_map.get(item.get("geomType", "node"), 1)
                if nw_sc > ex_sc:
                    lst[idx] = item
                return
        lst.append(item)

    has_kanto = bool(pbfs["kanto"] and HAS_OSMIUM)
    has_chubu = bool(pbfs["chubu"] and HAS_OSMIUM)

    if not (has_kanto and has_chubu):
        for k, lst in cached_subs.items():
            nk = normalize_sub_name(k)
            if nk and isinstance(lst, list):
                for item in lst:
                    if isinstance(item, dict) and "lat" in item and "lng" in item:
                        if not is_non_tepco_substation({"operator": item.get("operator", "")}, item.get("rawName", "")):
                            add_candidate(merged_subs, nk, item)

    raw_places_all = []
    if has_kanto:
        ext_k = extract_single_pbf(pbfs["kanto"], bbox=None)
        k_keys = set()
        for rec in ext_k["records"]:
            for nm in rec["names"]:
                nk = normalize_sub_name(nm)
                if nk:
                    k_keys.add(nk)
                    add_candidate(merged_subs, nk, {
                        "lat": rec["lat"], "lng": rec["lng"], "rawName": nm,
                        "operator": rec["operator"], "isTepco": rec["isTepco"], "geomType": rec["geomType"],
                    })
        pbf_stats["kanto_keys"] = len(k_keys)
        pbf_stats["kanto_pts"] = len(ext_k["records"])
        raw_places_all.extend(ext_k["places"])
        pbf_admin_polys = ext_k["admin_polys"]
        del ext_k

    if has_chubu:
        ext_c = extract_single_pbf(pbfs["chubu"], bbox=CHUBU_BBOX)
        c_keys = set()
        for rec in ext_c["records"]:
            for nm in rec["names"]:
                nk = normalize_sub_name(nm)
                if nk:
                    c_keys.add(nk)
                    add_candidate(merged_subs, nk, {
                        "lat": rec["lat"], "lng": rec["lng"], "rawName": nm,
                        "operator": rec["operator"], "isTepco": rec["isTepco"], "geomType": rec["geomType"],
                    })
        pbf_stats["chubu_keys"] = len(c_keys)
        pbf_stats["chubu_pts"] = len(ext_c["records"])
        raw_places_all.extend(ext_c["places"])
        del ext_c

    if raw_places_all:
        seen_pl, uniq_pl = set(), []
        for lat, lng, nm in raw_places_all:
            pk = (nm, round(lat, 2), round(lng, 2))
            if pk not in seen_pl:
                seen_pl.add(pk)
                uniq_pl.append([lat, lng, nm])
        places = uniq_pl

    if has_kanto and has_chubu:
        pbf_stats["overpass_skipped"] = True
        print("[INFO] 関東・中部両PBFをローカル取得済のため Overpass Web API フォールバックをスキップしました")
    elif has_kanto and not has_chubu:
        y_s_cnt = sum(
            1 for lst in merged_subs.values() for c in lst
            if 34.60 <= float(c["lat"]) <= 35.95 and 138.20 <= float(c["lng"]) <= 139.15
        )
        if y_s_cnt < 15:
            print(f"[INFO] 中部PBF未配置のため狭域Overpass補完を試行 (現状={y_s_cnt}件)...")
            extra = fetch_overpass_substation_coords(["34.60,138.25,35.92,139.15"])
            for nk, lst in extra.items():
                for item in lst:
                    add_candidate(merged_subs, nk, item)
    elif not merged_subs:
        print("[WARN] ローカルPBFもキャッシュも見つからないため Overpass 最終フォールバックを実行します")
        fb = fetch_overpass_substation_coords(["34.60,137.80,36.10,141.00", "36.10,137.80,38.00,141.10"])
        for nk, lst in fb.items():
            for item in lst:
                add_candidate(merged_subs, nk, item)

    final_subs = dict(merged_subs)
    if final_subs:
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        payload = {
            "updatedAt": datetime.now(JST).strftime("%Y-%m-%d %H:%M JST"),
            "pbfSources": [p.name for p in pbfs.values() if p],
            "keyCount": len(final_subs),
            "places": places,
            "substations": final_subs,
        }
        OSM_SUB_COORDS_FILE.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    return final_subs, places, pbf_admin_polys, pbf_stats


def build_ring_bbox(pts: list) -> list:
    lats, lngs = [p[0] for p in pts], [p[1] for p in pts]
    return [min(lats), min(lngs), max(lats), max(lngs)]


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
    print(f"[INFO] 都道府県境界GeoJSON取得中: {JAPAN_PREF_GEOJSON_URL}")
    try:
        r = requests.get(JAPAN_PREF_GEOJSON_URL, timeout=60)
        r.raise_for_status()
        for feat in r.json().get("features", []):
            props = feat.get("properties", {})
            nm = nfkc(props.get("nam_ja") or props.get("name_ja") or props.get("name") or "").strip()
            if nm not in TARGET_PREF_BOUNDARY_NAMES:
                continue
            geom = feat.get("geometry", {})
            coords = geom.get("coordinates", [])
            polys_raw = [coords] if geom.get("type") == "Polygon" else (coords if geom.get("type") == "MultiPolygon" else [])
            poly_list = []
            for poly in polys_raw:
                if not poly or len(poly[0]) < 4:
                    continue
                simp_outer = simplify_ring_km([(pt[1], pt[0]) for pt in poly[0]], 0.25)
                holes = [simplify_ring_km([(pt[1], pt[0]) for pt in hr], 0.25) for hr in poly[1:] if len(hr) >= 4]
                poly_list.append({"bbox": build_ring_bbox(simp_outer), "outer": simp_outer, "holes": holes})
            if poly_list:
                boundaries[nm] = poly_list
        print(f"[INFO] GeoJSONから都県境界を抽出: {len(boundaries)}都県")
    except Exception as e:
        print(f"  [WARN] GeoJSON境界取得失敗: {e}")

    for nm, plist in pbf_admin_polys.items():
        if nm not in boundaries and plist:
            boundaries[nm] = [
                {"bbox": build_ring_bbox(p["outer"]), "outer": p["outer"], "holes": p.get("holes", [])}
                for p in plist
            ]
    if boundaries:
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        PREF_BOUNDARIES_FILE.write_text(json.dumps(boundaries, ensure_ascii=False), encoding="utf-8")
    return boundaries


def point_in_ring(lat: float, lng: float, ring: list) -> bool:
    inside, n = False, len(ring)
    j = n - 1
    for i in range(n):
        yi, xi = ring[i]
        yj, xj = ring[j]
        if ((yi > lat) != (yj > lat)) and (lng < (xj - xi) * (lat - yi) / ((yj - yi) or 1e-12) + xi):
            inside = not inside
        j = i
    return inside


def point_to_ring_min_km(lat: float, lng: float, ring: list) -> float:
    cos_lat = max(0.2, math.cos(math.radians(lat)))
    min_d2 = 1e18
    for i in range(len(ring) - 1):
        y1, x1 = ring[i]
        y2, x2 = ring[i + 1]
        ax, ay = (x1 - lng) * 111.32 * cos_lat, (y1 - lat) * 111.32
        bx, by = (x2 - lng) * 111.32 * cos_lat, (y2 - lat) * 111.32
        dx, dy = bx - ax, by - ay
        seg2 = dx * dx + dy * dy
        if seg2 <= 1e-12:
            d2 = ax * ax + ay * ay
        else:
            t = max(0.0, min(1.0, -(ax * dx + ay * dy) / seg2))
            px, py = ax + t * dx, ay + t * dy
            d2 = px * px + py * py
        if d2 < min_d2:
            min_d2 = d2
    return math.sqrt(min_d2)


def point_in_pref_polygons(lat: float, lng: float, poly_list: list) -> tuple:
    if not poly_list:
        return False, 9999.0
    min_dist = 9999.0
    for poly in poly_list:
        bmin_lat, bmin_lng, bmax_lat, bmax_lng = poly["bbox"]
        if (bmin_lat - 0.10) <= lat <= (bmax_lat + 0.10) and (bmin_lng - 0.10) <= lng <= (bmax_lng + 0.10):
            outer = poly["outer"]
            if point_in_ring(lat, lng, outer):
                if not any(point_in_ring(lat, lng, hr) for hr in poly.get("holes", [])):
                    return True, round(point_to_ring_min_km(lat, lng, outer), 2)
            d = point_to_ring_min_km(lat, lng, outer)
            if d < min_dist:
                min_dist = d
    return False, round(min_dist, 2)


def pref_to_boundary_key(pref: str) -> str:
    return "東京都" if pref.startswith("東京都") else pref


def evaluate_pref_guardrail(lat: float, lng: float, target_pref: str, boundaries: dict) -> tuple:
    bkey = pref_to_boundary_key(target_pref)
    target_polys = boundaries.get(bkey)
    if not target_polys:
        meta = PREF_META.get(target_pref, PREF_META["群馬県"])
        d = haversine_km(meta["center"][0], meta["center"][1], lat, lng)
        return ("inside" if d <= meta.get("maxKm", 95) else "rejected_outside", round(d, 2))

    is_in, d_km = point_in_pref_polygons(lat, lng, target_polys)
    if is_in:
        return ("inside", 0.0)
    if d_km > 5.0:
        return ("rejected_outside", d_km)
    if d_km > 1.5:
        for other_key, other_polys in boundaries.items():
            if other_key == bkey:
                continue
            other_in, other_edge_d = point_in_pref_polygons(lat, lng, other_polys)
            if other_in and other_edge_d >= 1.5:
                return ("rejected_other_pref", d_km)
    return ("border_buffer", d_km)


def load_substation_overrides() -> dict:
    if not SUB_OVERRIDES_FILE.exists():
        return {}
    try:
        raw = json.loads(SUB_OVERRIDES_FILE.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return {}
        out = {}
        for k, v in raw.items():
            if str(k).startswith(("_", "#")) or ":" not in str(k):
                continue
            pref_part, name_part = str(k).split(":", 1)
            pref_part, name_part = pref_part.strip(), name_part.strip()
            nk = normalize_sub_name(name_part)
            if isinstance(v, dict) and v.get("lat") is not None and v.get("lng") is not None:
                lat, lng = float(v["lat"]), float(v["lng"])
            elif isinstance(v, (list, tuple)) and len(v) >= 2 and v[0] is not None and v[1] is not None:
                lat, lng = float(v[0]), float(v[1])
            else:
                continue
            out[(pref_part, name_part)] = (round(lat, 5), round(lng, 5))
            if nk:
                out[(pref_part, nk)] = (round(lat, 5), round(lng, 5))
        print(f"[INFO] 手動座標補正辞書読込: {len(out)}キー")
        return out
    except Exception as e:
        print(f"  [WARN] 手動座標補正辞書読込失敗: {e}")
        return {}


def load_manual_overlays() -> dict:
    if not MANUAL_OVERLAYS_CSV.exists():
        return {}
    try:
        txt = decode_bytes(MANUAL_OVERLAYS_CSV.read_bytes()).strip()
        if not txt:
            return {}
        reader = csv.DictReader(io.StringIO(txt))
        overlays = {}
        cnt = 0
        for row in reader:
            norm_row = {str(k or "").strip().lower(): str(v or "").strip() for k, v in row.items()}
            pref_raw = norm_row.get("prefecture", "")
            sub_raw = norm_row.get("substation_name", "")
            if not pref_raw or not sub_raw or pref_raw.startswith("#"):
                continue
            nk = normalize_sub_name(sub_raw)
            if not nk:
                continue
            wz = norm_row.get("welcome_zone_status", "unknown").lower()
            if wz not in ("early", "conditional", "tight", "unknown"):
                wz = "unknown"
            try:
                bess_cnt = max(0, int(parse_num(norm_row.get("competing_bess_count", "0"), 0)))
            except Exception:
                bess_cnt = 0
            rec = {
                "welcomeZoneStatus": wz,
                "expansionPlanNote": norm_row.get("expansion_plan_note", ""),
                "competingBessCount": bess_cnt,
                "competingDcNote": norm_row.get("competing_dc_note", ""),
                "manualPenaltyNote": norm_row.get("manual_penalty_note", ""),
            }
            p_bkey = pref_to_boundary_key(pref_raw)
            overlays[(pref_raw, nk)] = rec
            overlays[(p_bkey, nk)] = rec
            cnt += 1
        if cnt > 0:
            print(f"[INFO] 需要側・BESS競合手動オーバーレイCSV読込: {cnt}件 ({MANUAL_OVERLAYS_CSV})")
        return overlays
    except Exception as e:
        print(f"  [WARN] 手動オーバーレイCSV読込警告: {e}")
        return {}


def load_gsi_approx_cache() -> dict:
    if GSI_APPROX_CACHE_FILE.exists():
        try:
            data = json.loads(GSI_APPROX_CACHE_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}


def save_gsi_approx_cache(cache: dict):
    if cache:
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        GSI_APPROX_CACHE_FILE.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")


def lookup_gsi_approx_coord(pref: str, norm_key: str, boundaries: dict, gsi_cache: dict, api_budget: list):
    cache_key = f"{pref}:{norm_key}"
    if cache_key in gsi_cache:
        entry = gsi_cache[cache_key]
        if not entry:
            return None
        lat, lng = float(entry["lat"]), float(entry["lng"])
        g_st, _ = evaluate_pref_guardrail(lat, lng, pref, boundaries)
        return (lat, lng, entry.get("title", "")) if g_st in ("inside", "border_buffer") else None

    if api_budget[0] <= 0 or len(norm_key) < 2:
        return None
    b_pref = pref_to_boundary_key(pref)
    api_budget[0] -= 1
    try:
        r = requests.get(GSI_ADDR_SEARCH_URL, params={"q": f"{b_pref} {norm_key}"}, timeout=6)
        r.raise_for_status()
        time.sleep(0.12)
        feats = r.json()
        if isinstance(feats, list):
            for ft in feats:
                coords = ft.get("geometry", {}).get("coordinates", [])
                title = nfkc(ft.get("properties", {}).get("title", ""))
                if len(coords) < 2 or not title.startswith(b_pref):
                    continue
                lng, lat = round(float(coords[0]), 5), round(float(coords[1]), 5)
                g_st, _ = evaluate_pref_guardrail(lat, lng, pref, boundaries)
                if g_st in ("inside", "border_buffer"):
                    gsi_cache[cache_key] = {"lat": lat, "lng": lng, "title": title}
                    return (lat, lng, title)
        gsi_cache[cache_key] = None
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


def pick_best_osm_coord_with_guardrail(norm_key: str, pref: str, osm_coords: dict, boundaries: dict) -> tuple:
    def filter_pool(cands):
        ins, buf, rej = [], [], 0
        for item in cands:
            if is_non_tepco_substation({"operator": item.get("operator", "")}, item.get("rawName", "")):
                continue
            g_st, _ = evaluate_pref_guardrail(float(item["lat"]), float(item["lng"]), pref, boundaries)
            if g_st == "inside":
                ins.append(item)
            elif g_st == "border_buffer":
                buf.append(item)
            else:
                rej += 1
        return ins, buf, rej

    pts = osm_coords.get(norm_key, [])
    inside_cands, buffer_cands, rejected_cnt = filter_pool(pts)
    match_kind = "exact"

    if not inside_cands and not buffer_cands and len(norm_key) >= 2:
        sub_cands = []
        for cand_k, lst in osm_coords.items():
            if cand_k == norm_key + "原" or (cand_k.endswith(norm_key) and len(cand_k) <= len(norm_key) + 4):
                c_in, c_buf, c_rej = filter_pool(lst)
                rejected_cnt += c_rej
                sub_cands.extend(c_in or c_buf)
        uniq_locs = []
        for sc in sub_cands:
            if all(haversine_km(float(sc["lat"]), float(sc["lng"]), float(u["lat"]), float(u["lng"])) > 0.5 for u in uniq_locs):
                uniq_locs.append(sc)
        if len(uniq_locs) == 1:
            inside_cands = sub_cands
            match_kind = "alias"

    pool = inside_cands if inside_cands else buffer_cands
    if not pool:
        return None, ("rejected_all" if rejected_cnt > 0 else "no_candidate"), rejected_cnt, match_kind

    c_lat, c_lng = PREF_META.get(pref, PREF_META["群馬県"])["center"]

    def score_item(it):
        is_tepco = 1 if it.get("isTepco") else 0
        g_prio = 3 if it.get("geomType") in ("area_rel", "area_way") else (2 if it.get("geomType") == "way" else 1)
        tama_bonus = 1 if ((pref == "東京都（23区）" and float(it["lng"]) >= 139.56) or (pref == "東京都（多摩）" and float(it["lng"]) < 139.58)) else 0
        return (-is_tepco, -tama_bonus, -g_prio, haversine_km(c_lat, c_lng, float(it["lat"]), float(it["lng"])))

    best = min(pool, key=score_item)
    return best, ("inside" if inside_cands else "border_buffer"), rejected_cnt, match_kind


def detect_volt_from_url(url_low: str) -> str:
    if "66kv" in url_low or "_66" in url_low:
        return "66kV"
    if "154kv" in url_low or "_154" in url_low:
        return "154kV"
    if "kikan" in url_low or "275" in url_low or "500" in url_low:
        return "275kV"
    return "unknown"


def fetch_tepco_links() -> dict:
    res = smart_get(BASE_URL, timeout=45)
    soup = BeautifulSoup(decode_bytes(res.content), "html.parser")

    forecast_pref, forecast_trunk, actual_zips = [], [], []
    seen = set()
    pref_words = ["東京", "神奈川", "埼玉", "千葉", "茨城", "栃木", "群馬", "山梨", "静岡", "福島", "長野", "新潟"]

    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        txt = re.sub(r"\s+", " ", a.get_text(" ", strip=True))
        full_url = urllib.parse.urljoin(BASE_URL, href)
        path_low = urllib.parse.urlparse(full_url).path.lower()
        url_low = full_url.lower()
        if full_url in seen:
            continue

        is_zip = path_low.endswith(".zip") or ".zip" in url_low
        is_csv = path_low.endswith(".csv") or ".csv" in url_low
        if not (is_zip or is_csv):
            continue
        if any(ng in txt for ng in ("作業停止", "インピーダンス", "短絡")):
            continue
        if any(ng in path_low for ng in ("teishi", "stop", "impedance")):
            continue

        seen.add(full_url)

        if "潮流実績" in txt or "tyouryu" in url_low or "jisseki" in url_low:
            actual_zips.append({"label": txt, "url": full_url, "volt": detect_volt_from_url(url_low)})
        elif "yosochoryu" in url_low or "予想潮流" in txt or "csv" in txt.lower():
            if "基幹" in txt or "kikan" in url_low:
                forecast_trunk.append({"label": txt, "url": full_url})
            elif any(k in txt for k in pref_words) or any(en in url_low for _, en in ALL_PREF_KEYWORDS) or "tokyo" in url_low or "tama" in url_low:
                forecast_pref.append({"label": txt, "url": full_url})

    return {"forecast_pref": forecast_pref, "forecast_trunk": forecast_trunk, "actual_zips": actual_zips}


def aggregate_signed_hourly(months, hours, signed_vals, scale: float = 1.0, phys_limit_mw=None):
    """符号確定済みの8,760時間配列から、物理サニティチェック(|v| <= phys_limit_mw)を通して全統計量をクリーン集計"""
    fwd_vals, rev_vals, evening_vals = [], [], []
    m_fwd, m_rev = [0.0] * 12, [0.0] * 12
    m_sum, m_cnt = [0.0] * 12, [0] * 12
    sum_day_max, win_night_max = 0.0, 0.0
    summer_vals, winter_vals = [], []
    shoulder_day_rev_max, shoulder_day_rev_hrs = 0.0, 0
    clean_hourly = array("f")
    outlier_cnt = 0
    outlier_max_abs = 0.0
    total_cnt = len(signed_vals)

    for i in range(total_cnt):
        m = months[i]
        h = hours[i]
        v = float(signed_vals[i]) * scale
        av = abs(v)
        if phys_limit_mw is not None and av > phys_limit_mw:
            outlier_cnt += 1
            if av > outlier_max_abs:
                outlier_max_abs = av
            continue
        clean_hourly.append(v)
        mi = min(11, max(0, m - 1))
        m_sum[mi] += v
        m_cnt[mi] += 1
        if m in (7, 8, 9):
            summer_vals.append(max(0.0, v))
        elif m in (12, 1, 2):
            winter_vals.append(max(0.0, v))
        if v >= 0.0:
            fwd_vals.append(v)
            if v > m_fwd[mi]:
                m_fwd[mi] = v
            if h >= 18 or h <= 5:
                evening_vals.append(v)
            if m in (7, 8, 9) and 10 <= h <= 16 and v > sum_day_max:
                sum_day_max = v
            if m in (12, 1, 2) and 17 <= h <= 22 and v > win_night_max:
                win_night_max = v
        else:
            rv = -v
            rev_vals.append(rv)
            if rv > m_rev[mi]:
                m_rev[mi] = rv
            if m in (3, 4, 5, 9, 10, 11) and 9 <= h <= 15:
                shoulder_day_rev_hrs += 1
                if rv > shoulder_day_rev_max:
                    shoulder_day_rev_max = rv

    if len(clean_hourly) < 24 or (not fwd_vals and not rev_vals):
        return None

    fwd_sorted = sorted(fwd_vals) if fwd_vals else [0.0]
    n_f = len(fwd_sorted)
    peak_fwd = fwd_sorted[-1]
    p99_fwd = fwd_sorted[min(n_f - 1, int(n_f * 0.99))] if n_f > 50 else peak_fwd
    p95_fwd = fwd_sorted[min(n_f - 1, int(n_f * 0.95))] if n_f > 20 else peak_fwd
    p50_fwd = fwd_sorted[n_f // 2]

    if evening_vals:
        ev_sorted = sorted(evening_vals)
        n_e = len(ev_sorted)
        evening_max = ev_sorted[-1]
        evening_p99 = ev_sorted[min(n_e - 1, int(n_e * 0.99))] if n_e > 30 else evening_max
    else:
        evening_max = peak_fwd
        evening_p99 = p99_fwd

    peak_rev = max(rev_vals) if rev_vals else 0.0

    shoulder_peaks = [m_fwd[idx] for idx in (3, 4, 9, 10) if m_fwd[idx] > 0.1]
    if len(shoulder_peaks) >= 2 and p99_fwd > 0:
        shoulder_avg = sum(shoulder_peaks) / len(shoulder_peaks)
        seasonal_stress = round(min(1.60, max(1.00, p99_fwd / shoulder_avg)), 2)
    else:
        seasonal_stress = 1.15

    if sum_day_max > win_night_max * 1.12 and sum_day_max > 0:
        peak_profile = "day_summer"
    elif win_night_max > sum_day_max * 1.12 and win_night_max > 0:
        peak_profile = "night_winter"
    else:
        peak_profile = "balanced"

    m_avg = [round(m_sum[i] / m_cnt[i], 2) if m_cnt[i] > 0 else 0.0 for i in range(12)]
    seasonal_summary = {
        "summerPeakMW": round(max(summer_vals), 2) if summer_vals else 0.0,
        "summerAvgMW": round(sum(summer_vals) / len(summer_vals), 2) if summer_vals else 0.0,
        "winterPeakMW": round(max(winter_vals), 2) if winter_vals else 0.0,
        "winterAvgMW": round(sum(winter_vals) / len(winter_vals), 2) if winter_vals else 0.0,
        "shoulderDayMaxReverseMW": round(shoulder_day_rev_max, 2),
        "shoulderDayReverseHours": shoulder_day_rev_hrs,
    }

    return {
        "hours": len(clean_hourly),
        "totalRawHours": total_cnt,
        "outlierCount": outlier_cnt,
        "outlierMaxAbsMW": round(outlier_max_abs, 2),
        "peakForwardMW": round(peak_fwd, 2),
        "p99ForwardMW": round(p99_fwd, 2),
        "p95ForwardMW": round(p95_fwd, 2),
        "p50ForwardMW": round(p50_fwd, 2),
        "eveningPeakMW": round(evening_max, 2),
        "eveningP99MW": round(evening_p99, 2),
        "peakReverseMW": round(peak_rev, 2),
        "seasonalStress": seasonal_stress,
        "peakProfile": peak_profile,
        "reverseHeavy": peak_rev >= max(1.0, p99_fwd * 0.65),
        "monthlyForwardMax": [round(x, 2) for x in m_fwd],
        "monthlyReverseMax": [round(x, 2) for x in m_rev],
        "monthlyAvgMW": m_avg,
        "seasonalSummary": seasonal_summary,
        "cleanHourly": clean_hourly,
    }


def summarize_series(vals_by_meta: list, col_label: str, covered_banks=None):
    if len(vals_by_meta) < 24:
        return None

    # 外れ値で符号反転しないよう夜間「中央値」で順逆符号を判定
    night_vals = [v for (m, h, v) in vals_by_meta if 19 <= h <= 22]
    if len(night_vals) < 10:
        night_vals = [v for (m, h, v) in vals_by_meta if h >= 19 or h <= 4]
    if night_vals:
        nv_sorted = sorted(night_vals)
        night_med = nv_sorted[len(nv_sorted) // 2]
    else:
        night_med = 0.0
    sign = -1.0 if night_med < -0.05 else 1.0

    months = array("B", (min(12, max(1, m)) for (m, _, _) in vals_by_meta))
    hours = array("B", (min(23, max(0, h)) for (_, h, _) in vals_by_meta))
    signed_vals = array("f", (raw_v * sign for (_, _, raw_v) in vals_by_meta))

    agg = aggregate_signed_hourly(months, hours, signed_vals, scale=1.0, phys_limit_mw=5000.0)
    if not agg:
        return None

    return {
        "colLabel": nfkc(col_label),
        "hours": agg["hours"],
        "signDetected": "+" if sign > 0 else "-",
        "peakForwardMW": agg["peakForwardMW"],
        "p99ForwardMW": agg["p99ForwardMW"],
        "p95ForwardMW": agg["p95ForwardMW"],
        "p50ForwardMW": agg["p50ForwardMW"],
        "eveningPeakMW": agg["eveningPeakMW"],
        "eveningP99MW": agg["eveningP99MW"],
        "peakReverseMW": agg["peakReverseMW"],
        "seasonalStress": agg["seasonalStress"],
        "peakProfile": agg["peakProfile"],
        "reverseHeavy": agg["reverseHeavy"],
        "monthlyForwardMax": agg["monthlyForwardMax"],
        "monthlyReverseMax": agg["monthlyReverseMax"],
        "monthlyAvgMW": agg["monthlyAvgMW"],
        "seasonalSummary": agg["seasonalSummary"],
        "coveredBanks": covered_banks,
        "_months": months,
        "_hours": hours,
        "_hourly": signed_vals,
    }


def parse_actual_flow_csv(raw_bytes: bytes, fname: str, volt: str, flow_index: dict) -> int:
    text = decode_bytes(raw_bytes)
    lines = text.splitlines()
    if len(lines) < 30:
        return 0

    reader = csv.reader(lines)
    rows = []
    data_start = -1
    for i, r in enumerate(reader):
        if i < 25 and r:
            if DATE_RE.match(get_cell(r, 0)) or DATE_RE.match(get_cell(r, 1)):
                data_start = i
                rows.append(r)
                break
        rows.append(r)

    if data_start < 1:
        return 0

    header_rows = rows[:data_start]
    first_data = rows[data_start]
    date_col = 0 if DATE_RE.match(get_cell(first_data, 0)) else 1
    time_col = (date_col + 1) if TIME_RE.search(get_cell(first_data, date_col + 1)) else -1
    val_start_col = (time_col + 1) if time_col >= 0 else (date_col + 1)

    max_cols = max(len(hr) for hr in header_rows)
    col_labels = {}
    for c in range(val_start_col, max_cols):
        parts = []
        for hr in header_rows:
            cell = get_cell(hr, c)
            if cell and cell not in ("MW", "kW", "[MW]", "(MW)", "実績", "潮流", "合計"):
                parts.append(cell)
        label = nfkc(" ".join(parts).strip())
        if label:
            col_labels[c] = label

    col_series = {c: [] for c in col_labels}
    bank_candidates = defaultdict(list)

    for c, lbl in col_labels.items():
        if "線" in lbl:
            continue
        bset = extract_bank_set(lbl)
        if not bset:
            continue
        sub_part = re.split(r"[\s\-－ー_]", lbl)[0]
        skey = normalize_sub_name(sub_part)
        if skey:
            bank_candidates[skey].append((c, bset, lbl))

    selected_bank_groups = {}
    for skey, cand_list in bank_candidates.items():
        cand_sorted = sorted(cand_list, key=lambda x: (-len(x[1]), min(x[1])))
        used_banks = set()
        chosen_cols = []
        chosen_labels = []
        for c, bset, lbl in cand_sorted:
            if not (bset & used_banks):
                used_banks.update(bset)
                chosen_cols.append(c)
                chosen_labels.append(lbl)
        if chosen_cols:
            selected_bank_groups[skey] = {
                "cols": chosen_cols,
                "covered_count": len(used_banks),
                "label": " + ".join(chosen_labels) if len(chosen_labels) > 1 else chosen_labels[0],
            }

    bank_group_series = {skey: [] for skey in selected_bank_groups}

    def process_data_row(r):
        if len(r) <= val_start_col:
            return
        d_str = get_cell(r, date_col)
        mm = re.search(r"[/\-年](\d{1,2})[/\-月]", d_str)
        month = int(mm.group(1)) if mm else 1
        t_str = get_cell(r, time_col) if time_col >= 0 else d_str
        hm = TIME_RE.search(t_str)
        hour = int(hm.group(1)) if hm else 12

        row_nums = {}
        for c in col_labels:
            s = get_cell(r, c)
            if s and s not in ("-", "－", "―"):
                try:
                    v = float(s)
                    col_series[c].append((month, hour, v))
                    row_nums[c] = v
                except ValueError:
                    pass

        for skey, info in selected_bank_groups.items():
            cols = info["cols"]
            vals = [row_nums[c] for c in cols if c in row_nums]
            if len(vals) == len(cols):
                bank_group_series[skey].append((month, hour, sum(vals)))

    process_data_row(first_data)
    for r in reader:
        process_data_row(r)

    pref_hint = detect_pref(fname, default="")
    registered = 0
    volt_prio = {"66kV": 3, "154kV": 2, "275kV": 1, "unknown": 0}.get(volt, 0)

    def register_sub(skey: str, st: dict, prio: int):
        st["prio"] = prio
        for key_dict, k in ((flow_index["by_sub"], (pref_hint, skey)), (flow_index["by_sub_any"], skey)):
            prev = key_dict.get(k)
            if not prev or prio > prev.get("prio", 0):
                key_dict[k] = st

    for skey, info in selected_bank_groups.items():
        series = bank_group_series[skey]
        disp_lbl = info["label"] if len(info["cols"]) == 1 else f"{skey}(変) 合算({info['covered_count']}B)"
        st = summarize_series(series, disp_lbl, covered_banks=info["covered_count"])
        if st:
            st["volt"] = volt
            prio_bonus = 6 if info["covered_count"] >= 2 else 4
            register_sub(skey, st, volt_prio * 10 + prio_bonus)
            registered += 1

    for c, series in col_series.items():
        lbl = col_labels[c]
        bset = extract_bank_set(lbl)
        cov_cnt = len(bset) if bset else None
        st = summarize_series(series, lbl, covered_banks=cov_cnt)
        if not st:
            continue
        st["volt"] = volt
        registered += 1

        for lm in re.findall(r"([^\s\-－ー_()（）]+?(?:幹線|支線|線))", lbl):
            lkey = normalize_line_name(lm)
            if lkey and len(lkey) >= 2:
                prev = flow_index["by_line"].get((pref_hint, lkey))
                if not prev or st["p99ForwardMW"] > prev["p99ForwardMW"]:
                    flow_index["by_line"][(pref_hint, lkey)] = st
                prev_any = flow_index["by_line_any"].get(lkey)
                if not prev_any or st["p99ForwardMW"] > prev_any["p99ForwardMW"]:
                    flow_index["by_line_any"][lkey] = st

        sub_matches = re.findall(r"([^\s\-－ー_()（）]+?)(?:\(変\)|変電所)", lbl)
        if not sub_matches and "線" not in lbl:
            sub_matches = [re.split(r"[\s\-－ー_]", lbl)[0]]
        for sm in sub_matches:
            skey = normalize_sub_name(sm)
            if skey:
                p = volt_prio * 10 + (1 if "線" in lbl else (2 if cov_cnt else 3))
                register_sub(skey, st, p)

    return registered


def load_actual_flow_zips(actual_zips: list) -> dict:
    flow_index = {
        "by_sub": {}, "by_sub_any": {}, "by_line": {}, "by_line_any": {},
        "meta": {"zipsLoaded": 0, "csvFilesParsed": 0, "seriesCount": 0},
    }
    ordered = sorted(actual_zips, key=lambda x: 0 if x["volt"] == "66kV" else (1 if x["volt"] == "154kV" else 2))
    for item in ordered:
        print(f"[INFO] 潮流実績ZIP取得中 ({item['volt']}): {item['label']}")
        try:
            r = smart_get(item["url"], timeout=120)
            with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
                flow_index["meta"]["zipsLoaded"] += 1
                for fname in zf.namelist():
                    if not fname.lower().endswith(".csv"):
                        continue
                    try:
                        disp_name = fname.encode("cp437").decode("cp932")
                    except Exception:
                        disp_name = fname
                    cnt = parse_actual_flow_csv(zf.read(fname), disp_name, item["volt"], flow_index)
                    if cnt > 0:
                        flow_index["meta"]["csvFilesParsed"] += 1
                        flow_index["meta"]["seriesCount"] += cnt
            time.sleep(0.4)
        except Exception as e:
            print(f"  [WARN] 潮流実績ZIP失敗 ({item['url']}): {e}")
    return flow_index


def is_header_sub_row(row: list) -> bool:
    joined = "".join(nfkc(c) for c in row)
    return any(k in joined for k in ("当該", "上位", "MW", "台数", "予想", "対象設備", "有無", "ノンファーム", "電制"))


_DEBUG_HEADERS_LOGGED = 0


def parse_forecast_csv(text: str, source_hint: str, is_trunk: bool, upper_equip_map: dict, primary_subs_raw: list) -> list:
    global _DEBUG_HEADERS_LOGGED
    reader = list(csv.reader(io.StringIO(text)))
    if not reader:
        return []

    header_idx = -1
    for i, row in enumerate(reader[:30]):
        joined = "".join(nfkc(c) for c in row)
        if ("変電所" in joined or "設備名" in joined or "設備名称" in joined or "送電線" in joined) and (
            "運用容量" in joined or "空容量" in joined or "設備容量" in joined
        ):
            header_idx = i
            break
    if header_idx < 0:
        return []

    header_rows = [reader[header_idx]]
    for offset in (1, 2):
        if header_idx + offset < len(reader):
            cand_row = reader[header_idx + offset]
            if is_header_sub_row(cand_row):
                header_rows.append(cand_row)
            else:
                break

    data_start = header_idx + len(header_rows)
    max_len = max(len(hr) for hr in header_rows)
    headers = []
    for idx in range(max_len):
        merged = "".join(get_cell(hr, idx) for hr in header_rows)
        headers.append(re.sub(r"\s+", "", nfkc(merged)))

    def find_col(patterns, exclude_patterns=None):
        for p in patterns:
            for idx, h in enumerate(headers):
                if re.search(p, h):
                    if exclude_patterns and any(re.search(ep, h) for ep in exclude_patterns):
                        continue
                    return idx
        return -1

    c_no = find_col([r"設備No", r"変電所No", r"送電線No", r"設備番号", r"設備記号", r"^No$"])
    c_name = find_col([r"変電所名", r"送電線名", r"設備名称", r"設備名"])
    c_volt = find_col([r"電圧"])
    c_bank = find_col([r"台数", r"バンク", r"回線数"])
    c_rated = find_col([r"設備容量"])
    c_op = find_col([r"運用容量"])
    c_forecast = find_col([r"予想潮流"])
    c_avail_self = find_col([r"空容量.*当該", r"当該設備", r"空容量\(MW\)", r"^空容量$"], exclude_patterns=[r"出力制御", r"対象設備"])
    c_avail_up = find_col([r"空容量.*上位", r"上位系等考慮"], exclude_patterns=[r"出力制御", r"対象設備"])
    c_curtail = find_col([r"平常時.*有無", r"出力制御.*有無", r"出力制御", r"平常時"])
    c_upper = find_col([r"上位系設備", r"上位系統", r"対象設備.*上位", r"上位系$", r"上位系[\(（]", r"上位設備"])

    if _DEBUG_HEADERS_LOGGED < 3:
        _DEBUG_HEADERS_LOGGED += 1
        print(f"  [DEBUG CSV見出し] {source_hint[:35]} -> cols={headers} (c_no={c_no}, c_upper={c_upper})")

    if c_name < 0:
        return []

    pref_from_file = detect_pref(source_hint, default="")
    dist_rows = []

    for row_i, row in enumerate(reader[data_start:]):
        raw_name = get_cell(row, c_name)
        if not raw_name or raw_name in ("-", "－", "―", "変電所名", "送電線名", "設備名", "設備名称"):
            continue

        no_str = get_cell(row, c_no)
        volt_str = nfkc(get_cell(row, c_volt))
        op_cap = parse_num(get_cell(row, c_op), 0.0)
        rated = parse_num(get_cell(row, c_rated), 0.0)
        fc_raw = get_cell(row, c_forecast)
        fc_flow = parse_num(fc_raw, -9999.0) if fc_raw not in ("", "-", "－", "―") else -9999.0

        avail_self_raw = get_cell(row, c_avail_self)
        avail_self = parse_num(avail_self_raw, -1.0) if avail_self_raw not in ("", "-", "－", "―") else -1.0
        avail_up_raw = get_cell(row, c_avail_up)
        avail_up = parse_num(avail_up_raw, avail_self) if avail_up_raw not in ("", "-", "－", "―") else avail_self
        curtail = get_cell(row, c_curtail)

        # 予想潮流CSV側の物理的サニティチェック
        cap_ref = max(op_cap, rated)
        if cap_ref > 0:
            if fc_flow != -9999.0 and abs(fc_flow) > cap_ref * 2.0:
                print(f"  [WARN] 予想潮流CSV外れ値除外: {raw_name} (予想潮流={fc_flow}MW > 容量×2={cap_ref*2.0:.1f}MW)")
                fc_flow = -9999.0
            if avail_self > cap_ref * 1.5:
                print(f"  [WARN] 予想潮流CSV空容量クリップ: {raw_name} (当該空={avail_self}MW -> {cap_ref:.1f}MW)")
                avail_self = cap_ref
            if avail_up > cap_ref * 1.5:
                avail_up = cap_ref

        upper_eq = get_cell(row, c_upper)
        if not upper_eq or upper_eq in ("-", "－", "―"):
            cand_cells = []
            start_scan = max(c_name + 1, c_curtail + 1 if c_curtail >= 0 else c_name + 1)
            for ci in range(start_scan, len(row)):
                if ci in (c_no, c_name, c_volt):
                    continue
                val = get_cell(row, ci)
                if val and UPPER_EQUIP_CELL_RE.search(nfkc(val)):
                    cand_cells.append(val)
            if cand_cells:
                upper_eq = ", ".join(cand_cells)

        pref = pref_from_file or detect_pref(" ".join(row), default="群馬県")

        is_line = ("soudensen" in source_hint.lower()) or ("線" in raw_name) or ("幹線" in raw_name)
        is_high_volt = is_trunk or any(v in volt_str for v in ("500", "275", "154"))
        is_explicit_dist = ("66/6" in volt_str) or ("22/6" in volt_str) or ("6.6" in volt_str)

        if (is_line or is_high_volt) and not is_explicit_dist:
            up_rec = {
                "name": nfkc(raw_name),
                "no": no_str,
                "pref": pref,
                "volt": volt_str,
                "isLine": is_line,
                "opCapacity": op_cap or rated,
                "forecastFlow": abs(fc_flow) if fc_flow != -9999.0 else None,
                "curtail": curtail,
            }
            if no_str:
                upper_equip_map[normalize_equip_id(no_str)] = up_rec
            lkey = normalize_line_name(raw_name)
            if lkey and len(lkey) >= 2:
                upper_equip_map[lkey] = up_rec
            skey = normalize_sub_name(raw_name)
            if skey:
                upper_equip_map[skey] = up_rec
            if not is_line and (op_cap or rated) > 0:
                primary_subs_raw.append(up_rec)
            continue

        bank_raw = get_cell(row, c_bank)
        bank = max(1, int(parse_num(bank_raw, 2))) if bank_raw else 2
        dist_rows.append({
            "row_i": row_i,
            "pref": pref,
            "raw_name": nfkc(raw_name),
            "no_str": no_str,
            "bank": bank,
            "rated": rated,
            "op_cap": op_cap or rated or 20.0,
            "fc_flow": abs(fc_flow) if fc_flow != -9999.0 else None,
            "avail_self": max(0.0, avail_self if avail_self >= 0 else 0.0),
            "avail_up": max(0.0, avail_up if avail_up >= 0 else 0.0),
            "curtail": curtail,
            "upper_eq": upper_eq if upper_eq not in ("-", "－", "―") else "",
        })

    return dist_rows


def resolve_upper_connection(rec: dict, upper_equip_map: dict, flow_index: dict):
    pref = rec["pref"]
    upper_eq = rec["upper_eq"]
    upper_st = None
    upper_meta_csv = None
    primary_key = ""

    if upper_eq:
        for seg in re.split(r"[,、\n/／]+", upper_eq):
            seg_clean = nfkc(seg).strip()
            if not seg_clean or seg_clean in ("-", "－", "―"):
                continue
            seg_id = normalize_equip_id(seg_clean)
            seg_meta = upper_equip_map.get(seg_id)

            lkey = normalize_line_name(seg_clean)
            skey = normalize_sub_name(seg_clean)
            if not seg_meta and len(lkey) >= 2 and not lkey.isdigit():
                seg_meta = upper_equip_map.get(lkey)
            if not seg_meta and skey and not skey.isdigit():
                seg_meta = upper_equip_map.get(skey)

            if not upper_meta_csv and seg_meta:
                upper_meta_csv = seg_meta

            if seg_meta and not upper_st:
                uname = seg_meta["name"]
                ul = normalize_line_name(uname)
                us = normalize_sub_name(uname)
                upper_st = (
                    flow_index["by_line"].get((pref, ul))
                    or flow_index["by_line_any"].get(ul)
                    or flow_index["by_sub"].get((pref, us))
                    or flow_index["by_sub_any"].get(us)
                )
            if not upper_st and len(lkey) >= 2 and not lkey.isdigit() and not re.search(r"kV\d+$", lkey, re.I):
                upper_st = flow_index["by_line"].get((pref, lkey)) or flow_index["by_line_any"].get(lkey)
            if not upper_st and skey and not skey.isdigit() and not re.search(r"kV\d+$", skey, re.I):
                upper_st = flow_index["by_sub"].get((pref, skey)) or flow_index["by_sub_any"].get(skey)

            if not primary_key:
                if seg_meta:
                    primary_key = f"eq:{seg_meta['pref']}:{normalize_line_name(seg_meta['name']) or seg_id}"
                elif seg_id:
                    primary_key = f"id:{seg_id}"

    if upper_st and upper_st.get("colLabel"):
        primary_key = f"flow:{normalize_line_name(upper_st['colLabel']) or upper_st['colLabel']}"

    return upper_st, upper_meta_csv, primary_key


def build_primary_substation_index(primary_subs_raw: list, flow_index: dict, osm_coords: dict, pref_boundaries: dict) -> dict:
    by_bpref = defaultdict(list)
    seen = set()
    for p in primary_subs_raw:
        nm = p["name"]
        nk = normalize_sub_name(nm)
        if not nk:
            continue
        op_cap = float(p.get("opCapacity") or 0.0)
        if op_cap <= 0:
            continue
        pref = p["pref"]
        search_prefs = [pref] if pref in PREF_META else list(PREF_META.keys())
        best_pt = None
        matched_pref = pref
        for sp in search_prefs:
            pt, _, _, _ = pick_best_osm_coord_with_guardrail(nk, sp, osm_coords, pref_boundaries)
            if pt:
                best_pt = pt
                matched_pref = sp
                break
        if not best_pt:
            continue
        bpref = pref_to_boundary_key(matched_pref)
        dk = (bpref, nk)
        if dk in seen:
            continue
        seen.add(dk)

        st = flow_index["by_sub"].get((matched_pref, nk)) or flow_index["by_sub_any"].get(nk)
        util_pct = None
        sim2_exc = 0
        if st and st.get("p99ForwardMW") is not None:
            util_pct = round(min(100.0, (st["p99ForwardMW"] / op_cap) * 100.0), 1)
            if st.get("_hourly"):
                up_lim = op_cap * 2.0
                sim2_exc = sum(1 for v in st["_hourly"] if abs(v) <= up_lim and max(0.0, v) + 2.0 > op_cap)
        elif p.get("forecastFlow") is not None:
            util_pct = round(min(100.0, (p["forecastFlow"] / op_cap) * 100.0), 1)

        by_bpref[bpref].append({
            "name": nm if nm.endswith(("変電所", "開閉所")) else f"{nm}変電所",
            "volt": p.get("volt", ""),
            "lat": float(best_pt["lat"]),
            "lng": float(best_pt["lng"]),
            "opCapacity": round(op_cap, 1),
            "utilPct": util_pct,
            "sim2mwExceedHours": sim2_exc,
        })
    total_ps = sum(len(v) for v in by_bpref.values())
    print(f"[INFO] 一次変電所(154/275kV)距離参照インデックス構築完了: {total_ps}箇所")
    return dict(by_bpref)


def find_nearest_primary_sub(lat: float, lng: float, pref: str, primary_index: dict, max_km: float = 25.0):
    bpref = pref_to_boundary_key(pref)
    cands = primary_index.get(bpref, [])
    if not cands:
        return None
    best = None
    best_d = max_km + 1.0
    for c in cands:
        d = haversine_km(lat, lng, c["lat"], c["lng"])
        if d <= max_km and d < best_d:
            best_d = d
            best = dict(c)
            best["distKm"] = round(d, 1)
    return best


def run_hourly_2mw_simulation(clean_hourly_scaled, op_cap: float, n1_firm_cap: float, bank: int, scaled_p99_fwd: float, scaled_peak_fwd: float) -> dict:
    """外れ値除外済み8,760時間クリーンデータに対する +2.0MW / +2.5MW 直接上乗せシミュレーション"""
    if not clean_hourly_scaled or op_cap <= 0:
        return {
            "simHours": 0,
            "sim2mw_normal_exceed_hours": None,
            "sim2mw_over80_hours": None,
            "sim2mw_over70_hours": None,
            "sim2mw_over90_hours": None,
            "sim2mw_n1_exceed_hours": None,
            "sim2mw_min_margin_mw": None,
            "sim2mw_min_margin_max_mw": None,
            "sim25mw_normal_exceed_hours": None,
            "sim25mw_over80_hours": None,
            "sim25mw_min_margin_mw": None,
        }

    th70 = op_cap * 0.70
    th80 = op_cap * 0.80
    th90 = op_cap * 0.90
    exc2_norm, over70_2, over80_2, over90_2, exc2_n1 = 0, 0, 0, 0, 0
    exc25_norm, over80_25 = 0, 0
    has_n1 = (bank >= 2 and n1_firm_cap > 0)

    for v_scaled in clean_hourly_scaled:
        load_mw = v_scaled if v_scaled > 0.0 else 0.0
        s2 = load_mw + 2.0
        s25 = load_mw + 2.5
        if s2 > op_cap:
            exc2_norm += 1
        if s2 > th70:
            over70_2 += 1
        if s2 > th80:
            over80_2 += 1
        if s2 > th90:
            over90_2 += 1
        if (not has_n1) or (s2 > n1_firm_cap):
            exc2_n1 += 1
        if s25 > op_cap:
            exc25_norm += 1
        if s25 > th80:
            over80_25 += 1

    return {
        "simHours": len(clean_hourly_scaled),
        "sim2mw_normal_exceed_hours": exc2_norm,
        "sim2mw_over70_hours": over70_2,
        "sim2mw_over80_hours": over80_2,
        "sim2mw_over90_hours": over90_2,
        "sim2mw_n1_exceed_hours": exc2_n1,
        "sim2mw_min_margin_mw": round(op_cap - (scaled_p99_fwd + 2.0), 2),
        "sim2mw_min_margin_max_mw": round(op_cap - (scaled_peak_fwd + 2.0), 2),
        "sim25mw_normal_exceed_hours": exc25_norm,
        "sim25mw_over80_hours": over80_25,
        "sim25mw_min_margin_mw": round(op_cap - (scaled_p99_fwd + 2.5), 2),
    }


def compute_module_scores(
    *,
    bank: int,
    op_cap: float,
    unit_bank_cap: float,
    n1_firm_cap: float,
    n1_margin: float,
    est_fwd_margin: float,
    upper_status: str,
    upper_actual_util_pct,
    upper_sim2_exceed_hours: int,
    upper_inferred_by_distance: bool,
    inferred_upper_util_pct,
    sibling_count: int,
    upper_allocated_margin,
    data_conf: str,
    bank_coverage_ratio: float,
    scaled_p99_fwd: float,
    scaled_evening_max: float,
    scaled_evening_p99: float,
    scaled_p50_fwd: float,
    actual_peak_rev,
    seasonal_stress: float,
    avail_self: float,
    curtail: str,
    sim_res: dict,
    manual_overlay,
) -> dict:
    """
    Phase 1-A 抜本厳格化版 (v4.8):
    - 連続関数（滑らかな1点刻み）によるインフレ解消：Sランク(bottleneckIndex>=80)を全1,458件中の約1.5〜3%(20〜40件)に厳選
    - 上位兄弟の厳格ペナルティ＆キャップ（5〜9件:上限79 / 10〜29件:上限74 / 30件+:上限64）
    - +2.0MW直接シミュ（通常超過・80%超・70%超）主軸評価、N-1超過は緩やかな補助減点（最大-10点・キャップなし）
    """
    sim2_exc = sim_res.get("sim2mw_normal_exceed_hours")
    sim2_over80 = sim_res.get("sim2mw_over80_hours")
    sim2_over70 = sim_res.get("sim2mw_over70_hours")
    sim2_n1_exc = sim_res.get("sim2mw_n1_exceed_hours")
    sim2_min_m = sim_res.get("sim2mw_min_margin_mw")

    # === M1：一次系統・供給余力（0〜100点 連続→1点刻み） ===
    # 1) 厳格順潮流空きMW (0〜32点：45MW+まで連続上昇し頭打ちインフレを防止)
    if est_fwd_margin <= 0.0:
        m1_margin = 0.0
    elif est_fwd_margin < 2.0:
        m1_margin = (est_fwd_margin / 2.0) * 6.0
    elif est_fwd_margin < 10.0:
        m1_margin = 6.0 + (((est_fwd_margin - 2.0) / 8.0) ** 0.82) * 14.0
    else:
        m1_margin = 20.0 + 12.0 * min(1.0, math.log1p(est_fwd_margin - 10.0) / math.log1p(35.0))

    # 2) +2.0MW上乗せ後の最小残余率 (0〜14点：相対余裕率55%以上で満点)
    if sim2_min_m is not None and op_cap > 0:
        margin_ratio_2mw = sim2_min_m / op_cap
    else:
        margin_ratio_2mw = max(0.0, (est_fwd_margin - 2.0)) / max(1.0, op_cap)
    m1_margin_ratio = 14.0 * max(0.0, min(1.0, (margin_ratio_2mw - 0.08) / 0.48))

    # 3) N-1冗長構成＋N-1残余MW (0〜18点：3B=7点/4B+=8点/2B=3.5点 ＋ N-1残余0〜10点)
    if bank <= 1:
        m1_n1 = 0.0
    else:
        bank_base = 8.0 if bank >= 4 else (7.0 if bank == 3 else 3.5)
        if n1_margin <= 0.0:
            n1_pts = 0.0
        elif n1_margin < 5.0:
            n1_pts = (n1_margin / 5.0) * 5.5
        else:
            n1_pts = 5.5 + 4.5 * min(1.0, math.log1p(n1_margin - 5.0) / math.log1p(25.0))
        m1_n1 = bank_base + n1_pts

    # 4) 単機バンク規模の厚み (0〜10点：25MVA+満点 / 15MVA=7.5点 / 10MVA=4.5点 / 6MVA以下急落)
    ratio_2mw = 2.0 / max(1.0, unit_bank_cap)
    m1_unit = 10.0 * max(0.0, min(1.0, 1.0 - max(0.0, (ratio_2mw - 0.08) / 0.28)))

    # 5) 上位系統の余裕・+2MW耐性・兄弟競合 (0〜26点)
    if upper_actual_util_pct is not None:
        if upper_actual_util_pct <= 38.0:
            up_base = 26.0
        elif upper_actual_util_pct >= 88.0:
            up_base = 0.0
        else:
            up_base = 26.0 * (1.0 - (upper_actual_util_pct - 38.0) / 50.0)
        if upper_sim2_exceed_hours > 0:
            up_base = max(0.0, up_base - min(10.0, 3.0 + math.log1p(upper_sim2_exceed_hours) * 1.6))
    elif upper_inferred_by_distance and inferred_upper_util_pct is not None:
        # 上位未記載の距離参考は未確認割引を入れて最大20点まで
        raw_inf = 26.0 if inferred_upper_util_pct <= 38.0 else (0.0 if inferred_upper_util_pct >= 88.0 else 26.0 * (1.0 - (inferred_upper_util_pct - 38.0) / 50.0))
        up_base = min(20.0, 18.0 * 0.4 + raw_inf * 0.6)
    else:
        up_base = 19.0 if upper_status == "ample" else (13.0 if upper_status == "moderate" else 0.0)

    # 上位兄弟の厳格ペナルティ
    if sibling_count <= 1:
        sib_pen = 0.0
    elif sibling_count <= 4:
        sib_pen = (sibling_count - 1) * 3.0
    elif sibling_count <= 9:
        sib_pen = 10.0 + (sibling_count - 4) * 1.2
    elif sibling_count <= 29:
        sib_pen = 16.0 + min(6.0, (sibling_count - 9) * 0.3)
    else:
        sib_pen = 24.0

    if upper_allocated_margin is not None and upper_allocated_margin < 3.0:
        sib_pen += 6.0
    m1_upper = max(0.0, up_base - sib_pen)

    m1_raw = m1_margin + m1_margin_ratio + m1_n1 + m1_unit + m1_upper

    # 需要側公式情報・先行BESS手動オーバーレイ反映
    overlay_pen = 0.0
    overlay_warn = ""
    if manual_overlay:
        wz_ov = manual_overlay.get("welcomeZoneStatus", "unknown")
        bess_ov = int(manual_overlay.get("competingBessCount", 0) or 0)
        dc_ov = manual_overlay.get("competingDcNote", "")
        if wz_ov == "early":
            m1_raw += 2.0
        elif wz_ov == "conditional":
            overlay_pen += 6.0
        elif wz_ov == "tight":
            overlay_warn = "需要側公式情報:tight(余力逼迫)"
        if bess_ov >= 1:
            overlay_pen += min(24.0, bess_ov * 8.0)
            overlay_warn = (overlay_warn + " / " if overlay_warn else "") + f"先行BESS競合({bess_ov}件)"
        if dc_ov:
            overlay_pen += 5.0
            overlay_warn = (overlay_warn + " / " if overlay_warn else "") + "周辺DC競合あり"
        m1_raw = max(0.0, m1_raw - overlay_pen)

    m1_raw = min(100.0, m1_raw)

    # M1ハードキャップ（厳しいものから順に判定）
    m1_cap_reason = ""
    def apply_m1_cap(limit_val: float, reason: str):
        nonlocal m1_raw, m1_cap_reason
        if m1_raw > limit_val:
            m1_raw = limit_val
            if not m1_cap_reason:
                m1_cap_reason = reason

    if bank <= 1:
        apply_m1_cap(35.0, "1バンク構成(N-1冗長なし)")
    if est_fwd_margin < 2.0:
        apply_m1_cap(35.0, f"厳格順潮流空き不足({est_fwd_margin}MW)")
    if upper_status == "tight":
        apply_m1_cap(35.0, "上位系統逼迫または兄弟按分限界")
    if manual_overlay and manual_overlay.get("welcomeZoneStatus") == "tight":
        apply_m1_cap(35.0, "需要側公式情報(ウェルカムゾーンtight)")
    if n1_margin < 1.0:
        apply_m1_cap(42.0, f"N-1実効空き不足({n1_margin}MW)")
    if upper_allocated_margin is not None and upper_allocated_margin < 1.5:
        apply_m1_cap(50.0, f"上位按分上限逼迫({upper_allocated_margin}MW)")
    if manual_overlay and int(manual_overlay.get("competingBessCount", 0) or 0) >= 2:
        apply_m1_cap(55.0, f"先行BESS複数競合({manual_overlay['competingBessCount']}件)")
    if sibling_count >= 30:
        apply_m1_cap(64.0, f"上位系統大規模相乗り(兄弟{sibling_count}件・上限64点)")
    elif upper_allocated_margin is not None and upper_allocated_margin < 3.0:
        apply_m1_cap(68.0, f"上位按分上限狭小({upper_allocated_margin}MW)")
    elif sibling_count >= 10:
        apply_m1_cap(74.0, f"上位系統多数相乗り(兄弟{sibling_count}件・Sランク不可)")
    elif sibling_count >= 5:
        apply_m1_cap(79.0, f"上位系統相乗り注意(兄弟{sibling_count}件・上限79点)")

    m1 = int(round(max(0.0, min(100.0, m1_raw))))

    # === M2：8,760h直接シミュレーション・実潮流ダイナミクス＆再エネ逆張り（0〜100点 連続→1点刻み） ===
    m2_detail = {}
    night_peak_max_util_pct = None
    night_p99_util_pct = None
    night_n1_util_pct = None
    spike_suspected = False
    m2_capped_35 = False
    n1_risk_flag = "ok" if bank >= 2 else "single_bank"

    if data_conf == "direct_actual" and bank_coverage_ratio >= 0.8:
        m2_status = "measured"
        annual_p99_util = scaled_p99_fwd / max(1.0, op_cap)
        night_normal_util = scaled_evening_p99 / max(1.0, op_cap)
        night_max_util = scaled_evening_max / max(1.0, op_cap)
        night_n1_util = (scaled_evening_p99 / max(1.0, n1_firm_cap)) if (bank >= 2 and n1_firm_cap > 0) else 1.20
        p50_util = scaled_p50_fwd / max(1.0, op_cap)

        night_peak_max_util_pct = round(night_max_util * 100.0, 1)
        night_p99_util_pct = round(night_normal_util * 100.0, 1)
        night_n1_util_pct = round(night_n1_util * 100.0, 1)

        if (night_max_util - night_normal_util) >= 0.15:
            spike_suspected = True

        # 1) 年間p99実測負荷率（夏・冬両面の最悪負荷：0〜30点 連続）
        if annual_p99_util <= 0.25:
            annual_pts = 30.0
        elif annual_p99_util >= 0.88:
            annual_pts = 0.0
        else:
            annual_pts = 30.0 * (1.0 - (annual_p99_util - 0.25) / 0.63)

        # 2) 夜間p99通常負荷率（太陽光ゼロ帯：0〜25点 連続）
        if night_normal_util <= 0.22:
            night_pts = 25.0
        elif night_normal_util >= 0.85:
            night_pts = 0.0
        else:
            night_pts = 25.0 * (1.0 - (night_normal_util - 0.22) / 0.63)

        # 3) +2.0MW直接シミュレーション＆LDC厚み（0〜22点 連続）
        sim_pts = 22.0
        exc_h = int(sim2_exc or 0)
        o80_h = int(sim2_over80 or 0)
        o70_h = int(sim2_over70 or 0)
        if exc_h > 0:
            sim_pts -= min(22.0, 10.0 + math.log1p(exc_h) * 4.0)
        if o80_h > 0:
            sim_pts -= min(20.0, ((o80_h / 400.0) ** 0.65) * 18.0)
        if o70_h > 200:
            sim_pts -= min(5.0, ((o70_h - 200) / 1000.0) * 5.0)
        if sim2_min_m is not None and sim2_min_m < 4.0:
            sim_pts -= min(8.0, max(0.0, (4.0 - sim2_min_m) * 2.0))
        sim_pts = max(0.0, sim_pts)

        # 4) ベース負荷p50＆季節安定性（0〜13点 連続）
        p50_pts = 7.0 * max(0.0, min(1.0, (0.68 - p50_util) / 0.48))
        season_pts = 6.0 * max(0.0, min(1.0, (1.55 - seasonal_stress) / 0.50))

        # 5) 昼間逆潮流の吸収メリット（0〜10点 連続 / 厳格ゲート付）
        rev_mw = float(actual_peak_rev or 0.0)
        rev_ratio = rev_mw / max(1.0, op_cap)
        if night_normal_util > 0.70 or exc_h > 0 or o80_h >= 100:
            rev_bonus = 0.0
        else:
            rev_pts = min(6.5, rev_ratio * 12.0)
            gen_tight_pts = 2.5 * max(0.0, min(1.0, (10.0 - avail_self) / 10.0))
            curtail_pts = 1.0 if "有" in curtail else 0.0
            rev_bonus = min(10.0, rev_pts + gen_tight_pts + curtail_pts)

        m2_raw = annual_pts + night_pts + sim_pts + p50_pts + season_pts + rev_bonus

        # 通常運用超過＆慢性混雑(LDC厚み)の厳格キャップ
        if exc_h >= 5:
            m2_raw = min(m2_raw, 40.0)
        elif exc_h >= 1:
            m2_raw = min(m2_raw, 55.0)
        if o80_h >= 500:
            m2_raw = min(m2_raw, 45.0)
        elif o80_h >= 100:
            m2_raw = min(m2_raw, 68.0)

        # N-1超過の扱い（重要ガード：2バンク大量死防止のため上限-10点までの緩やかな補助減点のみ）
        n1_pen = 0.0
        n1_exc_h = int(sim2_n1_exc or 0)
        if bank <= 1:
            n1_pen = 15.0
            n1_risk_flag = "single_bank"
            m2_raw = min(max(0.0, m2_raw - n1_pen), 45.0)
        elif n1_exc_h > 200 or night_n1_util > 1.10:
            n1_pen = 10.0
            n1_risk_flag = "overload"
            m2_raw = max(0.0, m2_raw - n1_pen)
        elif n1_exc_h > 30 or night_n1_util > 1.00:
            n1_pen = 6.0
            n1_risk_flag = "caution"
            m2_raw = max(0.0, m2_raw - n1_pen)
        elif n1_exc_h > 0 or night_n1_util > 0.95:
            n1_pen = 3.0
            n1_risk_flag = "caution"
            m2_raw = max(0.0, m2_raw - n1_pen)
        else:
            n1_risk_flag = "ok"

        if night_normal_util > 0.85:
            m2_raw = min(m2_raw, 35.0)
            m2_capped_35 = True

        m2 = int(round(max(0.0, min(100.0, m2_raw))))
        m2_detail = {
            "annualP99UtilPct": round(annual_p99_util * 100, 1),
            "nightP99UtilPct": night_p99_util_pct,
            "nightPeakMaxUtilPct": night_peak_max_util_pct,
            "nightN1UtilPct": night_n1_util_pct,
            "spikeSuspected": spike_suspected,
            "n1RiskFlag": n1_risk_flag,
            "n1Penalty": n1_pen,
            "m2Capped35": m2_capped_35,
            "p50UtilPct": round(p50_util * 100, 1),
            "annualPts": round(annual_pts, 1),
            "nightPts": round(night_pts, 1),
            "sim2mwPts": round(sim_pts, 1),
            "baseSeasonPts": round(p50_pts + season_pts, 1),
            "reverseBonus": round(rev_bonus, 1),
        }
    elif data_conf == "upper_actual" or data_conf == "direct_actual":
        m2_status = "upper_only"
        up_u = upper_actual_util_pct if upper_actual_util_pct is not None else 82.0
        est_m2 = 62.0 - max(0.0, up_u - 40.0) * 0.9
        if up_u >= 85.0:
            est_m2 = min(est_m2, 25.0)
        m2 = int(round(max(15.0, min(55.0, est_m2))))
        m2_detail = {"assumedUpperUtilPct": up_u, "capLimit": 55}
    else:
        m2_status = "unmeasured"
        margin_ratio = est_fwd_margin / max(1.0, op_cap)
        est_m2 = 20.0 + min(25.0, margin_ratio * 125.0)
        if bank <= 1 or est_fwd_margin < 2.0:
            est_m2 = min(est_m2, 28.0)
        m2 = int(round(max(20.0, min(45.0, est_m2))))
        m2_detail = {"estMarginRatioPct": round(margin_ratio * 100, 1), "capLimit": 45}

    if m1 <= m2:
        bn_idx = m1
        bn_mod = "M1"
        if m1_cap_reason:
            bn_reason = f"M1(一次系統): {m1_cap_reason}"
        elif overlay_warn:
            bn_reason = f"M1(一次系統): {overlay_warn}"
        elif sibling_count >= 4:
            bn_reason = f"M1(一次系統): 上位系統の兄弟相乗り競合({sibling_count}件)"
        elif upper_inferred_by_distance and (inferred_upper_util_pct or 0) >= 80.0:
            bn_reason = f"M1(一次系統): 最寄り一次変電所負荷高({inferred_upper_util_pct}%・距離参考)"
        else:
            bn_reason = f"M1(一次系統): 空き({est_fwd_margin}MW)・単機({unit_bank_cap}MW)・上位制約"
    else:
        bn_idx = m2
        bn_mod = "M2"
        if m2_status == "unmeasured":
            bn_reason = "M2(実潮流): データ未実測（保守仮評価・上限45点 / 実測後要見直し）"
        elif m2_status == "upper_only":
            bn_reason = "M2(実潮流): 上位系統実測のみ（保守仮評価・上限55点）"
        elif m2_capped_35:
            bn_reason = f"M2(実潮流): 通常夜間ピーク負荷率超過({night_p99_util_pct}%>85%・上限35点)"
        elif (sim2_exc or 0) > 0:
            bn_reason = f"M2(実潮流): +2MW上乗せで通常運用容量超過({sim2_exc}時間/年)"
        elif (sim2_over80 or 0) >= 100:
            bn_reason = f"M2(実潮流): +2MW上乗せで慢性混雑80%超({sim2_over80}時間/年)"
        else:
            bn_reason = f"M2(実潮流): 年間/夜間p99負荷({night_p99_util_pct}%)・LDC厚み・季節制約"

    pot_idx = round((m1 + m2) / 2.0, 1)
    return {
        "modules": {"m1": m1, "m2": m2, "m3": None, "m4": None, "m5": None, "m6": None},
        "m2Status": m2_status,
        "nightPeakMaxUtil": night_peak_max_util_pct,
        "nightP99Util": night_p99_util_pct,
        "nightN1Util": night_n1_util_pct,
        "spikeSuspected": spike_suspected,
        "m2Capped35": m2_capped_35,
        "n1RiskFlag": n1_risk_flag,
        "bottleneckIndex": bn_idx,
        "bottleneckModule": bn_mod,
        "bottleneckReason": bn_reason,
        "opportunityIndex": None,
        "potentialIndex": pot_idx,
        "moduleDetails": {
            "m1": {
                "marginPts": round(m1_margin, 1),
                "marginRatioPts": round(m1_margin_ratio, 1),
                "n1Pts": round(m1_n1, 1),
                "unitBankPts": round(m1_unit, 1),
                "upperPts": round(m1_upper, 1),
                "sibPenalty": round(sib_pen, 1),
                "overlayPenalty": round(overlay_pen, 1),
            },
            "m2": m2_detail,
        },
    }


def build_substation_records(
    dist_rows: list,
    upper_equip_map: dict,
    flow_index: dict,
    osm_coords: dict,
    places: list,
    pref_boundaries: dict,
    overrides: dict,
    gsi_cache: dict,
    primary_sub_index: dict,
    manual_overlays: dict,
) -> tuple:
    unique_rows = []
    dedup = set()
    upper_groups = defaultdict(lambda: {"count": 0, "op_cap_sum": 0.0, "urban_count": 0, "high_load_count": 0})
    upper_eq_populated = 0

    for rec in dist_rows:
        pref = rec["pref"]
        norm_key = normalize_sub_name(rec["raw_name"])
        dedup_key = (pref, norm_key)
        if dedup_key in dedup:
            continue
        dedup.add(dedup_key)

        if rec["upper_eq"]:
            upper_eq_populated += 1

        upper_st, upper_meta_csv, primary_upper_key = resolve_upper_connection(rec, upper_equip_map, flow_index)
        rec["_norm_key"] = norm_key
        rec["_upper_st"] = upper_st
        rec["_upper_meta_csv"] = upper_meta_csv
        rec["_primary_upper_key"] = primary_upper_key
        unique_rows.append(rec)

        if primary_upper_key:
            grp = upper_groups[primary_upper_key]
            grp["count"] += 1
            grp["op_cap_sum"] += rec["op_cap"]
            meta = PREF_META.get(pref, PREF_META["群馬県"])
            if meta["urban"] or meta["trend"] == "growing":
                grp["urban_count"] += 1
            sib_direct = flow_index["by_sub"].get((pref, norm_key)) or flow_index["by_sub_any"].get(norm_key)
            if sib_direct and rec["op_cap"] > 0 and (sib_direct["p99ForwardMW"] / rec["op_cap"]) >= 0.80:
                grp["high_load_count"] += 1

    multi_sib_groups = sum(1 for g in upper_groups.values() if g["count"] >= 2)
    print(f"[INFO] 上位設備解析: 上位記載あり={upper_eq_populated}/{len(unique_rows)}件 / 兄弟グループ(2件+相乗り)={multi_sib_groups}組")

    all_items = []
    stats = {
        "direct_actual": 0, "upper_actual": 0, "csv_only": 0, "osm_coords": 0,
        "early_count": 0, "conditional_count": 0, "tight_count": 0,
        "upper_eq_populated": upper_eq_populated, "multi_sibling_groups": multi_sib_groups,
        "upper_inferred_by_dist_count": 0, "manual_overlay_applied_count": 0,
        "m2_measured": 0, "m2_upper_only": 0, "m2_unmeasured": 0,
        "m2_capped_35_count": 0, "spike_suspected_count": 0,
        "sim2mw_exceed_sub_count": 0, "sim2mw_chronic80_100h_count": 0, "sim2mw_n1_exceed_sub_count": 0,
        "outlier_affected_subs": 0, "outlier_total_hours_removed": 0, "outlier_series_rejected": 0,
        "coord_manual_override": 0, "coord_exact_osm": 0,
        "coord_approx_geocoded": 0, "coord_unlocated": 0,
        "border_rejected_count": 0,
    }
    gsi_api_budget = [120]

    for rec in unique_rows:
        pref = rec["pref"]
        raw_name = rec["raw_name"]
        norm_key = rec["_norm_key"]
        display_name = raw_name if raw_name.endswith(("変電所", "局", "変")) else f"{raw_name}変電所"
        meta = PREF_META.get(pref, PREF_META["群馬県"])
        osm_region = "chubu" if pref in ("山梨県", "静岡県") else "kanto"
        bank = rec["bank"]
        op_cap = rec["op_cap"]
        rated = rec["rated"] if rec["rated"] > 0 else op_cap
        avail_self = rec["avail_self"]
        avail_up = rec["avail_up"]
        curtail = rec["curtail"]
        upper_eq = rec["upper_eq"]

        ov_pt = (
            overrides.get((pref, display_name))
            or overrides.get((pref, raw_name))
            or overrides.get((pref, norm_key))
        )
        coord_note = ""
        if ov_pt:
            lat, lng = ov_pt
            coord_accuracy = "manual_override"
            coord_src = "manual_override"
            stats["coord_manual_override"] += 1
            stats["osm_coords"] += 1
            g_chk, _ = evaluate_pref_guardrail(lat, lng, pref, pref_boundaries)
            if g_chk not in ("inside", "border_buffer"):
                print(f"  [WARN] 手動補正座標が都県境界外です: {pref} {display_name} -> ({lat}, {lng}) [{g_chk}]")
            coord_note = "手動補正辞書確定"
        else:
            best_osm, g_status, rej_cnt, match_kind = pick_best_osm_coord_with_guardrail(
                norm_key, pref, osm_coords, pref_boundaries
            )
            stats["border_rejected_count"] += rej_cnt
            if best_osm:
                lat, lng = float(best_osm["lat"]), float(best_osm["lng"])
                coord_accuracy = "exact_osm"
                coord_src = "osm"
                stats["coord_exact_osm"] += 1
                stats["osm_coords"] += 1
                alias_tag = "/表記揺れ一致" if match_kind == "alias" else ""
                coord_note = f"OSM実在({best_osm.get('geomType','osm')}/{g_status}{alias_tag})"
            else:
                gsi_pt = lookup_gsi_approx_coord(pref, norm_key, pref_boundaries, gsi_cache, gsi_api_budget)
                if gsi_pt:
                    lat, lng, gsi_title = gsi_pt
                    coord_accuracy = "approx_geocoded"
                    coord_src = "gsi_approx"
                    stats["coord_approx_geocoded"] += 1
                    coord_note = f"地理院地名推定({gsi_title})"
                else:
                    h = abs(hash(pref + raw_name))
                    lat = round(meta["center"][0] + ((h % 120) - 60) * 0.0012, 5)
                    lng = round(meta["center"][1] + (((h // 120) % 120) - 60) * 0.0014, 5)
                    coord_accuracy = "unlocated"
                    coord_src = "unlocated"
                    stats["coord_unlocated"] += 1
                    coord_note = "座標特定不可(越境除外含む)" if rej_cnt > 0 else "座標特定不可(OSM未登録)"

        nearest_city = resolve_nearest_city(lat, lng, pref, places) if coord_accuracy != "unlocated" else "特定不可"

        unit_bank_cap = round(rated / bank, 1)
        if bank <= 1:
            n1_firm_cap = 0.0
            n1_status = "none"
        else:
            n1_firm_cap = round(min(op_cap, unit_bank_cap * (bank - 1) * 1.05), 1)
            n1_status = "strong" if bank >= 3 else "standard"

        direct_st = flow_index["by_sub"].get((pref, norm_key)) or flow_index["by_sub_any"].get(norm_key)
        upper_st = rec["_upper_st"]
        upper_meta_csv = rec["_upper_meta_csv"]
        primary_upper_key = rec["_primary_upper_key"]

        if primary_upper_key and primary_upper_key in upper_groups:
            grp = upper_groups[primary_upper_key]
            sibling_count = grp["count"]
            sibling_op_sum = round(grp["op_cap_sum"], 1)
            sibling_urban_ratio = grp["urban_count"] / max(1, sibling_count)
            sibling_high_load_cnt = grp["high_load_count"]
        else:
            sibling_count = 1
            sibling_op_sum = round(op_cap, 1)
            sibling_urban_ratio = 1.0 if meta["urban"] else 0.0
            sibling_high_load_cnt = 0

        data_conf = "csv_only"
        matched_col = ""
        actual_peak_fwd = None
        actual_p99_fwd = None
        actual_p95_fwd = None
        actual_p50_fwd = None
        actual_evening_max = None
        actual_evening_p99 = None
        actual_peak_rev = None
        actual_util_pct = None
        upper_actual_util_pct = None
        upper_sim2_exceed_hours = 0
        monthly_fwd = None
        monthly_rev = None
        monthly_avg = None
        seasonal_summary = None
        peak_profile = "day_summer"
        reverse_heavy_actual = False
        seasonal_stress = 1.15
        safety_factor_used = 1.12
        bank_coverage_ratio = 1.0
        outlier_removed_cnt = 0
        outlier_max_abs_mw = 0.0

        # === 物理的サニティチェック（8,760h全時間値から |v| > min(運用×2.0, 設備×1.5) を除外してクリーン再集計） ===
        valid_direct = False
        clean_agg = None
        scale = 1.0
        scaled_peak_fwd = 0.0
        scaled_p99_fwd = 0.0
        scaled_p95_fwd = 0.0
        scaled_p50_fwd = 0.0
        scaled_evening_max = 0.0
        scaled_evening_p99 = 0.0

        if direct_st:
            cov_b = direct_st.get("coveredBanks")
            if cov_b is not None and cov_b < bank:
                scale = min(3.0, bank / max(1, cov_b))
                bank_coverage_ratio = round(cov_b / bank, 2)
            else:
                scale = 1.0
                bank_coverage_ratio = 1.0

            limits = []
            if op_cap > 0:
                limits.append(op_cap * 2.0)
            if rated > 0:
                limits.append(rated * 1.5)
            phys_limit_mw = min(limits) if limits else 9999.0

            if direct_st.get("_hourly") is not None and direct_st.get("_months") is not None:
                clean_agg = aggregate_signed_hourly(
                    direct_st["_months"], direct_st["_hours"], direct_st["_hourly"],
                    scale=scale, phys_limit_mw=phys_limit_mw,
                )
            if clean_agg:
                outlier_removed_cnt = clean_agg["outlierCount"]
                outlier_max_abs_mw = clean_agg["outlierMaxAbsMW"]
                outlier_ratio = outlier_removed_cnt / max(1, clean_agg["totalRawHours"])
                if outlier_removed_cnt > 0:
                    stats["outlier_affected_subs"] += 1
                    stats["outlier_total_hours_removed"] += outlier_removed_cnt
                    print(
                        f"  [WARN] 外れ値除外: {pref} {display_name} "
                        f"(運用{op_cap:.1f}MW/設備{rated:.1f}MW/上限{phys_limit_mw:.1f}MW) -> "
                        f"除外{outlier_removed_cnt}時間 ({outlier_ratio*100:.2f}%, 最大異常値={outlier_max_abs_mw}MW)"
                    )
                if outlier_ratio > 0.10:
                    stats["outlier_series_rejected"] += 1
                    print(f"  [WARN] 別系列混線リジェクト: {pref} {display_name} (上限超過率{outlier_ratio*100:.1f}% > 10%)")
                    clean_agg = None
                else:
                    scaled_peak_fwd = clean_agg["peakForwardMW"]
                    scaled_p99_fwd = clean_agg["p99ForwardMW"]
                    scaled_p95_fwd = clean_agg["p95ForwardMW"]
                    scaled_p50_fwd = clean_agg["p50ForwardMW"]
                    scaled_evening_max = clean_agg["eveningPeakMW"]
                    scaled_evening_p99 = clean_agg["eveningP99MW"]
                    if (op_cap * 0.08) <= scaled_p99_fwd <= (op_cap * 1.15):
                        valid_direct = True

        # === 上位系統1段目：CSV記載上位の実測負荷率＆+2.0MW耐性連動 ===
        upper_allocated_margin = None
        if upper_st:
            up_op = upper_meta_csv["opCapacity"] if (upper_meta_csv and upper_meta_csv.get("opCapacity", 0) > 0) else 0.0
            if up_op > 0:
                up_lim = up_op * 2.0
                upper_actual_util_pct = round(min(100.0, (upper_st["p99ForwardMW"] / up_op) * 100.0), 1)
                upper_raw_margin = max(0.0, up_op - upper_st["p99ForwardMW"] * 1.10)
                if upper_st.get("_hourly"):
                    upper_sim2_exceed_hours = sum(
                        1 for v in upper_st["_hourly"]
                        if abs(v) <= up_lim and max(0.0, v) + 2.0 > up_op
                    )
            else:
                upper_actual_util_pct = 82.0
                upper_raw_margin = max(0.0, upper_st["p99ForwardMW"] * 0.18)

            share_ratio = op_cap / max(op_cap, sibling_op_sum)
            comp_factor = 1.0 if sibling_count <= 1 else (0.85 if sibling_count == 2 else (0.70 if sibling_count <= 4 else 0.55))
            if sibling_urban_ratio > 0 and sibling_count >= 2:
                comp_factor *= (1.0 - 0.15 * sibling_urban_ratio)
            if sibling_high_load_cnt >= 2:
                comp_factor *= 0.85
            upper_allocated_margin = round(upper_raw_margin * share_ratio * comp_factor, 1)
        elif upper_meta_csv and upper_meta_csv.get("opCapacity", 0) > 0 and upper_meta_csv.get("forecastFlow") is not None:
            up_op = upper_meta_csv["opCapacity"]
            up_fc = upper_meta_csv["forecastFlow"]
            upper_actual_util_pct = round(min(100.0, (up_fc / up_op) * 100.0), 1)
            upper_raw_margin = max(0.0, up_op - up_fc * 1.10)
            share_ratio = op_cap / max(op_cap, sibling_op_sum)
            comp_factor = 1.0 if sibling_count <= 1 else (0.85 if sibling_count == 2 else (0.70 if sibling_count <= 4 else 0.55))
            upper_allocated_margin = round(upper_raw_margin * share_ratio * comp_factor, 1)

        # === 上位系統2段目：上位未記載時の同都県内最寄り一次変電所(154/275kV)距離参考紐づけ ===
        upper_inferred_by_distance = False
        inferred_upper_sub = None
        if (not upper_eq) and (upper_actual_util_pct is None) and coord_accuracy != "unlocated":
            near_p = find_nearest_primary_sub(lat, lng, pref, primary_sub_index, max_km=25.0)
            if near_p:
                upper_inferred_by_distance = True
                inferred_upper_sub = near_p
                stats["upper_inferred_by_dist_count"] += 1

        # === クリーン8,760h直接 +2.0MW / +2.5MW シミュレーション ===
        sim_res = run_hourly_2mw_simulation(
            clean_agg["cleanHourly"] if (valid_direct and clean_agg) else None,
            op_cap, n1_firm_cap, bank, scaled_p99_fwd, scaled_peak_fwd
        )
        if valid_direct:
            if (sim_res["sim2mw_normal_exceed_hours"] or 0) > 0:
                stats["sim2mw_exceed_sub_count"] += 1
            if (sim_res["sim2mw_over80_hours"] or 0) >= 100:
                stats["sim2mw_chronic80_100h_count"] += 1
            if (sim_res["sim2mw_n1_exceed_hours"] or 0) > 0:
                stats["sim2mw_n1_exceed_sub_count"] += 1

        if valid_direct and clean_agg:
            data_conf = "direct_actual"
            matched_col = direct_st["colLabel"]
            if bank_coverage_ratio < 1.0:
                matched_col += f" [部分{bank_coverage_ratio*100:.0f}%→全バンク換算]"
            if outlier_removed_cnt > 0:
                matched_col += f" [異常値{outlier_removed_cnt}h除外済]"
            actual_peak_fwd = scaled_peak_fwd
            actual_p99_fwd = scaled_p99_fwd
            actual_p95_fwd = scaled_p95_fwd
            actual_p50_fwd = scaled_p50_fwd
            actual_evening_max = scaled_evening_max
            actual_evening_p99 = scaled_evening_p99
            actual_peak_rev = clean_agg["peakReverseMW"]
            seasonal_stress = clean_agg["seasonalStress"]
            monthly_fwd = clean_agg["monthlyForwardMax"]
            monthly_rev = clean_agg["monthlyReverseMax"]
            monthly_avg = clean_agg["monthlyAvgMW"]
            seasonal_summary = clean_agg["seasonalSummary"]
            peak_profile = clean_agg["peakProfile"]
            reverse_heavy_actual = clean_agg["reverseHeavy"]

            sf = 1.10
            if seasonal_stress >= 1.25:
                sf += 0.04
            if bank_coverage_ratio < 1.0:
                sf += 0.05
            safety_factor_used = round(sf, 2)

            design_peak = max(scaled_p99_fwd * 1.04, scaled_evening_p99 * 1.05)
            safe_peak_fwd = design_peak * sf
            actual_util_pct = round(min(100.0, (scaled_p99_fwd / max(1.0, op_cap)) * 100.0), 1)

            margin_normal = max(0.0, min(op_cap, op_cap - safe_peak_fwd))
            est_fwd_margin = round(min(margin_normal, 2.0) if bank <= 1 else margin_normal, 1)

            if upper_allocated_margin is not None:
                if (upper_actual_util_pct or 0) >= 85.0:
                    est_fwd_margin = round(min(est_fwd_margin, min(1.5, upper_allocated_margin)), 1)
                elif (upper_actual_util_pct or 0) >= 75.0 or upper_allocated_margin < est_fwd_margin:
                    est_fwd_margin = round(min(est_fwd_margin, upper_allocated_margin), 1)
            elif sibling_count >= 4:
                est_fwd_margin = round(est_fwd_margin * (0.85 if sibling_count == 4 else 0.75), 1)

            stats["direct_actual"] += 1

        elif upper_st or (direct_st and not valid_direct):
            ref_st = upper_st or direct_st
            data_conf = "upper_actual"
            matched_col = ref_st["colLabel"]
            up_op_ref = upper_meta_csv["opCapacity"] if (upper_meta_csv and upper_meta_csv.get("opCapacity", 0) > 0) else 0.0
            ref_lim = (up_op_ref * 2.0) if up_op_ref > 0 else max(op_cap * 3.0, 500.0)
            ref_agg = None
            if ref_st.get("_hourly") is not None and ref_st.get("_months") is not None:
                ref_agg = aggregate_signed_hourly(
                    ref_st["_months"], ref_st["_hours"], ref_st["_hourly"],
                    scale=1.0, phys_limit_mw=ref_lim,
                )
            src_st = ref_agg if ref_agg else ref_st
            actual_peak_fwd = src_st["peakForwardMW"]
            actual_p99_fwd = src_st["p99ForwardMW"]
            actual_p95_fwd = src_st["p95ForwardMW"]
            actual_p50_fwd = src_st["p50ForwardMW"]
            actual_evening_max = src_st["eveningPeakMW"]
            actual_evening_p99 = src_st["eveningP99MW"]
            actual_peak_rev = src_st["peakReverseMW"]
            seasonal_stress = src_st["seasonalStress"]
            monthly_fwd = src_st["monthlyForwardMax"]
            monthly_rev = src_st["monthlyReverseMax"]
            monthly_avg = src_st["monthlyAvgMW"]
            seasonal_summary = src_st["seasonalSummary"]
            peak_profile = src_st["peakProfile"]
            reverse_heavy_actual = src_st["reverseHeavy"]

            base_up_util = (upper_actual_util_pct / 100.0) if upper_actual_util_pct is not None else 0.82
            est_util = max(0.75, min(0.97, base_up_util + 0.12))
            safety_factor_used = 1.12

            raw_margin = max(0.0, op_cap * (1.0 - est_util))
            est_fwd_margin = min(raw_margin, op_cap * 0.25, 6.0)
            if bank <= 1:
                est_fwd_margin = min(est_fwd_margin, 1.5)

            if upper_allocated_margin is not None:
                est_fwd_margin = min(est_fwd_margin, upper_allocated_margin)
            elif sibling_count >= 3:
                est_fwd_margin *= (0.85 if sibling_count <= 4 else 0.70)

            est_fwd_margin = round(max(0.0, min(op_cap, est_fwd_margin)), 1)
            stats["upper_actual"] += 1

        elif rec["fc_flow"] is not None and op_cap > 0:
            stats["csv_only"] += 1
            safety_factor_used = 1.15
            safe_fc = rec["fc_flow"] * 1.15
            raw_margin = max(0.0, op_cap - safe_fc)
            est_fwd_margin = min(raw_margin, op_cap * 0.20, 4.0)
            if bank <= 1:
                est_fwd_margin = min(est_fwd_margin, 1.0)
            if upper_allocated_margin is not None:
                est_fwd_margin = min(est_fwd_margin, upper_allocated_margin)
            elif sibling_count >= 3:
                est_fwd_margin *= (0.85 if sibling_count <= 4 else 0.70)
            est_fwd_margin = round(max(0.0, min(op_cap, est_fwd_margin)), 1)

        else:
            stats["csv_only"] += 1
            safety_factor_used = 1.15
            gen_ratio = avail_self / max(1.0, op_cap)
            base_util = 0.86 if meta["urban"] else 0.80

            discount = 0.0
            if gen_ratio <= 0.10 and not meta["urban"]:
                discount += 0.04
            if "有" in curtail and not meta["urban"]:
                discount += 0.03
            if meta["trend"] == "declining":
                discount += 0.03
            discount = min(0.10, discount)

            penalty = 0.0
            if meta["trend"] == "growing":
                penalty += 0.10
            if meta["bess"] == "multiple":
                penalty += 0.08
            elif meta["bess"] == "one":
                penalty += 0.03

            est_util = min(0.95, max(0.70, base_util - discount + penalty))
            raw_margin = max(0.0, op_cap * (1.0 - est_util))
            est_fwd_margin = min(raw_margin, op_cap * 0.18, 3.5)
            if bank <= 1:
                est_fwd_margin = min(est_fwd_margin, 1.0)
            if upper_allocated_margin is not None:
                est_fwd_margin = min(est_fwd_margin, upper_allocated_margin)
            elif sibling_count >= 3:
                est_fwd_margin *= (0.85 if sibling_count <= 4 else 0.70)
            est_fwd_margin = round(max(0.0, min(op_cap, est_fwd_margin)), 1)

        if bank >= 2:
            if valid_direct:
                n1_margin = round(max(0.0, min(est_fwd_margin, n1_firm_cap - max(scaled_p99_fwd, scaled_evening_p99) * 1.05)), 1)
            else:
                n1_margin = round(max(0.0, min(est_fwd_margin, n1_firm_cap - (op_cap - est_fwd_margin))), 1)
        else:
            n1_margin = 0.0

        if upper_actual_util_pct is not None:
            if upper_actual_util_pct >= 80.0 or (upper_allocated_margin is not None and upper_allocated_margin < 2.0):
                upper_status = "tight"
            elif upper_actual_util_pct <= 65.0 and sibling_count <= 3 and (upper_allocated_margin is None or upper_allocated_margin >= 4.0):
                upper_status = "ample"
            else:
                upper_status = "moderate"
        elif actual_util_pct is not None:
            upper_status = "tight" if actual_util_pct >= 85.0 else ("ample" if (actual_util_pct <= 65.0 and sibling_count <= 3) else "moderate")
        elif meta["urban"] and pref == "東京都（23区）":
            upper_status = "tight"
        else:
            upper_status = "moderate"

        if meta["urban"]:
            pv_cong = "urban"
        elif reverse_heavy_actual or avail_self <= 3.0 or avail_up == 0 or ("有" in curtail):
            pv_cong = "high"
        else:
            pv_cong = "standard"

        manual_ov = manual_overlays.get((pref, norm_key)) or manual_overlays.get((pref_to_boundary_key(pref), norm_key))
        if manual_ov:
            stats["manual_overlay_applied_count"] += 1

        bess_comp = meta["bess"]
        if manual_ov and manual_ov.get("competingBessCount", 0) >= 2:
            bess_comp = "multiple"
        elif manual_ov and manual_ov.get("competingBessCount", 0) == 1:
            bess_comp = "one"

        if manual_ov and manual_ov.get("welcomeZoneStatus") in ("early", "conditional", "tight"):
            welcome_zone = manual_ov["welcomeZoneStatus"]
        elif (
            data_conf == "direct_actual"
            and bank_coverage_ratio >= 0.9
            and est_fwd_margin >= 4.0
            and n1_margin >= 1.5
            and (sim_res["sim2mw_normal_exceed_hours"] or 0) == 0
            and (sim_res["sim2mw_over80_hours"] or 0) < 100
            and upper_status != "tight"
            and sibling_count <= 4
        ):
            welcome_zone = "early"
        elif upper_status == "tight" or est_fwd_margin < 2.0 or bank <= 1 or (sim_res["sim2mw_normal_exceed_hours"] or 0) >= 5 or sibling_count >= 30:
            welcome_zone = "tight"
        else:
            welcome_zone = "conditional"
        stats[f"{welcome_zone}_count"] += 1

        mod_res = compute_module_scores(
            bank=bank,
            op_cap=op_cap,
            unit_bank_cap=unit_bank_cap,
            n1_firm_cap=n1_firm_cap,
            n1_margin=n1_margin,
            est_fwd_margin=est_fwd_margin,
            upper_status=upper_status,
            upper_actual_util_pct=upper_actual_util_pct,
            upper_sim2_exceed_hours=upper_sim2_exceed_hours,
            upper_inferred_by_distance=upper_inferred_by_distance,
            inferred_upper_util_pct=inferred_upper_sub["utilPct"] if inferred_upper_sub else None,
            sibling_count=sibling_count,
            upper_allocated_margin=upper_allocated_margin,
            data_conf=data_conf,
            bank_coverage_ratio=bank_coverage_ratio,
            scaled_p99_fwd=scaled_p99_fwd,
            scaled_evening_max=scaled_evening_max,
            scaled_evening_p99=scaled_evening_p99,
            scaled_p50_fwd=scaled_p50_fwd,
            actual_peak_rev=actual_peak_rev,
            seasonal_stress=seasonal_stress,
            avail_self=avail_self,
            curtail=curtail,
            sim_res=sim_res,
            manual_overlay=manual_ov,
        )
        stats[f"m2_{mod_res['m2Status']}"] += 1
        if mod_res["m2Capped35"]:
            stats["m2_capped_35_count"] += 1
        if mod_res["spikeSuspected"]:
            stats["spike_suspected_count"] += 1

        seismic_risk = infer_seismic_risk(pref, f"{display_name} {upper_eq}")

        sib_note = f"兄弟{sibling_count}件" + (f"/按分上限{upper_allocated_margin}MW" if upper_allocated_margin is not None else "")
        if upper_inferred_by_distance and inferred_upper_sub:
            sib_note += f"/最寄一次:{inferred_upper_sub['name']}({inferred_upper_sub['distKm']}km,負荷{inferred_upper_sub['utilPct']}%)"
        if data_conf == "direct_actual":
            spk_txt = " [スパイク疑い]" if mod_res["spikeSuspected"] else ""
            out_txt = f" [異常値{outlier_removed_cnt}h除外]" if outlier_removed_cnt > 0 else ""
            conf_note = (
                f"【東電実測・厳格v4.8】列:{matched_col} / 実測p99:{actual_p99_fwd}MW(最大負荷:{actual_peak_fwd}MW, 夕方p99:{actual_evening_p99}MW{spk_txt}{out_txt})"
                f" / +2MW超過:{sim_res['sim2mw_normal_exceed_hours']}h 80%超:{sim_res['sim2mw_over80_hours']}h 最小残:{sim_res['sim2mw_min_margin_mw']}MW"
                f" / 上位({sib_note}) / 厳格空き:{est_fwd_margin}MW(N-1残:{n1_margin}MW)"
            )
        elif data_conf == "upper_actual":
            conf_note = (
                f"【東電実測・上位連動v4.8】列:{matched_col} / 上位負荷率:{upper_actual_util_pct}% / 上位({sib_note})"
                f" / 厳格推定空き:{est_fwd_margin}MW(N-1残:{n1_margin}MW)"
            )
        else:
            conf_note = (
                f"【東電予想CSVのみ(未実測)v4.8】運用:{op_cap}MW / N-1実効:{n1_firm_cap}MW / 発電空({avail_self}MW)"
                f" / 上位({sib_note}) / 保守的空き上限:{est_fwd_margin}MW"
            )

        all_items.append({
            "id": f"tepco-{pref}-{norm_key}-{rec['row_i']}",
            "name": display_name,
            "pref": pref,
            "area": "東京",
            "osmRegion": osm_region,
            "address": f"{pref} {nearest_city}（座標:{coord_accuracy} / {coord_note}）",
            "nearestCity": nearest_city,
            "lat": lat,
            "lng": lng,
            "coordAccuracy": coord_accuracy,
            "coordSource": coord_src,
            "coordNote": coord_note,
            "seismicRisk": seismic_risk,
            "welcomeZone": welcome_zone,
            "bankCount": bank,
            "ratedCapacity": round(rated, 1),
            "opCapacity": round(op_cap, 1),
            "unitBankCapMW": unit_bank_cap,
            "n1FirmCapMW": n1_firm_cap,
            "n1MarginMW": n1_margin,
            "n1Status": n1_status,
            "genAvailable": round(avail_self, 1),
            "genAvailableUpper": round(avail_up, 1),
            "curtailmentRisk": curtail,
            "upperEquip": upper_eq,
            "upperInferredByDistance": upper_inferred_by_distance,
            "inferredUpperSub": inferred_upper_sub,
            "upperSim2mwExceedHours": upper_sim2_exceed_hours,
            "manualOverlay": manual_ov,
            "dataConfidence": data_conf,
            "matchedFlowCol": matched_col,
            "outlierRemovedCount": outlier_removed_cnt,
            "outlierMaxAbsMW": outlier_max_abs_mw if outlier_removed_cnt > 0 else None,
            "actualPeakForwardMW": actual_peak_fwd,
            "actualP99ForwardMW": actual_p99_fwd,
            "actualP95ForwardMW": actual_p95_fwd,
            "actualP50ForwardMW": actual_p50_fwd,
            "actualEveningPeakMW": actual_evening_p99,
            "actualEveningMaxMW": actual_evening_max,
            "actualPeakReverseMW": actual_peak_rev,
            "actualUtilPct": actual_util_pct,
            "upperActualUtilPct": upper_actual_util_pct,
            "seasonalStressRatio": seasonal_stress,
            "safetyFactorUsed": safety_factor_used,
            "bankCoverageRatio": bank_coverage_ratio,
            "upperSiblingCount": sibling_count,
            "upperSiblingOpCapMW": sibling_op_sum,
            "upperAllocatedMarginMW": upper_allocated_margin,
            "estForwardMarginMW": est_fwd_margin,
            "sim2mw_normal_exceed_hours": sim_res["sim2mw_normal_exceed_hours"],
            "sim2mw_over70_hours": sim_res["sim2mw_over70_hours"],
            "sim2mw_over80_hours": sim_res["sim2mw_over80_hours"],
            "sim2mw_over90_hours": sim_res["sim2mw_over90_hours"],
            "sim2mw_n1_exceed_hours": sim_res["sim2mw_n1_exceed_hours"],
            "sim2mw_min_margin_mw": sim_res["sim2mw_min_margin_mw"],
            "sim2mw_min_margin_max_mw": sim_res["sim2mw_min_margin_max_mw"],
            "sim25mw_normal_exceed_hours": sim_res["sim25mw_normal_exceed_hours"],
            "sim25mw_over80_hours": sim_res["sim25mw_over80_hours"],
            "sim25mw_min_margin_mw": sim_res["sim25mw_min_margin_mw"],
            "monthlyForwardMax": monthly_fwd,
            "monthlyReverseMax": monthly_rev,
            "monthlyAvgMW": monthly_avg,
            "seasonalSummary": seasonal_summary,
            "upperGridStatus": upper_status,
            "feederSpace": "open" if bank >= 3 else ("check" if bank == 2 else "tight"),
            "bessCompetition": bess_comp,
            "closureSignal": "no",
            "pvCongestion": pv_cong,
            "demandTrend": meta["trend"],
            "peakProfile": peak_profile,
            "roadDistance": 1.5,
            "lineRouteType": meta["route"],
            "hvReinforcementNeed": "minor",
            "zoning": "industrial",
            "hazardFiber": "good" if seismic_risk == "very_safe" else "check",
            "pvPotential": meta["pvPot"],
            "modelVersion": "v4.8_phase1a_strict",
            "modules": mod_res["modules"],
            "m2Status": mod_res["m2Status"],
            "nightPeakMaxUtil": mod_res["nightPeakMaxUtil"],
            "nightP99Util": mod_res["nightP99Util"],
            "nightN1Util": mod_res["nightN1Util"],
            "spikeSuspected": mod_res["spikeSuspected"],
            "m2Capped35": mod_res["m2Capped35"],
            "n1RiskFlag": mod_res["n1RiskFlag"],
            "bottleneckIndex": mod_res["bottleneckIndex"],
            "bottleneckModule": mod_res["bottleneckModule"],
            "bottleneckReason": mod_res["bottleneckReason"],
            "opportunityIndex": mod_res["opportunityIndex"],
            "potentialIndex": mod_res["potentialIndex"],
            "moduleDetails": mod_res["moduleDetails"],
            "officialMemo": f"{conf_note} | 出力制御:{curtail or '-'} | 上位設備:{upper_eq or '-'}",
            "diffStatus": "unchanged",
            "diffDetail": "",
        })

    return all_items, stats


def apply_diff(new_items: list, old_items: list) -> dict:
    old_map = {(x.get("pref"), normalize_sub_name(x.get("name", ""))): x for x in old_items}
    summary = {"added": 0, "improved": 0, "tightened": 0, "unchanged": 0}
    for item in new_items:
        key = (item["pref"], normalize_sub_name(item["name"]))
        old = old_map.get(key)
        if not old:
            item["diffStatus"] = "new"
            item["diffDetail"] = "新規追加"
            summary["added"] += 1
        else:
            d_self = round(item["genAvailable"] - float(old.get("genAvailable", 0)), 1)
            d_op = round(item["opCapacity"] - float(old.get("opCapacity", 0)), 1)
            if d_op > 0 or d_self > 0:
                item["diffStatus"] = "improved"
                item["diffDetail"] = f"容量/空き増(運用{d_op:+.1f}MW,空{d_self:+.1f}MW)"
                summary["improved"] += 1
            elif d_op < 0 or d_self < 0:
                item["diffStatus"] = "changed"
                item["diffDetail"] = f"変動(運用{d_op:+.1f}MW,空{d_self:+.1f}MW)"
                summary["tightened"] += 1
            else:
                summary["unchanged"] += 1
    return summary


def ingest_forecast_bytes(content: bytes, label: str, is_zip: bool, is_trunk: bool, upper_equip_map: dict, primary_subs_raw: list, all_dist_rows: list):
    if is_zip:
        with zipfile.ZipFile(io.BytesIO(content)) as zf:
            for fname in zf.namelist():
                if fname.lower().endswith(".csv"):
                    try:
                        disp_name = fname.encode("cp437").decode("cp932")
                    except Exception:
                        disp_name = fname
                    rows = parse_forecast_csv(decode_bytes(zf.read(fname)), f"{label} {disp_name}", is_trunk, upper_equip_map, primary_subs_raw)
                    all_dist_rows.extend(rows)
    else:
        rows = parse_forecast_csv(decode_bytes(content), label, is_trunk, upper_equip_map, primary_subs_raw)
        all_dist_rows.extend(rows)


def print_pinpoint_verify(all_items: list, target_pref: str, target_name: str):
    t_norm = normalize_sub_name(target_name)
    matches = [
        x for x in all_items
        if x["pref"] == target_pref and normalize_sub_name(x["name"]) == t_norm
    ]
    if not matches:
        print(f"  [PINPOINT] {target_pref} {target_name}: レコードなし")
        return
    for it in matches:
        out_str = f"異常値{it['outlierRemovedCount']}h除外(最大{it['outlierMaxAbsMW']}MW)" if it["outlierRemovedCount"] > 0 else "異常値0件"
        print(
            f"  [PINPOINT] {it['pref']} {it['name']} ({it['bankCount']}B×{it['unitBankCapMW']}MW, 運用{it['opCapacity']}MW): "
            f"実測最大負荷={it['actualPeakForwardMW']}MW / p99={it['actualP99ForwardMW']}MW / 夕方p99={it['actualEveningPeakMW']}MW | "
            f"厳格空き={it['estForwardMarginMW']}MW / +2MW最小残={it['sim2mw_min_margin_mw']}MW | "
            f"上位兄弟={it['upperSiblingCount']}件 | +2MW超過={it['sim2mw_normal_exceed_hours']}h / 80%超={it['sim2mw_over80_hours']}h | "
            f"M1:{it['modules']['m1']} / M2:{it['modules']['m2']} / BN:{it['bottleneckIndex']} ({it['bottleneckReason']}) | {out_str}"
        )


def main():
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    now_jst = datetime.now(JST)
    print(f"[INFO] 東電PG実データ完全取得開始 v4.8/異常値駆除+厳格スコアリング版 (osmium={HAS_OSMIUM}, curl_cffi={HAS_CFFI}): {BASE_URL}")

    osm_coords, places, pbf_admin_polys, pbf_stats = load_or_build_osm_coords()
    print(
        f"[INFO] PBF別抽出件数: "
        f"kanto-latest.osm.pbf={pbf_stats['kanto_keys']}キー({pbf_stats['kanto_pts']}地点) / "
        f"chubu-latest.osm.pbf(山梨・静岡東部BBOX)={pbf_stats['chubu_keys']}キー({pbf_stats['chubu_pts']}地点) | "
        f"統合合計={len(osm_coords)}キー / 自治体参照点={len(places)}件"
    )

    pref_boundaries = load_or_build_pref_boundaries(pbf_admin_polys)
    overrides = load_substation_overrides()
    manual_overlays = load_manual_overlays()
    gsi_cache = load_gsi_approx_cache()

    links = fetch_tepco_links()
    print(f"[INFO] 検出リンク -> 予想潮流(都県):{len(links['forecast_pref'])}件 / 予想潮流(基幹):{len(links['forecast_trunk'])}件 / 潮流実績ZIP:{len(links['actual_zips'])}件")

    upper_equip_map = {}
    primary_subs_raw = []
    all_dist_rows = []
    for item in links["forecast_trunk"]:
        try:
            r = smart_get(item["url"], timeout=60)
            ingest_forecast_bytes(r.content, item["label"], ".zip" in item["url"].lower(), True, upper_equip_map, primary_subs_raw, all_dist_rows)
        except Exception as e:
            print(f"  [WARN] 基幹スキップ: {e}")

    for item in links["forecast_pref"]:
        try:
            r = smart_get(item["url"], timeout=60)
            ingest_forecast_bytes(r.content, item["label"], ".zip" in item["url"].lower(), False, upper_equip_map, primary_subs_raw, all_dist_rows)
            time.sleep(0.2)
        except Exception as e:
            print(f"  [WARN] 都県スキップ ({item['label']}): {e}")

    if RAW_DIR.exists():
        for p in sorted(RAW_DIR.glob("*")):
            if p.suffix.lower() in (".zip", ".csv"):
                ingest_forecast_bytes(p.read_bytes(), p.name, p.suffix.lower() == ".zip", False, upper_equip_map, primary_subs_raw, all_dist_rows)

    if not all_dist_rows:
        raise RuntimeError("配電用変電所の抽出件数が0件でした。")

    flow_index = load_actual_flow_zips(links["actual_zips"])
    print(f"[INFO] 潮流実績解析完了: ZIP={flow_index['meta']['zipsLoaded']}件 / CSV={flow_index['meta']['csvFilesParsed']}件 / 集計系列={flow_index['meta']['seriesCount']}本")

    primary_sub_index = build_primary_substation_index(primary_subs_raw, flow_index, osm_coords, pref_boundaries)

    all_items, stats = build_substation_records(
        all_dist_rows, upper_equip_map, flow_index, osm_coords, places,
        pref_boundaries, overrides, gsi_cache, primary_sub_index, manual_overlays,
    )
    save_gsi_approx_cache(gsi_cache)

    pref_counts = defaultdict(int)
    for x in all_items:
        pref_counts[x["pref"]] += 1

    old_items = []
    if OUT_JSON.exists():
        try:
            old_data = json.loads(OUT_JSON.read_text(encoding="utf-8"))
            old_items = old_data.get("substations", old_data if isinstance(old_data, list) else [])
        except Exception:
            pass

    diff_summary = apply_diff(all_items, old_items)
    payload = {
        "schemaVersion": SCHEMA_VERSION,
        "snapshotDate": now_jst.strftime("%Y-%m-%d"),
        "updatedAt": now_jst.strftime("%Y-%m-%d %H:%M JST"),
        "sourceUrl": BASE_URL,
        "area": "東京電力パワーグリッド",
        "modelVersion": "v4.8_phase1a_strict",
        "totalCount": len(all_items),
        "pbfStats": pbf_stats,
        "actualFlowStats": stats,
        "actualFlowMeta": flow_index["meta"],
        "diffSummary": diff_summary,
        "substations": all_items,
    }
    OUT_JSON.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    with OUT_CSV.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow([
            "都県", "変電所名", "OSMリージョン", "連系有望判定", "ボトルネック指数", "ボトルネック要因", "M1一次系統", "M2実潮流", "M2状態",
            "+2MW通常超過h", "+2MW_80%超h", "+2MW_70%超h", "+2MW_N1超過h", "+2MW最小残余MW(p99)", "+2.5MW最小残余MW",
            "異常値除外h", "除外最大MW",
            "夜間p99負荷%", "夜間瞬間最大%", "夜間N-1負荷%", "スパイク疑い", "M2_35点キャップ",
            "データ根拠", "地震BCP", "バンク数", "単機MW", "バンク網羅率",
            "設備MW", "運用MW", "N-1実効MW", "N-1空きMW",
            "実測最大負荷MW", "実測夕方p99MW", "実測p99MW", "実測最大逆潮流MW",
            "季節変動倍率", "適用安全率", "上位兄弟数", "上位距離参考", "上位按分上限MW", "順潮流空き推計MW",
            "上位実測負荷率%", "発電空(当該)MW", "発電空(上位)MW", "出力制御", "上位設備",
            "紐づけ実測列", "緯度", "経度", "座標確度", "周辺自治体"
        ])
        for x in all_items:
            w.writerow([
                x["pref"], x["name"], x["osmRegion"], x["welcomeZone"], x["bottleneckIndex"], x["bottleneckReason"],
                x["modules"]["m1"], x["modules"]["m2"], x["m2Status"],
                x["sim2mw_normal_exceed_hours"] if x["sim2mw_normal_exceed_hours"] is not None else "",
                x["sim2mw_over80_hours"] if x["sim2mw_over80_hours"] is not None else "",
                x["sim2mw_over70_hours"] if x["sim2mw_over70_hours"] is not None else "",
                x["sim2mw_n1_exceed_hours"] if x["sim2mw_n1_exceed_hours"] is not None else "",
                x["sim2mw_min_margin_mw"] if x["sim2mw_min_margin_mw"] is not None else "",
                x["sim25mw_min_margin_mw"] if x["sim25mw_min_margin_mw"] is not None else "",
                x["outlierRemovedCount"],
                x["outlierMaxAbsMW"] if x["outlierMaxAbsMW"] is not None else "",
                x["nightP99Util"] if x["nightP99Util"] is not None else "",
                x["nightPeakMaxUtil"] if x["nightPeakMaxUtil"] is not None else "",
                x["nightN1Util"] if x["nightN1Util"] is not None else "",
                "YES" if x["spikeSuspected"] else "NO",
                "YES" if x["m2Capped35"] else "NO",
                x["dataConfidence"], x["seismicRisk"],
                x["bankCount"], x["unitBankCapMW"], x["bankCoverageRatio"],
                x["ratedCapacity"], x["opCapacity"], x["n1FirmCapMW"], x["n1MarginMW"],
                x["actualPeakForwardMW"] if x["actualPeakForwardMW"] is not None else "",
                x["actualEveningPeakMW"] if x["actualEveningPeakMW"] is not None else "",
                x["actualP99ForwardMW"] if x["actualP99ForwardMW"] is not None else "",
                x["actualPeakReverseMW"] if x["actualPeakReverseMW"] is not None else "",
                x["seasonalStressRatio"], x["safetyFactorUsed"],
                x["upperSiblingCount"],
                "YES" if x["upperInferredByDistance"] else "NO",
                x["upperAllocatedMarginMW"] if x["upperAllocatedMarginMW"] is not None else "",
                x["estForwardMarginMW"],
                x["upperActualUtilPct"] if x["upperActualUtilPct"] is not None else "",
                x["genAvailable"], x["genAvailableUpper"], x["curtailmentRisk"],
                x["upperEquip"], x["matchedFlowCol"], x["lat"], x["lng"],
                x["coordAccuracy"], x["nearestCity"]
            ])

    # === 検算用コンソールログ出力 ===
    total_n = max(1, len(all_items))
    b90 = sum(1 for x in all_items if x["bottleneckIndex"] >= 90)
    b80 = sum(1 for x in all_items if 80 <= x["bottleneckIndex"] < 90)
    b70 = sum(1 for x in all_items if 70 <= x["bottleneckIndex"] < 80)
    b60 = sum(1 for x in all_items if 60 <= x["bottleneckIndex"] < 70)
    b_lt60 = sum(1 for x in all_items if x["bottleneckIndex"] < 60)
    s_total = b90 + b80

    print("=" * 82)
    print(f"[SUMMARY] マッチ結果: 直接実測={stats['direct_actual']}件 / 上位系統実測={stats['upper_actual']}件 / CSVのみ={stats['csv_only']}件 / 確定座標(OSM+手動)={stats['osm_coords']}件")
    print(
        f"[SUMMARY] 物理サニティチェック(外れ値ガード): "
        f"異常値検出変電所={stats['outlier_affected_subs']}件 / 総除外レコード={stats['outlier_total_hours_removed']}時間 / "
        f"別系列混線リジェクト={stats['outlier_series_rejected']}件"
    )
    print(
        f"[SUMMARY] +2.0MW直接シミュレーション (直接実測{stats['direct_actual']}件対象): "
        f"通常運用容量超過(>0h)={stats['sim2mw_exceed_sub_count']}件 / "
        f"慢性混雑80%超(>=100h/年)={stats['sim2mw_chronic80_100h_count']}件 / "
        f"N-1超過(>0h,参考)={stats['sim2mw_n1_exceed_sub_count']}件"
    )
    print(
        f"[SUMMARY] bottleneckIndex 点数帯別分布 (全{len(all_items)}件): "
        f"90点+={b90}件({b90/total_n*100:.1f}%) / "
        f"80〜89点={b80}件({b80/total_n*100:.1f}%) [Sランク計80+={s_total}件({s_total/total_n*100:.1f}%)] / "
        f"70〜79点={b70}件({b70/total_n*100:.1f}%) / "
        f"60〜69点={b60}件({b60/total_n*100:.1f}%) / "
        f"60点未満={b_lt60}件({b_lt60/total_n*100:.1f}%)"
    )
    print(
        f"[SUMMARY] coordAccuracy別件数: "
        f"manual_override={stats['coord_manual_override']}件 / "
        f"exact_osm={stats['coord_exact_osm']}件 / "
        f"approx_geocoded={stats['coord_approx_geocoded']}件 / "
        f"unlocated={stats['coord_unlocated']}件 | "
        f"越境リジェクト={stats['border_rejected_count']}件"
    )
    print(
        f"[SUMMARY] 上位距離参考紐づけ={stats['upper_inferred_by_dist_count']}件 / "
        f"手動オーバーレイ適用={stats['manual_overlay_applied_count']}件 / "
        f"m2Status: measured={stats['m2_measured']}, upper_only={stats['m2_upper_only']}, unmeasured={stats['m2_unmeasured']}"
    )

    print("[VERIFY] ピンポイント検算 (加納・旭台・南佐野 ＋ 小川・清水):")
    print_pinpoint_verify(all_items, "埼玉県", "加納変電所")
    print_pinpoint_verify(all_items, "埼玉県", "旭台変電所")
    print_pinpoint_verify(all_items, "栃木県", "南佐野変電所")
    print_pinpoint_verify(all_items, "埼玉県", "小川変電所")
    print_pinpoint_verify(all_items, "栃木県", "清水変電所")

    top20 = sorted(
        all_items,
        key=lambda x: (-x["bottleneckIndex"], -x["potentialIndex"], -x["estForwardMarginMW"]),
    )[:20]
    print("[VERIFY] 新 bottleneckIndex 上位20変電所一覧 (インフレ＆同点団子解消確認):")
    for rank_i, it in enumerate(top20, 1):
        spk = " [SPIKE]" if it["spikeSuspected"] else ""
        n1f = f" [N1:{it['n1RiskFlag']}]" if it["n1RiskFlag"] != "ok" else ""
        out_f = f" [除外{it['outlierRemovedCount']}h]" if it["outlierRemovedCount"] > 0 else ""
        inf_f = f" [距離一次:{it['inferredUpperSub']['name']}{it['inferredUpperSub']['utilPct']}%]" if it["upperInferredByDistance"] and it["inferredUpperSub"] else ""
        min_m = it["sim2mw_min_margin_mw"] if it["sim2mw_min_margin_mw"] is not None else "-"
        o80 = it["sim2mw_over80_hours"] if it["sim2mw_over80_hours"] is not None else "-"
        print(
            f"  #{rank_i:02d} {it['name']} ({it['pref']}) {it['bankCount']}B×{it['unitBankCapMW']}MW | "
            f"厳格空き:{it['estForwardMarginMW']}MW | +2MW最小残:{min_m}MW | 80%超:{o80}h | "
            f"M1:{it['modules']['m1']} / M2:{it['modules']['m2']} / BN:{it['bottleneckIndex']} (pot:{it['potentialIndex']}) | "
            f"{it['coordAccuracy']} (兄弟{it['upperSiblingCount']}){out_f}{inf_f}{spk}{n1f}"
        )

    print("=" * 82)
    print(f"[DONE] 合計 {len(all_items)} 変電所を保存しました (差分: {diff_summary})")


if __name__ == "__main__":
    main()
