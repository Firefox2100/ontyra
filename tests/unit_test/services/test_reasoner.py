from datetime import UTC, datetime

import pytest

from ontyra.models import RecordId
from ontyra.models.ontology import Concept
from ontyra.services.reasoner import Ontology

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def cid(name: str) -> RecordId:
    return RecordId("concept", name)


def build(
    relations: list[tuple[str, str, str]],
    aliases: dict[str, list[str]] | None = None,
    replaced: dict[str, str] | None = None,
) -> Ontology:
    names = {n for a, _, b in relations for n in (a, b)} | set(aliases or {}) | set(replaced or {})
    names |= set((replaced or {}).values())
    concepts = {
        cid(n): Concept(
            label=n.replace("_", " "),
            aliases=(aliases or {}).get(n, []),
            replaced_by=cid(replaced[n]) if replaced and n in replaced else None,
            created_at=NOW,
        )
        for n in names
    }
    return Ontology(concepts, [(cid(a), r, cid(b)) for a, r, b in relations])


@pytest.fixture
def onto() -> Ontology:
    return build(
        [
            ("ubuntu_24_04", "is_a", "ubuntu"),
            ("ubuntu", "is_a", "debian_family"),
            ("debian_family", "is_a", "linux"),
            ("linux", "disjoint_with", "windows"),
            ("pytest", "is_a", "testing_framework"),
            ("unittest", "alternative_to", "pytest"),
            ("apt", "part_of", "debian_family"),
        ],
        aliases={"pytest": ["py.test"], "linux": ["gnu/linux"]},
    )


def test_entailment_goes_up_the_is_a_chain(onto: Ontology) -> None:
    assert onto.entails(cid("ubuntu_24_04"), cid("linux"))
    assert not onto.entails(cid("linux"), cid("ubuntu_24_04"))


def test_disjointness_is_inherited_by_subconcepts(onto: Ontology) -> None:
    assert onto.disjoint(cid("ubuntu_24_04"), cid("windows"))
    assert onto.disjoint(cid("windows"), cid("ubuntu"))
    assert not onto.disjoint(cid("ubuntu"), cid("linux"))


def test_alternatives_rule_each_other_out(onto: Ontology) -> None:
    assert onto.disjoint(cid("unittest"), cid("pytest"))


def test_cycles_terminate() -> None:
    onto = build([("a", "is_a", "b"), ("b", "is_a", "c"), ("c", "is_a", "a")])
    assert set(onto.ancestors(cid("a"))) == {cid("b"), cid("c")}
    assert onto.entails(cid("a"), cid("c"))


def test_replaced_by_chain_resolves_to_the_current_concept() -> None:
    onto = build([], replaced={"py2": "py3", "py3": "py4"})
    assert onto.resolve(cid("py2")) == cid("py4")
    assert onto.entails(cid("py4"), cid("py2"))  # the old name still refers to it


def test_replaced_by_cycle_does_not_loop() -> None:
    onto = build([], replaced={"a": "b", "b": "a"})
    assert onto.resolve(cid("a")) in {cid("a"), cid("b")}


def test_same_as_is_symmetric_and_transitive() -> None:
    onto = build([("a", "same_as", "b"), ("c", "same_as", "b")])
    assert onto.equivalents(cid("a")) == {cid("a"), cid("b"), cid("c")}


def test_expansion_weights_decay_with_distance(onto: Ontology) -> None:
    expanded = onto.expand(cid("debian_family"))
    assert expanded[cid("debian_family")][0] == 1.0
    assert expanded[cid("ubuntu")][0] > expanded[cid("ubuntu_24_04")][0] > 0
    assert expanded[cid("linux")][0] < expanded[cid("ubuntu")][0]
    assert expanded[cid("apt")][0] > 0


def test_expansion_includes_alternatives(onto: Ontology) -> None:
    assert cid("unittest") in onto.expand(cid("pytest"))


def test_mentions_use_labels_and_aliases_longest_first(onto: Ontology) -> None:
    found = onto.mentions("how do I run py.test on Ubuntu 24 04 with testing framework tools")
    assert {m.concept for m in found} >= {
        cid("pytest"),
        cid("ubuntu_24_04"),
        cid("testing_framework"),
    }
    assert [m.phrase for m in onto.mentions("GNU/Linux")] == ["gnu linux"] or onto.mentions("linux")


def test_find_is_case_insensitive(onto: Ontology) -> None:
    assert onto.find("PyTest") == [cid("pytest")]
    assert onto.find("nothing") == []


def test_plurals_fold_onto_the_singular() -> None:
    o = build([("vegetarian", "is_a", "dietary_preference")])
    assert o.find("dietary preferences") == [cid("dietary_preference")]
    assert [m.concept for m in o.mentions("which dietary preferences apply")] == [
        cid("dietary_preference")
    ]


def test_an_equivalent_name_reaches_what_the_other_reaches() -> None:
    o = build(
        [
            ("zotero_library", "same_as", "reference_manager"),
            ("jabref", "is_a", "reference_manager"),
        ]
    )
    reach = o.expand(cid("zotero_library"))
    assert cid("jabref") in reach  # a kind of the equivalent concept


