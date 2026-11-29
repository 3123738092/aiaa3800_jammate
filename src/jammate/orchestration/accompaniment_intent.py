"""Apply explicit accompaniment edits using the score and settings actually played."""

from dataclasses import replace
from math import ceil
import re

from jammate.contracts.band_plan import MAX_PLAN_BARS
from jammate.generate.response import split_motif_opening

from .explicit_request import request_hold
from .plans import make_plan
from .tempo_intent import speech_clauses


_KEEP = r"(?:保持|保留|继续弹)(?:(?:刚才|上一段|刚刚)的)?(?:旋律|主旋律|那句|那段旋律)"
_THIN = r"(?:(?:把|让)?伴奏(?:减薄|简化|稀疏一点|少一点)|(?:减薄|简化)伴奏)"
_KEEP_AND_THIN = re.compile(
    rf"(?:{_KEEP}\s*(?:并|再|然后)?\s*{_THIN}|{_THIN}\s*(?:但|同时)?\s*{_KEEP}"
    r"|keep (?:the )?(?:previous |last )?melody\s*(?:and )?(?:thin|simplify) (?:the )?(?:backing|accompaniment))"
)
_RESTORE = re.compile(r"(?:(?:恢复|回到)(?:(?:刚才|刚刚|原来|之前)的|原)(?:干净的?)?伴奏"
                      r"|(?:restore|go back to) (?:the )?(?:previous|original) (?:backing|accompaniment))")
_INPUT_PHRASE = r"(?:我(?:刚才)?(?:上传|录|哼|弹)的|我的)?(?:这|那)(?:段|句)\s*(?:哼唱(?:旋律)?|旋律|riff)"
_DEVELOP = re.compile(rf"(?:(?:请)?(?:接着|顺着|根据){_INPUT_PHRASE}(?:往下|继续)?(?:发展|变奏)"
                      r"|develop (?:this|the uploaded) (?:melody|riff|hummed phrase))")
_REPLAY = re.compile(
    rf"(?:(?:请|先)?(?:照着|原样复奏){_INPUT_PHRASE}(?:弹(?:一遍)?)?(?:\s*(?:不要自由发挥|不要改音|别改音))?"
    r"|(?:replay|repeat|echo) (?:this|the uploaded) (?:melody|riff|hummed phrase)(?: exactly)?)"
)
_ANSWER = re.compile(
    r"(?:请)?(?:你)?(?:再|来|也)?接(?:上)?(?:一小?句|下一句|一段)"
    r"|(?:请)?给我(?:一[个句段]|个)?(?:相关|相近)的?回应"
    r"|(?:then )?(?:play|give me) (?:a |your )?reply"
)
_ANSWER_CONTEXT = re.compile(
    rf"(?:请)?(?:导入|用)(?:这段(?:旋律|哼唱)|\s*riff(?:\s+[a-z0-9]+)?)"
    rf"|(?:我)?(?:现在)?(?:明确)?授权(?:你)?使用{_INPUT_PHRASE}"
    r"|(?:当成|作为)我(?:的)?(?:新|这次的)?(?:回答|回应)"
    r"|(?:use|take) (?:this|my new riff) as my (?:reply|answer)"
)
_USER_PHRASE = re.compile(r"(?:接下来|先)?我(?:(?:来|自己)(?:弹|唱)(?:下(?:一)?句|这(?:一)?句|一段)?|(?:弹|唱)给你听)"
                          r"|i(?:'ll| will) (?:play|sing) (?:the lead|for you)")
_LEAVE_SPACE = re.compile(r"(?:(?:请|你|请你)?给我留(?:一点|点|些)?空间|先别接(?:我的)?(?:下一句|这句)"
                          r"|(?:先)?(?:别|不要)抢(?:我的)?(?:主)?旋律|give me (?:some )?space)")
_SHORT_GUITAR_REPLY = re.compile(
    r"(?:现在)?(?:你)?(?:可以)?(?:加|来|给我)(?:一个|一段|一句)?(?:很)?短(?:的)?(?:木)?吉他(?:回答|回应|接句)"
    r"|(?:now )?(?:you can )?(?:play|give me|add) a (?:very )?short (?:acoustic )?guitar (?:reply|answer)"
)
_RESTORE_RHYTHM_SECTION = re.compile(r"(?:回到|恢复)(?:原来|刚才)的鼓\s*(?:和|与)\s*(?:bass|贝斯)")
_DEVELOP_CURRENT = re.compile(
    r"(?:(?:请)?(?:接着|顺着|根据)我(?:的|刚才(?:弹|唱|哼)的)?(?:这|那)(?:一)?(?:句|段)(?:旋律|riff)?"
    r"(?:往下|继续)?(?:发展|变奏)|develop (?:the |my )?(?:last |previous )?(?:phrase|melody|riff))"
)
_KEEP_OPENING = re.compile(
    r"(?:(?:保留|保持)(?:前(?P<zh>几|[一二两三四五六七八九十]|[1-9][0-9]*)个?音(?:的动机)?|开头的?动机)"
    r"|keep the (?:first (?P<en>few|three|[1-9][0-9]*) notes|opening motif))"
)
_PRESERVE = ["tempo", "key", "progression", "playing"]


