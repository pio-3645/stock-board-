# 🌐 주식 보드 독립 PWA + 한국투자증권(KIS) Open API 가이드

> 이 문서는 **① 내 폰에 설치하는 독립 PWA(주식 보드)** 와 **② 증권사 공식 Open API(한국투자증권 KIS Developers 중심)** 를
> 안전하게 연결하는 방법을 담은 통합 안내서입니다.
> **검증 기준일: 2026-12-28 (KST)** — KIS Developers 포털(apiportal.koreainvestment.com)의 API 문서 · 공지 · FAQ,
> 한국투자증권 공식 GitHub(koreainvestment/open-trading-api), GitHub Docs, Cloudflare Pages Docs 를 직접 확인해 적었습니다.
> 변동 가능한 정책(호출 한도·이용 기간 등)은 시점을 함께 표시했으니, 실제 신청 전에는 포털의 최신 안내를 한 번 더 확인해 주세요.

---

## 0. 한눈에 보기

| 구분 | 내용 |
| --- | --- |
| 만드는 것 | `주식 보드` **독립 PWA** (GitHub Pages 같은 정적 호스팅에 올려 폰 홈 화면에 설치) |
| 시세 갱신 | **GitHub Actions** 가 하루 6번(월~금 5회 + 토요일 아침 1회 · 미국 금요장 마감) `data/quotes.json` 을 만들어 자동 커밋 → 앱이 그 파일을 읽음 |
| 비용 | **0원** (GitHub Actions·GitHub Pages·Cloudflare Pages 모두 무료 범위에서 동작, 추가 패키지 설치 없음) |
| 키 없이 바로 사용 | ✅ 가능 — **무료 공개 시세**(Yahoo Finance·Frankfurter 환율)로 먼저 동작 |
| 진짜 공식 시세 | ✅ **한국투자증권 KIS Developers Open API** 키를 GitHub **Secrets** 에 넣으면 자동 전환 |
| 키 보안 | appkey/appsecret 은 **절대 HTML·JS·공개 저장소에 넣지 않음**. GitHub Actions Secret 에만 저장 |
| 내 개인 데이터 | 보유 종목·평단·수량·메모·일정은 **폰 브라우저(localStorage)에만** 저장되어 어디에도 올라가지 않음 |

### 이 패키지에 들어 있는 파일

| 파일 | 역할 |
| --- | --- |
| `index.html` | 주식 보드 PWA 본체 (보유·관심·일정·이슈 + 🌐 인터넷 시세 동기화 카드 + 📊 시장 지수 카드) |
| `manifest.json` | 앱 이름·테마 색·아이콘 정보 (홈 화면 앱 설치용) |
| `sw.js` | 서비스 워커 — 앱 셸은 캐시 우선(오프라인), `data/quotes.json` 은 네트워크 우선(가격은 항상 최신) |
| `icons/icon-192.png` · `icons/icon-512.png` | 앱 아이콘 |
| `data/quotes.json` | 시세 데이터. 처음에는 `status: "waiting_first_sync"` 인 **빈 자리표시자**(지어낸 숫자 없음) |
| `watchlist.config.json` | 시세를 받아올 **지수 4개 + 종목 목록**. 여기만 고치면 끝 |
| `scripts/fetch_quotes.py` | 시세 수집기 (파이썬 **표준 라이브러리만** 사용, 추가 설치 0개) |
| `.github/workflows/update-quotes.yml` | GitHub Actions 워크플로 (평일 5회 + 토요일 아침 1회 자동 실행 + 수동 실행 버튼) |
| `README-KIS-AND-PWA.md` | 이 문서 (= `downloads/kis-openapi-pwa-guide.md` 와 같은 내용) |

---

## 1부. 5분 만에 올리고 폰에 설치하기

### 1-1. 빈 저장소 만들기
1. 폰·PC 브라우저에서 `https://github.com/new`
2. **Repository name**: 예) `stock-board`
3. **Public** 선택 (GitHub Free 플랜의 GitHub Pages 는 공개 저장소에서만 무료 — 비공개로 쓰려면 7부 참고)
4. **Add a README file** 등 아무 초기화도 체크하지 말고 **Create repository**

> 💡 이전에 함께 만든 `work-planner-2027` 처럼, **저장소만 만들어서 공유(Pickle GitHub 연결)해 주시면**
> 이미 준비된 `stock-board-deploy/` 커밋을 그대로 푸시할 수 있습니다. 아래 1-2 는 직접 올릴 때의 순서예요.

### 1-2. 파일 올리기 (직접 올리는 경우)
- **방법 A — git 으로 푸시 (가장 확실)**
  ```bash
  cd stock-board-deploy
  git remote add origin https://github.com/<아이디>/stock-board.git
  git push -u origin main
  ```
- **방법 B — GitHub 웹 업로드 (폰에서도 가능)**
  1. 저장소 화면 **Add file → Upload files** 로 `index.html`, `manifest.json`, `sw.js`, `watchlist.config.json`, `icons/`, `data/`, `scripts/`, `README-KIS-AND-PWA.md` 를 올립니다.
  2. ⚠️ **`.github` 폴더는 숨김 폴더라 드래그 업로드에서 빠지기 쉽습니다.** 폰에서는 **Add file → Create new file** 을 열고 파일 이름 칸에
     `.github/workflows/update-quotes.yml` 을 **그대로 입력**하면 폴더가 자동으로 만들어집니다.
     (그 다음 파일 내용을 이 패키지의 `.github/workflows/update-quotes.yml` 에서 복사해 붙여넣고 Commit)
  3. 업로드 결과에 `.github/workflows/update-quotes.yml` 이 있는지 꼭 확인하세요.

### 1-3. GitHub Pages 켜기
1. 저장소 **Settings → Pages**
2. **Build and deployment → Source**: `Deploy from a branch`
3. **Branch**: `main` / 폴더 `/(root)` → **Save**
4. 1~2분 뒤 `https://<아이디>.github.io/stock-board/` 접속 확인

### 1-4. GitHub Actions 쓰기 권한 확인 (한 번만)
`data/quotes.json` 을 봇이 **커밋**해야 하므로 쓰기 권한이 필요합니다.
- **Settings → Actions → General → Workflow permissions**
- **Read and write permissions** 선택 → **Save**
- (워크플로 파일에도 `permissions: contents: write` 가 적혀 있어요. 새 저장소 기본값이 read-only 라서 위 설정을 함께 해 두면 확실합니다.)

### 1-5. 첫 동기화 실행하기
1. 저장소 상단 **Actions** 탭 → 왼쪽 **시세 자동 업데이트 (data/quotes.json)**
2. 오른쪽 **Run workflow → Run workflow** (수동 버튼)
3. 1분 안에 초록색 체크가 뜨면 성공. `data/quotes.json` 의 `status` 가 `ok`, `source_label` 이 `무료 공개 시세` 로 바뀝니다.
4. 앱(또는 `https://<아이디>.github.io/stock-board/`)을 열면 이슈 탭 카드에 **기준 시각·출처·지수·환율**이 표시됩니다.

