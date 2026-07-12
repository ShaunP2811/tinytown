"""Relationships: a lightweight affinity model between villagers.

Every conversation nudges how two villagers feel about each other. Affinity is a
number in [-1, 1] (disdain … warmth). It feeds back into prompts ("you've grown
fond of Bo") and drives the relationship graph in the UI.
"""

from __future__ import annotations

from dataclasses import dataclass, field

CLAMP = 1.0


def _key(a: str, b: str) -> tuple[str, str]:
    return (a, b) if a <= b else (b, a)


@dataclass
class Relationships:
    # symmetric affinity keyed by an ordered name pair
    affinity: dict[tuple[str, str], float] = field(default_factory=dict)
    # how many times a pair has interacted
    encounters: dict[tuple[str, str], int] = field(default_factory=dict)

    def get(self, a: str, b: str) -> float:
        return self.affinity.get(_key(a, b), 0.0)

    def count(self, a: str, b: str) -> int:
        return self.encounters.get(_key(a, b), 0)

    def nudge(self, a: str, b: str, delta: float) -> float:
        k = _key(a, b)
        val = max(-CLAMP, min(CLAMP, self.affinity.get(k, 0.0) + delta))
        self.affinity[k] = val
        self.encounters[k] = self.encounters.get(k, 0) + 1
        return val

    def descriptor(self, a: str, b: str) -> str:
        """A short phrase describing how ``a`` feels about ``b`` (for prompts)."""
        v = self.get(a, b)
        if self.count(a, b) == 0:
            return f"You don't really know {b} yet."
        if v > 0.55:
            return f"You've grown genuinely fond of {b}."
        if v > 0.2:
            return f"You get along well with {b}."
        if v < -0.55:
            return f"You've come to dislike {b}."
        if v < -0.2:
            return f"You find {b} a bit grating."
        return f"You feel neutral about {b}."

    def graph_payload(self, names: list[str]) -> dict:
        """Nodes + weighted edges for the relationship-graph overlay."""
        edges = []
        for (a, b), v in self.affinity.items():
            if a in names and b in names and abs(v) > 0.02:
                edges.append({"a": a, "b": b, "affinity": round(v, 3),
                              "encounters": self.encounters.get((a, b), 0)})
        return {"nodes": names, "edges": edges}
