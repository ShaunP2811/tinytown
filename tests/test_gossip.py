"""Gossip propagation: a fact must be able to travel A -> B -> C, with
provenance preserved and no endless re-infection loops."""

from tinytown.agents import Villager
from tinytown.config import Settings
from tinytown.conversation import converse
from tinytown.llm import LLMClient
from tinytown.memory import MemoryStore
from tinytown.world import Pos, World


def make_store() -> MemoryStore:
    return MemoryStore(":memory:")


def test_spread_preserves_provenance_and_origin():
    store = make_store()
    root = store.add("Marcus", "reflection", "Marcus keeps a locked drawer",
                     tick=0, importance=6.0, subject="Marcus")

    copy = store.spread(root, "Dot", teller="Marcus", tick=1)
    assert copy is not None
    assert copy.agent == "Dot"
    assert copy.kind == "gossip"
    assert copy.source == "Marcus"          # who told Dot
    assert copy.root_origin == root.id      # descends from the original


def test_no_reinfection():
    store = make_store()
    root = store.add("A", "gossip", "The well ran dry", tick=0, importance=5.0)
    first = store.spread(root, "B", teller="A", tick=1)
    assert first is not None
    assert store.knows_origin("B", root.id)
    # Telling B the same rooted fact again does nothing.
    again = store.spread(root, "B", teller="A", tick=2)
    assert again is None


def test_fact_travels_a_to_b_to_c():
    store = make_store()
    root = store.add("A", "gossip", "There is treasure under the park",
                     tick=0, importance=6.0, subject=None)

    ab = store.spread(root, "B", teller="A", tick=1)
    assert ab is not None
    bc = store.spread(ab, "C", teller="B", tick=2)     # B passes it on
    assert bc is not None

    assert store.knows_origin("C", root.id)
    assert bc.source == "B"                 # C heard it from B...
    assert bc.root_origin == root.id        # ...but it's the same rumor
    # And C can't be re-infected by the original either.
    assert store.spread(root, "C", teller="A", tick=3) is None


def test_spread_records_mutated_content_and_parent():
    store = make_store()
    root = store.add("A", "gossip", "the well ran dry", tick=0, importance=6.0)
    copy = store.spread(root, "B", teller="A", tick=1, content="the well ran BONE dry, apparently")
    assert copy.content == "the well ran BONE dry, apparently"   # mutated retelling
    assert copy.parent_id == root.id                             # retold from the root
    assert copy.root_origin == root.id


def test_rumor_chain_and_roots():
    store = make_store()
    root = store.add("A", "gossip", "fact zero", tick=0, importance=6.0)
    ab = store.spread(root, "B", teller="A", tick=1, content="fact one")
    store.spread(ab, "C", teller="B", tick=2, content="fact two")

    chain = store.rumor_chain(root.id)
    assert [c["content"] for c in chain] == ["fact zero", "fact one", "fact two"]
    assert [c["agent"] for c in chain] == ["A", "B", "C"]
    # parent linkage forms the A -> B -> C spine
    by_id = {c["id"]: c for c in chain}
    c_last = chain[-1]
    assert by_id[c_last["parent_id"]]["agent"] == "B"

    roots = store.all_rumor_roots()
    assert roots and roots[0]["root_id"] == root.id and roots[0]["hops"] == 2


def _villager(name: str, pos: Pos) -> Villager:
    return Villager(name=name, color="#fff", job="villager",
                    personality="Chatty.", goals=["talk"], spawn="plaza", pos=pos)


async def test_conversation_spreads_gossip_in_mock_mode():
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    settings.provider = "mock"           # force canned responses, no network
    llm = LLMClient(settings)
    assert llm.mock_mode

    store = make_store()
    world = World()
    ada = _villager("Ada", Pos(*world.anchor("cafe").as_tuple()))
    bo = _villager("Bo", Pos(*world.anchor("cafe").as_tuple()))

    # Ada knows something juicy; Bo does not.
    secret = store.add("Ada", "reflection", "Marcus is hiding something",
                       tick=0, importance=7.0, subject="Marcus")
    assert not store.knows_origin("Bo", secret.id)

    result = await converse(llm, store, world, ada, bo, tick=10, rng=_rng())

    assert len(result.transcript) > 0
    assert store.knows_origin("Bo", secret.id)          # the rumor reached Bo
    assert any("Bo" in ev for ev in result.gossip_events)


def _rng():
    import random
    return random.Random(1)
