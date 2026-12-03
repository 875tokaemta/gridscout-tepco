#!/usr/bin/env python3
"""
東京電力パワーグリッド 系統実データ完全紐づけ自動取得スクリプト (v3 完成版)
- 全13都県 予想潮流CSV＋基幹系統の完全抽出（埼玉県/多摩の誤分類修正済）
- 2025年度 潮流実績ZIP（66kV/154kV/基幹 8,760時間・8,065系列）の自動解析
- 合算バンク列(2･3B等)のダブルカウント防止＋NFKC半角カナ正規化
- N-1実効容量・地震BCP・OSM実在座標名寄せ
"""
import csv
import io
import json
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
    from curl_cffi import requests as cffi_requests
    HAS_CFFI = True
except Exception:
    HAS_CFFI = False

BASE_URL = "https://www.tepco.co.jp/pg/consignment/system/"
OUT_DIR = Path("data")
RAW_DIR = Path("raw_csv")
OUT_JSON = OUT_DIR / "tepco_latest.json"
OUT_CSV = OUT_DIR / "tepco_latest.csv"
OSM_CACHE = OUT_DIR / "osm_tepco_coords_cache.json"

JST = timezone(timedelta(hours=9))

BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ja,en-US;q=0.9,en;q=0.8",
    "Referer": "https://www.tepco.co.jp/pg/",
    "Connection": "keep-alive",
}

PREF_META = {
    "東京都（23区）": {"center": (35.6895, 139.6917), "trend": "growing",   "urban": True,  "bess": "one",      "route": "underground", "pvPot": "low",    "seismic": "caution"},
    "東京都（多摩）": {"center": (35.6980, 139.4140), "trend": "flat",      "urban": True,  "bess": "one",      "route": "partial",     "pvPot": "low",    "seismic": "moderate"},
    "神奈川県":       {"center": (35.4437, 139.6380), "trend": "flat",      "urban": True,  "bess": "one",      "route": "partial",     "pvPot": "low",    "seismic": "caution"},
    "埼玉県":         {"center": (35.8617, 139.6455), "trend": "flat",      "urban": False, "bess": "one",      "route": "overhead",    "pvPot": "medium", "seismic": "moderate"},
    "千葉県":         {"center": (35.6073, 140.1063), "trend": "flat",      "urban": False, "bess": "multiple", "route": "overhead",    "pvPot": "high",   "seismic": "caution"},
    "茨城県":         {"center": (36.3418, 140.4468), "trend": "declining", "urban": False, "bess": "one",      "route": "overhead",    "pvPot": "high",   "seismic": "moderate"},
    "栃木県":         {"center": (36.5657, 139.8836), "trend": "declining", "urban": False, "bess": "none",     "route": "overhead",    "pvPot": "high",   "seismic": "very_safe"},
    "群馬県":         {"center": (36.3911, 139.0608), "trend": "declining", "urban": False, "bess": "none",     "route": "overhead",    "pvPot": "high",   "seismic": "very_safe"},
    "福島県":         {"center": (37.3900, 140.3800), "trend": "declining", "urban": False, "bess": "none",     "route": "overhead",    "pvPot": "high",   "seismic": "moderate"},
    "長野県":         {"center": (36.2300, 138.2500), "trend": "declining", "urban": False, "bess": "none",     "route": "overhead",    "pvPot": "high",   "seismic": "very_safe"},
    "新潟県":         {"center": (37.4500, 138.8500), "trend": "declining", "urban": False, "bess": "none",     "route": "overhead",    "pvPot": "medium", "seismic": "moderate"},
    "山梨県":         {"center": (35.6642, 138.5684), "trend": "declining", "urban": False, "bess": "one",      "route": "overhead",    "pvPot": "high",   "seismic": "high_risk"},
    "静岡県":         {"center": (35.1028, 138.8595), "trend": "declining", "urban": False, "bess": "one",      "route": "overhead",    "pvPot": "medium", "seismic": "high_risk"},
}

