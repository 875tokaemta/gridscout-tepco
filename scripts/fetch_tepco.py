#!/usr/bin/env python3
"""
東京電力パワーグリッド 系統予想潮流・空容量CSV(ZIP) 自動取得・名寄せ・差分検知スクリプト
対象ページ: https://www.tepco.co.jp/pg/consignment/system/
出力: data/tepco_latest.json, data/tepco_latest.csv
"""
import csv
import io
import json
import os
import re
import time
import urllib.parse
import zipfile
from datetime import datetime, timezone, timedelta
from pathlib import Path

import requests
from bs4 import BeautifulSoup

BASE_URL = "https://www.tepco.co.jp/pg/consignment/system/"
OUT_DIR = Path("data")
OUT_JSON = OUT_DIR / "tepco_latest.json"
OUT_CSV = OUT_DIR / "tepco_latest.csv"
OSM_CACHE = OUT_DIR / "osm_tepco_coords_cache.json"

JST = timezone(timedelta(hours=9))
HEADERS = {"User-Agent": "GridScout66kV-Bot/1.0 (PublicGridDataAnalysis)"}

# 東電PG管内 都県別マクロプロファイル（デフォルト推論値）
PREF_META = {
    "東京都（23区）": {"center": (35.6895, 139.6917), "trend": "growing", "pv": "urban", "bess": "one", "welcome": "tight", "route": "underground", "pvPot": "low"},
    "東京都（多摩）": {"center": (35.6980, 139.4140), "trend": "flat", "pv": "urban", "bess": "one", "welcome": "conditional", "route": "partial", "pvPot": "low"},
    "神奈川県": {"center": (35.4437, 139.6380), "trend": "flat", "pv": "urban", "bess": "one", "welcome": "conditional", "route": "partial", "pvPot": "low"},
    "埼玉県": {"center": (35.8617, 139.6455), "trend": "flat", "pv": "standard", "bess": "one", "welcome": "conditional", "route": "overhead", "pvPot": "medium"},
    "千葉県": {"center": (35.6073, 140.1063), "trend": "flat", "pv": "high", "bess": "multiple", "welcome": "conditional", "route": "overhead", "pvPot": "high"},
    "茨城県": {"center": (36.3418, 140.4468), "trend": "declining", "pv": "high", "bess": "one", "welcome": "early", "route": "overhead", "pvPot": "high"},
    "栃木県": {"center": (36.5657, 139.8836), "trend": "declining", "pv": "high", "bess": "one", "welcome": "early", "route": "overhead", "pvPot": "high"},
    "群馬県": {"center": (36.3911, 139.0608), "trend": "declining", "pv": "high", "bess": "one", "welcome": "early", "route": "overhead", "pvPot": "high"},
    "山梨県": {"center": (35.6642, 138.5684), "trend": "declining", "pv": "high", "bess": "none", "welcome": "early", "route": "overhead", "pvPot": "high"},
    "静岡県": {"center": (35.1028, 138.8595), "trend": "declining", "pv": "high", "bess": "none", "welcome": "early", "route": "overhead", "pvPot": "medium"},
}


def detect_pref(text: str) -> str:
    if "23区" in text or "２３区" in text:
        return "東京都（23区）"
    if "多摩" in text or ("東京" in text and "23" not in text):
        return "東京都（多摩）"
    for key in ["神奈川", "埼玉", "千葉", "茨城", "栃木", "群馬", "山梨", "静岡"]:
        if key in text:
            return key + "県"
    return "茨城県"


