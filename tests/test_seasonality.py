"""계절성 (2026-12-03, 표시 전용) — web_export.seasonality 순수 함수 + 종목 파일 · 목록 칸 연결 (네트워크 없음)."""
import json
import sys
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from web_export import seasonality as ss  # noqa: E402
from web_export import universe as wu  # noqa: E402


def ym(y: int, m: int) -> int:
    return y * 12 + m - 1


def daily(start: str, end: str, monthly_growth: dict[str, float] | None = None, base: float = 100.0) -> pd.Series:
    """평일 종가 — 매달 끝 종가가 monthly_growth[YYYY-MM] 만큼 오르게 (없으면 그대로). 달 안에서는 마지막 날에만 바뀐다."""
    idx = pd.bdate_range(start, end)
    vals, level = [], base
    for i, d in enumerate(idx):
        last_of_month = i + 1 == len(idx) or idx[i + 1].month != d.month
        if last_of_month:
            level *= 1 + (monthly_growth or {}).get(d.strftime("%Y-%m"), 0.0)
        vals.append(level)
    return pd.Series(vals, index=idx)


def test_monthly_from_daily_complete_months_and_mtd() -> None:
    s = daily("2026-08-10", "2026-12-02", {"2026-09": 0.10, "2026-10": -0.05, "2026-11": 0.02})
    s.iloc[-1] = s.iloc[-2] * 1.03          # 12/2 — 이번 달 지금까지 +3% (12/1 은 11월 말과 같은 값)
    months, mtd = ss.monthly_from_daily(s, "2026-12-02")
    # 8월은 시작 달이라 앞 달 종가가 없다 — 9 · 10 · 11월만
    assert sorted(months) == [ym(2026, 9), ym(2026, 10), ym(2026, 11)]
    assert months[ym(2026, 9)] == pytest.approx(0.10)
    assert months[ym(2026, 10)] == pytest.approx(-0.05)
    assert months[ym(2026, 11)] == pytest.approx(0.02)
    assert mtd == pytest.approx(0.03)


def test_monthly_from_daily_cuts_after_bar_date_and_skips_gap_months() -> None:
    s = daily("2026-01-02", "2026-06-30", {"2026-02": 0.10, "2026-03": 0.10, "2026-05": 0.10})
    s = s[(s.index.month != 4)]                 # 4월 거래가 통째로 없다 → 4월 · 5월 수익률은 빈 칸
    months, mtd = ss.monthly_from_daily(s, "2026-06-15")
    assert ym(2026, 3) in months and ym(2026, 4) not in months and ym(2026, 5) not in months
    assert mtd == pytest.approx(0.0)            # 6/15 까지 — 그 뒤 날짜는 버린다 (6월은 진행 중)
    no_date, mtd2 = ss.monthly_from_daily(s, None)   # 기준일이 없으면 마지막 날짜의 달이 진행 중
    assert ym(2026, 6) not in no_date and mtd2 is not None


def test_encode_decode_roundtrip_and_bad_values() -> None:
    months = {ym(2020, 1): 0.0123, ym(2020, 3): -0.5, ym(2020, 4): 25.0, ym(2020, 5): float("nan")}
    st, r = ss.encode(months)
    # 2월은 빈 달, 4월(+2500%)은 자료 오류, 5월 NaN — 마지막 '좋은' 달(3월)까지만
    assert st == "2020-01" and r == [123, None, -5000]
    assert ss.decode(st, r) == {ym(2020, 1): 0.0123, ym(2020, 3): -0.5}
    assert ss.encode({}) is None and ss.decode(None, [1]) == {} and ss.decode("bad", [1]) == {}


