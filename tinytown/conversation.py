"""Two-agent dialogue + gossip propagation.

A conversation is a short back-and-forth generated line-by-line by the LLM (or
canned lines in mock mode). Afterwards each participant records a memory of it,
and any juicy fact the speaker knew but the listener didn't gets *spread* — that
is how a rumor travels A -> B -> C over successive conversations.
"""

from __future__ import annotations

import random
import re
from dataclasses import dataclass, field

from .agents import Villager
from .llm import LLMClient
from .memory import Memory, MemoryStore
from .social import Relationships
from .world import World

TURNS = 4          # total spoken lines in a conversation
MAX_WORDS = 22


@dataclass
class ConversationResult:
    a: str
    b: str
    transcript: list[tuple[str, str]] = field(default_factory=list)
    gossip_events: list[str] = field(default_factory=list)
    affinity: float = 0.0


def _clean_line(text: str) -> str:
    text = text.strip().strip('"').strip()
    text = re.sub(r"\s+", " ", text)
    words = text.split()
    if len(words) > MAX_WORDS:
        text = " ".join(words[:MAX_WORDS]) + "…"
    return text


def pick_gossip(store: MemoryStore, teller: Villager, listener: Villager,
                rng: random.Random) -> Memory | None:
    """Choose a fact ``teller`` knows that ``listener`` hasn't heard yet."""
    candidates = [
        m for m in store.shareable(teller.name)
        if not store.knows_origin(listener.name, m.root_origin)
    ]
    if not candidates:
        return None
    # Bias toward the most salient, but keep a little randomness.
    top = candidates[: min(3, len(candidates))]
    return rng.choice(top)


def build_dialogue_prompt(
    speaker: Villager,
    other: Villager,
    memories: list[Memory],
    transcript: list[tuple[str, str]],
    fact: Memory | None,
    rel_note: str = "",
) -> tuple[str, str]:
    system = (
        f"You are {speaker.name} ({speaker.job}). {speaker.personality} "
        "You are having a short spoken conversation. Reply with ONE natural, "
        f"in-character line of at most {MAX_WORDS} words. No stage directions, no quotes."
    )
    mem_txt = "\n".join(f"  - {m.content}" for m in memories[:4]) or "  (nothing in particular)"
    convo = "\n".join(f"{s}: {t}" for s, t in transcript) or "(the conversation is just starting)"
    hint = ""
    if fact is not None:
        hint = (f"\nYou might naturally bring up something you know: "
                f"\"{fact.content}\" — but only if it fits.")
    rel = f"\n{rel_note}" if rel_note else ""
    user = (
        f"You are talking with {other.name} ({other.job}).{rel}\n"
        f"On your mind:\n{mem_txt}\n{hint}\n\n"
        f"Conversation so far:\n{convo}\n\n"
        f"Your next line as {speaker.name}:"
    )
    return system, user


def mock_line(speaker: Villager, other: Villager, turn: int,
              fact: Memory | None, rng: random.Random) -> str:
    if fact is not None and turn == 0:
        return rng.choice([
            f"Hey {other.name}, did you hear? {fact.content}",
            f"Between us, {other.name} — {fact.content}",
            f"You didn't hear it from me, but {fact.content}",
        ])
    if turn == 0:
        return rng.choice([
            f"Morning, {other.name}. Busy day?",
            f"Well if it isn't {other.name}. How are you?",
            f"Good to see you, {other.name}.",
        ])
    if fact is not None and turn == 1:
        return rng.choice([
            "No! Really? Where did you hear that?",
            "You're kidding. I'll have to remember that.",
            "Huh. That explains a few things.",
        ])
    return rng.choice([
        "Can't complain. The town keeps me busy.",
        "Same as ever, you know how it is.",
        "Ha! You always say that.",
        "Take care of yourself out there.",
        "Anyway, I should get on.",
    ])


