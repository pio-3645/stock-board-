#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
주식 보드 — 급등 전 후보 스캐너 (Python 표준 라이브러리만 사용 · 외부 패키지 0개)

GitHub Actions(또는 내 PC)에서 하루 1~2번 실행되어
국내 상장 주식(코스피·코스닥 시가총액 상위 약 300종목 — 보통주·우선주만, ETF·ETN 제외)의
일봉 3년치를 무료 공개 데이터로 받아 4가지 기술적 조건을 점수화한 뒤
`data/scanner.json` 을 갱신합니다.

  · 유니버스(국내 전용): 네이버페이 증권 시가총액 순위 API
        https://m.stock.naver.com/api/stocks/marketValue/{KOSPI|KOSDAQ}?page=1&pageSize=100
      → 코스피 시가총액 상위 190 + 코스닥 시가총액 상위 100 (ETF·ETN 제외, stockEndType=stock)
      + 대표 중견 IT·반도체·기판 종목(EXTRA_STOCKS, 007810 코리아써키트 등)
      + watchlist.config.json 의 국내(KR) 종목 중 ETF가 아닌 종목
  · 요청 부담을 줄이기 위해 워커(기본 4개)로 나눠 받고, 종목당 재시도·백오프와
    전체 제한 시간(--timeout-seconds, 기본 480초) 안전장치를 둡니다.
  · 일봉: 네이버 금융 일별 시세 (기본)
        https://api.finance.naver.com/siseJson.naver?symbol={code}&requestType=1&startTime=YYYYMMDD&endTime=YYYYMMDD&timeframe=day
      실패하면 Yahoo Finance chart 엔드포인트로 대체 시도
        https://query1.finance.yahoo.com/v8/finance/chart/{code}.{KS|KQ}?range=3y&interval=1d

이 파일은 참고용 기술적 조건 점수만 계산합니다. 매수·매도 추천이 아니며
공시·실적·뉴스 확인은 별도입니다. 앱(HTML/JS)에는 API 키가 필요 없습니다.

v3 추가(같은 일봉 데이터로 계산 — 추가 API 호출은 외인·기관 수급 1회뿐):
  · 보조지표 4종: RSI(14) · 볼린저밴드(20,2) · MACD(12,26,9) · 다이버전스(근사 감지)
  · 가격 구조 3종: 일목균형표(9,26,52) 구름대 · 피보나치 되돌림(120봉) · 지지/저항(근사)
  · 주도주 5조건: ①장대양봉 후 거래량 감소 눌림 ②5·20일선 수렴 ③거래대금 500억↑
    ④20일 고가 종가 돌파 ⑤외인·기관 동반 순매수(네이버페이 증권 투자자별 매매동향,
    조회 실패 시 가짜 값 없이 '미수집(출처 확인 필요)'으로 표시)

사용 예:
    python scripts/scan_candidates.py
    python scripts/scan_candidates.py --out /tmp/scanner.json --verbose
    python scripts/scan_candidates.py --kospi 5 --kosdaq 5 --verbose   # 빠른 테스트
