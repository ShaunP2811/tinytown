"""Memory: SQLite-backed storage plus relevance retrieval and reflections.

Retrieval blends three signals (a la the "Generative Agents" paper) so it works
fully offline with no embeddings:

    score = w_recency * recency + w_importance * importance + w_relevance * overlap

  * recency    — exponential decay in the number of ticks since the memory formed
  * importance — a 0..10 salience score (heuristic, or LLM-assigned)
  * relevance  — keyword overlap between the query and the memory text

To stay fast as memories pile up, retrieval never scores the whole table: it
gathers a bounded *candidate set* (the most recent rows + full-text keyword
matches via SQLite FTS5) and scores only those. Old, low-value observations are
periodically forgotten by :meth:`MemoryStore.prune`.

Gossip is modelled as memories with provenance: every memory carries a ``source``
(who told me) and an ``origin_id`` (the root memory it descends from), which lets
a fact hop A -> B -> C while we still dedupe so it never loops forever.
"""

from __future__ import annotations

import re
import sqlite3
import time
from dataclasses import dataclass

# Retrieval weights.
W_RECENCY = 1.0
W_IMPORTANCE = 1.0
W_RELEVANCE = 1.2
RECENCY_DECAY = 0.995  # per tick

# Candidate-set sizes (bounds the Python-side scoring work per retrieval).
RECENT_CANDIDATES = 30
KEYWORD_CANDIDATES = 40

_STOPWORDS = {
    "the", "a", "an", "and", "or", "but", "is", "are", "was", "were", "to", "of",
    "in", "on", "at", "it", "i", "you", "he", "she", "they", "we", "me", "my",
    "that", "this", "with", "for", "about", "have", "has", "had", "do", "did",
    "so", "as", "if", "then", "there", "here", "be", "am", "im",
}

# Kinds that are interesting enough to pass along as gossip. Mundane
# conversation summaries and bland observations are deliberately excluded.
GOSSIP_KINDS = {"gossip", "event", "reflection"}


def tokenize(text: str) -> set[str]:
    return {t for t in re.split(r"[^a-z0-9]+", text.lower()) if t and t not in _STOPWORDS}


# High-salience words bump a memory's importance in the offline heuristic.
_SALIENT = {
    "secret": 4, "hiding": 4, "locked": 3, "drawer": 2, "mysterious": 3,
    "package": 3, "died": 5, "dead": 5, "love": 3, "stole": 4, "afraid": 3,
    "fight": 3, "lie": 3, "lied": 3, "gossip": 2, "rumor": 2, "surprise": 2,
}


def estimate_importance(content: str, kind: str) -> float:
    """Cheap salience heuristic used when no LLM importance score is available."""
    base = {"event": 6.0, "reflection": 5.0, "gossip": 5.0,
            "conversation": 3.0, "observation": 1.5}.get(kind, 2.0)
    toks = tokenize(content)
    base += sum(_SALIENT.get(t, 0) for t in toks)
    return max(1.0, min(10.0, base))


@dataclass
class Memory:
    id: int
    agent: str
    kind: str
    content: str
    importance: float
    tick: int
    created_at: float
    subject: str | None = None
    source: str | None = None
    origin_id: int | None = None
    parent_id: int | None = None      # the specific memory this was retold from

    @property
    def root_origin(self) -> int:
        """The id of the original memory this one descends from."""
        return self.origin_id if self.origin_id is not None else self.id

    def to_payload(self) -> dict:
        return {
            "id": self.id, "kind": self.kind, "content": self.content,
            "importance": round(self.importance, 1), "tick": self.tick,
            "source": self.source, "subject": self.subject,
        }


_SCHEMA = """
CREATE TABLE IF NOT EXISTS memories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    agent TEXT NOT NULL,
    kind TEXT NOT NULL,
    content TEXT NOT NULL,
    importance REAL NOT NULL DEFAULT 1.0,
    tick INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    subject TEXT,
    source TEXT,
    origin_id INTEGER,
    parent_id INTEGER
);
CREATE INDEX IF NOT EXISTS idx_mem_agent ON memories(agent);
CREATE INDEX IF NOT EXISTS idx_mem_agent_origin ON memories(agent, origin_id);
CREATE INDEX IF NOT EXISTS idx_mem_agent_kind ON memories(agent, kind);
CREATE INDEX IF NOT EXISTS idx_mem_origin ON memories(origin_id);
"""


