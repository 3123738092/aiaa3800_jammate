"""LLM-first musical decisions with strict output checks and an explicit hold fallback."""
from __future__ import annotations

import json
import re
import time
import uuid
from contextlib import ExitStack
from dataclasses import dataclass
from importlib.resources import files

from jsonschema import Draft202012Validator

from jammate.contracts import BandPlan, PlanError
from jammate.contracts.input_event import _json_values, _unique_object
from jammate.generate.harmony import harmony_cycle
from jammate.instruments import ADDED_INSTRUMENTS, MAX_JAM_LAYERS, added_program, gm_program
from jammate.render.mrt2_style import STYLE_LIMIT, english_style
from .plans import make_plan
from .llm_config import LLMConfig, LLMConfigurationError
from .transitions import project
from .context import select_state
from .tempo_intent import explicit_tempo, requested_compound_tempo, speech_clauses, tempo_hold, validate_tempo_plan
from .explicit_request import explicit_mix_plan, explicit_request, request_hold, validate_request_plan
from .initiative import initiative_plan
from .key_intent import explicit_key_plan
from .addition_intent import asks_for_instruments
from .progression_intent import asks_for_new_progression, explicit_progression_plan, requested_ordinal_cycle


_CHANGE_GENRE = re.compile(r"(?:换|改|切换)(?:成|为|到).+(?:风格|曲风)|"
                           r"\b(?:switch|change)\b.*\b(?:genre|style)\b")
_KEEP_GENRE = re.compile(
    r"(?:不要|别|不必)(?:再)?(?:改变|更换|切换|改|换)"
    r"(?:(?:成|为|到)?(?:其他|别的|另一种)|(?:原有|当前|现在的|原来的|这个)?)的?(?:风格|曲风)|"
    r"(?:保持|保留|沿用)(?:原来|原有|原|当前|现有)?的?(?:风格|曲风)|"
    r"\b(?:keep|retain|do not change) (?:the )?(?:(?:current|same|existing|original) )?(?:genre|style)\b"
)


class ProviderFailure(RuntimeError):
    """Only a stable error category/status, never a provider body or credential."""
    def __init__(self, kind, status=None):
        super().__init__(kind)
        self.kind, self.status = kind, status


@dataclass(frozen=True)
class ModelReply:
    text: str
    model: str
    usage: dict


def _model_reply(content, model, usage):
    if not isinstance(content, str) or not content.strip():
        raise ProviderFailure("empty_output")
    counts = usage.model_dump() if usage is not None else {}
    return ModelReply(content, model, {key: counts[key] for key in (
        "input_tokens", "output_tokens", "prompt_tokens", "completion_tokens", "total_tokens",
    ) if key in counts})


def _route_to_address(origin, address, request):
    if (request.url.scheme, request.url.host, request.url.port) == (origin.scheme, origin.host, origin.port):
        request.headers["Host"] = origin.netloc.decode("ascii")
        request.extensions["sni_hostname"] = origin.host
        request.url = request.url.copy_with(host=address)


def _load_decision_json(content):
    """Parse a model reply, recovering one outer markdown-fence wrap.

    Weaker models often wrap a valid object in ```json fences. Recover the inner
    JSON once; the decision schema still validates every field afterwards.
    """
    try:
        decision = json.loads(content, object_pairs_hook=_unique_object)
        _json_values(decision)
        return decision
    except (ValueError, RecursionError):
        start, end = content.find("{"), content.rfind("}")
        if start == -1 or end <= start:
            raise PlanError("invalid JSON: no markdown fences, "
                            "duplicate keys or nonfinite numbers") from None
        try:
            decision = json.loads(content[start:end + 1], object_pairs_hook=_unique_object)
            _json_values(decision)
            return decision
        except (ValueError, RecursionError):
            raise PlanError("invalid JSON: no markdown fences, "
                            "duplicate keys or nonfinite numbers") from None


def available_instruments(state, soundfont_programs):
    if len(state.layers) >= MAX_JAM_LAYERS:
        return []
    used = {added_program(layer.name) for layer in state.layers}
    from_soundfont = [{"name": f"gm_{program}", "label": label} for program, label in (soundfont_programs or {}).items()
                      if program not in used]
    local = [{"name": name, "label": instrument.label, "role": instrument.role}
             for name, instrument in ADDED_INSTRUMENTS.items()
             if instrument.midi_program not in used and instrument.midi_program not in (soundfont_programs or {})]
    return local + from_soundfont


