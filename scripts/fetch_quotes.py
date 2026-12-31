#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
주식 보드 — 시세 수집 스크립트 (Python 표준 라이브러리만 사용 · 외부 패키지 0개)

이 스크립트는 GitHub Actions(또는 내 PC)에서 하루 몇 번 실행되어
`watchlist.config.json`에 적힌 지수 · 환율 · 종목의 시세를 모아
`data/quotes.json` 을 갱신합니다. 브라우저(주식 보드 앱)는 이 JSON 파일만 읽습니다.
→ 앱(HTML/JS)에는 API 키가 절대 들어가지 않습니다.

두 가지 모드가 있습니다.

  [모드 1] KIS Open API 모드  (환경변수 KIS_APP_KEY + KIS_APP_SECRET 가 있을 때)
      한국투자증권 KIS Developers 공식 Open API (실전 도메인 https://openapi.koreainvestment.com:9443)
      - 접근토큰: POST /oauth2/tokenP  (유효 24시간, 발급 횟수 제한 있음 → 한 번만 발급해 재사용)
      - 국내주식 현재가: GET /uapi/domestic-stock/v1/quotations/inquire-price  (tr_id FHKST01010100)
      - 해외주식 현재체결가: GET /uapi/overseas-price/v1/quotations/price  (tr_id HHDFS00000300)
      - 국내업종 현재지수: GET /uapi/domestic-stock/v1/quotations/inquire-index-price (tr_id FHPUP02100000)
      - 해외지수 일별시세: GET /uapi/overseas-price/v1/quotations/inquire-daily-chartprice (tr_id FHKST03030100)
      ※ USD/KRW 환율은 KIS 대신 무료 환율 소스(Frankfurter, ECB 기준)에서 가져옵니다.
      ※ KIS 인증/호출이 실패하면 자동으로 [모드 2] 무료 공개 시세로 대체합니다.

  [모드 2] 무료 공개 시세 모드  (KIS 키가 없을 때 · 기본값)
      - 지수 · 종목: Yahoo Finance chart 엔드포인트
          https://query1.finance.yahoo.com/v8/finance/chart/{심볼}?range=1d&interval=1d
      - USD/KRW 환율: Frankfurter (https://api.frankfurter.app/latest?from=USD&to=KRW, ECB 기준)
      ※ 무료 공개 엔드포인트는 예고 없이 형식이 바뀌거나 접속이 막힐 수 있습니다.
        실패한 항목은 이전에 받아 둔 정상 값을 지우지 않고 그대로 유지(stale 표시)합니다.

사용 예:
    python scripts/fetch_quotes.py
    python scripts/fetch_quotes.py --force-free          # KIS 키가 있어도 무료 소스만 사용
    python scripts/fetch_quotes.py --out /tmp/test.json  # 다른 경로에 저장(테스트용)
    python scripts/fetch_quotes.py --config watchlist.config.json --verbose
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = ROOT / "watchlist.config.json"
DEFAULT_OUT = ROOT / "data" / "quotes.json"

KST = dt.timezone(dt.timedelta(hours=9), "KST")

KIS_BASE = "https://openapi.koreainvestment.com:9443"  # 실전투자 도메인 (모의투자 미사용)
KIS_TOKEN_PATH = "/oauth2/tokenP"
KIS_TR_DOMESTIC_PRICE = "FHKST01010100"
KIS_TR_OVERSEAS_PRICE = "HHDFS00000300"
KIS_TR_DOMESTIC_INDEX = "FHPUP02100000"
KIS_TR_OVERSEAS_INDEX = "FHKST03030100"

YAHOO_CHART = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range=1d&interval=1d"
FRANKFURTER_LATEST = "https://api.frankfurter.app/latest?from=USD&to=KRW"

# 후보 스캐너 (2026-12-31 추가) — 기존 update-quotes.yml 워크플로가 하루 2번(08:25·16:05 KST) 불러 주므로
# 별도 워크플로 파일 없이도 data/scanner.json 이 자동 갱신됩니다.
SCANNER_OUT = ROOT / "data" / "scanner.json"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36 stock-board-quotes/1.0"
)

# KIS 레이트 리밋(2026.04.20 공지 기준: 실전 1초당 18건, 신규 실전 앱키는 3영업일간 1초당 3건,
# 모의 1초당 1건)을 모두 만족하도록 호출 사이에 0.35초를 둡니다. 한 번 실행에 ~16회 호출이라 안전합니다.
KIS_CALL_INTERVAL = 0.35

HTTP_TIMEOUT = 20
HTTP_RETRIES = 2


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
    """숫자/숫자 문자열을 float로. 비었거나 이상하면 None."""
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        f = float(value)
        return f if f == f and f not in (float("inf"), float("-inf")) else None
    s = str(value).strip().replace(",", "")
    if s in ("", "-", "N/A", "null", "None"):
        return None
    try:
        f = float(s)
    except (TypeError, ValueError):
        return None
    if f != f or f in (float("inf"), float("-inf")):
        return None
    return f


def r(value, digits=4):
    """숫자 반올림(JSON 크기·diff를 안정적으로). None은 그대로."""
    f = to_float(value)
    if f is None:
        return None
    return round(f, digits)


def http_request(url: str, *, method: str = "GET", headers=None, body: bytes | None = None,
                 timeout: int = HTTP_TIMEOUT, retries: int = HTTP_RETRIES, verbose: bool = False):
    """urllib 요청. (status, text) 반환. 실패 시 예외의 마지막 것을 raise."""
    hdrs = {"User-Agent": USER_AGENT, "Accept": "application/json, text/plain, */*"}
    if headers:
        hdrs.update(headers)
    last_exc = None
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, data=body, headers=hdrs, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                charset = resp.headers.get_content_charset() or "utf-8"
                return resp.status, raw.decode(charset, errors="replace")
        except urllib.error.HTTPError as exc:  # 4xx/5xx
            last_exc = exc
            detail = ""
            try:
                detail = exc.read().decode("utf-8", errors="replace")[:200]
            except Exception:
                pass
            log(f"  HTTP {exc.code} {url.split('?')[0]} {detail}", verbose)
            if exc.code in (429, 500, 502, 503, 504) and attempt < retries:
                time.sleep(1.5 * (attempt + 1))
                continue
            raise RuntimeError(f"HTTP {exc.code}") from None
        except Exception as exc:  # 네트워크 오류 · 타임아웃
            last_exc = exc
            log(f"  요청 실패({attempt + 1}/{retries + 1}) {url.split('?')[0]}: {exc}", verbose)
            if attempt < retries:
                time.sleep(1.2 * (attempt + 1))
                continue
            raise RuntimeError(str(exc)) from None
    raise RuntimeError(str(last_exc) if last_exc else "요청 실패")


def http_json(url: str, **kwargs):
    status, text = http_request(url, **kwargs)
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"JSON 아님: {exc}") from None


