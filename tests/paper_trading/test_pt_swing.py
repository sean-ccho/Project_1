"""PT-스윙 (2달 스윙 페이퍼 계좌, 2026-11-29) 테스트 — 합성 일봉 · 가짜 PT-1 점수표 (네트워크 없음)."""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

import paper_trading.candidate_selector as cs
import data.sp500_tickers as sp
from paper_trading import account_engine as ae
from paper_trading import pt_swing
from paper_trading.account_engine import AccountState, BarSeries, process_bar
from paper_trading.accounts import get_profile

CCS = {"AAA": 0.60, "BBB": 0.50, "CCC": 0.45}


def _series(prices: dict[str, list[float]], start: str = "2026-01-05") -> tuple[list[str], dict[str, BarSeries]]:
    n = len(next(iter(prices.values())))
    days = [str(d.date()) for d in pd.bdate_range(start, periods=n)]
    out = {}
    for t, px in prices.items():
        out[t] = BarSeries([{"date": d, "open": p, "high": p, "low": p, "close": p, "volume": 1.0}
                            for d, p in zip(days, px) if p is not None])
    return days, out


def _rows(series: dict[str, BarSeries], day: str) -> list[dict[str, Any]]:
    rows = []
    for t, s in series.items():
        bar = s.on(day)
        if bar is not None:
            rows.append({"티커": t, "close": bar["close"], "ema50": 1.0, "ema200": 1.0})
    return rows


@pytest.fixture
def fake_pt1(monkeypatch: pytest.MonkeyPatch) -> dict[str, float]:
    """PT-1 점수표를 CCS 표로 바꿔 끼운다 (보유 없음으로 매긴 all_scores, CCS 높은 순). S&P 명단 = AAA·BBB·CCC·DDD."""
    scores = dict(CCS)

    def fake(df: pd.DataFrame, holdings: list, k: int = 1):
        assert holdings == []          # 시험(SW1)과 같게 보유 없음으로 매긴 점수
        close = dict(zip(df["티커"], df["close"]))
        table = {t: {"ccs": c, "current_price": float(close[t]), "strategy": "모멘텀", "sector": f"S{t}", "star": ""}
                 for t, c in sorted(scores.items(), key=lambda kv: -kv[1]) if t in close}
        return [], {"regime": "neutral", "all_scores": table}

    monkeypatch.setattr(cs, "select_top_candidates", fake)
    monkeypatch.setattr(sp, "SP500_TICKERS", ["AAA", "BBB", "CCC", "DDD"])
    return scores


def test_profile_rules_match_the_study() -> None:
    p = get_profile("pt_swing")
    assert p.enabled and p.data_dir == Path("data/paper_trading/pt_swing")
    assert (p.params["max_positions"], p.params["max_daily_buys"], p.params["hold_bars"]) == (5, 1, 42)
    assert p.params["universe"] == "sp500" and p.params["sizing"] == "cash_per_empty_slot"
    assert p.params["whole_shares"] and p.params["corporate_actions"] and p.params["cost_per_side"] == 0.001
    assert p.worksheets["log"] == "페이퍼스윙_거래로그"


def test_rank_pool_threshold_members_exclude_and_price() -> None:
    table = {"AAA": {"ccs": 0.70, "current_price": 2000.0}, "ASML": {"ccs": 0.65, "current_price": 50.0},
             "BBB": {"ccs": 0.50, "current_price": 50.0}, "CCC": {"ccs": 0.43, "current_price": 50.0},
             "DDD": {"ccs": 0.42, "current_price": 50.0}, "EEE": {"ccs": 0.30, "current_price": 50.0}}
    members = {"AAA", "BBB", "CCC", "DDD", "EEE"}
    params = pt_swing.PARAMS
    out, dbg = pt_swing.rank_pool(table, "neutral", members, {"DDD"}, 1000.0, params)
    # 문턱 0.40 · S&P 밖(ASML) 제외 · 보유(DDD) 제외 · 1주 $2,000 > 배정 $1,000 (AAA) 건너뜀
    assert [c["ticker"] for c in out] == ["BBB", "CCC"]
    assert (dbg["outside_sp500"], dbg["held_or_ordered"], dbg["too_pricey"]) == (1, 1, 1)
    bear, _ = pt_swing.rank_pool(table, "bear", members, set(), 1000.0, params)
    assert [c["ticker"] for c in bear] == ["BBB"]               # 약세장 문턱 0.45
    rich, _ = pt_swing.rank_pool(table, "neutral", members, set(), 5000.0, params)
    assert [c["ticker"] for c in rich][0] == "AAA"