def fetch_osm_substation_coords() -> dict:
    """OpenStreetMap Overpass APIから東電管内の実在変電所座標を取得（キャッシュ利用）"""
    if OSM_CACHE.exists():
        age_days = (time.time() - OSM_CACHE.stat().st_mtime) / 86400
        if age_days < 30:
            try:
                return json.loads(OSM_CACHE.read_text(encoding="utf-8"))
            except Exception:
                pass

    # 関東＋山梨＋静岡東部のバウンディングボックス
    bbox = "34.60,138.20,37.25,140.95"
    query = f'[out:json][timeout:60];(node["power"="substation"]["name"]({bbox});way["power"="substation"]["name"]({bbox}););out center;'
    coords = {}
    try:
        res = requests.post("https://overpass-api.de/api/interpreter", data={"data": query}, headers=HEADERS, timeout=70)
        res.raise_for_status()
        for el in res.json().get("elements", []):
            name = el.get("tags", {}).get("name", "")
            lat = el.get("lat") or el.get("center", {}).get("lat")
            lng = el.get("lon") or el.get("center", {}).get("lon")
            if name and lat and lng:
                norm = normalize_sub_name(name)
                coords[norm] = (round(float(lat), 5), round(float(lng), 5))
        if coords:
            OUT_DIR.mkdir(parents=True, exist_ok=True)
            OSM_CACHE.write_text(json.dumps(coords, ensure_ascii=False), encoding="utf-8")
    except Exception as e:
        print(f"[WARN] OSM座標取得失敗（キャッシュ/概算配置で継続）: {e}")
    return coords


def normalize_sub_name(name: str) -> str:
    s = re.sub(r"[\s　（）()［］\[\]]", "", str(name))
    s = re.sub(r"(東京電力パワーグリッド|東京電力|変電所|配電用変電所|変)$", "", s)
    return s


def parse_num(val, default=0.0):
    if val is None:
        return default
    s = re.sub(r"[,，\s　MWmw台バンク]", "", str(val))
    m = re.search(r"-?\d+(?:\.\d+)?", s)
    return float(m.group(0)) if m else default


def decode_bytes(b: bytes) -> str:
    for enc in ("cp932", "shift_jis", "utf-8-sig", "utf-8"):
        try:
            return b.decode(enc)
        except UnicodeDecodeError:
            continue
    return b.decode("utf-8", errors="ignore")


