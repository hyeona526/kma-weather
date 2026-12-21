#!/usr/bin/env python3
"""
오늘 날씨 - 기상청 단기예보 조회서비스(VilageFcstInfoService_2.0) 웹앱

실행:  python3 server.py         → http://localhost:8000
설정:  같은 폴더의 .env 파일에  KMA_SERVICE_KEY=발급받은_인증키
       (키가 없으면 샘플 데이터 모드로 실행됩니다)

외부 패키지 없이 파이썬 표준 라이브러리만 사용합니다.
인증키는 서버에만 두고 브라우저에는 절대 내려보내지 않습니다.
"""

import json
import math
import os
import random
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
KST = timezone(timedelta(hours=9))
BASE_URL = os.environ.get(
    "KMA_BASE_URL", "https://apis.data.go.kr/1360000/VilageFcstInfoService_2.0"
)
PORT = int(os.environ.get("PORT", "8000"))
CACHE_TTL = 600  # 같은 요청은 10분 동안 재사용 (일일 트래픽 절약)


# ---------------------------------------------------------------- 설정 읽기
def load_env():
    env_file = ROOT / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


load_env()
SERVICE_KEY = os.environ.get("KMA_SERVICE_KEY", "").strip()


# ---------------------------------------------------------------- 위경도 → 격자
def latlon_to_grid(lat, lon):
    """기상청 활용가이드의 LCC(DFS) 격자 변환 공식."""
    RE, GRID = 6371.00877, 5.0
    SLAT1, SLAT2, OLON, OLAT = 30.0, 60.0, 126.0, 38.0
    XO, YO = 43, 136
    D = math.pi / 180.0
    re = RE / GRID
    slat1, slat2 = SLAT1 * D, SLAT2 * D
    olon, olat = OLON * D, OLAT * D
    sn = math.tan(math.pi * 0.25 + slat2 * 0.5) / math.tan(math.pi * 0.25 + slat1 * 0.5)
    sn = math.log(math.cos(slat1) / math.cos(slat2)) / math.log(sn)
    sf = math.tan(math.pi * 0.25 + slat1 * 0.5)
    sf = math.pow(sf, sn) * math.cos(slat1) / sn
    ro = math.tan(math.pi * 0.25 + olat * 0.5)
    ro = re * sf / math.pow(ro, sn)
    ra = math.tan(math.pi * 0.25 + lat * D * 0.5)
    ra = re * sf / math.pow(ra, sn)
    theta = lon * D - olon
    if theta > math.pi:
        theta -= 2.0 * math.pi
    if theta < -math.pi:
        theta += 2.0 * math.pi
    theta *= sn
    nx = math.floor(ra * math.sin(theta) + XO + 0.5)
    ny = math.floor(ro - ra * math.cos(theta) + YO + 0.5)
    return nx, ny


# ---------------------------------------------------------------- 발표 시각 계산
def ncst_bases(now):
    """초단기실황: 매시 정각 발표, 10분 이후 조회 가능."""
    t = now - timedelta(minutes=10)
    t = t.replace(minute=0, second=0, microsecond=0)
    return [t, t - timedelta(hours=1)]


def ultra_fcst_bases(now):
    """초단기예보: 매시 30분 발표, 45분 이후 조회 가능."""
    t = now - timedelta(minutes=45)
    t = t.replace(minute=30, second=0, microsecond=0)
    return [t, t - timedelta(hours=1)]


def vilage_bases(now):
    """단기예보: 02·05·08·11·14·17·20·23시 발표, 10분 이후 조회 가능."""
    t = now - timedelta(minutes=10)
    hour = t.hour
    slot = max([h for h in (2, 5, 8, 11, 14, 17, 20, 23) if h <= hour], default=None)
    if slot is None:
        base = (t - timedelta(days=1)).replace(hour=23, minute=0, second=0, microsecond=0)
    else:
        base = t.replace(hour=slot, minute=0, second=0, microsecond=0)
    return [base, base - timedelta(hours=3)]


# ---------------------------------------------------------------- API 호출
_cache = {}


class KmaError(Exception):
    pass


def _encoded_key():
    # 포털의 '인코딩' 키(%가 들어 있음)는 그대로, '디코딩' 키는 한 번만 인코딩
    return SERVICE_KEY if "%" in SERVICE_KEY else urllib.parse.quote(SERVICE_KEY, safe="")


