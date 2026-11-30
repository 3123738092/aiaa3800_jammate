"""Translate BandPlan intent into MusicCoCa style text without compiling a score."""

import re

from jammate.music import PITCH_CLASS_NAMES
from jammate.instruments import gm_program
from jammate.render.mrt2_style import DREAMY_SYNTH_SOLO, HUMMING_REPLY_STYLE, SIMPLE_DRUM_GROOVE, STYLE_LIMIT, english_style
from pretty_midi import program_to_instrument_name


PARTS = {"band": "ensemble", "drums": "drum kit", "keys": "keyboards",
         "lead": "lead melody", "motif": "melody", "guitar": "acoustic guitar"}

_PART_WORDS = {
    "drums": r"\b(?:drums?|percussion)\b",
    "bass": r"\bbass(?:line)?\b",
    "keys": r"\b(?:keys|keyboards?|piano)\b",
    "guitar": r"\bguitars?\b",
    "lead": r"\b(?:lead|melody|melodic|harmony)\b",
}
_DRUM_OPENING_STYLES = {"", "solo drum groove", "drum groove", "clean drum beat, clear percussion, tight production"}
_RELAXED_DRUM_CUE = re.compile(
    r"(?:(?:relaxed|laid[- ]back|gentle|soft|simple|sparse|steady|light)"
    r"(?: drum(?:s| (?:groove|beat|pattern|kit))?| percussion)?"
    r"|(?:evening |late[- ]night )?chill (?:mood|vibe))",
    re.I,
)

def part_name(scope):
    program = gm_program(scope)
    return program_to_instrument_name(program).lower() if program is not None else PARTS.get(scope, scope)


def _described_part(part, name):
    level = "prominent " if part.level >= .65 else "soft " if part.level < .4 else ""
    density = "sparse " if part.density < .8 else ""
    return level + density + name


def _rhythm_section_roles(active, beats_per_bar):
    players = {part.name: part for part in active}
    if ("drums" not in players or not players.keys() <= {"drums", "bass", "gm_34", "gm_29"}
            or not players.keys() & {"gm_34", "gm_29"}):
        return None
    meter = {2: "6/8 ", 3: "3/4 "}.get(beats_per_bar, "")
    drums = _described_part(players["drums"], f"steady {meter}acoustic drums")
    if guitar := players.get("gm_29"):
        # The same riff cue weakened the guitar on the straight-meter control.
        if beats_per_bar != 2:
            return None
        riff = ("soft overdriven electric guitar playing a single-note riff" if guitar.level < .4
                else "overdriven electric guitar playing an upfront single-note riff")
        bass = players.get("gm_34") or players.get("bass")
        if bass:
            name = "gritty picked electric bass underneath" if bass.name == "gm_34" else "electric bass underneath"
            return [riff, ("soft " if bass.level < .4 else "") + name, drums]
        return [riff, drums]
    bass = players["gm_34"]
    emphasis = "soft " if bass.level < .4 else "prominent "
    return [emphasis + "gritty electric bass played with a pick", "clearly defined repeating low bass riff", drums]


