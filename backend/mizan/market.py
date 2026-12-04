"""PSX market data: daily closing prices, indicators and price reaction to reports.

Where the prices come from
--------------------------
The PSX data portal (dps.psx.com.pk) draws its price chart from
``/timeseries/eod/<SYMBOL>``. That endpoint only answers requests made by the
portal's own page, which sends a per-session ``X-Req-Id`` header. We therefore
open the company page once in a headless Chromium (Playwright), let the page
make its own request, and keep the answer. If the page did not ask for the
daily series itself, we ask for it from inside the page with the header the
page used. Nothing is scraped from screenshots, and we never guess the header.

Politeness: one visit per symbol per day. The result is cached in
``<data_dir>/market/<SYMBOL>.json`` and reused for the rest of the day.

Everything after the download is plain code, no AI:
  * EMA 20 and EMA 50 (seeded with the simple average of the first n closes)
  * RSI 14 (Wilder's smoothing)
  * price reaction 1, 3 and 5 trading days after each results announcement
  * P/E = last close / basic EPS of the latest verified annual report
"""
from __future__ import annotations

import json
import re
import shutil
import threading
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

from .config import get_settings

BASE = "https://dps.psx.com.pk"
PKT = timezone(timedelta(hours=5))          # Pakistan time, used for "once a day"
SOURCE = "PSX data portal (dps.psx.com.pk), daily closing prices"
REACTION_DAYS = (1, 3, 5)
_SYM_RE = re.compile(r"^[A-Z0-9]{1,12}$")
_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


class MarketDataError(RuntimeError):
    """Prices could not be fetched or read. The message is safe to show to a user."""


@dataclass
class Bar:
    date: str        # YYYY-MM-DD (Pakistan time)
    close: float
    volume: Optional[float] = None


# ---------------------------------------------------------------- parsing
def clean_symbol(symbol: str) -> str:
    s = (symbol or "").upper().strip()
    if not _SYM_RE.match(s):
        raise MarketDataError(f"'{symbol}' is not a PSX ticker symbol.")
    return s


def _row_to_bar(row) -> Optional[Bar]:
    """One row of the PSX series. Rows are lists [timestamp, close, volume, ...];
    dict rows are accepted too in case the portal changes format."""
    if isinstance(row, dict):
        ts = row.get("timestamp", row.get("t", row.get("date")))
        close = row.get("close", row.get("c", row.get("price")))
        vol = row.get("volume", row.get("v"))
    elif isinstance(row, (list, tuple)) and len(row) >= 2:
        ts, close = row[0], row[1]
        vol = row[2] if len(row) > 2 else None
    else:
        return None
    try:
        close = float(close)
    except (TypeError, ValueError):
        return None
    if close <= 0:
        return None
    if isinstance(ts, (int, float)):
        secs = ts / 1000 if ts > 1e11 else ts            # milliseconds or seconds
        d = datetime.fromtimestamp(secs, PKT).date().isoformat()
    else:
        m = re.match(r"(\d{4}-\d{2}-\d{2})", str(ts))
        if not m:
            return None
        d = m.group(1)
    try:
        v = float(vol) if vol is not None else None
    except (TypeError, ValueError):
        v = None
    return Bar(d, close, v)


def parse_eod(payload) -> list[Bar]:
    """PSX answer -> bars sorted by date, one bar per day (the last one wins)."""
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except json.JSONDecodeError as e:
            raise MarketDataError("PSX sent something that is not price data.") from e
    rows = payload.get("data") if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        raise MarketDataError("PSX price data has an unexpected format.")
    by_day: dict[str, Bar] = {}
    for r in rows:
        b = _row_to_bar(r)
        if b:
            by_day[b.date] = b
    bars = [by_day[d] for d in sorted(by_day)]
    if not bars:
        raise MarketDataError("PSX returned no daily prices for this symbol.")
    return bars


