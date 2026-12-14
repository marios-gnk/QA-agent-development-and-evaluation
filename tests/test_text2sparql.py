"""Tests for the Text2SPARQL tool. A scripted fake LLM replaces OpenAI, so no API key is needed."""

from pathlib import Path

import pytest

from qa_agent_development_and_evaluation import config, graph_store, population
from qa_agent_development_and_evaluation.schema_description import describe_schema
from qa_agent_development_and_evaluation.text2sparql import (
    EMPTY_FEEDBACK,
    FEW_SHOT_EXAMPLES,
    Text2Sparql,
    extract_query,
)

FIXTURES = Path(__file__).parent / "fixtures" / "esco"
PREFIXES = """PREFIX kg: <http://www.semanticweb.org/mario/ontologies/2026/10/skills-and-occupations#>
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
"""
ESSENTIAL_OF_PROGRAMMER = PREFIXES + """SELECT DISTINCT ?occupationName ?skillName WHERE {
  ?o a kg:Occupation ; rdfs:label ?l ; kg:preferredLabel ?occupationName ; kg:requiresEssentialSkill ?s .
  FILTER(LCASE(STR(?l)) = "programmer")
  ?s kg:preferredLabel ?skillName .
}"""
NO_MATCH = PREFIXES + 'SELECT ?s WHERE { ?s rdfs:label "nothing like this"@en }'


class FakeLLM:
    """Returns the scripted replies in order and records every prompt it was sent."""

    model = "fake"

    def __init__(self, *replies: str) -> None:
        self.replies = list(replies)
        self.calls: list[list[dict]] = []

    def complete(self, messages):
        self.calls.append([dict(m) for m in messages])
        return self.replies.pop(0)


def sparql(query: str) -> str:
    return f"Here you go:\n```sparql\n{query}\n```"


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


def tool(store, llm, **kwargs) -> Text2Sparql:
    return Text2Sparql(llm=llm, store=store, **kwargs)


# --------------------------------------------------------------------------- schema description


def test_schema_description_covers_only_populated_terms():
    text = describe_schema()
    for term in ("kg:Occupation", "kg:Skill", "kg:requiresSkill", "kg:requiresEssentialSkill",
                 "kg:requiresOptionalSkill", "kg:preferredLabel", "rdfs:label", "rdfs:comment"):
        assert term in text
    for term in ("Person", "JobPosition", "DegreeAward", "annualSalary", "heldBy", "gpa"):
        assert term not in text
    assert "ESCO" not in text


# --------------------------------------------------------------------------- query handling


def test_extract_query_from_code_block_or_bare_text():
    assert extract_query(sparql("SELECT * WHERE { ?s ?p ?o }")) == "SELECT * WHERE { ?s ?p ?o }"
    assert extract_query("  ASK { ?s ?p ?o }\n") == "ASK { ?s ?p ?o }"


def test_run_query_rejects_construct_and_bad_syntax(store):
    with pytest.raises(graph_store.QueryError):
        graph_store.run_query(store, "CONSTRUCT { ?s ?p ?o } WHERE { ?s ?p ?o }")
    with pytest.raises(graph_store.QueryError):
        graph_store.run_query(store, "SELECT ?x WHERE { ?x ?y }")


def test_context_is_cut_to_max_rows(store):
    result = graph_store.run_query(store, PREFIXES + "SELECT ?l WHERE { ?s rdfs:label ?l }")
    text = result.to_text(max_rows=2)
    lines = text.splitlines()
    assert len(lines) == 4  # the note, header, 2 rows
    assert lines[0] == f"{len(result.rows)} rows; only the first 2 are shown."
    assert result.to_text(max_rows=1000).splitlines()[0] == f"{len(result.rows)} rows; all are shown."


# --------------------------------------------------------------------------- the tool


