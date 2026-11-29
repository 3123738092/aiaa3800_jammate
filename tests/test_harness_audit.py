import base64
from contextlib import closing
import io
from unittest.mock import Mock

import numpy as np
import pytest
import soundfile as sf

from jammate.browser_jam import BrowserJamService
from jammate.contracts.adapters import from_rhythm, from_system, from_text
from jammate.orchestration.agent import RuleAgent
from jammate.orchestration.jam_opening import prepare_opening
from jammate.orchestration.llm import validate_plan
from jammate.orchestration.mrt2_intent import style_plan
from jammate.orchestration.offline import prepare_bar
from jammate.orchestration.transitions import project
from jammate.rhythm import RhythmContext
from jammate.state import JamState


@pytest.mark.parametrize("mode", ["cold", "warm"])
@pytest.mark.parametrize("renderer", ["synth", "mrt2_direct"])
@pytest.mark.parametrize("text", ["给我个 4/4 拍的鼓点", "只要鼓，不要任何和声"])
def test_drum_opening_stays_unpitched_through_32_bars(text, mode, renderer):
    event = from_text(text, session_id="audit")
    state, selection = prepare_opening((event,), None, {}, mode=mode, renderer=renderer)
    assert [part["name"] for part in selection["instruments"]] == ["drums"]
    assert state.key is None and state.chord_cycle == ()
    assert not state.interaction.allow_initiative
    for bar in range(32):
        notes = prepare_bar(state, bar)
        assert {note.instrument for note in notes} == {"drums"}
    for bars in (8, 16, 32):
        idle = from_system("idle", session_id=state.session_id, bars=bars)
        assert RuleAgent().decide((idle,), state).actions == []


@pytest.mark.parametrize("mode", ["cold", "warm"])
def test_scoped_pitched_and_full_openings_preserve_requested_ensemble(mode):
    electric = from_text("只给我一段电吉他 Riff", session_id="audit")
    state, selection = prepare_opening((electric,), None, {}, mode=mode, renderer="mrt2_direct")
    assert selection["style_hint"] == "solo electric guitar riff"
    assert state.key is None and state.chord_cycle == ()
    with pytest.raises(ValueError, match="没有配置电吉他"):
        prepare_opening((electric,), None, {}, mode=mode)
    _, configured = prepare_opening((electric,), None, {27: "Clean Electric Guitar"}, mode=mode, renderer="fluidsynth")
    assert configured["solo_voice"] == "gm_27"

    piano = from_text("给我一段钢琴旋律", session_id="audit")
    _, solo = prepare_opening((piano,), None, {}, mode=mode)
    assert solo["solo_voice"] == "keys"
    assert [part["name"] for part in solo["instruments"]] == ["lead"]
    country = from_text("给我一段完整乡村伴奏", session_id="audit")
    state, _ = prepare_opening((country,), None, {}, mode=mode)
    assert {note.instrument for note in prepare_bar(state, 0)} == {"drums", "keys", "bass"}


@pytest.mark.parametrize("mode", ["cold", "warm"])
def test_claps_alone_do_not_invent_harmony(mode):
    context = RhythmContext(96, (0., 2.), (1., .8))
    event = from_rhythm(context, session_id="audit", audio_duration_s=3, tempo_source="detected")
    state, _ = prepare_opening((event,), None, {}, mode=mode)
    assert state.rhythm == context and state.key is None
    assert {note.instrument for note in prepare_bar(state, 0)} == {"drums"}


@pytest.mark.parametrize("text, expected_style, voice", [
    ("失真电吉他独奏，90 BPM，C 大调", "solo distorted electric guitar riff", "gm_30"),
    ("萨克斯独奏，90 BPM，C 大调", "solo saxophone", "gm_65"),
])
def test_mrt2_score_opening_uses_timbre_without_soundfont(text, expected_style, voice):
    event = from_text(text, session_id="audit")
    state, selection = prepare_opening((event,), None, {}, mode="warm", renderer="mrt2_stream")
    assert selection["style_hint"] == expected_style
    assert selection["solo_voice"] == voice
    assert {part.name for part in state.layers if part.active} == {"lead"}


