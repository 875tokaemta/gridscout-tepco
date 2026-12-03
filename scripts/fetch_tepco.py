#!/usr/bin/env python3
"""
東京電力パワーグリッド 系統実データ完全紐づけ自動取得スクリプト
1) 予想潮流CSV(ZIP) 全13都県＋基幹系統（配電用変電所＋上位66kV/154kV設備）
2) 66kV/154kV 潮流実績(ZIP) 年間8,760時間フルスキャン（夜間符号自動判別による順潮流・逆潮流実測ピーク算出）
3) N-1実効容量・上位系統実測負荷率の自動算出
4) 福島・長野・新潟の完全対応＆都県仮置きバイアス撤廃＆OSM実在座標取得改善
"""
import csv
import io
import json
import re
import time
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
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "ja,en-US;q=0.9,en;q=0.8",
    "Referer": "https://www.tepco.co.jp/pg/",
    "Connection": "keep-alive",
}

# 全13エリアの中心座標と基礎地域属性（山梨・静岡の不当優遇を撤廃し公的傾向ベースへ統一）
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


def smart_get(url: str, timeout: int = 90):
    """Chrome TLS偽装(curl_cffi)を優先し、失敗時に通常requestsへフォールバック"""
    if HAS_CFFI:
        for imp in ("chrome124", "chrome120", "chrome"):
            try:
                r = cffi_requests.get(url, headers=BROWSER_HEADERS, impersonate=imp, timeout=timeout)
                if r.status_code == 200:
                    return r
                print(f"  [INFO] curl_cffi({imp}) status={r.status_code} for {url}")
            except Exception as e:
                print(f"  [INFO] curl_cffi({imp}) err: {e}")

    s = requests.Session()
    s.headers.update(BROWSER_HEADERS)
    r = s.get(url, timeout=timeout)
    r.raise_for_status()
    return r


def detect_pref(text: str, default: str = "群馬県") -> str:
    if not text:
        return default
    low = text.lower()
    if "23区" in text or "２３区" in text or "tokyo23" in low or "tokyo_23" in low:
        return "東京都（23区）"
    if "多摩" in text or "tama" in low or ("東京" in text and "23" not in text and "電力" not in text.replace("東京電力", "")):
        # 「東京電力」の文字列だけで誤判定しないよう厳密化
        clean = text.replace("東京電力パワーグリッド", "").replace("東京電力", "")
        if "多摩" in clean or "tama" in low or "東京" in clean:
            return "東京都（多摩）"
    for jp, en in ALL_PREF_KEYWORDS:
        if jp in text or en in low:
            return jp + "県"
    return default


def normalize_sub_name(name: str) -> str:
    s = str(name or "")
    s = re.sub(r"[\s　（）()［］\[\]・\-ー−_]", "", s)
    s = re.sub(r"(東京電力パワーグリッド|東京電力|配電用変電所|変電所|開閉所|変電|変|開|局)$", "", s)
    # 末尾の数字・号機表記を除去（名寄せ精度向上）
    s = re.sub(r"(第?[0-9０-９]+号?|[0-9０-９]+B)$", "", s)
    return s


def normalize_line_name(name: str) -> str:
    s = str(name or "")
    s = re.sub(r"[\s　（）()［］\[\]・\-ー−_]", "", s)
    s = re.sub(r"[0-9０-９・、,]+L$", "", s)
    s = re.sub(r"^(66kV|154kV|275kV|500kV)", "", s, flags=re.I)
    return s


def parse_num(val, default=0.0):
    if val is None:
        return default
    s = re.sub(r"[,，\s　MWmw台バンク回線]", "", str(val))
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


