#!/usr/bin/env python3
"""1~2달 스윙 연구 (swing_1to2m_v1, 2026-11-28) — 사전 등록 · 판정 시험은 한 번만 실행.

사용자 (2026-11-28, pt1_rebuild 결과를 본 뒤): "(+3% 목표가는) 너무 적다. 나는 스윙트레이딩을 하고 싶다, 1~2달 정도?"

등록 전에 본 것: PT-1 후보 전체(10년 8,300건)를 21 · 42 · 63거래일 들고 있으면 SPY 대비 −0.06% · −0.11% · +0.14%
(SPY 이긴 비율 49%) — 지금 신호는 1~2달 우위가 없고, 길게 들면 비용만 줄어든다. 그래서 1~2달에 맞는 매수 규칙을 시험한다.

시험 4건 (TRIAL_LOG family swing_1to2m_v1, Bonferroni |z| ≥ 2.50 · p ≤ 0.0125):
  SW1 느린 PT-1         그날 PT-1 후보(pt1_rebuild 패널, CCS 문턱 통과)를 CCS 순으로
  SW2 모멘텀 주도주      12-1 모멘텀 그날 S&P 상위 20% · 종가 > 200일선 · 종가 ≥ 52주 최고 종가 × 0.9 — 모멘텀 순
  SW3 모멘텀 눌림목      12-1 모멘텀 상위 20% · 종가 > 200일선 · 최근 21거래일 수익률 < 0 — 모멘텀 순
  SW4 분석가 품질 모멘텀  SW2 중 직전 월말 주니어 분석가 품질 5개 통과(value_v3/monthly_eval.pkl)만 — 모멘텀 순
  공통: 그날 S&P 500 구성종목, 5칸, 신호는 종가 → 다음 날 시가 매수(하루 1개), 42거래일 뒤 시가 매도(손절 · 목표가 없음),
        빈 자리 = 남은 현금 ÷ 빈 칸 (PT-1 $5,000 계좌와 같은 회계), 편도 0.1%. PT-1 엔진이 아닌 이 파일의 단순 시뮬레이터.
  판정:
    신호 = 월말마다 신호 종목 전부를 다음 날 시가에 사서 42거래일 뒤 시가에 판 평균의 SPY 대비 초과수익, NW t(2) ≥ 2.50
    계좌 = 5칸 계좌 Sharpe vs SPY (20일 블록 부트스트랩) · vs PT-1 BASE-L(pt1_rebuild) · vs 무작위 종목 같은 구조 20개
    채택 후보 = 신호 통과 · 계좌 SPY 대비 p ≤ 0.0125 · 무작위 90% 이상 · (SW2 · SW3) 2006~2015 에서도 계좌 Sharpe > SPY 이고 신호 > 0
    SPY와 비슷 · PT-1보다 나음 = SPY 대비 95% 구간이 0 을 포함 · PT-1 대비 p ≤ 0.0125
    기각 = SPY 대비 95% 상한 < 0 · 그 밖 = 운과 구분 안 됨
  참고(판정 아님): 21거래일(1달) 보유판 · 편도 0.03% · 같은 구조 무작위 · 구성종목 동일가중(매일)

확인 구간 2006~2015 는 지금 야후에 남은 종목만 있어 생존 편향이 있다 (사라진 종목 빠짐) — 같은 종목들의 동일가중과도 비교한다.

  run       시뮬레이션 전부 → data/research/swing/results.json
  report    리포트 docs/quant_improvement/tier3/SWING_1TO2M.md · TRIAL_LOG (--no-log)
  register  TRIAL_LOG 사전 등록

사용: PYTHONPATH=.:src python scripts/swing_research.py register | run | report
연구 전용 — 실거래 · 점수 · 사이트와 무관.
"""

from __future__ import annotations

import argparse
import json
import math
import pickle
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from paper_trading.evaluation import cagr, max_drawdown, paired_bootstrap, sharpe  # noqa: E402
from paper_trading.universe import Membership, load_membership  # noqa: E402
from research_utils import TIER3_DIR, TRIAL_LOG, bonferroni_z, log_trials, nw_tstat, total_trials  # noqa: E402

import pt1_rebuild as pr  # noqa: E402  (PT-1 패널 · 분석가 명단 · 고정 가격)

FAMILY = "swing_1to2m_v1"
STEP = "swing"
DATA = ROOT / "data" / "research" / "swing"
EARLY_PX = DATA / "ohlcv_2004_2016.parquet"
RESULTS = DATA / "results.json"
REPORT = TIER3_DIR / "SWING_1TO2M.md"
MEMBERSHIP = ROOT / "data" / "universe" / "sp500_membership.csv"

DEV = ("2016-01-04", "2025-09-30")
FRESH = ("2006-01-03", "2015-12-31")
TESTS = ("SW1", "SW2", "SW3", "SW4")
FRESH_TESTS = ("SW2", "SW3")
N_TESTS = len(TESTS)
Z_BAR = bonferroni_z(N_TESTS)      # 2.50
P_BAR = 0.05 / N_TESTS             # 0.0125
SLOTS = 5
HOLD = 42
HOLD_ALT = 21
COST = 0.001
COST_REAL = 0.0003
MAX_BUYS = 1
CAPITAL = 5000.0
MOM_TOP = 0.8          # 상위 20%
NEAR_HIGH = 0.9
N_RAND = 20
N_BOOT = 2000

