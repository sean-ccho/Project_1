#!/usr/bin/env python3
"""PT-1 재설계 연구 (pt1_rebuild_v1, 2026-11-28) — 사전 등록 · 판정 시험은 한 번만 실행.

사용자 (2026-11-28): "PT-1 · PT 거래로그 결과가 맘에 안 든다. 이익 · 손실 · 전체 로직을 바꿔서라도 승률 · 수익률을
올릴 방법을 찾아라. 예측 모델의 분석가 3명을 써도 된다. 내 말만 듣지 말고 네가 아이디어를 내라."

먼저 본 것 (실전 66건 + 10년 BASE, 리포트 1~2절):
- 실전 $5,000 계좌 +4.3% vs 같은 날 SPY +12.6% (2026-04-02 ~ 11-27), 변동성 31% vs 16%, 최대 낙폭 −23% vs −11%.
- 10년 BASE 승률 48.8% 인데 해마다 33~67% — 실전 35% 는 백테스트의 나쁜 해(2020 · 2023)와 같은 수준.
- 1년 약 58번 매매 × 한 번에 1/3 × 왕복 0.2% → 비용만 연 약 3.9%p. 비용 전 알파 ≈ 0 (CCS 순위 ≈ 무작위, ccs_placebo_10y).

그래서 시험하는 것 (TRIAL_LOG family pt1_rebuild_v1, 판정 3건 · Bonferroni |z| ≥ 2.39):
  주 판정 = 후보 단위 — 매일 PT-1 하드 필터 · CCS 문턱을 넘은 후보 전부(보유와 무관)를 다음 날 시가에 사서
  10거래일 뒤 시가에 판다고 보고, 같은 구간 SPY 대비 초과수익을 비교한다 (표본 수만 건 — 3종목 계좌보다 검정력이 크다).
    T1 QGATE   분석가 품질 관문: 직전 월말 주니어 분석가 '품질 5개' 통과 명단(그날 S&P 500, 예측 모델 백테스트
               monthly_eval.pkl)에 있는 후보 vs 없는 후보 (같은 날 차이). 분석가가 평가하지 않는 업종(은행 · 보험 ·
               자산운용 · 리츠)은 '없는 쪽'.
    T2 VIXB    공포 때만 바닥반등: 바닥반등 후보의 초과수익이 VIX 종가 ≥ 25 인 날 > 25 미만인 날 (Nagel 2012:
               급락 때 유동성 공급 보상이 커진다). 날짜 묶음 상관이 커서 Newey-West 시차 21.
    T3 SEASON  같은 달 계절성: 진입 달과 같은 달의 지난 10년(최소 5년) 평균 월수익률이 그날 S&P 500 구성종목 중간값
               이상인 후보 vs 미만 (Heston-Sadka 2008). 이력이 모자라면 '미만 쪽'.
  보조 = PT-1 엔진 10년 계좌 (실거래 $5,000 회계 equal_fixed = BASE-L 대비 ΔSharpe, 20일 블록 부트스트랩)
    T1 · T3 는 같은 통과율의 무작위 관문 10개와도 비교 (관문이 '후보를 줄여서' 생긴 차이인지).
  판정: 후보 z ≥ 2.39(방향 맞음) 이고 계좌 p_개선아님 ≤ 0.0167 (T1 · T3 는 무작위 관문 10개보다 큼) → 채택 후보
        (그래도 실거래 전에 그림자 추적). 후보 z 만 → 신호만(관찰). 후보 z ≤ −2.39 → 역효과. 계좌 95% 상한 < 0 → 기각.
  참고(판정 아님): BASE(옛 회계) · COST3(편도 0.03%) · CLOSEFILL(실전처럼 신호 날 종가 체결) ·
                  WINDEMO(목표 +3% · 손절 −20% · 트레일링 없음 — 승률을 올려도 수익은 그대로인지).

  prices    엔진 가격(13y 일봉 · 고정 종목 목록 789) · 섹터 ETF · VIX · 월봉 전체 이력 → data/research/pt1_rebuild/
            (CI=1 로 받아 data/cache 에는 쓰지 않는다)
  register  TRIAL_LOG 사전 등록 (한 번)
  run       엔진 실행 (--workers N) + 후보 패널 → runs.pkl · panel.parquet
  report    판정 · 리포트 docs/quant_improvement/tier3/PT1_REBUILD.md · TRIAL_LOG 결과 (--no-log 이면 기록 안 함)

사용: PYTHONPATH=.:src python scripts/pt1_rebuild.py prices | register | run --workers 4 | report
진행 보기: bash scripts/watch_backtest.sh (로그 output/logs/pt1_rebuild_<날짜>_<시각>.log)
연구 전용 — 실거래 규칙 · 점수 · 필터 · 사이트와 무관. 10년 피처 캐시(9943c4b4722d)는 읽기만 한다.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import math
import os
import pickle
import resource
import sys
import time
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterator, Mapping, Sequence

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import paper_trading.backtest as bt  # noqa: E402
from paper_trading.config_override import config_overrides  # noqa: E402
from paper_trading.evaluation import alpha_beta, cagr, max_drawdown, paired_bootstrap, sharpe  # noqa: E402
from paper_trading.universe import Membership, load_membership  # noqa: E402
from research_utils import TIER3_DIR, TRIAL_LOG, bonferroni_z, log_trials, nw_tstat, total_trials  # noqa: E402
from screener import config as cfg  # noqa: E402

FAMILY = "pt1_rebuild_v1"
STEP = "pt1_rebuild"
DATA = Path(os.environ.get("PT1_REBUILD_DIR", str(ROOT / "data" / "research" / "pt1_rebuild")))
MAIN_PX = DATA / "ohlcv_13y.parquet"
ETF_PX = DATA / "etf_13y.parquet"
MONTHLY_PX = DATA / "monthly_max.parquet"
PINNED = DATA / "pinned.json"
RUNS = DATA / "runs.pkl"
PANEL = DATA / "panel.parquet"
RESULTS = DATA / "results.json"
REPORT = TIER3_DIR / "PT1_REBUILD.md"
ANALYST_EVAL = ROOT / "data" / "research" / "value_v3" / "monthly_eval.pkl"
MEMBERSHIP = ROOT / "data" / "universe" / "sp500_membership.csv"
LIVE_TRADES_REF = "origin/main:data/paper_trading/trades.json"

RUN_KW: dict[str, Any] = dict(period="13y", start_date="2016-01-04", end_date="2025-09-30", max_tickers=1000,
                              rebalance_every=1, initial_capital=5000.0, save_run=False, pit_universe=True)
FEATURE_KEY = "9943c4b4722d"   # 10년 피처 캐시 — 이 키와 다르면 멈춘다 (몇 시간짜리 재계산을 막는다)
INDEX_ROWS = frozenset({"SPY", "QQQ", "IWM"})

TESTS = ("T1", "T2", "T3")
N_TESTS = len(TESTS)
Z_BAR = bonferroni_z(N_TESTS)          # 양측 0.05/3 → 2.39
P_BAR = 0.05 / N_TESTS                 # 계좌 p_개선아님 기준
VIX_FEAR = 25.0
SEASON_YEARS = 10
SEASON_MIN_YEARS = 5
H_MAIN = 10
HORIZONS = (5, 10, 21)
NW_LAG = {"T1": 10, "T2": 21, "T3": 10}
PLACEBO_SEEDS = tuple(range(10))
COST_REAL = 0.0003
N_BOOT = 2000
ROUND_TRIP = 2 * float(cfg.BACKTEST_COST_PER_SIDE)

# 승률 시연: 목표가를 +3% 로 낮추고 손절을 −20% 로 넓히고 트레일링 · 시간익절을 끈다 (60일 지나면 무조건 판다)
WINDEMO_EXIT: dict[str, float] = {
    "profit_target": 0.03, "stop_loss": 0.20, "trailing_stop": 1.0, "max_holding_days": 60,
    "stale_min_return": 9.0, "time_profit_days": 9999, "time_profit_min": 9.0, "trail_activate_pct": 0.0,
}

NAMES = {
    "BASE": "지금 규칙 · 옛 회계 (남은 현금 ÷ 약세장 빈자리)",
    "BASE-L": "지금 규칙 · 실거래 $5,000 회계 (equal_fixed) — 비교 기준",
    "COST3": "BASE-L · 비용 편도 0.03% (S&P 대형주 현실값)",
    "CLOSEFILL": "BASE-L · 실전처럼 신호 날 종가에 사고팔기",
    "WINDEMO": "BASE-L · 목표 +3% · 손절 −20% · 트레일링/시간익절 없음 (승률 시연)",
    "T1": "T1 분석가 품질 관문 (주니어 품질 5개 통과만)",
    "T2": "T2 공포 때만 바닥반등 (VIX ≥ 25)",
    "T3": "T3 같은 달 계절성 위쪽 절반만",
}


# ============================================================
# 순수 함수 (tests/test_pt1_rebuild.py)
# ============================================================

def stable_uniform(*parts: Any) -> float:
    """같은 입력이면 늘 같은 [0, 1) 값 (무작위 관문 — 프로세스 · 실행 순서와 무관)."""
    h = hashlib.md5("|".join(str(p) for p in parts).encode()).hexdigest()
    return int(h[:12], 16) / float(16 ** 12)


def close_fill_frame(raw: pd.DataFrame) -> pd.DataFrame:
    """(티커, 필드) 일봉에서 시가를 '전날 종가'로 바꾼 사본 — 엔진의 '다음 날 시가 체결'이 '신호 날 종가 체결'이 된다."""
    out = raw.copy()
    closes = raw.xs("Close", axis=1, level=1)
    shifted = closes.shift(1)
    for tk in closes.columns:
        out[(tk, "Open")] = shifted[tk]
    return out


def month_end_before(month_ends: Sequence[str], day: str) -> str | None:
    """day 보다 엄격히 앞선 마지막 월말 (그 월말 종가 · 공시로 만든 명단은 다음 거래일부터 쓸 수 있다)."""
    best = None
    for m in month_ends:
        if m < day:
            best = m
        else:
            break
    return best


def season_scores(monthly_close: pd.DataFrame, year: int, month: int,
                  years: int = SEASON_YEARS, min_years: int = SEASON_MIN_YEARS) -> pd.Series:
    """종목별 '같은 달' 평균 월수익률 — year 이전 years 년의 month 월 (최소 min_years 개). 그해 값은 안 쓴다."""
    rets = monthly_close.sort_index().pct_change(fill_method=None)
    idx = rets.index
    mask = (idx.month == month) & (idx.year < year) & (idx.year >= year - years)
    sub = rets.loc[mask]
    n = sub.notna().sum()
    score = sub.mean()
    return score.where(n >= min_years).dropna()


def season_pass(scores: pd.Series, members: set[str], tickers: Sequence[str]) -> dict[str, bool]:
    """그날 S&P 구성종목 점수의 중간값 이상이면 통과. 점수가 없으면 불통과."""
    mem = scores[scores.index.isin(members)]
    if mem.empty:
        return {t: False for t in tickers}
    med = float(mem.median())
    return {t: bool(t in scores.index and scores[t] >= med) for t in tickers}


def hac_slope_t(y: Sequence[float], d: Sequence[float], lag: int) -> tuple[float, float, int]:
    """y = a + b·d 의 b 와 Newey-West(Bartlett) t. (b, t, n). 표본이 모자라면 (nan, nan, n)."""
    yv = np.asarray(y, dtype=float)
    dv = np.asarray(d, dtype=float)
    ok = np.isfinite(yv) & np.isfinite(dv)
    yv, dv = yv[ok], dv[ok]
    n = yv.size
    if n < max(30, 2 * lag + 2) or dv.std() == 0:
        return float("nan"), float("nan"), n
    x = np.column_stack([np.ones(n), dv])
    xtx_inv = np.linalg.inv(x.T @ x)
    beta = xtx_inv @ x.T @ yv
    u = yv - x @ beta
    xu = x * u[:, None]
    s = xu.T @ xu
    for k in range(1, lag + 1):
        w = 1.0 - k / (lag + 1)
        g = xu[k:].T @ xu[:-k]
        s += w * (g + g.T)
    cov = xtx_inv @ s @ xtx_inv
    se = math.sqrt(cov[1, 1]) if cov[1, 1] > 0 else float("nan")
    return float(beta[1]), float(beta[1] / se) if se == se and se > 0 else float("nan"), n


def same_day_diff(panel: pd.DataFrame, flag: str, col: str) -> pd.Series:
    """날짜별 (flag 참 후보 평균 − 거짓 후보 평균). 두 쪽이 다 있는 날만."""
    g = panel.dropna(subset=[col]).groupby(["day", flag])[col].mean().unstack(flag)
    if True not in g.columns or False not in g.columns:
        return pd.Series(dtype=float)
    return (g[True] - g[False]).dropna()


def trade_stats(trades: Sequence[Mapping[str, Any]]) -> dict[str, float]:
    """거래 단위 숫자 (수익률은 엔진 기록 = 비용 뺀 뒤)."""
    r = np.array([float(t["return_pct"]) for t in trades if t.get("return_pct") is not None])
    if r.size == 0:
        return {"n": 0}
    w, lo = r[r > 0], r[r <= 0]
    hold = np.array([float(t.get("holding_days") or 0) for t in trades])
    return {"n": int(r.size), "win": float((r > 0).mean()), "mean": float(r.mean()), "median": float(np.median(r)),
            "avg_win": float(w.mean()) if w.size else float("nan"),
            "avg_loss": float(lo.mean()) if lo.size else float("nan"),
            "pf": float(w.sum() / -lo.sum()) if lo.size and lo.sum() < 0 else float("nan"),
            "hold": float(hold.mean()), "per_year": float(r.size / 9.75)}


def curve_stats(eq: pd.Series, spy: pd.Series) -> dict[str, float]:
    """자본곡선 → Sharpe(무위험 0, 프로젝트 기준과 같게) · CAGR · MDD · 변동성 · 알파/베타."""
    r = eq.pct_change().dropna()
    s = spy.reindex(r.index).pct_change().dropna() if spy is not None else None
    out = {"sharpe": sharpe(list(r)), "cagr": cagr(list(r)), "mdd": max_drawdown(list(r)),
           "vol": float(r.std() * math.sqrt(252))}
    if s is not None and len(s) > 50:
        a = r.reindex(s.index).fillna(0.0)
        ab = alpha_beta(list(a), {"spy": list(s)})
        out.update({"alpha": ab.get("알파_연", float("nan")), "beta": ab.get("베타_spy", float("nan")),
                    "alpha_t": ab.get("알파_t", float("nan"))})
    return out


# ============================================================
# 데이터
# ============================================================

def pinned_tickers() -> list[str]:
    return json.loads(PINNED.read_text())["tickers"]


def cmd_prices(_args: argparse.Namespace) -> int:
    """엔진 가격 · ETF · VIX · 월봉을 한 번 받아 고정한다 (이미 있으면 건너뜀)."""
    os.environ["CI"] = "1"   # data.fetch 가 data/cache 에 쓰지도 읽지도 않게 (import 전에)
    from data.fetch import fetch_ohlcv
    import yfinance as yf
    from screener.config import SECTOR_ETFS

    DATA.mkdir(parents=True, exist_ok=True)
    mem = Membership(load_membership(MEMBERSHIP))
    if not PINNED.exists():
        u = bt._pit_universe_tickers(mem, RUN_KW["period"])
        tickers = ["SPY"] + [t for t in u if t != "SPY"][: int(RUN_KW["max_tickers"])]
        PINNED.write_text(json.dumps({"made": str(date.today()), "tickers": tickers}))
    tickers = pinned_tickers()
    if not MAIN_PX.exists():
        fetch_ohlcv(tickers, period=RUN_KW["period"]).to_parquet(MAIN_PX)
    if not ETF_PX.exists():
        main_cols = set(pd.read_parquet(MAIN_PX).columns.get_level_values(0))
        etfs = sorted((set(SECTOR_ETFS.values()) | {"RSP", "QQQ", "IWM", "^VIX"}) - main_cols)
        fetch_ohlcv(etfs, period=RUN_KW["period"]).to_parquet(ETF_PX)
    if not MONTHLY_PX.exists():
        tk = sorted({t.replace(".", "-") for t in mem.union_between("2000-01-01", str(date.today()))} | {"SPY"})
        frames = []
        for i in range(0, len(tk), 100):
            d = yf.download(tk[i:i + 100], period="max", interval="1mo", auto_adjust=True, progress=False,
                            threads=True, group_by="column")
            frames.append(d["Close"])
            time.sleep(2)
        px = pd.concat(frames, axis=1, sort=True)
        px.loc[:, ~px.columns.duplicated()].to_parquet(MONTHLY_PX)
    print(f"[prices] {DATA}: 종목 {len(tickers)} · 일봉 {MAIN_PX.exists()} · ETF {ETF_PX.exists()} · 월봉 {MONTHLY_PX.exists()}")
    return 0


@dataclass
class GateData:
    """관문 판단에 쓰는 표 (워커마다 한 번 읽는다)."""

    month_ends: list[str]
    pools: dict[str, frozenset[str]]
    vix: pd.Series
    monthly: pd.DataFrame
    members: Membership
    next_day: dict[str, str]
    _season: dict[tuple[int, int], pd.Series] = field(default_factory=dict)

    _pool_memo: dict[str, frozenset[str]] = field(default_factory=dict)

    def pool_on(self, day: str) -> frozenset[str]:
        if day not in self._pool_memo:
            m = month_end_before(self.month_ends, day)
            self._pool_memo[day] = self.pools.get(m, frozenset()) if m else frozenset()
        return self._pool_memo[day]

    def vix_on(self, day: str) -> float:
        v = self.vix.loc[:pd.Timestamp(day)]
        return float(v.iloc[-1]) if not v.empty else float("nan")

    def season_on(self, day: str, tickers: Sequence[str]) -> dict[str, bool]:
        entry = self.next_day.get(day, day)
        y, m = int(entry[:4]), int(entry[5:7])
        if (y, m) not in self._season:
            self._season[(y, m)] = season_scores(self.monthly, y, m)
        mem = {t.replace(".", "-") for t in self.members.on(day)}
        return season_pass(self._season[(y, m)], mem, tickers)


_GATES: GateData | None = None
_MAIN: pd.DataFrame | None = None
_ETF: pd.DataFrame | None = None
_CLOSEFILL: pd.DataFrame | None = None


def gates() -> GateData:
    global _GATES
    if _GATES is None:
        ev = pickle.loads(ANALYST_EVAL.read_bytes())
        months = sorted(ev["months"])
        pools = {m: frozenset(ev["months"][m]["U"]["A"]["pool_q"]) for m in months}
        etf = _etf()
        main = _main()
        days = [f"{d:%Y-%m-%d}" for d in pd.to_datetime(main.index)]
        nxt = {d: days[i + 1] for i, d in enumerate(days[:-1])}
        monthly = pd.read_parquet(MONTHLY_PX)
        monthly.index = pd.to_datetime(monthly.index)
        monthly = monthly.loc[:"2025-12-31"]
        _GATES = GateData(months, pools, etf[("^VIX", "Close")].dropna(), monthly,
                          Membership(load_membership(MEMBERSHIP)), nxt)
    return _GATES


def _main() -> pd.DataFrame:
    global _MAIN
    if _MAIN is None:
        _MAIN = pd.read_parquet(MAIN_PX)
    return _MAIN


def _etf() -> pd.DataFrame:
    global _ETF
    if _ETF is None:
        _ETF = pd.read_parquet(ETF_PX)
    return _ETF


def frozen_fetch(tickers: list[str], period: str = "1y", force_download: bool = False, *,
                 close_fill: bool = False) -> pd.DataFrame:
    """고정 가격만 읽는다 (내려받지 않음). 엔진 종목 목록이면 일봉 전체, 섹터 ETF 면 그 열만."""
    global _CLOSEFILL
    main = _main()
    have = set(main.columns.get_level_values(0))
    if set(tickers) <= have | set(pinned_tickers()):
        if close_fill:
            if _CLOSEFILL is None:
                _CLOSEFILL = close_fill_frame(main)
            return _CLOSEFILL
        return main
    etf = _etf()
    cols = [t for t in tickers if t in set(etf.columns.get_level_values(0))]
    if len(cols) < len(tickers):
        raise SystemExit(f"고정 가격에 없는 종목: {sorted(set(tickers) - set(cols))[:10]}")
    sub = etf[cols].copy()
    # 엔진(_prepare_price_map)은 columns.levels[0] 을 돈다 — 안 고른 종목 레벨이 남으면 KeyError → 섹터 ETF 없이 진행된다
    sub.columns = sub.columns.remove_unused_levels()
    return sub


def _no_chart(*_a: Any, **_k: Any) -> dict[str, Any]:
    raise SystemExit("피처 캐시가 안 맞아 차트 가격을 찾는다 — 몇 시간 재계산을 막으려고 멈춤 (rename_feature_cache 확인)")


def check_feature_key() -> str:
    """지금 코드 · 고정 종목 목록의 피처 캐시 키가 FEATURE_KEY 와 같은지."""
    tickers = pinned_tickers()
    key = ",".join(sorted(tickers)) + "|" + RUN_KW["period"] + f"|fund=0|code={bt._code_hash()}"
    got = hashlib.md5(key.encode()).hexdigest()[:12]
    if got != FEATURE_KEY:
        raise SystemExit(f"피처 캐시 키 {got} ≠ {FEATURE_KEY} — 실행하면 몇 시간 재계산이라 멈춘다")
    return got


# ============================================================
# 엔진 실행
# ============================================================

@dataclass(frozen=True)
class Spec:
    """엔진 실행 한 번의 설정."""

    key: str
    sizing: str = "equal_fixed"
    gate: str = "none"       # none | qgate | vixb | season | random
    seed: int = 0
    rate: float = float("nan")
    fills: str = "open"      # open = 엔진 기본(다음 날 시가) · close = 신호 날 종가 (실전과 같게)
    cost: float | None = None
    exits: str = "pt1"       # pt1 | windemo
    record: bool = False     # 후보 패널 기록


@dataclass
class Ctx:
    spec: Spec
    date: pd.Timestamp | None = None
    panel: list[tuple[str, str, float, str, str, str]] = field(default_factory=list)
    gate_seen: int = 0
    gate_kept: int = 0


@dataclass
class RunResult:
    key: str
    equity: pd.Series
    trades: list[dict[str, Any]]
    summary: dict[str, Any]
    panel: list[tuple[str, str, float, str, str, str]]
    gate_seen: int
    gate_kept: int
    seconds: float
    rss_gb: float


_ORIG = {name: getattr(bt, name) for name in (
    "select_top_candidates", "_compute_ranked_snapshot", "fetch_ohlcv", "_pit_universe_tickers", "fetch_chart_prices")}
_ORIG_COST = bt.BACKTEST_COST_PER_SIDE
_SNAP: dict[pd.Timestamp, pd.DataFrame] | None = None


def _enable_snapshot_cache() -> None:
    """워커 안에서 날짜별 후보표를 실행끼리 재사용 (후보표는 날짜 · 가격 · 피처로만 정해지고 보유와 무관)."""
    global _SNAP
    _SNAP = {}


def _gate_mask(spec: Spec, df: pd.DataFrame, day: str) -> pd.Series:
    """관문을 통과한 행 (지수 행 SPY · QQQ · IWM 은 레짐 판단용으로 늘 남긴다)."""
    tk = df["티커"].astype(str)
    keep_idx = tk.isin(INDEX_ROWS)
    if spec.gate == "qgate":
        pool = gates().pool_on(day)
        ok = tk.isin(pool)
    elif spec.gate == "season":
        flags = gates().season_on(day, list(tk))
        ok = tk.map(flags).fillna(False).astype(bool)
    elif spec.gate == "random":
        ok = tk.map(lambda t: stable_uniform(spec.seed, day, t) < spec.rate).astype(bool)
    else:
        ok = pd.Series(True, index=df.index)
    return ok | keep_idx


def _record(ctx: Ctx, df: pd.DataFrame, day: str) -> None:
    """그날 PT-1 이 살 수 있었던 후보 전부 (보유 없음으로 한 번 더 골라 CCS 문턱을 넘은 것)."""
    import paper_trading.candidate_selector as cs
    _picks, dbg = _ORIG["select_top_candidates"](df, [], k=1)
    regime = str(dbg.get("regime", ""))
    min_ccs = cs.CANDIDATE_CCS_MIN_BEAR if regime == "bear" else cs.CANDIDATE_CCS_MIN_NORMAL
    for tk, s in (dbg.get("all_scores") or {}).items():
        if float(s["ccs"]) >= min_ccs:
            ctx.panel.append((day, str(tk), float(s["ccs"]), str(s["strategy"]), str(s["sector"]), regime))


@contextlib.contextmanager
def _patched(ctx: Ctx) -> Iterator[None]:
    spec = ctx.spec
    pinned = pinned_tickers()
    bt.fetch_ohlcv = lambda tickers, period="1y", force_download=False: frozen_fetch(
        tickers, period, force_download, close_fill=(spec.fills == "close"))
    bt.fetch_chart_prices = _no_chart
    bt._pit_universe_tickers = lambda membership, period: list(pinned)

    def snapshot(*args: Any, **kw: Any) -> pd.DataFrame:
        ctx.date = pd.Timestamp(args[1])
        if _SNAP is None:
            return _ORIG["_compute_ranked_snapshot"](*args, **kw)
        hit = _SNAP.get(ctx.date)
        if hit is None:
            hit = _ORIG["_compute_ranked_snapshot"](*args, **kw)
            _SNAP[ctx.date] = hit.copy()
            return hit
        return hit.copy()

    def select(df: pd.DataFrame, holdings: list[dict[str, Any]], k: int = 1):
        day = f"{ctx.date:%Y-%m-%d}"
        if spec.record:
            _record(ctx, df, day)
        if spec.gate in ("qgate", "season", "random") and "티커" in df.columns:
            mask = _gate_mask(spec, df, day)
            n_cand = int((~df["티커"].astype(str).isin(INDEX_ROWS)).sum())
            ctx.gate_seen += n_cand
            ctx.gate_kept += int(mask.sum()) - (len(df) - n_cand)
            df = df[mask]
        if spec.gate == "vixb" and not (gates().vix_on(day) >= VIX_FEAR):
            with config_overrides({"CANDIDATE_ALLOWED_STRATEGIES": ["모멘텀"]}):
                return _ORIG["select_top_candidates"](df, holdings, k=k)
        return _ORIG["select_top_candidates"](df, holdings, k=k)

    bt._compute_ranked_snapshot = snapshot
    bt.select_top_candidates = select
    if spec.cost is not None:
        bt.BACKTEST_COST_PER_SIDE = spec.cost
    overrides: dict[str, Any] = {"PT1_SIZING": spec.sizing}
    if spec.exits == "windemo":
        overrides["EXIT_PARAMS"] = {"바닥반등": dict(WINDEMO_EXIT), "모멘텀": dict(WINDEMO_EXIT)}
        overrides["EXIT_PARAMS_DEFAULT"] = dict(WINDEMO_EXIT)
    try:
        with config_overrides(overrides):
            yield
    finally:
        for name, fn in _ORIG.items():
            setattr(bt, name, fn)
        bt.BACKTEST_COST_PER_SIDE = _ORIG_COST


def run_spec(spec: Spec) -> RunResult:
    """엔진 한 번 (워커에서도). 출력은 버린다."""
    ctx = Ctx(spec)
    t0 = time.time()
    with _patched(ctx), contextlib.redirect_stdout(io.StringIO()):
        res = bt.run_paper_trading_backtest(**RUN_KW)
    eq = res["equity_curve"].dropna()
    eq.index = pd.to_datetime(eq.index)
    trades = [{k: v for k, v in t.items() if k != "entry_features"} for t in res["trades"]]
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024 ** 3
    return RunResult(spec.key, eq, trades, res["summary"], ctx.panel, ctx.gate_seen, ctx.gate_kept,
                     time.time() - t0, rss)


def run_many(specs: Sequence[Spec], workers: int, label: str) -> dict[str, RunResult]:
    print(f"===== 엔진 {label}: {len(specs)}회 (동시 {workers})", flush=True)
    out: dict[str, RunResult] = {}
    if workers <= 1:
        _enable_snapshot_cache()
        for i, s in enumerate(specs, 1):
            out[s.key] = run_spec(s)
            _progress(label, out[s.key], i, len(specs))
        return out
    with ProcessPoolExecutor(max_workers=workers, initializer=_enable_snapshot_cache) as ex:
        futs = {ex.submit(run_spec, s): s.key for s in specs}
        for i, fut in enumerate(as_completed(futs), 1):
            r = fut.result()
            out[r.key] = r
            _progress(label, r, i, len(specs))
    return out


def _progress(label: str, r: RunResult, i: int, n: int) -> None:
    """진행 표시 — 성과 숫자는 찍지 않는다 (판정 전에 결과를 보고 고치지 않게)."""
    print(f"  [{label}] {r.key} 완료 · 거래 {len(r.trades)} · {r.seconds:.0f}초 · 메모리 {r.rss_gb:.1f}GB "
          f"[{i}/{n}]", flush=True)


def main_specs() -> list[Spec]:
    return [
        Spec("BASE-L", record=True),
        Spec("BASE", sizing="equal"),
        Spec("COST3", cost=COST_REAL),
        Spec("CLOSEFILL", fills="close"),
        Spec("WINDEMO", exits="windemo"),
        Spec("T1", gate="qgate"),
        Spec("T2", gate="vixb"),
        Spec("T3", gate="season"),
    ]


def placebo_specs(rates: Mapping[str, float]) -> list[Spec]:
    return [Spec(f"{t}-R{s}", gate="random", seed=1000 * (i + 1) + s, rate=rates[t])
            for i, t in enumerate(("T1", "T3")) for s in PLACEBO_SEEDS]


# ============================================================
# 후보 패널
# ============================================================

def build_panel(rows: Sequence[tuple[str, str, float, str, str, str]]) -> pd.DataFrame:
    """후보 기록 → 다음 날 시가 매수 · h 거래일 뒤 시가 매도 수익률 · SPY 같은 구간 · 관문 표시."""
    main = _main()
    opens = main.xs("Open", axis=1, level=1)
    closes = main.xs("Close", axis=1, level=1)
    days = [f"{d:%Y-%m-%d}" for d in pd.to_datetime(opens.index)]
    pos = {d: i for i, d in enumerate(days)}
    o = opens.to_numpy(dtype=float)
    col = {t: j for j, t in enumerate(opens.columns)}
    spy_j = col["SPY"]
    p = pd.DataFrame(rows, columns=["day", "ticker", "ccs", "strategy", "sector", "regime"])
    p["bottom"] = p["strategy"].str.contains("바닥반등")
    i0 = p["day"].map(pos).to_numpy()
    j = p["ticker"].map(col).fillna(-1).astype(int).to_numpy()
    last = max(i for d, i in pos.items() if d <= RUN_KW["end_date"])   # 개발 구간 밖(홀드아웃) 가격은 안 쓴다
    for h in HORIZONS:
        e, x = i0 + 1, i0 + 1 + h
        ok = (x <= last) & (j >= 0)
        r = np.full(len(p), np.nan)
        s = np.full(len(p), np.nan)
        r[ok] = o[x[ok], j[ok]] / o[e[ok], j[ok]] - 1
        s[ok] = o[x[ok], spy_j] / o[e[ok], spy_j] - 1
        p[f"r{h}"] = r
        p[f"x{h}"] = r - s
    # 1년 베타 (참고: 공포 때 초과수익이 베타 때문인지)
    rets = closes.pct_change(fill_method=None)
    spy_r = rets["SPY"]
    cov = rets.rolling(252, min_periods=126).cov(spy_r)
    var = spy_r.rolling(252, min_periods=126).var()
    beta = cov.div(var, axis=0).to_numpy(dtype=float)
    b = np.full(len(p), np.nan)
    okb = j >= 0
    b[okb] = beta[i0[okb], j[okb]]
    p["beta"] = b
    sp = np.full(len(p), np.nan)
    e, x = i0 + 1, i0 + 1 + H_MAIN
    ok = x <= last
    sp[ok] = o[x[ok], spy_j] / o[e[ok], spy_j] - 1
    p[f"xb{H_MAIN}"] = p[f"r{H_MAIN}"] - p["beta"] * sp
    g = gates()
    p["q_pass"] = [t in g.pool_on(d) for d, t in zip(p["day"], p["ticker"])]
    p["vix"] = [g.vix_on(d) for d in p["day"]]
    p["fear"] = p["vix"] >= VIX_FEAR
    flags: dict[tuple[str, str], bool] = {}
    for d, grp in p.groupby("day"):
        f = g.season_on(str(d), list(grp["ticker"]))
        flags.update({(str(d), t): v for t, v in f.items()})
    p["s_pass"] = [flags[(d, t)] for d, t in zip(p["day"], p["ticker"])]
    return p


# ============================================================
# 판정
# ============================================================

def _daily(eq: pd.Series) -> pd.Series:
    return eq.pct_change().dropna()


def engine_vs(a: RunResult, b: RunResult) -> dict[str, float]:
    ra, rb = _daily(a.equity), _daily(b.equity)
    idx = ra.index.intersection(rb.index)
    return paired_bootstrap(list(ra.loc[idx]), list(rb.loc[idx]), block=20, n_boot=N_BOOT)


def candidate_tests(p: pd.DataFrame) -> dict[str, dict[str, Any]]:
    """주 판정 숫자 (h=10) + 참고 지평 (h=5 · 21)."""
    out: dict[str, dict[str, Any]] = {}
    for t, flag in (("T1", "q_pass"), ("T3", "s_pass")):
        res: dict[str, Any] = {"flag": flag, "pass_rate": float(p[flag].mean())}
        for h in HORIZONS:
            d = same_day_diff(p, flag, f"x{h}")
            res[f"h{h}"] = {"diff": float(d.mean()) if len(d) else float("nan"),
                            "t": nw_tstat(d, max(NW_LAG[t], h - 1)), "days": int(len(d)),
                            "pass_mean": float(p.loc[p[flag], f"x{h}"].mean()),
                            "fail_mean": float(p.loc[~p[flag], f"x{h}"].mean()),
                            "pass_hit": float((p.loc[p[flag], f"x{h}"] > 0).mean()),
                            "fail_hit": float((p.loc[~p[flag], f"x{h}"] > 0).mean())}
        out[t] = res
    bot = p[p["bottom"]]
    res2: dict[str, Any] = {"fear_share": float(bot["fear"].mean())}
    for h in HORIZONS:
        y = bot.groupby("day")[f"x{h}"].mean()
        fear = bot.groupby("day")["fear"].first().reindex(y.index)
        b, tt, n = hac_slope_t(y.to_numpy(), fear.astype(float).to_numpy(), max(NW_LAG["T2"], h - 1))
        res2[f"h{h}"] = {"diff": b, "t": tt, "days": n,
                         "fear_mean": float(bot.loc[bot["fear"], f"x{h}"].mean()),
                         "calm_mean": float(bot.loc[~bot["fear"], f"x{h}"].mean()),
                         "fear_days": int(fear.sum()), "fear_hit": float((bot.loc[bot["fear"], f"x{h}"] > 0).mean()),
                         "calm_hit": float((bot.loc[~bot["fear"], f"x{h}"] > 0).mean())}
    yb = bot.groupby("day")[f"xb{H_MAIN}"].mean()
    fb = bot.groupby("day")["fear"].first().reindex(yb.index)
    bb, tb, _ = hac_slope_t(yb.to_numpy(), fb.astype(float).to_numpy(), NW_LAG["T2"])
    res2["beta_adj"] = {"diff": bb, "t": tb}
    mom = p[~p["bottom"]]
    res2["momentum"] = {"fear_mean": float(mom.loc[mom["fear"], f"x{H_MAIN}"].mean()),
                        "calm_mean": float(mom.loc[~mom["fear"], f"x{H_MAIN}"].mean()),
                        "fear_n": int(mom["fear"].sum()), "calm_n": int((~mom["fear"]).sum())}
    out["T2"] = res2
    return out


def judge(t: str, cand: Mapping[str, Any], eng: Mapping[str, float], placebo_pct: float | None) -> str:
    z = cand["h10"]["t"]
    if not eng:
        return "데이터 부족"
    if eng.get("ΔSharpe_상한", 0.0) < 0:
        return "기각"
    if z == z and z <= -Z_BAR:
        return "역효과"
    beats_placebo = placebo_pct is None or placebo_pct >= 0.9
    if z == z and z >= Z_BAR and eng["p_개선아님"] <= P_BAR and beats_placebo:
        return "채택 후보"
    if z == z and z >= Z_BAR:
        return "신호만 (관찰)"
    return "운과 구분 안 됨"


def summarize(runs: Mapping[str, RunResult], panel: pd.DataFrame) -> dict[str, Any]:
    main = _main()
    spy = main[("SPY", "Close")]
    base = runs["BASE-L"]
    res: dict[str, Any] = {"made": datetime.now().strftime("%Y-%m-%d %H:%M"), "runs": {}, "tests": {}}
    for k, r in runs.items():
        res["runs"][k] = {**curve_stats(r.equity, spy), **{f"t_{a}": b for a, b in trade_stats(r.trades).items()},
                          "gate_kept": r.gate_kept / r.gate_seen if r.gate_seen else None}
    sr = spy.loc[base.equity.index].pct_change().dropna()
    res["spy"] = {"sharpe": sharpe(list(sr)), "cagr": cagr(list(sr)), "mdd": max_drawdown(list(sr)),
                  "vol": float(sr.std() * math.sqrt(252))}
    for k in ("BASE", "COST3", "CLOSEFILL", "WINDEMO"):
        if k in runs:
            res["runs"][k]["vs_base"] = engine_vs(runs[k], base)
    cand = candidate_tests(panel)
    res["candidates"] = cand
    for t in TESTS:
        eng = engine_vs(runs[t], base) if t in runs else {}
        pct = None
        if t in ("T1", "T3"):
            plc = [engine_vs(runs[k], base)["ΔSharpe"] for k in runs if k.startswith(f"{t}-R")]
            if plc and eng:
                pct = float(np.mean([eng["ΔSharpe"] > x for x in plc]))
                res["runs"][t]["placebo"] = {"deltas": plc, "pct": pct}
        res["tests"][t] = {"engine": eng, "placebo_pct": pct, "verdict": judge(t, cand[t], eng, pct)}
    pool = panel.dropna(subset=[f"x{H_MAIN}"])
    res["pool"] = {"n": int(len(pool)), "days": int(pool["day"].nunique()),
                   "per_day": float(pool.groupby("day").size().mean()),
                   "mean_x": float(pool[f"x{H_MAIN}"].mean()), "mean_r": float(pool[f"r{H_MAIN}"].mean()),
                   "hit": float((pool[f"x{H_MAIN}"] > 0).mean()),
                   "t": nw_tstat(pool.groupby("day")[f"x{H_MAIN}"].mean(), H_MAIN),
                   "bottom_x": float(pool.loc[pool["bottom"], f"x{H_MAIN}"].mean()),
                   "momentum_x": float(pool.loc[~pool["bottom"], f"x{H_MAIN}"].mean())}
    return res


def extras(runs: Mapping[str, RunResult], panel: pd.DataFrame) -> dict[str, Any]:
    """사후 해부 (판정 아님 — 결과를 본 뒤 원인을 설명하려고 잰 숫자)."""
    out: dict[str, Any] = {}
    # T2: 날짜 평균 효과가 어디서 오는지 (그날 바닥반등 후보 수별) · 해마다
    b = panel[panel["bottom"]].dropna(subset=[f"x{H_MAIN}"]).copy()
    d = b.groupby("day").agg(x=(f"x{H_MAIN}", "mean"), n=(f"x{H_MAIN}", "size"), fear=("fear", "first"))
    buckets = pd.cut(d["n"], [0, 1, 3, 10, 10_000], labels=["1개", "2~3개", "4~10개", "11개+"])
    out["t2_by_count"] = {str(k): {"days": int(len(g)), "mean": float(g["x"].mean())}
                          for k, g in d[d["fear"]].groupby(buckets[d["fear"]], observed=True)}
    b["yr"] = b["day"].str[:4]
    yr = b.groupby(["yr", "fear"])[f"x{H_MAIN}"].agg(["size", "mean"])
    out["t2_years"] = {f"{y}|{'공포' if f else '평소'}": {"n": int(r["size"]), "mean": float(r["mean"])}
                       for (y, f), r in yr.iterrows()}
    calm = yr.xs(False, level="fear")["mean"]
    out["t2_calm_neg_years"] = [int((calm < 0).sum()), int(calm.size)]
    lo = []
    dd = d.reset_index()
    dd["yr"] = dd["day"].str[:4]
    for y in sorted(dd["yr"].unique()):
        s = dd[dd["yr"] != y]
        bb, tt, _ = hac_slope_t(s["x"].to_numpy(), s["fear"].astype(float).to_numpy(), NW_LAG["T2"])
        lo.append({"drop": y, "diff": bb, "t": tt})
    out["t2_leave_year"] = lo
    out["t2_cand_level"] = {"fear": float(b.loc[b["fear"], f"x{H_MAIN}"].mean()),
                            "calm": float(b.loc[~b["fear"], f"x{H_MAIN}"].mean())}
    # 종가 체결 효과 중 '같은 거래'에서 생기는 몫 (BASE-L 거래의 매수 · 매도 밤사이 갭)
    main = _main()
    o, c = main.xs("Open", axis=1, level=1), main.xs("Close", axis=1, level=1)
    pos = {f"{x:%Y-%m-%d}": i for i, x in enumerate(pd.to_datetime(o.index))}
    eg, xg = [], []
    for t in runs["BASE-L"].trades:
        i, j = pos.get(t["entry_date"]), pos.get(t["exit_date"])
        if i is None or j is None or i < 1 or j < 1 or str(t["exit_reason"]).startswith("기간종료"):
            continue
        eg.append(float(o[t["ticker"]].iloc[i] / c[t["ticker"]].iloc[i - 1] - 1))
        xg.append(float(o[t["ticker"]].iloc[j] / c[t["ticker"]].iloc[j - 1] - 1))
    out["fill_gap"] = {"entry": float(np.nanmean(eg)), "exit": float(np.nanmean(xg)),
                       "per_trade": float(np.nanmean(np.array(eg) - np.array(xg))), "n": len(eg)}
    # 매도 이유별 그 뒤 20일 (BASE-L)
    tr = pd.DataFrame(runs["BASE-L"].trades)
    tr["why"] = tr["exit_reason"].str.replace(r"\(.*\)", "", regex=True).str.replace(r"→.*", "", regex=True).str.strip()
    g = tr.groupby("why").agg(n=("return_pct", "size"), mean=("return_pct", "mean"),
                              post20=("post_exit_return_20d", "mean"))
    out["exit_reasons"] = {k: {"n": int(r["n"]), "mean": float(r["mean"]), "post20": float(r["post20"])}
                           for k, r in g.iterrows()}
    return out


def cmd_run(args: argparse.Namespace) -> int:
    check_feature_key()
    gates()   # 워커 전에 표가 읽히는지 확인
    runs = run_many(main_specs(), args.workers, "본실행")
    panel = build_panel(runs["BASE-L"].panel)
    panel.to_parquet(PANEL)
    rates = {"T1": float(panel["q_pass"].mean()), "T3": float(panel["s_pass"].mean())}
    print(f"[run] 후보 {len(panel):,}건 · 관문 통과율 T1 {rates['T1']:.1%} · T3 {rates['T3']:.1%}", flush=True)
    runs.update(run_many(placebo_specs(rates), args.workers, "무작위 관문"))
    RUNS.write_bytes(pickle.dumps(runs))
    print(f"[run] 저장: {RUNS} · {PANEL}", flush=True)
    return 0


# ============================================================
# 리포트
# ============================================================

def _pct(v: Any, d: int = 1, sign: bool = True) -> str:
    if v is None or not isinstance(v, (int, float)) or v != v:
        return "—"
    return f"{v * 100:+.{d}f}%" if sign else f"{v * 100:.{d}f}%"


def _f(v: Any, d: int = 2) -> str:
    if v is None or not isinstance(v, (int, float)) or v != v:
        return "—"
    return f"{v:+.{d}f}"


def _ci(e: Mapping[str, float]) -> str:
    if not e:
        return "—"
    return f"{e['ΔSharpe']:+.2f} [{e['ΔSharpe_하한']:+.2f}, {e['ΔSharpe_상한']:+.2f}] · p {e['p_개선아님']:.3f}"


def live_check() -> dict[str, Any]:
    """실전 66건에 관문을 대 보기 (참고 — 표본이 작고 홀드아웃 구간이라 판정에 쓰지 않는다)."""
    import subprocess
    raw = subprocess.run(["git", "show", LIVE_TRADES_REF], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    tr = pd.DataFrame(json.loads(raw))
    ev = pickle.loads(ANALYST_EVAL.read_bytes())
    months = sorted(ev["months"])
    out = []
    vix_live = None
    try:
        import yfinance as yf
        vix_live = yf.download("^VIX", start="2026-03-01", progress=False, auto_adjust=True)["Close"].squeeze()
    except Exception:  # noqa: BLE001
        vix_live = None
    for _, t in tr.iterrows():
        m = month_end_before(months, str(t["entry_date"]))
        u = ev["months"][m]["U"] if m else {}
        q = t["ticker"] in set(u.get("A", {}).get("pool_q", [])) | set(u.get("B", {}).get("pool_q", []))
        v = float(vix_live.loc[:pd.Timestamp(t["entry_date"])].iloc[-1]) if vix_live is not None else float("nan")
        out.append({"ticker": t["ticker"], "ret": float(t["return_pct"]), "q": q, "vix": v,
                    "bottom": "바닥반등" in str(t["strategy"])})
    df = pd.DataFrame(out)
    res = {"n": len(df), "q_n": int(df["q"].sum()), "q_mean": float(df.loc[df["q"], "ret"].mean()),
           "nq_mean": float(df.loc[~df["q"], "ret"].mean()),
           "vix_max": float(df["vix"].max()), "fear_n": int((df["vix"] >= VIX_FEAR).sum()),
           "bottom_calm_mean": float(df.loc[df["bottom"] & (df["vix"] < VIX_FEAR), "ret"].mean()),
           "q_tickers": sorted(df.loc[df["q"], "ticker"].unique().tolist())}
    return res


def report_md(res: Mapping[str, Any]) -> str:
    R, S, C = res["runs"], res["spy"], res["candidates"]
    L: list[str] = []
    a = L.append
    a("# PT-1 재설계 연구 (pt1_rebuild_v1) — 2016-01-04 ~ 2025-09-30")
    a("")
    a(f"- 사전 등록: TRIAL_LOG family `{FAMILY}`, 판정 {N_TESTS}건 → Bonferroni |z| ≥ {Z_BAR:.2f} · 계좌 p ≤ {P_BAR:.4f}"
      f" · 누적 시도 {total_trials():,}건")
    a("- 엔진: PT-1 10년 PIT S&P 500 · $5,000 · 편도 0.1% · 10년 피처 캐시 그대로(읽기만) · 가격은 2026-11-28 에 받아 고정")
    a("- 기준 BASE-L = 지금 규칙 + 실거래 $5,000 계좌와 같은 회계(equal_fixed)")
    b = R.get("BASE", {})
    a(f"- 재현 확인: BASE(옛 회계) = 거래 {b.get('t_n', '—')} · Sharpe {b.get('sharpe', float('nan')):.2f} — 10-28 기록(616 · 0.46)과 같아야 한다."
      " 가격은 11-28 에 새로 받았다 (옛 캐시는 11-03 정리 때 지움, 야후에서 상장폐지 7종목 TWTR · MXIM · AET · AABA · LVLT · GMCR · DRE 는 안 내려옴).")
    a(f"- 실행 {res['made']} ET")
    a("")
    a("## 1. 한눈에 보기 — 계좌 (엔진 10년)")
    a("")
    a("| 실행 | Sharpe | CAGR | MDD | 변동성 | 거래 | 연 거래 | 승률 | 거래 평균 | BASE-L 대비 ΔSharpe [95%] · p |")
    a("|---|---|---|---|---|---|---|---|---|---|")
    a(f"| SPY 보유 | {S['sharpe']:.2f} | {_pct(S['cagr'])} | {_pct(S['mdd'])} | {_pct(S['vol'], sign=False)} | | | | | |")
    for k in ("BASE-L", "BASE", "COST3", "CLOSEFILL", "WINDEMO", "T1", "T2", "T3"):
        if k not in R:
            continue
        r = R[k]
        vs = r.get("vs_base") or (res["tests"].get(k, {}).get("engine") if k in res["tests"] else None)
        a(f"| {NAMES[k]} | {r['sharpe']:.2f} | {_pct(r['cagr'])} | {_pct(r['mdd'])} | {_pct(r['vol'], sign=False)} | "
          f"{r.get('t_n', 0)} | {r.get('t_per_year', float('nan')):.0f} | {_pct(r.get('t_win'), 0, False)} | "
          f"{_pct(r.get('t_mean'), 2)} | {_ci(vs) if vs else '기준'} |")
    a("")
    a("## 2. 판정 3건")
    a("")
    a("| 시험 | 후보 단위: 통과 − 불통과 (10일 초과수익) | z | 계좌 ΔSharpe [95%] · p | 무작위 관문 대비 | 판정 |")
    a("|---|---|---|---|---|---|")
    for t in TESTS:
        c = C[t]["h10"]
        e = res["tests"][t]["engine"]
        pct = res["tests"][t]["placebo_pct"]
        a(f"| {NAMES[t]} | {_pct(c['diff'], 2)} ({c['days']}일) | {_f(c['t'])} | {_ci(e)} | "
          f"{'—' if pct is None else f'{pct * 100:.0f}% 를 이김'} | **{res['tests'][t]['verdict']}** |")
    a("")
    t1, t3, t2 = C["T1"], C["T3"], C["T2"]
    a("### 후보 단위 자세히 (매일 PT-1 이 살 수 있던 후보 전부, 다음 날 시가 → h거래일 뒤 시가, SPY 같은 구간 대비)")
    a("")
    P = res["pool"]
    a(f"- 후보 전체: {P['n']:,}건 · {P['days']:,}일 · 하루 평균 {P['per_day']:.1f}개 · 10일 초과수익 평균 {_pct(P['mean_x'], 2)}"
      f" (비용 전, t {P['t']:+.2f}) · SPY 이긴 비율 {_pct(P['hit'], 0, False)} · 바닥반등 {_pct(P['bottom_x'], 2)} · 모멘텀 {_pct(P['momentum_x'], 2)}")
    a(f"  → 왕복 비용 {ROUND_TRIP * 100:.1f}% 를 빼면 {_pct(P['mean_x'] - ROUND_TRIP, 2)} — PT-1 이 고르는 후보 묶음 자체가 SPY 를 못 이긴다.")
    a("")
    a("| 시험 | 지평 | 통과 평균 | 불통과 평균 | 통과 SPY 이긴 비율 | 불통과 SPY 이긴 비율 | 같은 날 차이 | t (NW) | 날 수 |")
    a("|---|---|---|---|---|---|---|---|---|")
    for t, c in (("T1", t1), ("T3", t3)):
        for h in HORIZONS:
            x = c[f"h{h}"]
            a(f"| {t} (통과율 {_pct(c['pass_rate'], 0, False)}) | {h}일 | {_pct(x['pass_mean'], 2)} | {_pct(x['fail_mean'], 2)} | "
              f"{_pct(x['pass_hit'], 0, False)} | {_pct(x['fail_hit'], 0, False)} | {_pct(x['diff'], 2)} | {_f(x['t'])} | {x['days']} |")
    a("")
    a("| T2 바닥반등 | 지평 | 공포(VIX ≥ 25) 평균 | 평소 평균 | 공포 SPY 이긴 비율 | 평소 SPY 이긴 비율 | 차이 | t (NW 21) | 공포 날 수 |")
    a("|---|---|---|---|---|---|---|---|---|")
    for h in HORIZONS:
        x = t2[f"h{h}"]
        a(f"| 바닥반등 후보 (공포 비중 {_pct(t2['fear_share'], 0, False)}) | {h}일 | {_pct(x['fear_mean'], 2)} | {_pct(x['calm_mean'], 2)} | "
          f"{_pct(x['fear_hit'], 0, False)} | {_pct(x['calm_hit'], 0, False)} | {_pct(x['diff'], 2)} | {_f(x['t'])} | {x['fear_days']} |")
    a("")
    m = t2["momentum"]
    a(f"- 참고: 1년 베타를 뺀 10일 초과수익으로 다시 재면 공포 − 평소 {_pct(t2['beta_adj']['diff'], 2)} (t {_f(t2['beta_adj']['t'])})."
      f" 모멘텀 후보는 공포 {_pct(m['fear_mean'], 2)} ({m['fear_n']}건) · 평소 {_pct(m['calm_mean'], 2)} ({m['calm_n']}건).")
    a("")
    a("## 3. 참고 실행이 보여 주는 것")
    a("")
    for k, why in (("COST3", "비용을 S&P 대형주 현실값(편도 0.03%)으로 낮추면"),
                   ("CLOSEFILL", "실전처럼 신호 날 종가에 사고팔면"),
                   ("WINDEMO", "목표가를 +3% 로 낮추고 손절을 −20% 로 넓히면"),
                   ("BASE", "옛 회계(약세장에 한 종목에 몰빵)로 돌리면")):
        if k in R:
            r = R[k]
            a(f"- {why}: 승률 {_pct(r.get('t_win'), 0, False)} · 거래 평균 {_pct(r.get('t_mean'), 2)} · CAGR {_pct(r['cagr'])}"
              f" · Sharpe {r['sharpe']:.2f} (BASE-L: 승률 {_pct(R['BASE-L'].get('t_win'), 0, False)} · CAGR {_pct(R['BASE-L']['cagr'])}"
              f" · Sharpe {R['BASE-L']['sharpe']:.2f})")
    a("- 읽는 법: COST3 는 거래가 같고 비용만 달라 차이가 그대로 비용 몫이다. CLOSEFILL · WINDEMO 는 거래 자체가 달라져 3종목 계좌의"
      " 경로 차이가 크다 — 같은 규칙도 순서만 바꾸면 CAGR 이 +1.9% ~ +18.4% 로 흩어진다(ccs_placebo_10y). 그래서 WINDEMO 의 수익 차이는"
      " 유의하지 않고(위 p), 보여 주는 것은 '승률은 목표가 · 손절 폭으로 정하는 다이얼'이라는 점이다.")
    a("")
    X = res.get("extras")
    if X:
        a("## 3-1. 사후 해부 (판정 아님 — 결과를 본 뒤 원인을 설명하려고 잰 숫자)")
        a("")
        fg = X["fill_gap"]
        a(f"- 종가 체결이 '같은 거래'에서 바꾸는 몫: 매수 밤사이 갭 {_pct(fg['entry'], 3)} · 매도 밤사이 갭 {_pct(fg['exit'], 3)}"
          f" → 거래당 {_pct(fg['per_trade'], 3)} (연 63회 × 1/3 이면 약 {_pct(fg['per_trade'] * 63 / 3, 1)}). CLOSEFILL 계좌의 나머지 차이는"
          " 첫 거래가 달라져 그 뒤 종목이 줄줄이 바뀐 경로 차이다 (ccs_placebo_10y 에서 같은 규칙 · 다른 순서가 CAGR +1.9% ~ +18.4%).")
        a("- 매도 이유별 그 뒤 20거래일 (BASE-L, 같은 기간 SPY 평균 20일 약 +1.2%):")
        for k, r in sorted(X["exit_reasons"].items(), key=lambda kv: -kv[1]["n"]):
            a(f"  - {k} {r['n']}건: 거래 평균 {_pct(r['mean'], 1)} → 판 뒤 20일 {_pct(r['post20'], 1)}")
        cl = X["t2_cand_level"]
        a(f"- T2 의 날짜 평균 효과는 공포일 중 바닥반등 후보가 1개뿐인 날에 몰려 있다: "
          + " · ".join(f"후보 {k} {v['days']}일 평균 {_pct(v['mean'], 2)}" for k, v in X["t2_by_count"].items())
          + f". 후보 단순 평균으로는 공포 {_pct(cl['fear'], 2)} vs 평소 {_pct(cl['calm'], 2)}.")
        neg, tot = X["t2_calm_neg_years"]
        lo = X["t2_leave_year"]
        a(f"- 가장 단단한 부분: 평소(VIX < 25) 바닥반등 후보는 {tot}년 중 {neg}년 SPY 보다 나빴다. 한 해씩 빼고 다시 재도 공포 − 평소 "
          f"{min(r['diff'] for r in lo) * 100:+.2f}% ~ {max(r['diff'] for r in lo) * 100:+.2f}% (t {min(r['t'] for r in lo):.2f} ~ {max(r['t'] for r in lo):.2f}).")
        a("- 그런데 계좌에서는 바닥반등 매매(PT-1 매도 규칙으로 판 결과)가 모멘텀 매매보다 좋았다 → 평소 바닥반등을 막으면 그 자리가"
          " 다른 후보로 채워져 계좌가 나아지지 않았다 (T2 계좌 Sharpe 위 표).")
        a("")
    if res.get("live"):
        lv = res["live"]
        a("## 4. 실전 66건에 대 보기 (참고 — 표본이 작고 홀드아웃 구간)")
        a("")
        a(f"- 분석가 품질 명단(S&P + 시총 $10억 이상 유니버스)에 있던 매수 {lv['q_n']}건 평균 {_pct(lv['q_mean'], 1)} · "
          f"없던 {lv['n'] - lv['q_n']}건 평균 {_pct(lv['nq_mean'], 1)} — 있던 종목: {', '.join(lv['q_tickers']) or '없음'}")
        a(f"- 실전 기간 매수일 VIX 최고 {lv['vix_max']:.1f} · VIX ≥ 25 인 매수 {lv['fear_n']}건 → T2 규칙이었으면 "
          f"평소 바닥반등(평균 {_pct(lv['bottom_calm_mean'], 1)})은 모두 안 샀다")
        a("")
    a("## 한계")
    a("")
    a("- 개발 구간(2016~2025-09)은 지금까지 4,000번 넘는 시험에 쓰였다. 그래서 후보 단위 판정을 주로 하고(표본이 크다), "
      "통과해도 실거래 전에 그림자 추적을 거친다.")
    a("- 상장폐지 종목 일부(위 7개 등)는 가격이 없어 생존 편향이 남는다 — 기준선과 같다.")
    a("- 분석가 품질 명단은 예측 모델 백테스트(11-25 실행, SEC 공시일 기준)를 그대로 읽는다. 금융 · 리츠는 분석가가 평가하지 않아 T1 에서 '없는 쪽'.")
    a("- 계절성 월봉은 지금 상장된 종목만 내려온다 — 사라진 종목은 점수가 없어 '불통과'.")
    return "\n".join(L) + "\n"


def cmd_report(args: argparse.Namespace) -> int:
    runs: dict[str, RunResult] = pickle.loads(RUNS.read_bytes())
    panel = pd.read_parquet(PANEL)
    res = summarize(runs, panel)
    res["extras"] = extras(runs, panel)
    try:
        res["live"] = live_check()
    except Exception as exc:  # noqa: BLE001
        print(f"[report] 실전 대 보기 건너뜀: {exc}")
    RESULTS.write_text(json.dumps(res, ensure_ascii=False, indent=1, default=float))
    REPORT.write_text(report_md(res), encoding="utf-8")
    print(f"[report] {REPORT}")
    if not args.no_log:
        rows = []
        for t in TESTS:
            c = res["candidates"][t]["h10"]
            e = res["tests"][t]["engine"]
            rows.append({"test_id": t, "t": f"{c['t']:.2f}", "판정": res["tests"][t]["verdict"],
                         "메모": f"{NAMES[t]}: 후보 단위 10일 차이 {_pct(c['diff'], 2)} (z {_f(c['t'])}, {c['days']}일); "
                                 f"계좌 Sharpe {res['runs'][t]['sharpe']:.2f} vs BASE-L {res['runs']['BASE-L']['sharpe']:.2f}, "
                                 f"ΔSharpe {_ci(e)}; 무작위 관문 {res['tests'][t]['placebo_pct']}"})
        log_trials(STEP, FAMILY, N_TESTS, rows)
        print("[report] TRIAL_LOG 결과 기록")
    return 0


REGISTRATION = (
    ("T1", "분석가 품질 관문 — 후보가 직전 월말 주니어 품질 5개 통과 명단(S&P, value_v3/monthly_eval.pkl)에 있음 vs 없음. "
           "주 판정 = 후보 단위 같은 날 차이(다음 날 시가→10거래일 뒤 시가, SPY 초과) NW t(10) ≥ 2.39; 보조 = 엔진 계좌 "
           "BASE-L(equal_fixed) 대비 ΔSharpe p ≤ 0.0167 + 같은 통과율 무작위 관문 10개의 90% 이상 → 채택 후보"),
    ("T2", "공포 때만 바닥반등 — 바닥반등 후보의 10일 SPY 초과수익: VIX 종가 ≥ 25 인 날 − 미만인 날 (날짜 평균 회귀, NW 21) ≥ 2.39; "
           "엔진: VIX < 25 이면 바닥반등 후보 제외(CANDIDATE_ALLOWED_STRATEGIES=['모멘텀']), 나머지 규칙 그대로 "
           "(약세장 + VIX < 25 이면 남는 모멘텀 후보를 지금 규칙대로 산다 — 약세장 모멘텀 제외는 '남는 후보가 있을 때만')"),
    ("T3", "같은 달 계절성 — 진입 달과 같은 달의 지난 10년(최소 5년) 평균 월수익률 ≥ 그날 S&P 구성종목 중간값 vs 미만(이력 부족 = 미만). "
           "판정 방식 T1 과 같음 (무작위 관문 포함)"),
)


def cmd_register(_args: argparse.Namespace) -> int:
    if TRIAL_LOG.exists() and FAMILY in TRIAL_LOG.read_text(encoding="utf-8-sig"):
        print(f"[register] {FAMILY} 이미 등록됨")
        return 0
    rows = [{"test_id": "(등록)", "판정": "등록",
             "메모": "PT-1 재설계 3건 (scripts/pt1_rebuild.py). 2016-01-04~2025-09-30, PT-1 엔진 PIT S&P · $5,000 · 편도 0.1%. "
                     "참고(판정 아님): BASE · COST3 · CLOSEFILL · WINDEMO. 판정: 후보 z ≥ 2.39 & 계좌 p ≤ 0.0167 (T1·T3 무작위 관문 90%+) "
                     "→ 채택 후보(그림자 추적 후 실거래), 후보 z 만 → 신호만, z ≤ −2.39 → 역효과, 계좌 상한 < 0 → 기각"}]
    rows += [{"test_id": t, "판정": "등록", "메모": m} for t, m in REGISTRATION]
    log_trials(STEP, FAMILY, N_TESTS, rows)
    print(f"[register] {FAMILY} {N_TESTS}건 등록 · 누적 {total_trials():,}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("prices").set_defaults(fn=cmd_prices)
    sub.add_parser("register").set_defaults(fn=cmd_register)
    r = sub.add_parser("run")
    r.add_argument("--workers", type=int, default=4)
    r.set_defaults(fn=cmd_run)
    rp = sub.add_parser("report")
    rp.add_argument("--no-log", action="store_true")
    rp.set_defaults(fn=cmd_report)
    args = ap.parse_args(argv)
    return int(args.fn(args) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
