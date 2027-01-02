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


def analyze(item: dict, bars: list, source: str, updated_at: str) -> dict:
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
            # 관심 목록에서 온 종목(시장 미상)은 일봉을 받은 뒤 실제 시장을 다시 확인해 둔다
            s = analyze(item, bars, source, updated_at)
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