NAMES = {
    "SW1": "SW1 느린 PT-1 (지금 후보를 CCS 순으로, 2달 보유)",
    "SW2": "SW2 모멘텀 주도주 (12-1 상위 20% · 200일선 위 · 52주 고점 90% 이상)",
    "SW3": "SW3 모멘텀 눌림목 (12-1 상위 20% · 200일선 위 · 최근 1달 하락)",
    "SW4": "SW4 분석가 품질 모멘텀 (SW2 중 주니어 품질 통과)",
    "RAND": "같은 구조 · 무작위 종목 (20개 중간값)",
}


# ============================================================
# 순수 함수 (tests/test_swing_research.py)
# ============================================================

def signal_frames(close: pd.DataFrame) -> dict[str, pd.DataFrame]:
    """종가(수정) → 12-1 모멘텀 · 200일선 위 · 52주 최고 종가 대비 · 최근 21거래일 수익률. 그날 종가까지만 쓴다."""
    mom = close.shift(21) / close.shift(252) - 1.0
    sma = close.rolling(200, min_periods=200).mean()
    hi = close.rolling(252, min_periods=252).max()
    return {"mom": mom, "above": close > sma, "near_high": close >= NEAR_HIGH * hi,
            "r21": close / close.shift(21) - 1.0}


def ranked_pool(mom_row: pd.Series, mask_row: pd.Series, members: set[str], top: float = MOM_TOP) -> list[str]:
    """그날 구성종목 중 12-1 모멘텀 백분위 ≥ top 이고 mask 참인 종목을 모멘텀 높은 순으로."""
    m = mom_row[mom_row.index.isin(members)].dropna()
    if m.empty:
        return []
    pct = m.rank(pct=True)
    ok = pct[pct >= top].index
    ok = [t for t in ok if bool(mask_row.get(t, False))]
    return list(m.loc[ok].sort_values(ascending=False).index)


@dataclass
class SimResult:
    equity: pd.Series
    trades: list[dict[str, Any]] = field(default_factory=list)


def simulate(dates: Sequence[pd.Timestamp], opens: np.ndarray, closes: np.ndarray, tickers: Sequence[str],
             pick: Callable[[int], list[str]], *, start: int, end: int, slots: int = SLOTS, hold: int = HOLD,
             cost: float = COST, max_buys: int = MAX_BUYS, capital: float = CAPITAL,
             stop: float | None = None, lows: np.ndarray | None = None, cooldown: int = 0) -> SimResult:
    """5칸 스윙 계좌. 하루 순서: 그날 시가에 만기(매수 후 hold 거래일) 매도 → 전날 종가 신호로 시가 매수 → 종가 평가.

    pick(i) = i 일 종가 기준 매수 순서 (티커 목록). 빈 자리 = 남은 현금 ÷ 빈 칸. 가격이 끊긴 종목은 마지막 종가에 판 것으로 본다.
    stop (swing_stop_v1): 매수가 × (1 − stop) 선. lows 가 없으면 종가 판정 — 그날 종가가 선 이하면 다음 날 시가에 판다
        (PT-1 기본과 같은 방식, 갭은 그대로 맞는다). lows 가 있으면 장중 손절 주문 — 그날 저가가 선에 닿으면
        min(시가, 선)에 그날 판다 (산 날 포함, 판 돈은 다음 날부터 쓴다). stop=None 이면 예전과 똑같다.
    cooldown: 손절한 종목은 판 날부터 이 거래일 수만큼 다시 사지 않는다.
    """
    col = {t: j for j, t in enumerate(tickers)}
    ffc = pd.DataFrame(closes).ffill().to_numpy()
    cash = capital
    pos: list[dict[str, Any]] = []
    eq: list[float] = []
    trades: list[dict[str, Any]] = []
    blocked: dict[str, int] = {}
    intraday = stop is not None and lows is not None

    def close_out(p: dict[str, Any], i: int, px: float, reason: str) -> None:
        nonlocal cash
        cash += p["shares"] * px * (1 - cost)
        trades.append({"ticker": p["ticker"], "entry_i": p["entry_i"], "exit_i": i,
                       "ret": float(px * (1 - cost) / (p["px"] * (1 + cost)) - 1),
                       "reason": reason, "planned_exit_i": p["exit_i"], "exit_px": float(px)})
        if reason == "손절" and cooldown > 0:
            blocked[p["ticker"]] = i + cooldown

    for i in range(start, end + 1):
        # 1) 시가 매도: 만기 · 어제 종가로 손절선 아래
        keep = []
        for p in pos:
            if p.get("stop_flag") or p["exit_i"] == i:
                j = p["j"]
                px = opens[i, j]
                if not np.isfinite(px):
                    px = ffc[i - 1, j]
                close_out(p, i, px, "손절" if p.get("stop_flag") else "만기")
            else:
                keep.append(p)
        pos = keep
        # 2) 전날 종가 신호로 시가 매수
        if i >= 1:
            held = {p["ticker"] for p in pos}
            bought = 0
            for t in pick(i - 1):
                if len(pos) >= slots or bought >= max_buys:
                    break
                if t in held or t not in col or blocked.get(t, -1) > i:
                    continue
                j = col[t]
                px = opens[i, j]
                if not (np.isfinite(px) and px > 0):
                    continue
                budget = cash / max(1, slots - len(pos))
                shares = budget / (px * (1 + cost))
                cash -= budget
                pos.append({"ticker": t, "j": j, "shares": shares, "px": px, "entry_i": i, "exit_i": i + hold})
                held.add(t)
                bought += 1
        # 2b) 손절: 장중 주문이면 오늘 체결, 종가 판정이면 내일 시가에 팔도록 표시
        if stop is not None:
            keep = []
            for p in pos:
                j = p["j"]
                level = p["px"] * (1 - stop)
                if intraday:
                    lo, op = lows[i, j], opens[i, j]
                    if np.isfinite(lo) and np.isfinite(op) and lo <= level:
                        close_out(p, i, float(min(op, level)), "손절")
                        continue
                elif np.isfinite(closes[i, j]) and closes[i, j] <= level:
                    p["stop_flag"] = True
                keep.append(p)
            pos = keep
        # 3) 종가 평가
        val = cash + sum(p["shares"] * ffc[i, p["j"]] for p in pos if np.isfinite(ffc[i, p["j"]]))
        eq.append(val)
    # 끝: 남은 종목은 마지막 종가로 (평가만)
    return SimResult(pd.Series(eq, index=pd.DatetimeIndex(list(dates[start:end + 1]))), trades)


