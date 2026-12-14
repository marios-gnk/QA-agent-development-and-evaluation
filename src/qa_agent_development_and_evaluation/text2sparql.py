"""Task 2, Text2SPARQL tool: question -> SPARQL (by the LLM) -> results -> grounded answer.

Steps (decisions D5):
1. The LLM writes one SELECT/ASK query from a generated description of the populated part
   of the schema (``schema_description``), a fixed set of rules and a few static examples.
2. The query runs on the populated graph in Oxigraph (``graph_store``).
3. If it fails, or returns no rows, the query and the error go back to the LLM, which may
   revise it, up to ``max_retries`` times. Every attempt is kept for the report.
4. A second LLM call writes the answer using only the results (at most ``max_context_rows``
   rows, with the total stated first when rows are cut). The results are the context Task 3 scores the answer on.

Run with ``uv run text2sparql "Which skills does a web developer need?"``.
"""

from __future__ import annotations

import argparse
import json
import re
from dataclasses import asdict, dataclass, field

from pyoxigraph import Store

from qa_agent_development_and_evaluation import graph_store
from qa_agent_development_and_evaluation.graph_store import QueryError, QueryResult
from qa_agent_development_and_evaluation.llm import ChatModel, Message, OpenAIChat
from qa_agent_development_and_evaluation.schema_description import PREFIXES, describe_schema

_PREFIX_BLOCK = "\n".join(f"PREFIX {p}: <{ns}>" for p, ns in PREFIXES.items() if p != "rdf")

# --------------------------------------------------------------------------- few-shot examples
# Hand-written and checked against the populated graph (tests/test_text2sparql.py runs each
# one). Their entities (web developer, Python, accountant, plumber, heating technician) must
# not be reused in the Task 3 evaluation questions, so the examples can't leak answers.


def match_by_name(var: str, cls: str, name: str, best: str = "best", label: str = "label") -> str:
    """The name-matching pattern of rule 3 (decisions D5.5, D5.8), as used in the examples.

    Finds the entities of class ``cls`` that have ``name`` as any rdfs:label, and keeps only
    those whose kg:preferredLabel is ``name`` if there are any. The subquery scores every
    candidate (1 = preferred name, 0 = other label) once; the outer filter keeps the best
    score. Binds ``?{var}`` and its preferred name ``?{var}Name``.
    """
    return f"""  {{ SELECT (MAX(?score) AS ?{best}) WHERE {{
      ?candidate a {cls} ; rdfs:label ?candidateLabel ; kg:preferredLabel ?candidateName .
      FILTER(LCASE(STR(?candidateLabel)) = "{name}")
      BIND(IF(LCASE(STR(?candidateName)) = "{name}", 1, 0) AS ?score) }} }}
  ?{var} a {cls} ;
      rdfs:label ?{label} ;
      kg:preferredLabel ?{var}Name .
  FILTER(LCASE(STR(?{label})) = "{name}")
  FILTER(IF(LCASE(STR(?{var}Name)) = "{name}", 1, 0) = ?{best})"""


FEW_SHOT_EXAMPLES: list[dict[str, str]] = [
    {
        "question": "What are the essential skills of a web developer?",
        "sparql": f"""{_PREFIX_BLOCK}
SELECT DISTINCT ?occupationName ?skillName WHERE {{
{match_by_name("occupation", "kg:Occupation", "web developer")}
  ?occupation kg:requiresEssentialSkill ?skill .
  ?skill kg:preferredLabel ?skillName .
}}
ORDER BY ?occupationName ?skillName""",
    },
    {
        "question": "Which occupations need Python, and is it essential or optional for them?",
        "sparql": f"""{_PREFIX_BLOCK}
SELECT DISTINCT ?skillName ?occupationName ?relation WHERE {{
{match_by_name("skill", "kg:Skill", "python")}
  VALUES ?relation {{ kg:requiresEssentialSkill kg:requiresOptionalSkill }}
  ?occupation ?relation ?skill ;
      kg:preferredLabel ?occupationName .
}}
ORDER BY ?relation ?occupationName""",
    },
    {
        "question": "How many essential and how many optional skills does an accountant have?",
        "sparql": f"""{_PREFIX_BLOCK}
SELECT ?occupationName (COUNT(DISTINCT ?essential) AS ?essentialSkills)
       (COUNT(DISTINCT ?optional) AS ?optionalSkills) WHERE {{
{match_by_name("occupation", "kg:Occupation", "accountant")}
  {{ ?occupation kg:requiresEssentialSkill ?essential }}
  UNION
  {{ ?occupation kg:requiresOptionalSkill ?optional }}
}}
GROUP BY ?occupationName""",
    },
    {
        "question": "Which skills do a plumber and a heating technician both require?",
        "sparql": f"""{_PREFIX_BLOCK}
SELECT DISTINCT ?firstName ?secondName ?skillName WHERE {{
{match_by_name("first", "kg:Occupation", "plumber", best="firstBest", label="firstLabel")}
{match_by_name("second", "kg:Occupation", "heating technician", best="secondBest", label="secondLabel")}
  ?first kg:requiresSkill ?skill .
  ?second kg:requiresSkill ?skill .
  ?skill kg:preferredLabel ?skillName .
}}
ORDER BY ?skillName""",
    },
    {
        "question": "Which five skills are essential for the largest number of occupations?",
        "sparql": f"""{_PREFIX_BLOCK}
SELECT ?skillName (COUNT(DISTINCT ?occupation) AS ?occupations) WHERE {{
  ?occupation kg:requiresEssentialSkill ?skill .
  ?skill kg:preferredLabel ?skillName .
}}
GROUP BY ?skill ?skillName
ORDER BY DESC(?occupations)
LIMIT 5""",
    },
    {
        "question": "What does a web developer do?",
        "sparql": f"""{_PREFIX_BLOCK}
SELECT DISTINCT ?occupationName ?description WHERE {{
{match_by_name("occupation", "kg:Occupation", "web developer")}
  ?occupation rdfs:comment ?description .
}}""",
    },
]

