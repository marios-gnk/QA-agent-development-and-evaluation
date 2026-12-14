"""Tests for the Task 3 evaluation: the question file, context units, the judge's metrics and
the summaries. The LLM, embedder and agent are fakes, so no API key is needed."""

import json

import numpy as np
import pytest

from qa_agent_development_and_evaluation import evaluation
from qa_agent_development_and_evaluation.agent import BOTH, GRAPH2VECTOR, TEXT2SPARQL
from qa_agent_development_and_evaluation.evaluation import (
    AGENT,
    Judge,
    Question,
    context_units,
    load_questions,
    planned_runs,
    sparql_units,
    vector_units,
)


class FakeLLM:
    model = "fake-judge"

    def __init__(self, *replies) -> None:
        self.replies = [r if isinstance(r, str) else json.dumps(r) for r in replies]
        self.calls = []

    def complete(self, messages):
        self.calls.append(messages)
        return self.replies.pop(0)


class FakeEmbedder:
    """Maps each text to a fixed vector: texts listed in ``vectors`` get theirs, others [1, 0]."""

    model = "fake-embedding"

    def __init__(self, vectors: dict[str, list[float]] | None = None) -> None:
        self.vectors = vectors or {}

    def embed(self, texts):
        return np.array([self.vectors.get(t, [1.0, 0.0]) for t in texts], dtype=np.float32)


# --------------------------------------------------------------------------- the question file

# Entities and topics of the prompt examples, which must not leak into the questions
# (D5.3 few-shot examples, D6.5 planning examples, D7.4 router examples).
FORBIDDEN = [
    "web developer", "python", "accountant", "plumber", "heating technician",  # D5.3
    "animal", "conflict", "plant", "garden",  # D6.5
    "chemical engineer", "carpenter", "pharmacist", "young children", "speaking confidently",
    "public speaking", "sommelier", "tasting", "drink",  # D7.4
]


def test_question_file_meets_the_assignment():
    questions = load_questions()
    by_set = {s: [q for q in questions if q.intended_tool == s] for s in (TEXT2SPARQL, GRAPH2VECTOR, BOTH)}
    assert len(by_set[TEXT2SPARQL]) >= 15
    assert len(by_set[GRAPH2VECTOR]) >= 15
    assert by_set[BOTH]  # the mixed set of D8.1


@pytest.mark.parametrize("term", FORBIDDEN)
def test_questions_do_not_reuse_prompt_examples(term):
    leaks = [q.id for q in load_questions() if term in q.question.lower()]
    assert not leaks, f"{term!r} appears in {leaks}"


def test_planned_runs_cover_the_grid_and_the_agent():
    qs = [Question("S", TEXT2SPARQL, "s"), Question("V", GRAPH2VECTOR, "v"), Question("B", BOTH, "b")]
    runs = {(q.id, system) for q, system in planned_runs(qs)}
    assert runs == {("S", TEXT2SPARQL), ("S", GRAPH2VECTOR), ("S", AGENT),
                    ("V", TEXT2SPARQL), ("V", GRAPH2VECTOR), ("V", AGENT), ("B", AGENT)}


# --------------------------------------------------------------------------- context units

SPARQL_CONTEXT = "2 rows; all are shown.\noccupationName\tskillName\nbaker\tknead dough\nbaker\tbake bread"
VECTOR_CONTEXT = (
    "[1] (similarity 0.612)\nOccupation: deck officer\nEssential skills (2): a; b\n\n"
    "[2] (similarity 0.580)\nSkill: navigate\nEssential for occupations: none"
)


def test_sparql_units_are_rows_with_their_column_names():
    assert sparql_units(SPARQL_CONTEXT) == ["occupationName: baker; skillName: knead dough",
                                            "occupationName: baker; skillName: bake bread"]
    assert sparql_units("ASK result: true") == ["ASK result: true"]
    assert sparql_units("The query returned no rows.") == []
    assert sparql_units("No query could be run: every generated query failed.") == []