### 1-6. 폰 홈 화면에 설치하기 (Android)
1. Pickle 채팅 안의 간이 브라우저가 아니라 **Chrome** 에서 위 주소를 엽니다. (삼성 브라우저를 쓴다면 메뉴의 `삼성 브라우저에서 열기` 후 진행)
2. 주소창 오른쪽 **⋮ → 앱 설치**(또는 **홈 화면에 추가**) → **설치**
3. 홈 화면의 **주식 보드** 아이콘으로 실행하면 주소창 없는 앱처럼 열리고, 인터넷이 없어도 마지막 화면이 열립니다.

---

## 2부. 앱에서 인터넷 시세 쓰는 법

1. 앱 상단 오른쪽 **알약(● 시세 12-28 16:05)** 을 누르면 **이슈** 탭의 동기화 카드로 이동합니다.
2. **🌐 인터넷 데이터 동기화** 카드
   - **상태**: 인터넷에서 불러온 시세 / 첫 동기화 대기 / 일부 갱신 / 오프라인 저장본 …
   - **기준 시각**: `data/quotes.json` 의 `updated_at_kst` (GitHub Actions 가 마지막으로 실행된 시각)
   - **출처**: `KIS Open API` 또는 `무료 공개 시세`
   - **새로고침** 버튼: 지금 이 기기에서 `./data/quotes.json` 을 `no-cache` 로 다시 읽음 (파일을 다시 만들지는 않아요 — 파일 갱신은 GitHub Actions 가 함)
3. **USD/KRW 환율**
   - 표시된 환율 옆 **환율 적용** 버튼을 누르면 `setting:fx` 가 그 값으로 바뀝니다.
   - **환율 자동 적용** 토글을 켜면 앞으로 새 시세를 불러올 때마다 자동으로 맞춰집니다. **기본은 꺼짐**이라 직접 누를 때만 바뀝니다.
4. **현재가 반영**
   - `보유`·`관심` 종목 중 **티커가 있고** 시세 목록(`watchlist.config.json`)에 있는 종목만 매칭됩니다.
   - 기존에 입력해 둔 현재가와 다르면 `기존가 → 새 시세` 미리보기와 **현재가 반영 (N개)** 버튼이 나타납니다.
   - 버튼을 누르면 **평단·수량·섹터·메모는 그대로 두고 `현재가`만** 바뀝니다. 자동으로 덮어쓰지 않습니다.
5. **📊 시장 지수 카드**: 코스피 · 코스닥 · S&P 500 · 나스닥 종합 · USD/KRW 5개 타일 (값, 전일 대비, 등락률, 기준 시각·출처). 휴장일에는 마지막 값이 `이전 값` 표시와 함께 유지됩니다.
6. **오프라인**: 인터넷이 끊기면 서비스 워커가 마지막으로 받아 둔 `data/quotes.json`(캐시) 또는 기기 저장본(`cache:quotes`)을 보여 주고 **오프라인 저장본** 이라고 표시합니다.

> ⚠️ `index.html` 을 PC에서 파일로 직접 열면(`file://`) 브라우저 보안 규칙 때문에 `data/quotes.json` 읽기가 막힙니다.
> 시세 동기화는 `https://…` 주소(또는 로컬 서버)에서만 동작합니다. 앱의 나머지 기록 기능은 `file://` 에서도 됩니다.

---

## 3부. 자동 갱신 구조와 무료 한도

```
GitHub Actions (cron, UTC 기준 → 한국시간 환산)
   │  평일 08:25 · 11:30 · 15:35 · 16:05 · 23:30 KST, 미장 마감 후 06:30 KST
   ▼
python scripts/fetch_quotes.py
   ├─ KIS_APP_KEY·KIS_APP_SECRET 이 Secret 에 있으면 → KIS Open API 모드
   └─ 없거나 KIS 인증 실패 → 무료 공개 시세 모드 (Yahoo Finance + Frankfurter)
   ▼
data/quotes.json 커밋·푸시 (github-actions[bot])
   ▼
내 폰의 주식 보드 앱이 열릴 때 / 새로고침을 누를 때 이 JSON 을 읽음
```

### 워크플로 실행 시각 (`.github/workflows/update-quotes.yml`)

| cron(UTC) | 한국시간(KST) | 요일 | 의도 |
| --- | --- | --- | --- |
| `25 23 * * 0-4` | 08:25 | 월~금 | 한국장 시작 전 (간밤 미국장 마감 반영) |
| `30 2 * * 1-5` | 11:30 | 월~금 | 한국장 장중 |
| `35 6 * * 1-5` | 15:35 | 월~금 | 한국장 마감 직후 |
| `5 7 * * 1-5` | 16:05 | 월~금 | 한국장 정리 · 미국장 개장 전 |
| `30 14 * * 1-5` | 23:30 | 월~금 | 미국장 장중 |
| `30 21 * * 1-5` | 06:30 | 화~토 | 미국장 마감 후 |

- **GitHub Actions 의 cron 은 UTC 기준**입니다(한국시간 = UTC + 9). 위 표처럼 KST 에 맞춰 두었습니다.
- cron 은 정시에 딱 맞게 실행되지 않고 **혼잡하면 몇 분~수십 분 늦게** 실행될 수 있습니다(GitHub 공식 안내). 자주 쓰는 시간대가 겹치면 지연이 생길 수 있어요.
- **공개 저장소는 표준 러너가 무료**입니다(GitHub Free: 공개 저장소 무료, 비공개 저장소는 월 $12 상당 무료 컴퓨트 포함). 하루 6번 × 1분 미만이라 사용량은 거의 없습니다. (06:30 KST 실행은 미국장 마감 시각 기준이라 **화~토**에 돌아갑니다 — 아래 표 참고)
- ⚠️ **60일 규칙**: 공개 저장소에서 60일간 저장소 활동이 없으면 예약 워크플로가 자동 비활성화됩니다(GitHub Docs). 이 워크플로는 실행될 때마다 `data/quotes.json` 을 커밋하므로 평소에는 활동이 계속 쌓입니다. 만약 Actions 탭에 `This scheduled workflow is disabled…` 안내가 보이면 **Enable workflow** 를 누르거나 **Run workflow** 를 한 번 눌러 주세요.
- `workflow_dispatch` 가 있어서 Actions 탭의 **Run workflow** 로 언제든 수동 실행할 수 있습니다.

### 후보 스캐너 자동 갱신 (기존 `update-quotes.yml` 안에서 실행) — 2026-12-31 추가

