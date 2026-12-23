"""내계좌 포트폴리오 리포트 기본 테스트."""
import pandas as pd
import numpy as np
import pytest


def _make_ohlcv(n=60) -> pd.DataFrame:
    """간단한 더미 OHLCV 데이터프레임 생성."""
    idx = pd.date_range("2025-01-01", periods=n, freq="D")
    close = pd.Series(np.linspace(10, 15, n) + np.random.default_rng(42).normal(0, 0.2, n))
    df = pd.DataFrame({
        "Open": close - 0.1,
        "High": close + 0.3,
        "Low": close - 0.3,
        "Close": close,
        "Volume": np.random.default_rng(42).integers(100_000, 500_000, n).astype(float),
    }, index=idx)
    return df


def test_calc_indicators_returns_dict():
    from screener.portfolio_report import _calc_indicators
    df = _make_ohlcv(60)
    result = _calc_indicators(df)
    assert isinstance(result, dict)
    assert "rsi" in result
    assert "macd_hist" in result
    assert "volume_ratio" in result


def test_calc_indicators_rsi_range():
    from screener.portfolio_report import _calc_indicators
    df = _make_ohlcv(60)
    result = _calc_indicators(df)
    if result["rsi"] is not None:
        assert 0 <= result["rsi"] <= 100, "RSI는 0~100 범위여야 합니다"


def test_calc_indicators_insufficient_data():
    from screener.portfolio_report import _calc_indicators
    df = _make_ohlcv(10)  # 30개 미만
    result = _calc_indicators(df)
    assert result["rsi"] is None


def test_resample_4h():
    from screener.portfolio_report import _resample_4h
    idx = pd.date_range("2025-01-01", periods=200, freq="h")
    df_1h = pd.DataFrame({
        "Open": np.ones(200),
        "High": np.ones(200) + 0.5,
        "Low": np.ones(200) - 0.5,
        "Close": np.ones(200),
        "Volume": np.ones(200) * 1000,
    }, index=idx)
    df_4h = _resample_4h(df_1h)
    assert not df_4h.empty
    assert len(df_4h) < len(df_1h)


def test_build_html_report_contains_ticker():
    from screener.portfolio_report import build_html_report
    dummy_results = {
        "NBM.V": {
            "1H": {"rsi": 55.0, "macd": 0.01, "macd_signal": 0.008, "macd_hist": 0.002, "volume_ratio": 1.3},
            "4H": {"rsi": 60.0, "macd": 0.02, "macd_signal": 0.015, "macd_hist": 0.005, "volume_ratio": 1.8},
            "Daily": {"rsi": 45.0, "macd": -0.01, "macd_signal": -0.005, "macd_hist": -0.005, "volume_ratio": 0.9},
            "Weekly": {"rsi": None, "macd": None, "macd_signal": None, "macd_hist": None, "volume_ratio": None},
            "Monthly": {"rsi": 50.0, "macd": 0.005, "macd_signal": 0.003, "macd_hist": 0.002, "volume_ratio": 1.0},
        }
    }
    html = build_html_report(dummy_results)
    assert "NBM.V" in html
    assert "RSI" in html
    assert "MACD" in html
    assert "TradingView" in html


def test_rsi_cell_colors():
    from screener.portfolio_report import _rsi_cell
    assert "c0392b" in _rsi_cell(75.0)   # 과매수 → 빨강
    assert "1e8449" in _rsi_cell(25.0)   # 과매도 → 초록
    assert "—" in _rsi_cell(None)        # 값 없음 → 회색 대시


def test_vol_cell():
    from screener.portfolio_report import _vol_cell
    assert "🔥" in _vol_cell(2.5)     # 급증
    assert "—" in _vol_cell(None)


class _FakeWs:
    """gspread Worksheet 흉내 — 머리글 붙이기만 기록한다."""

    def __init__(self, cols: int = 30) -> None:
        self.col_count = cols
        self.title = "내계좌"
        self.updates: list[tuple[list, str]] = []

    def add_cols(self, n: int) -> None:
        self.col_count += n

    def update(self, values, rng, value_input_option=None) -> None:
        self.updates.append((values, rng))


