"""전체 분석(src/run_universe_scan.py) → 웹 JSON. 표시 전용 — 매매 판단·상태 파일과 무관하다.

웹사이트 '전체분석' 페이지는 이 파일을 서버가 아니라 브라우저가 GitHub raw(universe-data 브랜치)에서 직접 받는다.
나스닥·NYSE 전체는 종목당 약 2KB × 5천 = 약 10MB 라 Vercel 함수 응답 한도(4.5MB)를 넘고, raw 는 gzip(약 7배)·CORS 를 준다.
- {key}.json         시장 목록 — 종목 정보는 dashboard.json 의 stocks 와 같은 모양(TickerInfo) + tv(TradingView 심볼)
- {key}.json.gz      같은 내용 gzip — raw 는 몇 MB 넘는 파일을 압축해 주지 않아서(2026-10-20: 나스닥 8.3MB 그대로) 브라우저가 직접 푼다
- stocks/{티커}.json  종목 상세 페이지용 한 종목 (dashboard.json 에 없는 종목일 때 사이트가 읽는다)
"""

from __future__ import annotations

import gzip
import json
from datetime import date, datetime
from pathlib import Path
from typing import Any, Mapping
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from web_export.dashboard import _num, _text, ticker_info
from web_export.market_summary import price_round

SCHEMA_VERSION = 1
ET = ZoneInfo("America/Toronto")
INDEX_TICKERS = ("SPY", "QQQ", "IWM")  # 시장 레짐 판단용으로 분석은 하지만 목록에는 안 보인다 (전체차트와 같다)

ISB_NAMES = {"rev": "BUY·REV", "bottom": "◇BOTTOM", "top": "◆TOP", "exit": "EXIT"}
# SQZ 막대 색 → 방향 (웹사이트와 같은 말): 연두 · 초록 · 빨강 · 갈색
SQZ_DIR = {"lime": "▲ 상승 중", "green": "▲ 상승 힘 빠짐", "red": "▼ 하락 중", "maroon": "▼ 하락 힘 빠짐"}
SQZ_FADE_WARN = 2  # 힘 빠짐이 이 봉 수부터 ⚠ (압축 중엔 안 붙음) — Carter 청산 기준 '약해진 색 2봉', 웹과 같다
TF_KO = {"D": "일", "W": "주", "M": "월"}


def isb_text(rec: dict[str, Any] | None) -> str:
    """ISB 최근 라벨 한 줄 (시트) — '일 BUY·REV 10/14 · 주 ◇BOTTOM 9/26 · 월 EXIT 8/29'. 봉마다 가장 최근 라벨 하나.

    월봉 날짜는 그 달 마지막 거래일 (주봉이 그 주 마지막 거래일인 것과 같다).
    """
    parts = []
    for tf in ("D", "W", "M"):
        labels = (rec or {}).get(tf) or {}
        hits = [(v.get("ago", 10**6), name, v.get("date", "")) for name, v in labels.items() if isinstance(v, dict)]
        if hits:
            _ago, name, date = min(hits)
            md = f"{int(date[5:7])}/{int(date[8:10])}" if len(date) >= 10 else date
            parts.append(f"{TF_KO[tf]} {ISB_NAMES.get(name, name)} {md}")
    return " · ".join(parts)


def sqz_state_text(st: dict[str, Any]) -> str:
    """한 봉 — 웹 목록 배지와 같은 말: 상태(압축 N봉째 · ⤴ 위로/⤵ 아래로 발사 N봉 전, 압축 아님은 생략) + 방향.

    방향은 막대 색: ▲ 상승 중 · ▲ 상승 힘 빠짐 · ▼ 하락 중 · ▼ 하락 힘 빠짐. 힘 빠짐은 몇 봉째(color_run)를 붙이고,
    압축 중이 아니면서 2봉째부터 ⚠.
    """
    words = []
    squeezed = st.get("dot") == "black"
    fire = st.get("fire")
    if squeezed:
        words.append(f"압축 {st.get('run', 0)}봉째")
    elif fire:
        up = fire.get("color") in ("lime", "green")
        ago = fire.get("ago") or 0
        words.append(("⤴ 위로 발사" if up else "⤵ 아래로 발사") + (f" {ago}봉 전" if ago else ""))
    color = st.get("color", "")
    if color in SQZ_DIR:
        d = SQZ_DIR[color]
        run = st.get("color_run")
        if color in ("green", "maroon") and run:
            d += f" {run}봉째"
            if not squeezed and run >= SQZ_FADE_WARN:
                d += " ⚠"
        words.append(d)
    return " ".join(words)


