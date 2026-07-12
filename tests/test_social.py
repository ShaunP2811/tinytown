"""Relationship/affinity model."""

from tinytown.social import Relationships


def test_affinity_is_symmetric():
    r = Relationships()
    r.nudge("Ada", "Bo", 0.4)
    assert r.get("Ada", "Bo") == r.get("Bo", "Ada") == 0.4


def test_affinity_clamped_and_counted():
    r = Relationships()
    r.nudge("Ada", "Bo", 0.8)
    r.nudge("Ada", "Bo", 0.8)          # would exceed 1.0
    assert r.get("Ada", "Bo") == 1.0
    assert r.count("Ada", "Bo") == 2


def test_descriptor_reflects_feeling():
    r = Relationships()
    assert "don't really know" in r.descriptor("Ada", "Bo")
    r.nudge("Ada", "Bo", 0.6)
    assert "fond" in r.descriptor("Ada", "Bo")
    r.nudge("Ada", "Cara", -0.7)
    assert "dislike" in r.descriptor("Ada", "Cara")


def test_graph_payload_filters_unknown_and_tiny():
    r = Relationships()
    r.nudge("Ada", "Bo", 0.5)
    r.nudge("Ada", "Zed", 0.5)         # Zed not in the town
    g = r.graph_payload(["Ada", "Bo", "Cara"])
    pairs = {(e["a"], e["b"]) for e in g["edges"]}
    assert ("Ada", "Bo") in pairs
    assert all("Zed" not in (e["a"], e["b"]) for e in g["edges"])