ALL_PREF_KEYWORDS = [
    ("神奈川", "kanagawa"), ("埼玉", "saitama"), ("千葉", "chiba"),
    ("茨城", "ibaraki"), ("栃木", "tochigi"), ("群馬", "gunma"),
    ("山梨", "yamanashi"), ("静岡", "shizuoka"),
    ("福島", "fukushima"), ("長野", "nagano"), ("新潟", "niigata"),
]

DATE_RE = re.compile(r"^\s*(?:20\d{2}[/\-]\d{1,2}[/\-]\d{1,2}|\d{4}年\d{1,2}月\d{1,2}日)")
TIME_RE = re.compile(r"(\d{1,2})\s*[:：時]")
MULTI_BANK_RE = re.compile(r"\d+\s*[・･,、\-]\s*\d+.*B$", re.I)
SINGLE_BANK_RE = re.compile(r"(?:^|[\s\-－ー_])(\d+)B$", re.I)


def nfkc(s: str) -> str:
    return unicodedata.normalize("NFKC", str(s or ""))


def get_cell(row: list, idx: int) -> str:
    if idx >= 0 and idx < len(row):
        return row[idx].strip()
    return ""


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
    """saitama の中に tama が含まれる誤爆を防ぐため、各県を先に判定"""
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
    s = nfkc(name)
    s = re.sub(r"[\s　（）()［］\[\]・･\-ー−_]", "", s)
    s = re.sub(r"(東京電力パワーグリッド|東京電力|配電用変電所|変電所|開閉所|変電|変|開|局)$", "", s)
    s = re.sub(r"(第?[0-9]+号?|[0-9]+B)$", "", s)
    return s


def normalize_line_name(name: str) -> str:
    s = nfkc(name)
    s = re.sub(r"[\s　（）()［］\[\]・･\-ー−_]", "", s)
    s = re.sub(r"[0-9・、,]+L$", "", s)
    s = re.sub(r"^(66kV|154kV|275kV|500kV)", "", s, flags=re.I)
    return s


def normalize_equip_id(s: str) -> str:
    return re.sub(r"[\s　]+", "", nfkc(s))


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


def fetch_osm_substation_coords() -> dict:
    if OSM_CACHE.exists():
        age_days = (time.time() - OSM_CACHE.stat().st_mtime) / 86400
        if age_days < 30:
            try:
                cached = json.loads(OSM_CACHE.read_text(encoding="utf-8"))
                if len(cached) > 100:
                    # キャッシュキーもNFKC正規化して再構築
                    norm_cached = {normalize_sub_name(k): tuple(v) for k, v in cached.items()}
                    print(f"[INFO] OSM座標キャッシュ使用: {len(norm_cached)}件")
                    return norm_cached
            except Exception:
                pass

    endpoints = [
        "https://overpass-api.de/api/interpreter",
        "https://overpass.kumi.systems/api/interpreter",
        "https://lz4.overpass-api.de/api/interpreter",
    ]
    bboxes = ["34.60,137.80,36.10,141.00", "36.10,137.80,38.00,141.10"]
    osm_headers = {
        "User-Agent": "GridScout66kV/1.0 (https://github.com/gridscout-tepco)",
        "Accept": "application/json",
    }
    coords = {}
    for bbox in bboxes:
        query = f'[out:json][timeout:45];(node["power"="substation"]["name"]({bbox});way["power"="substation"]["name"]({bbox}););out center;'
        for ep in endpoints:
            try:
                res = requests.post(ep, data={"data": query}, headers=osm_headers, timeout=55)
                res.raise_for_status()
                for el in res.json().get("elements", []):
                    name = el.get("tags", {}).get("name", "")
                    lat = el.get("lat") or el.get("center", {}).get("lat")
                    lng = el.get("lon") or el.get("center", {}).get("lon")
                    if name and lat and lng:
                        coords[normalize_sub_name(name)] = (round(float(lat), 5), round(float(lng), 5))
                break
            except Exception as e:
                print(f"  [WARN] OSM失敗 ({ep}): {e}")
        time.sleep(1.5)

    if len(coords) > 50:
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        OSM_CACHE.write_text(json.dumps(coords, ensure_ascii=False), encoding="utf-8")
    return coords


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


