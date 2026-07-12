"""Periodic reflection: compress recent memories into higher-level insights
like "I think Marcus is hiding something." Stored as high-importance memories so
they surface strongly in later retrieval.
"""

from __future__ import annotations

import json
import re
from collections import Counter

from .agents import Villager
from .llm import LLMClient
from .memory import MemoryStore, tokenize

_SUSPICION = {"hiding", "secret", "locked", "drawer", "mysterious", "lied", "lie", "afraid"}


def _mock_reflections(store: MemoryStore, v: Villager) -> list[str]:
    mems = store.recent(v.name, 25)
    if not mems:
        return []
    subjects = Counter(m.subject for m in mems if m.subject and m.subject != v.name)
    out: list[str] = []
    if subjects:
        who, _ = subjects.most_common(1)[0]
        suspicious = any(
            (m.subject == who) and (_SUSPICION & tokenize(m.content)) for m in mems
        )
        if suspicious:
            out.append(f"I think {who} is hiding something.")
        else:
            out.append(f"{who} and I keep crossing paths; I feel I know them a little better.")
    themes = Counter()
    for m in mems:
        themes.update(tokenize(m.content) & _SUSPICION)
    if themes:
        out.append("There's a strange undercurrent in town lately that I can't place.")
    return out[:2]


def build_reflection_prompt(v: Villager, recent_texts: list[str]) -> tuple[str, str]:
    system = (
        f"You are {v.name} ({v.job}). {v.personality} "
        "Reflect on your recent experiences like a person keeping a private diary."
    )
    joined = "\n".join(f"  - {t}" for t in recent_texts)
    user = (
        f"Recent memories:\n{joined}\n\n"
        "Name 1-2 higher-level insights or suspicions you've formed. "
        "Reply as a JSON array of short first-person sentences, e.g. "
        '["I think Marcus is hiding something."]'
    )
    return system, user


def _parse_reflections(raw: str) -> list[str]:
    match = re.search(r"\[.*\]", raw, re.DOTALL)
    if match:
        try:
            items = json.loads(match.group(0))
            return [str(x).strip() for x in items if str(x).strip()][:3]
        except json.JSONDecodeError:
            pass
    # Fall back: treat non-empty lines as reflections.
    return [ln.strip("-• ").strip() for ln in raw.splitlines() if ln.strip()][:2]


async def reflect(llm: LLMClient, store: MemoryStore, v: Villager, tick: int) -> list[str]:
    recent = store.recent(v.name, 25)
    if len(recent) < 4:
        return []
    texts = [m.content for m in recent]
    system, user = build_reflection_prompt(v, texts)
    raw = await llm.complete(
        system, user, kind="reflection",
        mock=lambda: json.dumps(_mock_reflections(store, v)),
        max_tokens=150,
    )
    insights = _parse_reflections(raw)
    for text in insights:
        # Attribute the reflection to whoever it mentions, for gossip tracking.
        subject = next((o for o in _names_in(text)), None)
        store.add(v.name, "reflection", text, tick=tick, importance=6.5, subject=subject)
    return insights


def _names_in(text: str) -> list[str]:
    # crude proper-noun grab; good enough to tag a subject
    return re.findall(r"\b[A-Z][a-z]{2,}\b", text)