def call_kma(operation, base, nx, ny, rows):
    params = {
        "pageNo": 1,
        "numOfRows": rows,
        "dataType": "JSON",
        "base_date": base.strftime("%Y%m%d"),
        "base_time": base.strftime("%H%M"),
        "nx": nx,
        "ny": ny,
    }
    url = f"{BASE_URL}/{operation}?serviceKey={_encoded_key()}&{urllib.parse.urlencode(params)}"
    cache_key = (operation, params["base_date"], params["base_time"], nx, ny)
    hit = _cache.get(cache_key)
    if hit and time.time() - hit[0] < CACHE_TTL:
        return hit[1]

    try:
        with urllib.request.urlopen(url, timeout=10) as r:
            body = r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        if not body.strip().startswith("{"):
            raise KmaError(_xml_reason(body) or f"HTTP {e.code}")
    except urllib.error.URLError as e:
        raise KmaError(f"기상청 서버에 연결할 수 없습니다: {e.reason}")

    if not body.strip().startswith("{"):
        # 키 오류 등은 dataType=JSON이어도 XML로 옵니다
        raise KmaError(_xml_reason(body) or "알 수 없는 응답 형식")

    data = json.loads(body)
    header = data.get("response", {}).get("header", {})
    code = header.get("resultCode")
    if code == "03":  # NO_DATA: 아직 발표 전
        return None
    if code != "00":
        raise KmaError(f"{code} {header.get('resultMsg', '')}".strip())
    items = data["response"]["body"]["items"]["item"]
    _cache[cache_key] = (time.time(), items)
    return items


def _xml_reason(body):
    for tag in ("returnAuthMsg", "errMsg", "resultMsg"):
        m = re.search(rf"<{tag}>(.*?)</{tag}>", body)
        if m:
            msg = m.group(1)
            hints = {
                "SERVICE_KEY_IS_NOT_REGISTERED_ERROR": "등록되지 않은 인증키입니다. 키 값과 활용신청 상태를 확인하세요. (발급 직후엔 반영까지 1~2시간 걸릴 수 있어요)",
                "LIMITED_NUMBER_OF_SERVICE_REQUESTS_EXCEEDS_ERROR": "오늘 호출 한도를 넘었습니다.",
            }
            return hints.get(msg, msg)
    return None


def fetch_with_fallback(operation, bases, nx, ny, rows):
    for base in bases:
        items = call_kma(operation, base, nx, ny, rows)
        if items:
            return base, items
    raise KmaError(f"{operation}: 조회 가능한 발표 자료가 없습니다.")


# ---------------------------------------------------------------- 샘플 데이터
def mock_items(operation, base, nx, ny):
    """실제 API 응답과 같은 모양의 샘플 데이터 (인증키가 없을 때)."""
    rnd = random.Random(nx * 1000 + ny + base.day)
    bd, bt = base.strftime("%Y%m%d"), base.strftime("%H%M")

    def temp_at(dt):
        # 12월 서울 근처 느낌의 일교차
        return round(-1.5 + 4.5 * math.sin((dt.hour - 9) / 24 * 2 * math.pi) + rnd.uniform(-0.6, 0.6), 1)

    def item(cat, val, fdt=None, obs=False):
        d = {"baseDate": bd, "baseTime": bt, "category": cat, "nx": nx, "ny": ny}
        if obs:
            d["obsrValue"] = str(val)
        else:
            d["fcstDate"], d["fcstTime"], d["fcstValue"] = fdt.strftime("%Y%m%d"), fdt.strftime("%H%M"), str(val)
        return d

    out = []
    if operation == "getUltraSrtNcst":
        for c, v in [("T1H", temp_at(base)), ("REH", 55), ("WSD", 3.4), ("VEC", 315),
                     ("PTY", 0), ("RN1", 0), ("UUU", 2.4), ("VVV", -2.4)]:
            out.append(item(c, v, obs=True))
    elif operation == "getUltraSrtFcst":
        for h in range(1, 7):
            f = (base + timedelta(hours=h)).replace(minute=0)
            out += [item("T1H", temp_at(f), f), item("SKY", 1 if h < 3 else 3, f),
                    item("PTY", 0, f), item("RN1", "강수없음", f), item("REH", 55, f),
                    item("WSD", 3.1, f), item("VEC", 310, f)]
    else:  # getVilageFcst
        start = base + timedelta(hours=1)
        for h in range(0, 72):
            f = start + timedelta(hours=h)
            day = (f.date() - base.date()).days
            snow = day == 1 and 14 <= f.hour <= 20
            sky = 4 if snow else (3 if day == 2 and f.hour > 9 else 1)
            out += [item("TMP", round(temp_at(f) - (2 if day == 1 else 0)), f),
                    item("SKY", sky, f), item("PTY", 3 if snow else 0, f),
                    item("POP", 70 if snow else (30 if sky == 3 else 0), f),
                    item("PCP", "강수없음", f), item("SNO", "1cm 미만" if snow else "적설없음", f),
                    item("REH", 60 if snow else 50, f), item("WSD", 2.8, f), item("VEC", 300, f)]
    return out


