#!/usr/bin/env python3
"""東電PG公式データ取得・予想潮流CSV解析（列ズレ根治版）・8,760h潮流実績解析・手動オーバーレイ読込"""
from array import array
import csv
import io
import re
import time
import urllib.parse
import zipfile
from collections import defaultdict
from pathlib import Path

import requests
from bs4 import BeautifulSoup

from geo_coords import (
    ALL_PREF_KEYWORDS, OUT_DIR, decode_bytes, detect_pref, get_cell, nfkc,
    normalize_equip_id, normalize_line_name, normalize_sub_name, parse_num, pref_to_boundary_key,
)

try:
    from curl_cffi import requests as cffi_requests
    HAS_CFFI = True
except Exception:
    HAS_CFFI = False

BASE_URL = "https://www.tepco.co.jp/pg/consignment/system/"
MANUAL_OVERLAYS_CSV = OUT_DIR / "grid_manual_overlays.csv"
BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ja,en-US;q=0.9,en;q=0.8",
    "Referer": "https://www.tepco.co.jp/pg/",
    "Connection": "keep-alive",
}

DATE_RE = re.compile(r"^\s*(?:20\d{2}[/\-]\d{1,2}[/\-]\d{1,2}|\d{4}年\d{1,2}月\d{1,2}日)")
TIME_RE = re.compile(r"(\d{1,2})\s*[:：時]")
BANK_TOKEN_RE = re.compile(r"(?:^|[\s\-－ー_(（])(\d+(?:\s*[・･,、\-－]\s*\d+)*)\s*B(?:\s*[)）]?)$", re.I)
UPPER_EQUIP_CELL_RE = re.compile(r"(?:66kV|154kV|275kV|500kV)", re.I)
_DEBUG_HEADERS_LOGGED = 0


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


def fetch_tepco_links() -> dict:
    soup = BeautifulSoup(decode_bytes(smart_get(BASE_URL, timeout=45).content), "html.parser")
    forecast_pref, forecast_trunk, actual_zips, seen = [], [], [], set()
    pref_words = ["東京", "神奈川", "埼玉", "千葉", "茨城", "栃木", "群馬", "山梨", "静岡", "福島", "長野", "新潟"]
    for a in soup.find_all("a", href=True):
        full_url = urllib.parse.urljoin(BASE_URL, a["href"].strip())
        path_low, url_low = urllib.parse.urlparse(full_url).path.lower(), full_url.lower()
        txt = re.sub(r"\s+", " ", a.get_text(" ", strip=True))
        if full_url in seen or not (".zip" in url_low or ".csv" in url_low):
            continue
        if any(ng in txt for ng in ("作業停止", "インピーダンス", "短絡")) or any(ng in path_low for ng in ("teishi", "stop", "impedance")):
            continue
        seen.add(full_url)
        if "潮流実績" in txt or "tyouryu" in url_low or "jisseki" in url_low:
            v = "66kV" if ("66kv" in url_low or "_66" in url_low) else ("154kV" if ("154kv" in url_low or "_154" in url_low) else ("275kV" if any(k in url_low for k in ("kikan", "275", "500")) else "unknown"))
            actual_zips.append({"label": txt, "url": full_url, "volt": v})
        elif "yosochoryu" in url_low or "予想潮流" in txt or "csv" in txt.lower():
            if "基幹" in txt or "kikan" in url_low:
                forecast_trunk.append({"label": txt, "url": full_url})
            elif any(k in txt for k in pref_words) or any(en in url_low for _, en in ALL_PREF_KEYWORDS) or "tokyo" in url_low or "tama" in url_low:
                forecast_pref.append({"label": txt, "url": full_url})
    return {"forecast_pref": forecast_pref, "forecast_trunk": forecast_trunk, "actual_zips": actual_zips}