def sqz_text(rec: dict[str, Any] | None) -> str:
    """SQZ 모멘텀 한 줄 (시트) — 웹과 같은 말, 봉 사이는 ' | '.

    예: '일 압축 5봉째 ▲ 상승 중 | 주 ⤴ 위로 발사 1봉 전 ▲ 상승 중 | 월 ▼ 하락 힘 빠짐 2봉째 ⚠'
    """
    parts = []
    for tf in ("D", "W", "M"):
        st = (rec or {}).get(tf)
        if not st:
            continue
        body = sqz_state_text(st)
        parts.append(f"{TF_KO[tf]} {body}" if body else TF_KO[tf])
    return " | ".join(parts)


def _price(v: Any) -> float | None:
    """주가 칸 → 숫자 (1달러 미만은 소수 4자리 — market_summary.price_round). 없으면 None."""
    x = _num(v)
    return None if x is None else price_round(x)


def _flag(v: Any) -> bool | None:
    """참/거짓 표시 (numpy bool 포함) → bool, 모르면 (None · NaN · 그 밖) None."""
    return bool(v) if isinstance(v, (bool, np.bool_)) else None


def item_info(row: pd.Series, *, tv: str | None, insider: dict[str, Any] | None, isb: dict[str, Any] | None,
              sqz: dict[str, Any] | None, golden: dict[str, Any] | None = None,
              earnings_move: dict[str, Any] | None = None) -> dict[str, Any]:
    """분석 한 줄 → 웹 TickerInfo (ticker_info 와 같은 모양) + tv · 신규 상장 칸. earnings_move = 실적 때 움직임."""
    info = ticker_info(row)
    info.update({"tv": tv, "insider": insider, "isb": isb, "sqzmom": sqz, "golden": golden,
                 "earnings_move": earnings_move,
                 # 3달 · 1년 수익률 (run_universe_scan 이 붙인다 — 신규 상장 줄엔 없어서 None)
                 "ret_63d": _num(row.get("63일수익률"), 4), "ret_252d": _num(row.get("252일수익률"), 4),
                 # 하루 수익률 · 52주 최저/최고 (2026-11-03, 웹 '한눈에' — market_summary.price_stats)
                 "ret_1d": _num(row.get("1일수익률"), 4)})
    lo, hi = _price(row.get("52주최저")), _price(row.get("52주최고"))
    info["range_52w"] = {"low": lo, "high": hi} if lo is not None and hi is not None else None
    info["price"] = _price(row.get("현재가격"))  # 1달러 미만은 소수 4자리 (ticker_info 는 2자리 — 0.115 가 0.12 로)
    # 52주 신고가 · 신저가 (2026-11-04) — market.json 숫자와 같은 표시 (일봉 모자람 · 신규 상장은 None)
    info["new_high"] = _flag(row.get("52주신고가"))
    info["new_low"] = _flag(row.get("52주신저가"))
    # 주봉 1년 모양 (2026-11-06, market_summary.weekly_spark) — 목록 미니 차트. 신규 상장 · 일봉 모자람은 None
    info["spark_w"] = _text(row.get("주봉흐름"))
    # 거래량 vs 평소 (2026-11-09, market_summary.volume_stats — run_universe_scan 이 JSON 글자로 싣는다)
    vol = _text(row.get("거래량정보"))
    info["vol"] = json.loads(vol) if vol else None
    first = _text(row.get("첫거래일"))
    if first:
        info["first_date"] = first
        days = _num(row.get("상장후거래일"))
        info["listed_days"] = int(days) if days is not None else None
        info["ret_since_listing"] = _num(row.get("상장후수익률"), 4)
    return info