@pytest.mark.parametrize("text, style", [
    ("先给我一个简洁的 4/4、90 BPM 的鼓和 bass groove，键盘和吉他先不要。", "drums and bass groove"),
    ("Start with a sparse bossa nova drums and bass groove, 90 BPM, no keyboards or guitar.",
     "bossa nova, light drums and bass"),
])
def test_explicit_mrt2_rhythm_section_opens_with_real_bass_notes(text, style):
    event = from_text(text, session_id="audit")
    jam, selection = prepare_opening((event,), None, {}, mode="warm", renderer="mrt2_stream")
    assert jam.tempo_bpm == 90 and jam.chord_cycle == () and not jam.auto_harmony
    assert selection["style_hint"] == style
    assert selection["settings"]["key_source"] == "bass_root_default"
    assert {note.instrument for note in prepare_bar(jam, 0)} == {"drums", "bass"}


@pytest.mark.parametrize("text, expected", [
    ("来点失真电吉他", "distorted electric guitar riffs"),
    ("加入一点迷幻合成器音色", "psychedelic synthesizer"),
    ("我想要萨克斯独奏", "solo saxophone"),
    ("来一些梦幻的氛围音色", "dreamy ambient textures"),
    ("用尼龙弦吉他演奏", "nylon guitar"),
    ("加入带混响的 Shoegaze 吉他", "reverberant shoegaze guitar"),
    ("只突出吉他，其他声部收一点", "prominent guitar, subdued backing parts"),
    ("去掉当前的键盘音色", "no keyboards"),
])
def test_mrt2_timbre_requests_keep_a_renderer_independent_style_intent(text, expected):
    state = JamState(session_id="audit", style="warm jazz, piano")
    event = from_text(text, session_id=state.session_id)
    plan = style_plan((event,), state)
    assert plan is not None and plan.actions == []
    assert expected in plan.to_dict()["style"]
    validate_plan(plan, (event,), state)
    updated = project(state, plan)
    assert updated.layers == state.layers and updated.key == state.key
    assert updated.style == plan.to_dict()["style"]
    assert JamState.from_dict(updated.to_dict()) == updated


def test_user_can_pause_and_restore_explicit_idle_initiative():
    agent = RuleAgent()
    initial = JamState(session_id="audit")
    keep = from_text("保持这个节奏，不要加其他乐器", session_id="audit")
    state = project(initial, agent.decide((keep,), initial))
    assert not state.interaction.allow_initiative
    idle = from_system("idle", session_id="audit", bars=8)
    assert agent.decide((idle,), state).actions == []
    improvise = from_text("你可以自由发挥", session_id="audit")
    state = project(state, agent.decide((improvise,), state))
    assert state.interaction.allow_initiative
    assert agent.decide((idle,), state).to_dict()["strategy"] == "INITIATE"


def test_rhythm_sketch_uses_clip_duration_without_relaxing_strict_capture():
    rate = 16000
    audio = np.zeros(rate)
    transient = np.random.default_rng(42).normal(0, .18, 480)
    for offset in (1600, 6720, 11200):
        audio[offset:offset + len(transient)] = transient
    stream = io.BytesIO()
    sf.write(stream, audio, rate, format="WAV")
    clip = {"mime_type": "audio/wav", "audio": base64.b64encode(stream.getvalue()).decode()}
    with closing(BrowserJamService()) as service:
        with pytest.raises(ValueError, match="未能从拍手定速"):
            service.opening_events({"rhythm": clip})
        event, = service.opening_events({"rhythm": clip, "rhythm_timing": "feel"}, bpm=96)
    assert event.payload["audio_duration_s"] == 1
    assert event.payload["tempo_source"] == "session"
    assert len(event.payload["rhythm"]["onset_beats"]) >= 2


@pytest.mark.parametrize("text,override,expected,source", [
    ("用这个拍手，只要鼓点", None, 113, "claps"),
    ("用这个拍手，3/4 拍，88 BPM，只要鼓点", None, 88, "text"),
    ("用这个拍手，3/4 拍，88 BPM，只要鼓点", 105, 105, "manual"),
])
def test_rhythm_sketch_uses_workspace_tempo_only_as_a_hint(text, override, expected, source):
    from test_rhythm_analysis import claps, SR

    stream = io.BytesIO()
    sf.write(stream, claps([.1, .36, .59, .89], 1.25), SR, format="WAV")
    clip = {"mime_type": "audio/wav", "audio": base64.b64encode(stream.getvalue()).decode()}
    with closing(BrowserJamService()) as service:
        start = service.dispatch("start", {"meter": "4/4", "tempo_hint": 113, "bpm": override,
            "opening_mode": "cold", "opening": {"text": text, "rhythm": clip, "rhythm_timing": "feel"}})
        opening = service.sessions[start["session"]].debug()["opening"]
    rhythm = next(item["payload"]["rhythm"] for item in opening["input_events"] if item["source"] == "rhythm")
    assert rhythm["tempo_bpm"] == start["bpm"] == expected
    assert opening["settings"]["tempo_source"] == source
    assert rhythm["beats_per_bar"] == (3 if "3/4" in text else 4)


