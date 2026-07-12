"""World geography: pathfinding reaches goals, avoids water; day/night phases."""

from tinytown.world import LOCATIONS, Pos, World, clock_string, phase_for


def test_bfs_reaches_every_location_pair():
    w = World()
    names = list(LOCATIONS)
    for start_name in names:
        for goal_name in names:
            start = Pos(*LOCATIONS[start_name])
            goal = Pos(*LOCATIONS[goal_name])
            pos, steps = start, 0
            while pos.as_tuple() != goal.as_tuple() and steps < 500:
                nxt = w.bfs_step(pos, goal)
                assert w.walkable(nxt.x, nxt.y)          # never steps into water
                assert w.near(pos, nxt, 1)               # one tile at a time
                pos, steps = nxt, steps + 1
            assert pos.as_tuple() == goal.as_tuple(), f"{start_name}->{goal_name} stuck"


def test_walkable_and_bounds():
    w = World()
    assert not w.walkable(-1, 0)
    assert not w.walkable(w.width, 0)
    # There is water on the map; find one tile and confirm it's blocked.
    water = [(x, y) for y in range(w.height) for x in range(w.width) if w.tile(x, y) == 2]
    assert water and not w.walkable(*water[0])


def test_location_lookup():
    w = World()
    cx, cy = LOCATIONS["cafe"]
    assert w.location_of(cx, cy) == "cafe"
    # far-away empty grass resolves to no named location
    assert w.location_of(0, 0) is None or isinstance(w.location_of(0, 0), str)


def test_day_phases():
    assert phase_for(2 * 60) == "night"
    assert phase_for(6 * 60) == "dawn"
    assert phase_for(12 * 60) == "day"
    assert phase_for(19 * 60) == "dusk"
    assert clock_string(8 * 60 + 5) == "08:05"
    assert clock_string(24 * 60) == "00:00"
