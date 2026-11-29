"""Deterministic protocol tests; ordinary pytest never calls a real API."""
import json
from dataclasses import replace
from pathlib import Path

import pytest
import pretty_midi

from jammate.contracts import PlanError, load_input_event
from jammate.contracts.adapters import from_text, from_system
from jammate.generate.harmony import harmony_cycle
from jammate.instruments import ADDED_INSTRUMENTS
from jammate.interaction import Interaction, Layer, Motif
from jammate.music import Key, Note
from jammate.orchestration.agent import RuleAgent
from jammate.orchestration.llm import LLMAgent, ModelReply, OpenAIProvider, ProviderFailure, build_context, decision_schema
from jammate.orchestration.llm_config import LLMConfig, LLMConfigurationError
from jammate.orchestration.manager import StateManager
from jammate.orchestration.offline import OfflineRuntime, prepare_plan
from jammate.orchestration.decision_gate import should_execute
from jammate.orchestration.explicit_request import compile_jev_request
from jammate.orchestration.jev_hybrid import JevHybridAgent
from jammate.orchestration.tempo_intent import compile_jev_tempo
from jammate.orchestration.transitions import project
from jammate.render.midi_out import to_pretty_midi
from jammate.render.soundfont import bank_zero_programs
from jammate.state import JamState

ROOT = Path(__file__).resolve().parents[1]
SECRET = "test-only-secret-never-a-real-key"


def action(name="BUILD", scope="drums", **params):
    return {"action": name, "scope": scope, "strength": .4, "parameters": params or ({"duration_bars": 4} if name in {"BUILD", "SIMPLIFY"} else {})}


def decision(**changes):
    return {"strategy": "FOLLOW", "valid_for_bars": 4, "preserve": ["tempo", "key", "layer:bass", "layer:keys"],
            "actions": [action()], "transport": {"playing": None, "tempo_bpm": None}, "reason": "只增强鼓", "unresolved": [], **changes}


class FakeProvider:
    def __init__(self, *replies, callback=None):
        self.replies = list(replies)
        self.calls = []
        self.callback = callback

    def complete(self, messages, schema, timeout_s):
        self.calls.append(json.loads(json.dumps({"messages": messages, "schema": schema, "timeout": timeout_s})))
        if self.callback:
            self.callback()
        result = self.replies.pop(0)
        if isinstance(result, Exception):
            raise result
        return ModelReply(result if isinstance(result, str) else json.dumps(result, ensure_ascii=False), "fake-model", {"input_tokens": 100, "output_tokens": 50})


def setup(*replies, **state_kwargs):
    m = StateManager(JamState(session_id="jam_demo", tempo_bpm=100, **state_kwargs))
    events = m.ingest([from_text("不要加速，让鼓像是在推着大家前进，和弦与贝斯照旧。", session_id="jam_demo", event_id="e1")])
    fake = FakeProvider(*replies)
    return m, events, LLMAgent(LLMConfig(SECRET), provider=fake), fake


def test_llm_is_primary_not_a_keyword_preparser(monkeypatch):
    m, events, agent, fake = setup(decision())
    monkeypatch.setattr(RuleAgent, "decide", lambda *a, **k: pytest.fail("rule parser must not run"))
    plan = agent.decide(events, m.state, plan_id="p1")
    assert plan.actions[0]["action"] == "BUILD" and agent.last_trace["source"] == "llm"
    assert plan.based_on_state_version == 1 and plan.to_dict()["trigger_event_ids"] == ["e1"]
    assert events[0].payload["text"] in fake.calls[0]["messages"][1]["content"]
    assert SECRET not in json.dumps(fake.calls) + json.dumps(agent.last_trace)
    m.stage(plan)
    OfflineRuntime(sample_rate=8000).execute(m, plan)
    assert m.state.layer("drums").level == pytest.approx(.7)
    assert m.state.layer("bass").level == .5 and m.state.tempo_bpm == 100


def test_optional_model_reply_trace_redacts_credentials():
    m, events, agent, _ = setup(f"bad reply {SECRET}", decision())
    agent.capture_replies = True
    agent.decide(events, m.state)
    rejected, accepted = agent.last_trace["attempts"]
    assert rejected["reply"] == "bad reply [redacted]"
    assert rejected["status"] == "invalid_output"
    assert json.loads(accepted["reply"])["reason"] == "只增强鼓"