def decision_schema(state=None, plan_id=None, *, soundfont_programs=None, mrt2_style_enabled=False):
    schema = json.loads(files(__package__).joinpath("llm_decision.schema.json").read_text(encoding="utf-8"))
    if mrt2_style_enabled:
        schema["required"].append("style")
        schema["properties"]["style"] = {"type": ["string", "null"], "minLength": 1, "maxLength": STYLE_LIMIT}
    if state is not None:
        layer_names = [layer.name for layer in state.layers]
        new_names = [item["name"] for item in available_instruments(state, soundfont_programs)]
        allowed = ["tempo", "key", "progression", "groove", "playing", *(f"layer:{name}" for name in layer_names)]
        if state.current_motif_id:
            allowed.append(f"motif:{state.current_motif_id}")
        schema["properties"]["preserve"]["items"] = {"type": "string", "enum": allowed}
        branches = []
        for branch in schema["properties"]["actions"]["items"]["anyOf"]:
            name = branch["properties"]["action"]["enum"][0]
            params = branch["properties"]["parameters"]["properties"]
            scopes = branch["properties"]["scope"]["enum"]
            if name == "INTRODUCE_LAYER":
                scopes[:] = new_names
                if not scopes:
                    continue
            elif name in {"PRESERVE", "BUILD", "SIMPLIFY", "ADJUST_FEEL", "ADD_LAYER", "REMOVE_LAYER"}:
                scopes[:] = [scope for scope in scopes if scope not in ADDED_INSTRUMENTS or scope in layer_names]
                scopes.extend(layer for layer in layer_names if gm_program(layer) is not None)
            if name in {"ECHO_MOTIF", "VARY_MOTIF"}:
                if not state.motifs:
                    continue
                params["motif_id"]["enum"] = [m.motif_id for m in state.motifs]
            elif name == "INTRODUCE_MOTIF":
                params["motif_id"]["enum"] = [f"motif_{plan_id}"]
            elif name == "ADJUST_FEEL":
                scopes.extend(new_names)
                params["rhythm_event_id"]["enum"] = [None] + [r.event_id for r in state.rhythm_sources]
            branches.append(branch)
        schema["properties"]["actions"]["items"]["anyOf"] = branches
    return schema


def _bind_new_bass_level(actions, state):
    """Resolve a level adjustment on the sole bass introduced by this reply."""
    if state.layer("bass").active:
        return
    bass = [action["scope"] for action in actions if action["action"] == "INTRODUCE_LAYER"
            and gm_program(action["scope"]) in range(32, 40)]
    if len(bass) != 1:
        return
    for action in actions:
        if (action["action"] == "ADJUST_FEEL" and action["scope"] == "bass"
                and set(action["parameters"]) == {"level_delta"} and action["parameters"]["level_delta"]):
            action["scope"] = bass[0]


def event_context(event):
    """Select music/text, never dereference/upload local files or opaque provenance."""
    data = event.to_dict() if hasattr(event, "to_dict") else event
    result = {k: data[k] for k in ("event_id", "source", "event_type", "started_at", "ended_at", "confidence")}
    if target := data.get("provenance", {}).get("target"):
        result["target"] = target
    if data["event_type"] == "musical_phrase":
        melody = data["payload"]["melody"]
        result["payload"] = {k: melody[k] for k in ("status", "notes", "tempo", "key", "selectedResult", "timebase")}
        result["payload"]["audio_duration_s"] = melody["source"]["durationSec"]
        result["registered_motif_id"] = f"motif_{data['event_id']}"
    else:
        result["payload"] = data["payload"]
    return result


def build_context(events, state, plan_id, history=(), *, selection=None, soundfont_programs=None):
    if selection is None:
        state, selection = select_state(events, state)
    recent = []
    for turn in history[-6:]:
        recent.append({**turn, "events": [event_context(e) for e in turn["events"]]})
    # Put the CURRENT event last. last_feedback/history are context, not new requests.
    active_names = {layer.name: soundfont_programs[program] for layer in state.layers
                    if (program := gm_program(layer.name)) is not None and program in (soundfont_programs or {})}
    current_chords = [chord.name for chord in harmony_cycle(state)] if state.key is not None else []
    state_data = state.to_dict()
    current_texts = {event.payload.get("text") for event in events
                     if event.event_type == "speech" and isinstance(event.payload.get("text"), str)}
    if state_data.get("interaction", {}).get("last_feedback") in current_texts:
        # The current trigger's text repeats in last_feedback. Hide the duplicate
        # so models cannot misread a new request as historical feedback.
        state_data["interaction"]["last_feedback"] = None
    return {"recent_turns": recent, "state": state_data, "context_selection": selection, "new_motif_id": f"motif_{plan_id}",
            "available_instruments": available_instruments(state, soundfont_programs),
            "soundfont_layer_labels": active_names,
            "current_chord_cycle": current_chords,
            "events": [event_context(e) for e in events]}