# --------------------------------------------------------------------------- prompts

GENERATION_RULES = """\
Rules:
1. Use only the classes and properties in the schema above.
2. Return exactly one SPARQL 1.1 query in a ```sparql code block, with all PREFIX declarations it uses, and nothing else. Use SELECT; use ASK only for a yes/no question that needs no names in the answer.
3. To find an entity named in the question, match its rdfs:label values case-insensitively against the name, lower-cased, and write occupation names in the singular. Other entities can have the same name as an alternative label, so keep only the entity whose kg:preferredLabel is that name if there is one, and otherwise every entity with that name as a label. Do this with the subquery pattern used in the examples: a subquery computes the best score (1 = preferred name, 0 = other label) and the outer FILTER keeps the entities with that score. Use a separate score variable for each entity matched by name.
4. Name entities in the results with kg:preferredLabel, never with IRIs or other rdfs:label values. Also return the preferred name of each entity you matched by name, because one name can match several entities.
5. Use kg:requiresSkill when the question does not distinguish essential from optional skills, and kg:requiresEssentialSkill or kg:requiresOptionalSkill when it does.
6. Use SELECT DISTINCT, and COUNT(DISTINCT ...) when counting.
7. Add LIMIT only when the question asks for a specific number of results."""


def generation_system_prompt(schema_description: str) -> str:
    examples = "\n\n".join(
        f"Question: {ex['question']}\n```sparql\n{ex['sparql']}\n```" for ex in FEW_SHOT_EXAMPLES
    )
    return (
        "You translate questions about occupations and skills into SPARQL queries over a "
        "knowledge graph with this schema.\n\n"
        f"{schema_description}\n\n{GENERATION_RULES}\n\nExamples:\n\n{examples}"
    )


ERROR_FEEDBACK = (
    "The query failed with this error:\n{error}\n\n"
    "Return a corrected query, following the same rules."
)
EMPTY_FEEDBACK = (
    "The query ran but returned no rows. Check that it follows the schema and the rules. "
    "If a name may be written differently in the graph (for example singular instead of plural, "
    "a verb phrase such as 'manage budgets' instead of 'budget management', or a more general "
    "term), try a variant. If you are sure the correct answer is empty, return the same query "
    "unchanged."
)

ANSWER_SYSTEM_PROMPT = """\
You answer questions about occupations and skills using only the results of a SPARQL query over a knowledge graph.
Rules:
- Use only facts present in the results. Do not add knowledge of your own.
- If there are no results, say that the knowledge graph contains no information that answers the question.
- If the results cover several entities matched by the same name (for example two occupations that share a label), say which entity each part of the answer refers to.
- The first line of the results gives the number of rows. Use it for any count of results; do not count rows yourself. Say that a list is partial, and give the total, only if that line says that not all rows are shown.
- Be concise."""


def answer_user_prompt(question: str, query: str | None, context: str) -> str:
    return f"Question: {question}\n\nSPARQL query:\n{query or '(none)'}\n\nResults:\n{context}"


# --------------------------------------------------------------------------- the tool

