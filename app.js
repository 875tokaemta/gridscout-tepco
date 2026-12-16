// === START: app.js ===
const FB_STORAGE_KEY = 'gridscout_tepco_feedback_db_v1';
const ZONE_FB_STORAGE_KEY = 'gridscout_zone_feedback_db_v1';
const ZONE_OWNER_LABELS = [
  { key: 'good',            label: '◎有望(即検討)', short: '◎有望',      onCls: 'bg-emerald-600 text-white border-emerald-700', offCls: 'bg-white text-emerald-900 border-emerald-300 hover:bg-emerald-50' },
  { key: 'hold',            label: '○保留',        short: '○保留',      onCls: 'bg-amber-500 text-white border-amber-600',     offCls: 'bg-white text-amber-900 border-amber-300 hover:bg-amber-50' },
  { key: 'ng_solar',        label: '×太陽光',      short: '×太陽光',    onCls: 'bg-rose-600 text-white border-rose-700',       offCls: 'bg-white text-rose-900 border-rose-300 hover:bg-rose-50' },
  { key: 'ng_parking',      label: '×駐車場',      short: '×駐車場',    onCls: 'bg-rose-600 text-white border-rose-700',       offCls: 'bg-white text-rose-900 border-rose-300 hover:bg-rose-50' },
  { key: 'ng_factory_yard', label: '×工場ヤード',  short: '×工場ﾔｰﾄﾞ',  onCls: 'bg-rose-600 text-white border-rose-700',       offCls: 'bg-white text-rose-900 border-rose-300 hover:bg-rose-50' },
  { key: 'ng_active_farm',  label: '×現役農地',    short: '×現役農地',  onCls: 'bg-orange-600 text-white border-orange-700',   offCls: 'bg-white text-orange-900 border-orange-300 hover:bg-orange-50' },
  { key: 'ng_forest_slope', label: '×森林/斜面',   short: '×森林斜面',  onCls: 'bg-purple-700 text-white border-purple-800',   offCls: 'bg-white text-purple-900 border-purple-300 hover:bg-purple-50' },
  { key: 'ng_road_access',  label: '×接道不可',    short: '×接道不可',  onCls: 'bg-slate-700 text-white border-slate-800',     offCls: 'bg-white text-slate-800 border-slate-300 hover:bg-slate-100' }
];
const VISION_LABEL_META = {
  UNUSED_LAND:       { labelJa: '◎ 未使用地',   badgeCls: 'bg-emerald-100 text-emerald-950 border-emerald-400', isNoise: false },
  ACTIVE_FARM:       { labelJa: '△ 現役農地',   badgeCls: 'bg-yellow-100 text-yellow-950 border-yellow-400',   isNoise: false },
  SOLAR_PLANT:       { labelJa: '× 太陽光',     badgeCls: 'bg-rose-600 text-white border-rose-700',            isNoise: true },
  ACTIVE_PARKING:    { labelJa: '× 駐車場',     badgeCls: 'bg-rose-600 text-white border-rose-700',            isNoise: true },
  FACTORY_YARD:      { labelJa: '× 工場ヤード', badgeCls: 'bg-rose-700 text-white border-rose-800',            isNoise: true },
  DENSE_FOREST:      { labelJa: '× 密林/竹林',  badgeCls: 'bg-purple-700 text-white border-purple-800',        isNoise: true },
  EXISTING_BUILDING: { labelJa: '× 既存施設',   badgeCls: 'bg-slate-700 text-white border-slate-800',          isNoise: true },
  AI_UNKNOWN:        { labelJa: '❓ AI未判定',  badgeCls: 'bg-slate-100 text-slate-600 border-slate-300',      isNoise: false }
};
const FB_REASON_TAGS = [
  'バンク容量不足', '引き出し口(遮断器)なし', '6.6kV専用線新設',
  '河川・鉄道・高速横断', '無電柱化(地中化)', '上位系統制約', '先行BESS競合', 'その他'
];
const TRANSPARENT_TILE = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=';
// 法務省登記所備付地図データ（AMX Project / 農研機構ホスト公式PMTiles）
const AMX_KOZU_PMTILES_URL = 'https://habs.rad.naro.go.jp/spatial_data/amx/a.pmtiles';
const TOKYO_ORIGIN = { lat: 35.681236, lng: 139.767125 }; // 東京駅
const TOKYO_BAND_DEFS = [
  { key: '0_50',     label: '〜50km',    cls: 'border-purple-300 text-purple-900', activeBg: 'bg-purple-100' },
  { key: '50_80',    label: '50〜80km',  cls: 'border-sky-300 text-sky-900',       activeBg: 'bg-sky-100' },
  { key: '80_100',   label: '80〜100km', cls: 'border-teal-300 text-teal-900',     activeBg: 'bg-teal-100' },
  { key: 'over_100', label: '100km超',   cls: 'border-slate-300 text-slate-700',   activeBg: 'bg-slate-200' }
];
const URBAN_PLAN_META = {
  non_line:          { label: '非線引き区域',   short: '非線引き', icon: '🟩', hex: '#10b981', badgeCls: 'bg-emerald-100 text-emerald-900 border-emerald-400' },
  urbanization_area: { label: '市街化区域',     short: '市街化',   icon: '🟦', hex: '#2563eb', badgeCls: 'bg-blue-100 text-blue-900 border-blue-400' },
  control_area:      { label: '市街化調整区域', short: '調整区域', icon: '🟥', hex: '#ef4444', badgeCls: 'bg-rose-100 text-rose-900 border-rose-400' },
  outside_area:      { label: '都市計画区域外', short: '区域外',   icon: '⬜', hex: '#64748b', badgeCls: 'bg-slate-200 text-slate-800 border-slate-400' }
};
const ZONING_GROUP_META = {
  ind:     { label: '工業系(準工･工業･工専)', short: '工業系', icon: '🏭', hex: '#4f46e5', badgeCls: 'bg-indigo-100 text-indigo-900 border-indigo-400' },
  comm:    { label: '商業系(近商･商業)',     short: '商業系', icon: '🏬', hex: '#d97706', badgeCls: 'bg-amber-100 text-amber-900 border-amber-400' },
  res:     { label: '住居系(住居･中高層)',   short: '住居系', icon: '🏠', hex: '#ec4899', badgeCls: 'bg-pink-100 text-pink-900 border-pink-400' },
  low_res: { label: '低層･田園住居',         short: '低層住', icon: '🚫', hex: '#9f1239', badgeCls: 'bg-rose-200 text-rose-950 border-rose-500' },
  white:   { label: '用途指定なし(白地)',    short: '白地',   icon: '🌿', hex: '#059669', badgeCls: 'bg-teal-100 text-teal-900 border-teal-400' }
};

let TEPCO_PREFS = ['群馬県','栃木県','茨城県','埼玉県','千葉県','東京都（23区）','東京都（多摩）','神奈川県','長野県','福島県','新潟県','山梨県','静岡県'];
let payloadMeta = { schemaVersion: '', snapshotDate: '', updatedAt: '', modelVersion: '', urbanPlanStats: null, hazardStats: null };
let substations = [];
let selectedPrefs = new Set(TEPCO_PREFS);
let selectedTokyoBands = new Set(['0_50', '50_80', '80_100', 'over_100']);
let lastResults = [];
let selectedId = null;
let scoreMode = 'total';
let pinColorMode = 'rank';
let showUrbanPolygons = true;
let showZoningPolygons = true;
let showTokyoRings = true;
let showLandPins = false;
let showLandZones = true;
let zoneOutlineOnly = false;
let showExcludeMap = false;
// Phase 2/3 建設可能ゾーン表示フィルタ
let zoneShowNonAgri = true;
let zoneShowWhiteFarm = true;
let zoneShowAochiEdge = true;
let zoneStdRoadOnly = false;
let zoneHideAiNoise = true;

let landCandidatesByKey = {}, landCandidatesBySubId = {};
let landZonesIndexBySubId = {}, landZonesIndexByKey = {};
let landZonesCache = {};
let zoneFeedbackMap = {};
let currentZoneSubId = null, selectedZoneId = null;

let mapInstance = null, clusterLayer = null, overlayLayer = null, urbanPolyLayer = null, zoningPolyLayer = null, tokyoRingLayer = null, landPinsLayer = null, landZonesLayer = null, excludeMapLayer = null, kozuLayer = null;
let baseLayers = {}, hazardLayers = {}, diagFlowChart = null, flowChart = null;
let feedbackRecords = [];

function showToast(msg, isErr = false) {
  const t = document.getElementById('toast');
  t.textContent = msg;
  t.className = `fixed bottom-5 right-5 z-[9999] px-4 py-2.5 rounded-lg shadow-xl text-sm font-semibold border ${isErr ? 'bg-rose-900 text-rose-50 border-rose-700' : 'bg-navy-900 text-white border-slate-700'}`;
  t.classList.remove('hidden');
  clearTimeout(window.__toastTimer);
  window.__toastTimer = setTimeout(() => t.classList.add('hidden'), 3600);
}

