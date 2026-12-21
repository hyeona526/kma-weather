# 오늘 날씨 (기상청 단기예보 웹앱)

기상청_단기예보 조회서비스(VilageFcstInfoService_2.0)의 세 가지 기능을 묶어 보여줍니다.

| 화면 | 사용하는 오퍼레이션 |
|---|---|
| 현재 기온·습도·바람·강수 | `getUltraSrtNcst` (초단기실황) |
| 앞으로 6시간 | `getUltraSrtFcst` (초단기예보) |
| 시간별 36시간, 날짜별 최저/최고 | `getVilageFcst` (단기예보) |

## 실행 방법

1. 공공데이터포털에서 **기상청_단기예보 조회서비스**를 활용신청합니다 (자동승인).
2. 마이페이지에서 일반 인증키를 복사합니다. 인코딩 키, 디코딩 키 어느 쪽을 넣어도 됩니다.
3. `.env.example`을 `.env`로 복사한 뒤 키를 넣습니다.
   ```
   KMA_SERVICE_KEY=여기에_인증키
   ```
4. 실행합니다 (Python 3.9 이상, 설치할 패키지는 없습니다).
   ```
   python3 server.py
   ```
5. 브라우저에서 http://localhost:8000 을 엽니다.

키가 없으면 샘플 데이터로 화면만 볼 수 있습니다 (화면 위에 노란 띠로 표시).

## GitHub Pages로 배포

Pages는 정적 파일만 올려 주므로, GitHub Actions가 **1시간마다** 16개 도시의 예보를 받아 JSON으로 만든 뒤 함께 배포합니다. 인증키는 Secret에만 있고, 배포되는 파일에는 들어가지 않습니다.

1. Settings → Secrets and variables → Actions → New repository secret: 이름 `KMA_SERVICE_KEY`
2. Settings → Pages → Build and deployment → Source: **GitHub Actions**
3. Actions 탭 → "날씨 데이터 갱신 및 Pages 배포" → Run workflow (이후에는 매시 17분에 자동 실행)

Pages만 쓰면 이렇게 동작합니다.
- 페이지를 열면 위치 권한을 묻고, 내 위치에서 **가장 가까운 도시**의 예보를 보여줍니다.
- 도시는 `public/cities.json`에 한 줄씩 추가할 수 있습니다. 한 도시당 1시간에 3번 호출하니, 하루 한도 10,000건 안에서 약 130곳까지 넣을 수 있습니다.
- 데이터는 최대 1시간 전 것입니다. 화면에 "○분 전 업데이트"로 표시됩니다.

## 정확한 GPS 위치 날씨 (Cloudflare Worker, 무료)

내가 있는 바로 그 자리(5km 격자)의 날씨를 보려면, 키를 안전하게 들고 기상청을 대신 불러 줄 작은 서버가 필요합니다. `worker/` 폴더가 그 역할을 하는 Cloudflare Worker입니다. 무료 플랜은 하루 10만 요청까지 됩니다.

**방법 A: 대시보드에서 붙여 넣기 (설치 없음)**
1. dash.cloudflare.com 가입 → Workers & Pages → Create → Worker → 이름 `kma-weather` → Deploy
2. Edit code → 기존 코드를 지우고 `worker/worker.js` 내용을 붙여 넣기 → Deploy
3. Worker의 Settings → Variables and Secrets
   - **Secret** `KMA_SERVICE_KEY` = 인증키
   - **Text** `ALLOWED_ORIGIN` = `https://hyeona526.github.io`
4. 화면에 나온 주소(예: `https://kma-weather.내이름.workers.dev`)를 복사

**방법 B: 터미널 (Node.js 필요)**
```
cd worker
npx wrangler login
npx wrangler secret put KMA_SERVICE_KEY
npx wrangler deploy
```

**연결**: `public/config.json`의 `apiBase`에 Worker 주소를 넣고 푸시합니다.
```json
{ "apiBase": "https://kma-weather.내이름.workers.dev" }
```
확인: 브라우저에서 `https://kma-weather.내이름.workers.dev/api/weather?lat=37.5665&lon=126.978`을 열어 JSON이 나오면 성공입니다.

Worker가 응답하지 않으면 화면이 알아서 가장 가까운 도시 예보로 대신 보여줍니다.

## 구조

```
server.py          파이썬 서버: 기상청 API 호출, 격자 변환, 데이터 정리, 10분 캐시
build_static.py    Pages용 정적 빌드 (도시별 JSON을 site/에 생성)
public/index.html  화면 (HTML/CSS/JS 한 파일, 서버·Pages 두 모드 자동 인식)
public/cities.json 도시 목록
public/config.json Worker 주소 (apiBase)
worker/            정확한 위치 조회용 Cloudflare Worker (server.py와 같은 결과)
.github/workflows/pages.yml  1시간마다 빌드·배포
.env               인증키 (직접 만드세요. 공유하거나 깃에 올리지 마세요)
```

브라우저가 기상청 API를 직접 부르지 않고 `server.py`를 거치는 이유:
- 인증키가 브라우저에 노출되지 않습니다.
- 기상청 API는 브라우저에서 직접 부르면 CORS 오류가 나는 경우가 많습니다.
- 같은 요청을 10분간 캐시해서 하루 10,000건 한도를 아낍니다.

## 서버가 대신 처리하는 것

- **위경도 → 격자(nx, ny)**: 기상청 활용가이드의 LCC 변환식 (`latlon_to_grid`)
- **발표 시각 고르기**: 실황은 정시 발표 후 10분, 초단기예보는 매시 30분 발표 후 45분, 단기예보는 02·05·…·23시 발표 후 10분부터 조회합니다. 자료가 아직 없으면(코드 03) 직전 발표분을 씁니다.
- **코드 해석**: SKY(1 맑음, 3 구름많음, 4 흐림), PTY(1 비, 2 비/눈, 3 눈, 4 소나기, 5~7 초단기용)
- **오류 메시지**: 키 오류는 JSON을 요청해도 XML로 오기 때문에 따로 읽어서 한국어로 알려줍니다.
- **체감온도**: 기상청 겨울철 식(기온 10℃ 이하, 풍속 1.3m/s 이상)으로 계산합니다.

## API 직접 써보기

```
GET /api/weather?lat=37.5665&lon=126.9780
GET /api/weather?lat=35.1796&lon=129.0756&mock=1   # 샘플 데이터 강제
```

## 자주 만나는 문제

- `SERVICE_KEY_IS_NOT_REGISTERED_ERROR`: 발급 직후라면 1~2시간 뒤 다시 해보세요. 키 앞뒤 공백도 확인하세요.
- 오늘 최저기온이 시간별 값으로 계산됨: TMN(최저)은 02시 발표 자료에만 들어 있어서, 그 뒤에는 남은 시간의 기온으로 계산합니다.
- 다른 기기에서 접속: 같은 와이파이라면 `http://내PC의IP:8000`으로 열 수 있습니다. 단, '현재 위치' 버튼은 localhost나 https에서만 작동합니다.
