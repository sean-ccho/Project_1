"""웹사이트용 dashboard.json 내보내기 — 파싱·요약·차트 목록 (네트워크·git 없음)."""
import json
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import web_export.dashboard as wd


def test_parse_score_and_health() -> None:
    assert wd.parse_score("★★★★★ (11.5)") == 11.5
    assert wd.parse_score("") is None
    assert wd.parse_health("100 (A+) · 매출+48% 마진+25% 이익+86%") == {
        "score": 100, "grade": "A+", "detail": "매출+48% 마진+25% 이익+86%"}
    assert wd.parse_health("55 (D)") == {"score": 55, "grade": "D", "detail": None}
    assert wd.parse_health(float("nan")) is None


def test_label_strips_numbering_and_emoji() -> None:
    assert wd._label("1. 매수 후보") == "매수 후보"
    assert wd._label("📈 모멘텀") == "모멘텀"
    assert wd._label("—") is None
    assert wd._patterns("이중천장, 골든크로스") == ["이중천장", "골든크로스"]


def test_ticker_info_handles_missing_values() -> None:
    row = pd.Series({"회사": "Figma, Inc.", "현재가격": 21.76, "전략구분": "—", "매수적합도_표시": "★★★★☆ (4.5)",
                     "판단": "5. 관망 약세", "[헬스체크]": "55 (D) · 매출+48%", "RSI": float("nan"),
                     "next_earnings_date": pd.NaT, "일봉패턴": None, "market": "sp500"})
    info = wd.ticker_info(row)
    assert info["strategy"] is None and info["verdict"] == "관망 약세" and info["score"] == 4.5
    assert info["rsi"] is None and info["earnings_date"] is None and info["patterns"]["daily"] == []
    json.dumps(info, allow_nan=False)  # NaN 이 남아 있으면 실패


def test_trade_summary_groups_exit_reasons() -> None:
    trades = [
        {"ticker": "A", "entry_date": "2026-04-02", "exit_date": "2026-04-10", "return_pct": 0.2, "exit_reason": "목표가(+20%)"},
        {"ticker": "B", "entry_date": "2026-04-05", "exit_date": "2026-04-20", "return_pct": -0.05, "exit_reason": "트레일링(-5%)"},
        {"ticker": "C", "entry_date": "2026-04-08", "exit_date": "2026-04-15", "return_pct": -0.03, "exit_reason": "트레일링(-3%)"},
    ]
    s = wd.trade_summary(trades)
    assert s["count"] == 3 and s["wins"] == 1 and s["first_entry"] == "2026-04-02"
    assert [r["reason"] for r in s["by_reason"]] == ["목표가", "트레일링"]
    assert s["by_reason"][1]["count"] == 2
    assert [h["return"] for h in s["history"]] == [0.2, -0.03, -0.05]  # 청산일 순
    assert s["history"][1]["ticker"] == "C"
    assert s["recent"][0]["ticker"] == "B"  # 최근 청산이 먼저


