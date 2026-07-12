"""Villagers: load them from YAML, build their prompts, and turn LLM output
into concrete actions. The per-tick orchestration lives in ``simulation.py``.
"""

from __future__ import annotations

import json
import random
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .world import LOCATION_LABELS, LOCATIONS, Pos, World, clock_string, phase_for

ACTIONS = ("move", "talk", "activity", "wander")

# Social hubs villagers drift toward when they want company.
HUBS = ("cafe", "plaza", "market")


@dataclass
class Routine:
    """A time-of-day / job nudge that shapes what a villager wants to do."""
    text: str
    action: str          # suggested action
    target: str          # suggested place/activity/person
    wants_sleep: bool = False


@dataclass
class Villager:
    name: str
    color: str
    job: str
    personality: str
    goals: list[str]
    spawn: str
    personality_note: str = ""

    # runtime state
    pos: Pos = field(default_factory=lambda: Pos(0, 0))
    target: str | None = None          # named location we're walking to
    target_person: str | None = None   # villager we're trying to reach to talk
    thought: str = "Just waking up."
    action_label: str = "idle"
    speech: str = ""
    speech_until: float = 0.0          # wall-clock deadline (decoupled from speed)
    busy_until: int = 0                # in conversation / activity until this tick
    last_decided: int = -999
    last_reflected: int = 0

    # needs (0..1) — decay over the day and steer behaviour
    energy: float = 1.0
    social: float = 0.6
    asleep: bool = False

    @property
    def home(self) -> str:
        """Where this villager sleeps — a house if they have one, else their spawn."""
        return self.spawn

    def id(self) -> str:
        return self.name.lower()

    def to_payload(self, world: World) -> dict:
        return {
            "id": self.id(),
            "name": self.name,
            "color": self.color,
            "job": self.job,
            "x": self.pos.x,
            "y": self.pos.y,
            "thought": self.thought,
            "action": self.action_label,
            "speech": self.speech,
            "location": world.location_of(self.pos.x, self.pos.y),
            "target": self.target,
            "energy": round(self.energy, 2),
            "social": round(self.social, 2),
            "asleep": self.asleep,
        }


