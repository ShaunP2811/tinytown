"""FastAPI app: serves the canvas frontend, streams world state over a
WebSocket, and exposes REST endpoints for controls and event injection.
"""

from __future__ import annotations

import asyncio
import contextlib
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .config import get_settings
from .simulation import Simulation

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"

_sim: Simulation | None = None
_task: asyncio.Task | None = None


def sim() -> Simulation:
    assert _sim is not None, "simulation not started"
    return _sim


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _sim, _task
    _sim = Simulation(get_settings())
    _task = asyncio.create_task(_sim.run())
    try:
        yield
    finally:
        _sim.stop()
        if _task:
            _task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await _task


app = FastAPI(title="tinytown", lifespan=lifespan)


# --------------------------------------------------------------------------- #
# REST
# --------------------------------------------------------------------------- #
@app.get("/api/world")
async def get_world() -> JSONResponse:
    return JSONResponse(sim().world.to_payload())


@app.get("/api/state")
async def get_state() -> JSONResponse:
    return JSONResponse(sim().snapshot())


@app.get("/api/villager/{vid}")
async def get_villager(vid: str) -> JSONResponse:
    detail = sim().villager_detail(vid)
    if detail is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    return JSONResponse(detail)


class SpeedBody(BaseModel):
    speed: int


@app.post("/api/control/speed")
async def set_speed(body: SpeedBody) -> JSONResponse:
    sim().set_speed(body.speed)
    return JSONResponse({"speed": sim().speed})


class EventBody(BaseModel):
    text: str
    location: str | None = None


@app.post("/api/event")
async def inject_event(body: EventBody) -> JSONResponse:
    if not body.text.strip():
        return JSONResponse({"error": "empty event"}, status_code=400)
    ev = sim().inject_event(body.text, body.location)
    return JSONResponse({"ok": True, "event": ev.payload()})


@app.post("/api/reset")
async def reset() -> JSONResponse:
    sim().reset()
    return JSONResponse({"ok": True})


@app.get("/api/gazette")
async def gazette() -> JSONResponse:
    return JSONResponse({"editions": sim().gazettes})


@app.get("/api/rumors")
async def rumors() -> JSONResponse:
    return JSONResponse({"rumors": sim().rumors()})


@app.get("/api/rumor/{root_id}")
async def rumor(root_id: int) -> JSONResponse:
    return JSONResponse(sim().rumor_chain(root_id))


class SayBody(BaseModel):
    text: str


@app.post("/api/villager/{vid}/say")
async def say(vid: str, body: SayBody) -> JSONResponse:
    if not body.text.strip():
        return JSONResponse({"error": "empty message"}, status_code=400)
    result = await sim().player_say(vid, body.text)
    if result is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    return JSONResponse(result)


# --------------------------------------------------------------------------- #
# WebSocket: push a state snapshot ~8x/second
# --------------------------------------------------------------------------- #
@app.websocket("/ws")
async def ws(websocket: WebSocket) -> None:
    await websocket.accept()
    await websocket.send_json({"type": "world", "data": sim().world.to_payload()})
    try:
        while True:
            await websocket.send_json({"type": "state", "data": sim().snapshot()})
            await asyncio.sleep(0.125)
    except WebSocketDisconnect:
        return
    except (RuntimeError, asyncio.CancelledError):
        return


# --------------------------------------------------------------------------- #
# Static frontend
# --------------------------------------------------------------------------- #
@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