# ==============================================================================
# 1. OSM実在座標取得（406回避ヘッダー＋2分割クエリでタイムアウト防止）
# ==============================================================================
def fetch_osm_substation_coords() -> dict:
    if OSM_CACHE.exists():
        age_days = (time.time() - OSM_CACHE.stat().st_mtime) / 86400
        if age_days < 30:
            try:
                cached = json.loads(OSM_CACHE.read_text(encoding="utf-8"))
                if len(cached) > 100:
                    print(f"[INFO] OSM座標キャッシュ使用: {len(cached)}件")
                    return cached
            except Exception:
                pass

    endpoints = [
        "https://overpass-api.de/api/interpreter",
        "https://overpass.kumi.systems/api/interpreter",
        "https://lz4.overpass-api.de/api/interpreter",
    ]
    # 関東＋福島・長野・新潟を南北2分割にして負荷軽減
    bboxes = [
        "34.60,137.80,36.10,141.00",  # 南関東・静岡・山梨・千葉・神奈川・東京
        "36.10,137.80,38.00,141.10",  # 北関東・福島・長野・新潟
    ]
    osm_headers = {
        "User-Agent": "GridScout66kV/1.0 (https://github.com/gridscout-tepco)",
        "Accept": "application/json",
    }
    coords = {}

    for bi, bbox in enumerate(bboxes, 1):
        query = f'[out:json][timeout:45];(node["power"="substation"]["name"]({bbox});way["power"="substation"]["name"]({bbox}););out center;'
        for ep in endpoints:
            try:
                print(f"[INFO] OSM座標取得(エリア{bi}/2): {ep}")
                res = requests.post(ep, data={"data": query}, headers=osm_headers, timeout=55)
                res.raise_for_status()
                els = res.json().get("elements", [])
                for el in els:
                    name = el.get("tags", {}).get("name", "")
                    lat = el.get("lat") or el.get("center", {}).get("lat")
                    lng = el.get("lon") or el.get("center", {}).get("lon")
                    if name and lat and lng:
                        coords[normalize_sub_name(name)] = (round(float(lat), 5), round(float(lng), 5))
                print(f"  -> エリア{bi} 取得成功（累計 {len(coords)}件）")
                break
            except Exception as e:
                print(f"  [WARN] OSM失敗 ({ep}): {e}")
        time.sleep(1.5)

    if len(coords) > 50:
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        OSM_CACHE.write_text(json.dumps(coords, ensure_ascii=False), encoding="utf-8")
    return coords


# ==============================================================================
# 2. 東電PG公式ページから「予想潮流CSV」と「66kV/154kV潮流実績ZIP」を分類取得
# ==============================================================================
def fetch_tepco_links() -> dict:
    res = smart_get(BASE_URL, timeout=45)
    html_text = decode_bytes(res.content)
    soup = BeautifulSoup(html_text, "html.parser")

    forecast_pref = []
    forecast_trunk = []
    actual_zips = []
    seen = set()

    pref_words = ["東京", "神奈川", "埼玉", "千葉", "茨城", "栃木", "群馬", "山梨", "静岡", "福島", "長野", "新潟"]

    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        txt = re.sub(r"\s+", " ", a.get_text(" ", strip=True))
        full_url = urllib.parse.urljoin(BASE_URL, href)
        low = full_url.lower()
        if full_url in seen:
            continue
        if not (low.endswith(".zip") or low.endswith(".csv")):
            continue

        # 作業停止計画・インピーダンス等は除外
        if any(ng in txt for ng in ("作業停止", "インピーダンス", "短絡")) or any(ng in low for ng in ("teishi", "stop", "imp")):
            continue

        seen.add(full_url)

        # 潮流実績ZIP（66kV / 154kV / 275kV）
        if "潮流実績" in txt or "実績" in txt or "jisseki" in low or "tide" in low:
            # 親要素のテキストから電圧階級（66kV / 154kV / 275kV）を推定
            parent_txt = ""
            p = a.parent
            for _ in range(4):
                if p is None:
                    break
                parent_txt += " " + p.get_text(" ", strip=True)[:200]
                if any(v in parent_txt for v in ("66kV", "154kV", "275kV")):
                    break
                p = p.parent
            volt = "66kV" if ("66kV" in parent_txt or "66" in low) else ("154kV" if ("154kV" in parent_txt or "154" in low) else ("275kV" if ("275kV" in parent_txt or "500" in low) else "unknown"))
            actual_zips.append({"label": txt, "url": full_url, "volt": volt})
        elif "基幹" in txt:
            forecast_trunk.append({"label": txt, "url": full_url})
        elif "csv" in txt.lower() or any(k in txt for k in pref_words):
            forecast_pref.append({"label": txt, "url": full_url})

    return {
        "forecast_pref": forecast_pref,
        "forecast_trunk": forecast_trunk,
        "actual_zips": actual_zips,
    }


