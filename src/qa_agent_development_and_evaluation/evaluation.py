"""Task 3: evaluate the two tools and the agent (decisions D8).

Three stages, each resumable (finished items in its output file are skipped):

1. **generate**: run the systems on the questions (D8.4) and save every result to
   ``outputs/evaluation/runs.jsonl``.
2. **score**: score every run with the reference-free metrics of the RAGAS paper
   (faithfulness, answer relevance, context relevance; D8.5–D8.7), computed by our own judge
   (D8.2, ``gpt-4.1``, D8.3), and save the scores with the judge's reasoning to ``scores.jsonl``.
3. **summarise**: write ``scores.csv``, ``routing.csv``, ``summary.json`` and ``summary.md``:
   mean scores per system and question set, and the agent's tool-selection accuracy.

``uv run evaluate`` runs all three. All OpenAI calls go through ``llm.py``.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

import numpy as np
import pandas as pd

from qa_agent_development_and_evaluation import config
from qa_agent_development_and_evaluation.agent import BOTH, GRAPH2VECTOR, TEXT2SPARQL, Agent
from qa_agent_development_and_evaluation.llm import ChatModel, Embedder, OpenAIChat, OpenAIEmbedder

AGENT = "agent"
SYSTEMS = (TEXT2SPARQL, GRAPH2VECTOR, AGENT)
QUESTION_SETS = (TEXT2SPARQL, GRAPH2VECTOR, BOTH)  # a question's set is its intended tool
METRICS = ("faithfulness", "answer_relevance", "context_relevance")

RUNS_FILE = "runs.jsonl"
SCORES_FILE = "scores.jsonl"


# --------------------------------------------------------------------------- questions


@dataclass(frozen=True)
class Question:
    id: str
    intended_tool: str  # also the question's set
    question: str


def load_questions(path: Path = config.QUESTIONS_PATH) -> list[Question]:
    data = json.loads(path.read_text(encoding="utf-8"))
    questions = [Question(q["id"], q["intended_tool"], q["question"]) for q in data["questions"]]
    ids = [q.id for q in questions]
    if len(ids) != len(set(ids)):
        raise ValueError(f"duplicate question ids in {path}")
    unknown = {q.intended_tool for q in questions} - set(QUESTION_SETS)
    if unknown:
        raise ValueError(f"unknown intended_tool {unknown} in {path}")
    return questions


def planned_runs(questions: Iterable[Question]) -> list[tuple[Question, str]]:
    """Which system answers which question (D8.4): both tools on both required sets (a 2×2
    grid), and the agent on every question, the mixed set included."""
    runs = []
    for q in questions:
        if q.intended_tool in (TEXT2SPARQL, GRAPH2VECTOR):
            runs += [(q, TEXT2SPARQL), (q, GRAPH2VECTOR)]
        runs.append((q, AGENT))
    return runs


# --------------------------------------------------------------------------- context units (D8.6)

_COUNT_LINE = re.compile(r"^\d+ rows?; ")
_ENTRY_START = re.compile(r"^\[\d+\] \(similarity [\d.\-]+\)$", re.MULTILINE)


def sparql_units(context: str) -> list[str]:
    """One unit per result row, written as ``column: value`` pairs so it reads on its own.
    The count line and the header are not units; an ASK result is one unit; a context with no
    rows (or no query) has none."""
    lines = context.splitlines()
    if lines and lines[0].startswith("ASK result:"):
        return [lines[0]]
    if len(lines) < 2 or not _COUNT_LINE.match(lines[0]):
        return []
    header = lines[1].split("\t")
    return ["; ".join(f"{col}: {val}" for col, val in zip(header, row.split("\t"))) for row in lines[2:]]


def vector_units(context: str) -> list[str]:
    """One unit per retrieved entity: its entry (document and link lists), without the
    ``[n] (similarity …)`` line."""
    starts = [m for m in _ENTRY_START.finditer(context)]
    units = []
    for i, match in enumerate(starts):
        end = starts[i + 1].start() if i + 1 < len(starts) else len(context)
        units.append(context[match.end() : end].strip())
    return units


def context_units(system: str, result: dict) -> list[str]:
    """The units of a run's context. For the agent, the units of every tool that ran, pooled."""
    if system == TEXT2SPARQL:
        return sparql_units(result["context"])
    if system == GRAPH2VECTOR:
        return vector_units(result["context"])
    units = []
    if result.get("text2sparql"):
        units += sparql_units(result["text2sparql"]["context"])
    if result.get("graph2vector"):
        units += vector_units(result["graph2vector"]["context"])
    return units


