"""scripts/swing_research.py 순수 함수 시험 (합성 가격)."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import swing_research as sw  # noqa: E402


def test_signal_frames_use_only_past_prices() -> None:
    idx = pd.bdate_range("2020-01-01", periods=300)
    c = pd.DataFrame({"A": np.linspace(100, 200, 300), "B": np.linspace(200, 100, 300)}, index=idx)
    s = sw.signal_frames(c)
    i = 299
    assert s["mom"]["A"].iloc[i] == pytest.approx(c["A"].iloc[i - 21] / c["A"].iloc[i - 252] - 1)
    assert bool(s["above"]["A"].iloc[i]) and not bool(s["above"]["B"].iloc[i])
    assert bool(s["near_high"]["A"].iloc[i]) and not bool(s["near_high"]["B"].iloc[i])
    assert s["r21"]["B"].iloc[i] < 0
    # 미래 가격을 바꿔도 i 일 신호는 그대로
    c2 = c.copy()
    c2.iloc[i + 1:] = 1.0
    assert sw.signal_frames(c2)["mom"]["A"].iloc[i] == s["mom"]["A"].iloc[i]
    assert np.isnan(s["mom"]["A"].iloc[200])   # 252일이 안 되면 없음


def test_ranked_pool_top_fraction_mask_and_members() -> None:
    mom = pd.Series({f"T{k}": float(k) for k in range(10)})
    mask = pd.Series(True, index=mom.index)
    mask["T9"] = False
    members = set(mom.index) - {"T8"}
    out = sw.ranked_pool(mom, mask, members, top=0.8)
    # 구성종목 9개(T0~T7, T9) 중 상위 20% = T9 · T7 (백분위 ≥ 0.8), T9 는 mask 거짓 → T7 만
    assert out == ["T7"]


def _prices(n: int = 80) -> tuple[list[pd.Timestamp], np.ndarray, np.ndarray, list[str]]:
    dates = list(pd.bdate_range("2021-01-01", periods=n))
    up = 100 * 1.01 ** np.arange(n)          # 매일 +1%
    flat = np.full(n, 50.0)
    opens = np.column_stack([up, flat, flat])
    closes = opens.copy()
    return dates, opens, closes, ["UP", "FLAT", "SPY"]


def test_simulate_hold_cost_and_slots() -> None:
    dates, o, c, tk = _prices()
    res = sw.simulate(dates, o, c, tk, lambda i: ["UP", "FLAT"], start=1, end=60, slots=2, hold=10, cost=0.001,
                      max_buys=1, capital=1000.0)
    t0 = res.trades[0]
    assert t0["ticker"] == "UP" and t0["exit_i"] - t0["entry_i"] == 10
    assert t0["ret"] == pytest.approx(1.01 ** 10 * 0.999 / 1.001 - 1)
    # 하루 1개씩: 첫날 UP, 다음 날 FLAT
    assert [t["ticker"] for t in res.trades[:2]] == ["UP", "FLAT"]
    flat = [t for t in res.trades if t["ticker"] == "FLAT"]
    assert flat[0]["ret"] == pytest.approx(0.999 / 1.001 - 1)
    assert res.equity.index[0] == dates[1] and len(res.equity) == 60


def test_simulate_missing_exit_price_uses_last_close() -> None:
    dates, o, c, tk = _prices()
    o[15:, 0] = np.nan
    c[15:, 0] = np.nan
    res = sw.simulate(dates, o, c, tk, lambda i: ["UP"], start=1, end=40, slots=1, hold=20, cost=0.0,
                      max_buys=1, capital=1000.0)
    t0 = res.trades[0]
    assert t0["entry_i"] == 1 and t0["exit_i"] == 21                    # 첫날(i=1) 시가 매수 → 20거래일 뒤
    assert t0["ret"] == pytest.approx(c[14, 0] / o[1, 0] - 1)          # 21일 시가가 없으니 마지막 종가(14일)


def _falling(n: int = 60) -> tuple[list[pd.Timestamp], np.ndarray, np.ndarray, list[str]]:
    dates = list(pd.bdate_range("2021-01-01", periods=n))
    down = 100 * 0.97 ** np.arange(n)        # 매일 −3%
    flat = np.full(n, 50.0)
    opens = np.column_stack([down, flat, flat])
    return dates, opens, opens.copy(), ["DOWN", "FLAT", "SPY"]


def test_simulate_close_stop_sells_next_open_and_refills() -> None:
    dates, o, c, tk = _falling()
    res = sw.simulate(dates, o, c, tk, lambda i: ["DOWN", "FLAT"], start=1, end=40, slots=1, hold=30, cost=0.0,
                      max_buys=1, capital=1000.0, stop=0.2, cooldown=5)
    t0 = res.trades[0]
    # 1일 시가 97 에 사서, 종가가 처음 77.6(= 97 × 0.8) 이하가 되는 날 = 9일 (100 × 0.97^9 = 76.0) → 10일 시가에 판다
    assert t0["ticker"] == "DOWN" and t0["reason"] == "손절"
    assert (t0["entry_i"], t0["exit_i"], t0["planned_exit_i"]) == (1, 10, 31)
    assert t0["ret"] == pytest.approx(0.97 ** 9 - 1) and t0["exit_px"] == pytest.approx(100 * 0.97 ** 10)
    # 같은 날 시가에 빈 칸을 채우되 DOWN 은 5거래일 동안 못 산다 → FLAT
    t1 = res.trades[1]
    assert t1["ticker"] == "FLAT" and t1["entry_i"] == 10 and t1["reason"] == "만기"


def test_simulate_stop_cooldown_expires() -> None:
    dates, o, c, tk = _falling()
    res = sw.simulate(dates, o, c, tk, lambda i: ["DOWN"], start=1, end=30, slots=1, hold=30, cost=0.0,
                      max_buys=1, capital=1000.0, stop=0.2, cooldown=3)
    assert res.trades[0]["exit_i"] == 10
    # 10 · 11 · 12일은 못 사고 13일에 다시 산다 → 13일 매수가 × 0.8 아래 종가 = 21일 → 22일 시가 매도
    assert (res.trades[1]["entry_i"], res.trades[1]["exit_i"]) == (13, 22)


def test_simulate_intraday_stop_fills_at_level_or_gap_open() -> None:
    n = 30
    dates = list(pd.bdate_range("2021-01-01", periods=n))
    o = np.full((n, 4), 100.0)
    c, lo = o.copy(), o.copy()
    lo[1, 2] = 50.0                      # C: 산 날 장중에 선 아래 → 선(80)에 그날 체결
    lo[5, 0] = 70.0                      # A: 장중에 선 아래 → 80
    o[7, 1], lo[7, 1], c[7, 1] = 75.0, 74.0, 76.0   # B: 시가가 이미 선 아래 (갭) → 시가 75
    tk = ["A", "B", "C", "SPY"]
    res = sw.simulate(dates, o, c, tk, lambda i: ["A", "B", "C"] if i == 0 else [], start=1, end=20, slots=3, hold=15,
                      cost=0.0, max_buys=3, capital=900.0, stop=0.2, lows=lo)
    got = [(t["ticker"], t["entry_i"], t["exit_i"], round(t["ret"], 6), t["reason"]) for t in res.trades]
    assert got[:3] == [("C", 1, 1, -0.2, "손절"), ("A", 1, 5, -0.2, "손절"), ("B", 1, 7, -0.25, "손절")]
    # 장중 손절 돈은 그날 종가 평가에 현금으로 들어간다: 1일 = A 300 + B 300 + C 현금 240
    assert res.equity.iloc[0] == pytest.approx(840.0)


def test_cohort_excess_month_ends_only() -> None:
    dates, o, _c, tk = _prices(90)
    s = sw.cohort_excess(dates, o, tk, lambda i: ["UP"], spy_j=2, start=0, end=89, hold=10)
    month_ends = [d for k, d in enumerate(dates[:-1]) if dates[k + 1].month != d.month]
    assert list(s.index) == [d for d in month_ends if dates.index(d) + 11 <= 89]
    assert s.iloc[0] == pytest.approx(1.01 ** 10 - 1)   # SPY 는 평평


def test_trade_summary_counts_spy_beats() -> None:
    spy = np.array([100.0, 101.0, 102.0, 103.0])
    tr = [{"entry_i": 0, "exit_i": 2, "ret": 0.05}, {"entry_i": 1, "exit_i": 3, "ret": -0.01}]
    s = sw.trade_summary(tr, spy)
    assert s["n"] == 2 and s["win"] == pytest.approx(0.5) and s["beat_spy"] == pytest.approx(0.5)
