"""Tests for the agent's routing, fallback and combined answer. The tools and the LLM are fakes,
so no API key, graph or vector index is needed."""

import json

import pytest

from qa_agent_development_and_evaluation.agent import (
    BOTH,
    GRAPH2VECTOR,
    TEXT2SPARQL,
    Agent,
    parse_route,
    sparql_found_nothing,
)
from qa_agent_development_and_evaluation.graph2vector import Graph2VectorResult, Hit
from qa_agent_development_and_evaluation.text2sparql import Attempt, Text2SparqlResult


class FakeLLM:
    model = "fake"

    def __init__(self, *replies: str) -> None:
        self.replies = list(replies)
        self.calls: list[list[dict]] = []

    def complete(self, messages):
        self.calls.append([dict(m) for m in messages])
        return self.replies.pop(0)


def sparql_result(rows: int | None = 3, query: str | None = "SELECT ...",
                  confirmed_empty: bool = False) -> Text2SparqlResult:
    if query is None:  # every attempt failed
        return Text2SparqlResult("q", "sparql answer", None, "No query could be run.",
                                 [Attempt(query="BROKEN", error="parse error")], "fake")
    context = f"{rows} rows; all are shown.\nname\nx"
    return Text2SparqlResult("q", "sparql answer", query, context, [Attempt(query=query, row_count=rows)], "fake",
                             confirmed_empty=confirmed_empty)


def vector_result() -> Graph2VectorResult:
    hits = [Hit("http://ex/o", "occupation", "zookeeper", 0.71)]
    return Graph2VectorResult("q", "vector answer", "animals", "occupation", hits,
                              "[1] (similarity 0.710)\nOccupation: zookeeper", model="fake")


class FakeTool:
    def __init__(self, result) -> None:
        self.result = result
        self.questions: list[str] = []

    def answer(self, question):
        self.questions.append(question)
        return self.result


class Unused:
    def answer(self, question):
        raise AssertionError("this tool should not run")


def route(tool: str) -> str:
    return json.dumps({"tool": tool, "reason": "test"})


# --------------------------------------------------------------------------- parsing


def test_parse_route_reads_json_even_inside_extra_text():
    parsed = parse_route('Sure:\n```json\n{"tool": "Graph2Vector", "reason": "vague"}\n```')
    assert (parsed.tool, parsed.reason, parsed.error) == (GRAPH2VECTOR, "vague", None)


@pytest.mark.parametrize("reply", ["no json here", '{"tool": "web search"}', '{"reason": "x"}', "[1, 2]"])
def test_parse_route_records_no_choice_for_an_unusable_reply(reply):
    parsed = parse_route(reply)
    assert parsed.tool is None  # not BOTH: selection accuracy must count it as a miss (D7.6)
    assert parsed.error


def test_sparql_found_nothing():
    assert not sparql_found_nothing(sparql_result(rows=3))
    assert sparql_found_nothing(sparql_result(rows=0))
    assert sparql_found_nothing(sparql_result(query=None))
    assert not sparql_found_nothing(sparql_result(rows=None))  # an ASK result


# --------------------------------------------------------------------------- routing


def test_text2sparql_route_returns_its_answer_without_running_graph2vector():
    llm = FakeLLM(route(TEXT2SPARQL))
    sparql = FakeTool(sparql_result())
    result = Agent(llm=llm, text2sparql=sparql, graph2vector=Unused()).answer("How many skills?")
    assert sparql.questions == ["How many skills?"]
    assert (result.route.tool, result.tools_used, result.fallback) == (TEXT2SPARQL, [TEXT2SPARQL], None)
    assert (result.answer, result.context) == ("sparql answer", sparql.result.context)
    assert len(llm.calls) == 1  # only the router; the tool's own answer is reused


def test_graph2vector_route_returns_its_answer():
    llm = FakeLLM(route(GRAPH2VECTOR))
    vector = FakeTool(vector_result())
    result = Agent(llm=llm, text2sparql=Unused(), graph2vector=vector).answer("Jobs with animals?")
    assert (result.route.tool, result.tools_used) == (GRAPH2VECTOR, [GRAPH2VECTOR])
    assert (result.answer, result.context) == ("vector answer", vector.result.context)
    assert result.text2sparql is None


