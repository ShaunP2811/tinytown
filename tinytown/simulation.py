"""The simulation engine: the tick loop that ties world, agents, memory,
conversations, relationships and reflections together, plus time controls,
needs/routines, an activity feed, and event injection.

LLM-bound work (decisions, dialogue, reflection) is throttled by ``decide_every``
/ ``reflect_every`` and by the client's budget guard, so a whole townful of agents
stays within a few calls per minute.
"""

from __future__ import annotations

import asyncio
import random
import time
from collections import deque
from dataclasses import dataclass, field

from .agents import (Villager, build_decision_prompt, load_villagers, mock_decision,
                     needs_summary, observe, parse_decision, routine)
from .config import Settings
from .conversation import converse
from .llm import LLMClient
from .memory import MemoryStore
from .reflection import reflect
from .social import Relationships
from .world import LOCATION_LABELS, Pos, World, clock_string, phase_for

MINUTES_PER_TICK = 6          # 240 ticks per in-world day
SPEECH_SECONDS = 2.4         # wall-clock time a spoken line stays up (speed-independent)
EVENT_TTL = 10               # ticks a world event stays observable
PAIR_COOLDOWN = 12           # ticks before the same pair chats again
GIVE_UP_APPROACH = 12        # ticks to reach a talk target before giving up
PRUNE_EVERY = 50             # ticks between memory-forgetting passes
FEED_MAX = 60

ENERGY_DECAY = 0.003         # a full waking day drains ~0.5 energy
ENERGY_RECOVER = 0.04        # a night's sleep restores it quickly
SOCIAL_DECAY = 0.004
SOCIAL_BOOST = 0.3


@dataclass
class WorldEvent:
    id: int
    text: str
    x: int
    y: int
    expires: int
    recorded: set[str] = field(default_factory=set)

    def payload(self) -> dict:
        return {"id": self.id, "text": self.text, "x": self.x, "y": self.y}


@dataclass
class Dialogue:
    a: str
    b: str
    lines: list[tuple[str, str]]
    idx: int = 0
    next_at: float = 0.0       # wall-clock time of the next reveal