def test_answers_from_first_query_matched_by_alternative_label(store):
    llm = FakeLLM(sparql(ESSENTIAL_OF_PROGRAMMER), "A software developer needs to write code.")
    result = tool(store, llm).answer("What essential skills does a Programmer need?")
    assert result.succeeded and len(result.attempts) == 1
    assert result.attempts[0].row_count == 1
    assert result.context.splitlines()[0] == "1 row; all are shown."
    assert "software developer\twrite code" in result.context
    assert result.answer == "A software developer needs to write code."
    # The answer prompt contains the question, the query and the results.
    answer_prompt = llm.calls[-1][-1]["content"]
    assert "Programmer" in answer_prompt and "write code" in answer_prompt


def test_retries_after_an_error(store):
    llm = FakeLLM(sparql("SELECT ?x WHERE { ?x ?y }"), sparql(ESSENTIAL_OF_PROGRAMMER), "answer")
    result = tool(store, llm).answer("q")
    assert [a.error is not None for a in result.attempts] == [True, False]
    assert result.query == ESSENTIAL_OF_PROGRAMMER
    # The error was sent back to the LLM together with its failed reply.
    retry_prompt = llm.calls[1]
    assert retry_prompt[-2]["role"] == "assistant"
    assert "failed with this error" in retry_prompt[-1]["content"]


def test_retries_after_empty_result_and_stops_when_query_is_confirmed(store):
    llm = FakeLLM(sparql(NO_MATCH), sparql(NO_MATCH), "No information.")
    result = tool(store, llm).answer("q")
    assert len(result.attempts) == 1  # the repeated query is not run again
    assert llm.calls[1][-1]["content"] == EMPTY_FEEDBACK
    assert result.succeeded and result.query == NO_MATCH
    assert result.confirmed_empty
    assert result.context == "The query returned no rows."


def test_gives_up_after_max_retries(store):
    bad = sparql("SELECT ?x WHERE { ?x ?y }")
    llm = FakeLLM(bad, bad, bad, "I could not answer.")
    result = tool(store, llm, max_retries=2).answer("q")
    assert len(result.attempts) == 3
    assert not result.succeeded and result.query is None
    assert "every generated query failed" in result.context


def test_keeps_last_successful_empty_result_if_a_later_attempt_fails(store):
    llm = FakeLLM(sparql(NO_MATCH), sparql("SELECT ?x WHERE { ?x ?y }"), "No information.")
    result = tool(store, llm, max_retries=1).answer("q")
    assert result.query == NO_MATCH
    assert not result.confirmed_empty  # the LLM changed its query, so nothing was confirmed
    assert result.context == "The query returned no rows."


def test_result_serialises_to_json_ready_dict(store):
    result = tool(store, FakeLLM(sparql(ESSENTIAL_OF_PROGRAMMER), "answer")).answer("q")
    data = result.to_dict()
    assert data["succeeded"] is True and data["model"] == "fake"
    assert data["confirmed_empty"] is False
    assert data["attempts"][0]["row_count"] == 1


# --------------------------------------------------------------------------- few-shot examples


@pytest.mark.skipif(not config.POPULATED_GRAPH_PATH.is_file(), reason="run `uv run populate-kg` first")
@pytest.mark.parametrize("example", FEW_SHOT_EXAMPLES, ids=lambda ex: ex["question"])
def test_few_shot_examples_return_results_on_the_populated_graph(example):
    result = graph_store.run_query(graph_store.default_store(), example["sparql"])
    assert not result.is_empty


@pytest.mark.skipif(not config.POPULATED_GRAPH_PATH.is_file(), reason="run `uv run populate-kg` first")
def test_preferred_name_match_excludes_entities_that_only_share_an_alternative_label():
    # "accountant" is the preferred name of one occupation and an alternative name of
    # "financial controller"; "plumber" is also an alternative name of "pipe welder".
    store = graph_store.default_store()
    counts = graph_store.run_query(store, FEW_SHOT_EXAMPLES[2]["sparql"])
    assert [row["occupationName"] for row in counts.rows] == ["accountant"]
    shared = graph_store.run_query(store, FEW_SHOT_EXAMPLES[3]["sparql"])
    assert {row["firstName"] for row in shared.rows} == {"plumber"}
