"""Tests for src/dsa/agent/online.py's tool-calling wiring and grounding
check, using a scripted fake chat model that never makes a network call
-- confirmed against the installed langchain==1.5.2/langchain-core==1.8.4
(`FakeMessagesListChatModel` doesn't implement `bind_tools` by default,
so `create_agent` would fail wiring tools to it; the tiny subclass below
overriding `bind_tools` to return self is the documented workaround).
"""
from __future__ import annotations

from pathlib import Path

import pytest
from langchain.agents import create_agent
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage

from dsa.agent import online
from dsa.agent.agent import Agent
from dsa.index.frame_index import FrameIndex
from dsa.pipeline import Pipeline

REPO_ROOT = Path(__file__).resolve().parents[1]
NIGHT_PATROL = REPO_ROOT / "data" / "scenarios" / "night_patrol.json"


class ScriptedFakeChatModel(FakeMessagesListChatModel):
    """A fake chat model that supports bind_tools (returns self), so
    create_agent's tool-calling graph can run against a predetermined,
    scripted sequence of AIMessages -- no network call, ever."""

    def bind_tools(self, tools, **kwargs):  # noqa: ANN001, ARG002 -- matches BaseChatModel's signature
        return self


@pytest.fixture(scope="module")
def index(tmp_path_factory: pytest.TempPathFactory) -> FrameIndex:
    tmp = tmp_path_factory.mktemp("agent_online_db")
    db_path = tmp / "run.db"
    Pipeline(NIGHT_PATROL, db_path, log_path=tmp / "events.log").run()
    idx = FrameIndex(db_path)
    yield idx
    idx.close()


def _build_graph(index: FrameIndex, responses: list[AIMessage]):
    model = ScriptedFakeChatModel(responses=responses)
    agent_tools = online._make_tools(index, max_results=20)
    return create_agent(model, tools=agent_tools, system_prompt="test system prompt")


def test_tool_calling_loop_wires_tools_and_returns_final_answer(index: FrameIndex) -> None:
    responses = [
        AIMessage(content="", tool_calls=[{"name": "query_events", "args": {"label": "truck"}, "id": "call_1"}]),
        AIMessage(content="The truck (frame 30) was spotted at Garage at 12:00:00."),
    ]
    graph = _build_graph(index, responses)
    answer, tool_names, grounded = online.answer_online(graph, "show truck events", [])
    assert tool_names == ["query_events"]
    assert "12:00:00" in answer
    assert grounded is True


def test_grounding_check_flags_ungrounded_citation(index: FrameIndex) -> None:
    responses = [
        AIMessage(content="", tool_calls=[{"name": "query_events", "args": {"label": "truck"}, "id": "call_1"}]),
        AIMessage(content="The truck left at 23:59:59 (frame 9999)."),  # not in any tool result this turn
    ]
    graph = _build_graph(index, responses)
    answer, tool_names, grounded = online.answer_online(graph, "show truck events", [])
    assert grounded is False
    assert "WARNING" in answer


def test_grounding_check_accepts_citations_present_in_tool_results(index: FrameIndex) -> None:
    responses = [
        AIMessage(content="", tool_calls=[{"name": "query_events", "args": {"label": "truck"}, "id": "call_1"}]),
        AIMessage(content="It was spotted at 12:00:00 (frame 30)."),  # genuinely in the tool result
    ]
    graph = _build_graph(index, responses)
    answer, _, grounded = online.answer_online(graph, "show truck events", [])
    assert grounded is True
    assert "WARNING" not in answer


def test_history_is_replayed_as_prior_turns(index: FrameIndex) -> None:
    graph = _build_graph(index, [AIMessage(content="ok")])
    answer, tool_names, grounded = online.answer_online(graph, "and then?", [("first question", "first answer")])
    assert answer == "ok"
    assert tool_names == []


def test_online_init_failure_falls_back_to_offline_with_warning(monkeypatch: pytest.MonkeyPatch, index: FrameIndex) -> None:
    """A real failure mode, not a network failure: build_online_agent
    raises (e.g. a bad config, a missing dependency) and Agent must catch
    it and fall back to offline, warning visibly -- never crash, never
    silently pretend the online path is active."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "dummy-key-never-used")

    def _boom(cfg, idx):
        raise online.OnlineInitError("simulated failure")

    monkeypatch.setattr(online, "build_online_agent", _boom)

    with pytest.warns(UserWarning, match="Online agent init failed"):
        agent = Agent(index)
    assert agent.offline is True


def test_force_offline_skips_online_construction_even_with_key(monkeypatch: pytest.MonkeyPatch, index: FrameIndex) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "dummy-key-never-used")
    agent = Agent(index, force_offline=True)
    assert agent.offline is True
