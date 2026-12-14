"""Task 2, the agent: for each question it chooses Text2SPARQL, Graph2Vector or both.

Design (decisions D7):
- **Routing (D7.1, D7.4).** One LLM call reads the question, a description of each tool and a
  few examples, and returns JSON ``{"tool": ..., "reason": ...}``. The code then runs the
  chosen tool(s). The choice is recorded, so Task 3 can score it against the intended tool.
- **Both tools (D7.2, D7.5).** The router also splits the question into one sub-question per
  tool, so each tool answers only its part. Their contexts are put in one prompt under
  labelled sections, and one final LLM call answers the original question only from them.
- **Fallback (D7.3).** If Text2SPARQL was chosen alone and no query ran or the final query
  returned no rows, Graph2Vector also runs and the answer comes from both contexts. An empty
  result the LLM confirmed (by repeating its query) is an answer, so it does not trigger the
  fallback. The router's own choice is kept separately from the tools actually used.
- **Unusable router reply (D7.6).** Both tools run, but ``route.tool`` is None: the router made
  no choice, so tool-selection accuracy counts the question as a miss.
- With a single tool and no fallback, the agent returns that tool's answer and context as
  they are, with no extra LLM call.

Ask with ``uv run qa-agent "Which essential skills does a data scientist need?"``.
"""

from __future__ import annotations

import argparse
import json
import re
from dataclasses import asdict, dataclass

from pyoxigraph import Store

from qa_agent_development_and_evaluation import graph_store
from qa_agent_development_and_evaluation.graph2vector import Graph2Vector, Graph2VectorResult
from qa_agent_development_and_evaluation.llm import ChatModel, OpenAIChat
from qa_agent_development_and_evaluation.text2sparql import Text2Sparql, Text2SparqlResult

TEXT2SPARQL = "text2sparql"
GRAPH2VECTOR = "graph2vector"
BOTH = "both"
TOOLS = (TEXT2SPARQL, GRAPH2VECTOR, BOTH)

# --------------------------------------------------------------------------- prompts

# The example questions below must not appear in the Task 3 evaluation questions (D7.4).
ROUTER_SYSTEM_PROMPT = """\
You route questions about occupations and skills to the right tool. Both tools answer from the same knowledge graph, in which every occupation is linked to its essential and optional skills, and every occupation and skill has a name, alternative names and a description.

Tools:
- "text2sparql": writes and runs an exact database query. Best when the question names specific occupations or skills and asks for exact facts about them: their skills or the occupations that require them, counts, rankings, comparisons, or what two entities have in common. It needs the exact names of the entities and cannot match vague descriptions.
- "graph2vector": a similarity search that finds the occupations or skills whose names and descriptions are closest in meaning to the question, and returns each one with its links. Best when the question describes entities by topic, interests or meaning instead of naming them ("jobs that involve ...", "skills related to ..."). It returns only the few closest entities, so it cannot give exact counts or complete lists over the whole graph.
- "both": the question has an exact part about a named entity and a part that needs a search by meaning. Then also split the question into two self-contained sub-questions: "sparql_question" for the exact part and "vector_question" for the part that needs a search by meaning. Each tool receives only its sub-question.

Examples:
Question: How many essential skills does a chemical engineer need?
{"tool": "text2sparql", "reason": "a count about a named occupation"}
Question: Which skills do a carpenter and a pharmacist have in common?
{"tool": "text2sparql", "reason": "a comparison of two named occupations"}
Question: Which careers would suit someone who enjoys teaching young children?
{"tool": "graph2vector", "reason": "occupations described by an interest, not named"}
Question: What skills are related to speaking confidently in public?
{"tool": "graph2vector", "reason": "skills described by meaning"}
Question: What does a sommelier need to know, and which other jobs involve tasting drinks?
{"tool": "both", "reason": "exact skills of a named occupation plus a search for similar jobs", "sparql_question": "What skills does a sommelier need?", "vector_question": "Which jobs involve tasting drinks?"}

Return only a JSON object with the keys "tool" and "reason", plus "sparql_question" and "vector_question" when the tool is "both"."""