def load_manual_overlays() -> dict:
    if not MANUAL_OVERLAYS_CSV.exists():
        return {}
    try:
        txt = decode_bytes(MANUAL_OVERLAYS_CSV.read_bytes()).strip()
        if not txt:
            return {}
        overlays, cnt = {}, 0
        for row in csv.DictReader(io.StringIO(txt)):
            nr = {str(k or "").strip().lower(): str(v or "").strip() for k, v in row.items()}
            pref_r, sub_r = nr.get("prefecture", ""), nr.get("substation_name", "")
            nk = normalize_sub_name(sub_r)
            if not pref_r or not nk or pref_r.startswith("#"):
                continue
            wz = nr.get("welcome_zone_status", "unknown").lower()
            rec = {
                "welcomeZoneStatus": wz if wz in ("early", "conditional", "tight", "unknown") else "unknown",
                "expansionPlanNote": nr.get("expansion_plan_note", ""),
                "competingBessCount": max(0, int(parse_num(nr.get("competing_bess_count", "0"), 0))),
                "competingDcNote": nr.get("competing_dc_note", ""),
                "manualPenaltyNote": nr.get("manual_penalty_note", ""),
            }
            overlays[(pref_r, nk)] = overlays[(pref_to_boundary_key(pref_r), nk)] = rec
            cnt += 1
        if cnt:
            print(f"[INFO] 手動オーバーレイCSV読込: {cnt}件 ({MANUAL_OVERLAYS_CSV})")
        return overlays
    except Exception as e:
        print(f"  [WARN] 手動オーバーレイCSV読込警告: {e}")
        return {}