def test_both_route_gives_each_tool_its_sub_question_and_answers_from_the_merged_context():
    reply = json.dumps({"tool": BOTH, "reason": "mixed", "sparql_question": "Skills of a baker?",
                        "vector_question": "Jobs involving bread?"})
    llm = FakeLLM(reply, "combined answer")
    sparql, vector = FakeTool(sparql_result()), FakeTool(vector_result())
    result = Agent(llm=llm, text2sparql=sparql, graph2vector=vector).answer("Baker skills and bread jobs?")
    assert (sparql.questions, vector.questions) == (["Skills of a baker?"], ["Jobs involving bread?"])
    assert (result.route.tool, result.tools_used, result.fallback) == (BOTH, [TEXT2SPARQL, GRAPH2VECTOR], None)
    assert result.answer == "combined answer"
    assert result.context.index("=== SPARQL query results") < result.context.index("=== Similarity-search entries")
    assert sparql.result.context in result.context and vector.result.context in result.context
    final_prompt = llm.calls[-1][1]["content"]
    assert final_prompt.startswith("Question: Baker skills and bread jobs?")  # the original question
    assert "SELECT ..." in final_prompt and result.context in final_prompt


def test_both_route_without_sub_questions_gives_each_tool_the_full_question():
    llm = FakeLLM(route(BOTH), "combined answer")
    sparql, vector = FakeTool(sparql_result()), FakeTool(vector_result())
    Agent(llm=llm, text2sparql=sparql, graph2vector=vector).answer("Mixed question?")
    assert sparql.questions == vector.questions == ["Mixed question?"]


def test_sub_questions_are_read_only_for_both():
    reply = '{"tool": "text2sparql", "reason": "x", "sparql_question": "ignored", "vector_question": " "}'
    assert (parse_route(reply).sparql_question, parse_route(reply).vector_question) == (None, None)
    both = parse_route('{"tool": "both", "reason": "x", "sparql_question": " A? ", "vector_question": ""}')
    assert (both.sparql_question, both.vector_question) == ("A?", None)


@pytest.mark.parametrize(("sparql", "reason"), [
    (sparql_result(rows=0), "the SPARQL query returned no rows"),
    (sparql_result(query=None), "no SPARQL query could be run"),
])
def test_empty_or_failed_sparql_falls_back_to_both_tools(sparql, reason):
    llm = FakeLLM(route(TEXT2SPARQL), "combined answer")
    result = Agent(llm=llm, text2sparql=FakeTool(sparql), graph2vector=FakeTool(vector_result())).answer("q?")
    assert result.route.tool == TEXT2SPARQL  # the router's choice is kept for selection accuracy
    assert result.tools_used == [TEXT2SPARQL, GRAPH2VECTOR]
    assert result.fallback == reason
    assert result.answer == "combined answer"


def test_confirmed_empty_sparql_result_does_not_fall_back():
    llm = FakeLLM(route(TEXT2SPARQL))
    sparql = sparql_result(rows=0, confirmed_empty=True)
    result = Agent(llm=llm, text2sparql=FakeTool(sparql), graph2vector=Unused()).answer("q?")
    assert (result.tools_used, result.fallback, result.answer) == ([TEXT2SPARQL], None, "sparql answer")


def test_fallback_can_be_switched_off():
    llm = FakeLLM(route(TEXT2SPARQL))
    agent = Agent(llm=llm, text2sparql=FakeTool(sparql_result(rows=0)), graph2vector=Unused(), fallback=False)
    result = agent.answer("q?")
    assert (result.tools_used, result.fallback, result.answer) == ([TEXT2SPARQL], None, "sparql answer")


def test_unusable_router_reply_uses_both_tools_and_records_no_choice():
    llm = FakeLLM("I am not sure.", "combined answer")
    sparql, vector = FakeTool(sparql_result()), FakeTool(vector_result())
    result = Agent(llm=llm, text2sparql=sparql, graph2vector=vector).answer("q?")
    assert result.route.tool is None and result.route.error
    assert result.tools_used == [TEXT2SPARQL, GRAPH2VECTOR]
    assert sparql.questions == vector.questions == ["q?"]
    assert result.answer == "combined answer"


def test_result_serialises_to_json():
    llm = FakeLLM(route(BOTH), "combined answer")
    result = Agent(llm=llm, text2sparql=FakeTool(sparql_result()), graph2vector=FakeTool(vector_result())).answer("q?")
    data = json.loads(json.dumps(result.to_dict()))
    assert data["route"]["tool"] == BOTH
    assert data["graph2vector"]["hits"][0]["name"] == "zookeeper"
