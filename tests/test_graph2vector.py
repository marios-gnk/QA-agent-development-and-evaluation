"""Tests for the Graph2Vector tool, with a fake LLM and a fake embedder (no API key needed)."""

import hashlib
import json
from pathlib import Path

import numpy as np
import pytest
from pyoxigraph import RdfFormat, Store

from qa_agent_development_and_evaluation import config, graph2vector, graph_store, population
from qa_agent_development_and_evaluation.graph2vector import Graph2Vector, load_or_build_index, parse_plan

FIXTURES = Path(__file__).parent / "fixtures" / "esco"
O1, S1 = "http://data.europa.eu/esco/occupation/o1", "http://data.europa.eu/esco/skill/s1"


class FakeEmbedder:
    """Bag-of-words vectors from hashed words, so texts sharing words are similar."""

    def __init__(self, model: str = "fake-embedding", dim: int = 64) -> None:
        self.model, self.dim, self.calls = model, dim, 0

    def embed(self, texts):
        self.calls += 1
        vectors = np.zeros((len(texts), self.dim), dtype=np.float32)
        for row, text in enumerate(texts):
            for word in text.lower().replace(":", " ").replace(".", " ").split():
                vectors[row, int(hashlib.md5(word.encode()).hexdigest(), 16) % self.dim] += 1
        return vectors + 1e-6  # no all-zero rows


class FakeLLM:
    model = "fake"

    def __init__(self, *replies: str) -> None:
        self.replies, self.calls = list(replies), []

    def complete(self, messages):
        self.calls.append(messages)
        return self.replies.pop(0)


@pytest.fixture(scope="module")
def store(tmp_path_factory):
    built = population.build_graph(
        config.SCHEMA_PATH,
        population.load_concepts(FIXTURES / "skills_en.csv"),
        population.load_concepts(FIXTURES / "occupations_en.csv"),
        population.load_relations(FIXTURES / "occupationSkillRelations_en.csv"),
    )
    path = tmp_path_factory.mktemp("graph") / "fixture.ttl"
    built.graph.serialize(destination=path, format="turtle")
    return graph_store.load_store(path)


def plan(entity_type: str, search_text: str) -> str:
    return json.dumps({"entity_type": entity_type, "search_text": search_text})


# --------------------------------------------------------------------------- documents and index


def test_documents_have_names_alternative_names_and_descriptions(store):
    docs = {d.iri: d for d in graph2vector.build_documents(store)}
    assert len(docs) == 5
    o1 = docs[O1]
    assert (o1.entity_type, o1.name, o1.alt_names) == ("occupation", "software developer", ["coder", "programmer"])
    assert o1.text == (
        "Occupation: software developer\nAlso known as: coder; programmer\nDescription: Builds software systems."
    )
    assert docs[S1].alt_names == ["develop code", "program software"]  # the preferred label is not repeated


def test_index_is_cached_and_rebuilt_when_the_model_changes(store, tmp_path):
    embedder = FakeEmbedder()
    first = load_or_build_index(store, embedder, index_dir=tmp_path)
    assert embedder.calls == 1
    assert np.allclose(np.linalg.norm(first.vectors, axis=1), 1.0)
    meta = json.loads((tmp_path / "meta.json").read_text())
    assert (meta["documents"], meta["occupations"], meta["skills"]) == (5, 2, 3)

    second = load_or_build_index(store, embedder, index_dir=tmp_path)
    assert embedder.calls == 1  # loaded from the cache
    assert np.array_equal(first.vectors, second.vectors)

    other = FakeEmbedder(model="other-model")
    load_or_build_index(store, other, index_dir=tmp_path)
    assert other.calls == 1  # a different model invalidates the cache


def test_search_filters_by_entity_type(store, tmp_path):
    embedder = FakeEmbedder()
    index = load_or_build_index(store, embedder, index_dir=tmp_path)
    query = embedder.embed(["software"])[0]
    occupations = index.search(query, k=10, entity_type="occupation")
    assert {index.documents[i].entity_type for i, _ in occupations} == {"occupation"}
    assert len(occupations) == 2
    assert len(index.search(query, k=3)) == 3


