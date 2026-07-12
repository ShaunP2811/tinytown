"""Agent decision parsing, mock decisions, and daily routines."""

import json
import random

from tinytown.agents import Villager, mock_decision, parse_decision, routine
from tinytown.world import Pos


def make_v(job="Gardener", **kw) -> Villager:
    return Villager(name=kw.get("name", "Wren"), color="#fff", job=job,
                    personality="Curious.", goals=["tend the park"],
                    spawn="park", pos=Pos(2, 6))


def test_parse_valid_move():
    d = parse_decision('{"action":"move","target":"cafe","thought":"coffee"}', {"Marcus"})
    assert d.action == "move" and d.target == "cafe" and d.thought == "coffee"


def test_parse_move_target_normalised():
    d = parse_decision('{"action":"move","target":"the CAFE"}', {"Marcus"})
    assert d.action == "move" and d.target == "cafe"


def test_parse_talk_fuzzy_name():
    d = parse_decision('{"action":"talk","target":"marc"}', {"Marcus", "Dot"})
    assert d.action == "talk" and d.target == "Marcus"


def test_parse_talk_unknown_person_falls_back_to_wander():
    d = parse_decision('{"action":"talk","target":"a stranger"}', {"Marcus"})
    assert d.action == "wander"


def test_parse_garbage_is_safe():
    d = parse_decision("the model rambled without json", set())
    assert d.action == "wander"


def test_parse_extracts_json_from_prose():
    raw = 'Sure! Here you go: {"action":"activity","target":"reading"} hope that helps'
    d = parse_decision(raw, set())
    assert d.action == "activity" and d.target == "reading"


def test_mock_decision_always_valid_json():
    v = make_v()
    rng = random.Random(3)
    for minute in (2 * 60, 9 * 60, 14 * 60, 22 * 60):
        rt = routine(v, minute)
        obj = json.loads(mock_decision(v, "obs", ["Dot"], rng, rt, minute))
        assert obj["action"] in ("move", "talk", "activity", "wander")
        assert isinstance(obj["thought"], str)


def test_mock_decision_sleeps_when_exhausted():
    v = make_v()
    v.energy = 0.05
    obj = json.loads(mock_decision(v, "obs", [], random.Random(1), routine(v, 12 * 60), 12 * 60))
    assert obj["action"] in ("move", "activity")  # heading home / sleeping, not socialising


def test_routine_baker_is_nocturnal():
    baker = make_v(job="Night baker", name="Sable")
    assert not routine(baker, 2 * 60).wants_sleep      # night -> works
    assert routine(baker, 13 * 60).wants_sleep         # day -> sleeps


def test_routine_others_sleep_at_night():
    farmer = make_v()
    assert routine(farmer, 2 * 60).wants_sleep         # night -> sleeps
    assert not routine(farmer, 13 * 60).wants_sleep    # day -> awake