function esc(s) {
  return String(s ?? '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
}

function haversineKm(lat1, lng1, lat2, lng2) {
  const R = 6371.0, toRad = d => d * Math.PI / 180;
  const dLat = toRad(lat2 - lat1), dLng = toRad(lng2 - lng1);
  const a = Math.sin(dLat / 2) ** 2 + Math.cos(toRad(lat1)) * Math.cos(toRad(lat2)) * Math.sin(dLng / 2) ** 2;
  return 2 * R * Math.asin(Math.min(1, Math.sqrt(a)));
}

function getTokyoDistKm(s) {
  if (!s) return null;
  if (typeof s._tokyoDistKm === 'number') return s._tokyoDistKm;
  const lat = Number(s.lat), lng = Number(s.lng);
  if (isNaN(lat) || isNaN(lng)) return null;
  s._tokyoDistKm = Math.round(haversineKm(TOKYO_ORIGIN.lat, TOKYO_ORIGIN.lng, lat, lng) * 10) / 10;
  return s._tokyoDistKm;
}

function getTokyoBandKey(km) {
  if (km == null) return 'over_100';
  if (km <= 50) return '0_50';
  if (km <= 80) return '50_80';
  if (km <= 100) return '80_100';
  return 'over_100';
}

function getTokyoDistBadgeCls(km) {
  if (km == null) return 'bg-slate-100 text-slate-500 border-slate-300';
  if (km <= 50) return 'bg-purple-100 text-purple-900 border-purple-300';
  if (km <= 80) return 'bg-sky-100 text-sky-900 border-sky-300';
  if (km <= 100) return 'bg-teal-100 text-teal-900 border-teal-300';
  return 'bg-slate-100 text-slate-600 border-slate-300';
}

function getTotalBN(s) { return Number(s.bottleneckIndex ?? 0); }
function getGridBN(s) { return Number(s.gridBottleneckIndex ?? s.bottleneckIndex ?? 0); }
function getActiveBN(s) { return scoreMode === 'grid' ? getGridBN(s) : getTotalBN(s); }
function getMod(s, key) { return s.modules && s.modules[key] != null ? Number(s.modules[key]) : null; }
function getUpperDisp(s) { return s.upperEquipDisplay || s.upperEquip || '記載なし'; }

function getHazardInfo(s) {
  const hz = (s && typeof s.hazard === 'object' && s.hazard) ? s.hazard : null;
  if (!hz || hz.status !== 'ok') {
    const st = hz?.status || 'none';
    const sub = st === 'unknown' ? 'ハザード未取得' : (st === 'deferred' ? 'ハザード待機' : 'ハザード未判定');
    return {
      hasData: false, status: st, directHazard: false, directReasons: [], around1kmFloodPct: null,
      shortLabel: sub, fullLabel: sub, badgeCls: 'bg-slate-100 text-slate-500 border-slate-300'
    };
  }
  const ap = hz.around1kmFloodPct != null ? Number(hz.around1kmFloodPct) : null;
  if (hz.directHazard) {
    const rs = Array.isArray(hz.directReasons) && hz.directReasons.length ? hz.directReasons : ['直下ハザード'];
    return {
      hasData: true, status: 'ok', directHazard: true, directReasons: rs, around1kmFloodPct: ap,
      shortLabel: `🌊直下NG(${rs[0]})`,
      fullLabel: `変電所直下ハザードあり: ${rs.join('・')}${ap != null ? ` / 周囲1km浸水${ap}%` : ''}`,
      badgeCls: 'bg-rose-600 text-white border-rose-700'
    };
  }
  if (ap != null && ap >= 50) {
    return {
      hasData: true, status: 'ok', directHazard: false, directReasons: [], around1kmFloodPct: ap,
      shortLabel: `🌊直下安全･周囲浸水${ap}%`,
      fullLabel: `変電所直下は公開ハザード外（周囲1km洪水浸水想定 ${ap}%・残存対象）`,
      badgeCls: 'bg-amber-100 text-amber-950 border-amber-400'
    };
  }
  if (ap != null && ap >= 20) {
    return {
      hasData: true, status: 'ok', directHazard: false, directReasons: [], around1kmFloodPct: ap,
      shortLabel: `🛡直下安全(周囲浸水${ap}%)`,
      fullLabel: `変電所直下は公開ハザード外（周囲1km洪水浸水想定 ${ap}%）`,
      badgeCls: 'bg-sky-50 text-sky-900 border-sky-300'
    };
  }
  return {
    hasData: true, status: 'ok', directHazard: false, directReasons: [], around1kmFloodPct: ap,
    shortLabel: ap != null ? `🛡ハザード安全(周囲${ap}%)` : '🛡ハザード安全',
    fullLabel: `変電所直下は公開ハザード外（周囲1km洪水浸水想定 ${ap ?? '-'}%・自治体図で要最終確認）`,
    badgeCls: 'bg-teal-50 text-teal-900 border-teal-300'
  };
}

function getSiblingConcernInfo(s) {
  const sib = Number(s?.upperSiblingCount || 1);
  const upAlloc = s?.upperAllocatedMarginMW != null ? Number(s.upperAllocatedMarginMW) : null;
  const lvl = s?.siblingConcernLevel || (
    (sib >= 10 || (upAlloc != null && upAlloc < 1.5)) ? 'high'
      : ((sib >= 5 || (upAlloc != null && upAlloc < 3.0)) ? 'caution' : 'none')
  );
  const hasConcern = lvl === 'high' || lvl === 'caution';
  if (!hasConcern) {
    return {
      hasConcern: false, level: 'none', sib, upAlloc,
      shortLabel: '', fullLabel: `上位兄弟${sib}件（相乗り懸念なし）`,
      badgeCls: 'bg-slate-50 text-slate-600 border-slate-200'
    };
  }
  const allocTxt = upAlloc != null ? `・参考按分${upAlloc}MW` : '';
  const isHigh = lvl === 'high';
  return {
    hasConcern: true, level: lvl, sib, upAlloc,
    shortLabel: isHigh ? `⚠上位兄弟懸念大(${sib}件)` : `⚠上位兄弟懸念(${sib}件)`,
    fullLabel: s?.siblingConcernNote || `上位送電線に兄弟変電所${sib}件が相乗り${allocTxt}（先行先着のため減点なし・申請してみないと競合不明のため事前確認推奨）`,
    badgeCls: isHigh ? 'bg-orange-100 text-orange-950 border-orange-400' : 'bg-amber-50 text-amber-950 border-amber-400'
  };
}

function getN1MarginInfo(s) {
  const bank = Number(s?.bankCount ?? 0);
  const raw = s?.n1MarginMW;
  const val = (raw !== null && raw !== undefined && raw !== '' && !isNaN(Number(raw))) ? Number(raw) : null;
  const isSingleBank = bank > 0 && bank <= 1;
  const isZero = isSingleBank || (val !== null && val <= 0);
  const isLow = !isZero && val !== null && val < 2.0;
  const n1Exc = s?.sim2mw_n1_exceed_hours;
  const excTxt = (n1Exc != null && n1Exc > 0) ? ` / +2MW時N-1超過:${n1Exc}h/年` : '';
  if (isSingleBank) {
    return {
      isZero: true, isLow: false, val: 0,
      shortLabel: '🚫N-1余力なし(1B)',
      cardLabel: '🚫 N-1の余力なし(1B)',
      tooltipHtml: ' / <b style="color:#dc2626;">🚫N-1余力なし(1B)</b>',
      csvLabel: 'N-1余力なし(1B)',
      fullLabel: `1バンク構成のためN-1冗長なし（変圧器故障時のバックアップ余力0MW${excTxt}）`,
      badgeCls: 'bg-rose-600 text-white border-rose-700'
    };
  }
  if (isZero) {
    return {
      isZero: true, isLow: false, val: val ?? 0,
      shortLabel: '🚫N-1余力なし',
      cardLabel: '🚫 N-1の余力なし(0MW)',
      tooltipHtml: ' / <b style="color:#dc2626;">🚫N-1余力なし(0MW)</b>',
      csvLabel: 'N-1余力なし(0MW)',
      fullLabel: `N-1実効空き容量が0MW（変圧器1台停止時の余力なし・N-1実効:${s?.n1FirmCapMW ?? '-'}MW${excTxt}）`,
      badgeCls: 'bg-rose-600 text-white border-rose-700'
    };
  }
  if (isLow) {
    return {
      isZero: false, isLow: true, val,
      shortLabel: `⚠N-1僅少(${val}MW)`,
      cardLabel: `⚠ N-1残:${val}MW`,
      tooltipHtml: ` / <b style="color:#d97706;">⚠N-1残:${val}MW</b>`,
      csvLabel: `N-1僅少(${val}MW)`,
      fullLabel: `N-1実効空き容量が2MW未満（残${val}MW / N-1実効:${s?.n1FirmCapMW ?? '-'}MW${excTxt}）`,
      badgeCls: 'bg-amber-100 text-amber-950 border-amber-400'
    };
  }
  return {
    isZero: false, isLow: false, val,
    shortLabel: val !== null ? `N-1残:${val}MW` : '',
    cardLabel: val !== null ? `N-1残:${val}MW` : '',
    tooltipHtml: val !== null ? ` / N-1残:${val}MW` : '',
    csvLabel: val !== null ? `余力あり(${val}MW)` : '',
    fullLabel: val !== null ? `N-1実効空き容量: ${val}MW（N-1実効:${s?.n1FirmCapMW ?? '-'}MW${excTxt}）` : '',
    badgeCls: 'bg-emerald-50 text-emerald-900 border-emerald-200'
  };
}

function getUrbanInfo(s) {
  const up = (s && typeof s.urbanPlan === 'object' && s.urbanPlan) ? s.urbanPlan : null;
  const cat = up && up.category && URBAN_PLAN_META[up.category] ? up.category : null;
  if (!cat) {
    const st = up?.status || 'none';
    const sub = st === 'deferred_limit' ? '次回取得待' : (st === 'skipped_no_api_key' ? 'キー未設定' : (st === 'not_eligible' ? '座標未確定' : '未取得'));
    return { hasData: false, category: null, label: `都計:${sub}`, short: sub, icon: '◽', hex: '#94a3b8', badgeCls: 'bg-slate-100 text-slate-500 border-slate-300', zoneName: '', dcSuitability: '', polygons: [] };
  }
  const m = URBAN_PLAN_META[cat];
  return {
    hasData: true, category: cat, label: up.label || m.label, short: up.shortLabel || m.short,
    icon: m.icon, hex: up.color || m.hex, badgeCls: m.badgeCls,
    zoneName: up.zoneName || '', dcSuitability: up.dcSuitability || '',
    polygons: Array.isArray(up.polygons) ? up.polygons : []
  };
}

function getZoningInfo(s) {
  const zn = (s && s.urbanPlan && typeof s.urbanPlan.zoning === 'object' && s.urbanPlan.zoning) ? s.urbanPlan.zoning : null;
  const grp = zn && zn.group && ZONING_GROUP_META[zn.group] ? zn.group : null;
  if (!grp) {
    const sub = (zn?.status || 'none') === 'not_applicable' ? '調整/区域外' : '用途未取得';
    return { hasData: false, group: null, name: sub, short: sub, icon: '◽', hex: '#94a3b8', badgeCls: 'bg-slate-100 text-slate-500 border-slate-300', suitability: '', hasIndustrialNearby: false, nearbyIndustrialNames: [], polygons: [] };
  }
  const m = ZONING_GROUP_META[grp];
  return {
    hasData: true, group: grp, name: zn.name || m.label, short: zn.shortName || m.short,
    icon: m.icon, hex: zn.color || m.hex, badgeCls: m.badgeCls,
    suitability: zn.suitability || '',
    hasIndustrialNearby: Boolean(zn.hasIndustrialNearby),
    nearbyIndustrialNames: Array.isArray(zn.nearbyIndustrialNames) ? zn.nearbyIndustrialNames : [],
    polygons: Array.isArray(zn.polygons) ? zn.polygons : []
  };
}

function getRankFromBN(bn) { const v = Number(bn); return isNaN(v) ? 'C' : (v >= 80 ? 'S' : (v >= 70 ? 'A' : (v >= 60 ? 'B' : 'C'))); }
function rankHex(r) { return r === 'S' ? '#10b981' : (r === 'A' ? '#3b82f6' : (r === 'B' ? '#f59e0b' : '#94a3b8')); }
function rankBadgeCls(r) { return r === 'S' ? 'bg-emerald-600 text-white' : (r === 'A' ? 'bg-blue-600 text-white' : (r === 'B' ? 'bg-amber-500 text-white' : 'bg-slate-500 text-white')); }

function getM2StatusMeta(st) {
  if (st === 'measured') return { label: '📊 直接実測(80%+)', short: '実測', cls: 'bg-emerald-100 text-emerald-900 border-emerald-400' };
  if (st === 'upper_only') return { label: '📈 上位実測のみ(上限55)', short: '上位のみ', cls: 'bg-cyan-100 text-cyan-900 border-cyan-400' };
  return { label: '📄 未実測CSV(上限45)', short: '未実測', cls: 'bg-slate-100 text-slate-700 border-slate-300' };
}
function getCoordAccMeta(acc) {
  if (acc === 'manual_override') return { label: '🎯 手動確定', short: '手動確定', cls: 'bg-purple-100 text-purple-900 border-purple-400', exact: true };
  if (acc === 'exact_osm') return { label: '📍 OSM実在', short: 'OSM実在', cls: 'bg-emerald-50 text-emerald-800 border-emerald-300', exact: true };
  if (acc === 'approx_geocoded') return { label: '⚠ 地名推定', short: '地名推定', cls: 'bg-amber-100 text-amber-900 border-amber-300', exact: false };
  return { label: '❓ 位置未特定', short: '未特定', cls: 'bg-rose-100 text-rose-800 border-rose-300', exact: false };
}
function getSeismicMeta(sr) {
  return ({
    very_safe: { label: '🛡 BCP高安全', cls: 'bg-teal-50 text-teal-800 border-teal-300' },
    moderate:  { label: '🛡 BCP標準', cls: 'bg-sky-50 text-sky-800 border-sky-200' },
    caution:   { label: '🌊 沿岸/直下注意', cls: 'bg-amber-50 text-amber-800 border-amber-300' },
    high_risk: { label: '⚠ 南海トラフ/火山', cls: 'bg-rose-50 text-rose-800 border-rose-300' }
  })[sr] || { label: '🛡 BCP標準', cls: 'bg-sky-50 text-sky-800 border-sky-200' };
}

function renderTokyoDistControls() {
  const box = document.getElementById('tokyo-band-checks');
  if (!box) return;
  const counts = { '0_50': 0, '50_80': 0, '80_100': 0, 'over_100': 0 };
  substations.forEach(s => {
    if (s.coordAccuracy === 'unlocated') return;
    const k = getTokyoBandKey(getTokyoDistKm(s));
    counts[k] = (counts[k] || 0) + 1;
  });
  box.innerHTML = TOKYO_BAND_DEFS.map(d => {
    const chk = selectedTokyoBands.has(d.key);
    return `<label class="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg border cursor-pointer select-none font-bold transition ${chk ? `${d.activeBg} ${d.cls} shadow-sm` : 'bg-white text-slate-400 border-slate-200'}">
      <input type="checkbox" ${chk ? 'checked' : ''} onchange="toggleTokyoBand('${d.key}')" class="accent-sky-700" />
      <span>${d.label}</span>
      <span class="text-[10px] font-mono px-1.5 rounded-full bg-white/80 text-slate-700">${counts[d.key] || 0}</span>
    </label>`;
  }).join('');
  const eq = (a, arr) => a.size === arr.length && arr.every(x => a.has(x));
  const setBtn = (id, act) => {
    const el = document.getElementById(id);
    if (el) el.className = act ? 'px-2.5 py-1 rounded-lg border font-extrabold transition bg-sky-700 text-white border-sky-700 shadow-sm' : 'px-2.5 py-1 rounded-lg border font-extrabold transition bg-white text-sky-900 border-sky-300 hover:bg-sky-100';
  };
  setBtn('tok-q-50', eq(selectedTokyoBands, ['0_50']));
  setBtn('tok-q-80', eq(selectedTokyoBands, ['0_50', '50_80']));
  setBtn('tok-q-100', eq(selectedTokyoBands, ['0_50', '50_80', '80_100']));
  setBtn('tok-q-all', selectedTokyoBands.size === 4);
}

function toggleTokyoBand(key) {
  selectedTokyoBands.has(key) ? selectedTokyoBands.delete(key) : selectedTokyoBands.add(key);
  renderTokyoDistControls(); renderTokyoRings(); executeSearch(true);
}
function selectTokyoRadius(maxKm) {
  if (maxKm === 50) selectedTokyoBands = new Set(['0_50']);
  else if (maxKm === 80) selectedTokyoBands = new Set(['0_50', '50_80']);
  else if (maxKm === 100) selectedTokyoBands = new Set(['0_50', '50_80', '80_100']);
  else selectedTokyoBands = new Set(['0_50', '50_80', '80_100', 'over_100']);
  renderTokyoDistControls(); renderTokyoRings(); executeSearch(true);
}

function setScoreMode(mode) {
  scoreMode = mode;
  const bt = document.getElementById('mode-btn-total'), bg = document.getElementById('mode-btn-grid');
  if (mode === 'total') {
    bt.className = 'px-2.5 py-1 rounded-md font-extrabold bg-emerald-600 text-white';
    bg.className = 'px-2.5 py-1 rounded-md font-bold text-slate-300 hover:text-white';
    document.getElementById('score-mode-badge').textContent = '総合BN(M1〜M4)';
    document.getElementById('ranking-title').textContent = '変電所ランキング（総合順 M1〜M4）';
  } else {
    bt.className = 'px-2.5 py-1 rounded-md font-bold text-slate-300 hover:text-white';
    bg.className = 'px-2.5 py-1 rounded-md font-extrabold bg-blue-600 text-white';
    document.getElementById('score-mode-badge').textContent = '純粋系統(M1〜M2)';
    document.getElementById('ranking-title').textContent = '変電所ランキング（純粋系統空き順 M1〜M2）';
  }
  updateTopDistributionBadge(); executeSearch(false);
}

function syncScoreSlider(v) { document.getElementById('q-min-score-slider').value = Math.min(90, Math.max(0, parseInt(v, 10) || 0)); }
function syncScoreInput(v) { document.getElementById('q-min-score').value = v; }
function setMinScore(v) { document.getElementById('q-min-score').value = v; document.getElementById('q-min-score-slider').value = Math.min(90, v); executeSearch(false); }

async function loadLandCandidatesJson() {
  try {
    const res = await fetch(`./data/land_candidates.json?t=${Date.now()}`, { cache: 'no-store' });
    if (!res.ok) return;
    const json = await res.json();
    landCandidatesByKey = json.byKey || {};
    landCandidatesBySubId = {};
    Object.values(landCandidatesByKey).forEach(e => { if (e.subId) landCandidatesBySubId[e.subId] = e; });
  } catch {}
}
function getCandidatesForSub(s) { return !s ? [] : ((landCandidatesByKey[`${s.pref || ''}::${s.name || ''}`] || landCandidatesBySubId[s.id])?.candidates || []); }

async function loadLandZonesIndexJson() {
  try {
    const res = await fetch(`./data/land_zones_index.json?t=${Date.now()}`, { cache: 'no-store' });
    if (!res.ok) return;
    const json = await res.json();
    landZonesIndexBySubId = json.bySubId || {};
    landZonesIndexByKey = json.byKey || {};
  } catch {}
}
function getZoneMetaForSub(s) {
  if (!s) return null;
  return landZonesIndexBySubId[s.id] || landZonesIndexByKey[`${s.pref || ''}::${s.name || ''}`] || null;
}

function updateTopDistributionBadge() {
  if (!substations.length) return;
  const verS = substations.filter(x => x.infraEvaluated && getTotalBN(x) >= 80 && !x.hazard?.directHazard).length;
  const unvS = substations.filter(x => !x.infraEvaluated && getGridBN(x) >= 80).length;
  const gridS = substations.filter(x => getGridBN(x) >= 80).length;
  const hzNg = substations.filter(x => x.hazard?.directHazard).length;
  const uNL = substations.filter(x => x.urbanPlan?.category === 'non_line').length;
  const uUA = substations.filter(x => x.urbanPlan?.category === 'urbanization_area').length;
  const uCA = substations.filter(x => x.urbanPlan?.category === 'control_area').length;
  const zInd = substations.filter(x => x.urbanPlan?.zoning?.hasIndustrialNearby).length;
  const uTot = substations.filter(x => x.urbanPlan?.category).length;
  const zScCnt = Object.keys(landZonesIndexBySubId).length;
  const hStr = hzNg > 0 ? ` ｜ 🌊直下ハザードNG:${hzNg}件` : '';
  const uStr = uTot > 0 ? ` ｜ 都計済${uTot}件(非線${uNL}/市街${uUA}/調整${uCA}・工業圏${zInd})` : '';
  const zStr = zScCnt > 0 ? ` ｜ 🟩ゾーン解析済${zScCnt}件` : '';
  document.getElementById('dist-stats-badge').textContent = scoreMode === 'total'
    ? `★安全S: ${verS}件 ｜ 座標待ちS: ${unvS}件${hStr}${uStr}${zStr}`
    : `純粋系統S: ${gridS}件（安全S:${verS}/座標待:${unvS}）${hStr}${uStr}${zStr}`;
}

async function reloadLatestJson(manual = false) {
  await Promise.all([loadLandCandidatesJson(), loadLandZonesIndexJson(), mergeRepoZoneFeedbackJson()]);
  landZonesCache = {};
  try {
    const res = await fetch(`./data/tepco_latest.json?t=${Date.now()}`, { cache: 'no-store' });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const json = await res.json();
    const arr = Array.isArray(json) ? json : (json.substations || []);
    if (!arr.length) throw new Error('変電所データが空です');
    arr.forEach(s => getTokyoDistKm(s));
    substations = arr;
    payloadMeta = {
      schemaVersion: json.schemaVersion || '', snapshotDate: json.snapshotDate || '',
      updatedAt: json.updatedAt || '', modelVersion: json.modelVersion || '',
      urbanPlanStats: json.urbanPlanStats || null, hazardStats: json.hazardStats || null
    };
    arr.forEach(s => { if (s.pref && !TEPCO_PREFS.includes(s.pref)) { TEPCO_PREFS.push(s.pref); selectedPrefs.add(s.pref); } });
    const verS = arr.filter(x => x.infraEvaluated && getTotalBN(x) >= 80 && !x.hazard?.directHazard).length;
    const hzOk = arr.filter(x => x.hazard?.status === 'ok').length;
    const hzNg = arr.filter(x => x.hazard?.directHazard).length;
    const infraCnt = arr.filter(x => x.infraEvaluated).length;
    const mMeas = arr.filter(x => x.m2Status === 'measured').length;
    document.getElementById('live-sync-badge').textContent = `${payloadMeta.updatedAt} (${arr.length}件)`;
    document.getElementById('data-meta-line').textContent = `東電PG公式実データ同期済 (${payloadMeta.updatedAt} / ${payloadMeta.modelVersion} / 安全審査済S:${verS}件・直下ハザードNG:${hzNg}件)`;
    document.getElementById('actual-stats-text').innerHTML =
      `<span class="px-2 py-0.5 rounded bg-emerald-600 font-extrabold text-[11px]">${esc(payloadMeta.modelVersion || 'v6.7')}</span>` +
      `<span>全<b>${arr.length}</b>変電所 ｜ 直接実測<b>${mMeas}</b>件 ｜ M3/M4審査済<b>${infraCnt}</b>件 ｜ ハザード判定済<b>${hzOk}</b>件(直下NG:<b>${hzNg}</b>件)</span>`;
    updateTopDistributionBadge();
    if (manual) showToast(`最新データ（${arr.length}変電所 / 直下ハザードNG:${hzNg}件 / ゾーン解析済:${Object.keys(landZonesIndexBySubId).length}件）を再取得しました`);
  } catch (e) {
    showToast(`data/tepco_latest.json の取得に失敗しました: ${e.message}`, true);
  }
  renderTokyoDistControls(); renderPrefSelector(); executeSearch(false); populateFeedbackSubSelect();
}

function renderPrefSelector() {
  document.getElementById('pref-selector-grid').innerHTML = TEPCO_PREFS.map(p => {
    const cnt = substations.filter(s => s.pref === p).length, act = selectedPrefs.has(p), warn = (p === '静岡県' || p === '山梨県');
    return `<button type="button" onclick="togglePref('${p}')" class="pref-chip px-2.5 py-1 rounded-lg border text-xs font-bold transition flex items-center gap-1 ${act ? 'active shadow-sm' : (warn ? 'bg-rose-50 text-rose-700 border-rose-200' : 'bg-white text-slate-600 border-slate-300')}"><span>${warn ? '⚠' : ''}${p}</span><span class="text-[10px] px-1.5 rounded-full ${act ? 'bg-emerald-500 text-white' : 'bg-slate-100 text-slate-500'}">${cnt}</span></button>`;
  }).join('');
}
function togglePref(p) { selectedPrefs.has(p) ? selectedPrefs.delete(p) : selectedPrefs.add(p); renderPrefSelector(); executeSearch(false); }
function selectAllPrefs(all) { selectedPrefs = all ? new Set(TEPCO_PREFS) : new Set(); renderPrefSelector(); executeSearch(false); }
function selectFocusPrefs() { selectedPrefs = new Set(['茨城県', '栃木県', '群馬県', '埼玉県']); renderPrefSelector(); executeSearch(false); }

function applyPreset(mode) {
  selectAllPrefs(true);
  document.getElementById('q-reverse-gem').checked = false;
  document.getElementById('q-sleeping-only').checked = false;
  const hzEl = document.getElementById('q-exclude-direct-hazard');
  if (hzEl) hzEl.checked = (mode !== 'all');
  const n1El = document.getElementById('q-exclude-n1-le2');
  if (n1El) n1El.checked = false;
  const sibChkEl = document.getElementById('q-exclude-sibling-concern');
  if (sibChkEl) sibChkEl.checked = false;
  document.getElementById('q-urbanplan').value = 'all';
  document.getElementById('q-zoning').value = 'all';
  document.getElementById('q-m2status').value = 'all';
  document.getElementById('q-coordacc').value = 'exact_only';
  document.getElementById('q-bank').value = 'any';
  document.getElementById('q-seismic').value = 'all';
  document.getElementById('q-sibling').value = 'any';
  document.getElementById('q-sort').value = 'active_bn';
  document.getElementById('q-keyword').value = '';
  if (mode === 's_rank') { setScoreMode('total'); document.getElementById('q-coordacc').value = 'exact_only'; setMinScore(80); }
  else if (mode === 'non_line') { setScoreMode('total'); document.getElementById('q-urbanplan').value = 'non_line'; document.getElementById('q-coordacc').value = 'exact_only'; setMinScore(60); }
  else if (mode === 'ind_zone') { setScoreMode('total'); document.getElementById('q-zoning').value = 'ind_or_nearby'; document.getElementById('q-coordacc').value = 'exact_only'; setMinScore(60); }
  else if (mode === 's_unlocated') { setScoreMode('grid'); document.getElementById('q-coordacc').value = 'unverified_only'; setMinScore(80); }
  else if (mode === 'reverse_gem') { document.getElementById('q-reverse-gem').checked = true; document.getElementById('q-m2status').value = 'measured'; setMinScore(60); }
  else if (mode === 'sleeping') { document.getElementById('q-sleeping-only').checked = true; document.getElementById('q-coordacc').value = 'exact_only'; setMinScore(60); }
  else if (mode === 'kitakanto') { selectedPrefs = new Set(['茨城県', '栃木県', '群馬県', '埼玉県']); renderPrefSelector(); setMinScore(65); }
  else {
    selectedTokyoBands = new Set(['0_50', '50_80', '80_100', 'over_100']);
    renderTokyoDistControls(); renderTokyoRings();
    document.getElementById('q-coordacc').value = 'all'; setMinScore(0);
  }
}

function getQuery() {
  const hzEl = document.getElementById('q-exclude-direct-hazard');
  const n1El = document.getElementById('q-exclude-n1-le2');
  const sibChkEl = document.getElementById('q-exclude-sibling-concern');
  return {
    prefs: new Set(selectedPrefs), tokyoBands: new Set(selectedTokyoBands),
    minScore: Math.max(0, parseInt(document.getElementById('q-min-score')?.value || '0', 10) || 0),
    excludeDirectHazard: hzEl ? Boolean(hzEl.checked) : true,
    excludeN1Le2: n1El ? Boolean(n1El.checked) : false,
    excludeSiblingConcern: sibChkEl ? Boolean(sibChkEl.checked) : false,
    reverseGem: Boolean(document.getElementById('q-reverse-gem')?.checked),
    sleepingOnly: Boolean(document.getElementById('q-sleeping-only')?.checked),
    urbanPlan: document.getElementById('q-urbanplan')?.value || 'all',
    zoning: document.getElementById('q-zoning')?.value || 'all',
    m2Status: document.getElementById('q-m2status')?.value || 'all',
    coordAcc: document.getElementById('q-coordacc')?.value || 'exact_only',
    bank: document.getElementById('q-bank')?.value || 'any',
    seismic: document.getElementById('q-seismic')?.value || 'all',
    sibling: document.getElementById('q-sibling')?.value || 'any',
    sort: document.getElementById('q-sort')?.value || 'active_bn',
    keyword: (document.getElementById('q-keyword')?.value || '').trim().toLowerCase()
  };
}

function passesFilters(s, q) {
  if (!q.prefs.has(s.pref)) return false;
  if (q.excludeDirectHazard && s.hazard?.directHazard) return false;
  if (q.excludeN1Le2) {
    const n1i = getN1MarginInfo(s);
    if (n1i.isZero || n1i.val === null || n1i.val <= 2.0) return false;
  }
  if (q.tokyoBands.size < 4) {
    if (s.coordAccuracy === 'unlocated' || !q.tokyoBands.has(getTokyoBandKey(getTokyoDistKm(s)))) return false;
  }
  if (getActiveBN(s) < q.minScore) return false;
  if (q.reverseGem && !(Number(s.genAvailable ?? 999) <= 3.0 && Number(s.estForwardMarginMW ?? 0) >= 10.0)) return false;
  if (q.sleepingOnly && !(s.infraMetrics && s.infraMetrics.sleepingCapacitySignal)) return false;
  const uCat = s.urbanPlan?.category || null;
  if (q.urbanPlan === 'exclude_control' && uCat === 'control_area') return false;
  if (q.urbanPlan === 'non_line' && uCat !== 'non_line') return false;
  if (q.urbanPlan === 'non_line_outside' && uCat !== 'non_line' && uCat !== 'outside_area') return false;
  if (q.urbanPlan === 'urbanization_area' && uCat !== 'urbanization_area') return false;
  if (q.urbanPlan === 'control_area' && uCat !== 'control_area') return false;
  if (q.urbanPlan === 'outside_area' && uCat !== 'outside_area') return false;
  const zn = s.urbanPlan?.zoning || {}, zGrp = zn.group || null;
  if (q.zoning === 'ind_or_nearby' && !(zGrp === 'ind' || zn.hasIndustrialNearby)) return false;
  if (q.zoning === 'ind' && zGrp !== 'ind') return false;
  if (q.zoning === 'ind_white' && zGrp !== 'ind' && zGrp !== 'white') return false;
  if (q.zoning === 'exclude_res' && (zGrp === 'res' || zGrp === 'low_res')) return false;
  if (q.zoning === 'white' && zGrp !== 'white') return false;
  if (q.zoning === 'res_all' && zGrp !== 'res' && zGrp !== 'low_res') return false;
  if (q.m2Status === 'measured' && s.m2Status !== 'measured') return false;
  if (q.m2Status === 'measured_upper' && s.m2Status === 'unmeasured') return false;
  if (q.coordAcc === 'exact_only' && !s.infraEvaluated) return false;
  if (q.coordAcc === 'unverified_only' && s.infraEvaluated) return false;
  if (q.bank === '2plus' && (Number(s.bankCount) || 1) < 2) return false;
  if (q.bank === '3plus' && (Number(s.bankCount) || 1) < 3) return false;
  if (q.seismic === 'exclude_high' && s.seismicRisk === 'high_risk') return false;
  if (q.seismic === 'inland_safe' && (s.seismicRisk === 'high_risk' || s.seismicRisk === 'caution')) return false;
  const sib = Number(s.upperSiblingCount || 1);
  if (q.excludeSiblingConcern && getSiblingConcernInfo(s).hasConcern) return false;
  if (q.sibling === 'le4' && sib > 4) return false;
  if (q.sibling === 'eq1' && sib !== 1) return false;
  if (q.keyword) {
    const spStr = Array.isArray(s.servedPrefs) ? s.servedPrefs.join(' ') : '';
    const upStr = `${s.urbanPlan?.label || ''} ${s.urbanPlan?.zoneName || ''} ${zn.name || ''} ${(zn.nearbyIndustrialNames || []).join(' ')}`;
    const hzStr = (s.hazard?.directReasons || []).join(' ');
    const hay = `${s.name} ${s.pref} ${spStr} ${s.nearestCity || ''} ${upStr} ${hzStr} ${s.upperEquipDisplay || ''} ${s.upperEquip || ''} ${s.matchedFlowCol || ''} ${s.bottleneckReason || ''} ${s.officialMemo || ''}`.toLowerCase();
    if (!hay.includes(q.keyword)) return false;
  }
  return true;
}

function initMap() {
  if (mapInstance || typeof L === 'undefined') return;
  const gPale = L.tileLayer('https://cyberjapandata.gsi.go.jp/xyz/pale/{z}/{x}/{y}.png', { attribution: '地理院(淡色)', maxNativeZoom: 18, maxZoom: 19 });
  const gStd = L.tileLayer('https://cyberjapandata.gsi.go.jp/xyz/std/{z}/{x}/{y}.png', { attribution: '地理院(標準)', maxNativeZoom: 18, maxZoom: 19 });
  const gPho = L.tileLayer('https://cyberjapandata.gsi.go.jp/xyz/seamlessphoto/{z}/{x}/{y}.jpg', { attribution: '地理院 航空写真', maxNativeZoom: 18, maxZoom: 19 });
  const esriSat = L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}', { attribution: 'Esri World Imagery (撮影時期は地点別･参考画像)', maxNativeZoom: 18, maxZoom: 19 });
  baseLayers = { pale: gPale, std: gStd, photo: gPho, esri: esriSat };

  const hazOpts = { opacity: 0.72, maxNativeZoom: 17, maxZoom: 19, errorTileUrl: TRANSPARENT_TILE, attribution: 'ハザードマップポータルサイト' };
  const hFlood = L.tileLayer('https://disaportaldata.gsi.go.jp/raster/01_flood_l2_shinsuishin_data/{z}/{x}/{y}.png', hazOpts);
  const hLandslide = L.layerGroup([
    L.tileLayer('https://disaportaldata.gsi.go.jp/raster/05_dosekiryukeikaikuiki/{z}/{x}/{y}.png', hazOpts),
    L.tileLayer('https://disaportaldata.gsi.go.jp/raster/05_kyukeishakeikaikuiki/{z}/{x}/{y}.png', hazOpts),
    L.tileLayer('https://disaportaldata.gsi.go.jp/raster/05_jisuberikeikaikuiki/{z}/{x}/{y}.png', hazOpts)
  ]);
  const hTsunami = L.tileLayer('https://disaportaldata.gsi.go.jp/raster/04_tsunami_newlegend_data/{z}/{x}/{y}.png', hazOpts);
  hazardLayers = { flood: hFlood, landslide: hLandslide, tsunami: hTsunami };

  mapInstance = L.map('map', { center: [36.05, 139.75], zoom: 8, layers: [gPale], maxZoom: 19 });
  mapInstance.createPane('excludePane');
  const ep = mapInstance.getPane('excludePane');
  ep.style.zIndex = 380;
  ep.style.pointerEvents = 'none';
  mapInstance.createPane('kozuPane');
  const kp = mapInstance.getPane('kozuPane');
  kp.style.zIndex = 430;
  kp.style.pointerEvents = 'none';

  const overlayControlMap = { '🌊 洪水浸水想定(L2)': hFlood, '⛰ 土砂災害警戒区域': hLandslide, '🌊 津波浸水想定': hTsunami };
  if (typeof protomapsL !== 'undefined' && typeof protomapsL.leafletLayer === 'function') {
    try {
      const labelRules = [];
      if (typeof protomapsL.CenteredTextSymbolizer === 'function') {
        labelRules.push({
          dataLayer: 'fude',
          minzoom: 16,
          symbolizer: new protomapsL.CenteredTextSymbolizer({
            labelProps: ['地番'],
            fill: '#991b1b',
            stroke: '#ffffff',
            width: 2.5,
            font: '700 10px sans-serif'
          })
        });
      }
      kozuLayer = protomapsL.leafletLayer({
        url: AMX_KOZU_PMTILES_URL,
        pane: 'kozuPane',
        maxDataZoom: 16,
        minZoom: 14,
        maxZoom: 19,
        attribution: '法務省登記所備付地図データ(AMX Project / NARO)',
        paintRules: [{
          dataLayer: 'fude',
          minzoom: 14,
          symbolizer: new protomapsL.PolygonSymbolizer({
            fill: 'rgba(220, 38, 38, 0.04)',
            stroke: '#dc2626',
            width: (z) => (z >= 16 ? 1.45 : (z >= 15 ? 1.05 : 0.7))
          })
        }],
        labelRules
      });
      overlayControlMap['📜 公図(筆界･地番)'] = kozuLayer;
    } catch (e) {
      console.warn('Kozu PMTiles init failed:', e);
    }
  }

  L.control.layers(
    { '地理院 淡色': gPale, '地理院 標準': gStd, '🛰 地理院 航空写真': gPho, '🛰 ESRI衛星(参考)': esriSat },
    overlayControlMap,
    { position: 'topright' }
  ).addTo(mapInstance);
  tokyoRingLayer = L.layerGroup().addTo(mapInstance);
  urbanPolyLayer = L.layerGroup().addTo(mapInstance);
  zoningPolyLayer = L.layerGroup().addTo(mapInstance);
  excludeMapLayer = L.layerGroup().addTo(mapInstance);
  landZonesLayer = L.layerGroup().addTo(mapInstance);
  overlayLayer = L.layerGroup().addTo(mapInstance);
  clusterLayer = (typeof L.markerClusterGroup === 'function') ? L.markerClusterGroup({ maxClusterRadius: 40 }) : L.layerGroup();
  clusterLayer.addTo(mapInstance);
  landPinsLayer = L.layerGroup().addTo(mapInstance);
  mapInstance.on('baselayerchange', syncPhotoBtn);
  mapInstance.on('overlayadd overlayremove', () => { syncHazardBtns(); syncKozuBtn(); });
  renderTokyoRings();
  syncHazardBtns();
  syncKozuBtn();
  syncZoneBtns();
  initMapPenLayer();
}

function toggleKozuLayer() {
  initMap();
  if (!mapInstance) return;
  if (!kozuLayer) return showToast('公図レイヤーの読込ライブラリが利用できません', true);
  if (mapInstance.hasLayer(kozuLayer)) {
    mapInstance.removeLayer(kozuLayer);
  } else {
    mapInstance.addLayer(kozuLayer);
    if (mapInstance.getZoom() < 14) showToast('📜 公図ON：ズーム14以上で赤色の筆界線、16以上で地番が表示されます');
  }
  syncKozuBtn();
}

function syncKozuBtn() {
  if (!mapInstance) return;
  const b = document.getElementById('btn-toggle-kozu');
  const on = Boolean(kozuLayer && mapInstance.hasLayer(kozuLayer));
  if (b) {
    b.textContent = on ? '📜 公図(筆界): ON' : '📜 公図(筆界): OFF';
    b.className = on
      ? 'text-[11px] px-2.5 py-1 rounded bg-red-600 hover:bg-red-500 border border-red-400 font-bold text-white'
      : 'text-[11px] px-2.5 py-1 rounded bg-slate-800 hover:bg-slate-700 border border-slate-600 font-bold text-slate-300';
  }
  const leg = document.getElementById('kozu-legend-row');
  if (leg) leg.classList.toggle('hidden', !on);
}

function toggleLandZonesOverlay() {
  showLandZones = !showLandZones;
  syncZoneBtns();
  renderLandZonesForSelected();
}

function toggleZoneFillMode() {
  zoneOutlineOnly = !zoneOutlineOnly;
  syncZoneBtns();
  renderLandZonesForSelected();
}

function toggleExcludeMapOverlay() {
  showExcludeMap = !showExcludeMap;
  syncZoneBtns();
  renderLandZonesForSelected();
}

function toggleZoneFilter(kind) {
  if (kind === 'non_agri_only') {
    zoneShowNonAgri = true; zoneShowWhiteFarm = false; zoneShowAochiEdge = false;
  } else if (kind === 'all') {
    zoneShowNonAgri = true; zoneShowWhiteFarm = true; zoneShowAochiEdge = true;
  } else if (kind === 'non_agri') {
    zoneShowNonAgri = !zoneShowNonAgri;
  } else if (kind === 'white_farm') {
    zoneShowWhiteFarm = !zoneShowWhiteFarm;
  } else if (kind === 'aochi_edge') {
    zoneShowAochiEdge = !zoneShowAochiEdge;
  } else if (kind === 'std_road') {
    zoneStdRoadOnly = !zoneStdRoadOnly;
  } else if (kind === 'ai_noise') {
    zoneHideAiNoise = !zoneHideAiNoise;
  }
  renderLandZonesForSelected();
}

function syncZoneBtns() {
  const b = document.getElementById('btn-toggle-zones');
  if (b) {
    b.textContent = showLandZones ? '🟩 建設可能ゾーン: ON' : '🟩 建設可能ゾーン: OFF';
    b.className = showLandZones
      ? 'text-[11px] px-2.5 py-1 rounded bg-lime-600 hover:bg-lime-500 border border-lime-400 font-bold text-white'
      : 'text-[11px] px-2.5 py-1 rounded bg-slate-800 hover:bg-slate-700 border border-slate-600 font-bold text-slate-300';
  }
  const bo = document.getElementById('btn-zone-outline');
  if (bo) {
    bo.textContent = zoneOutlineOnly ? '🔲 ゾーン: 枠線のみ' : '🔲 ゾーン: 薄塗り';
    bo.className = zoneOutlineOnly
      ? 'text-[11px] px-2.5 py-1 rounded bg-amber-600 hover:bg-amber-500 border border-amber-400 font-bold text-white'
      : 'text-[11px] px-2.5 py-1 rounded bg-slate-800 hover:bg-slate-700 border border-slate-600 font-bold text-slate-300';
  }
  const be = document.getElementById('btn-toggle-exclude-map');
  if (be) {
    be.textContent = showExcludeMap ? '🔍 除外理由: ON' : '🔍 除外理由: OFF';
    be.className = showExcludeMap
      ? 'text-[11px] px-2.5 py-1 rounded bg-fuchsia-600 hover:bg-fuchsia-500 border border-fuchsia-400 font-bold text-white'
      : 'text-[11px] px-2.5 py-1 rounded bg-slate-800 hover:bg-slate-700 border border-slate-600 font-bold text-slate-300';
  }
  const leg = document.getElementById('zones-legend-row');
  if (leg) leg.classList.toggle('hidden', !showLandZones);
  const eleg = document.getElementById('exclude-legend-row');
  if (eleg) eleg.classList.toggle('hidden', !showExcludeMap);
}

function toggleHazardLayer(kind) {
  initMap();
  if (!mapInstance || !hazardLayers[kind]) return;
  const lyr = hazardLayers[kind];
  if (mapInstance.hasLayer(lyr)) mapInstance.removeLayer(lyr);
  else mapInstance.addLayer(lyr);
  syncHazardBtns();
}

function syncHazardBtns() {
  if (!mapInstance) return;
  const defs = [
    { key: 'flood',     id: 'btn-hazard-flood',     icon: '🌊', name: '洪水', onCls: 'bg-rose-600 hover:bg-rose-500 border-rose-400 text-white' },
    { key: 'landslide', id: 'btn-hazard-landslide', icon: '⛰', name: '土砂', onCls: 'bg-amber-600 hover:bg-amber-500 border-amber-400 text-white' },
    { key: 'tsunami',   id: 'btn-hazard-tsunami',   icon: '🌊', name: '津波', onCls: 'bg-cyan-600 hover:bg-cyan-500 border-cyan-400 text-white' }
  ];
  let anyOn = false;
  defs.forEach(d => {
    const b = document.getElementById(d.id), lyr = hazardLayers[d.key];
    const on = Boolean(lyr && mapInstance.hasLayer(lyr));
    if (on) anyOn = true;
    if (!b) return;
    b.textContent = `${d.icon} ${d.name}: ${on ? 'ON' : 'OFF'}`;
    b.className = on
      ? `text-[11px] px-2.5 py-1 rounded border font-bold ${d.onCls}`
      : 'text-[11px] px-2.5 py-1 rounded bg-slate-800 hover:bg-slate-700 border border-slate-600 font-bold text-slate-300';
  });
  const leg = document.getElementById('hazard-legend-row');
  if (leg) leg.classList.toggle('hidden', !anyOn);
}

