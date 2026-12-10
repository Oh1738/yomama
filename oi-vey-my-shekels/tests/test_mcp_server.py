"""End-to-end through a real MCP client (in-process), on fake offline data."""

import asyncio
import json

import pytest
from mcp import Client

from conftest import FakeProvider
from helpers import healthy_financials
from oivey.data.providers.base import ProviderError
from oivey.data.service import MarketData
from oivey.data.store import Store
from oivey.mcp_server import create_server


class FinProvider(FakeProvider):
    def get_financials(self, ticker):
        f = healthy_financials()
        f.ticker = ticker
        if ticker.endswith(".TA"):
            f.price_currency = f.financial_currency = "ILS"
        return f


def make_md():
    return MarketData(Store(":memory:"), FinProvider())


def run(coro):
    return asyncio.run(coro)


async def call(server, name, args=None):
    async with Client(server) as c:
        return await c.call_tool(name, args or {})


async def session(server, calls):
    out = []
    async with Client(server) as c:
        for name, args in calls:
            out.append(await c.call_tool(name, args))
    return out


def text(r):
    return r.content[0].text


def test_tool_list_meets_hard_rules():
    async def go():
        async with Client(create_server(make_md)) as c:
            return (await c.list_tools()).tools
    tools = run(go())
    names = {t.name for t in tools}
    assert len(tools) == 13 and all(n.startswith("oivey_") for n in names)
    # Hard rule 1: nothing that could place an order
    assert not any(w in n for n in names for w in ("order", "buy", "execute", "place"))
    writers = {t.name for t in tools if not t.annotations.read_only_hint}
    assert writers == {"oivey_create_pick", "oivey_log_decision", "oivey_log_trade", "oivey_watchlist", "oivey_settings"}
    assert all(t.annotations.destructive_hint is False for t in tools)
    for n in ("oivey_get_quote", "oivey_analyze_stock", "oivey_create_pick", "oivey_explain_move"):
        desc = next(t.description for t in tools if t.name == n)
        assert "Not financial advice" in desc


def test_analyze_markdown_and_json():
    srv = create_server(make_md)
    md_text, js = [text(r) for r in run(session(srv, [
        ("oivey_analyze_stock", {"ticker": "aapl"}),
        ("oivey_analyze_stock", {"ticker": "AAPL", "response_format": "json"}),
    ]))]
    assert "Layer 1 strategy match" in md_text and "Layer 2 - red flags" in md_text and "not financial advice" in md_text
    data = json.loads(js)
    assert data["ticker"] == "AAPL" and isinstance(data["eligible_for_pick"], bool)
    assert len(data["cards"]) == 10 and data["benchmark"]["benchmark"] == "^GSPC"


def test_full_approval_flow_over_mcp():
    srv = create_server(make_md)
    r = run(session(srv, [
        ("oivey_create_pick", {"ticker": "AAPL"}),
        ("oivey_list_picks", {"response_format": "json"}),
        ("oivey_log_decision", {"pick_id": 1, "decision": "wait", "reason": "just spiked"}),
        ("oivey_log_decision", {"pick_id": 1, "decision": "approve", "reason": "ok fine"}),
        ("oivey_log_decision", {"pick_id": 1, "decision": "reject", "reason": "too expensive"}),
        ("oivey_log_decision", {"pick_id": 1, "decision": "reject", "reason": "x"}),
        ("oivey_log_trade", {"ticker": "AAPL", "side": "buy", "shares": 3, "price": 100}),
        ("oivey_log_trade", {"ticker": "AAPL", "side": "sell", "shares": 5, "price": 100}),
        ("oivey_portfolio", {}),
    ]))
    assert "New pick added" in text(r[0]) and "PENDING" in text(r[0])
    assert json.loads(text(r[1]))[0]["status"] == "pending"
    assert "WAITING" in text(r[2])
    assert r[3].is_error and "cooling off" in text(r[3])
    assert not r[4].is_error and "REJECTED" in text(r[4])
    assert r[5].is_error  # reason too short (schema) / already decided
    assert "Nothing was traded by the app" in text(r[6])
    assert r[7].is_error and "hold 3" in text(r[7])
    assert "AAPL" in text(r[8]) and "Total:" in text(r[8])


def test_agorot_guard_over_mcp():
    srv = create_server(make_md)
    (bad,) = run(session(srv, [("oivey_log_trade", {"ticker": "TEVA.TA", "side": "buy", "shares": 1, "price": 44000})]))
    assert bad.is_error and "agorot" in text(bad)


def test_watchlist_and_strategies_and_quote():
    srv = create_server(make_md)
    r = run(session(srv, [
        ("oivey_watchlist", {"action": "add", "ticker": "teva.ta", "note": "cheap?"}),
        ("oivey_watchlist", {}),
        ("oivey_watchlist", {"action": "add"}),
        ("oivey_list_strategies", {}),
        ("oivey_get_quote", {"ticker": "AAPL"}),
        ("oivey_compare_vs_benchmark", {"ticker": "TEVA.TA"}),
    ]))
    assert "Added TEVA.TA" in text(r[0]) and "TEVA.TA: cheap?" in text(r[1])
    assert r[2].is_error and "Give a ticker" in text(r[2])
    assert "Piotroski" in text(r[3]) and "https://doi.org" in text(r[3])
    assert "Source: fake" in text(r[4]) and "Delayed" in text(r[4])
    assert "^TA125.TA" in text(r[5])


def test_provider_errors_become_actionable_tool_errors():
    class Down(FinProvider):
        def get_history(self, ticker, start, end):
            raise ProviderError("Yahoo is down - try again in a few minutes")

    srv = create_server(lambda: MarketData(Store(":memory:"), Down()))
    (r,) = run(session(srv, [("oivey_analyze_stock", {"ticker": "AAPL"})]))
    assert r.is_error and "try again in a few minutes" in text(r)


def test_settings_and_alerts_tools():
    srv = create_server(make_md)
    listed, changed, stop, bad, alerts = run(session(srv, [
        ("oivey_settings", {}),
        ("oivey_settings", {"action": "set", "key": "move_alert_pct", "value": "4"}),
        ("oivey_settings", {"action": "set", "key": "stop_loss:teva.ta", "value": "110"}),
        ("oivey_settings", {"action": "set", "key": "move_alert_pct", "value": "500"}),
        ("oivey_alerts", {}),
    ]))
    assert "| move_alert_pct | 5 |" in text(listed)
    assert "move_alert_pct = 4" in text(changed) and "| move_alert_pct | 4 |" in text(changed)
    assert "TEVA.TA set at 110 ILS" in text(stop) and "never sells" in text(stop)
    assert bad.is_error and "between 0.5 and 50" in text(bad)
    assert "No alerts yet" in text(alerts) and "Markets now:" in text(alerts)


def test_explain_move_tool_validates_dates():
    srv = create_server(make_md)
    bad, future, ok = run(session(srv, [
        ("oivey_explain_move", {"ticker": "AAPL", "date": "2026-02-30"}),
        ("oivey_explain_move", {"ticker": "AAPL", "date": "2099-01-01"}),
        ("oivey_explain_move", {"ticker": "AAPL", "date": "2025-06-02", "response_format": "json"}),
    ]))
    assert bad.is_error and "not a real date" in text(bad)
    assert future.is_error and "future" in text(future)
    data = json.loads(text(ok))
    assert data["ticker"] == "AAPL" and data["benchmark"] == "^GSPC" and len(data["moves"]) == 1