- 앱의 **후보** 탭은 `data/scanner.json` 을 읽어요. 이 파일은 `python scripts/scan_candidates.py` 가 만듭니다(표준 라이브러리만 사용).
- 실행 시각: 기존 `update-quotes.yml` 의 예약 실행 중 **16:05 KST(한국장 마감 후 종가 확정)**, **08:25 KST(그날 첫 실행이면 — 9시 전 거래량 상위 10종목 갱신용)**, **Actions 화면의 수동 Run workflow** 때 `fetch_quotes.py` 가 같은 파이썬으로 스캐너를 실행하고 `data/scanner.json` 을 커밋·푸시합니다. 서버(cron) 시각은 UTC 기준이라 08:25 KST = `25 23 * * 0-4`(월~금)입니다. (Pickle GitHub 앱은 `workflows` 권한이 없어 워크플로 파일을 새로 추가할 수 없어, 기존 시세 워크플로 안에서 돌도록 넣었습니다.)
- 스캐너만 로컬에서 돌리기:`python scripts/scan_candidates.py --verbose`, 시세와 같이:`python scripts/fetch_quotes.py --with-scanner`.
- 유니버스: 네이버페이 증권 시가총액 상위(코스피 45 + 코스닥 25, ETF 제외) + `watchlist.config.json` 의 국내(KR) 종목 = 보통 70여 종목.
- 데이터: 네이버 금융 일봉 3년치(`api.finance.naver.com/siseJson.naver`)를 먼저 받고, 실패한 종목은 Yahoo Finance chart(`{코드}.KS`/`.KQ`)로 재시도합니다. 0.12초 간격 · 실패 종목은 `universe.errors` 에 기록하고 나머지는 계속 진행합니다.
- 점수(0~4점): ① 장기 추세(200일선·월봉 10개월선·12개월 등락) ② 에너지 응축(5·20·60일 이평 밀집도·20일 변동폭 축소) ③ 거래량 신호(5일/20일 ≥ 1.8배·당일 ≥ 2.0배·하락일 거래량 감소) ④ 돌파/거래대금(60일 고점 -5% 이내 또는 20일 신고가 + 5일 평균 거래대금 ≥ 30억원). 기준값은 `scripts/scan_candidates.py` 의 `THRESHOLDS` 와 `scanner.json` 의 `criteria` 에 그대로 적혀 있습니다.
- **차트 패턴 10종 근사 감지(참고용)**: 종목마다 `patterns: [...]` 배열에 규칙 기반으로 모양이 비슷한 패턴만 담습니다(컵앤핸들·박스권 상단 돌파·둥근 쌍바닥·원형 바닥·삼중 바닥·큰 W자 쌍바닥·역헤드앤숄더·상승 삼각형·높고 좁은 깃발·하락 쐐기). 각 패턴에는 `id`·`name`·`type`·`basis`(근거 수치 문자열)가 들어가고, 규칙에 맞지 않으면 배열이 비어 있습니다. 이는 실제 패턴 인식이 아닌 단순 규칙 근사이며, 앱의 `차트 패턴 10종 참고표`에 이미지 속 참고 수치(외부 요약 자료 @10bagger_, 출처 미검증)와 주의 문구를 함께 표시합니다.
- **돌파 상태(`breakoutState`)**: 저항선 = 직전 60일 고점(최근 5봉 제외). `retest_hold`(돌파 후 저항선 부근 -3%~+3% 눌림 뒤 종가가 저항선 위 유지 → `돌파 후 지지 확인`), `fresh_break`(돌파했지만 눌림·지지 확인 전 → `돌파 직후 · 대기`), `failed_break`(최근 10봉 내 저항선을 넘었다가 현재 저항선 아래 -1% 미만으로 복귀 → `선 안 복귀 · 주의`), `near`(저항선 -5% 이내 → `돌파 근접`), `below`(돌파 전). 수치(`breakoutDetail`: 저항선·괴리율·돌파 경과 봉수·눌림 저점)를 함께 담고, 앱의 `돌파 확인 3원칙` 박스(참고 이미지 @piru4o · @swing_kid_)에 "돌파한 봉에 바로 올라타지 마세요" 원칙을 표시합니다.
- **자동 선별 상위 최대 10종목(`top_candidates`)**: 전체 스캔 종목에서 아래 우선순위로 최대 10종목을 자동 선별해 `data/scanner.json` 에 저장합니다. ① 돌파 후 지지 확인(`retest_hold`) 우선 → ② 조건 점수(`score` 0~4) 높은 순 → ③ 규칙 기반 패턴 감지(`patterns.length > 0`) 가점 → ④ `failed_break`(선 안 복귀·주의)는 제외 → ⑤ 동점 시 거래량 배수(`volRatio`) 높은 순. 각 항목에는 `rank`·`reasonSummary`(1줄 선정 근거)·`code`·`name`·`market`·`close`·`changePct`·`score`·`breakoutState`·`patterns`·`volRatio`·`naverUrl`·`krxUrl` 이 들어가고, `top_candidates_meta` 에 규칙·제외 수·안내 문구가 들어갑니다. 앱의 **후보** 탭 상단·**관심** 탭 자동 후보 섹션이 이 목록을 읽어요.
- **9시 전 거래량 상위 10종목(`premarket_volume_top10`)**: 네이버페이 증권 '실시간 랭킹 > 거래량 상위' 공개 API(`https://stock.naver.com/api/domestic/market/stock/ranking?exchangeType=krx|nxt&index=0&size=60&listingType=tradingVolumeDesc`, 코스피+코스닥 보통주만)로 만듭니다. 무료 공개 데이터는 장전 실시간 거래량 순위를 **NXT(넥스트레이드) 프리마켓 운영 시간(08:00~08:50)에만** `exchangeType=nxt` 로 제공합니다. 그래서 폴러(`polling.finance.naver.com/api/realtime/domestic/NXT/stock/005930`)의 `marketSessionType` 이 `preMarket`(OPEN/BREAK)이면 `dataSourceType: premarket_live_nxt` · `basisLabel: NXT 프리마켓 실시간(08:00~08:50) 기준` 으로, 휴장일이나 그 시간이 아니면 `dataSourceType: prev_close_fallback` · `basisLabel: 직전 거래일(YYYY-MM-DD) 마감 기준 (장전 실시간 미제공 시 폴백)` 으로 직전 거래일 KRX 마감 기준 순위를 담습니다. 기준일·기준 시각(`basisDate`·`basisAt`)·세션 상태(`marketSession`·`marketStatus`)·출처(`sourceLabel`·`sourceUrl`)·안내(`liveAvailability`·`note`)를 함께 적고, 수집에 실패해도 스캔 결과는 그대로 저장됩니다(`dataSourceType: unavailable`).
- **예시 제거(2026-12-31, `SW v8`)**: 초기 시드(예시 보유·관심·일정 포트폴리오, `sample:true`)와 합성 가격 기반 '예시 차트/예시 데이터 미리보기'를 앱에서 제거했습니다. 예전에 시드된 `sample:true` 항목은 앱을 열 때 한 번만 자동으로 정리하고, 성실님이 직접 입력한 `hold:`·`watch:`·`ev:`·`scanmock:` 기록은 지우지 않습니다. 차트·분석 탭은 실제 일봉 데이터가 없을 때 '일봉 데이터 수집 대기 중' 안내만 표시합니다.
- **종목 검색 자동 입력 · 평단가 별도 입력(2026-12-31, `SW v9`)**: 보유·관심 추가/수정 모달의 검색이 Cloudflare Worker 없이도 바로 동작하도록 로컬 검색 풀을 `data/quotes.json`(동기화 종목) + `data/scanner.json`(전체 스캔 71종목 + `top_candidates` + `premarket_volume_top10.items`) 중복 제거 합집합(현재 86종목)으로 넓혔습니다. 이름·초성(예: `ㅁㅈㅇ`)·코드/티커로 검색되고, 결과를 누르면 **종목명·티커·시장(KOSPI/KOSDAQ)·통화·현재가(참고)**가 한 번에 자동 입력되며 `✓ 메지온 (140410 · KOSDAQ) 자동 입력됨` 확인 칩(변경 버튼)이 표시됩니다. Enter를 누르면 결과가 1개이거나 정확히 일치하는 종목이 1개일 때 바로 자동 입력됩니다. 보유 모달의 **내 매수 정보(직접 입력)** 구역에서 보유 수량·평균 매수가(평단가)를 직접 적으며, **검색을 골라도 평단가는 절대 자동으로 채워지지 않고** 기존 입력값을 유지합니다. 현재가 참고 줄(`현재가 참고: 80,200원`)과 작은 보조 버튼 **참고가로 채우기**로 원할 때만 현재가 칸을 채웁니다. 기존 `hold:`·`watch:` 저장값은 그대로입니다. 서비스워커 캐시는 `stock-board-pwa-v9`(접두사 격리 유지).
- **국내주식 · 미국주식 검색 분리(2026-12-31, `SW v10`)**: 보유·관심 추가/수정 모달의 검색 입력칸 바로 위에 **`국내주식 (KR)` | `미국주식 (US)`** 세그먼트 탭을 두어 선택한 시장 종목만 검색·표시합니다. 국내는 `quotes.json` + `scanner.json`(71종목 + 자동 선별 + 9시 전 거래량 상위)에 국내 대표 우량주·ETF 43종목을 더했고, 미국은 시세 동기화 6종목 + **미국 대표 주식·ETF 60종목 정적 목록**(빅테크·반도체·AI·배당·S&P500/나스닥100 ETF)과 **한글 별칭 검색**(`엔비디아→NVDA`, `애플→AAPL`, `테슬라→TSLA`, `마이크로소프트→MSFT`, `구글/알파벳→GOOGL`, `아마존→AMZN`, `메타→META`, `브로드컴→AVGO`, `팔란티어→PLTR`, `아이온큐→IONQ` 등)을 지원합니다. 시세가 없는 종목은 가격을 지어내지 않고 `현재가: Worker/시세 미연동 (직접 입력 가능)`으로 표시하며, Worker 주소가 연결돼 있으면 실시간 전 종목 검색 결과를 선택한 시장만 골라 로컬 목록과 합칩니다. 검색 결과가 없으면 안내와 함께 **직접 입력으로 바로 추가** 버튼을 보여 주고, 결과는 `pointerdown`(터치 순간)으로 선택해 blur 타이밍에 빠지지 않게 했으며 한글 IME 조합 중에도 `input`마다 로컬 결과를 즉시 보여 줍니다. 보유·관심 탭 상단에는 **`전체 | 국내주식 | 미국주식`** 필터 칩을 추가했습니다. 서비스워커는 `stock-board-pwa-v10`으로, 앱 HTML(`index.html`)을 network-first로 바꿔 새 배포 직후 폰에 옛 화면이 남지 않게 했고(새 서비스워커가 화면을 넘겨받으면 '업데이트' 안내 뒤 한 번 자동 새로고침), `stock-board-pwa-` 접두사 격리·`skipWaiting`·`clients.claim`은 유지합니다.
- ⚠️ 기술적 조건 점수·패턴 배지·돌파 상태 배지·자동 선별 상위 10종목·9시 전 거래량 상위 10종목은 모두 **참고용 관찰 값**이며 매수·매도 추천이 아닙니다. 공시·실적·뉴스는 별도로 확인해 주세요. 앱의 **모의 기록(검증용)** 으로 2~4주 지켜보는 용도입니다.
- 빠른 확인은 `python scripts/scan_candidates.py --kospi 5 --kosdaq 5 --out /tmp/scanner.json`.

