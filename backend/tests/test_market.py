"""PSX market data: parsing, indicators, reactions, P/E, cache, agent tool, API.
No network: the browser download is replaced by a fake fetcher."""
import json
from datetime import datetime

import pytest

from mizan import market as M
from mizan.models import Document, FinancialFact
from mizan.store import MemoryStore


def _ts(d: str) -> int:
    return int(datetime.fromisoformat(d + "T15:30:00+05:00").timestamp())


def _days(n: int, start="2026-01-01"):
    from datetime import date, timedelta
    d0 = date.fromisoformat(start)
    out, d = [], d0
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def _payload(closes, start="2026-01-01"):
    days = _days(len(closes), start)
    # newest first, as the portal sends it; the parser sorts
    return json.dumps({"status": 1, "data": [[_ts(d), c, 1000, c] for d, c in reversed(list(zip(days, closes)))]})


HTML = """<table>
<tr><td>Aug 20, 2026</td><td>Financial Results for the Year Ended June 30, 2026</td>
<td><a href="/download/document/282262.pdf">PDF</a></td></tr>
<tr><td>Feb 10, 2026</td><td>Financial Results for the Half Year Ended December 31, 2025</td>
<td><a href="/download/document/270001.pdf">PDF</a></td></tr>
<tr><td>Mar 01, 2026</td><td>Board meeting notice</td><td><a href="/download/attachment/1.pdf">PDF</a></td></tr>
</table>"""


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr(M, "cache_dir", lambda: tmp_path)
    return tmp_path


# ------------------------------------------------------------ parsing
def test_parse_eod_sorts_and_reads_seconds_and_millis():
    rows = {"data": [[_ts("2026-03-03") * 1000, "101.5", 5], [_ts("2026-03-02"), 100, 7], ["bad"], [_ts("2026-03-04"), 0, 1]]}
    bars = M.parse_eod(rows)
    assert [(b.date, b.close) for b in bars] == [("2026-03-02", 100.0), ("2026-03-03", 101.5)]


def test_parse_eod_rejects_junk():
    with pytest.raises(M.MarketDataError):
        M.parse_eod("<html>blocked</html>")
    with pytest.raises(M.MarketDataError):
        M.parse_eod({"data": []})


def test_symbol_and_date_cleaning():
    assert M.clean_symbol(" luck ") == "LUCK"
    with pytest.raises(M.MarketDataError):
        M.clean_symbol("../etc")
    assert M.parse_psx_date("Aug 20, 2026") == "2026-08-20"
    assert M.parse_psx_date("2026-08-20 10:15") == "2026-08-20"


def test_announcements_keep_only_results():
    a = M.announcements_from_html(HTML, "LUCK")
    assert [(x["date"], x["remote_id"]) for x in a] == [("2026-02-10", "270001"), ("2026-08-20", "282262")]


# ------------------------------------------------------------ indicators
def test_ema_seed_and_constant_series():
    e = M.ema([1, 2, 3, 4, 5], 3)
    assert e[:2] == [None, None] and e[2] == 2.0
    assert e[3] == pytest.approx(4 * 0.5 + 2 * 0.5)
    assert M.ema([7.0] * 60, 50)[-1] == pytest.approx(7.0)


def test_rsi_extremes_and_wilder_value():
    assert M.rsi(list(range(1, 30)), 14)[-1] == 100.0
    assert M.rsi(list(range(30, 1, -1)), 14)[-1] == 0.0
    # alternating +2 / -1: average gain 2*7/14=1, loss 1*7/14=0.5 -> RS 2 -> RSI 66.67
    vals = [100.0]
    for i in range(14):
        vals.append(vals[-1] + (2 if i % 2 == 0 else -1))
    assert M.rsi(vals, 14)[14] == pytest.approx(66.6667, abs=1e-3)


def test_reaction_uses_close_before_release():
    bars = [M.Bar(d, c) for d, c in [("2026-08-18", 100), ("2026-08-19", 100), ("2026-08-20", 110),
                                     ("2026-08-21", 105), ("2026-08-24", 120)]]
    r = M.reaction(bars, "2026-08-20")
    assert r["base_date"] == "2026-08-19"
    assert r["changes"]["1"]["pct"] == 10.0
    assert r["changes"]["3"]["pct"] == 20.0 and r["changes"]["3"]["date"] == "2026-08-24"
    assert r["changes"]["5"] is None


# ------------------------------------------------------------ cache + analysis
def _store_with_eps(value=50.0):
    s = MemoryStore()
    s.add_facts([FinancialFact(company="Lucky Cement", symbol="LUCK", field="eps_basic",
                               period_end="2026-06-30", months=12, value=value, unit="Rupees per share",
                               doc_id="LUCK_FY2026", page=289, source="label")])
    return s


def test_prices_downloaded_once_per_day_and_stale_fallback(cache):
    calls = []

    def fetcher(sym):
        calls.append(sym)
        return {"eod": _payload([100 + i for i in range(80)], "2026-06-01"), "html": HTML}

    d1 = M.get_prices("LUCK", fetcher=fetcher)
    d2 = M.get_prices("LUCK", fetcher=fetcher)
    assert len(calls) == 1 and d2["stale"] is False and len(d1["bars"]) == 80
    assert len(d1["announcements"]) == 2

    def broken(sym):
        raise M.MarketDataError("PSX refused the price request (HTTP 403).")
    d3 = M.get_prices("LUCK", refresh=True, fetcher=broken)
    assert d3["stale"] is True and "403" in d3["stale_reason"] and len(d3["bars"]) == 80
    with pytest.raises(M.MarketDataError):
        M.get_prices("HUBC", fetcher=broken)


