<h1 align="center">◍ tinytown</h1>

<p align="center">
  <b>A tiny village where every villager is an autonomous LLM agent.</b><br>
  They wander, remember, form opinions, hold real conversations — and gossip.
</p>

<p align="center">
  <img src="docs/tinytown.gif" alt="tinytown demo (GIF placeholder — record a screen capture here)" width="720">
  <br><em>↑ GIF placeholder — drop a screen recording at <code>docs/tinytown.gif</code>.</em>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/python-3.10+-blue" alt="python">
  <img src="https://img.shields.io/badge/LLM-optional%20(mock%20mode)-green" alt="mock mode">
  <img src="https://img.shields.io/badge/license-MIT-lightgrey" alt="license">
</p>

---

## What it is

tinytown is a browser-based social simulation. Six villagers — a guarded cafe
owner, a curious gardener, an incorrigible gossip, a skeptical retired teacher,
an easygoing handyman, and a sardonic night baker — each run an
**observe → retrieve memories → decide → act** loop driven by an LLM. Everything
they see and say is written to a memory store; periodically they **reflect**
("I think Marcus is hiding something"), and juicy facts **spread** from villager
to villager through conversation.

It runs **with no API key at all** thanks to a mock mode with canned responses —
so anyone can clone the repo and watch the town come alive immediately.

### Highlights
- 🧠 **Real memory** — SQLite-backed, with relevance retrieval (recency +
  importance + keyword overlap) over a bounded FTS5 candidate set, plus
  LLM-compressed reflections and automatic forgetting of stale trivia.
- 🗣️ **Real conversations** — two nearby agents hold an LLM dialogue shown as
  speech bubbles paced in wall-clock time (readable at any sim speed).
- 📣 **Gossip that propagates & mutates** — a fact travels A → B → C with
  provenance ("via Dot"), *drifting and embellishing* at every hop (the telephone
  game). Open the **rumor mill** to see the full distortion tree of any rumor.
- 💬 **Talk to a villager yourself** — type into their panel and they reply in
  character, using their real memories, and remember what you said.
- 📰 **The Tinytown Gazette** — each night the LLM writes up the day's drama as a
  wry little newspaper.
- 🔊 **Villager voices** — optional browser text-to-speech gives each villager a
  distinct voice (no key, no cost).
- 💞 **Relationships** — every chat nudges how villagers feel about each other;
  toggle the relationship-graph overlay to see the social web form.
- 🌗 **A town with a rhythm** — needs (energy, social) and per-job daily routines,
  so the night baker works while everyone sleeps and lonely folk seek the cafe.
- 🧭 **Pathfinding** — BFS navigation around buildings and water.
- ⏱️ **Time controls** — pause / 1× / 5×, plus a day/night cycle.
- ✨ **Event injector** — type *"a mysterious package arrives at the cafe"* and it
  enters nearby agents' observations.
- 💸 **Budget guard + cost meter** — hard cap on LLM calls/minute, aggressive
  prompt caching (incl. Anthropic prompt caching on the persona), a live
  token/$ read-out, and a cheap default model.

---

## Quickstart (3 commands)

```bash
pip install -e .              # install tinytown + deps
cp .env.example .env          # optional — leave blank to run in mock mode
python -m tinytown            # open http://127.0.0.1:8000
```

That's it. No API key required — the sim runs in **mock mode** out of the box.
To use real LLM decisions, put an `ANTHROPIC_API_KEY` in `.env` (the default
model is the cheap/fast `claude-haiku-4-5`).

Run the tests:

```bash
pip install -e ".[dev]"
pytest
```

Or with Docker:

```bash
docker build -t tinytown .
docker run -p 8000:8000 tinytown          # mock mode
```

## Deploy

tinytown is a **stateful, always-on app** (a background simulation loop + a
WebSocket live view), so it needs a host that runs a persistent process — **not**
a serverless platform like Vercel.

**Render (one-click Blueprint):** the repo ships a [`render.yaml`](render.yaml).
In Render, choose **New → Blueprint**, pick this repo, and deploy. It runs
keyless in mock mode; add `ANTHROPIC_API_KEY` in the dashboard for live LLM.

**Anywhere else:** it's Dockerized, or just run
`uvicorn main:app --host 0.0.0.0 --port $PORT`. Point `TINYTOWN_DB` at a writable
path (a mounted volume if you want memories to survive restarts).

> Serverless (Vercel/Lambda) won't work: functions are ephemeral (the sim can't
> keep ticking), don't support WebSockets, and have a read-only filesystem.

---

## Architecture