def test_existed_before_and_bench_of() -> None:
    frame_start = pd.Timestamp("2021-12-03")
    assert ss.existed_before(daily("2021-12-03", "2026-12-02"), frame_start)
    assert not ss.existed_before(daily("2024-05-01", "2026-12-02"), frame_start)   # 5년 안에 상장 — 받을 것 없음
    assert ss.bench_of("NBM.V") == "XIC.TO" and ss.bench_of("BBD-B.TO") == "XIC.TO" and ss.bench_of("BRK-B") == "SPY"


def test_refresh_order_new_first_then_retries() -> None:
    today = date(2026, 12, 3)
    cache = {
        "HAVE": {"st": "2000-01", "r": [1], "at": "2026-11-01"},
        "TRIED_TODAY": {"at": "2026-12-03", "tries": 1},
        "RETRY_OLD": {"at": "2026-11-01", "tries": 2},
        "RETRY_NEW": {"at": "2026-12-01", "tries": 1},
        "GAVE_UP": {"at": "2026-11-20", "tries": 3},          # 세 번 실패 — 30일 쉬는 중
        "GAVE_UP_LONG": {"at": "2026-10-01", "tries": 5},     # 30일 넘게 지남 — 다시
    }
    order = ss.refresh_order(["HAVE", "NEW", "TRIED_TODAY", "RETRY_NEW", "RETRY_OLD", "GAVE_UP", "GAVE_UP_LONG", "NEW"],
                             cache, today)
    assert order == ["NEW", "GAVE_UP_LONG", "RETRY_OLD", "RETRY_NEW"]


def test_refresh_budget_failures_and_streak(monkeypatch) -> None:
    today = date(2026, 12, 3)
    calls: list[list[str]] = []

    def fetch(part, d):
        calls.append(list(part))
        return {t: ({ym(2000, 1): 0.01, ym(2000, 2): 0.02}, None) for t in part if t != "BAD"}

    cache: dict = {}
    stats = ss.refresh(["A", "BAD", "B", "C"], cache, today, budget_sec=60, fetch=fetch, batch=2, delay=0, log=lambda m: None)
    assert calls == [["A", "BAD"], ["B", "C"]]
    assert stats == {"want": 4, "ok": 3, "fail": 1, "left": 0}
    assert cache["A"] == {"st": "2000-01", "r": [100, 200], "at": "2026-12-03"}
    assert cache["BAD"] == {"at": "2026-12-03", "tries": 1}

    # 배치가 연속으로 통째 실패하면 (막힘) 그만 — 남은 종목은 다음 밤
    blocked: list[list[str]] = []
    cache2: dict = {}
    stats2 = ss.refresh([f"T{i}" for i in range(10)], cache2, today, budget_sec=60,
                        fetch=lambda part, d: blocked.append(part) or {}, batch=2, delay=0, log=lambda m: None)
    assert len(blocked) == ss.MAX_FAIL_STREAK and stats2["left"] == 10 - 2 * ss.MAX_FAIL_STREAK
    # 시간 한도 0 = 받지 않고 캐시만
    assert ss.refresh(["X"], {}, today, budget_sec=0, fetch=fetch, delay=0, log=lambda m: None)["left"] == 1


def test_collect_merges_cache_history_with_daily_and_monthly_only() -> None:
    today = date(2026, 12, 3)
    close = pd.DataFrame({
        "OLD": daily("2021-12-03", "2026-12-02", {"2026-11": 0.04}),
        "YOUNG": daily("2025-02-10", "2026-12-02", {"2026-11": -0.02}),
    })
    cache = {"OLD": {"st": "2001-01", "r": [100, 200, 300], "at": "2026-11-30"}}   # 그 전 기록은 이미 받아 둠
    fetched: list[list[str]] = []

    def fetch(part, d):
        fetched.append(list(part))
        return {"XIC.TO": ({ym(2010, 1): 0.05, ym(2026, 11): 0.01}, 0.004)} if "XIC.TO" in part else {}

    out = ss.collect(close, ["OLD", "YOUNG", "MISSING"], "2026-12-02", cache, today, monthly_only=["XIC.TO", "GONE.V"],
                     budget_sec=60, fetch=fetch, log=lambda m: None)
    assert fetched == [["XIC.TO", "GONE.V"]]          # OLD 는 캐시에 있고 YOUNG 은 받을 것 없음 → 월봉 요청은 번외 · 기준만
    old_months, old_mtd = out["OLD"]
    assert old_months[ym(2001, 2)] == pytest.approx(0.02) and old_months[ym(2026, 11)] == pytest.approx(0.04)
    assert old_mtd == pytest.approx(0.0)
    assert min(out["YOUNG"][0]) == ym(2025, 3)        # 상장 다음 달부터
    assert "MISSING" not in out and "GONE.V" not in out
    assert out["XIC.TO"] == ({ym(2010, 1): 0.05, ym(2026, 11): 0.01}, 0.004)
    assert cache["XIC.TO"]["st"] == "2010-01"         # 다음 밤 월봉이 막히면 이 기록이라도