function renderTokyoRings() {
  if (!tokyoRingLayer) return;
  tokyoRingLayer.clearLayers();
  if (!showTokyoRings) return;
  const rings = [
    { km: 50,  band: '0_50',   color: '#9333ea', label: '東京50km' },
    { km: 80,  band: '50_80',  color: '#0284c7', label: '東京80km' },
    { km: 100, band: '80_100', color: '#0d9488', label: '東京100km' }
  ];
  const restrict = selectedTokyoBands.size < 4;
  rings.forEach(r => {
    const isActive = !restrict || selectedTokyoBands.has(r.band);
    L.circle([TOKYO_ORIGIN.lat, TOKYO_ORIGIN.lng], {
      radius: r.km * 1000, color: r.color, weight: isActive ? 2.2 : 1.1,
      dashArray: isActive ? '8,6' : '4,8', opacity: isActive ? 0.85 : 0.35, fill: false, interactive: false
    }).addTo(tokyoRingLayer);
    const lblIcon = L.divIcon({
      className: '',
      html: `<div style="display:inline-block;padding:1px 6px;border-radius:9999px;background:rgba(255,255,255,0.9);border:1.5px solid ${r.color};color:${r.color};font-size:10px;font-weight:900;white-space:nowrap;opacity:${isActive ? 1 : 0.45};pointer-events:none;">${r.label}</div>`,
      iconSize: [0, 0], iconAnchor: [28, 8]
    });
    L.marker([TOKYO_ORIGIN.lat + (r.km / 111.0), TOKYO_ORIGIN.lng], { icon: lblIcon, interactive: false, zIndexOffset: 200 }).addTo(tokyoRingLayer);
  });
  const originIcon = L.divIcon({
    className: '',
    html: `<div style="padding:1px 5px;border-radius:6px;background:#0f172a;color:#fff;font-size:9px;font-weight:900;white-space:nowrap;border:1px solid #fff;box-shadow:0 1px 4px rgba(0,0,0,0.4);">🗼東京駅</div>`,
    iconSize: [0, 0], iconAnchor: [22, 8]
  });
  L.marker([TOKYO_ORIGIN.lat, TOKYO_ORIGIN.lng], { icon: originIcon, interactive: false, zIndexOffset: 210 }).addTo(tokyoRingLayer);
}

function toggleTokyoRings() {
  showTokyoRings = !showTokyoRings;
  const b = document.getElementById('btn-toggle-tokyo-rings');
  b.textContent = showTokyoRings ? '⭕ 東京円: ON' : '⭕ 東京円: OFF';
  b.className = showTokyoRings ? 'text-[11px] px-2.5 py-1 rounded bg-sky-700 hover:bg-sky-600 border border-sky-400 font-bold text-white' : 'text-[11px] px-2.5 py-1 rounded bg-slate-800 hover:bg-slate-700 border border-slate-600 font-bold text-slate-300';
  renderTokyoRings();
}

function togglePinColorMode() {
  pinColorMode = (pinColorMode === 'rank') ? 'urban' : 'rank';
  const b = document.getElementById('btn-pin-color-mode');
  b.textContent = pinColorMode === 'urban' ? '🎨 ピン: 都計4色' : '🎨 ピン: ランク';
  b.className = pinColorMode === 'urban' ? 'text-[11px] px-2.5 py-1 rounded bg-emerald-600 border border-emerald-400 text-white font-bold' : 'text-[11px] px-2.5 py-1 rounded bg-slate-800 hover:bg-slate-700 border border-slate-600 font-bold text-white';
  renderMapMarkers();
}

function toggleUrbanPolyOverlay() {
  showUrbanPolygons = !showUrbanPolygons;
  const b = document.getElementById('btn-toggle-urban-poly');
  b.textContent = showUrbanPolygons ? '🗺 都計4分類: ON' : '🗺 都計4分類: OFF';
  b.className = showUrbanPolygons ? 'text-[11px] px-2.5 py-1 rounded bg-emerald-700 hover:bg-emerald-600 border border-emerald-500 font-bold text-white' : 'text-[11px] px-2.5 py-1 rounded bg-slate-800 hover:bg-slate-700 border border-slate-600 font-bold text-slate-300';
  renderOverlayAndLandPins();
}

function toggleZoningPolyOverlay() {
  showZoningPolygons = !showZoningPolygons;
  const b = document.getElementById('btn-toggle-zoning-poly');
  b.textContent = showZoningPolygons ? '🏭 用途地域: ON' : '🏭 用途地域: OFF';
  b.className = showZoningPolygons ? 'text-[11px] px-2.5 py-1 rounded bg-indigo-600 hover:bg-indigo-500 border border-indigo-400 font-bold text-white' : 'text-[11px] px-2.5 py-1 rounded bg-slate-800 hover:bg-slate-700 border border-slate-600 font-bold text-slate-300';
  renderOverlayAndLandPins();
}

function toggleQuickPhoto() {
  initMap();
  if (!mapInstance) return;
  if (mapInstance.hasLayer(baseLayers.photo)) {
    mapInstance.removeLayer(baseLayers.photo); mapInstance.addLayer(baseLayers.esri);
  } else if (mapInstance.hasLayer(baseLayers.esri)) {
    mapInstance.removeLayer(baseLayers.esri); mapInstance.addLayer(baseLayers.pale);
  } else {
    mapInstance.removeLayer(baseLayers.pale); mapInstance.removeLayer(baseLayers.std); mapInstance.addLayer(baseLayers.photo);
  }
  syncPhotoBtn();
}
function syncPhotoBtn() {
  const b = document.getElementById('btn-base-photo');
  if (!b || !mapInstance) return;
  if (mapInstance.hasLayer(baseLayers.esri)) {
    b.textContent = '🛰 ESRI衛星(参考)';
    b.className = 'text-[11px] px-2.5 py-1 rounded bg-teal-600 border border-teal-400 text-white font-bold';
  } else if (mapInstance.hasLayer(baseLayers.photo)) {
    b.textContent = '🛰 地理院写真';
    b.className = 'text-[11px] px-2.5 py-1 rounded bg-blue-600 border border-blue-400 text-white font-bold';
  } else {
    b.textContent = '🛰 航空写真';
    b.className = 'text-[11px] px-2.5 py-1 rounded bg-slate-800 hover:bg-slate-700 border border-slate-600 font-bold text-white';
  }
}

function toggleLandPinsOverlay() {
  showLandPins = !showLandPins;
  const b = document.getElementById('btn-toggle-land');
  b.textContent = showLandPins ? '📍 土地ピン: ON' : '📍 土地ピン: OFF';
  b.className = showLandPins ? 'text-[11px] px-2.5 py-1 rounded bg-rose-600 border border-rose-400 text-white font-bold' : 'text-[11px] px-2.5 py-1 rounded bg-slate-800 hover:bg-slate-700 border border-slate-600 font-bold text-slate-300';
  renderOverlayAndLandPins();
}

function executeSearch(user = false) {
  initMap();
  const q = getQuery();
  if (!q.prefs.size || !q.tokyoBands.size) {
    lastResults = [];
    renderMapMarkers(); renderRankingList(); renderQuickInspectDock();
    document.getElementById('search-summary-status').textContent = !q.tokyoBands.size ? '東京距離圏を1つ以上チェックしてください' : '都県を1つ以上選択してください';
    document.getElementById('map-hit-badge').textContent = '0件';
    return;
  }
  const matched = substations.filter(s => passesFilters(s, q));
  matched.sort((a, b) => {
    if (q.sort === 'tokyo_asc') return ((getTokyoDistKm(a) ?? 9999) - (getTokyoDistKm(b) ?? 9999)) || (getActiveBN(b) - getActiveBN(a));
    if (q.sort === 'margin') return (Number(b.estForwardMarginMW || 0) - Number(a.estForwardMarginMW || 0)) || (getActiveBN(b) - getActiveBN(a));
    if (q.sort === 'sim_min') return (Number(b.sim2mw_min_margin_mw ?? -999) - Number(a.sim2mw_min_margin_mw ?? -999)) || (getActiveBN(b) - getActiveBN(a));
    if (q.sort === 'gen_asc') return (Number(a.genAvailable ?? 999) - Number(b.genAvailable ?? 999)) || (getActiveBN(b) - getActiveBN(a));
    if (scoreMode === 'total') return ((b.infraEvaluated ? 1 : 0) - (a.infraEvaluated ? 1 : 0)) || (getTotalBN(b) - getTotalBN(a)) || (getGridBN(b) - getGridBN(a)) || (Number(b.potentialIndex || 0) - Number(a.potentialIndex || 0));
    return (getGridBN(b) - getGridBN(a)) || (getTotalBN(b) - getTotalBN(a)) || (Number(b.estForwardMarginMW || 0) - Number(a.estForwardMarginMW || 0));
  });
  lastResults = matched;
  if (!matched.some(x => x.id === selectedId)) selectedId = matched[0]?.id || null;
  const verSCnt = matched.filter(x => x.infraEvaluated && getTotalBN(x) >= 80).length;
  const nlCnt = matched.filter(x => x.urbanPlan?.category === 'non_line').length;
  const indCnt = matched.filter(x => x.urbanPlan?.zoning?.hasIndustrialNearby).length;
  const hzExcludedTxt = q.excludeDirectHazard ? '🌊直下ハザード自動除外ON' : '⚠直下ハザード含む';
  const n1ExcludedTxt = q.excludeN1Le2 ? ' ｜ 🚫N-1≤2MW除外ON' : '';
  const bandLbl = q.tokyoBands.size === 4 ? '全域' : TOKYO_BAND_DEFS.filter(d => q.tokyoBands.has(d.key)).map(d => d.label).join('＋');
  document.getElementById('search-summary-status').innerHTML = `全${substations.length}件中 <span class="text-emerald-700 font-extrabold text-sm">${matched.length}件ヒット</span>（${hzExcludedTxt}${n1ExcludedTxt} ｜ 🗼${esc(bandLbl)} ｜ 審査済S:<b>${verSCnt}</b> ｜ 🟩非線引き:<b>${nlCnt}</b> ｜ 🏭工業圏:<b>${indCnt}</b>）`;
  document.getElementById('map-hit-badge').textContent = `${matched.length}件`;
  document.getElementById('ranking-subtitle').textContent = `条件一致 ${matched.length}件中 上位${Math.min(120, matched.length)}件を表示`;
  renderMapMarkers(); renderRankingList(); renderQuickInspectDock();
  if (mapInstance) setTimeout(() => { mapInstance.invalidateSize(); if (user) fitSearchMarkers(); }, 60);
  if (user) showToast(`${matched.length}変電所を抽出しました（🗼${bandLbl} / 審査済S ${verSCnt}件）`);
}

function getSelectedSubstation() { return lastResults.find(x => x.id === selectedId) || substations.find(x => x.id === selectedId) || null; }

function renderMapMarkers() {
  if (!clusterLayer) return;
  clusterLayer.clearLayers();
  lastResults.forEach((it, idx) => {
    const lat = Number(it.lat), lng = Number(it.lng);
    if (isNaN(lat) || isNaN(lng)) return;
    const bn = getActiveBN(it), rk = getRankFromBN(bn), ca = getCoordAccMeta(it.coordAccuracy);
    const ui = getUrbanInfo(it), zi = getZoningInfo(it), hi = getHazardInfo(it), n1i = getN1MarginInfo(it), tkm = getTokyoDistKm(it);
    const isUnvTotal = (scoreMode === 'total' && !it.infraEvaluated);
    const pinBg = hi.directHazard ? '#dc2626' : (pinColorMode === 'urban' ? (ui.hasData ? ui.hex : '#94a3b8') : (isUnvTotal ? '#475569' : rankHex(rk)));
    const icon = L.divIcon({
      className: '',
      html: `<div class="custom-pin ${it.id === selectedId ? 'selected' : ''}" style="width:32px;height:32px;background:${pinBg};border:${ca.exact ? '2px solid #fff' : '2px dashed #fef08a'};"><span style="font-size:9px;">#${idx + 1}</span><span style="font-size:11px;">${bn}</span></div>`,
      iconSize: [32, 32], iconAnchor: [16, 16]
    });
    const im = it.infraMetrics || {};
    const infLine = it.infraEvaluated ? `M3:${getMod(it,'m3')} (光${im.nearestFiberBackboneKm ?? '-'}km) / M4:${getMod(it,'m4')} (生活道${im.resRoad1kmKm ?? '-'}km/工業${im.industrialAreaHa}ha)` : '⚠ M3/M4未審査（座標確定待ち）';
    const urbanLine = `都計: <b>${ui.icon}${esc(ui.short)}</b> / 用途: <b>${zi.icon}${esc(zi.short)}</b>${zi.hasIndustrialNearby && zi.group !== 'ind' ? ' (周辺工業あり)' : ''}`;
    const hazLine = `ハザード: <b>${esc(hi.shortLabel)}</b>`;
    L.marker([lat, lng], { icon })
      .bindTooltip(`<b>#${idx + 1} ${esc(it.name)}</b> (${esc(it.pref)} / 🗼東京${tkm ?? '-'}km)<br><b>${it.infraEvaluated ? `総合:${getTotalBN(it)} (${getRankFromBN(getTotalBN(it))})` : `未審査(系統:${getGridBN(it)})`}</b> | ${hazLine}<br>${urbanLine}<br>M1:${getMod(it,'m1') ?? '-'} / M2:${getMod(it,'m2') ?? '-'} ｜ 厳格空き:${it.estForwardMarginMW}MW / 発電空:${it.genAvailable}MW${n1i.tooltipHtml}<br>${infLine}`, { direction: 'top', offset: [0, -14] })
      .on('click', (e) => { if (e && e.originalEvent) L.DomEvent.stopPropagation(e); handleSubstationClick(it.id, true); })
      .on('dblclick', (e) => { if (e && e.originalEvent) L.DomEvent.stopPropagation(e); clearTimeout(__pendingFocusZoomTimer); openDiagnose(it.id); })
      .addTo(clusterLayer);
  });
  renderOverlayAndLandPins();
}

function renderOverlayAndLandPins() {
  if (overlayLayer) overlayLayer.clearLayers();
  if (urbanPolyLayer) urbanPolyLayer.clearLayers();
  if (zoningPolyLayer) zoningPolyLayer.clearLayers();
  if (landPinsLayer) landPinsLayer.clearLayers();
  const s = getSelectedSubstation();
  if (!s || !mapInstance || isNaN(Number(s.lat))) {
    if (landZonesLayer) landZonesLayer.clearLayers();
    if (excludeMapLayer) excludeMapLayer.clearLayers();
    renderZoneInspectDock(null);
    return;
  }
  const placedLabels = [];

  if (showUrbanPolygons && urbanPolyLayer) {
    const ui = getUrbanInfo(s);
    const order = { outside_area: 0, non_line: 1, control_area: 2, urbanization_area: 3 };
    [...ui.polygons].sort((a, b) => (order[a.category] || 0) - (order[b.category] || 0)).forEach(p => {
      const shape = Array.isArray(p.rings) && p.rings.length ? p.rings : (Array.isArray(p.coords) && p.coords.length >= 3 ? p.coords : null);
      if (!shape) return;
      const cat = p.category || ui.category, meta = URBAN_PLAN_META[cat] || ui, col = p.color || meta.hex || '#10b981';
      const fillOp = showZoningPolygons ? 0.14 : 0.28;
      const style = cat === 'control_area'
        ? { color: '#dc2626', weight: 2.2, dashArray: '6,4', opacity: 0.95, fillColor: '#ef4444', fillOpacity: fillOp }
        : (cat === 'urbanization_area' ? { color: '#1d4ed8', weight: 2.4, opacity: 0.98, fillColor: '#2563eb', fillOpacity: fillOp + 0.04 } : { color: '#047857', weight: 2.2, opacity: 0.95, fillColor: '#10b981', fillOpacity: fillOp });
      L.polygon(shape, style).bindTooltip(`<b>${meta.icon || ''} ${esc(p.label || meta.label)}</b>${ui.zoneName ? `<br>${esc(ui.zoneName)}` : ''}`, { sticky: true }).addTo(urbanPolyLayer);
      if (Array.isArray(p.labelPos) && p.labelPos.length === 2) {
        const [la, ln] = p.labelPos;
        if (!placedLabels.some(pl => Math.hypot(pl.la - la, pl.ln - ln) < 0.0042)) {
          placedLabels.push({ la, ln });
          const lblIcon = L.divIcon({ className: '', html: `<div style="display:inline-flex;align-items:center;gap:2px;padding:1.5px 6px;border-radius:9999px;background:rgba(255,255,255,0.92);border:1.5px solid ${col};color:${col};font-size:10px;font-weight:900;white-space:nowrap;box-shadow:0 1px 4px rgba(15,23,42,0.28);pointer-events:none;">${meta.icon || ''}${esc(p.label || meta.label || '')}</div>`, iconSize: [0, 0], iconAnchor: [36, 10] });
          L.marker([la, ln], { icon: lblIcon, interactive: false, zIndexOffset: 290 }).addTo(urbanPolyLayer);
        }
      }
    });
  }

  if (showZoningPolygons && zoningPolyLayer) {
    const zi = getZoningInfo(s);
    const zOrder = { low_res: 1, res: 2, comm: 3, ind: 4 };
    [...zi.polygons].sort((a, b) => (zOrder[a.group] || 0) - (zOrder[b.group] || 0)).forEach(p => {
      const shape = Array.isArray(p.rings) && p.rings.length ? p.rings : null;
      if (!shape) return;
      const grp = p.group || zi.group, meta = ZONING_GROUP_META[grp] || zi, col = p.color || meta.hex || '#4f46e5';
      const style = grp === 'ind' ? { color: '#3730a3', weight: 2.6, opacity: 1.0, fillColor: '#4f46e5', fillOpacity: 0.36 }
        : (grp === 'comm' ? { color: '#b45309', weight: 2.0, opacity: 0.95, fillColor: '#f59e0b', fillOpacity: 0.28 }
        : (grp === 'low_res' ? { color: '#881337', weight: 2.0, dashArray: '3,3', opacity: 0.95, fillColor: '#9f1239', fillOpacity: 0.30 } : { color: '#be185d', weight: 1.8, opacity: 0.9, fillColor: '#ec4899', fillOpacity: 0.24 }));
      L.polygon(shape, style).bindTooltip(`<b>${meta.icon || ''} 用途地域：${esc(p.name || meta.label)}</b><br><span style="font-size:11px;">${esc(meta.suitability || '')}</span>`, { sticky: true }).addTo(zoningPolyLayer);
      if (Array.isArray(p.labelPos) && p.labelPos.length === 2) {
        const [la, ln] = p.labelPos;
        if (!placedLabels.some(pl => Math.hypot(pl.la - la, pl.ln - ln) < 0.0038)) {
          placedLabels.push({ la, ln });
          const lblIcon = L.divIcon({ className: '', html: `<div style="display:inline-flex;align-items:center;gap:2px;padding:1.5px 6px;border-radius:6px;background:${col};color:#fff;border:1.5px solid #fff;font-size:10px;font-weight:900;white-space:nowrap;box-shadow:0 2px 5px rgba(15,23,42,0.38);pointer-events:none;">${meta.icon || ''}${esc(p.shortName || p.name || meta.short || '')}</div>`, iconSize: [0, 0], iconAnchor: [30, 10] });
          L.marker([la, ln], { icon: lblIcon, interactive: false, zIndexOffset: 320 }).addTo(zoningPolyLayer);
        }
      }
    });
  }

  L.circle([Number(s.lat), Number(s.lng)], { radius: 1000, color: '#0ea5e9', weight: 1.8, dashArray: '5,5', fill: false, interactive: false }).addTo(overlayLayer);
  L.circle([Number(s.lat), Number(s.lng)], { radius: 1500, color: '#0f172a', weight: 1.4, dashArray: '6,6', fill: false, interactive: false }).addTo(overlayLayer);

  if (showLandPins) {
    getCandidatesForSub(s).forEach((c, idx) => {
      const icon = L.divIcon({ className: '', html: `<div class="land-pin" style="width:26px;height:26px;"><span style="font-size:10px;">${idx + 1}</span></div>`, iconSize: [26, 26], iconAnchor: [13, 13] });
      const rm = c.routeMetrics || {};
      L.marker([c.lat, c.lng], { icon, zIndexOffset: 600 }).bindTooltip(`<b>📍補助土地#${idx + 1}</b> ${esc(c.title)}<br>実道路:${rm.roadDistM ?? '-'}m / M6:${c.modules?.m6 ?? '-'} / 最終BN:${c.finalBottleneckIndex ?? '-'}`, { direction: 'top' }).addTo(landPinsLayer);
    });
  }

  renderLandZonesForSelected();
}

/* ==================== Phase 3-B ゾーン1クリック◯✕評価DB ==================== */
function makeZoneFbKey(subId, zoneId) { return `${subId}::${zoneId}`; }
function zoneHaversineM(lat1, lng1, lat2, lng2) {
  const R = 6371000;
  const p1 = lat1 * Math.PI / 180, p2 = lat2 * Math.PI / 180;
  const dp = (lat2 - lat1) * Math.PI / 180, dl = (lng2 - lng1) * Math.PI / 180;
  return 2 * R * Math.asin(Math.sqrt(Math.sin(dp / 2) ** 2 + Math.cos(p1) * Math.cos(p2) * Math.sin(dl / 2) ** 2));
}
function findZoneFeedbackForProps(subId, p) {
  if (!p) return null;
  const direct = zoneFeedbackMap[makeZoneFbKey(subId, p.zoneId)];
  if (direct) {
    const rLat = direct.centerLat ?? direct.snapshot?.centerLat;
    const rLng = direct.centerLng ?? direct.snapshot?.centerLng;
    if (rLat == null || rLng == null || p.centerLat == null || p.centerLng == null) return direct;
    if (zoneHaversineM(Number(p.centerLat), Number(p.centerLng), Number(rLat), Number(rLng)) <= 45) return direct;
  }
  if (p.centerLat == null || p.centerLng == null) return null;
  let best = null, bestD = 38;
  for (const r of Object.values(zoneFeedbackMap)) {
    if (!r || r.subId !== subId || r.source === 'owner_map_pin') continue;
    const rLat = r.centerLat ?? r.snapshot?.centerLat;
    const rLng = r.centerLng ?? r.snapshot?.centerLng;
    if (rLat == null || rLng == null) continue;
    const d = zoneHaversineM(Number(p.centerLat), Number(p.centerLng), Number(rLat), Number(rLng));
    if (d <= bestD) { bestD = d; best = r; }
  }
  return best;
}
function getZoneOwnerLabelMeta(key) { return ZONE_OWNER_LABELS.find(x => x.key === key) || null; }

function loadZoneFeedbackDB() {
  try {
    const raw = localStorage.getItem(ZONE_FB_STORAGE_KEY);
    const parsed = raw ? JSON.parse(raw) : {};
    zoneFeedbackMap = (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) ? parsed : {};
  } catch {
    zoneFeedbackMap = {};
  }
}

async function mergeRepoZoneFeedbackJson() {
  try {
    const res = await fetch(`./data/zone_feedback.json?t=${Date.now()}`, { cache: 'no-store' });
    if (!res.ok) return;
    const json = await res.json();
    const arr = Array.isArray(json) ? json : (json.records || []);
    arr.forEach(r => {
      if (!r || !r.zoneKey || !r.ownerLabel) return;
      if (!zoneFeedbackMap[r.zoneKey]) zoneFeedbackMap[r.zoneKey] = r;
    });
  } catch {}
}

function saveZoneFeedbackDB() {
  try { localStorage.setItem(ZONE_FB_STORAGE_KEY, JSON.stringify(zoneFeedbackMap)); } catch (e) { showToast('ゾーン評価の保存エラー: ' + e.message, true); }
}

function setZoneOwnerFeedback(subId, zoneId, ownerLabelKey) {
  const gj = landZonesCache[subId];
  const ft = gj ? (gj.features || []).find(f => f.properties?.featureType === 'land_zone' && f.properties?.zoneId === zoneId) : null;
  const p = ft?.properties;
  if (!p) return;
  const zkey = makeZoneFbKey(subId, zoneId);
  const memoVal = (document.getElementById('zone-fb-memo')?.value || '').trim();
  const prev = zoneFeedbackMap[zkey];
  zoneFeedbackMap[zkey] = {
    zoneKey: zkey,
    subId,
    subName: p.subName || '',
    pref: p.pref || '',
    zoneId,
    rank: p.rank,
    ownerLabel: ownerLabelKey,
    memo: memoVal || (prev?.memo || ''),
    centerLat: p.centerLat,
    centerLng: p.centerLng,
    snapshot: {
      subId, areaM2: p.areaM2, maxInscribedDiamM: p.maxInscribedDiamM, rectRatio: p.rectRatio,
      routeDistM: p.routeDistM, roadAccess: p.roadAccess, footprintRoadDistM: p.footprintRoadDistM,
      slopeMedianDeg: p.slopeMedianDeg, elevDiffM: p.elevDiffM, bldgCount50m: p.bldgCount50m,
      nearestLargeBldgDistM: p.nearestLargeBldgDistM ?? null, largeBldgPavedFlag: Boolean(p.largeBldgPavedFlag),
      winterNdviMedian: p.winterNdviMedian, forestOsmPct: p.forestOsmPct, farmOsmPct: p.farmOsmPct,
      solarAdjacent: Boolean(p.solarAdjacent), agriClass: p.agriClass, gisScore: p.gisScore ?? p.score, score: p.score,
      visionLabel: p.visionAI?.label || 'AI_UNKNOWN', visionConfidence: p.visionAI?.confidence ?? null,
      visionAI: p.visionAI || null
    },
    updatedAt: new Date().toISOString()
  };
  saveZoneFeedbackDB();
  const meta = getZoneOwnerLabelMeta(ownerLabelKey);
  showToast(`候補 #${p.rank} を「${meta ? meta.label : ownerLabelKey}」として保存しました（累計 ${Object.keys(zoneFeedbackMap).length}件）`);
  renderLandZonesForSelected();
}

function saveZoneFeedbackMemoOnly(subId, zoneId) {
  const zkey = makeZoneFbKey(subId, zoneId);
  const memoVal = (document.getElementById('zone-fb-memo')?.value || '').trim();
  if (!zoneFeedbackMap[zkey]) return showToast('先に上の◯✕評価ボタンを1つ押してください', true);
  zoneFeedbackMap[zkey].memo = memoVal;
  zoneFeedbackMap[zkey].updatedAt = new Date().toISOString();
  saveZoneFeedbackDB();
  showToast('評価メモを更新しました');
}

function clearZoneOwnerFeedback(subId, zoneId) {
  const zkey = makeZoneFbKey(subId, zoneId);
  if (!zoneFeedbackMap[zkey]) return;
  delete zoneFeedbackMap[zkey];
  saveZoneFeedbackDB();
  showToast('この候補の評価をクリアしました');
  renderLandZonesForSelected();
}

