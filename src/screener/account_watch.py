#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""내계좌 장중 30분 체크 (account-watch).

장중(09:30~16:15 ET, 평일)에 30분마다 '내계좌'·'관심종목' 탭을 **읽기만** 하고 Yahoo 일봉(오늘 봉 = 장중 값)으로:
  1) 매번 ntfy 로 요약 푸시 — 고정 종목(NBM.V 네오배터리)을 맨 위에 두고 종목별 현재가 · 오늘 ±% · 매수가 대비 ±% · RSI(일·주·월), 오늘 손익·평가 손익
  2) 새 알림이 있을 때만 ntfy(높은 우선순위) + Gmail 메일 (표 맨 위에 NBM.V + RSI 일·주·월 포함)
     🛑 손절가 아래 (현재가 또는 장중 저가) · ⚠️ 손절가 3% 이내 · 🎯 목표가 (현재가 또는 장중 고가)
     🚀/📉 전날 종가 대비 ±5% · 👀 관심종목 목표가 (조건 이하/이상)
     📅 보유 종목 실적 — 결정 마감 2거래일 전 · 당일 (2026-10-29, 밤 리포트가 시트에 쓴 실적일·실적 평균·최악·시간으로
        '내 수량이면 보통 ±$ · 나쁜 경우 −$' + 실적대응을 정했는지)
같은 알림은 하루 한 번만 보낸다 (state.json — CI 에서는 고아 브랜치 account-watch 에 보관).
실행 신호는 Mac mini LaunchAgent 가 월~금 09:30~16:00 30분마다 workflow_dispatch 로 보낸다. GitHub 예약 실행은
몇 시간씩 늦어서 예비로만 쓴다 (--backup: 45분 안에 체크한 적이 있으면 건너뜀 — Mac 이 꺼졌을 때만 실제로 돈다).
휴장일은 SPY 오늘 봉이 없는 것으로 알아채고 조용히 끝낸다. 시트에는 아무것도 쓰지 않는다 (밤 리포트가 쓴다).

사용:
    python src/screener/account_watch.py --state state.json           # 장 시간 밖이면 바로 끝
    python src/screener/account_watch.py --dry-run --force --tickers NOW,PEP   # 시트 없이 시세·요약만 출력