COMBINED_ANSWER_SYSTEM_PROMPT = """\
You answer questions about occupations and skills using only information retrieved from a knowledge graph by two tools:
- SPARQL query results: exact and complete results of a database query (with the query that produced them).
- Similarity-search entries: occupations or skills found because they are close in meaning to the question, each with its links.
Each section names the question its tool was given, which may be only part of the question to answer.
Rules:
- Use only facts present in the retrieved information. Do not add knowledge of your own.
- For exact facts, counts and complete lists, rely on the SPARQL results. The first line of the results gives the number of rows: use it for counts.
- Similarity-search entries may be irrelevant to the question: ignore those.
- If a section contains nothing useful, rely on the other one. If neither helps, say that the knowledge graph contains no information that answers the question.
- Refer to occupations and skills by the names used in the retrieved information. If results cover several entities with the same name, keep them apart.
- If a list is said to show only some items, say that it is partial and give the total.
- Be concise."""


def combined_answer_user_prompt(question: str, sparql: Text2SparqlResult, vector: Graph2VectorResult) -> str:
    query = sparql.query or "(no query could be run)"
    return (
        f"Question: {question}\n\n"
        f"SPARQL query:\n{query}\n\n"
        f"{combined_context(sparql, vector)}"
    )


def combined_context(sparql: Text2SparqlResult, vector: Graph2VectorResult) -> str:
    """The two tools' contexts under labelled sections; the agent's context for Task 3."""
    return (
        f"=== SPARQL query results (for: {sparql.question}) ===\n{sparql.context}\n\n"
        f"=== Similarity-search entries (for: {vector.question}) ===\n{vector.context}"
    )


# --------------------------------------------------------------------------- routing

_JSON_OBJECT = re.compile(r"\{.*\}", re.DOTALL)


@dataclass
class Route:
    # "text2sparql", "graph2vector" or "both"; None if the router's reply was unusable (D7.6).
    # This is the router's own choice, scored for tool-selection accuracy.
    tool: str | None
    reason: str
    error: str | None = None  # set when the router's reply was unusable (then both tools run)
    # For "both": the part of the question each tool gets (D7.5). None means the full question.
    sparql_question: str | None = None
    vector_question: str | None = None


def parse_route(reply: str) -> Route:
    """Read the router's JSON. On any problem return no tool (the agent then runs both), and
    record why."""
    match = _JSON_OBJECT.search(reply)
    try:
        data = json.loads(match.group(0) if match else reply)
        tool = str(data["tool"]).strip().lower()
        if tool not in TOOLS:
            raise ValueError(f"unknown tool {data['tool']!r}")
    except (ValueError, KeyError, TypeError) as error:
        return Route(tool=None, reason="router reply unusable", error=f"{type(error).__name__}: {error}")
    route = Route(tool=tool, reason=str(data.get("reason", "")).strip())
    if tool == BOTH:
        route.sparql_question = _sub_question(data, "sparql_question")
        route.vector_question = _sub_question(data, "vector_question")
    return route


def _sub_question(data: dict, key: str) -> str | None:
    value = data.get(key)
    return value.strip() or None if isinstance(value, str) else None


def sparql_found_nothing(result: Text2SparqlResult) -> bool:
    """True if no query ran, or the final query returned no rows (an ASK result counts as found).
    An empty result the LLM confirmed by repeating its query is an answer, not a failure."""
    if result.query is None:
        return True
    if result.confirmed_empty:
        return False
    return next(a.row_count for a in reversed(result.attempts) if a.error is None) == 0


# --------------------------------------------------------------------------- the agent


@dataclass
class AgentResult:
    question: str
    answer: str
    context: str  # exactly what the final answer was based on; the context for Task 3
    route: Route  # the router's choice (route.tool): scored for tool-selection accuracy
    tools_used: list[str]  # the tools actually run (differs from the route after a fallback)
    fallback: str | None = None  # why the other tool was added, if it was
    text2sparql: Text2SparqlResult | None = None
    graph2vector: Graph2VectorResult | None = None
    model: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


