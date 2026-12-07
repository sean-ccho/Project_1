"""계절성 (2026-12-03, 표시 전용) — 종목마다 월 수익률 전체 기간 → 웹 종목 상세 '계절성' 카드 · 전체분석 목록 '이번 달 계절성' 정렬.

야후 Seasonality 처럼 '어느 달에 올랐고 어느 달에 내렸나'. 점수 · 필터 · PT 와 무관하다 — 2026-12-03 빠른 검증(S&P 500 현재 구성종목,
과거 10년 같은 달 평균 상위 10% − 하위 10% 의 그해 그 달 차이)에서 2011–2018 월 +0.63%p (t 2.75) → 2019–2026 월 +0.06%p (t 0.14)로
최근엔 효과가 없었다. 웹 카드가 '우연 범위'를 같이 보여 주는 이유.

월 수익률 = 월말 수정종가(배당 · 분할 반영)끼리. 두 군데서 모은다:
- 최근 5년: 전체분석이 밤마다 받는 5년 일봉 종가(analyze_market 의 close — fetch_ohlcv auto_adjust)로 매일 다시 계산 → 추가 요청 없음
- 그 전: 야후 월봉(1mo) 수정종가를 한 번 받아 캐시 (snapshot/season.json.gz — stock_detail 처럼 밤마다 시간 한도 안에서 조금씩).
  완성된 달은 바뀌지 않아서 다시 받지 않는다. 5년 일봉 첫날보다 늦게 상장한 종목은 일봉이 전부라 받을 것이 없다.
- 일봉이 없는 종목(번외 · 비교 기준 XIC.TO)은 밤마다 월봉을 통째로 (몇 종목뿐).
이번 달은 완성된 달이 아니라 따로 둔다 (mtd — 지난달 마지막 종가 대비 기준일 종가).

출력:
- 종목 파일 season {st, r, mtd, b, asof} — r = st 부터 지난달까지 월 수익률 (bp 정수 = 0.01%, 빈 달 null), b = 비교 기준 기호
- 목록 칸 season {cur, next} — 이번 달 · 다음 달, 최근 10년(올해를 뺀 완성된 해) 같은 달: n · avg · w(오른 해) · ex(기준 대비 평균) ·
  ew(기준보다 더 오른 해). 그 달이 LIST_MIN_N 번 미만이면 null
- market.json season_bench {기호: {st, r, mtd}} — 웹이 '기준 대비'를 계산할 SPY · XIC.TO
"""

from __future__ import annotations

import gzip
import json
import math
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

import pandas as pd

CACHE_NAME = "season.json.gz"
BENCH_US = "SPY"
BENCH_CA = "XIC.TO"           # iShares S&P/TSX Capped Composite (2001~, 배당 포함 수정종가) — 캐나다 상장 종목의 기준
CA_SUFFIXES = (".TO", ".V", ".CN", ".NE")
LIST_YEARS = 10               # 목록 칸 · 웹 카드 기본 기간 (올해를 뺀 완성된 해)
LIST_MIN_N = 8                # 목록 칸 — 그 달이 이만큼 안 되면 null (5번 중 5번 같은 작은 표본이 정렬 맨 위로 오지 않게)
MIN_MONTHS = 12               # 종목 파일 season — 완성된 달이 이만큼은 있어야 (갓 상장한 종목은 카드가 안 보인다)
BUDGET_SEC = 1200             # 월봉을 받는 초 — 첫 밤들만 쓰고 (약 5천 종목 · 50개씩), 다 받은 뒤엔 새 종목만
BATCH = 50
BATCH_DELAY = 2.0
MAX_FAIL_STREAK = 3           # 배치가 연속으로 통째 실패하면 (막힘) 그날은 그만
MAX_TRIES = 3                 # 못 받은 종목은 다음 밤 다시 — 연속 이 횟수까지, 그 뒤는 RETRY_AFTER_DAYS 쉬었다가
RETRY_AFTER_DAYS = 30
NEW_LISTING_DAYS = 31         # 5년 일봉 첫날보다 이만큼 늦게 시작하면 그 전 기록이 없는 종목 (받을 것 없음)
R_MIN, R_MAX = -0.9999, 20.0  # 이 밖의 월 수익률은 자료 오류로 본다 (빈 칸)

Months = dict[int, float]     # ym (= 연 × 12 + 월 − 1) → 월 수익률 (소수)
Fetch = Callable[[list[str], date], dict[str, tuple[Months, float | None]]]