"""

from __future__ import annotations

import argparse
import html
import os
import re
import smtplib
import sys
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from typing import Any, Callable, Optional

import pandas as pd
import requests
import yfinance as yf

from paper_trading.json_store import atomic_json_write, read_json
from paper_trading.market_date import market_now
from screener.config import (
    EMAIL_PASSWORD,
    EMAIL_SENDER,
    MY_ACCOUNT_EMAIL,
    MY_ACCOUNT_TICKER_COLUMN,
    MY_ACCOUNT_WORKSHEET,
    SMTP_PORT,
    SMTP_SERVER,
)
from screener.portfolio_report import (STOP_NEAR_PCT, WATCHLIST_WORKSHEET, _open_sheet, _to_float, is_closed,
                                       is_sample, market_ticker, split_basis)
from screener.chart_ma import pine_rsi
from screener.earnings_moves import alert_stage, alert_text, decision_of, stats_from_sheet
from screener.ma_cross import to_bars
from screener.watch_news import Headline, headlines
from screener.watch_sec import ICON as SEC_ICON
from screener.watch_sec import Filing, fetch_new_filings

MARKET_OPEN = time(9, 30)
WINDOW_END = time(16, 10)        # 16:00 실행이 마감 요약 (시작이 조금 늦어도 되게 10분 여유) — 그 뒤는 필요 없다
BACKUP_GAP = timedelta(minutes=45)  # GitHub 예약(예비) 실행은 이 안에 체크한 적이 있으면(Mac 신호기 정상) 건너뛴다
MOVE_ALERT_PCT = 0.05            # 전날 종가 대비 ±5% 넘으면 급등락 알림
NEWS_PER_TICKER = 2              # 알림에 붙이는 헤드라인 수
NEWS_MAX_TICKERS = 6             # 한 번 실행에서 헤드라인을 찾는 종목 수 (구글 뉴스 요청을 아끼려고)
SEC_SENT_KEEP = 300              # 이미 알린 공시 접수번호를 기억하는 개수 (날짜가 바뀌어도 유지)
NTFY_URL = "https://ntfy.sh"
ACCOUNT_URL = "https://seancho.vercel.app/quant/account"
CAD_EXCHANGES = ("TSX", "TSXV", "CSE")
_CAD_SUFFIX = re.compile(r"\.(V|TO|CN|NE)$")
PINNED_TICKERS: tuple[tuple[str, str], ...] = (("NBM.V", "네오배터리"),)  # ntfy · 메일 맨 위에 고정 표시 (보유 중이 아니어도)
RSI_PERIOD = 14
RSI_HISTORY_PERIOD = "10y"       # 월봉 RSI(14) 가 TradingView 와 수렴하도록 10년 일봉 (≈120개월)

_ICON = {"stop": "🛑", "near": "⚠️", "target": "🎯", "up": "🚀", "down": "📉", "watch": "👀", "earn": "📅", "split": "✂️"}


# ---------------------------------------------------------------------------
# 시간 · 심볼
# ---------------------------------------------------------------------------

def in_market_window(now: datetime) -> bool:
    """평일 09:30 ≤ 토론토 시각 < 16:15 이면 True (휴장일은 시세로 따로 판정)."""
    return now.weekday() < 5 and MARKET_OPEN <= now.time() < WINDOW_END


def _yf_symbol(ticker: str) -> str:
    """시트 티커 → Yahoo 심볼. 캐나다 접미사(.V/.TO/.CN/.NE)는 두고 클래스 주식 점은 하이픈 (BRK.B → BRK-B)."""
    t = ticker.strip().upper()
    return t if _CAD_SUFFIX.search(t) else t.replace(".", "-")


def is_cad(ticker: str, exchange: str = "") -> bool:
    """캐나다 상장(C$)인지 — 웹 AccountView 와 같은 판정 (거래소 칸 또는 티커 접미사)."""
    return exchange.strip().upper() in CAD_EXCHANGES or bool(_CAD_SUFFIX.search(ticker.strip().upper()))


def _norm_date(v: Any) -> Optional[date]:
    """시트 날짜 글자 → date ('2026-10-21', '2026. 10. 21', '2026/10/21', '10/21/2026'). 못 읽으면 None."""
    s = str(v or "").strip()
    m = re.match(r"^(\d{4})\s*[-./]\s*(\d{1,2})\s*[-./]\s*(\d{1,2})", s)
    if m:
        y, mo, d = (int(x) for x in m.groups())
    else:
        m = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{4})", s)
        if not m:
            return None
        mo, d, y = (int(x) for x in m.groups())
    try:
        return date(y, mo, d)
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# 시트 읽기 (쓰지 않는다)
# ---------------------------------------------------------------------------

def _rows_from_values(values: list[list[str]], ticker_col: str = "티커") -> list[dict[str, str]]:
    """get_all_values() 결과 → 티커가 있는 줄 {머리글: 값}. '샘플' 줄은 뺀다."""
    if not values or not values[0]:
        return []
    header = [str(h).strip() for h in values[0]]
    if ticker_col not in header:
        return []
    out = []
    for row in values[1:]:
        rec = {h: (str(row[i]).strip() if i < len(row) else "") for i, h in enumerate(header) if h}
        ticker = rec.get(ticker_col, "").upper()
        if ticker and ticker != "샘플":
            # 캐나다 거래소인데 접미사가 없으면 .TO · .V (2026-11-18 — 'T' + TSX 가 AT&T 시세로 알림됐다)
            ticker = market_ticker(ticker, rec.get("거래소", ""))
            rec[ticker_col] = ticker
            out.append(rec)
    return out


def read_open_rows(sheet) -> list[dict[str, str]]:
    """'내계좌' 탭에서 보유 중(매도일 없음, 메모가 '샘플'로 시작하는 예시 줄 아님)인 줄만 읽는다."""
    values = sheet.worksheet(MY_ACCOUNT_WORKSHEET).get_all_values()
    return [r for r in _rows_from_values(values, MY_ACCOUNT_TICKER_COLUMN) if not is_closed(r) and not is_sample(r)]


def read_watchlist(sheet) -> list[dict[str, str]]:
    """'관심종목' 탭 (티커·목표가·조건·메모). 탭이 없으면 []."""
    try:
        values = sheet.worksheet(WATCHLIST_WORKSHEET).get_all_values()
    except Exception:
        return []
    return _rows_from_values(values)


# ---------------------------------------------------------------------------
# 시세
# ---------------------------------------------------------------------------

@dataclass
class Quote:
    """한 종목의 장중 시세 (Yahoo 일봉의 마지막 봉)."""

    price: float
    prev_close: Optional[float]
    day_high: Optional[float]
    day_low: Optional[float]
    bar_date: date
    stale: bool  # 오늘 봉이 없음 (오늘 거래 없음 · 휴장) → price 는 마지막 종가
    day_open: Optional[float] = None

    @property
    def gap(self) -> Optional[float]:
        """오늘 시가가 전날 종가보다 얼마나 벌어졌나 (실적 갭). 오늘 봉이 없으면 None."""
        if self.stale or not self.prev_close or not self.day_open:
            return None
        return self.day_open / self.prev_close - 1

    @property
    def day_pct(self) -> Optional[float]:
        """전날 종가 대비 오늘 등락률. 오늘 봉이 없으면 None."""
        if self.stale or not self.prev_close:
            return None
        return self.price / self.prev_close - 1


def _num(v: Any) -> Optional[float]:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if pd.notna(x) else None


def quotes_from_frame(df: pd.DataFrame, symbols: dict[str, str], today: date) -> dict[str, Quote]:
    """yf.download(group_by="ticker") 결과 → {시트 티커: Quote}. 데이터가 없는 종목은 빠진다.

    Args:
        symbols: {시트 티커: Yahoo 심볼}
    """
    out: dict[str, Quote] = {}
    if df is None or df.empty:
        return out
    if not isinstance(df.columns, pd.MultiIndex):  # 심볼 하나뿐일 때 대비
        df = pd.concat({next(iter(symbols.values())): df}, axis=1)
    have = set(df.columns.get_level_values(0))
    for ticker, sym in symbols.items():
        if sym not in have:
            continue
        sub = df[sym].dropna(subset=["Close"])
        if sub.empty:
            continue
        last = sub.iloc[-1]
        bar_date = pd.Timestamp(sub.index[-1]).date()
        stale = bar_date != today
        out[ticker] = Quote(
            price=float(last["Close"]),
            prev_close=_num(sub["Close"].iloc[-2]) if len(sub) >= 2 else None,
            day_high=None if stale else _num(last.get("High")),
            day_low=None if stale else _num(last.get("Low")),
            bar_date=bar_date,
            stale=stale,
            day_open=None if stale else _num(last.get("Open")),
        )
    return out


def fetch_quotes(tickers: list[str], today: date) -> dict[str, Quote]:
    """보유·관심 종목 + SPY 를 Yahoo 일봉 한 번에 받는다 (auto_adjust=False — 시트에 적은 실제 가격과 비교)."""
    symbols = {t: _yf_symbol(t) for t in dict.fromkeys([*tickers, "SPY"])}
    try:
        df = yf.download(list(dict.fromkeys(symbols.values())), period="5d", interval="1d", auto_adjust=False,
                         group_by="ticker", progress=False, threads=True, actions=True)
    except Exception as exc:
        print(f"[계좌감시] 시세 받기 실패: {exc}")
        return {}
    try:   # Yahoo 가 아직 반영 안 한 분할 — 분할 첫날 전일 종가가 분할 전이면 가짜 '−75% 급락' 알림 (2026-11-18)
        from data.validators import repair_unapplied_splits
        if isinstance(df.columns, pd.MultiIndex):
            df = repair_unapplied_splits(df)[0]
    except Exception as exc:  # noqa: BLE001
        print(f"[계좌감시] 분할 보정 건너뜀: {exc}")
    return quotes_from_frame(df, symbols, today)


@dataclass(frozen=True)
class RsiTriple:
    """한 종목의 일·주·월봉 RSI(14) — TradingView ta.rsi(close, 14) 기준 (분할만 반영)."""

    daily: Optional[float]
    weekly: Optional[float]
    monthly: Optional[float]


def _last_rsi(close: pd.Series, period: int = RSI_PERIOD) -> Optional[float]:
    if len(close) < period + 1:
        return None
    val = pine_rsi(close, period).iloc[-1]
    return round(float(val), 1) if pd.notna(val) else None


def rsi_from_close(close: pd.Series, quote: Optional[Quote] = None) -> RsiTriple:
    """분할만 반영한 일봉 종가 + 장중 시세 → 일·주·월봉 RSI(14) (진행 중인 오늘·이번 주·이번 달 봉 반영)."""
    s = close.dropna().astype("float64")
    if s.empty:
        return RsiTriple(None, None, None)
    idx = pd.DatetimeIndex(s.index)
    if idx.tz is not None:
        idx = idx.tz_localize(None)
    s = pd.Series(s.to_numpy(), index=idx.normalize(), name=s.name)
    s = s[~s.index.duplicated(keep="last")].sort_index()
    if quote is not None:
        bar_ts = pd.Timestamp(quote.bar_date)
        if bar_ts >= s.index[-1]:
            s.loc[bar_ts] = float(quote.price)
            s = s.sort_index()
    return RsiTriple(
        daily=_last_rsi(s),
        weekly=_last_rsi(to_bars(s, "W")),
        monthly=_last_rsi(to_bars(s, "M")),
    )


def rsi_from_frame(df: pd.DataFrame, symbols: dict[str, str],
                   quotes: Optional[dict[str, Quote]] = None) -> dict[str, RsiTriple]:
    """yf.download(group_by="ticker") 일봉 히스토리 → {시트 티커: RsiTriple}."""
    out: dict[str, RsiTriple] = {}
    if df is None or df.empty or not symbols:
        return out
    if not isinstance(df.columns, pd.MultiIndex):
        df = pd.concat({next(iter(symbols.values())): df}, axis=1)
    have = set(df.columns.get_level_values(0))
    quotes = quotes or {}
    for ticker, sym in symbols.items():
        if sym not in have:
            continue
        sub = df[sym]
        if "Close" not in sub.columns:
            continue
        out[ticker] = rsi_from_close(sub["Close"], quotes.get(ticker))
    return out


def fetch_rsi(tickers: list[str], quotes: Optional[dict[str, Quote]] = None) -> dict[str, RsiTriple]:
    """요약 대상 종목의 10년 일봉(auto_adjust=False)을 받아 일·주·월봉 RSI(14)를 계산한다. 실패해도 빈 dict."""
    symbols = {t: _yf_symbol(t) for t in dict.fromkeys(tickers)}
    if not symbols:
        return {}
    try:
        df = yf.download(list(dict.fromkeys(symbols.values())), period=RSI_HISTORY_PERIOD, interval="1d",
                         auto_adjust=False, group_by="ticker", progress=False, threads=True, actions=True)
    except Exception as exc:  # noqa: BLE001 — RSI 는 표시 전용이라 실패해도 알림·요약은 그대로
        print(f"[계좌감시] RSI 이력 받기 실패 (건너뜀): {exc}")
        return {}
    try:
        from data.validators import repair_unapplied_splits
        if isinstance(df.columns, pd.MultiIndex):
            df = repair_unapplied_splits(df)[0]
    except Exception as exc:  # noqa: BLE001
        print(f"[계좌감시] RSI 분할 보정 건너뜀: {exc}")
    return rsi_from_frame(df, symbols, quotes)


def split_basis_alerts(rows: list[dict[str, str]], quotes: dict[str, "Quote"],
                       splits: dict[str, list[tuple[str, float]]], today: date) -> list[dict[str, str]]:
    """시트 매수가가 분할 전 기준인 보유 종목 — 시세를 분할 전 가격으로 바꿔(quotes 를 그 자리에서) 손절 · 목표가 · 요약을 시트와
    같은 기준으로 만들고, '분할 — 시트를 고쳐 주세요' 알림 (portfolio_report.split_basis 와 같은 판정, 2026-11-18)."""
    out: list[dict[str, str]] = []
    for t in sorted({r.get("티커", "").upper() for r in rows}):
        q = quotes.get(t)
        if q is None or t not in splits:
            continue
        f, why = split_basis([r for r in rows if r.get("티커", "").upper() == t], q.price, splits[t], today)
        if f == 1.0:
            continue
        sc = lambda v: None if v is None else v * f  # noqa: E731
        quotes[t] = replace(q, price=q.price * f, prev_close=sc(q.prev_close), day_high=sc(q.day_high),
                            day_low=sc(q.day_low), day_open=sc(q.day_open))
        cad = any(is_cad(t, r.get("거래소", "")) for r in rows if r.get("티커", "").upper() == t)
        out.append({"kind": "split", "ticker": t, "key": f"split:{t}:{why}",
                    "text": f"{_ICON['split']} {t} {why} — 시트 매수가 · 수량 · 손절가가 분할 전 기준이에요. 알림 · 요약은 지금 가격 "
                            f"{_money(q.price, cad)} 를 분할 전 {_money(q.price * f, cad)} 로 바꿔 계산했어요. "
                            "증권사 기준으로 시트를 고쳐 주세요"})
    return out


# ---------------------------------------------------------------------------
# 포지션 · 알림 · 요약
# ---------------------------------------------------------------------------

def _money(x: float, cad: bool = False) -> str:
    cur = "C$" if cad else "$"
    return f"{cur}{x:,.2f}" if abs(x) >= 1 else f"{cur}{x:.4g}"


def _signed_money(x: float, cad: bool = False) -> str:
    cur = "C$" if cad else "$"
    return f"{'+' if x >= 0 else '-'}{cur}{abs(x):,.0f}"


def positions(rows: list[dict[str, str]]) -> dict[str, dict[str, Any]]:
    """보유 줄 → 티커별 묶음 {qty, buy(수량 가중 평균), cad, stops, targets, rows}. 시트 순서 유지."""
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        t = r.get("티커", "").upper()
        p = out.setdefault(t, {"qty": 0.0, "cost": 0.0, "buys": [], "cad": False,
                               "stops": set(), "targets": set(), "rows": []})
        p["rows"].append(r)
        p["cad"] = p["cad"] or is_cad(t, r.get("거래소", ""))
        qty, buy = _to_float(r.get("수량")), _to_float(r.get("매수가"))
        if buy:
            p["buys"].append(buy)
            if qty:
                p["qty"] += qty
                p["cost"] += qty * buy
        stop, target = _to_float(r.get("손절가")), _to_float(r.get("목표가"))
        if stop and stop > 0:
            p["stops"].add(stop)
        if target and target > 0:
            p["targets"].add(target)
    for p in out.values():
        p["buy"] = p["cost"] / p["qty"] if p["qty"] else (sum(p["buys"]) / len(p["buys"]) if p["buys"] else None)
    return out


def _pct(x: Optional[float]) -> str:
    return "—" if x is None else f"{x:+.1%}"


def _context(q: Quote, buy: Optional[float], cad: bool) -> str:
    """'현재 $812.40 · 오늘 +1.2% · 매수 대비 +6.5%' — 모든 알림·요약 줄에 붙는 꼬리."""
    parts = [f"현재 {_money(q.price, cad)}", "오늘 거래 없음" if q.stale else f"오늘 {_pct(q.day_pct)}"]
    if buy:
        parts.append(f"매수 대비 {q.price / buy - 1:+.1%}")
    return " · ".join(parts)


def build_watch_alerts(rows: list[dict[str, str]], watch: list[dict[str, str]],
                       quotes: dict[str, Quote]) -> list[dict[str, str]]:
    """보유·관심 종목 알림. 같은 티커·같은 수준은 한 번만. key 에 수준이 들어가 손절가를 바꾸면 새 알림이 된다."""
    alerts: list[dict[str, str]] = []

    def add(kind: str, ticker: str, key: str, text: str) -> None:
        alerts.append({"kind": kind, "ticker": ticker, "key": key, "text": f"{_ICON[kind]} {text}"})

    for t, p in positions(rows).items():
        q = quotes.get(t)
        if q is None:
            continue
        cad, ctx = p["cad"], _context(q, p["buy"], p["cad"])
        for stop in sorted(p["stops"], reverse=True):
            if q.price <= stop:
                add("stop", t, f"stop:{t}:{stop:g}", f"{t} 손절가 {_money(stop, cad)} 아래로 내려왔어요 — {ctx}")
            elif q.day_low is not None and q.day_low <= stop:
                add("stop", t, f"stop:{t}:{stop:g}",
                    f"{t} 장중 저가 {_money(q.day_low, cad)} — 손절가 {_money(stop, cad)} 아래까지 내려갔다 올라왔어요 — {ctx}")
            elif q.price <= stop * (1 + STOP_NEAR_PCT):
                add("near", t, f"near:{t}:{stop:g}",
                    f"{t} 손절가 {_money(stop, cad)} 까지 {q.price / stop - 1:.1%} 남았어요 — {ctx}")
        for target in sorted(p["targets"]):
            if q.price >= target or (q.day_high is not None and q.day_high >= target):
                how = "" if q.price >= target else f" (장중 고가 {_money(q.day_high, cad)})"
                add("target", t, f"target:{t}:{target:g}",
                    f"{t} 목표가 {_money(target, cad)} 도달{how} — {ctx}. 일부 익절하거나 손절가를 올릴 때예요")
        pct = q.day_pct
        if pct is not None and pct >= MOVE_ALERT_PCT:
            add("up", t, f"up:{t}", f"{t} 오늘 {pct:+.1%} 급등 — {ctx}")
        elif pct is not None and pct <= -MOVE_ALERT_PCT:
            add("down", t, f"down:{t}", f"{t} 오늘 {pct:+.1%} 급락 — {ctx}")

    seen: set[str] = set()
    for w in watch:
        t, target = w.get("티커", "").upper(), _to_float(w.get("목표가"))
        q = quotes.get(t)
        if q is None or not target:
            continue
        above = str(w.get("조건", "")).strip() in ("이상", "above", ">=")  # update_watchlist 와 같은 판정
        hit = (q.price >= target or (q.day_high or 0) >= target) if above else \
              (q.price <= target or (q.day_low is not None and q.day_low <= target))
        cond = "이상" if above else "이하"
        key = f"watch:{t}:{target:g}:{cond}"
        if hit and key not in seen:
            seen.add(key)
            cad = is_cad(t)
            now_hit = q.price >= target if above else q.price <= target
            how = "" if now_hit else \
                f" (장중 {'고가' if above else '저가'} {_money(q.day_high if above else q.day_low, cad)})"
            memo = f" · 메모: {w['메모']}" if w.get("메모") else ""
            add("watch", t, key, f"관심종목 {t} 목표가 {_money(target, cad)} {cond} 도달{how} — "
                                 f"{_context(q, None, cad)}{memo}")
    return alerts


def earnings_alerts(rows: list[dict[str, str]], quotes: dict[str, Quote], today: date) -> list[dict[str, str]]:
    """보유 종목 실적 — 결정 마감(반응일 전 거래일) 2거래일 전(d2)·당일(d0)에만. 키에 실적일·단계가 있어 날마다 한 번."""
    pos = positions(rows)
    account = sum(p["qty"] * quotes[t].price for t, p in pos.items() if t in quotes and p["qty"]) or None
    out: list[dict[str, str]] = []
    for t, p in pos.items():
        rec = next((r for r in p["rows"] if str(r.get("실적일", "")).strip()), None)
        if rec is None:
            continue
        earn = str(rec["실적일"]).strip().lstrip("'")[:10]
        st = stats_from_sheet(rec)
        stage = alert_stage(today, earn, (st or {}).get("timing"))
        if stage is None:
            continue
        q = quotes.get(t)
        decision = next((d for d in (decision_of(r.get("실적대응"), earn) for r in p["rows"]) if d), None)
        text = alert_text(t, earn, st, shares=p["qty"] or None, price=q.price if q else None, account=account,
                          decision=decision, today=today)
        out.append({"kind": "earn", "ticker": t, "key": f"earn:{t}:{earn}:{stage}",
                    "text": f"{_ICON['earn']} {text}" + ("" if decision else f" — {ACCOUNT_URL}")})
    return out


def sec_alerts(filings: list[Filing], rows: list[dict[str, str]], quotes: dict[str, Quote]) -> list[dict[str, Any]]:
    """새 SEC 공시 → 알림. 키는 접수번호라 날짜가 바뀌어도 한 번만 (state.sec_sent). 실적(2.02)이면 오늘 갭을 붙인다."""
    held = positions(rows)
    out: list[dict[str, Any]] = []
    for f in filings:
        p = held.get(f.ticker)
        q = quotes.get(f.ticker)
        cad = p["cad"] if p else is_cad(f.ticker)
        what = f"{f.form} {', '.join(f.items)}" if f.items else f.form
        parts = [f"{SEC_ICON[f.severity]} {f.ticker} {f.label} ({what}) {f.filed:%-m/%-d} 접수"]
        if q is not None:
            gap = f" — 오늘 갭 {q.gap:+.1%} (시가 vs 전날 종가) ·" if f.is_earnings and q.gap is not None else " —"
            parts.append(f"{gap} {_context(q, p['buy'] if p else None, cad)}")
        parts.append(f" · {f.url}")
        out.append({"kind": "sec", "ticker": f.ticker, "key": f.key, "acc": f.acc, "sev": f.severity,
                    "text": "".join(parts)})
    return out


def attach_news(new: list[dict[str, Any]], rows: list[dict[str, str]],
                fetch: Optional[Callable[..., list[Headline]]] = None) -> None:
    """새 알림에 그 종목 헤드라인을 붙인다 (a["news"]). 관심종목 도달 알림은 제외, 종목당 한 번만 찾고 NEWS_MAX_TICKERS 까지."""
    fetch = fetch or headlines  # 부를 때 찾는다 — 시험에서 바꿔 끼울 수 있게
    held = positions(rows)
    names = {r.get("티커", "").upper(): r.get("회사명", "") for r in rows}
    found: dict[str, list[Headline]] = {}
    for a in new:
        if a["kind"] == "watch":
            continue
        t = a["ticker"]
        if t not in found:
            found[t] = [] if len(found) >= NEWS_MAX_TICKERS else fetch(
                names.get(t) or None, t, held[t]["cad"] if t in held else is_cad(t), NEWS_PER_TICKER)
        a["news"] = found[t]


def _alert_lines(a: dict[str, Any]) -> str:
    """푸시 본문 — 알림 한 줄 아래에 '↳ 제목 — 매체 · 3시간 전' (링크는 메일에만, 구글 뉴스 주소가 길어서)."""
    lines = [a["text"]]
    for h in a.get("news") or []:
        age = h.age_text()
        lines.append(f"  ↳ {h.title} — {h.source}{' · ' + age if age else ''}")
    return "\n".join(lines)


def _ticker_label(ticker: str, pinned_names: dict[str, str]) -> str:
    name = pinned_names.get(ticker)
    return f"{ticker} ({name})" if name else ticker


def _rsi_line(r: Optional[RsiTriple]) -> Optional[str]:
    if r is None or (r.daily is None and r.weekly is None and r.monthly is None):
        return None
    fmt = lambda v: "—" if v is None else f"{v:.1f}"  # noqa: E731
    return f"  RSI 일 {fmt(r.daily)} · 주 {fmt(r.weekly)} · 월 {fmt(r.monthly)}"


def _ordered_summary_tickers(pos: dict[str, dict[str, Any]],
                             pinned: tuple[tuple[str, str], ...]) -> tuple[list[str], list[str]]:
    """(고정 종목 중 비보유, 보유 종목[고정 종목 우선]) — 항상 고정 종목(NBM.V)이 맨 위에 오도록."""
    pinned_only = [t for t, _ in pinned if t not in pos]
    pinned_held = [t for t, _ in pinned if t in pos]
    pinned_held_set = set(pinned_held)
    other_held = [t for t in pos if t not in pinned_held_set]
    return pinned_only, pinned_held + other_held


def build_summary(rows: list[dict[str, str]], quotes: dict[str, Quote], now: datetime,
                  rsi: Optional[dict[str, RsiTriple]] = None,
                  pinned: tuple[tuple[str, str], ...] = PINNED_TICKERS) -> tuple[str, str]:
    """(제목, 본문) — 고정 종목(NBM.V) 맨 위 + 종목별 현재가·등락·RSI(일/주/월) + 오늘·평가 손익 (USD · C$ 따로)."""
    spy = quotes.get("SPY")
    spy_txt = f" · SPY {spy.day_pct:+.2%}" if spy and spy.day_pct is not None else ""
    title = f"내계좌 {now:%H:%M}{spy_txt}"
    lines: list[str] = []
    day = {False: 0.0, True: 0.0}
    unreal = {False: 0.0, True: 0.0}
    has = {False: False, True: False}
    today = now.date()
    pos = positions(rows)
    rsi_map = rsi or {}
    pinned_names = dict(pinned)
    pinned_only, held_order = _ordered_summary_tickers(pos, pinned)

    def append_stock(ticker: str, buy: Optional[float], cad: bool) -> None:
        label = _ticker_label(ticker, pinned_names)
        q = quotes.get(ticker)
        if q is None:
            lines.append(f"{label} 시세 없음")
            return
        lines.append(f"{label} {_context(q, buy, cad).removeprefix('현재 ')}")
        rl = _rsi_line(rsi_map.get(ticker))
        if rl:
            lines.append(rl)

    for t in pinned_only:
        append_stock(t, None, is_cad(t))
    if pinned_only and held_order:
        lines.append("")
    for t in held_order:
        p = pos[t]
        append_stock(t, p["buy"], p["cad"])
        q = quotes.get(t)
        if q is None:
            continue
        for r in p["rows"]:
            qty, buy = _to_float(r.get("수량")), _to_float(r.get("매수가"))
            if not qty:
                continue
            has[p["cad"]] = True
            if buy:
                unreal[p["cad"]] += qty * (q.price - buy)
            base = buy if (buy and _norm_date(r.get("매수일")) == today) else (None if q.stale else q.prev_close)
            if base:
                day[p["cad"]] += qty * (q.price - base)
    for cad in (False, True):
        if has[cad]:
            lines.append(f"오늘 {_signed_money(day[cad], cad)} · 평가 손익 {_signed_money(unreal[cad], cad)}"
                         f" ({'CAD' if cad else 'USD'})")
    return title, "\n".join(lines)


# ---------------------------------------------------------------------------
# 상태 (같은 알림 하루 한 번)
# ---------------------------------------------------------------------------

def load_state(path: Optional[Path], today: date) -> dict[str, Any]:
    """{"date", "sent": [key…], "last_run": 마지막 체크 시각 ISO | None, "sec_sent": [접수번호…]}.

    날짜가 바뀌었거나 파일이 없으면 sent·last_run 은 빈 상태. sec_sent(이미 알린 공시)는 날짜를 넘어 유지한다 —
    어제 낸 공시를 오늘 아침에 또 알리지 않게.
    """
    state = read_json(path, {}) if path else {}
    sec_sent = list(state.get("sec_sent", []))
    if state.get("date") != today.isoformat():
        return {"date": today.isoformat(), "sent": [], "last_run": None, "sec_sent": sec_sent}
    return {"date": state["date"], "sent": list(state.get("sent", [])), "last_run": state.get("last_run"),
            "sec_sent": sec_sent}


def save_state(path: Path, state: dict[str, Any]) -> None:
    atomic_json_write(path, state)


# ---------------------------------------------------------------------------
# 보내기
# ---------------------------------------------------------------------------

def send_ntfy(topic: str, title: str, body: str, priority: int = 3, tags: Optional[list[str]] = None) -> bool:
    """ntfy.sh 로 폰 푸시 (JSON publish — 한글 제목을 헤더에 넣지 않으려고)."""
    try:
        resp = requests.post(NTFY_URL, json={"topic": topic, "title": title, "message": body,
                                             "priority": priority, "tags": tags or [], "click": ACCOUNT_URL},
                             timeout=15)
        resp.raise_for_status()
        return True
    except Exception as exc:
        print(f"[계좌감시] ❌ ntfy 실패: {exc}")
        return False


def _rsi_html(r: Optional[RsiTriple]) -> str:
    """일/주/월 RSI(14) HTML 셀 — 70 이상 빨강, 30 이하 초록."""
    if r is None or (r.daily is None and r.weekly is None and r.monthly is None):
        return "—"

    def part(v: Optional[float]) -> str:
        if v is None:
            return "—"
        if v >= 70:
            return f"<span style='color:#c0392b;font-weight:600'>{v:.1f}</span>"
        if v <= 30:
            return f"<span style='color:#1e8449;font-weight:600'>{v:.1f}</span>"
        return f"{v:.1f}"

    return f"{part(r.daily)} / {part(r.weekly)} / {part(r.monthly)}"


def _email_html(alerts: list[dict[str, str]], rows: list[dict[str, str]], quotes: dict[str, Quote],
                rsi: Optional[dict[str, RsiTriple]] = None,
                pinned: tuple[tuple[str, str], ...] = PINNED_TICKERS) -> str:
    def li(a: dict[str, Any]) -> str:
        news = "".join(
            f"<br><span style='color:#6b7280'>↳</span> <a href='{html.escape(h.url, quote=True)}'>{html.escape(h.title)}</a>"
            f" <span style='color:#6b7280'>— {html.escape(h.source)}"
            f"{' · ' + h.age_text() if h.age_text() else ''}</span>" for h in a.get("news") or [])
        return f"<li style='margin:4px 0'>{a['text']}{news}</li>"

    items = "".join(li(a) for a in alerts)
    cols = ("티커", "현재가", "오늘", "매수 대비", "손절까지", "목표까지", "RSI (일/주/월)")
    th = "".join(
        f"<th style='padding:4px 8px;text-align:{'left' if i == 0 else 'right'};border-bottom:1px solid #d1d5db'>{h}</th>"
        for i, h in enumerate(cols)
    )
    pos = positions(rows)
    rsi_map = rsi or {}
    pinned_names = dict(pinned)
    pinned_only, held_order = _ordered_summary_tickers(pos, pinned)

    def row_tr(cells: list[str], style: str = "") -> str:
        tds = "".join(
            f"<td style='padding:4px 8px;text-align:{'left' if i == 0 else 'right'};white-space:nowrap'>{c}</td>"
            for i, c in enumerate(cells)
        )
        return f"<tr{f' style={style!r}' if style else ''}>{tds}</tr>"

    body = ""
    for idx, t in enumerate(pinned_only):
        q = quotes.get(t)
        if q is None:
            continue
        sep = ";border-bottom:2px solid #e5e7eb" if idx == len(pinned_only) - 1 and held_order else ""
        cells = [
            f"<b>{html.escape(_ticker_label(t, pinned_names))}</b>",
            _money(q.price, is_cad(t)),
            "거래 없음" if q.stale else _pct(q.day_pct),
            "—", "—", "—",
            _rsi_html(rsi_map.get(t)),
        ]
        body += row_tr(cells, f"background:#f8fafc{sep}")
    for t in held_order:
        p = pos[t]
        q = quotes.get(t)
        if q is None:
            continue
        stop = max(p["stops"]) if p["stops"] else None
        target = min(p["targets"]) if p["targets"] else None
        label = html.escape(_ticker_label(t, pinned_names))
        cells = [
            f"<b>{label}</b>" if t in pinned_names else label,
            _money(q.price, p["cad"]),
            "거래 없음" if q.stale else _pct(q.day_pct),
            _pct(q.price / p["buy"] - 1) if p["buy"] else "—",
            _pct(q.price / stop - 1) if stop else "—",
            _pct(target / q.price - 1) if target else "—",
            _rsi_html(rsi_map.get(t)),
        ]
        body += row_tr(cells)
    return (f"<div style='font-family:-apple-system,Segoe UI,sans-serif;font-size:14px'>"
            f"<div style='background:#fef3c7;border:1px solid #f59e0b;border-radius:8px;padding:12px 16px'>"
            f"<b>장중 알림</b><ul style='margin:8px 0 0;padding-left:18px'>{items}</ul></div>"
            f"<table style='border-collapse:collapse;margin-top:16px'><tr>{th}</tr>{body}</table>"
            f"<p style='color:#6b7280;font-size:12px'>30분마다 Yahoo 시세로 확인 · 같은 알림은 하루 한 번 · "
            f"<a href='{ACCOUNT_URL}'>웹 내계좌</a></p></div>")


def send_alert_email(alerts: list[dict[str, str]], rows: list[dict[str, str]], quotes: dict[str, Quote],
                     now: datetime, rsi: Optional[dict[str, RsiTriple]] = None) -> bool:
    """새 알림이 있을 때만 부른다 — 알림 목록 + 보유 표 (맨 위 NBM.V · RSI 일/주/월 포함)."""
    if not EMAIL_PASSWORD:
        print("[계좌감시] EMAIL_PASSWORD 미설정 — 메일 건너뜀")
        return False
    try:
        msg = MIMEMultipart()
        msg["From"] = EMAIL_SENDER
        msg["To"] = MY_ACCOUNT_EMAIL
        msg["Subject"] = f"⚠️ 장중 알림 {len(alerts)}건 · 내계좌 [{now:%H:%M} {now.tzname()}]"
        msg.attach(MIMEText(_email_html(alerts, rows, quotes, rsi=rsi), "html", "utf-8"))
        with smtplib.SMTP(SMTP_SERVER, SMTP_PORT) as server:
            server.starttls()
            server.login(EMAIL_SENDER, EMAIL_PASSWORD)
            server.send_message(msg)
        print(f"[계좌감시] ✅ 메일 발송 → {MY_ACCOUNT_EMAIL}")
        return True
    except Exception as exc:
        print(f"[계좌감시] ❌ 메일 실패: {exc}")
        return False


# ---------------------------------------------------------------------------
# 실행
# ---------------------------------------------------------------------------

def run(state_path: Optional[Path] = None, force: bool = False, dry_run: bool = False,
        tickers_override: Optional[list[str]] = None, now: Optional[datetime] = None, backup: bool = False) -> int:
    """한 번 체크. 반환값은 종료 코드 (시트를 못 읽으면 1, 나머지는 0).

    backup=True (GitHub 예약 실행) 이면 BACKUP_GAP 안에 체크한 적이 있을 때 조용히 끝낸다 — 늦게 도착한 예약 실행이
    Mac 신호기 실행과 겹쳐 요약을 한 번 더 보내지 않게.
    """
    now = now or market_now()
    if not force and not in_market_window(now):
        print(f"[계좌감시] 장 시간 밖 ({now:%a %H:%M %Z}) — 건너뜀")
        return 0
    today = now.date()
    state = load_state(state_path, today)
    if backup and state["last_run"] and now - datetime.fromisoformat(state["last_run"]) < BACKUP_GAP:
        print(f"[계좌감시] 예비 실행 — {state['last_run'][11:16]} 에 이미 체크함 (Mac 신호기 정상) — 건너뜀")
        return 0

    if tickers_override:
        rows, watch = [{"티커": t.strip().upper()} for t in tickers_override if t.strip()], []
    else:
        sheet = _open_sheet()
        if sheet is None:
            print("[계좌감시] ❌ 시트를 열지 못함")
            return 1
        try:
            rows, watch = read_open_rows(sheet), read_watchlist(sheet)
        except Exception as exc:
            print(f"[계좌감시] ❌ 시트 읽기 실패: {exc}")
            return 1
    pinned_tickers = [t for t, _ in PINNED_TICKERS]
    summary_tickers = list(dict.fromkeys(pinned_tickers + [r["티커"] for r in rows]))
    tickers = list(dict.fromkeys(summary_tickers + [w["티커"] for w in watch]))
    print(f"[계좌감시] 보유 {len({r['티커'] for r in rows})} · 관심 {len(watch)} · 고정 {len(pinned_tickers)}: {tickers}")
    if not tickers:
        return 0

    quotes = fetch_quotes(tickers, today)
    spy = quotes.get("SPY")
    if not force and (spy is None or spy.stale):
        print("[계좌감시] SPY 오늘 봉 없음 (휴장 또는 시세 실패) — 건너뜀")
        return 0
    missing = [t for t in tickers if t not in quotes]
    if missing:
        print(f"[계좌감시] 시세 없음: {missing}")

    # 분할 전 기준(split_basis_alerts)으로 시세를 스케일하기 전에 원 Yahoo 기준 가격으로 일·주·월 RSI 계산
    rsi = fetch_rsi(summary_tickers, quotes)

    try:   # 보유 종목 분할 — 시트가 분할 전 기준이면 시세를 같은 기준으로 (못 받으면 그대로)
        from paper_trading.portfolio import fetch_splits
        split_alerts = split_basis_alerts(rows, quotes, fetch_splits(sorted({r["티커"] for r in rows})), today)
    except Exception as exc:  # noqa: BLE001
        print(f"[계좌감시] 분할 확인 실패 (건너뜀): {exc}")
        split_alerts = []
    alerts = split_alerts + build_watch_alerts(rows, watch, quotes)
    alerts += earnings_alerts(rows, quotes, today)
    sec_sent = set(state["sec_sent"])
    alerts += sec_alerts(fetch_new_filings(tickers, today, sec_sent), rows, quotes)  # 새 공시는 이미 안 알린 것만 온다
    sent = set(state["sent"])
    new = [a for a in alerts if a["kind"] == "sec" or a["key"] not in sent]
    try:
        attach_news(new, rows)
    except Exception as exc:  # noqa: BLE001 — 헤드라인은 덤이라 실패해도 알림은 그대로
        print(f"[계좌감시] 헤드라인 붙이기 실패: {type(exc).__name__}: {exc}")
    title, summary = build_summary(rows, quotes, now, rsi=rsi)
    print(f"[계좌감시] 알림 {len(alerts)}건 (새 알림 {len(new)}건)")
    for a in alerts:
        print(f"  {'NEW ' if a in new else 'sent'} {_alert_lines(a)}")
    print(f"--- {title}\n{summary}")
    if dry_run:
        print("[계좌감시] --dry-run — 보내지 않음")
        return 0

    topic = os.getenv("NTFY_TOPIC", "").strip()
    pushed = False
    if topic:
        if new:
            quiet = all(a.get("sev") == "yellow" for a in new)  # 임원 변동 공시뿐이면 소리 없이(3)
            pushed = send_ntfy(topic, f"⚠️ 알림 {len(new)}건 · {title}",
                               "\n".join(_alert_lines(a) for a in new) + "\n\n" + summary,
                               priority=3 if quiet else 4, tags=["warning"])
        else:
            pushed = send_ntfy(topic, title, summary, priority=2)
        print(f"[계좌감시] ntfy {'✅' if pushed else '❌'}")
    else:
        print("[계좌감시] NTFY_TOPIC 미설정 — 푸시 건너뜀")
    mailed = send_alert_email(new, rows, quotes, now, rsi=rsi) if new else False

    if new and (pushed or mailed):
        state["sent"] = sorted(sent | {a["key"] for a in new if a["kind"] != "sec"})
        state["sec_sent"] = [*state["sec_sent"], *(a["acc"] for a in new if a["kind"] == "sec")][-SEC_SENT_KEEP:]
    state["last_run"] = now.isoformat(timespec="seconds")
    if state_path:
        save_state(state_path, state)
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="내계좌 장중 30분 체크 (ntfy 요약 + 새 알림 메일)")
    ap.add_argument("--state", type=Path, default=None, help="같은 알림 하루 한 번용 state.json (없으면 기억하지 않음)")
    ap.add_argument("--force", action="store_true", help="장 시간·휴장 확인을 건너뛴다 (수동 실행·테스트)")
    ap.add_argument("--dry-run", action="store_true", help="보내지 않고 상태도 쓰지 않는다 — 출력만")
    ap.add_argument("--tickers", default="", help="시트 대신 이 티커들 (쉼표) — 시세·요약 확인용")
    ap.add_argument("--backup", action="store_true", help="GitHub 예약(예비) 실행 — 45분 안에 체크했으면 건너뜀")
    args = ap.parse_args(argv)
    return run(args.state, force=args.force, dry_run=args.dry_run, backup=args.backup,
               tickers_override=[t for t in args.tickers.split(",") if t.strip()] or None)


if __name__ == "__main__":
    sys.exit(main())