def test_month_stats_list_fields_window_and_min_n() -> None:
    stock = {ym(y, 12): (0.05 if y % 2 else -0.01) for y in range(2010, 2026)}      # 12월: 홀수 해 +5% · 짝수 해 −1%
    stock |= {ym(y, 1): 0.02 for y in range(2019, 2026)}                           # 1월은 7번뿐 (2019–2025)
    bench = {ym(y, 12): 0.01 for y in range(2010, 2026)} | {ym(y, 1): 0.0 for y in range(2010, 2026)}
    f = ss.list_fields(stock, bench, "2026-12-02")
    cur = f["cur"]
    # 최근 10년 = 2016–2025 (올해 2026 은 뺀다): 홀수 해 5번 +5%, 짝수 해 5번 −1%
    assert (cur["m"], cur["n"], cur["w"]) == (12, 10, 5)
    assert cur["avg"] == pytest.approx(0.02) and cur["ex"] == pytest.approx(0.01) and cur["ew"] == 5
    assert f["next"] is None                          # 1월은 7번 < LIST_MIN_N
    assert ss.list_fields(stock, None, "2026-12-02")["cur"]["ex"] is None
    assert ss.list_fields(stock, bench, None) is None
    jan = ss.list_fields(stock | {ym(2017, 1): 0.0}, bench, "2027-01-05")   # 1월 기준일 — 2017–2026
    assert jan["cur"]["m"] == 1 and jan["cur"]["n"] == 8 and jan["next"] is None


def test_build_blocks_bench_and_min_months() -> None:
    long = {ym(2015, 1) + i: 0.01 for i in range(24)}
    series = {
        "AAA": (long, 0.02),
        "NBM.V": (long, None),
        "SHORT": ({ym(2026, 1) + i: 0.01 for i in range(5)}, 0.0),
        "SPY": (long, 0.005),
        "XIC.TO": (long, 0.001),
    }
    blocks, fields = ss.build(series, ["AAA", "NBM.V", "SHORT", "NONE"], "2026-12-02")
    assert blocks["AAA"] == {"st": "2015-01", "r": [100] * 24, "mtd": 200, "b": "SPY", "asof": "2026-12-02"}
    assert blocks["NBM.V"]["b"] == "XIC.TO" and blocks["NBM.V"]["mtd"] is None
    assert "SHORT" not in blocks                      # 완성된 달 MIN_MONTHS 미만 — 카드가 안 보인다
    assert fields == {}                               # 2016 년 이후 12월이 없다 → 목록 칸 없음
    assert ss.bench_block(series["SPY"]) == {"st": "2015-01", "r": [100] * 24, "mtd": 50}
    assert ss.bench_block(None) is None