def test_fills_one_a_day_whole_shares_cash_split_and_42_day_maturity(fake_pt1: dict) -> None:
    profile = get_profile("pt_swing")
    days, series = _series({"AAA": [300.0] * 50, "BBB": [100.0] * 50, "CCC": [7.0] * 50, "SPY": [500.0] * 50})
    state = AccountState.new(5000.0)
    results = [process_bar(state, profile, d, series, rows=_rows(series, d)) for d in days[:45]]
    buys = [(r["date"], b["ticker"], b["shares"]) for r in results for b in r["buys"]]
    # 하루 1종목, 남은 현금 ÷ 빈 칸, 정수 주식: 5000/5=1000 → AAA 3주($900.9) · 4099.1/4 → BBB 10주 · 3098.1/3 → CCC 147주
    assert buys[:3] == [(days[1], "AAA", 3.0), (days[2], "BBB", 10.0), (days[3], "CCC", 147.0)]
    assert len(state.positions) == 3                              # 후보가 셋뿐이라 두 칸은 현금
    sold = [t for r in results for t in r["sells"]]
    assert [(t["ticker"], t["entry_date"], t["exit_date"], t["holding_bars"]) for t in sold][:1] == \
        [("AAA", days[1], days[43], 42)]                          # 산 날부터 42거래일 뒤 시가
    assert sold[0]["exit_reason"].startswith("만기")
    # 만기 날도 AAA 가 1등 후보 → 시험처럼 팔고 같은 시가에 다시 산다
    assert any(b["ticker"] == "AAA" for b in results[43]["buys"])
    pos = next(p for p in state.positions if p["ticker"] == "AAA")
    assert pos["entry_date"] == days[43] and pos["planned_exit"] == pt_swing.planned_exit_date(days[43], 42)


def test_skips_candidate_whose_one_share_costs_more_than_the_slot(fake_pt1: dict) -> None:
    fake_pt1.clear()
    fake_pt1.update({"DDD": 0.70, "BBB": 0.50})
    profile = get_profile("pt_swing")
    days, series = _series({"DDD": [1500.0] * 5, "BBB": [100.0] * 5, "SPY": [500.0] * 5})
    state = AccountState.new(5000.0)
    r0 = process_bar(state, profile, days[0], series, rows=_rows(series, days[0]))
    assert [o["ticker"] for o in r0["orders"]] == ["BBB"] and r0["debug"]["too_pricey"] == 1


def test_gap_makes_one_share_unaffordable_cancels_at_open() -> None:
    profile = get_profile("pt_swing")
    _days, series = _series({"XYZ": [999.0, 1003.0], "SPY": [500.0, 500.0]})
    state = AccountState.new(5000.0)
    state.cash = 1000.0
    state.pending = [{"side": "BUY", "ticker": "XYZ", "signal_date": _days[0], "signal_close": 999.0, "rank": 0,
                      "score": 0.5, "strategy": "모멘텀", "sector": "", "atr": 0.0, "meta": {}}]
    state.positions = [{"ticker": f"H{i}", "entry_price": 1.0, "entry_date": _days[0], "shares": 1.0}
                       for i in range(4)]
    r = process_bar(state, profile, _days[1], series)
    assert not r["buys"] and r["cancelled"][0]["cancel_reason"].startswith("1주 값")