def summarize_series(vals_by_meta: list, col_label: str):
    if len(vals_by_meta) < 24:
        return None
    night_vals = [v for (m, h, v) in vals_by_meta if h >= 19 and h <= 22]
    night_avg = (sum(night_vals) / len(night_vals)) if night_vals else 0.0
    sign = -1.0 if night_avg < -0.05 else 1.0

    fwd_vals, rev_vals = [], []
    m_fwd, m_rev = [0.0] * 12, [0.0] * 12
    sum_day_max, win_night_max = 0.0, 0.0

    for m, h, raw_v in vals_by_meta:
        v = raw_v * sign
        mi = min(11, max(0, m - 1))
        if v >= 0:
            fwd_vals.append(v)
            if v > m_fwd[mi]:
                m_fwd[mi] = v
            if m in (7, 8, 9) and h >= 10 and h <= 16 and v > sum_day_max:
                sum_day_max = v
            if m in (12, 1, 2) and h >= 17 and h <= 22 and v > win_night_max:
                win_night_max = v
        else:
            rv = -v
            rev_vals.append(rv)
            if rv > m_rev[mi]:
                m_rev[mi] = rv

    if not fwd_vals and not rev_vals:
        return None

    fwd_sorted = sorted(fwd_vals) if fwd_vals else [0.0]
    peak_fwd = fwd_sorted[-1]
    p95_fwd = fwd_sorted[int(len(fwd_sorted) * 0.95)] if len(fwd_sorted) > 20 else peak_fwd
    peak_rev = max(rev_vals) if rev_vals else 0.0

    if sum_day_max > win_night_max * 1.12 and sum_day_max > 0:
        peak_profile = "day_summer"
    elif win_night_max > sum_day_max * 1.12 and win_night_max > 0:
        peak_profile = "night_winter"
    else:
        peak_profile = "balanced"

    return {
        "colLabel": nfkc(col_label),
        "hours": len(vals_by_meta),
        "signDetected": "+" if sign > 0 else "-",
        "peakForwardMW": round(peak_fwd, 2),
        "p95ForwardMW": round(p95_fwd, 2),
        "peakReverseMW": round(peak_rev, 2),
        "peakProfile": peak_profile,
        "reverseHeavy": peak_rev >= max(1.0, peak_fwd * 0.65),
        "monthlyForwardMax": [round(x, 1) for x in m_fwd],
        "monthlyReverseMax": [round(x, 1) for x in m_rev],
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
    # ★修正：合算バンク列(例: 2・3B, 1・2・3・4B)と単体バンク列(1B, 2B, 3B)を厳密分離してダブルカウントを防止
    multi_bank_subs = {}
    single_bank_groups = defaultdict(list)

    for c, lbl in col_labels.items():
        if "線" in lbl:
            continue
        sub_part = re.split(r"[\s\-－ー_]", lbl)[0]
        skey = normalize_sub_name(sub_part)
        if not skey:
            continue
        if MULTI_BANK_RE.search(lbl):
            # 既に合算済みの列（例：1・2・3B）は単独で採用
            multi_bank_subs[skey] = c
        elif SINGLE_BANK_RE.search(lbl):
            single_bank_groups[skey].append(c)

    # 合算済み列が存在しない変電所のみ、単体バンク列(2本以上)を同時刻合算する
    need_sum_groups = {
        skey: cols for skey, cols in single_bank_groups.items()
        if len(cols) >= 2 and skey not in multi_bank_subs
    }
    bank_group_series = {skey: [] for skey in need_sum_groups}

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

        for skey, cols in need_sum_groups.items():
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

    # 1) 既存合算列 (例: 1・2・3B) を最優先登録
    for skey, c in multi_bank_subs.items():
        st = summarize_series(col_series[c], col_labels[c])
        if st:
            st["volt"] = volt
            register_sub(skey, st, volt_prio * 10 + 5)
            registered += 1

    # 2) 単体バンク同時刻合算 (合算列がない変電所のみ)
    for skey, series in bank_group_series.items():
        st = summarize_series(series, f"{skey}(変) 全バンク合算({len(need_sum_groups[skey])}B)")
        if st:
            st["volt"] = volt
            register_sub(skey, st, volt_prio * 10 + 4)
            registered += 1

    # 3) 個別列（送電線・単一バンク変電所）
    for c, series in col_series.items():
        lbl = col_labels[c]
        st = summarize_series(series, lbl)
        if not st:
            continue
        st["volt"] = volt
        registered += 1

        for lm in re.findall(r"([^\s\-－ー_()（）]+?(?:幹線|支線|線))", lbl):
            lkey = normalize_line_name(lm)
            if lkey:
                prev = flow_index["by_line"].get((pref_hint, lkey))
                if not prev or st["peakForwardMW"] > prev["peakForwardMW"]:
                    flow_index["by_line"][(pref_hint, lkey)] = st
                prev_any = flow_index["by_line_any"].get(lkey)
                if not prev_any or st["peakForwardMW"] > prev_any["peakForwardMW"]:
                    flow_index["by_line_any"][lkey] = st

        sub_matches = re.findall(r"([^\s\-－ー_()（）]+?)(?:\(変\)|変電所)", lbl)
        if not sub_matches and "線" not in lbl:
            sub_matches = [re.split(r"[\s\-－ー_]", lbl)[0]]
        for sm in sub_matches:
            skey = normalize_sub_name(sm)
            if skey:
                p = volt_prio * 10 + (1 if "線" in lbl else 2)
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


def parse_forecast_csv(text: str, source_hint: str, is_trunk: bool, upper_equip_map: dict) -> list:
    reader = list(csv.reader(io.StringIO(text)))
    if not reader:
        return []

    header_idx = -1
    for i, row in enumerate(reader[:30]):
        joined = "".join(row)
        if ("変電所" in joined or "設備名" in joined or "設備名称" in joined) and ("運用容量" in joined or "空容量" in joined or "設備容量" in joined):
            header_idx = i
            break
    if header_idx < 0:
        return []

    top_row = reader[header_idx]
    next_row = reader[header_idx + 1] if header_idx + 1 < len(reader) else []
    use_two_row = any(k in "".join(next_row) for k in ("当該", "上位", "MW", "台数", "設備", "予想"))
    max_len = max(len(top_row), len(next_row) if use_two_row else 0)
    headers = []
    for idx in range(max_len):
        h1 = get_cell(top_row, idx)
        h2 = get_cell(next_row, idx) if use_two_row else ""
        headers.append(re.sub(r"\s+", "", nfkc(h1 + h2)))

    data_start = header_idx + (2 if use_two_row else 1)

    def find_col(patterns):
        for p in patterns:
            for idx, h in enumerate(headers):
                if re.search(p, h):
                    return idx
        return -1

    c_no = find_col([r"設備No", r"変電所No", r"設備番号", r"^変電所$", r"^送電線$", r"^No$"])
    c_name = find_col([r"変電所名", r"送電線名", r"設備名称", r"設備名"])
    c_volt = find_col([r"電圧"])
    c_bank = find_col([r"台数", r"バンク", r"回線数"])
    c_rated = find_col([r"設備容量"])
    c_op = find_col([r"運用容量"])
    c_forecast = find_col([r"予想潮流"])
    c_avail_self = find_col([r"空容量.*当該", r"当該設備", r"空容量\(MW\)", r"^空容量$"])
    c_avail_up = find_col([r"空容量.*上位", r"上位系等考慮"])
    c_curtail = find_col([r"出力制御", r"平常時"])
    c_upper = find_col([r"上位系設備", r"上位系統"])

    if c_name < 0:
        return []

    pref_from_file = detect_pref(source_hint, default="")
    dist_rows = []

    for row_i, row in enumerate(reader[data_start:]):
        raw_name = get_cell(row, c_name)
        if not raw_name or raw_name in ("-", "－", "―", "変電所名", "送電線名", "設備名"):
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
        upper_eq = get_cell(row, c_upper)

        pref = pref_from_file or detect_pref(" ".join(row), default="群馬県")

        is_line = ("soudensen" in source_hint.lower()) or ("線" in raw_name) or ("幹線" in raw_name)
        is_high_volt = is_trunk or any(v in volt_str for v in ("500", "275", "154"))
        is_explicit_dist = ("66/6" in volt_str) or ("22/6" in volt_str) or ("6.6" in volt_str)

        if (is_line or is_high_volt) and not is_explicit_dist:
            up_rec = {
                "name": nfkc(raw_name),
                "no": no_str,
                "pref": pref,
                "opCapacity": op_cap or rated,
                "forecastFlow": abs(fc_flow) if fc_flow != -9999.0 else None,
                "curtail": curtail,
            }
            if no_str:
                upper_equip_map[normalize_equip_id(no_str)] = up_rec
            lkey = normalize_line_name(raw_name)
            if lkey:
                upper_equip_map[lkey] = up_rec
            skey = normalize_sub_name(raw_name)
            if skey:
                upper_equip_map[skey] = up_rec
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
            "upper_eq": upper_eq,
        })

    return dist_rows


