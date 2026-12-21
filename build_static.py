#!/usr/bin/env python3
"""
GitHub Pages용 정적 사이트 만들기.

public/cities.json의 도시마다 기상청 예보를 받아 site/data/<id>.json으로 저장하고,
화면 파일을 site/에 복사합니다. GitHub Actions가 1시간마다 실행합니다.

인증키는 환경변수 KMA_SERVICE_KEY(= GitHub Secret)에서만 읽고,
만들어지는 파일에는 키가 들어가지 않습니다.

로컬에서 확인:  python3 build_static.py && python3 -m http.server -d site 8080
"""

import json
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path

import server  # 같은 폴더의 server.py (호출·정리 로직 재사용)

ROOT = Path(__file__).resolve().parent
PUBLIC = ROOT / "public"
OUT = ROOT / "site"


def main():
    cities = json.loads((PUBLIC / "cities.json").read_text(encoding="utf-8"))
    mock = not server.SERVICE_KEY
    if mock:
        print("경고: KMA_SERVICE_KEY가 없어 샘플 데이터로 만듭니다.")

    if OUT.exists():
        shutil.rmtree(OUT)
    shutil.copytree(PUBLIC, OUT)
    (OUT / "data").mkdir()

    ok, failed = [], []
    for c in cities:
        try:
            data = server.build_weather(c["lat"], c["lon"], mock)
            data["city"] = c["name"]
            ok.append(c["id"])
        except Exception as e:  # 한 도시가 실패해도 나머지는 계속
            data = {"error": str(e), "city": c["name"]}
            failed.append(f'{c["name"]}: {e}')
        (OUT / "data" / f'{c["id"]}.json').write_text(
            json.dumps(data, ensure_ascii=False), encoding="utf-8"
        )
        if not mock:
            time.sleep(0.3)  # 기상청 서버에 연속 호출을 몰지 않도록

    meta = {
        "static": True,
        "mock": mock,
        "builtAt": datetime.now(server.KST).isoformat(timespec="minutes"),
        "ok": ok,
        "failed": failed,
    }
    (OUT / "data" / "index.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    (OUT / ".nojekyll").write_text("")

    print(f"완료: {len(ok)}개 도시 성공, {len(failed)}개 실패")
    for f in failed:
        print("  실패 -", f)
    if not ok:
        sys.exit(1)  # 전부 실패하면 배포하지 않고 이전 버전을 유지


if __name__ == "__main__":
    main()
