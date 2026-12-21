/**
 * 오늘 날씨 – Cloudflare Worker
 *
 * GitHub Pages 화면이 "지금 내 위치(GPS)"의 날씨를 받을 수 있게 해 주는 작은 서버입니다.
 *   GET /api/weather?lat=37.5&lon=127.0  →  server.py와 같은 모양의 JSON
 *
 * 인증키는 Worker의 Secret(KMA_SERVICE_KEY)에만 있고 브라우저로는 내려가지 않습니다.
 * 같은 격자·발표시각 응답은 10분간 캐시해서 하루 호출 한도를 아낍니다.
 */

const BASE = "https://apis.data.go.kr/1360000/VilageFcstInfoService_2.0";
const KST = 9 * 3600 * 1000;
const CACHE_SEC = 600;

export default {
  async fetch(req, env, ctx) {
    const url = new URL(req.url);
    const cors = corsHeaders(req, env);
    if (req.method === "OPTIONS") return new Response(null, { headers: cors });
    if (url.pathname !== "/api/weather") return json({ error: "not found" }, 404, cors);

    const lat = parseFloat(url.searchParams.get("lat"));
    const lon = parseFloat(url.searchParams.get("lon"));
    if (!Number.isFinite(lat) || !Number.isFinite(lon)) return json({ error: "lat, lon 값이 올바르지 않습니다." }, 400, cors);
    if (!(lat >= 32 && lat <= 39.5 && lon >= 124 && lon <= 132)) return json({ error: "단기예보는 대한민국 영역만 제공됩니다." }, 400, cors);
    if (!env.KMA_SERVICE_KEY) return json({ error: "Worker에 KMA_SERVICE_KEY Secret이 없습니다." }, 500, cors);

    try {
      const data = await buildWeather(lat, lon, env.KMA_SERVICE_KEY, ctx);
      return json(data, 200, cors);
    } catch (e) {
      return json({ error: String(e.message || e) }, 502, cors);
    }
  },
};

function corsHeaders(req, env) {
  // ALLOWED_ORIGIN 변수에 Pages 주소(예: https://hyeona526.github.io)를 넣으면 그 사이트만 허용
  const allowed = (env.ALLOWED_ORIGIN || "*").split(",").map(s => s.trim());
  const origin = req.headers.get("Origin") || "";
  const allow = allowed.includes("*") ? "*" : allowed.includes(origin) ? origin : allowed[0];
  return { "Access-Control-Allow-Origin": allow, "Access-Control-Allow-Methods": "GET, OPTIONS", "Vary": "Origin" };
}
function json(obj, status, headers) {
  return new Response(JSON.stringify(obj), { status, headers: { ...headers, "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store" } });
}

// ---------------------------------------------------------------- 위경도 → 격자 (기상청 LCC 공식)
function latLonToGrid(lat, lon) {
  const RE = 6371.00877, GRID = 5.0, SLAT1 = 30.0, SLAT2 = 60.0, OLON = 126.0, OLAT = 38.0, XO = 43, YO = 136;
  const D = Math.PI / 180, re = RE / GRID;
  const slat1 = SLAT1 * D, slat2 = SLAT2 * D, olon = OLON * D, olat = OLAT * D;
  let sn = Math.tan(Math.PI * 0.25 + slat2 * 0.5) / Math.tan(Math.PI * 0.25 + slat1 * 0.5);
  sn = Math.log(Math.cos(slat1) / Math.cos(slat2)) / Math.log(sn);
  let sf = Math.tan(Math.PI * 0.25 + slat1 * 0.5);
  sf = Math.pow(sf, sn) * Math.cos(slat1) / sn;
  let ro = Math.tan(Math.PI * 0.25 + olat * 0.5);
  ro = re * sf / Math.pow(ro, sn);
  let ra = Math.tan(Math.PI * 0.25 + lat * D * 0.5);
  ra = re * sf / Math.pow(ra, sn);
  let theta = lon * D - olon;
  if (theta > Math.PI) theta -= 2 * Math.PI;
  if (theta < -Math.PI) theta += 2 * Math.PI;
  theta *= sn;
  return { nx: Math.floor(ra * Math.sin(theta) + XO + 0.5), ny: Math.floor(ro - ra * Math.cos(theta) + YO + 0.5) };
}