@pytest.mark.parametrize("command,invalid_chord,protected_part", [
    ("只换第二个和弦为 Am7，同时吉他加些空间感", "min", None),
    ("吉他加些空间感，同时只把第二个和弦改为 Am7", "min7", "layer:bass"),
])
def test_exact_chord_in_compound_request_retries_an_unplayable_plan(command, invalid_chord, protected_part):
    state = JamState(session_id="chord-test", key=Key(0, "major"), tempo_bpm=110, playing=True, auto_harmony=True)
    events = [from_text(command, session_id=state.session_id)]
    preserve = ["tempo", "key", "groove", "layer:drums"]

    def change(quality, preserve):
        return decision(preserve=preserve, actions=[action("SET_PROGRESSION", "band", chords=[
            {"offset": 0, "quality": "maj"}, {"offset": 9, "quality": quality},
            {"offset": 9, "quality": "min"}, {"offset": 5, "quality": "maj"},
        ])], reason="只替换第二个和弦。", unresolved=["目前无法单独调整吉他混响。"])

    first_preserve = preserve + [protected_part] if protected_part else preserve
    provider = FakeProvider(change(invalid_chord, first_preserve), change("min7", preserve))
    agent = LLMAgent(LLMConfig(SECRET), provider=provider, execution_validator=project)
    plan = agent.decide(events, state)
    assert [attempt["status"] for attempt in agent.last_trace["attempts"]] == ["invalid_output", "accepted"]
    assert "C → Am7 → Am → F" in provider.calls[0]["messages"][0]["content"]
    assert [chord.name for chord in harmony_cycle(project(state, plan))] == ["C", "Am7", "Am", "F"]
    assert prepare_plan(state, plan).tempo_bpm == 110 and should_execute(state, plan)
    assert plan.to_dict()["unresolved"] == ["目前无法单独调整吉他混响。"]


def test_model_cannot_drop_a_named_bpm_when_the_optional_bass_change_is_unavailable():
    state = JamState(session_id="drums-only", tempo_bpm=90, playing=True, auto_harmony=False,
                     layers=(Layer("drums"), Layer("bass", active=False), Layer("keys", active=False),
                             Layer("lead", active=False)))
    events = [from_text("改到 110 BPM，bass 更弹性一点，但不要改旋律。", session_id=state.session_id)]
    reason = "现在只有鼓，贝斯尚未加入。"
    provider = FakeProvider(
        decision(actions=[], preserve=["tempo", "layer:lead"], reason=reason, unresolved=[reason]),
        decision(actions=[], preserve=["layer:lead"], transport={"playing": None, "tempo_bpm": 110},
                 reason="速度改到 110 BPM。", unresolved=[reason]),
    )
    agent = LLMAgent(LLMConfig(SECRET), provider=provider, execution_validator=project)
    plan = agent.decide(events, state)
    assert [attempt["status"] for attempt in agent.last_trace["attempts"]] == ["invalid_output", "accepted"]
    assert "110 BPM" in provider.calls[0]["messages"][0]["content"]
    target = project(state, plan)
    assert target.tempo_bpm == 110 and target.layers == state.layers and should_execute(state, plan)


def test_schema_requires_every_branch_field_and_has_no_backend_notes():
    def check(schema):
        if schema.get("type") == "object":
            assert schema["additionalProperties"] is False
            assert set(schema["required"]) == set(schema["properties"])
            assert "notes" not in schema["properties"]
        for value in schema.values():
            if isinstance(value, dict):
                check(value)
            elif isinstance(value, list):
                for child in value:
                    if isinstance(child, dict):
                        check(child)
    check(decision_schema())
    check(decision_schema(mrt2_style_enabled=True))


def test_live_mrt2_style_does_not_get_reduced_to_texture_only():
    initial = JamState(session_id="style-turn", key=None, auto_harmony=False, beats_per_bar=2, style="solo drum groove",
                       layers=(Layer("drums"), Layer("bass", active=False), Layer("keys", active=False),
                               Layer("lead", active=False)))
    manager = StateManager(initial)
    events = manager.ingest((from_text("把鼓点换成 lo-fi hip hop 风格，保留速度和拍号，只要鼓。",
                                      session_id=initial.session_id),))
    preserve = ["tempo", "key", "groove", "layer:drums", "layer:bass", "layer:keys", "layer:lead"]
    omitted = decision(actions=[action("SET_TEXTURE", "band", scale="default", drums="sparse",
                                       bass="default", keys="default")], preserve=["tempo", "key"])
    answer = decision(actions=[], style="lo-fi hip hop", preserve=preserve)
    provider = FakeProvider(omitted, answer)
    agent = LLMAgent(LLMConfig(SECRET), provider=provider, fallback="error", mrt2_style_enabled=True)
    plan = agent.decide(events, manager.state)
    assert provider.calls[0]["schema"]["properties"]["style"]["type"] == ["string", "null"]
    assert agent.last_trace["attempts"][0]["status"] == "invalid_output"
    assert plan.to_dict()["style"] == "lo-fi hip hop"
    assert manager.state.style == initial.style
    assert manager.stage(plan)
    OfflineRuntime(sample_rate=8000).execute(manager, plan)
    assert manager.state.style == "lo-fi hip hop"
    assert manager.state.tempo_bpm == initial.tempo_bpm and manager.state.beats_per_bar == 2
    assert manager.state.layers == initial.layers and manager.state.key is None


