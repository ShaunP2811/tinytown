"""The village geography: a tile map, named locations, and movement helpers.

The map is authored as ASCII art below so it's easy to eyeball and edit. Each
character maps to a tile type; a few characters also anchor a *named location*
that villagers can be told to walk to ("go to the cafe").
"""

from __future__ import annotations

import random
from dataclasses import dataclass

# Tile type ids shared with the frontend renderer (see static/app.js).
GRASS, PATH, WATER, CAFE, MARKET, HOUSE, PARK, TREE, PLAZA = range(9)

_CHAR_TO_TILE = {
    ".": GRASS,
    "#": PATH,
    "~": WATER,
    "C": CAFE,
    "M": MARKET,
    "H": HOUSE,
    "P": PARK,
    "T": TREE,
    "o": PLAZA,
}

# 28 wide. Keep every row the same length.
_MAP = [
    "............................",
    "..TT....HHHH....HHHH....TT...",
    "..T.....HHHH....HHHH.....T...",
    "........H##H....H##H.........",
    "..........#......#..........",
    "PPPPP.....#......#.....MMMM..",
    "PPPPP.....########.....MMMM..",
    "PPPPP.....#......#.....MMMM..",
    "PPTPP.....#..oo..#..........",
    "..........#..oo..#..........",
    "..........#......#..........",
    "....CCCC..########..........",
    "....CCCC..#......#....~~~~...",
    "....C##...#......#....~~~~...",
    ".....#....HHHH...#....~~~~...",
    ".....#....HHHH...#...........",
    "..........H##H...#...........",
    "............................",
]

# Named location -> anchor tile (col, row) where a villager stands.
LOCATIONS: dict[str, tuple[int, int]] = {
    "cafe": (5, 12),
    "market": (24, 6),
    "park": (2, 6),
    "plaza": (13, 8),
    "house_1": (9, 2),
    "house_2": (17, 2),
    "house_3": (11, 15),
}

# Human-readable labels for the frontend legend / prompts.
LOCATION_LABELS = {
    "cafe": "the cafe",
    "market": "the market",
    "park": "the park",
    "plaza": "the town plaza",
    "house_1": "the north-west houses",
    "house_2": "the north-east houses",
    "house_3": "the south houses",
}


@dataclass(frozen=True)
class Pos:
    x: int
    y: int

    def as_tuple(self) -> tuple[int, int]:
        return (self.x, self.y)


class World:
    def __init__(self) -> None:
        self.tiles: list[list[int]] = [
            [_CHAR_TO_TILE.get(ch, GRASS) for ch in row] for row in _MAP
        ]
        self.height = len(self.tiles)
        self.width = len(self.tiles[0])

    # --- queries -------------------------------------------------------- #
    def in_bounds(self, x: int, y: int) -> bool:
        return 0 <= x < self.width and 0 <= y < self.height

    def walkable(self, x: int, y: int) -> bool:
        return self.in_bounds(x, y) and self.tiles[y][x] != WATER

    def tile(self, x: int, y: int) -> int:
        return self.tiles[y][x]

    def location_of(self, x: int, y: int) -> str | None:
        """Nearest named location within 2 tiles, else None."""
        best, best_d = None, 3
        for name, (lx, ly) in LOCATIONS.items():
            d = max(abs(lx - x), abs(ly - y))
            if d < best_d:
                best, best_d = name, d
        return best

    def anchor(self, location: str) -> Pos | None:
        xy = LOCATIONS.get(location)
        return Pos(*xy) if xy else None

    # --- movement ------------------------------------------------------- #
    def step_toward(self, pos: Pos, target: Pos) -> Pos:
        """Greedy 4-directional step toward target, avoiding water."""
        if pos.as_tuple() == target.as_tuple():
            return pos
        dx = target.x - pos.x
        dy = target.y - pos.y
        # Try the dominant axis first, then the other, then any walkable move.
        moves: list[tuple[int, int]] = []
        if abs(dx) >= abs(dy):
            moves = [(sign(dx), 0), (0, sign(dy))]
        else:
            moves = [(0, sign(dy)), (sign(dx), 0)]
        for mx, my in moves:
            if (mx or my) and self.walkable(pos.x + mx, pos.y + my):
                return Pos(pos.x + mx, pos.y + my)
        return pos

    def bfs_step(self, pos: Pos, target: Pos) -> Pos:
        """Next step of a shortest path to ``target`` (BFS over walkable tiles).

        Falls back to a greedy step if the target is unreachable. The map is
        small (~500 tiles), so a fresh BFS per move is comfortably cheap and
        avoids the oscillation a greedy walker suffers against obstacles.
        """
        if pos.as_tuple() == target.as_tuple():
            return pos
        from collections import deque

        start = pos.as_tuple()
        goal = target.as_tuple()
        came_from: dict[tuple[int, int], tuple[int, int]] = {start: start}
        queue: deque[tuple[int, int]] = deque([start])
        while queue:
            cx, cy = queue.popleft()
            if (cx, cy) == goal:
                break
            for mx, my in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                nx, ny = cx + mx, cy + my
                if (nx, ny) not in came_from and self.walkable(nx, ny):
                    came_from[(nx, ny)] = (cx, cy)
                    queue.append((nx, ny))
        if goal not in came_from:
            return self.step_toward(pos, target)  # unreachable — do our best
        # Walk the path back from goal to the first step out of start.
        node = goal
        while came_from[node] != start:
            node = came_from[node]
        return Pos(*node)

    def random_step(self, pos: Pos, rng: random.Random) -> Pos:
        """One step of a random walk (may stay put)."""
        options = [(0, 0)]
        for mx, my in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            if self.walkable(pos.x + mx, pos.y + my):
                options.append((mx, my))
        mx, my = rng.choice(options)
        return Pos(pos.x + mx, pos.y + my)

    def near(self, a: Pos, b: Pos, radius: int = 1) -> bool:
        return max(abs(a.x - b.x), abs(a.y - b.y)) <= radius

    def to_payload(self) -> dict:
        """Static map data for the frontend (sent once on connect)."""
        return {
            "width": self.width,
            "height": self.height,
            "tiles": self.tiles,
            "locations": {k: {"x": v[0], "y": v[1], "label": LOCATION_LABELS[k]}
                          for k, v in LOCATIONS.items()},
        }


def sign(n: int) -> int:
    return (n > 0) - (n < 0)


# --- day/night ---------------------------------------------------------- #
DAY_MINUTES = 24 * 60


def phase_for(minute: int) -> str:
    """Coarse label for a minute-of-day in [0, 1440)."""
    h = (minute % DAY_MINUTES) / 60.0
    if 5 <= h < 8:
        return "dawn"
    if 8 <= h < 18:
        return "day"
    if 18 <= h < 21:
        return "dusk"
    return "night"


def clock_string(minute: int) -> str:
    m = minute % DAY_MINUTES
    return f"{m // 60:02d}:{m % 60:02d}"
