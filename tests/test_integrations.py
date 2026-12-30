import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from moodison import allocator, llm, memory, replay
from moodison.adapters import webhook
from moodison.config import save


# ------------------------------------------------------------------ webhook
def test_webhook_signature(monkeypatch):
    body = b'{"order_id": "x"}'
    ts = str(int(time.time()))
    sig = webhook.sign(body, ts, "k")
    assert webhook.verify(body, ts, sig, key="k")
    assert not webhook.verify(body + b" ", ts, sig, key="k")
    assert not webhook.verify(body, str(int(time.time()) - 1000), webhook.sign(body, str(int(time.time()) - 1000), "k"), key="k")
    assert not webhook.verify(body, ts, sig, key="")   # no secret configured: refuse everything


def test_webhook_endpoint_dedupes(demo, monkeypatch):
    from moodison.api import app
    monkeypatch.setenv("MOODISON_WEBHOOK_SECRET", "s3")
    c = TestClient(app)
    body = json.dumps({"type": "purchase", "order_id": "W-1", "sku": "CA-20G-4L", "gross": 82.0,
                       "utm_campaign": "NR_google_W1_A01_canada-family"}).encode()
    ts = str(int(time.time()))
    h = {"X-Moodison-Timestamp": ts, "X-Moodison-Signature": webhook.sign(body, ts, "s3")}
    assert c.post("/webhooks/orders", content=body, headers=h).json() == {"stored": True, "duplicate": False}
    assert c.post("/webhooks/orders", content=body, headers=h).json()["duplicate"] is True
    assert c.post("/webhooks/orders", content=body, headers={**h, "X-Moodison-Signature": "bad"}).status_code == 401


# ------------------------------------------------------------------ api and mcp
def test_api_smoke(demo):
    from moodison.api import app
    c = TestClient(app)
    for path in ("/", "/api/health", "/api/overview", "/api/findings", "/api/proposals", "/api/ledger", "/api/decisions",
                 "/api/allocator", "/api/experiments", "/api/settings", "/api/audit", "/api/brief", "/api/replay", "/api/mde"):
        assert c.get(path).status_code == 200, path
    assert c.post("/api/sweep").status_code == 200
    assert c.patch("/api/settings", json={"nope": 1}).status_code == 400


def test_api_token(demo, monkeypatch):
    from moodison.api import app
    monkeypatch.setenv("MOODISON_API_TOKEN", "t0k")
    c = TestClient(app)
    assert c.get("/api/overview").status_code == 401
    assert c.get("/api/overview", headers={"Authorization": "Bearer t0k"}).status_code == 200
    assert c.get("/api/health").status_code == 200


def test_mcp_tools(demo):
    from moodison.api import app
    c = TestClient(app)
    tools = c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).json()["result"]["tools"]
    names = {t["name"] for t in tools}
    assert {"list_findings", "approve", "reject", "ledger_summary", "decisions", "mde", "brief"} <= names
    r = c.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                             "params": {"name": "mde", "arguments": {"p1": 0.02, "p2": 0.03, "cpc": 0.5, "budget_left": 1000}}}).json()
    assert "3826" in r["result"]["content"][0]["text"].replace(",", "")


# ------------------------------------------------------------------ allocator, memory, replay
def test_allocator_moves_at_most_20_percent(demo):
    r = allocator.recommend(demo, 5000)
    moved = sum(max(c["change"], 0) for c in r["channels"])
    assert moved <= 0.20 * r["planned"] + 0.01
    assert sum(c["recommended"] for c in r["channels"]) == pytest.approx(r["planned"], abs=0.05)
    for c in r["channels"]:
        if c["advice"] == "cut budget":
            assert c["change"] <= 0
        if c["kind"] == "partner":
            assert c["recommended"] == 0


def test_memory_warns_on_repeated_failure(demo):
    r = memory.add(demo, {"hypothesis": "again", "play": "Japan group trip", "angle": "group trip savings", "geo": "US", "offer": "BUNDLE4"})
    assert "warning" in r
    assert "id" in memory.add(demo, {"hypothesis": "again", "play": "Japan group trip", "angle": "group trip savings", "geo": "US"}, force=True)


def test_replay_compares_rules(demo):
    r = replay.run(demo)
    assert set(r) >= {"naive-2x", "bayes"}
    assert r["bayes"]["false_pauses"] <= r["naive-2x"]["false_pauses"]


# ------------------------------------------------------------------ llm guard rails
def _client(text):
    def h(req):
        return httpx.Response(200, json={"choices": [{"message": {"content": text}}], "usage": {"prompt_tokens": 1000, "completion_tokens": 500}})
    return httpx.Client(transport=httpx.MockTransport(h))


def test_polish_rejects_new_numbers(con):
    src = "A01 spent $12.60 for 2 sales."
    out, how = llm.polish(con, src, "rewrite", client=_client("A01 spent about $14 for 2 sales."))
    assert out == src and "numbers" in how
    out, how = llm.polish(con, src, "rewrite", client=_client("For 2 sales, A01 spent $12.60."))
    assert how == "model"


def test_daily_model_budget(con):
    save(con, {"llm": {"daily_budget_usd": 0.0}})
    with pytest.raises(llm.BudgetExceeded):
        llm.chat(con, [{"role": "user", "content": "hi"}], client=_client("x"))


def test_no_key_means_rules_only(con, monkeypatch):
    monkeypatch.delenv("RUNWARE_API_KEY", raising=False)
    assert llm.chat(con, [{"role": "user", "content": "hi"}]) is None


# ------------------------------------------------------------------ zernio adapter (mocked HTTP)
def test_zernio_reads_pages_and_pauses(monkeypatch):
    from moodison.adapters.base import NotSupported
    from moodison.adapters.zernio import ZernioAdapter
    seen = []

    def h(req):
        seen.append((req.method, req.url.path, req.headers.get("Idempotency-Key")))
        if req.method == "GET":
            page2 = req.url.params.get("cursor") == "c2"
            return httpx.Response(200, json={
                "data": [{"id": "z2" if page2 else "z1", "platform": "googleads", "campaignName": "NR_google_W1_A01_x",
                          "status": "ENABLED", "metrics": {"spend": 3.5, "clicks": 7}}],
                "pagination": {"hasMore": not page2, "nextCursor": None if page2 else "c2"}})
        return httpx.Response(200, json={})

    z = ZernioAdapter(key="test", client=httpx.Client(base_url="https://zernio.test", transport=httpx.MockTransport(h)))
    camps = z.read_campaigns("2026-12-30", "2026-12-30")
    assert [c.id for c in camps] == ["z1", "z2"] and camps[0].platform == "google" and camps[0].status == "active"
    z.pause("z1", "idem-1")
    assert seen[-1] == ("PATCH", "/campaigns/z1", "idem-1")
    monkeypatch.delenv("ZERNIO_BUDGET_WRITES", raising=False)
    with pytest.raises(NotSupported):
        z.set_budget("z1", 5, "idem-2")