def test_live_mrt2_drum_density_edit_preserves_genre_when_requested():
    initial = JamState(session_id="style-turn", style="hard rock")
    manager = StateManager(initial)
    events = manager.ingest((from_text("鼓少一点，别改成其他风格。", session_id=initial.session_id),))
    edit = decision(actions=[action("SIMPLIFY", "drums")], reason="鼓点减薄")
    provider = FakeProvider({**edit, "style": "lo-fi hip hop"}, edit)
    agent = LLMAgent(LLMConfig(SECRET), provider=provider, fallback="error", mrt2_style_enabled=True)
    plan = agent.decide(events, manager.state)
    assert agent.last_trace["attempts"][0]["status"] == "invalid_output"
    assert "style" not in plan.to_dict()


def test_current_turn_follows_history_and_preserve_choices_match_state():
    m, events, _, _ = setup()
    context = build_context(events, m.state, "p1")
    assert list(context)[-1] == "events"
    schema = decision_schema(m.state, "p1")
    assert "band" not in schema["properties"]["preserve"]["items"]["enum"]
    assert not any(x.startswith("motif:") for x in schema["properties"]["preserve"]["items"]["enum"])
    names = [b["properties"]["action"]["enum"][0] for b in schema["properties"]["actions"]["items"]["anyOf"]]
    assert "ECHO_MOTIF" not in names and "INTRODUCE_MOTIF" in names


@pytest.mark.parametrize("instrument", ["flute", "strings", "harp"])
def test_model_can_choose_and_render_an_instrument_besides_the_existing_guitar(instrument):
    fresh = JamState(session_id="instrument-selection")
    manager = StateManager(fresh.with_updates(layers=(*fresh.layers, Layer("guitar"))))
    request = from_text("再加一些乐器", session_id=fresh.session_id)
    events = manager.ingest((request,))
    before = manager.state
    duplicate = decision(actions=[action("INTRODUCE_LAYER", "guitar")])
    choice = decision(actions=[action("INTRODUCE_LAYER", instrument)],
                      preserve=["tempo", "key", "groove", "layer:keys", "layer:guitar"])
    provider = FakeProvider(duplicate, choice)
    agent = LLMAgent(LLMConfig(SECRET), provider=provider, fallback="error")
    plan = agent.decide(events, before)
    assert agent.last_trace["source"] == "llm"
    assert len(provider.calls) == 2
    context = json.loads(provider.calls[0]["messages"][1]["content"])
    assert {item["name"] for item in context["available_instruments"]} == {"flute", "strings", "harp"}
    assert manager.stage(plan)
    clip = OfflineRuntime(sample_rate=8000).execute(manager, plan)
    assert manager.state.layer(instrument).active and manager.state.layer("guitar").active
    assert manager.state.tempo_bpm == before.tempo_bpm and manager.state.key == before.key
    midi = {track.name: track for track in to_pretty_midi(clip.notes, clip.tempo_bpm).instruments}
    assert midi[instrument].program == ADDED_INSTRUMENTS[instrument].midi_program
    assert midi[instrument].notes and midi["guitar"].notes


def test_exhausted_catalogue_exposes_no_addition_action():
    fresh = JamState(session_id="full-lineup")
    state = fresh.with_updates(layers=(*fresh.layers, *(Layer(name) for name in ADDED_INSTRUMENTS)))
    events = (from_text("再加一些乐器", session_id=fresh.session_id),)
    schema = decision_schema(state, "full")
    actions = {b["properties"]["action"]["enum"][0] for b in schema["properties"]["actions"]["items"]["anyOf"]}
    assert "INTRODUCE_LAYER" not in actions
    assert not build_context(events, state, "full")["available_instruments"]
    assert JamState.from_dict(state.to_dict()) == state