function exportZoneFeedbackJSON() {
  const stripMemo = Boolean(document.getElementById('zone-fb-strip-memo')?.checked);
  const recs = Object.values(zoneFeedbackMap).map(r => stripMemo ? { ...r, memo: '' } : r);
  const payload = {
    version: 'v3.0',
    updatedAt: new Date().toISOString(),
    count: recs.length,
    memoStripped: stripMemo,
    records: recs
  };
  const blob = new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = 'zone_feedback.json';
  a.click();
  showToast(`学習用ゾーン評価DB（${recs.length}件${stripMemo ? '・メモ除外済' : ''}）を出力しました`);
}

function importZoneFeedbackJSON(ev) {
  const f = ev.target.files?.[0];
  if (!f) return;
  const rd = new FileReader();
  rd.onload = e => {
    try {
      const parsed = JSON.parse(e.target.result);
      const arr = Array.isArray(parsed) ? parsed : (parsed.records || []);
      if (!Array.isArray(arr)) throw new Error('配列形式ではありません');
      let added = 0;
      arr.forEach(r => {
        if (!r || !r.zoneKey || !r.ownerLabel) return;
        if (!zoneFeedbackMap[r.zoneKey]) added++;
        zoneFeedbackMap[r.zoneKey] = r;
      });
      saveZoneFeedbackDB();
      renderLandZonesForSelected();
      showToast(`ゾーン評価JSONを取込みました（新規${added}件 / 合計${Object.keys(zoneFeedbackMap).length}件）`);
    } catch (err) {
      showToast('ゾーン評価JSON読込エラー: ' + err.message, true);
    }
  };
  rd.readAsText(f, 'utf-8');
  ev.target.value = '';
}

function getZoneVisionInfo(p) {
  const v = (p && typeof p.visionAI === 'object' && p.visionAI) ? p.visionAI : null;
  const lbl = (v && v.label && VISION_LABEL_META[v.label]) ? v.label : 'AI_UNKNOWN';
  const m = VISION_LABEL_META[lbl];
  return {
    hasData: Boolean(v && v.status === 'ok'),
    label: lbl,
    labelJa: v?.labelJa || m.labelJa,
    shortJa: v?.shortJa || m.labelJa,
    badgeCls: m.badgeCls,
    confidence: v?.confidence != null ? Number(v.confidence) : null,
    reason: v?.reason || '未判定（Phase 3 Vision AI未実行）',
    autoExclude: Boolean(v?.autoExclude),
    model: v?.model || ''
  };
}

function getRoadAccessText(ra) {
  if (ra === 'standard') return '公道標準';
  if (ra === 'semi_access') return '🟡準接道(10-25m)';
  return '⚠狭隘路/農道';
}

/* ==================== 建設可能ゾーン (Phase 3 3色クロス＋Vision AI＋◯✕評価) 描画＆検品ドック ==================== */
function getZoneAgriBucket(p) {
  const ac = p?.agriClass || '';
  if (ac === 'non_agri') return 'non_agri';
  if (ac === 'white_farm_hatake' || ac === 'white_farm_ta' || ac === 'white_farm') return 'white_farm';
  if (ac === 'aochi_edge') return 'aochi_edge';
  return 'non_agri'; // Phase 1 互換
}

function getZoneColors(p) {
  if (p?.visionAI?.autoExclude) {
    return { stroke: '#e11d48', fill: '#f43f5e', badgeBg: '#be123c', chipCls: 'border-rose-400 text-rose-900 bg-rose-50' };
  }
  if (p?.tsukubaControlException) {
    return { stroke: '#7c3aed', fill: '#a855f7', badgeBg: '#7c3aed', chipCls: 'border-purple-400 text-purple-950 bg-purple-50' };
  }
  const ac = p?.agriClass || '';
  if (ac === 'non_agri') return { stroke: '#15803d', fill: '#22c55e', badgeBg: '#15803d', chipCls: 'border-emerald-400 text-emerald-950 bg-emerald-50' };
  if (ac === 'white_farm_hatake' || ac === 'white_farm_ta' || ac === 'white_farm') return { stroke: '#a16207', fill: '#eab308', badgeBg: '#ca8a04', chipCls: 'border-yellow-400 text-yellow-950 bg-yellow-50' };
  if (ac === 'aochi_edge') return { stroke: '#c2410c', fill: '#f97316', badgeBg: '#ea580c', chipCls: 'border-orange-400 text-orange-950 bg-orange-50' };
  // Phase 1 互換配色
  const t = p?.tier;
  return t === 'tier1'
    ? { stroke: '#16a34a', fill: '#22c55e', badgeBg: '#16a34a', chipCls: 'border-emerald-400 text-emerald-950 bg-emerald-50' }
    : (t === 'tier2' ? { stroke: '#d97706', fill: '#f59e0b', badgeBg: '#d97706', chipCls: 'border-amber-400 text-amber-950 bg-amber-50' } : { stroke: '#64748b', fill: '#94a3b8', badgeBg: '#64748b', chipCls: 'border-slate-300 text-slate-700 bg-slate-50' });
}

function zonePassesUiFilter(p) {
  if (zoneHideAiNoise && p?.visionAI?.autoExclude) return false;
  const bk = getZoneAgriBucket(p);
  if (bk === 'non_agri' && !zoneShowNonAgri) return false;
  if (bk === 'white_farm' && !zoneShowWhiteFarm) return false;
  if (bk === 'aochi_edge' && !zoneShowAochiEdge) return false;
  if (zoneStdRoadOnly && p.roadAccess !== 'standard') return false;
  return true;
}

async function renderLandZonesForSelected() {
  if (!landZonesLayer) return;
  landZonesLayer.clearLayers();
  if (excludeMapLayer) excludeMapLayer.clearLayers();
  const s = getSelectedSubstation();
  const meta = getZoneMetaForSub(s);
  if (!s || !meta) {
    currentZoneSubId = null; selectedZoneId = null;
    renderZoneInspectDock(null);
    return;
  }
  const subId = s.id;
  if (currentZoneSubId !== subId) {
    currentZoneSubId = subId;
    selectedZoneId = null;
  }
  let gj = landZonesCache[subId];
  if (!gj) {
    try {
      const url = `./${meta.file || `data/land_zones/${subId}.geojson`}?t=${Date.now()}`;
      const res = await fetch(url, { cache: 'no-store' });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      gj = await res.json();
      landZonesCache[subId] = gj;
    } catch (e) {
      console.warn('land_zones fetch failed:', e);
      renderZoneInspectDock(null);
      return;
    }
  }
  if (getSelectedSubstation()?.id !== subId) return;

  // Phase 2.2 除外理由マップオーバーレイ描画
  const exMap = gj.metadata?.excludeMap || meta.excludeMap || null;
  if (showExcludeMap && excludeMapLayer && exMap && exMap.file && Array.isArray(exMap.bounds)) {
    L.imageOverlay(`./${exMap.file}?t=${Date.now()}`, exMap.bounds, {
      opacity: 0.72, pane: 'excludePane', interactive: false
    }).addTo(excludeMapLayer);
  }

  const allZoneFeatures = (gj.features || []).filter(f => f.properties?.featureType === 'land_zone');
  const visibleZones = allZoneFeatures.filter(f => zonePassesUiFilter(f.properties));
  const visibleIds = new Set(visibleZones.map(f => f.properties.zoneId));
  const fpFeatures = (gj.features || []).filter(f => f.properties?.featureType === 'dc_footprint' && visibleIds.has(f.properties?.zoneId));

  if (!selectedZoneId || !visibleIds.has(selectedZoneId)) {
    selectedZoneId = visibleZones[0]?.properties?.zoneId || null;
  }

  if (showLandZones) {
    visibleZones.forEach(ft => {
      const p = ft.properties;
      const isSel = p.zoneId === selectedZoneId;
      const cc = getZoneColors(p);
      const vi = getZoneVisionInfo(p);
      const fb = findZoneFeedbackForProps(subId, p);
      const fbMeta = fb ? getZoneOwnerLabelMeta(fb.ownerLabel) : null;
      const lyr = L.geoJSON(ft, {
        style: {
          color: isSel ? '#0f172a' : cc.stroke,
          weight: isSel ? 3.5 : 2.3,
          dashArray: vi.autoExclude ? '4,4' : null,
          opacity: 1.0,
          fillColor: cc.fill,
          fillOpacity: zoneOutlineOnly ? 0.0 : (isSel ? 0.30 : (vi.autoExclude ? 0.14 : 0.18))
        }
      });
      const agriTxt = p.agriLabel ? `${esc(p.agriLabel)}<br>` : '';
      const ndviTxt = p.winterNdviMedian != null ? ` / 冬期NDVI:${p.winterNdviMedian}` : '';
      const aiTxt = vi.hasData ? `衛星AI: <b>${esc(vi.labelJa)}</b> (${Math.round((vi.confidence ?? 0) * 100)}%)<br>` : '';
      const fbTxt = fbMeta ? `オーナー評価: <b>${esc(fbMeta.label)}</b><br>` : '';
      lyr.bindTooltip(
        `<b>候補#${p.rank} [${p.sizeClass}] ${p.areaM2.toLocaleString()}㎡ (${p.areaTsubo}坪)</b><br>${agriTxt}${aiTxt}${fbTxt}` +
        `実道路: <b>${p.routeDistM}m</b> (${esc(getRoadAccessText(p.roadAccess))}) / 傾斜: ${p.slopeMedianDeg ?? '-'}°${ndviTxt}<br>` +
        `DC配置枠(${p.footprintGrade}): ${esc(p.footprintLabel)} / 周囲50m建物: ${p.bldgCount50m}棟 / 点数: <b>${p.score}</b>`,
        { sticky: true }
      );
      lyr.on('click', () => selectLandZone(p.zoneId, true));
      lyr.addTo(landZonesLayer);

      const badgeTxt = fbMeta ? `#${p.rank}${fbMeta.short.slice(0, 1)}` : (vi.autoExclude ? `×#${p.rank}` : `#${p.rank}`);
      const badgeIcon = L.divIcon({
        className: '',
        html: `<div style="display:inline-flex;align-items:center;justify-content:center;padding:1px 5px;border-radius:6px;background:${isSel ? '#0f172a' : cc.badgeBg};color:#fff;border:1.5px solid #fff;font-size:10px;font-weight:900;box-shadow:0 2px 5px rgba(0,0,0,0.45);cursor:pointer;white-space:nowrap;">${esc(badgeTxt)}</div>`,
        iconSize: [28, 18], iconAnchor: [14, 9]
      });
      L.marker([p.centerLat, p.centerLng], { icon: badgeIcon, zIndexOffset: isSel ? 520 : 460 })
        .on('click', () => selectLandZone(p.zoneId, true))
        .addTo(landZonesLayer);
    });

    fpFeatures.forEach(ft => {
      const p = ft.properties;
      const isSel = p.zoneId === selectedZoneId;
      L.geoJSON(ft, {
        interactive: false,
        style: {
          color: isSel ? '#facc15' : '#0f172a',
          weight: isSel ? 2.6 : 1.6,
          dashArray: '5,4',
          opacity: 0.95,
          fillColor: '#facc15',
          fillOpacity: isSel ? 0.25 : 0.08
        }
      }).addTo(landZonesLayer);
    });
  }

  renderZoneInspectDock(gj);
}

function selectLandZone(zoneId, pan = false) {
  selectedZoneId = zoneId;
  renderLandZonesForSelected();
  const s = getSelectedSubstation();
  const gj = s ? landZonesCache[s.id] : null;
  if (pan && gj && mapInstance) {
    const ft = (gj.features || []).find(f => f.properties?.featureType === 'land_zone' && f.properties?.zoneId === zoneId);
    if (ft) {
      mapInstance.setView([ft.properties.centerLat, ft.properties.centerLng], Math.max(mapInstance.getZoom(), 16));
    }
  }
}

function renderZoneInspectDock(gj) {
  const dock = document.getElementById('zone-inspect-dock');
  if (!dock) return;
  if (!gj || !gj.features) {
    dock.classList.add('hidden');
    dock.innerHTML = '';
    return;
  }
  const meta = gj.metadata || {};
  const subId = meta.subId || currentZoneSubId || '';
  const allZones = gj.features.filter(f => f.properties?.featureType === 'land_zone').map(f => f.properties);
  const visZones = allZones.filter(z => zonePassesUiFilter(z));
  const sel = visZones.find(z => z.zoneId === selectedZoneId) || visZones[0] || null;
  dock.classList.remove('hidden');

  const cntNonAgri = allZones.filter(z => getZoneAgriBucket(z) === 'non_agri' && (!zoneHideAiNoise || !z.visionAI?.autoExclude)).length;
  const cntWhiteFarm = allZones.filter(z => getZoneAgriBucket(z) === 'white_farm' && (!zoneHideAiNoise || !z.visionAI?.autoExclude)).length;
  const cntAochiEdge = allZones.filter(z => getZoneAgriBucket(z) === 'aochi_edge' && (!zoneHideAiNoise || !z.visionAI?.autoExclude)).length;
  const cntAiNoise = allZones.filter(z => z.visionAI?.autoExclude).length;
  const totalFbCnt = Object.keys(zoneFeedbackMap).length;
  const hasExcludeMap = Boolean(meta.excludeMap && meta.excludeMap.file);

  const dc = meta.dataCoverage || {};
  const unkHtml = (dc.unknownFlags || []).length
    ? `<span class="px-2 py-0.5 rounded bg-amber-100 text-amber-900 border border-amber-400 font-bold text-[10px]">⚠ 未確認: ${esc(dc.unknownFlags.join(' / '))}</span>`
    : `<span class="px-2 py-0.5 rounded bg-emerald-100 text-emerald-900 border border-emerald-400 font-bold text-[10px]">✓ 全レイヤー取得済</span>`;

  const fBtn = (act, onCls, txt, arg) => `<button type="button" onclick="toggleZoneFilter('${arg}')" class="px-2 py-1 rounded-lg border text-[11px] font-bold transition ${act ? onCls : 'bg-white text-slate-400 border-slate-200 hover:bg-slate-50'}">${txt}</button>`;
  const filterBarHtml = `
    <div class="flex flex-wrap items-center justify-between gap-2 pb-2 border-b border-slate-200">
      <div class="flex flex-wrap items-center gap-1.5">
        <span class="text-[11px] font-extrabold text-slate-600">ゾーン絞込:</span>
        ${fBtn(zoneHideAiNoise, 'bg-rose-600 text-white border-rose-700 shadow-sm', `🤖 AIノイズ除外: ${zoneHideAiNoise ? 'ON' : 'OFF'} (${cntAiNoise}件)`, 'ai_noise')}
        ${fBtn(zoneShowNonAgri, 'bg-emerald-600 text-white border-emerald-700 shadow-sm', `🟢 非農地(雑種･更地) ${cntNonAgri}件`, 'non_agri')}
        ${fBtn(zoneShowWhiteFarm, 'bg-yellow-500 text-white border-yellow-600 shadow-sm', `🟡 白地農地 ${cntWhiteFarm}件`, 'white_farm')}
        ${fBtn(zoneShowAochiEdge, 'bg-orange-500 text-white border-orange-600 shadow-sm', `🟠 青地際要確認 ${cntAochiEdge}件`, 'aochi_edge')}
        ${fBtn(zoneStdRoadOnly, 'bg-sky-600 text-white border-sky-700 shadow-sm', '🛣 公道標準のみ', 'std_road')}
        ${hasExcludeMap ? `<button type="button" onclick="toggleExcludeMapOverlay()" class="px-2 py-1 rounded-lg border text-[11px] font-bold transition ${showExcludeMap ? 'bg-fuchsia-600 text-white border-fuchsia-700 shadow-sm' : 'bg-white text-fuchsia-800 border-fuchsia-300 hover:bg-fuchsia-50'}">🔍 除外理由マップ: ${showExcludeMap ? 'ON' : 'OFF'}</button>` : ''}
      </div>
      <div class="flex items-center gap-1.5 text-[11px]">
        <button type="button" onclick="toggleZoneFilter('non_agri_only')" class="px-2 py-0.5 rounded bg-emerald-100 hover:bg-emerald-200 text-emerald-900 border border-emerald-400 font-bold">🟢非農地だけ表示</button>
        <button type="button" onclick="toggleZoneFilter('all')" class="px-2 py-0.5 rounded bg-slate-100 hover:bg-slate-200 text-slate-700 border border-slate-300 font-bold">全色表示</button>
      </div>
    </div>`;

  const chipsHtml = visZones.length ? visZones.map(z => {
    const act = sel && z.zoneId === sel.zoneId;
    const cc = getZoneColors(z);
    const bk = getZoneAgriBucket(z);
    const vi = getZoneVisionInfo(z);
    const fb = findZoneFeedbackForProps(subId, z);
    const fbMeta = fb ? getZoneOwnerLabelMeta(fb.ownerLabel) : null;
    const dot = vi.autoExclude ? '🤖×' : (bk === 'non_agri' ? '🟢' : (bk === 'white_farm' ? '🟡' : '🟠'));
    const fbBadge = fbMeta ? ` [${fbMeta.short}]` : '';
    return `<button type="button" onclick="selectLandZone('${esc(z.zoneId)}', true)" class="px-2 py-1 rounded-lg border text-[11px] font-bold transition ${act ? 'bg-navy-900 text-white border-navy-900 shadow' : `${cc.chipCls} hover:opacity-85`}">
      ${dot}#${z.rank} [${z.sizeClass}] ${z.areaM2.toLocaleString()}㎡ (${z.routeDistM}m / ${z.score}点)${esc(fbBadge)}
    </button>`;
  }).join('') : '<div class="text-xs text-slate-500 py-1">選択中の絞込条件に一致する候補ゾーンがありません（上の「AIノイズ除外」や色ボタンで切替できます）。</div>';

  let detailHtml = '';
  if (sel) {
    const vi = getZoneVisionInfo(sel);
    const curFb = findZoneFeedbackForProps(subId, sel);
    const roadCls = sel.roadAccess === 'standard' ? 'bg-sky-100 text-sky-900 border-sky-300' : (sel.roadAccess === 'semi_access' ? 'bg-yellow-100 text-yellow-950 border-yellow-400' : 'bg-amber-100 text-amber-900 border-amber-400');
    const lbTxt = sel.nearestLargeBldgDistM != null ? `${sel.nearestLargeBldgDistM}m${sel.largeBldgPavedFlag ? ' (⚠舗装帯)' : ''}` : '周囲なし';
    const fbBtnsHtml = ZONE_OWNER_LABELS.map(item => {
      const isAct = curFb && curFb.ownerLabel === item.key;
      return `<button type="button" onclick="setZoneOwnerFeedback('${esc(subId)}', '${esc(sel.zoneId)}', '${item.key}')" class="px-2 py-1 rounded-lg border text-[11px] font-extrabold transition ${isAct ? item.onCls + ' shadow-sm ring-2 ring-offset-1 ring-slate-400' : item.offCls}">${esc(item.label)}</button>`;
    }).join('');

    detailHtml = `
    <div class="bg-emerald-50/70 border border-emerald-200 rounded-xl p-3 space-y-2.5">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div class="flex items-center gap-2 flex-wrap">
          <span class="px-2.5 py-0.5 rounded-lg bg-emerald-700 text-white font-black text-xs">候補 #${sel.rank} (${sel.score}点${sel.gisScore != null && sel.gisScore !== sel.score ? ` / GIS:${sel.gisScore}` : ''})</span>
          ${sel.agriLabel ? `<span class="px-2 py-0.5 rounded border font-extrabold text-xs ${getZoneColors(sel).chipCls}">${esc(sel.agriLabel)}</span>` : ''}
          <span class="px-2 py-0.5 rounded border font-extrabold text-xs ${vi.badgeCls}">🤖 ${esc(vi.labelJa)}${vi.confidence != null ? ` (${Math.round(vi.confidence * 100)}%)` : ''}</span>
          <span class="px-2 py-0.5 rounded bg-white border border-emerald-400 text-emerald-900 font-extrabold text-xs">サイズ${sel.sizeClass}：${sel.areaM2.toLocaleString()}㎡（約${sel.areaTsubo.toLocaleString()}坪）</span>
          <span class="px-2 py-0.5 rounded bg-white border border-slate-300 text-slate-800 font-mono font-bold text-xs">最大幅: ${sel.maxInscribedDiamM}m</span>
          <span class="px-2 py-0.5 rounded ${roadCls} border font-bold text-xs">実道路: ${sel.routeDistM}m (${esc(getRoadAccessText(sel.roadAccess))})</span>
        </div>
        <div class="flex items-center gap-1.5 flex-wrap text-xs">
          <button type="button" onclick="openGoogleMapsAt(${sel.centerLat}, ${sel.centerLng})" class="px-2.5 py-1 rounded bg-blue-600 hover:bg-blue-500 text-white font-bold">🗺 Googleマップ衛星</button>
          <button type="button" onclick="openStreetViewAt(${sel.centerLat}, ${sel.centerLng})" class="px-2.5 py-1 rounded bg-sky-600 hover:bg-sky-500 text-white font-bold">🚶 ストリートビュー</button>
          <button type="button" onclick="openChibanMapAt(${sel.centerLat}, ${sel.centerLng})" class="px-2.5 py-1 rounded bg-red-600 hover:bg-red-500 text-white font-bold">📜 全国地番マップ</button>
          <button type="button" onclick="window.open('https://map.maff.go.jp/','_blank','noopener')" class="px-2.5 py-1 rounded bg-amber-600 hover:bg-amber-500 text-white font-bold">🌾 eMAFF農地ナビ</button>
        </div>
      </div>
      <div class="bg-white border border-slate-200 rounded-lg px-3 py-2 text-[11px] flex flex-wrap items-center justify-between gap-2">
        <div class="flex items-center gap-2 flex-wrap">
          <span class="font-extrabold text-navy-900">🛰 衛星画像AI判定 (Phase 3-A):</span>
          <span class="px-2 py-0.5 rounded border font-extrabold ${vi.badgeCls}">${esc(vi.labelJa)}${vi.confidence != null ? ` 確信度${Math.round(vi.confidence * 100)}%` : ''}</span>
          <span class="text-slate-700 font-semibold">${esc(vi.reason)}</span>
        </div>
        <span class="text-[10px] font-mono text-slate-500">大型建物外壁距離: ${esc(lbTxt)}${vi.model ? ` / ${esc(vi.model)}` : ''}</span>
      </div>
      <div class="grid grid-cols-2 sm:grid-cols-4 gap-2 text-[11px]">
        <div class="bg-white border rounded-lg p-2"><div class="text-[10px] text-slate-500 font-bold">想定DC配置枠(破線枠)</div><div class="font-mono font-black text-navy-900">枠${sel.footprintGrade}: ${esc(sel.footprintLabel)}</div><div class="text-[10px] text-slate-500">内包率${sel.footprintCoveragePct}% / 道路際${sel.footprintRoadDistM}m</div></div>
        <div class="bg-white border rounded-lg p-2"><div class="text-[10px] text-slate-500 font-bold">傾斜・高低差 (DEM:${esc(dc.demSource || '-')})</div><div class="font-mono font-black text-navy-900">中央${sel.slopeMedianDeg ?? '-'}° / 90%点${sel.slopeP90Deg ?? '-'}°</div><div class="text-[10px] text-slate-500">枠内高低差: ${sel.elevDiffM ?? '-'}m</div></div>
        <div class="bg-white border rounded-lg p-2"><div class="text-[10px] text-slate-500 font-bold">周囲50m建物 / 冬期NDVI</div><div class="font-mono font-black text-navy-900">${sel.bldgCount50m}棟 / NDVI:${sel.winterNdviMedian ?? '-'}</div><div class="text-[10px] text-slate-500">${esc(sel.crossingLabels?.length ? '⚠ ' + sel.crossingLabels.join('･') : '横断障害(河川/鉄道/高速)なし')}</div></div>
        <div class="bg-white border rounded-lg p-2"><div class="text-[10px] text-slate-500 font-bold">法規・ハザード注記(参考)</div><div class="font-bold text-slate-800 leading-tight">${esc(sel.sizeNote || '')}</div><div class="text-[10px] text-slate-500 leading-tight mt-0.5">${esc(sel.hazardNote || '')}</div></div>
      </div>
      ${(sel.warnings && sel.warnings.length) ? `<div class="flex flex-wrap gap-1 text-[10px]">${sel.warnings.map(w => `<span class="px-2 py-0.5 rounded bg-amber-100 text-amber-950 border border-amber-300 font-bold">⚠ ${esc(w)}</span>`).join('')}</div>` : '<div class="text-[11px] font-bold text-emerald-800">✓ 機械判定上の特段の注意フラグなし（Google衛星・全国地番マップ・自治体図で現況最終確認してください）</div>'}
      <div class="bg-slate-900/5 border border-slate-300 rounded-xl p-2.5 space-y-2">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <div class="flex items-center gap-2 flex-wrap">
            <span class="text-[11px] font-extrabold text-navy-900">🎯 オーナー1クリック評価（Phase 3-B 学習用）</span>
            <span class="text-[10px] font-mono px-2 py-0.5 rounded bg-white border border-slate-300 font-bold text-slate-700">累計評価: ${totalFbCnt}件 ${totalFbCnt >= 50 ? '(ML学習推奨達成!)' : `(ML推奨50件まであと${50 - totalFbCnt}件)`}</span>
          </div>
          <div class="flex items-center gap-1.5 flex-wrap text-[11px]">
            <label class="inline-flex items-center gap-1 text-[10px] font-bold text-slate-700 bg-white px-2 py-0.5 rounded border border-slate-300 cursor-pointer"><input id="zone-fb-strip-memo" type="checkbox" checked class="accent-navy-900" /><span>出力時メモ除外(機密保護)</span></label>
            <button type="button" onclick="exportZoneFeedbackJSON()" class="px-2 py-0.5 rounded bg-indigo-600 hover:bg-indigo-500 text-white font-bold">📤 学習用JSON出力</button>
            <label class="px-2 py-0.5 rounded bg-slate-700 hover:bg-slate-600 text-white font-bold cursor-pointer">📥 取込<input type="file" accept=".json" onchange="importZoneFeedbackJSON(event)" class="hidden" /></label>
            ${curFb ? `<button type="button" onclick="clearZoneOwnerFeedback('${esc(subId)}', '${esc(sel.zoneId)}')" class="px-2 py-0.5 rounded bg-white hover:bg-rose-50 text-rose-700 border border-rose-300 font-bold">評価クリア</button>` : ''}
          </div>
        </div>
        <div class="flex flex-wrap gap-1.5">${fbBtnsHtml}</div>
        <div class="flex items-center gap-1.5">
          <input id="zone-fb-memo" type="text" value="${esc(curFb?.memo || '')}" placeholder="検品メモ（例：北側が工場搬入口、東側に未利用草地あり等 ※出力時に自動除外可）" class="flex-1 px-2.5 py-1 rounded-lg border border-slate-300 bg-white text-xs" />
          <button type="button" onclick="saveZoneFeedbackMemoOnly('${esc(subId)}', '${esc(sel.zoneId)}')" class="px-2.5 py-1 rounded-lg bg-navy-900 hover:bg-slate-700 text-white text-[11px] font-bold shrink-0">メモ保存</button>
        </div>
      </div>
    </div>`;
  }

  const s2Info = dc.sentinel2Date && dc.sentinel2Date !== 'none' ? ` / S2冬期:${dc.sentinel2Date}` : '';
  const fudeInfo = dc.fudeTaCount != null ? ` / 筆(田${dc.fudeTaCount}･畑${dc.fudeHatakeCount})` : '';
  const aiSummaryTxt = cntAiNoise > 0 ? ` ｜ 🤖AIノイズ除外:${cntAiNoise}件` : '';
  dock.innerHTML = `
    <div class="px-4 py-2.5 bg-emerald-900 text-white flex flex-wrap items-center justify-between gap-2">
      <div class="flex items-center gap-2 flex-wrap">
        <span class="text-xs font-extrabold">🟩 引き算GIS＋衛星AI 建設可能ゾーン検品（${esc(meta.phase || 'Phase 3')}）— ${esc(meta.subName || '')}</span>
        <span class="text-[11px] px-2 py-0.5 rounded bg-emerald-700 font-mono font-bold">表示${visZones.length}/${allZones.length}件 (面積削減率${meta.areaReductionPct ?? '-'}%${aiSummaryTxt})</span>
        ${unkHtml}
      </div>
      <div class="text-[10px] text-emerald-200 font-mono">BldA:${dc.bvmapBldACount ?? '-'}棟${fudeInfo}${s2Info} / 更新:${esc(meta.generatedAt || '-')}</div>
    </div>
    <div class="p-3.5 space-y-2.5">
      ${filterBarHtml}
      <div class="flex flex-wrap gap-1.5 max-h-24 overflow-y-auto">${chipsHtml}</div>
      ${detailHtml}
    </div>
  `;
}