"""
from __future__ import annotations

import argparse
import ast
import datetime as dt
import json
import math
import os
import random
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = ROOT / "watchlist.config.json"
DEFAULT_OUT = ROOT / "data" / "scanner.json"

KST = dt.timezone(dt.timedelta(hours=9), "KST")

NAVER_MARKET_VALUE = "https://m.stock.naver.com/api/stocks/marketValue/{market}?page={page}&pageSize={size}"
NAVER_DAILY = (
    "https://api.finance.naver.com/siseJson.naver"
    "?symbol={code}&requestType=1&startTime={start}&endTime={end}&timeframe=day"
)
# v3 — 외인·기관 동반 순매수 확인용. 네이버페이 증권 '투자자별 매매동향'(최근 10거래일, 공개·무료).
#   실패(차단·지연·형식 오류)하면 가짜 값을 만들지 않고 status='uncollected' 로 표시합니다.
NAVER_INVESTOR_TREND = "https://m.stock.naver.com/api/stock/{code}/trend"
INVESTOR_SOURCE_LABEL = "네이버페이 증권 투자자별 매매동향(최근 10거래일)"

# 대표 중견 IT·반도체·기판 종목 — 시가총액 상위 목록 밖으로 밀려도 항상 스캔 대상에 넣습니다.
#  · 코드와 종목명은 2027-01-02 네이버페이 증권 실시간 조회(polling.finance.naver.com)로 확인한
#    실제 상장 종목만 적었습니다. (지어낸 코드 0건 — 중복은 build_universe 에서 자동 제거)
EXTRA_STOCKS = [
    # 기판·PCB
    {"code": "007810", "name": "코리아써키트", "market": "KOSPI"},
    {"code": "195870", "name": "해성디에스", "market": "KOSPI"},
    {"code": "090460", "name": "비에이치", "market": "KOSPI"},
    {"code": "051370", "name": "인터플렉스", "market": "KOSDAQ"},
    # 반도체·장비·부품
    {"code": "101490", "name": "에스앤에스텍", "market": "KOSDAQ"},
    {"code": "122640", "name": "예스티", "market": "KOSDAQ"},
    {"code": "033640", "name": "네패스", "market": "KOSDAQ"},
    {"code": "093370", "name": "후성", "market": "KOSPI"},
    {"code": "161580", "name": "필옵틱스", "market": "KOSDAQ"},
    # 보안·로봇
    {"code": "263860", "name": "지니언스", "market": "KOSDAQ"},
    {"code": "388720", "name": "유일로보틱스", "market": "KOSDAQ"},
]

# 국내 ETF 브랜드 접두사 — 관심 목록(watchlist)에 ETF가 들어와도 스캔 대상(보통주·우선주)에서 뺍니다.
ETF_NAME_PREFIXES = (
    "TIGER", "KODEX", "ARIRANG", "KBSTAR", "HANARO", "SOL", "ACE", "RISE", "PLUS",
    "TIMEFOLIO", "WON", "히어로즈", "파워", "마이티", "에셋플러스", "BNK", "마이다스",
)

YAHOO_CHART = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range=3y&interval=1d"

# 9시 전 거래량 상위 10종목 — 네이버페이 증권 '실시간 랭킹 > 거래량 상위' 공개 API
#  · exchangeType=krx : 한국거래소(KRX) 직전 거래일 마감 기준 거래량 상위 (코스피+코스닥)
#  · exchangeType=nxt : 넥스트레이드(NXT) 기준 — NXT 프리마켓(08:00~08:50) 운영 중에는 프리마켓 체결 기준
NAVER_RANKING_API = "https://stock.naver.com/api/domestic/market/stock/ranking"
NAVER_REALTIME_NXT = "https://polling.finance.naver.com/api/realtime/domestic/NXT/stock/005930"
NAVER_REALTIME_KRX = "https://polling.finance.naver.com/api/realtime/domestic/stock/005930"
RANKING_SOURCE_URL = "https://stock.naver.com/market/stock/kr/stocklist/trading"
VOLUME_TOP_LIMIT = 10
TOP_CANDIDATE_LIMIT = 10

STATE_LABELS = {
    "retest_hold": "돌파 후 지지 확인",
    "fresh_break": "돌파 직후 · 대기",
    "failed_break": "선 안 복귀 · 주의",
    "near": "돌파 근접",
    "below": "돌파 전",
}

NAVER_MOBILE_STOCK = "https://m.stock.naver.com/domestic/stock/{code}"
KIND_CORP_DISCLOSURE = (
    "https://kind.krx.co.kr/disclosure/searchdisclosurebycorp.do"
    "?kosreq=y&method=searchDisclosureByCorpMain&searchCorpName={code}"
)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36 stock-board-scanner/1.0"
)

HTTP_TIMEOUT = 20
HTTP_RETRIES = 2

# ---- 점수화 기준 (앱의 '계산 기준' 안내와 같은 값이어야 합니다) ----
THRESHOLDS = {
    "energy_ma_spread_pct": 4.5,        # 5·20·60일 이평선 밀집도 ≤ 4.5%
    "energy_range20_pct": 15.0,         # 20일 변동폭 ≤ 15%
    "energy_range_contract_ratio": 0.8, # 20일 변동폭 < 직전 20일 × 0.8
    "volume_ratio_5v20": 1.8,           # 5일 평균 거래량 / 20일 평균 ≥ 1.8배
    "volume_ratio_1v20": 2.0,           # 당일 거래량 / 20일 평균 ≥ 2.0배
    "down_volume_ratio": 0.8,           # 하락일 평균 거래량 < 상승일 평균 × 0.8
    "breakout_box_pos_pct": -5.0,       # 60일 고점 대비 -5% 이내
    "breakout_min_value_eok": 30.0,     # 최근 5일 평균 거래대금 ≥ 30억원 (종가×거래량 근사)
    "monthly_base_ret12m_abs_pct": 15.0,  # 바닥 횡보: 최근 12개월 ±15% 이내
    "monthly_base_3m_range_pct": 12.0,    # 최근 3개월 월봉 변동 12% 이내
    "monthly_base_slope_pct": -5.0,       # 월봉 10개월선 기울기 ≥ -5%
    "ma200_turn_tolerance": 0.998,        # 200일선이 20일 전보다 0.2% 이상 낮지 않음
    "min_bars": 120,                      # 분석에 필요한 최소 일봉 수
}

PATTERN_CATALOG = [
    {"id": "cup_handle", "rank": 1, "name": "컵앤핸들", "type": "추세 지속·반전", "rise": "54%", "win": "95%"},
    {"id": "box_breakout", "rank": 2, "name": "박스권 상단 돌파", "type": "추세 지속", "rise": "51%", "win": "85%"},
    {"id": "double_bottom_round", "rank": 3, "name": "둥근 쌍바닥", "type": "바닥 반전", "rise": "50%", "win": "88%"},
    {"id": "rounding_bottom", "rank": 4, "name": "원형 바닥", "type": "바닥 반전", "rise": "48%", "win": "96%"},
    {"id": "triple_bottom", "rank": 5, "name": "삼중 바닥", "type": "바닥 반전", "rise": "46%", "win": "87%"},
    {"id": "big_w", "rank": 6, "name": "큰 W자 쌍바닥", "type": "바닥 반전", "rise": "46%", "win": "91%"},
    {"id": "inverse_hns", "rank": 7, "name": "역헤드앤숄더", "type": "바닥 반전", "rise": "45%", "win": "89%"},
    {"id": "ascending_triangle", "rank": 8, "name": "상승 삼각형", "type": "추세 지속", "rise": "43%", "win": "83%"},
    {"id": "high_tight_flag", "rank": 9, "name": "높고 좁은 깃발", "type": "급등 지속", "rise": "39%", "win": "85%"},
    {"id": "falling_wedge", "rank": 10, "name": "하락 쐐기", "type": "하락 반전·지속", "rise": "38%", "win": "-"},
]
PATTERN_META = {p["id"]: p for p in PATTERN_CATALOG}

CRITERIA_TEXT = {
    "patterns": "규칙 기반 근사 감지(참고용): 일봉 스윙 고점·저점(앞뒤 5일), 구간 고점·저점, 변동폭, 거래량 비교 같은 단순 규칙으로 모양만 비슷한지 본 것입니다. "
                "실제 차트 패턴 인식이나 매매 신호가 아니며, 일치하는 패턴이 없으면 표시하지 않습니다.",
    "breakoutState": "저항선(직전 60일 고점, 최근 5봉 제외) 기준 현재 가격 위치만 나타내는 관찰 값입니다. "
                     "retest_hold=최근 20봉 내 저항선 돌파 후 저항선 부근(-3%~+3%)까지 눌림 후 현재 종가가 저항선 위 유지, "
                     "fresh_break=돌파했지만 아직 눌림·지지 확인 전, failed_break=최근 10봉 내 저항선을 넘었다가 현재 저항선 아래(-1% 미만)로 복귀, "
                     "near=저항선 -5% 이내 접근, below=그 외. 매매 지시가 아닙니다.", 
    "longTerm": "장기 추세: 종가 ≥ 200일선이고 200일선이 20일 전보다 하락하지 않았으면 '장기선 회복'. "
                "최근 12개월 등락 ±15% 이내·최근 3개월 월봉 변동 12% 이내·월봉 10개월선 기울기 -5% 이상이면 '바닥 횡보'. "
                "종가 > 200일선이고 12개월 +20% 이상이면 '장기 상승'. 그 외 '장기 하락'.",
    "energy": "에너지 응축: 5·20·60일 이평선 밀집도 (최대-최소)/20일선 ≤ 4.5% "
              "또는 20일 고저 변동폭이 직전 20일보다 20% 이상 축소되고 15% 이내.",
    "volume": "거래량 신호: 최근 5일 평균 거래량 / 20일 평균 ≥ 1.8배 "
              "또는 당일 거래량 / 20일 평균 ≥ 2.0배 또는 최근 10일 하락일 평균 거래량 < 상승일 평균 × 0.8(매도 물량 감소).",
    "breakout": "돌파/거래대금: 60일 고점 대비 -5% 이내(또는 20일 신고가)이고 "
                "최근 5일 평균 거래대금(종가×거래량 근사) ≥ 30억원.",
    "indicators": "보조지표 4종(참고용, 표준 공식): RSI(14)=최근 14일 상승분·하락분 평균 비율(Wilder), 30 이하 과매도·70 이상 과매수. "
                  "볼린저밴드(20일 이동평균 ± 2표준편차)=밴드 폭이 최근 120봉 하위 10% 수준이고 5봉 전보다 넓어지지 않았으면 스퀴즈, 5봉 전보다 5% 이상 좁으면 수축·10% 이상 넓으면 확장. "
                  "MACD(12,26,9)=MACD선·시그널선·히스토그램과 최근 10봉 내 골든/데드크로스. "
                  "다이버전스=최근 80봉 스윙 고·저점(앞뒤 3봉)에서 가격 극값과 RSI·MACD 방향이 엇갈리는지 보는 규칙 기반 근사 감지(참고용).",
    "priceStructure": "가격 구조 3종(참고용): 일목균형표(9,26,52)=전환선·기준선과 26봉 뒤로 이동한 선행스팬 1·2 구름대 대비 현재가 위치(구름 위/안/아래) 및 전환·기준선 교차. "
                      "피보나치 되돌림=최근 120봉 최고·최저 사이를 상승/하락 추세에 맞춰 0.236·0.382·0.5·0.618·0.786 비율로 나눈 가격과 현재가가 가장 가까운 구간. "
                      "지지/저항=최근 130봉 스윙 고·저점(앞뒤 5봉)과 최근 20일 고·저가 중 현재가에서 가장 가까운 아래/위 가격(근사).",
    "leader": "주도주 5조건(참고용): ①하루 +10% 이상 장대양봉 뒤 3~18거래일 사이에 최근 3일 평균 거래량이 장대양봉일 거래량의 절반 이하로 줄고 종가가 장대양봉 종가 -5% 이상·20일선 위·장대양봉 저가 위를 유지하며 고가 아래로 눌린 종목. "
              "②5일선과 20일선 간격 ±1.5% 이내 수렴. ③최근 거래일 또는 최근 5일 평균 거래대금(종가×거래량) 500억원 이상. "
              "④종가가 직전 20일 최고가를 넘어섬. ⑤최근 거래일 외국인·기관이 둘 다 순매수(네이버페이 증권 투자자별 매매동향, 조회 실패 시 미수집으로 표시).",
}

# 주도주 5조건 기준값 (앱의 조건 설명과 같은 값이어야 합니다)
LEADER_RULES = {
    "big_bull_pct": 10.0,
    "big_bull_min_bars_ago": 3,
    "big_bull_max_bars_ago": 18,
    "big_bull_vol_ratio_max": 0.5,
    "big_bull_hold_pct": -5.0,
    "ma_converge_pct": 1.5,
    "min_value_eok": 500.0,
}


# --------------------------------------------------------------------------- #
# 공통 유틸
# --------------------------------------------------------------------------- #
def log(msg: str, verbose: bool = False) -> None:
    if verbose:
        print(msg, file=sys.stderr)


class SkipStock(Exception):
    """요청은 성공했지만 분석에서 제외하는 종목(상장 초기 일봉 부족 · 거래정지 등).
    실패(errors)와 구분해 skipped 목록에 사유와 함께 기록합니다."""


def now_kst() -> dt.datetime:
    return dt.datetime.now(KST)


def iso(ts: dt.datetime) -> str:
    return ts.replace(microsecond=0).isoformat()


def to_float(value):
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        f = float(value)
        return f if math.isfinite(f) else None
    s = str(value).strip().replace(",", "")
    if s in ("", "-", "N/A", "null", "None"):
        return None
    try:
        f = float(s)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def r(value, digits=2):
    f = to_float(value)
    if f is None:
        return None
    return round(f, digits)


def http_request(url: str, *, verbose: bool = False, timeout: int = HTTP_TIMEOUT) -> str:
    last_err = None
    for attempt in range(HTTP_RETRIES + 1):
        throttle = False
        try:
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": USER_AGENT,
                    "Accept": "application/json, text/plain, */*",
                    "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.8",
                    "Referer": "https://m.stock.naver.com/",
                },
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                return raw.decode("utf-8", errors="replace")
        except urllib.error.HTTPError as e:
            last_err = f"HTTP {e.code}"
            # 429(요청 제한)·5xx(서버 일시 오류)는 더 길게 쉬었다 다시 시도합니다.
            throttle = (e.code == 429 or e.code >= 500)
        except Exception as e:  # noqa: BLE001 - 네트워크 오류는 모두 같은 방식으로 재시도
            last_err = str(e)
        if attempt < HTTP_RETRIES:
            base = 1.2 if throttle else 0.6
            time.sleep(base * (attempt + 1) + random.uniform(0, 0.4))
    raise RuntimeError(last_err or "request failed")


# --------------------------------------------------------------------------- #
# 유니버스 (시가총액 상위 + 관심 목록 국내 종목)
# --------------------------------------------------------------------------- #
def fetch_naver_universe(market: str, limit: int, verbose: bool = False) -> list:
    out = []
    if limit <= 0:
        return out
    page = 1
    size = 100
    max_pages = 30  # 한 페이지에 ETF·ETN 이 섞여 있어도 190종목까지는 충분히 받도록
    seen = set()
    while len(out) < limit and page <= max_pages:
        url = NAVER_MARKET_VALUE.format(market=market, page=page, size=size)
        data = json.loads(http_request(url, verbose=verbose))
        stocks = data.get("stocks") or []
        if not stocks:
            break
        for s in stocks:
            code = str(s.get("itemCode") or "").strip()
            name = str(s.get("stockName") or "").strip()
            end_type = str(s.get("stockEndType") or "").lower()
            if not code or not name or code in seen:
                continue
            if end_type and end_type != "stock":  # ETF·ETN 등은 제외 (보통주·우선주만)
                continue
            seen.add(code)
            out.append({"code": code, "name": name, "market": market})
            if len(out) >= limit:
                break
        if len(stocks) < size:
            break
        page += 1
    return out


def looks_like_etf(name: str) -> bool:
    n = (name or "").strip()
    return any(n.startswith(p) for p in ETF_NAME_PREFIXES)


def load_watchlist_kr(config_path: Path, verbose: bool = False) -> list:
    out = []
    try:
        cfg = json.loads(config_path.read_text(encoding="utf-8"))
        for q in cfg.get("quotes") or []:
            if str(q.get("market") or "").upper() != "KR":
                continue
            code = str(q.get("symbol") or "").strip()
            name = str(q.get("name") or code).strip()
            if not code:
                continue
            if looks_like_etf(name):  # 국내 ETF(예: TIGER 미국S&P500)는 스캔 대상에서 제외
                log(f"관심 목록 ETF 제외: {code} {name}", verbose)
                continue
            out.append({"code": code, "name": name, "market": "KR"})
    except Exception as e:  # noqa: BLE001
        log(f"watchlist.config.json 읽기 실패(무시): {e}", verbose)
    return out


def build_universe(config_path: Path, kospi_limit: int, kosdaq_limit: int, verbose: bool = False) -> list:
    seen = {}
    errors = []

    def add(items, source):
        for it in items:
            code = it["code"]
            if code in seen:
                continue
            seen[code] = dict(it, source=source)

    try:
        add(fetch_naver_universe("KOSPI", kospi_limit, verbose), "naver-marketcap-kospi")
    except Exception as e:  # noqa: BLE001
        errors.append(f"KOSPI 목록 실패: {e}")
        log(f"KOSPI 유니버스 실패: {e}", verbose)
    try:
        add(fetch_naver_universe("KOSDAQ", kosdaq_limit, verbose), "naver-marketcap-kosdaq")
    except Exception as e:  # noqa: BLE001
        errors.append(f"KOSDAQ 목록 실패: {e}")
        log(f"KOSDAQ 유니버스 실패: {e}", verbose)
    add(EXTRA_STOCKS, "curated-extras")
    add(load_watchlist_kr(config_path, verbose), "watchlist")

    universe = []
    for it in seen.values():
        src = it.get("source", "")
        if src.startswith("naver-marketcap"):
            mk = "KOSPI" if "kospi" in src else "KOSDAQ"
        elif src == "curated-extras":
            mk = it.get("market") if it.get("market") in ("KOSPI", "KOSDAQ") else "KOSPI"
        else:
            mk = "KOSPI" if it.get("market") == "KOSPI" else ("KOSDAQ" if it.get("market") == "KOSDAQ" else "KOSPI")
        it["market"] = mk
        # 시가총액 목록·추천 목록에서 온 종목은 시장 정보가 있고, 관심 목록은 시장 정보가 없으므로
        # 일봉을 받을 때 KS/KQ 둘 다 시도해 확인한다.
        it["marketKnown"] = src.startswith("naver-marketcap") or src == "curated-extras"
        universe.append(it)
    return universe, errors


# --------------------------------------------------------------------------- #
# 일봉 데이터
# --------------------------------------------------------------------------- #
def parse_naver_daily(text: str) -> list:
    text = (text or "").strip()
    if not text:
        return []
    rows = ast.literal_eval(text)
    if not rows or not isinstance(rows, list):
        return []
    bars = []
    for row in rows[1:]:
        if not isinstance(row, (list, tuple)) or len(row) < 6:
            continue
        date = str(row[0]).strip()
        if len(date) != 8 or not date.isdigit():
            continue
        o, h, l, c, v = (to_float(row[i]) for i in (1, 2, 3, 4, 5))
        if c is None or c <= 0:
            continue
        bars.append({
            "date": date,
            "open": o if o is not None else c,
            "high": h if h is not None else c,
            "low": l if l is not None else c,
            "close": c,
            "volume": max(0.0, v or 0.0),
        })
    bars.sort(key=lambda b: b["date"])
    return bars


def fetch_naver_daily(code: str, start: str, end: str, verbose: bool = False) -> list:
    url = NAVER_DAILY.format(code=code, start=start, end=end)
    text = http_request(url, verbose=verbose)
    return parse_naver_daily(text)


def fetch_yahoo_daily(code: str, market: str, verbose: bool = False) -> list:
    suffixes = ["KQ", "KS"] if market == "KOSDAQ" else ["KS", "KQ"]
    last_err = None
    for suf in suffixes:
        symbol = f"{code}.{suf}"
        url = YAHOO_CHART.format(symbol=symbol)
        try:
            data = json.loads(http_request(url, verbose=verbose))
            result = ((data or {}).get("chart") or {}).get("result") or []
            if not result:
                last_err = "empty"
                continue
            res = result[0]
            ts = res.get("timestamp") or []
            quote = ((res.get("indicators") or {}).get("quote") or [{}])[0]
            opens = quote.get("open") or []
            highs = quote.get("high") or []
            lows = quote.get("low") or []
            closes = quote.get("close") or []
            vols = quote.get("volume") or []
            bars = []
            for i, t in enumerate(ts):
                c = to_float(closes[i]) if i < len(closes) else None
                if c is None or c <= 0:
                    continue
                d = dt.datetime.fromtimestamp(int(t), tz=KST).strftime("%Y%m%d")
                o = to_float(opens[i]) if i < len(opens) else None
                h = to_float(highs[i]) if i < len(highs) else None
                l = to_float(lows[i]) if i < len(lows) else None
                v = to_float(vols[i]) if i < len(vols) else 0.0
                bars.append({
                    "date": d,
                    "open": o if o is not None else c,
                    "high": h if h is not None else c,
                    "low": l if l is not None else c,
                    "close": c,
                    "volume": max(0.0, v or 0.0),
                })
            bars.sort(key=lambda b: b["date"])
            if bars:
                return bars
            last_err = "no bars"
        except Exception as e:  # noqa: BLE001
            last_err = str(e)
    raise RuntimeError(f"Yahoo 실패: {last_err}")


def fetch_history(code: str, market: str, start: str, end: str, verbose: bool = False) -> tuple:
    """(bars, source) — 네이버 일봉 우선, 실패하면 Yahoo.

    데이터는 받았지만 최소 봉 수(min_bars)에 못 미치면 SkipStock(분석 제외)을 올립니다.
    """
    errs = []
    partial_bars = None
    try:
        bars = fetch_naver_daily(code, start, end, verbose)
        if len(bars) >= THRESHOLDS["min_bars"]:
            return bars, "naver"
        partial_bars = bars
        errs.append(f"naver rows={len(bars)}")
    except Exception as e:  # noqa: BLE001
        errs.append(f"naver: {e}")
    try:
        bars = fetch_yahoo_daily(code, market, verbose)
        if len(bars) >= THRESHOLDS["min_bars"]:
            return bars, "yahoo"
        if partial_bars is None or len(bars) > len(partial_bars):
            partial_bars = bars
        errs.append(f"yahoo rows={len(bars)}")
    except Exception as e:  # noqa: BLE001
        errs.append(f"yahoo: {e}")
    if partial_bars:
        raise SkipStock(f"일봉 {len(partial_bars)}개(최소 {THRESHOLDS['min_bars']}개 필요) — 상장 초기 등으로 분석 제외")
    raise RuntimeError("; ".join(errs))


def no_recent_trading(bars: list) -> bool:
    """최근 봉의 고가·저가·거래량이 0이면 거래정지 등으로 보고 분석에서 제외합니다."""
    if not bars:
        return True
    last = bars[-1]
    return (last.get("high") or 0) <= 0 or (last.get("low") or 0) <= 0 or (last.get("volume") or 0) <= 0


# --------------------------------------------------------------------------- #
# 지표 계산
# --------------------------------------------------------------------------- #
def sma(values: list, n: int):
    if n <= 0 or len(values) < n:
        return None
    return sum(values[-n:]) / n


def sma_at(values: list, n: int, end_index: int):
    """values[end_index-n+1 : end_index+1] 의 평균. end_index 는 0-based 포함."""
    if end_index - n + 1 < 0:
        return None
    return sum(values[end_index - n + 1: end_index + 1]) / n


def build_monthly(bars: list) -> list:
    months = {}
    order = []
    for b in bars:
        key = b["date"][:6]
        if key not in months:
            months[key] = {
                "month": key,
                "open": b["open"],
                "high": b["high"],
                "low": b["low"],
                "close": b["close"],
                "volume": b["volume"],
            }
            order.append(key)
        else:
            m = months[key]
            m["high"] = max(m["high"], b["high"])
            m["low"] = min(m["low"], b["low"])
            m["close"] = b["close"]
            m["volume"] += b["volume"]
    return [months[k] for k in sorted(order)]


def _pivot_indices(vals: list, kind: str, left: int = 5, right: int = 5) -> list:
    """앞뒤 left·right 봉 안에서 최고(high)·최저(low)인 봉의 인덱스 목록(양 끝 제외)."""
    out = []
    for i in range(left, len(vals) - right):
        window = vals[i - left:i + right + 1]
        if kind == "high":
            if vals[i] >= max(window) and vals[i] > vals[i - 1]:
                out.append(i)
        else:
            if vals[i] <= min(window) and vals[i] < vals[i - 1]:
                out.append(i)
    return out


def _lin_slope(values: list) -> float:
    """간단한 최소제곱 기울기(봉당 변화량). 값이 비어 있으면 0."""
    n = len(values)
    if n < 2:
        return 0.0
    xm = (n - 1) / 2.0
    ym = sum(values) / n
    denom = sum((i - xm) ** 2 for i in range(n))
    if denom == 0:
        return 0.0
    return sum((i - xm) * (values[i] - ym) for i in range(n)) / denom


def _pattern(pid: str, basis: str) -> dict:
    meta = PATTERN_META[pid]
    return {
        "id": pid,
        "rank": meta["rank"],
        "name": meta["name"],
        "type": meta["type"],
        "basis": basis,
    }


def detect_patterns(bars: list) -> list:
    """차트 패턴 10종을 '규칙 기반 근사 감지(참고용)'로 판정.

    스윙 고점·저점(앞뒤 5일), 구간 고점·저점, 변동폭, 거래량 비교 같은 단순 규칙만 사용합니다.
    실제 패턴 인식·매매 신호가 아니며, 규칙에 맞지 않으면 아무것도 반환하지 않습니다.
    """
    n = len(bars)
    if n < 60:
        return []
    # 거래정지 등으로 고가·저가가 0인 봉이 최근 구간에 끼면 나눗셈 오류가 나므로 패턴 판정을 건너뜁니다.
    if any((b.get("high") or 0) <= 0 or (b.get("low") or 0) <= 0 for b in bars[-130:]):
        return []
    closes = [b["close"] for b in bars]
    highs = [b["high"] for b in bars]
    lows = [b["low"] for b in bars]
    vols = [b["volume"] for b in bars]
    close = closes[-1]
    found = []

    # 공통: 스윙 고·저점(앞뒤 5봉)
    lo_piv = _pivot_indices(lows, "low", 5, 5)
    hi_piv = _pivot_indices(highs, "high", 5, 5)

    # 1) 컵앤핸들 — 왼쪽 고점 → 둥근 컵 바닥 → 고점 근처의 좁은 손잡이
    if n >= 100:
        seg_lo, seg_mid = n - 90, n - 15
        rim_rel = max(range(seg_lo, seg_mid), key=lambda i: highs[i])
        rim_high = highs[rim_rel]
        cup_rel = min(range(rim_rel + 1, seg_mid), key=lambda i: lows[i]) if rim_rel + 1 < seg_mid else None
        if cup_rel is not None and cup_rel - rim_rel >= 8:
            cup_low = lows[cup_rel]
            depth = (rim_high - cup_low) / rim_high * 100.0
            h_high, h_low = max(highs[-10:]), min(lows[-10:])
            h_range = (h_high - h_low) / close * 100.0
            rim_gap = (close / rim_high - 1.0) * 100.0
            if (
                12.0 <= depth <= 45.0
                and h_low >= cup_low + (rim_high - cup_low) * 0.5
                and h_high <= rim_high * 1.03
                and h_range <= 12.0
                and -12.0 <= rim_gap <= 5.0
                and close >= rim_high * 0.88
            ):
                found.append(_pattern(
                    "cup_handle",
                    f"컵 깊이 {depth:.0f}% · 손잡이 변동 {h_range:.1f}% · 왼쪽 고점 대비 {rim_gap:+.1f}%",
                ))

    # 2) 박스권 상단 돌파 — 60일 박스 폭 30% 이하 + 현 가격이 고점 -2% 이내/돌파
    if n >= 60:
        hi60 = max(highs[-60:])
        lo60 = min(lows[-60:])
        box_h = (hi60 - lo60) / lo60 * 100.0 if lo60 > 0 else 999.0
        box_pos = (close / hi60 - 1.0) * 100.0
        vol5, vol20 = sma(vols, 5) or 0.0, sma(vols, 20) or 0.0
        vr = vol5 / vol20 if vol20 > 0 else 0.0
        if 8.0 <= box_h <= 30.0 and box_pos >= -2.0 and box_pos <= 4.0:
            found.append(_pattern(
                "box_breakout",
                f"60일 박스 폭 {box_h:.0f}% · 고점 대비 {box_pos:+.1f}% · 거래량 {vr:.2f}배",
            ))

    # 3) 둥근 쌍바닥 — 90일 안 두 저점(간격 15~45봉, 높이 차 5% 이내) + 넥라인 근처
    pivs_recent = [i for i in lo_piv if i >= n - 90]
    if len(pivs_recent) >= 2:
        p1, p2 = pivs_recent[-2], pivs_recent[-1]
        gap = p2 - p1
        diff = abs(lows[p2] - lows[p1]) / min(lows[p1], lows[p2])
        neck = max(highs[p1:p2 + 1])
        depth = (neck - min(lows[p1], lows[p2])) / neck * 100.0 if neck > 0 else 0.0
        if 15 <= gap <= 45 and diff <= 0.05 and depth >= 10.0 and close >= neck * 0.90 and close <= neck * 1.06:
            found.append(_pattern(
                "double_bottom_round",
                f"두 저점 차이 {diff*100:.1f}% · 넥라인 대비 {(close/neck-1)*100:+.1f}% · 깊이 {depth:.0f}%",
            ))

    # 4) 원형 바닥 — 120일 구간의 최저점이 중앙(35~65%)에 있고 좌우가 완만한 U자
    if n >= 120:
        w = 120
        seg = list(range(n - w, n))
        low_rel = min(seg, key=lambda i: lows[i])
        pos = (low_rel - (n - w)) / (w - 1)
        left_high = max(highs[n - w:n - int(w * 0.45)])
        cup = lows[low_rel]
        decline = (left_high - cup) / left_high * 100.0 if left_high > 0 else 0.0
        recovery = (close - cup) / cup * 100.0 if cup > 0 else 0.0
        slope20 = _lin_slope(closes[-20:])
        if (
            0.33 <= pos <= 0.67
            and decline >= 15.0
            and recovery >= 10.0
            and close >= left_high * 0.85
            and slope20 > 0
        ):
            found.append(_pattern(
                "rounding_bottom",
                f"바닥이 120일 구간 {pos*100:.0f}% 지점 · 왼쪽 고점 대비 {(close/left_high-1)*100:+.1f}% · 바닥 대비 +{recovery:.0f}%",
            ))

    # 5) 삼중 바닥 — 130일 안 세 저점이 6% 이내로 비슷 + 넥라인 근처
    pivs130 = [i for i in lo_piv if i >= n - 130]
    if len(pivs130) >= 3:
        p1, p2, p3 = pivs130[-3], pivs130[-2], pivs130[-1]
        lv = [lows[p1], lows[p2], lows[p3]]
        spread = (max(lv) - min(lv)) / min(lv)
        neck = max(highs[p1:p3 + 1])
        depth = (neck - min(lv)) / neck * 100.0 if neck > 0 else 0.0
        if (
            p2 - p1 >= 8 and p3 - p2 >= 8 and p3 - p1 >= 25
            and spread <= 0.06 and depth >= 10.0
            and close >= neck * 0.90 and close <= neck * 1.08
        ):
            found.append(_pattern(
                "triple_bottom",
                f"세 저점 차이 {spread*100:.1f}% · 넥라인 대비 {(close/neck-1)*100:+.1f}% · 간격 {p3-p1}봉",
            ))

    # 6) 큰 W자 쌍바닥 — 간격 50봉 이상의 큰 두 저점(차 6% 이내, 깊이 15% 이상)
    pivs180 = [i for i in lo_piv if i >= n - 180]
    if len(pivs180) >= 2:
        p1, p2 = pivs180[-2], pivs180[-1]
        gap = p2 - p1
        diff = abs(lows[p2] - lows[p1]) / min(lows[p1], lows[p2])
        neck = max(highs[p1:p2 + 1])
        depth = (neck - min(lows[p1], lows[p2])) / neck * 100.0 if neck > 0 else 0.0
        if (
            gap >= 50 and p2 >= n - 45
            and diff <= 0.06 and depth >= 15.0
            and close >= neck * 0.88 and close <= neck * 1.08
        ):
            found.append(_pattern(
                "big_w",
                f"두 저점 간격 {gap}봉 · 차이 {diff*100:.1f}% · 넥라인 대비 {(close/neck-1)*100:+.1f}%",
            ))

    # 7) 역헤드앤숄더 — 왼어깨 < 머리(더 낮음) < 오른어깨, 두 넥라인이 비슷
    pivs150 = [i for i in lo_piv if i >= n - 150]
    if len(pivs150) >= 3:
        p1, p2, p3 = pivs150[-3], pivs150[-2], pivs150[-1]
        s1, head, s3 = lows[p1], lows[p2], lows[p3]
        shoulder_diff = abs(s1 - s3) / min(s1, s3)
        head_low = (min(s1, s3) - head) / min(s1, s3) * 100.0
        neck1 = max(highs[p1:p2 + 1])
        neck2 = max(highs[p2:p3 + 1])
        neck_gap = abs(neck1 - neck2) / max(neck1, neck2)
        neck = (neck1 + neck2) / 2.0
        if (
            p2 - p1 >= 8 and p3 - p2 >= 8
            and head_low >= 2.5 and shoulder_diff <= 0.06 and neck_gap <= 0.05
            and close >= neck * 0.92 and close <= neck * 1.08
        ):
            found.append(_pattern(
                "inverse_hns",
                f"머리가 어깨보다 {head_low:.1f}% 낮음 · 양 어깨 차이 {shoulder_diff*100:.1f}% · 넥라인 대비 {(close/neck-1)*100:+.1f}%",
            ))

    # 8) 상승 삼각형 — 40일 상단 저항이 평평하고 최근 저점이 높아짐 + 저항 근처
    if n >= 40:
        r1 = max(highs[-40:-20])
        r2 = max(highs[-20:])
        top_gap = abs(r1 - r2) / max(r1, r2)
        resistance = max(r1, r2)
        low_recent = min(lows[-10:])
        low_prev = min(lows[-30:-10])
        rise = (low_recent / low_prev - 1.0) * 100.0 if low_prev > 0 else 0.0
        if (
            top_gap <= 0.03 and rise >= 2.0
            and close >= resistance * 0.95 and close <= resistance * 1.04
        ):
            found.append(_pattern(
                "ascending_triangle",
                f"상단 저항 차이 {top_gap*100:.1f}% · 저점 +{rise:.1f}% · 저항 대비 {(close/resistance-1)*100:+.1f}%",
            ))

    # 9) 높고 좁은 깃발 — 직전 60일 안 급등(25% 이상) 뒤 최근 10일 좁은 조정
    if n >= 60:
        pole_slice = list(range(n - 60, n - 10))
        pole_high_i = max(range(n - 30, n - 2), key=lambda i: highs[i])
        prior = [i for i in pole_slice if i < pole_high_i]
        if prior:
            pole_low_i = min(prior, key=lambda i: lows[i])
            pole_gain = (highs[pole_high_i] / lows[pole_low_i] - 1.0) * 100.0 if lows[pole_low_i] > 0 else 0.0
            f_high, f_low = max(highs[-10:]), min(lows[-10:])
            flag_range = (f_high - f_low) / close * 100.0
            pullback = (highs[pole_high_i] - f_low) / highs[pole_high_i] * 100.0
            if (
                pole_high_i - pole_low_i <= 35
                and pole_gain >= 25.0 and flag_range <= 10.0 and pullback <= 12.0
                and close >= highs[pole_high_i] * 0.88
            ):
                found.append(_pattern(
                    "high_tight_flag",
                    f"직전 상승 +{pole_gain:.0f}% · 최근 10일 변동 {flag_range:.1f}% · 고점 대비 {(close/highs[pole_high_i]-1)*100:+.1f}%",
                ))

    # 10) 하락 쐐기 — 최근 20일 고점·저점이 모두 낮아지며 변동폭이 수렴 + 최근 반등 시도
    if n >= 50:
        h_recent, h_prev = max(highs[-20:]), max(highs[-50:-20])
        l_recent, l_prev = min(lows[-20:]), min(lows[-50:-20])
        range_recent = (h_recent - l_recent) / close * 100.0
        range_prev = (h_prev - l_prev) / closes[-21] * 100.0 if closes[-21] > 0 else 0.0
        if (
            h_recent < h_prev * 0.99 and l_recent < l_prev * 0.99
            and range_prev > 0 and range_recent <= range_prev * 0.75
            and close > closes[-6] and close > sum(closes[-5:]) / 5.0
        ):
            found.append(_pattern(
                "falling_wedge",
                f"고점 {(h_recent/h_prev-1)*100:+.1f}% · 저점 {(l_recent/l_prev-1)*100:+.1f}% · 변동폭 {range_prev:.0f}%→{range_recent:.0f}% · 최근 5일 반등",
            ))

    found.sort(key=lambda p: p["rank"])
    return found


# --------------------------------------------------------------------------- #
# v3 — 보조지표 4종 · 가격 구조 3종 · 주도주 5조건
#   참조: 「기술적 차트 분석 이론 또는 방법」 — 표준 공식을 그대로 계산한 참고용 값입니다.
#   · 보조지표: RSI(14) · 볼린저밴드(20, 2) · MACD(12, 26, 9) · 다이버전스(근사 감지)
#   · 가격 구조: 일목균형표(9, 26, 52) · 피보나치 되돌림(최근 120봉) · 지지/저항(근사)
#   · 주도주 5조건: ①장대양봉 후 거래량 감소 눌림 ②5·20일선 수렴 ③거래대금 500억 ④20일 고가 종가 돌파 ⑤외인·기관 동반 순매수
#   매수·매도 추천이 아닙니다.
# --------------------------------------------------------------------------- #
def _ema_series(values: list, n: int) -> list:
    out = [None] * len(values)
    if n <= 0 or len(values) < n:
        return out
    k = 2.0 / (n + 1)
    out[n - 1] = sum(values[:n]) / n
    for i in range(n, len(values)):
        out[i] = values[i] * k + out[i - 1] * (1 - k)
    return out


def _rsi_series(closes: list, n: int = 14) -> list:
    out = [None] * len(closes)
    if len(closes) < n + 1:
        return out
    gain = 0.0
    loss = 0.0
    for i in range(1, n + 1):
        d = closes[i] - closes[i - 1]
        if d > 0:
            gain += d
        else:
            loss -= d
    ag, al = gain / n, loss / n

    def _val(g, l):
        if g == 0 and l == 0:
            return 50.0
        if l == 0:
            return 100.0
        if g == 0:
            return 0.0
        return 100.0 - 100.0 / (1.0 + g / l)

    out[n] = _val(ag, al)
    for i in range(n + 1, len(closes)):
        d = closes[i] - closes[i - 1]
        ag = (ag * (n - 1) + (d if d > 0 else 0.0)) / n
        al = (al * (n - 1) + (-d if d < 0 else 0.0)) / n
        out[i] = _val(ag, al)
    return out


def _bollinger_series(closes: list, n: int = 20, k: float = 2.0) -> list:
    """각 봉 시점의 중간선·상단·하단·밴드 폭(%) — 계산 불가 구간은 None."""
    out = [None] * len(closes)
    if len(closes) < n:
        return out
    for i in range(n - 1, len(closes)):
        window = closes[i - n + 1:i + 1]
        mid = sum(window) / n
        var = sum((x - mid) ** 2 for x in window) / n
        sd = math.sqrt(var)
        upper, lower = mid + k * sd, mid - k * sd
        bw = ((upper - lower) / mid * 100.0) if mid > 0 else 0.0
        out[i] = {"mid": mid, "upper": upper, "lower": lower, "bw": bw}
    return out


def _macd_series(closes: list, fast: int = 12, slow: int = 26, sig_n: int = 9) -> dict:
    e_fast = _ema_series(closes, fast)
    e_slow = _ema_series(closes, slow)
    line = [None] * len(closes)
    for i in range(len(closes)):
        if e_fast[i] is not None and e_slow[i] is not None:
            line[i] = e_fast[i] - e_slow[i]
    start = next((i for i, v in enumerate(line) if v is not None), None)
    signal = [None] * len(closes)
    if start is not None and len(closes) - start >= sig_n:
        sub = line[start:]
        k = 2.0 / (sig_n + 1)
        signal[start + sig_n - 1] = sum(sub[:sig_n]) / sig_n
        for j in range(sig_n, len(sub)):
            signal[start + j] = sub[j] * k + signal[start + j - 1] * (1 - k)
    hist = [None] * len(closes)
    for i in range(len(closes)):
        if line[i] is not None and signal[i] is not None:
            hist[i] = line[i] - signal[i]
    return {"line": line, "signal": signal, "hist": hist}


def _swing_pivots(vals: list, kind: str, start: int, left: int = 3, right: int = 3) -> list:
    out = []
    for i in range(max(left, start), len(vals) - right):
        window = vals[i - left:i + right + 1]
        if kind == "high":
            if vals[i] >= max(window) and vals[i] > vals[i - 1]:
                out.append(i)
        else:
            if vals[i] <= min(window) and vals[i] < vals[i - 1]:
                out.append(i)
    return out


def _ichimoku_mid(highs: list, lows: list, idx: int, span: int):
    if idx < 0 or idx - span + 1 < 0:
        return None
    return (max(highs[idx - span + 1:idx + 1]) + min(lows[idx - span + 1:idx + 1])) / 2.0


def compute_indicators(bars: list) -> dict:
    """보조지표 4종 + 가격 구조 3종을 일봉만으로 계산합니다. (추가 API 호출 0회)"""
    closes = [b["close"] for b in bars]
    highs = [b["high"] for b in bars]
    lows = [b["low"] for b in bars]
    n = len(bars)
    close = closes[-1]

    # ---- RSI(14) ----
    rsi_s = _rsi_series(closes, 14)
    rsi_now = rsi_s[-1]
    rsi_prev = rsi_s[-2] if n >= 2 else None
    if rsi_now is None:
        rsi_zone, rsi_label = None, "자료 부족"
    elif rsi_now <= 30:
        rsi_zone, rsi_label = "oversold", "과매도"
    elif rsi_now >= 70:
        rsi_zone, rsi_label = "overbought", "과매수"
    else:
        rsi_zone, rsi_label = "neutral", "중립"
    rsi = {
        "value": r(rsi_now, 1), "prev": r(rsi_prev, 1),
        "zone": rsi_zone, "label": rsi_label,
    }

    # ---- 볼린저밴드(20, 2) ----
    bb_s = _bollinger_series(closes, 20, 2.0)
    bb_now = bb_s[-1]
    bb = None
    if bb_now:
        upper, mid, lower = bb_now["upper"], bb_now["mid"], bb_now["lower"]
        width = upper - lower
        pct_b = ((close - lower) / width * 100.0) if width > 0 else None
        bw_now = bb_now["bw"]
        bw_prev5 = bb_s[-6]["bw"] if n >= 6 and bb_s[-6] else None
        bws = [x["bw"] for x in bb_s[-120:] if x]
        squeeze = False
        if len(bws) >= 60:
            srt = sorted(bws)
            p10 = srt[max(0, int(len(srt) * 0.1) - 1)]
            # 스퀴즈 = 최근 120봉 하위 10% 수준으로 매우 좁고, 지금 넓어지는 중이 아닐 때
            squeeze = bw_now <= p10 and (bw_prev5 is None or bw_now <= bw_prev5 * 1.02)
        if squeeze:
            state = "squeeze"
        elif bw_prev5 and bw_now < bw_prev5 * 0.95:
            state = "contract"
        elif bw_prev5 and bw_now > bw_prev5 * 1.10:
            state = "expand"
        else:
            state = "normal"
        state_label = {
            "squeeze": "스퀴즈(밴드 최저권)", "contract": "수축", "expand": "확장", "normal": "보통",
        }[state]
        hi_now, lo_now = highs[-1], lows[-1]
        if close > upper:
            touch, touch_label = "upper_break", "상단 돌파"
        elif hi_now >= upper:
            touch, touch_label = "upper_touch", "상단 터치"
        elif close < lower:
            touch, touch_label = "lower_break", "하단 이탈"
        elif lo_now <= lower:
            touch, touch_label = "lower_touch", "하단 터치"
        else:
            touch, touch_label = None, "밴드 안"
        bb = {
            "upper": r(upper, 2), "mid": r(mid, 2), "lower": r(lower, 2),
            "pctB": r(pct_b, 1), "bandwidthPct": r(bw_now, 2),
            "bandwidthPrev5Pct": r(bw_prev5, 2) if bw_prev5 else None,
            "state": state, "stateLabel": state_label,
            "touch": touch, "touchLabel": touch_label,
        }

    # ---- MACD(12, 26, 9) ----
    macd_s = _macd_series(closes, 12, 26, 9)
    m_line, m_sig, m_hist = macd_s["line"], macd_s["signal"], macd_s["hist"]
    macd = None
    if m_line[-1] is not None and m_sig[-1] is not None:
        cross, cross_ago = None, None
        for i in range(n - 1, max(0, n - 12), -1):
            if i - 1 < 0 or m_line[i - 1] is None or m_sig[i - 1] is None:
                break
            d_now = m_line[i] - m_sig[i]
            d_prev = m_line[i - 1] - m_sig[i - 1]
            if d_prev <= 0 < d_now:
                cross, cross_ago = "golden", n - 1 - i
                break
            if d_prev >= 0 > d_now:
                cross, cross_ago = "dead", n - 1 - i
                break
        hist_prev = m_hist[-2] if n >= 2 else None
        macd = {
            "line": r(m_line[-1], 2), "signal": r(m_sig[-1], 2), "hist": r(m_hist[-1], 2),
            "histPrev": r(hist_prev, 2),
            "above": bool(m_line[-1] > m_sig[-1]),
            "positive": bool(m_line[-1] > 0),
            "cross": cross, "crossBarsAgo": cross_ago,
            "crossLabel": "골든크로스" if cross == "golden" else "데드크로스" if cross == "dead" else "최근 10봉 내 교차 없음",
        }

    # ---- 다이버전스 (근사 감지) ----
    div = {
        "type": None, "label": "뚜렷한 다이버전스 없음", "note": "근사 감지 · 참고용",
    }
    win_start = max(3, n - 80)
    hi_piv = _swing_pivots(highs, "high", win_start, 3, 3)
    lo_piv = _swing_pivots(lows, "low", win_start, 3, 3)
    cands = []
    if len(hi_piv) >= 2:
        i1, i2 = hi_piv[-2], hi_piv[-1]
        if highs[i2] > highs[i1] * 1.003:
            r1, r2 = rsi_s[i1], rsi_s[i2]
            m1, m2 = m_line[i1], m_line[i2]
            if r1 is not None and r2 is not None and r2 <= r1 - 1.0:
                cands.append(("bearish", i2, "RSI", i1, i2, highs[i1], highs[i2], r1, r2))
            elif m1 is not None and m2 is not None and m2 < m1:
                cands.append(("bearish", i2, "MACD", i1, i2, highs[i1], highs[i2], m1, m2))
    if len(lo_piv) >= 2:
        i1, i2 = lo_piv[-2], lo_piv[-1]
        if lows[i2] < lows[i1] * 0.997:
            r1, r2 = rsi_s[i1], rsi_s[i2]
            m1, m2 = m_line[i1], m_line[i2]
            if r1 is not None and r2 is not None and r2 >= r1 + 1.0:
                cands.append(("bullish", i2, "RSI", i1, i2, lows[i1], lows[i2], r1, r2))
            elif m1 is not None and m2 is not None and m2 > m1:
                cands.append(("bullish", i2, "MACD", i1, i2, lows[i1], lows[i2], m1, m2))
    if cands:
        cands.sort(key=lambda c: c[1])
        c = cands[-1]
        div = {
            "type": c[0],
            "label": "상승 다이버전스" if c[0] == "bullish" else "하락 다이버전스",
            "indicator": c[2],
            "price1": r(c[5], 2), "price2": r(c[6], 2),
            "osc1": r(c[7], 2), "osc2": r(c[8], 2),
            "barsAgo": n - 1 - c[4],
            "note": "근사 감지 · 참고용",
        }

    # ---- 일목균형표(9, 26, 52) ----
    ichimoku = None
    tenkan = _ichimoku_mid(highs, lows, n - 1, 9)
    kijun = _ichimoku_mid(highs, lows, n - 1, 26)
    if tenkan is not None and kijun is not None:
        j = n - 1 - 26
        span_a = span_b = None
        if j >= 0:
            t_j = _ichimoku_mid(highs, lows, j, 9)
            k_j = _ichimoku_mid(highs, lows, j, 26)
            if t_j is not None and k_j is not None:
                span_a = (t_j + k_j) / 2.0
            span_b = _ichimoku_mid(highs, lows, j, 52)
        cloud_top = cloud_bottom = None
        position, pos_label = None, "구름 자료 부족"
        if span_a is not None and span_b is not None:
            cloud_top, cloud_bottom = max(span_a, span_b), min(span_a, span_b)
            if close > cloud_top:
                position, pos_label = "above", "구름 위"
            elif close < cloud_bottom:
                position, pos_label = "below", "구름 아래"
            else:
                position, pos_label = "in", "구름 안"
        tk_cross, tk_ago = None, None
        for i in range(n - 1, max(25, n - 12), -1):
            t_now = _ichimoku_mid(highs, lows, i, 9)
            k_now = _ichimoku_mid(highs, lows, i, 26)
            t_prev = _ichimoku_mid(highs, lows, i - 1, 9)
            k_prev = _ichimoku_mid(highs, lows, i - 1, 26)
            if None in (t_now, k_now, t_prev, k_prev):
                break
            if t_prev <= k_prev and t_now > k_now:
                tk_cross, tk_ago = "golden", n - 1 - i
                break
            if t_prev >= k_prev and t_now < k_now:
                tk_cross, tk_ago = "dead", n - 1 - i
                break
        ichimoku = {
            "tenkan": r(tenkan, 2), "kijun": r(kijun, 2),
            "spanA": r(span_a, 2), "spanB": r(span_b, 2),
            "cloudTop": r(cloud_top, 2), "cloudBottom": r(cloud_bottom, 2),
            "position": position, "label": pos_label,
            "tkState": "양배열" if tenkan > kijun else "역배열",
            "tkCross": tk_cross, "tkCrossBarsAgo": tk_ago,
            "tkCrossLabel": "전환·기준선 골든크로스" if tk_cross == "golden" else "전환·기준선 데드크로스" if tk_cross == "dead" else "최근 10봉 내 교차 없음",
        }

    # ---- 피보나치 되돌림 (최근 120봉 고저) ----
    fibonacci = None
    w = min(120, n)
    seg = bars[-w:]
    seg_highs = highs[-w:]
    seg_lows = lows[-w:]
    hi_rel = max(range(w), key=lambda k: seg_highs[k])
    lo_rel = min(range(w), key=lambda k: seg_lows[k])
    fh, fl = seg_highs[hi_rel], seg_lows[lo_rel]
    if fh > fl and close > 0:
        trend = "up" if lo_rel < hi_rel else "down"
        level_defs = [("0.236", 0.236), ("0.382", 0.382), ("0.5", 0.5), ("0.618", 0.618), ("0.786", 0.786)]
        levels = {}
        nearest = None
        for key, ratio in level_defs:
            p = (fh - (fh - fl) * ratio) if trend == "up" else (fl + (fh - fl) * ratio)
            levels[key] = r(p, 2)
            dist = abs(close - p) / close * 100.0
            if nearest is None or dist < nearest["dist"]:
                nearest = {"level": key, "price": r(p, 2), "dist": dist}
        fibonacci = {
            "trend": trend,
            "trendLabel": "상승 추세 되돌림" if trend == "up" else "하락 추세 반등",
            "high": r(fh, 2), "low": r(fl, 2),
            "highDate": seg[hi_rel]["date"], "lowDate": seg[lo_rel]["date"], "bars": w,
            "levels": levels,
            "nearestLevel": nearest["level"], "nearestPrice": nearest["price"],
            "nearestDistPct": r(nearest["dist"], 2),
            "rangePosPct": r((close - fl) / (fh - fl) * 100.0, 1),
        }

    # ---- 지지/저항 가격대 (근사) ----
    support_resistance = None
    piv_lo = _pivot_indices(lows, "low", 5, 5)
    piv_hi = _pivot_indices(highs, "high", 5, 5)
    sup_c = [lows[i] for i in piv_lo if i >= n - 130 and lows[i] < close * 0.998]
    res_c = [highs[i] for i in piv_hi if i >= n - 130 and highs[i] > close * 1.002]
    r20, l20 = max(highs[-20:]), min(lows[-20:])
    if l20 < close * 0.998:
        sup_c.append(l20)
    if r20 > close * 1.002:
        res_c.append(r20)
    support = max(sup_c) if sup_c else min(lows[-60:])
    resistance = min(res_c) if res_c else max(highs[-60:])
    support_resistance = {
        "support": r(support, 2), "resistance": r(resistance, 2),
        "supportDistPct": r((close / support - 1.0) * 100.0, 2) if support > 0 else None,
        "resistanceDistPct": r((resistance / close - 1.0) * 100.0, 2) if close > 0 else None,
        "method": "최근 130봉 스윙 고·저점(앞뒤 5봉)과 최근 20일 고·저가 중 현재가에서 가장 가까운 가격 — 근사 참고용",
    }

    return {
        "indicators": {"rsi": rsi, "bb": bb, "macd": macd, "divergence": div},
        "priceStructure": {"ichimoku": ichimoku, "fibonacci": fibonacci, "supportResistance": support_resistance},
    }


def _qty(value):
    """' +3,343 ' 같은 순매수 수량 문자열 → 숫자."""
    s = str(value if value is not None else "").strip().replace(",", "").replace("+", "")
    if s in ("", "-", "N/A", "null", "None"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def fetch_investor_trend(code: str, verbose: bool = False) -> dict:
    """외인·기관 동반 순매수(⑤) — 네이버페이 증권 투자자별 매매동향을 가볍게 1회 조회.

    실패(차단·지연·형식 오류)하면 가짜 값을 만들지 않고 status='uncollected' 로 돌려줍니다.
    """
    url = NAVER_INVESTOR_TREND.format(code=urllib.parse.quote(str(code)))
    try:
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "application/json, text/plain, */*",
                "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.8",
                "Referer": "https://m.stock.naver.com/",
            },
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            raw = resp.read()
        data = json.loads(raw.decode("utf-8", errors="replace"))
        if not isinstance(data, list) or not data:
            raise ValueError("빈 응답")
        rows = [it for it in data if isinstance(it, dict) and it.get("bizdate")]
        if not rows:
            raise ValueError("거래일 자료 없음")
        rows.sort(key=lambda x: str(x.get("bizdate")), reverse=True)
        latest = rows[0]
        fq = _qty(latest.get("foreignerPureBuyQuant"))
        oq = _qty(latest.get("organPureBuyQuant"))
        iq = _qty(latest.get("individualPureBuyQuant"))
        if fq is None or oq is None:
            raise ValueError("순매수 수량 파싱 실패")
        ratio = to_float(str(latest.get("foreignerHoldRatio") or "").replace("%", ""))
        f5 = sum((_qty(x.get("foreignerPureBuyQuant")) or 0.0) for x in rows[:5])
        o5 = sum((_qty(x.get("organPureBuyQuant")) or 0.0) for x in rows[:5])
        ok = bool(fq > 0 and oq > 0)
        return {
            "status": "ok", "ok": ok,
            "label": "외인·기관 동반 순매수" if ok else "외인·기관 동반 순매수 아님",
            "date": str(latest.get("bizdate")),
            "foreignQty": int(round(fq)), "organQty": int(round(oq)),
            "individualQty": int(round(iq)) if iq is not None else None,
            "foreignHoldRatioPct": r(ratio, 2),
            "foreign5dSum": int(round(f5)), "organ5dSum": int(round(o5)),
            "ok5d": bool(f5 > 0 and o5 > 0),
            "source": INVESTOR_SOURCE_LABEL,
        }
    except Exception as e:  # noqa: BLE001 - 실패는 '미수집'으로 정직하게 표시
        log(f"  투자자별 매매동향 미수집 {code}: {e}", verbose)
        return {
            "status": "uncollected", "ok": None, "label": "미수집(출처 확인 필요)",
            "reason": str(e)[:120], "source": INVESTOR_SOURCE_LABEL,
        }


def compute_leader(bars: list, investor: dict | None = None) -> dict:
    """주도주 5조건 (①~④ 일봉 계산 + ⑤ 외인·기관 수급 조회 결과)."""
    LR = LEADER_RULES
    closes = [b["close"] for b in bars]
    highs = [b["high"] for b in bars]
    lows = [b["low"] for b in bars]
    vols = [b["volume"] for b in bars]
    n = len(bars)
    close = closes[-1]

    # ① 장대양봉(+10%↑) 후 거래량 감소 눌림 (3~18거래일 전)
    c1 = {
        "ok": False, "label": "해당 없음", "barsAgo": None, "bigDayPct": None,
        "bigDayDate": None, "volRatioPct": None, "holdPct": None,
    }  # (값이 있을 때만 채워짐 — 없으면 null)
    ma20_now = sma(closes, 20)
    lo_start = max(1, n - 1 - LR["big_bull_max_bars_ago"])
    hi_end = n - LR["big_bull_min_bars_ago"]  # exclusive → 마지막 i = n-1-3 (3거래일 전)
    for i in range(lo_start, hi_end):
        if i < 1 or closes[i - 1] <= 0 or vols[i] <= 0:
            continue
        big_pct = (closes[i] / closes[i - 1] - 1.0) * 100.0
        if big_pct < LR["big_bull_pct"]:
            continue
        after_vol = vols[i + 1:n]
        if len(after_vol) < 3:
            continue
        recent3 = sum(after_vol[-3:]) / 3.0
        vol_ratio = recent3 / vols[i]
        if vol_ratio > LR["big_bull_vol_ratio_max"]:
            continue
        hold_pct = (close / closes[i] - 1.0) * 100.0
        if hold_pct < LR["big_bull_hold_pct"]:
            continue
        after_lows = lows[i + 1:n]
        if min(after_lows) < lows[i] * 0.99:
            continue  # 장대양봉 저가 붕괴 → 추세 이탈
        if min(after_lows) >= highs[i]:
            continue  # 고점 위에서만 머물면 '눌림'이 아님
        if ma20_now and close < ma20_now:
            continue  # 20일선 아래면 추세 유지로 보지 않음
        c1 = {
            "ok": True, "label": "장대양봉 후 거래량 줄인 눌림",
            "barsAgo": n - 1 - i, "bigDayPct": r(big_pct, 2),
            "bigDayDate": bars[i]["date"],
            "volRatioPct": r(vol_ratio * 100.0, 1), "holdPct": r(hold_pct, 2),
        }

    # ② 5·20일선 수렴 (±1.5% 이내)
    ma5 = sma(closes, 5)
    gap_pct = (abs(ma5 - ma20_now) / ma20_now * 100.0) if (ma5 and ma20_now) else None
    c2 = {
        "ok": bool(gap_pct is not None and gap_pct <= LR["ma_converge_pct"]),
        "label": (f"5·20일선 간격 {gap_pct:.2f}% (기준 ±{LR['ma_converge_pct']}% 이내)" if gap_pct is not None else "자료 부족"),
        "gapPct": r(gap_pct, 2), "ma5": r(ma5, 2), "ma20": r(ma20_now, 2),
    }

    # ③ 거래대금 500억 이상 (최근 거래일 또는 최근 5일 평균)
    today_value_eok = (close * vols[-1]) / 1e8 if n else 0.0
    avg5_value_eok = (sum(closes[j] * vols[j] for j in range(max(0, n - 5), n)) / 5.0) / 1e8
    basis = "today" if today_value_eok >= LR["min_value_eok"] else ("avg5" if avg5_value_eok >= LR["min_value_eok"] else None)
    c3 = {
        "ok": basis is not None,
        "label": (f"거래대금 {today_value_eok:,.0f}억 (기준 {LR['min_value_eok']:,.0f}억↑)" if today_value_eok >= LR["min_value_eok"]
                  else f"5일 평균 거래대금 {avg5_value_eok:,.0f}억 (기준 {LR['min_value_eok']:,.0f}억↑)" if avg5_value_eok >= LR["min_value_eok"]
                  else "거래대금 기준 미달"),
        "valueEok": r(today_value_eok, 1), "avg5ValueEok": r(avg5_value_eok, 1),
        "basis": basis,
    }

    # ④ 20일 고가 종가 돌파 (직전 20일 고가 — 오늘 제외)
    prev20 = max(highs[-21:-1]) if n >= 21 else max(highs[:-1])
    above_pct = ((close / prev20) - 1.0) * 100.0 if prev20 > 0 else None
    c4 = {
        "ok": bool(close > prev20),
        "label": "20일 고가 종가 돌파" if close > prev20 else "20일 고가 아래",
        "close": r(close, 2), "prevHigh20": r(prev20, 2), "abovePct": r(above_pct, 2),
    }

    # ⑤ 외인·기관 동반 순매수 (조회 결과 그대로, 실패 시 미수집)
    inv = investor or {
        "status": "uncollected", "ok": None, "label": "미수집(출처 확인 필요)",
        "reason": "조회하지 않음", "source": INVESTOR_SOURCE_LABEL,
    }
    c5 = dict(inv)

    conds = [c1, c2, c3, c4, c5]
    checked = [c for c in conds if c.get("ok") is not None]
    score = sum(1 for c in checked if c.get("ok"))
    return {
        "score": score,
        "checkedCount": len(checked),
        "allOk": bool(len(checked) == 5 and score == 5),
        "bigBullishPullback": c1,
        "maConverge": c2,
        "value500": c3,
        "high20Break": c4,
        "foreignInst": c5,
    }


def analyze(item: dict, bars: list, source: str, updated_at: str, investor: dict | None = None) -> dict:

    T = THRESHOLDS
    closes = [b["close"] for b in bars]
    highs = [b["high"] for b in bars]
    lows = [b["low"] for b in bars]
    vols = [b["volume"] for b in bars]
    n = len(bars)
    close = closes[-1]
    prev = closes[-2] if n >= 2 else close
    change_pct = ((close / prev) - 1.0) * 100.0 if prev > 0 else 0.0

    ma5 = sma(closes, 5)
    ma20 = sma(closes, 20)
    ma60 = sma(closes, 60)
    ma200 = sma(closes, 200)
    ma200_prev = sma_at(closes, 200, n - 21) if n >= 220 else None

    # ---- 조건 2: 에너지 응축 (이평 밀집 / 변동폭 축소) ----
    mas = [x for x in (ma5, ma20, ma60) if x is not None]
    ma_spread_pct = ((max(mas) - min(mas)) / ma20 * 100.0) if (mas and ma20) else None
    range20 = (max(highs[-20:]) - min(lows[-20:])) / close * 100.0
    range_prev20 = (
        (max(highs[-40:-20]) - min(lows[-40:-20])) / closes[-21] * 100.0
        if n >= 40 and closes[-21] > 0
        else None
    )
    contract = bool(
        range_prev20 and range_prev20 > 0
        and range20 <= range_prev20 * T["energy_range_contract_ratio"]
    )
    energy_ok = bool(
        (ma_spread_pct is not None and ma_spread_pct <= T["energy_ma_spread_pct"])
        or (contract and range20 <= T["energy_range20_pct"])
    )
    if ma_spread_pct is not None and ma_spread_pct <= T["energy_ma_spread_pct"]:
        energy_label = "이평 밀집"
    elif contract and range20 <= T["energy_range20_pct"]:
        energy_label = "변동폭 축소"
    else:
        energy_label = "응축 아님"

    # ---- 조건 3: 거래량 신호 ----
    vol5 = sma(vols, 5) or 0.0
    vol20 = sma(vols, 20) or 0.0
    vol_ratio = (vol5 / vol20) if vol20 > 0 else 0.0
    vol_last_ratio = (vols[-1] / vol20) if vol20 > 0 else 0.0
    last10_down, last10_up = [], []
    for i in range(max(1, n - 10), n):
        if closes[i] < closes[i - 1]:
            last10_down.append(vols[i])
        elif closes[i] > closes[i - 1]:
            last10_up.append(vols[i])
    down_avg = sum(last10_down) / len(last10_down) if last10_down else None
    up_avg = sum(last10_up) / len(last10_up) if last10_up else None
    down_vol_ratio = (down_avg / up_avg) if (down_avg is not None and up_avg and up_avg > 0) else None
    dry_up = bool(down_vol_ratio is not None and down_vol_ratio < T["down_volume_ratio"])
    volume_ok = bool(
        vol_ratio >= T["volume_ratio_5v20"]
        or vol_last_ratio >= T["volume_ratio_1v20"]
        or dry_up
    )
    if vol_ratio >= T["volume_ratio_5v20"] or vol_last_ratio >= T["volume_ratio_1v20"]:
        volume_label = "거래량 급증"
    elif dry_up:
        volume_label = "하락일 거래량 감소"
    else:
        volume_label = "평범"

    # ---- 조건 4: 돌파/거래대금 ----
    high60 = max(highs[-60:])
    high20 = max(highs[-20:])
    box_pos_pct = ((close / high60) - 1.0) * 100.0 if high60 > 0 else None
    box20_pos_pct = ((close / high20) - 1.0) * 100.0 if high20 > 0 else None
    values = [closes[i] * vols[i] for i in range(n)]
    avg5_value = sum(values[-5:]) / 5.0
    avg20_value = sum(values[-20:]) / 20.0
    avg5_value_eok = avg5_value / 1e8
    trading_value_ok = avg5_value_eok >= T["breakout_min_value_eok"]
    breakout20 = close >= high20 * 0.999
    near60 = box_pos_pct is not None and box_pos_pct >= T["breakout_box_pos_pct"]
    breakout_ok = bool((near60 or breakout20) and trading_value_ok)
    if breakout_ok:
        breakout_label = "20일 신고가" if breakout20 else "박스 상단 근접"
    elif (near60 or breakout20) and not trading_value_ok:
        breakout_label = "거래대금 부족"
    else:
        breakout_label = "상단과 거리"

    # ---- 조건 1: 장기 추세 (일봉 200일선 + 월봉 집계) ----
    monthly = build_monthly(bars)
    m_closes = [m["close"] for m in monthly]
    m10 = sum(m_closes[-10:]) / 10.0 if len(m_closes) >= 10 else None
    m10_prev = sum(m_closes[-20:-10]) / 10.0 if len(m_closes) >= 20 else None
    monthly_slope_pct = ((m10 / m10_prev) - 1.0) * 100.0 if (m10 and m10_prev and m10_prev > 0) else None
    last3 = m_closes[-3:]
    last3_range_pct = ((max(last3) - min(last3)) / (sum(last3) / len(last3)) * 100.0) if last3 else None
    idx12m = max(0, n - 1 - 242)
    ret12m_pct = ((close / closes[idx12m]) - 1.0) * 100.0 if closes[idx12m] > 0 else None
    ma200_up = bool(ma200 is not None and ma200_prev is not None and ma200 >= ma200_prev * T["ma200_turn_tolerance"])

    monthly_trend = "down"
    if ma200 is not None and close >= ma200 and ret12m_pct is not None and ret12m_pct >= 20.0:
        monthly_trend = "uptrend"
    elif ma200 is not None and close >= ma200 and ma200_up:
        monthly_trend = "recovery"
    elif (
        ret12m_pct is not None and abs(ret12m_pct) <= T["monthly_base_ret12m_abs_pct"]
        and last3_range_pct is not None and last3_range_pct <= T["monthly_base_3m_range_pct"]
        and monthly_slope_pct is not None and monthly_slope_pct >= T["monthly_base_slope_pct"]
    ):
        monthly_trend = "base"
    long_term_ok = monthly_trend in ("recovery", "base", "uptrend")
    trend_label = {
        "recovery": "장기선 회복",
        "base": "바닥 횡보",
        "uptrend": "장기 상승",
        "down": "장기 하락",
    }[monthly_trend]

    checks = {
        "longTerm": {
            "ok": long_term_ok,
            "label": trend_label,
            "monthlyTrend": monthly_trend,
            "ma200": r(ma200, 2),
            "ma200Up": ma200_up,
            "ret12mPct": r(ret12m_pct, 2),
            "monthlySlopePct": r(monthly_slope_pct, 2),
            "last3mRangePct": r(last3_range_pct, 2),
        },
        "energy": {
            "ok": energy_ok,
            "label": energy_label,
            "maSpreadPct": r(ma_spread_pct, 2),
            "range20Pct": r(range20, 2),
            "rangePrev20Pct": r(range_prev20, 2),
        },
        "volume": {
            "ok": volume_ok,
            "label": volume_label,
            "volRatio": r(vol_ratio, 2),
            "volLastRatio": r(vol_last_ratio, 2),
            "downVolRatio": r(down_vol_ratio, 2),
        },
        "breakout": {
            "ok": breakout_ok,
            "label": breakout_label,
            "boxPosPct": r(box_pos_pct, 2),
            "box20PosPct": r(box20_pos_pct, 2),
            "avg5ValueEok": r(avg5_value_eok, 1),
            "avg20ValueEok": r(avg20_value / 1e8, 1),
        },
    }
    score = sum(1 for k in ("longTerm", "energy", "volume", "breakout") if checks[k]["ok"])
    patterns = detect_patterns(bars)

    # ---- 돌파 상태 (저항선 = 직전 60일 고점, 최근 5봉 제외) ----
    res_slice = highs[-60:-5] if n >= 65 else highs[:-5]
    resistance = max(res_slice) if res_slice else max(highs)
    res20_slice = highs[-20:-5] if n >= 25 else highs[:-5]
    resistance20 = max(res20_slice) if res20_slice else resistance
    close_vs_res_pct = (close / resistance - 1.0) * 100.0 if resistance > 0 else 0.0
    recent_high = max(highs[-10:]) if n >= 10 else max(highs)
    recent_high_vs_res_pct = (recent_high / resistance - 1.0) * 100.0 if resistance > 0 else 0.0

    # 최근 20봉 안에서 저항선 위로 '처음' 종가 마감한 봉(교차)을 찾음
    break_idx = None
    for i in range(max(1, n - 20), n):
        if closes[i] > resistance * 1.005 and closes[i - 1] <= resistance * 1.005:
            break_idx = i
            break
    bars_ago = (n - 1 - break_idx) if break_idx is not None else None
    pullback_low_pct = None
    if break_idx is not None and break_idx + 1 < n:
        pullback_low_pct = (min(lows[break_idx + 1:n]) / resistance - 1.0) * 100.0

    if close < resistance * 0.99 and recent_high > resistance * 1.005:
        breakout_state = "failed_break"
    elif close > resistance * 1.005 and break_idx is not None and bars_ago is not None and bars_ago <= 1:
        breakout_state = "fresh_break"
    elif (
        close > resistance * 1.005 and break_idx is not None and bars_ago is not None
        and 2 <= bars_ago <= 19 and pullback_low_pct is not None
        and -3.0 <= pullback_low_pct <= 3.0
    ):
        breakout_state = "retest_hold"
    elif close > resistance * 1.005 and break_idx is not None and bars_ago is not None and bars_ago >= 2:
        # 돌파 후 아직 저항선 부근까지 눌리지 않은 상태 (지지 확인 전)
        breakout_state = "fresh_break"
    elif close >= resistance * 0.95:
        breakout_state = "near"
    else:
        breakout_state = "below"

    state_label = {
        "retest_hold": "돌파 후 지지 확인",
        "fresh_break": "돌파 직후 · 대기",
        "failed_break": "선 안 복귀 · 주의",
        "near": "돌파 근접",
        "below": "돌파 전",
    }[breakout_state]
    breakout_detail = {
        "state": breakout_state,
        "label": state_label,
        "resistance": r(resistance, 2),
        "resistance20": r(resistance20, 2),
        "closeVsResistancePct": r(close_vs_res_pct, 2),
        "breakoutBarsAgo": bars_ago,
        "pullbackLowPct": r(pullback_low_pct, 2),
        "recentHighVsResistancePct": r(recent_high_vs_res_pct, 2),
    }

    # ---- v3: 보조지표 4종 · 가격 구조 3종 · 주도주 5조건 (이미 받아온 일봉만 사용, 추가 호출 0회) ----
    ind_struct = compute_indicators(bars)
    leader = compute_leader(bars, investor)

    return {
        "code": item["code"],
        "name": item["name"],
        "market": item["market"],
        "close": r(close, 2),
        "changePct": r(change_pct, 2),
        "volRatio": r(vol_ratio, 2),
        "maSpreadPct": r(ma_spread_pct, 2),
        "boxPosPct": r(box_pos_pct, 2),
        "monthlyTrend": monthly_trend,
        "score": score,
        "checks": checks,
        "breakoutState": breakout_state,
        "breakoutDetail": breakout_detail,
        "patterns": patterns,
        "indicators": ind_struct["indicators"],
        "priceStructure": ind_struct["priceStructure"],
        "leader": leader,
        "leaderScore": leader["score"],
        "volume": int(round(vols[-1])),
        "avg5ValueEok": r(avg5_value_eok, 1),
        "range20Pct": r(range20, 2),
        "ret12mPct": r(ret12m_pct, 2),
        "ma200": r(ma200, 2),
        "lastDate": bars[-1]["date"],
        "bars": n,
        "source": source,
        "updatedAt": updated_at,
        "naverUrl": NAVER_MOBILE_STOCK.format(code=item["code"]),
        "krxUrl": KIND_CORP_DISCLOSURE.format(code=urllib.parse.quote(item["code"])),
    }


def sort_key(s: dict):
    return (
        -int(s.get("score") or 0),
        -(float(s.get("volRatio") or 0)),
        -(float(s.get("boxPosPct") or -999)),
    )


# --------------------------------------------------------------------------- #
# 자동 선별 상위 최대 10종목 (top_candidates)
# --------------------------------------------------------------------------- #
def top_candidate_key(s: dict):
    """객관적 우선순위(설명 가능·투명).

    1) retest_hold(돌파 후 지지 확인) 우선
    2) 조건 점수(score 0~4) 높은 순
    3) 규칙 기반 패턴 감지(patterns.length > 0) 가점
    4) 동점 시 거래량 배수(volRatio) 높은 순
    5) 그래도 같으면 60일 고점 대비 위치(boxPosPct) 높은 순, 코드 순
    (failed_break 는 이 함수에 들어오기 전에 제외)
    """
    state = str(s.get("breakoutState") or "below")
    retest = 1 if state == "retest_hold" else 0
    score = int(s.get("score") or 0)
    has_pat = 1 if len(s.get("patterns") or []) > 0 else 0
    vol = float(s.get("volRatio") or 0.0)
    box = float(s.get("boxPosPct") if s.get("boxPosPct") is not None else -999.0)
    return (-retest, -score, -has_pat, -vol, -box, str(s.get("code") or ""))


def build_top_candidates(stocks: list, limit: int = TOP_CANDIDATE_LIMIT) -> tuple:
    """(top_candidates, excluded_failed_break_count) — 스캔 결과에서 상위 최대 10종목 자동 선별."""
    excluded = sum(1 for s in stocks if str(s.get("breakoutState") or "") == "failed_break")
    pool = [s for s in stocks if str(s.get("breakoutState") or "") != "failed_break"]
    pool.sort(key=top_candidate_key)
    out = []
    for i, s in enumerate(pool[:max(0, limit)]):
        st = str(s.get("breakoutState") or "below")
        pats = s.get("patterns") or []
        pat_names = [str(p.get("name") or "") for p in pats[:2] if p.get("name")]
        score = int(s.get("score") or 0)
        vol = float(s.get("volRatio") or 0.0)
        parts = [STATE_LABELS.get(st, st), f"{score}점"]
        parts.append(" · ".join(pat_names) if pat_names else "패턴 없음")
        parts.append(f"거래량 {vol:.2f}배")
        out.append({
            "rank": i + 1,
            "reasonSummary": " · ".join(parts),
            "code": s.get("code"),
            "name": s.get("name"),
            "market": s.get("market"),
            "close": s.get("close"),
            "changePct": s.get("changePct"),
            "score": score,
            "breakoutState": st,
            "breakoutLabel": STATE_LABELS.get(st, st),
            "patterns": pats,
            "volRatio": s.get("volRatio"),
            "boxPosPct": s.get("boxPosPct"),
            "maSpreadPct": s.get("maSpreadPct"),
            "breakoutDetail": s.get("breakoutDetail"),
            "lastDate": s.get("lastDate"),
            "naverUrl": s.get("naverUrl"),
            "krxUrl": s.get("krxUrl"),
        })
    return out, excluded


# --------------------------------------------------------------------------- #
# 9시 전 거래량 상위 10종목 (premarket_volume_top10)
# --------------------------------------------------------------------------- #
def fetch_realtime_session(url: str, verbose: bool = False):
    """네이버 실시간 시세 응답에서 현재 세션 상태만 읽는다. 실패하면 None."""
    try:
        data = json.loads(http_request(url, verbose=verbose))
        datas = (data or {}).get("datas") or []
        if not datas:
            return None
        it = datas[0] or {}
        return {
            "session": str(it.get("marketSessionType") or ""),
            "status": str(it.get("marketStatus") or ""),
            "localTradedAt": str(it.get("localTradedAt") or ""),
            "time": str((data or {}).get("time") or ""),
        }
    except Exception as e:  # noqa: BLE001
        log(f"실시간 세션 확인 실패: {e}", verbose)
        return None


def fetch_volume_ranking(exchange_type: str, size: int = 40, verbose: bool = False) -> list:
    """네이버페이 증권 실시간 랭킹 — 거래량 상위(listingType=tradingVolumeDesc)."""
    url = (
        NAVER_RANKING_API
        + "?exchangeType=" + urllib.parse.quote(exchange_type)
        + "&index=0&size=" + str(size)
        + "&listingType=tradingVolumeDesc"
    )
    data = json.loads(http_request(url, verbose=verbose))
    return data.get("items") or []


def build_premarket_volume_top10(now=None, verbose: bool = False, limit: int = VOLUME_TOP_LIMIT) -> dict:
    """9시 전 거래량 상위 10종목.

    무료 공개 데이터(네이버페이 증권)는 장전 실시간 거래량 순위를
    NXT(넥스트레이드) 프리마켓 운영 시간(08:00~08:50)에만 exchangeType=nxt 로 제공한다.
    휴장일이거나 그 시간이 아니면 직전 거래일 KRX 마감 기준 거래량 상위로 폴백하고,
    dataSourceType · basisLabel 에 그 사실을 그대로 적는다.
    """
    now = now or now_kst()
    generated_at = iso(now)
    nxt_sess = fetch_realtime_session(NAVER_REALTIME_NXT, verbose)
    krx_sess = fetch_realtime_session(NAVER_REALTIME_KRX, verbose)

    is_live = bool(
        nxt_sess
        and str(nxt_sess.get("session") or "").lower() == "premarket"
        and str(nxt_sess.get("status") or "").upper() in ("OPEN", "BREAK")
    )
    exchange = "nxt" if is_live else "krx"

    def date_of(sess):
        s = str((sess or {}).get("localTradedAt") or "")
        return s[:10] if len(s) >= 10 and s[4] == "-" else ""

    basis_at = str(((nxt_sess if is_live else krx_sess) or {}).get("localTradedAt") or "")
    basis_date = date_of(nxt_sess if is_live else krx_sess) or date_of(krx_sess) or now.strftime("%Y-%m-%d")

    if is_live:
        data_source_type = "premarket_live_nxt"
        basis_label = f"NXT 프리마켓 실시간(08:00~08:50) 기준 · {basis_date}"
    else:
        data_source_type = "prev_close_fallback"
        basis_label = f"직전 거래일({basis_date}) 마감 기준 (장전 실시간 미제공 시 폴백)"

    items_out = []
    error = None
    try:
        raw_items = fetch_volume_ranking(exchange, 60, verbose)
        for it in raw_items:
            if str(it.get("stockEndType") or "stock").lower() != "stock":
                continue
            mk = str(it.get("marketType") or "").upper()
            market = "KOSPI" if mk == "KOSPI" else ("KOSDAQ" if mk == "KOSDAQ" else "")
            if not market:
                continue
            quote = it.get(exchange) if isinstance(it.get(exchange), dict) else None
            if quote is None:
                if is_live:
                    quote = it.get("krx") if isinstance(it.get("krx"), dict) else None
                else:
                    quote = None
            if not quote:
                continue
            close = to_float(quote.get("currentPrice"))
            volume = to_float(quote.get("tradingVolume"))
            if close is None or volume is None:
                continue
            code = str(it.get("itemCode") or "").strip()
            name = str(it.get("itemName") or code).strip()
            if not code or not name:
                continue
            value = to_float(quote.get("tradingValue"))
            prev_vol = to_float(it.get("prevTradingVolume"))
            inc = to_float(it.get("tradingVolumeIncreaseRate"))
            items_out.append({
                "rank": len(items_out) + 1,
                "code": code,
                "name": name,
                "market": market,
                "close": r(close, 2),
                "change": r(quote.get("changePrice"), 2),
                "changePct": r(quote.get("changeRate"), 2),
                "volume": int(round(volume)),
                "tradingValue": int(round(value)) if value is not None else None,
                "tradingValueEok": r(value / 1e8, 1) if value is not None else None,
                "prevVolume": int(round(prev_vol)) if prev_vol is not None else None,
                "volumeIncreasePct": r(inc, 2),
                "naverUrl": NAVER_MOBILE_STOCK.format(code=code),
                "krxUrl": KIND_CORP_DISCLOSURE.format(code=urllib.parse.quote(code)),
            })
            if len(items_out) >= limit:
                break
    except Exception as e:  # noqa: BLE001
        error = str(e)[:200]
        log(f"거래량 상위 조회 실패: {e}", verbose)

    if not items_out and error:
        data_source_type = "unavailable"
        basis_label = "거래량 순위 수집 실패 (잠시 뒤 다시 시도)"

    return {
        "dataSourceType": data_source_type,
        "isLivePremarket": is_live,
        "basisLabel": basis_label,
        "basisDate": basis_date,
        "basisAt": basis_at,
        "generatedAt": generated_at,
        "exchangeType": exchange,
        "marketSession": str((nxt_sess if is_live else krx_sess or {}).get("session") or ""),
        "marketStatus": str((nxt_sess if is_live else krx_sess or {}).get("status") or ""),
        "sourceLabel": "네이버페이 증권 실시간 랭킹 — 거래량 상위 (코스피+코스닥)",
        "sourceUrl": RANKING_SOURCE_URL,
        "liveAvailability": "NXT 프리마켓(08:00~08:50) 운영 중에는 NXT 체결 기준 실시간 거래량 순위로 자동 전환됩니다(네이버페이 증권 exchangeType=nxt). 휴장일·장외 시간에는 직전 거래일 KRX 마감 기준으로 폴백합니다.",
        "note": "매수·매도 추천이 아닙니다. 공시·실적·뉴스를 꼭 확인하세요.",
        "error": error,
        "items": items_out,
    }


def write_json_atomic(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="scanner-", suffix=".json", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# --------------------------------------------------------------------------- #
# 메인
# --------------------------------------------------------------------------- #
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="주식 보드 후보 스캐너 → data/scanner.json (국내 주식 전용)")
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    ap.add_argument("--config", default=str(DEFAULT_CONFIG))
    ap.add_argument("--kospi", type=int, default=190, help="코스피 시가총액 상위 N종목 (기본 190)")
    ap.add_argument("--kosdaq", type=int, default=100, help="코스닥 시가총액 상위 N종목 (기본 100)")
    ap.add_argument("--sleep", type=float, default=0.12, help="종목 간 요청 간격(초) — 워커마다 적용")
    ap.add_argument("--workers", type=int, default=4, help="동시에 일봉을 받을 워커 수 (기본 4)")
    ap.add_argument("--timeout-seconds", type=float, default=480, help="전체 제한 시간(초). 넘으면 남은 종목은 건너뛰고 기록 (0=제한 없음)")
    ap.add_argument("--max-errors", type=int, default=0, help="이 개수보다 많이 실패하면 status=error")
    ap.add_argument("--years", type=int, default=3)
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args(argv)

    now = now_kst()
    updated_at = iso(now)
    start = (now - dt.timedelta(days=365 * args.years + 10)).strftime("%Y%m%d")
    end = now.strftime("%Y%m%d")

    universe, universe_errors = build_universe(Path(args.config), args.kospi, args.kosdaq, args.verbose)
    log(f"유니버스 {len(universe)}종목 (오류 {len(universe_errors)})", args.verbose)

    stocks = []
    errors = []
    if not universe:
        errors.append("유니버스를 만들지 못했습니다: " + "; ".join(universe_errors))

    t_start = time.time()
    deadline = args.timeout_seconds if args.timeout_seconds and args.timeout_seconds > 0 else None

    def scan_one(i: int, item: dict):
        code = item["code"]
        try:
            bars, source = fetch_history(code, item["market"], start, end, args.verbose)
            if no_recent_trading(bars):
                raise SkipStock("최근 거래 없음(거래정지·시세 없음) — 분석 제외")
            # v3 — 외인·기관 동반 순매수(⑤): 가벼운 공개 조회 1회, 실패하면 '미수집'으로 표시
            investor = fetch_investor_trend(code, args.verbose)
            # 관심 목록에서 온 종목(시장 미상)은 일봉을 받은 뒤 실제 시장을 다시 확인해 둔다
            s = analyze(item, bars, source, updated_at, investor)
            log(f"[{i+1}/{len(universe)}] {code} {item['name']} OK score={s['score']}", args.verbose)
            return ("ok", s)
        except SkipStock as e:
            skip = {"code": code, "name": item["name"], "reason": str(e)[:200]}
            log(f"[{i+1}/{len(universe)}] {code} {item['name']} SKIP {e}", args.verbose)
            return ("skip", skip)
        except Exception as e:  # noqa: BLE001
            err = {"code": code, "name": item["name"], "error": str(e)[:200]}
            log(f"[{i+1}/{len(universe)}] {code} {item['name']} FAIL {e}", args.verbose)
            return ("err", err)

    def worker(i: int, item: dict):
        if deadline and (time.time() - t_start) > deadline:
            return ("err", {"code": item["code"], "name": item["name"], "error": "시간 초과로 건너뜀"})
        if args.sleep > 0:
            # 워커 사이의 요청 시각이 겹치지 않도록 조금씩 흔들어 쉽니다.
            time.sleep(random.uniform(args.sleep * 0.5, args.sleep * 1.5))
        return scan_one(i, item)

    workers = max(1, min(int(args.workers or 1), len(universe) or 1))
    skipped = []

    def collect(kind, val):
        if kind == "ok":
            stocks.append(val)
        elif kind == "skip":
            skipped.append(val)
        else:
            errors.append(val)

    if workers <= 1:
        for i, item in enumerate(universe):
            collect(*worker(i, item))
    else:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futures = [ex.submit(worker, i, item) for i, item in enumerate(universe)]
            for fut in as_completed(futures):
                collect(*fut.result())

    elapsed = round(time.time() - t_start, 1)
    order = {it["code"]: idx for idx, it in enumerate(universe)}
    errors.sort(key=lambda e: order.get(e.get("code"), 10**9))
    skipped.sort(key=lambda e: order.get(e.get("code"), 10**9))

    stocks.sort(key=sort_key)
    top_candidates, excluded_failed_break = build_top_candidates(stocks)
    premarket_volume_top10 = build_premarket_volume_top10(now, args.verbose)
    success = len(stocks)
    failed = len(errors)
    skipped_n = len(skipped)
    if success == 0:
        status = "error"
    elif failed > 0:
        status = "partial"
    else:
        status = "ok"

    inv_ok = [s for s in stocks if ((s.get("leader") or {}).get("foreignInst") or {}).get("status") == "ok"]
    inv_both = [s for s in inv_ok if ((s.get("leader") or {}).get("foreignInst") or {}).get("ok") is True]
    out = {
        "schema": 1,
        "status": status,
        "source": "naver+yahoo-fallback",
        "source_label": "네이버페이 증권 시가총액·일봉 (무료 공개, 실패 시 Yahoo 대체)",
        "updated_at": updated_at,
        "updated_at_kst": iso(now),
        "universe": {
            "requested": len(universe),
            "success": success,
            "failed": failed,
            "skippedCount": skipped_n,
            "elapsedSeconds": elapsed,
            "workers": workers,
            "universeErrors": universe_errors,
            "errors": errors,
            "skipped": skipped,
        },
        "criteria": CRITERIA_TEXT,
        "leaderRules": LEADER_RULES,
        "investorTrend": {
            "source": INVESTOR_SOURCE_LABEL,
            "urlPattern": NAVER_INVESTOR_TREND,
            "collected": len(inv_ok),
            "uncollected": len(stocks) - len(inv_ok),
            "bothNetBuy": len(inv_both),
            "note": "공개 자료 조회가 실패한 종목은 가짜 값을 만들지 않고 '미수집(출처 확인 필요)'으로 표시합니다.",
        },
        "patternCatalog": PATTERN_CATALOG,
        "patternNote": "규칙 기반 근사 감지(참고용) — 실제 패턴 인식·매매 신호가 아니며, 이미지 속 성공률 수치는 출처 미검증 외부 요약 자료입니다.",
        "thresholds": THRESHOLDS,
        "disclaimer": "차트·거래량 조건으로 자동 선별한 참고 후보(최대 10종목)예요. 매수 추천이 아니며 공시·실적·뉴스를 꼭 확인하세요.",
        "top_candidates": top_candidates,
        "top_candidates_meta": {
            "rule": "1) 돌파 후 지지 확인(retest_hold) 우선 → 2) 조건 점수(score 0~4) 높은 순 → 3) 규칙 기반 패턴 감지(patterns.length>0) 가점 → 4) 선 안 복귀·주의(failed_break) 제외 → 5) 동점 시 거래량 배수(volRatio) 높은 순. 최대 10종목.",
            "limit": TOP_CANDIDATE_LIMIT,
            "selected": len(top_candidates),
            "excludedFailedBreak": excluded_failed_break,
            "generatedAt": updated_at,
            "disclaimer": "차트·거래량 조건으로 자동 선별한 참고 후보(최대 10종목)예요. 매수 추천이 아니며 공시·실적·뉴스를 꼭 확인하세요.",
        },
        "premarket_volume_top10": premarket_volume_top10,
        "stocks": stocks,
    }

    out_path = Path(args.out)
    if success == 0 and out_path.exists():
        log("성공 0종목 — 기존 scanner.json 을 덮어쓰지 않습니다.", args.verbose)
        print(f"ERROR: 성공 0종목 / 실패 {failed} — 기존 파일 유지 ({out_path})", file=sys.stderr)
        for e in errors[:5]:
            print(f"  - {e['code']} {e['name']}: {e['error']}", file=sys.stderr)
        return 1

    write_json_atomic(out_path, out)
    print(f"scanner.json 생성: {out_path} — {status} · 성공 {success} / 실패 {failed} / 제외 {skipped_n} / 요청 {len(universe)} · {elapsed}초 (워커 {workers}개)")
    if top_candidates:
        print("자동 선별 상위 10종목: " + ", ".join(f"{c['rank']}.{c['name']}({c['score']}점)" for c in top_candidates[:10]))
    pv = premarket_volume_top10 or {}
    if pv.get("items"):
        print(f"9시 전 거래량 상위 10종목: {pv.get('dataSourceType')} · {pv.get('basisLabel')} — " + ", ".join(c["name"] for c in pv["items"][:10]))
    elif pv.get("error"):
        print(f"[경고] 9시 전 거래량 상위 10종목 수집 실패: {pv.get('error')}", file=sys.stderr)
    if errors:
        for e in errors[:5]:
            print(f"  실패: {e['code']} {e['name']} — {e['error']}")
    if skipped:
        for e in skipped[:5]:
            print(f"  제외: {e['code']} {e['name']} — {e['reason']}")
    if status == "error":
        return 1
    if args.max_errors > 0 and failed > args.max_errors:
        print(f"실패 {failed}개 > 허용 {args.max_errors}개", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
