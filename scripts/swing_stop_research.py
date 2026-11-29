#!/usr/bin/env python3
"""2달 스윙 넓은 손절 시험 (swing_stop_v1, 2026-11-28) — 사전 등록 · 판정 시험은 한 번만 실행.

사용자 (2026-11-28 22:50 ET, swing_1to2m_v1 결과를 본 뒤): "2번 시험 먼저해 그럼"
  = 스윙 페이퍼 계좌를 만들기 전에, 손절 없는 SW1 에 넓은 손절(예: −20%)을 넣은 판을 먼저 시험한다.

등록 전에 본 것:
  - SW1 느린 PT-1 (손절 없음): Sharpe 0.91 · CAGR +20.0% · MDD −39.5% · 승률 62% · 283건, 위 5건이 초과수익을 만든다.
  - pt1_rebuild: PT-1 의 −10% 손절로 판 종목은 다음 20일 평균 +4.8% 반등 (목표가로 판 종목 −0.7%).
  - SW1 거래가 보유 중 얼마나 깊이 빠졌는지(최저점)는 보지 않았다.

판정 시험 1건 (family swing_stop_v1, n=1 → 양측 95%):
  S20  SW1 + −20% 손절. 그날 종가 ≤ 매수가 × 0.80 이면 다음 날 시가에 판다 (PT-1 기본과 같은 종가 판정, 갭은 그대로 맞는다).
       빈 칸은 평소 규칙으로 다시 채운다 (하루 1개, 남은 현금 ÷ 빈 칸). 손절한 종목은 21거래일 동안 다시 사지 않는다.
       나머지는 SW1 그대로 (5칸 · 42거래일 · 편도 0.1% · 2016-01-04 ~ 2025-09-30).
  통계: S20 − 손절 없음 일간 수익 Sharpe 차이, 20일 블록 부트스트랩 2,000번.
        하한 > 0 → 채택 후보 (손절이 낫다) · 상한 < 0 → 기각 (손절이 해롭다) · 그 밖 → 운과 구분 안 됨.
  보험 판정 (실전 권고를 정하는 규칙, 등록 때 고정) — 셋 다 맞으면 '−20% 손절을 보험으로 권장':
    (a) S20 이 기각이 아니다.
    (b) 보험료: 무작위 3묶음 각각에서 CAGR 차이(손절 − 없음) 중간값 ≥ −1.0%p.
        묶음 = 같은 날 PT-1 후보 중 무작위 2016~25 · S&P 무작위 2016~25 · S&P 무작위 2006~15, 각 seed 20개,
        같은 seed 로 손절 유무만 다르게.
    (c) 보험금: 같은 3묶음 각각에서 '가장 나쁜 2% 거래 평균'이 5%p 이상 덜 나쁘고, MDD 중간값이 2%p 넘게 나빠지지 않는다.
  참고 (판정 아님 · 여기서 채택 불가): 손절 −10 · −15 · −25 · −30%, 장중 손절 주문 −20% (그날 저가가 선에 닿으면
        min(시가, 선)에 체결), 손절로 판 종목의 그 뒤 (원래 만기까지) 수익, 손절 없는 SW1 거래의 보유 중 최저점.

  register  TRIAL_LOG 사전 등록
  run       시뮬레이션 전부 → data/research/swing/stop_results.json
  report    리포트 docs/quant_improvement/tier3/SWING_STOP.md · TRIAL_LOG 결과 (--no-log)

사용: PYTHONPATH=.:src python scripts/swing_stop_research.py register | run | report
연구 전용 — 실거래 · 점수 · 사이트와 무관.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from research_utils import TIER3_DIR, TRIAL_LOG, log_trials, total_trials  # noqa: E402

import pt1_rebuild as pr  # noqa: E402  (PT-1 후보 패널 · 고정 가격)
import swing_research as sw  # noqa: E402  (시뮬레이터 · 구간 · SW1 매수 순서)

FAMILY = "swing_stop_v1"
STEP = "swing"
RESULTS = sw.DATA / "stop_results.json"
REPORT = TIER3_DIR / "SWING_STOP.md"
N_TESTS = 1
JUDGED = "S20"
LEVELS: dict[str, float | None] = {"없음": None, "S10": 0.10, "S15": 0.15, "S20": 0.20, "S25": 0.25, "S30": 0.30}
INTRADAY = "S20장중"
VARIANTS = (*LEVELS, INTRADAY)
COOLDOWN = 21
SEEDS_CAND = tuple(range(900, 920))   # swing_1to2m_v1 사후 해부와 같은 seed → 손절 없음 판이 그대로 재현된다
SEEDS_UNIV = tuple(range(500, 520))   # swing_1to2m_v1 무작위와 같은 seed
PREMIUM_MIN = -0.010                  # (b) CAGR 차이 중간값 ≥ −1.0%p
TAIL_MIN = 0.05                       # (c) 가장 나쁜 2% 거래 평균이 5%p 이상 덜 나쁨
MDD_TOL = -0.02                       # (c) MDD 중간값이 2%p 넘게 나빠지지 않음
WORST_FRAC = 0.02
GROUPS = {"cand": "같은 날 PT-1 후보 중 무작위 (2016~25)", "univ_dev": "S&P 무작위 (2016~25)",
          "univ_fresh": "S&P 무작위 (2006~15, 생존 편향)"}
LABEL = {"없음": "손절 없음 (SW1)", "S10": "−10%", "S15": "−15%", "S20": "−20% (판정)", "S25": "−25%", "S30": "−30%",
         INTRADAY: "−20% 장중 손절 주문 (참고)"}


# ============================================================
# 순수 함수 (tests/test_swing_stop_research.py)
# ============================================================

def curve_tail(eq: pd.Series) -> dict[str, float]:
    """계좌: Sharpe · CAGR · MDD · 변동성 + 가장 나쁜 5% 날 평균 · 가장 나쁜 21거래일(1달) 수익."""
    r = eq.pct_change().dropna().to_numpy(float)
    k = max(1, int(math.ceil(0.05 * r.size - 1e-9)))
    cvar = float(np.sort(r)[:k].mean()) if r.size else float("nan")
    return {**sw.curve(eq), "cvar5": cvar, "worst21": float((eq / eq.shift(21) - 1).min())}


def trade_tail(trades: Sequence[Mapping[str, Any]], frac: float = WORST_FRAC) -> dict[str, float]:
    """거래: 건수 · 승률 · 평균 · 중간값 · 가장 나쁜 거래 · 가장 나쁜 frac 평균 · −25% · −40% 넘게 잃은 비율 · 손절 건수 · 손절 평균."""
    if not trades:
        return {"n": 0}
    r = np.sort(np.array([t["ret"] for t in trades], dtype=float))
    k = max(1, int(math.ceil(frac * r.size - 1e-9)))
    stops = [float(t["ret"]) for t in trades if t.get("reason") == "손절"]
    return {"n": int(r.size), "win": float((r > 0).mean()), "mean": float(r.mean()), "median": float(np.median(r)),
            "worst": float(r[0]), "worst2": float(r[:k].mean()), "le25": float((r <= -0.25).mean()),
            "le40": float((r <= -0.40).mean()), "stops": len(stops),
            "stop_mean": float(np.mean(stops)) if stops else float("nan"),
            "stop_worst": float(np.min(stops)) if stops else float("nan")}


def max_adverse(trades: Sequence[Mapping[str, Any]], opens: np.ndarray, closes: np.ndarray,
                col: Mapping[str, int]) -> np.ndarray:
    """거래마다 보유 중 가장 낮은 종가 ÷ 매수 시가 − 1 (산 날 종가 ~ 판 날 전날 종가)."""
    out = []
    for t in trades:
        j, e, x = col[t["ticker"]], int(t["entry_i"]), int(t["exit_i"])
        seg = closes[e:max(e + 1, x), j]
        seg = seg[np.isfinite(seg)]
        out.append(float(seg.min() / opens[e, j] - 1) if seg.size and opens[e, j] > 0 else float("nan"))
    return np.array(out, dtype=float)


def after_stop(trades: Sequence[Mapping[str, Any]], opens: np.ndarray, closes: np.ndarray, col: Mapping[str, int],
               spy_j: int, end: int) -> list[dict[str, Any]]:
    """종가 판정 손절로 판 거래: 판 시가 → 원래 만기 시가(구간 끝을 넘으면 끝날 종가)까지 그 종목 · SPY 수익 (비용 없음)."""
    ffc = pd.DataFrame(closes).ffill().to_numpy()
    out = []
    for t in trades:
        if t.get("reason") != "손절":
            continue
        j, a, b = col[t["ticker"]], int(t["exit_i"]), int(t["planned_exit_i"])
        if b > end:
            p_end, s_end = ffc[end, j], ffc[end, spy_j]
        else:
            p_end = opens[b, j] if np.isfinite(opens[b, j]) else ffc[b - 1, j]
            s_end = opens[b, spy_j]
        out.append({"ticker": t["ticker"], "exit_i": a, "ret_after": float(p_end / t["exit_px"] - 1),
                    "spy_after": float(s_end / opens[a, spy_j] - 1)})
    return out


def seed_deltas(rows: Sequence[Mapping[str, Mapping[str, float]]], name: str,
                keys: Sequence[str] = ("sharpe", "cagr", "mdd", "worst2", "worst21", "win")) -> dict[str, float]:
    """seed 마다 (name − 손절 없음) → 중간값과 name 이 더 나은 seed 비율 (모든 값이 클수록 좋은 방향)."""
    out: dict[str, float] = {}
    for k in keys:
        d = np.array([r[name][k] - r["없음"][k] for r in rows], dtype=float)
        out[k] = float(np.median(d))
        out[k + "_better"] = float((d > 0).mean())
    return out


def stop_counterfactual(trades: Sequence[Mapping[str, Any]], opens: np.ndarray, closes: np.ndarray,
                        col: Mapping[str, int], spy_j: int, stop: float = 0.20, cost: float = sw.COST) -> np.ndarray:
    """경로를 고정한 손절의 직접 효과 (사후): 손절 없는 판의 거래마다, 종가가 처음 매수가 × (1 − stop) 이하가 된 다음 날
    시가에 팔고 남은 기간(원래 만기 시가까지)은 SPY 를 들었다고 치면 그 거래 수익이 얼마였나 (왕복 비용 한 번 더).
    선에 안 닿았거나 다음 날이 원래 만기면 그대로."""
    ffc = pd.DataFrame(closes).ffill().to_numpy()
    out = []
    for t in trades:
        j, e, x = col[t["ticker"]], int(t["entry_i"]), int(t["exit_i"])
        px = opens[e, j]
        seg = closes[e:x, j]
        hit = np.where(np.isfinite(seg) & (seg <= px * (1 - stop)))[0]
        if hit.size == 0 or e + int(hit[0]) + 1 >= x:
            out.append(float(t["ret"]))
            continue
        s = e + int(hit[0]) + 1
        fill = opens[s, j] if np.isfinite(opens[s, j]) else ffc[s - 1, j]
        out.append(float(fill / px * ((1 - cost) / (1 + cost)) ** 2 * (opens[x, spy_j] / opens[s, spy_j]) - 1))
    return np.array(out, dtype=float)


def median_ci(x: Sequence[float], n_boot: int = 5000, seed: int = 7) -> tuple[float, float, float]:
    """seed 차이들의 중간값과 seed 재표본 95% 구간."""
    v = np.asarray(x, dtype=float)
    rng = np.random.default_rng(seed)
    meds = np.median(v[rng.integers(0, v.size, size=(n_boot, v.size))], axis=1)
    return float(np.median(v)), float(np.quantile(meds, 0.025)), float(np.quantile(meds, 0.975))


def bootstrap_z(vs: Mapping[str, float]) -> float:
    """부트스트랩 95% 구간 폭으로 낸 대략의 z (ΔSharpe ÷ (폭 / 3.92))."""
    w = vs["ΔSharpe_상한"] - vs["ΔSharpe_하한"]
    return float(vs["ΔSharpe"] / (w / 3.92)) if w > 0 else float("nan")


def judge(res: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
    """판정 시험 S20 결과와 보험 판정 (a)(b)(c)."""
    vs = res["sw1"]["vs_none"][JUDGED]
    primary = "채택 후보" if vs["ΔSharpe_하한"] > 0 else "기각" if vs["ΔSharpe_상한"] < 0 else "운과 구분 안 됨"
    d = {g: res["groups"][g]["delta"][JUDGED] for g in GROUPS}
    checks = {
        "a": primary != "기각",
        "b": all(d[g]["cagr"] >= PREMIUM_MIN for g in GROUPS),
        "c": all(d[g]["worst2"] >= TAIL_MIN and d[g]["mdd"] >= MDD_TOL for g in GROUPS),
    }
    if all(checks.values()):
        ins = "−20% 손절을 보험으로 권장"
    else:
        why = []
        if not checks["a"]:
            why.append("손절이 해롭다")
        if not checks["b"]:
            why.append("보험료가 비싸다 (연 1%p 넘게 깎이는 묶음이 있다)")
        if not checks["c"]:
            why.append("보험 효과가 작다 (큰 손실이 덜 줄거나 MDD 가 나빠지는 묶음이 있다)")
        ins = "권장 안 함 — " + " · ".join(why)
    return primary, {"checks": checks, "insurance": ins, "delta": d}


# ============================================================
# 실행
# ============================================================

def run_variant(w: sw.Window, pick: Callable[[int], list[str]], name: str) -> sw.SimResult:
    """같은 매수 순서로 손절 판 하나를 돌린다."""
    if name == INTRADAY:
        return sw.simulate(w.dates, w.opens, w.closes, w.tickers, pick, start=w.start, end=w.end,
                           stop=0.20, lows=w.lows, cooldown=COOLDOWN)
    lv = LEVELS[name]
    return sw.simulate(w.dates, w.opens, w.closes, w.tickers, pick, start=w.start, end=w.end,
                       stop=lv, cooldown=COOLDOWN if lv is not None else 0)


def stats(sim: sw.SimResult) -> dict[str, float]:
    return {**curve_tail(sim.equity), **trade_tail(sim.trades)}


def among_picker(base: Callable[[int], list[str]], seed: int) -> Callable[[int], list[str]]:
    """그날 후보를 (seed, 날짜) 로 정해진 무작위 순서로 — swing_1to2m_v1 사후 해부와 같다."""

    def f(i: int) -> list[str]:
        c = base(i)
        rng = np.random.default_rng([seed, i])
        return [c[k] for k in rng.permutation(len(c))] if c else []
    return f


def run_group(w: sw.Window, make: Callable[[int], Callable[[int], list[str]]], seeds: Sequence[int],
              tag: str) -> dict[str, Any]:
    rows = []
    for s in seeds:
        pick = make(s)
        rows.append({v: stats(run_variant(w, pick, v)) for v in VARIANTS})
    print(f"  [{tag}] seed {len(seeds)}개 × {len(VARIANTS)}판 완료", flush=True)
    base = sorted(rows, key=lambda r: r["없음"]["sharpe"])
    return {"rows": rows, "base_median": {k: float(np.median([r["없음"][k] for r in rows]))
                                          for k in ("sharpe", "cagr", "mdd", "worst2", "win")},
            "base_range": [base[0]["없음"]["sharpe"], base[-1]["없음"]["sharpe"]],
            "delta": {v: seed_deltas(rows, v) for v in VARIANTS if v != "없음"}}


def cmd_run(_args: argparse.Namespace) -> int:
    panel = pd.read_parquet(pr.PANEL)
    print("===== 개발 구간 2016-01 ~ 2025-09", flush=True)
    dev = sw.load_window("개발", pd.read_parquet(pr.MAIN_PX), sw.DEV)
    pk = sw.pickers(dev, panel)
    col = {t: j for j, t in enumerate(dev.tickers)}
    spy_eq = pd.Series(dev.closes[dev.start:dev.end + 1, dev.spy_j], index=pd.DatetimeIndex(dev.dates[dev.start:dev.end + 1]))
    spy_eq = spy_eq / spy_eq.iloc[0] * sw.CAPITAL
    sims = {v: run_variant(dev, pk["SW1"], v) for v in VARIANTS}
    sw1 = {"stats": {v: stats(s) for v, s in sims.items()}, "spy": curve_tail(spy_eq),
           "vs_none": {v: sw._vs(sims[v].equity, sims["없음"].equity) for v in VARIANTS if v != "없음"},
           "vs_spy": {v: sw._vs(sims[v].equity, spy_eq) for v in ("없음", JUDGED)}}
    # 재현 확인: 손절 없음 판은 swing_1to2m_v1 SW1 과 같아야 한다
    old = json.loads(sw.RESULTS.read_text())["dev"]["runs"]["SW1"]
    now = sw1["stats"]["없음"]
    sw1["repro"] = {"old_sharpe": old["sharpe"], "new_sharpe": now["sharpe"], "old_n": old["n"], "new_n": now["n"]}
    if abs(old["sharpe"] - now["sharpe"]) > 1e-9 or old["n"] != now["n"]:
        print(f"[run] 재현 실패: {sw1['repro']}", flush=True)
        return 1
    print(f"  [개발] SW1 {len(VARIANTS)}판 완료 · 재현 OK (Sharpe {now['sharpe']:.4f}, {now['n']}건)", flush=True)
    mae = max_adverse(sims["없음"].trades, dev.opens, dev.closes, col)
    fin = np.array([t["ret"] for t in sims["없음"].trades], dtype=float)
    deep = mae <= -0.20
    order = np.argsort(fin)[:5]
    sw1["mae"] = {"le10": float((mae <= -0.10).mean()), "le20": float(deep.mean()), "le30": float((mae <= -0.30).mean()),
                  "deep_n": int(deep.sum()), "deep_recovered": int((fin[deep] > 0).sum()),
                  "deep_final_mean": float(fin[deep].mean()) if deep.any() else float("nan"),
                  "deep_final_median": float(np.median(fin[deep])) if deep.any() else float("nan"),
                  "worst5": [{"ticker": sims["없음"].trades[k]["ticker"],
                              "entry": f"{dev.dates[int(sims['없음'].trades[k]['entry_i'])]:%Y-%m-%d}",
                              "ret": float(fin[k]), "mae": float(mae[k])} for k in order]}
    aft = after_stop(sims[JUDGED].trades, dev.opens, dev.closes, col, dev.spy_j, dev.end)
    if aft:
        ra = np.array([x["ret_after"] for x in aft])
        sa = np.array([x["spy_after"] for x in aft])
        sw1["after"] = {"n": len(aft), "ret_mean": float(ra.mean()), "ret_median": float(np.median(ra)),
                        "spy_mean": float(sa.mean()), "up_share": float((ra > 0).mean()),
                        "beat_spy": float((ra > sa).mean())}
    groups = {"cand": run_group(dev, lambda s: among_picker(pk["SW1"], s), SEEDS_CAND, "개발 · 후보 중 무작위"),
              "univ_dev": run_group(dev, lambda s: sw.random_picker(dev, s), SEEDS_UNIV, "개발 · S&P 무작위")}
    print("===== 확인 구간 2006-01 ~ 2015-12", flush=True)
    fresh = sw.load_window("확인", pd.read_parquet(sw.EARLY_PX), sw.FRESH)
    groups["univ_fresh"] = run_group(fresh, lambda s: sw.random_picker(fresh, s), SEEDS_UNIV, "확인 · S&P 무작위")
    pt1 = json.loads(sw.RESULTS.read_text())["dev"].get("pt1")
    out = {"made": datetime.now().strftime("%Y-%m-%d %H:%M"), "sw1": sw1, "groups": groups, "pt1": pt1}
    RESULTS.write_text(json.dumps(out, ensure_ascii=False, indent=1, default=float))
    print(f"[run] 저장: {RESULTS}", flush=True)
    return 0


def _direct(trades: Sequence[Mapping[str, Any]], w: sw.Window, col: Mapping[str, int]) -> dict[str, float]:
    """손절 없는 판 하나의 −20% 직접 효과 요약 (사후)."""
    act = np.array([t["ret"] for t in trades], dtype=float)
    cf = stop_counterfactual(trades, w.opens, w.closes, col, w.spy_j)
    years = (w.end - w.start + 1) / 252
    hit = cf != act
    return {"n": int(act.size), "hit": int(hit.sum()), "d_mean": float((cf - act).mean()),
            "d_hit": float((cf - act)[hit].mean()) if hit.any() else float("nan"),
            "d_year": float((cf - act).sum() / sw.SLOTS / years),
            "worst2_act": trade_tail([{"ret": x} for x in act])["worst2"],
            "worst2_cf": trade_tail([{"ret": x} for x in cf])["worst2"]}


def post_hoc(res: Mapping[str, Any]) -> dict[str, Any]:
    """사후 분석 (판정 아님): ① 손절 판끼리 결과가 들쭉날쭉한 까닭 = 경로(사는 순서)가 바뀌어서인가 — SW1 대박 거래를
    −20% 판도 샀나, ② 경로를 고정한 직접 효과, ③ seed 20개 중간값의 불확실성."""
    panel = pd.read_parquet(pr.PANEL)
    dev = sw.load_window("개발", pd.read_parquet(pr.MAIN_PX), sw.DEV)
    pk = sw.pickers(dev, panel)
    col = {t: j for j, t in enumerate(dev.tickers)}
    none, s20 = run_variant(dev, pk["SW1"], "없음"), run_variant(dev, pk["SW1"], JUDGED)

    def top(trs: Sequence[Mapping[str, Any]], k: int = 5) -> list[dict[str, Any]]:
        ex = [t["ret"] - (dev.opens[t["exit_i"], dev.spy_j] / dev.opens[t["entry_i"], dev.spy_j] - 1) for t in trs]
        order = np.argsort(ex)[::-1][:k]
        return [{"ticker": trs[i]["ticker"], "entry_i": int(trs[i]["entry_i"]),
                 "entry": f"{dev.dates[int(trs[i]['entry_i'])]:%Y-%m-%d}", "ret": float(trs[i]["ret"]),
                 "ex": float(ex[i])} for i in order]

    keys20 = {(t["ticker"], int(t["entry_i"])) for t in s20.trades}
    keys0 = {(t["ticker"], int(t["entry_i"])) for t in none.trades}
    top0 = top(none.trades)
    for t in top0:
        t["in_s20"] = (t["ticker"], t["entry_i"]) in keys20
    same = len(keys0 & keys20)
    first_stop = min((int(t["exit_i"]) for t in s20.trades if t.get("reason") == "손절"), default=None)
    out: dict[str, Any] = {
        "sw1": {"top_none": top0, "top_s20": top(s20.trades), "same_trades": same, "n_none": len(keys0), "n_s20": len(keys20),
                "first_stop": f"{dev.dates[first_stop]:%Y-%m-%d}" if first_stop is not None else None,
                "direct": _direct(none.trades, dev, col)},
        "groups": {}, "ci": {},
    }
    fresh = sw.load_window("확인", pd.read_parquet(sw.EARLY_PX), sw.FRESH)
    fcol = {t: j for j, t in enumerate(fresh.tickers)}
    makers: dict[str, tuple[sw.Window, Mapping[str, int], Callable[[int], Callable[[int], list[str]]], Sequence[int]]] = {
        "cand": (dev, col, lambda s: among_picker(pk["SW1"], s), SEEDS_CAND),
        "univ_dev": (dev, col, lambda s: sw.random_picker(dev, s), SEEDS_UNIV),
        "univ_fresh": (fresh, fcol, lambda s: sw.random_picker(fresh, s), SEEDS_UNIV),
    }
    for g, (w, c, make, seeds) in makers.items():
        per = [_direct(run_variant(w, make(s), "없음").trades, w, c) for s in seeds]
        out["groups"][g] = {k: float(np.median([p[k] for p in per])) for k in ("hit", "d_mean", "d_hit", "d_year",
                                                                                 "worst2_act", "worst2_cf")}
        out["groups"][g]["d_year_ci"] = median_ci([p["d_year"] for p in per])
        rows = res["groups"][g]["rows"]
        out["ci"][g] = {k: median_ci([r[JUDGED][k] - r["없음"][k] for r in rows]) for k in ("cagr", "mdd", "worst2")}
        print(f"  [사후] {g} 완료", flush=True)
    return out


# ============================================================
# 리포트
# ============================================================

def _p(v: Any, d: int = 1, sign: bool = True) -> str:
    return sw._p(v, d, sign)


def _pp(v: Any, d: int = 1) -> str:
    """%p 차이."""
    if v is None or not isinstance(v, (int, float)) or v != v:
        return "—"
    return f"{v * 100:+.{d}f}%p"


def report_md(res: Mapping[str, Any], primary: str, info: Mapping[str, Any]) -> str:
    S = res["sw1"]
    st, vsn = S["stats"], S["vs_none"]
    L: list[str] = []
    a = L.append
    a("# 2달 스윙 넓은 손절 시험 (swing_stop_v1)")
    a("")
    a(f"- 사전 등록: TRIAL_LOG family `{FAMILY}`, 판정 1건 (−20% 손절) · 누적 시도 {total_trials():,}건 · 실행 {res['made']} ET")
    a("- 기준 = SW1 느린 PT-1 (swing_1to2m_v1): 그날 PT-1 후보를 CCS 순으로, 5칸 · 다음 날 시가 매수(하루 1개) · "
      "42거래일 뒤 시가 매도 · 편도 0.1% · $5,000 · 2016-01-04 ~ 2025-09-30")
    a("- 손절 규칙: 그날 종가 ≤ 매수가 × (1 − 손절 폭) 이면 다음 날 시가에 판다 (PT-1 기본과 같은 종가 판정 — 갭은 막지 못한다). "
      f"빈 칸은 평소처럼 다시 채우고, 손절한 종목은 {COOLDOWN}거래일 동안 다시 사지 않는다.")
    a("- 장중 손절 주문(참고): 그날 저가가 선에 닿으면 min(시가, 선)에 그날 판다 — 증권사에 걸어 두는 손절 주문과 같다.")
    a("")
    a("## 판정")
    a("")
    v = vsn[JUDGED]
    a("| 항목 | 값 | 기준 | 결과 |")
    a("|---|---|---|---|")
    a(f"| −20% 손절 판 − 손절 없는 판, Sharpe 차이 [95%] | {v['ΔSharpe']:+.2f} [{v['ΔSharpe_하한']:+.2f}, {v['ΔSharpe_상한']:+.2f}] · "
      f"z ≈ {bootstrap_z(v):+.2f} | 하한 > 0 채택 후보 · 상한 < 0 기각 | **{primary}** |")
    for g, name in GROUPS.items():
        d = info["delta"][g]
        a(f"| (b) 보험료 — {name}: CAGR 차이 중간값 | {_pp(d['cagr'])} | ≥ −1.0%p | {'✓' if d['cagr'] >= PREMIUM_MIN else '✕'} |")
    for g, name in GROUPS.items():
        d = info["delta"][g]
        ok = d["worst2"] >= TAIL_MIN and d["mdd"] >= MDD_TOL
        a(f"| (c) 보험금 — {name}: 가장 나쁜 2% 거래 · MDD 차이 중간값 | {_pp(d['worst2'])} · {_pp(d['mdd'])} | "
          f"≥ +5%p · ≥ −2%p | {'✓' if ok else '✕'} |")
    a("")
    a(f"**보험 판정: {info['insurance']}**")
    a("")
    a("'가장 나쁜 2% 거래' = 거래 50건 중 가장 나쁜 1건꼴의 평균 손실. 예: 283건이면 가장 나쁜 6건의 평균.")
    a("")
    a("## SW1 손절 폭별 (2016-01 ~ 2025-09)")
    a("")
    a("| 손절 | Sharpe | CAGR | MDD | 가장 나쁜 1달 | 거래 | 손절 건수 (평균 · 가장 깊은) | 승률 | 거래 평균 | 가장 나쁜 2% 거래 | "
      "가장 나쁜 거래 | −25% 넘게 잃은 거래 | 손절 없음 대비 Sharpe 차이 [95%] |")
    a("|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    s = S["spy"]
    a(f"| SPY 보유 | {s['sharpe']:.2f} | {_p(s['cagr'])} | {_p(s['mdd'])} | {_p(s['worst21'])} | | | | | | | | |")
    if res.get("pt1"):
        p1 = res["pt1"]
        a(f"| 지금 PT-1 (엔진 BASE-L, 3칸 · −10% 손절 · 트레일링) | {p1['sharpe']:.2f} | {_p(p1['cagr'])} | {_p(p1['mdd'])} | | 616 | | 51% | +0.48% | | | | |")
    for name in VARIANTS:
        r = st[name]
        stop = "—" if name == "없음" else f"{r['stops']}건 ({_p(r['stop_mean'])} · {_p(r['stop_worst'], 0)})"
        ci = "—" if name == "없음" else (f"{vsn[name]['ΔSharpe']:+.2f} [{vsn[name]['ΔSharpe_하한']:+.2f}, "
                                        f"{vsn[name]['ΔSharpe_상한']:+.2f}]")
        a(f"| {LABEL[name]} | {r['sharpe']:.2f} | {_p(r['cagr'])} | {_p(r['mdd'])} | {_p(r['worst21'])} | {r['n']} | {stop} | "
          f"{_p(r['win'], 0, False)} | {_p(r['mean'], 2)} | {_p(r['worst2'])} | {_p(r['worst'], 0)} | {_p(r['le25'], 1, False)} | {ci} |")
    a("")
    for k in ("없음", JUDGED):
        e = S["vs_spy"][k]
        a(f"- {LABEL[k]} SPY 대비 Sharpe 차이: {e['ΔSharpe']:+.2f} [{e['ΔSharpe_하한']:+.2f}, {e['ΔSharpe_상한']:+.2f}] · p {e['p_개선아님']:.3f}")
    a("")
    a("## 무작위 3묶음 — 손절이 보통 하는 일 (seed 20개, 손절 판 − 손절 없음 중간값)")
    a("")
    a("고르는 법(신호)을 빼고 손절만의 효과를 본다. 같은 seed 는 첫 손절 전까지 같은 종목을 산다.")
    a("")
    for g, name in GROUPS.items():
        G = res["groups"][g]
        b = G["base_median"]
        a(f"### {name}")
        a("")
        a(f"손절 없음 중간값: Sharpe {b['sharpe']:.2f} (범위 {G['base_range'][0]:.2f}~{G['base_range'][1]:.2f}) · CAGR {_p(b['cagr'])} · "
          f"MDD {_p(b['mdd'])} · 가장 나쁜 2% 거래 {_p(b['worst2'])} · 승률 {_p(b['win'], 0, False)}")
        a("")
        a("| 손절 | CAGR 차이 | MDD 차이 | 가장 나쁜 2% 거래 차이 | 가장 나쁜 1달 차이 | Sharpe 차이 | 승률 차이 | Sharpe 가 나아진 seed |")
        a("|---|---|---|---|---|---|---|---|")
        for name_v in VARIANTS:
            if name_v == "없음":
                continue
            d = G["delta"][name_v]
            a(f"| {LABEL[name_v]} | {_pp(d['cagr'])} | {_pp(d['mdd'])} | {_pp(d['worst2'])} | {_pp(d['worst21'])} | "
              f"{d['sharpe']:+.2f} | {_pp(d['win'], 0)} | {d['sharpe_better'] * 100:.0f}% |")
        a("")
    a("## 손절로 판 종목은 그 뒤 어떻게 됐나 (SW1 −20%)")
    a("")
    r20 = st[JUDGED]
    a(f"- 손절 {r20['stops']}건, 실제 손실 평균 {_p(r20['stop_mean'])} · 가장 깊은 {_p(r20['stop_worst'], 0)} — "
      "종가로 보고 다음 날 시가에 팔기 때문에 −20% 보다 깊다 (밤사이 갭).")
    A = S.get("after")
    if A:
        a(f"- 판 뒤 원래 만기까지: 그 종목 평균 {_p(A['ret_mean'])} (중간값 {_p(A['ret_median'])}) vs 같은 기간 SPY {_p(A['spy_mean'])} · "
          f"오른 비율 {_p(A['up_share'], 0, False)} · SPY 보다 나은 비율 {_p(A['beat_spy'], 0, False)}")
    a("")
    a("## 손절 없는 SW1 — 보유 중 얼마나 빠졌다가 돌아왔나")
    a("")
    M = S["mae"]
    a(f"- 보유 중 종가가 한 번이라도 매수가보다 −10% · −20% · −30% 아래로 간 거래: {_p(M['le10'], 0, False)} · "
      f"{_p(M['le20'], 0, False)} · {_p(M['le30'], 0, False)}")
    a(f"- −20% 아래로 갔던 {M['deep_n']}건 중 결국 이익으로 끝난 것 {M['deep_recovered']}건 · 최종 수익 평균 {_p(M['deep_final_mean'])} "
      f"(중간값 {_p(M['deep_final_median'])})")
    a("- 가장 나쁜 5건: " + " · ".join(f"{w['ticker']} {w['entry']} 최종 {_p(w['ret'], 0)} (보유 중 최저 {_p(w['mae'], 0)})"
                                      for w in M["worst5"]))
    a("")
    P = res.get("post_hoc")
    if P:
        a("## 사후 분석 (판정 아님) — 왜 손절 폭마다 결과가 들쭉날쭉한가")
        a("")
        q = P["sw1"]
        a(f"- SW1: 첫 손절은 {q['first_stop']}. 그 뒤 빈 칸이 다른 날 생기면서 사는 순서가 바뀐다 — 손절 없는 판 {q['n_none']}건과 "
          f"−20% 판 {q['n_s20']}건 중 같은 날 같은 종목을 산 거래는 {q['same_trades']}건뿐.")
        a("- 손절 없는 판의 SPY 대비 대박 5건을 −20% 판도 샀나: " + " · ".join(
            f"{t['ticker']} {t['entry']} {_p(t['ret'], 0)} {'○' if t['in_s20'] else '✕'}" for t in q["top_none"]))
        a("- −20% 판의 대박 5건: " + " · ".join(f"{t['ticker']} {t['entry']} {_p(t['ret'], 0)}" for t in q["top_s20"]))
        a("")
        a("경로를 고정한 직접 효과: 손절 없는 판의 거래를 그대로 두고, 종가가 −20% 아래로 간 거래만 '다음 날 시가에 팔고 남은 기간은 SPY'"
          "로 바꿔 계산한다 (사는 순서가 안 바뀌므로 운이 빠진다).")
        a("")
        a("| 묶음 | 손절에 걸린 거래 (중간값) | 걸린 거래 1건당 차이 | 연수익 차이 (중간값 [95%]) | 가장 나쁜 2% 거래: 그대로 → 손절 |")
        a("|---|---|---|---|---|")
        d = q["direct"]
        a(f"| SW1 (그대로 1개) | {d['hit']}건 / {d['n']} | {_pp(d['d_hit'])} | {_pp(d['d_year'], 2)} | "
          f"{_p(d['worst2_act'])} → {_p(d['worst2_cf'])} |")
        for g, name in GROUPS.items():
            G = P["groups"][g]
            m, lo_, hi_ = G["d_year_ci"]
            a(f"| {name} | {G['hit']:.0f}건 | {_pp(G['d_hit'])} | {_pp(m, 2)} [{_pp(lo_, 2)}, {_pp(hi_, 2)}] | "
              f"{_p(G['worst2_act'])} → {_p(G['worst2_cf'])} |")
        a("")
        a("판정에 쓴 seed 20개 중간값(−20% − 손절 없음)의 불확실성 (seed 재표본 95% 구간):")
        a("")
        a("| 묶음 | CAGR 차이 | MDD 차이 | 가장 나쁜 2% 거래 차이 |")
        a("|---|---|---|---|")
        for g, name in GROUPS.items():
            C = P["ci"][g]
            a(f"| {name} | " + " | ".join(f"{_pp(C[k][0])} [{_pp(C[k][1])}, {_pp(C[k][2])}]" for k in ("cagr", "mdd", "worst2")) + " |")
        a("")
    a("## 한계")
    a("")
    a("- 개발 구간(2016~2025)은 4,500번 넘는 시험에 쓰였다. 확인 구간(2006~2015)은 지금 야후에 남은 종목만 있다 — "
      "망해서 사라진 종목이 빠져 있어 손절의 보호 효과를 실제보다 작게 잴 수 있다.")
    a("- 단순 시뮬레이터 (scripts/swing_research.py). 종가 판정 손절은 밤사이 갭 하락을 막지 못한다.")
    a("- 손절 폭 −10 · −15 · −25 · −30% 와 장중 주문은 참고다 — 여기서 더 좋아 보여도 이 시험으로 채택하지 않는다.")
    return "\n".join(L) + "\n"


def cmd_report(args: argparse.Namespace) -> int:
    res = json.loads(RESULTS.read_text())
    if "post_hoc" not in res:
        res["post_hoc"] = post_hoc(res)
        RESULTS.write_text(json.dumps(res, ensure_ascii=False, indent=1, default=float))
    primary, info = judge(res)
    REPORT.write_text(report_md(res, primary, info), encoding="utf-8")
    print(f"[report] {REPORT}")
    print(JUDGED, primary, "|", info["insurance"], info["checks"])
    if not args.no_log:
        S = res["sw1"]
        r, v = S["stats"][JUDGED], S["vs_none"][JUDGED]
        base = S["stats"]["없음"]
        d = info["delta"]
        memo = (f"SW1 −20% 손절 (종가 판정 → 다음 날 시가, 21거래일 재매수 금지): Sharpe {r['sharpe']:.2f} · CAGR {_p(r['cagr'])} · "
                f"MDD {_p(r['mdd'])} vs 손절 없음 {base['sharpe']:.2f} · {_p(base['cagr'])} · {_p(base['mdd'])}, "
                f"차이 {v['ΔSharpe']:+.2f} [{v['ΔSharpe_하한']:+.2f}, {v['ΔSharpe_상한']:+.2f}]; 손절 {r['stops']}건 평균 {_p(r['stop_mean'])}; "
                f"가장 나쁜 2% 거래 {_p(r['worst2'])} vs {_p(base['worst2'])}; 무작위 CAGR 차이 중간값 "
                + " · ".join(f"{g} {_pp(d[g]['cagr'])}" for g in GROUPS)
                + "; 가장 나쁜 2% 차이 " + " · ".join(f"{g} {_pp(d[g]['worst2'])}" for g in GROUPS)
                + "; MDD 차이 " + " · ".join(f"{g} {_pp(d[g]['mdd'])}" for g in GROUPS)
                + f"; 보험 판정: {info['insurance']}")
        P = res.get("post_hoc")
        if P:
            memo += ("; 사후(판정 아님): 첫 손절 뒤 사는 순서가 바뀌어 같은 거래 "
                     f"{P['sw1']['same_trades']}/{P['sw1']['n_none']}건 — 계좌 차이는 경로 운, 경로 고정 직접 효과 연 "
                     + " · ".join(f"{g} {_pp(P['groups'][g]['d_year'], 2)}" for g in GROUPS))
        log_trials(STEP, FAMILY, N_TESTS, [{"test_id": JUDGED, "t": f"{bootstrap_z(v):.2f}", "판정": primary, "메모": memo}])
        print("[report] TRIAL_LOG 결과 기록")
    return 0


def cmd_register(_args: argparse.Namespace) -> int:
    if TRIAL_LOG.exists() and FAMILY in TRIAL_LOG.read_text(encoding="utf-8-sig"):
        print(f"[register] {FAMILY} 이미 등록됨")
        return 0
    rows = [
        {"test_id": "(등록)", "판정": "등록",
         "메모": "2달 스윙 넓은 손절 1건 (scripts/swing_stop_research.py, swing_research 시뮬레이터). 기준 = SW1 느린 PT-1 손절 없음 "
                 "(swing_1to2m_v1), 개발 2016-01-04~2025-09-30 · 5칸 · 42거래일 · 편도 0.1%. 통계 = S20 − 손절 없음 일간 Sharpe 차이 "
                 "20일 블록 부트스트랩 2,000: 하한>0 채택 후보 · 상한<0 기각 · 그 밖 운과 구분 안 됨. 보험 판정(실전 권고) = (a) 기각 아님 "
                 "+ (b) 무작위 3묶음(같은 날 PT-1 후보 중 무작위 2016~25 · S&P 무작위 2016~25 · S&P 무작위 2006~15, 각 seed 20, 손절 유무만 "
                 "다름) CAGR 차이 중간값 ≥ −1.0%p + (c) 같은 3묶음 가장 나쁜 2% 거래 평균 +5%p 이상 · MDD 중간값 −2%p 이내. "
                 "참고(채택 불가): −10/−15/−25/−30% · 장중 손절 주문 −20% · 손절 뒤 원래 만기까지 수익 · 손절 없는 SW1 보유 중 최저점. "
                 "등록 전에 본 것: SW1 결과 · PT-1 −10% 손절 뒤 20일 +4.8% 반등; SW1 거래의 보유 중 최저점은 안 봄"},
        {"test_id": JUDGED, "판정": "등록",
         "메모": "SW1 + −20% 손절: 그날 종가 ≤ 매수가 × 0.80 이면 다음 날 시가 매도(갭 그대로), 빈 칸은 평소처럼 다시 채움"
                 "(하루 1개, 남은 현금 ÷ 빈 칸), 손절 종목 21거래일 재매수 금지. 나머지 SW1 그대로"},
    ]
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
