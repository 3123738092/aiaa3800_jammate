"""Relative edits to the score already playing in a live session."""
from dataclasses import replace
import re

from jammate.generate.harmony import harmony_cycle
from jammate.music import Note
from .explicit_request import request_hold
from .plans import make_plan
from .tempo_intent import speech_clauses


ARTICULATION_LAYERS = {"elastic": "bass", "driving": "drums", "push": "drums"}
_QUALIFIERS = re.compile(
    r"(?:不要|别)(?:换|改|改变|动|调整)\s*(?:(?:bass|贝斯)\s*)?音高"
    r"|(?:不要|别)(?:加快速度|加速|提高音量|更响)|不是要更响|保持(?:速度|音高|其他声部|原速)"
    r"|(?:keep|preserve) (?:the )?(?:bass )?pitches(?: unchanged)?|(?:same|keep the) tempo"
    r"|(?:without|do not|don't) (?:chang(?:ing|e) (?:the )?(?:bass )?pitch(?:es)?|speed(?:ing)? up|making it louder)"
    r"|not louder"
)
_BASS = re.compile(r"(?:让|把|make )?(?:(?:the )?(?:bass(?:line)?|贝斯)\s*)?"
                   r"(?:更(?:有)?弹性|more (?:bouncy|elastic)|bouncier)(?:一点)?")
_DRIVE = re.compile(r"(?:让|把|make )?(?:(?:the )?(?:drums|鼓组?|鼓点)\s*)?"
                    r"(?:更激进|more aggressive|more driving)(?:一点)?")
_PUSH = re.compile(r"(?:我说的是|让|把|make )?(?:(?:the )?(?:drums|鼓组?|鼓点)\s*)?"
                   r"(?:更有推进感|有推进感|push the groove forward|more forward momentum)(?:一点)?")
_FILL_PHRASE = r"(?:再)?(?:稍微)?(?:来|加|打|给)(?:一个|一段|个|点|一点)?(?:短|小)?(?:的)?(?:过门|加花)(?:吧|一下)?"
_FILL = re.compile(rf"(?:让)?(?:鼓手|鼓组|鼓点|鼓)\s*{_FILL_PHRASE}|(?:add|play) (?:a )?(?:short |quick )?drum fill", re.I)
_SCOPED_FILL = re.compile(_FILL_PHRASE)
_FILL_CADENCE = re.compile(
    r"(?:让)?(?:鼓手|鼓组|鼓点|鼓)?\s*每(?:隔)?\s*([48四八])\s*(?:个)?小节\s*"
    r"(?:来|加|打)(?:一个|一段|一次|个|点)?(?:短|小)?(?:的)?(?:过门|加花)(?:一次|吧)?"
)
_FILL_CANCEL = re.compile(r"(?:鼓组?|鼓手)?\s*(?:取消|停掉|停止|别再加|不要再加)(?:鼓组?)?(?:自动|定期|循环)?过门(?:吧)?")
_FILL_BARS = {"4": 4, "四": 4, "8": 8, "八": 8}
_REASON = {
    "elastic": "交替缩短贝斯音符的时值，保留原来的音高、起音和声部音量设定。",
    "driving": "在重拍后补上十六分踩镲，保留原有鼓点和速度。",
    "push": "在拍尾补上短踩镲，让下一拍更有推进感，保留原有鼓点和音量设定。",
}


def articulation_plan(events, state, plan_id):
    clauses = [clause for clause in speech_clauses(events) if not _QUALIFIERS.fullmatch(clause)]
    if len(clauses) != 1 or not state.playing:
        return None
    text = clauses[0]
    target = events[0].provenance.get("target", "band")
    for mode, pattern, names in (("elastic", _BASS, r"bass|贝斯"), ("driving", _DRIVE, r"drums|鼓"),
                                 ("push", _PUSH, r"drums|鼓")):
        scope = ARTICULATION_LAYERS[mode]
        if pattern.fullmatch(text) and (target == scope or (target == "band" and re.search(names, text))):
            break
    else:
        return None
    layer = state.layer(scope)
    if not layer.active or not layer.level or not layer.density or (scope == "bass" and state.key is None):
        return request_hold(events, state, plan_id, "当前没有可调整的贝斯谱面。" if scope == "bass"
                            else "当前没有可调整的鼓组谱面。")
    preserve = ["tempo", "key", "progression", "playing",
                *(f"layer:{item.name}" for item in state.layers if item.name != scope)]
    if scope == "bass":
        preserve.append("groove")
    if state.current_motif_id:
        preserve.append(f"motif:{state.current_motif_id}")
    command = {"action": "ADJUST_FEEL", "scope": scope, "strength": .5,
               "parameters": {"articulation": mode}}
    return make_plan(state, events, plan_id, "FOLLOW", [command], preserve, {},
                     len(harmony_cycle(state)) or 4, _REASON[mode], [])


def fill_interval(events):
    clauses = speech_clauses(events)
    if len(clauses) != 1:
        return None
    text = clauses[0].strip()
    if _FILL_CANCEL.fullmatch(text):
        return 0
    if match := _FILL_CADENCE.fullmatch(text):
        return _FILL_BARS[match[1]]
    if _FILL.fullmatch(text) or (events[0].provenance.get("target") == "drums" and _SCOPED_FILL.fullmatch(text)):
        return 1
    return None


def wants_drum_fill(events):
    return fill_interval(events) is not None


def drum_fill_plan(events, state, plan_id):
    interval = fill_interval(events)
    if interval is None:
        return None
    layer = state.layer("drums")
    if interval and (not state.playing or not layer.active or not layer.level or not layer.density):
        return request_hold(events, state, plan_id, "鼓组需要正在演奏才能加过门。")
    preserve = ["tempo", "key", "progression", "playing",
                *(f"layer:{part.name}" for part in state.layers if part.name != "drums")]
    if state.current_motif_id:
        preserve.append(f"motif:{state.current_motif_id}")
    params = {} if interval == 1 else {"fill_every_bars": interval}
    reason = ("鼓组在这个小节收尾时加一个短过门。" if interval == 1 else
              f"鼓组每 {interval} 小节收尾时加一次短过门。" if interval else "已取消定期鼓过门。")
    action = {"action": "FILL", "scope": "drums", "strength": .5, "parameters": params}
    return make_plan(state, events, plan_id, "FOLLOW", [action], preserve, {}, 1, reason, [])


def articulate(notes, mode, state, bar):
    scope = ARTICULATION_LAYERS[mode]
    part = [note for note in notes if note.instrument == scope]
    if not part:
        return notes
    frame = state.tempo_bpm / 1500  # One 40 ms conditioning frame in beats.
    if mode == "elastic":
        onsets = {onset: i for i, onset in enumerate(sorted({n.start for n in part}))}
        return tuple(replace(n, duration=min(n.duration, max(frame, n.duration * (.62, .84)[onsets[n.start] % 2])))
                     if n.instrument == scope else n for n in notes)
    offset = bar * state.beats_per_bar
    subdivision = .25 if mode == "driving" else .75
    onsets = (offset + beat + subdivision for beat in range(0, state.beats_per_bar, 2))
    velocity = max(1, round(56 * state.layer(scope).level))
    drums = tuple(Note(42, start, min(.12, offset + state.beats_per_bar - start), velocity, scope)
                  for start in onsets if not any(abs(n.start - start) < frame or
                                                 (n.pitch == 42 and n.start < start < n.end) for n in part))
    return tuple(sorted((*notes, *drums), key=lambda n: (n.start, n.instrument, n.pitch))) if drums else notes