@pytest.mark.parametrize("scope,existing_bass,expected", [
    ("bass", False, "gm_34"),
    ("gm_34", False, "gm_34"),
    ("bass", True, "bass"),
])
def test_level_change_on_a_named_bass_hits_the_part_that_will_play(scope, existing_bass, expected):
    state = JamState(session_id="picked-bass-level", tempo_bpm=96, beats_per_bar=2,
                     layers=(Layer("drums"), Layer("bass", active=existing_bass),
                             Layer("keys", active=False), Layer("lead", active=False)))
    events = (from_text("给一段 E 大调车库摇滚的 bass riff，音色可以脏一点", session_id=state.session_id),)
    reply = decision(preserve=["tempo", "groove", "layer:drums"], actions=[
        action("SET_KEY", "band", tonic=4, mode="major"),
        action("INTRODUCE_LAYER", "gm_34"),
        action("ADJUST_FEEL", scope, rhythm_event_id=None, level_delta=.15),
    ], style="garage rock", reason="加一段拨片贝斯，让贝斯突出一些。")
    model = FakeProvider(reply)
    agent = LLMAgent(LLMConfig(SECRET), provider=model, fallback="error",
                     soundfont_programs={34:"Picked Bass"}, mrt2_style_enabled=True)
    plan = agent.decide(events, state)
    assert plan.actions[-1]["scope"] == expected and len(model.calls) == 1
    score = prepare_plan(state,plan)
    assert any(note.instrument == "gm_34" for note in score.notes)
    target = project(state,plan)
    assert target.layer(expected).level == pytest.approx(.65)
    if not existing_bass:
        assert not target.layer("bass").active and target.layer("bass").level == .5


def test_soundfont_catalogue_is_read_from_bank_and_model_choice_keeps_the_midi_program():
    path = Path(pretty_midi.__file__).with_name("TimGM6mb.sf2")
    bank = bank_zero_programs(path)
    assert set(bank) == set(range(128))
    session = "soundfont-selection"
    m = StateManager(JamState(session_id=session))
    events = m.ingest((from_text("给这里加点吹奏呼应，选一种合适的乐器。", session_id=session),))
    pick = decision(actions=[action("INTRODUCE_LAYER", "gm_65")])
    model = FakeProvider(pick)
    agent = LLMAgent(LLMConfig(SECRET), provider=model, fallback="error", soundfont_programs=bank)
    plan = agent.decide(events, m.state)
    assert plan.actions[0]["scope"] == "gm_65"
    new_notes = prepare_plan(m.state, plan).notes
    track = next(track for track in to_pretty_midi(new_notes, m.state.tempo_bpm).instruments if track.name == "gm_65")
    assert track.program == 65 and track.notes
    with pytest.raises(ProviderFailure, match="invalid_output"):
        LLMAgent(LLMConfig(SECRET), provider=FakeProvider(pick), fallback="error",
                 max_attempts=1).decide(events, m.state)


def test_actual_renderer_preservation_failure_is_repaired_before_staging():
    m = StateManager(JamState(session_id="jam_demo", tempo_bpm=100))
    events = m.ingest([load_input_event(ROOT / "examples/input_events/rhythm.json")])
    rhythm_id = events[0].event_id
    bad = decision(actions=[action("ADJUST_FEEL", "band", rhythm_event_id=rhythm_id, level_delta=None)])
    good = decision(actions=[action("ADJUST_FEEL", "band", rhythm_event_id=rhythm_id, level_delta=None)], preserve=["tempo", "key"])
    fake = FakeProvider(bad, good)
    agent = LLMAgent(LLMConfig(SECRET), provider=fake)
    plan = agent.decide(events, m.state)
    assert len(fake.calls) == 2 and "preserved layer" in agent.last_trace["attempts"][0]["validation_error"]
    assert m.state.rhythm is None
    m.stage(plan)
    OfflineRuntime(sample_rate=8000).execute(m, plan)
    assert m.state.rhythm is not None


def test_subtle_simplification_removes_real_notes_in_sparse_accompaniment():
    result = decision(actions=[{**action("SIMPLIFY", "drums"), "strength": .2}])
    m, events, agent, _ = setup(result)
    plan = agent.decide(events, m.state)
    from jammate.orchestration.offline import prepare_plan
    baseline = RuleAgent._plan(m.state, events, "baseline", "FOLLOW", [], [], {}, 4, "baseline", [])
    old_notes, new_notes = prepare_plan(m.state, baseline).notes, prepare_plan(m.state, plan).notes
    assert len(new_notes) < len(old_notes)
    assert tuple(n for n in new_notes if n.instrument != "drums") == tuple(n for n in old_notes if n.instrument != "drums")