def test_ensure_headers_appends_only_missing_at_end():
    """이미 있는 열(웹이 먼저 붙인 손절가·매수이유 포함)은 옮기지 않고, 빠진 것만 끝에 붙인다."""
    from screener.portfolio_report import MY_ACCOUNT_HEADERS, _col_letter, _ensure_headers
    base = [h for h in MY_ACCOUNT_HEADERS if h not in ("ATR%", "베타(1년)", "평균상관", "실적일", "공시")]
    ws = _FakeWs(cols=len(base))
    out = _ensure_headers(ws, base + ["", ""], MY_ACCOUNT_HEADERS)
    assert out[: len(base)] == base
    assert out[len(base):] == ["ATR%", "베타(1년)", "평균상관", "실적일", "공시"]
    assert ws.col_count >= len(out)
    (values, rng), = ws.updates
    assert values == [["ATR%", "베타(1년)", "평균상관", "실적일", "공시"]]
    assert rng == f"{_col_letter(len(base) + 1)}1:{_col_letter(len(base) + 5)}1"  # 기존 열 바로 다음부터


def test_ensure_headers_noop_when_complete():
    from screener.portfolio_report import MY_ACCOUNT_HEADERS, _ensure_headers
    ws = _FakeWs()
    assert _ensure_headers(ws, list(MY_ACCOUNT_HEADERS), MY_ACCOUNT_HEADERS) == list(MY_ACCOUNT_HEADERS)
    assert ws.updates == []


def test_analysis_values_keys_match_headers():
    from screener.portfolio_report import ANALYSIS_HEADERS, RISK_HEADERS, _analysis_values
    vals = _analysis_values({"_price": 12.5, "_atr_pct": 0.031, "_beta": 1.234, "_avg_corr": 0.41,
                             "_earnings": "2026-10-28"}, "now")
    assert set(vals) == set(ANALYSIS_HEADERS + RISK_HEADERS)
    assert vals["ATR%"] == "3.10%"
    assert vals["베타(1년)"] == "1.23"
    assert vals["실적일"] == "'2026-10-28"  # 글자로 쓴다


def test_atr_pct_and_risk_stats():
    from screener.portfolio_report import _atr_pct, add_risk_stats
    idx = pd.bdate_range("2025-01-01", periods=300)
    close = np.linspace(10, 15, 300)
    df = pd.DataFrame({"High": close + 0.3, "Low": close - 0.3, "Close": close}, index=idx)
    atr = _atr_pct(df)
    assert atr is not None and 0 < atr < 0.2
    rng = np.random.default_rng(1)
    spy = pd.Series(100 * np.cumprod(1 + rng.normal(0, 0.01, 300)), index=idx)
    a = spy * (1 + rng.normal(0, 0.001, 300))   # SPY 와 거의 같음 → 베타 ≈ 1
    b = pd.Series(50 * np.cumprod(1 + rng.normal(0, 0.01, 300)), index=idx)
    res = {"A": {"_daily_close": a}, "B": {"_daily_close": b}, "C": {}}
    add_risk_stats(res, spy)
    assert abs(res["A"]["_beta"] - 1.0) < 0.1
    assert res["C"]["_beta"] is None and res["C"]["_avg_corr"] is None
    assert res["A"]["_avg_corr"] is not None and abs(res["A"]["_avg_corr"]) < 0.5


def test_build_alerts_stop_near_earnings_and_missing_stop():
    from datetime import date
    from screener.portfolio_report import build_alerts
    records = [
        {"티커": "AAA", "손절가": "10"},          # 아래
        {"티커": "BBB", "손절가": "$100.00"},     # 2% 위 → 근접
        {"티커": "CCC", "손절가": "50"},          # 멀다 + 실적 3일 후
        {"티커": "DDD", "손절가": ""},            # 손절가 없음
    ]
    results = {"AAA": {"_price": 9.5}, "BBB": {"_price": 102.0},
               "CCC": {"_price": 80.0, "_earnings": "2026-10-19"}, "DDD": {"_price": 5.0, "_earnings": "2026-12-01"}}
    alerts, no_stop = build_alerts(records, results, today=date(2026, 10, 16))
    kinds = {(a["kind"], a["ticker"]) for a in alerts}
    assert kinds == {("stop", "AAA"), ("near", "BBB"), ("earn", "CCC")}
    assert no_stop == ["DDD"]


def test_build_alerts_target_hit_once_per_ticker_and_target():
    """목표가(웹 내계좌, 2026-10-20) 이상이면 🎯 알림 — 같은 종목·같은 목표가 두 줄이어도 한 번, 못 미치면 없음."""
    from datetime import date
    from screener.portfolio_report import _ALERT_ICON, build_alerts
    records = [
        {"티커": "AAA", "손절가": "1", "매수가": "100", "목표가": "120"},
        {"티커": "AAA", "손절가": "1", "매수가": "100", "목표가": "120"},
        {"티커": "BBB", "손절가": "1", "목표가": "$50.00"},     # 아직 못 미침
        {"티커": "CCC", "손절가": "1", "목표가": ""},           # 목표가 없음
    ]
    results = {"AAA": {"_price": 121.0}, "BBB": {"_price": 49.0}, "CCC": {"_price": 10.0}}
    alerts, _ = build_alerts(records, results, today=date(2026, 10, 20))
    hits = [a for a in alerts if a["kind"] == "target"]
    assert len(hits) == 1 and hits[0]["ticker"] == "AAA"
    assert "$120.00" in hits[0]["text"] and "+21.0%" in hits[0]["text"]
    assert _ALERT_ICON["target"] == "🎯"