# ---------------------------------------------------------------- 응답 정리
def build_weather(lat, lon, mock):
    now = datetime.now(KST)
    nx, ny = latlon_to_grid(lat, lon)

    if mock:
        n_base, u_base, v_base = ncst_bases(now)[0], ultra_fcst_bases(now)[0], vilage_bases(now)[0]
        ncst = mock_items("getUltraSrtNcst", n_base, nx, ny)
        ufc = mock_items("getUltraSrtFcst", u_base, nx, ny)
        vil = mock_items("getVilageFcst", v_base, nx, ny)
    else:
        n_base, ncst = fetch_with_fallback("getUltraSrtNcst", ncst_bases(now), nx, ny, 10)
        u_base, ufc = fetch_with_fallback("getUltraSrtFcst", ultra_fcst_bases(now), nx, ny, 60)
        v_base, vil = fetch_with_fallback("getVilageFcst", vilage_bases(now), nx, ny, 1000)

    # 현재(초단기실황)
    cur = {i["category"]: i["obsrValue"] for i in ncst}

    # 시간별 표 만들기: 초단기예보(1~6시간)를 단기예보 위에 덮어씀
    hourly = {}
    for src in (vil, ufc):
        for i in src:
            key = i["fcstDate"] + i["fcstTime"]
            cat = "TMP" if i["category"] == "T1H" else i["category"]
            hourly.setdefault(key, {})[cat] = i["fcstValue"]

    now_key = now.strftime("%Y%m%d%H00")
    hours = []
    for key in sorted(hourly):
        if key < now_key:
            continue
        h = hourly[key]
        hours.append({
            "time": f"{key[:4]}-{key[4:6]}-{key[6:8]}T{key[8:10]}:00",
            "tmp": _num(h.get("TMP")),
            "sky": _int(h.get("SKY")),
            "pty": _int(h.get("PTY")),
            "pop": _int(h.get("POP")),
            "pcp": h.get("PCP") or h.get("RN1"),
            "sno": h.get("SNO"),
            "reh": _int(h.get("REH")),
            "wsd": _num(h.get("WSD")),
        })

    # 날짜별 요약 (TMN/TMX가 있으면 우선, 없으면 시간별 값으로 계산)
    days = {}
    for i in vil:
        d = days.setdefault(i["fcstDate"], {"tmps": [], "pops": [], "skys": [], "ptys": []})
        v = i["fcstValue"]
        c = i["category"]
        if c == "TMN": d["tmn"] = _num(v)
        elif c == "TMX": d["tmx"] = _num(v)
        elif c == "TMP": d["tmps"].append(_num(v))
        elif c == "POP": d["pops"].append(_int(v))
        elif c == "SKY" and 6 <= int(i["fcstTime"][:2]) <= 21: d["skys"].append(_int(v))
        elif c == "PTY": d["ptys"].append(_int(v))
    daily = []
    for date in sorted(days):
        d = days[date]
        if not d["tmps"]:
            continue
        ptys = [p for p in d["ptys"] if p]
        daily.append({
            "date": f"{date[:4]}-{date[4:6]}-{date[6:]}",
            "min": d.get("tmn", min(d["tmps"])),
            "max": d.get("tmx", max(d["tmps"])),
            "pop": max(d["pops"] or [0]),
            "sky": max(set(d["skys"]), key=d["skys"].count) if d["skys"] else 1,
            "pty": max(set(ptys), key=ptys.count) if ptys else 0,
        })

    return {
        "mock": mock,
        "grid": {"nx": nx, "ny": ny},
        "fetchedAt": now.isoformat(timespec="minutes"),
        "base": {
            "ncst": n_base.strftime("%Y-%m-%d %H:%M"),
            "ultra": u_base.strftime("%Y-%m-%d %H:%M"),
            "vilage": v_base.strftime("%Y-%m-%d %H:%M"),
        },
        "current": {
            "tmp": _num(cur.get("T1H")),
            "reh": _int(cur.get("REH")),
            "wsd": _num(cur.get("WSD")),
            "vec": _int(cur.get("VEC")),
            "pty": _int(cur.get("PTY")),
            "rn1": cur.get("RN1"),
            "sky": hours[0]["sky"] if hours else None,
        },
        "hourly": hours[:48],
        "daily": daily,
    }


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _int(v):
    n = _num(v)
    return int(n) if n is not None else None


# ---------------------------------------------------------------- 웹 서버
class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=str(ROOT / "public"), **kw)

    def log_message(self, fmt, *args):
        print(f"[{datetime.now(KST):%H:%M:%S}] {fmt % args}")

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        if u.path == "/api/weather":
            return self.api_weather(urllib.parse.parse_qs(u.query))
        if u.path == "/api/status":
            return self.send_json({"hasKey": bool(SERVICE_KEY)})
        return super().do_GET()

    def api_weather(self, q):
        try:
            lat = float(q.get("lat", ["37.5665"])[0])
            lon = float(q.get("lon", ["126.9780"])[0])
        except ValueError:
            return self.send_json({"error": "lat, lon 값이 올바르지 않습니다."}, 400)
        if not (32 <= lat <= 39.5 and 124 <= lon <= 132):
            return self.send_json({"error": "단기예보는 대한민국 영역만 제공됩니다."}, 400)
        mock = not SERVICE_KEY or q.get("mock", ["0"])[0] == "1"
        try:
            self.send_json(build_weather(lat, lon, mock))
        except KmaError as e:
            self.send_json({"error": str(e)}, 502)

    def send_json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    mode = "실제 기상청 데이터" if SERVICE_KEY else "샘플 데이터 (KMA_SERVICE_KEY 없음)"
    print(f"오늘 날씨 → http://localhost:{PORT}   [{mode}]")
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