def aggregate_signed_hourly(months, hours, signed_vals, scale: float = 1.0, phys_limit_mw=None):
    """符号確定済み8,760h配列を物理上限ガード(|v|<=phys_limit_mw)でクリーン集計"""
    fwd, rev, ev, summer, winter = [], [], [], [], []
    m_fwd, m_rev, m_sum, m_cnt = [0.0] * 12, [0.0] * 12, [0.0] * 12, [0] * 12
    sum_day_max = win_night_max = sh_rev_max = out_max = 0.0
    sh_rev_hrs = out_cnt = 0
    clean = array("f")
    total_cnt = len(signed_vals)

    for i in range(total_cnt):
        m, h, v = months[i], hours[i], float(signed_vals[i]) * scale
        av = abs(v)
        if phys_limit_mw is not None and av > phys_limit_mw:
            out_cnt += 1
            out_max = max(out_max, av)
            continue
        clean.append(v)
        mi = min(11, max(0, m - 1))
        m_sum[mi] += v
        m_cnt[mi] += 1
        if m in (7, 8, 9):
            summer.append(max(0.0, v))
        elif m in (12, 1, 2):
            winter.append(max(0.0, v))
        if v >= 0.0:
            fwd.append(v)
            if v > m_fwd[mi]:
                m_fwd[mi] = v
            if h >= 18 or h <= 5:
                ev.append(v)
            if m in (7, 8, 9) and 10 <= h <= 16 and v > sum_day_max:
                sum_day_max = v
            if m in (12, 1, 2) and 17 <= h <= 22 and v > win_night_max:
                win_night_max = v
        else:
            rv = -v
            rev.append(rv)
            if rv > m_rev[mi]:
                m_rev[mi] = rv
            if m in (3, 4, 5, 9, 10, 11) and 9 <= h <= 15:
                sh_rev_hrs += 1
                sh_rev_max = max(sh_rev_max, rv)

    if len(clean) < 24 or (not fwd and not rev):
        return None
    fs = sorted(fwd) if fwd else [0.0]
    nf = len(fs)
    p99 = fs[min(nf - 1, int(nf * 0.99))] if nf > 50 else fs[-1]
    p95 = fs[min(nf - 1, int(nf * 0.95))] if nf > 20 else fs[-1]
    es = sorted(ev) if ev else fs
    ne = len(es)
    ev_p99 = es[min(ne - 1, int(ne * 0.99))] if ne > 30 else es[-1]
    peak_rev = max(rev) if rev else 0.0
    sh_pks = [m_fwd[i] for i in (3, 4, 9, 10) if m_fwd[i] > 0.1]
    stress = round(min(1.60, max(1.00, p99 / (sum(sh_pks) / len(sh_pks)))), 2) if (len(sh_pks) >= 2 and p99 > 0) else 1.15
    prof = (
        "day_summer"
        if (sum_day_max > win_night_max * 1.12 and sum_day_max > 0)
        else ("night_winter" if (win_night_max > sum_day_max * 1.12 and win_night_max > 0) else "balanced")
    )

    return {
        "hours": len(clean), "totalRawHours": total_cnt, "outlierCount": out_cnt, "outlierMaxAbsMW": round(out_max, 2),
        "peakForwardMW": round(fs[-1], 2), "p99ForwardMW": round(p99, 2), "p95ForwardMW": round(p95, 2), "p50ForwardMW": round(fs[nf // 2], 2),
        "eveningPeakMW": round(es[-1], 2), "eveningP99MW": round(ev_p99, 2), "peakReverseMW": round(peak_rev, 2),
        "seasonalStress": stress, "peakProfile": prof, "reverseHeavy": peak_rev >= max(1.0, p99 * 0.65),
        "monthlyForwardMax": [round(x, 2) for x in m_fwd], "monthlyReverseMax": [round(x, 2) for x in m_rev],
        "monthlyAvgMW": [round(m_sum[i] / m_cnt[i], 2) if m_cnt[i] else 0.0 for i in range(12)],
        "seasonalSummary": {
            "summerPeakMW": round(max(summer), 2) if summer else 0.0, "summerAvgMW": round(sum(summer) / len(summer), 2) if summer else 0.0,
            "winterPeakMW": round(max(winter), 2) if winter else 0.0, "winterAvgMW": round(sum(winter) / len(winter), 2) if winter else 0.0,
            "shoulderDayMaxReverseMW": round(sh_rev_max, 2), "shoulderDayReverseHours": sh_rev_hrs,
        },
        "cleanHourly": clean,
    }


def _summarize_series(vals: list, col_label: str, covered_banks=None):
    if len(vals) < 24:
        return None
    nv = [v for (_, h, v) in vals if 19 <= h <= 22] or [v for (_, h, v) in vals if h >= 19 or h <= 4]
    sign = -1.0 if (nv and sorted(nv)[len(nv) // 2] < -0.05) else 1.0
    months = array("B", (min(12, max(1, m)) for (m, _, _) in vals))
    hours = array("B", (min(23, max(0, h)) for (_, h, _) in vals))
    svals = array("f", (v * sign for (_, _, v) in vals))
    agg = aggregate_signed_hourly(months, hours, svals, scale=1.0, phys_limit_mw=5000.0)
    if not agg:
        return None
    agg.pop("cleanHourly", None)
    return {**agg, "colLabel": nfkc(col_label), "signDetected": "+" if sign > 0 else "-", "coveredBanks": covered_banks, "_months": months, "_hours": hours, "_hourly": svals}


def _extract_bank_set(lbl: str):
    m = BANK_TOKEN_RE.search(nfkc(lbl))
    if not m:
        return None
    nums = [int(x) for x in re.findall(r"\d+", m.group(1)) if 1 <= int(x) <= 20]
    return frozenset(nums) if nums else None


def _parse_actual_csv(raw_bytes: bytes, fname: str, volt: str, flow_index: dict) -> int:
    lines = decode_bytes(raw_bytes).splitlines()
    if len(lines) < 30:
        return 0
    reader, rows, data_start = csv.reader(lines), [], -1
    for i, r in enumerate(reader):
        if i < 25 and r and (DATE_RE.match(get_cell(r, 0)) or DATE_RE.match(get_cell(r, 1))):
            data_start = i
            rows.append(r)
            break
        rows.append(r)
    if data_start < 1:
        return 0

    hrows, first_row = rows[:data_start], rows[data_start]
    date_col = 0 if DATE_RE.match(get_cell(first_row, 0)) else 1
    time_col = (date_col + 1) if TIME_RE.search(get_cell(first_row, date_col + 1)) else -1
    vstart = (time_col + 1) if time_col >= 0 else (date_col + 1)
    col_labels = {}
    for c in range(vstart, max(len(hr) for hr in hrows)):
        parts = [get_cell(hr, c) for hr in hrows if get_cell(hr, c) not in ("", "MW", "kW", "[MW]", "(MW)", "実績", "潮流", "合計")]
        if parts:
            col_labels[c] = nfkc(" ".join(parts).strip())

    col_series = {c: [] for c in col_labels}
    bank_cands = defaultdict(list)
    for c, lbl in col_labels.items():
        if "線" not in lbl and _extract_bank_set(lbl):
            sk = normalize_sub_name(re.split(r"[\s\-－ー_]", lbl)[0])
            if sk:
                bank_cands[sk].append((c, _extract_bank_set(lbl), lbl))

    sel_groups = {}
    for sk, clist in bank_cands.items():
        used, cols, lbls = set(), [], []
        for c, bset, lbl in sorted(clist, key=lambda x: (-len(x[1]), min(x[1]))):
            if not (bset & used):
                used.update(bset)
                cols.append(c)
                lbls.append(lbl)
        if cols:
            sel_groups[sk] = {"cols": cols, "cnt": len(used), "label": " + ".join(lbls) if len(lbls) > 1 else lbls[0]}
    bg_series = {sk: [] for sk in sel_groups}

    def push(r):
        if len(r) <= vstart:
            return
        d_s = get_cell(r, date_col)
        mm = re.search(r"[/\-年](\d{1,2})[/\-月]", d_s)
        hm = TIME_RE.search(get_cell(r, time_col) if time_col >= 0 else d_s)
        m, h = int(mm.group(1)) if mm else 1, int(hm.group(1)) if hm else 12
        rnums = {}
        for c in col_labels:
            s = get_cell(r, c)
            if s and s not in ("-", "－", "―"):
                try:
                    v = float(s)
                    col_series[c].append((m, h, v))
                    rnums[c] = v
                except ValueError:
                    pass
        for sk, info in sel_groups.items():
            if all(c in rnums for c in info["cols"]):
                bg_series[sk].append((m, h, sum(rnums[c] for c in info["cols"])))

    push(first_row)
    for r in reader:
        push(r)

    pref_h = detect_pref(fname, default="")
    vprio = {"66kV": 3, "154kV": 2, "275kV": 1}.get(volt, 0)
    reg = 0

    def reg_sub(sk, st, p):
        st["prio"] = p
        for d, k in ((flow_index["by_sub"], (pref_h, sk)), (flow_index["by_sub_any"], sk)):
            if not d.get(k) or p > d[k].get("prio", 0):
                d[k] = st

    for sk, info in sel_groups.items():
        lbl = info["label"] if len(info["cols"]) == 1 else f"{sk}(変) 合算({info['cnt']}B)"
        st = _summarize_series(bg_series[sk], lbl, covered_banks=info["cnt"])
        if st:
            st["volt"] = volt
            reg_sub(sk, st, vprio * 10 + (6 if info["cnt"] >= 2 else 4))
            reg += 1

    for c, ser in col_series.items():
        lbl = col_labels[c]
        bset = _extract_bank_set(lbl)
        st = _summarize_series(ser, lbl, covered_banks=len(bset) if bset else None)
        if not st:
            continue
        st["volt"] = volt
        reg += 1
        for lm in re.findall(r"([^\s\-－ー_()（）]+?(?:幹線|支線|線))", lbl):
            lk = normalize_line_name(lm)
            if len(lk) >= 2:
                for d, k in ((flow_index["by_line"], (pref_h, lk)), (flow_index["by_line_any"], lk)):
                    if not d.get(k) or st["p99ForwardMW"] > d[k]["p99ForwardMW"]:
                        d[k] = st
        subs = re.findall(r"([^\s\-－ー_()（）]+?)(?:\(変\)|変電所)", lbl) or ([re.split(r"[\s\-－ー_]", lbl)[0]] if "線" not in lbl else [])
        for sm in subs:
            sk = normalize_sub_name(sm)
            if sk:
                reg_sub(sk, st, vprio * 10 + (1 if "線" in lbl else (2 if bset else 3)))
    return reg


def load_actual_flow_zips(actual_zips: list) -> dict:
    idx = {"by_sub": {}, "by_sub_any": {}, "by_line": {}, "by_line_any": {}, "meta": {"zipsLoaded": 0, "csvFilesParsed": 0, "seriesCount": 0}}
    for item in sorted(actual_zips, key=lambda x: {"66kV": 0, "154kV": 1}.get(x["volt"], 2)):
        print(f"[INFO] 潮流実績ZIP取得中 ({item['volt']}): {item['label']}")
        try:
            with zipfile.ZipFile(io.BytesIO(smart_get(item["url"], timeout=120).content)) as zf:
                idx["meta"]["zipsLoaded"] += 1
                for fn in zf.namelist():
                    if not fn.lower().endswith(".csv"):
                        continue
                    try:
                        dn = fn.encode("cp437").decode("cp932")
                    except Exception:
                        dn = fn
                    cnt = _parse_actual_csv(zf.read(fn), dn, item["volt"], idx)
                    if cnt:
                        idx["meta"]["csvFilesParsed"] += 1
                        idx["meta"]["seriesCount"] += cnt
            time.sleep(0.4)
        except Exception as e:
            print(f"  [WARN] 潮流実績ZIP失敗 ({item['url']}): {e}")
    return idx


def parse_forecast_csv(text: str, source_hint: str, is_trunk: bool, upper_equip_map: dict, primary_subs_raw: list) -> list:
    """予想潮流CSV解析（タイトル行スキップ＆運用容量右側限定探索で0列目通し番号の誤読を完全根治）"""
    global _DEBUG_HEADERS_LOGGED
    rows = list(csv.reader(io.StringIO(text)))
    if not rows:
        return []

    # 1) タイトル行(<...フォーマット>や非空セル少数行)を確実にスキップして本来の見出し開始行を特定
    header_idx = -1
    for i, row in enumerate(rows[:30]):
        non_empty = [nfkc(c).strip() for c in row if c.strip()]
        if len(non_empty) < 4:
            continue
        first_c = nfkc(get_cell(row, 0))
        if first_c.startswith("<") or "フォーマット" in first_c:
            continue
        joined = "".join(non_empty)
        if any(k in joined for k in ("変電所", "送電線", "設備名称", "設備名")) and any(k in joined for k in ("運用容量", "空容量", "設備容量")):
            header_idx = i
            break
    if header_idx < 0:
        return []

    hrows = [rows[header_idx]]
    for off in (1, 2):
        if header_idx + off < len(rows):
            cand = rows[header_idx + off]
            c0 = nfkc(get_cell(cand, 0))
            if re.match(r"^\d+$", c0):
                break
            c1 = nfkc(get_cell(cand, 1))
            if c1.endswith(("変電所", "線", "幹線", "局")):
                break
            j = "".join(nfkc(c) for c in cand)
            if any(k in j for k in ("当該", "上位", "MW", "台数", "予想", "対象設備", "有無", "ノンファーム", "電制", "順潮流", "逆潮流")):
                hrows.append(cand)
            else:
                break

    data_start = header_idx + len(hrows)
    headers = [re.sub(r"\s+", "", nfkc("".join(get_cell(hr, ci) for hr in hrows))) for ci in range(max(len(hr) for hr in hrows))]

    def find_col(patterns, exclude=None, min_idx: int = 0):
        ex = list(exclude or []) + [r"フォーマット", r"名称の定義"]
        for p in patterns:
            for ci in range(min_idx, len(headers)):
                h = headers[ci]
                if re.search(p, h) and not any(re.search(e, h) for e in ex):
                    return ci
        return -1

    c_no = find_col([r"設備No", r"変電所No", r"送電線No", r"設備番号", r"設備記号", r"^No$"])
    c_name = find_col([r"変電所名", r"送電線名", r"設備名称", r"設備名"])
    if c_name < 0:
        return []
    right_of_name = c_name + 1
    c_volt = find_col([r"電圧"], min_idx=right_of_name)
    c_bank = find_col([r"台数", r"バンク", r"回線数"], min_idx=right_of_name)
    c_rated = find_col([r"設備容量"], min_idx=right_of_name)
    c_op = find_col([r"運用容量値", r"運用容量"], exclude=[r"制約要因"], min_idx=right_of_name)
    right_of_op = (c_op + 1) if c_op >= 0 else right_of_name
    c_forecast = find_col([r"予想潮流"], min_idx=right_of_op)
    c_avail_self = find_col([r"空容量.*当該", r"当該設備", r"空容量\(MW\)", r"^空容量$"], exclude=[r"出力制御", r"対象設備", r"上位"], min_idx=right_of_op)
    c_avail_up = find_col([r"空容量.*上位", r"上位系?等?考慮"], exclude=[r"出力制御", r"対象設備"], min_idx=right_of_op)
    c_curtail = find_col([r"平常時.*有無", r"出力制御.*有無", r"出力制御", r"平常時"], min_idx=right_of_op)
    c_upper = find_col([r"上位系設備", r"上位系統", r"対象設備.*上位", r"上位系$", r"上位系[\(（]", r"上位設備"], min_idx=right_of_op)

    if _DEBUG_HEADERS_LOGGED < 4:
        _DEBUG_HEADERS_LOGGED += 1
        print(
            f"  [DEBUG CSV見出し] {source_hint[:35]} -> "
            f"c_no={c_no}, c_name={c_name}, c_bank={c_bank}, c_rated={c_rated}, c_op={c_op}, "
            f"c_fc={c_forecast}, c_avSelf={c_avail_self}, c_avUp={c_avail_up}, c_upper={c_upper} | cols={headers}"
        )

    pref_from_file = detect_pref(source_hint, default="")
    dist_rows = []

    for row_i, row in enumerate(rows[data_start:]):
        raw_name = get_cell(row, c_name)
        if not raw_name or raw_name in ("-", "－", "―", "変電所名", "送電線名", "設備名", "設備名称"):
            continue
        no_str = get_cell(row, c_no)
        volt_str = nfkc(get_cell(row, c_volt))
        op_raw = get_cell(row, c_op)
        op_cap = parse_num(op_raw, 0.0)
        rated_raw = get_cell(row, c_rated)
        rated = parse_num(rated_raw, 0.0)

        # 運用容量が設備容量の1.5倍超（大宮局・西横浜の1113MW等の異常値）を検出して安全補正
        if rated > 0 and op_cap > rated * 1.5:
            print(f"  [WARN] 運用容量異常値を設備容量で補正: {raw_name} (生セルop='{op_raw}' -> {op_cap}MW / 設備セル='{rated_raw}' -> {rated}MW | row={row[:12]})")
            op_cap = rated

        fc_raw = get_cell(row, c_forecast)
        fc_flow = parse_num(fc_raw, -9999.0) if fc_raw not in ("", "-", "－", "―") else -9999.0
        av_s_raw = get_cell(row, c_avail_self)
        av_s = parse_num(av_s_raw, -1.0) if av_s_raw not in ("", "-", "－", "―") else -1.0
        av_u_raw = get_cell(row, c_avail_up)
        av_u = parse_num(av_u_raw, av_s) if av_u_raw not in ("", "-", "－", "―") else av_s
        curtail = get_cell(row, c_curtail)

        cap_ref = max(op_cap, rated)
        if cap_ref > 0:
            if fc_flow != -9999.0 and abs(fc_flow) > cap_ref * 2.0:
                print(f"  [WARN] 予想潮流CSV外れ値除外: {raw_name} (生='{fc_raw}', {fc_flow}MW > {cap_ref*2:.1f}MW)")
                fc_flow = -9999.0
            if av_s > cap_ref * 1.5:
                av_s = cap_ref
            if av_u > cap_ref * 1.5:
                av_u = cap_ref

        upper_eq = get_cell(row, c_upper)
        if not upper_eq or upper_eq in ("-", "－", "―"):
            cands = [get_cell(row, ci) for ci in range(max(right_of_op, c_curtail + 1 if c_curtail >= 0 else right_of_op), len(row)) if UPPER_EQUIP_CELL_RE.search(nfkc(get_cell(row, ci)))]
            if cands:
                upper_eq = ", ".join(cands)

        pref = pref_from_file or detect_pref(" ".join(row), default="群馬県")
        is_line = ("soudensen" in source_hint.lower()) or ("線" in raw_name) or ("幹線" in raw_name)
        is_high = is_trunk or any(v in volt_str for v in ("500", "275", "154"))
        is_dist = any(v in volt_str for v in ("66/6", "22/6", "6.6"))

        if (is_line or is_high) and not is_dist:
            up_rec = {"name": nfkc(raw_name), "no": no_str, "pref": pref, "volt": volt_str, "isLine": is_line, "opCapacity": op_cap or rated, "forecastFlow": abs(fc_flow) if fc_flow != -9999.0 else None, "curtail": curtail}
            if no_str:
                upper_equip_map[normalize_equip_id(no_str)] = up_rec
            if len(normalize_line_name(raw_name)) >= 2:
                upper_equip_map[normalize_line_name(raw_name)] = up_rec
            if normalize_sub_name(raw_name):
                upper_equip_map[normalize_sub_name(raw_name)] = up_rec
            if not is_line and (op_cap or rated) > 0:
                primary_subs_raw.append(up_rec)
            continue

        bank_raw = get_cell(row, c_bank)
        dist_rows.append({
            "row_i": row_i, "pref": pref, "raw_name": nfkc(raw_name), "no_str": no_str,
            "bank": max(1, int(parse_num(bank_raw, 2))) if bank_raw else 2,
            "rated": rated, "op_cap": op_cap or rated or 20.0,
            "fc_flow": abs(fc_flow) if fc_flow != -9999.0 else None,
            "avail_self": max(0.0, av_s if av_s >= 0 else 0.0),
            "avail_up": max(0.0, av_u if av_u >= 0 else 0.0),
            "curtail": curtail, "upper_eq": upper_eq if upper_eq not in ("-", "－", "―") else "",
        })
    return dist_rows


def ingest_forecast_bytes(content: bytes, label: str, is_zip: bool, is_trunk: bool, upper_equip_map: dict, primary_subs_raw: list, all_dist_rows: list):
    if is_zip:
        with zipfile.ZipFile(io.BytesIO(content)) as zf:
            for fn in zf.namelist():
                if fn.lower().endswith(".csv"):
                    try:
                        dn = fn.encode("cp437").decode("cp932")
                    except Exception:
                        dn = fn
                    all_dist_rows.extend(parse_forecast_csv(decode_bytes(zf.read(fn)), f"{label} {dn}", is_trunk, upper_equip_map, primary_subs_raw))
    else:
        all_dist_rows.extend(parse_forecast_csv(decode_bytes(content), label, is_trunk, upper_equip_map, primary_subs_raw))
