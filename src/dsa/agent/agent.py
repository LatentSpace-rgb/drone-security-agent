"""The public Agent (Part 8): one `.ask(question)` entry point that picks
offline (default, fully tested, no network) or online (LangChain +
ChatAnthropic, only when `ANTHROPIC_API_KEY` is set and construction
actually succeeds) and holds the conversation state across turns.
"""
from __future__ import annotations

import os
import warnings
from dataclasses import dataclass, field
from pathlib import Path

from dsa.agent.config import AgentConfig, IntentsConfig, VocabTerms, load_agent_config, load_intents_config, load_vocab_terms
from dsa.agent.offline import ConversationState, answer_offline
from dsa.index.frame_index import FrameIndex


@dataclass
class AgentResponse:
    """One answer: the text, which tools were called (for transparency/
    testing), and whether it's "grounded" (cites only data a tool
    actually returned, or explicitly says nothing matched)."""

    answer: str
    tool_calls: list[str] = field(default_factory=list)
    grounded: bool = True
    offline: bool = True


class Agent:
    """Construct one `Agent` per database/session; call `.ask()` as many
    times as you like -- conversation state (last referenced entities,
    bounded history) persists across calls on the same instance.
    """

    def __init__(
        self,
        index: FrameIndex,
        config_path: Path | None = None,
        intents_path: Path | None = None,
        force_offline: bool = False,
    ) -> None:
        self._index = index
        self._cfg: AgentConfig = load_agent_config(config_path)
        self._intents: IntentsConfig = load_intents_config(intents_path)
        self._vocab: VocabTerms = load_vocab_terms()
        self._state = ConversationState()
        self._offline = True
        self._online_graph = None

        if not force_offline and os.environ.get("ANTHROPIC_API_KEY"):
            try:
                from dsa.agent.online import build_online_agent

                self._online_graph = build_online_agent(self._cfg, index)
                self._offline = False
            except Exception as exc:  # noqa: BLE001 -- any init failure falls back to offline
                warnings.warn(f"Online agent init failed ({exc}); falling back to offline mode.", stacklevel=2)
                self._offline = True

    @property
    def offline(self) -> bool:
        return self._offline

    def ask(self, question: str) -> AgentResponse:
        if self._offline:
            response = answer_offline(question, self._index, self._state, self._cfg, self._intents, self._vocab)
            result = AgentResponse(answer=response.answer, tool_calls=response.tool_calls, grounded=response.grounded, offline=True)
        else:
            from dsa.agent.online import answer_online

            answer, tool_names, grounded = answer_online(self._online_graph, question, self._state.history)
            result = AgentResponse(answer=answer, tool_calls=tool_names, grounded=grounded, offline=False)

        self._state.record(question, result.answer, self._cfg.max_history_turns)
        return result

    def summarize(self) -> AgentResponse:
        """Direct shortcut for the "video summary" (`dsa summarize`),
        bypassing intent classification entirely -- the intent is already
        known."""
        if self._offline:
            from dsa.agent import tools
            from dsa.agent.config import load_alert_categories
            from dsa.agent.offline import format_day_summary

            result = tools.summarize_day(self._index)
            categories = load_alert_categories()
            response = AgentResponse(
                answer=format_day_summary(result, categories), tool_calls=["summarize_day"], offline=True
            )
        else:
            response = self.ask("Summarize the day's activity, including any alerts and notable episodes.")
        self._state.record("<summarize>", response.answer, self._cfg.max_history_turns)
        return response