def cohort_excess(dates: Sequence[pd.Timestamp], opens: np.ndarray, tickers: Sequence[str],
                  pool: Callable[[int], list[str]], spy_j: int, *, start: int, end: int,
                  hold: int = HOLD) -> pd.Series:
    """월말 신호 종목 전부를 다음 날 시가에 사서 hold 거래일 뒤 시가에 판 평균 − SPY 같은 구간 (매도일이 구간 안인 달만)."""
    col = {t: j for j, t in enumerate(tickers)}
    out = {}
    for i in range(start, end + 1):
        if i + 1 >= len(dates) or dates[i + 1].month == dates[i].month:
            continue
        e, x = i + 1, i + 1 + hold
        if x > end:
            break
        names = [t for t in pool(i) if t in col]
        r = []
        for t in names:
            j = col[t]
            a, b = opens[e, j], opens[x, j]
            if np.isfinite(a) and np.isfinite(b) and a > 0:
                r.append(b / a - 1)
        if r:
            out[dates[i]] = float(np.mean(r) - (opens[x, spy_j] / opens[e, spy_j] - 1))
    return pd.Series(out, dtype=float)


def trade_summary(trades: Sequence[Mapping[str, Any]], spy_open: np.ndarray) -> dict[str, float]:
    """거래 단위: 승률(+) · SPY 이긴 비율 · 평균 · 이긴/진 거래 평균."""
    if not trades:
        return {"n": 0}
    r = np.array([t["ret"] for t in trades])
    s = np.array([spy_open[t["exit_i"]] / spy_open[t["entry_i"]] - 1 for t in trades])
    w, lo = r[r > 0], r[r <= 0]
    return {"n": int(r.size), "win": float((r > 0).mean()), "beat_spy": float((r > s).mean()),
            "mean": float(r.mean()), "avg_win": float(w.mean()) if w.size else float("nan"),
            "avg_loss": float(lo.mean()) if lo.size else float("nan"), "spy_mean": float(s.mean())}


def curve(eq: pd.Series) -> dict[str, float]:
    r = eq.pct_change().dropna()
    return {"sharpe": sharpe(list(r)), "cagr": cagr(list(r)), "mdd": max_drawdown(list(r)),
            "vol": float(r.std() * math.sqrt(252))}


def stable_uniform(*parts: Any) -> float:
    return pr.stable_uniform(*parts)


# ============================================================
# 구간 준비
# ============================================================

@dataclass
class Window:
    name: str
    dates: list[pd.Timestamp]
    tickers: list[str]
    opens: np.ndarray
    closes: np.ndarray
    sig: dict[str, pd.DataFrame]
    members: list[set[str]]
    start: int
    end: int
    spy_j: int
    lows: np.ndarray | None = None


def load_window(name: str, raw: pd.DataFrame, span: tuple[str, str]) -> Window:
    raw = raw.sort_index()
    raw.index = pd.to_datetime(raw.index)
    o = raw.xs("Open", axis=1, level=1)
    c = raw.xs("Close", axis=1, level=1)
    lo = raw.xs("Low", axis=1, level=1)
    tickers = list(c.columns)
    dates = list(c.index)
    mem = Membership(load_membership(MEMBERSHIP))
    members = [{t.replace(".", "-") for t in mem.on(f"{d:%Y-%m-%d}")} & set(tickers) for d in dates]
    start = next(i for i, d in enumerate(dates) if f"{d:%Y-%m-%d}" >= span[0])
    end = max(i for i, d in enumerate(dates) if f"{d:%Y-%m-%d}" <= span[1])
    return Window(name, dates, tickers, o[tickers].to_numpy(float), c.to_numpy(float), signal_frames(c), members,
                  start, end, tickers.index("SPY"), lo[tickers].to_numpy(float))