def test_vector_units_are_entries_without_the_similarity_line():
    assert vector_units(VECTOR_CONTEXT) == ["Occupation: deck officer\nEssential skills (2): a; b",
                                            "Skill: navigate\nEssential for occupations: none"]
    assert vector_units("No entries were retrieved.") == []


def test_agent_units_pool_every_tool_that_ran():
    both = {"context": "...", "text2sparql": {"context": SPARQL_CONTEXT}, "graph2vector": {"context": VECTOR_CONTEXT}}
    assert len(context_units(AGENT, both)) == 4
    one = {"context": VECTOR_CONTEXT, "text2sparql": None, "graph2vector": {"context": VECTOR_CONTEXT}}
    assert len(context_units(AGENT, one)) == 2


def test_the_judge_sees_the_sparql_query_with_its_results():
    sparql = {"query": "SELECT ?occupationName ...", "context": SPARQL_CONTEXT}
    assert evaluation.judged_context(TEXT2SPARQL, sparql).startswith("SPARQL query that produced the results:\nSELECT")
    failed = {"query": None, "context": "No query could be run."}
    assert "(no query could be run)" in evaluation.judged_context(TEXT2SPARQL, failed)
    vector = {"context": VECTOR_CONTEXT, "text2sparql": None, "graph2vector": {"context": VECTOR_CONTEXT}}
    assert evaluation.judged_context(AGENT, vector) == VECTOR_CONTEXT
    both = {"context": "combined", "text2sparql": sparql, "graph2vector": {"context": VECTOR_CONTEXT}}
    assert evaluation.judged_context(AGENT, both).endswith("\n\ncombined")
    assert evaluation.sparql_query_of(AGENT, both) == sparql["query"]


# --------------------------------------------------------------------------- the judge


def test_faithfulness_is_the_share_of_supported_claims():
    llm = FakeLLM({"claims": ["a", "b", "c", "d"]},
                  {"verdicts": [{"claim": i, "supported": i != 4, "reason": "r"} for i in range(1, 5)]})
    result = Judge(llm, FakeEmbedder()).faithfulness("q", "answer", "context")
    assert result["score"] == 0.75
    assert [c["supported"] for c in result["claims"]] == [True, True, True, False]
    assert "context" in llm.calls[1][1]["content"]  # the verdicts are checked against the context


def test_faithfulness_is_undefined_without_claims():
    llm = FakeLLM({"claims": []})
    assert Judge(llm, FakeEmbedder()).faithfulness("q", "no information", "ctx")["score"] is None
    assert len(llm.calls) == 1  # no verdict call


def test_faithfulness_rejects_a_verdict_count_mismatch():
    llm = FakeLLM({"claims": ["a", "b"]}, {"verdicts": [{"claim": 1, "supported": True}]})
    with pytest.raises(evaluation.JudgeError):
        Judge(llm, FakeEmbedder()).faithfulness("q", "a", "ctx")


def test_answer_relevance_is_the_mean_similarity_of_reverse_questions():
    embedder = FakeEmbedder({"original": [1.0, 0.0], "same": [1.0, 0.0], "orthogonal": [0.0, 1.0]})
    llm = FakeLLM({"questions": ["same", "orthogonal"], "noncommittal": False})
    result = Judge(llm, embedder).answer_relevance("original", "answer")
    assert result["score"] == pytest.approx(0.5)
    assert result["similarities"] == [1.0, 0.0]


def test_a_noncommittal_answer_scores_zero_relevance():
    llm = FakeLLM({"questions": ["same"], "noncommittal": True})
    assert Judge(llm, FakeEmbedder()).answer_relevance("q", "I don't know")["score"] == 0.0


def test_context_relevance_counts_valid_unit_numbers_once():
    llm = FakeLLM({"relevant": [1, 1, 3, 9, "2", "x"]})  # 9 is out of range, "x" is not a number
    result = Judge(llm, FakeEmbedder()).context_relevance("q", ["u1", "u2", "u3", "u4"])
    assert result["relevant"] == [1, 2, 3]
    assert result["score"] == 0.75