def sparql_query_of(system: str, result: dict) -> str | None:
    """The final SPARQL query behind a run's context, if Text2SPARQL ran and a query ran."""
    if system == TEXT2SPARQL:
        return result.get("query")
    if system == AGENT and result.get("text2sparql"):
        return result["text2sparql"].get("query")
    return None


def judged_context(system: str, result: dict) -> str:
    """The context the judge checks answers against (D8.9): the recorded context, preceded by
    the SPARQL query when Text2SPARQL ran, because the answering LLM saw the query too and a
    result table alone may not show why its rows answer the question."""
    if system == GRAPH2VECTOR or (system == AGENT and not result.get("text2sparql")):
        return result["context"]
    query = sparql_query_of(system, result) or "(no query could be run)"
    return f"SPARQL query that produced the results:\n{query}\n\n{result['context']}"


# --------------------------------------------------------------------------- judge prompts

CLAIMS_SYSTEM_PROMPT = """\
You split an answer to a question into atomic factual claims.
Rules:
- Each claim is one short, self-contained statement that can be checked on its own. Replace pronouns with the names they refer to.
- A list of items gives one claim per item (e.g. "X is an essential skill of Y").
- Include negative factual claims (e.g. "X and Y share no skills") and claims about counts or totals.
- Do not include statements that only say that information is missing, unavailable or not found, or that a list is partial without giving any fact.
- If the answer contains no factual claim, return an empty list.
Return only a JSON object: {"claims": ["...", "..."]}"""

VERDICTS_SYSTEM_PROMPT = """\
You check whether claims are supported by a context retrieved from a knowledge graph of occupations and skills.
A claim is supported only if it can be directly inferred from the context. Do not use your own knowledge: a claim that is true in the real world but not stated or implied by the context is not supported.
Return only a JSON object with one verdict per claim, in the order given:
{"verdicts": [{"claim": 1, "supported": true, "reason": "..."}, ...]}
Keep each reason to one sentence."""

REVERSE_QUESTIONS_SYSTEM_PROMPT = """\
Given an answer, write {n} different questions that the answer would answer, each one a single question a user could have asked.
Also decide whether the answer is noncommittal: true if it is evasive, vague, or says that no information was found or that it cannot answer; false otherwise.
Return only a JSON object: {{"questions": ["...", ...], "noncommittal": false}}"""

CONTEXT_RELEVANCE_SYSTEM_PROMPT = """\
You judge which numbered units of a context, retrieved from a knowledge graph of occupations and skills, are relevant to a question.
If a SPARQL query is given, it is the query that produced the result rows among the units: use it to understand what each row means, but do not judge the query itself.
A unit is relevant if it contains information needed to answer the question, or that directly helps to answer it. A unit that is only loosely related to the topic is not relevant.
Return only a JSON object with the numbers of the relevant units (an empty list if none): {"relevant": [1, 4]}"""


def _verdicts_user_prompt(context: str, claims: list[str]) -> str:
    numbered = "\n".join(f"{i}. {claim}" for i, claim in enumerate(claims, start=1))
    return f"Context:\n{context}\n\nClaims:\n{numbered}"


def _context_relevance_user_prompt(question: str, units: list[str], query: str | None = None) -> str:
    numbered = "\n\n".join(f"[{i}] {unit}" for i, unit in enumerate(units, start=1))
    background = f"SPARQL query (background, not a unit):\n{query}\n\n" if query else ""
    return f"Question: {question}\n\n{background}Context units:\n{numbered}"