_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def parse_psx_date(text: str) -> Optional[str]:
    """'Sep 18, 2026' or '2026-09-18' -> '2026-09-18'."""
    t = (text or "").strip()
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", t)
    if m:
        return m.group(0)
    m = re.search(r"([A-Za-z]{3})[a-z]*\.? (\d{1,2}), (\d{4})", t)
    if m and m.group(1).lower() in _MONTHS:
        return f"{int(m.group(3)):04d}-{_MONTHS[m.group(1).lower()]:02d}-{int(m.group(2)):02d}"
    return None


# ---------------------------------------------------------------- indicators
def ema(values: list[float], n: int) -> list[Optional[float]]:
    """Exponential moving average, alpha = 2/(n+1), seeded with the mean of the first n values."""
    out: list[Optional[float]] = [None] * len(values)
    if n <= 0 or len(values) < n:
        return out
    k = 2 / (n + 1)
    prev = sum(values[:n]) / n
    out[n - 1] = prev
    for i in range(n, len(values)):
        prev = values[i] * k + prev * (1 - k)
        out[i] = prev
    return out


def rsi(values: list[float], n: int = 14) -> list[Optional[float]]:
    """Wilder's RSI. 100 when there were no losses, 0 when there were no gains."""
    out: list[Optional[float]] = [None] * len(values)
    if len(values) <= n:
        return out
    gains = [max(values[i] - values[i - 1], 0.0) for i in range(1, len(values))]
    losses = [max(values[i - 1] - values[i], 0.0) for i in range(1, len(values))]
    ag, al = sum(gains[:n]) / n, sum(losses[:n]) / n

    def val(g, l):
        if l == 0:
            return 100.0 if g > 0 else 50.0
        return 100 - 100 / (1 + g / l)

    out[n] = val(ag, al)
    for i in range(n, len(gains)):
        ag = (ag * (n - 1) + gains[i]) / n
        al = (al * (n - 1) + losses[i]) / n
        out[i + 1] = val(ag, al)
    return out


def _r(x: Optional[float], d: int = 2) -> Optional[float]:
    return None if x is None else round(x, d)


def reaction(bars: list[Bar], release: str, days=REACTION_DAYS) -> dict:
    """Price change after an announcement on date `release`.

    base   = last close strictly before the release date (the price before the news);
    day k  = k-th trading day on or after the release date (day 1 is the release day
             itself if the market was open, because results are usually filed in
             trading hours).
    """
    before = [b for b in bars if b.date < release]
    after = [b for b in bars if b.date >= release]
    out = {"release_date": release, "base_date": None, "base_close": None, "changes": {}}
    if not before:
        out["note"] = "no price before the announcement"
        return out
    base = before[-1]
    out["base_date"], out["base_close"] = base.date, base.close
    for k in days:
        if len(after) >= k:
            b = after[k - 1]
            out["changes"][str(k)] = {"date": b.date, "close": b.close,
                                      "pct": round((b.close - base.close) / base.close * 100, 2)}
        else:
            out["changes"][str(k)] = None
    return out


# ---------------------------------------------------------------- download
_BROWSER_UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
               "Chrome/124.0 Safari/537.36 MizanAI-student-project")


def fetch_live(symbol: str, timeout_s: float = 45.0) -> dict:
    """Open the PSX company page in headless Chromium and keep the daily price series it loads.
    Returns {"eod": <raw json>, "html": <company page html>, "req_id_seen": bool}."""
    sym = clean_symbol(symbol)
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as e:
        raise MarketDataError("Playwright is not installed: pip install playwright && "
                              "python -m playwright install chromium") from e

    seen: dict = {}

    def on_request(req):
        if "/timeseries/" in req.url:
            rid = req.headers.get("x-req-id")
            if rid:
                seen["req_id"] = rid

    def on_response(resp):
        if f"/timeseries/eod/{sym}" in resp.url and resp.status == 200:
            try:
                seen["eod"] = resp.text()
            except Exception:
                pass

    with sync_playwright() as p:
        try:
            browser = p.chromium.launch(headless=True)
        except Exception as e:
            raise MarketDataError("The headless browser could not start. On Linux/WSL run: "
                                  "sudo python -m playwright install-deps chromium") from e
        try:
            page = browser.new_page(user_agent=_BROWSER_UA)
            page.on("request", on_request)
            page.on("response", on_response)
            page.goto(f"{BASE}/company/{sym}", wait_until="networkidle", timeout=timeout_s * 1000)
            html = page.content()
            if "eod" not in seen:
                page.wait_for_timeout(2500)
            if "eod" not in seen:
                headers = {"X-Requested-With": "XMLHttpRequest"}
                if seen.get("req_id"):
                    headers["X-Req-Id"] = seen["req_id"]
                got = page.evaluate(
                    """async ([url, headers]) => {
                         const r = await fetch(url, {headers, credentials: 'same-origin'});
                         return {status: r.status, text: await r.text()};
                       }""", [f"/timeseries/eod/{sym}", headers])
                if got.get("status") != 200:
                    raise MarketDataError(f"PSX refused the price request (HTTP {got.get('status')}).")
                seen["eod"] = got.get("text", "")
        except MarketDataError:
            raise
        except Exception as e:
            raise MarketDataError(f"Could not open the PSX page for {sym}: {type(e).__name__}.") from e
        finally:
            browser.close()
    return {"eod": seen["eod"], "html": html, "req_id_seen": bool(seen.get("req_id"))}