@pytest.mark.parametrize("bad", [
    "not JSON", "```json\n{}\n```", '{"strategy":"FOLLOW","strategy":"LISTEN"}',
    decision(actions=[action("BUILD", "guitar", duration_bars=4)]),
    decision(actions=[action("PRESERVE", notes=[60])]),
    decision(transport={"playing": None, "tempo_bpm": 120}),
    decision(actions=[action("ECHO_MOTIF", "lead", motif_id="missing")]),
    decision(preserve=["groove"], actions=[action("SIMPLIFY", "drums", duration_bars=4)]),
    decision(actions=[action(), action()]),
    decision(actions=[action(strength=float("nan"))]),
    {**decision(), "based_on_state_version": 1000},
])
def test_invalid_proposals_get_one_repair_before_staging(bad):
    m, events, agent, fake = setup(bad, decision())
    before = m.state
    plan = agent.decide(events, before, plan_id="p1")
    assert len(fake.calls) == 2 and m.state == before
    assert agent.last_trace["attempts"][0]["status"] == "invalid_output"
    assert agent.last_trace["attempts"][1]["status"] == "accepted"
    assert "original state is unchanged" in fake.calls[1]["messages"][-1]["content"]
    m.stage(plan)


@pytest.mark.parametrize("failure", ["timeout", "authentication", "rate_limit", "connection", "refusal", "incomplete_output"])
def test_network_refusal_and_quota_failures_hold_without_blind_retries(failure):
    m, events, agent, fake = setup(ProviderFailure(failure))
    plan = agent.decide(events, m.state, plan_id="p1")
    assert len(fake.calls) == 1 and not plan.actions and not plan.to_dict()["transport"]
    assert plan.to_dict()["unresolved"] == [f"llm_unavailable:{failure}"]
    assert agent.last_trace["source"] == "fallback" and agent.last_trace["fallback"] == "hold"


def test_two_invalid_replies_are_not_reported_as_a_successful_llm_plan():
    m, events, agent, fake = setup("bad", "still bad")
    plan = agent.decide(events, m.state)
    assert len(fake.calls) == 2 and not plan.actions and plan.to_dict()["unresolved"]
    assert agent.last_trace["source"] == "fallback"


def test_context_budget_never_silently_truncates_the_current_input():
    m, events, agent, fake = setup()
    agent.max_context_chars = 20
    plan = agent.decide(events, m.state)
    assert not fake.calls and "context_too_large" in plan.to_dict()["unresolved"][0]


def test_new_input_during_network_call_rejects_old_result():
    m, events, agent, fake = setup(decision())
    fake.callback = lambda: m.ingest([from_text("停止", session_id="jam_demo", event_id="e2")])
    old_snapshot = m.state
    plan = agent.decide(events, old_snapshot, plan_id="old")
    with pytest.raises(PlanError):
        m.stage(plan)
    assert m.state.state_version == 2 and m.state.layer("drums").level == .5


def test_system_stop_never_waits_for_the_model():
    m, _, agent, fake = setup()
    events = m.ingest([from_system("stop", session_id="jam_demo", event_id="stop")])
    plan = agent.decide(events, m.state)
    assert not fake.calls and plan.to_dict()["transport"] == {"playing": False}
    assert agent.last_trace["source"] == "system_control"


@pytest.mark.parametrize("state_kwargs,event", [
    ({"interaction": Interaction(user_active=True)}, "idle"),
    ({"interaction": Interaction(awaiting_user=True)}, "idle"),
    ({"playing": False}, "idle"),
])
def test_ownership_and_restart_guards_are_independent_of_prompt(state_kwargs, event):
    m = StateManager(JamState(session_id="jam_demo", tempo_bpm=100, **state_kwargs))
    fake = FakeProvider()
    agent = LLMAgent(LLMConfig(SECRET), provider=fake)
    events = m.ingest([from_system(event, session_id="jam_demo", event_id="idle", bars=2)])
    fake.replies = [decision(strategy="INITIATE", actions=[action("INTRODUCE_MOTIF", "lead", motif_id="motif_p1")],
                            transport={"playing": True, "tempo_bpm": None}), decision(actions=[], strategy="LISTEN")]
    plan = agent.decide(events, m.state, plan_id="p1")
    assert not plan.actions and len(fake.calls) == 2


def test_motif_must_fit_and_must_use_registered_identity():
    motif = Motif("theme", "user", ("seed",), (Note(60, 15, 2),))
    m, events, agent, fake = setup(motifs=(motif,), current_motif_id="theme")
    fake.replies = [decision(actions=[action("ECHO_MOTIF", "lead", motif_id="theme")]),
                    decision(actions=[action("ECHO_MOTIF", "lead", motif_id="theme")], valid_for_bars=5)]
    plan = agent.decide(events, m.state)
    assert plan.to_dict()["valid_for_bars"] == 5 and len(fake.calls) == 2


def test_context_has_raw_language_music_and_history_without_opaque_provenance():
    m = StateManager(JamState(session_id="jam_demo", tempo_bpm=100))
    humming = load_input_event(ROOT / "examples/input_events/humming.json")
    events = m.ingest([humming])
    context = build_context(events, m.state, "p1")
    evidence = context["events"][0]
    assert evidence["payload"]["notes"] == humming.payload["melody"]["notes"]
    assert "results" not in evidence["payload"] and "provenance" not in evidence
    assert context["state"]["motifs"]["items"] and context["new_motif_id"] == "motif_p1"