def test_split_and_dividends_once_by_date() -> None:
    profile = get_profile("pt_swing")
    px = [100.0] * 6 + [50.0] * 14                                # 6번째 날(인덱스 6) 2:1 분할
    days, series = _series({"AAA": px, "SPY": [500.0] * 20})
    state = AccountState.new(5000.0)
    state.cash = 4000.0
    state.positions = [{"ticker": "AAA", "entry_price": 100.0, "entry_date": days[1], "shares": 10.0,
                        "highest_price": 100.0, "highest_close": 100.0, "last_close": 100.0, "bars_held": 0}]
    actions = {"AAA": {"splits": [(days[6], 2.0)],
                       "dividends": [(days[1], 9.0), (days[8], 0.5), (days[12], 0.5)]}}
    for d in days[2:12]:
        process_bar(state, profile, d, series, actions=actions)
        process_bar(state, profile, d, series, actions=actions)      # 같은 날 두 번 돌아도 한 번만
    pos = state.positions[0]
    assert pos["shares"] == 20.0 and pos["entry_price"] == 50.0 and pos["split_factor"] == 2.0
    # 매수일 배당락(9.0)은 못 받는다, 8번째 날 0.5 × 20주 = $10 만
    assert pos["dividend_cash"] == pytest.approx(10.0) and state.cash == pytest.approx(4010.0)
    assert state.equity_history[-1]["equity"] == pytest.approx(4010.0 + 20 * 50.0)
    # 배당락일 시가에 팔아도 받는다 (분할 · 배당을 시가 매도보다 먼저 반영)
    state.pending = [{"side": "SELL", "ticker": "AAA", "signal_date": days[11], "signal_close": 50.0, "reason": "만기"}]
    r = process_bar(state, profile, days[12], series, actions=actions)
    t = r["sells"][0]
    assert t["dividend_cash"] == pytest.approx(20.0) and t["split_factor"] == 2.0
    basis = 20 * 50.0 * 1.001
    assert t["return_pct"] == pytest.approx(round((20 * 50.0 * 0.999 + 20.0) / basis - 1, 4))


def test_missing_prices_close_after_five_bars_at_last_close() -> None:
    profile = get_profile("pt_swing")
    days, series = _series({"GONE": [80.0] * 5 + [None] * 10, "SPY": [500.0] * 15})
    state = AccountState.new(5000.0)
    state.cash = 4200.0
    state.positions = [{"ticker": "GONE", "entry_price": 100.0, "entry_date": days[0], "shares": 10.0,
                        "highest_price": 100.0, "last_close": 100.0, "bars_held": 0}]
    sells = []
    for d in days[1:]:
        sells += process_bar(state, profile, d, series)["sells"]
    assert [(t["ticker"], t["exit_date"], t["exit_price"]) for t in sells] == [("GONE", days[9], 80.0)]
    assert sells[0]["exit_reason"].startswith("거래 끊김")


def test_pt_spy_keeps_old_sizing_and_fractional_shares() -> None:
    profile = get_profile("pt_spy")
    assert not any(profile.params.get(k) for k in ("sizing", "whole_shares", "corporate_actions", "max_missing_bars"))
    state = AccountState.new(5000.0)
    _days, series = _series({"SPY": [600.0, 606.0]})
    state.pending = [{"side": "BUY", "ticker": "SPY", "signal_date": _days[0], "signal_close": 600.0, "rank": 0,
                      "score": 1.0, "strategy": "SPY 보유", "sector": "", "atr": 0.0, "meta": {}}]
    r = process_bar(state, profile, _days[1], series, actions={"SPY": {"dividends": [(_days[1], 5.0)]}})
    assert r["buys"][0]["shares"] == pytest.approx(5000.0 / (606.0 * 1.001)) and state.cash == pytest.approx(0.0)


def test_planned_exit_date_skips_nyse_holidays() -> None:
    # 2026-12-21(월) + 5거래일: 22 · 23 · 24 · (25 성탄 휴장) · 28 · 29
    assert pt_swing.planned_exit_date("2026-12-21", 5) == "2026-12-29"
    assert pt_swing.bars_left({"bars_held": 41}, 42) == 1