def bench_of(ticker: str) -> str:
    """비교 기준 — 캐나다 상장은 XIC.TO, 나머지는 SPY."""
    return BENCH_CA if ticker.upper().endswith(CA_SUFFIXES) else BENCH_US


def _ym(p: pd.Period | pd.Timestamp) -> int:
    return int(p.year) * 12 + int(p.month) - 1


def _st(ym: int) -> str:
    return f"{ym // 12:04d}-{ym % 12 + 1:02d}"


def _bp(v: float | None) -> int | None:
    """월 수익률 → bp 정수 (0.01%). 없거나 R_MIN~R_MAX 밖이면 None."""
    if v is None:
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(x) or x < R_MIN or x > R_MAX:
        return None
    return int(round(x * 10000))


def encode(months: Mapping[int, float]) -> tuple[str, list[int | None]] | None:
    """{ym: 수익률} → ('YYYY-MM' 첫 달, 첫 달부터 마지막 달까지 bp — 빈 달 None). 값이 하나도 없으면 None."""
    keys = [k for k, v in months.items() if _bp(v) is not None]
    if not keys:
        return None
    lo, hi = min(keys), max(keys)
    return _st(lo), [_bp(months.get(k)) for k in range(lo, hi + 1)]


def decode(st: str | None, r: Iterable[int | None] | None) -> Months:
    """encode 반대 — 빈 달은 빠진다. 모양이 틀리면 빈 dict."""
    if not st or r is None:
        return {}
    try:
        base = int(st[:4]) * 12 + int(st[5:7]) - 1
    except (TypeError, ValueError):
        return {}
    return {base + i: v / 10000 for i, v in enumerate(r) if isinstance(v, (int, float))}


def monthly_from_daily(close: pd.Series, bar_date: str | None) -> tuple[Months, float | None]:
    """일봉 수정종가 → ({ym: 완성된 달 수익률}, 이번 달 지금까지).

    월말 종가 = 그 달 마지막 종가. 수익률은 그 달과 바로 앞 달의 월말 종가가 다 있을 때만 (거래가 빈 달 뒤는 빈 칸).
    bar_date 의 달은 진행 중이라 mtd 로 (bar_date 가 없으면 — 장중 — 마지막 날짜의 달). bar_date 뒤 날짜는 버린다.
    """
    s = pd.to_numeric(close, errors="coerce").dropna()
    s = s[s > 0]
    if bar_date:
        s = s[pd.to_datetime(s.index).tz_localize(None) <= pd.Timestamp(bar_date)]
    if len(s) < 2:
        return {}, None
    idx = pd.to_datetime(s.index).tz_localize(None).to_period("M")
    me = s.groupby(idx).last()
    cur = pd.Timestamp(bar_date).to_period("M") if bar_date else idx[-1]
    out: Months = {}
    periods = list(me.index)
    for p0, p1 in zip(periods, periods[1:]):
        if p1 == p0 + 1 and p1 < cur:
            out[_ym(p1)] = float(me[p1] / me[p0] - 1)
    mtd = float(me[cur] / me[cur - 1] - 1) if cur in me.index and (cur - 1) in me.index else None
    return out, mtd


def existed_before(close: pd.Series, frame_start: pd.Timestamp) -> bool:
    """5년 일봉 첫날 무렵에 이미 거래되던 종목인가 (→ 그 전 기록을 월봉으로 받아야 한다)."""
    s = pd.to_numeric(close, errors="coerce").dropna()
    if s.empty:
        return False
    first = pd.Timestamp(pd.to_datetime(s.index[0])).tz_localize(None)
    return first <= pd.Timestamp(frame_start).tz_localize(None) + pd.Timedelta(days=NEW_LISTING_DAYS)