---

## 4부. 한국투자증권 KIS Developers Open API — 공식 확인 팩트 (2026-12-28 기준)

### 4-1. 이용 요금 · 자격
| 항목 | 확인된 내용 | 출처 |
| --- | --- | --- |
| 대상 | **개인 / 일반법인** — 본인 명의 한국투자증권 계좌 + ID 연결이 있어야 신청 가능 | 포털 `Open API 서비스 소개`, `서비스 이용안내` |
| 요금 | 개인 고객은 **별도 API 이용료 없이** 신청·사용 (포털 공지에 "초과 유량에 대한 과금 정책 혹은 유량 확대는 현재로서는 구체적인 계획이 없습니다" 라고 안내) | 포털 공지 「API 호출 유량 안내」 |
| 시세 이용 범위 | **"시세정보는 계좌를 보유한 개인 고객이 자기 자산의 투자 목적에 한해 이용할 수 있으며, 제3자 제공은 불가합니다."** 법인 고객은 코스콤 등과 별도 시세정보이용계약 필요 | 포털 `Open API 서비스 소개` 원문 |
| 제휴 | 고객 대상 서비스 제공(제휴법인)은 별도 제휴계약 필요. 제도권 금융회사가 아닌 핀테크사는 제휴 불가 | 포털 `서비스 이용안내` |
| IP 화이트리스트 | KIS Developers FAQ 기준 **별도 IP 등록 없이 사용** (2차 자료 다수·FAQ 인용 일치. 신청 화면에서 최신 안내 확인 권장) | FAQ 「화이트리스트(White List) IP 등록 정책이 있나요」 (2025-08-11) |

### 4-2. 신청 · 키 발급 순서 (포털 `서비스 이용안내` STEP 01~05 원문 기준)
1. **오픈API 알아보기** — API 문서·테스트베드 확인
2. **오픈API 신청하기** — 한국투자증권 계좌 개설 + ID 등록 후, **한국투자증권 홈페이지/앱**(트레이딩 > Open API > KIS Developers > 서비스 신청/조회) 또는 `apiportal.koreainvestment.com` 의 **API신청**에서 신청.
   - 휴대폰 인증 → 실전투자계좌/모의투자계좌 선택(한 번에 최대 2계좌, 추가 신청 가능) → 계좌 비밀번호 인증 → API 그룹 선택 → 신청
   - 신청이 끝나면 **KIS Developers ID** 가 생기고 **임시 비밀번호가 알림톡**으로 오며, **APP Key / APP Secret** 을 발급받습니다.
   - 실전용·모의투자용 앱키는 **따로** 발급됩니다.
   - 이용 기간은 신청 화면에 표시됩니다(일반적으로 신청일로부터 1년, 만료 전 갱신 안내 — 신청 화면·알림톡의 최신 안내를 확인하세요).
3. **포털 사용하기** — KIS Developers ID + 임시 비밀번호로 `apiportal.koreainvestment.com` 로그인
4. **보안인증키 발급하기** — APP Key / APP Secret 으로 접근토큰(access_token) 발급
5. **프로그램 개발** — 테스트베드·공식 GitHub(`koreainvestment/open-trading-api`) 참고

### 4-3. 접속 도메인 · TLS
| 구분 | REST | WebSocket |
| --- | --- | --- |
| 실전투자 | `https://openapi.koreainvestment.com:9443` | `ws://ops.koreainvestment.com:21000` |
| 모의투자 | `https://openapivts.koreainvestment.com:29443` | `ws://ops.koreainvestment.com:31000` |

- TLS 1.2 / 1.3 만 지원 (2025-12-12 부터 TLS 1.0·1.1 미지원) — 포털 `개요`
- 이 패키지의 `scripts/fetch_quotes.py` 는 **실전 도메인만** 사용합니다(조회 전용, 주문 API 없음).