def announcements_from_html(html: str, symbol: str) -> list[dict]:
    """Results announcements listed on the company page, with their dates (rules, not AI)."""
    from .ingest.psx import parse_company_page
    out, seen = [], set()
    for link in parse_company_page(html or "", symbol):
        d = parse_psx_date(link.date)
        if not d or link.doc_type == "other":
            continue
        key = (d, link.remote_id)
        if key in seen:
            continue
        seen.add(key)
        out.append({"date": d, "title": link.title, "doc_type": link.doc_type,
                    "period": link.period, "remote_id": link.remote_id, "url": link.url})
    return sorted(out, key=lambda a: a["date"])


# ---------------------------------------------------------------- cache
def cache_dir() -> Path:
    d = Path(get_settings().data_dir) / "market"
    d.mkdir(parents=True, exist_ok=True)
    return d


def repo_cache_dir() -> Path:
    return Path(__file__).resolve().parents[1] / "market_cache"


def seed_market_cache(source_dir: Optional[Path] = None, target_dir: Optional[Path] = None) -> list[str]:
    """Copy bundled backend/market_cache/<SYM>.json files into <data_dir>/market/ if missing."""
    src = source_dir or repo_cache_dir()
    if not src.exists():
        return []
    dst = target_dir or cache_dir()
    dst.mkdir(parents=True, exist_ok=True)
    copied: list[str] = []
    for f in sorted(src.glob("*.json")):
        dest = dst / f.name
        if not dest.exists():
            shutil.copy2(f, dest)
            copied.append(f.stem)
    return copied


def _playwright_available() -> bool:
    try:
        import playwright.sync_api  # noqa: F401
        return True
    except Exception:
        return False


def _today() -> str:
    return datetime.now(PKT).date().isoformat()


def load_cache(symbol: str) -> Optional[dict]:
    p = cache_dir() / f"{clean_symbol(symbol)}.json"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def save_cache(symbol: str, data: dict) -> None:
    p = cache_dir() / f"{clean_symbol(symbol)}.json"
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    tmp.replace(p)


def get_prices(symbol: str, refresh: bool = False,
               fetcher: Callable[[str], dict] | None = None) -> dict:
    """Cached series for `symbol`; downloads at most once per day (Pakistan time).
    If Playwright is missing or the download fails and a cached copy exists, the
    cached copy is returned with stale=True and never raises."""
    sym = clean_symbol(symbol)
    with _LOCKS_GUARD:
        lock = _LOCKS.setdefault(sym, threading.Lock())
    with lock:
        cached = load_cache(sym)
        if cached and cached.get("fetched_on") == _today() and not refresh:
            if fetcher is None and not _playwright_available():
                return {**cached, "stale": True,
                        "stale_reason": "Playwright is not installed; serving daily cached prices."}
            return {**cached, "stale": False}
        if cached and fetcher is None and not _playwright_available():
            return {**cached, "stale": True,
                    "stale_reason": "Playwright is not installed; serving daily cached prices."}
        try:
            raw = (fetcher or fetch_live)(sym)
            bars = parse_eod(raw["eod"])
            data = {
                "symbol": sym,
                "fetched_on": _today(),
                "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "source": SOURCE,
                "bars": [[b.date, b.close, b.volume] for b in bars],
                "announcements": announcements_from_html(raw.get("html", ""), sym)
                                 or (cached or {}).get("announcements", []),
            }
            save_cache(sym, data)
            return {**data, "stale": False}
        except MarketDataError as e:
            if cached:
                return {**cached, "stale": True, "stale_reason": str(e)}
            raise