function fitSearchMarkers() {
  if (!mapInstance) return;
  const pts = lastResults.filter(s => !isNaN(Number(s.lat))).map(s => [Number(s.lat), Number(s.lng)]);
  if (pts.length === 1) mapInstance.setView(pts[0], 13);
  else if (pts.length > 1) mapInstance.fitBounds(L.latLngBounds(pts).pad(0.15), { maxZoom: 12 });
}

function renderRankingList() {
  const el = document.getElementById('ranking-list');
  if (!lastResults.length) {
    el.innerHTML = `<div class="p-8 text-center text-xs text-slate-500 space-y-2"><div class="font-bold text-slate-700 text-sm">条件を満たす変電所がありません</div><button onclick="applyPreset('all')" class="px-3 py-1.5 rounded bg-emerald-600 text-white font-bold">フィルタをリセット</button></div>`;
    return;
  }
  el.innerHTML = lastResults.slice(0, 120).map((it, idx) => {
    const activeBn = getActiveBN(it), rk = getRankFromBN(activeBn), sel = it.id === selectedId;
    const tBn = getTotalBN(it), gBn = getGridBN(it), isUnvTotal = (scoreMode === 'total' && !it.infraEvaluated);
    const badgeStyle = isUnvTotal ? 'bg-slate-600 text-amber-200 border border-dashed border-amber-300' : rankBadgeCls(rk);
    const m2m = getM2StatusMeta(it.m2Status), cam = getCoordAccMeta(it.coordAccuracy);
    const ui = getUrbanInfo(it), zi = getZoningInfo(it), hi = getHazardInfo(it), sci = getSiblingConcernInfo(it), n1i = getN1MarginInfo(it), tkm = getTokyoDistKm(it), im = it.infraMetrics || {};
    const zm = getZoneMetaForSub(it);
    const isRevGem = Number(it.genAvailable ?? 99) <= 3.0 && Number(it.estForwardMarginMW ?? 0) >= 10.0;
    const demoted = it.infraEvaluated && gBn >= 80 && tBn < 80;
    const multiPref = Array.isArray(it.servedPrefs) && it.servedPrefs.length >= 2;
    const fbCnt = feedbackRecords.filter(r => r.substationId === it.id || (r.pref === it.pref && r.substationName === it.name)).length;
    return `<div onclick="handleSubstationClick('${esc(it.id)}', true)" ondblclick="openDiagnose('${esc(it.id)}')" title="クリックで地図表示 / ダブルクリックで詳細検算を開く" class="rounded-xl p-3 border cursor-pointer transition ${sel ? 'border-navy-900 bg-slate-50 ring-2 ring-navy-900/15' : 'border-slate-200 bg-white hover:border-slate-300'}">
      <div class="flex items-start justify-between gap-2">
        <div class="flex items-start gap-2.5 min-w-0">
          <div class="w-12 h-11 rounded-xl ${badgeStyle} flex flex-col items-center justify-center shrink-0 shadow-sm"><span class="${isUnvTotal ? 'text-[9px]' : 'text-xs'} font-black leading-none">${isUnvTotal ? '未審査' : rk}</span><span class="text-xs font-mono font-bold leading-none mt-0.5">${activeBn}</span></div>
          <div class="min-w-0">
            <div class="flex items-center gap-1.5 flex-wrap">
              <span class="text-[10px] font-bold text-slate-400">#${idx + 1}</span>
              <span class="text-[10px] font-bold px-1.5 py-0.5 rounded bg-navy-900 text-white">${esc(it.pref)}</span>
              <h3 class="text-sm font-bold text-navy-900 truncate">${esc(it.name)}</h3>
              <span class="text-[10px] font-mono font-extrabold px-1.5 py-0.5 rounded border ${getTokyoDistBadgeCls(tkm)}">🗼${tkm != null ? `${tkm}km` : '-'}</span>
              ${hi.hasData ? `<span class="text-[10px] font-extrabold px-1.5 py-0.5 rounded border ${hi.badgeCls}">${esc(hi.shortLabel)}</span>` : ''}
              ${n1i.isZero ? `<span title="${esc(n1i.fullLabel)}" class="text-[10px] font-extrabold px-1.5 py-0.5 rounded border ${n1i.badgeCls}">${esc(n1i.cardLabel)}</span>` : ''}
              <span class="text-[10px] font-extrabold px-1.5 py-0.5 rounded border ${ui.badgeCls}">${ui.icon} ${esc(ui.short)}</span>
              ${zi.hasData ? `<span class="text-[10px] font-extrabold px-1.5 py-0.5 rounded border ${zi.badgeCls}">${zi.icon} ${esc(zi.short)}</span>` : ''}
              ${(zi.hasIndustrialNearby && zi.group !== 'ind') ? `<span class="text-[10px] font-extrabold px-1.5 py-0.5 rounded bg-indigo-50 text-indigo-900 border border-indigo-300">🏭周辺工業あり</span>` : ''}
              ${zm ? `<span class="text-[10px] font-extrabold px-1.5 py-0.5 rounded bg-lime-100 text-lime-900 border border-lime-500">🟩ゾーン${zm.candidateCount}件</span>` : ''}
              ${multiPref ? `<span class="text-[9px] font-bold px-1.5 py-0.5 rounded bg-slate-200 text-slate-700">供給:${esc(it.servedPrefs.join('･'))}</span>` : ''}
            </div>
            <div class="text-[11px] font-mono font-bold text-slate-700 mt-0.5">M1:${getMod(it,'m1') ?? '-'} / M2:${getMod(it,'m2') ?? '-'} / M3:<span class="${getMod(it,'m3') != null && getMod(it,'m3') < 65 ? 'text-rose-700' : 'text-navy-900'}">${getMod(it,'m3') ?? '-'}</span> / M4:<span class="${getMod(it,'m4') != null && getMod(it,'m4') < 65 ? 'text-rose-700' : 'text-navy-900'}">${getMod(it,'m4') ?? '-'}</span> <span class="text-slate-400 ml-1">(系統:${gBn})</span></div>
          </div>
        </div>
        <button onclick="event.stopPropagation();openDiagnose('${esc(it.id)}')" class="shrink-0 text-[11px] font-bold px-2.5 py-1.5 rounded-lg bg-navy-900 hover:bg-emerald-600 text-white transition">検算・グラフ</button>
      </div>
      <div class="mt-2 flex flex-wrap gap-1 text-[10px]">
        <span class="px-1.5 py-0.5 rounded border font-bold ${m2m.cls}">${m2m.short}</span>
        <span class="px-1.5 py-0.5 rounded border font-bold ${cam.cls}">${cam.short}</span>
        <span class="px-1.5 py-0.5 rounded bg-emerald-50 text-emerald-900 border border-emerald-200 font-mono font-bold">厳格空き:${it.estForwardMarginMW}MW / 発電空:${it.genAvailable}MW${n1i.isZero ? ` / <span class="text-rose-700">N-1余力なし</span>` : (n1i.val != null ? ` / <span class="${n1i.isLow ? 'text-amber-800' : 'text-emerald-800'}">N-1残:${n1i.val}MW</span>` : '')}</span>
        ${it.infraEvaluated ? `<span class="px-1.5 py-0.5 rounded bg-sky-50 text-sky-900 border border-sky-200 font-mono">光:${im.nearestFiberBackboneKm ?? '-'}km/生活道:${im.resRoad1kmKm ?? '-'}km/森${im.forestRatioPct}%</span>` : `<span class="px-1.5 py-0.5 rounded bg-amber-100 text-amber-900 border border-amber-300 font-bold">⚠座標確定待ち(M3/M4未審査)</span>`}
        ${im.sleepingCapacitySignal ? `<span class="px-1.5 py-0.5 rounded bg-purple-100 text-purple-900 border border-purple-300 font-bold">💤眠れる容量★</span>` : ''}
        ${im.urbanCapLevel === 'high' ? `<span class="px-1.5 py-0.5 rounded bg-rose-100 text-rose-800 border border-rose-300 font-bold">🏙市街地過密</span>` : (im.urbanCapLevel === 'mid' ? `<span class="px-1.5 py-0.5 rounded bg-amber-100 text-amber-900 border border-amber-300 font-bold">🏘住工混在</span>` : '')}
        ${im.singleRouteRisk ? `<span class="px-1.5 py-0.5 rounded bg-rose-100 text-rose-800 border border-rose-300 font-bold">⚠一本道</span>` : ''}
        ${im.mountainForestRisk ? `<span class="px-1.5 py-0.5 rounded bg-amber-100 text-amber-900 border border-amber-300 font-bold">⛰山間部</span>` : ''}
        ${demoted ? `<span class="px-1.5 py-0.5 rounded bg-rose-600 text-white font-bold">系統S→立地降格</span>` : ''}
        ${isRevGem ? `<span class="px-1.5 py-0.5 rounded bg-indigo-100 text-indigo-900 border border-indigo-300 font-bold">⚡逆張り穴場</span>` : ''}
        ${sci.hasConcern ? `<span title="${esc(sci.fullLabel)}" class="px-1.5 py-0.5 rounded border font-bold ${sci.badgeCls}">${esc(sci.shortLabel)}</span>` : ''}
        ${fbCnt > 0 ? `<span class="px-1.5 py-0.5 rounded bg-sky-100 text-sky-900 border border-sky-300 font-bold">📝相談${fbCnt}件</span>` : ''}
      </div>
      <div class="mt-1 text-[10px] text-slate-500 truncate">ボトルネック要因: ${esc(scoreMode === 'grid' ? (it.gridBottleneckReason || it.bottleneckReason || '-') : (it.bottleneckReason || '-'))}</div>
    </div>`;
  }).join('');
}

let __lastSubClickId = null;
let __lastSubClickAt = 0;
let __pendingFocusZoomTimer = null;

function handleSubstationClick(id, zoom) {
  const now = Date.now();
  if (__lastSubClickId === id && (now - __lastSubClickAt) <= 450) {
    __lastSubClickId = null;
    __lastSubClickAt = 0;
    clearTimeout(__pendingFocusZoomTimer);
    openDiagnose(id);
    return;
  }
  __lastSubClickId = id;
  __lastSubClickAt = now;
  selectedId = id;
  renderMapMarkers(); renderRankingList(); renderQuickInspectDock();
  clearTimeout(__pendingFocusZoomTimer);
  if (zoom) {
    __pendingFocusZoomTimer = setTimeout(() => {
      const s = getSelectedSubstation();
      if (mapInstance && s && s.id === id && !isNaN(Number(s.lat))) {
        mapInstance.setView([Number(s.lat), Number(s.lng)], Math.max(mapInstance.getZoom(), 14));
      }
    }, 240);
  }
}

function focusSubstation(id, zoom) {
  clearTimeout(__pendingFocusZoomTimer);
  selectedId = id;
  renderMapMarkers(); renderRankingList(); renderQuickInspectDock();
  const s = getSelectedSubstation();
  if (zoom && mapInstance && s && !isNaN(Number(s.lat))) mapInstance.setView([Number(s.lat), Number(s.lng)], Math.max(mapInstance.getZoom(), 14));
}

function renderQuickInspectDock() {
  const dock = document.getElementById('quick-inspect-dock'), s = getSelectedSubstation();
  if (!s) { dock.innerHTML = `<div class="p-4 text-xs text-slate-500 text-center">変電所を選択するとここにクイック検算サマリーが表示されます。</div>`; return; }
  const tBn = getTotalBN(s), gBn = getGridBN(s), rk = getRankFromBN(tBn);
  const cam = getCoordAccMeta(s.coordAccuracy), ui = getUrbanInfo(s), zi = getZoningInfo(s), hi = getHazardInfo(s), sci = getSiblingConcernInfo(s), n1i = getN1MarginInfo(s), zm = getZoneMetaForSub(s), im = s.infraMetrics || {}, tkm = getTokyoDistKm(s);
  const multiPref = Array.isArray(s.servedPrefs) && s.servedPrefs.length >= 2;
  dock.innerHTML = `
    <div class="px-4 py-2.5 bg-navy-900 text-white flex flex-wrap items-center justify-between gap-2">
      <div class="flex items-center gap-2 flex-wrap">
        ${s.infraEvaluated ? `<span class="px-2 py-0.5 rounded font-black text-xs ${rankBadgeCls(rk)}">総合${rk} / ${tBn}点</span>` : `<span class="px-2 py-0.5 rounded font-black text-xs bg-amber-600 text-white">M3/M4未審査</span>`}
        <span class="px-2 py-0.5 rounded bg-blue-700 text-white font-bold text-xs">系統 ${gBn}点</span>
        <span class="px-2 py-0.5 rounded font-mono font-extrabold text-xs border ${getTokyoDistBadgeCls(tkm)}">🗼東京${tkm ?? '-'}km</span>
        <span class="px-2 py-0.5 rounded font-extrabold text-xs border ${hi.badgeCls}">${esc(hi.shortLabel)}</span>
        ${n1i.isZero ? `<span title="${esc(n1i.fullLabel)}" class="px-2 py-0.5 rounded font-extrabold text-xs border ${n1i.badgeCls}">${esc(n1i.cardLabel)}</span>` : ''}
        ${sci.hasConcern ? `<span title="${esc(sci.fullLabel)}" class="px-2 py-0.5 rounded font-extrabold text-xs border ${sci.badgeCls}">${esc(sci.shortLabel)}</span>` : ''}
        <span class="px-2 py-0.5 rounded font-extrabold text-xs border ${ui.badgeCls}">${ui.icon} ${esc(ui.label)}</span>
        ${zi.hasData ? `<span class="px-2 py-0.5 rounded font-extrabold text-xs border ${zi.badgeCls}">${zi.icon} ${esc(zi.name)}</span>` : ''}
        <span class="font-bold text-sm">${esc(s.name)}（${esc(s.pref)} / ${esc(s.nearestCity || '-')}${multiPref ? ` / 供給:${esc(s.servedPrefs.join('･'))}` : ''}）</span>
      </div>
      <div class="flex items-center gap-1.5 flex-wrap text-xs">
        <button onclick="openPinpointScoutModal('${esc(s.id)}')" class="px-2.5 py-1 rounded ${zm ? 'bg-lime-700 hover:bg-lime-600' : 'bg-lime-600 hover:bg-lime-500 ring-1 ring-lime-300'} text-white font-extrabold">${zm ? '🔄 ゾーン再解析/キュー' : '🛰 非農地ゾーン解析'}</button>
        <button onclick="openGoogleMapsForCurrent()" class="px-2.5 py-1 rounded bg-blue-600 hover:bg-blue-500 font-bold">🗺 Googleマップ</button>
        <button onclick="openChibanForCurrent()" class="px-2.5 py-1 rounded bg-red-600 hover:bg-red-500 font-bold">📜 全国地番マップ</button>
        ${!cam.exact ? `<button onclick="copyCoordOverrideKey()" class="px-2.5 py-1 rounded bg-amber-600 hover:bg-amber-500 font-bold">📋 座標補正キー</button>` : ''}
        <button onclick="copyInquiryMemo()" class="px-2.5 py-1 rounded bg-emerald-600 hover:bg-emerald-500 font-bold">✉ 事前相談メモ</button>
        <button onclick="openFeedbackForCurrent()" class="px-2.5 py-1 rounded bg-indigo-600 hover:bg-indigo-500 font-bold">📝 相談結果記録</button>
        <button onclick="openDiagnose('${esc(s.id)}')" class="px-3 py-1 rounded bg-white text-navy-900 hover:bg-slate-200 font-extrabold">詳細検算＆+2MWグラフ →</button>
      </div>
    </div>
    <div class="p-3.5 grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-2.5 text-xs">
      <div class="bg-slate-50 border rounded-lg p-2"><div class="text-[10px] text-slate-500 font-bold">M1 / M2 / M3 / M4</div><div class="font-mono font-black text-navy-900">${getMod(s,'m1')??'-'} / ${getMod(s,'m2')??'-'} / ${getMod(s,'m3')??'-'} / ${getMod(s,'m4')??'-'}</div><div class="text-[10px] text-slate-500">${s.infraEvaluated ? 'M1〜M4審査済' : '座標確定待ち'}</div></div>
      <div class="${n1i.isZero ? 'bg-rose-50 border-rose-300' : 'bg-emerald-50 border-emerald-200'} border rounded-lg p-2"><div class="text-[10px] ${n1i.isZero ? 'text-rose-700' : 'text-emerald-700'} font-bold">厳格空き / 発電空 / N-1残</div><div class="font-mono font-black ${n1i.isZero ? 'text-rose-900' : 'text-emerald-900'}">${s.estForwardMarginMW}MW / ${s.genAvailable}MW / ${n1i.isZero ? '<span class="text-rose-600">N-1余力なし</span>' : `${n1i.val ?? '-'}MW`}</div><div class="text-[10px] ${n1i.isZero ? 'text-rose-700' : 'text-emerald-700'}">${s.bankCount}B×${s.unitBankCapMW}MW (運用${s.opCapacity}MW)</div></div>
      <div class="bg-slate-50 border rounded-lg p-2"><div class="text-[10px] text-slate-500 font-bold">+2MW超過 / 慢性80%超</div><div class="font-mono font-black ${(s.sim2mw_normal_exceed_hours || 0) > 0 ? 'text-rose-700' : 'text-navy-900'}">${s.sim2mw_normal_exceed_hours ?? '-'}h / ${s.sim2mw_over80_hours ?? '-'}h</div><div class="text-[10px] text-slate-500">+2MW最小残: ${s.sim2mw_min_margin_mw ?? '-'}MW</div></div>
      <div class="border rounded-lg p-2 ${hi.badgeCls}"><div class="text-[10px] font-bold">変電所ハザード (z=15)</div><div class="text-[12px] font-black truncate">${esc(hi.shortLabel)}</div><div class="text-[10px] truncate opacity-85">${hi.around1kmFloodPct != null ? `周囲1km洪水浸水: ${hi.around1kmFloodPct}%` : '要自治体図確認'}</div></div>
      <div class="border rounded-lg p-2 ${ui.badgeCls}"><div class="text-[10px] font-bold">都市計画4分類 (XKT001)</div><div class="text-[12px] font-black truncate">${ui.icon} ${esc(ui.label)}</div><div class="text-[10px] truncate opacity-85">${esc(ui.zoneName || '自治体都市計画図で最終確認')}</div></div>
      <div class="border rounded-lg p-2 ${zi.badgeCls}"><div class="text-[10px] font-bold">用途地域 (XKT002)</div><div class="text-[12px] font-black truncate">${zi.icon} ${esc(zi.name)}</div><div class="text-[10px] truncate opacity-85">${zi.nearbyIndustrialNames.length ? `周辺工業:${esc(zi.nearbyIndustrialNames.join('･'))}` : esc(zi.suitability || '調整区域/区域外は用途なし')}</div></div>
    </div>`;
}

function openDiagnose(id) { selectedId = id; switchTab('diagnose'); }
function selectSubstationFromDropdown(id) { selectedId = id; renderDiagnose(); }

function renderDiagnose() {
  if (!substations.length) return;
  if (!substations.some(s => s.id === selectedId)) selectedId = substations[0].id;
  const sorted = [...substations].sort((a, b) => ((b.infraEvaluated ? 1 : 0) - (a.infraEvaluated ? 1 : 0)) || (getTotalBN(b) - getTotalBN(a)) || (getGridBN(b) - getGridBN(a)));
  const opts = sorted.slice(0, 350);
  if (!opts.some(x => x.id === selectedId)) { const cur = substations.find(x => x.id === selectedId); if (cur) opts.unshift(cur); }
  document.getElementById('diag-selector').innerHTML = opts.map(s => {
    const tag = s.infraEvaluated ? `${getRankFromBN(getTotalBN(s))}/${getTotalBN(s)}点` : `未審査|系統${getGridBN(s)}`;
    const ui = getUrbanInfo(s), zi = getZoningInfo(s), hi = getHazardInfo(s), n1i = getN1MarginInfo(s), tkm = getTokyoDistKm(s);
    const hzTag = hi.directHazard ? '🌊直下NG|' : '';
    const n1Tag = n1i.isZero ? '🚫N-1無|' : '';
    return `<option value="${esc(s.id)}" ${s.id === selectedId ? 'selected' : ''}>[${hzTag}${n1Tag}${tag}|東京${tkm ?? '-'}km|${ui.short}${zi.hasData ? '/' + zi.short : ''}] ${esc(s.name)}（${esc(s.pref)}）</option>`;
  }).join('');
  const s = substations.find(x => x.id === selectedId);
  if (!s) return;
  const tBn = getTotalBN(s), gBn = getGridBN(s), rk = getRankFromBN(tBn);
  const m2m = getM2StatusMeta(s.m2Status), cam = getCoordAccMeta(s.coordAccuracy), sm = getSeismicMeta(s.seismicRisk), ui = getUrbanInfo(s), zi = getZoningInfo(s), hi = getHazardInfo(s), sci = getSiblingConcernInfo(s), n1i = getN1MarginInfo(s);
  const tkm = getTokyoDistKm(s), isUpperOnly = s.dataConfidence === 'upper_actual', multiPref = Array.isArray(s.servedPrefs) && s.servedPrefs.length >= 2;
  document.getElementById('diag-badges-top').innerHTML =
    `<span class="px-2 py-0.5 rounded border font-mono font-extrabold ${getTokyoDistBadgeCls(tkm)}">🗼 東京駅 ${tkm ?? '-'}km</span>` +
    `<span class="px-2 py-0.5 rounded border font-extrabold ${hi.badgeCls}">${esc(hi.shortLabel)}</span>` +
    (n1i.isZero ? `<span title="${esc(n1i.fullLabel)}" class="px-2 py-0.5 rounded border font-extrabold ${n1i.badgeCls}">${esc(n1i.cardLabel)}</span>` : '') +
    (sci.hasConcern ? `<span title="${esc(sci.fullLabel)}" class="px-2 py-0.5 rounded border font-extrabold ${sci.badgeCls}">${esc(sci.shortLabel)}</span>` : '') +
    `<span class="px-2 py-0.5 rounded border font-extrabold ${ui.badgeCls}">${ui.icon} ${esc(ui.label)}</span>` +
    (zi.hasData ? `<span class="px-2 py-0.5 rounded border font-extrabold ${zi.badgeCls}">${zi.icon} ${esc(zi.name)}</span>` : '') +
    `<span class="px-2 py-0.5 rounded border font-bold ${m2m.cls}">${m2m.label}</span><span class="px-2 py-0.5 rounded border font-bold ${cam.cls}">${cam.label}</span><span class="px-2 py-0.5 rounded border font-bold ${sm.cls}">${sm.label}</span>` +
    (multiPref ? `<span class="px-2 py-0.5 rounded border bg-slate-200 text-slate-800 border-slate-400 font-bold">供給:${esc(s.servedPrefs.join('･'))}</span>` : '') +
    (s.infraMetrics?.sleepingCapacitySignal ? `<span class="px-2 py-0.5 rounded border bg-purple-100 text-purple-900 border-purple-400 font-bold">💤 眠れる系統容量シグナル</span>` : '');
  document.getElementById('diag-sub-name').textContent = `${s.name}（${s.pref}）`;
  document.getElementById('diag-sub-meta').textContent = `${s.nearestCity || '-'} ｜ 東京駅直線${tkm ?? '-'}km ｜ ${s.bankCount}B×${s.unitBankCapMW}MW (運用${s.opCapacity}MW / N-1実効${s.n1FirmCapMW}MW) ｜ 発電空:${s.genAvailable}MW`;
  if (s.infraEvaluated) {
    document.getElementById('diag-rank-box').className = `px-4 py-2 rounded-2xl text-center shadow-md shrink-0 ${rankBadgeCls(rk)}`;
    document.getElementById('diag-rank-caption').textContent = '総合ランク'; document.getElementById('diag-rank-letter').textContent = rk; document.getElementById('diag-bn-num').textContent = `${tBn}点`;
  } else {
    document.getElementById('diag-rank-box').className = 'px-4 py-2 rounded-2xl text-center shadow-md shrink-0 bg-slate-700 text-amber-200 border-2 border-dashed border-amber-300';
    document.getElementById('diag-rank-caption').textContent = '立地未審査'; document.getElementById('diag-rank-letter').textContent = `系${getRankFromBN(gBn)}`; document.getElementById('diag-bn-num').textContent = `系統${gBn}点`;
  }
  document.getElementById('diag-idx-bn').textContent = s.infraEvaluated ? tBn : '未審査';
  document.getElementById('diag-idx-bn-mod').textContent = s.infraEvaluated ? `律速軸: ${s.bottleneckModule || '-'}` : '座標確定後に自動算出';
  document.getElementById('diag-idx-grid-bn').textContent = gBn;
  document.getElementById('diag-idx-grid-mod').textContent = `系統律速: ${s.gridBottleneckModule || '-'}`;
  document.getElementById('diag-idx-pot').textContent = s.potentialIndex != null ? s.potentialIndex : '-';
  document.getElementById('diag-idx-eval-flag').textContent = s.infraEvaluated ? 'M1〜M4審査済' : '座標確定待ち(M1･M2のみ)';
  document.getElementById('diag-bn-reason').textContent = `${hi.directHazard ? '【⚠変電所直下ハザードNG】' : ''}ボトルネック要因：${s.bottleneckReason || '-'}`;
  document.getElementById('btn-copy-override').className = cam.exact ? 'text-xs font-bold px-3 py-1.5 rounded-lg bg-slate-200 hover:bg-slate-300 text-slate-700' : 'text-xs font-bold px-3 py-1.5 rounded-lg bg-amber-600 hover:bg-amber-500 text-white shadow';

  const mods = s.modules || {};
  document.getElementById('diag-six-modules').innerHTML = [
    ['M1','一次系統',mods.m1,'制約'], ['M2','8760h実測',mods.m2,'制約'],
    ['M3','通信･道路',mods.m3,s.infraEvaluated?'制約':'未確定'], ['M4','工業･平地',mods.m4,s.infraEvaluated?'制約':'未確定'],
    ['M5','隣接地PV',mods.m5,'任意加算'], ['M6','土地選定',mods.m6,'別工程']
  ].map(([code, nm, val, tag]) => {
    const active = val != null, isBn = active && s.bottleneckModule === code;
    return `<div class="rounded-lg p-2 border ${isBn ? 'border-emerald-600 bg-emerald-50 ring-2 ring-emerald-200' : (active ? 'border-slate-300 bg-white' : 'border-dashed border-slate-200 bg-slate-50 text-slate-400')}"><div class="font-extrabold ${isBn ? 'text-emerald-800' : ''}">${code}</div><div class="text-[9px] truncate">${nm}</div><div class="text-base font-black font-mono mt-0.5 ${active ? 'text-navy-900' : 'text-slate-300'}">${active ? val : '-'}</div><div class="text-[9px] truncate">${isBn ? '★律速' : tag}</div></div>`;
  }).join('');

  document.getElementById('diag-flow-source-badge').textContent = `${m2m.label}${s.matchedFlowCol ? '：' + s.matchedFlowCol : ''}`;
  document.getElementById('diag-upper-actual-warn').classList.toggle('hidden', !isUpperOnly);
  const exc2 = s.sim2mw_normal_exceed_hours, o80 = s.sim2mw_over80_hours, o70 = s.sim2mw_over70_hours, min2 = s.sim2mw_min_margin_mw, n1Exc = s.sim2mw_n1_exceed_hours;
  document.getElementById('diag-sim2mw-cards').innerHTML = [
    ['+2.0MW 通常超過時間', exc2 != null ? `${exc2} h/年` : '直接実測なし', s.sim25mw_normal_exceed_hours != null ? `参考+2.5MW: ${s.sim25mw_normal_exceed_hours}h` : (isUpperOnly ? '上位参考のみ' : '未実測CSV'), exc2 > 0 ? 'bg-rose-50 border-rose-300 text-rose-800' : 'bg-emerald-50 border-emerald-200 text-emerald-900'],
    ['慢性混雑 80%超 / 70%超', o80 != null ? `${o80}h / ${o70 ?? '-'}h` : '-', s.sim25mw_over80_hours != null ? `参考+2.5MW 80%超: ${s.sim25mw_over80_hours}h` : '年間高負荷時間数', (o80 || 0) >= 100 ? 'bg-amber-50 border-amber-300 text-amber-900' : 'bg-slate-50 border-slate-200 text-navy-900'],
    ['+2.0MW 最小残余(実質ピーク)', min2 != null ? `${min2} MW` : `厳格空き ${s.estForwardMarginMW}MW`, s.sim25mw_min_margin_mw != null ? `参考+2.5MW:${s.sim25mw_min_margin_mw}MW / 瞬間最大:${s.sim2mw_min_margin_max_mw ?? '-'}MW` : `厳格空き: ${s.estForwardMarginMW}MW`, (min2 != null && min2 < 2) ? 'bg-rose-50 border-rose-300 text-rose-800' : 'bg-emerald-50 border-emerald-200 text-emerald-900'],
    ['N-1超過時間 (補助リスク)', n1Exc != null ? `${n1Exc} h/年` : '-', `N-1状態:${s.n1RiskFlag || '-'} / N-1残${s.n1MarginMW}MW (最大-10点)`, (n1Exc || 0) > 100 ? 'bg-amber-50 border-amber-300 text-amber-900' : 'bg-slate-50 border-slate-200 text-slate-800']
  ].map(([title, val, sub, cls]) => `<div class="border rounded-xl p-2.5 ${cls}"><div class="text-[10px] font-bold opacity-80">${title}</div><div class="text-base font-black font-mono mt-0.5">${val}</div><div class="text-[10px] opacity-75 mt-0.5 truncate">${sub}</div></div>`).join('');

  renderDiagFlowChart(s); renderTraceAndBreakdowns(s);
  document.getElementById('inquiry-output').value = buildInquiryText(s);
  renderSubFeedbackMiniList(s);
}

