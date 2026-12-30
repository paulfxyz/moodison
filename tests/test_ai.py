"""Model helpers: cache, validation and deterministic fallbacks. No network: a fake client stands in."""
import json

import httpx

from moodison import ai
from moodison.config import save


class Fake:
    def __init__(self, content):
        self.content, self.calls = content, 0

    def post(self, url, headers=None, json=None):
        self.calls += 1
        return httpx.Response(200, json={"choices": [{"message": {"content": self.content}}],
                                         "usage": {"prompt_tokens": 100, "completion_tokens": 50}},
                              request=httpx.Request("POST", url))


OFFER = {"id": "ca4", "package": "Canada 4-line bundle", "claims": {"c1": "Works in all 13 Canadian provinces and territories", "c2": "Set up before you fly"}}


def _on(con):
    save(con, {"llm": {"enabled": True, "daily_budget_usd": 5.0}})


def test_angles_fallback_without_model(con):
    out = ai.angles(con, OFFER, n=3)
    assert len(out) == 3 and all(a["source"] == "fallback" for a in out)


def test_angles_validated_and_cached(con, monkeypatch):
    _on(con)
    monkeypatch.setenv("RUNWARE_API_KEY", "x" * 20)
    body = json.dumps({"angles": [
        {"angle": "All 13 Regions", "headline": "Works in all 13 Canadian provinces and territories", "claims": ["c1"]},
        {"angle": "cheap", "headline": "Save 70% today", "claims": ["c1"]},           # number not in any claim
        {"angle": "fake", "headline": "Free forever", "claims": ["c9"]},              # unknown claim
    ]})
    f = Fake(body)
    out = ai.angles(con, OFFER, n=3, client=f)
    assert [a["angle"] for a in out] == ["all-13-regions"]
    again = ai.angles(con, OFFER, n=3, client=f)
    assert again == out and f.calls == 1                                              # cached


def test_localise_keeps_numbers_or_falls_back(con, monkeypatch):
    _on(con)
    monkeypatch.setenv("RUNWARE_API_KEY", "x" * 20)
    ok = ai.localise(con, "4 eSIMs for $52", "fr", client=Fake('{"text": "4 eSIM pour $52"}'))
    assert ok["ok"] and ok["source"] == "model"
    bad = ai.localise(con, "5 eSIMs for $71", "de", client=Fake('{"text": "5 eSIMs fuer $17"}'))
    assert not bad["ok"] and bad["text"] == "5 eSIMs for $71"


def test_triage_rules_first(con):
    out = {t["term"]: t for t in ai.triage(con, [{"term": "free esim hack"}, {"term": "canada esim", "conversions": 2},
                                                 {"term": "esim for kids"}])}
    assert out["free esim hack"]["label"] == "negative" and out["free esim hack"]["source"] == "rules"
    assert out["canada esim"]["label"] == "keep"
    assert out["esim for kids"]["label"] == "review"


def test_cost_target_skips_expensive_calls(con, monkeypatch):
    save(con, {"llm": {"enabled": True, "daily_budget_usd": 0.0001}})
    monkeypatch.setenv("RUNWARE_API_KEY", "x" * 20)
    f = Fake('{"angles": []}')
    ai.angles(con, OFFER, n=2, client=f)
    assert f.calls == 0