def test_list_chart_files_keeps_latest_per_timeframe(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "charts" / "screenshots_sp500"
    for name in ("NBM.V/NBM.V_Daily_20261014_063540.png", "NBM.V/NBM.V_Daily_20261015_062204.png",
                 "FIG/FIG_Weekly_20261015_063508.png", "FIG/notes.txt"):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(b"")
    monkeypatch.chdir(tmp_path)
    found = wd.list_chart_files("charts/screenshots_sp500", "screenshots-sp500")
    assert found == {
        "NBM.V": {"Daily": "charts/screenshots_sp500/NBM.V/NBM.V_Daily_20261015_062204.png"},
        "FIG": {"Weekly": "charts/screenshots_sp500/FIG/FIG_Weekly_20261015_063508.png"},
    }
    assert wd._captured_at(found) == "2026-10-15T06:35:08Z"


def test_ticker_info_fundamentals_keep_yfinance_units() -> None:
    row = pd.Series({"회사": "Airbnb", "fund_revenue_growth": 0.165, "fund_debt_to_equity": 32.004,
                     "fund_free_cashflow": 3206874880.0, "fund_earnings_growth": float("nan"),
                     "52주포지션": 0.7645, "시장상대강도": -0.034})
    info = wd.ticker_info(row)
    f = info["fundamentals"]
    assert f["revenue_growth"] == 0.165 and f["debt_to_equity"] == 32.0 and f["free_cashflow"] == 3206874880.0
    assert f["earnings_growth"] is None and f["roe"] is None  # NaN·컬럼 없음 → None
    assert info["position_52w"] == 0.7645 and info["rel_market"] == -0.034 and info["insider"] is None
    json.dumps(info, allow_nan=False)


def test_parse_health_keeps_item_count_and_na() -> None:
    """받은 항목이 8개 미만이면 끝에 ' · 5/8개 항목' (screener.health_score) — detail 로 그대로, 'N/A' 는 점수 없음."""
    assert wd.parse_health("100 (A+) · 매출+10% 마진+35% 이익+10% · 5/8개 항목") == {
        "score": 100, "grade": "A+", "detail": "매출+10% 마진+35% 이익+10% · 5/8개 항목"}
    assert wd.parse_health("N/A") == {"score": None, "grade": None, "detail": "N/A"}


def test_fundamentals_currency_codes() -> None:
    """보고 통화 · 거래 통화 — Sony 는 JPY · USD. 스냅샷의 빈 값('nan'·'None' 글자)과 이상한 값은 None."""
    f = wd.ticker_info(pd.Series({"fund_fin_ccy": "JPY", "fund_ccy": "usd", "fund_free_cashflow": 2.3e12}))["fundamentals"]
    assert (f["fin_ccy"], f["ccy"]) == ("JPY", "USD")
    for blank in ("nan", "None", None, float("nan"), "", "US Dollar"):
        assert wd.ticker_info(pd.Series({"fund_fin_ccy": blank}))["fundamentals"]["fin_ccy"] is None
    json.dumps(f, allow_nan=False)


def test_load_held_adds_only_unknown_same_day_tickers(tmp_path: Path) -> None:
    """보유 · 고정 종목 보충 표 — 선별 표에 이미 있는 종목 · 다른 일봉 날짜 줄은 빼고, 시장 키를 붙인다."""
    pd.DataFrame({"티커": ["MORN", "NBM.V", "XOM", "OLD"], "_bar_date": ["2026-11-17"] * 3 + ["2026-11-10"],
                  "[헬스체크]": ["85 (A) · 매출+5%", "25 (F) · 매출?", "100 (A+)", "50 (D)"]}).to_parquet(
        tmp_path / wd.HELD_FILE)
    held = wd.load_held(tmp_path, {"XOM"}, "2026-11-17")
    assert held["티커"].tolist() == ["MORN", "NBM.V"]
    assert held["market"].tolist() == ["nasdaq", "tsxv"]
    assert wd.ticker_info(held.iloc[0])["health"] == {"score": 85, "grade": "A", "detail": "매출+5%"}
    assert wd.load_held(tmp_path / "없음", set(), "2026-11-17").empty
    assert wd._held_market("RY.TO") == "tsx" and wd._held_market("AAPL") == "sp500"


def test_ticker_info_dividends() -> None:
    """배당 — 지금 받는 배당 (최근 정기 배당 × 1년 횟수 ÷ 가격). 특별배당만이면 0, 이상한 값·모르면 None."""
    def div(**kw):
        f = wd.ticker_info(pd.Series({"현재가격": 12.0, **kw}))["fundamentals"]
        return f["dividend_yield"], f["annual_dividend"]

    # 배당을 줄인 종목(TELUS 0.418 → 0.188/분기): Yahoo 는 옛 1.44 — 일봉 기록 값을 쓴다
    assert div(dividend_rate=0.752, fund_dividend_rate=1.44) == (0.0627, 0.752)
    # 특별배당만 (Yahoo 정기 배당 없음) → 없음
    assert div(dividend_rate=22.0, fund_dividend_rate=0.0) == (0.0, 0.0)
    # 1주당 $453 같은 데이터 오류 → 모름
    assert div(dividend_rate=453.6, fund_dividend_rate=453.6) == (None, None)
    # Yahoo 정보를 못 받은 날은 기록 값, 기록 계산이 없는 옛 스냅샷은 Yahoo 값, 둘 다 없으면 모름
    assert div(dividend_rate=1.2, fund_dividend_rate=float("nan")) == (0.1, 1.2)
    assert div(fund_dividend_rate=0.6) == (0.05, 0.6)
    assert div() == (None, None)


def test_ticker_info_industry() -> None:
    """업종 — yfinance 영어 그대로. 실전 스냅샷의 'nan'·'None' 글자와 없는 칸은 None."""
    assert wd.ticker_info(pd.Series({"fund_industry": "Medical Devices"}))["industry"] == "Medical Devices"
    for v in ("nan", "None", "", None, float("nan")):
        assert wd.ticker_info(pd.Series({"fund_industry": v}))["industry"] is None
    assert wd.ticker_info(pd.Series({"회사": "X"}))["industry"] is None


def test_insider_info_signals(monkeypatch) -> None:
    import screener.insider as ins

    df = pd.DataFrame([
        {"티커": "AAA", "insider_buy_count": 3, "insider_sell_count": 0, "insider_net_value": 860000.0,
         "insider_last_trade_date": "2026-10-01", "내부자(90일)": "🟢 클러스터매수 · 매수 3/매도 0 · 순 +$860K (~10-01)"},
        {"티커": "BBB", "insider_buy_count": 1, "insider_sell_count": 2, "insider_net_value": -1.2e6,
         "insider_last_trade_date": "2026-09-20", "내부자(90일)": "🟢 매수 · 매수 1/매도 2 · 순 -$1.2M (~09-20)"},
        {"티커": "CCC", "insider_buy_count": 0, "insider_sell_count": 4, "insider_net_value": -5e5,
         "insider_last_trade_date": "2026-09-02", "내부자(90일)": "🔴 매도 · 매수 0/매도 4 · 순 -$500K (~09-02)"},
        {"티커": "DDD", "insider_buy_count": 0, "insider_sell_count": 0, "insider_net_value": 0.0,
         "insider_last_trade_date": "", "내부자(90일)": "—"},
    ])
    monkeypatch.setattr(ins, "fetch_insider_snapshots", lambda tickers, use_cache=True: df)
    out = wd.insider_info(["AAA", "BBB", "CCC", "DDD"], cache_only=False)
    assert [out[t]["signal"] for t in ("AAA", "BBB", "CCC", "DDD")] == ["cluster_buy", "buy", "sell", None]
    assert out["BBB"] == {"buys": 1, "sells": 2, "net_value": -1200000.0, "last_date": "2026-09-20", "signal": "buy"}
    assert out["DDD"]["last_date"] is None


def test_insider_info_failure_is_empty(monkeypatch) -> None:
    import screener.insider as ins

    def boom(tickers, use_cache=True):
        raise RuntimeError("openinsider down")

    monkeypatch.setattr(ins, "fetch_insider_snapshots", boom)
    assert wd.insider_info(["AAA"], cache_only=False) == {}


def test_insider_info_cache_only_skips_uncached(monkeypatch) -> None:
    import screener.insider as ins

    asked: list[list[str]] = []

    def fake(tickers, use_cache=True):
        asked.append(list(tickers))
        return pd.DataFrame([{"티커": t, "insider_buy_count": 1, "insider_sell_count": 0, "insider_net_value": 1.0,
                              "insider_last_trade_date": "2026-10-01", "내부자(90일)": "🟢 매수"} for t in tickers])

    monkeypatch.setattr(ins, "fetch_insider_snapshots", fake)
    monkeypatch.setattr(ins, "has_fresh_cache", lambda t: t == "AAA")
    assert list(wd.insider_info(["AAA", "BBB"])) == ["AAA"] and asked == [["AAA"]]  # 캐시 없는 BBB 는 조회 안 함
    monkeypatch.setattr(ins, "has_fresh_cache", lambda t: False)
    assert wd.insider_info(["BBB"]) == {} and len(asked) == 1  # 전부 없으면 조회 자체를 안 함


def test_golden_cross_lists_by_market() -> None:
    ranked = pd.DataFrame([
        {"티커": "AAA", "market": "sp500", "일봉패턴": "골든크로스임박", "주봉패턴": "골든크로스", "월봉패턴": "",
         "일봉_MA갭": -0.012, "주봉_MA갭": 0.02, "월봉_MA갭": 0.3},
        {"티커": "BBB", "market": "nasdaq", "일봉패턴": "골든크로스", "주봉패턴": "", "월봉패턴": "",
         "일봉_MA갭": 0.2, "주봉_MA갭": 0.0, "월봉_MA갭": 0.0},  # 5% 넘게 벌어진 교차는 빠진다
        {"티커": "CCC", "market": "nasdaq", "일봉패턴": "데드크로스", "주봉패턴": "", "월봉패턴": "골든크로스임박",
         "일봉_MA갭": -0.1, "주봉_MA갭": 0.0, "월봉_MA갭": -0.03},
    ])
    out = wd.golden_cross_lists(ranked)
    assert out["sp500"] == [{"ticker": "AAA", "timeframes": [{"tf": "daily", "gap": -0.012}, {"tf": "weekly", "gap": 0.02}]}]
    assert out["nasdaq"] == [{"ticker": "CCC", "timeframes": [{"tf": "monthly", "gap": -0.03}]}]
    info = wd.ticker_info(pd.Series({"거래량돌파배수": 2.345, "일봉_MA갭": -0.0123, "주봉_MA갭": float("nan"),
                                     "주봉_예고": "골든크로스", "월봉_예고": ""}))
    assert info["vol_ratio"] == 2.35 and info["ma_gap"] == {"daily": -0.0123, "weekly": None, "monthly": None}
    assert info["preview"] == {"weekly": "골든크로스", "monthly": None}  # 예고 없음('') → None
    assert info["golden"] is None


def test_benchmark_block(monkeypatch):
    """SPY 종가 → [[날짜, 값], ...] (tz 제거, 소수 4자리). 받기 실패면 None."""
    import pandas as pd
    import paper_trading.benchmarks as bm
    from web_export.dashboard import benchmark_block

    idx = pd.DatetimeIndex(["2026-10-14", "2026-10-15"]).tz_localize("America/New_York")
    monkeypatch.setattr(bm, "load_spy_close", lambda period="6y": pd.Series([600.123456, 601.5], index=idx))
    assert benchmark_block() == {"ticker": "SPY", "closes": [["2026-10-14", 600.1235], ["2026-10-15", 601.5]]}
    monkeypatch.setattr(bm, "load_spy_close", lambda period="6y": pd.Series(dtype=float))
    assert benchmark_block() is None


def test_all_charts_merges_sources_and_orders_by_score(monkeypatch, tmp_path) -> None:
    """전체차트: 두 시장의 모든 종목 (점수 순, 지수 ETF 제외), 이미지는 차트분석 PNG 먼저 → 전체차트 WebP."""
    from screener import config as cfg
    monkeypatch.chdir(tmp_path)
    for d, f in (("charts/sp500x/AAA", "AAA_Daily_20261016_060000.png"), ("charts/allx/BBB", "BBB_Daily_20261016_070000.webp"),
                 ("charts/allx/CCC", "CCC_Weekly_20261016_070000.webp")):
        Path(d).mkdir(parents=True)
        (Path(d) / f).write_bytes(b"x")
    monkeypatch.setattr(cfg, "CHARTS_OUTPUT_DIR", "charts/sp500x")
    monkeypatch.setattr(cfg, "CHARTS_SIGNALS2_OUTPUT_DIR", "charts/nasdaqx")
    monkeypatch.setattr(wd, "ALL_CHARTS", ("charts/allx", "screenshots-all"))
    ranked = pd.DataFrame({"티커": ["AAA", "BBB", "SPY", "CCC"], "매수적합도": [5.0, 7.0, 1.0, 6.0],
                           "market": ["sp500", "sp500", "sp500", "nasdaq"]})
    out = wd.build_all_charts(ranked, {"AAA": 1}, "o/r")
    sp = next(m for m in out if m["key"] == "sp500")
    assert [it["ticker"] for it in sp["items"]] == ["BBB", "AAA"]
    assert sp["items"][0]["images"]["Daily"].endswith("/screenshots-all/charts/allx/BBB/BBB_Daily_20261016_070000.webp")
    assert sp["items"][1]["held"] and "screenshots-sp500" in sp["items"][1]["images"]["Daily"]
    nq = next(m for m in out if m["key"] == "nasdaq")
    assert nq["items"][0]["images"] == {"Weekly": nq["items"][0]["images"]["Weekly"]}


def test_list_chart_files_prefers_webp_copy(monkeypatch, tmp_path) -> None:
    """같은 이름의 .png · .webp 사본(charts.webp_convert)이 있으면 WebP, 더 새 캡처는 PNG 뿐이어도 그쪽."""
    monkeypatch.chdir(tmp_path)
    d = Path("charts/sp500x/AAA")
    d.mkdir(parents=True)
    for f in ("AAA_Daily_20261103_074630.png", "AAA_Daily_20261103_074630.webp",
              "AAA_Weekly_20261102_074630.webp", "AAA_Weekly_20261103_074630.png"):
        (d / f).write_bytes(b"x")
    assert wd.list_chart_files("charts/sp500x", "screenshots-sp500") == {"AAA": {
        "Daily": "charts/sp500x/AAA/AAA_Daily_20261103_074630.webp",
        "Weekly": "charts/sp500x/AAA/AAA_Weekly_20261103_074630.png",
    }}


def test_trade_log_with_spy() -> None:
    """거래로그 = $5,000 계좌 기준 (3자리 나눠 정수 주식, 편도 0.1%) + 같은 기간 SPY. 시트 줄(sheet_log)도 같은 숫자."""
    idx = pd.to_datetime(["2026-10-01", "2026-10-08", "2026-10-15"])
    spy = pd.Series([100.0, 102.0, 101.0], index=idx)
    trades = [{"ticker": "A", "entry_date": "2026-10-01", "exit_date": "2026-10-08", "return_pct": 0.05,
               "entry_price": 10.0, "exit_price": 10.5, "exit_reason": "목표가", "strategy": "📈 모멘텀"},
              {"ticker": "B", "entry_date": "2026-10-08", "exit_date": "2026-10-15", "return_pct": -0.02,
               "entry_price": 20.0, "exit_price": 19.6}]
    positions = [{"ticker": "C", "entry_date": "2026-10-15", "entry_price": 50.0}]
    log = wd.trade_log(trades, spy, positions)
    assert [x["ticker"] for x in log] == ["B", "A"]                      # 최근 청산 먼저
    a = log[1]
    assert a["shares"] == 166 and a["cost"] == 1661.66                   # $5,000 ÷ 3 자리 → 166주 (비용 포함 1661.66)
    assert abs(a["return"] - (a["proceeds"] / a["cost"] - 1)) < 1e-4 and a["return"] < 0.05   # 비용 빼서 5% 보다 작다
    assert a["spy_return"] == 0.02 and abs(a["vs_spy"] - (a["return"] - 0.02)) < 1e-4
    sheet = wd._sheet_log_json(wd.sheet_log(trades, positions, spy))
    assert [(e["date"], e["side"], e["ticker"]) for e in sheet] == [
        ("2026-10-01", "buy", "A"), ("2026-10-08", "sell", "A"), ("2026-10-08", "buy", "B"),
        ("2026-10-15", "sell", "B"), ("2026-10-15", "buy", "C")]      # 같은 날: 다른 종목 매도 → 매수
    assert sheet[1]["pnl"] == a["pnl"] and sheet[1]["strategy"] == "모멘텀"
    assert wd.trade_log(trades)[0]["spy_return"] is None


def test_spark_block_weekly_shape_for_dashboard_stocks() -> None:
    """매수 후보 · 차트 목록 미니 차트 — 받은 일봉(yfinance 심볼: BRK.B → BRK-B)에서 주봉 1년 모양 (2026-11-06)."""
    from web_export.market_summary import SPARK_WEEKS

    idx = pd.bdate_range("2025-01-01", periods=300)
    up = pd.DataFrame({"Close": [float(i + 1) for i in range(300)]}, index=idx)
    out = wd.spark_block(["BRK.B", "NONE"], {"BRK-B": up})
    assert list(out) == ["BRK.B"] and len(out["BRK.B"]) == SPARK_WEEKS
    assert wd.spark_block(["BRK.B"], {}) == {}


def test_swing_block_reads_account_dir_or_none(tmp_path: Path) -> None:
    """2026-11-29 PT-스윙 — data/paper_trading/pt_swing 계좌 파일 → swing 칸 (없으면 None, 사이트는 '아직 기록 없음')."""
    assert wd.swing_block(tmp_path, {}, with_prices=False) is None
    d = tmp_path / "pt_swing"
    d.mkdir()
    (d / "positions.json").write_text(json.dumps([{
        "ticker": "BBB", "entry_price": 100.0, "entry_date": "2026-01-06", "shares": 10.0, "last_close": 110.0,
        "bars_held": 2}]), encoding="utf-8")
    (d / "trades.json").write_text("[]", encoding="utf-8")
    (d / "account.json").write_text(json.dumps({
        "initial_capital": 5000.0, "cash": 3999.0, "pending": [],
        "equity_history": [{"date": "2026-01-06", "equity": 4999.0}, {"date": "2026-01-07", "equity": 5099.0}]}),
        encoding="utf-8")
    v = wd.swing_block(tmp_path, {"BBB": {"company": "Bee Inc"}}, with_prices=False)
    assert v["key"] == "pt_swing" and v["equity"] == 5099.0 and v["spy_equity"] is None
    assert v["positions"][0]["company"] == "Bee Inc" and v["positions"][0]["bars_left"] == 40
    json.dumps(v)