// ---------------------------------------------------------------- 발표 시각 (KST를 UTC 필드로 다룸)
const kstNow = () => new Date(Date.now() + KST);
const minus = (d, min) => new Date(d.getTime() - min * 60000);
function floorHour(d, minute) { const x = new Date(d); x.setUTCMinutes(minute, 0, 0); return x; }
function ncstBases(now) { const t = floorHour(minus(now, 10), 0); return [t, minus(t, 60)]; }
function ultraBases(now) { const t = floorHour(minus(now, 45), 30); return [t, minus(t, 60)]; }
function vilageBases(now) {
  const t = minus(now, 10), slots = [2, 5, 8, 11, 14, 17, 20, 23].filter(h => h <= t.getUTCHours());
  let base;
  if (!slots.length) { base = minus(t, 24 * 60); base.setUTCHours(23, 0, 0, 0); }
  else { base = new Date(t); base.setUTCHours(slots.at(-1), 0, 0, 0); }
  return [base, minus(base, 180)];
}
const pad = n => String(n).padStart(2, "0");
const ymd = d => `${d.getUTCFullYear()}${pad(d.getUTCMonth() + 1)}${pad(d.getUTCDate())}`;
const hm = d => `${pad(d.getUTCHours())}${pad(d.getUTCMinutes())}`;
const fmt = d => `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())} ${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}`;

// ---------------------------------------------------------------- 기상청 호출 (+ 캐시)
async function callKma(op, base, nx, ny, rows, key, ctx) {
  const k = key.includes("%") ? key : encodeURIComponent(key);
  const q = `pageNo=1&numOfRows=${rows}&dataType=JSON&base_date=${ymd(base)}&base_time=${hm(base)}&nx=${nx}&ny=${ny}`;
  const cacheKey = new Request(`https://kma-cache.local/${op}?${q}`);
  const cache = caches.default;
  const hit = await cache.match(cacheKey);
  if (hit) return hit.json();

  const res = await fetch(`${BASE}/${op}?serviceKey=${k}&${q}`);
  const body = await res.text();
  if (!body.trim().startsWith("{")) throw new Error(xmlReason(body) || `기상청 응답 오류 (HTTP ${res.status})`);
  const data = JSON.parse(body), h = data.response?.header || {};
  if (h.resultCode === "03") return null; // 아직 발표 전
  if (h.resultCode !== "00") throw new Error(`${h.resultCode} ${h.resultMsg || ""}`.trim());
  const items = data.response.body.items.item;
  ctx.waitUntil(cache.put(cacheKey, new Response(JSON.stringify(items), { headers: { "Cache-Control": `max-age=${CACHE_SEC}` } })));
  return items;
}
function xmlReason(body) {
  for (const tag of ["returnAuthMsg", "errMsg", "resultMsg"]) {
    const m = body.match(new RegExp(`<${tag}>(.*?)</${tag}>`));
    if (m) return {
      SERVICE_KEY_IS_NOT_REGISTERED_ERROR: "등록되지 않은 인증키입니다. 키 값과 활용신청 상태를 확인하세요.",
      LIMITED_NUMBER_OF_SERVICE_REQUESTS_EXCEEDS_ERROR: "오늘 호출 한도를 넘었습니다.",
    }[m[1]] || m[1];
  }
  return null;
}
async function withFallback(op, bases, nx, ny, rows, key, ctx) {
  for (const b of bases) { const items = await callKma(op, b, nx, ny, rows, key, ctx); if (items?.length) return [b, items]; }
  throw new Error(`${op}: 조회 가능한 발표 자료가 없습니다.`);
}