# --------------------------------------------------------------------------- the judge

_JSON_OBJECT = re.compile(r"\{.*\}", re.DOTALL)


class JudgeError(ValueError):
    """The judge's reply could not be used."""


def _parse_json(reply: str) -> dict:
    match = _JSON_OBJECT.search(reply)
    try:
        data = json.loads(match.group(0) if match else reply)
    except ValueError as error:
        raise JudgeError(f"reply is not JSON: {error}") from error
    if not isinstance(data, dict):
        raise JudgeError("reply is not a JSON object")
    return data


def _cosine(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b)))


class Judge:
    """The three RAGAS-paper metrics (D8.5), each returning a dict with ``score`` (None when
    undefined, D8.7) and the judge's intermediate outputs, so every score can be inspected."""

    def __init__(self, llm: ChatModel | None = None, embedder: Embedder | None = None, n_questions: int = 3) -> None:
        self.llm = llm or OpenAIChat(model=os.environ.get("OPENAI_JUDGE_MODEL", config.DEFAULT_JUDGE_MODEL))
        self.embedder = embedder or OpenAIEmbedder()
        self.n_questions = n_questions

    def _ask(self, system: str, user: str) -> dict:
        return _parse_json(self.llm.complete([{"role": "system", "content": system}, {"role": "user", "content": user}]))

    def faithfulness(self, question: str, answer: str, context: str) -> dict:
        """Supported claims ÷ claims; undefined if the answer makes no claim."""
        data = self._ask(CLAIMS_SYSTEM_PROMPT, f"Question: {question}\n\nAnswer: {answer}")
        claims = [str(c).strip() for c in data.get("claims", []) if str(c).strip()]
        if not claims:
            return {"score": None, "claims": []}
        data = self._ask(VERDICTS_SYSTEM_PROMPT, _verdicts_user_prompt(context, claims))
        verdicts = data.get("verdicts")
        if not isinstance(verdicts, list) or len(verdicts) != len(claims):
            raise JudgeError(f"expected {len(claims)} verdicts, got {verdicts!r:.200}")
        checked = [
            {"claim": claim, "supported": verdict.get("supported") is True, "reason": str(verdict.get("reason", ""))}
            for claim, verdict in zip(claims, verdicts)
        ]
        return {"score": sum(c["supported"] for c in checked) / len(checked), "claims": checked}

    def answer_relevance(self, question: str, answer: str) -> dict:
        """Mean cosine similarity between the question and questions generated from the answer;
        0 if the answer is noncommittal."""
        data = self._ask(REVERSE_QUESTIONS_SYSTEM_PROMPT.format(n=self.n_questions), f"Answer: {answer}")
        generated = [str(q).strip() for q in data.get("questions", []) if str(q).strip()]
        noncommittal = data.get("noncommittal") is True
        if not generated:
            raise JudgeError("no questions generated")
        vectors = self.embedder.embed([question] + generated)
        similarities = [round(_cosine(vectors[0], v), 4) for v in vectors[1:]]
        score = 0.0 if noncommittal else float(np.mean(similarities))
        return {"score": score, "noncommittal": noncommittal, "generated_questions": generated,
                "similarities": similarities}

    def context_relevance(self, question: str, units: list[str], query: str | None = None) -> dict:
        """Relevant units ÷ units; undefined if the context has no units. ``query``: the SPARQL
        query behind any result rows, shown as background (D8.9)."""
        if not units:
            return {"score": None, "n_units": 0, "relevant": []}
        data = self._ask(CONTEXT_RELEVANCE_SYSTEM_PROMPT, _context_relevance_user_prompt(question, units, query))
        relevant = data.get("relevant")
        if not isinstance(relevant, list):
            raise JudgeError(f"'relevant' is not a list: {relevant!r:.200}")
        ids = sorted({int(i) for i in relevant if isinstance(i, (int, str)) and str(i).isdigit() and 1 <= int(i) <= len(units)})
        return {"score": len(ids) / len(units), "n_units": len(units), "relevant": ids}

    def score_run(self, run: dict) -> dict:
        """All three metrics for one run (a line of runs.jsonl). A metric whose judge reply is
        unusable gets ``score`` None and an ``error``."""
        result, question, system = run["result"], run["question"], run["system"]
        metrics = {
            "faithfulness": lambda: self.faithfulness(question, result["answer"], judged_context(system, result)),
            "answer_relevance": lambda: self.answer_relevance(question, result["answer"]),
            "context_relevance": lambda: self.context_relevance(question, context_units(system, result),
                                                                sparql_query_of(system, result)),
        }
        scored = {}
        for name, compute in metrics.items():
            try:
                scored[name] = compute()
            except JudgeError as error:
                scored[name] = {"score": None, "error": str(error)}
        return {"question_id": run["question_id"], "system": run["system"], "judge_model": getattr(self.llm, "model", ""),
                **scored}