### 4-4. OAuth 접근토큰 (`POST /oauth2/tokenP`)
- 요청 본문(JSON): `{"grant_type":"client_credentials","appkey":"…","appsecret":"…"}`
- 응답: `access_token`, `token_type` (`Bearer`), `expires_in` (86400), `access_token_token_expired`
- **유효 24시간**. 6시간 안에 다시 요청하면 기존 토큰을 그대로 돌려줍니다. **발급 때마다 등록된 휴대폰으로 알림톡**이 갑니다.
- 발급 제한: 포털 유량 공지에 **`/oauth2/tokenP` 는 1초당 1건** (2023-10-27 시행)으로 명시 + 공식 예제·블로그에서 "1분당 1회(초과 시 `EGW00133`)"라고 안내.
  → **요청마다 토큰을 받지 말고 한 번 받아 재사용**해야 합니다. 이 스크립트는 실행 시작 시 **딱 1번만** 발급해 사용합니다.
- 인증이 필요한 조회 API 헤더: `authorization: Bearer {access_token}`, `appkey`, `appsecret`, `tr_id`, `custtype: P`(개인)

### 4-5. 호출 유량 (포털 공지 「API 호출 유량 안내 (REST, 웹소켓) (2026.04.20 기준)」 — 2026-12-28 포털에서 원문 확인)
| 항목 | 제한 |
| --- | --- |
| REST 실전투자 | **1초당 18건** (기존 20건) · 계좌(앱키) 단위 |
| REST 모의투자 | **1초당 1건** (기존 2건) |
| 신규 실전투자 앱키 | 신청 후 **3영업일 동안 1초당 3건** |
| 접근토큰 발급 `/oauth2/tokenP` | 1초당 1건 |
| WebSocket | 앱키당 **1세션**, 실시간(체결가+호가+예상체결+체결통보 등) 합산 **41건** |
| 동시 호출 | **100~150ms 간격** 권장 |
| 초과 시 | 오류코드 `EGW00201` (초당 거래건수 초과). *2026년 중순 일부 안내에서 `EGW00215`(원장 허용 유량 초과)도 분리되었다는 2차 자료 있음 — 스크립트는 둘 다 오류로 처리해 다음 소스로 넘어갑니다.* |
| 유량 확대 | 초과 유량 과금·유량 확대 계획 없음 (공지 원문) |

이 스크립트는 호출 사이에 **0.35초**를 둡니다(≈2.8건/초). 신규 앱키의 1초당 3건 제한도 만족하고, 한 번 실행에 약 16회 호출이라 실전(18건/초)·모의(1건/초) 한도에도 여유가 있습니다.

### 4-6. 시세 조회 TR ID (API 문서 페이지 2026-12-28 직접 확인)

| 용도 | 메서드 · 경로 | 실전 TR ID | 모의 TR ID | 필수 파라미터 | 주요 응답 필드 |
| --- | --- | --- | --- | --- | --- |
| 국내주식 현재가 시세 | `GET /uapi/domestic-stock/v1/quotations/inquire-price` | `FHKST01010100` | `FHKST01010100` | `FID_COND_MRKT_DIV_CODE`(J:KRX, NX:NXT, UN:통합), `FID_INPUT_ISCD`(예 `005930`) | `output.stck_prpr`(현재가), `prdy_vrss`(전일 대비), `prdy_vrss_sign`(1상한·2상승·3보합·4하한·5하락), `prdy_ctrt`(등락률), `acml_vol`, `per`, `pbr` |
| 해외주식 현재체결가 | `GET /uapi/overseas-price/v1/quotations/price` | `HHDFS00000300` | `HHDFS00000300` (공통) | `AUTH`(빈 문자열), `EXCD`(NAS 나스닥 · NYS 뉴욕 · AMS 아멕스 · HKS · TSE · SHS · SZS · HSX · HNX, 주간거래 BAQ/BAY/BAA), `SYMB`(예 `AAPL`) | `output.last`(현재가), `base`(전일 종가), `diff`, `sign`, `rate`, `zdiv`(소수점 자리수) |
| 국내업종 현재지수 | `GET /uapi/domestic-stock/v1/quotations/inquire-index-price` | `FHPUP02100000` | **모의투자 미지원** | `FID_COND_MRKT_DIV_CODE=U`, `FID_INPUT_ISCD`(코스피 `0001`, 코스닥 `1001`, 코스피200 `2001`) | `output.bstp_nmix_prpr`(지수 현재가), `bstp_nmix_prdy_vrss`, `prdy_vrss_sign`, `bstp_nmix_prdy_ctrt` |
| 해외지수 일별 시세 | `GET /uapi/overseas-price/v1/quotations/inquire-daily-chartprice` | `FHKST03030100` | `FHKST03030100` (공통) | `FID_COND_MRKT_DIV_CODE=N`, `FID_INPUT_ISCD`(S&P 500 `SPX`, 나스닥 종합 `COMP`, 나스닥100 `NDX`, 다우 `.DJI`), `FID_INPUT_DATE_1`·`FID_INPUT_DATE_2`(YYYYMMDD), `FID_PERIOD_DIV_CODE=D` | `output1.ovrs_nmix_prpr`, `ovrs_nmix_prdy_vrss`, `prdy_vrss_sign`, `prdy_ctrt`, `ovrs_nmix_prdy_clpr` |

> 해외지수 코드(`SPX`·`COMP`·`NDX`·`.DJI`)는 한국투자증권 공식 GitHub의 종목 마스터(`stocks_info/frgn_code.mst`, `overseas_index_code.py`)에서 확인했습니다.

### 4-7. "실시간"에 대한 정확한 사실 (과장 없이)
- **국내주식 현재가 REST**는 *조회 시점의 체결가* 스냅샷입니다. API 문서 개요에도 "실시간 시세를 원하신다면 웹소켓 API를 활용하세요"라고 적혀 있습니다. 초 단위 스트리밍은 **WebSocket(실시간체결가)** 로 받습니다.
- **해외주식**은 공식 문서에 이렇게 명시되어 있습니다(원문 요지):
  - "해외주식 시세는 **무료시세(지연시세)만** 제공되며, API로는 **유료시세(실시간시세)를 받아보실 수 없습니다.**"
  - 지연시간: **미국 — 실시간 무료(0분 지연, 나스닥 마켓센터에서 거래되는 호가·호가 잔량, 유료 실시간의 평균 50% 수준 정보)**, 홍콩·베트남·중국·일본 — **15분 지연**. 미국은 0분 지연이지만 당일 시가가 다를 수 있고 익일 정정 표시됩니다.
- **해외지수**(`FHKST03030100`)는 "당일 시세의 경우 **지연시세 또는 종가시세**가 제공됩니다."
- 따라서 이 보드는 **자동매매·호가 기반 주문용이 아니라, 기록·확인용 시세 보드**입니다. (스크립트는 주문 API를 전혀 호출하지 않습니다.)

---

## 5부. KIS 키를 GitHub Secrets 에 안전하게 넣기 (핵심)