def pickers(w: Window, panel: pd.DataFrame | None) -> dict[str, Callable[[int], list[str]]]:
    """시험별 그날 매수 순서 (i 일 종가 기준). 같은 i 는 기억해 둔다."""
    mom, above, near, r21 = (w.sig[k] for k in ("mom", "above", "near_high", "r21"))
    cache: dict[tuple[str, int], list[str]] = {}
    days = [f"{d:%Y-%m-%d}" for d in w.dates]
    g = pr.gates() if panel is not None else None
    by_day = {d: grp.sort_values("ccs", ascending=False)["ticker"].tolist()
              for d, grp in panel.groupby("day")} if panel is not None else {}

    def mk(key: str) -> Callable[[int], list[str]]:
        def f(i: int) -> list[str]:
            k = (key, i)
            if k in cache:
                return cache[k]
            mem = w.members[i] - {"SPY"}
            if key == "SW1":
                out = [t for t in by_day.get(days[i], []) if t in mem]
            elif key == "SW2":
                out = ranked_pool(mom.iloc[i], above.iloc[i] & near.iloc[i], mem)
            elif key == "SW3":
                out = ranked_pool(mom.iloc[i], above.iloc[i] & (r21.iloc[i] < 0), mem)
            elif key == "SW4":
                pool = g.pool_on(days[i]) if g is not None else frozenset()
                out = [t for t in ranked_pool(mom.iloc[i], above.iloc[i] & near.iloc[i], mem) if t in pool]
            else:
                raise KeyError(key)
            cache[k] = out
            return out
        return f

    out = {k: mk(k) for k in TESTS}
    return out


def random_picker(w: Window, seed: int) -> Callable[[int], list[str]]:
    """그날 구성종목을 (seed, 날짜) 로 정해진 무작위 순서로 — 같은 seed 면 늘 같은 순서."""

    def f(i: int) -> list[str]:
        mem = sorted(w.members[i] - {"SPY"})
        rng = np.random.default_rng([seed, i])
        return [mem[k] for k in rng.permutation(len(mem))[:8]]
    return f


def ew_members(w: Window) -> pd.Series:
    """그날 구성종목 동일가중 (매일 다시 맞춤, 비용 없음) — 참고 기준."""
    c = pd.DataFrame(w.closes, index=w.dates, columns=w.tickers)
    r = c.pct_change(fill_method=None)
    vals = []
    for i in range(w.start, w.end + 1):
        mem = list(w.members[i - 1] - {"SPY"}) if i > 0 else []
        x = r.iloc[i][mem].dropna()
        vals.append(float(x.mean()) if len(x) else 0.0)
    return pd.Series(vals, index=pd.DatetimeIndex(w.dates[w.start:w.end + 1]))


# ============================================================
# 실행 · 판정
# ============================================================

def _vs(a: pd.Series, b: pd.Series) -> dict[str, float]:
    ra, rb = a.pct_change().dropna(), b.pct_change().dropna()
    idx = ra.index.intersection(rb.index)
    return paired_bootstrap(list(ra.loc[idx]), list(rb.loc[idx]), block=20, n_boot=N_BOOT)


def run_window(w: Window, panel: pd.DataFrame | None, keys: Sequence[str]) -> dict[str, Any]:
    spy_close = pd.Series(w.closes[:, w.spy_j], index=w.dates)
    spy_eq = spy_close.iloc[w.start:w.end + 1] / spy_close.iloc[w.start] * CAPITAL
    pk = pickers(w, panel)
    res: dict[str, Any] = {"spy": curve(spy_eq), "runs": {}, "rand": {}}
    ew = ew_members(w)
    res["ew"] = {"sharpe": sharpe(list(ew)), "cagr": cagr(list(ew)), "mdd": max_drawdown(list(ew))}
    eqs: dict[str, pd.Series] = {"SPY": spy_eq}
    for key in keys:
        for hold, tag in ((HOLD, ""), (HOLD_ALT, "-1달")):
            for cost, ctag in ((COST, ""), (COST_REAL, "-비용0.03")):
                if tag and ctag:
                    continue
                sim = simulate(w.dates, w.opens, w.closes, w.tickers, pk[key], start=w.start, end=w.end, hold=hold, cost=cost)
                name = key + tag + ctag
                eqs[name] = sim.equity
                coh = cohort_excess(w.dates, w.opens, w.tickers, pk[key], w.spy_j, start=w.start, end=w.end, hold=hold)
                res["runs"][name] = {**curve(sim.equity), **trade_summary(sim.trades, w.opens[:, w.spy_j]),
                                     "cohort_mean": float(coh.mean()) if len(coh) else float("nan"),
                                     "cohort_t": nw_tstat(coh, 2 if hold > 21 else 1), "cohort_n": int(len(coh)),
                                     "vs_spy": _vs(sim.equity, spy_eq)}
                print(f"  [{w.name}] {name} 완료 · 거래 {len(sim.trades)}", flush=True)
    for hold, tag in ((HOLD, ""), (HOLD_ALT, "-1달")):
        sh = []
        for s in range(N_RAND):
            sim = simulate(w.dates, w.opens, w.closes, w.tickers, random_picker(w, 500 + s), start=w.start, end=w.end, hold=hold)
            sh.append({**curve(sim.equity), **trade_summary(sim.trades, w.opens[:, w.spy_j])})
        res["rand"][f"RAND{tag}"] = sh
        print(f"  [{w.name}] 무작위{tag} {N_RAND}개 완료", flush=True)
    res["_eq"] = {k: v for k, v in eqs.items()}
    return res