function renderDiagFlowChart(s) {
  const hasMonthly = Array.isArray(s.monthlyForwardMax) && s.monthlyForwardMax.length === 12;
  document.getElementById('diag-flow-chart-wrap').classList.toggle('hidden', !hasMonthly);
  document.getElementById('diag-flow-empty').classList.toggle('hidden', hasMonthly);
  if (diagFlowChart) { diagFlowChart.destroy(); diagFlowChart = null; }
  if (!hasMonthly) return;
  const isDirect = s.dataConfidence === 'direct_actual';
  const fwdMax = s.monthlyForwardMax.map(v => Number(v || 0));
  const revNeg = (s.monthlyReverseMax || Array(12).fill(0)).map(v => -Math.abs(Number(v || 0)));
  const avgArr = Array.isArray(s.monthlyAvgMW) && s.monthlyAvgMW.length === 12 ? s.monthlyAvgMW.map(v => Number(v || 0)) : null;
  const datasets = [
    { type: 'bar', label: isDirect ? '最大順潮流(需要MW)' : '上位参考 最大順潮流(MW)', data: fwdMax, backgroundColor: 'rgba(239,68,68,0.75)', borderRadius: 3, order: 4 },
    { type: 'bar', label: '最大逆潮流(太陽光MW・下向)', data: revNeg, backgroundColor: 'rgba(59,130,246,0.7)', borderRadius: 3, order: 5 }
  ];
  if (avgArr) datasets.push({ type: 'line', label: '月平均潮流(MW)', data: avgArr, borderColor: '#10b981', backgroundColor: '#10b981', borderWidth: 2, pointRadius: 2.5, tension: 0.25, order: 3 });
  if (isDirect) {
    const op = Number(s.opCapacity) || 0;
    datasets.push({ type: 'line', label: '最大順潮流 + 2.0MW(仮想)', data: fwdMax.map(v => Number((v + 2.0).toFixed(2))), borderColor: '#ea580c', borderWidth: 2, borderDash: [3, 3], pointRadius: 2, tension: 0.2, order: 2 });
    if (op > 0) {
      datasets.push({ type: 'line', label: `運用容量 (${op}MW)`, data: Array(12).fill(op), borderColor: '#dc2626', borderWidth: 2, borderDash: [6, 4], pointRadius: 0, order: 1 });
      datasets.push({ type: 'line', label: `80%警戒 (${(op * 0.8).toFixed(1)}MW)`, data: Array(12).fill(Number((op * 0.8).toFixed(1))), borderColor: '#eab308', borderWidth: 1.8, borderDash: [4, 4], pointRadius: 0, order: 1 });
    }
    document.getElementById('diag-chart-legend-note').textContent = '※上側＝需要(順潮流) ＋ 2MW仮想 / 赤破線＝運用容量 / 黄破線＝80%警戒 / 下側青棒＝逆潮流';
  } else {
    document.getElementById('diag-chart-legend-note').textContent = '※上位系統の参考実測値のため、配変運用容量線および+2MW仮想線は非表示にしています';
  }
  diagFlowChart = new Chart(document.getElementById('diagFlowChart'), {
    data: { labels: ['1月','2月','3月','4月','5月','6月','7月','8月','9月','10月','11月','12月'], datasets },
    options: {
      responsive: true, maintainAspectRatio: false, interaction: { mode: 'index', intersect: false },
      plugins: {
        legend: { labels: { boxWidth: 11, font: { size: 10 } } },
        tooltip: { callbacks: { label: ctx => `${ctx.dataset.label}: ${(ctx.dataset.label.includes('逆潮流') ? Math.abs(ctx.parsed.y) : ctx.parsed.y).toFixed(2)} MW` } }
      },
      scales: { y: { grid: { color: '#e2e8f0' }, ticks: { font: { size: 10 }, callback: v => `${v}MW` } }, x: { ticks: { font: { size: 10 } } } }
    }
  });
}

function renderTraceAndBreakdowns(s) {
  const md1 = s.moduleDetails?.m1 || {}, md2 = s.moduleDetails?.m2 || {}, md3 = s.moduleDetails?.m3 || null, md4 = s.moduleDetails?.m4 || null;
  const im = s.infraMetrics || null, ui = getUrbanInfo(s), zi = getZoningInfo(s), hi = getHazardInfo(s), sci = getSiblingConcernInfo(s);
  const upBase = md1.upperBasePts != null ? md1.upperBasePts : (Number(md1.upperPts || 0) + Number(md1.sibPenalty || 0));
  const m1Rows = [
    ['厳格空き容量 (満点32)', md1.marginPts], ['+2MW最小残余率 (満点14)', md1.marginRatioPts],
    ['N-1冗長構成＆残余 (満点18)', md1.n1Pts], ['単機バンク規模の余裕 (満点10)', md1.unitBankPts],
    ['上位系統 実負荷スコア (満点26)', `<b>${md1.upperPts ?? upBase ?? '-'}</b>`],
    [' (参考) 上位兄弟相乗り懸念', sci.hasConcern ? `<span class="text-amber-800 font-bold">${esc(sci.shortLabel)}・減点0</span>` : `<span class="text-slate-500">懸念なし(${sci.sib}件・減点0)</span>`]
  ];
  if (md1.overlayBonus) m1Rows.push(['手動オーバーレイ加点', `+${md1.overlayBonus}`]);
  if (md1.overlayPenalty) m1Rows.push(['手動オーバーレイ減点(BESS等)', `<span class="text-rose-600">-${md1.overlayPenalty}</span>`]);
  if (md1.rawSum != null && md1.capReason) { m1Rows.push(['キャップ前合計', `${md1.rawSum}`], ['上限キャップ適用', `<span class="text-rose-700 font-bold">${esc(md1.capReason)}</span>`]); }
  m1Rows.push(['M1 最終スコア', `<b class="text-navy-900">${getMod(s,'m1') ?? '-'} / 100</b>`]);
  document.getElementById('diag-m1-breakdown').innerHTML = m1Rows.map(([k, v]) => `<div class="flex justify-between gap-2"><span>${k}</span><span>${v ?? '-'}</span></div>`).join('');

  if (s.m2Status === 'measured') {
    const m2Rows = [
      [`年間実質ピーク負荷率 ${md2.annualP99UtilPct ?? '-'}% (満点30)`, md2.annualPts],
      [`夜間実質ピーク負荷率 ${md2.nightP99UtilPct ?? '-'}% (満点25)`, md2.nightPts],
      ['+2MW耐性・慢性混雑(80%超時間) (満点22)', md2.sim2mwPts],
      [`普段の中央値負荷 ${md2.p50UtilPct ?? '-'}%＆夏冬ピーク倍率 ${s.seasonalStressRatio}倍 (満点13)`, md2.baseSeasonPts],
      ['昼間逆潮流の吸収メリット (満点10)', md2.reverseBonus],
      [`N-1超過 補助減点 (${md2.n1RiskFlag || '-'})`, `<span class="text-amber-700">${md2.n1Penalty ? '-' + md2.n1Penalty : '0'}</span>`]
    ];
    if (md2.rawSum != null && md2.capReason) { m2Rows.push(['キャップ前合計', `${md2.rawSum}`], ['上限キャップ適用', `<span class="text-rose-700 font-bold">${esc(md2.capReason)}</span>`]); }
    m2Rows.push(['M2 最終スコア', `<b class="text-navy-900">${getMod(s,'m2') ?? '-'} / 100</b>`]);
    document.getElementById('diag-m2-breakdown').innerHTML = m2Rows.map(([k, v]) => `<div class="flex justify-between gap-2"><span>${k}</span><span>${v ?? '-'}</span></div>`).join('');
  } else {
    document.getElementById('diag-m2-breakdown').innerHTML = `<div class="text-slate-600">状態: <b>${esc(getM2StatusMeta(s.m2Status).label)}</b></div><div class="flex justify-between mt-1"><span>M2 最終スコア</span><span><b>${getMod(s,'m2') ?? '-'} / 100</b></span></div>`;
  }

  if (s.infraEvaluated && md3 && im) {
    const m3Rows = [
      [`光ファイバ幹線近接 (${im.nearestFiberBackboneKm ?? '>1.8'}km) (満点50)`, md3.fiberPts],
      [`外周抜け方位 (主要${im.majorRoadDirections8}/8・全公道${im.allRoadDirections8}/8・${im.roadQuadrants4}/4象限) (満点50)`, md3.routePts],
      [' (参考) 幹線道 / 鉄道 最短距離', `${im.nearestMajorRoadKm ?? '-'}km / ${im.nearestRailKm ?? '-'}km`]
    ];
    if (md3.capReason) m3Rows.push(['上限キャップ適用', `<span class="text-rose-700 font-bold">${esc(md3.capReason)}</span>`]);
    m3Rows.push(['M3 最終スコア', `<b class="text-navy-900">${getMod(s,'m3')} / 100</b>`]);
    document.getElementById('diag-m3-breakdown').innerHTML = m3Rows.map(([k, v]) => `<div class="flex justify-between gap-2"><span>${k}</span><span>${v ?? '-'}</span></div>`).join('');
  } else {
    document.getElementById('diag-m3-breakdown').innerHTML = `<div class="text-slate-500">座標未確定（${esc(s.coordAccuracy)}）のため未審査です。上の「座標補正キーコピー」から座標を確定すると自動評価されます。</div>`;
  }

  if (s.infraEvaluated && md4 && im) {
    const m4Rows = [
      ['工業・倉庫適性＆眠れる容量 (満点50)', md4.industrialPts],
      [` (根拠) 純工業地${im.industrialAreaHa}ha / 工業建物${im.industrialBldgCount}棟`, im.sleepingCapacitySignal ? '<span class="text-purple-700 font-bold">★眠れる容量検知</span>' : '通常'],
      ['騒音離隔・住工混在回避 (満点30)', md4.noiseBufferPts],
      [' (市街地指標) 生活道1km / 500m / 住宅地率', `${im.resRoad1kmKm ?? '-'}km / ${im.resRoad500mKm ?? '-'}km / ${im.residentialPct ?? '-'}%`],
      [`平地・開発余地 (森林率${im.forestRatioPct}% / 開発度${im.flatDevIndex}) (満点20)`, md4.flatDevPts]
    ];
    if (md4.capReason) m4Rows.push(['上限キャップ適用', `<span class="text-rose-700 font-bold">${esc(md4.capReason)}</span>`]);
    m4Rows.push(['M4 最終スコア', `<b class="text-navy-900">${getMod(s,'m4')} / 100</b>`]);
    document.getElementById('diag-m4-breakdown').innerHTML = m4Rows.map(([k, v]) => `<div class="flex justify-between gap-2"><span>${k}</span><span>${v ?? '-'}</span></div>`).join('');
  } else {
    document.getElementById('diag-m4-breakdown').innerHTML = `<div class="text-slate-500">座標未確定（${esc(s.coordAccuracy)}）のため未審査です。座標を確定すると自動評価されます。</div>`;
  }

  const ss = s.seasonalSummary || null, inf = s.inferredUpperSub || null, mov = s.manualOverlay || null, isUpRef = s.dataConfidence === 'upper_actual';
  document.getElementById('diag-trace-grid').innerHTML = [
    { title: '変電所ハザード判定（重ねるハザードマップ z=15）＆ 都市計画', body: `ハザード判定: <span class="px-1.5 py-0.5 rounded border font-extrabold ${hi.badgeCls}">${esc(hi.shortLabel)}</span><br><span class="text-slate-600">${esc(hi.fullLabel)}</span><br>都市計画: <span class="px-1.5 py-0.5 rounded border font-extrabold ${ui.badgeCls}">${ui.icon} ${esc(ui.label)}</span> / 用途: <span class="px-1.5 py-0.5 rounded border font-extrabold ${zi.badgeCls}">${zi.icon} ${esc(zi.name)}</span>` },
    { title: '上位系統・正式設備名・兄弟相乗り懸念トレース', body: `上位設備: <b>${esc(getUpperDisp(s))}</b><br>上位兄弟数: <b>${s.upperSiblingCount || 1}件</b>${s.upperRawMarginMW != null ? ` / 上位実残余 <b>${s.upperRawMarginMW}MW</b>` : ''}${s.upperAllocatedMarginMW != null ? ` / 参考按分 <b>${s.upperAllocatedMarginMW}MW</b>` : ''}${sci.hasConcern ? `<br><span class="text-amber-800 font-bold">⚠ ${esc(sci.fullLabel)}</span>` : ''}<br>` + (s.upperInferredByDistance && inf ? `<span class="text-amber-800 font-bold">※距離参考一次変電所: ${esc(inf.name)} (${inf.distKm}km / 負荷${inf.utilPct ?? '-'}%)</span>` : `上位実測負荷率: ${s.upperActualUtilPct != null ? s.upperActualUtilPct + '%' : '-'} / 上位+2MW超過:${s.upperSim2mwExceedHours ?? 0}h`) },
    { title: '8,760hデータ品質・異常値除外・瞬間スパイク検知', body: `実測最大負荷${isUpRef ? '(上位参考)' : ''}: <b>${s.actualPeakForwardMW ?? '-'}MW</b> / 実質ピーク(上位1%除外): <b>${s.actualP99ForwardMW ?? '-'}MW</b> / 夕方実質ピーク: <b>${s.actualEveningPeakMW ?? '-'}MW</b><br>計測異常値の自動除外: <b class="${(s.outlierRemovedCount || 0) > 0 ? 'text-rose-700' : 'text-emerald-700'}">${s.outlierRemovedCount || 0}時間</b>${s.outlierMaxAbsMW ? ` (最大異常値 ${s.outlierMaxAbsMW}MW)` : ''}<br>瞬間スパイク疑い: <b>${s.spikeSuspected ? 'あり(最大−実質ピーク≥15%)' : 'なし'}</b> / バンク実測網羅率: ${Math.round((s.bankCoverageRatio ?? 1) * 100)}%` },
    { title: '季節別サマリー・先行BESS手動オーバーレイ', body: (ss ? `夏(7-9月): 最大<b>${ss.summerPeakMW}MW</b> / 冬(12-2月): 最大<b>${ss.winterPeakMW}MW</b><br>春秋昼間逆潮流: 最大<b>${ss.shoulderDayMaxReverseMW}MW</b> (${ss.shoulderDayReverseHours}h)<br>` : '8,760h直接実測なし<br>') + (mov ? `手動OV: <b>${esc(mov.welcomeZoneStatus)}</b> / BESS:<b>${mov.competingBessCount}件</b> ${esc(mov.manualPenaltyNote || '')}` : `手動OV: 未登録（<code>data/grid_manual_overlays.csv</code>）`) }
  ].map(c => `<div class="bg-slate-50 border border-slate-200 rounded-lg p-3 space-y-1"><div class="font-extrabold text-navy-900">${c.title}</div><div class="text-[11px] text-slate-700 leading-relaxed">${c.body}</div></div>`).join('');
  document.getElementById('diag-official-memo').textContent = s.officialMemo || '-';
}

function buildInquiryText(s) {
  const isDirect = s.dataConfidence === 'direct_actual', ui = getUrbanInfo(s), zi = getZoningInfo(s), tkm = getTokyoDistKm(s);
  const peakLine = isDirect ? `貴社公表8,760h実績・実質ピーク約${s.actualP99ForwardMW}MW・最大負荷${s.actualPeakForwardMW}MW（+2MW上乗せ試算：通常超過${s.sim2mw_normal_exceed_hours}h/年・最小残余${s.sim2mw_min_margin_mw}MW）` : `貴社公表予想潮流CSVベース（運用${s.opCapacity}MW）`;
  const revNote = Number(s.genAvailable) <= 3.0 ? `※発電側空容量が${s.genAvailable}MWと逼迫しており、24時間需要の逆潮流吸収メリットも期待できるエリアと認識しております。` : '';
  return `件名：【事前相談】高圧データセンター（6.6kV・1.99MW・24h連続）の系統連系余力確認（${s.name}）\n\n東京電力パワーグリッド株式会社 系統連系・配電計画 ご担当者様\n\nお世話になっております。${s.pref}・${s.name}（${s.nearestCity || '周辺'}／東京駅直線約${tkm ?? '-'}km）にて高圧受電データセンター（6.6kV・契約電力1,990kW・24時間連続フラット負荷）の設置を検討しており、下記ご確認をお願い申し上げます。\n\n【対象変電所サマリー（自社事前試算）】\n・変電所：${s.pref} ${s.name}（${s.bankCount}バンク×${s.unitBankCapMW}MW / 設備${s.ratedCapacity}MW / 運用${s.opCapacity}MW / N-1実効${s.n1FirmCapMW}MW）\n・周辺都市計画参考：${ui.label}${ui.zoneName ? `（${ui.zoneName}）` : ''}／用途地域：${zi.name}\n・潮流状況：${peakLine}\n・上位系統：${getUpperDisp(s)}${s.upperSiblingCount > 1 ? `（同一上位系接続変電所：${s.upperSiblingCount}件）` : ''}\n${revNote}\n\n【ご確認事項】\n1. ${s.name}および上位66kV/154kV系統における需要側（順潮流）2MW未満の最新空き枠と上位増強要否\n2. 変電所構内6.6kV引き出し口（遮断器・フィーダー枠）の空き状況、および専用線新設時の概算工事費負担金・工期目安\n3. 周辺における先行BESS（蓄電池）等の大口充電需要申込の競合状況\n4. N-1（変圧器1台停止・点検時）における24時間連続供給の切替可否`;
}

async function copyTextSafe(txt, okMsg) {
  try { await navigator.clipboard.writeText(txt); } catch {
    const ta = document.createElement('textarea'); ta.value = txt; document.body.appendChild(ta); ta.select(); document.execCommand('copy'); ta.remove();
  }
  showToast(okMsg);
}
function openGoogleMapsAt(lat, lng, zoom = 18) {
  window.open(`https://www.google.com/maps/@?api=1&map_action=map&center=${Number(lat).toFixed(6)},${Number(lng).toFixed(6)}&zoom=${zoom}&basemap=satellite`, '_blank', 'noopener');
}
function openStreetViewAt(lat, lng) {
  window.open(`https://www.google.com/maps/@?api=1&map_action=pano&viewpoint=${Number(lat).toFixed(6)},${Number(lng).toFixed(6)}`, '_blank', 'noopener');
}
function openChibanMapAt(lat, lng, zoom = 16.5) {
  window.open(`https://chiban.koaza.net/#${zoom}/${Number(lat).toFixed(6)}/${Number(lng).toFixed(6)}`, '_blank', 'noopener');
}
function openGoogleMapsForCurrent() {
  const s = getSelectedSubstation();
  if (!s) return showToast('変電所を選択してください', true);
  openGoogleMapsAt(s.lat, s.lng, 17);
}
function openChibanForCurrent() {
  const s = getSelectedSubstation();
  if (!s) return showToast('変電所を選択してください', true);
  openChibanMapAt(s.lat, s.lng, 16.0);
}
function copyCoordOverrideKey() {
  const s = getSelectedSubstation();
  if (!s) return showToast('変電所を選択してください', true);
  copyTextSafe(`"${s.pref}:${s.name}": { "lat": null, "lng": null, "note": "要手動確認 (系統BN:${getGridBN(s)}, 空き:${s.estForwardMarginMW}MW, 現行:${s.coordAccuracy})" }`, `substation_coord_overrides.json 用キーをコピーしました（${s.name}）`);
}
function copyInquiryMemo() {
  const s = getSelectedSubstation();
  if (!s) return showToast('変電所を選択してください', true);
  copyTextSafe(buildInquiryText(s), `東電PG事前相談メモをコピーしました（${s.name}）`);
}