### 5-1. 절대 규칙 — 키는 브라우저(HTML/JS)에 넣지 않습니다
- KIS API 문서의 헤더 표에도 appkey·appsecret 옆에 **"절대 노출되지 않도록 주의해주세요"** 라고 적혀 있습니다.
- GitHub Pages(공개 저장소)에 올라간 HTML·JS·JSON 은 **누구나 주소만 알면 내려받을 수 있음**. 여기에 키를 넣으면 즉시 유출입니다.
- 브라우저에서 KIS 를 직접 호출하는 것도 피하세요. ① 키가 요청에 노출되고 ② 브라우저의 교차 출처(CORS) 정책은 KIS 포털 문서에서 허용이 안내되지 않은 방식이며 ③ 키가 유출되면 내 계좌를 조회·주문할 수 있습니다.
- 그래서 구조는 이렇게 합니다:
  **키 = GitHub Actions Secret (서버 쪽) → Actions 안에서만 사용 → 결과물(가격 JSON)만 공개**.
  대안: Cloudflare Worker 같은 서버리스 프록시에 키를 Secret 으로 두는 방법도 있지만, 이 패키지는 그 없이 GitHub Actions 만으로 동작합니다.

### 5-2. 등록 순서 (1분)
1. 저장소 → **Settings → Secrets and variables → Actions**
2. **New repository secret**
   - Name: `KIS_APP_KEY` → Value: 발급받은 **실전투자** APP Key
   - **Add secret**
3. 다시 **New repository secret**
   - Name: `KIS_APP_SECRET` → Value: 발급받은 **실전투자** APP Secret
4. **Actions → 시세 자동 업데이트 (data/quotes.json) → Run workflow** 로 한 번 실행
5. 로그에 `status=ok source=kis (KIS Open API)` 가 보이면 성공. `data/quotes.json` 의 `source_label` 이 `KIS Open API` 로 바뀌고, 앱 카드의 **출처**도 `KIS Open API` 가 됩니다.

> - 워크플로 파일은 `${{ secrets.KIS_APP_KEY }}` / `${{ secrets.KIS_APP_SECRET }}` 로만 참조하고, 스크립트는 키 값·토큰 값을 어떤 로그·JSON 에도 남기지 않습니다. GitHub 가 Secret 값을 로그에서 `***` 로 가립니다.
> - **모의투자 앱키는 쓰지 마세요.** 이 스크립트는 실전 도메인(`openapi.koreainvestment.com:9443`)을 호출하며, 국내업종 현재지수는 **모의투자 미지원**입니다. 모의 앱키를 넣으면 KIS 인증/조회가 실패하고 자동으로 무료 공개 시세로 대체됩니다.
> - 실전 키가 아직 없다면: `KIS_APP_KEY`·`KIS_APP_SECRET` 을 비워 두면 됩니다(또는 Secret 자체를 만들지 않으면 됨). 그동안은 무료 공개 시세로 동작합니다.
> - 키가 유출된 것 같으면: 즉시 KIS Developers 포털/고객센터를 통해 키 재발급·폐기를 진행하고, GitHub Secret 도 새 값으로 바꾸세요. (토큰 폐기 API `POST /oauth2/revokeP` 는 접근토큰용이며, 키 자체의 재발급은 포털 안내를 따릅니다.)

### 5-3. 동작 모드 한눈에

| 조건 | 동작 | `source_label` |
| --- | --- | --- |
| `KIS_APP_KEY` + `KIS_APP_SECRET` 둘 다 있음 & 인증 성공 | 국내·해외 종목/지수 = KIS Open API, USD/KRW 환율 = Frankfurter(무료) | `KIS Open API` |
| 키 없음 (또는 `--force-free`) | 지수·종목 = Yahoo Finance, 환율 = Frankfurter | `무료 공개 시세` |
| 키 있음 & KIS 인증/호출 실패 | 실패 항목은 무료 소스로 대체(로그·`errors` 에 기록) | 성공한 소스에 따름 |

---

## 6부. 무료 공개 시세 (키 없이 바로 쓰는 기본 모드) — 실제 확인 결과

2026-12-28, 이 작업 환경에서 **실제로 호출해 200 응답과 값을 확인**했습니다.

| 소스 | 엔드포인트 | 확인 결과 |
| --- | --- | --- |
| Yahoo Finance chart | `https://query1.finance.yahoo.com/v8/finance/chart/{심볼}?range=1d&interval=1d` | ✅ 지수 4개(`^KS11` 코스피, `^KQ11` 코스닥, `^GSPC` S&P 500, `^IXIC` 나스닥 종합) · 종목 11개(`005930.KS` 등 국내, `AAPL`·`NVDA`·`MSFT`·`TSLA`·`SCHD`·`JEPQ` 미국) 모두 응답 |
| Frankfurter (ECB 기준환율) | `https://api.frankfurter.app/latest?from=USD&to=KRW` | ✅ `{"amount":1.0,"base":"USD","date":"2026-12-24","rates":{"KRW":1334.75}}` |

**스크립트 실제 실행 결과(무료 모드, 2026-12-28 20:58 KST)**: `status=ok source=free / 지수 4/4 · 종목 11/11 · 오류 0건 (1.3초)`
예시 값: 코스피 5,139.09 (-2.05%) · 코스닥 737.7 (+0.06%) · S&P 500 7,430.93 (+0.71%) · 나스닥 25,187.15 (+0.63%) · USD/KRW 1,334.75 (ECB, 2026-12-24 기준) · 삼성전자 178,700원 · AAPL $345.67
(※ 위 값은 그 시점의 실제 조회값이며, 미래의 가격이 아닙니다.)

**주의할 점**
- Yahoo Finance chart 는 공개 웹이 쓰는 **비공식** JSON 엔드포인트입니다. 약관·형식·차단 정책이 예고 없이 바뀔 수 있고, 시세는 **지연·종가** 기준입니다.
- KIS 실서버 호출은 이 작업 환경의 아웃바운드 포트 제한(9443 차단) 때문에 **실제 호출로는 확인하지 못했고**, 공식 문서의 요청·응답 명세를 그대로 구현해 **모의 응답 테스트로 검증**했습니다. GitHub Actions(아웃바운드 제한 없음)에서 첫 실행 후 로그로 확인해 주세요.
- 무료 공개 시세는 **공개 저장소에 그대로 올라갑니다**(`data/quotes.json`). 종목 목록(`watchlist.config.json`)도 공개되므로, 개인적인 종목 구성이 드러나는 게 싫으면 7부를 참고하세요.

---

## 7부. 프라이버시 — 무엇이 공개되고, 어떻게 숨길까

### 공개 저장소에 올라가는 것 / 절대 안 올라가는 것
| 공개 저장소에 올라감 | 폰 브라우저(localStorage)에만 저장 — 절대 안 올라감 |
| --- | --- |
| `index.html`, `manifest.json`, `sw.js`, 아이콘 | 보유 종목 이름·티커·**평단·수량·평가금액** (`hold:*`) |
| `watchlist.config.json` (시세 받을 종목 목록) | 관심 종목의 PER·PBR·배당·메모 (`watch:*`) |
| `data/quotes.json` (그 종목들의 가격·등락률) | 일정 (`ev:*`), 적용 환율 (`setting:fx`), 자동 적용 설정 (`setting:syncfx`) |