def build_substation_records(dist_rows: list, upper_equip_map: dict, flow_index: dict, osm_coords: dict) -> tuple:
    all_items = []
    dedup = set()
    stats = {"direct_actual": 0, "upper_actual": 0, "csv_only": 0, "osm_coords": 0}

    for rec in dist_rows:
        pref = rec["pref"]
        raw_name = rec["raw_name"]
        norm_key = normalize_sub_name(raw_name)
        dedup_key = (pref, norm_key)
        if dedup_key in dedup:
            continue
        dedup.add(dedup_key)

        meta = PREF_META.get(pref, PREF_META["群馬県"])
        bank = rec["bank"]
        op_cap = rec["op_cap"]
        rated = rec["rated"] if rec["rated"] > 0 else op_cap
        avail_self = rec["avail_self"]
        avail_up = rec["avail_up"]
        curtail = rec["curtail"]
        upper_eq = rec["upper_eq"]

        if norm_key in osm_coords:
            lat, lng = osm_coords[norm_key]
            coord_src = "osm"
            stats["osm_coords"] += 1
        else:
            h = abs(hash(pref + raw_name))
            lat = round(meta["center"][0] + ((h % 200) - 100) * 0.0018, 5)
            lng = round(meta["center"][1] + (((h // 200) % 200) - 100) * 0.0022, 5)
            coord_src = "approx"

        unit_bank_cap = round(rated / bank, 1)
        if bank <= 1:
            n1_firm_cap = 0.0
            n1_status = "none"
        else:
            n1_firm_cap = round(min(op_cap, unit_bank_cap * (bank - 1) * 1.25), 1)
            n1_status = "strong" if bank >= 3 else "standard"

        direct_st = flow_index["by_sub"].get((pref, norm_key)) or flow_index["by_sub_any"].get(norm_key)

        upper_st = None
        upper_meta_csv = None
        if upper_eq:
            for seg in re.split(r"[,、\n/／]+", upper_eq):
                seg_id = normalize_equip_id(seg)
                if not upper_meta_csv and seg_id in upper_equip_map:
                    upper_meta_csv = upper_equip_map[seg_id]
                if upper_meta_csv and not upper_st:
                    uname = upper_meta_csv["name"]
                    ul = normalize_line_name(uname)
                    us = normalize_sub_name(uname)
                    upper_st = flow_index["by_line"].get((pref, ul)) or flow_index["by_line_any"].get(ul) or flow_index["by_sub"].get((pref, us)) or flow_index["by_sub_any"].get(us)
                lkey = normalize_line_name(seg)
                skey = normalize_sub_name(seg)
                if not upper_meta_csv and lkey in upper_equip_map:
                    upper_meta_csv = upper_equip_map[lkey]
                if not upper_st and lkey:
                    upper_st = flow_index["by_line"].get((pref, lkey)) or flow_index["by_line_any"].get(lkey)
                if not upper_st and skey:
                    upper_st = flow_index["by_sub"].get((pref, skey)) or flow_index["by_sub_any"].get(skey)

        data_conf = "csv_only"
        matched_col = ""
        actual_peak_fwd = None
        actual_p95_fwd = None
        actual_peak_rev = None
        actual_util_pct = None
        upper_actual_util_pct = None
        monthly_fwd = None
        monthly_rev = None
        peak_profile = "day_summer"
        reverse_heavy_actual = False

        if direct_st and direct_st["peakForwardMW"] <= op_cap * 1.15:
            data_conf = "direct_actual"
            matched_col = direct_st["colLabel"]
            actual_peak_fwd = direct_st["peakForwardMW"]
            actual_p95_fwd = direct_st["p95ForwardMW"]
            actual_peak_rev = direct_st["peakReverseMW"]
            actual_util_pct = round(min(100.0, (actual_peak_fwd / max(1.0, op_cap)) * 100.0), 1)
            est_fwd_margin = round(max(0.0, op_cap - actual_peak_fwd), 1)
            monthly_fwd = direct_st["monthlyForwardMax"]
            monthly_rev = direct_st["monthlyReverseMax"]
            peak_profile = direct_st["peakProfile"]
            reverse_heavy_actual = direct_st["reverseHeavy"]
            stats["direct_actual"] += 1
        elif upper_st or direct_st:
            ref_st = upper_st or direct_st
            data_conf = "upper_actual"
            matched_col = ref_st["colLabel"]
            actual_peak_fwd = ref_st["peakForwardMW"]
            actual_p95_fwd = ref_st["p95ForwardMW"]
            actual_peak_rev = ref_st["peakReverseMW"]
            monthly_fwd = ref_st["monthlyForwardMax"]
            monthly_rev = ref_st["monthlyReverseMax"]
            peak_profile = ref_st["peakProfile"]
            reverse_heavy_actual = ref_st["reverseHeavy"]

            up_op = upper_meta_csv["opCapacity"] if (upper_meta_csv and upper_meta_csv.get("opCapacity", 0) > 0) else 0.0
            if up_op > 0:
                upper_actual_util_pct = round(min(100.0, (ref_st["peakForwardMW"] / up_op) * 100.0), 1)
            else:
                est_up_cap = max(ref_st["peakForwardMW"] * 1.35, 60.0 if "1・2L" in matched_col else 35.0)
                upper_actual_util_pct = round(min(95.0, (ref_st["peakForwardMW"] / est_up_cap) * 100.0), 1)

            est_util = upper_actual_util_pct / 100.0
            if reverse_heavy_actual or (avail_self <= 3.0 and not meta["urban"]):
                est_util = max(0.32, est_util - 0.08)
            est_fwd_margin = round(max(0.5, op_cap * (1.0 - min(0.95, est_util))), 1)
            stats["upper_actual"] += 1
        elif rec["fc_flow"] is not None and op_cap > 0:
            # 予想潮流CSV自体の「予想潮流(MW)」を使って算出
            stats["csv_only"] += 1
            est_fwd_margin = round(max(0.0, op_cap - rec["fc_flow"]), 1)
        else:
            stats["csv_only"] += 1
            gen_ratio = avail_self / max(1.0, op_cap)
            est_util = 0.72 if meta["urban"] else 0.58
            if gen_ratio <= 0.10 and not meta["urban"]:
                est_util -= 0.12
            if "有" in curtail and not meta["urban"]:
                est_util -= 0.05
            if meta["trend"] == "declining":
                est_util -= 0.08
            elif meta["trend"] == "growing":
                est_util += 0.16
            if meta["bess"] == "multiple":
                est_util += 0.10
            est_fwd_margin = round(max(0.5, op_cap * (1.0 - min(0.95, max(0.30, est_util)))), 1)

        n1_margin = round(max(0.0, min(est_fwd_margin, n1_firm_cap - (op_cap - est_fwd_margin))), 1) if bank >= 2 else 0.0

        if upper_actual_util_pct is not None:
            upper_status = "tight" if upper_actual_util_pct >= 85 else ("ample" if upper_actual_util_pct <= 68 else "moderate")
        elif actual_util_pct is not None:
            upper_status = "tight" if actual_util_pct >= 88 else ("ample" if actual_util_pct <= 70 else "moderate")
        elif meta["urban"] and pref == "東京都（23区）":
            upper_status = "tight"
        elif op_cap >= 30 and not meta["urban"]:
            upper_status = "ample"
        else:
            upper_status = "moderate"

        if meta["urban"]:
            pv_cong = "urban"
        elif reverse_heavy_actual or avail_self <= 3.0 or avail_up == 0 or ("有" in curtail):
            pv_cong = "high"
        else:
            pv_cong = "standard"

        welcome_zone = "tight" if upper_status == "tight" else ("early" if (est_fwd_margin >= 8.0 and upper_status == "ample") else "conditional")
        display_name = raw_name if raw_name.endswith(("変電所", "局", "変")) else f"{raw_name}変電所"
        seismic_risk = infer_seismic_risk(pref, f"{display_name} {upper_eq}")

        if data_conf == "direct_actual":
            conf_note = f"【東電PG実測・直接一致】列:{matched_col} / 実測最大順潮流:{actual_peak_fwd}MW(95%:{actual_p95_fwd}MW) / 最大逆潮流:{actual_peak_rev}MW / 実測空き:{est_fwd_margin}MW"
        elif data_conf == "upper_actual":
            conf_note = f"【東電PG実測・上位系統連動】列:{matched_col} / 上位実測ピーク:{actual_peak_fwd}MW(負荷率{upper_actual_util_pct}%) / 推定空き:{est_fwd_margin}MW"
        else:
            conf_note = f"【東電PG予想潮流CSV】運用:{op_cap}MW / N-1実効:{n1_firm_cap}MW / 発電空(当該:{avail_self}MW, 上位:{avail_up}MW)"

        all_items.append({
            "id": f"tepco-{pref}-{norm_key}-{rec['row_i']}",
            "name": display_name,
            "pref": pref,
            "area": "東京",
            "address": f"{pref}（東電PG公式取得 / 座標:{'OSM実在' if coord_src=='osm' else '概算'}）",
            "lat": lat,
            "lng": lng,
            "coordSource": coord_src,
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
            "dataConfidence": data_conf,
            "matchedFlowCol": matched_col,
            "actualPeakForwardMW": actual_peak_fwd,
            "actualP95ForwardMW": actual_p95_fwd,
            "actualPeakReverseMW": actual_peak_rev,
            "actualUtilPct": actual_util_pct,
            "upperActualUtilPct": upper_actual_util_pct,
            "estForwardMarginMW": est_fwd_margin,
            "monthlyForwardMax": monthly_fwd,
            "monthlyReverseMax": monthly_rev,
            "upperGridStatus": upper_status,
            "feederSpace": "open" if bank >= 3 else ("check" if bank == 2 else "tight"),
            "bessCompetition": meta["bess"],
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


def ingest_forecast_bytes(content: bytes, label: str, is_zip: bool, is_trunk: bool, upper_equip_map: dict, all_dist_rows: list):
    if is_zip:
        with zipfile.ZipFile(io.BytesIO(content)) as zf:
            for fname in zf.namelist():
                if fname.lower().endswith(".csv"):
                    try:
                        disp_name = fname.encode("cp437").decode("cp932")
                    except Exception:
                        disp_name = fname
                    rows = parse_forecast_csv(decode_bytes(zf.read(fname)), f"{label} {disp_name}", is_trunk, upper_equip_map)
                    all_dist_rows.extend(rows)
    else:
        rows = parse_forecast_csv(decode_bytes(content), label, is_trunk, upper_equip_map)
        all_dist_rows.extend(rows)


def main():
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    print(f"[INFO] 東電PG実データ完全取得開始 v3 (curl_cffi={HAS_CFFI}): {BASE_URL}")

    osm_coords = fetch_osm_substation_coords()
    print(f"[INFO] OSM実在座標辞書: {len(osm_coords)}件")

    links = fetch_tepco_links()
    print(f"[INFO] 検出リンク -> 予想潮流(都県):{len(links['forecast_pref'])}件 / 予想潮流(基幹):{len(links['forecast_trunk'])}件 / 潮流実績ZIP:{len(links['actual_zips'])}件")

    upper_equip_map = {}
    all_dist_rows = []
    for item in links["forecast_trunk"]:
        try:
            r = smart_get(item["url"], timeout=60)
            ingest_forecast_bytes(r.content, item["label"], ".zip" in item["url"].lower(), True, upper_equip_map, all_dist_rows)
        except Exception as e:
            print(f"  [WARN] 基幹スキップ: {e}")

    for item in links["forecast_pref"]:
        try:
            r = smart_get(item["url"], timeout=60)
            ingest_forecast_bytes(r.content, item["label"], ".zip" in item["url"].lower(), False, upper_equip_map, all_dist_rows)
            time.sleep(0.2)
        except Exception as e:
            print(f"  [WARN] 都県スキップ ({item['label']}): {e}")

    if RAW_DIR.exists():
        for p in sorted(RAW_DIR.glob("*")):
            if p.suffix.lower() in (".zip", ".csv"):
                ingest_forecast_bytes(p.read_bytes(), p.name, p.suffix.lower() == ".zip", False, upper_equip_map, all_dist_rows)

    if not all_dist_rows:
        raise RuntimeError("配電用変電所の抽出件数が0件でした。")

    flow_index = load_actual_flow_zips(links["actual_zips"])
    print(f"[INFO] 潮流実績解析完了: ZIP={flow_index['meta']['zipsLoaded']}件 / CSV={flow_index['meta']['csvFilesParsed']}件 / 集計系列={flow_index['meta']['seriesCount']}本")

    all_items, stats = build_substation_records(all_dist_rows, upper_equip_map, flow_index, osm_coords)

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
        "updatedAt": datetime.now(JST).strftime("%Y-%m-%d %H:%M JST"),
        "sourceUrl": BASE_URL,
        "area": "東京電力パワーグリッド",
        "totalCount": len(all_items),
        "actualFlowStats": stats,
        "actualFlowMeta": flow_index["meta"],
        "diffSummary": diff_summary,
        "substations": all_items,
    }
    OUT_JSON.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    with OUT_CSV.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow([
            "都県", "変電所名", "データ根拠", "地震BCP", "バンク数", "設備MW", "運用MW", "N-1実効MW",
            "実測最大順潮流MW", "実測最大逆潮流MW", "順潮流空き推計MW", "上位実測負荷率%",
            "発電空(当該)MW", "発電空(上位)MW", "出力制御", "上位設備", "紐づけ実測列", "緯度", "経度", "座標精度"
        ])
        for x in all_items:
            w.writerow([
                x["pref"], x["name"], x["dataConfidence"], x["seismicRisk"], x["bankCount"],
                x["ratedCapacity"], x["opCapacity"], x["n1FirmCapMW"],
                x["actualPeakForwardMW"] if x["actualPeakForwardMW"] is not None else "",
                x["actualPeakReverseMW"] if x["actualPeakReverseMW"] is not None else "",
                x["estForwardMarginMW"],
                x["upperActualUtilPct"] if x["upperActualUtilPct"] is not None else "",
                x["genAvailable"], x["genAvailableUpper"], x["curtailmentRisk"],
                x["upperEquip"], x["matchedFlowCol"], x["lat"], x["lng"], x["coordSource"]
            ])

    print(f"[SUMMARY] マッチ結果: 直接実測={stats['direct_actual']}件 / 上位系統実測={stats['upper_actual']}件 / CSVのみ={stats['csv_only']}件 / OSM実在座標={stats['osm_coords']}件")
    print(f"[SUMMARY] 都県別件数: {dict(pref_counts)}")
    print(f"[DONE] 合計 {len(all_items)} 変電所を保存しました (差分: {diff_summary})")


if __name__ == "__main__":
    main()