def market_payload(key: str, label: str, items: dict[str, dict[str, Any]], *, bar_date: str | None,
                   counts: dict[str, int], golden: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """시장 한 개 JSON. items 는 순서 그대로 (매수적합도 순 · 신규 상장은 최근 상장 순)."""
    return {
        "schema": SCHEMA_VERSION,
        "generated_at": datetime.now(ET).isoformat(timespec="seconds"),
        "bar_date": bar_date,
        "key": key,
        "label": label,
        "counts": counts,
        "golden": golden or [],
        "items": {t: v for t, v in items.items() if t not in INDEX_TICKERS},
    }


SPLIT_RECENT_DAYS = 90   # 목록 · 종목 머리에 '최근 분할' 표시 (그 사이 차트 · 수익률은 분할을 맞춘 값이라 확인용)


def split_fields(splits: list[tuple[str, float]] | None, bar_date: str | None) -> tuple[list[list[Any]] | None, dict[str, Any] | None]:
    """분할 기록 → (종목 파일 splits [[날짜, 비율], …] 오래된 순, 목록 칸 split {date, ratio} — 기준일 90일 안 가장 최근 것)."""
    if not splits:
        return None, None
    rows = sorted((str(d), float(r)) for d, r in splits)
    recent = None
    if bar_date:
        last_d, last_r = rows[-1]
        try:
            gap = (date.fromisoformat(bar_date[:10]) - date.fromisoformat(last_d[:10])).days
        except ValueError:
            gap = None
        if gap is not None and 0 <= gap <= SPLIT_RECENT_DAYS:
            recent = {"date": last_d, "ratio": last_r}
    return [[d, r] for d, r in rows], recent


def write_payloads(out_dir: Path, payloads: list[dict[str, Any]],
                   about: Mapping[str, str | None] | None = None,
                   details: Mapping[str, dict[str, Any]] | None = None,
                   market: dict[str, Any] | None = None,
                   congress: Mapping[str, list[dict[str, Any]]] | None = None,
                   splits: Mapping[str, list[tuple[str, float]]] | None = None,
                   season: Mapping[str, dict[str, Any]] | None = None) -> dict[str, int]:
    """{key}.json 과 stocks/{티커}.json 을 쓴다 → {파일: 바이트}. 같은 티커가 두 시장에 있으면 앞의 것.

    about: 티커 → 회사 소개(영어, yfinance). 종목 파일에만 싣는다 (시장 파일에 넣으면 목록이 몇 MB 커진다).
    details: 티커 → 밸류에이션 · 애널리스트 · 분기 실적 (종목 파일의 detail, 2026-11-03). 없는 종목은 키를 안 쓴다.
    market: 오늘 탭 '시장 한눈에' · '실적 발표 일정' (market.json, 2026-11-03). None 이면 안 쓴다.
    congress: 티커 → 국회의원 거래 신고 12개월 (종목 파일의 congress, 2026-11-06 — data.congress_trades). 없는 종목은 키를 안 쓴다.
    splits: 티커 → 상장 이후 분할 기록 (2026-11-18) — 종목 파일 splits, 90일 안 분할은 목록 칸 split 으로도. 없으면 키를 안 쓴다.
    season: 티커 → 월 수익률 전체 기간 (종목 파일 season, 2026-12-03 — web_export/seasonality.py). 없는 종목은 키를 안 쓴다.
    """
    for p in payloads:   # 목록 칸 split 먼저 (시장 파일에도 들어가게)
        for ticker, info in p["items"].items():
            _all, recent = split_fields((splits or {}).get(ticker), p.get("bar_date"))
            if recent:
                info["split"] = recent
    out_dir.mkdir(parents=True, exist_ok=True)
    stocks_dir = out_dir / "stocks"
    stocks_dir.mkdir(exist_ok=True)
    sizes: dict[str, int] = {}
    written: set[str] = set()
    for p in payloads:
        body = json.dumps(p, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        (out_dir / f"{p['key']}.json").write_text(body, encoding="utf-8")
        packed = gzip.compress(body.encode(), compresslevel=9, mtime=0)
        (out_dir / f"{p['key']}.json.gz").write_bytes(packed)
        sizes[f"{p['key']}.json"] = len(body.encode())
        sizes[f"{p['key']}.json.gz"] = len(packed)
        for ticker, info in p["items"].items():
            if ticker in written:
                continue
            written.add(ticker)
            one = {"schema": SCHEMA_VERSION, "bar_date": p["bar_date"], "market": p["key"], "ticker": ticker, "info": info,
                   "about": _text((about or {}).get(ticker))}
            if details and details.get(ticker):
                one["detail"] = details[ticker]
            all_splits, _recent = split_fields((splits or {}).get(ticker), p.get("bar_date"))
            if all_splits:
                one["splits"] = all_splits
            cong = (congress or {}).get(ticker) or (congress or {}).get(ticker.replace(".", "-"))
            if cong:
                one["congress"] = cong
            if season and season.get(ticker):
                one["season"] = season[ticker]
            (stocks_dir / f"{ticker}.json").write_text(
                json.dumps(one, ensure_ascii=False, separators=(",", ":"), allow_nan=False), encoding="utf-8")
    sizes["stocks/"] = len(written)
    if market:
        body = json.dumps(market, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        (out_dir / "market.json").write_text(body, encoding="utf-8")
        sizes["market.json"] = len(body.encode())
    return sizes