def test_run_end_to_end_cache_roundtrip_and_stock_files(tmp_path: Path) -> None:
    today = date(2026, 12, 3)
    years = {f"{y}-{m:02d}": (0.03 if m == 12 else 0.0) for y in range(2021, 2027) for m in range(1, 13)}
    close = pd.DataFrame({"AAA": daily("2021-12-03", "2026-12-02", years), "SPY": daily("2021-12-03", "2026-12-02")})
    old = {ym(y, m): (0.06 if m == 12 else 0.001) for y in range(2005, 2022) for m in range(1, 13)}

    def fetch(part, d):
        out = {}
        for t in part:
            if t in ("AAA", "SPY", "XIC.TO"):
                out[t] = ({k: (0.0 if t != "AAA" else v) for k, v in old.items()}, 0.0)
        return out

    prev = tmp_path / "prev"
    out_dir = tmp_path / "u"
    blocks, fields, bench = ss.run(close, ["AAA"], "2026-12-02", prev, out_dir, monthly_only=[],
                                   bench=("SPY", "XIC.TO"), budget_sec=60, today=today, fetch=fetch, log=lambda m: None)
    assert blocks["AAA"]["st"] == "2005-01" and blocks["AAA"]["b"] == "SPY"
    # 12월: 2016–2021 은 캐시(+6% · 일봉 첫 완성 달이 2022-01 이라 2021-12 도 캐시), 2022–2025 는 일봉(+3%) — SPY 는 0%
    assert fields["AAA"]["cur"] == {"m": 12, "n": 10, "avg": 0.048, "w": 10, "ex": 0.048, "ew": 10}
    assert set(bench) == {"SPY", "XIC.TO"} and bench["SPY"]["mtd"] == 0
    saved = ss.load_cache(out_dir / "snapshot" / ss.CACHE_NAME)
    assert set(saved) == {"AAA", "SPY", "XIC.TO"}

    # 다음 밤 — 캐시가 있으니 일봉 종목은 월봉을 다시 받지 않는다 (기준 XIC.TO 만 밤마다)
    asked: list[list[str]] = []
    ss.run(close, ["AAA"], "2026-12-02", out_dir / "snapshot", tmp_path / "u2", bench=("SPY", "XIC.TO"), budget_sec=60,
           today=today, fetch=lambda part, d: asked.append(list(part)) or fetch(part, d), log=lambda m: None)
    assert asked == [["XIC.TO"]]

    # 종목 파일 season · 목록 칸 season (시장 파일에도)
    payload = wu.market_payload("sp500", "S&P 500", {"AAA": {"price": 10.0}, "SPY": {"price": 1.0}},
                                bar_date="2026-12-02", counts={})
    assert ss.attach([payload], fields) == 1
    wu.write_payloads(out_dir, [payload], season=blocks)
    one = json.loads((out_dir / "stocks" / "AAA.json").read_text())
    assert one["season"]["st"] == "2005-01" and one["info"]["season"]["cur"]["w"] == 10
    assert json.loads((out_dir / "sp500.json").read_text())["items"]["AAA"]["season"]["cur"]["ew"] == 10


def test_fetch_monthly_parses_adj_close_and_partial_month(monkeypatch) -> None:
    import yfinance as yf

    idx = pd.to_datetime(["2026-09-01", "2026-10-01", "2026-11-01", "2026-12-01"])
    cols = pd.MultiIndex.from_product([["Adj Close", "Close"], ["AAA", "DEAD"]])
    data = np.array([[100, np.nan, 100, np.nan], [110, np.nan, 110, np.nan], [99, np.nan, 99, np.nan],
                     [101.97, np.nan, 101.97, np.nan]])
    frame = pd.DataFrame(data, index=idx, columns=cols)
    monkeypatch.setattr(yf, "download", lambda *a, **k: frame)
    got = ss.fetch_monthly(["AAA", "DEAD"], date(2026, 12, 3))
    assert set(got) == {"AAA"}
    months, mtd = got["AAA"]
    assert months == pytest.approx({ym(2026, 10): 0.10, ym(2026, 11): -0.10})   # 12월은 진행 중 → mtd
    assert mtd == pytest.approx(0.03)