def fetch_monthly(tickers: list[str], today: date) -> dict[str, tuple[Months, float | None]]:
    """야후 월봉 수정종가 → {티커: ({ym: 완성된 달 수익률}, 이번 달 지금까지)}. 오늘이 든 달은 완성된 달이 아니라 mtd 로.
    못 받은 티커는 결과에 없다 (상장 폐지 · 막힘)."""
    import yfinance as yf  # noqa: PLC0415

    raw = yf.download(tickers, start="1970-01-01", interval="1mo", auto_adjust=False, actions=False, threads=True,
                      progress=False, group_by="column")
    if raw is None or raw.empty or "Adj Close" not in raw.columns.get_level_values(0):
        return {}
    adj = raw["Adj Close"]
    if isinstance(adj, pd.Series):
        adj = adj.to_frame(tickers[0])
    cur = pd.Period(today, "M")
    out: dict[str, tuple[Months, float | None]] = {}
    for t in adj.columns:
        s = pd.to_numeric(adj[t], errors="coerce").dropna()
        s = s[s > 0]
        if len(s) < 2:
            continue
        s.index = pd.to_datetime(s.index).tz_localize(None).to_period("M")
        s = s[~s.index.duplicated(keep="last")].sort_index()
        months: Months = {}
        periods = list(s.index)
        for p0, p1 in zip(periods, periods[1:]):
            if p1 == p0 + 1 and p1 < cur:
                months[_ym(p1)] = float(s[p1] / s[p0] - 1)
        mtd = float(s[cur] / s[cur - 1] - 1) if cur in s.index and (cur - 1) in s.index else None
        if months:
            out[str(t)] = (months, mtd)
    return out


# ── 캐시 (월봉으로 받은 그 전 기록)

def load_cache(path: Path | None) -> dict[str, dict[str, Any]]:
    """전날 캐시 (없거나 못 읽으면 빈 dict)."""
    if not path or not path.exists():
        return {}
    try:
        data = json.loads(gzip.decompress(path.read_bytes()).decode("utf-8"))
        return {str(k): v for k, v in data.get("items", {}).items() if isinstance(v, dict)}
    except (OSError, ValueError) as exc:
        print(f"[계절성] 캐시 읽기 실패 (처음부터): {exc}")
        return {}