def cmd_run(_args: argparse.Namespace) -> int:
    DATA.mkdir(parents=True, exist_ok=True)
    panel = pd.read_parquet(pr.PANEL)
    print("===== 개발 구간 2016-01 ~ 2025-09", flush=True)
    dev = load_window("개발", pd.read_parquet(pr.MAIN_PX), DEV)
    rd = run_window(dev, panel, TESTS)
    # PT-1 BASE-L (pt1_rebuild 엔진) 와 비교
    import __main__
    __main__.RunResult = pr.RunResult
    runs = pickle.loads(pr.RUNS.read_bytes())
    base_l = runs["BASE-L"].equity
    for k in TESTS:
        rd["runs"][k]["vs_pt1"] = _vs(rd["_eq"][k], base_l)
    rd["pt1"] = curve(base_l)
    print("===== 확인 구간 2006-01 ~ 2015-12", flush=True)
    fresh = load_window("확인", pd.read_parquet(EARLY_PX), FRESH)
    rf = run_window(fresh, None, FRESH_TESTS)
    cov = [len(fresh.members[i]) / max(1, len(Membership(load_membership(MEMBERSHIP)).on(f"{fresh.dates[i]:%Y-%m-%d}")))
           for i in range(fresh.start, fresh.end + 1, 21)]
    rf["coverage"] = float(np.mean(cov))
    eq_store = {"dev": rd.pop("_eq"), "fresh": rf.pop("_eq")}
    (DATA / "equity.pkl").write_bytes(pickle.dumps(eq_store))
    out = {"made": datetime.now().strftime("%Y-%m-%d %H:%M"), "dev": rd, "fresh": rf}
    RESULTS.write_text(json.dumps(out, ensure_ascii=False, indent=1, default=float))
    print(f"[run] 저장: {RESULTS}", flush=True)
    return 0


def judge(k: str, dev: Mapping[str, Any], fresh: Mapping[str, Any] | None) -> str:
    r = dev["runs"][k]
    vs, vp = r["vs_spy"], r.get("vs_pt1", {})
    rand = [x["sharpe"] for x in dev["rand"]["RAND"]]
    beats = float(np.mean([r["sharpe"] > x for x in rand])) if rand else 0.0
    sig = r["cohort_t"] == r["cohort_t"] and r["cohort_t"] >= Z_BAR and r["cohort_mean"] > 0
    fresh_ok = True
    if k in FRESH_TESTS and fresh is not None:
        f = fresh["runs"][k]
        fresh_ok = f["sharpe"] > fresh["spy"]["sharpe"] and f["cohort_mean"] > 0
    if vs and vs["ΔSharpe_상한"] < 0:
        return "기각"
    if sig and vs and vs["p_개선아님"] <= P_BAR and beats >= 0.9 and fresh_ok:
        return "채택 후보"
    if vs and vs["ΔSharpe_하한"] <= 0 <= vs["ΔSharpe_상한"] and vp and vp["p_개선아님"] <= P_BAR:
        return "SPY와 비슷 · PT-1보다 나음"
    return "운과 구분 안 됨"