# --------------------------------------------------------------------------- #
# 무료 공개 시세 (Yahoo Finance · Frankfurter)
# --------------------------------------------------------------------------- #
def yahoo_chart(symbol: str, verbose: bool = False) -> dict:
    """Yahoo Finance chart 엔드포인트에서 현재가·전일종가·시각을 꺼냅니다."""
    url = YAHOO_CHART.format(symbol=urllib.parse.quote(symbol, safe=""))
    data = http_json(url, verbose=verbose)
    chart = (data or {}).get("chart") or {}
    err = chart.get("error")
    if err:
        raise RuntimeError(f"Yahoo 오류: {err.get('description') or err.get('code')}")
    results = chart.get("result") or []
    if not results:
        raise RuntimeError("Yahoo 응답에 결과 없음")
    meta = results[0].get("meta") or {}
    price = to_float(meta.get("regularMarketPrice"))
    prev = to_float(meta.get("previousClose"))
    if prev is None:
        prev = to_float(meta.get("chartPreviousClose"))
    if price is None:
        # 일부 심볼은 장외/휴장 시 meta.regularMarketPrice 가 비어 있음 → 일봉 종가로 대체
        try:
            closes = results[0]["indicators"]["quote"][0]["close"]
            closes = [to_float(c) for c in closes if to_float(c) is not None]
            if closes:
                price = closes[-1]
                if prev is None and len(closes) >= 2:
                    prev = closes[-2]
        except Exception:
            pass
    if price is None:
        raise RuntimeError("Yahoo 응답에 현재가 없음")
    ts = to_float(meta.get("regularMarketTime"))
    as_of = None
    if ts:
        try:
            as_of = iso(dt.datetime.fromtimestamp(int(ts), dt.timezone.utc).astimezone(KST))
        except Exception:
            as_of = None
    change = None
    change_rate = None
    if prev is not None and prev > 0:
        change = price - prev
        change_rate = (change / prev) * 100.0
    return {
        "price": price,
        "prev_close": prev,
        "change": change,
        "change_rate": change_rate,
        "as_of": as_of,
        "currency": meta.get("currency"),
        "exchange": meta.get("exchangeName"),
        "short_name": meta.get("shortName") or meta.get("longName"),
    }


