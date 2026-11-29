"""PT-스윙: 2달 스윙 페이퍼 계좌 — 연구 SW1 '느린 PT-1' 을 앞으로 실제 기록으로 확인한다 (2026-11-29 시작).

연구 (TRIAL_LOG swing_1to2m_v1 · swing_stop_v1, 2026-11-28, docs/quant_improvement/tier3/SWING_1TO2M.md · SWING_STOP.md):
  2016-01 ~ 2025-09 Sharpe 0.91 · 연 +20.0% · MDD −39.5% (같은 기간 SPY 0.86 · +15.0%, PT-1 0.51 · +8.5%).
  판정은 '운과 구분 안 됨' — 이득이 큰 거래 5건(NVDA ×2 · FCX · CMG · CRM)에서 나왔다. −20% 손절은 도움이 안 됐다.
  그래서 실제 돈 없이 같은 규칙을 앞으로 돌려 본다 (뒤에서 고친 규칙이 아닌 기록).

규칙 (시험과 같게):
  후보   그날 밤 S&P 500 스냅샷의 PT-1 후보 — PT-1 하드 필터 · 어닝 회피 · CCS 문턱(약세장 0.45 · 그 외 0.40)을 통과한
         종목을 CCS 높은 순으로. S&P 500 구성종목만 (스냅샷에 섞인 고정 종목 ASML 등은 뺀다). 보유 · 섹터 한도는 보지 않는다.
  매수   빈 칸이 있으면 하루 1종목, 다음 날 시가. 배정 = 남은 현금 ÷ 빈 칸, 정수 주식 (1주 값이 배정액보다 큰 후보는 건너뛴다)
  매도   산 날부터 42거래일 뒤 시가 (만기). 손절 · 목표가 · 갭 취소 없음. 만기 날 다시 1등 후보면 팔고 다시 산다 (시험과 같게)
  회계   $5,000 · 5칸 · 편도 0.1% · 분할 반영 · 배당은 배당락일에 현금으로 · 가격이 5일 연속 끊기면 마지막 종가에 판다
시험과 다른 점: 시험은 소수 주식이었다 (정수 주식은 사용자 요청 — "소수점은 거래가 안 되잖아", 2026-10-12).
메일은 PT-1 메일 안의 한 섹션, 시트는 페이퍼스윙_* 탭, 사이트는 dashboard.json 의 swing.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Mapping, Sequence

LABEL = "PT-스윙"
PARAMS: dict[str, Any] = {
    "version": "pt-swing-v1",
    "data_dir": "data/paper_trading/pt_swing",
    "initial_capital": 5000.0,
    "max_positions": 5,
    "max_daily_buys": 1,
    "max_same_sector": 5,           # 섹터 한도 없음 (시험과 같게)
    "cost_per_side": 0.001,
    "max_gap_up": 1.0,              # 갭 상승으로 매수 취소하지 않는다 (시가 2배 넘게 뛴 경우만)
    "min_alloc_ratio": 0.0,         # 배정액이 작아도 산다 (1주도 못 사면 엔진이 취소)
    "hold_bars": 42,                # 매수 후 42거래일 뒤 시가에 판다
    "universe": "sp500",            # S&P 500 스냅샷만 읽는다
    "sizing": "cash_per_empty_slot",
    "whole_shares": True,
    "corporate_actions": True,
    "max_missing_bars": 5,
    "save_last_run": True,
}
WORKSHEETS = {"log": "페이퍼스윙_거래로그", "positions": "페이퍼스윙_포지션현황", "summary": "페이퍼스윙_성과요약"}
RULES_TEXT = ("S&P 500 안 PT-1 후보를 CCS 순으로 하루 1종목 · 5칸 · 산 날부터 42거래일 뒤 시가 매도 · 손절/목표가 없음 · "
              "정수 주식 · 편도 0.1% · 배당 포함")


# ── 전략 함수 (account_engine 이 부른다) ─────────────────────


def prefilter_tickers(rows: list[Mapping[str, Any]], ctx: dict[str, Any], params: dict[str, Any]) -> list[str]:
    """후보 고르는 데 일봉이 필요 없다 (스냅샷 종가를 쓴다). 보유 · 예약 종목 일봉은 엔진이 받는다."""
    return []


def _min_ccs(regime: str) -> float:
    """PT-1 과 같은 CCS 문턱 (candidate_selector.select_top_candidates 와 같은 규칙)."""
    from screener import config as cfg

    if cfg.CCS_VERSION == "v2":
        return float(cfg.CCS_V2_MIN)
    return float(cfg.CANDIDATE_CCS_MIN_BEAR if regime == "bear" else cfg.CANDIDATE_CCS_MIN_NORMAL)


def rank_pool(all_scores: Mapping[str, Mapping[str, Any]], regime: str, members: set[str],
              exclude: set[str], budget: float | None, params: Mapping[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """PT-1 점수표(보유 없음으로 매긴 all_scores) → 살 순서 (CCS 높은 순) + 걸러진 수.

    all_scores: select_top_candidates(df, [], k=1) 의 debug['all_scores'] — 하드 필터를 통과한 종목의 CCS (높은 순).
    budget: 내일 시가에 새 종목 하나에 쓸 돈 추정 — 정수 주식 계좌는 1주 값(종가 + 비용)이 이보다 크면 건너뛴다.
    """
    min_ccs = _min_ccs(regime)
    cost = float(params["cost_per_side"])
    out: list[dict[str, Any]] = []
    passed = outside = held = pricey = 0
    for ticker, s in all_scores.items():
        t = str(ticker)
        ccs = float(s.get("ccs") or 0.0)
        if ccs < min_ccs:
            continue
        passed += 1
        if t not in members:
            outside += 1
            continue
        if t in exclude:
            held += 1
            continue
        close = float(s.get("current_price") or 0.0)
        if not (close > 0 and math.isfinite(close)):
            continue
        if params.get("whole_shares") and budget is not None and close * (1 + cost) > budget:
            pricey += 1
            continue
        out.append({
            "ticker": t, "score": round(ccs, 4), "strategy": str(s.get("strategy", "")), "setup": "swing",
            "sector": str(s.get("sector", "")), "star": str(s.get("star", "")), "close": close, "atr": 0.0,
            "meta": {},
        })
    out.sort(key=lambda c: -c["score"])
    debug = {"regime": regime, "min_ccs": min_ccs, "pool": len(out), "ccs_passed": passed, "outside_sp500": outside,
             "held_or_ordered": held, "too_pricey": pricey,
             "budget": round(budget, 2) if budget is not None else None}
    return out, debug


def select_candidates(
    rows: list[Mapping[str, Any]],
    ctx: dict[str, Any],
    params: dict[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """그날 PT-1 후보 중 S&P 500 구성종목을 CCS 순으로 (연구 SW1 과 같은 목록)."""
    import pandas as pd

    from data.sp500_tickers import SP500_TICKERS
    from paper_trading.candidate_selector import select_top_candidates

    df = pd.DataFrame(list(rows))
    if df.empty or "티커" not in df.columns:
        return [], {"skip": "스냅샷 없음"}
    _picks, dbg = select_top_candidates(df, [], k=1)
    # 만기로 내일 시가에 파는 종목은 다시 살 수 있다 — 엔진이 매도를 먼저 체결한다 (시험도 같은 날 팔고 다시 샀다)
    exclude = set(ctx.get("exclude") or set()) - set(ctx.get("selling") or set())
    members = {str(t).strip().upper() for t in SP500_TICKERS}
    out, debug = rank_pool(dbg.get("all_scores") or {}, str(dbg.get("regime", "neutral")), members, exclude,
                           ctx.get("budget"), params)
    if dbg.get("rejection_reason"):
        debug["pt1_reason"] = dbg["rejection_reason"]
    return out, debug


def init_position(pos: dict[str, Any], order: dict[str, Any], params: dict[str, Any]) -> None:
    """손절 · 목표가 없음. 만기 예정일(시가에 파는 날)을 적어 둔다."""
    pos["stop_price"] = None
    pos["target_price"] = None
    pos["hold_bars"] = int(params["hold_bars"])
    pos["planned_exit"] = planned_exit_date(str(pos["entry_date"]), int(params["hold_bars"]))


def on_bar_close(pos: dict[str, Any], ind: dict[str, float], bar_date: str, params: dict[str, Any]) -> str | None:
    """산 날부터 hold_bars 거래일 뒤 시가에 판다 → 그 전날(bars_held = hold_bars − 1) 장 마감 후 매도 예약."""
    return "만기" if int(pos.get("bars_held", 0)) >= int(params["hold_bars"]) - 1 else None


# ── 날짜 ───────────────────────────────────────────────────


def planned_exit_date(entry_date: str, hold_bars: int) -> str:
    """매수일 + hold_bars 거래일 (NYSE 휴장일 2026~2028 반영, 그 뒤는 주말만) — 그날 시가에 판다. 표시용 예정일."""
    import numpy as np

    from data.event_calendar import nyse_closed

    holidays = sorted(np.datetime64(d) for d in nyse_closed())
    day = np.busday_offset(np.datetime64(entry_date), hold_bars, roll="forward", holidays=holidays)
    return str(day)


def bars_left(pos: Mapping[str, Any], hold_bars: int) -> int:
    """만기(시가 매도)까지 남은 거래일 — 매수일 장 마감 뒤 42, 만기 전날 장 마감 뒤 1 (그 밤에 매도 예약)."""
    return max(0, int(hold_bars) - int(pos.get("bars_held", 0)))


# ── 메일 · 사이트 공용 요약 ──────────────────────────────────


def spy_prices(period: str = "2y") -> tuple[Any, Any]:
    """SPY 시가 · 종가 (배당 조정, data.fetch 캐시) — 같은 날 SPY 를 샀으면 비교용. 실패하면 빈 Series 둘."""
    import pandas as pd

    try:
        from data.fetch import fetch_ohlcv

        raw = fetch_ohlcv(["SPY"], period=period)
        frame = raw["SPY"] if isinstance(raw.columns, pd.MultiIndex) else raw
        idx = pd.to_datetime(frame.index)
        idx = idx.tz_localize(None) if getattr(idx, "tz", None) is not None else idx
        return (pd.Series(frame["Open"].to_numpy(float), index=idx).dropna(),
                pd.Series(frame["Close"].to_numpy(float), index=idx).dropna())
    except Exception as exc:  # noqa: BLE001 — 표시용
        print(f"[{LABEL}] SPY 가격 실패 (SPY 비교 생략): {exc}")
        return pd.Series(dtype=float), pd.Series(dtype=float)


def _spy_between(spy_open: Any, spy_close: Any, start: str, end: str | None = None) -> float | None:
    """start 날 시가 → end 날 시가(없으면 마지막 종가) SPY 수익률 — 스윙은 시가에 사고판다."""
    import pandas as pd

    if spy_open is None or spy_open.empty:
        return None
    a = spy_open[spy_open.index >= pd.Timestamp(start)]
    if a.empty:
        return None
    if end:
        b = spy_open[spy_open.index >= pd.Timestamp(end)]
        if b.empty:
            return None
        return float(b.iloc[0] / a.iloc[0] - 1)
    if spy_close is None or spy_close.empty:
        return None
    return float(spy_close.iloc[-1] / a.iloc[0] - 1)


def _mdd(values: Sequence[float]) -> float | None:
    peak, worst = -math.inf, 0.0
    for v in values:
        if v is None or not math.isfinite(v):
            continue
        peak = max(peak, v)
        if peak > 0:
            worst = min(worst, v / peak - 1)
    return worst if peak > -math.inf else None


def _r(v: Any, d: int = 4) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return round(f, d) if math.isfinite(f) else None


def load_view(data_dir: Path, spy_open: Any = None, spy_close: Any = None,
              infos: Mapping[str, Mapping[str, Any]] | None = None) -> dict[str, Any] | None:
    """계좌 파일 → 메일 · 사이트가 같이 쓰는 요약 (JSON 으로 그대로 쓸 수 있는 값만). 계좌 파일이 없으면 None."""
    import pandas as pd

    from paper_trading.json_store import read_json
    from paper_trading.pt1_account import spy_equity

    data_dir = Path(data_dir)
    acct = read_json(data_dir / "account.json", None)
    if not acct:
        return None
    positions: list[dict[str, Any]] = read_json(data_dir / "positions.json", [])
    trades: list[dict[str, Any]] = read_json(data_dir / "trades.json", [])
    hist: list[dict[str, Any]] = list(acct.get("equity_history") or [])
    initial = float(acct.get("initial_capital") or PARAMS["initial_capital"])
    hold = int(PARAMS["hold_bars"])
    infos = infos or {}
    empty = pd.Series(dtype=float)
    spy_open = empty if spy_open is None else spy_open
    spy_close = empty if spy_close is None else spy_close

    equity = float(hist[-1]["equity"]) if hist else initial
    entries = sorted(str(x["entry_date"]) for x in list(trades) + list(positions) if x.get("entry_date"))
    first_buy = entries[0] if entries else None
    spy_curve = spy_equity(spy_open, spy_close, first_buy, initial, float(PARAMS["cost_per_side"])) \
        if first_buy and not spy_open.empty and not spy_close.empty else empty
    curve = []
    for h in hist:
        ts = pd.Timestamp(h["date"])
        spy_v = spy_curve.loc[:ts] if not spy_curve.empty and ts >= spy_curve.index[0] else empty
        curve.append({"date": h["date"], "equity": _r(h["equity"], 2), "cash": _r(h.get("cash"), 2),
                      "spy": _r(spy_v.iloc[-1], 2) if not spy_v.empty else None})
    spy_last = next((c["spy"] for c in reversed(curve) if c["spy"] is not None), None)

    rows = []
    for p in positions:
        t = str(p["ticker"])
        price = float(p.get("last_close") or p["entry_price"])
        shares = float(p.get("shares") or 0.0)
        entry = float(p["entry_price"])
        div = float(p.get("dividend_cash") or 0.0)
        basis = shares * entry * (1 + PARAMS["cost_per_side"])
        rows.append({
            "ticker": t, "company": (infos.get(t) or {}).get("company"), "sector": p.get("sector") or None,
            "strategy": p.get("strategy") or None, "ccs": _r(p.get("ccs_score")),
            "entry_date": p.get("entry_date"), "entry_price": _r(entry), "price": _r(price),
            "price_date": p.get("last_bar_date") or p.get("entry_date"), "shares": _r(shares, 6),
            "value": _r(shares * price, 2),
            # 매수 비용 포함 · 배당 포함 (팔 때 비용은 빼지 않음 — 지금 팔면 0.1% 더 든다)
            "return": _r((shares * price + div) / basis - 1) if basis > 0 else None,
            "spy_return": _r(_spy_between(spy_open, spy_close, str(p.get("entry_date")))),
            "dividends": _r(div, 2) if div else None,
            "bars_held": int(p.get("bars_held", 0)), "bars_left": bars_left(p, hold),
            "exit_date": p.get("planned_exit") or planned_exit_date(str(p["entry_date"]), hold),
        })
    rows.sort(key=lambda r: str(r["entry_date"]))

    closed = []
    for t in sorted(trades, key=lambda x: (str(x.get("exit_date")), str(x.get("entry_date"))), reverse=True):
        spy_r = _spy_between(spy_open, spy_close, str(t.get("entry_date")), str(t.get("exit_date")))
        ret = _r(t.get("return_pct"))
        closed.append({
            "ticker": t.get("ticker"), "sector": t.get("sector") or None, "strategy": t.get("strategy") or None,
            "ccs": _r(t.get("ccs_score")), "entry_date": t.get("entry_date"), "exit_date": t.get("exit_date"),
            "entry_price": _r(t.get("entry_price")), "exit_price": _r(t.get("exit_price")), "shares": _r(t.get("shares"), 6),
            "return": ret, "spy_return": _r(spy_r), "vs_spy": _r(ret - spy_r) if ret is not None and spy_r is not None else None,
            "pnl": _r(t.get("dollar_pnl"), 2), "reason": t.get("exit_reason"), "dividends": _r(t.get("dividend_cash"), 2),
            "holding_bars": t.get("holding_bars"),
        })
    rets = [c["return"] for c in closed if c["return"] is not None]
    gaps = [c["vs_spy"] for c in closed if c["vs_spy"] is not None]
    orders = [{"side": o.get("side"), "ticker": o.get("ticker"), "reason": o.get("reason") or None,
               "strategy": o.get("strategy") or None, "sector": o.get("sector") or None, "score": _r(o.get("score")),
               "signal_close": _r(o.get("signal_close")), "signal_date": o.get("signal_date")}
              for o in acct.get("pending") or []]
    return {
        "key": "pt_swing", "label": LABEL, "version": acct.get("version"), "rules": RULES_TEXT,
        "max_positions": int(PARAMS["max_positions"]), "hold_bars": hold,
        "initial": initial, "start": hist[0]["date"] if hist else None, "first_buy": first_buy,
        "bar_date": hist[-1]["date"] if hist else None,
        "equity": _r(equity, 2), "cash": _r(acct.get("cash"), 2), "return": _r(equity / initial - 1),
        "spy_equity": spy_last, "spy_return": _r(spy_last / initial - 1) if spy_last else None,
        "mdd": _r(_mdd([c["equity"] for c in curve if c["equity"] is not None])),
        "spy_mdd": _r(_mdd([c["spy"] for c in curve if c["spy"] is not None])),
        "curve": curve, "positions": rows, "orders": orders, "last_run": acct.get("last_run"),
        "trades": {"count": len(rets), "wins": sum(r > 0 for r in rets),
                   "win_rate": _r(sum(r > 0 for r in rets) / len(rets)) if rets else None,
                   "avg_return": _r(sum(rets) / len(rets)) if rets else None,
                   "avg_vs_spy": _r(sum(gaps) / len(gaps)) if gaps else None,
                   "beat_spy": _r(sum(g > 0 for g in gaps) / len(gaps)) if gaps else None},
        "closed": closed,
    }


# ── 메일 섹션 ───────────────────────────────────────────────


def _usd(v: Any, d: int = 2) -> str:
    return "—" if v is None else f"${float(v):,.{d}f}"


def _pct(v: Any, d: int = 1) -> str:
    if v is None:
        return "—"
    color = "#27ae60" if float(v) >= 0 else "#c0392b"
    return f"<span style='color:{color};font-weight:bold'>{float(v):+.{d}%}</span>"


def _md(day: Any) -> str:
    s = str(day or "")
    return f"{int(s[5:7])}/{int(s[8:10])}" if len(s) >= 10 else "—"


def email_section_html(view: Mapping[str, Any] | None, expected_bar: str | None = None) -> str:
    """PT-1 메일에 넣는 PT-스윙 섹션 — 요약 · 내일 시가 주문 · 보유 · 최근 판 거래 · 규칙."""
    head = "<h3 style='color:#34495e'>🔁 PT-스윙 — 2달 스윙 시험 계좌 ($5,000 · 5칸 · 손절 없음)</h3>"
    if not view:
        return head + "<p style='color:#777'>아직 계좌 파일이 없습니다 — 첫 실행 전.</p>"
    v = view
    parts = [head]
    if expected_bar and v.get("bar_date") and str(v["bar_date"]) < str(expected_bar):
        parts.append(f"<p style='color:#c0392b'><b>⚠️ 오늘 일봉({expected_bar})을 아직 처리하지 못했습니다</b> — "
                     f"마지막 처리 {v['bar_date']} (다음 실행에서 따라잡습니다).</p>")
    gap = (v["return"] - v["spy_return"]) if v.get("return") is not None and v.get("spy_return") is not None else None
    gap_cell = "—" if gap is None else f"<b style='color:{'#27ae60' if gap >= 0 else '#c0392b'}'>{gap * 100:+.1f}%p</b>"
    tr = v["trades"]
    closed_cell = (f"{tr['count']}건 · 승률 {tr['win_rate']:.0%} · SPY 이긴 {tr['beat_spy']:.0%}"
                   if tr["count"] and tr.get("win_rate") is not None and tr.get("beat_spy") is not None
                   else f"{tr['count']}건")
    mdd = "—" if v.get("mdd") is None else f"{v['mdd']:.1%}"
    spy_mdd = "—" if v.get("spy_mdd") is None else f"{v['spy_mdd']:.1%}"
    parts.append(
        "<table border='1' style='border-collapse:collapse;width:80%;font-size:14px'>"
        "<tr style='background:#f4f6f7;text-align:center'><th>시작</th><th>평가액</th><th>수익률</th>"
        "<th>같은 날 SPY 샀으면</th><th>SPY 대비</th><th>현금</th><th>보유</th><th>MDD (SPY)</th><th>판 거래</th></tr>"
        f"<tr style='text-align:center'><td>{v.get('first_buy') or v.get('start') or '—'}</td>"
        f"<td><b>{_usd(v['equity'])}</b></td><td>{_pct(v['return'])}</td>"
        f"<td>{_usd(v.get('spy_equity'))} ({_pct(v.get('spy_return'))})</td><td>{gap_cell}</td>"
        f"<td>{_usd(v.get('cash'))}</td><td>{len(v['positions'])}/{v['max_positions']}</td>"
        f"<td>{mdd} ({spy_mdd})</td><td>{closed_cell}</td></tr></table>")

    last = v.get("last_run") or {}
    done = [f"<b>매수</b> {b['ticker']} {b.get('shares', 0):g}주 @ {_usd(b.get('entry_price'))}" for b in last.get("buys") or []]
    done += [f"<b>매도</b> {s['ticker']} @ {_usd(s.get('exit_price'))} {s.get('exit_reason', '')}" for s in last.get("sells") or []]
    done += [f"<b>취소</b> {c['ticker']} — {c.get('cancel_reason', '')}" for c in last.get("cancelled") or []]
    done += [f"<b>분할·배당</b> {a}" for a in last.get("actions") or []]
    if done and last.get("date"):
        parts.append(f"<p style='font-size:13px'><b>{_md(last['date'])} 시가 체결</b>: " + " · ".join(done) + "</p>")

    orders = v.get("orders") or []
    held = {p["ticker"]: p for p in v["positions"]}
    if orders:
        lines = []
        for o in orders:
            if o["side"] == "SELL":
                p = held.get(o["ticker"], {})
                lines.append(f"<li><b style='color:#c0392b'>매도</b> {o['ticker']} — {o.get('reason') or '만기'}"
                             f" (매수 {_md(p.get('entry_date'))} · 지금 {_pct(p.get('return'))})</li>")
            else:
                lines.append(f"<li><b style='color:#1e8449'>매수</b> {o['ticker']} — CCS {o.get('score') or 0:.3f} · "
                             f"{o.get('strategy') or ''} · {o.get('sector') or ''} (어제 종가 {_usd(o.get('signal_close'))})</li>")
        parts.append("<p style='font-size:13px;margin-bottom:2px'><b>다음 거래일 시가 주문</b></p>"
                     "<ul style='font-size:13px;margin-top:2px'>" + "".join(lines) + "</ul>")
    elif last.get("skip") or last.get("pool") == 0:
        why = last.get("skip") or "오늘 S&P 500 안 PT-1 후보 없음"
        parts.append(f"<p style='font-size:13px;color:#777'>다음 거래일 주문 없음 — {why}</p>")

    if v["positions"]:
        body = "".join(
            f"<tr style='text-align:center'><td><b>{p['ticker']}</b><br><span style='font-size:11px;color:#888'>"
            f"{p.get('sector') or ''}</span></td><td>{_md(p['entry_date'])}</td><td>{_usd(p['entry_price'])}</td>"
            f"<td>{_usd(p['price'])}</td><td>{p['shares']:g}</td><td>{_pct(p['return'])}</td>"
            f"<td>{_pct(p.get('spy_return'))}</td><td>{p['bars_left']}거래일<br>"
            f"<span style='font-size:11px;color:#888'>{_md(p.get('exit_date'))} 시가</span></td></tr>"
            for p in v["positions"])
        parts.append(
            "<table border='1' style='border-collapse:collapse;width:80%;font-size:13px'>"
            "<tr style='background:#f4f6f7;text-align:center'><th>종목</th><th>매수일</th><th>매수가</th><th>종가</th>"
            "<th>주식 수</th><th>수익률</th><th>같은 기간 SPY</th><th>만기까지</th></tr>" + body + "</table>")
    recent = (v.get("closed") or [])[:5]
    if recent:
        body = "".join(
            f"<tr style='text-align:center'><td>{c['ticker']}</td><td>{_md(c['entry_date'])} → {_md(c['exit_date'])}</td>"
            f"<td>{_pct(c['return'])}</td><td>{_pct(c.get('spy_return'))}</td><td>{_usd(c.get('pnl'))}</td>"
            f"<td>{c.get('reason') or ''}</td></tr>" for c in recent)
        parts.append(
            "<p style='font-size:13px;margin-bottom:2px'><b>최근 판 거래</b></p>"
            "<table border='1' style='border-collapse:collapse;width:80%;font-size:13px'>"
            "<tr style='background:#f4f6f7;text-align:center'><th>종목</th><th>보유</th><th>수익률</th>"
            "<th>같은 기간 SPY</th><th>손익</th><th>이유</th></tr>" + body + "</table>")
    parts.append(f"<p style='color:#777;font-size:12px'>규칙: {RULES_TEXT}. 수익률은 매수 비용 · 배당 포함. "
                 "시험(2016~2025)에서 SPY 와 운으로 구분되지 않았던 규칙이라, 실제 돈 없이 앞으로의 기록으로 다시 봅니다 "
                 "(1년에 30건쯤 — 판단에 1~2년). 매매 신호는 PT-1 과 따로 돕니다.</p>")
    return "\n".join(parts)


def email_section_for_dir(expected_bar: str | None = None, data_dir: Path | None = None) -> str:
    """PT-1 메일용 — 계좌 파일을 읽어 섹션 HTML (SPY 가격은 여기서 받는다)."""
    d = Path(data_dir) if data_dir else Path(PARAMS["data_dir"])
    if not (d / "account.json").exists():
        return email_section_html(None)
    spy_open, spy_close = spy_prices("2y")
    return email_section_html(load_view(d, spy_open, spy_close), expected_bar)
