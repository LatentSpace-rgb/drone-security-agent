"""Online agent (Part 8): LangChain + ChatAnthropic tool-calling agent
around the same tools.py functions the offline path uses.

LangChain is imported lazily -- only inside the functions below, never at
module import time -- so `import dsa.agent` (and offline-only usage)
never requires `langchain`/`langchain-anthropic` to be importable at all.

**Unverified without a real `ANTHROPIC_API_KEY`**: no key is available in
this development environment, so this module is written correctly
against langchain==1.5.2/langchain-anthropic==1.7.12's documented
`langchain.agents.create_agent` tool-calling API (confirmed interactively
against the installed version -- the older `create_tool_calling_agent`/
`AgentExecutor` API from pre-1.0 LangChain no longer exists in this
version) and exercised by tests via a scripted fake chat model (see
tests/test_agent_online.py), but has never actually called a real model.
Treat it as structurally complete, not proven, until run with a key.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from dsa.agent import tools
from dsa.agent.config import AgentConfig
from dsa.index.frame_index import FrameIndex

DEFAULT_SYSTEM_PROMPT_PATH = Path(__file__).resolve().parents[3] / "prompts" / "agent_system.md"

_TIMESTAMP_RE = re.compile(r"\b([01]\d|2[0-3]):[0-5]\d:[0-5]\d\b")
_FRAME_ID_RE = re.compile(r"\bframe(?:_id)?s?\s+#?(\d+)\b", re.IGNORECASE)


class OnlineInitError(Exception):
    """Raised when the online agent fails to construct (bad/missing
    dependency, bad config, etc.) -- caught by Agent, which falls back to
    offline mode with a visible warning. Never raised from a failed
    network call; LangChain/Anthropic errors during an actual `.ask()`
    are not caught here and propagate, since by that point the offline
    fallback has already been chosen or not."""


def _make_tools(index: FrameIndex, max_results: int):
    """Wrap tools.py's plain functions as LangChain tools, closed over
    `index`/`max_results` so the LLM only ever supplies the *question-
    specific* arguments (time range, label, entity, ...), never raw SQL
    or a FrameIndex handle. Each tool returns a JSON string (not a raw
    dict) so both the model and the grounding check in `answer_online`
    see exactly the same bounded, serialized content.
    """
    from langchain_core.tools import tool

    @tool
    def query_events(
        start: str | None = None,
        end: str | None = None,
        label: str | None = None,
        activity: str | None = None,
        zone: str | None = None,
        text: str | None = None,
    ) -> str:
        """Find sighted detections (frames) by time range, label (e.g.
        "truck", "van", "person" -- resolved semantically, not an exact
        column match), activity, zone, or free-text search."""
        return json.dumps(
            tools.query_events(index, start, end, label, activity, zone, text, max_results=max_results), default=str
        )

    @tool
    def count_by_label() -> str:
        """Count recorded detections per label."""
        return json.dumps(tools.count_by_label(index), default=str)

    @tool
    def get_alerts(severity: str | None = None, start: str | None = None, end: str | None = None) -> str:
        """List raised alerts, optionally filtered by severity (info/
        warning/critical) and/or time range."""
        return json.dumps(tools.get_alerts(index, severity, start, end, max_results=max_results), default=str)

    @tool
    def get_entity_history(entity: str) -> str:
        """Look up a tracked entity's visit/activity history, by numeric
        entity_id or by description (e.g. "the truck", "blue ford f150").
        """
        resolved: int | str = int(entity) if entity.isdigit() else entity
        return json.dumps(tools.get_entity_history(index, resolved, max_results=max_results), default=str)

    @tool
    def summarize_day() -> str:
        """Get a structured summary of the whole day/run: tracked
        vehicles, notable episodes, and alerts."""
        return json.dumps(tools.summarize_day(index), default=str)

    return [query_events, count_by_label, get_alerts, get_entity_history, summarize_day]


def _load_system_prompt() -> str:
    return DEFAULT_SYSTEM_PROMPT_PATH.read_text(encoding="utf-8")


def build_online_agent(cfg: AgentConfig, index: FrameIndex):
    """Constructs the ChatAnthropic model + langchain.agents.create_agent
    tool-calling graph. Raises OnlineInitError on any failure (missing
    package, bad config, ...) so Agent can fall back to offline cleanly.
    """
    try:
        from langchain.agents import create_agent
        from langchain_anthropic import ChatAnthropic
    except ImportError as exc:
        raise OnlineInitError(f"langchain/langchain-anthropic not importable: {exc}") from exc

    try:
        model = ChatAnthropic(model=cfg.model, temperature=cfg.temperature, max_tokens=cfg.max_tokens)
        agent_tools = _make_tools(index, cfg.max_tool_results)
        system_prompt = _load_system_prompt()
        return create_agent(model, tools=agent_tools, system_prompt=system_prompt)
    except Exception as exc:  # noqa: BLE001 -- any construction failure should fall back, not crash
        raise OnlineInitError(f"failed to construct online agent: {exc}") from exc


def _allowed_citations(tool_messages_content: list[str]) -> tuple[set[str], set[str]]:
    """Every timestamp/frame_id actually present in this turn's tool
    results -- the only citations an answer is allowed to make."""
    timestamps: set[str] = set()
    frame_ids: set[str] = set()
    for content in tool_messages_content:
        for m in _TIMESTAMP_RE.finditer(content):
            timestamps.add(m.group(0))
        for m in re.finditer(r'"frame_id":\s*(\d+)', content):
            frame_ids.add(m.group(1))
    return timestamps, frame_ids


def _check_grounding(answer: str, tool_messages_content: list[str]) -> bool:
    """True if every timestamp/frame-id citation in `answer` actually
    appeared in this turn's tool results. Used to append a visible
    warning to an answer that cites something no tool actually returned
    -- the model hallucinating a frame/time, not necessarily lying about
    there being no match at all.
    """
    allowed_timestamps, allowed_frame_ids = _allowed_citations(tool_messages_content)
    for m in _TIMESTAMP_RE.finditer(answer):
        if m.group(0) not in allowed_timestamps:
            return False
    for m in _FRAME_ID_RE.finditer(answer):
        if m.group(1) not in allowed_frame_ids:
            return False
    return True


def answer_online(agent_graph, question: str, history: list[tuple[str, str]]) -> tuple[str, list[str], bool]:
    """Runs one turn through the compiled tool-calling graph. Returns
    (answer_text, tool_names_called, grounded). Prior turns are replayed
    as plain user/assistant messages (no checkpointer) so the model can
    resolve "it"/"that" itself from conversation context.
    """
    from langchain_core.messages import AIMessage, ToolMessage

    messages: list[dict[str, str]] = []
    for prior_question, prior_answer in history:
        messages.append({"role": "user", "content": prior_question})
        messages.append({"role": "assistant", "content": prior_answer})
    messages.append({"role": "user", "content": question})

    result = agent_graph.invoke({"messages": messages})
    result_messages = result["messages"]

    tool_names: list[str] = []
    tool_contents: list[str] = []
    for m in result_messages:
        if isinstance(m, AIMessage) and m.tool_calls:
            tool_names.extend(tc["name"] for tc in m.tool_calls)
        if isinstance(m, ToolMessage):
            tool_contents.append(str(m.content))

    final = result_messages[-1]
    answer = str(final.content) if final.content else "I don't have an answer for that."
    grounded = _check_grounding(answer, tool_contents)
    if not grounded:
        answer += (
            " [WARNING: this answer may cite a frame id or timestamp that was not "
            "actually present in this turn's tool results -- verify independently.]"
        )
    return answer, tool_names, grounded