# ==============================================================================
# 3. 66kV/154kV 潮流実績ZIP（年間8,760時間）の高速解析エンジン
# ==============================================================================
DATE_RE = re.compile(r"^\s*(?:20\d{2}[/\-]\d{1,2}[/\-]\d{1,2}|\d{4}年\d{1,2}月\d{1,2}日)")
TIME_RE = re.compile(r"(\d{1,2})\s*[:：時]")


def summarize_series(vals_by_meta: list, col_label: str) -> dict:
    """
    1列分の年間1時間値 [(month, hour, val), ...] から
    夜間(19-22時=太陽光ゼロ)の平均符号で「順潮流方向」を自動物理判定し、
    年間最大順潮流・95%ピーク・最大逆潮流・夏昼/冬夜ピーク・月別最大値を算出。
    """
    if len(vals_by_meta) < 24:
        return None

    night_vals = [v for (m, h, v) in vals_by_meta if 19 <= h <= 22]
    # 夜間（太陽光なし）の平均値がマイナスなら「マイナスが順潮流(需要)」
    night_avg = (sum(night_vals) / len(night_vals)) if night_vals else 0.0
    sign = -1.0 if night_avg < -0.05 else 1.0

    fwd_vals = []
    rev_vals = []
    m_fwd = [0.0] * 12
    m_rev = [0.0] * 12
    sum_day_max = 0.0
    win_night_max = 0.0

    for m, h, raw_v in vals_by_meta:
        v = raw_v * sign
        mi = min(11, max(0, m - 1))
        if v >= 0:
            fwd_vals.append(v)
            if v > m_fwd[mi]:
                m_fwd[mi] = v
            if m in (7, 8, 9) and 10 <= h <= 16 and v > sum_day_max:
                sum_day_max = v
            if m in (12, 1, 2) and 17 <= h <= 22 and v > win_night_max:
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
        "colLabel": col_label,
        "hours": len(vals_by_meta),
        "signDetected": "+" if sign > 0 else "-",
        "peakForwardMW": round(peak_fwd, 2),
        "p95ForwardMW": round(p95_fwd, 2),
        "peakReverseMW": round(peak_rev, 2),
        "summerDayMaxMW": round(sum_day_max, 2),
        "winterNightMaxMW": round(win_night_max, 2),
        "peakProfile": peak_profile,
        "reverseHeavy": peak_rev >= max(1.0, peak_fwd * 0.65),
        "monthlyForwardMax": [round(x, 1) for x in m_fwd],
        "monthlyReverseMax": [round(x, 1) for x in m_rev],
    }