def test_opt_in_accepts_audible_audio_without_inventing_pitch(monkeypatch):
    monkeypatch.setattr("jammate.analysis.jam_capture.segment_notes", lambda *_args, **_kwargs: [])
    monkeypatch.setattr("jammate.analysis.jam_capture.track_pitch", lambda *_args, **_kwargs: ())
    rate = 16000
    audio = .2 * np.sin(2 * np.pi * 220 * np.arange(rate) / rate)
    stream = io.BytesIO()
    sf.write(stream, audio, rate, format="WAV")
    clip = {"mime_type": "audio/wav", "audio": base64.b64encode(stream.getvalue()).decode()}
    references = {}
    with closing(BrowserJamService()) as service:
        with pytest.raises(ValueError, match="没有识别到音符"):
            service.opening_events({"humming": clip})
        event, = service.opening_events({"humming": clip}, audio_references=references)
    assert event.payload["melody"]["status"] == "no_notes"
    assert event.payload["melody"]["notes"] == []
    assert event.to_dict()["provenance"]["audio_ref"] == f"jam:{event.session_id}/{event.event_id}"
    assert references[event.event_id][1] == rate


def test_direct_mrt2_uses_an_authorized_recording_with_initiative_disabled(monkeypatch):
    monkeypatch.setattr(BrowserJamService, "mrt2_stream_available", staticmethod(lambda: True))
    rate = 16000
    audio = .2 * np.sin(2 * np.pi * 220 * np.arange(rate) / rate)
    stream = io.BytesIO()
    sf.write(stream, audio, rate, format="WAV")
    clip = {"mime_type": "audio/wav", "audio": base64.b64encode(stream.getvalue()).decode()}
    with closing(BrowserJamService()) as service:
        opened = service.dispatch("start", {"renderer": "mrt2_direct", "opening_mode": "cold",
            "opening": {"text": "只要鼓点"}, "mrt2_audio_reference": True, "stream_lookahead": True})
        session = service.sessions[opened["session"]]
        first = opened["next"]
        assert first["following"]["bar"] == 1
        session.poll(0, first["start"], 1)
        assert not session.manager.state.interaction.allow_initiative
        prepare = Mock()
        monkeypatch.setattr(session.mrt2_stream, "prepare_reference", prepare)

        feedback = service.dispatch("studio-input", {"session": session.id, "input": {
            "text": "我现在明确授权使用这段 riff，给我一个相关回应。", "humming": clip}})["feedback"]
        session.future.result(timeout=3)
        turn = session.debug()["turns"][0]
        assert turn["feedback"]["id"] == feedback["id"]
        plan = turn["bound_plan"]
        material = next(e for e in turn["input_events"] if e["source"] == "humming")
        assert plan["audio_reference_event_id"] == material["event_id"]
        prepare.assert_called_once()
        assert prepare.call_args.args[0][0] == material["event_id"]
        assert turn["audio_reference_preparation_ms"] >= 0
        target = plan["effective_at"]["bar"]
        assert target == session.last_reserved_bar() + 1
        open_audio = Mock()
        monkeypatch.setattr(session.mrt2_stream, "open_bar", open_audio)
        session.open_mrt2_bar(session.last_reserved_bar())
        assert open_audio.call_args.kwargs["reference"] is None
        packet = session.packet
        session.poll(packet["bar"], packet["start"], session.last_reserved_bar())
        session.open_mrt2_bar(target)
        event_id, samples, actual_rate = open_audio.call_args.kwargs["reference"]
        assert event_id == material["event_id"] and actual_rate == rate and len(samples) == len(audio)
        assert not session.manager.state.interaction.allow_initiative