class OpenAIProvider:
    def __init__(self, config: LLMConfig, *, client=None, schema_name="jammate_decision_v1"):
        self.config = config
        self.schema_name = schema_name
        if client is None:
            try:
                from openai import OpenAI
            except ImportError:
                raise LLMConfigurationError("Install the optional dependency: pip install -e .[llm]") from None
            client = OpenAI(api_key=config.api_key, base_url=config.base_url,
                            timeout=config.timeout_s, max_retries=0)
        self.client = client

    def _complete_compatible(self, client, messages, schema, deadline):
        instruction = "Return exactly one JSON object matching this JSON Schema. " + json.dumps(
            schema, ensure_ascii=False, separators=(",", ":"))
        prompt = [{**messages[0], "content": messages[0]["content"] + "\n" + instruction}, *messages[1:]]
        if self.config.provider == "dashscope":
            enable_thinking = self.config.model == "qwen4-max"
            extras = {"enable_thinking": enable_thinking}
            if enable_thinking:
                extras["reasoning_effort"] = self.config.reasoning_effort or "low"
        else:
            extras = {"thinking": {"type": "disabled"}}

        content, finish_reason, usage = [], None, None
        model = self.config.model
        with client.chat.completions.create(model=model, messages=prompt, response_format={"type": "json_object"},
                max_tokens=self.config.max_output_tokens, extra_body=extras, stream=True,
                stream_options={"include_usage": True}) as stream:
            for chunk in stream:
                if time.monotonic() >= deadline:
                    raise ProviderFailure("timeout")
                model = chunk.model or model
                if chunk.usage is not None:
                    usage = chunk.usage
                for choice in chunk.choices or ():
                    if choice.delta.refusal or choice.finish_reason == "content_filter":
                        raise ProviderFailure("refusal")
                    if choice.delta.content:
                        content.append(choice.delta.content)
                    if choice.finish_reason is not None:
                        finish_reason = choice.finish_reason
        if time.monotonic() >= deadline:
            raise ProviderFailure("timeout")
        if finish_reason != "stop":
            raise ProviderFailure("incomplete_output")
        return _model_reply("".join(content), model, usage)

    def complete(self, messages, schema, timeout_s):
        from httpx import Client, ConnectError, ConnectTimeout, Timeout, TimeoutException, TransportError, URL
        from openai import APIConnectionError, APIError, APIStatusError, APITimeoutError

        deadline = time.monotonic() + timeout_s
        format_spec = {"type": "json_schema", "name": self.schema_name, "strict": True, "schema": schema}
        try:
            client = self.client.with_options(timeout=timeout_s, max_retries=0)
            if self.config.api == "responses":
                options = {"reasoning": {"effort": self.config.reasoning_effort}} if self.config.reasoning_effort is not None else {}
                response = client.responses.create(model=self.config.model, input=messages,
                    text={"format": format_spec}, max_output_tokens=self.config.max_output_tokens, store=False, **options)
                if any(getattr(c, "type", None) == "refusal" for o in response.output for c in getattr(o, "content", ())):
                    raise ProviderFailure("refusal")
                if response.status != "completed":
                    raise ProviderFailure("incomplete_output")
                content = response.output_text
            elif self.config.provider in {"dashscope", "deepseek"}:
                for attempt in range(3):
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise ProviderFailure("connect_timeout")
                    try:
                        with ExitStack() as transport:
                            options = {}
                            if not attempt and (address := self.config.connect_address):
                                origin = URL(self.config.base_url)
                                http = Client(event_hooks={"request": [lambda r: _route_to_address(origin, address, r)]},
                                              follow_redirects=False, trust_env=False)
                                options["http_client"] = transport.enter_context(http)
                            client = self.client.with_options(timeout=Timeout(remaining, connect=min(remaining, 5.)),
                                                              max_retries=0, **options)
                            return self._complete_compatible(client, messages, schema, deadline)
                    except APIConnectionError as error:
                        cause = error.__cause__
                        if not isinstance(cause, (ConnectTimeout, ConnectError)):
                            raise
                        if attempt == 2:
                            kind = "connect_timeout" if isinstance(cause, ConnectTimeout) else "connection"
                            raise ProviderFailure(kind) from None
            else:
                options = {"reasoning_effort": self.config.reasoning_effort} if self.config.reasoning_effort is not None else {}
                response = client.chat.completions.create(model=self.config.model, messages=messages,
                    response_format={"type": "json_schema", "json_schema": {k: v for k, v in format_spec.items() if k != "type"}},
                    max_completion_tokens=self.config.max_output_tokens, store=False, **options)
                if not response.choices:
                    raise ProviderFailure("empty_output")
                choice = response.choices[0]
                if choice.message.refusal:
                    raise ProviderFailure("refusal")
                if choice.finish_reason != "stop":
                    raise ProviderFailure("incomplete_output")
                content = choice.message.content
        except (APITimeoutError, TimeoutException):
            raise ProviderFailure("timeout") from None
        except APIStatusError as exc:
            kind = {401: "authentication", 403: "permission", 429: "rate_limit"}.get(exc.status_code, "http_error")
            raise ProviderFailure(kind, exc.status_code) from None
        except (APIConnectionError, TransportError):
            raise ProviderFailure("connection") from None
        except APIError:
            raise ProviderFailure("provider_error") from None
        except json.JSONDecodeError:
            raise ProviderFailure("incomplete_output") from None
        return _model_reply(content, response.model, response.usage)