def accompaniment_plan(request, plan_id):
    if not request.state.playing:
        return None
    speech = tuple(event for event in request.events if event.event_type == "speech")
    clauses = speech_clauses(speech)
    if (len(clauses) == 2 and all(event.provenance.get("target") in {None, "band", "keys", "lead", "motif"}
                                  for event in request.events)
            and any(_USER_PHRASE.fullmatch(a) and _LEAVE_SPACE.fullmatch(b)
                    for a, b in (clauses, clauses[::-1]))):
        return _leave_space(request, plan_id)
    if len(request.events) == 2:
        return _uploaded_phrase(request, plan_id)
    if len(clauses) == 2 and request.events[0].provenance.get("target") in {None, "band", "lead", "motif"}:
        keep = _opening_request(clauses, _DEVELOP_CURRENT)
        if keep:
            phrase = next((m for m in reversed(request.state.motifs) if m.owner == "user"), None)
            return _develop_with_opening(request, plan_id, phrase, keep)
    text = " ".join(clauses)
    if _SHORT_GUITAR_REPLY.fullmatch(text) and request.events[0].provenance.get("target") in {None, "band", "lead", "motif"}:
        phrase = next((m for m in reversed(request.state.motifs) if m.owner == "user"), None)
        if phrase is None:
            return request_hold(request.events, request.state, plan_id, "先弹或上传一句旋律，吉他就能接一句。")
        preserve = [*_PRESERVE, "groove", *(f"layer:{p.name}" for p in request.state.layers if p.name != "lead")]
        return _play_phrase(request, plan_id, phrase, "VARY_MOTIF", [], preserve,
                            "吉他接一小节，当前伴奏继续。", response_voice="guitar")
    if _RESTORE_RHYTHM_SECTION.fullmatch(text) and all(request.state.layer(p).active for p in ("drums", "bass")):
        active = {part.name for part in request.state.layers if part.active}
        if active <= {"drums", "bass", "lead"}:
            return _leave_space(request, plan_id)
    if _KEEP_AND_THIN.fullmatch(text):
        return _thin_with_phrase(request, plan_id)
    if _RESTORE.fullmatch(text):
        return _restore(request, plan_id)
    return None


def _leave_space(request, plan_id):
    state = request.state
    actions = []
    if state.layer("lead").active:
        actions.append({"action": "REMOVE_LAYER", "scope": "lead", "strength": .5, "parameters": {}})
    preserve = [*_PRESERVE, "groove", *(f"layer:{p.name}" for p in state.layers if p.name != "lead")]
    return make_plan(state, request.events, plan_id, "LISTEN", actions, preserve, {}, 1,
                     "主旋律给你，伴奏照旧。", [], allow_initiative=False)


def _thin_with_phrase(request, plan_id):
    state, events = request.state, request.events
    phrase = next((m for m in reversed(state.motifs)
                   if tuple(replace(n, instrument="lead") for n in m.notes) == state.last_ai_motif), None)
    if phrase is None:
        return request_hold(events, state, plan_id, "当前还没有已演奏的旋律可复奏。")
    simplify = {"action": "SIMPLIFY", "scope": "band", "strength": .5, "parameters": {}}
    return _play_phrase(request, plan_id, phrase, "ECHO_MOTIF", [simplify], _PRESERVE,
                        "复奏刚才实际弹过的旋律，并减薄伴奏。")


def _uploaded_phrase(request, plan_id):
    state, events = request.state, request.events
    speech = tuple(e for e in events if e.event_type == "speech")
    material = next((e for e in events if e.event_type == "musical_phrase"), None)
    if (not speech or material is None or speech[0].provenance.get("target") not in {None, "band", "lead", "motif"}
            or material.provenance.get("target") not in {None, "band", "keys", "lead", "motif"}):
        return None
    clauses = speech_clauses(speech)
    phrase = next((m for m in state.motifs if m.motif_id == f"motif_{material.event_id}"), None)
    if keep := _opening_request(clauses, _DEVELOP):
        return _develop_with_opening(request, plan_id, phrase, keep)
    action = uploaded_phrase_action(speech)
    if action is None:
        return None
    reason = ("根据这段素材发展旋律，继续当前伴奏。" if action == "VARY_MOTIF"
              else "按素材的原音符与时值复奏，继续当前伴奏。")
    if phrase is None:
        return request_hold(events, state, plan_id, "这段素材没有可播放的音符。")
    preserve = [*_PRESERVE, "groove", *(f"layer:{p.name}" for p in state.layers if p.name != "lead")]
    return _play_phrase(request, plan_id, phrase, action, [], preserve, reason)


def uploaded_phrase_action(speech):
    clauses = speech_clauses(speech)
    text = " ".join(clauses)
    if _DEVELOP.fullmatch(text) or (clauses and _ANSWER.fullmatch(clauses[-1])
                                   and all(_ANSWER_CONTEXT.fullmatch(clause) for clause in clauses[:-1])):
        return "VARY_MOTIF"
    return "ECHO_MOTIF" if _REPLAY.fullmatch(text) else None