# ---------------------------------------------------------------- analysis
def latest_annual_eps(store, symbol: str) -> Optional[dict]:
    """Basic EPS of the latest annual period in the facts store (checked report figures)."""
    if store is None:
        return None
    try:
        facts = store.get_facts(symbol=symbol, field="eps_basic")
    except Exception:
        return None
    annual = [f for f in facts if (f.months or 12) == 12 and not f.conflict]
    if not annual:
        return None
    latest = max(f.period_end for f in annual)
    pick = [f for f in annual if f.period_end == latest]
    f = next((x for x in pick if x.basis == "consolidated"), pick[0])
    return {"value": f.value, "period_end": f.period_end, "basis": f.basis,
            "doc_id": f.doc_id, "page": f.page}


def _release_for_docs(store, symbol: str, announcements: list[dict]) -> dict[str, str]:
    """remote_id -> doc_id for reports we have ingested, to link a reaction to its report."""
    if store is None:
        return {}
    try:
        docs = store.list_documents(symbol)
    except Exception:
        return {}
    return {d.remote_id: d.doc_id for d in docs if getattr(d, "remote_id", "")}


def analyse(symbol: str, data: dict, store=None, days: int = 250) -> dict:
    sym = clean_symbol(symbol)
    bars = [Bar(d, float(c), v) for d, c, v in data["bars"]]
    closes = [b.close for b in bars]
    e20, e50, r14 = ema(closes, 20), ema(closes, 50), rsi(closes, 14)
    last = bars[-1]

    eps = latest_annual_eps(store, sym)
    pe = None
    if eps:
        if eps["value"] > 0:
            pe = {"value": round(last.close / eps["value"], 2), "price": last.close,
                  "price_date": last.date, "eps": eps,
                  "formula": "last close / basic EPS of latest annual report"}
        else:
            pe = {"value": None, "eps": eps,
                  "note": "P/E is not meaningful because the latest annual EPS is a loss."}

    linked = _release_for_docs(store, sym, data.get("announcements", []))
    reactions = []
    for a in data.get("announcements", []):
        if not (bars[0].date < a["date"] <= last.date):
            continue
        r = reaction(bars, a["date"])
        r.update({"title": a["title"], "period": a.get("period", ""), "doc_type": a.get("doc_type", ""),
                  "doc_id": linked.get(a.get("remote_id", ""))})
        reactions.append(r)

    tail = max(0, len(bars) - days)
    return {
        "symbol": sym,
        "source": data.get("source", SOURCE),
        "fetched_at": data.get("fetched_at"),
        "stale": data.get("stale", False),
        "stale_reason": data.get("stale_reason"),
        "last": {"date": last.date, "close": last.close, "volume": last.volume},
        "indicators": {"ema20": _r(e20[-1]), "ema50": _r(e50[-1]), "rsi14": _r(r14[-1], 1)},
        "pe": pe,
        "reactions": reactions[-8:],
        "series": [{"date": bars[i].date, "close": bars[i].close, "ema20": _r(e20[i]),
                    "ema50": _r(e50[i]), "rsi14": _r(r14[i], 1)} for i in range(tail, len(bars))],
    }


def market_summary(symbol: str, store=None, fetcher=None) -> dict:
    """Short version for the agent tool: no long series, only the figures and their dates."""
    a = analyse(symbol, get_prices(symbol, fetcher=fetcher), store, days=0)
    a.pop("series", None)
    a["note"] = ("Market data from the PSX portal, not from a report. Indicators and P/E are "
                 "calculated by code. Say which date each price is from.")
    return a