def frankfurter_usdkrw(verbose: bool = False) -> dict:
    """Frankfurter(ECB 기준 환율)에서 USD/KRW 고시환율을 꺼냅니다."""
    data = http_json(FRANKFURTER_LATEST, verbose=verbose)
    rate = to_float(((data or {}).get("rates") or {}).get("KRW"))
    if rate is None or rate <= 0:
        raise RuntimeError("Frankfurter 응답에 KRW 환율 없음")
    return {
        "rate": rate,
        "as_of": data.get("date"),
        "source": "Frankfurter (ECB 기준환율)",
        "provider": "free",
    }


def fetch_fx(verbose: bool = False) -> dict:
    """USD/KRW. Frankfurter 실패 시 Yahoo KRW=X 로 한 번 더 시도."""
    errors = []
    try:
        return frankfurter_usdkrw(verbose=verbose)
    except Exception as exc:
        errors.append(f"Frankfurter 실패: {exc}")
    try:
        y = yahoo_chart("KRW=X", verbose=verbose)
        return {
            "rate": y["price"],
            "as_of": (y.get("as_of") or "")[:10] or None,
            "source": "Yahoo Finance (USD/KRW)",
            "provider": "free",
        }
    except Exception as exc:
        errors.append(f"Yahoo 환율 실패: {exc}")
    raise RuntimeError("; ".join(errors))


def yahoo_symbol_for_quote(item: dict) -> str:
    if item.get("yahoo"):
        return str(item["yahoo"])
    symbol = str(item["symbol"]).strip()
    if str(item.get("market", "KR")).upper() == "US":
        return symbol.upper()
    suffix = str(item.get("yahoo_suffix") or ".KS")
    return f"{symbol}{suffix}"


# --------------------------------------------------------------------------- #
# 한국투자증권 KIS Open API
# --------------------------------------------------------------------------- #
class KisError(RuntimeError):
    pass


class KisClient:
    """KIS Developers Open API 최소 클라이언트 (실전 도메인 · 접근토큰 1회 발급 후 재사용)."""

    def __init__(self, app_key: str, app_secret: str, verbose: bool = False):
        self.app_key = app_key
        self.app_secret = app_secret
        self.verbose = verbose
        self._token = None
        self._last_call = 0.0

    def _throttle(self):
        elapsed = time.monotonic() - self._last_call
        if elapsed < KIS_CALL_INTERVAL:
            time.sleep(KIS_CALL_INTERVAL - elapsed)
        self._last_call = time.monotonic()

    def token(self) -> str:
        if self._token:
            return self._token
        body = json.dumps({
            "grant_type": "client_credentials",
            "appkey": self.app_key,
            "appsecret": self.app_secret,
        }).encode("utf-8")
        self._throttle()
        status, text = http_request(
            KIS_BASE + KIS_TOKEN_PATH,
            method="POST",
            headers={"Content-Type": "application/json; charset=utf-8"},
            body=body,
            verbose=self.verbose,
        )
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            raise KisError("토큰 응답이 JSON이 아님") from None
        token = data.get("access_token")
        if not token:
            code = data.get("error_code") or data.get("msg_cd") or ""
            desc = data.get("error_description") or data.get("msg1") or ""
            raise KisError(f"토큰 발급 실패 {code} {desc}".strip())
        self._token = token
        return token

    def get(self, path: str, tr_id: str, params: dict) -> dict:
        token = self.token()
        self._throttle()
        query = urllib.parse.urlencode({k: ("" if v is None else v) for k, v in params.items()})
        url = f"{KIS_BASE}{path}?{query}"
        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "authorization": f"Bearer {token}",
            "appkey": self.app_key,
            "appsecret": self.app_secret,
            "tr_id": tr_id,
            "custtype": "P",  # 개인
        }
        status, text = http_request(url, headers=headers, verbose=self.verbose)
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            raise KisError("응답이 JSON이 아님") from None
        rt_cd = str(data.get("rt_cd", ""))
        if rt_cd != "0":
            msg_cd = data.get("msg_cd") or ""
            msg1 = data.get("msg1") or ""
            raise KisError(f"{msg_cd} {msg1}".strip() or "KIS 오류")
        return data


def _signed(diff, sign, up_signs, down_signs):
    d = to_float(diff)
    if d is None:
        return None
    s = str(sign or "").strip()
    if s in up_signs:
        return abs(d)
    if s in down_signs:
        return -abs(d)
    return d