def test_analyse_pe_and_reactions(cache):
    data = M.get_prices("LUCK", fetcher=lambda s: {"eod": _payload([100 + i for i in range(80)], "2026-06-01"), "html": HTML})
    res = M.analyse("LUCK", data, _store_with_eps(50.0))
    last = res["last"]["close"]
    assert last == 179.0
    assert res["pe"]["value"] == round(179.0 / 50.0, 2) and res["pe"]["eps"]["page"] == 289
    assert res["indicators"]["rsi14"] == 100.0
    assert res["indicators"]["ema20"] == pytest.approx(179.0 - 9.5, abs=0.01)   # linear series: lag (n-1)/2
    # only the August announcement falls inside the downloaded prices
    assert [r["release_date"] for r in res["reactions"]] == ["2026-08-20"]
    assert len(res["series"]) == 80


def test_pe_not_given_for_a_loss(cache):
    data = M.get_prices("LUCK", fetcher=lambda s: {"eod": _payload([100.0] * 30), "html": ""})
    res = M.analyse("LUCK", data, _store_with_eps(-3.2))
    assert res["pe"]["value"] is None and "loss" in res["pe"]["note"]


# ------------------------------------------------------------ agent tool is opt-in
def test_market_tool_only_when_enabled(cache, monkeypatch):
    from .conftest import FakeLLM
    from mizan.agent import prompts as P
    from mizan.agent.engine import QAEngine
    from mizan.retrieval.retrievers import BM25Retriever

    s = _store_with_eps(50.0)
    plain = QAEngine(s, BM25Retriever(s), FakeLLM([]))
    assert plain.tools is P.TOOLS
    assert all(t["function"]["name"] != "get_market_data" for t in P.TOOLS)
    assert plain.tool("get_market_data", {"symbol": "LUCK"}, None, {}).startswith("Unknown tool")

    M.get_prices("LUCK", fetcher=lambda x: {"eod": _payload([100 + i for i in range(80)], "2026-06-01"), "html": HTML})
    eng = QAEngine(s, BM25Retriever(s), FakeLLM([]), market_tool=True)
    out = json.loads(eng.tool("get_market_data", {"symbol": "luck"}, None, {}))
    assert out["pe"]["value"] == 3.58 and "series" not in out and "PSX" in out["note"]


# ------------------------------------------------------------ API
def test_market_endpoint(cache, monkeypatch):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from mizan.api import main
    from mizan.store import set_store
    set_store(_store_with_eps(50.0))
    monkeypatch.setattr(M, "fetch_live", lambda s: {"eod": _payload([100 + i for i in range(80)], "2026-06-01"), "html": HTML})
    c = TestClient(main.app, raise_server_exceptions=False)
    r = c.get("/market/luck?days=30")
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["symbol"] == "LUCK" and len(j["series"]) == 30 and j["pe"]["value"] == 3.58

    def broken(s):
        raise M.MarketDataError("PSX refused the price request (HTTP 403).")
    monkeypatch.setattr(M, "fetch_live", broken)
    r = c.get("/market/HUBC")
    assert r.status_code == 503 and "not available" in r.json()["detail"]
    assert c.get("/market/..%2Fx").status_code in (404, 503)


def test_bundled_market_cache_and_missing_playwright(tmp_path, monkeypatch):
    data_market = tmp_path / "data_market"
    repo_cache = tmp_path / "repo_cache"
    repo_cache.mkdir()
    sample = {
        "symbol": "LUCK",
        "fetched_on": M._today(),
        "fetched_at": "2026-12-04T11:30:00+00:00",
        "source": M.SOURCE,
        "bars": [["2026-12-03", 900.0, 1000], ["2026-12-04", 910.0, 1200]],
        "announcements": [],
    }
    (repo_cache / "LUCK.json").write_text(json.dumps(sample), encoding="utf-8")

    monkeypatch.setattr(M, "cache_dir", lambda: data_market)
    monkeypatch.setattr(M, "repo_cache_dir", lambda: repo_cache)
    monkeypatch.setattr(M, "_playwright_available", lambda: False)

    copied = M.seed_market_cache()
    assert copied == ["LUCK"] and (data_market / "LUCK.json").exists()

    # FastAPI startup also seeds from repo_cache when missing
    (data_market / "LUCK.json").unlink()
    from fastapi.testclient import TestClient
    from mizan.api import main
    from mizan.store import set_store
    set_store(_store_with_eps(50.0))
    with TestClient(main.app, raise_server_exceptions=False) as client:
        assert (data_market / "LUCK.json").exists()
        resp = client.get("/market/LUCK")
        assert resp.status_code == 200 and resp.json()["stale"] is True

    # Direct get_prices with missing Playwright returns stale=True (same-day and older cache)
    out = M.get_prices("LUCK")
    assert out["stale"] is True and out["bars"][-1][1] == 910.0

    data_market.joinpath("LUCK.json").write_text(
        json.dumps({**sample, "fetched_on": "2026-12-01"}), encoding="utf-8"
    )
    out_old = M.get_prices("LUCK")
    assert out_old["stale"] is True and out_old["bars"][-1][1] == 910.0
