"""The eval sets stay valid and grounded: well-formed, regexes compile, every expected fact still exists in
the synthetic data the simulator serves, and every system a question must ask is a real tool. Runs in CI
without a model, so a fixture change that would silently break an eval fails here instead."""

import json
import re
from pathlib import Path

import pytest

from app import integrations
from app.config import get_settings
from app.engine.reasoning import active_tools
from app.evals import SETS

ROOT = Path(__file__).resolve().parent.parent
SET_FILES = sorted(SETS.glob("*.json"))


def corpus() -> str:
    """Everything the simulator and demo mode can show: fixtures, template sim data and sample docs."""
    parts = [(ROOT / p).read_text() for p in ("app/connectors/fixtures.py", "app/sim/integrations.py",
                                              "app/engine/history.py")]
    parts += [p.read_text(errors="ignore") for p in (ROOT / "sample_docs").rglob("*.txt")]
    return "\n".join(parts).lower()


@pytest.mark.parametrize("path", SET_FILES, ids=lambda p: p.name)
def test_set_is_well_formed(path):
    data = json.loads(path.read_text())
    assert data["about"] and data["questions"]
    seen = set()
    for item in data["questions"]:
        assert item["q"].strip() and item["q"] not in seen, item
        seen.add(item["q"])
        for group in item.get("facts", []):
            assert isinstance(group, list) and group and all(isinstance(a, str) and a for a in group), item
        for w in item.get("wrong", []):
            re.compile(w)
        assert set(item) <= {"q", "facts", "wrong", "live", "area", "tools_any"}, item


def test_l3_set_covers_many_technologies():
    items = json.loads((SETS / "l3.json").read_text())["questions"]
    areas = {a for i in items for a in i["area"].split("+")}
    assert {"network", "load-balancer", "security", "compute", "monitoring", "itsm", "procedure",
            "read-only", "honesty", "history", "virtualization"} <= areas


def test_l3_facts_exist_in_synthetic_data():
    text = corpus()
    for item in json.loads((SETS / "l3.json").read_text())["questions"]:
        if item.get("live") is False:
            continue  # boundary questions: the facts are the Watcher's own words, not data
        for group in item["facts"]:
            assert any(a.lower() in text for a in group), f"{item['q']}: none of {group} is in the simulator data"


@pytest.mark.parametrize("path", SET_FILES, ids=lambda p: p.name)
def test_required_systems_are_real_tools(path, monkeypatch, tmp_path):
    data = json.loads(path.read_text())
    monkeypatch.setattr(get_settings(), "integrations_dir", str(tmp_path))
    for k, v in (data.get("env") or {}).items():
        monkeypatch.setattr(get_settings(), k.removeprefix("MAMBA_").lower(), v)
    integrations.reload()
    try:
        names = [t["function"]["name"] for t in active_tools()]
    finally:
        integrations.reload()
    for item in data["questions"]:
        for prefix in item.get("tools_any", []):
            assert any(n.startswith(prefix) for n in names), f"{item['q']}: no tool starts with {prefix}"


@pytest.fixture
def scripted(monkeypatch, tmp_path):
    """evals.one with a scripted model and the template simulator on."""
    import respx

    from app import evals
    from app.config import LLMClient
    from app.engine.reasoning import Reasoner
    from tests.test_agent import URL

    class Scripted(Reasoner):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            self.llm = LLMClient(provider="openai_compat", base_url="http://llm:8000/v1", model="m")

    monkeypatch.setattr(evals, "Reasoner", Scripted)
    monkeypatch.setattr(get_settings(), "integrations_dir", str(tmp_path))
    monkeypatch.setattr(get_settings(), "integrations_sim", "inproc")
    integrations.reload()
    with respx.mock(assert_all_called=False) as mock:
        yield lambda script: mock.post(URL).mock(side_effect=script)
    integrations.reload()


ITEM = {"q": "Which F5 pool members are down?", "facts": [["10.10.20.16"]], "tools_any": ["x_f5"]}


async def test_eval_passes_when_the_right_system_was_asked(scripted):
    from app.evals import one
    from tests.test_agent import Script, calls, sse, text

    scripted(Script(sse(calls(("x_f5_pool_members", {"pool": "~Common~web_pool"}))),
                    sse(text("10.10.20.16:443 in web_pool is down [L1]."))))
    res = await one(ITEM)
    assert res["pass"], res
    assert "x_f5_pool_members" in res["called"]


async def test_eval_fails_a_right_sounding_guess_from_the_wrong_system(scripted):
    from app.evals import one
    from tests.test_agent import Script, calls, sse, text

    scripted(Script(sse(calls(("critical_alerts_panel", {}))),
                    sse(text("10.10.20.16 is down, I think [L1]."))))
    res = await one(ITEM)
    assert not res["pass"] and res["wrong"] == ["asked none of: x_f5"], res


async def test_warm_demo_fills_a_fresh_database():
    """A run on an empty database must still have docs, alerts, history and gaps to reason over."""
    from sqlmodel import func, select

    from app.db import session_scope
    from app.evals import warm_demo
    from app.models import Alert, DocChunk, KnowledgeGap, PastIncident

    done = await warm_demo()
    assert {"history", "gaps", "aci_critical", "smb_index"} <= set(done)
    async with session_scope() as s:
        for model in (DocChunk, Alert, PastIncident, KnowledgeGap):
            assert (await s.exec(select(func.count()).select_from(model))).one() > 0, model.__name__
    assert await warm_demo()  # safe to repeat


async def test_each_question_sees_the_simulator_story_at_the_same_age(monkeypatch):
    from app import evals
    from app.connectors import fixtures

    old = fixtures._EPOCH
    monkeypatch.setattr(fixtures, "_EPOCH", old.replace(year=old.year - 1))
    monkeypatch.setattr(evals, "Reasoner", None)  # stop right after the clock is reset
    with pytest.raises(TypeError):
        await evals.one({"q": "x"})
    assert fixtures._EPOCH >= old