class Simulation:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.world = World()
        self.store = MemoryStore(str(settings.resolve(settings.db_path)))
        if getattr(settings, "fresh", False):
            self.store.wipe()
        self.llm = LLMClient(settings)
        self.rels = Relationships()
        self.rng = random.Random(7)
        self.feed: deque[dict] = deque(maxlen=FEED_MAX)
        self._reset_agents()

        self.tick = 0
        self.minute = 8 * 60           # start at 08:00
        self.day = 0
        self.gazettes: list[dict] = []
        self.speed = 1                 # 0 paused, 1, or 5
        self._running = False

        self.events: list[WorldEvent] = []
        self._event_seq = 0
        self.dialogues: list[Dialogue] = []
        self.pair_cooldown: dict[frozenset, int] = {}
        self._approach_since: dict[str, int] = {}

    def _reset_agents(self) -> None:
        self.villagers: list[Villager] = load_villagers(
            self.settings.resolve(self.settings.villagers_file), self.world
        )
        self.by_name = {v.name: v for v in self.villagers}
        self._seed_memories()

    # A few juicy starting facts so gossip has something to travel on from the
    # very first minutes. Only seeded when an agent has no memories yet, so we
    # never duplicate on a persistent database.
    _SEEDS = [
        ("Wren", "reflection", "I think Marcus is hiding something in that locked drawer.", "Marcus"),
        ("Sable", "gossip", "Word is Dot owes money all over town.", "Dot"),
        ("Dot", "gossip", "I heard Bo was seen leaving Iris's place at dawn.", "Bo"),
        ("Marcus", "event", "Someone rattled the cafe's locked drawer last night.", "Marcus"),
    ]

    def _seed_memories(self) -> None:
        for agent, kind, content, subject in self._SEEDS:
            if agent in self.by_name and self.store.count(agent) == 0:
                self.store.add(agent, kind, content, tick=0, importance=6.5, subject=subject)

    # ------------------------------------------------------------------ #
    # Public controls
    # ------------------------------------------------------------------ #
    def set_speed(self, speed: int) -> None:
        self.speed = speed if speed in (0, 1, 5) else self.speed

    def reset(self) -> None:
        """Start a fresh town: wipe memories, relationships, feed and clock."""
        self.store.wipe()
        self.rels = Relationships()
        self.feed.clear()
        self.events.clear()
        self.dialogues.clear()
        self.pair_cooldown.clear()
        self._reset_agents()
        self.tick = 0
        self.minute = 8 * 60

    def inject_event(self, text: str, location: str | None = None) -> WorldEvent:
        """Drop a world event into the town; nearby agents will observe it."""
        anchor = self.world.anchor(location or "") or Pos(self.world.width // 2, self.world.height // 2)
        self._event_seq += 1
        ev = WorldEvent(self._event_seq, text.strip(), anchor.x, anchor.y, self.tick + EVENT_TTL)
        self.events.append(ev)
        where = LOCATION_LABELS.get(location or "", "the village")
        self._feed("event", f"⚡ {ev.text} — near {where}")
        self._record_event_observers(ev)
        return ev

    async def run(self) -> None:
        self._running = True
        while self._running:
            if self.speed <= 0:
                await asyncio.sleep(0.1)
                continue
            await self.step()
            await asyncio.sleep(self.settings.tick_seconds / self.speed)

    def stop(self) -> None:
        self._running = False

    # ------------------------------------------------------------------ #
    # One simulation tick
    # ------------------------------------------------------------------ #
    async def step(self) -> None:
        self.tick += 1
        prev_minute = self.minute
        self.minute = (self.minute + MINUTES_PER_TICK) % (24 * 60)
        rolled_over = self.minute < prev_minute       # crossed midnight

        self._decay_needs()
        self._expire()
        self._advance_dialogues()

        busy = self._busy_names()

        # Routine + sleep bookkeeping (may send someone home to bed).
        for v in self.villagers:
            if v.name not in busy:
                self._apply_routine(v)

        # 1) Decisions (LLM) for eligible, non-frozen villagers — run concurrently.
        deciders = [
            v for v in self.villagers
            if not self._frozen(v, busy)
            and self.tick - v.last_decided >= self.settings.decide_every
        ]
        if deciders:
            await asyncio.gather(*(self._decide(v) for v in deciders))

        # 2) Movement + conversation triggering.
        for v in self.villagers:
            if self._frozen(v, busy):
                continue
            await self._move_and_maybe_talk(v, busy)

        # 2b) Neighbours who ended up adjacent may strike up a conversation.
        await self._spark_conversations(self._busy_names())

        # 3) Reflection (LLM), throttled.
        reflectors = [
            v for v in self.villagers
            if self.tick - v.last_reflected >= self.settings.reflect_every
            and self.store.count(v.name) >= 4
        ]
        if reflectors:
            await asyncio.gather(*(self._reflect(v) for v in reflectors))

        # 4) Record events for anyone who has now wandered near one.
        for ev in self.events:
            self._record_event_observers(ev)

        # 5) Forget old, low-value memories periodically.
        if self.tick % PRUNE_EVERY == 0:
            for v in self.villagers:
                self.store.prune(v.name)

        # 6) At midnight, the town's Gazette writes up the day just gone.
        if rolled_over and self.tick > 1:
            self.day += 1
            await self._make_gazette()

    # ------------------------------------------------------------------ #
    def _decay_needs(self) -> None:
        for v in self.villagers:
            v.energy = max(0.0, v.energy - ENERGY_DECAY)
            v.social = max(0.0, v.social - SOCIAL_DECAY)

    def _apply_routine(self, v: Villager) -> None:
        rt = routine(v, self.minute)
        home = self.world.anchor(v.home)
        wants_sleep = rt.wants_sleep or v.energy < 0.15
        if wants_sleep:
            if home and self.world.near(v.pos, home, 1):
                v.asleep = True
                v.action_label = "sleeping"
                v.thought = "Zzz…"
                v.target = v.target_person = None
                v.energy = min(1.0, v.energy + ENERGY_RECOVER)
            else:
                v.asleep = False
                v.target, v.target_person = v.home, None
                v.action_label = "heading home to sleep"
        elif v.asleep:
            v.asleep = False
            v.action_label = "waking up"
            v.thought = "A new day begins."

    def _frozen(self, v: Villager, busy: set[str]) -> bool:
        return v.name in busy or v.asleep or v.busy_until > self.tick

    async def _decide(self, v: Villager) -> None:
        others = [o for o in self.villagers if o is not v]
        nearby = [o for o in others if self.world.near(v.pos, o.pos, 3)]
        nearby_events = [e.text for e in self.events if self.world.near(v.pos, Pos(e.x, e.y), 3)]
        observation = observe(v, self.world, others, self.minute, nearby_events)
        memories = self.store.retrieve(v.name, observation, now_tick=self.tick, k=6)

        rt = routine(v, self.minute)
        extra_bits = [rt.text, needs_summary(v)]
        if nearby:
            other = nearby[0]
            extra_bits.append(self.rels.descriptor(v.name, other.name))
        extra = "\n".join(b for b in extra_bits if b)

        system, user = build_decision_prompt(v, observation, memories, extra)
        nearby_names = [o.name for o in nearby]
        raw = await self.llm.complete(
            system, user, kind="decision",
            mock=lambda: mock_decision(v, observation, nearby_names, self.rng, rt, self.minute),
            max_tokens=120,
        )
        decision = parse_decision(raw, set(self.by_name))
        v.last_decided = self.tick
        v.thought = decision.thought
        self.store.add(v.name, "observation", observation, tick=self.tick, importance=1.5)

        if decision.action == "move":
            v.target, v.target_person = decision.target, None
            v.action_label = f"heading to {LOCATION_LABELS.get(decision.target, decision.target)}"
        elif decision.action == "talk":
            v.target_person, v.target = decision.target, None
            v.action_label = f"looking for {decision.target}"
            self._approach_since[v.name] = self.tick
        elif decision.action == "activity":
            v.target = v.target_person = None
            v.action_label = decision.target or "busy"
            v.busy_until = self.tick + self.rng.randint(2, 5)
            if "sleep" in v.action_label or "rest" in v.action_label:
                v.energy = min(1.0, v.energy + ENERGY_RECOVER)
        else:  # wander
            v.target = v.target_person = None
            v.action_label = "wandering"

    async def _reflect(self, v: Villager) -> None:
        v.last_reflected = self.tick
        insights = await reflect(self.llm, self.store, v, self.tick)
        if insights:
            v.thought = insights[0]
            self._feed("reflection", f"💭 {v.name}: “{insights[0]}”")

    # ------------------------------------------------------------------ #
    # The Tinytown Gazette (a nightly LLM-written chronicle)
    # ------------------------------------------------------------------ #
    async def _make_gazette(self) -> None:
        highlights = [f["text"] for f in self.feed
                      if f["kind"] in ("gossip", "reflection", "event", "chat")][-24:]
        if not highlights:
            return
        system = (
            "You are the editor of the Tinytown Gazette, a wry small-town paper. "
            "Write a SHORT dispatch (2–3 punchy sentences or headlines) capturing "
            "the day's drama from these notes. Be playful, not a bland list."
        )
        user = "Today's notes:\n" + "\n".join(f"- {h}" for h in highlights)
        body = await self.llm.complete(
            system, user, kind="gazette",
            mock=lambda: _mock_gazette(highlights),
            max_tokens=220,
        )
        edition = {"day": self.day, "title": f"Tinytown Gazette — Day {self.day}",
                   "body": body.strip()}
        self.gazettes.append(edition)
        self.gazettes = self.gazettes[-5:]
        self._feed("gazette", f"📰 The Gazette published its Day {self.day} edition")

    # ------------------------------------------------------------------ #
    # Player interaction: speak directly to a villager
    # ------------------------------------------------------------------ #
    async def player_say(self, vid: str, text: str) -> dict | None:
        v = next((x for x in self.villagers if x.id() == vid), None)
        if v is None:
            return None
        text = text.strip()[:300]
        mems = self.store.retrieve(v.name, text, now_tick=self.tick, k=5)
        mem_txt = "\n".join(f"  - {m.content}" for m in mems) or "  (nothing in particular)"
        system = (
            f"You are {v.name} ({v.job}). {v.personality} "
            + (f"({v.personality_note}) " if v.personality_note else "")
            + "A visitor is speaking to you. Reply with ONE short, in-character "
            "spoken line. No stage directions, no quotes."
        )
        user = (f"On your mind:\n{mem_txt}\n\nThe visitor says: \"{text}\"\n\n"
                f"Your reply as {v.name}:")
        reply = await self.llm.complete(
            system, user, kind="player_dialogue",
            mock=lambda: _mock_reply(v, text, self.rng), max_tokens=80,
        )
        reply = reply.strip().strip('"')
        # The villager remembers the exchange, and says it aloud on the canvas.
        self.store.add(v.name, "conversation",
                       f"A visitor said to me: \"{text}\". I replied: \"{reply}\".",
                       tick=self.tick, source="a visitor")
        import time as _t
        v.speech = reply
        v.speech_until = _t.monotonic() + SPEECH_SECONDS * 1.5
        self._feed("chat", f"🗣️ You spoke with {v.name}")
        return {"reply": reply, "name": v.name}

    # ------------------------------------------------------------------ #
    def rumors(self) -> list[dict]:
        return self.store.all_rumor_roots()

    def rumor_chain(self, root_id: int) -> dict:
        return {"root_id": root_id, "chain": self.store.rumor_chain(root_id)}

    async def _move_and_maybe_talk(self, v: Villager, busy: set[str]) -> None:
        # Heading to a person?
        if v.target_person:
            other = self.by_name.get(v.target_person)
            if other is None or self._frozen(other, busy):
                if self.tick - self._approach_since.get(v.name, self.tick) > GIVE_UP_APPROACH:
                    v.target_person, v.action_label = None, "wandering"
                else:
                    v.pos = self.world.random_step(v.pos, self.rng)
                return
            if self.world.near(v.pos, other.pos, 1):
                await self._start_dialogue(v, other)
            else:
                v.pos = self.world.bfs_step(v.pos, other.pos)
                if self.tick - self._approach_since.get(v.name, self.tick) > GIVE_UP_APPROACH:
                    v.target_person, v.action_label = None, "wandering"
            return

        # Heading to a place?
        if v.target:
            anchor = self.world.anchor(v.target)
            if anchor and v.pos.as_tuple() != anchor.as_tuple():
                v.pos = self.world.bfs_step(v.pos, anchor)
            else:
                v.target, v.action_label = None, "arrived"
            return

        # Otherwise mill about a little.
        if self.rng.random() < 0.6:
            v.pos = self.world.random_step(v.pos, self.rng)

    async def _spark_conversations(self, busy: set[str]) -> None:
        """Any two free villagers standing next to each other may start talking."""
        started: set[str] = set()
        for i, a in enumerate(self.villagers):
            if self._frozen(a, busy) or a.name in started:
                continue
            for b in self.villagers[i + 1:]:
                if self._frozen(b, busy) or b.name in started:
                    continue
                if self.world.near(a.pos, b.pos, 1) and not self._on_cooldown(a, b) \
                        and self.rng.random() < 0.7:
                    await self._start_dialogue(a, b)
                    started.update((a.name, b.name))
                    break

    async def _start_dialogue(self, a: Villager, b: Villager) -> None:
        if self._on_cooldown(a, b):
            a.target_person = None
            return
        self.pair_cooldown[frozenset((a.name, b.name))] = self.tick + PAIR_COOLDOWN
        a.target_person = b.target_person = None
        a.action_label = b.action_label = "talking"
        result = await converse(self.llm, self.store, self.world, a, b, self.tick, self.rng, self.rels)

        # Socialising is restorative.
        for who in (a, b):
            who.social = min(1.0, who.social + SOCIAL_BOOST)

        self._feed("chat", f"🗣️ {a.name} and {b.name} are talking")
        for ev in result.gossip_events:
            self._feed("gossip", f"📣 {ev}")

        self.dialogues.append(
            Dialogue(a.name, b.name, result.transcript, idx=0, next_at=time.monotonic())
        )

    # ------------------------------------------------------------------ #
    # Housekeeping
    # ------------------------------------------------------------------ #
    def _advance_dialogues(self) -> None:
        now = time.monotonic()
        still: list[Dialogue] = []
        for d in self.dialogues:
            if d.idx >= len(d.lines):
                continue
            if now >= d.next_at:
                speaker, text = d.lines[d.idx]
                v = self.by_name.get(speaker)
                if v is not None:
                    v.speech = text
                    v.speech_until = now + SPEECH_SECONDS
                d.idx += 1
                d.next_at = now + SPEECH_SECONDS
            still.append(d)
        self.dialogues = still

    def _expire(self) -> None:
        now = time.monotonic()
        for v in self.villagers:
            if v.speech and v.speech_until <= now:
                v.speech = ""
        self.events = [e for e in self.events if e.expires > self.tick]

    def _record_event_observers(self, ev: WorldEvent) -> None:
        for v in self.villagers:
            if v.name in ev.recorded:
                continue
            if self.world.near(v.pos, Pos(ev.x, ev.y), 3):
                self.store.add(
                    v.name, "event", f"I witnessed: {ev.text}",
                    tick=self.tick, subject=None,
                )
                ev.recorded.add(v.name)

    def _busy_names(self) -> set[str]:
        active = set()
        for d in self.dialogues:
            if d.idx < len(d.lines):
                active.update((d.a, d.b))
        return active

    def _on_cooldown(self, a: Villager, b: Villager) -> bool:
        return self.pair_cooldown.get(frozenset((a.name, b.name)), 0) > self.tick

    def _feed(self, kind: str, text: str) -> None:
        self.feed.append({"tick": self.tick, "clock": clock_string(self.minute),
                          "kind": kind, "text": text})

    # ------------------------------------------------------------------ #
    # Snapshots for the frontend
    # ------------------------------------------------------------------ #
    def snapshot(self) -> dict:
        return {
            "tick": self.tick,
            "clock": clock_string(self.minute),
            "minute": self.minute,
            "phase": phase_for(self.minute),
            "speed": self.speed,
            "day": self.day,
            "gazette_count": len(self.gazettes),
            "villagers": [v.to_payload(self.world) for v in self.villagers],
            "events": [e.payload() for e in self.events],
            "feed": list(self.feed)[-30:],
            "relationships": self.rels.graph_payload([v.name for v in self.villagers]),
            "llm": self.llm.stats.as_dict(),
            "mock_mode": self.llm.mock_mode,
        }

    def villager_detail(self, vid: str) -> dict | None:
        v = next((x for x in self.villagers if x.id() == vid), None)
        if v is None:
            return None
        mems = self.store.recent(v.name, 30)
        rels = sorted(
            ((o.name, self.rels.get(v.name, o.name), self.rels.count(v.name, o.name))
             for o in self.villagers if o is not v),
            key=lambda t: t[1], reverse=True,
        )
        return {
            "name": v.name,
            "job": v.job,
            "personality": v.personality,
            "goals": v.goals,
            "thought": v.thought,
            "action": v.action_label,
            "location": self.world.location_of(v.pos.x, v.pos.y),
            "energy": round(v.energy, 2),
            "social": round(v.social, 2),
            "asleep": v.asleep,
            "relationships": [
                {"name": n, "affinity": round(a, 2), "encounters": c}
                for n, a, c in rels if c > 0
            ],
            "memories": [m.to_payload() for m in mems],
        }


# --------------------------------------------------------------------------- #
# Mock generators (used with no API key, on cache/budget pressure, or on error)
# --------------------------------------------------------------------------- #
def _mock_gazette(highlights: list[str]) -> str:
    gossip = [h for h in highlights if h.startswith("📣")]
    lead = gossip[-1].replace("📣", "").strip() if gossip else "A quiet day in the village."
    return (f"TONGUES WAG: {lead} "
            f"In other news, {len(highlights)} notable happenings kept the town busy. "
            f"More, no doubt, tomorrow.")


def _mock_reply(v, text: str, rng) -> str:
    t = text.lower()
    if "?" in text:
        return rng.choice([
            "Now that would be telling.", "Hm. Depends who's asking.",
            "You'll have to see for yourself.", "Why do you want to know?",
        ])
    if any(w in t for w in ("hello", "hi", "hey", "morning")):
        return rng.choice([f"Oh — hello there.", "Well met, stranger.", "Afternoon."])
    return rng.choice([
        "Is that so.", "You don't say.", "Mind how you go.",
        "I'll keep that in mind.", "Curious thing to tell me.",
    ])