def _write_account(d: Path, days: list[str]) -> None:
    d.mkdir(parents=True)
    (d / "positions.json").write_text(json.dumps([{
        "ticker": "BBB", "entry_price": 100.0, "entry_date": days[1], "shares": 10.0, "last_close": 110.0,
        "last_bar_date": days[3], "bars_held": 2, "sector": "Tech", "strategy": "모멘텀", "ccs_score": 0.5,
        "planned_exit": "2026-03-05"}]), encoding="utf-8")
    (d / "trades.json").write_text(json.dumps([{
        "ticker": "AAA", "entry_date": days[0], "exit_date": days[2], "entry_price": 50.0, "exit_price": 45.0,
        "shares": 20.0, "return_pct": -0.1018, "dollar_pnl": -101.9, "exit_reason": "만기(-10.2%)"}]), encoding="utf-8")
    (d / "account.json").write_text(json.dumps({
        "account": "pt_swing", "version": "pt-swing-v1", "initial_capital": 5000.0, "cash": 2998.1,
        "pending": [{"side": "BUY", "ticker": "CCC", "signal_date": days[3], "signal_close": 20.0, "score": 0.47,
                     "strategy": "바닥반등", "sector": "Energy"}],
        "equity_history": [{"date": d_, "equity": e, "cash": 0.0, "positions": 1}
                           for d_, e in zip(days[:4], (5000.0, 5000.0, 4950.0, 4098.1))],
        "last_run": {"date": days[3], "buys": [], "sells": [], "cancelled": [], "actions": [], "pool": 3}}),
        encoding="utf-8")


def test_view_and_email_section(tmp_path: Path) -> None:
    days = [str(d.date()) for d in pd.bdate_range("2026-01-05", periods=4)]
    _write_account(tmp_path / "acct", days)
    idx = pd.DatetimeIndex(days)
    spy_open = pd.Series([500.0, 500.0, 505.0, 510.0], index=idx)
    spy_close = pd.Series([500.0, 502.0, 507.0, 515.0], index=idx)
    v = pt_swing.load_view(tmp_path / "acct", spy_open, spy_close)
    assert v is not None and v["first_buy"] == days[0] and v["equity"] == 4098.1
    assert v["positions"][0]["return"] == pytest.approx(1100.0 / 1001.0 - 1, abs=1e-4)
    assert v["positions"][0]["spy_return"] == pytest.approx(515.0 / 500.0 - 1, abs=1e-4)
    assert v["closed"][0]["spy_return"] == pytest.approx(505.0 / 500.0 - 1, abs=1e-4)
    assert v["spy_equity"] == pytest.approx(5000.0 / (500.0 * 1.001) * 515.0, abs=0.01)
    assert v["orders"][0]["ticker"] == "CCC" and v["trades"]["count"] == 1
    json.dumps(v)                                                # 사이트 dashboard.json 에 그대로 들어간다
    html = pt_swing.email_section_html(v, expected_bar=days[3])
    assert "PT-스윙" in html and "다음 거래일 시가 주문" in html and "CCC" in html and "BBB" in html
    assert "아직 처리하지 못했습니다" not in html
    assert "아직 처리하지 못했습니다" in pt_swing.email_section_html(v, expected_bar="2099-01-01")
    assert "첫 실행 전" in pt_swing.email_section_html(None)
    assert pt_swing.load_view(tmp_path / "none") is None


def test_last_run_record_is_small_and_json_safe() -> None:
    rec = ae.last_run_record({"date": "2026-01-06", "buys": [{"ticker": "A", "shares": 3.0, "entry_price": 1.0,
                                                              "highest_price": 9.0}],
                              "orders": [{"side": "BUY", "ticker": "B", "score": 0.5, "meta": {}}],
                              "candidates": [{"ticker": f"C{i}", "score": 0.4} for i in range(9)],
                              "debug": {"regime": "bull", "pool": 9}})
    assert rec["buys"] == [{"ticker": "A", "entry_price": 1.0, "shares": 3.0}]
    assert len(rec["candidates"]) == 5 and rec["regime"] == "bull" and rec["pool"] == 9
    assert not math.isnan(json.loads(json.dumps(rec))["buys"][0]["shares"])