def load_villagers(path: str | Path, world: World) -> list[Villager]:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    villagers: list[Villager] = []
    for entry in data["villagers"]:
        spawn = entry.get("spawn", "plaza")
        anchor = world.anchor(spawn) or Pos(world.width // 2, world.height // 2)
        villagers.append(
            Villager(
                name=entry["name"],
                color=entry.get("color", "#cccccc"),
                job=entry.get("job", "villager"),
                personality=" ".join(entry.get("personality", "").split()),
                goals=list(entry.get("goals", [])),
                spawn=spawn,
                personality_note=entry.get("personality_note", ""),
                pos=anchor,
            )
        )
    return villagers


# --------------------------------------------------------------------------- #
# Daily routine (job + time-of-day give the town a rhythm)
# --------------------------------------------------------------------------- #
def routine(v: Villager, minute: int) -> Routine:
    phase = phase_for(minute)
    is_baker = "baker" in v.job.lower() or "night" in v.job.lower()

    if is_baker:
        # The night baker works while the town sleeps, and rests by day.
        if phase in ("night", "dawn"):
            return Routine("It's the dead of night — your working hours. You bake.",
                           "activity", "baking bread before dawn")
        return Routine("Dawn's done; you're exhausted and want to sleep.",
                       "move", v.home, wants_sleep=True)

    # Everyone else keeps daytime hours.
    if phase == "night":
        return Routine("It's night. Most folk are asleep; you want to head home and rest.",
                       "move", v.home, wants_sleep=True)
    if phase == "dawn":
        return Routine("The town is waking up. You're easing into the day.",
                       "activity", "waking up slowly")

    # Daytime: gravitate toward your workplace / your craft.
    workplace = v.spawn
    return Routine(f"It's the working day. Your trade as {v.job.lower()} calls.",
                   "move", workplace)


def needs_summary(v: Villager) -> str:
    bits = []
    if v.energy < 0.3:
        bits.append("You are exhausted and craving rest.")
    elif v.energy < 0.6:
        bits.append("You're getting tired.")
    if v.social < 0.25:
        bits.append("You feel lonely and want company.")
    return " ".join(bits)


# --------------------------------------------------------------------------- #
# Observation
# --------------------------------------------------------------------------- #
def observe(
    v: Villager,
    world: World,
    others: list[Villager],
    minute: int,
    nearby_events: list[str],
) -> str:
    """Natural-language snapshot of what the villager currently perceives."""
    loc = world.location_of(v.pos.x, v.pos.y)
    where = LOCATION_LABELS.get(loc, "walking through the village") if loc else "walking through the village"
    near = [o.name for o in others if o.name != v.name and world.near(v.pos, o.pos, radius=3)]
    lines = [
        f"It is {clock_string(minute)} ({phase_for(minute)}). You are at {where}.",
    ]
    if near:
        lines.append("Nearby: " + ", ".join(near) + ".")
    else:
        lines.append("There is no one nearby.")
    for e in nearby_events:
        lines.append(f"You notice: {e}")
    return " ".join(lines)


# --------------------------------------------------------------------------- #
# Decision prompt + parsing
# --------------------------------------------------------------------------- #
def _goal_block(v: Villager) -> str:
    return "\n".join(f"  - {g}" for g in v.goals)


def build_decision_prompt(v: Villager, observation: str, memories: list,
                          extra: str = "") -> tuple[str, str]:
    locs = ", ".join(LOCATIONS.keys())
    system = (
        f"You are {v.name}, a villager in the town of tinytown. "
        f"Job: {v.job}. Personality: {v.personality} "
        + (f"({v.personality_note}) " if v.personality_note else "")
        + "Stay in character. You decide ONE next action."
    )
    mem_txt = "\n".join(f"  - {m.content}" for m in memories) or "  (nothing comes to mind)"
    extra_block = f"\n{extra}\n" if extra.strip() else "\n"
    user = (
        f"Your goals:\n{_goal_block(v)}\n\n"
        f"What you perceive right now:\n{observation}\n"
        f"{extra_block}"
        f"Relevant memories:\n{mem_txt}\n\n"
        f"Named places you can go to: {locs}.\n\n"
        "Reply with ONLY a JSON object, no prose:\n"
        '{"action": "move|talk|activity|wander", "target": "<place or person or short activity>", '
        '"thought": "<one short sentence of your inner monologue>"}\n'
        "Use action \"talk\" only if someone is nearby and you want to speak with them "
        "(target = their name). Use \"move\" to head to a named place. "
        "Use \"activity\" to do something where you are. Use \"wander\" to stroll."
    )
    return system, user


@dataclass
class Decision:
    action: str
    target: str
    thought: str


def parse_decision(raw: str, valid_people: set[str]) -> Decision:
    obj = _extract_json(raw)
    action = str(obj.get("action", "wander")).lower().strip()
    if action not in ACTIONS:
        action = "wander"
    target = str(obj.get("target", "")).strip()
    thought = str(obj.get("thought", "")).strip() or "Hmm."
    # normalise a talk target to a real villager name if we can
    if action == "talk":
        match = _closest_name(target, valid_people)
        if match is None:
            action, target = "wander", ""
        else:
            target = match
    elif action == "move":
        if target not in LOCATIONS:
            target = _closest_key(target, set(LOCATIONS)) or "plaza"
    return Decision(action=action, target=target, thought=thought)


def _extract_json(raw: str) -> dict:
    match = re.search(r"\{.*\}", raw, re.DOTALL)
    if match:
        try:
            return json.loads(match.group(0))
        except json.JSONDecodeError:
            pass
    return {}


def _closest_name(target: str, people: set[str]) -> str | None:
    t = target.lower()
    for name in people:
        if name.lower() == t or name.lower() in t or t in name.lower():
            return name
    return None


def _closest_key(target: str, keys: set[str]) -> str | None:
    t = target.lower().replace(" ", "_")
    for k in keys:
        if k in t or t in k or LOCATION_LABELS.get(k, "").lower().find(t) >= 0:
            return k
    return None


# --------------------------------------------------------------------------- #
# Mock decision (used with no API key, on cache/budget pressure, or on error)
# --------------------------------------------------------------------------- #
def mock_decision(v: Villager, observation: str, nearby: list[str],
                  rng: random.Random, rt: Routine | None = None,
                  minute: int | None = None) -> str:
    """A believable-but-canned decision so the sim runs with no LLM."""
    # Sleep/rest dominates when the routine says so or energy is spent.
    if (rt and rt.wants_sleep) or v.energy < 0.22:
        if v.action_label != "sleeping":
            return json.dumps({"action": "move", "target": v.home,
                               "thought": "I can barely keep my eyes open. Home to bed."})
        return json.dumps({"action": "activity", "target": "sleeping",
                           "thought": "Zzz…"})

    # If someone is nearby, there's a good chance we strike up a conversation
    # (more so when we're feeling lonely).
    talk_chance = 0.55 + (0.3 if v.social < 0.3 else 0.0)
    if nearby and rng.random() < talk_chance:
        who = rng.choice(nearby)
        thought = rng.choice([
            f"I should say hello to {who}.",
            f"I wonder what {who} has heard lately.",
            f"Let me catch up with {who}.",
        ])
        return json.dumps({"action": "talk", "target": who, "thought": thought})

    # Feeling lonely? Head to the day's gathering place so people actually meet.
    if v.social < 0.4 and rng.random() < 0.75:
        hub = HUBS[(minute // 240) % len(HUBS)] if minute is not None else HUBS[0]
        return json.dumps({"action": "move", "target": hub,
                           "thought": f"It's quiet. I'll head to {LOCATION_LABELS.get(hub, hub)} for company."})

    # Otherwise sometimes follow the day's routine (work by day, etc.).
    if rt and rng.random() < 0.4:
        if rt.action == "move":
            return json.dumps({"action": "move", "target": rt.target,
                               "thought": rt.text})
        return json.dumps({"action": "activity", "target": rt.target,
                           "thought": rt.text})

    roll = rng.random()
    if roll < 0.5:
        dest = rng.choice(list(LOCATIONS.keys()))
        thought = rng.choice([
            f"I think I'll head to {LOCATION_LABELS.get(dest, dest)}.",
            "Time to stretch my legs.",
            f"Something's drawing me toward {LOCATION_LABELS.get(dest, dest)}.",
        ])
        return json.dumps({"action": "move", "target": dest, "thought": thought})
    if roll < 0.8:
        act = rng.choice(["tending to my work", "resting a moment", "tidying up", "people-watching"])
        return json.dumps({"action": "activity", "target": act, "thought": f"Just {act}."})
    return json.dumps({"action": "wander", "target": "", "thought": "A little stroll won't hurt."})