# --------------------------------------------------------------------------- context


def test_occupation_context_lists_its_skills(store):
    doc = next(d for d in graph2vector.build_documents(store) if d.iri == O1)
    text = graph2vector.verbalize(store, doc, max_linked=30)
    assert "Essential skills (1): write code" in text
    assert "Optional skills (1): Python" in text


def test_skill_context_lists_occupations_with_a_cap(store):
    doc = next(d for d in graph2vector.build_documents(store) if d.iri == S1)
    text = graph2vector.verbalize(store, doc, max_linked=30)
    assert "Essential for occupations (1): software developer" in text
    assert "Optional for occupations (1): software tester" in text
    capped = graph2vector._list_line("Essential for occupations", ["a", "b", "c"], cap=2)
    assert capped == "Essential for occupations (3 in total; only the first 2 alphabetically are shown): a; b"


def test_context_counts_distinct_entities_that_share_a_preferred_label():
    # Two different occupations share the label "analyst"; the skill's context must count both.
    turtle = f"""
        @prefix kg: <{config.KG}> .
        <http://ex/o1> a kg:Occupation ; kg:preferredLabel "analyst" ; kg:requiresEssentialSkill <http://ex/s> .
        <http://ex/o2> a kg:Occupation ; kg:preferredLabel "analyst" ; kg:requiresEssentialSkill <http://ex/s> .
        <http://ex/s> a kg:Skill ; kg:preferredLabel "analyse data" .
    """
    shared = Store()
    shared.load(turtle.encode(), format=RdfFormat.TURTLE)
    doc = next(d for d in graph2vector.build_documents(shared) if d.iri == "http://ex/s")
    text = graph2vector.verbalize(shared, doc, max_linked=30)
    assert "Essential for occupations (2): analyst; analyst" in text


# --------------------------------------------------------------------------- plan parsing


def test_parse_plan_reads_json_even_inside_extra_text():
    parsed = parse_plan('Sure:\n{"entity_type": "Skill", "search_text": "testing software"}', "q")
    assert (parsed.entity_type, parsed.search_text, parsed.error) == ("skill", "testing software", None)


@pytest.mark.parametrize("reply", ["not json", '{"entity_type": "job", "search_text": "x"}', '{"search_text": "x"}'])
def test_parse_plan_falls_back_to_the_question(reply):
    parsed = parse_plan(reply, "the question")
    assert (parsed.entity_type, parsed.search_text) == ("both", "the question")
    assert parsed.error


# --------------------------------------------------------------------------- the tool


def test_answer_retrieves_filtered_hits_and_answers_from_their_context(store, tmp_path):
    embedder = FakeEmbedder()
    index = load_or_build_index(store, embedder, index_dir=tmp_path)
    llm = FakeLLM(plan("occupation", "coder programmer"), "A software developer.")
    tool = Graph2Vector(llm=llm, embedder=embedder, store=store, index=index, k=1)
    result = tool.answer("Which job builds software?")
    assert [h.name for h in result.hits] == ["software developer"]
    assert result.entity_type == "occupation" and result.search_text == "coder programmer"
    assert result.context.startswith("[1] (similarity ")
    assert "Essential skills (1): write code" in result.context
    assert result.answer == "A software developer."
    answer_prompt = llm.calls[-1][-1]["content"]
    assert "Which job builds software?" in answer_prompt and "write code" in answer_prompt
    data = result.to_dict()
    assert data["hits"][0]["entity_type"] == "occupation" and data["embedding_model"] == "fake-embedding"


def test_tool_refuses_an_index_built_with_another_model(store, tmp_path):
    index = load_or_build_index(store, FakeEmbedder(model="a"), index_dir=tmp_path)
    with pytest.raises(ValueError):
        Graph2Vector(llm=FakeLLM(), embedder=FakeEmbedder(model="b"), store=store, index=index)