def test_build_html_report_shows_alerts():
    from screener.portfolio_report import build_html_report
    html = build_html_report({}, [{"kind": "stop", "ticker": "AAA", "text": "AAA 손절가 아래"}], ["DDD"])
    assert "알림 1건" in html and "AAA 손절가 아래" in html and "DDD" in html


def test_build_alerts_new_sec_filing_only():
    """3일 안의 🔴·🟠 공시만 알림 — 오래된 것·노랑은 종목 줄에만."""
    from datetime import date
    from screener.portfolio_report import build_alerts
    from screener.sec_filings import Flag
    new = Flag("offering", "자금 조달", "orange", "2026-10-15", "424B5", 1, "https://sec/x/")
    old = Flag("delisting", "상장폐지 경고", "red", "2026-09-01", "8-K", 1, "https://sec/y/")
    yellow = Flag("officer", "임원 변동", "yellow", "2026-10-16", "8-K", 1, "https://sec/z/")
    records = [{"티커": "AAA", "손절가": "1"}, {"티커": "AAA", "손절가": "1"}]  # 같은 종목 두 줄이어도 한 번
    res = {"AAA": {"_price": 5.0, "_sec": [new, old, yellow]}}
    alerts, _ = build_alerts(records, res, today=date(2026, 10, 16))
    sec = [a for a in alerts if a["kind"] == "sec"]
    assert len(sec) == 1 and "자금 조달" in sec[0]["text"] and "https://sec/x/" in sec[0]["text"]


def test_sync_trade_status_marks_rows_and_clears_closed_analysis(monkeypatch):
    """한 줄 = 거래 하나: 매도일 있으면 '매도 완료' + 남은 분석 값 지움, 없으면 '보유 중'."""
    import screener.portfolio_report as pr

    header = pr.MY_ACCOUNT_HEADERS
    writes = []

    class WS:
        title = "내계좌"
        col_count = len(header)

        def row_values(self, n):
            return list(header)

        def batch_update(self, data, value_input_option=None):
            writes.extend(data)

    monkeypatch.setattr(pr, "_open_sheet", lambda: object())
    monkeypatch.setattr(pr, "_get_or_create_worksheet", lambda sheet: WS())
    recs = [
        {"티커": "AAPL", "매도일": "", "상태": "", "_row": "2", "_closed": ""},
        {"티커": "MSFT", "매도일": "2026-10-15", "상태": "보유 중", "현재가": "420", "ATR%": "2%", "_row": "3", "_closed": "1"},
        {"티커": "NVDA", "매도일": "2026-10-01", "상태": "매도 완료", "_row": "4", "_closed": "1"},  # 이미 맞음
    ]
    assert pr.sync_trade_status(recs) == len(writes) == 4
    cell = {w["range"]: w["values"][0][0] for w in writes}
    col = lambda h: pr._col_letter(header.index(h) + 1)  # noqa: E731
    assert cell[f"{col('상태')}2"] == "보유 중" and cell[f"{col('상태')}3"] == "매도 완료"
    assert cell[f"{col('현재가')}3"] == "" and cell[f"{col('ATR%')}3"] == ""
    assert not any(k.endswith("4") for k in cell)
    assert pr.is_closed({"매도일": " 2026-10-15 "}) and not pr.is_closed({"매도일": ""})


def test_fetch_my_tickers_skips_closed_rows(monkeypatch):
    """매도 완료 줄은 분석 대상(tickers·row_map)에서 빠지고, records 에는 _closed 표시로 남는다."""
    import screener.portfolio_report as pr

    header = list(pr.MY_ACCOUNT_HEADERS)
    i = {h: n for n, h in enumerate(header)}

    def row(**kv):
        r = [""] * len(header)
        for h, v in kv.items():
            r[i[h]] = v
        return r

    values = [
        header,
        row(티커="XOM", 수량="15"),
        row(티커="XOM", 수량="5", 매도일="2026-10-15", 매도가="106"),  # 일부 매도한 줄
        row(티커="MSFT", 수량="3", 매도일="2026-09-01", 매도가="400"),
        row(티커="AAPL", 수량="10"),
    ]

    class WS:
        def get_all_values(self):
            return values

        def row_values(self, n):
            return values[0]

    monkeypatch.setattr(pr, "_open_sheet", lambda: object())
    monkeypatch.setattr(pr, "_get_or_create_worksheet", lambda sheet: WS())
    tickers, row_map, records = pr.fetch_my_tickers()
    assert tickers == ["XOM", "AAPL"] and row_map == {"XOM": 2, "AAPL": 5}
    assert [r["_closed"] for r in records] == ["", "1", "1", ""]