class MemoryStore:
    def __init__(self, db_path: str = ":memory:") -> None:
        self.conn = sqlite3.connect(db_path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(_SCHEMA)
        self._migrate()
        self.fts = self._init_fts()
        self.conn.commit()

    def _migrate(self) -> None:
        """Add columns introduced after a database was first created."""
        cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(memories)")}
        if "parent_id" not in cols:
            self.conn.execute("ALTER TABLE memories ADD COLUMN parent_id INTEGER")

    def _init_fts(self) -> bool:
        """Create an FTS5 index if this SQLite build supports it."""
        try:
            self.conn.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS mem_fts "
                "USING fts5(content, mem_id UNINDEXED)"
            )
            return True
        except sqlite3.OperationalError:
            return False  # fall back to LIKE-based prefiltering

    def close(self) -> None:
        self.conn.close()

    def wipe(self) -> None:
        self.conn.execute("DELETE FROM memories")
        if self.fts:
            self.conn.execute("DELETE FROM mem_fts")
        self.conn.commit()

    # --- writes --------------------------------------------------------- #
    def add(
        self,
        agent: str,
        kind: str,
        content: str,
        *,
        tick: int = 0,
        importance: float | None = None,
        subject: str | None = None,
        source: str | None = None,
        origin_id: int | None = None,
        parent_id: int | None = None,
    ) -> Memory:
        if importance is None:
            importance = estimate_importance(content, kind)
        cur = self.conn.execute(
            """INSERT INTO memories
               (agent, kind, content, importance, tick, created_at, subject, source, origin_id, parent_id)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (agent, kind, content, importance, tick, time.time(), subject, source,
             origin_id, parent_id),
        )
        mem_id = cur.lastrowid
        if self.fts:
            self.conn.execute(
                "INSERT INTO mem_fts (rowid, content, mem_id) VALUES (?,?,?)",
                (mem_id, content, mem_id),
            )
        self.conn.commit()
        return self._row(mem_id)  # type: ignore[arg-type]

    # --- reads ---------------------------------------------------------- #
    def _row(self, mem_id: int) -> Memory:
        row = self.conn.execute("SELECT * FROM memories WHERE id=?", (mem_id,)).fetchone()
        return _from_row(row)

    def all_for(self, agent: str) -> list[Memory]:
        rows = self.conn.execute(
            "SELECT * FROM memories WHERE agent=? ORDER BY id", (agent,)
        ).fetchall()
        return [_from_row(r) for r in rows]

    def recent(self, agent: str, k: int = 10) -> list[Memory]:
        rows = self.conn.execute(
            "SELECT * FROM memories WHERE agent=? ORDER BY id DESC LIMIT ?", (agent, k)
        ).fetchall()
        return [_from_row(r) for r in rows]

    def count(self, agent: str) -> int:
        return self.conn.execute(
            "SELECT COUNT(*) FROM memories WHERE agent=?", (agent,)
        ).fetchone()[0]

    def score(self, mem: Memory, query_tokens: set[str], now_tick: int) -> float:
        age = max(0, now_tick - mem.tick)
        recency = RECENCY_DECAY ** age
        importance = mem.importance / 10.0
        if query_tokens:
            overlap = len(query_tokens & tokenize(mem.content))
            relevance = overlap / (len(query_tokens) + 1)
        else:
            relevance = 0.0
        return (W_RECENCY * recency
                + W_IMPORTANCE * importance
                + W_RELEVANCE * relevance)

    def _candidates(self, agent: str, query_tokens: set[str]) -> dict[int, Memory]:
        """Bounded candidate set: recent rows + keyword matches, deduped by id."""
        out: dict[int, Memory] = {}
        for m in self.recent(agent, RECENT_CANDIDATES):
            out[m.id] = m
        if not query_tokens:
            return out
        if self.fts:
            match = " OR ".join(f'"{t}"' for t in query_tokens)
            rows = self.conn.execute(
                """SELECT m.* FROM mem_fts f JOIN memories m ON m.id = f.mem_id
                   WHERE f.mem_fts MATCH ? AND m.agent = ? LIMIT ?""",
                (match, agent, KEYWORD_CANDIDATES),
            ).fetchall()
        else:  # LIKE fallback
            clause = " OR ".join("content LIKE ?" for _ in query_tokens)
            params = [f"%{t}%" for t in query_tokens] + [agent, KEYWORD_CANDIDATES]
            rows = self.conn.execute(
                f"SELECT * FROM memories WHERE ({clause}) AND agent = ? LIMIT ?", params
            ).fetchall()
        for r in rows:
            m = _from_row(r)
            out[m.id] = m
        return out

    def retrieve(
        self,
        agent: str,
        query: str,
        *,
        now_tick: int,
        k: int = 6,
        kinds: set[str] | None = None,
    ) -> list[Memory]:
        """Top-k memories for ``agent`` most relevant to ``query`` right now."""
        query_tokens = tokenize(query)
        mems = list(self._candidates(agent, query_tokens).values())
        if kinds is not None:
            mems = [m for m in mems if m.kind in kinds]
        scored = sorted(
            mems,
            key=lambda m: (self.score(m, query_tokens, now_tick), m.tick),
            reverse=True,
        )
        return scored[:k]

    # --- forgetting ----------------------------------------------------- #
    def prune(self, agent: str, *, max_observations: int = 60,
              keep_importance: float = 4.0) -> int:
        """Forget old, low-value observations once they pile up.

        Reflections, gossip, events and any high-importance memory are kept —
        only bland ``observation`` rows below ``keep_importance`` are evicted,
        oldest first, and only the overflow past ``max_observations``.
        """
        rows = self.conn.execute(
            """SELECT id FROM memories
               WHERE agent=? AND kind='observation' AND importance < ?
               ORDER BY id DESC""",
            (agent, keep_importance),
        ).fetchall()
        victims = [r["id"] for r in rows[max_observations:]]
        if not victims:
            return 0
        qmarks = ",".join("?" * len(victims))
        self.conn.execute(f"DELETE FROM memories WHERE id IN ({qmarks})", victims)
        if self.fts:
            self.conn.execute(f"DELETE FROM mem_fts WHERE mem_id IN ({qmarks})", victims)
        self.conn.commit()
        return len(victims)

    # --- gossip --------------------------------------------------------- #
    def knows_origin(self, agent: str, root_id: int) -> bool:
        """Has ``agent`` already heard the fact rooted at ``root_id``?"""
        row = self.conn.execute(
            """SELECT 1 FROM memories
               WHERE agent=? AND (id=? OR origin_id=?) LIMIT 1""",
            (agent, root_id, root_id),
        ).fetchone()
        return row is not None

    def shareable(self, agent: str, *, k: int = 20) -> list[Memory]:
        """Memories juicy enough to pass along as gossip, most salient first."""
        rows = self.conn.execute(
            f"""SELECT * FROM memories
                WHERE agent=? AND kind IN ({",".join("?" * len(GOSSIP_KINDS))})
                AND importance >= 3.0
                ORDER BY importance DESC, tick DESC LIMIT ?""",
            (agent, *GOSSIP_KINDS, k),
        ).fetchall()
        return [_from_row(r) for r in rows]

    def spread(
        self, memory: Memory, to_agent: str, *, teller: str, tick: int,
        content: str | None = None,
    ) -> Memory | None:
        """Retell ``memory`` to ``to_agent`` as gossip, preserving its origin.

        ``content`` lets the caller pass a *mutated* retelling (the telephone
        game); if omitted the fact is copied verbatim. ``parent_id`` records the
        exact memory it was retold from, so the whole distortion tree can be
        reconstructed. Returns ``None`` if the listener already knew it.
        """
        root = memory.root_origin
        if to_agent == memory.agent or self.knows_origin(to_agent, root):
            return None
        # Slightly decay importance as a rumor travels and gets worn down.
        importance = max(1.0, memory.importance - 0.5)
        return self.add(
            to_agent,
            "gossip",
            content or memory.content,
            tick=tick,
            importance=importance,
            subject=memory.subject,
            source=teller,
            origin_id=root,
            parent_id=memory.id,
        )

    def rumor_chain(self, root_id: int) -> list[dict]:
        """Every retelling descending from ``root_id`` (for the distortion tree)."""
        rows = self.conn.execute(
            """SELECT id, agent, content, source, parent_id, origin_id, tick
               FROM memories
               WHERE id=? OR origin_id=? ORDER BY id""",
            (root_id, root_id),
        ).fetchall()
        return [
            {"id": r["id"], "agent": r["agent"], "content": r["content"],
             "source": r["source"], "parent_id": r["parent_id"], "tick": r["tick"]}
            for r in rows
        ]

    def all_rumor_roots(self) -> list[dict]:
        """Root facts that have been retold at least once, with their reach."""
        rows = self.conn.execute(
            """SELECT origin_id AS root, COUNT(*) AS hops
               FROM memories WHERE origin_id IS NOT NULL
               GROUP BY origin_id ORDER BY hops DESC""",
        ).fetchall()
        out = []
        for r in rows:
            root = self.conn.execute(
                "SELECT content, agent FROM memories WHERE id=?", (r["root"],)
            ).fetchone()
            if root:
                out.append({"root_id": r["root"], "content": root["content"],
                            "origin_agent": root["agent"], "hops": r["hops"]})
        return out


def _from_row(row: sqlite3.Row) -> Memory:
    keys = row.keys()
    return Memory(
        id=row["id"], agent=row["agent"], kind=row["kind"], content=row["content"],
        importance=row["importance"], tick=row["tick"], created_at=row["created_at"],
        subject=row["subject"], source=row["source"], origin_id=row["origin_id"],
        parent_id=row["parent_id"] if "parent_id" in keys else None,
    )