function loadFeedbackDB() {
  try { const raw = localStorage.getItem(FB_STORAGE_KEY); feedbackRecords = raw ? JSON.parse(raw) : []; if (!Array.isArray(feedbackRecords)) feedbackRecords = []; } catch { feedbackRecords = []; }
  updateFeedbackNavBadge();
}
function saveFeedbackDB() {
  try { localStorage.setItem(FB_STORAGE_KEY, JSON.stringify(feedbackRecords)); } catch (e) { showToast('保存領域エラー: ' + e.message, true); }
  updateFeedbackNavBadge();
}
function updateFeedbackNavBadge() { const el = document.getElementById('nav-fb-cnt'); if (el) el.textContent = String(feedbackRecords.length); }
function initFeedbackTagCheckboxes() {
  document.getElementById('fb-tags-box').innerHTML = FB_REASON_TAGS.map(tag => `<label class="cursor-pointer select-none"><input type="checkbox" name="fb-tag" value="${esc(tag)}" class="hidden tag-chk" /><span class="inline-block px-2.5 py-1 rounded-lg border border-slate-300 bg-white text-[11px] font-bold text-slate-700 hover:border-navy-900 transition">${esc(tag)}</span></label>`).join('');
}
function populateFeedbackSubSelect(forceSubId = null) {
  const sel = document.getElementById('fb-sub-select'); if (!sel) return;
  const kw = (document.getElementById('fb-sub-filter')?.value || '').trim().toLowerCase();
  const sorted = [...substations].sort((a, b) => getGridBN(b) - getGridBN(a));
  const filtered = kw ? sorted.filter(s => `${s.name} ${s.pref} ${s.nearestCity || ''}`.toLowerCase().includes(kw)) : sorted.slice(0, 250);
  const targetId = forceSubId || sel.value || selectedId || filtered[0]?.id;
  if (targetId && !filtered.some(s => s.id === targetId)) { const ex = substations.find(s => s.id === targetId); if (ex) filtered.unshift(ex); }
  sel.innerHTML = filtered.map(s => `<option value="${esc(s.id)}" ${s.id === targetId ? 'selected' : ''}>[系統:${getGridBN(s)}|総合:${s.infraEvaluated ? getTotalBN(s) : '未審査'}|${s.pref}] ${esc(s.name)}</option>`).join('');
  updateFeedbackSnapshotPreview();
}
function updateFeedbackSnapshotPreview() {
  const s = substations.find(x => x.id === document.getElementById('fb-sub-select')?.value), box = document.getElementById('fb-snapshot-preview');
  if (!s) { box.textContent = '自動スナップショット：変電所を選択してください'; return; }
  box.innerHTML = `<b>自動スナップショット：</b>${esc(s.pref)} ${esc(s.name)} (🗼東京${getTokyoDistKm(s) ?? '-'}km)<br>総合BN:<b>${s.infraEvaluated ? getTotalBN(s) : '未審査'}</b> / 系統BN:<b>${getGridBN(s)}</b> (M1:${getMod(s,'m1')??'-'}/M2:${getMod(s,'m2')??'-'}/M3:${getMod(s,'m3')??'-'}/M4:${getMod(s,'m4')??'-'})<br>厳格空き:${s.estForwardMarginMW}MW | ハザード:${esc(getHazardInfo(s).shortLabel)} | 都計:${esc(getUrbanInfo(s).label)}`;
}
function openFeedbackForCurrent() {
  const s = getSelectedSubstation(); resetFeedbackForm();
  if (s) { document.getElementById('fb-sub-filter').value = ''; populateFeedbackSubSelect(s.id); }
  switchTab('feedback');
}
function resetFeedbackForm() {
  document.getElementById('fb-edit-id').value = '';
  document.getElementById('fb-form-title').textContent = '新規 事前相談結果の記録';
  document.getElementById('fb-date').value = new Date().toISOString().slice(0, 10);
  document.getElementById('fb-kw').value = '1990'; document.getElementById('fb-status').value = '検討中';
  document.getElementById('fb-road-m').value = ''; document.getElementById('fb-cost').value = '';
  document.getElementById('fb-months').value = ''; document.getElementById('fb-memo').value = '';
  document.querySelectorAll('input[name="fb-tag"]').forEach(cb => cb.checked = false);
  updateFeedbackSnapshotPreview();
}
function saveFeedbackRecord() {
  const s = substations.find(x => x.id === document.getElementById('fb-sub-select').value);
  if (!s) return showToast('対象変電所を選択してください', true);
  const editId = document.getElementById('fb-edit-id').value;
  const tags = [...document.querySelectorAll('input[name="fb-tag"]:checked')].map(cb => cb.value);
  const existing = editId ? feedbackRecords.find(r => r.recordId === editId) : null;
  const snapshot = existing ? existing.snapshot : {
    bottleneckIndex: getTotalBN(s), gridBottleneckIndex: getGridBN(s),
    m1: getMod(s,'m1'), m2: getMod(s,'m2'), m3: getMod(s,'m3'), m4: getMod(s,'m4'), m6: null,
    infraEvaluated: Boolean(s.infraEvaluated), directHazard: Boolean(s.hazard?.directHazard),
    around1kmFloodPct: s.hazard?.around1kmFloodPct ?? null,
    urbanPlan: s.urbanPlan?.label || '', zoning: s.urbanPlan?.zoning?.name || '', tokyoDistKm: getTokyoDistKm(s),
    m2Status: s.m2Status || '', estForwardMarginMW: s.estForwardMarginMW, upperSiblingCount: s.upperSiblingCount || 1,
    sim2mwNormalExceedHours: s.sim2mw_normal_exceed_hours, modelVersion: payloadMeta.modelVersion || s.modelVersion || '',
    schemaVersion: payloadMeta.schemaVersion || '', snapshotDate: payloadMeta.snapshotDate || new Date().toISOString().slice(0, 10)
  };
  const roadV = document.getElementById('fb-road-m').value, costV = document.getElementById('fb-cost').value, monV = document.getElementById('fb-months').value;
  const rec = {
    recordId: editId || `fb-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
    substationId: s.id, substationName: s.name, pref: s.pref, lat: s.lat, lng: s.lng, coordAccuracy: s.coordAccuracy || '',
    consultDate: document.getElementById('fb-date').value || new Date().toISOString().slice(0, 10),
    requestKw: Number(document.getElementById('fb-kw').value) || 1990, status: document.getElementById('fb-status').value,
    actualRoadDistM: roadV !== '' ? Number(roadV) : null, estCostManYen: costV !== '' ? Number(costV) : null, estLeadMonths: monV !== '' ? Number(monV) : null,
    reasonTags: tags, memo: document.getElementById('fb-memo').value.trim(), snapshot, updatedAt: new Date().toISOString()
  };
  if (existing) { feedbackRecords[feedbackRecords.findIndex(r => r.recordId === editId)] = rec; showToast(`事前相談記録を更新しました（${s.name}）`); }
  else { feedbackRecords.unshift(rec); showToast(`スナップショット付きで保存しました（${s.name}）`); }
  saveFeedbackDB(); resetFeedbackForm(); renderFeedbackView(); renderRankingList();
}
function editFeedbackRecord(recId) {
  const r = feedbackRecords.find(x => x.recordId === recId); if (!r) return;
  document.getElementById('fb-edit-id').value = r.recordId;
  document.getElementById('fb-form-title').textContent = `記録編集：${r.substationName}`;
  document.getElementById('fb-sub-filter').value = ''; populateFeedbackSubSelect(r.substationId);
  document.getElementById('fb-date').value = r.consultDate || ''; document.getElementById('fb-kw').value = r.requestKw ?? 1990;
  document.getElementById('fb-status').value = r.status || '検討中'; document.getElementById('fb-road-m').value = r.actualRoadDistM ?? '';
  document.getElementById('fb-cost').value = r.estCostManYen ?? ''; document.getElementById('fb-months').value = r.estLeadMonths ?? '';
  document.getElementById('fb-memo').value = r.memo || '';
  const tset = new Set(r.reasonTags || []);
  document.querySelectorAll('input[name="fb-tag"]').forEach(cb => cb.checked = tset.has(cb.value));
}
function deleteFeedbackRecord(recId) {
  if (!confirm('この事前相談記録を削除しますか？')) return;
  feedbackRecords = feedbackRecords.filter(x => x.recordId !== recId);
  saveFeedbackDB(); renderFeedbackView(); renderRankingList(); showToast('記録を削除しました');
}
function renderFeedbackView() {
  document.getElementById('fb-cnt-ok').textContent = feedbackRecords.filter(r => r.status === '連系可').length;
  document.getElementById('fb-cnt-cond').textContent = feedbackRecords.filter(r => r.status === '条件付可').length;
  document.getElementById('fb-cnt-ng').textContent = feedbackRecords.filter(r => r.status === '不可').length;
  document.getElementById('fb-cnt-pend').textContent = feedbackRecords.filter(r => r.status === '検討中').length;
  const tagCnt = {};
  feedbackRecords.forEach(r => (r.reasonTags || []).forEach(t => { tagCnt[t] = (tagCnt[t] || 0) + 1; }));
  const tagPairs = Object.entries(tagCnt).sort((a, b) => b[1] - a[1]);
  document.getElementById('fb-tag-summary').innerHTML = tagPairs.length ? tagPairs.map(([t, c]) => `<span class="px-2 py-0.5 rounded bg-white border border-slate-300 font-bold text-navy-900">${esc(t)}: <span class="text-rose-700">${c}件</span></span>`).join('') : '<span class="text-slate-400">まだ真因タグの記録がありません</span>';
  const fSt = document.getElementById('fb-filter-status')?.value || 'all';
  const list = fSt === 'all' ? feedbackRecords : feedbackRecords.filter(r => r.status === fSt);
  const box = document.getElementById('fb-list-container');
  if (!list.length) { box.innerHTML = `<div class="p-8 text-center text-xs text-slate-400 border border-dashed rounded-xl">該当する事前相談記録がありません。</div>`; return; }
  const stCls = st => st === '連系可' ? 'bg-emerald-600 text-white' : (st === '条件付可' ? 'bg-blue-600 text-white' : (st === '不可' ? 'bg-rose-600 text-white' : 'bg-amber-500 text-white'));
  box.innerHTML = list.map(r => {
    const sn = r.snapshot || {};
    return `<div class="bg-white border border-slate-200 rounded-xl p-3 text-xs space-y-1.5 shadow-sm">
      <div class="flex items-start justify-between gap-2">
        <div class="flex items-center gap-1.5 flex-wrap"><span class="px-2 py-0.5 rounded font-extrabold text-[10px] ${stCls(r.status)}">${esc(r.status)}</span><span class="font-mono text-slate-500">${esc(r.consultDate)}</span><span class="font-extrabold text-navy-900">${esc(r.pref)} ${esc(r.substationName)}</span><span class="font-mono text-slate-600">(${r.requestKw}kW)</span></div>
        <div class="flex items-center gap-1 shrink-0"><button onclick="openDiagnose('${esc(r.substationId)}')" class="px-2 py-0.5 rounded bg-slate-100 hover:bg-navy-900 hover:text-white border text-[10px] font-bold">変電所</button><button onclick="editFeedbackRecord('${esc(r.recordId)}')" class="px-2 py-0.5 rounded bg-slate-100 hover:bg-blue-600 hover:text-white border text-[10px] font-bold">編集</button><button onclick="deleteFeedbackRecord('${esc(r.recordId)}')" class="px-2 py-0.5 rounded bg-slate-100 hover:bg-rose-600 hover:text-white border text-[10px] font-bold">削除</button></div>
      </div>
      <div class="flex flex-wrap gap-2 font-mono text-[11px] text-slate-700"><span>工事費: <b>${r.estCostManYen != null ? r.estCostManYen.toLocaleString() + '万円' : '-'}</b></span><span>工期: <b>${r.estLeadMonths != null ? r.estLeadMonths + 'ヶ月' : '-'}</b></span><span>実道路: <b>${r.actualRoadDistM != null ? r.actualRoadDistM + 'm' : '-'}</b></span></div>
      <div class="bg-slate-50 border rounded p-1.5 font-mono text-[10px] text-slate-600">相談時スナップショット: 総合BN=<b>${sn.infraEvaluated === false ? '未審査' : (sn.bottleneckIndex ?? '-')}</b> / 系統BN=<b>${sn.gridBottleneckIndex ?? '-'}</b> (M1:${sn.m1 ?? '-'}/M2:${sn.m2 ?? '-'}/M3:${sn.m3 ?? '-'}/M4:${sn.m4 ?? '-'}) | 空き:${sn.estForwardMarginMW ?? '-'}MW | 版:${esc(sn.modelVersion || '-')}</div>
      ${(r.reasonTags && r.reasonTags.length) ? `<div class="flex flex-wrap gap-1">${r.reasonTags.map(t => `<span class="px-1.5 py-0.5 rounded bg-rose-50 text-rose-800 border border-rose-200 text-[10px] font-bold">${esc(t)}</span>`).join('')}</div>` : ''}
      ${r.memo ? `<div class="text-slate-700 whitespace-pre-wrap">${esc(r.memo)}</div>` : ''}
    </div>`;
  }).join('');
}
function renderSubFeedbackMiniList(s) {
  const box = document.getElementById('diag-sub-fb-list');
  const hits = feedbackRecords.filter(r => r.substationId === s.id || (r.pref === s.pref && r.substationName === s.name));
  if (!hits.length) { box.innerHTML = '<div class="text-slate-400">この変電所の事前相談記録はまだありません。</div>'; return; }
  box.innerHTML = hits.map(r => `<div class="p-2 rounded bg-slate-50 border text-[11px] space-y-0.5"><div class="flex justify-between font-bold"><span>${esc(r.consultDate)} / ${esc(r.status)} (${r.requestKw}kW)</span><span>${r.estCostManYen != null ? r.estCostManYen + '万円' : '-'} / ${r.estLeadMonths != null ? r.estLeadMonths + 'ヶ月' : '-'}</span></div><div class="text-slate-600">${esc((r.reasonTags || []).join('・') || '真因タグなし')} ${esc(r.memo || '')}</div></div>`).join('');
}
function exportFeedbackJSON() {
  const blob = new Blob([JSON.stringify({ exportedAt: new Date().toISOString(), count: feedbackRecords.length, records: feedbackRecords }, null, 2)], { type: 'application/json' });
  const a = document.createElement('a'); a.href = URL.createObjectURL(blob); a.download = `gridscout_feedback_${new Date().toISOString().slice(0, 10)}.json`; a.click();
  showToast(`フィードバックDB（${feedbackRecords.length}件）をJSON出力しました`);
}
function importFeedbackJSON(ev) {
  const f = ev.target.files?.[0]; if (!f) return;
  const rd = new FileReader();
  rd.onload = e => {
    try {
      const parsed = JSON.parse(e.target.result), arr = Array.isArray(parsed) ? parsed : (parsed.records || []);
      if (!Array.isArray(arr)) throw new Error('配列形式ではありません');
      const byId = new Map(feedbackRecords.map(r => [r.recordId, r])); let added = 0;
      arr.forEach(item => {
        if (!item || !item.substationName) return;
        const rid = item.recordId || `fb-imp-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`;
        item.recordId = rid; if (!byId.has(rid)) added++; byId.set(rid, item);
      });
      feedbackRecords = [...byId.values()].sort((a, b) => String(b.consultDate || '').localeCompare(String(a.consultDate || '')));
      saveFeedbackDB(); renderFeedbackView(); renderRankingList();
      showToast(`JSONインポート完了（新規追加 ${added}件 / 合計 ${feedbackRecords.length}件）`);
    } catch (err) { showToast('JSON読込エラー: ' + err.message, true); }
  };
  rd.readAsText(f, 'utf-8'); ev.target.value = '';
}
function exportFeedbackCSV() {
  const hd = ['相談日','都県','変電所名','申込kW','結果','概算工事費(万円)','工期(ヶ月)','実道路(m)','NG真因タグ','メモ','総合BN','系統BN','M1','M2','M3','M4','厳格空きMW','モデル版','スナップショット日'];
  const rows = feedbackRecords.map(r => {
    const sn = r.snapshot || {};
    return [r.consultDate, r.pref, r.substationName, r.requestKw, r.status, r.estCostManYen ?? '', r.estLeadMonths ?? '', r.actualRoadDistM ?? '', (r.reasonTags || []).join('|'), (r.memo || '').replace(/\n/g, ' '), sn.bottleneckIndex ?? '', sn.gridBottleneckIndex ?? '', sn.m1 ?? '', sn.m2 ?? '', sn.m3 ?? '', sn.m4 ?? '', sn.estForwardMarginMW ?? '', sn.modelVersion ?? '', sn.snapshotDate ?? ''].map(v => `"${String(v ?? '').replace(/"/g, '""')}"`).join(',');
  });
  const a = document.createElement('a'); a.href = URL.createObjectURL(new Blob(['\uFEFF' + [hd.join(','), ...rows].join('\n')], { type: 'text/csv;charset=utf-8;' })); a.download = `gridscout_feedback_${new Date().toISOString().slice(0, 10)}.csv`; a.click();
}
function exportFilteredCSV() {
  const hd = ['順位','東京駅距離km','直下ハザード','直下ハザード詳細','周囲1km浸水率%','都市計画区分','都市計画区域名','用途地域','周辺1.6km工業系','総合BN','系統BN','立地審査済','律速軸','律速理由','M1','M2','M3通信道路','M4工業平地','M2状態','座標確度','主都県','供給対象都県','変電所名','周辺自治体','バンク','単機MW','運用MW','厳格空きMW','発電空MW','N-1空きMW','N-1余力状況','光幹線km','外周主要方位','外周全公道方位','生活道1km(km)','生活道500m(km)','住宅地率%','市街地キャップ','平地開発度','森林率%','純工業面積ha','工業建物','眠れる容量','+2MW通常超過h','+2MW_80%超h','+2MW最小残MW','上位兄弟数','上位設備','緯度','経度'];
  const rows = lastResults.map((s, i) => {
    const im = s.infraMetrics || {}, ui = getUrbanInfo(s), zi = getZoningInfo(s), hi = getHazardInfo(s), n1i = getN1MarginInfo(s);
    return [i + 1, getTokyoDistKm(s) ?? '', hi.directHazard ? 'NG' : (hi.hasData ? '安全' : ''), hi.directReasons.join('･'), hi.around1kmFloodPct ?? '', ui.hasData ? ui.label : '', ui.zoneName, zi.hasData ? zi.name : '', zi.nearbyIndustrialNames.join('･'), getTotalBN(s), getGridBN(s), s.infraEvaluated ? 'YES' : 'NO', s.bottleneckModule || '', s.bottleneckReason || '', getMod(s,'m1') ?? '', getMod(s,'m2') ?? '', getMod(s,'m3') ?? '', getMod(s,'m4') ?? '', s.m2Status || '', s.coordAccuracy || '', s.pref, (Array.isArray(s.servedPrefs) ? s.servedPrefs.join('･') : s.pref), s.name, s.nearestCity || '', s.bankCount, s.unitBankCapMW, s.opCapacity, s.estForwardMarginMW, s.genAvailable, s.n1MarginMW ?? '', n1i.csvLabel, im.nearestFiberBackboneKm ?? '', im.majorRoadDirections8 ?? '', im.allRoadDirections8 ?? '', im.resRoad1kmKm ?? '', im.resRoad500mKm ?? '', im.residentialPct ?? '', im.urbanCapLevel ?? '', im.flatDevIndex ?? '', im.forestRatioPct ?? '', im.industrialAreaHa ?? '', im.industrialBldgCount ?? '', im.sleepingCapacitySignal ? 'YES' : 'NO', s.sim2mw_normal_exceed_hours ?? '', s.sim2mw_over80_hours ?? '', s.sim2mw_min_margin_mw ?? '', s.upperSiblingCount ?? 1, getUpperDisp(s), s.lat, s.lng].map(v => `"${String(v ?? '').replace(/"/g, '""')}"`).join(',');
  });
  const a = document.createElement('a'); a.href = URL.createObjectURL(new Blob(['\uFEFF' + [hd.join(','), ...rows].join('\n')], { type: 'text/csv;charset=utf-8;' })); a.download = `tepco_v67_${scoreMode}_${document.getElementById('q-min-score').value}pts.csv`; a.click();
}

function loadSampleFlowCSV() {
  document.getElementById('flow-op-cap').value = 59;
  const rows = ['日時,潮流実績(MW)'];
  for (let m = 1; m <= 12; m++) {
    const mm = String(m).padStart(2, '0');
    rows.push(`2025/${mm}/15 03:00,${(18.5 + (m <= 2 || m === 12 ? 3 : 0)).toFixed(1)}`, `2025/${mm}/15 12:00,${(-(m >= 4 && m <= 5 ? 49.5 : 38)).toFixed(1)}`, `2025/${mm}/15 15:00,${(m >= 7 && m <= 9 ? 34.2 : 25).toFixed(1)}`);
  }
  document.getElementById('flow-csv-text').value = rows.join('\n');
  analyzeFlowCSV();
}
function analyzeFlowCSV() {
  const raw = document.getElementById('flow-csv-text').value.trim(); if (!raw) return;
  const op = parseFloat(document.getElementById('flow-op-cap').value) || 59, mul = document.getElementById('flow-sign').value === 'positive' ? 1 : -1;
  let maxF = 0, maxR = 0; const mF = Array(12).fill(0), mR = Array(12).fill(0);
  raw.split(/\r?\n/).forEach(l => {
    const c = l.split(/[,\t]/); if (c.length < 2) return;
    const v = parseFloat(c[c.length - 1]) * mul; if (isNaN(v)) return;
    const mm = c[0].match(/[\/\-](\d{1,2})[\/\-]/), mo = mm ? Math.min(12, Math.max(1, parseInt(mm[1], 10))) : 1;
    if (v > maxF) maxF = v; if (v < 0 && -v > maxR) maxR = -v;
    if (v > mF[mo - 1]) mF[mo - 1] = v; if (v < 0 && -v > mR[mo - 1]) mR[mo - 1] = -v;
  });
  document.getElementById('res-max-forward').textContent = `${maxF.toFixed(1)} MW`;
  document.getElementById('res-forward-margin').textContent = `${Math.max(0, op - maxF).toFixed(1)} MW`;
  document.getElementById('res-max-reverse').textContent = `${maxR.toFixed(1)} MW`;
  if (flowChart) flowChart.destroy();
  flowChart = new Chart(document.getElementById('flowChart'), {
    type: 'bar',
    data: { labels: ['1月','2月','3月','4月','5月','6月','7月','8月','9月','10月','11月','12月'], datasets: [{ label: '最大順潮流(MW)', data: mF, backgroundColor: '#ef4444' }, { label: '最大逆潮流(MW・下向)', data: mR.map(v => -v), backgroundColor: '#3b82f6' }, { label: '運用容量(MW)', data: Array(12).fill(op), type: 'line', borderColor: '#dc2626', borderDash: [5, 5], pointRadius: 0 }] },
    options: { responsive: true, maintainAspectRatio: false }
  });
}

function switchTab(t) {
  ['search', 'diagnose', 'feedback', 'flow'].forEach(k => {
    document.getElementById(`view-${k}`).classList.toggle('hidden', k !== t);
    const b = document.getElementById(`nav-${k}`);
    if (k === t) { b.classList.add('bg-emerald-600', 'text-white'); b.classList.remove('text-slate-300'); }
    else { b.classList.remove('bg-emerald-600', 'text-white'); b.classList.add('text-slate-300'); }
  });
  if (t === 'search') { executeSearch(false); setTimeout(() => mapInstance && mapInstance.invalidateSize(), 60); }
  if (t === 'diagnose') renderDiagnose();
  if (t === 'feedback') { populateFeedbackSubSelect(); renderFeedbackView(); }
}

document.addEventListener('DOMContentLoaded', () => {
  loadFeedbackDB(); loadZoneFeedbackDB(); initFeedbackTagCheckboxes(); resetFeedbackForm();
  renderTokyoDistControls(); switchTab('search'); reloadLatestJson(false);
});
// === END: app.js ===

/* ==================== 変電所名ダイレクト検索（全件・フィルタ貫通ジャンプ） ==================== */
let directSearchHits = [];

function onDirectSubSearchInput(rawVal) {
  const box = document.getElementById('direct-sub-results');
  if (!box) return;
  const q = String(rawVal || '').trim().toLowerCase();
  if (!q) {
    directSearchHits = [];
    box.classList.add('hidden');
    box.innerHTML = '';
    return;
  }
  const tokens = q.split(/\s+/).filter(Boolean);
  const scored = [];
  for (const s of substations) {
    const noStr = String(s.substationNo || '').toLowerCase();
    const nmStr = String(s.name || '').toLowerCase();
    const prefStr = String(s.pref || '').toLowerCase();
    const muniStr = String(s.municipality || s.nearestCity || '').toLowerCase();
    const hay = `${noStr} ${nmStr} ${prefStr} ${muniStr}`;
    if (!tokens.every(tk => hay.includes(tk))) continue;
    let prio = 3;
    if (nmStr === q || nmStr === q + '変電所' || noStr === q) prio = 0;
    else if (nmStr.startsWith(q) || noStr.startsWith(q)) prio = 1;
    else if (nmStr.includes(q)) prio = 2;
    scored.push({ s, prio });
  }
  scored.sort((a, b) => a.prio - b.prio || (getTotalBN(b.s) - getTotalBN(a.s)) || (getGridBN(b.s) - getGridBN(a.s)));
  directSearchHits = scored.slice(0, 25).map(x => x.s);

  if (!directSearchHits.length) {
    box.innerHTML = `<div class="p-3 text-xs text-slate-500 text-center">「${esc(rawVal)}」に一致する変電所が見つかりませんでした（全${substations.length}件検索）</div>`;
    box.classList.remove('hidden');
    return;
  }
  box.innerHTML = directSearchHits.map(s => {
    const tBn = getTotalBN(s), gBn = getGridBN(s), rk = getRankFromBN(s.infraEvaluated ? tBn : gBn);
    const hi = typeof getHazardInfo === 'function' ? getHazardInfo(s) : null;
    const n1i = typeof getN1MarginInfo === 'function' ? getN1MarginInfo(s) : null;
    const bz = typeof getKepcoBessInfo === 'function' ? getKepcoBessInfo(s) : null;
    const inCur = lastResults.some(x => x.id === s.id);
    return `<div onclick="jumpToSubstationDirect('${esc(s.id)}', false)" class="px-3 py-2 hover:bg-emerald-50 cursor-pointer flex items-center justify-between gap-2 text-xs">
      <div class="flex items-center gap-1.5 flex-wrap min-w-0">
        <span class="px-1.5 py-0.5 rounded font-mono font-extrabold text-[10px] ${s.infraEvaluated ? rankBadgeCls(rk) : 'bg-slate-600 text-amber-200'}">${s.infraEvaluated ? `${rk}/${tBn}` : `系${gBn}`}</span>
        ${s.substationNo ? `<span class="px-1.5 py-0.5 rounded bg-slate-200 text-slate-800 font-mono text-[10px] font-bold">${esc(s.substationNo)}</span>` : ''}
        <span class="font-bold text-navy-900">${esc(s.name)}</span>
        <span class="text-[11px] text-slate-600">${esc(s.pref)} ${esc(s.municipality || s.nearestCity || '')}</span>
        ${bz && bz.status !== 'unknown' ? `<span class="px-1.5 py-0.5 rounded border text-[10px] font-bold ${bz.badgeCls}">${esc(bz.shortLabel)}</span>` : ''}
        ${hi && hi.directHazard ? `<span class="px-1.5 py-0.5 rounded border text-[10px] font-bold ${hi.badgeCls}">🌊直下ハザード</span>` : ''}
        ${n1i && n1i.isZero ? `<span class="px-1.5 py-0.5 rounded border text-[10px] font-bold ${n1i.badgeCls}">${esc(n1i.shortLabel)}</span>` : ''}
        ${!inCur ? `<span class="px-1.5 py-0.5 rounded bg-slate-100 text-slate-500 text-[10px]">フィルタ外</span>` : ''}
      </div>
      <div class="flex items-center gap-1 shrink-0">
        <button type="button" onclick="event.stopPropagation();jumpToSubstationDirect('${esc(s.id)}', false)" class="px-2 py-1 rounded bg-emerald-600 hover:bg-emerald-500 text-white text-[10px] font-bold">地図へ</button>
        <button type="button" onclick="event.stopPropagation();jumpToSubstationDirect('${esc(s.id)}', true)" class="px-2 py-1 rounded bg-navy-900 hover:bg-slate-700 text-white text-[10px] font-bold">詳細検算</button>
      </div>
    </div>`;
  }).join('');
  box.classList.remove('hidden');
}

function onDirectSubSearchKeydown(ev) {
  if (ev.key === 'Enter' && directSearchHits.length > 0) {
    ev.preventDefault();
    jumpToSubstationDirect(directSearchHits[0].id, false);
  } else if (ev.key === 'Escape') {
    clearDirectSubSearch();
  }
}

function clearDirectSubSearch() {
  const inp = document.getElementById('direct-sub-search');
  const box = document.getElementById('direct-sub-results');
  if (inp) inp.value = '';
  if (box) { box.classList.add('hidden'); box.innerHTML = ''; }
  directSearchHits = [];
}