def score_stream_style(style, state, *, lead_voice=None, guitar_riff=False, lead_present=True):
    """Describe the current audible lineup before any background style cues."""
    active = [part for part in state.layers if part.active and part.level > 0 and part.density > 0
              and (part.name != "lead" or lead_present)]
    if style == HUMMING_REPLY_STYLE and [part.name for part in active] == ["lead"]:
        return style
    if style == SIMPLE_DRUM_GROOVE:
        if [part.name for part in active] == ["drums"]:
            return style
        style = None
    if style and [part.name for part in active] == ["drums"] and all(
        _RELAXED_DRUM_CUE.fullmatch(cue.strip()) for cue in re.split(r"[,;]", style)
    ):
        return SIMPLE_DRUM_GROOVE
    if (style or "").strip().casefold() in {"", "solo drum groove", "drum groove"}:
        players = {part.name: part for part in active}
        if guitar_riff:
            roles = {"gm_27": "clean electric lead guitar playing a clear melodic riff",
                     "bass": "fingered electric bassline underneath", "drums": "steady acoustic drums"}
            cues = [_described_part(players[name], role) for name, role in roles.items() if name in players]
            if "bass" not in players:
                cues.append("instrumental")
            return english_style(", ".join(cues))
        if not lead_voice and state.key is None and players.keys() == {"drums", "lead"} and state.last_ai_motif:
            phrase = sorted(state.last_ai_motif, key=lambda note: note.start)
            if all(left.end <= right.start + 1e-9 for left, right in zip(phrase, phrase[1:])):
                lead = _described_part(players["lead"], "acoustic piano playing a clear single-note lead melody")
                drums = _described_part(players["drums"], "steady acoustic drum kit")
                return english_style(f"{lead}, {drums}, instrumental")
    lead_name = DREAMY_SYNTH_SOLO.removeprefix("solo ") if style == DREAMY_SYNTH_SOLO else part_name(lead_voice or "lead")
    names = [lead_name if part.name == "lead" else part_name(part.name) for part in active]
    joined = ", ".join(names)
    families = {part.name for part in active}
    for family, pattern in _PART_WORDS.items():
        if re.search(pattern, joined, re.I):
            families.add(family)
    pieces = [("solo " if len(active) == 1 else "") + _described_part(part, name)
              for part, name in zip(active, names)]
    if roles := _rhythm_section_roles(active, state.beats_per_bar):
        pieces = roles
        if (style or "").strip().casefold() in _DRUM_OPENING_STYLES:
            style = None
            pieces.append("instrumental")
    for cue in re.split(r"[,;]", style if style and style != DREAMY_SYNTH_SOLO else ""):
        cue = cue.strip()
        if not cue:
            continue
        mentioned = {part for part, pattern in _PART_WORDS.items() if re.search(pattern, cue, re.I)}
        negative = re.match(r"^(?:no|without)\b", cue, re.I)
        if negative and families - {"drums"} and re.search(r"\bharmony\b", cue, re.I):
            continue
        if (negative and mentioned & families) or (not negative and mentioned - families):
            continue
        if len(active) > 1:
            cue = re.sub(r"\b(?:solo|only|unaccompanied)\b", "", cue, flags=re.I).strip()
        if cue and len(", ".join((*pieces, cue))) <= STYLE_LIMIT:
            pieces.append(cue)
    prompt = ", ".join(pieces)
    if len(prompt) > STYLE_LIMIT:
        prompt = prompt[:STYLE_LIMIT].rsplit(", ", 1)[0]
    return english_style(prompt)


def describe_action(action, state):
    name, scope, params = action["action"], action["scope"], action["parameters"]
    part = part_name(scope)
    if name in {"ECHO_MOTIF", "VARY_MOTIF"}:
        notes = state.motif(params["motif_id"]).notes[:12]
        pitches = " ".join(PITCH_CLASS_NAMES[note.pitch % 12] for note in notes)
        verb = "Echo" if name == "ECHO_MOTIF" else "Vary"
        return f"{verb} the melody {pitches}"
    if name == "INTRODUCE_MOTIF":
        return "Introduce a new lead melody"
    if name == "SIMPLIFY":
        return f"Sparser {part}"
    if name == "BUILD":
        return f"More prominent {part}"
    if name == "REMOVE_LAYER":
        return f"Without {part}"
    if name == "ADJUST_FEEL":
        delta = params.get("level_delta", 0)
        if delta:
            return f"{'Louder' if delta > 0 else 'Softer'} {part}"
        if "rhythm_event_id" not in params:
            return f"Change the feel of the {part}"
    return None


def band_plan_style(base_style, state, plan, *, tempo=False, key=False):
    if not state.playing:
        return None

    style = state.style or base_style
    actions = plan.actions if plan is not None else ()
    details = [description for action in actions if (description := describe_action(action, state))]
    if not style and not details and not state.rhythm and not state.chord_cycle:
        return None
    if tempo:
        details.append(f"{state.tempo_bpm:g} BPM")
    if key and state.key is not None:
        details.append(state.key.name)
    if state.key is not None and state.chord_cycle:
        details.append("Chords " + " ".join(step.in_key(state.key).name for step in state.chord_cycle))

    instruments = []
    solo = re.search(r"\bsolo\b", style or "", re.I)
    excludes_keys = re.search(r"\b(?:no|without) keyboards?\b", style or "", re.I)
    for layer in state.layers:
        if (layer.active and layer.level > 0 and layer.density > 0 and layer.name != "lead"
                and not solo and not (layer.name == "keys" and excludes_keys)):
            part = part_name(layer.name)
            dynamics = "soft " if layer.level < .4 else "strong " if layer.level > .7 else ""
            density = "sparse " if layer.density < .8 else ""
            if dynamics or density or part not in (style or "").casefold():
                instruments.append(dynamics + density + part)
    if instruments:
        details.append(", ".join(instruments))
    if state.rhythm and state.rhythm.onset_beats:
        details.append("Rhythm accents on beats " + ", ".join(f"{beat + 1:g}" for beat in state.rhythm.onset_beats))
    details.extend(f"{value} {part}" for part, value in vars(state.texture).items() if value != "default")
    pieces = [style] if style else []
    for detail in dict.fromkeys(details):
        if len(", ".join((*pieces, detail))) <= STYLE_LIMIT:
            pieces.append(detail)
    return english_style(", ".join(pieces)) if pieces else None