def sw1_extras() -> dict[str, Any]:
    """사후 해부 (판정 아님) — SW1 계좌가 좋아 보인 까닭: 거래당 초과 분포 · 대박 몇 건 · 같은 후보 무작위 · 같은 날 SPY."""
    panel = pd.read_parquet(pr.PANEL)
    w = load_window("개발", pd.read_parquet(pr.MAIN_PX), DEV)
    pk = pickers(w, panel)
    sim = simulate(w.dates, w.opens, w.closes, w.tickers, pk["SW1"], start=w.start, end=w.end)
    tr = pd.DataFrame(sim.trades)
    spy = np.array([w.opens[x, w.spy_j] / w.opens[e, w.spy_j] - 1 for e, x in zip(tr["entry_i"], tr["exit_i"])])
    ex = tr["ret"].to_numpy() - spy
    order = np.argsort(-ex)
    top = [{"ticker": tr["ticker"].iloc[k], "entry": f"{w.dates[int(tr['entry_i'].iloc[k])]:%Y-%m-%d}",
            "ret": float(tr["ret"].iloc[k]), "spy": float(spy[k])} for k in order[:5]]
    drop = {k: float(np.delete(ex, order[:k]).mean()) for k in (3, 5, 10)}

    def among(seed: int) -> Callable[[int], list[str]]:
        def f(i: int) -> list[str]:
            c = pk["SW1"](i)
            rng = np.random.default_rng([seed, i])
            return [c[k] for k in rng.permutation(len(c))] if c else []
        return f

    plc = []
    for s in range(N_RAND):
        r = simulate(w.dates, w.opens, w.closes, w.tickers, among(900 + s), start=w.start, end=w.end).equity
        plc.append(curve(r))
    spy_days = simulate(w.dates, w.opens, w.closes, w.tickers, lambda i: ["SPY"] if pk["SW1"](i) else [],
                        start=w.start, end=w.end, slots=1).equity
    pn = panel.drop_duplicates(["day", "ticker"]).set_index(["day", "ticker"])
    strat = []
    for _, t in tr.iterrows():
        key = (f"{w.dates[int(t['entry_i']) - 1]:%Y-%m-%d}", t["ticker"])
        strat.append(str(pn.loc[key, "strategy"]) if key in pn.index else "?")
    tr["strat"], tr["ex"] = strat, ex
    by = {k: {"n": int(len(g)), "ex": float(g["ex"].mean()), "win": float((g["ret"] > 0).mean())}
          for k, g in tr.groupby("strat")}
    sh = sorted(x["sharpe"] for x in plc)
    cg = sorted(x["cagr"] for x in plc)
    return {"ex_mean": float(ex.mean()), "ex_median": float(np.median(ex)), "ex_sd": float(ex.std()),
            "ex_t": float(ex.mean() / ex.std() * math.sqrt(len(ex))), "top": top, "drop": drop,
            "among": {"sharpe_med": sh[len(sh) // 2], "sharpe_lo": sh[0], "sharpe_hi": sh[-1], "cagr_med": cg[len(cg) // 2]},
            "spy_days": curve(spy_days), "by_strategy": by}


def _p(v: Any, d: int = 1, sign: bool = True) -> str:
    if v is None or not isinstance(v, (int, float)) or v != v:
        return "—"
    return f"{v * 100:+.{d}f}%" if sign else f"{v * 100:.{d}f}%"


def _ci(e: Mapping[str, float] | None) -> str:
    if not e:
        return "—"
    return f"{e['ΔSharpe']:+.2f} [{e['ΔSharpe_하한']:+.2f}, {e['ΔSharpe_상한']:+.2f}] · p {e['p_개선아님']:.3f}"


def report_md(res: Mapping[str, Any], verdicts: Mapping[str, str]) -> str:
    dev, fresh = res["dev"], res["fresh"]
    L: list[str] = []
    a = L.append
    a("# 1~2달 스윙 연구 (swing_1to2m_v1)")
    a("")
    a(f"- 사전 등록: TRIAL_LOG family `{FAMILY}`, 판정 {N_TESTS}건 → |z| ≥ {Z_BAR:.2f} · p ≤ {P_BAR:.4f} · 누적 시도 {total_trials():,}건")
    a("- 공통: 그날 S&P 500 · 5칸 · 종가 신호 → 다음 날 시가 매수(하루 1개) · 42거래일 뒤 시가 매도(손절 · 목표가 없음) · 편도 0.1% · $5,000")
    a("- PT-1 엔진이 아니라 scripts/swing_research.py 의 단순 시뮬레이터 (빈 자리 = 남은 현금 ÷ 빈 칸, PT-1 $5,000 계좌와 같은 회계)")
    a(f"- 실행 {res['made']} ET")
    a("")
    for wname, W, keys in (("개발 구간 2016-01 ~ 2025-09", dev, TESTS), ("확인 구간 2006-01 ~ 2015-12 (생존 편향 있음)", fresh, FRESH_TESTS)):
        a(f"## {wname}")
        a("")
        if "coverage" in W:
            a(f"- 그때 S&P 500 구성종목 중 가격이 남아 있는 비율 평균 {W['coverage'] * 100:.0f}% — 사라진 종목은 빠졌다")
            a("")
        rand = W["rand"]["RAND"]
        rs = sorted(x["sharpe"] for x in rand)
        a("| 실행 | Sharpe | CAGR | MDD | 변동성 | 거래 | 승률(+) | SPY 이긴 거래 | 거래 평균 | 월말 신호 초과수익 (t) | SPY 대비 ΔSharpe [95%] · p |")
        a("|---|---|---|---|---|---|---|---|---|---|---|")
        s = W["spy"]
        a(f"| SPY 보유 | {s['sharpe']:.2f} | {_p(s['cagr'])} | {_p(s['mdd'])} | {_p(s['vol'], sign=False)} | | | | | | |")
        e = W["ew"]
        a(f"| 구성종목 동일가중 (참고) | {e['sharpe']:.2f} | {_p(e['cagr'])} | {_p(e['mdd'])} | | | | | | | |")
        if "pt1" in W:
            p1 = W["pt1"]
            a(f"| 지금 PT-1 (엔진 BASE-L, 3칸 · 며칠~3주) | {p1['sharpe']:.2f} | {_p(p1['cagr'])} | {_p(p1['mdd'])} | {_p(p1['vol'], sign=False)} | 616 | 51% | | +0.48% | | |")
        med = sorted(rand, key=lambda x: x["sharpe"])[len(rand) // 2]
        a(f"| 무작위 종목 같은 구조 (20개 중간값, 범위 {rs[0]:.2f}~{rs[-1]:.2f}) | {med['sharpe']:.2f} | {_p(med['cagr'])} | {_p(med['mdd'])} | "
          f"{_p(med['vol'], sign=False)} | {med['n']} | {_p(med['win'], 0, False)} | {_p(med['beat_spy'], 0, False)} | {_p(med['mean'], 2)} | | |")
        for k in keys:
            for suffix in ("", "-1달", "-비용0.03"):
                name = k + suffix
                r = W["runs"].get(name)
                if not r:
                    continue
                label = NAMES[k].split(" (")[0] + {"": "", "-1달": " · 1달 보유 (참고)", "-비용0.03": " · 편도 0.03% (참고)"}[suffix]
                a(f"| {label} | {r['sharpe']:.2f} | {_p(r['cagr'])} | {_p(r['mdd'])} | {_p(r['vol'], sign=False)} | {r['n']} | "
                  f"{_p(r['win'], 0, False)} | {_p(r['beat_spy'], 0, False)} | {_p(r['mean'], 2)} | "
                  f"{_p(r['cohort_mean'], 2)} ({r['cohort_t']:+.2f}) | {_ci(r['vs_spy'])} |")
        a("")
    a("## 판정")
    a("")
    a("| 시험 | 월말 신호 초과수익 (t) | SPY 대비 ΔSharpe | PT-1 대비 ΔSharpe | 무작위 20개 중 이긴 비율 | 확인 구간 | 판정 |")
    a("|---|---|---|---|---|---|---|")
    rand = [x["sharpe"] for x in dev["rand"]["RAND"]]
    for k in TESTS:
        r = dev["runs"][k]
        beats = np.mean([r["sharpe"] > x for x in rand])
        fr = "—"
        if k in FRESH_TESTS:
            f = fresh["runs"][k]
            fr = f"Sharpe {f['sharpe']:.2f} vs SPY {fresh['spy']['sharpe']:.2f} · 신호 {_p(f['cohort_mean'], 2)}"
        a(f"| {NAMES[k]} | {_p(r['cohort_mean'], 2)} ({r['cohort_t']:+.2f}) | {_ci(r['vs_spy'])} | {_ci(r.get('vs_pt1'))} | "
          f"{beats * 100:.0f}% | {fr} | **{verdicts[k]}** |")
    a("")
    X = res.get("sw1_extras")
    if X:
        a("## SW1 사후 해부 (판정 아님 — SW1 계좌가 좋아 보인 까닭)")
        a("")
        a(f"- 거래당 SPY 같은 구간 대비 초과: 평균 {_p(X['ex_mean'], 2)} · 중간값 {_p(X['ex_median'], 2)} · 표준편차 {X['ex_sd'] * 100:.1f}%"
          f" → t {X['ex_t']:.2f} (거래끼리 독립이라고 쳐도 잡음 수준)")
        a("- 큰 몇 건이 평균을 만든다: " + " · ".join(f"{t['ticker']} {t['entry']} {_p(t['ret'], 0)} (SPY {_p(t['spy'], 0)})" for t in X["top"])
          + f". 위 3 · 5 · 10건을 빼면 거래당 초과 {_p(X['drop'][3], 2)} · {_p(X['drop'][5], 2)} · {_p(X['drop'][10], 2)}")
        am = X["among"]
        a(f"- 같은 날 PT-1 후보 중 무작위로 고르면 (시점 · 후보는 같고 고르는 것만 무작위, 20개): Sharpe 중간값 {am['sharpe_med']:.2f}"
          f" (범위 {am['sharpe_lo']:.2f}~{am['sharpe_hi']:.2f}) · CAGR 중간값 {_p(am['cagr_med'])} — 구조(2달 · 5칸)만으로 지금 PT-1 보다 SPY 에 가깝다")
        sd = X["spy_days"]
        a(f"- 같은 날 종목 대신 SPY 를 샀으면 (1칸 · 2달): Sharpe {sd['sharpe']:.2f} · CAGR {_p(sd['cagr'])}")
        a("- 전략별: " + " · ".join(f"{k} {v['n']}건 SPY 대비 {_p(v['ex'], 2)} · 승률 {_p(v['win'], 0, False)}" for k, v in X["by_strategy"].items()))
        a("")
    a("## 한계")
    a("")
    a("- 개발 구간은 4,500번 넘는 시험에 쓰였다. 확인 구간(2006~2015)은 지금 야후에 남은 종목만 있어 생존 편향이 있다.")
    a("- 손절 · 목표가 없이 시간으로만 판다 (신호 자체를 재려고). 실제 스윙 매매에 손절을 넣으면 결과가 달라진다.")
    a("- 단순 시뮬레이터다 — PT-1 엔진의 하드 필터 · 어닝 회피 · 섹터 한도 · 레짐 규칙은 SW1 의 후보 목록에만 들어 있다.")
    return "\n".join(L) + "\n"


def cmd_report(args: argparse.Namespace) -> int:
    res = json.loads(RESULTS.read_text())
    if "sw1_extras" not in res:
        res["sw1_extras"] = sw1_extras()
        RESULTS.write_text(json.dumps(res, ensure_ascii=False, indent=1, default=float))
    verdicts = {k: judge(k, res["dev"], res["fresh"]) for k in TESTS}
    REPORT.write_text(report_md(res, verdicts), encoding="utf-8")
    print(f"[report] {REPORT}")
    for k in TESTS:
        print(k, verdicts[k])
    if not args.no_log:
        rows = []
        for k in TESTS:
            r = res["dev"]["runs"][k]
            memo = (f"{NAMES[k]}: 월말 신호 초과수익 {_p(r['cohort_mean'], 2)} (t {r['cohort_t']:+.2f}, {r['cohort_n']}달); "
                    f"계좌 Sharpe {r['sharpe']:.2f} · CAGR {_p(r['cagr'])} · MDD {_p(r['mdd'])} vs SPY {res['dev']['spy']['sharpe']:.2f}, "
                    f"SPY 대비 {_ci(r['vs_spy'])}, PT-1 대비 {_ci(r.get('vs_pt1'))}; 승률 {_p(r['win'], 0, False)}")
            if k in FRESH_TESTS:
                f = res["fresh"]["runs"][k]
                memo += f"; 2006~2015 Sharpe {f['sharpe']:.2f} vs SPY {res['fresh']['spy']['sharpe']:.2f}, 신호 {_p(f['cohort_mean'], 2)}"
            rows.append({"test_id": k, "t": f"{r['cohort_t']:.2f}", "판정": verdicts[k], "메모": memo})
        log_trials(STEP, FAMILY, N_TESTS, rows)
        print("[report] TRIAL_LOG 결과 기록")
    return 0


REGISTRATION = (
    ("SW1", "느린 PT-1 — 그날 PT-1 후보(pt1_rebuild 패널: 하드 필터 · CCS 문턱 통과, 보유 무관)를 CCS 순으로. 등록 전에 PT-1 후보의 "
            "42거래일 SPY 대비 평균(−0.11%)을 봤다 — 그래서 SW1 은 계좌(비용이 줄어 PT-1 보다 나아지는가)를 주로 본다"),
    ("SW2", "모멘텀 주도주 — 12-1 모멘텀(종가 t−21 ÷ t−252 − 1) 그날 S&P 상위 20% · 종가 > 200일 단순평균 · 종가 ≥ 252일 최고 종가 × 0.9, 모멘텀 순"),
    ("SW3", "모멘텀 눌림목 — 12-1 모멘텀 상위 20% · 종가 > 200일선 · 최근 21거래일 수익률 < 0, 모멘텀 순 (중기 추세 + 단기 되돌림)"),
    ("SW4", "분석가 품질 모멘텀 — SW2 조건 + 직전 월말 주니어 분석가 품질 5개 통과(S&P, value_v3/monthly_eval.pkl), 모멘텀 순"),
)


def cmd_register(_args: argparse.Namespace) -> int:
    if TRIAL_LOG.exists() and FAMILY in TRIAL_LOG.read_text(encoding="utf-8-sig"):
        print(f"[register] {FAMILY} 이미 등록됨")
        return 0
    rows = [{"test_id": "(등록)", "판정": "등록",
             "메모": "1~2달 스윙 4건 (scripts/swing_research.py, 단순 시뮬레이터). 개발 2016-01-04~2025-09-30 · 확인(SW2·SW3) 2006-01~2015-12 "
                     "(생존 편향). 그날 S&P 500 · 5칸 · 종가 신호 → 다음 날 시가(하루 1개) · 42거래일 뒤 시가 매도 · 손절/목표 없음 · 편도 0.1%. "
                     "신호 = 월말 신호 종목 전부 42일 SPY 초과 NW t(2) ≥ 2.50; 채택 후보 = 신호 + 계좌 SPY 대비 p ≤ 0.0125 + 무작위 20개 90%+ "
                     "+ 확인 구간 Sharpe > SPY · 신호 > 0; 'SPY와 비슷 · PT-1보다 나음' = SPY 대비 구간이 0 포함 · PT-1 BASE-L 대비 p ≤ 0.0125; "
                     "기각 = SPY 대비 상한 < 0. 참고: 1달 보유 · 편도 0.03% · 무작위 · 구성종목 동일가중"}]
    rows += [{"test_id": t, "판정": "등록", "메모": m} for t, m in REGISTRATION]
    log_trials(STEP, FAMILY, N_TESTS, rows)
    print(f"[register] {FAMILY} {N_TESTS}건 등록 · 누적 {total_trials():,}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("register").set_defaults(fn=cmd_register)
    sub.add_parser("run").set_defaults(fn=cmd_run)
    rp = sub.add_parser("report")
    rp.add_argument("--no-log", action="store_true")
    rp.set_defaults(fn=cmd_report)
    args = ap.parse_args(argv)
    return int(args.fn(args) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
