"""scripts/swing_stop_research.py 순수 함수 · 사전 등록 판정 규칙 시험 (합성 값)."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import swing_stop_research as ss  # noqa: E402


def test_curve_tail_worst_month_and_cvar() -> None:
    idx = pd.bdate_range("2021-01-01", periods=101)
    r = np.zeros(100)
    r[50:55] = -0.02                      # 5일 연속 −2%
    eq = pd.Series(np.r_[1000.0, 1000.0 * np.cumprod(1 + r)], index=idx)
    out = ss.curve_tail(eq)
    assert out["worst21"] == pytest.approx(0.98 ** 5 - 1)
    assert out["cvar5"] == pytest.approx(-0.02)          # 100일의 5% = 5일 = −2% 다섯 날


def test_trade_tail_counts_and_worst_fraction() -> None:
    rets = [0.10, 0.05, -0.02, -0.21, -0.45, 0.30, -0.26, 0.0, 0.01, 0.02]
    trades = [{"ret": x, "reason": "손절" if x in (-0.21, -0.45) else "만기"} for x in rets]
    out = ss.trade_tail(trades, frac=0.2)                # 10건의 20% = 가장 나쁜 2건
    assert out["n"] == 10 and out["win"] == pytest.approx(0.5)
    assert out["worst"] == pytest.approx(-0.45) and out["worst2"] == pytest.approx((-0.45 - 0.26) / 2)
    assert out["le25"] == pytest.approx(0.2) and out["le40"] == pytest.approx(0.1)
    assert out["stops"] == 2 and out["stop_mean"] == pytest.approx(-0.33) and out["stop_worst"] == pytest.approx(-0.45)


def test_max_adverse_uses_closes_until_day_before_exit() -> None:
    opens = np.full((10, 1), 100.0)
    closes = np.array([[100.0], [90.0], [70.0], [95.0], [60.0], [100.0], [100.0], [100.0], [100.0], [100.0]])
    tr = [{"ticker": "A", "entry_i": 1, "exit_i": 4}]    # 1~3일 종가 (4일은 시가에 판다)
    assert ss.max_adverse(tr, opens, closes, {"A": 0})[0] == pytest.approx(-0.30)


def test_after_stop_inside_and_past_window_end() -> None:
    n = 12
    opens = np.column_stack([np.linspace(80, 102, n), np.full(n, 100.0)])
    closes = opens.copy()
    col = {"A": 0}
    tr = [{"ticker": "A", "reason": "손절", "exit_i": 2, "planned_exit_i": 6, "exit_px": opens[2, 0]},
          {"ticker": "A", "reason": "손절", "exit_i": 8, "planned_exit_i": 20, "exit_px": opens[8, 0]},
          {"ticker": "A", "reason": "만기", "exit_i": 5, "planned_exit_i": 5, "exit_px": opens[5, 0]}]
    out = ss.after_stop(tr, opens, closes, col, spy_j=1, end=10)
    assert len(out) == 2
    assert out[0]["ret_after"] == pytest.approx(opens[6, 0] / opens[2, 0] - 1) and out[0]["spy_after"] == pytest.approx(0.0)
    assert out[1]["ret_after"] == pytest.approx(closes[10, 0] / opens[8, 0] - 1)    # 만기가 구간 밖 → 끝날 종가


def test_stop_counterfactual_keeps_path_and_parks_in_spy() -> None:
    n = 10
    opens = np.full((n, 2), 100.0)
    opens[4, 0] = 78.0
    opens[8, 1] = 110.0                                 # SPY: 4일 시가 100 → 8일 시가 110
    closes = np.column_stack([[100, 95, 85, 79, 78, 80, 82, 84, 86, 88], np.full(n, 100.0)]).astype(float)
    tr = [{"ticker": "A", "entry_i": 1, "exit_i": 8, "ret": -0.14},   # 3일 종가 79 ≤ 80 → 4일 시가 78 에 팔고 SPY
          {"ticker": "A", "entry_i": 6, "exit_i": 9, "ret": -0.10},   # 선에 안 닿음 → 그대로
          {"ticker": "A", "entry_i": 1, "exit_i": 4, "ret": -0.22}]   # 다음 날이 원래 만기 → 그대로
    cf = ss.stop_counterfactual(tr, opens, closes, {"A": 0}, spy_j=1, cost=0.0)
    assert cf[0] == pytest.approx(0.78 * 1.10 - 1)
    assert cf[1] == pytest.approx(-0.10) and cf[2] == pytest.approx(-0.22)


def test_median_ci_brackets_median() -> None:
    m, lo, hi = ss.median_ci([1.0, 2.0, 3.0, 4.0, 5.0])
    assert m == pytest.approx(3.0) and 1.0 <= lo <= 3.0 <= hi <= 5.0


def test_seed_deltas_median_and_better_share() -> None:
    rows = [{"없음": {"sharpe": 0.5, "cagr": 0.10}, "S20": {"sharpe": 0.6, "cagr": 0.09}},
            {"없음": {"sharpe": 0.7, "cagr": 0.12}, "S20": {"sharpe": 0.6, "cagr": 0.12}},
            {"없음": {"sharpe": 0.4, "cagr": 0.08}, "S20": {"sharpe": 0.5, "cagr": 0.07}}]
    d = ss.seed_deltas(rows, "S20", keys=("sharpe", "cagr"))
    assert d["sharpe"] == pytest.approx(0.1) and d["sharpe_better"] == pytest.approx(2 / 3)
    assert d["cagr"] == pytest.approx(-0.01) and d["cagr_better"] == pytest.approx(0.0)


def _res(lo: float, hi: float, cagr: float, worst2: float, mdd: float) -> dict[str, Any]:
    g = {"delta": {"S20": {"cagr": cagr, "worst2": worst2, "mdd": mdd}}}
    return {"sw1": {"vs_none": {"S20": {"ΔSharpe": (lo + hi) / 2, "ΔSharpe_하한": lo, "ΔSharpe_상한": hi}}},
            "groups": {k: g for k in ss.GROUPS}}


def test_judge_follows_registered_rule() -> None:
    p, info = ss.judge(_res(-0.10, 0.08, -0.004, 0.07, -0.01))
    assert p == "운과 구분 안 됨" and info["insurance"] == "−20% 손절을 보험으로 권장"
    p, info = ss.judge(_res(-0.20, -0.01, -0.004, 0.07, 0.0))
    assert p == "기각" and info["checks"]["a"] is False and "해롭다" in info["insurance"]
    _, info = ss.judge(_res(-0.10, 0.08, -0.011, 0.07, 0.0))
    assert info["checks"] == {"a": True, "b": False, "c": True}
    _, info = ss.judge(_res(-0.10, 0.08, -0.004, 0.04, 0.0))     # 큰 손실이 5%p 미만으로 줄면 보험금 부족
    assert info["checks"]["c"] is False
    _, info = ss.judge(_res(-0.10, 0.08, -0.004, 0.07, -0.021))  # MDD 가 2%p 넘게 나빠져도 부족
    assert info["checks"]["c"] is False
    p, _ = ss.judge(_res(0.01, 0.20, 0.0, 0.07, 0.0))
    assert p == "채택 후보"