def test_sample_rows_are_excluded_but_kept_in_records(monkeypatch):
    """메모가 '샘플'로 시작하면 예시 줄: 분석 대상에서 빠지고, 상태는 '샘플', 남은 분석 값은 지운다."""
    import screener.portfolio_report as pr

    header = list(pr.MY_ACCOUNT_HEADERS)
    i = {h: n for n, h in enumerate(header)}

    def row(**kv):
        r = [""] * len(header)
        for h, v in kv.items():
            r[i[h]] = v
        return r

    values = [
        header,
        row(티커="AAA", 매수가="1", 수량="100", 메모=pr.MY_ACCOUNT_SAMPLE_ROWS[0][7], 상태="보유 중", 현재가="0.5"),
        row(티커="BBB", 수량="3", 메모=" 샘플 줄 "),
        row(티커="CCC", 수량="10", 메모="차트에서 매수 · 샘플처럼 보이는 말이 뒤에 있어도 보유"),
    ]
    writes = []

    class WS:
        title = "내계좌"
        col_count = len(header)

        def get_all_values(self):
            return values

        def row_values(self, n):
            return values[0]

        def batch_update(self, data, value_input_option=None):
            writes.extend(data)

    monkeypatch.setattr(pr, "_open_sheet", lambda: object())
    monkeypatch.setattr(pr, "_get_or_create_worksheet", lambda sheet: WS())
    tickers, row_map, records = pr.fetch_my_tickers()
    assert tickers == ["CCC"] and row_map == {"CCC": 4}
    assert [r["_sample"] for r in records] == ["1", "1", ""]
    assert pr.is_sample({"메모": "샘플"}) and not pr.is_sample({"메모": ""}) and not pr.is_sample({})

    pr.sync_trade_status(records)
    cell = {w["range"]: w["values"][0][0] for w in writes}
    col = lambda h: pr._col_letter(header.index(h) + 1)  # noqa: E731
    assert cell[f"{col('상태')}2"] == "샘플" and cell[f"{col('상태')}3"] == "샘플"
    assert cell[f"{col('상태')}4"] == "보유 중"
    assert cell[f"{col('현재가')}2"] == ""                  # 더는 갱신 안 하니 옛 값 지움
    assert not any(k == f"{col('현재가')}4" for k in cell)


# ── 캐나다 접미사 · 분할 (2026-11-18) ─────────────────────────────────────────

def test_market_ticker_suffix_by_exchange():
    from screener.portfolio_report import market_ticker
    assert market_ticker("t", "TSX") == "T.TO" and market_ticker("NVA", "tsxv") == "NVA.V"
    assert market_ticker("RY.TO", "TSX") == "RY.TO" and market_ticker("AAPL", "NASDAQ") == "AAPL"


def test_build_alerts_split_basis_no_fake_stop():
    from datetime import date
    from screener.portfolio_report import build_alerts
    recs = [{"티커": "EMBJ", "매수가": "80", "수량": "10", "매수일": "2026. 11. 2", "손절가": "72"}]
    res = {"EMBJ": {"_price": 19.6}}
    plain, _ = build_alerts(recs, res, today=date(2026, 11, 18))
    assert [a["kind"] for a in plain] == ["stop"]                    # 분할을 모르면 가짜 '손절가 아래'
    fixed, _ = build_alerts(recs, res, today=date(2026, 11, 18), splits={"EMBJ": [("2026-11-16", 4.0)]})
    assert [a["kind"] for a in fixed] == ["split"] and "$78.40" in fixed[0]["text"]


# ── 고정 종목(NBM.V) 맨 위 표시 ─────────────────────────────────────────────

def test_order_report_tickers_pins_nbm_first_without_duplicates():
    from screener.portfolio_report import order_report_tickers
    assert order_report_tickers(["HUBS", "CELH"]) == ["NBM.V", "HUBS", "CELH"]
    assert order_report_tickers(["HUBS", "NBM.V", "CELH"]) == ["NBM.V", "HUBS", "CELH"]
    assert order_report_tickers([]) == ["NBM.V"]