def parse_actual_flow_csv(raw_bytes: bytes, fname: str, volt: str, flow_index: dict, sample_logs: list):
    """1つの潮流実績CSVを解析し、変電所バンク合算・個別変電所・送電線インデックスに登録"""
    text = decode_bytes(raw_bytes)
    lines = text.splitlines()
    if len(lines) < 30:
        return 0

    reader = csv.reader(lines)
    rows = []
    data_start = -1
    for i, r in enumerate(reader):
        if i < 25 and r and (DATE_RE.match(r[0]) or (len(r) > 1 and DATE_RE.match(r[1]))):
            data_start = i
            rows.append(r)
            break
        rows.append(r)

    if data_start < 1:
        return 0

    header_rows = rows[:data_start]
    first_data = rows[data_start]

    # 日付列・時刻列を特定
    date_col = 0 if DATE_RE.match(first_data[0]) else 1
    time_col = -1
    if date_col + 1 < len(first_data) and TIME_RE.search(first_data[date_col + 1]):
        time_col = date_col + 1
    val_start_col = (time_col + 1) if time_col >= 0 else (date_col + 1)

    max_cols = max(len(hr) for hr in header_rows)
    col_labels = {}
    for c in range(val_start_col, max_cols):
        parts = []
        for hr in header_rows:
            if c < len(hr):
                cell = hr[c].strip()
                if cell and cell not in ("MW", "kW", "[MW]", "(MW)", "実績", "潮流", "合計"):
                    parts.append(cell)
        label = " ".join(parts).strip()
        if label:
            col_labels[c] = label

    if len(sample_logs) < 3 and col_labels:
        sample_cols = list(col_labels.values())[:5]
        sample_logs.append(f"{fname}({volt}): {len(col_labels)}列 / 例={sample_cols}")

    # 全行読み込んで列ごとに集計（1ファイルごとに解放されるため省メモリ）
    col_series = {c: [] for c in col_labels}
    # 同一変電所の複数バンク（例: 小舟(変) 1B, 2B, 3B）を同時刻合算するためのグループ検出
    bank_groups = defaultdict(list)
    for c, lbl in col_labels.items():
        if re.search(r"[0-9０-９]+B|バンク|変圧器|Tr", lbl, re.I) and "線" not in lbl:
            # 変電所名部分を抽出
            sub_part = re.split(r"[\s\-－ー_]", lbl)[0]
            skey = normalize_sub_name(sub_part)
            if skey:
                bank_groups[skey].append(c)

    bank_group_series = {skey: [] for skey, cols in bank_groups.items() if len(cols) >= 2}

    def process_data_row(r):
        if len(r) <= val_start_col:
            return
        d_str = r[date_col]
        mm = re.search(r"[/\-年](\d{1,2})[/\-月]", d_str)
        month = int(mm.group(1)) if mm else 1
        t_str = r[time_col] if (time_col >= 0 and time_col < len(r)) else d_str
        hm = TIME_RE.search(t_str)
        hour = int(hm.group(1)) if hm else 12

        row_nums = {}
        for c in col_labels:
            if c < len(r):
                s = r[c].strip()
                if s and s not in ("-", "－", "―", ""):
                    try:
                        v = float(s)
                        col_series[c].append((month, hour, v))
                        row_nums[c] = v
                    except ValueError:
                        pass

        for skey, cols in bank_groups.items():
            if skey in bank_group_series:
                vals = [row_nums[c] for c in cols if c in row_nums]
                if len(vals) == len(cols):
                    bank_group_series[skey].append((month, hour, sum(vals)))

    process_data_row(first_data)
    for r in reader:
        process_data_row(r)

    pref_hint = detect_pref(fname, default="")
    registered = 0

    # 1) 変電所バンク合算を最優先登録
    for skey, series in bank_group_series.items():
        st = summarize_series(series, f"{skey}(変) 全バンク合算({len(bank_groups[skey])}B)")
        if st:
            st["volt"] = volt
            st["pref"] = pref_hint
            st["isBankSum"] = True
            flow_index["by_sub"][(pref_hint, skey)] = st
            flow_index["by_sub_any"][skey] = st
            registered += 1

    # 2) 個別列（送電線・変電所・単一バンク）を登録
    for c, series in col_series.items():
        lbl = col_labels[c]
        st = summarize_series(series, lbl)
        if not st:
            continue
        st["volt"] = volt
        st["pref"] = pref_hint
        st["isBankSum"] = False
        registered += 1

        # 送電線名でのインデックス登録（例：〇〇(変) - 榛名線 1・2L -> 榛名線）
        line_matches = re.findall(r"([^\s\-－ー_()（）]+?(?:幹線|支線|線))", lbl)
        for lm in line_matches:
            lkey = normalize_line_name(lm)
            if lkey:
                prev = flow_index["by_line"].get((pref_hint, lkey))
                if not prev or st["peakForwardMW"] > prev["peakForwardMW"]:
                    flow_index["by_line"][(pref_hint, lkey)] = st
                prev_any = flow_index["by_line_any"].get(lkey)
                if not prev_any or st["peakForwardMW"] > prev_any["peakForwardMW"]:
                    flow_index["by_line_any"][lkey] = st

        # 変電所名でのインデックス登録
        sub_matches = re.findall(r"([^\s\-－ー_()（）]+?)(?:\(変\)|（変）|変電所)", lbl)
        if not sub_matches and "線" not in lbl:
            sub_matches = [re.split(r"[\s\-－ー_]", lbl)[0]]
        for sm in sub_matches:
            skey = normalize_sub_name(sm)
            if not skey:
                continue
            # バンク合算が既にある場合は上書きしない
            existing = flow_index["by_sub"].get((pref_hint, skey))
            if not existing or (not existing.get("isBankSum") and "線" not in lbl):
                flow_index["by_sub"][(pref_hint, skey)] = st
            existing_any = flow_index["by_sub_any"].get(skey)
            if not existing_any or (not existing_any.get("isBankSum") and "線" not in lbl):
                flow_index["by_sub_any"][skey] = st

    return registered


