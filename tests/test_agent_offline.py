"""Tests for the offline deterministic agent (src/dsa/agent/offline.py,
src/dsa/agent/agent.py). This whole module forces ANTHROPIC_API_KEY unset
via an autouse fixture, so these tests can never reach a real LLM
regardless of the host shell's actual environment.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from dsa.agent.agent import Agent
from dsa.index.frame_index import FrameIndex
from dsa.pipeline import Pipeline

REPO_ROOT = Path(__file__).resolve().parents[1]
NIGHT_PATROL = REPO_ROOT / "data" / "scenarios" / "night_patrol.json"


@pytest.fixture(autouse=True)
def _no_real_llm(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)


@pytest.fixture(scope="module")
def index(tmp_path_factory: pytest.TempPathFactory) -> FrameIndex:
    tmp = tmp_path_factory.mktemp("agent_offline_db")
    db_path = tmp / "run.db"
    Pipeline(NIGHT_PATROL, db_path, log_path=tmp / "events.log").run()
    idx = FrameIndex(db_path)
    yield idx
    idx.close()


@pytest.fixture
def agent(index: FrameIndex) -> Agent:
    return Agent(index)


# -- auto-offline with no key, no force_offline flag needed -----------------


def test_agent_auto_selects_offline_when_no_api_key(index: FrameIndex) -> None:
    a = Agent(index)  # no force_offline=True -- relies purely on the missing env var
    assert a.offline is True


# -- 8-10 example questions --------------------------------------------------


def test_suspicious_activity_last_night_excludes_daytime_loiterer(agent: Agent) -> None:
    response = agent.ask("Any suspicious activity last night?")
    assert "12:10:00" not in response.answer
    assert "00:0" in response.answer or "Main Gate" in response.answer
    assert "03:00:00" in response.answer


def test_suspicious_activity_separates_security_from_system_alerts(agent: Agent) -> None:
    """The battery-critical alert (22:00:00) falls inside the same night
    window as the real security alerts but must be reported in its own
    "System:" sentence, not folded into "security alert(s)" alongside
    loitering/trespassing/unknown-vehicle."""
    response = agent.ask("Any suspicious activity last night?")
    assert "security alert(s) were raised" in response.answer
    assert "System:" in response.answer
    system_sentence = response.answer.split("System:")[1]
    assert "battery critical" in system_sentence.lower()
    security_sentence = response.answer.split("security alert(s) were raised:")[1].split("Notable activity:")[0]
    assert "battery" not in security_sentence.lower()


def test_show_all_truck_events(agent: Agent) -> None:
    response = agent.ask("show all truck events")
    assert "12:00:00" in response.answer and "16:30:00" in response.answer
    assert "query_events" in response.tool_calls


def test_how_many_vehicles(agent: Agent) -> None:
    response = agent.ask("how many vehicle detections are there?")
    assert "count_by_label" in response.tool_calls
    assert any(c.isdigit() for c in response.answer)


def test_what_alerts_were_raised(agent: Agent) -> None:
    response = agent.ask("what alerts were raised?")
    assert "repeat_vehicle_entry" in response.answer or "Blue Ford F150" in response.answer
    assert "get_alerts" in response.tool_calls


def test_critical_alerts_only(agent: Agent) -> None:
    response = agent.ask("show critical alerts")
    assert "Restricted Zone" in response.answer
    assert "[WARNING]" not in response.answer  # the warning-tier alerts must be excluded


def test_summarize_the_day(agent: Agent) -> None:
    response = agent.ask("summarize the day")
    assert "Blue Ford F150" in response.answer
    assert "summarize_day" in response.tool_calls


def test_summarize_shortcut_separates_security_from_system_alerts(index: FrameIndex) -> None:
    response = Agent(index).summarize()
    assert "security alert(s) were raised" in response.answer
    assert "System:" in response.answer
    assert "battery critical" in response.answer.split("System:")[1].lower()


def test_events_between_explicit_times(agent: Agent) -> None:
    response = agent.ask("show events between 00:00 and 01:00")
    assert "00:01:00" in response.answer
    assert "12:10:00" not in response.answer


def test_what_happened_at_a_specific_time(agent: Agent) -> None:
    response = agent.ask("what happened at 12:00?")
    assert "Garage" in response.answer


def test_where_is_the_white_van(agent: Agent) -> None:
    response = agent.ask("where is the white van?")
    assert "White van" in response.answer
    assert "Loading Dock" in response.answer


def test_garbage_input_falls_back_gracefully(agent: Agent) -> None:
    response = agent.ask("asdkjfh qwoeiuhi zzxcv")
    assert "not sure how to answer" in response.answer.lower()
    assert response.tool_calls == []


def test_unrecognized_object_noun_does_not_dump_everything(agent: Agent) -> None:
    """A real bug this fix addresses: "show the helicopter events" used
    to fall through to an unfiltered query_events call (since "helicopter"
    isn't in vocab.yaml, no label slot was extracted) and dump all 16
    detections in the index instead of saying it didn't recognize the
    object."""
    response = agent.ask("show the helicopter events")
    assert "helicopter" in response.answer.lower()
    assert "don't recognize that object" in response.answer.lower()
    assert "Known objects:" in response.answer
    assert response.tool_calls == []


def test_another_unrecognized_object_noun(agent: Agent) -> None:
    response = agent.ask("show all dragon events")
    assert "dragon" in response.answer.lower()
    assert "don't recognize that object" in response.answer.lower()
    assert response.tool_calls == []


def test_show_events_with_no_filter_asks_for_one_instead_of_everything(agent: Agent) -> None:
    response = agent.ask("show events")
    assert "no filter recognized" in response.answer.lower()
    assert "which object, zone, or time" in response.answer.lower()
    assert response.tool_calls == []


def test_show_the_van_events_uses_full_description(agent: Agent) -> None:
    """Another real bug this fix addresses: the offline formatter printed
    "White delivering at Loading Dock" (dropping "van") because it
    re-derived TrackedEntity.description()'s fallback chain instead of
    reusing it, and got the condition wrong. Now reuses description()
    directly."""
    response = agent.ask("show the van events")
    assert "White van delivering at Loading Dock" in response.answer
    assert "White delivering" not in response.answer


def test_consecutive_detections_collapse_into_a_range(agent: Agent) -> None:
    """The four separate 00:01:00-00:04:00 loitering sightings (frames
    2-5) must collapse into one range line, not four near-identical
    lines."""
    response = agent.ask("show events between 00:00 and 01:00")
    assert "Person loitering at Main Gate 00:01:00-00:04:00, frames 2-5" in response.answer




# -- follow-up resolution ("it") ---------------------------------------------


def test_followup_it_resolves_single_entity_leaving_time(agent: Agent) -> None:
    agent.ask("show all truck events")
    response = agent.ask("when did it leave?")
    assert "12:02:00" in response.answer
    assert "frame 32" in response.answer


def test_followup_ambiguous_multiple_entities_answers_for_all(agent: Agent) -> None:
    agent.ask("show all vehicle events")
    response = agent.ask("when did it leave?")
    assert "12:02:00" in response.answer  # F150's leaving time
    assert "White van" in response.answer
    assert "Multiple entities matched" in response.answer


def test_followup_person_has_no_stable_identity_honest_answer(agent: Agent) -> None:
    agent.ask("show all person events")
    response = agent.ask("when did it leave?")
    assert "no stable identity" in response.answer.lower()


def test_followup_with_no_prior_query_is_honest(index: FrameIndex) -> None:
    fresh_agent = Agent(index)
    response = fresh_agent.ask("when did it leave?")
    assert "don't know which entity" in response.answer.lower()


# -- empty-result / unknown-entity honesty -----------------------------------


def test_empty_result_is_honest_not_fabricated(agent: Agent) -> None:
    # "sedan" is a recognized vocab term (so it actually becomes a query
    # filter) but never appears in night_patrol.json -- a genuine zero
    # match, not an unrecognized word that would leave the query unfiltered.
    response = agent.ask("show all sedan events")
    assert "no matching events were found" in response.answer.lower()


def test_unknown_entity_reference_is_honest(agent: Agent) -> None:
    # "sedan" resolves to no tracked entity either -- an honest "I don't
    # know which entity you mean," not a fabricated location.
    response = agent.ask("where is the sedan?")
    assert "don't know which entity" in response.answer.lower()


# -- grounding: offline answers only ever cite real data ---------------------


def test_offline_answer_cites_real_frame_and_timestamp(agent: Agent) -> None:
    response = agent.ask("show all truck events")
    assert "frame 30" in response.answer
    assert "12:00:00" in response.answer
    assert response.grounded is True