### 더 가리려면 (선택)
1. **가장 간단**: `watchlist.config.json` 의 `quotes` 목록에서 **개인 보유 종목을 빼고** 지수 4개만 남기기 → 원할 때만 `보유`/`관심`에 직접 현재가를 입력. (티커가 목록에 없으면 매칭도 되지 않습니다.)
2. **저장소를 비공개로**: GitHub Free 플랜의 GitHub Pages 는 **공개 저장소에서만** 무료입니다(비공개 저장소 Pages 는 GitHub Pro/Team 이상). 대신 **Cloudflare Pages** 는 무료 플랜으로 **비공개 GitHub 저장소 연동을 지원**합니다(공식 문서: "Both private and public repositories are supported"; Free 플랜 빌드 500회/월 · 파일 20,000개 · 파일당 25MiB · 정적 대역폭 제한 없음).
   - Cloudflare 대시보드 → **Workers & Pages → Create → Pages → Connect to Git** → 저장소 선택 → **Build command 비움**, **Build output directory `/`** → Deploy
   - 결과 주소는 `https://<프로젝트>.pages.dev`
   - ⚠️ 솔직한 한계: 비공개 저장소라도 **Cloudflare Pages 사이트 자체는 공개 주소**입니다. 주소를 아는 사람은 `/data/quotes.json` 을 열 수 있으니, 주소를 공개하지 말고 필요하면 Cloudflare Zero Trust(Access)로 막으세요.
   - ⚠️ Cloudflare Pages 는 Git 연동과 Direct Upload 를 나중에 서로 바꿀 수 없습니다(공식 안내). 나중에 Actions 가 커밋한 `data/quotes.json` 을 자동 반영하려면 **Git 연동**으로 시작하세요. (커밋할 때마다 자동 배포 — 하루 6회 정도는 무료 빌드 500회/월 안에 충분)
3. **KIS 약관 관점**: KIS 시세는 "개인 투자 목적, 제3자 제공 불가"입니다. **KIS 모드라면 공개 저장소 대신 비공개 저장소 + Cloudflare Pages(또는 비공개 접근)** 를 권장합니다.

---

## 8부. 다른 증권사 Open API 간단 비교 (2026-12-28 공식 페이지 확인 범위)

| 항목 | 한국투자증권 **KIS Developers** | 키움증권 **REST API** | 토스증권 **Open API** | LS증권 **OPEN API** |
| --- | --- | --- | --- | --- |
| 방식 | REST + WebSocket | REST + WebSocket | 통합 REST(국내·해외 단일) + 실시간 시세 | REST + WebSocket |
| 계좌·신청 | 한투 계좌 + ID 등록 → 홈페이지/앱/포털 신청 | 키움 계좌 + HTS ID 연결 → openapi.kiwoom.com `API 사용신청` | 토스증권 계좌 → PC 웹(WTS) `설정 > Open API` | LS 계좌 → xingAPI 신청 후 OPEN API 신청 |
| 키 | APP Key / APP Secret (실전·모의 별도) | App Key / Secret Key (실전·모의 별도) | client_id / client_secret | APP Key / Secret Key |
| IP 등록 | **불필요** (FAQ 기준) | **실전 필요** (App Key 발급 시 서버 IP 등록) | **필수** — 허용 IP 미등록 시 403 | 문서상 등록 절차 없음 |
| 토큰 유효 | 24시간 (`expires_in` 86400) | 24시간 (`expires_dt`) | 86,400초(24시간) | 86,400초(24시간)(또는 익일 07시까지) |
| 호출 한도 | 실전 **18건/초** · 모의 **1건/초** · 신규 3영업일 3건/초 (2026.04.20 공지) | TR(함수)별 차등 — OAuth 토큰 초당 5회 안내, 2026-12 공지에서 조회 5회·차트 3회·계좌 1회 등으로 하향(2차 자료) | 약관상 호출 제한 정책 게시(구체 수치는 공식 페이지에서 확인 필요) | TR별 초당 전송 건수 (TR 문서 확인 필요) |
| 요금 | 개인 무료 (별도 구분 없음) | API 무료, 매매 수수료·거래세 별도(2차 자료) | 약관 제5조① "이용 대가로 수수료를 납부" 조항 존재 · 제10조 위탁수수료 → **API 이용료 정책은 API 홈페이지 확인 필요** | 계좌 보유 고객 제공 (이용료 자료 미확인) |
| 시세 이용 범위 | 개인 투자 목적 한정 · 제3자 제공 불가 | 약관 원문 미확인 | 약관 제5조③ 개인 매매 목적 한정 · 제3자 제공·배포·상업적 활용 금지 | 약관 원문 미확인 |
| 공식 안내 | apiportal.koreainvestment.com · github.com/koreainvestment/open-trading-api | openapi.kiwoom.com | corp.tossinvest.com/ko/open-api (2026-08-25 정식 출시) | ls-sec.co.kr xingapi · openapi.ls-sec.co.kr |
| **GitHub Actions 와 궁합** | ✅ **가장 좋음** — IP 등록 없음, 문서·예제 풍부, 한글 문서 | ⚠️ 실전은 IP 등록 필요 → Actions 러너 IP(매번 바뀜)와 상충 | ⚠️ 허용 IP 등록 필수 → Actions 유동 IP와 상충 | ⚠️ 세부 한도·IP 정책 확인 필요 |

**결론**: "무료 + GitHub Actions 자동 갱신 + 국내·해외 시세" 조합에서는 **KIS Developers 가 가장 현실적**입니다.

---

## 9부. 내 설정 바꾸기 · 직접 실행하기

### 종목/지수 바꾸기 — `watchlist.config.json`
```json
{ "symbol": "005930", "name": "삼성전자", "market": "KR" }
{ "symbol": "AAPL", "name": "Apple", "market": "US", "kis_excd": ["NAS", "NYS", "AMS"] }
```
- `market`: `"KR"` 또는 `"US"`. 국내 티커는 6자리 코드(ETF 포함, 예 `360750`), 미국은 티커(예 `AAPL`).
- `yahoo`: 직접 지정하면 Yahoo 심볼을 바꿔 쓸 수 있음 (국내 기본 `티커.KS`, 코스닥은 `"yahoo_suffix": ".KQ"`).
- `kis_excd`: KIS 해외 현재가 조회 시 시도할 거래소 코드 순서(기본 `NAS → NYS → AMS`).
- **개인 정보(수량·평단)는 여기에 적지 마세요.** 여기는 "가격만 물어볼 종목 목록"입니다.
- 바꾼 뒤에는 Actions 탭에서 **Run workflow** 를 한 번 눌러 `data/quotes.json` 을 갱신하세요.

### 내 PC에서 직접 실행
```bash
python3 scripts/fetch_quotes.py --verbose            # KIS 키가 환경변수에 없으면 무료 모드
KIS_APP_KEY=... KIS_APP_SECRET=... python3 scripts/fetch_quotes.py --verbose   # KIS 모드(실전 키)
python3 scripts/fetch_quotes.py --force-free         # 키가 있어도 무료 소스만
python3 scripts/fetch_quotes.py --out /tmp/q.json    # 다른 파일에 저장(테스트)
```
- 오류가 나도 **이전에 받아 둔 정상 값을 지우지 않습니다** (`stale: true` 표시). 모든 소스가 실패하면 `status: "error"` 를 기록하고 앱은 오프라인 저장본을 보여 줍니다.
- 필요 패키지: 없음 (파이썬 3.9+ 표준 라이브러리만 사용).

