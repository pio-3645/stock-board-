#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
주식 보드 — 급등 전 후보 스캐너 (Python 표준 라이브러리만 사용 · 외부 패키지 0개)

GitHub Actions(또는 내 PC)에서 하루 1~2번 실행되어
국내 대표 종목(코스피·코스닥 시가총액 상위 + 관심 목록의 국내 종목)의
일봉 3년치를 무료 공개 데이터로 받아 4가지 기술적 조건을 점수화한 뒤
`data/scanner.json` 을 갱신합니다.

  · 유니버스: 네이버페이 증권 시가총액 순위 API
        https://m.stock.naver.com/api/stocks/marketValue/{KOSPI|KOSDAQ}?page=1&pageSize=N
      + watchlist.config.json 의 국내(KR) 종목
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
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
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
YAHOO_CHART = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range=3y&interval=1d"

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

CRITERIA_TEXT = {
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
        except Exception as e:  # noqa: BLE001 - 네트워크 오류는 모두 같은 방식으로 재시도
            last_err = str(e)
        if attempt < HTTP_RETRIES:
            time.sleep(0.6 * (attempt + 1))
    raise RuntimeError(last_err or "request failed")


# --------------------------------------------------------------------------- #
# 유니버스 (시가총액 상위 + 관심 목록 국내 종목)
# --------------------------------------------------------------------------- #
def fetch_naver_universe(market: str, limit: int, verbose: bool = False) -> list:
    out = []
    if limit <= 0:
        return out
    page = 1
    size = min(50, max(limit, 10))
    while len(out) < limit and page <= 5:
        url = NAVER_MARKET_VALUE.format(market=market, page=page, size=size)
        data = json.loads(http_request(url, verbose=verbose))
        stocks = data.get("stocks") or []
        if not stocks:
            break
        for s in stocks:
            code = str(s.get("itemCode") or "").strip()
            name = str(s.get("stockName") or "").strip()
            end_type = str(s.get("stockEndType") or "").lower()
            if not code or not name:
                continue
            if end_type and end_type != "stock":  # ETF·ETN 등은 제외
                continue
            out.append({"code": code, "name": name, "market": market})
            if len(out) >= limit:
                break
        if len(stocks) < size:
            break
        page += 1
    return out


def load_watchlist_kr(config_path: Path, verbose: bool = False) -> list:
    out = []
    try:
        cfg = json.loads(config_path.read_text(encoding="utf-8"))
        for q in cfg.get("quotes") or []:
            if str(q.get("market") or "").upper() != "KR":
                continue
            code = str(q.get("symbol") or "").strip()
            name = str(q.get("name") or code).strip()
            if code:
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
    add(load_watchlist_kr(config_path, verbose), "watchlist")

    universe = []
    for it in seen.values():
        if it.get("market") == "KR" and it.get("source", "").startswith("naver-marketcap"):
            mk = "KOSPI" if "kospi" in it["source"] else "KOSDAQ"
        else:
            mk = "KOSPI" if it.get("market") == "KOSPI" else ("KOSDAQ" if it.get("market") == "KOSDAQ" else "KOSPI")
        it["market"] = mk
        # 시가총액 목록에서 온 종목은 시장 정보가 source 에 들어 있고, 관심 목록은 시장 정보가 없으므로
        # 일봉을 받을 때 KS/KQ 둘 다 시도해 확인한다.
        it["marketKnown"] = it.get("source", "").startswith("naver-marketcap")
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
    """(bars, source) — 네이버 일봉 우선, 실패하면 Yahoo."""
    errs = []
    try:
        bars = fetch_naver_daily(code, start, end, verbose)
        if len(bars) >= THRESHOLDS["min_bars"]:
            return bars, "naver"
        errs.append(f"naver rows={len(bars)}")
    except Exception as e:  # noqa: BLE001
        errs.append(f"naver: {e}")
    try:
        bars = fetch_yahoo_daily(code, market, verbose)
        if len(bars) >= THRESHOLDS["min_bars"]:
            return bars, "yahoo"
        errs.append(f"yahoo rows={len(bars)}")
    except Exception as e:  # noqa: BLE001
        errs.append(f"yahoo: {e}")
    raise RuntimeError("; ".join(errs))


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
    ap = argparse.ArgumentParser(description="주식 보드 후보 스캐너 → data/scanner.json")
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    ap.add_argument("--config", default=str(DEFAULT_CONFIG))
    ap.add_argument("--kospi", type=int, default=45, help="코스피 시가총액 상위 N종목")
    ap.add_argument("--kosdaq", type=int, default=25, help="코스닥 시가총액 상위 N종목")
    ap.add_argument("--sleep", type=float, default=0.12, help="종목 간 요청 간격(초)")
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

    for i, item in enumerate(universe):
        code = item["code"]
        try:
            bars, source = fetch_history(code, item["market"], start, end, args.verbose)
            # 관심 목록에서 온 종목(시장 미상)은 일봉을 받은 뒤 실제 시장을 다시 확인해 둔다
            s = analyze(item, bars, source, updated_at)
            stocks.append(s)
            log(f"[{i+1}/{len(universe)}] {code} {item['name']} OK score={s['score']}", args.verbose)
        except Exception as e:  # noqa: BLE001
            errors.append({"code": code, "name": item["name"], "error": str(e)[:200]})
            log(f"[{i+1}/{len(universe)}] {code} {item['name']} FAIL {e}", args.verbose)
        if args.sleep > 0 and i < len(universe) - 1:
            time.sleep(args.sleep)

    stocks.sort(key=sort_key)
    success = len(stocks)
    failed = len(errors)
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
            "universeErrors": universe_errors,
            "errors": errors,
        },
        "criteria": CRITERIA_TEXT,
        "thresholds": THRESHOLDS,
        "disclaimer": "차트·거래량 조건 일치 참고 후보 (공시·뉴스 별도 확인 필수, 모의 검증용). 매수·매도 추천이 아닙니다.",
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
    print(f"scanner.json 생성: {out_path} — {status} · 성공 {success} / 실패 {failed} / 요청 {len(universe)}")
    if stocks:
        top = stocks[:5]
        print("상위 후보: " + ", ".join(f"{s['name']}({s['score']}점)" for s in top))
    if errors:
        for e in errors[:5]:
            print(f"  실패: {e['code']} {e['name']} — {e['error']}")
    if status == "error":
        return 1
    if args.max_errors > 0 and failed > args.max_errors:
        print(f"실패 {failed}개 > 허용 {args.max_errors}개", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