def validate_plan(plan, events, state):
    """Execution invariants, not a second natural-language interpreter."""
    target = project(state, plan)
    data = plan.to_dict()
    if ((intent := requested_compound_tempo(events)) is not None and not intent.refusal(state)
            and target.tempo_bpm != float(intent.target(state))):
        raise PlanError(f"transport must apply {intent.target(state)} BPM even if a separate request is unavailable")
    if (cycle := requested_ordinal_cycle(events, state)) is not None and harmony_cycle(target) != cycle:
        expected = " → ".join(chord.name for chord in cycle)
        raise PlanError(f"exact chord replacement requires {expected}; keep the other chords in order")
    has_style_clause = any(
        re.fullmatch(r"[\w\s]{1,24}(?:风情|风格|曲风|氛围)", clause)
        and not re.search(r"不|别|保持|保留|沿用|延续|什么|哪种|分析|介绍|解释",
                          clause.replace("能不能", "").replace("可不可以", ""))
        for event in events for clause in speech_clauses((event,))
    )
    if (has_style_clause and data["transport"].get("playing") is not False
            and "style" not in data
            and not any(a["action"] == "SET_TEXTURE" for a in data["actions"])
            and not any(re.search(r"风情|风格|氛围|style", item, re.I) for item in data["unresolved"])):
        raise PlanError("the request includes a style direction; use SET_TEXTURE or explain that request explicitly")
    if asks_for_new_progression(events):
        actions = {action["action"] for action in data["actions"]}
        if (actions - {"SET_PROGRESSION", "PRESERVE"} or target.key != state.key
                or target.tempo_bpm != state.tempo_bpm or target.playing != state.playing or target.style != state.style):
            raise PlanError("a progression-only request must keep key, transport and other musical controls")
        if "SET_PROGRESSION" not in actions and (state.key is not None or not data["unresolved"]):
            raise PlanError("SET_PROGRESSION is available; choose a different chord cycle in the current key")
    if asks_for_instruments(events):
        actions = {action["action"] for action in data["actions"]}
        if (actions - {"INTRODUCE_LAYER", "PRESERVE"}
                or target.tempo_bpm != state.tempo_bpm or target.playing != state.playing or target.style != state.style):
            raise PlanError("an unspecified instrument addition must keep the existing arrangement and transport")
        if "INTRODUCE_LAYER" not in actions and not data["unresolved"]:
            raise PlanError("add a playable instrument or explain why no new instrument was added")
    motifs = [a for a in data["actions"] if a["action"].endswith("MOTIF")]
    if state.interaction.user_active and motifs:
        raise PlanError("user_active: do not issue a lead response while the user is performing")
    idle_only = all(e.event_type == "session_control" and e.payload["command"] == "idle" for e in events)
    if idle_only and not state.interaction.allow_initiative and (data["transport"] or "style" in data
            or any(action["action"] != "PRESERVE" for action in data["actions"])):
        raise PlanError("automatic changes are disabled for this session")
    if idle_only and state.interaction.awaiting_user and motifs:
        raise PlanError("awaiting_user: an idle-only turn cannot produce another motif")
    can_request_start = any(e.event_type == "speech" or (e.event_type == "session_control" and e.payload["command"] == "start") for e in events)
    if not state.playing and target.playing and not can_request_start:
        raise PlanError("audio/idle alone cannot restart a stopped session")
    if motifs and (not target.playing or not target.layer("lead").active or target.layer("lead").level == 0):
        raise PlanError("motif response needs playing and audible lead")
    if target.key is None and any(motif["action"] == "INTRODUCE_MOTIF" for motif in motifs):
        raise PlanError("introducing a new motif needs a configured key")
    if motifs and "layer:lead" in data["preserve"]:
        raise PlanError("a new lead utterance cannot preserve the lead track")
    for action in motifs:
        if action["action"] != "INTRODUCE_MOTIF":
            end = max(n.end for n in state.motif(action["parameters"]["motif_id"]).notes)
            if action["action"] == "ECHO_MOTIF" and end > target.beats_per_bar * data["valid_for_bars"]:
                raise PlanError("valid_for_bars is too short for the original motif including rests")
    if "groove" in data["preserve"]:
        before, after = state.layer("drums"), target.layer("drums")
        if (before.active, before.density) != (after.active, after.density):
            raise PlanError("cannot preserve groove while removing/simplifying drums")
    # The renderer ramps one level target per layer. Avoid overlapping writes
    # whose order/duration would otherwise be ambiguous.
    writes = set()
    for action in data["actions"]:
        name, params = action["action"], action["parameters"]
        if name == "ADJUST_FEEL" and not params:
            raise PlanError("ADJUST_FEEL requires a setting to adjust")
        prop = "level" if name == "BUILD" or params.get("level_delta") else "density" if name == "SIMPLIFY" or "density" in params else "active" if name in {"INTRODUCE_LAYER", "ADD_LAYER", "REMOVE_LAYER"} else None
        if prop:
            names = tuple(layer.name for layer in target.layers) if action["scope"] == "band" else (action["scope"],)
            for layer in names:
                if (layer, prop) in writes:
                    raise PlanError("consolidate repeated writes to the same layer property")
                writes.add((layer, prop))
    return plan