async def converse(
    llm: LLMClient,
    store: MemoryStore,
    world: World,
    a: Villager,
    b: Villager,
    tick: int,
    rng: random.Random,
    rels: Relationships | None = None,
) -> ConversationResult:
    result = ConversationResult(a=a.name, b=b.name)
    # 'a' is the one who might spill some gossip this time.
    fact = pick_gossip(store, a, b, rng)

    transcript: list[tuple[str, str]] = []
    for turn in range(TURNS):
        speaker, other = (a, b) if turn % 2 == 0 else (b, a)
        speaker_fact = fact if speaker is a else None
        query = f"{other.name} " + " ".join(t for _, t in transcript[-2:])
        mems = store.retrieve(speaker.name, query, now_tick=tick, k=4)
        rel_note = rels.descriptor(speaker.name, other.name) if rels else ""
        system, user = build_dialogue_prompt(speaker, other, mems, transcript, speaker_fact, rel_note)
        line = await llm.complete(
            system, user, kind="dialogue",
            mock=lambda sp=speaker, ot=other, tn=turn, fc=speaker_fact: mock_line(sp, ot, tn, fc, rng),
            max_tokens=80,
        )
        transcript.append((speaker.name, _clean_line(line)))

    result.transcript = transcript
    _record_memories(store, world, a, b, transcript, tick)

    # Update how they feel about each other. Mutual distrust (encoded in a
    # personality note) sours the encounter instead of warming it.
    if rels is not None:
        distrust = (b.name.lower() in a.personality_note.lower()
                    or a.name.lower() in b.personality_note.lower())
        delta = -0.06 if distrust else 0.12
        result.affinity = rels.nudge(a.name, b.name, delta)

    # Spread the fact that motivated the chat (A -> B), and let B share one back.
    # Each retelling is *mutated* — the telephone game — so a rumor drifts and
    # embellishes as it travels town.
    for teller, listener in ((a, b), (b, a)):
        shared = fact if teller is a else pick_gossip(store, b, a, rng)
        if shared is None:
            continue
        retold = await mutate_rumor(llm, teller, shared, rng)
        new_mem = store.spread(shared, listener.name, teller=teller.name,
                               tick=tick, content=retold)
        if new_mem is not None:
            result.gossip_events.append(f"{teller.name} told {listener.name}: {retold}")
    return result


# Escalating flourishes the offline mutator sprinkles in as a rumor spreads.
_EMBELLISH = [
    "apparently", "or so I heard", "and it's worse than it sounds",
    "— everyone's saying it", "if you can believe it", "between you and me",
]
_ESCALATE = {
    "locked drawer": "hidden safe", "hiding something": "hiding a dark secret",
    "owes money": "is drowning in debt", "was seen": "was definitely caught",
    "package": "mysterious crate", "rattled": "broke into",
}


def _distort(text: str, rng: random.Random) -> str:
    """Nudge a rumor toward juicier, less accurate territory (mock mutator)."""
    low = text.lower()
    for plain, spicy in _ESCALATE.items():
        if plain in low and rng.random() < 0.7:
            text = _ci_replace(text, plain, spicy)
            break
    if rng.random() < 0.6:
        flourish = rng.choice(_EMBELLISH)
        text = f"{text.rstrip('.')}, {flourish}."
    return text


def _ci_replace(text: str, old: str, new: str) -> str:
    return re.sub(re.escape(old), new, text, count=1, flags=re.IGNORECASE)


async def mutate_rumor(llm: LLMClient, teller: Villager, fact: Memory,
                       rng: random.Random) -> str:
    system = (
        f"You are {teller.name} ({teller.job}). {teller.personality} "
        "You are passing along a rumor to someone."
    )
    user = (
        f"Retell this rumor in ONE short sentence, in your own voice, the way "
        f"gossip naturally drifts — a little more dramatic or distorted than you "
        f"heard it. Keep the gist. No quotes.\n\nRumor: \"{fact.content}\""
    )
    retold = await llm.complete(
        system, user, kind="mutation",
        mock=lambda: _distort(fact.content, rng),
        max_tokens=60,
    )
    return _clean_line(retold) or fact.content


def _record_memories(store, world, a, b, transcript, tick):
    where = world.location_of(a.pos.x, a.pos.y) or "the village"
    for me, them in ((a, b), (b, a)):
        their_lines = [t for s, t in transcript if s == them.name]
        summary = (
            f"I talked with {them.name} at {where}."
            + (f" {them.name} said: \"{their_lines[-1]}\"" if their_lines else "")
        )
        store.add(me.name, "conversation", summary, tick=tick, subject=them.name, source=them.name)