def load_actual_flow_zips(actual_zips: list) -> dict:
    flow_index = {
        "by_sub": {},
        "by_sub_any": {},
        "by_line": {},
        "by_line_any": {},
        "meta": {"zipsLoaded": 0, "csvFilesParsed": 0, "seriesCount": 0, "samples": []},
    }
    # 66kV と 154kV を優先（275kVは参考・時間節約のため66kVと154kVを優先取得）
    ordered = sorted(actual_zips, key=lambda x: 0 if x["volt"] == "66kV" else (1 if x["volt"] == "154kV" else 2))
    for item in ordered:
        if item["volt"] == "275kV":
            continue
        print(f"[INFO] 潮流実績ZIP取得中 ({item['volt']}): {item['label']} ({item['url']})")
        try:
            r = smart_get(item["url"], timeout=120)
            with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
                flow_index["meta"]["zipsLoaded"] += 1
                for fname in zf.namelist():
                    if not fname.lower().endswith(".csv"):
                        continue
                    # ZIP内のファイル名エンコード補正（Shift-JIS日本語ファイル名対策）
                    try:
                        disp_name = fname.encode("cp437").decode("cp932")
                    except Exception:
                        disp_name = fname
                    cnt = parse_actual_flow_csv(zf.read(fname), disp_name, item["volt"], flow_index, flow_index["meta"]["samples"])
                    if cnt > 0:
                        flow_index["meta"]["csvFilesParsed"] += 1
                        flow_index["meta"]["seriesCount"] += cnt
            time.sleep(0.5)
        except Exception as e:
            print(f"  [WARN] 潮流実績ZIP取得/解析失敗 ({item['url']}): {e}")
    return flow_index


# ==============================================================================
# 4. 予想潮流CSVのパース（配電用変電所 ＋ 上位66kV/154kV設備の両方を抽出）
# ==============================================================================
def parse_forecast_csv(text: str, source_hint: str, upper_equip_map: dict) -> list:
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
        h1 = top_row[idx].strip() if idx < len(top_row) else ""
        h2 = next_row[idx].strip() if (use_two_row and idx < len(next_row)) else ""
        headers.append(re.sub(r"\s+", "", h1 + h2))

    data_start = header_idx + (2 if use_two_row else 1)

    def find_col(patterns):
        for p in patterns:
            for idx, h in enumerate(headers):
                if re.search(p, h):
                    return idx
        return -1

    c_no = find_col([r"設備No", r"変電所No", r"No", r"区分", r"番号"])
    c_name = find_col([r"変電所名", r"設備名称", r"設備名", r"名称"])
    c_bank = find_col([r"バンク", r"台数", r"回線"])
    c_rated = find_col([r"設備容量"])
    c_op = find_col([r"運用容量"])
    c_forecast = find_col([r"予想潮流"])
    c_avail_self = find_col([r"空容量.*当該", r"当該設備", r"^空容量$"])
    c_avail_up = find_col([r"空容量.*上位", r"上位系等考慮"])
    c_curtail = find_col([r"出力制御", r"平常時"])
    c_upper = find_col([r"上位系設備", r"上位系統"])
    c_n1 = find_col([r"N-1", r"Ｎ－１"])

    if c_name < 0:
        return []

    pref_default = detect_pref(source_hint)
    dist_rows = []

    for row_i, row in enumerate(reader[data_start:]):
        if len(row) <= c_name:
            continue
        raw_name = row[c_name].strip()
        if not raw_name or raw_name in ("-", "－", "―", "変電所名", "設備名", "設備名称"):
            continue

        row_join = " ".join(row)
        no_str = row[c_no].strip() if 0 <= c_no