class LLMAgent:
    def __init__(self, config: LLMConfig, *, provider=None, max_attempts=2, fallback="hold",
                 max_context_chars=100000, execution_validator=None, arrangement_enabled=False,
                 direct_bass_enabled=False, soundfont_programs=None, capture_replies=False, mrt2_style_enabled=False):
        if max_attempts not in (1, 2) or fallback not in {"hold", "rule", "error"}:
            raise ValueError("use one or two attempts and fallback hold/rule/error")
        self.config, self.provider = config, provider or OpenAIProvider(config)
        self.max_attempts, self.fallback, self.max_context_chars = max_attempts, fallback, max_context_chars
        if execution_validator is None:
            from .offline import prepare_plan
            execution_validator = prepare_plan
        self.execution_validator = execution_validator
        self.arrangement_enabled = arrangement_enabled
        self.direct_bass_enabled = direct_bass_enabled
        self.soundfont_programs = dict(soundfont_programs or {})
        self.capture_replies = capture_replies
        self.mrt2_style_enabled = mrt2_style_enabled
        self.last_trace = {}

    def _compile(self, content, events, state, plan_id, *, schema=None):
        if not isinstance(content, str) or len(content) > 64000:
            raise PlanError("response must be a bounded JSON object")
        decision = _load_decision_json(content)
        if isinstance(decision, dict):
            # The host binds session/plan IDs. A model-echoed plan_id is ignored,
            # never trusted: a forged ID cannot name this plan anyway.
            decision.pop("plan_id", None)
            if "reason" not in decision and isinstance(decision.get("explanation"), str):
                decision["reason"] = decision["explanation"]
            decision.pop("explanation", None)
            if self.mrt2_style_enabled:
                decision.setdefault("style", None)
            if isinstance(decision.get("actions"), list):
                for action in decision["actions"]:
                    if (isinstance(action, dict) and action.get("action") == "VARY_MOTIF"
                            and isinstance(action.get("parameters"), dict)):
                        action["parameters"].setdefault("keep_prefix_onsets", None)
        if schema is None:
            schema = decision_schema(state, plan_id, soundfont_programs=self.soundfont_programs,
                                     mrt2_style_enabled=self.mrt2_style_enabled)
        error = next(Draft202012Validator(schema).iter_errors(decision), None)
        if error:
            if error.validator == "anyOf" and isinstance(error.instance, dict):
                branch = next((b for b in schema["properties"]["actions"]["items"]["anyOf"]
                               if b["properties"]["action"]["enum"][0] == error.instance.get("action")), None)
                if branch:
                    error = next(Draft202012Validator(branch).iter_errors(error.instance), error)
            raise PlanError(f"decision schema violation at {'.'.join(map(str, error.absolute_path))}: {error.message[:240]}")
        actions = [{**a, "parameters": {k: v for k, v in a["parameters"].items() if v is not None}} for a in decision["actions"]]
        _bind_new_bass_level(actions, state)
        style = decision.get("style")
        if self.mrt2_style_enabled and decision["transport"].get("playing") is not False:
            clauses = [clause for event in events for clause in speech_clauses((event,))]
            if any(_KEEP_GENRE.search(clause) for clause in clauses):
                if style is not None and style != state.style:
                    raise PlanError("keep the current style; set style to null")
            elif (any(_CHANGE_GENRE.search(clause) for clause in clauses) and not style
                  and not any(re.search(r"风格|曲风|genre|style", reason, re.I) for reason in decision["unresolved"])):
                raise PlanError("use the style field for the requested genre; texture changes do not send it to MRT2")
        style_intent = {"style": english_style(style)} if style is not None else {}
        plan = make_plan(state, events, plan_id, decision["strategy"], actions, decision["preserve"],
                               {k: v for k, v in decision["transport"].items() if v is not None},
                               decision["valid_for_bars"], decision["reason"], decision["unresolved"], **style_intent)
        for action in actions:
            if action["action"] == "INTRODUCE_MOTIF" and action["parameters"]["motif_id"] != f"motif_{plan_id}":
                raise PlanError("INTRODUCE_MOTIF must use context.new_motif_id")
        if request := explicit_request(events, state=state):
            validate_request_plan(request, state, plan)
        elif intent := explicit_tempo(events):
            validate_tempo_plan(intent, state, plan)
        validate_plan(plan, events, state)
        if self.execution_validator is project and requested_ordinal_cycle(events, state) is not None:
            # Harmony can invalidate a preserved bass or chordal score even
            # when the layer settings themselves are unchanged.
            from .offline import prepare_plan
            prepare_plan(state, plan)
        self.execution_validator(state, plan)
        return plan

    def decide(self, events, state, *, plan_id=None, history=(), intent_hints=None):
        events = tuple(events)
        if not events or any(e.session_id != state.session_id for e in events):
            raise ValueError("Agent needs a nonempty accepted batch in this session")
        plan_id = plan_id or f"plan_{uuid.uuid4().hex}"
        started = time.monotonic()
        self.last_trace = {"plan_id": plan_id, "based_on_state_version": state.state_version,
                           "requested_model": self.config.model, "api": self.config.api,
                           "reasoning_effort": self.config.reasoning_effort,
                           "attempts": [], "source": "llm"}
        # A Runtime stop is an explicit control signal, never delayed by a network request.
        if any(e.event_type == "session_control" and e.payload["command"] == "stop" for e in events):
            self.last_trace.update(source="system_control", elapsed_ms=0.)
            return make_plan(state, events, plan_id, "LISTEN", [], ["tempo", "key"], {"playing": False}, 1,
                                   "Runtime requested stop", [])
        if plan := (initiative_plan(events, state, plan_id) or explicit_key_plan(events, state, plan_id)
                    or explicit_progression_plan(events, state, plan_id)
                    or explicit_mix_plan(events, state, plan_id)):
            unresolved = plan.to_dict()["unresolved"]
            if unresolved:
                self.last_trace.update(source="request_gate", status="held", reason=unresolved[0])
            else:
                validate_plan(plan, events, state)
                self.execution_validator(state, plan)
                self.last_trace["source"] = "explicit_music_request"
            self.last_trace["elapsed_ms"] = round((time.monotonic() - started) * 1000, 2)
            return plan
        request = explicit_request(events, state=state)
        tempo_intent = None if request else explicit_tempo(events)
        grounded = request or tempo_intent
        if grounded and (reason := grounded.refusal(state)):
            self.last_trace.update(source="request_gate", elapsed_ms=round((time.monotonic() - started) * 1000, 2),
                                   status="held", reason=reason)
            hold = request_hold if request else tempo_hold
            return hold(events, state, plan_id, reason)
        view, selection = select_state(events, state)
        schema = decision_schema(view, plan_id, soundfont_programs=self.soundfont_programs,
                                 mrt2_style_enabled=self.mrt2_style_enabled)
        context_data = build_context(events, view, plan_id, history, selection=selection,
                                     soundfont_programs=self.soundfont_programs)
        if intent_hints:
            context_data = {"classifier_hints": intent_hints, **context_data}
        context = json.dumps(context_data, ensure_ascii=False, allow_nan=False)
        prompt = files(__package__).joinpath("llm_prompt.md").read_text(encoding="utf-8")
        if context_data["available_instruments"]:
            prompt += ("\n\nIf you set the level of a newly introduced instrument in the same turn, "
                       "target its exact scope in ADJUST_FEEL and place that action after INTRODUCE_LAYER.")
        if self.mrt2_style_enabled:
            prompt += (
                "\n\nThis session renders with MRT2. For a change of genre or overall sound, set style "
                "to a short English musical description. Put the requested genre first and separate cues by commas. "
                "Keep existing sound cues only when compatible or explicitly requested. Keep tempo, meter, key, "
                "motifs and the current lineup unless the user requests a change. An explicit drum-only request "
                "must stay drum-only even when the new genre usually has other parts. SET_TEXTURE can independently "
                "change the note patterns, but it cannot pass a genre to the model. Set style to null when keeping "
                "the current sound, and never put arrangement instructions, reasons or omitted instruments in style."
            )
        if request:
            prompt += "\n\n" + request.guide(state)
        elif (intent := requested_compound_tempo(events)) is not None and not intent.refusal(state):
            prompt += (
                f"\n\nThe user explicitly requests {intent.target(state)} BPM. Set transport.tempo_bpm "
                "to that value and omit tempo from preserve if it changes. Apply the independent musical "
                "changes that the current state supports. If an adjustment targets a part that is absent "
                "or muted, report it in unresolved unless the user also asks for that part to play. "
                "To keep the melody, use layer:lead and only use motif:<id> when that ID appears in the schema."
            )
        if (cycle := requested_ordinal_cycle(events, state)) is not None:
            expected = " → ".join(chord.name for chord in cycle)
            prompt += (
                f"\n\nThe requested indexed chord replacement yields exactly {expected} in that order. "
                "Use SET_PROGRESSION unless this is already the current cycle. Keep the drum groove, "
                "timing and melody unless separately requested. Let bass and chordal parts follow "
                "the new harmony, without claiming their notes are unchanged. Apply independent "
                "supported changes and put any unavailable effects, such as per-instrument reverb "
                "or delay, in unresolved. An effect request alone does not grant permission to add "
                "a missing instrument or substitute volume or density changes."
            )
        if self.direct_bass_enabled:
            prompt += (
                "\n\nThe user selected direct bass arrangement. A separate model can write a complete bass part "
                "for a 1–4 bar clip, while the renderer keeps all other parts from the plan. "
                "For an explicit request to write or reshape the bass line, use FOLLOW or RESPOND with one "
                "ADJUST_FEEL action scoped to bass, level_delta=0, and no other actions affecting the bass or band. "
                "Preserve unrequested layers, tempo, key, and groove. Keep the number of bars within 1–4 when "
                "compatible with the request. Do not mark the bass as preserved when authorizing a new bass line. "
                "For an unqualified whole-band opening with INTRODUCE_MOTIF, leave bass available unless "
                "the user asks to preserve it. "
                "The original user request reaches the bass model; explain the delegation, not specific edits. "
                "Keep stop, mute, preserve and ordinary band commands as their usual actions."
            )
        elif self.arrangement_enabled:
            prompt += (
                "\n\nThis session also has an optional note arranger, with access to the current event and final plan. "
                "For explicit local timing, articulation, accent placement or hit-removal requests, use scoped "
                "ADJUST_FEEL on drums, bass or keys and set level_delta to 0 if the overall level should stay the same. "
                "That grants permission to edit the existing onset groups without changing the state-level setting. "
                "Use a nonzero level_delta for a deterministic volume change. If both timing and level change, "
                "include a separate scoped ADJUST_FEEL with level_delta set to 0 to authorize the timing edit. "
                "Keep tempo, key, motif and unrequested layers preserved. Keep groove when compatible with the request. "
                "Never choose timing or hit-removal edits against a user rhythm anchor, never change lead or invent notes. "
                "Describe the requested local edit as delegated; only the arranger result establishes what changed. "
                "If the user asks to write a new bassline, guitar riff or other pitched accompaniment in a "
                "drums-only session with no key, the request permits choosing an initial tonal center unless "
                "the user forbids it. Include SET_KEY before adding the requested pitched part, keep the drums and "
                "groove, and leave the progression and all other layers alone. State which initial key you chose."
            )
        messages = [{"role": "system", "content": prompt},
                    {"role": "user", "content": context}]
        request_size = lambda: len(json.dumps({"messages": messages, "schema": schema}, ensure_ascii=False, allow_nan=False))
        # Drop whole old turns, never slice the current user input or melody.
        while request_size() > self.max_context_chars and context_data["recent_turns"]:
            context_data["recent_turns"].pop(0)
            selection["older_history_dropped"] += 1
            messages[1]["content"] = json.dumps(context_data, ensure_ascii=False, allow_nan=False)
        self.last_trace.update(context_selection=dict(selection), context_chars=len(messages[1]["content"]),
                               schema_chars=len(json.dumps(schema, ensure_ascii=False)), request_chars=request_size())
        failure = "invalid_output"
        for attempt in range(self.max_attempts):
            # Includes output schema, system prompt and any repair messages.
            if request_size() > self.max_context_chars:
                failure = "context_too_large"
                break
            remaining = self.config.timeout_s - (time.monotonic() - started)
            if remaining <= 0:
                failure = "timeout"
                break
            record = {"attempt": attempt + 1, "request_chars": request_size()}
            self.last_trace["attempts"].append(record)
            try:
                reply = self.provider.complete(messages, schema, remaining)
                record.update(model=reply.model, usage=reply.usage)
                if self.capture_replies and isinstance(reply.text, str):
                    raw = reply.text
                    if self.config.api_key:
                        raw = raw.replace(self.config.api_key, "[redacted]")
                    record.update(reply=raw[:8000], reply_truncated=len(raw) > 8000)
                if time.monotonic() - started > self.config.timeout_s:
                    raise ProviderFailure("timeout")
                plan = self._compile(reply.text, events, state, plan_id, schema=schema)
                record["status"] = "accepted"
                self.last_trace["elapsed_ms"] = round((time.monotonic() - started) * 1000, 2)
                return plan
            except ProviderFailure as exc:
                failure = exc.kind
                record.update(status="provider_failure", kind=exc.kind, http_status=exc.status)
                break  # Authentication, refusal, quota and timeout do not trigger blind retries.
            except (ValueError, StopIteration) as exc:
                failure = "invalid_output"
                record.update(status="invalid_output", validation_error=str(exc)[:240])
                # This is feedback on a model proposal, never a state mutation.
                messages.extend([{"role": "assistant", "content": reply.text[:64000]},
                                 {"role": "user", "content": "The proposal failed validation: " + str(exc)[:500] + ". Return one corrected JSON decision. The original state is unchanged."}])
        self.last_trace.update(source="fallback", failure=failure, elapsed_ms=round((time.monotonic() - started) * 1000, 2))
        if self.fallback == "error":
            raise ProviderFailure(failure)
        if self.fallback == "rule":
            from .agent import RuleAgent
            try:
                plan = RuleAgent().decide(events, state, plan_id=plan_id)
                if request:
                    validate_request_plan(request, state, plan)
                elif tempo_intent:
                    validate_tempo_plan(tempo_intent, state, plan)
                validate_plan(plan, events, state)
                self.execution_validator(state, plan)
                self.last_trace["fallback"] = "rule"
                return plan
            except (ValueError, StopIteration):
                pass
        self.last_trace["fallback"] = "hold"
        return make_plan(state, events, plan_id, "LISTEN", [], ["tempo", "key", "playing"], {}, 1,
                               "模型决策暂不可用，保持当前伴奏。", [f"llm_unavailable:{failure}"])