def test_history_tracks_applied_and_failed_changes_without_claiming_execution():
    m, events, agent, fake = setup(decision())
    first = agent.decide(events, m.state, plan_id="p1")
    m.stage(first)
    OfflineRuntime(sample_rate=8000).execute(m, first)
    events2 = m.ingest([from_text("鼓再轻一些", session_id="jam_demo", event_id="e2")])
    second = RuleAgent().decide(events2, m.state, plan_id="p2")
    m.stage(second)
    m.acknowledge(second, succeeded=False, effective_bar=4, completed_bar=5, reason="test failure")
    events3 = m.ingest([from_text("回到最开始", session_id="jam_demo", event_id="e3")])
    state, history = m.decision_snapshot()
    assert len(history) == 2 and history[0]["plans"][0]["status"] == "applied"
    assert history[0]["state_before"]["arrangement"]["layers"][0]["level"] == .5
    assert history[0]["state_after"]["arrangement"]["layers"][0]["level"] == pytest.approx(.7)
    assert history[1]["plans"][0]["status"] == "failed" and history[1]["state_after"] is None
    history[0]["state_before"]["arrangement"]["layers"][0]["level"] = 0
    assert m.decision_snapshot()[1][0]["state_before"]["arrangement"]["layers"][0]["level"] == .5
    assert len(build_context(events3, state, "p3", history)["recent_turns"]) == 2


def test_error_fallback_is_explicit_for_evaluations():
    m, events, agent, _ = setup(ProviderFailure("timeout"))
    agent.fallback = "error"
    with pytest.raises(ProviderFailure, match="timeout"):
        agent.decide(events, m.state)


def test_private_config_and_env_override_never_repr_the_key(tmp_path):
    path = tmp_path / "private.json"
    path.write_text(json.dumps({"api_key": SECRET, "model": "file-model", "base_url": "https://provider.invalid/v1"}))
    config = LLMConfig.load(path, environ={})
    assert config.model == "file-model" and SECRET not in repr(config) + json.dumps(config.public_info())
    env = {"OPENAI_API_KEY": "env-secret", "JAMMATE_LLM_MODEL": "env-model"}
    config = LLMConfig.load(path, environ=env)
    assert config.api_key == "env-secret" and config.model == "env-model"
    assert config.base_url == "https://api.openai.com/v1"


@pytest.mark.parametrize("changes", [
    {"api_key": ""}, {"base_url": "http://example.com/v1"}, {"base_url": "https://a.test/v1?key=secret"},
    {"api": "guess"}, {"timeout_s": 0}, {"timeout_s": float("nan")}, {"max_output_tokens": True},
])
def test_bad_config_is_rejected_before_any_request(changes):
    with pytest.raises(LLMConfigurationError):
        LLMConfig(**{"api_key": SECRET, **changes})