function jumpToSubstationDirect(subId, goDiagnose = false) {
  const s = substations.find(x => x.id === subId);
  if (!s) return;
  const box = document.getElementById('direct-sub-results');
  if (box) box.classList.add('hidden');
  const inp = document.getElementById('direct-sub-search');
  if (inp) inp.value = s.name;

  // 検索した変電所を先頭へ配置（フィルタ除外・120件以降にある場合も地図＆右リスト先頭に必ず表示）
  lastResults = [s, ...lastResults.filter(x => x.id !== subId)];
  const badge = document.getElementById('map-hit-badge');
  if (badge) badge.textContent = `${lastResults.length}件`;
  selectedId = subId;
  if (goDiagnose) {
    openDiagnose(subId);
  } else {
    switchTab('search');
    focusSubstation(subId, true);
    const rankBox = document.getElementById('ranking-list');
    if (rankBox) rankBox.scrollTop = 0;
    const anchor = document.getElementById('results-anchor');
    if (anchor) anchor.scrollIntoView({ behavior: 'smooth', block: 'start' });
    showToast(`🔍 ${s.name}（${s.pref}）へジャンプしました`);
  }
}

document.addEventListener('click', (e) => {
  const inp = document.getElementById('direct-sub-search');
  const box = document.getElementById('direct-sub-results');
  if (!inp || !box) return;
  if (!inp.contains(e.target) && !box.contains(e.target)) box.classList.add('hidden');
});

/* ==================== ピンポイント非農地ゾーン解析（クラウド直接投入・Antigravityトークン0消費） ==================== */
const PINPOINT_GH_REPO = '875tokaemta/gridscout-tepco';
const PINPOINT_GH_WF = 'scout_zones.yml';
const PINPOINT_PAT_KEY = 'gridscout_gh_actions_pat_v1';
let pinpointScoutQueue = [];

function addSubToPinpointQueue(name) {
  const nm = String(name || '').trim();
  if (nm && !pinpointScoutQueue.includes(nm)) pinpointScoutQueue.push(nm);
}
function removeSubFromPinpointQueue(name) {
  pinpointScoutQueue = pinpointScoutQueue.filter(x => x !== name);
  renderPinpointScoutModalBody();
}
function clearPinpointQueue() {
  pinpointScoutQueue = [];
  renderPinpointScoutModalBody();
}
function ensurePinpointModal() {
  let m = document.getElementById('pinpoint-scout-modal');
  if (m) return m;
  m = document.createElement('div');
  m.id = 'pinpoint-scout-modal';
  m.className = 'hidden fixed inset-0 z-[9990] bg-slate-900/60 backdrop-blur-[1px] flex items-center justify-center p-4';
  m.addEventListener('click', (e) => { if (e.target === m) closePinpointScoutModal(); });
  m.innerHTML = `<div class="bg-white rounded-2xl shadow-2xl border border-slate-200 max-w-xl w-full overflow-hidden">
    <div class="px-4 py-3 bg-navy-900 text-white flex items-center justify-between gap-2">
      <div class="font-extrabold text-sm">🛰 ピンポイント非農地ゾーン解析（GitHubクラウド＋AI Studio API）</div>
      <button type="button" onclick="closePinpointScoutModal()" class="text-slate-300 hover:text-white text-lg font-bold leading-none px-1">&times;</button>
    </div>
    <div id="pinpoint-scout-body" class="p-4 space-y-3 text-xs"></div>
  </div>`;
  document.body.appendChild(m);
  return m;
}
function openPinpointScoutModal(subId) {
  const s = substations.find(x => x.id === subId) || getSelectedSubstation();
  if (s && s.name) addSubToPinpointQueue(s.name);
  const m = ensurePinpointModal();
  renderPinpointScoutModalBody();
  m.classList.remove('hidden');
}
function closePinpointScoutModal() {
  const m = document.getElementById('pinpoint-scout-modal');
  if (m) m.classList.add('hidden');
}
function renderPinpointScoutModalBody() {
  const body = document.getElementById('pinpoint-scout-body');
  if (!body) return;
  const savedPat = localStorage.getItem(PINPOINT_PAT_KEY) || '';
  const listStr = pinpointScoutQueue.join(',');
  const chips = pinpointScoutQueue.length
    ? pinpointScoutQueue.map(nm => `<span class="inline-flex items-center gap-1 px-2 py-1 rounded-lg bg-lime-100 text-lime-950 border border-lime-400 font-bold">${esc(nm)}<button type="button" onclick="removeSubFromPinpointQueue('${esc(nm)}')" class="text-rose-700 hover:text-rose-900 font-black ml-0.5">&times;</button></span>`).join('')
    : '<span class="text-slate-400">変電所が選択されていません</span>';
  body.innerHTML = `
    <div class="bg-emerald-50 border border-emerald-200 rounded-xl p-2.5 text-[11px] text-emerald-950 leading-relaxed">
      <b>Antigravityトークン0消費：</b>GitHub Actions上の無料クラウド＋登録済AI Studioキー(<code>GEMINI_API_KEY</code>)だけで、非線引き/工業域の🟢非農地抽出＆衛星AI判定を実行し自動反映します（1変電所あたり約3〜5分）。
    </div>
    <div class="space-y-1.5">
      <div class="flex items-center justify-between">
        <span class="font-bold text-navy-900">解析対象キュー（${pinpointScoutQueue.length}件・複数まとめて投入可）</span>
        ${pinpointScoutQueue.length ? `<button type="button" onclick="clearPinpointQueue()" class="text-[11px] text-rose-600 hover:underline font-bold">全クリア</button>` : ''}
      </div>
      <div class="flex flex-wrap gap-1.5 p-2 rounded-lg bg-slate-50 border border-slate-200 min-h-[38px]">${chips}</div>
      <input id="pinpoint-targets-input" type="text" value="${esc(listStr)}" oninput="pinpointScoutQueue=this.value.split(',').map(x=>x.trim()).filter(Boolean)" placeholder="変電所名をカンマ区切りで入力（例: 関城変電所,筑波変電所）" class="w-full px-2.5 py-1.5 rounded-lg border border-slate-300 font-mono text-xs" />
    </div>
    <div class="grid grid-cols-1 sm:grid-cols-2 gap-2">
      <button type="button" onclick="copyAndOpenGitHubScout()" class="px-3 py-2 rounded-xl bg-navy-900 hover:bg-slate-700 text-white font-extrabold text-xs">📋 名前コピー＆GitHub実行画面を開く</button>
      <button type="button" onclick="dispatchPinpointScoutDirect(false)" class="px-3 py-2 rounded-xl bg-emerald-600 hover:bg-emerald-500 text-white font-extrabold text-xs">🚀 画面から1クリック直接起動</button>
    </div>
    <div class="flex items-center justify-between gap-2 pt-1 border-t border-slate-200">
      <button type="button" onclick="dispatchPinpointScoutDirect(true)" class="px-3 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white font-bold text-[11px]">⚡ 未解析の上位12件を自動解析(AUTO)</button>
      <a href="https://github.com/${PINPOINT_GH_REPO}/actions/workflows/${PINPOINT_GH_WF}" target="_blank" rel="noopener" class="text-[11px] text-blue-700 hover:underline font-bold">実行履歴(Actions)を見る →</a>
    </div>
    <details class="bg-slate-50 border border-slate-200 rounded-xl p-2.5" ${savedPat ? '' : ''}>
      <summary class="cursor-pointer font-bold text-slate-700 text-[11px]">🔑 1クリック直接起動用のGitHubトークン設定（${savedPat ? '設定済 ✓' : '未設定・任意'}）</summary>
      <div class="mt-2 space-y-1.5 text-[11px] text-slate-600">
        <div>GitHubの Fine-grained PAT（<code>Actions: Read and write</code> のみ付与）をこのブラウザに保存すると、「🚀直接起動」ボタンだけで実行できます（外部送信やリポジトリ保存は一切されません）。</div>
        <div class="flex items-center gap-1.5">
          <input id="pinpoint-pat-input" type="password" value="${esc(savedPat)}" placeholder="github_pat_..." class="flex-1 px-2 py-1 rounded border border-slate-300 bg-white font-mono text-xs" />
          <button type="button" onclick="savePinpointPat()" class="px-2.5 py-1 rounded bg-slate-800 hover:bg-slate-700 text-white font-bold">保存</button>
          ${savedPat ? `<button type="button" onclick="clearPinpointPat()" class="px-2 py-1 rounded bg-rose-100 text-rose-800 border border-rose-300 font-bold">削除</button>` : ''}
        </div>
      </div>
    </details>
    <div id="pinpoint-dispatch-status" class="text-[11px] font-bold text-slate-700"></div>`;
}
function savePinpointPat() {
  const v = (document.getElementById('pinpoint-pat-input')?.value || '').trim();
  if (!v) return showToast('トークンを入力してください', true);
  localStorage.setItem(PINPOINT_PAT_KEY, v);
  showToast('GitHubトークンをこのブラウザに保存しました');
  renderPinpointScoutModalBody();
}
function clearPinpointPat() {
  localStorage.removeItem(PINPOINT_PAT_KEY);
  showToast('保存済みトークンを削除しました');
  renderPinpointScoutModalBody();
}
function copyAndOpenGitHubScout() {
  const val = (document.getElementById('pinpoint-targets-input')?.value || '').trim() || 'AUTO';
  copyTextSafe(val, `「${val}」をコピーしました。開いたGitHub画面で Run workflow に貼り付けて実行してください`);
  window.open(`https://github.com/${PINPOINT_GH_REPO}/actions/workflows/${PINPOINT_GH_WF}`, '_blank', 'noopener');
}
async function dispatchPinpointScoutDirect(isAuto) {
  const st = document.getElementById('pinpoint-dispatch-status');
  const pat = (localStorage.getItem(PINPOINT_PAT_KEY) || '').trim();
  const targets = isAuto ? 'AUTO' : ((document.getElementById('pinpoint-targets-input')?.value || '').trim());
  if (!targets) return showToast('解析する変電所名を入れてください', true);
  if (!pat) {
    if (st) st.innerHTML = '<span class="text-amber-800">※1クリック直接起動には下の「🔑トークン設定」が必要です（未設定でも左の「📋コピー＆GitHub画面を開く」からすぐ実行できます）。</span>';
    return;
  }
  if (st) st.textContent = 'GitHub Actionsへ起動リクエスト送信中...';
  try {
    const res = await fetch(`https://api.github.com/repos/${PINPOINT_GH_REPO}/actions/workflows/${PINPOINT_GH_WF}/dispatches`, {
      method: 'POST',
      headers: { 'Accept': 'application/vnd.github+json', 'Authorization': `Bearer ${pat}`, 'Content-Type': 'application/json' },
      body: JSON.stringify({ ref: 'main', inputs: { target_substations: targets, auto_next_count: '12', batch_size: '4', enable_vision: true, force_refresh_vision: false } })
    });
    if (!res.ok) {
      const errTxt = await res.text();
      throw new Error(`HTTP ${res.status}: ${errTxt.slice(0, 120)}`);
    }
    if (st) st.innerHTML = `<span class="text-emerald-700">✅ クラウド解析を起動しました！（対象: ${esc(targets)}）完了後（約5分〜）に画面をリロードしてください。</span>`;
    showToast(`🚀 クラウド解析を起動しました（${targets}）`);
    if (!isAuto) pinpointScoutQueue = [];
  } catch (e) {
    if (st) st.innerHTML = `<span class="text-rose-700">起動エラー: ${esc(e.message)}</span>`;
    showToast('クラウド起動エラー: ' + e.message, true);
  }
}

/* ==================== 地図上ペン書込＆メモ付箋ツール（地理座標連動・ローカル保存） ==================== */
const MAP_DRAW_STORAGE_KEY = 'gridscout_map_drawings_tepco_v1';
let mapPenActive = false;
let mapPenTool = 'pen'; // 'pen' | 'memo'
let mapPenColor = '#ef4444';
let mapPenWeight = 5;
let mapDrawVisible = true;
let mapDrawLayer = null;
let mapDrawItems = []; // [{ type:'stroke', color, weight, pts:[[lat,lng],...] } | { type:'memo', color, lat, lng, text }]
let __penDrawing = false;
let __penActivePts = [];
let __penLiveShadow = null;
let __penLiveLine = null;
let __penPointerBound = false;

function loadMapDrawings() {
  try {
    const raw = localStorage.getItem(MAP_DRAW_STORAGE_KEY);
    const arr = raw ? JSON.parse(raw) : [];
    mapDrawItems = Array.isArray(arr) ? arr : [];
  } catch {
    mapDrawItems = [];
  }
}
function saveMapDrawings() {
  try { localStorage.setItem(MAP_DRAW_STORAGE_KEY, JSON.stringify(mapDrawItems)); } catch {}
}
function initMapPenLayer() {
  if (!mapInstance) return;
  if (!mapInstance.getPane('drawPane')) {
    mapInstance.createPane('drawPane');
    const dp = mapInstance.getPane('drawPane');
    dp.style.zIndex = 650;
  }
  if (!mapDrawLayer) {
    mapDrawLayer = L.layerGroup().addTo(mapInstance);
  }
  loadMapDrawings();
  bindMapPenPointerEvents();
  renderMapDrawings();
  renderMapPenToolbar();
}
function bindMapPenPointerEvents() {
  if (__penPointerBound || !mapInstance) return;
  const container = mapInstance.getContainer();
  if (!container) return;
  __penPointerBound = true;

  const isControlTarget = (ev) => Boolean(ev.target && ev.target.closest && ev.target.closest('.leaflet-control, #map-pen-floating-bar, button, input, a'));

  container.addEventListener('pointerdown', (ev) => {
    if (!mapPenActive || ev.button === 2 || isControlTarget(ev)) return;
    ev.preventDefault();
    ev.stopPropagation();
    const ll = mapInstance.mouseEventToLatLng(ev);
    if (!ll) return;
    if (mapPenTool === 'memo') {
      const txt = window.prompt('地図に貼るメモを入力（例：ここ進入路OK / 地権者A / AI見逃し土地）', '');
      if (txt && txt.trim()) {
        mapDrawItems.push({ type: 'memo', color: mapPenColor, lat: Number(ll.lat.toFixed(6)), lng: Number(ll.lng.toFixed(6)), text: txt.trim() });
        saveMapDrawings();
        mapDrawVisible = true;
        renderMapDrawings();
        renderMapPenToolbar();
        showToast(`📌 メモ「${txt.trim()}」を配置しました`);
      }
      return;
    }
    __penDrawing = true;
    __penActivePts = [[Number(ll.lat.toFixed(6)), Number(ll.lng.toFixed(6))]];
    try { container.setPointerCapture(ev.pointerId); } catch {}
    if (__penLiveShadow) mapDrawLayer.removeLayer(__penLiveShadow);
    if (__penLiveLine) mapDrawLayer.removeLayer(__penLiveLine);
    __penLiveShadow = L.polyline(__penActivePts, { color: '#0f172a', weight: mapPenWeight + 3, opacity: 0.45, lineCap: 'round', lineJoin: 'round', pane: 'drawPane', interactive: false }).addTo(mapDrawLayer);
    __penLiveLine = L.polyline(__penActivePts, { color: mapPenColor, weight: mapPenWeight, opacity: 0.96, lineCap: 'round', lineJoin: 'round', pane: 'drawPane', interactive: false }).addTo(mapDrawLayer);
  }, { passive: false });

  container.addEventListener('pointermove', (ev) => {
    if (!__penDrawing || !mapPenActive) return;
    ev.preventDefault();
    const ll = mapInstance.mouseEventToLatLng(ev);
    if (!ll) return;
    const pt = [Number(ll.lat.toFixed(6)), Number(ll.lng.toFixed(6))];
    const prev = __penActivePts[__penActivePts.length - 1];
    if (prev && Math.abs(prev[0] - pt[0]) < 0.00001 && Math.abs(prev[1] - pt[1]) < 0.00001) return;
    __penActivePts.push(pt);
    if (__penLiveShadow) __penLiveShadow.setLatLngs(__penActivePts);
    if (__penLiveLine) __penLiveLine.setLatLngs(__penActivePts);
  }, { passive: false });

  const finishStroke = () => {
    if (!__penDrawing) return;
    __penDrawing = false;
    if (__penActivePts.length === 1) {
      const p = __penActivePts[0];
      __penActivePts.push([p[0] + 0.00001, p[1] + 0.00001]);
    }
    if (__penActivePts.length >= 2) {
      mapDrawItems.push({ type: 'stroke', color: mapPenColor, weight: mapPenWeight, pts: __penActivePts });
      saveMapDrawings();
      mapDrawVisible = true;
    }
    __penActivePts = [];
    __penLiveShadow = null;
    __penLiveLine = null;
    renderMapDrawings();
    renderMapPenToolbar();
  };
  container.addEventListener('pointerup', finishStroke);
  container.addEventListener('pointercancel', finishStroke);

  document.addEventListener('keydown', (ev) => {
    if (!mapPenActive) return;
    if (ev.key === 'Escape') {
      toggleMapPenMode(false);
    } else if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === 'z') {
      ev.preventDefault();
      undoMapDrawing();
    }
  });
}
function renderMapDrawings() {
  if (!mapDrawLayer) return;
  mapDrawLayer.clearLayers();
  if (!mapDrawVisible) return;
  mapDrawItems.forEach((it, idx) => {
    if (it.type === 'stroke' && Array.isArray(it.pts) && it.pts.length >= 2) {
      L.polyline(it.pts, { color: '#0f172a', weight: (it.weight || 5) + 3, opacity: 0.45, lineCap: 'round', lineJoin: 'round', pane: 'drawPane', interactive: false }).addTo(mapDrawLayer);
      L.polyline(it.pts, { color: it.color || '#ef4444', weight: it.weight || 5, opacity: 0.96, lineCap: 'round', lineJoin: 'round', pane: 'drawPane', interactive: false }).addTo(mapDrawLayer);
    } else if (it.type === 'memo' && it.lat != null && it.lng != null) {
      const col = it.color || '#ef4444';
      const txtCol = (col === '#facc15' || col === '#ffffff') ? '#0f172a' : '#ffffff';
      const icon = L.divIcon({
        className: '',
        html: `<div style="display:inline-flex;align-items:center;gap:3px;padding:2px 7px;border-radius:8px;background:${col};color:${txtCol};border:2px solid #0f172a;font-size:11px;font-weight:900;white-space:nowrap;box-shadow:0 2px 6px rgba(0,0,0,0.45);">📌 ${esc(it.text)}</div>`,
        iconSize: [0, 0], iconAnchor: [12, 12]
      });
      L.marker([it.lat, it.lng], { icon, pane: 'drawPane' })
        .bindTooltip(`<b>📌 ${esc(it.text)}</b><br>座標: ${it.lat}, ${it.lng}<br><span style="font-size:10px;color:#64748b;">右クリックでこのメモを削除</span>`, { direction: 'top' })
        .on('contextmenu', () => {
          mapDrawItems.splice(idx, 1);
          saveMapDrawings();
          renderMapDrawings();
          renderMapPenToolbar();
          showToast('メモを削除しました');
        })
        .addTo(mapDrawLayer);
    }
  });
}
function toggleMapPenMode(forceState = null) {
  initMap();
  initMapPenLayer();
  mapPenActive = (forceState !== null) ? Boolean(forceState) : !mapPenActive;
  const container = mapInstance ? mapInstance.getContainer() : null;
  if (mapInstance) {
    if (mapPenActive) {
      mapInstance.dragging.disable();
      mapInstance.doubleClickZoom.disable();
      if (container) { container.style.cursor = 'crosshair'; container.style.touchAction = 'none'; }
      mapDrawVisible = true;
      renderMapDrawings();
      showToast('✏ ペン書込ON：地図上をドラッグでマークを描けます（終了時は「ペン: ON」を押すかEsc）');
    } else {
      __penDrawing = false;
      mapInstance.dragging.enable();
      mapInstance.doubleClickZoom.enable();
      if (container) { container.style.cursor = ''; container.style.touchAction = ''; }
    }
  }
  syncMapPenBtn();
  renderMapPenToolbar();
}
function syncMapPenBtn() {
  const b = document.getElementById('btn-map-pen');
  if (!b) return;
  const cnt = mapDrawItems.length;
  b.textContent = mapPenActive ? `✏ ペン: ON${cnt ? ` (${cnt})` : ''}` : `✏ ペン: OFF${cnt ? ` (${cnt})` : ''}`;
  b.className = mapPenActive
    ? 'text-[11px] px-2.5 py-1 rounded bg-rose-600 hover:bg-rose-500 border border-rose-300 font-extrabold text-white shadow'
    : 'text-[11px] px-2.5 py-1 rounded bg-slate-800 hover:bg-slate-700 border border-slate-600 font-bold text-amber-200';
}
function setMapPenTool(t) { mapPenTool = t; renderMapPenToolbar(); }
function setMapPenColor(c) { mapPenColor = c; renderMapPenToolbar(); }
function setMapPenWeight(w) { mapPenWeight = w; renderMapPenToolbar(); }
function toggleMapDrawVisibility() {
  mapDrawVisible = !mapDrawVisible;
  renderMapDrawings();
  renderMapPenToolbar();
}
function undoMapDrawing() {
  if (!mapDrawItems.length) return;
  mapDrawItems.pop();
  saveMapDrawings();
  renderMapDrawings();
  syncMapPenBtn();
  renderMapPenToolbar();
}
function clearMapDrawings() {
  if (!mapDrawItems.length) return;
  if (!confirm(`地図上のペン書込・メモ（計${mapDrawItems.length}件）をすべて消去しますか？`)) return;
  mapDrawItems = [];
  saveMapDrawings();
  renderMapDrawings();
  syncMapPenBtn();
  renderMapPenToolbar();
  showToast('地図上の書込をすべて消去しました');
}
function copyLastMapDrawingCoord() {
  if (!mapDrawItems.length) return showToast('まだ書込がありません', true);
  const last = mapDrawItems[mapDrawItems.length - 1];
  let lat, lng;
  if (last.type === 'memo') {
    lat = last.lat; lng = last.lng;
  } else if (Array.isArray(last.pts) && last.pts.length) {
    lat = last.pts.reduce((a, p) => a + p[0], 0) / last.pts.length;
    lng = last.pts.reduce((a, p) => a + p[1], 0) / last.pts.length;
  } else return;
  const s = getSelectedSubstation();
  const label = s ? `${s.name}周辺 ` : '';
  const txt = `${label}${lat.toFixed(6)}, ${lng.toFixed(6)}`;
  copyTextSafe(txt, `直近マークの中心座標をコピーしました：${txt}`);
}
function renderMapPenToolbar() {
  syncMapPenBtn();
  const mapEl = document.getElementById('map');
  const wrap = mapEl ? mapEl.parentElement : null;
  if (!wrap) return;
  let bar = document.getElementById('map-pen-floating-bar');
  if (!bar) {
    bar = document.createElement('div');
    bar.id = 'map-pen-floating-bar';
    bar.className = 'absolute top-3 left-14 z-[500] max-w-[78%]';
    wrap.appendChild(bar);
  }
  if (!mapPenActive && !mapDrawItems.length) {
    bar.classList.add('hidden');
    bar.innerHTML = '';
    return;
  }
  bar.classList.remove('hidden');
  if (!mapPenActive) {
    bar.innerHTML = `<div class="inline-flex items-center gap-1.5 flex-wrap bg-slate-900/90 text-white px-2.5 py-1.5 rounded-xl shadow-lg border border-slate-600 text-[11px] font-bold">
      <span class="text-amber-300">✏ 書込 ${mapDrawItems.length}件</span>
      <button type="button" onclick="toggleMapPenMode(true)" class="px-2 py-0.5 rounded bg-rose-600 hover:bg-rose-500 text-white">続きを描く</button>
      <button type="button" onclick="toggleMapDrawVisibility()" class="px-2 py-0.5 rounded bg-slate-700 hover:bg-slate-600">${mapDrawVisible ? '👁 表示中' : '🙈 非表示'}</button>
      <button type="button" onclick="copyLastMapDrawingCoord()" class="px-2 py-0.5 rounded bg-sky-700 hover:bg-sky-600">📋 座標コピー</button>
      <button type="button" onclick="undoMapDrawing()" class="px-2 py-0.5 rounded bg-slate-700 hover:bg-slate-600">↩ 戻す</button>
      <button type="button" onclick="clearMapDrawings()" class="px-2 py-0.5 rounded bg-slate-700 hover:bg-rose-700">🗑 消去</button>
    </div>`;
    return;
  }
  const colors = [
    { hex: '#ef4444', name: '赤' },
    { hex: '#facc15', name: '黄' },
    { hex: '#38bdf8', name: '青' },
    { hex: '#ffffff', name: '白' }
  ];
  const colorBtns = colors.map(c => `<button type="button" onclick="setMapPenColor('${c.hex}')" title="${c.name}" class="w-5 h-5 rounded-full border-2 transition ${mapPenColor === c.hex ? 'border-white scale-110 ring-2 ring-amber-300' : 'border-slate-500 opacity-80'}" style="background:${c.hex}"></button>`).join('');
  const wBtns = [[3,'細'],[5,'中'],[8,'太']].map(([w, lbl]) => `<button type="button" onclick="setMapPenWeight(${w})" class="px-1.5 py-0.5 rounded text-[10px] font-bold ${mapPenWeight === w ? 'bg-amber-400 text-slate-950' : 'bg-slate-700 text-slate-200 hover:bg-slate-600'}">${lbl}</button>`).join('');
  bar.innerHTML = `<div class="inline-flex items-center gap-1.5 flex-wrap bg-slate-900/95 text-white px-2.5 py-1.5 rounded-xl shadow-xl border-2 border-rose-400 text-[11px] font-bold">
    <button type="button" onclick="setMapPenTool('pen')" class="px-2 py-0.5 rounded ${mapPenTool === 'pen' ? 'bg-rose-600 text-white' : 'bg-slate-700 text-slate-300 hover:bg-slate-600'}">✏ フリーハンド</button>
    <button type="button" onclick="setMapPenTool('memo')" class="px-2 py-0.5 rounded ${mapPenTool === 'memo' ? 'bg-amber-500 text-slate-950' : 'bg-slate-700 text-slate-300 hover:bg-slate-600'}">📌 メモ付箋</button>
    <span class="flex items-center gap-1 px-1 border-l border-slate-600">${colorBtns}</span>
    <span class="flex items-center gap-1 px-1 border-l border-slate-600">${wBtns}</span>
    <span class="flex items-center gap-1 pl-1 border-l border-slate-600">
      <button type="button" onclick="undoMapDrawing()" class="px-1.5 py-0.5 rounded bg-slate-700 hover:bg-slate-600" title="1つ戻す (Ctrl+Z)">↩</button>
      <button type="button" onclick="copyLastMapDrawingCoord()" class="px-1.5 py-0.5 rounded bg-sky-700 hover:bg-sky-600" title="直近マークの中心緯度経度をコピー">📋座標</button>
      <button type="button" onclick="clearMapDrawings()" class="px-1.5 py-0.5 rounded bg-slate-700 hover:bg-rose-700" title="全消去">🗑</button>
      <button type="button" onclick="toggleMapPenMode(false)" class="px-2 py-0.5 rounded bg-emerald-600 hover:bg-emerald-500 text-white">✓ 終了</button>
    </span>
  </div>`;
}