def kis_domestic_quote(client: KisClient, symbol: str) -> dict:
    data = client.get(
        "/uapi/domestic-stock/v1/quotations/inquire-price",
        KIS_TR_DOMESTIC_PRICE,
        {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": symbol},
    )
    out = data.get("output") or {}
    price = to_float(out.get("stck_prpr"))
    if price is None or price <= 0:
        raise KisError("국내 현재가 없음")
    change = _signed(out.get("prdy_vrss"), out.get("prdy_vrss_sign"), ("1", "2"), ("4", "5"))
    rate = to_float(out.get("prdy_ctrt"))
    if change is not None and str(out.get("prdy_vrss_sign")) in ("4", "5") and rate is not None:
        rate = -abs(rate)
    prev = None
    if change is not None:
        prev = price - change
    return {
        "price": price,
        "prev_close": prev,
        "change": change,
        "change_rate": rate,
        "as_of": iso(now_kst()),
        "currency": "KRW",
        "exchange": "KRX",
        "per": to_float(out.get("per")),
        "pbr": to_float(out.get("pbr")),
    }


def kis_overseas_quote(client: KisClient, symbol: str, exchanges) -> dict:
    last_err = None
    for excd in exchanges:
        try:
            data = client.get(
                "/uapi/overseas-price/v1/quotations/price",
                KIS_TR_OVERSEAS_PRICE,
                {"AUTH": "", "EXCD": excd, "SYMB": symbol},
            )
            out = data.get("output") or {}
            price = to_float(out.get("last"))
            if price is None or price <= 0:
                raise KisError(f"{excd}: 현재가 없음")
            prev = to_float(out.get("base"))
            change = _signed(out.get("diff"), out.get("sign"), ("1", "2"), ("4", "5"))
            rate = to_float(out.get("rate"))
            if change is not None and str(out.get("sign")) in ("4", "5") and rate is not None:
                rate = -abs(rate)
            if rate is not None and str(out.get("sign")) in ("1", "2"):
                rate = abs(rate)
            return {
                "price": price,
                "prev_close": prev,
                "change": change,
                "change_rate": rate,
                "as_of": iso(now_kst()),
                "currency": "USD" if excd in ("NAS", "NYS", "AMS", "BAQ", "BAY", "BAA") else None,
                "exchange": excd,
                "zdiv": out.get("zdiv"),
            }
        except Exception as exc:  # 다른 거래소 코드로 재시도
            last_err = exc
            continue
    raise KisError(str(last_err) if last_err else "해외 현재가 조회 실패")


def kis_domestic_index(client: KisClient, iscd: str) -> dict:
    data = client.get(
        "/uapi/domestic-stock/v1/quotations/inquire-index-price",
        KIS_TR_DOMESTIC_INDEX,
        {"FID_COND_MRKT_DIV_CODE": "U", "FID_INPUT_ISCD": iscd},
    )
    out = data.get("output") or {}
    value = to_float(out.get("bstp_nmix_prpr"))
    if value is None:
        raise KisError("국내 지수 값 없음")
    change = _signed(out.get("bstp_nmix_prdy_vrss"), out.get("prdy_vrss_sign"), ("1", "2"), ("4", "5"))
    rate = to_float(out.get("bstp_nmix_prdy_ctrt"))
    if change is not None and str(out.get("prdy_vrss_sign")) in ("4", "5") and rate is not None:
        rate = -abs(rate)
    return {
        "value": value,
        "prev_close": (value - change) if change is not None else None,
        "change": change,
        "change_rate": rate,
        "as_of": iso(now_kst()),
    }


def kis_overseas_index(client: KisClient, iscd: str) -> dict:
    today = now_kst().date()
    start = (today - dt.timedelta(days=14)).strftime("%Y%m%d")
    end = today.strftime("%Y%m%d")
    data = client.get(
        "/uapi/overseas-price/v1/quotations/inquire-daily-chartprice",
        KIS_TR_OVERSEAS_INDEX,
        {
            "FID_COND_MRKT_DIV_CODE": "N",
            "FID_INPUT_ISCD": iscd,
            "FID_INPUT_DATE_1": start,
            "FID_INPUT_DATE_2": end,
            "FID_PERIOD_DIV_CODE": "D",
        },
    )
    out = data.get("output1") or {}
    if isinstance(out, list):
        out = out[0] if out else {}
    value = to_float(out.get("ovrs_nmix_prpr"))
    if value is None:
        raise KisError("해외 지수 값 없음")
    change = _signed(out.get("ovrs_nmix_prdy_vrss"), out.get("prdy_vrss_sign"), ("1", "2"), ("4", "5"))
    rate = to_float(out.get("prdy_ctrt"))
    if change is not None and str(out.get("prdy_vrss_sign")) in ("4", "5") and rate is not None:
        rate = -abs(rate)
    if rate is not None and str(out.get("prdy_vrss_sign")) in ("1", "2"):
        rate = abs(rate)
    return {
        "value": value,
        "prev_close": (value - change) if change is not None else to_float(out.get("ovrs_nmix_prdy_clpr")),
        "change": change,
        "change_rate": rate,
        "as_of": iso(now_kst()),
        "name_hint": out.get("hts_kor_isnm"),
    }


# --------------------------------------------------------------------------- #
# 수집 오케스트레이션
# --------------------------------------------------------------------------- #
def load_json(path: Path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def empty_index(item: dict) -> dict:
    return {
        "id": item.get("id"),
        "name": item.get("name") or item.get("id"),
        "symbol": item.get("yahoo") or item.get("id"),
        "market": item.get("market", "KR"),
        "currency": item.get("currency", "KRW"),
        "value": None,
        "prev_close": None,
        "change": None,
        "change_rate": None,
        "as_of": None,
        "source": None,
        "stale": False,
    }


def empty_quote(item: dict) -> dict:
    return {
        "symbol": str(item.get("symbol", "")).strip(),
        "name": item.get("name") or item.get("symbol"),
        "market": str(item.get("market", "KR")).upper(),
        "currency": item.get("currency") or ("USD" if str(item.get("market", "KR")).upper() == "US" else "KRW"),
        "price": None,
        "prev_close": None,
        "change": None,
        "change_rate": None,
        "as_of": None,
        "source": None,
        "stale": False,
    }


def has_value(entry: dict | None, field: str) -> bool:
    return bool(entry) and to_float(entry.get(field)) not in (None, 0) and to_float(entry.get(field)) > 0


def build_quotes(config: dict, previous: dict | None, force_free: bool, verbose: bool) -> dict:
    errors: list[str] = []
    warnings: list[str] = []

    fx_conf = config.get("fx") or {"pair": "USDKRW"}
    index_conf = config.get("indices") or []
    quote_conf = config.get("quotes") or []

    prev = previous if isinstance(previous, dict) else {}
    prev_fx = prev.get("fx") if isinstance(prev.get("fx"), dict) else {}
    prev_indices = {e.get("id"): e for e in (prev.get("indices") or []) if isinstance(e, dict) and e.get("id")}
    prev_quotes = {
        f"{str(e.get('market', '')).upper()}:{str(e.get('symbol', '')).upper()}": e
        for e in (prev.get("quotes") or [])
        if isinstance(e, dict) and e.get("symbol")
    }

    app_key = (os.environ.get("KIS_APP_KEY") or "").strip()
    app_secret = (os.environ.get("KIS_APP_SECRET") or "").strip()
    kis_requested = bool(app_key and app_secret) and not force_free

    kis_client = None
    kis_ok = False
    mode = "free"

    if kis_requested:
        try:
            client = KisClient(app_key, app_secret, verbose=verbose)
            client.token()  # 인증 확인
            kis_client = client
            kis_ok = True
            mode = "kis"
            log("KIS Open API 모드로 수집합니다.", verbose)
        except Exception as exc:
            errors.append(f"KIS 인증 실패 → 무료 공개 시세로 대체: {exc}")
            log(f"KIS 인증 실패 → 무료 모드로 대체: {exc}", verbose)
            mode = "free"
    else:
        log("무료 공개 시세 모드로 수집합니다." + (" (--force-free)" if force_free else " (KIS 키 없음)"), verbose)

    # ---------- FX (항상 무료 환율 소스; KIS 모드에서도 동일) ----------
    fx_out = {
        "pair": fx_conf.get("pair", "USDKRW"),
        "rate": None,
        "as_of": None,
        "source": None,
    }
    try:
        fx = fetch_fx(verbose=verbose)
        fx_out.update({
            "rate": r(fx["rate"], 4),
            "as_of": fx.get("as_of"),
            "source": fx.get("source"),
        })
        log(f"FX USD/KRW = {fx_out['rate']} ({fx_out['as_of']})", verbose)
    except Exception as exc:
        errors.append(f"USD/KRW 환율: {exc}")
        if to_float(prev_fx.get("rate")) not in (None, 0):
            fx_out.update({"rate": prev_fx.get("rate"), "as_of": prev_fx.get("as_of"),
                           "source": prev_fx.get("source"), "stale": True})
            warnings.append("USD/KRW 환율은 이전 값을 유지합니다.")

    # ---------- 지수 ----------
    indices_out = []
    for item in index_conf:
        base = empty_index(item)
        prev_entry = prev_indices.get(item.get("id"))
        fetched = None
        fetch_error = None
        try:
            if mode == "kis":
                kis_cfg = item.get("kis") or {}
                ktype = kis_cfg.get("type")
                iscd = str(kis_cfg.get("iscd") or "").strip()
                if ktype == "domestic_index" and iscd:
                    got = kis_domestic_index(kis_client, iscd)
                elif ktype == "overseas_index" and iscd:
                    got = kis_overseas_index(kis_client, iscd)
                else:
                    raise RuntimeError("KIS 지수 설정 없음 → 무료 소스 사용")
                fetched = {
                    "value": got["value"], "prev_close": got["prev_close"],
                    "change": got["change"], "change_rate": got["change_rate"],
                    "as_of": got["as_of"], "source": "kis",
                }
                if got.get("name_hint") and not item.get("name"):
                    base["name"] = got["name_hint"]
            else:
                raise RuntimeError("free-mode")
        except Exception as exc:
            fetch_error = str(exc)
            # KIS 실패(또는 무료 모드) → Yahoo 무료 소스로 시도
            try:
                ysym = item.get("yahoo")
                if not ysym:
                    raise RuntimeError("Yahoo 심볼 미설정")
                y = yahoo_chart(ysym, verbose=verbose)
                fetched = {
                    "value": y["price"], "prev_close": y["prev_close"],
                    "change": y["change"], "change_rate": y["change_rate"],
                    "as_of": y.get("as_of"), "source": "free",
                }
            except Exception as exc2:
                fetch_error = f"{fetch_error} / {exc2}" if fetch_error and fetch_error != "free-mode" else str(exc2)

        if fetched and to_float(fetched.get("value")) not in (None, 0):
            base.update({
                "value": r(fetched["value"], 4),
                "prev_close": r(fetched.get("prev_close"), 4),
                "change": r(fetched.get("change"), 4),
                "change_rate": r(fetched.get("change_rate"), 2),
                "as_of": fetched.get("as_of"),
                "source": fetched.get("source"),
                "stale": False,
            })
            log(f"지수 {base['id']} = {base['value']} ({base['change_rate']}%) [{base['source']}]", verbose)
        elif has_value(prev_entry, "value"):
            keep = dict(prev_entry)
            keep["stale"] = True
            base = keep
            errors.append(f"지수 {base.get('name') or base.get('id')}: {fetch_error}")
            warnings.append(f"지수 {base.get('id')}은 이전 값을 유지합니다.")
        else:
            errors.append(f"지수 {base.get('name') or base.get('id')}: {fetch_error}")
        indices_out.append(base)

    # ---------- 종목 ----------
    quotes_out = []
    for item in quote_conf:
        base = empty_quote(item)
        key = f"{base['market']}:{base['symbol'].upper()}"
        prev_entry = prev_quotes.get(key)
        fetched = None
        fetch_error = None
        if mode == "kis":
            try:
                if base["market"] == "US":
                    exch = item.get("kis_excd") or ["NAS", "NYS", "AMS"]
                    got = kis_overseas_quote(kis_client, base["symbol"], exch)
                else:
                    got = kis_domestic_quote(kis_client, base["symbol"])
                fetched = {
                    "price": got["price"], "prev_close": got.get("prev_close"),
                    "change": got.get("change"), "change_rate": got.get("change_rate"),
                    "as_of": got.get("as_of"), "source": "kis",
                }
                if got.get("exchange"):
                    base["exchange"] = got.get("exchange")
            except Exception as exc:
                fetch_error = str(exc)
        if fetched is None:
            # 무료 모드이거나 KIS 호출 실패 → Yahoo 시도
            try:
                ysym = yahoo_symbol_for_quote(item)
                y = yahoo_chart(ysym, verbose=verbose)
                fetched = {
                    "price": y["price"], "prev_close": y["prev_close"],
                    "change": y["change"], "change_rate": y["change_rate"],
                    "as_of": y.get("as_of"), "source": "free",
                }
                if y.get("exchange"):
                    base["exchange"] = y.get("exchange")
            except Exception as exc2:
                fetch_error = f"{fetch_error} / {exc2}" if fetch_error else str(exc2)

        if fetched and to_float(fetched.get("price")) not in (None, 0):
            base.update({
                "price": r(fetched["price"], 4),
                "prev_close": r(fetched.get("prev_close"), 4),
                "change": r(fetched.get("change"), 4),
                "change_rate": r(fetched.get("change_rate"), 2),
                "as_of": fetched.get("as_of"),
                "source": fetched.get("source"),
                "stale": False,
            })
            log(f"종목 {base['symbol']} = {base['price']} ({base['change_rate']}%) [{base['source']}]", verbose)
        elif has_value(prev_entry, "price"):
            keep = dict(prev_entry)
            keep["stale"] = True
            base = keep
            errors.append(f"종목 {base.get('name') or base.get('symbol')}: {fetch_error}")
            warnings.append(f"종목 {base.get('symbol')}은 이전 값을 유지합니다.")
        else:
            errors.append(f"종목 {base.get('name') or base.get('symbol')}: {fetch_error}")
        quotes_out.append(base)

    # ---------- 요약 ----------
    valid_indices = [i for i in indices_out if to_float(i.get("value")) not in (None, 0)]
    valid_quotes = [q for q in quotes_out if to_float(q.get("price")) not in (None, 0)]
    fresh = [i for i in valid_indices if not i.get("stale")] + [q for q in valid_quotes if not q.get("stale")]
    fresh_kis = [x for x in fresh if x.get("source") == "kis"]
    fresh_free = [x for x in fresh if x.get("source") == "free"]

    if fresh_kis:
        source = "kis"
        source_label = "KIS Open API"
    elif fresh_free:
        source = "free"
        source_label = "무료 공개 시세"
    elif valid_indices or valid_quotes:
        source = prev.get("source") or "free"
        source_label = prev.get("source_label") or ("KIS Open API" if source == "kis" else "무료 공개 시세")
    else:
        source = "none"
        source_label = "초기 대기"

    if not fresh and not (valid_indices or valid_quotes):
        status = "error"
    elif errors and not (fresh and len(fresh) == len(valid_indices) + len(valid_quotes)):
        status = "partial"
    elif errors:
        status = "partial"
    else:
        status = "ok"
    # 이전 스테일 값만 남아 있고 새로 받은 값이 하나도 없으면 error
    if not fresh and (valid_indices or valid_quotes):
        status = "partial"

    now = now_kst()
    out = {
        "schema": 1,
        "status": status,
        "source": source,
        "source_label": source_label,
        "updated_at": iso(now.astimezone(dt.timezone.utc)),
        "updated_at_kst": iso(now),
        "fx": fx_out,
        "indices": indices_out,
        "quotes": quotes_out,
        "errors": errors,
    }
    if warnings:
        out["warnings"] = warnings
    if previous is not None and not fresh:
        out["note"] = "이번 실행에서 새 시세를 받지 못해 이전 값을 유지했습니다."
    return out


def write_json_atomic(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    fd, tmp = tempfile.mkstemp(prefix=".quotes-", suffix=".json", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def scanner_due(now: dt.datetime | None = None) -> bool:
    """GitHub Actions 에서 후보 스캐너를 지금 돌릴지 판단.

    · workflow_dispatch(수동 Run workflow): 항상 실행
    · 예약 실행: 한국장 마감 직후인 16시(KST) 실행, 08시대(08:25 예약)에 그날 첫 실행이면 함께 실행(9시 전 거래량 상위 10종목 갱신),
      또는 어제 종가 반영이 아직 없으면 장 시작 전(9시 전) 보충 실행
    · 로컬 PC 실행: 기본 꺼짐 (--with-scanner 로 직접 켤 수 있음)
    """
    if os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch":
        return True
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return False
    now = now or now_kst()
    if now.hour == 16:
        return True
    last_date = None
    try:
        data = json.loads(SCANNER_OUT.read_text(encoding="utf-8"))
        ts = dt.datetime.fromisoformat(str(data.get("updated_at") or ""))
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=KST)
        last_date = ts.astimezone(KST).date()
    except Exception:
        return True  # 파일이 없거나 깨져 있으면 실행
    # 08시대(08:25 예약)에는 그날 첫 실행이면 스캐너를 함께 돌려
    # '9시 전 거래량 상위 10종목'(NXT 프리마켓 08:00~08:50 기준)까지 갱신합니다.
    if 8 <= now.hour < 9 and last_date < now.date():
        return True
    # 그 밖의 장 시작 전(0~8시)에는 어제 종가가 아직 반영되지 않았을 때만 보충 실행
    return now.hour < 9 and last_date < (now.date() - dt.timedelta(days=1))


def run_scanner(verbose: bool = False) -> int:
    """scripts/scan_candidates.py 를 같은 파이썬으로 실행해 data/scanner.json 을 갱신.
    실패해도 시세 수집은 계속되도록 예외를 삼키고 종료 코드만 돌려줍니다."""
    try:
        sys.path.insert(0, str(ROOT / "scripts"))
        import scan_candidates  # 같은 scripts 폴더의 스캐너 모듈
    except Exception as e:  # noqa: BLE001
        print(f"[경고] 후보 스캐너 모듈을 불러오지 못했습니다(시세 수집은 계속): {e}", file=sys.stderr)
        return 2
    try:
        argv = ["--out", str(SCANNER_OUT)] + (["--verbose"] if verbose else [])
        return int(scan_candidates.main(argv) or 0)
    except Exception as e:  # noqa: BLE001
        print(f"[경고] 후보 스캐너 실행 실패(시세 수집은 계속): {e}", file=sys.stderr)
        return 1


def commit_scanner_file(verbose: bool = False) -> None:
    """GitHub Actions 안에서만 data/scanner.json 을 커밋·푸시.
    (update-quotes.yml 의 커밋 단계는 data/quotes.json 만 add 하므로 스캐너 파일은 여기서 따로 올립니다.)"""
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return

    def git(*git_args):
        return subprocess.run(
            ["git", "-C", str(ROOT), *git_args], check=True, capture_output=True, text=True
        )

    try:
        git("config", "user.name", "github-actions[bot]")
        git("config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com")
        git("add", "data/scanner.json")
        diff = subprocess.run(
            ["git", "-C", str(ROOT), "diff", "--cached", "--quiet"], capture_output=True
        )
        if diff.returncode == 0:
            print("후보 스캐너: data/scanner.json 변경 없음 — 커밋을 생략합니다.")
            return
        stamp = now_kst().strftime("%Y-%m-%d %H:%M KST")
        git("commit", "-m", f"chore: 후보 스캐너 자동 업데이트 ({stamp})")
        git("push")
        print("후보 스캐너: data/scanner.json 커밋·푸시 완료")
    except subprocess.CalledProcessError as e:
        detail = (e.stderr or e.stdout or str(e)).strip().splitlines()
        print(f"[경고] 후보 스캐너 커밋/푸시 실패(시세 수집은 계속): {detail[-1] if detail else e}", file=sys.stderr)
    except Exception as e:  # noqa: BLE001
        print(f"[경고] 후보 스캐너 커밋/푸시 실패(시세 수집은 계속): {e}", file=sys.stderr)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="주식 보드 시세 수집 (KIS Open API 또는 무료 공개 시세)")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG), help="watchlist.config.json 경로")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="출력 data/quotes.json 경로")
    parser.add_argument("--force-free", action="store_true", help="KIS 키가 있어도 무료 공개 시세만 사용")
    parser.add_argument("--strict", action="store_true", help="status가 error면 종료 코드 1")
    parser.add_argument("--with-scanner", action="store_true", help="같이 후보 스캐너(data/scanner.json)도 실행")
    parser.add_argument("--no-scanner", action="store_true", help="후보 스캐너 자동 실행 끄기")
    parser.add_argument("--verbose", "-v", action="store_true", help="상세 로그")
    args = parser.parse_args(argv)

    config_path = Path(args.config)
    out_path = Path(args.out)
    config = load_json(config_path)
    if not isinstance(config, dict):
        print(f"[오류] 설정 파일을 읽을 수 없습니다: {config_path}", file=sys.stderr)
        return 2
    previous = load_json(out_path)
    if previous is not None and not isinstance(previous, dict):
        previous = None

    t0 = time.time()
    result = build_quotes(config, previous, args.force_free, args.verbose)
    write_json_atomic(out_path, result)

    ok_indices = sum(1 for i in result["indices"] if to_float(i.get("value")) not in (None, 0))
    ok_quotes = sum(1 for q in result["quotes"] if to_float(q.get("price")) not in (None, 0))
    print(
        f"[{result['updated_at_kst']}] status={result['status']} source={result['source']} "
        f"({result['source_label']}) 지수 {ok_indices}/{len(result['indices'])} · "
        f"종목 {ok_quotes}/{len(result['quotes'])} · 오류 {len(result['errors'])}건 "
        f"({time.time() - t0:.1f}s) → {out_path}"
    )
    for err in result["errors"]:
        print(f"  - {err}", file=sys.stderr)

    # 후보 스캐너: GitHub Actions 예약 실행의 16시(마감 후) · 수동 실행 · 어제 종가 미반영 보충 때 자동 실행
    want_scanner = args.with_scanner or (not args.no_scanner and scanner_due())
    if want_scanner:
        rc = run_scanner(args.verbose)
        if rc == 0:
            commit_scanner_file(args.verbose)
        else:
            print(f"[경고] 후보 스캐너 종료 코드 {rc} — 이번 실행에서는 data/scanner.json 을 갱신하지 못했습니다.", file=sys.stderr)

    if args.strict and result["status"] == "error":
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