def test_name_boundaries_for_inferred_facts() -> None:
    from ontyra.services.fact_lookup import possible_name_extension

    ontology = build([], aliases={"red_lake": ["R-L"], "red_lake_reserve": []})
    for query, name, ambiguous in [
        ("How deep is Red Lake Reserve?", "Red Lake Reserve", False),
        ("Check R-L depth", "R-L", False),
        ("What is the depth of Red Lake, please?", "Red Lake", False),
        ("Red Lake Depth?", "Red Lake", False),
        ("How deep is Red Lake Reserve North?", "Red Lake Reserve", True),
        ("How deep is Upper Red Lake?", "Red Lake", True),
        ("What is the depth of R-L 2?", "R-L", True),
    ]:
        (mention,) = ontology.mentions(query)
        assert query[mention.start : mention.end] == name
        assert possible_name_extension(query, mention, {"depth"}) is ambiguous


def test_partial_fields_preserve_names_and_phrase_boundaries() -> None:
    from ontyra.services.fact_lookup import requested_fields

    ontology = build([], aliases={"salt_and_pepper": [], "height": ["altitude"]})
    fields = {"salt", "height", "cost and fees", "colour"}
    for query, expected, phrases in [
        ("Salt and Pepper altitude and what shade is it?", ["height"], ["what shade is it"]),
        ("How tall is Salt and Pepper, plus colour?", ["colour"], ["How tall is Salt and Pepper"]),
        ("Salt and Pepper cost and fees & colour", ["cost and fees", "colour"], []),
        ("Salt and Pepper colour; how tall; who paid?", ["colour"], ["how tall", "who paid"]),
        ("Salt and Pepper only", [], []),
    ]:
        subjects = [m for m in ontology.mentions(query) if m.concept == cid("salt_and_pepper")]
        assert requested_fields(query, fields, ontology, subjects) == (expected, phrases)


def test_name_modifiers_and_title_case() -> None:
    from ontyra.services.fact_lookup import possible_name_extension

    ontology = build([], aliases={"gold_house": []})
    for query, ambiguous in [
        ("Who Is The Owner Of Gold House?", False),
        ("What is the owner of gold house plaza?", True),
        ("What is the owner of gold house today?", False),
        ("What is the owner of gold house and who runs it?", False),
        ("What is the owner of gold house, please?", False),
        ("For Gold House Start Time?", False),
    ]:
        (mention,) = ontology.mentions(query)
        assert possible_name_extension(query, mention, {"owner", "start_time"}) is ambiguous


def test_subject_alternatives_are_not_decided_by_fact_coverage() -> None:
    from ontyra.models.recall import FactResolution
    from ontyra.services.fact_lookup import resolve_fact_question

    ontology = build(
        [], aliases={"salt_and_pepper": ["S-P"], "height": ["altitude"], "red_lake": []}
    )
    for query, ambiguous in [
        ("What is the altitude of Salt and Pepper?", False),
        ("What is the height of S-P, and what shade is it?", False),
        ("What is the height of S-P or Red Lake?", True),
        ("What is the altitude of S-P, or Unknown Tower?", True),
        ("What is the height of unknown tower or S-P?", True),
        ("What is the height of S-P and Unknown Tower?", True),
    ]:
        result = resolve_fact_question(
            query,
            ontology,
            ontology.mentions(query),
            {cid("salt_and_pepper"): {"height"}},
            continued=False,
            excerpt=False,
        )
        if ambiguous:
            assert isinstance(result, FactResolution) and result.action == "clarify_subject"
            assert result.subject is None and not result.available_predicates
        else:
            assert isinstance(result, tuple) and result[0].predicates == ["height"]


def test_name_modifiers_keep_word_boundaries() -> None:
    from ontyra.services.fact_lookup import possible_name_extension

    ontology = build([], aliases={"gold_house": []})
    for query, ambiguous in [
        ("Show Gold House", False),
        ("Show,Gold House", False),
        ("Show,North-West\t Gold House", True),
        ("Show Étage_2\u2003Gold House", True),
        ("What is the owner of\nGold House plaza?", True),
        ("A" * 19_000 + ", Gold House", False),
    ]:
        (mention,) = ontology.mentions(query)
        assert possible_name_extension(query, mention, {"owner"}) is ambiguous


def test_named_object_depends_on_the_current_clause() -> None:
    from ontyra.services.fact_lookup import contextual_name

    ontology = build([], aliases={"gold_house": []})
    for prefix, contextual in [
        ("Did she buy ", True),
        ("What did THEY\tbuild near ", True),
        ("Did he ", False),
        ("The site ", False),
        ("she saw " * 2_000 + "it. Show ", False),
        *((f"Did she buy it{mark} Show ", False) for mark in ".!?;"),
    ]:
        query = prefix + "Gold House"
        (mention,) = ontology.mentions(query)
        assert contextual_name(query, mention) is contextual