class Agent:
    """Routes each question and runs the chosen tool(s). The tools are built on first use, so a
    question routed only to Text2SPARQL does not load the vector index."""

    def __init__(
        self,
        llm: ChatModel | None = None,
        store: Store | None = None,
        text2sparql: Text2Sparql | None = None,
        graph2vector: Graph2Vector | None = None,
        fallback: bool = True,
    ) -> None:
        self.llm = llm or OpenAIChat()
        self._store = store
        self._text2sparql = text2sparql
        self._graph2vector = graph2vector
        self.fallback = fallback

    @property
    def store(self) -> Store:
        if self._store is None:
            self._store = graph_store.default_store()
        return self._store

    @property
    def text2sparql(self) -> Text2Sparql:
        if self._text2sparql is None:
            self._text2sparql = Text2Sparql(llm=self.llm, store=self.store)
        return self._text2sparql

    @property
    def graph2vector(self) -> Graph2Vector:
        if self._graph2vector is None:
            self._graph2vector = Graph2Vector(llm=self.llm, store=self.store)
        return self._graph2vector

    def route(self, question: str) -> Route:
        reply = self.llm.complete(
            [{"role": "system", "content": ROUTER_SYSTEM_PROMPT}, {"role": "user", "content": f"Question: {question}"}]
        )
        return parse_route(reply)

    def answer(self, question: str) -> AgentResult:
        route = self.route(question)  # route.tool None (unusable reply): both tools run, below
        model = getattr(self.llm, "model", "")

        if route.tool == GRAPH2VECTOR:
            vector = self.graph2vector.answer(question)
            return AgentResult(question, vector.answer, vector.context, route, [GRAPH2VECTOR],
                               graph2vector=vector, model=model)

        sparql = self.text2sparql.answer(route.sparql_question or question)
        fallback = None
        if route.tool == TEXT2SPARQL:
            if not (self.fallback and sparql_found_nothing(sparql)):
                return AgentResult(question, sparql.answer, sparql.context, route, [TEXT2SPARQL],
                                   text2sparql=sparql, model=model)
            fallback = "no SPARQL query could be run" if sparql.query is None else "the SPARQL query returned no rows"

        vector = self.graph2vector.answer(route.vector_question or question)
        answer = self.llm.complete(
            [
                {"role": "system", "content": COMBINED_ANSWER_SYSTEM_PROMPT},
                {"role": "user", "content": combined_answer_user_prompt(question, sparql, vector)},
            ]
        )
        return AgentResult(
            question=question,
            answer=answer.strip(),
            context=combined_context(sparql, vector),
            route=route,
            tools_used=[TEXT2SPARQL, GRAPH2VECTOR],
            fallback=fallback,
            text2sparql=sparql,
            graph2vector=vector,
            model=model,
        )


# --------------------------------------------------------------------------- entry point


def main() -> None:
    parser = argparse.ArgumentParser(description="Answer a question with the agent (Task 2): it picks the tool(s).")
    parser.add_argument("question")
    parser.add_argument("--json", action="store_true", help="print the full result as JSON")
    args = parser.parse_args()
    result = Agent().answer(args.question)
    if args.json:
        print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
        return
    print(f"--- route: {result.route.tool or 'none'} ({result.route.reason})")
    if result.route.error:
        print(f"    router error: {result.route.error}; both tools run")
    if result.fallback:
        print(f"    fallback: {result.fallback}; Graph2Vector added")
    if result.text2sparql is not None:
        print(f"\n--- SPARQL query\n{result.text2sparql.query or '(none ran)'}")
    if result.graph2vector is not None:
        print(f"\n--- search: {result.graph2vector.search_text!r} (type: {result.graph2vector.entity_type})")
        for hit in result.graph2vector.hits:
            print(f"    {hit.score:.3f}  {hit.entity_type:<10}  {hit.name}")
    print(f"\n--- answer\n{result.answer}")


if __name__ == "__main__":
    main()
