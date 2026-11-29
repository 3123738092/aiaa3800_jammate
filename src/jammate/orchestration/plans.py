"""Bind trusted runtime metadata to a planner's musical decision."""
from dataclasses import asdict

from jammate.contracts import BandPlan


def make_plan(state, events, plan_id, strategy, actions, preserve, transport, bars, reason, unresolved, **intent):
    return BandPlan.from_dict({"schema_version": "1.0.0", "session_id": state.session_id,
        "plan_id": plan_id, "based_on_state_version": state.state_version,
        "trigger_event_ids": [e.event_id for e in events], "strategy": strategy,
        "effective_at": {"bar": state.position.next_bar, "beat": 0.}, "valid_for_bars": bars,
        "preserve": list(dict.fromkeys(preserve)), "actions": actions, "transport": transport,
        "plan_confidence": None, "reason": reason, "unresolved": unresolved, **intent})


def preserve_part_textures(plan, state):
    """Apply texture edits only to sounding parts or parts joining this turn."""
    if not any(action["action"] == "SET_TEXTURE" for action in plan.actions):
        return plan
    data = plan.to_dict()
    preserve = set(data["preserve"])
    joining = {action["scope"] for action in data["actions"] if action["action"] == "ADD_LAYER"}
    texture = asdict(state.texture)
    protected = {layer.name: texture[layer.name] for layer in state.layers
                 if layer.name in texture and (f"layer:{layer.name}" in preserve
                                               or (not layer.active and layer.name not in joining))}
    if "groove" in preserve:
        protected["drums"] = state.texture.drums
    actions = []
    for action in data["actions"]:
        if action["action"] == "SET_TEXTURE":
            action["parameters"].update(protected)
            if action["parameters"] == texture:
                continue
        actions.append(action)
    data["actions"] = actions
    if (not any(action["action"] != "PRESERVE" for action in actions)
            and len(actions) < len(plan.actions) and not data["unresolved"] and not data["transport"]
            and "allow_initiative" not in data and "style" not in data):
        data["unresolved"] = ["这次织体调整没有作用到正在演奏的声部，当前演奏保持不变。"]
    return BandPlan.from_dict(data)