def _opening_request(clauses, develop):
    if len(clauses) != 2:
        return None
    for request, restriction in (clauses, clauses[::-1]):
        if develop.fullmatch(request) and (match := _KEEP_OPENING.fullmatch(restriction)):
            return match["zh"] or match["en"] or "几"
    return None


def _develop_with_opening(request, plan_id, phrase, keep):
    state, events = request.state, request.events
    if phrase is None:
        return request_hold(events, state, plan_id, "先录入或上传一段旋律，再保留开头做变奏。")
    available = len({n.start for n in phrase.notes})
    if keep in {"几", "few"}:
        count = min(available, 3)
    else:
        if keep == "three":
            count = 3
        elif keep.isascii():
            count = int(keep) if len(keep) <= len(str(available)) else available + 1
        else:
            count = "一二三四五六七八九十".index(keep.replace("两", "二")) + 1
        if count > available:
            return request_hold(events, state, plan_id, f"这段旋律只有 {available} 个起音，请指定要保留的范围。")
    preserve = [*_PRESERVE, "groove", *(f"layer:{p.name}" for p in state.layers if p.name != "lead")]
    return _play_phrase(request, plan_id, phrase, "VARY_MOTIF", [], preserve,
                        f"保留开头 {count} 个起音和时值，再发展后续旋律。", keep_prefix_onsets=count)


def _play_phrase(request, plan_id, phrase, action, actions, preserve, reason, *, keep_prefix_onsets=None,
                 response_voice=None):
    state, events = request.state, request.events
    if state.interaction.user_active:
        return request_hold(events, state, plan_id, "等你弹完这句，就能接着演奏这段素材。")
    if action == "VARY_MOTIF" and state.key is None and keep_prefix_onsets is None and not response_voice:
        reason = "用这段素材的原音高做节奏变奏，继续当前伴奏。"
    end = max(n.end for n in phrase.notes)
    parameters = {"motif_id": phrase.motif_id}
    if keep_prefix_onsets is not None:
        prefix, _ = split_motif_opening(phrase.notes, keep_prefix_onsets)
        if max(n.end for n in prefix) >= end:
            end += state.beats_per_bar
        parameters["keep_prefix_onsets"] = keep_prefix_onsets
    bars = 1 if response_voice else ceil(end / state.beats_per_bar)
    if bars > MAX_PLAN_BARS:
        return request_hold(events, state, plan_id, "这段旋律太长，请指定要演奏的片段。")
    lead = state.layer("lead")
    if lead.level == 0:
        return request_hold(events, state, plan_id, "主旋律音量为零。调高后可以演奏。")
    if not lead.active:
        actions.append({"action": "ADD_LAYER", "scope": "lead", "strength": .5, "parameters": {}})
    actions.append({"action": action, "scope": "lead", "strength": .5,
                    "parameters": parameters})
    intent = {"response_voice": response_voice} if response_voice else {}
    return make_plan(state, events, plan_id, "RESPOND", actions, preserve, {}, bars, reason, [], **intent)


def _restore(request, plan_id):
    state, events = request.state, request.events
    actions = []
    seen = set()
    for turn in reversed(request.history):
        applied = next((item["plan"] for item in turn["plans"] if item["status"] == "applied"), None)
        if applied is None or turn["state_after"] is None:
            continue
        before, after = ({part["name"]: part for part in turn[field]["arrangement"]["layers"]}
                         for field in ("state_before", "state_after"))
        simplified = [action["scope"] for action in applied["actions"] if action["action"] == "SIMPLIFY"]
        for part in state.layers:
            name = part.name
            if name in seen or name not in before or name not in after:
                continue
            old, new = before[name], after[name]
            if name == "lead" and old["active"] != new["active"]:
                seen.add(name)
                played_phrase = any(action["action"] in {"ECHO_MOTIF", "VARY_MOTIF"} for action in applied["actions"])
                same_mix = (part.level, part.density) == (new["level"], new["density"])
                if played_phrase and part.active and not old["active"] and same_mix:
                    actions.append({"action": "REMOVE_LAYER", "scope": name, "strength": .5, "parameters": {}})
            elif old["density"] != new["density"]:
                seen.add(name)
                if ("band" in simplified or name in simplified) and part.density == new["density"]:
                    actions.append({"action": "ADJUST_FEEL", "scope": name, "strength": .5,
                                    "parameters": {"density": old["density"]}})
    if not actions:
        return request_hold(events, state, plan_id, "最近没有可以恢复的伴奏调整。")
    changed = {action["scope"] for action in actions}
    preserve = [*_PRESERVE, *(f"layer:{part.name}" for part in state.layers if part.name not in changed)]
    if "drums" not in changed:
        preserve.append("groove")
    return make_plan(state, events, plan_id, "FOLLOW", actions, preserve, {}, 4, "恢复刚才的伴奏设置。", [])
