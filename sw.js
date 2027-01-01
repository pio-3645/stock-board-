/* 주식 보드 — Service Worker
 * · 앱 HTML(index.html · 시작 주소): network-first (새 배포 직후에도 최신 화면을 먼저 받고, 오프라인이면 캐시로 엽니다)
 * · 앱 셸(manifest · 아이콘): cache-first (오프라인에서도 앱이 열림)
 * · data/quotes.json · data/scanner.json: network-first (인터넷에서 최신 데이터를 먼저 받고, 실패하면 캐시 사용)
 * 앱 파일을 고친 뒤에는 아래 CACHE_NAME 의 v1 숫자를 올려 주세요. (v1 → v2)
 * · v2 (2026-12-29): 전 종목 검색(Worker) 설정 · 종목 검색 → 현재가 자동 입력 추가
 * · v3 (2026-12-29): 검색 결과 선택 항목 포커스 표시 정리
 * · v4 (2026-12-29): 차트 탭 추가(일봉 캔들 · 거래량 · EMA 20/50/200/400 · BUY/SELL 지표 시그널)
 * · v5 (2026-12-29): 분석 탭 추가(지표 요약 · 과거 시그널 백테스트 · 자산 곡선)
 * · v6 (2026-12-29): 캐시 정리를 stock-board-pwa- 접두사 캐시로만 한정 (같은 도메인의 다른 PWA 캐시 보존)
 * · v7 (2026-12-31): 후보 스캐너 탭 추가(data/scanner.json network-first · 7개 탭)
 * · v8 (2026-12-31): 예시 시드·예시 차트 제거, 자동 선별 상위 10종목 + 9시 전 거래량 상위 10종목 + 관심 탭 자동 후보 연동
 * · v9 (2026-12-31): 검색 풀을 시세+후보 스캔(전체 71종목·자동 선별·9시 전 거래량)으로 확장, 검색 결과 탭 시 종목명·코드·시장·현재가 자동 입력 + 확인 칩, 보유 모달의 내 매수 정보(평단가 별도 입력) 구역
 * · v10 (2026-12-31): 국내주식(KR) / 미국주식(US) 검색 세그먼트 탭 분리 + 미국 대표 주식·ETF 60종목·한글 별칭 검색 + 국내 보강 목록,
 *                     앱 HTML 을 network-first 로 바꿔 새 배포 직후 옛 화면이 남지 않게 함(skipWaiting + clients.claim 유지 · stock-board-pwa- 접두사 격리 유지)
 * · v11 (2027-01-01): 별도 상단 검색 칸을 없애고 종목명 칸(#holdName · #watchName) 자체를 검색 입력으로 통합 —
 *                     종목명 칸에 입력해도 로컬 183종목 + Worker 전 종목 실시간 검색 드롭다운·현재가 자동 입력,
 *                     수정 모드에서는 직접 입력(input)할 때만 드롭다운을 열고 평단가·수량·메모·섹터는 유지
 */
const CACHE_NAME = 'stock-board-pwa-v11';
const CACHE_PREFIX = 'stock-board-pwa-';
const APP_SHELL = [
  './',
  './index.html',
  './manifest.json',
  './icons/icon-192.png',
  './icons/icon-512.png',
  './watchlist.config.json'
];

self.addEventListener('install', event => {
  event.waitUntil(
    caches.open(CACHE_NAME)
      .then(cache => cache.addAll(APP_SHELL))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', event => {
  event.waitUntil(
    caches.keys()
      .then(keys => Promise.all(
        keys.filter(key => key.startsWith(CACHE_PREFIX) && key !== CACHE_NAME).map(key => caches.delete(key))
      ))
      .then(() => self.clients.claim())
  );
});

function offlineQuotesResponse() {
  return new Response(
    JSON.stringify({ status: 'offline', source: 'none', source_label: '오프라인', updated_at_kst: null, indices: [], quotes: [], errors: ['offline'] }),
    { status: 503, headers: { 'Content-Type': 'application/json; charset=utf-8' } }
  );
}

function offlineScannerResponse() {
  return new Response(
    JSON.stringify({ status: 'offline', source: 'none', source_label: '오프라인', updated_at_kst: null, universe: { requested: 0, success: 0, failed: 0, errors: [] }, stocks: [] }),
    { status: 503, headers: { 'Content-Type': 'application/json; charset=utf-8' } }
  );
}

self.addEventListener('fetch', event => {
  if (event.request.method !== 'GET') return;
  const requestUrl = new URL(event.request.url);
  if (requestUrl.origin !== self.location.origin) return;

  // 1) 시세 JSON 은 항상 네트워크 우선 (주식 가격은 최신이어야 하므로)
  if (requestUrl.pathname.endsWith('/data/quotes.json')) {
    event.respondWith(
      fetch(event.request, { cache: 'no-store' })
        .then(response => {
          if (response && response.ok) {
            const copy = response.clone();
            caches.open(CACHE_NAME).then(cache => cache.put('./data/quotes.json', copy));
          }
          return response;
        })
        .catch(() =>
          caches.match('./data/quotes.json', { ignoreSearch: true })
            .then(cached => cached || offlineQuotesResponse())
        )
    );
    return;
  }

  // 1-b) 후보 스캐너 JSON 도 네트워크 우선 (하루 1~2회 갱신이라 캐시는 오프라인 폴백용)
  if (requestUrl.pathname.endsWith('/data/scanner.json')) {
    event.respondWith(
      fetch(event.request, { cache: 'no-store' })
        .then(response => {
          if (response && response.ok) {
            const copy = response.clone();
            caches.open(CACHE_NAME).then(cache => cache.put('./data/scanner.json', copy));
          }
          return response;
        })
        .catch(() =>
          caches.match('./data/scanner.json', { ignoreSearch: true })
            .then(cached => cached || offlineScannerResponse())
        )
    );
    return;
  }

  // 1-c) 앱 HTML(시작 주소 · index.html)은 네트워크 우선 —
  //      새 버전을 배포해도 폰이 캐시에 남은 옛 HTML(옛 검색 풀)을 계속 보여 주지 않게 합니다.
  //      오프라인이면 APP_SHELL 로 미리 받아 둔 ./index.html 로 엽니다.
  if (event.request.mode === 'navigate'
    || requestUrl.pathname.endsWith('/index.html')
    || requestUrl.pathname.endsWith('/stock-board-/')
    || requestUrl.pathname.endsWith('/stock-board-')) {
    event.respondWith(
      fetch(event.request, { cache: 'no-store' })
        .then(response => {
          if (response && response.ok) {
            const copy = response.clone();
            caches.open(CACHE_NAME).then(cache => cache.put('./index.html', copy));
          }
          return response;
        })
        .catch(() =>
          caches.match('./index.html', { ignoreSearch: true })
            .then(cached => cached || new Response('', { status: 504, statusText: 'Offline' }))
        )
    );
    return;
  }

  // 2) 그 밖의 앱 셸(아이콘 · manifest 등)은 캐시 우선, 없으면 네트워크에서 받아 캐시에 저장
  event.respondWith(
    caches.match(event.request, { ignoreSearch: true }).then(cached => {
      if (cached) return cached;
      return fetch(event.request)
        .then(response => {
          if (response && response.ok && response.type === 'basic') {
            const copy = response.clone();
            caches.open(CACHE_NAME).then(cache => cache.put(event.request, copy));
          }
          return response;
        })
        .catch(() => {
          if (event.request.mode === 'navigate') {
            return caches.match('./index.html');
          }
          return new Response('', { status: 504, statusText: 'Offline' });
        });
    })
  );
});
