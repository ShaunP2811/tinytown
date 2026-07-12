"""Memory retrieval: relevance, recency and importance blending."""

from tinytown.memory import MemoryStore, estimate_importance, tokenize


def make_store() -> MemoryStore:
    return MemoryStore(":memory:")


def test_relevance_beats_noise():
    store = make_store()
    store.add("Wren", "observation", "The weather is grey over the fields", tick=0)
    store.add("Wren", "observation", "Marcus locked a drawer in the cafe", tick=0)
    store.add("Wren", "observation", "Dot was haggling at the market", tick=0)

    top = store.retrieve("Wren", "what is Marcus hiding in the cafe", now_tick=0, k=1)
    assert top[0].content == "Marcus locked a drawer in the cafe"


def test_recency_breaks_ties():
    store = make_store()
    old = store.add("Iris", "observation", "A quiet walk in the park", tick=0, importance=3.0)
    new = store.add("Iris", "observation", "A quiet walk in the park again", tick=50, importance=3.0)

    # Query is equally (ir)relevant to both; the newer one should win on recency.
    results = store.retrieve("Iris", "walk park quiet", now_tick=50, k=2)
    assert results[0].id == new.id
    assert results[1].id == old.id


def test_importance_lifts_a_memory():
    store = make_store()
    store.add("Bo", "observation", "Someone left a hammer by the well", tick=0, importance=1.0)
    juicy = store.add("Bo", "event", "The bridge collapsed into the river", tick=0, importance=10.0)

    top = store.retrieve("Bo", "anything notable happening", now_tick=0, k=1)
    assert top[0].id == juicy.id


def test_retrieve_is_scoped_per_agent():
    store = make_store()
    store.add("Ada", "observation", "secret tunnel under the market", tick=0)
    results = store.retrieve("Bo", "secret tunnel", now_tick=0, k=5)
    assert results == []


def test_kind_filter():
    store = make_store()
    store.add("Ada", "observation", "clouds", tick=0)
    store.add("Ada", "reflection", "I think Marcus is hiding something", tick=0)
    only = store.retrieve("Ada", "Marcus", now_tick=0, k=5, kinds={"reflection"})
    assert len(only) == 1 and only[0].kind == "reflection"


def test_importance_heuristic_flags_salient_words():
    assert estimate_importance("just some grass", "observation") < \
        estimate_importance("a mysterious locked drawer holds a secret", "observation")


def test_tokenizer_drops_stopwords():
    toks = tokenize("I think that the cat is on the mat")
    assert "think" in toks and "cat" in toks and "mat" in toks
    assert "the" not in toks and "is" not in toks


def test_prune_forgets_old_low_value_observations():
    store = make_store()
    for i in range(100):
        store.add("Ada", "observation", f"nothing much happened {i}", tick=i, importance=1.0)
    store.add("Ada", "reflection", "I think Marcus is hiding something", tick=101, importance=6.0)

    removed = store.prune("Ada", max_observations=20)
    assert removed == 80
    assert store.count("Ada") == 21             # 20 observations + the reflection
    kinds = {m.kind for m in store.all_for("Ada")}
    assert "reflection" in kinds                # high-value memory survived


def test_retrieval_scales_with_candidate_set():
    # With hundreds of memories, the relevant one must still surface (FTS/LIKE
    # candidate gathering, not a full scan+score of everything).
    store = make_store()
    for i in range(300):
        store.add("Ada", "observation", f"filler entry number {i}", tick=i)
    store.add("Ada", "observation", "the treasure is buried under the old oak", tick=301)
    top = store.retrieve("Ada", "where is the treasure buried", now_tick=301, k=1)
    assert "treasure" in top[0].content


def test_shareable_excludes_mundane_conversation():
    store = make_store()
    store.add("Ada", "conversation", "we said hello and talked about weather", importance=5.0)
    store.add("Ada", "reflection", "Marcus is hiding a secret", importance=6.0)
    store.add("Ada", "event", "the bridge collapsed", importance=8.0)
    shared = store.shareable("Ada")
    assert shared and all(m.kind in {"gossip", "event", "reflection"} for m in shared)