@pytest.mark.parametrize("api", ["responses", "chat_completions"])
def test_provider_sends_strict_schema_store_false_and_key_only_in_header(api):
    openai = pytest.importorskip("openai")
    httpx = pytest.importorskip("httpx")
    calls = []
    def handler(request):
        calls.append(request)
        assert request.headers["Authorization"] == f"Bearer {SECRET}"
        if api == "responses":
            return httpx.Response(200, json={"id": "resp_test", "object": "response", "created_at": 0, "status": "completed", "model": "fake",
                "output": [{"type": "message", "id": "msg", "status": "completed", "role": "assistant", "content": [{"type": "output_text", "text": json.dumps(decision()), "annotations": []}]}],
                "usage": {"input_tokens": 10, "output_tokens": 10, "total_tokens": 20}})
        return httpx.Response(200, json={"id": "chat_test", "object": "chat.completion", "created": 0, "model": "fake",
            "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": json.dumps(decision())}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20}})
    client = openai.OpenAI(api_key=SECRET, base_url="https://example.invalid/v1", http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    try:
        config = LLMConfig(SECRET, api=api, reasoning_effort="low")
        reply = OpenAIProvider(config, client=client).complete([{"role": "user", "content": "JSON music decision"}], decision_schema(), 3.)
        assert json.loads(reply.text)["strategy"] == "FOLLOW"
        body = json.loads(calls[0].content)
        assert body["store"] is False and SECRET not in calls[0].content.decode()
        assert (body["reasoning"]["effort"] if api == "responses" else body["reasoning_effort"]) == "low"
        format_spec = body["text"]["format"] if api == "responses" else body["response_format"]["json_schema"]
        assert format_spec["strict"] is True
    finally:
        client.close()


@pytest.mark.parametrize("provider, model, finish, failure", [
    ("dashscope", "qwen4-max", "stop", None),
    ("deepseek", "deepseek-flash", "length", "incomplete_output"),
    ("deepseek", "deepseek-flash", None, "incomplete_output"),
    ("dashscope", "qwen4-max", "content_filter", "refusal"),
])
def test_compatible_provider_validates_the_end_of_the_stream(provider, model, finish, failure):
    openai = pytest.importorskip("openai")
    httpx = pytest.importorskip("httpx")
    calls = []

    def chunk(choices, usage=None):
        data = {"id": "test", "object": "chat.completion.chunk", "created": 0,
                "model": "served-model", "choices": choices, "usage": usage}
        return "data: " + json.dumps(data) + "\n\n"

    def row(delta, finish_reason=None):
        return {"index": 0, "delta": delta, "finish_reason": finish_reason}

    def handler(request):
        body = json.loads(request.content)
        calls.append(body)
        assert body["stream"] is True and body["stream_options"]["include_usage"] is True
        assert body["response_format"] == {"type": "json_object"}
        assert "JSON Schema" in body["messages"][0]["content"]
        assert request.headers["Authorization"] == f"Bearer {SECRET}"
        if not failure and len(calls) == 1:
            raise httpx.ConnectTimeout("first connection failed", request=request)
        stream = chunk([row({"reasoning_content": "ignore analysis"})])
        stream += chunk([row({"content": '{"strategy":'})])
        stream += chunk([row({"content": '"FOLLOW"}'})])
        if finish:
            stream += chunk([row({}, finish)])
        stream += chunk([], {"prompt_tokens": 7, "completion_tokens": 6, "total_tokens": 13})
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                              text=stream + "data: [DONE]\n\n")

    config = LLMConfig(SECRET, model=model, provider=provider, api="chat_completions")
    with openai.OpenAI(api_key=SECRET, base_url="https://example.invalid/v1",
                       http_client=httpx.Client(transport=httpx.MockTransport(handler))) as client:
        adapter = OpenAIProvider(config, client=client)
        args = ([{"role": "system", "content": "JSON music decision"}], decision_schema(), 3.)
        if failure:
            with pytest.raises(ProviderFailure, match=f"^{failure}$"):
                adapter.complete(*args)
        else:
            reply = adapter.complete(*args)
            assert json.loads(reply.text) == {"strategy": "FOLLOW"}
            assert reply.model == "served-model" and reply.usage["total_tokens"] == 13
    assert len(calls) == (1 if failure else 2)
    assert calls[0] == calls[-1]