def save_cache(path: Path, cache: Mapping[str, Mapping[str, Any]], keep: set[str] | None = None) -> int:
    """캐시 저장 — keep 이 있으면 그 종목만. 바이트 수."""
    items = {t: v for t, v in cache.items() if keep is None or t in keep}
    body = json.dumps({"schema": 1, "items": items}, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    packed = gzip.compress(body.encode("utf-8"), compresslevel=9, mtime=0)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(packed)
    return len(packed)


def refresh_order(need: Iterable[str], cache: Mapping[str, Mapping[str, Any]], today: date) -> list[str]:
    """받을 종목 — 캐시에 없는 것 먼저, 그다음 지난번에 못 받은 것 (연속 MAX_TRIES 번까지 · 그 뒤는 RETRY_AFTER_DAYS 지나서,
    오늘 이미 시도한 것은 빼고 · 오래 전에 시도한 순). 이미 받은 종목은 빠진다."""
    first: list[str] = []
    retry: list[tuple[str, str]] = []
    iso = today.isoformat()
    for t in dict.fromkeys(need):
        ent = cache.get(t)
        if not ent:
            first.append(t)
            continue
        if ent.get("r") is not None:
            continue
        tried = str(ent.get("at", ""))
        if tried >= iso:
            continue
        if int(ent.get("tries", 0)) < MAX_TRIES or tried <= (today - timedelta(days=RETRY_AFTER_DAYS)).isoformat():
            retry.append((tried, t))
    return first + [t for _, t in sorted(retry)]


def refresh(need: Iterable[str], cache: dict[str, dict[str, Any]], today: date, *, budget_sec: float,
            fetch: Fetch = fetch_monthly, batch: int = BATCH, delay: float = BATCH_DELAY,
            log: Callable[[str], None] = print) -> dict[str, int]:
    """시간 한도 안에서 cache 를 고쳐 쓴다 → {"want", "ok", "fail", "left"}. 받은 종목 = {st, r, at}, 못 받은 종목 = {at, tries}."""
    order = refresh_order(need, cache, today)
    start = time.monotonic()
    ok = fail = streak = done = 0
    iso = today.isoformat()
    for i in range(0, len(order), batch):
        if time.monotonic() - start > budget_sec or streak >= MAX_FAIL_STREAK:
            break
        part = order[i:i + batch]
        try:
            got = fetch(part, today)
        except Exception as exc:  # noqa: BLE001 — 표시용, 다음 밤에 다시
            log(f"[계절성] 월봉 배치 실패: {exc}")
            got = {}
        done += len(part)
        streak = 0 if got else streak + 1
        for t in part:
            enc = encode(got[t][0]) if t in got else None
            if enc:
                cache[t] = {"st": enc[0], "r": enc[1], "at": iso}
                ok += 1
            else:
                old = cache.get(t) or {}
                cache[t] = {"at": iso, "tries": int(old.get("tries", 0)) + 1}
                fail += 1
        if delay and i + batch < len(order):
            time.sleep(delay)
    stats = {"want": len(order), "ok": ok, "fail": fail, "left": len(order) - done}
    if streak >= MAX_FAIL_STREAK:
        log(f"[계절성] 배치 {streak}번 연속 실패 — 막힌 것 같아 그만 받음 (다음 밤에 이어서)")
    log(f"[계절성] 월봉 받을 {stats['want']} · 받음 {ok} · 실패 {fail} · 다음 밤으로 {stats['left']} "
        f"({(time.monotonic() - start) / 60:.1f}분)")
    return stats


# ── 모으기

def collect(close: pd.DataFrame | None, tickers: Iterable[str], bar_date: str | None, cache: dict[str, dict[str, Any]],
            today: date, *, monthly_only: Iterable[str] = (), budget_sec: float = BUDGET_SEC, fetch: Fetch = fetch_monthly,
            log: Callable[[str], None] = print) -> dict[str, tuple[Months, float | None]]:
    """종목마다 ({ym: 완성된 달 수익률}, 이번 달 지금까지).

    close = 5년 일봉 수정종가 (열 = 티커). 일봉 첫날 무렵에 이미 거래되던 종목은 그 전 기록을 캐시에서 (없으면 받는다 — 시간 한도).
    monthly_only = 일봉이 없는 종목 (번외 · 비교 기준) — 밤마다 월봉 전체를 받는다 (못 받으면 캐시의 지난 기록만, mtd 없음).
    """
    out: dict[str, tuple[Months, float | None]] = {}
    need: list[str] = []
    if close is not None and not close.empty:
        frame_start = pd.Timestamp(pd.to_datetime(close.index.min())).tz_localize(None)
        for t in dict.fromkeys(tickers):
            if t not in close.columns:
                continue
            months, mtd = monthly_from_daily(close[t], bar_date)
            if not months and mtd is None:
                continue
            out[t] = (months, mtd)
            if existed_before(close[t], frame_start):
                need.append(t)
    refresh(need, cache, today, budget_sec=budget_sec, fetch=fetch, log=log)
    for t in need:
        ent = cache.get(t) or {}
        hist = decode(ent.get("st"), ent.get("r"))
        if hist:
            months, mtd = out[t]
            out[t] = ({**hist, **months}, mtd)   # 겹치는 달은 일봉 값 (같은 값 — 최근 쪽이 기준)
    extra = [t for t in dict.fromkeys(monthly_only) if t not in out]
    if extra:
        try:
            got = fetch(extra, today)
        except Exception as exc:  # noqa: BLE001
            log(f"[계절성] 월봉({', '.join(extra)}) 실패: {exc}")
            got = {}
        for t in extra:
            if t in got:
                enc = encode(got[t][0])
                if enc:
                    cache[t] = {"st": enc[0], "r": enc[1], "at": today.isoformat()}
                out[t] = got[t]
            else:
                ent = cache.get(t) or {}
                hist = decode(ent.get("st"), ent.get("r"))
                if hist:
                    out[t] = (hist, None)
    return out


# ── 웹 모양

def month_stats(months: Mapping[int, float], bench: Mapping[int, float] | None, month: int,
                years: Iterable[int]) -> dict[str, Any] | None:
    """그 달(1~12)을 years 해들에서 — n · avg · w(오른 해) · ex(기준 대비 평균) · ew(기준보다 더 오른 해). n < LIST_MIN_N 이면 None.
    ex · ew 는 기준 값이 있는 해만으로 (LIST_MIN_N 미만이면 None)."""
    xs: list[float] = []
    exs: list[float] = []
    for y in years:
        k = y * 12 + month - 1
        if k not in months:
            continue
        xs.append(months[k])
        if bench is not None and k in bench:
            exs.append(months[k] - bench[k])
    if len(xs) < LIST_MIN_N:
        return None
    ok_ex = len(exs) >= LIST_MIN_N
    return {"m": month, "n": len(xs), "avg": round(sum(xs) / len(xs), 4), "w": sum(1 for x in xs if x > 0),
            "ex": round(sum(exs) / len(exs), 4) if ok_ex else None,
            "ew": sum(1 for x in exs if x > 0) if ok_ex else None}


def list_fields(months: Mapping[int, float], bench: Mapping[int, float] | None, bar_date: str | None) -> dict[str, Any] | None:
    """목록 칸 season — 이번 달(기준일의 달) · 다음 달을 최근 LIST_YEARS 해(올해를 뺀 완성된 해)에서. 둘 다 없으면 None."""
    if not bar_date:
        return None
    d = date.fromisoformat(bar_date[:10])
    years = range(d.year - LIST_YEARS, d.year)
    cur = month_stats(months, bench, d.month, years)
    nxt = month_stats(months, bench, d.month % 12 + 1, years)
    return {"cur": cur, "next": nxt} if cur or nxt else None


def stock_block(months: Mapping[int, float], mtd: float | None, bench: str, bar_date: str | None) -> dict[str, Any] | None:
    """종목 파일 season. 완성된 달이 MIN_MONTHS 개 안 되면 None."""
    enc = encode(months)
    if not enc or sum(1 for v in enc[1] if v is not None) < MIN_MONTHS:
        return None
    return {"st": enc[0], "r": enc[1], "mtd": _bp(mtd), "b": bench, "asof": bar_date}


def bench_block(series: tuple[Months, float | None] | None) -> dict[str, Any] | None:
    """market.json season_bench 한 기호."""
    if not series:
        return None
    enc = encode(series[0])
    return {"st": enc[0], "r": enc[1], "mtd": _bp(series[1])} if enc else None


def build(series: Mapping[str, tuple[Months, float | None]], tickers: Iterable[str],
          bar_date: str | None) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """→ (종목 파일 season {티커: block}, 목록 칸 {티커: fields}). 기준 기호 자체도 종목이면 같이 (SPY 는 지수라 목록엔 안 나온다)."""
    blocks: dict[str, dict[str, Any]] = {}
    fields: dict[str, dict[str, Any]] = {}
    for t in dict.fromkeys(tickers):
        if t not in series:
            continue
        months, mtd = series[t]
        b = bench_of(t)
        bm = series.get(b, ({}, None))[0] if b != t else None
        blk = stock_block(months, mtd, b, bar_date)
        if blk:
            blocks[t] = blk
        lf = list_fields(months, bm, bar_date)
        if lf:
            fields[t] = lf
    return blocks, fields


def attach(payloads: Iterable[dict[str, Any]], fields: Mapping[str, dict[str, Any]]) -> int:
    """목록 칸 season 을 시장 JSON 종목에 붙인다 → 붙인 종목 수 (종목 파일 info 도 같은 dict 라 같이 들어간다)."""
    n = 0
    for p in payloads:
        for t, info in p.get("items", {}).items():
            f = fields.get(t)
            if f:
                info["season"] = f
                n += 1
    return n


def run(close: pd.DataFrame | None, tickers: Iterable[str], bar_date: str | None, cache_dir: Path | None, out_dir: Path,
        *, monthly_only: Iterable[str] = (), bench: Iterable[str] = (BENCH_US,), budget_sec: float = BUDGET_SEC,
        today: date | None = None, fetch: Fetch = fetch_monthly,
        log: Callable[[str], None] = print) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], dict[str, Any]]:
    """전체분석에서 부른다 → (종목 파일 season, 목록 칸 season, market.json season_bench).

    캐시는 cache_dir/season.json.gz 에서 읽어 out_dir/snapshot/ 에 쓴다 (이번 밤 종목 · 기준만 남긴다).
    bench = 이 시장 종목의 비교 기준 기호 (일봉에 없으면 monthly_only 처럼 월봉으로 받는다).
    """
    today = today or date.today()
    tickers = list(dict.fromkeys(tickers))
    bench = list(dict.fromkeys(bench))
    cache = load_cache(cache_dir / CACHE_NAME if cache_dir else None)
    in_close = set(close.columns) if close is not None and not close.empty else set()
    monthly = [*monthly_only, *[b for b in bench if b not in in_close]]
    series = collect(close, [*tickers, *[b for b in bench if b in in_close]], bar_date, cache, today,
                     monthly_only=monthly, budget_sec=budget_sec, fetch=fetch, log=log)
    blocks, fields = build(series, [*tickers, *monthly_only], bar_date)
    bench_out = {b: blk for b in bench if (blk := bench_block(series.get(b)))}
    save_cache(out_dir / "snapshot" / CACHE_NAME, cache, keep={*tickers, *monthly, *bench})
    have = sum(1 for t in tickers if t in blocks)
    log(f"[계절성] 종목 파일 {have}/{len(tickers)} · 목록 칸 {len(fields)} · 기준 {', '.join(bench_out) or '없음'}")
    return blocks, fields, bench_out