def test_build_html_report_pins_nbm_at_top_with_cad_price_and_badge():
    from screener.portfolio_report import build_html_report
    dummy_tf = {tf: {"rsi": 50.0, "macd_hist": 0.01, "volume_ratio": 1.0} for tf in ("1H", "4H", "Daily", "Weekly", "Monthly")}
    results = {
        "HUBS": {**dummy_tf, "_price": 190.59},
        "NBM.V": {**dummy_tf, "_price": 0.145, "_pinned_only": True},
    }
    html = build_html_report(results)
    assert html.index("NBM.V") < html.index("HUBS")
    assert "(네오배터리)" in html and "관심 고정" in html and "C$0.1450" in html

    held_results = {
        "HUBS": {**dummy_tf, "_price": 190.59},
        "NBM.V": {**dummy_tf, "_price": 0.145},
    }
    held_html = build_html_report(held_results)
    assert held_html.index("NBM.V") < held_html.index("HUBS")
    assert "(네오배터리)" in held_html and "관심 고정" not in held_html


def test_run_portfolio_report_includes_unheld_nbm_at_top_without_writing_sheet(monkeypatch):
    """비보유 NBM.V 는 이메일 맨 위에 포함하되 시트 업데이트·보유 평균상관·손절가 경고에는 섞지 않는다."""
    import paper_trading.portfolio as pt_portfolio
    import screener.portfolio_report as pr

    idx = pd.bdate_range("2025-01-01", periods=200)
    rng = np.random.default_rng(11)
    spy_df = pd.DataFrame({"Close": 500.0 * np.cumprod(1 + rng.normal(0, 0.01, len(idx)))}, index=idx)

    monkeypatch.setattr(pt_portfolio, "fetch_splits", lambda tickers: {})
    monkeypatch.setattr(pr, "MY_ACCOUNT_REPORT_ENABLED", True)
    monkeypatch.setattr(pr, "fetch_my_tickers", lambda: (
        ["HUBS", "CELH"],
        {"HUBS": 2, "CELH": 3},
        [
            {"티커": "HUBS", "손절가": "150", "_row": "2", "_closed": "", "_sample": ""},
            {"티커": "CELH", "손절가": "25", "_row": "3", "_closed": "", "_sample": ""},
        ],
    ))
    monkeypatch.setattr(pr, "sync_trade_status", lambda recs: 0)

    def fake_analyze(t):
        s = pd.Series(100.0 * np.cumprod(1 + rng.normal(0, 0.015, len(idx))), index=idx)
        return {
            **{tf: {"rsi": 45.0, "macd_hist": 0.01, "volume_ratio": 1.0} for tf in pr.TIMEFRAMES},
            "_price": 0.14 if t == "NBM.V" else 100.0,
            "_atr_pct": 0.03,
            "_daily_close": s,
            "_close_3y": s,
            "_earnings": None,
        }

    monkeypatch.setattr(pr, "analyze_ticker", fake_analyze)
    monkeypatch.setattr(pr, "_fetch_ohlcv", lambda t, interval, period: spy_df)
    monkeypatch.setattr(pr, "fetch_flags", lambda tickers, earnings=None: {})
    monkeypatch.setattr(pr, "yf_accepts", lambda t: [])
    monkeypatch.setattr(pr, "_open_sheet", lambda: None)
    monkeypatch.setattr(pr, "update_watchlist", lambda sheet: [])
    monkeypatch.setattr(pr, "squeeze_alerts", lambda tickers: [])

    sheet_written = {}
    monkeypatch.setattr(pr, "update_sheet_with_indicators",
                        lambda res, rmap: sheet_written.update(rmap=dict(rmap), res=res))
    emailed = {}

    def fake_send(html_body, tickers, n_alerts=0):
        emailed.update(html=html_body, tickers=list(tickers), n_alerts=n_alerts)
        return True

    monkeypatch.setattr(pr, "send_portfolio_email", fake_send)
    assert pr.run_portfolio_report() is True
    assert emailed["tickers"] == ["NBM.V", "HUBS", "CELH"]
    card = emailed["html"][emailed["html"].index('<div class="card">'):]
    assert card.index("NBM.V") < card.index("HUBS")
    assert "손절가가 비어 있는 종목" not in emailed["html"]
    assert set(sheet_written["rmap"]) == {"HUBS", "CELH"}
    assert sheet_written["res"]["NBM.V"]["_avg_corr"] is None
    assert sheet_written["res"]["HUBS"]["_avg_corr"] is not None