def test_provider_error_body_with_secret_is_not_logged_or_retried():
    openai = pytest.importorskip("openai")
    httpx = pytest.importorskip("httpx")
    calls = []
    def handler(request):
        calls.append(request)
        return httpx.Response(401, json={"error": {"message": f"bad key {SECRET}", "type": "invalid_request_error"}})
    client = openai.OpenAI(api_key=SECRET, base_url="https://example.invalid/v1", http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    try:
        m, events, agent, _ = setup()
        agent.provider = OpenAIProvider(agent.config, client=client)
        plan = agent.decide(events, m.state)
        assert len(calls) == 1 and agent.last_trace["failure"] == "authentication"
        assert SECRET not in json.dumps(plan.to_dict()) + json.dumps(agent.last_trace)
    finally:
        client.close()


def test_deployment_route_keeps_the_original_tls_name_and_falls_back_to_dns(monkeypatch, tmp_path):
    openai = pytest.importorskip("openai")
    httpx = pytest.importorskip("httpx")
    from jammate.orchestration.llm_config import studio_providers

    host, address = "dashscope.aliyuncs.com", "39.96.213.166"
    (tmp_path / "llm-addresses.json").write_text(json.dumps({host: address}))
    config = studio_providers(None, {"JAMMATE_LLM_CONFIG": str(tmp_path / "relay.json"),
                                     "DASHSCOPE_API_KEY": SECRET})["bailian-qwen"][1]
    assert config.connect_address == address and "connect_address" not in config.public_info()

    seen = []
    def pinned(request):
        seen.append(request.url.host)
        assert request.url.host == address
        assert request.headers["Host"] == request.extensions["sni_hostname"] == host
        assert request.headers["Authorization"] == f"Bearer {SECRET}"
        raise httpx.ConnectTimeout("test unavailable address", request=request)

    def dns(request):
        seen.append(request.url.host)
        assert request.url.host == host
        assert "sni_hostname" not in request.extensions
        return httpx.Response(429, json={"error": {"message": "test rate limit", "type": "rate_limit"}})

    with openai.OpenAI(api_key=SECRET, base_url=config.base_url,
                       http_client=httpx.Client(transport=httpx.MockTransport(dns))) as client:
        monkeypatch.setattr(httpx.Client, "_init_transport", lambda self, **opts: httpx.MockTransport(pinned))
        adapter = OpenAIProvider(config, client=client)
        with pytest.raises(ProviderFailure, match="^rate_limit$"):
            adapter.complete([{"role": "system", "content": "JSON music decision"}], decision_schema(), 3.)
    assert seen == [address, host]


def test_out_of_range_explicit_tempo_holds_without_model_call():
    m = StateManager(JamState(session_id="jam_demo", tempo_bpm=246))
    events = m.ingest([from_text("再快 10 BPM", session_id="jam_demo")])
    fake = FakeProvider()
    agent = LLMAgent(LLMConfig(SECRET), provider=fake)
    plan = agent.decide(events, m.state)
    assert not fake.calls
    assert agent.last_trace["source"] == "request_gate"
    assert "256" in plan.to_dict()["unresolved"][0]
    assert not should_execute(m.state, plan)
    assert m.state.tempo_bpm == 246 and m.state.position.next_bar == 0


def test_llm_repairs_wrong_exact_tempo_before_staging():
    m = StateManager(JamState(session_id="jam_demo", tempo_bpm=100))
    events = m.ingest([from_text("速度设到 92 BPM，其他照旧。", session_id="jam_demo")])
    choices = [decision(preserve=["key"], actions=[], transport={"playing": None, "tempo_bpm": bpm})
               for bpm in (90, 92)]
    fake = FakeProvider(*choices)
    agent = LLMAgent(LLMConfig(SECRET), provider=fake)
    plan = agent.decide(events, m.state)
    assert len(fake.calls) == 2
    assert agent.last_trace["attempts"][0]["status"] == "invalid_output"
    assert plan.to_dict()["transport"]["tempo_bpm"] == 92 and m.state.tempo_bpm == 100


def test_jev_requires_exact_candidate_and_complete_request():
    state = JamState(session_id="jam_demo", tempo_bpm=92)
    events = [from_text("再慢 4 BPM", session_id=state.session_id)]
    assert compile_jev_tempo(events, state, "wrong", mode="up", value=4) is None
    assert compile_jev_tempo(events, state, "wrong", mode="down", value=8) is None
    assert compile_jev_tempo(events, state, "right", mode="down", value=4).to_dict()["transport"] == {"tempo_bpm": 88}
    mixed = [from_text("速度调到 96 BPM，同时关掉鼓。", session_id=state.session_id)]
    assert compile_jev_tempo(mixed, state, "mixed", mode="set", value=96) is None


def test_hybrid_falls_back_when_jev_omits_a_layer_switch():
    manager = StateManager(JamState(session_id="jam_demo", tempo_bpm=102))
    events = manager.ingest([from_text("速度设到 96 BPM，让鼓停下来。", session_id="jam_demo")])
    state = manager.state
    choices = [decision(actions=[action("REMOVE_LAYER", "drums")], preserve=["key"],
                        transport={"playing": None, "tempo_bpm": 96})]
    fake = FakeProvider(*choices)
    llm = LLMAgent(LLMConfig(SECRET), provider=fake)
    agent = JevHybridAgent(lambda _events, _state: ({"tempo": ("set", 96)}, {}), llm)
    plan = agent.decide(events, state)
    assert agent.last_trace["source"] == "llm_fallback"
    assert len(fake.calls) == 1 and manager.state == state
    assert compile_jev_request(events, state, "complete", tempo=("set", 96), layer_changes={"drums": False})
    assert manager.stage(plan)
    OfflineRuntime(sample_rate=8000).execute(manager, plan)
    assert manager.state.tempo_bpm == 96 and not manager.state.layer("drums").active


def test_play_in_a_stopped_session_keeps_transport_interpretation_with_the_llm():
    state = JamState(session_id="jam_demo", tempo_bpm=102, playing=False)
    events = [from_text("Play 2 bars.", session_id="jam_demo")]
    fake = FakeProvider(decision(actions=[], preserve=["key"], valid_for_bars=2,
                                 transport={"playing": True, "tempo_bpm": None}))
    llm = LLMAgent(LLMConfig(SECRET), provider=fake)
    agent = JevHybridAgent(lambda *_: pytest.fail("the selector should not handle playback restart"), llm)
    plan = agent.decide(events, state)
    assert agent.last_trace["source"] == "llm_fallback"
    assert plan.to_dict()["transport"] == {"playing": True}
