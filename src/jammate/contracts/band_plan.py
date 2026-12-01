"""Renderer-independent decisions, including optional musical style intent."""
from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from importlib.resources import files
from pathlib import Path

from jsonschema import Draft202012Validator

from jammate.instruments import added_program
from .input_event import _json_values, read_json

MAX_PLAN_BARS = 24


class PlanError(ValueError):
    pass


@lru_cache(maxsize=1)
def _validator():
    schema = json.loads(files("jammate.contracts").joinpath("band_plan.schema.json").read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


@dataclass(frozen=True, init=False)
class BandPlan:
    _json: str

    def __init__(self, data: dict):
        _json_values(data)
        data = json.loads(json.dumps(data, allow_nan=False))
        error = next(_validator().iter_errors(data), None)
        if error:
            raise PlanError(f"{'.'.join(map(str, error.absolute_path))}: {error.message}")
        if (reference := data.get("audio_reference_event_id")) and reference not in data["trigger_event_ids"]:
            raise PlanError("audio reference must belong to the current input batch")
        for action in data["actions"]:
            params = action["parameters"]
            allowed = {"PRESERVE": set(), "ECHO_MOTIF": {"motif_id"}, "VARY_MOTIF": {"motif_id", "keep_prefix_onsets", "reply_on_grid"},
                       "INTRODUCE_MOTIF": {"motif_id"}, "BUILD": {"duration_bars"}, "SIMPLIFY": {"duration_bars"},
                       "ADJUST_FEEL": {"rhythm_event_id", "level_delta", "brightness", "density", "articulation"},
                       "INTRODUCE_LAYER": set(), "ADD_LAYER": set(), "REMOVE_LAYER": set(),
                       "SET_KEY": {"tonic", "mode"}, "SET_PROGRESSION": {"chords"},
                       "SET_TEXTURE": {"scale", "drums", "bass", "keys"}, "FILL": {"fill_every_bars"}}
            if not set(params) <= allowed[action["action"]]:
                raise PlanError("parameters do not belong to this action")
            if action["action"] == "FILL" and (
                action["scope"] != "drums" or data["valid_for_bars"] != 1 or len(data["actions"]) != 1
                or data["transport"] or "style" in data or reference
                or {"groove", "layer:drums"}.intersection(data["preserve"])
            ):
                raise PlanError("FILL requires one authorized drum bar without other edits")
            if "density" in params and (set(params) != {"density"} or action["scope"] in {"band", "lead", "motif"}):
                raise PlanError("a density target applies to one accompaniment layer")
            if "articulation" in params:
                scope = "bass" if params["articulation"] == "elastic" else "drums"
                if set(params) != {"articulation"} or action["scope"] != scope:
                    raise PlanError("articulation must target its existing score layer")
            if action["action"] == "INTRODUCE_LAYER" and added_program(action["scope"]) is None:
                raise PlanError("INTRODUCE_LAYER requires an instrument from the playable catalogue")
            if action["action"] in {"SET_KEY", "SET_PROGRESSION", "SET_TEXTURE"} and (action["scope"] != "band" or set(params) != allowed[action["action"]]):
                raise PlanError(f"{action['action']} requires band scope and all parameters")
            if params.get("duration_bars", 1) > data["valid_for_bars"]:
                raise PlanError("action duration exceeds plan lifetime")
            if action["action"] in {"ECHO_MOTIF", "VARY_MOTIF", "INTRODUCE_MOTIF"} and "motif_id" not in params:
                raise PlanError("motif action requires parameters.motif_id")
            if "keep_prefix_onsets" in params and type(params["keep_prefix_onsets"]) is not int:
                raise PlanError("keep_prefix_onsets must count whole attacks")
            if "reply_on_grid" in params and (data["valid_for_bars"] != 1 or "keep_prefix_onsets" in params):
                raise PlanError("a short gridded reply takes one bar without an exact prefix")
        if data["strategy"] == "INITIATE" and not any(a["action"] == "INTRODUCE_MOTIF" for a in data["actions"]):
            raise PlanError("INITIATE needs an INTRODUCE_MOTIF action")
        motifs = [a for a in data["actions"] if a["action"] in {"ECHO_MOTIF", "VARY_MOTIF", "INTRODUCE_MOTIF"}]
        if len(motifs) > 1 or any(a["scope"] not in {"lead", "motif"} for a in motifs):
            raise PlanError("baseline supports one lead/motif response per plan")
        if "response_voice" in data and (not motifs or data["valid_for_bars"] != 1
                                         or "keep_prefix_onsets" in motifs[0]["parameters"]):
            raise PlanError("a scoped response voice needs a single-bar phrase without an exact prefix")
        for action in ("SET_KEY", "SET_PROGRESSION", "SET_TEXTURE"):
            if sum(a["action"] == action for a in data["actions"]) > 1:
                raise PlanError(f"a plan can specify {action} only once")
        if data["transport"].get("playing") is False and (data["actions"] or "style" in data or reference):
            raise PlanError("stop control cannot also request musical actions")
        object.__setattr__(self, "_json", json.dumps(data, ensure_ascii=False, sort_keys=True))

    def to_dict(self):
        return json.loads(self._json)

    @classmethod
    def from_dict(cls, data):
        return cls(data)

    @classmethod
    def load(cls, path):
        return cls(read_json(path))

    @property
    def plan_id(self):
        return self.to_dict()["plan_id"]

    @property
    def based_on_state_version(self):
        return self.to_dict()["based_on_state_version"]

    @property
    def actions(self):
        return self.to_dict()["actions"]

    def write(self, path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return path