def test_context_relevance_is_undefined_without_units():
    llm = FakeLLM()
    assert Judge(llm, FakeEmbedder()).context_relevance("q", [])["score"] is None
    assert not llm.calls


def test_score_run_records_an_unusable_reply_and_keeps_the_other_metrics():
    run = {"question_id": "S01", "system": TEXT2SPARQL, "question": "q",
           "result": {"answer": "a", "context": SPARQL_CONTEXT, "query": "SELECT ?x"}}
    llm = FakeLLM("not json", {"questions": ["q"], "noncommittal": False}, {"relevant": [1]})
    scored = Judge(llm, FakeEmbedder()).score_run(run)
    assert "SELECT ?x" in llm.calls[2][1]["content"]  # the query is background for context relevance
    assert scored["faithfulness"]["score"] is None and "not JSON" in scored["faithfulness"]["error"]
    assert scored["answer_relevance"]["score"] == pytest.approx(1.0)
    assert scored["context_relevance"]["score"] == 0.5


# --------------------------------------------------------------------------- stages and summaries


class FakeResult:
    def __init__(self, data: dict) -> None:
        self.data = data

    def to_dict(self) -> dict:
        return self.data


class FakeAgent:
    """Answers with fixed results; the router always picks Text2SPARQL."""

    def __init__(self) -> None:
        tool = lambda ctx: type("Tool", (), {"answer": lambda self, q: FakeResult({"answer": "a", "context": ctx})})()
        self.text2sparql, self.graph2vector = tool(SPARQL_CONTEXT), tool(VECTOR_CONTEXT)

    def answer(self, question):
        return FakeResult({"answer": "a", "context": SPARQL_CONTEXT, "tools_used": [TEXT2SPARQL], "fallback": None,
                           "route": {"tool": TEXT2SPARQL, "reason": "r", "error": None},
                           "text2sparql": {"context": SPARQL_CONTEXT}, "graph2vector": None})


def test_stages_are_resumable_and_summarise_routing(tmp_path, monkeypatch):
    questions = [Question("S01", TEXT2SPARQL, "s?"), Question("V01", GRAPH2VECTOR, "v?")]
    monkeypatch.setattr(evaluation, "load_questions", lambda path=None: questions)
    evaluation.generate(questions, tmp_path, agent=FakeAgent(), workers=1)
    assert len(evaluation._read_jsonl(tmp_path / "runs.jsonl")) == 6
    evaluation.generate(questions, tmp_path, agent=None, workers=1)  # nothing left: no agent is built

    replies = []
    for _ in range(6):
        replies += [{"claims": ["c"]}, {"verdicts": [{"claim": 1, "supported": True}]},
                    {"questions": ["q"], "noncommittal": False}, {"relevant": [1, 2]}]
    evaluation.score(tmp_path, judge=Judge(FakeLLM(*replies), FakeEmbedder()), workers=1)
    summary = evaluation.summarise(questions, tmp_path)

    assert summary["routing"]["accuracy"] == 0.5  # V01 was routed to Text2SPARQL
    assert summary["routing"]["confusion"] == {GRAPH2VECTOR: {TEXT2SPARQL: 1}, TEXT2SPARQL: {TEXT2SPARQL: 1}}
    cells = {(m["system"], m["set"]): m for m in summary["metrics"]}
    assert len(cells) == 6 and cells[(AGENT, GRAPH2VECTOR)]["faithfulness"] == 1.0
    for name in ("scores.csv", "routing.csv", "summary.json", "summary.md"):
        assert (tmp_path / name).is_file()


def test_an_unusable_route_counts_as_wrong():
    runs = [{"question_id": "B01", "system": AGENT, "result": {
        "route": {"tool": None, "reason": "router reply unusable", "error": "bad"},
        "tools_used": [TEXT2SPARQL, GRAPH2VECTOR], "fallback": None}}]
    routing = evaluation.routing_table([Question("B01", BOTH, "b?")], runs)
    assert routing.loc[0, "routed_to"] == "none" and not routing.loc[0, "correct"]