```
                          ┌──────────────────────────────────────────┐
                          │              Browser (canvas)             │
                          │  tiles · agents · speech bubbles · panel  │
                          └───────────────▲───────────────┬──────────┘
                        state (WebSocket) │               │ controls / events (REST)
                          ┌───────────────┴───────────────▼──────────┐
                          │                FastAPI  (main.py)         │
                          └───────────────────┬───────────────────────┘
                                              │ drives
                          ┌───────────────────▼───────────────────────┐
                          │            Simulation (tick loop)          │
                          │   time · movement · events · playback      │
                          └───┬─────────┬──────────┬─────────┬────────┘
                              │         │          │         │
                     ┌────────▼──┐ ┌────▼─────┐ ┌──▼──────┐ ┌▼──────────┐
                     │  Agents   │ │ Conversa-│ │ Memory  │ │ Reflection│
                     │ observe/  │ │  tion +  │ │ SQLite  │ │ compress  │
                     │ decide    │ │  gossip  │ │ retrieve│ │ memories  │
                     └─────┬─────┘ └────┬─────┘ └────▲────┘ └─────┬─────┘
                           │            │            │            │
                           └────────────┴─────┬──────┴────────────┘
                                              │ every LLM call
                                     ┌────────▼─────────┐
                                     │   LLMClient      │
                                     │ provider-agnostic│
                                     │ cache · budget · │
                                     │   MOCK fallback  │
                                     └────────┬─────────┘
                                              │ (optional)
                                       Claude API  ·  more providers
```

### The agent loop
Each villager, on its turn:
1. **Observes** — a natural-language snapshot of time, place, who's nearby, and any world events.
2. **Retrieves** the most relevant memories for that observation.
3. **Decides** one action (`move` / `talk` / `activity` / `wander`) via the LLM.
4. **Acts** — walks the tile grid, and if it reaches someone, they converse.

### How gossip works
Memories carry a `source` (who told me) and an `origin_id` (the root fact they
descend from). When two agents talk, the speaker passes along a fact the listener
hasn't heard, copied as a `gossip` memory pointing at the same origin. The origin
check means a rumor can hop `A → B → C` but never loops back to re-infect anyone.
See [`tinytown/memory.py`](tinytown/memory.py) and the tests in
[`tests/test_gossip.py`](tests/test_gossip.py).

---

## Project layout

```
tinytown/
├── pyproject.toml
├── .env.example            # every knob, documented
├── villagers.yaml          # 6 villagers: name, personality, job, goals, spawn
├── tinytown/
│   ├── config.py           # settings from env / .env
│   ├── llm.py              # provider-agnostic client: cache · budget · cost · mock
│   ├── world.py           # ASCII tile map, locations, BFS pathfinding, day/night
│   ├── memory.py          # SQLite store: FTS retrieval + forgetting + gossip
│   ├── social.py          # relationship / affinity model
│   ├── agents.py          # villagers, needs, routines, decision prompt/parse
│   ├── conversation.py    # two-agent dialogue + gossip spread + affinity
│   ├── reflection.py      # periodic memory compression
│   ├── simulation.py      # the tick loop + time controls + events + feed
│   └── main.py            # FastAPI: REST + WebSocket + static
├── static/                # plain HTML/JS canvas frontend (no framework)
│   ├── index.html
│   ├── style.css
│   └── app.js
├── tests/                 # memory, gossip, world, agents, relationships
├── Dockerfile
└── .github/workflows/     # CI: pytest on 3.10–3.12
```

---

## Configuration

All settings live in `.env` (see [`.env.example`](.env.example)). The useful ones:

| Variable | Default | Meaning |
|---|---|---|
| `ANTHROPIC_API_KEY` | *(empty)* | Set to enable real LLM decisions. Empty → mock mode. |
| `TINYTOWN_MODEL` | `claude-haiku-4-5-20251001` | Cheap/fast default. |
| `TINYTOWN_MAX_CALLS_PER_MINUTE` | `30` | Hard budget cap; over it, agents fall back to mock. |
| `TINYTOWN_CACHE` | `1` | Cache identical prompts. |
| `TINYTOWN_TICK_SECONDS` | `1.5` | Wall-clock seconds per tick at 1×. |
| `TINYTOWN_DECIDE_EVERY` | `6` | Ticks between an agent's LLM decisions. |
| `TINYTOWN_REFLECT_EVERY` | `40` | Ticks between reflection passes. |
| `TINYTOWN_FRESH` | `0` | Start from an empty town (wipe stored memories) on boot. |

Want a different town? Edit [`villagers.yaml`](villagers.yaml) — names,
personalities, jobs, goals and spawn points all feed straight into the prompts.

---

## Adding an LLM provider

Implement one coroutine in [`tinytown/llm.py`](tinytown/llm.py):

```python
async def _call_myprovider(self, system, user, max_tokens) -> str: ...
```

and route to it in `_call_provider`. Every call site already supplies a `mock`
fallback, so a missing key or a provider hiccup never crashes the sim.

---

## License

MIT.
