"""scripts/pt1_rebuild.py 순수 함수 시험 (가격 · 피처 캐시 없이)."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import pt1_rebuild as pr  # noqa: E402


def test_stable_uniform_is_deterministic_and_in_range() -> None:
    a = pr.stable_uniform(1, "2020-01-02", "AAPL")
    assert a == pr.stable_uniform(1, "2020-01-02", "AAPL")
    assert 0.0 <= a < 1.0
    assert a != pr.stable_uniform(2, "2020-01-02", "AAPL")
    vals = [pr.stable_uniform(7, "d", i) for i in range(4000)]
    assert abs(np.mean(vals) - 0.5) < 0.03


def test_close_fill_frame_turns_open_into_previous_close() -> None:
    idx = pd.date_range("2020-01-01", periods=4, freq="B")
    cols = pd.MultiIndex.from_product([["AAA", "BBB"], ["Open", "Close"]])
    raw = pd.DataFrame(np.arange(16, dtype=float).reshape(4, 4), index=idx, columns=cols)
    out = pr.close_fill_frame(raw)
    assert np.isnan(out[("AAA", "Open")].iloc[0])
    assert list(out[("AAA", "Open")].iloc[1:]) == list(raw[("AAA", "Close")].iloc[:-1])
    assert list(out[("BBB", "Close")]) == list(raw[("BBB", "Close")])   # 종가는 그대로
    assert list(raw[("AAA", "Open")]) == [0.0, 4.0, 8.0, 12.0]           # 원본은 안 바뀜


def test_month_end_before_is_strict() -> None:
    ends = ["2020-01-31", "2020-02-29", "2020-03-31"]
    assert pr.month_end_before(ends, "2020-02-29") == "2020-01-31"   # 그 월말 당일엔 아직 못 쓴다
    assert pr.month_end_before(ends, "2020-03-02") == "2020-02-29"
    assert pr.month_end_before(ends, "2020-01-15") is None


def test_season_scores_uses_only_past_same_month() -> None:
    idx = pd.date_range("2010-01-01", "2016-12-01", freq="MS")
    close = pd.Series(100.0, index=idx)
    # 해마다 3월에 +10%, 나머지 달은 그대로 → 3월 점수 0.10, 4월 점수는 3월 상승을 되돌리지 않으니 0
    level = 100.0
    vals = []
    for d in idx:
        if d.month == 3:
            level *= 1.10
        vals.append(level)
    close = pd.DataFrame({"AAA": vals, "BBB": 100.0}, index=idx)
    s = pr.season_scores(close, 2016, 3, years=10, min_years=5)
    assert s["AAA"] == pytest.approx(0.10)
    assert s["BBB"] == pytest.approx(0.0)
    # 2016 년 3월 자체는 안 쓴다: 2016 이후 값을 바꿔도 점수 같음
    close2 = close.copy()
    close2.loc["2016-03-01", "AAA"] *= 3
    assert pr.season_scores(close2, 2016, 3)["AAA"] == pytest.approx(0.10)
    # 이력 부족 (2012 년 3월 점수: 2010 · 2011 두 해뿐) → 없음
    assert "AAA" not in pr.season_scores(close, 2012, 3, years=10, min_years=5).index


def test_season_pass_median_and_missing() -> None:
    scores = pd.Series({"A": 0.03, "B": 0.01, "C": -0.02, "D": 0.05})
    flags = pr.season_pass(scores, members={"A", "B", "C"}, tickers=["A", "B", "C", "D", "Z"])
    assert flags == {"A": True, "B": True, "C": False, "D": True, "Z": False}


def test_hac_slope_t_detects_difference_and_handles_short() -> None:
    rng = np.random.default_rng(0)
    d = np.r_[np.ones(300), np.zeros(700)]
    y = 0.01 * d + rng.normal(0, 0.02, 1000)
    b, t, n = pr.hac_slope_t(y, d, lag=5)
    assert n == 1000 and b == pytest.approx(0.01, abs=0.004) and t > 4
    b2, t2, _ = pr.hac_slope_t(y[:10], d[:10], lag=5)
    assert np.isnan(b2) and np.isnan(t2)


def test_same_day_diff_only_days_with_both_sides() -> None:
    p = pd.DataFrame({"day": ["d1", "d1", "d1", "d2", "d3", "d3"],
                      "f": [True, False, False, True, True, False],
                      "x": [0.03, 0.01, -0.01, 0.05, 0.0, 0.02]})
    d = pr.same_day_diff(p, "f", "x")
    assert list(d.index) == ["d1", "d3"]
    assert d["d1"] == pytest.approx(0.03) and d["d3"] == pytest.approx(-0.02)


def test_trade_stats_basic() -> None:
    tr = [{"return_pct": 0.10, "holding_days": 10}, {"return_pct": -0.05, "holding_days": 4},
          {"return_pct": 0.0, "holding_days": 6}]
    s = pr.trade_stats(tr)
    assert s["n"] == 3 and s["win"] == pytest.approx(1 / 3)
    assert s["pf"] == pytest.approx(2.0) and s["hold"] == pytest.approx(20 / 3)