# --------------------------------------------------------------------------- stage helpers


def _read_jsonl(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _run_resumable(todo: list, work: Callable[[object], dict], out_path: Path, workers: int, label: str) -> None:
    """Run ``work`` on each item, appending each finished record to ``out_path`` as soon as it
    is done, so an interrupted stage resumes where it stopped. Failed items are reported and
    left for the next run."""
    if not todo:
        print(f"{label}: nothing to do")
        return
    out_path.parent.mkdir(parents=True, exist_ok=True)
    failures = 0
    with ThreadPoolExecutor(max_workers=workers) as pool, out_path.open("a", encoding="utf-8") as out:
        futures = {pool.submit(work, item): item for item in todo}
        for done, future in enumerate(as_completed(futures), start=1):
            try:
                record = future.result()
            except Exception as error:  # an API failure must not lose the other results
                failures += 1
                print(f"{label} [{done}/{len(todo)}] FAILED {futures[future]}: {type(error).__name__}: {error}")
                continue
            out.write(json.dumps(record, ensure_ascii=False) + "\n")
            out.flush()
            print(f"{label} [{done}/{len(todo)}] {record['question_id']} {record['system']}")
    if failures:
        print(f"{label}: {failures} failed; run the command again to retry them.")


def _key(record: dict) -> tuple[str, str]:
    return record["question_id"], record["system"]


# --------------------------------------------------------------------------- stage 1: generate


def generate(questions: list[Question], out_dir: Path, agent: Agent | None = None, workers: int = 4) -> None:
    """Run every planned (question, system) pair not yet in runs.jsonl. The tools are shared
    with the agent, so they have exactly the same configuration."""
    out_path = out_dir / RUNS_FILE
    done = {_key(r) for r in _read_jsonl(out_path)}
    todo = [(q, s) for q, s in planned_runs(questions) if (q.id, s) not in done]
    if not todo:
        print("generate: nothing to do")
        return
    agent = agent or Agent()
    runners = {
        TEXT2SPARQL: lambda text: agent.text2sparql.answer(text),
        GRAPH2VECTOR: lambda text: agent.graph2vector.answer(text),
        AGENT: lambda text: agent.answer(text),
    }
    agent.text2sparql, agent.graph2vector  # built here: the agent builds them lazily, which threads could race

    def work(item: tuple[Question, str]) -> dict:
        question, system = item
        start = time.perf_counter()
        result = runners[system](question.question)
        return {"question_id": question.id, "set": question.intended_tool, "system": system,
                "question": question.question, "seconds": round(time.perf_counter() - start, 2),
                "result": result.to_dict()}

    _run_resumable(todo, work, out_path, workers, "generate")


# --------------------------------------------------------------------------- stage 2: score


def score(out_dir: Path, judge: Judge | None = None, workers: int = 4, question_ids: set[str] | None = None) -> None:
    """Score every run in runs.jsonl not yet in scores.jsonl."""
    runs = _read_jsonl(out_dir / RUNS_FILE)
    if question_ids is not None:
        runs = [r for r in runs if r["question_id"] in question_ids]
    out_path = out_dir / SCORES_FILE
    done = {_key(r) for r in _read_jsonl(out_path)}
    todo = [r for r in runs if _key(r) not in done]
    if not todo:
        print("score: nothing to do")
        return
    judge = judge or Judge()
    _run_resumable(todo, judge.score_run, out_path, workers, "score")


# --------------------------------------------------------------------------- stage 3: summarise


def score_table(runs: list[dict], scores: list[dict]) -> pd.DataFrame:
    """One row per scored run: identifiers, the three scores and what explains them."""
    by_key = {_key(s): s for s in scores}
    rows = []
    for run in runs:
        s = by_key.get(_key(run))
        if s is None:
            continue
        result = run["result"]
        row = {"question_id": run["question_id"], "set": run["set"], "system": run["system"],
               "question": run["question"], "seconds": run["seconds"]}
        for metric in METRICS:
            row[metric] = s[metric].get("score")
            row[f"{metric}_error"] = s[metric].get("error")
        row["n_claims"] = len(s["faithfulness"].get("claims", []))
        row["noncommittal"] = s["answer_relevance"].get("noncommittal")
        row["n_units"] = s["context_relevance"].get("n_units")
        if run["system"] == AGENT:
            row["routed_to"] = result["route"]["tool"]
            row["tools_used"] = "+".join(result["tools_used"])
            row["fallback"] = result.get("fallback")
        rows.append(row)
    return pd.DataFrame(rows)


def metric_summary(table: pd.DataFrame) -> pd.DataFrame:
    """Mean of each metric per system and question set, with how many runs had a defined
    score (D8.7: undefined scores are left out of the mean and counted)."""
    out = []
    for (system, qset), group in table.groupby(["system", "set"], sort=False):
        row = {"system": system, "set": qset, "runs": len(group)}
        for metric in METRICS:
            values = group[metric].dropna()
            row[metric] = round(values.mean(), 3) if len(values) else None
            row[f"{metric}_n"] = len(values)
        row["noncommittal"] = int((group["noncommittal"] == True).sum())  # noqa: E712 (None = not scored)
        out.append(row)
    order = {s: i for i, s in enumerate(SYSTEMS)} | {f"set:{s}": i for i, s in enumerate(QUESTION_SETS)}
    out.sort(key=lambda r: (order[r["system"]], order[f"set:{r['set']}"]))
    return pd.DataFrame(out)


def routing_table(questions: list[Question], runs: list[dict]) -> pd.DataFrame:
    """The agent's choice per question against the intended tool. A router reply that could not
    be used (``route.tool`` None, D7.6) counts as wrong."""
    agent_runs = {r["question_id"]: r["result"] for r in runs if r["system"] == AGENT}
    rows = []
    for q in questions:
        result = agent_runs.get(q.id)
        if result is None:
            continue
        chosen = result["route"]["tool"]
        rows.append({"question_id": q.id, "question": q.question, "intended_tool": q.intended_tool,
                     "routed_to": chosen or "none", "correct": chosen == q.intended_tool,
                     "router_reason": result["route"]["reason"], "router_error": result["route"]["error"],
                     "tools_used": "+".join(result["tools_used"]), "fallback": result.get("fallback")})
    return pd.DataFrame(rows)


def routing_summary(routing: pd.DataFrame) -> dict:
    if routing.empty:
        return {}
    per_set = {t: {"questions": int(len(g)), "correct": int(g["correct"].sum()), "accuracy": round(g["correct"].mean(), 3)}
               for t, g in routing.groupby("intended_tool", sort=False)}
    confusion = pd.crosstab(routing["intended_tool"], routing["routed_to"])
    return {
        "questions": int(len(routing)),
        "correct": int(routing["correct"].sum()),
        "accuracy": round(routing["correct"].mean(), 3),
        "per_intended_tool": per_set,
        "confusion": {i: {c: int(confusion.loc[i, c]) for c in confusion.columns} for i in confusion.index},
        "fallbacks": int(routing["fallback"].notna().sum()),
    }


def _markdown_table(frame: pd.DataFrame) -> str:
    cols = list(frame.columns)
    lines = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    lines += ["| " + " | ".join("" if pd.isna(v) else str(v) for v in row) + " |" for row in frame.itertuples(index=False)]
    return "\n".join(lines)


def summarise(questions: list[Question], out_dir: Path) -> dict:
    runs, scores = _read_jsonl(out_dir / RUNS_FILE), _read_jsonl(out_dir / SCORES_FILE)
    table = score_table(runs, scores)
    routing = routing_table(questions, runs)
    if table.empty and routing.empty:
        print("summarise: no runs yet")
        return {}
    metrics = metric_summary(table) if not table.empty else pd.DataFrame()
    routing_stats = routing_summary(routing)
    judge_models = sorted({s.get("judge_model", "") for s in scores})
    summary = {"judge_models": judge_models, "metrics": metrics.to_dict(orient="records"), "routing": routing_stats}

    table.to_csv(out_dir / "scores.csv", index=False)
    routing.to_csv(out_dir / "routing.csv", index=False)
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")

    md = ["# Task 3 evaluation summary", "", f"Judge model: {', '.join(judge_models) or '(not scored yet)'}", ""]
    if not metrics.empty:
        shown = metrics[["system", "set", "runs", *METRICS, *(f"{m}_n" for m in METRICS), "noncommittal"]]
        md += ["## Mean scores per system and question set", "",
               "`<metric>_n`: runs with a defined score (D8.7). `noncommittal`: answers scored 0 for answer relevance.", "",
               _markdown_table(shown), ""]
    if routing_stats:
        md += ["## Agent tool-selection accuracy", "",
               f"Overall: {routing_stats['correct']}/{routing_stats['questions']} = {routing_stats['accuracy']}", ""]
        md += [f"- {t}: {v['correct']}/{v['questions']} = {v['accuracy']}" for t, v in routing_stats["per_intended_tool"].items()]
        confusion = pd.crosstab(routing["intended_tool"], routing["routed_to"]).reset_index()
        md += ["", "Confusion (rows: intended tool, columns: router's choice):", "", _markdown_table(confusion), "",
               f"Fallbacks to Graph2Vector after an empty SPARQL result: {routing_stats['fallbacks']}", ""]
    (out_dir / "summary.md").write_text("\n".join(md), encoding="utf-8")
    print("\n".join(md))
    return summary


# --------------------------------------------------------------------------- entry point


def main() -> None:
    parser = argparse.ArgumentParser(description="Task 3: evaluate Text2SPARQL, Graph2Vector and the agent.")
    parser.add_argument("--stage", choices=("generate", "score", "summarise", "all"), default="all")
    parser.add_argument("--questions", help="comma-separated question ids to run (default: all), e.g. S01,V01")
    parser.add_argument("--workers", type=int, default=4, help="parallel API workers (default 4)")
    parser.add_argument("--out", type=Path, default=config.EVALUATION_DIR, help="output folder")
    args = parser.parse_args()

    questions = load_questions()
    ids = None
    if args.questions:
        ids = {i.strip() for i in args.questions.split(",") if i.strip()}
        unknown = ids - {q.id for q in questions}
        if unknown:
            parser.error(f"unknown question ids: {', '.join(sorted(unknown))}")
        questions = [q for q in questions if q.id in ids]

    if args.stage in ("generate", "all"):
        generate(questions, args.out, workers=args.workers)
    if args.stage in ("score", "all"):
        score(args.out, workers=args.workers, question_ids=ids)
    if args.stage in ("summarise", "all"):
        summarise(load_questions(), args.out)  # always the whole file: earlier runs count too


if __name__ == "__main__":
    main()