def extract_substations_from_csv(text: str, source_hint: str, osm_coords: dict) -> list:
    reader = list(csv.reader(io.StringIO(text)))
    if not reader:
        return []

    # ヘッダー行を自動検出
    header_idx = -1
    for i, row in enumerate(reader[:25]):
        joined = "".join(row)
        if ("変電所" in joined or "設備名" in joined) and ("運用容量" in joined or "空容量" in joined):
            header_idx = i
            break
    if header_idx < 0:
        return []

    headers = [re.sub(r"\s+", "", c) for c in reader[header_idx]]

    def find_col(patterns):
        for p in patterns:
            for idx, h in enumerate(headers):
                if re.search(p, h):
                    return idx
        return -1

    c_no = find_col([r"設備No", r"No", r"番号", r"区分"])
    c_name = find_col([r"変電所名", r"設備名", r"名称"])
    c_bank = find_col([r"バンク", r"台数", r"回線"])
    c_rated = find_col([r"設備容量"])
    c_op = find_col([r"運用容量"])
    c_avail_self = find_col([r"空容量.*当該", r"空容量\(当該", r"^空容量$"])
    c_avail_up = find_col([r"空容量.*上位", r"上位系等考慮"])
    c_curtail = find_col([r"出力制御.*可能性", r"平常時出力制御"])
    c_upper = find_col([r"上位系設備", r"上位系統"])

    if c_name < 0:
        return []

    results = []
    pref_default = detect_pref(source_hint)

    for row_i, row in enumerate(reader[header_idx + 1:]):
        if len(row) <= c_name:
            continue
        raw_name = row[c_name].strip()
        if not raw_name or raw_name in ("-", "－", "―", "変電所名"):
            continue

        row_join = " ".join(row)
        # 配電用変電所の行を抽出（電圧66/6kV・配電用変電所表記・または空容量記載行）
        is_dist = ("配電用" in row_join) or ("66/6" in row_join) or (c_no >= 0 and "配電" in row[c_no])
        if not is_dist and ("送電線" in row_join or "500kV" in row_join or "275kV" in row_join):
            continue

        pref = detect_pref(row_join) if any(k in row_join for k in ["東京", "神奈川", "埼玉", "千葉", "茨城", "栃木", "群馬", "山梨", "静岡"]) else pref_default
        meta = PREF_META.get(pref, PREF_META["茨城県"])

        bank = max(1, int(parse_num(row[c_bank], 2))) if c_bank >= 0 and c_bank < len(row) else 2
        rated = parse_num(row[c_rated], 0.0) if c_rated >= 0 and c_rated < len(row) else 0.0
        op_cap = parse_num(row[c_op], rated or 20.0) if c_op >= 0 and c_op < len(row) else (rated or 20.0)
        avail_self = parse_num(row[c_avail_self], 0.0) if c_avail_self >= 0 and c_avail_self < len(row) else 0.0
        avail_up = parse_num(row[c_avail_up], avail_self) if c_avail_up >= 0 and c_avail_up < len(row) else avail_self
        curtail = row[c_curtail].strip() if c_curtail >= 0 and c_curtail < len(row) else ""
        upper_eq = row[c_upper].strip() if c_upper >= 0 and c_upper < len(row) else ""

        norm_key = normalize_sub_name(raw_name)
        if norm_key in osm_coords:
            lat, lng = osm_coords[norm_key]
            coord_src = "osm"
        else:
            # 未マッチ時は都県中心周辺に再現性のある微小オフセットで配置
            h = abs(hash(pref + raw_name))
            lat = round(meta["center"][0] + ((h % 200) - 100) * 0.0018, 5)
            lng = round(meta["center"][1] + (((h // 200) % 200) - 100) * 0.0022, 5)
            coord_src = "approx"

        display_name = raw_name if raw_name.endswith(("変電所", "局", "変")) else f"{raw_name}変電所"
        # 太陽光過密の自動判定（上位空0MWまたは出力制御有り＆非都心）
        pv_cong = "high" if (avail_up == 0 and meta["pv"] != "urban") or ("有" in curtail and meta["pv"] != "urban") else meta["pv"]
        upper_status = "tight" if meta["welcome"] == "tight" else ("ample" if op_cap >= 30 and meta["trend"] == "declining" else "moderate")

        results.append({
            "id": f"tepco-{pref}-{norm_key}-{row_i}",
            "name": display_name,
            "pref": pref,
            "area": "東京",
            "address": f"{pref}（東電PG公式CSV自動取得 / 座標:{'OSM実在' if coord_src=='osm' else '仮配置'}）",
            "lat": lat,
            "lng": lng,
            "coordSource": coord_src,
            "siteName": f"{display_name} 1.5km圏ポテンシャル",
            "siteLat": "",
            "siteLng": "",
            "welcomeZone": meta["welcome"],
            "bankCount": bank,
            "ratedCapacity": round(rated, 1),
            "opCapacity": round(op_cap, 1),
            "genAvailable": round(avail_self, 1),
            "genAvailableUpper": round(avail_up, 1),
            "curtailmentRisk": curtail,
            "upperEquip": upper_eq,
            "officialEstimateStatus": "none",
            "upperGridStatus": upper_status,
            "feederSpace": "open" if bank >= 3 else "check",
            "bessCompetition": meta["bess"],
            "closureSignal": "no",
            "pvCongestion": pv_cong,
            "demandTrend": meta["trend"],
            "peakProfile": "day_summer",
            "bessCancelPotential": "high" if meta["bess"] == "multiple" else "medium",
            "roadDistance": 1.5,
            "lineRouteType": meta["route"],
            "hvReinforcementNeed": "minor",
            "zoning": "industrial",
            "hazardFiber": "good" if pref in ("群馬県", "栃木県", "山梨県") else "check",
            "pvPotential": meta["pvPot"],
            "officialMemo": f"東電PG予想潮流CSVより自動抽出。当該空:{avail_self}MW / 上位考慮空:{avail_up}MW / 出力制御:{curtail or '-'} / 上位設備:{upper_eq or '-'}",
            "diffStatus": "unchanged",
            "diffDetail": ""
        })
    return results


def fetch_all_tepco_csv_links() -> list:
    res = requests.get(BASE_URL, headers=HEADERS, timeout=30)
    res.raise_for_status()
    res.encoding = res.apparent_encoding or "utf-8"
    soup = BeautifulSoup(res.text, "html.parser")

    links = []
    seen = set()
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        txt = a.get_text(" ", strip=True)
        full_url = urllib.parse.urljoin(BASE_URL, href)
        low = full_url.lower()
        # 地域供給系統・予想潮流のCSV/ZIPリンクを収集（基幹275kV以上や実績潮流8MB超を除外）
        if (low.endswith(".zip") or low.endswith(".csv")) and ("csv" in txt.lower() or "予想" in txt or "配電" in txt or "keito" in low or "yosou" in low):
            if "実績" in txt or "jisseki" in low or "基幹" in txt:
                continue
            if full_url not in seen:
                seen.add(full_url)
                links.append((txt, full_url))
    return links


def apply_diff(new_items: list, old_items: list) -> dict:
    old_map = {(x.get("pref"), normalize_sub_name(x.get("name", ""))): x for x in old_items}
    summary = {"added": 0, "improved": 0, "tightened": 0, "unchanged": 0}

    for item in new_items:
        key = (item["pref"], normalize_sub_name(item["name"]))
        old = old_map.get(key)
        if not old:
            item["diffStatus"] = "new"
            item["diffDetail"] = "新規追加変電所"
            summary["added"] += 1
        else:
            d_self = round(item["genAvailable"] - float(old.get("genAvailable", 0)), 1)
            d_op = round(item["opCapacity"] - float(old.get("opCapacity", 0)), 1)
            if d_op > 0 or d_self > 0:
                item["diffStatus"] = "improved"
                item["diffDetail"] = f"容量/空き増（運用{d_op:+.1f}MW, 当該空{d_self:+.1f}MW）"
                summary["improved"] += 1
            elif d_op < 0 or d_self < 0:
                item["diffStatus"] = "changed"
                item["diffDetail"] = f"前回比変動（運用{d_op:+.1f}MW, 当該空{d_self:+.1f}MW）"
                summary["tightened"] += 1
            else:
                item["diffStatus"] = "unchanged"
                item["diffDetail"] = ""
                summary["unchanged"] += 1
    return summary


def main():
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    print(f"[INFO] 東京電力PG 系統情報自動取得開始: {BASE_URL}")
    osm_coords = fetch_osm_substation_coords()
    print(f"[INFO] OSM実在座標辞書: {len(osm_coords)}件")

    links = fetch_all_tepco_csv_links()
    print(f"[INFO] 検出CSV/ZIPリンク数: {len(links)}件")

    all_items = []
    dedup = set()
    for label, url in links:
        print(f"  -> 取得中: {label} ({url})")
        try:
            r = requests.get(url, headers=HEADERS, timeout=45)
            r.raise_for_status()
            if url.lower().endswith(".zip"):
                with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
                    for fname in zf.namelist():
                        if fname.lower().endswith(".csv"):
                            txt = decode_bytes(zf.read(fname))
                            rows = extract_substations_from_csv(txt, f"{label} {fname}", osm_coords)
                            for x in rows:
                                k = (x["pref"], normalize_sub_name(x["name"]))
                                if k not in dedup:
                                    dedup.add(k)
                                    all_items.append(x)
            else:
                txt = decode_bytes(r.content)
                rows = extract_substations_from_csv(txt, label, osm_coords)
                for x in rows:
                    k = (x["pref"], normalize_sub_name(x["name"]))
                    if k not in dedup:
                        dedup.add(k)
                        all_items.append(x)
            time.sleep(0.6)  # サーバー負荷配慮
        except Exception as e:
            print(f"  [WARN] 取得/解析スキップ ({url}): {e}")

    if not all_items:
        print("[WARN] 抽出件数が0件のため既存JSONを保護して終了します。")
        return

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
        "diffSummary": diff_summary,
        "substations": all_items
    }
    OUT_JSON.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    # Excel確認用CSVも同時出力
    with OUT_CSV.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["都県", "変電所名", "バンク数", "設備MW", "運用MW", "当該空MW", "上位考慮空MW", "出力制御", "上位設備", "緯度", "経度", "座標精度", "前回差分"])
        for x in all_items:
            w.writerow([x["pref"], x["name"], x["bankCount"], x["ratedCapacity"], x["opCapacity"], x["genAvailable"], x["genAvailableUpper"], x["curtailmentRisk"], x["upperEquip"], x["lat"], x["lng"], x["coordSource"], x["diffDetail"]])

    print(f"[DONE] 合計 {len(all_items)} 変電所を保存しました (差分: {diff_summary})")


if __name__ == "__main__":
    main()
