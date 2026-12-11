"""Local usage metrics: every answer leaves one row (no text), summarised per day."""

import json

import respx

from app import metrics
from app.db import session_scope
from app.models import AnswerMetric
from tests.test_agent import Script, ask, calls, sse, text
from tests.test_api import _client, _login


def test_chat_answers_are_counted_without_text():
    with _client() as c:
        eng, adm = _login(c, "engineer.metrics"), _login(c, "admin.metrics")
        for q in ("Are all the leaves up in DC1?", "מה המצב של הסביבה?"):
            with c.stream("POST", "/api/chat", headers=eng, json={"message": q}) as r:
                body = "".join(r.iter_text())
        turn = json.loads(body.split("event: saved")[1].split("data: ", 1)[1].splitlines()[0])["turn_id"]
        c.post(f"/api/chat/turns/{turn}/feedback", headers=eng, json={"rating": "up"})

        u = c.get("/api/metrics/usage?days=7", headers=eng).json()
        assert u["questions"] >= 2 and u["users"] >= 1 and u["by_source"].get("ui", 0) >= 2
        assert u["latency_s"]["median"] is not None and u["feedback"]["up"] >= 1
        assert u["daily"] and u["daily"][-1]["questions"] >= 2
        assert "by_user" not in u  # per-person numbers are for admins
        ua = c.get("/api/metrics/usage?days=7", headers=adm).json()
        assert ua["by_user"]["engineer.metrics"]["questions"] == 2


async def test_metric_rows_hold_numbers_not_text():
    async with session_scope() as s:
        rows = (await s.exec(AnswerMetric.__table__.select())).all()  # type: ignore[attr-defined]
    assert rows
    cols = set(AnswerMetric.model_fields)
    assert not cols & {"question", "answer", "content", "text"}


@respx.mock
async def test_agent_answer_records_tools_rounds_and_failures():
    script = Script(sse(calls(("aci_faults", {}), ("avi_pools", {}))), sse(text("**Verdict:** Partly. [L1]")))
    r, _ = await ask(script, "anything broken?")
    async with session_scope() as s:
        await metrics.record(s, r, source="mcp", username="alice", started=0.0)
        await metrics.record(s, r, source="mcp", username="alice", started=0.0, error="ReadTimeout: model")
        u = await metrics.usage(s, 1, per_user=True)
    assert u["by_source"]["mcp"] >= 2 and u["tools"].get("aci_faults", 0) >= 2 and u["tools"].get("avi_pools")
    assert u["failed"] >= 1 and u["errors"].get("ReadTimeout", 0) >= 1
    assert u["by_mode"].get("agent", 0) >= 2 and u["by_user"]["alice"]["failed"] == 1


async def test_cli_prints_report(capsys, monkeypatch):
    async with session_scope() as s:
        u = await metrics.usage(s, 30)
    metrics._print(u)
    out = capsys.readouterr().out
    assert "The Watcher usage" in out and "answer time" in out and "questions" in out