### 앱 파일을 고쳤다면
- `sw.js` 의 `CACHE_NAME` 을 `stock-board-pwa-v1` → `stock-board-pwa-v2` 로 올려 주세요. 그래야 폰의 오래된 캐시가 새 파일로 바뀝니다.
- 앱은 열 때마다 `data/quotes.json` 을 새로 읽습니다(스케줄 실행은 하루 6번: 월~금 5회 + 토요일 아침 1회). 시세 파일만 Actions 가 갱신하면 앱 코드는 그대로여도 됩니다.

---

## 10부. 자주 겪는 문제 (Troubleshooting)

| 증상 | 원인 · 해결 |
| --- | --- |
| Actions 실행은 되는데 커밋 단계에서 실패 | **Settings → Actions → General → Workflow permissions** 를 `Read and write permissions` 로 바꾸고 Save |
| Actions 일정이 멈췄다 | 공개 저장소 60일 무활동 규칙. **Actions 탭 → 워크플로 선택 → Enable workflow** 후 **Run workflow** |
| 시세 기준 시각이 오래됐다 | 휴장일(주말·공휴일)에는 가격이 그대로입니다. cron 지연도 몇 분~수십 분 가능. `Actions → Run workflow` 로 수동 갱신 |
| 앱 카드에 "시세 없음" | ① 배포 주소가 `https://…` 인지, ② `data/quotes.json` 이 `index.html` 과 같은 루트의 `data/` 폴더에 있는지, ③ 첫 Actions 실행을 했는지 확인 → **새로고침** |
| KIS 키를 넣었는데 출처가 "무료 공개 시세" | Actions 로그에서 `KIS 인증 실패` 메시지 확인. ① Secret 이름이 정확한지(`KIS_APP_KEY`, `KIS_APP_SECRET` — 대소문자 구분) ② **실전** 앱키인지(모의 앱키 → 실패 후 자동으로 무료 소스 대체) ③ 앱키/시크릿에 앞뒤 공백이 없는지 |
| `EGW00133` 토큰 오류 | 토큰은 1분에 1회만 발급됩니다. 워크플로를 1분 안에 여러 번 수동 실행하지 마세요. 다음 실행 때 자동으로 다시 발급합니다 |
| `EGW00201` 초당 거래건수 초과 | 신규 앱키(3영업일간 1초당 3건)이거나 다른 프로그램과 같은 키를 동시에 쓴 경우. 스크립트는 0.35초 간격이라 보통 안전합니다 |
| 앱 설치 메뉴가 안 보인다 | Pickle 안 간이 브라우저에서는 설치 불가. **Chrome·삼성 브라우저**에서 주소를 열고 메뉴에서 설치/홈 화면 추가. (HTTPS 필수) |
| 앱을 새로 올렸는데 예전 화면이 보인다 | `sw.js` 의 `CACHE_NAME` 버전(v1→v2)을 올리거나, 브라우저 설정에서 사이트 데이터를 지우고 다시 열기 |

---

## 11부. 출처 (2026-12-28 직접 확인)

**한국투자증권 KIS Developers (공식)**
- 포털 홈: `https://apiportal.koreainvestment.com/intro`
- Open API 서비스 소개 (시세 이용 범위·인증·제공 기능): `https://apiportal.koreainvestment.com/about-open-api`
- 서비스 이용안내 (STEP 01~05, 접근토큰/웹소켓 키 유효시간 24시간): `https://apiportal.koreainvestment.com/about-howto`
- 개요 (도메인·TLS): `https://apiportal.koreainvestment.com/apiservice`
- API 문서(개별):
  - `…/apiservice-apiservice?/uapi/domestic-stock/v1/quotations/inquire-price` (FHKST01010100)
  - `…/apiservice-apiservice?/uapi/overseas-price/v1/quotations/price` (HHDFS00000300, 해외 무료 지연시세 안내)
  - `…/apiservice-apiservice?/uapi/domestic-stock/v1/quotations/inquire-index-price` (FHPUP02100000, 모의 미지원)
  - `…/apiservice-apiservice?/uapi/overseas-price/v1/quotations/inquire-daily-chartprice` (FHKST03030100)
  - `…/apiservice-apiservice?/oauth2/tokenP`
- 공지 「API 호출 유량 안내 (REST, 웹소켓) (2026.04.20 기준)」: `https://apiportal.koreainvestment.com/community/10000000-0000-0011-0000-000000000001/post/d0d1a83f-6f8d-4437-9700-6d26702fd989`
- 공식 GitHub: `https://github.com/koreainvestment/open-trading-api` (README, `stocks_info/overseas_index_code.py`, `frgn_code.mst`)

**GitHub / Cloudflare (공식 문서)**
- GitHub plans (GitHub Free: Pages in public repositories / Actions $12 included usage): `https://docs.github.com/en/get-started/learning-about-github/githubs-plans`
- Creating a GitHub Pages site (공개 저장소 + GitHub Free 조건): `https://docs.github.com/en/pages/getting-started-with-github-pages/creating-a-github-pages-site`
- Managing GitHub Actions settings (Workflow permissions 기본 read-only, 워크플로 파일에서 조정): `https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/enabling-features-for-your-repository/managing-github-actions-settings-for-a-repository`
- Workflow syntax (`permissions`): `https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax`
- Disabling and enabling a workflow (공개 저장소 60일 무활동 시 예약 워크플로 비활성화): `https://docs.github.com/en/actions/how-tos/manage-workflow-runs/disable-and-enable-workflows`
- Cloudflare Pages Limits: `https://developers.cloudflare.com/pages/platform/limits/`
- Cloudflare Pages Git integration (private·public repositories supported): `https://developers.cloudflare.com/pages/get-started/git-integration/`

**다른 증권사 (공식 페이지)**
- 키움 REST API OAuth 문서: `https://openapi.kiwoom.com/guide/apiGuideContents/a1/au10001` · 서비스 소개: `https://www.kiwoom.com/m/customer/download/VChannelOpenApiView`
- 토스증권 Open API 정식 출시 보도자료(2026-08-25): `https://home.tossinvest.com/ko/news-room/detail?id=52615` · 오픈 API 이용약관: `https://corp.tossinvest.com/ko/terms/v2?id=752`
- LS증권 OPEN API 안내: `https://www.ls-sec.co.kr/xingapi/openapi/info.jsp?front_menu_no=1687&left_menu_no=360&parent_menu_no=360` · `https://openapi.ls-sec.co.kr/about-openapi` · `https://openapi.ls-sec.co.kr/howto-use`

**무료 공개 시세 (실제 호출 확인)**
- Yahoo Finance chart: `https://query1.finance.yahoo.com/v8/finance/chart/^GSPC?range=1d&interval=1d` 등
- Frankfurter: `https://api.frankfurter.app/latest?from=USD&to=KRW`

---

*이 문서와 패키지는 기록·확인용이며 투자 권유가 아닙니다. 시세는 지연·종가일 수 있고, 투자 판단과 그 책임은 본인에게 있습니다.*