_CODE_BLOCK = re.compile(r"```(?:sparql)?\s*\n(.*?)```", re.DOTALL | re.IGNORECASE)


def extract_query(response: str) -> str:
    """Take the query out of the LLM's ```sparql block (or the whole reply if there is none)."""
    match = _CODE_BLOCK.search(response)
    return (match.group(1) if match else response).strip()


@dataclass
class Attempt:
    query: str
    error: str | None = None
    row_count: int | None = None  # rows returned; None if the query failed or was ASK


@dataclass
class Text2SparqlResult:
    question: str
    answer: str
    query: str | None  # the final query, or None if no attempt ran successfully
    context: str  # the results exactly as given to the answer LLM; the context for Task 3
    attempts: list[Attempt] = field(default_factory=list)
    model: str = ""
    # True if the final query returned no rows and the LLM, told so, gave the same query again:
    # the empty result is then the confirmed answer, not a failure.
    confirmed_empty: bool = False

    @property
    def succeeded(self) -> bool:
        """True if the final query ran (even if it returned no rows)."""
        return bool(self.attempts) and self.attempts[-1].error is None

    def to_dict(self) -> dict:
        return {**asdict(self), "succeeded": self.succeeded}


class Text2Sparql:
    def __init__(
        self,
        llm: ChatModel | None = None,
        store: Store | None = None,
        schema_description: str | None = None,
        max_retries: int = 2,
        max_context_rows: int = 200,
    ) -> None:
        self.llm = llm or OpenAIChat()
        self.store = store if store is not None else graph_store.default_store()
        self.system_prompt = generation_system_prompt(schema_description or describe_schema())
        self.max_retries = max_retries
        self.max_context_rows = max_context_rows

    def generate_and_run(self, question: str) -> tuple[list[Attempt], QueryResult | None, bool]:
        """Generate a query, run it, and revise it on errors or empty results.

        Returns the attempts, the last result that ran, and whether the LLM confirmed an empty
        result by repeating its query."""
        messages: list[Message] = [
            {"role": "system", "content": self.system_prompt},
            {"role": "user", "content": f"Question: {question}"},
        ]
        attempts: list[Attempt] = []
        last_ok: QueryResult | None = None
        confirmed_empty = False
        for _ in range(self.max_retries + 1):
            reply = self.llm.complete(messages)
            query = extract_query(reply)
            if attempts and attempts[-1].error is None and query == attempts[-1].query:
                confirmed_empty = True
                break  # the LLM confirmed its query: the empty result stands
            attempt = Attempt(query=query)
            attempts.append(attempt)
            try:
                result = graph_store.run_query(self.store, query)
            except QueryError as error:
                attempt.error = str(error)
                feedback = ERROR_FEEDBACK.format(error=error)
            else:
                last_ok = result
                attempt.row_count = None if result.boolean is not None else len(result.rows)
                if not result.is_empty:
                    break
                feedback = EMPTY_FEEDBACK
            messages += [{"role": "assistant", "content": reply}, {"role": "user", "content": feedback}]
        return attempts, last_ok, confirmed_empty

    def answer(self, question: str) -> Text2SparqlResult:
        attempts, result, confirmed_empty = self.generate_and_run(question)
        if result is None:
            query = None
            context = "No query could be run: every generated query failed."
        else:
            # The last attempt that ran; an empty result is kept unless a later one failed.
            query = next(a.query for a in reversed(attempts) if a.error is None)
            context = result.to_text(self.max_context_rows)
        answer = self.llm.complete(
            [
                {"role": "system", "content": ANSWER_SYSTEM_PROMPT},
                {"role": "user", "content": answer_user_prompt(question, query, context)},
            ]
        )
        return Text2SparqlResult(
            question=question,
            answer=answer.strip(),
            query=query,
            context=context,
            attempts=attempts,
            model=getattr(self.llm, "model", ""),
            confirmed_empty=confirmed_empty,
        )


def main() -> None:
    parser = argparse.ArgumentParser(description="Answer a question with the Text2SPARQL tool (Task 2).")
    parser.add_argument("question")
    parser.add_argument("--json", action="store_true", help="print the full result as JSON")
    args = parser.parse_args()
    result = Text2Sparql().answer(args.question)
    if args.json:
        print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
        return
    for number, attempt in enumerate(result.attempts, start=1):
        outcome = f"error: {attempt.error}" if attempt.error else f"{attempt.row_count} rows"
        print(f"--- attempt {number} ({outcome})\n{attempt.query}\n")
    print(f"--- answer\n{result.answer}")


if __name__ == "__main__":
    main()