// ---------------------------------------------------------------- 응답 정리 (server.py build_weather와 같은 모양)
const num = v => { const n = parseFloat(v); return Number.isFinite(n) ? n : null; };
const int = v => { const n = num(v); return n == null ? null : Math.trunc(n); };
const mode = arr => { const c = {}; let best = arr[0]; for (const x of arr) { c[x] = (c[x] || 0) + 1; if (c[x] > c[best]) best = x; } return best; };

async function buildWeather(lat, lon, key, ctx) {
  const now = kstNow(), { nx, ny } = latLonToGrid(lat, lon);
  const [[nB, ncst], [uB, ufc], [vB, vil]] = await Promise.all([
    withFallback("getUltraSrtNcst", ncstBases(now), nx, ny, 10, key, ctx),
    withFallback("getUltraSrtFcst", ultraBases(now), nx, ny, 60, key, ctx),
    withFallback("getVilageFcst", vilageBases(now), nx, ny, 1000, key, ctx),
  ]);

  const cur = Object.fromEntries(ncst.map(i => [i.category, i.obsrValue]));
  const hourly = {};
  for (const src of [vil, ufc]) for (const i of src) {
    const k = i.fcstDate + i.fcstTime, cat = i.category === "T1H" ? "TMP" : i.category;
    (hourly[k] ||= {})[cat] = i.fcstValue;
  }
  const nowKey = ymd(now) + pad(now.getUTCHours()) + "00";
  const hours = Object.keys(hourly).sort().filter(k => k >= nowKey).map(k => {
    const h = hourly[k];
    return { time: `${k.slice(0, 4)}-${k.slice(4, 6)}-${k.slice(6, 8)}T${k.slice(8, 10)}:00`, tmp: num(h.TMP), sky: int(h.SKY), pty: int(h.PTY),
      pop: int(h.POP), pcp: h.PCP ?? h.RN1 ?? null, sno: h.SNO ?? null, reh: int(h.REH), wsd: num(h.WSD) };
  });

  const days = {};
  for (const i of vil) {
    const d = (days[i.fcstDate] ||= { tmps: [], pops: [], skys: [], ptys: [] }), v = i.fcstValue, c = i.category;
    if (c === "TMN") d.tmn = num(v); else if (c === "TMX") d.tmx = num(v);
    else if (c === "TMP") d.tmps.push(num(v)); else if (c === "POP") d.pops.push(int(v));
    else if (c === "SKY" && +i.fcstTime.slice(0, 2) >= 6 && +i.fcstTime.slice(0, 2) <= 21) d.skys.push(int(v));
    else if (c === "PTY") d.ptys.push(int(v));
  }
  const daily = Object.keys(days).sort().filter(k => days[k].tmps.length).map(k => {
    const d = days[k], ptys = d.ptys.filter(Boolean);
    return { date: `${k.slice(0, 4)}-${k.slice(4, 6)}-${k.slice(6)}`, min: d.tmn ?? Math.min(...d.tmps), max: d.tmx ?? Math.max(...d.tmps),
      pop: Math.max(0, ...d.pops), sky: d.skys.length ? mode(d.skys) : 1, pty: ptys.length ? mode(ptys) : 0 };
  });

  return {
    mock: false, grid: { nx, ny },
    fetchedAt: `${fmt(now).replace(" ", "T")}+09:00`,
    base: { ncst: fmt(nB), ultra: fmt(uB), vilage: fmt(vB) },
    current: { tmp: num(cur.T1H), reh: int(cur.REH), wsd: num(cur.WSD), vec: int(cur.VEC), pty: int(cur.PTY), rn1: cur.RN1 ?? null, sky: hours[0]?.sky ?? null },
    hourly: hours.slice(0, 48), daily,
  };
}

// 테스트용 내보내기 (Worker 실행에는 영향 없음)
export { latLonToGrid, ncstBases, ultraBases, vilageBases, buildWeather };
