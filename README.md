# QA-agent-development-and-evaluation
Development and evaluation of an agent that retrieves information from a knowledge graph about occupations and skills.

Assignment 4 of *Knowledge Graphs with Large Language Models* (MSc in AI and Data Science, AUEB). Design decisions and their rationale are logged in [`docs/decisions.md`](docs/decisions.md).

## Quick start

Requires [uv](https://docs.astral.sh/uv/) (it installs Python 3.13 itself if needed) and an OpenAI API key.

```bash
git clone https://github.com/marios-gnk/QA-agent-development-and-evaluation.git
cd QA-agent-development-and-evaluation
uv sync                    # creates .venv with all dependencies, including dev tools
cp .env.example .env       # then edit .env and set OPENAI_API_KEY=sk-...
```

Then run the tasks in order:

```bash
uv run populate-kg         # Task 1: build the populated graph (no API key needed)
uv run build-vector-index  # Task 2: embed every skill and occupation (once; about a minute)
uv run qa-agent "Which essential skills does a data scientist need?"   # Task 2: ask the agent
uv run evaluate            # Task 3: run and score the evaluation (several hundred API calls)
```

## Setup

### OpenAI API key (Tasks 2 and 3)

Tasks 2 and 3 call the OpenAI API; Task 1 needs no key. The key goes in `.env` at the project root. Make it from the template, as in the quick start (`cp .env.example .env`), and set `OPENAI_API_KEY`. `.env` is git-ignored: never commit it. The template also lists the optional model settings (the chat, embedding and judge models), commented out with their defaults.

### ESCO data (included)

The repository includes the three ESCO files the pipeline reads, so no download is needed:
- `data/esco/skills_en.csv`
- `data/esco/occupations_en.csv`
- `data/esco/occupationSkillRelations_en.csv`

They are unmodified files from the **ESCO v1.2.1** English CSV package (the version this project was built and checked with). The rest of the package is not used and not included.

**Source and attribution:** ESCO (European Skills, Competences, Qualifications and Occupations), © European Union, https://esco.ec.europa.eu/. ESCO is reused under the European Commission's reuse policy (Commission Decision 2011/833/EU).

To use another ESCO version, download the English CSV package from the [ESCO download page](https://esco.ec.europa.eu/en/use-esco/download) and replace these three files.

## Task 1: Populating the schema with ESCO

```bash
uv run populate-kg
```

The command does the following:
- reads the schema `ontologies/skills-and-occupations.rdf`, which it never modifies;
- adds every ESCO skill and occupation under its ESCO IRI, typed `kg:Skill` / `kg:Occupation`;
- adds their English preferred and alternative labels (`rdfs:label`), marks the preferred one with `kg:preferredLabel`, and adds their description and definition (`rdfs:comment`);
- links each occupation to its essential and optional skills (`kg:requiresEssentialSkill` / `kg:requiresOptionalSkill`, plus the parent `kg:requiresSkill`);
- validates the result and writes it.

Outputs (git-ignored; each run replaces them):
- `outputs/skills-and-occupations-esco.ttl`: the populated graph (schema plus ESCO instances), in Turtle.
- `outputs/population-stats.json`: counts for the report (entities, labels, comments, links, triples).

[`notebooks/01_population.ipynb`](notebooks/01_population.ipynb) runs the same pipeline. It then shows the statistics, an example occupation, the distribution of skills per occupation, and a sample SPARQL query. Open it with the project's `.venv` kernel (for example in VS Code or Jupyter).

## Task 2: Text2SPARQL tool

Needs the OpenAI key in `.env` (see [Setup](#openai-api-key-tasks-2-and-3)) and the populated graph from Task 1. Ask a question:

```bash
uv run text2sparql "Which essential skills does a data scientist need?"
uv run text2sparql "Which essential skills does a data scientist need?" --json   # full result
```

The tool does the following:
- loads `outputs/skills-and-occupations-esco.ttl` into an in-memory [Oxigraph](https://github.com/oxigraph/oxigraph) store;
- asks the LLM for a SPARQL query, given a description of the populated part of the schema (generated from the schema file; print it with `uv run python -m qa_agent_development_and_evaluation.schema_description`), naming rules and six example queries;
- runs the query and, on an error or an empty result, returns the problem to the LLM for up to two revisions;
- asks the LLM for an answer based only on the results.

It prints every attempted query and the answer. With `--json` it also prints the results given to the LLM (the context Task 3 evaluates) and the model used. In Python: `Text2Sparql().answer(question)`, from `qa_agent_development_and_evaluation.text2sparql`.

## Task 2: Graph2Vector tool

Needs the same `.env` as Text2SPARQL. First embed every skill and occupation (once; takes about a minute and a few cents of OpenAI usage):

```bash
uv run build-vector-index          # writes outputs/vector-index/
```

The index is cached. It is rebuilt only when the graph or the embedding model changes (use `--rebuild` to force it). If it is missing, the first question builds it. Then ask a question:

```bash
uv run graph2vector "Which jobs involve working with animals?"
uv run graph2vector "Which jobs involve working with animals?" --json   # full result
```

The tool does the following:
- an LLM call turns the question into a short search text and an entity type (occupation, skill or both);
- the search text is embedded with `text-embedding-3-small`;
- the 5 most similar entities of that type are found by cosine similarity;
- each one is returned with its links: all of an occupation's essential and optional skills, or the occupations that need a skill (at most 30 per list, with the total);
- a second LLM call answers only from these entries.

In Python: `Graph2Vector().answer(question)`, from `qa_agent_development_and_evaluation.graph2vector`.

## Task 2: The agent

Needs the same `.env` as the tools. The agent picks Text2SPARQL, Graph2Vector or both for each question:

```bash
uv run qa-agent "How many optional skills does a pharmacist have?"          # routed to Text2SPARQL
uv run qa-agent "Which occupations involve repairing old furniture?"       # routed to Graph2Vector
uv run qa-agent "What are the essential skills of a librarian, and which other jobs involve organising information?"   # both
uv run qa-agent "..." --json   # full result, including each tool's result
```

The agent does the following:
- an LLM call (the router) chooses `text2sparql` (named entities, exact facts, counts, comparisons), `graph2vector` (entities described by meaning) or `both`, and gives a reason. For `both` it also splits the question into one sub-question per tool;
- it runs the chosen tool(s). With one tool, that tool's answer is returned as it is. With both, one final LLM call answers the original question from the two tools' results;
- if Text2SPARQL was chosen alone but no query ran or it returned no rows, Graph2Vector also runs (a fallback). An empty result that Text2SPARQL confirmed (its LLM repeated the query) counts as an answer and does not trigger the fallback. The router's own choice is still recorded separately, for the Task 3 tool-selection score;
- if the router's reply can't be read, both tools run, but no choice is recorded (`route.tool` is empty), so the selection score counts it as a miss.

In Python: `Agent().answer(question)`, from `qa_agent_development_and_evaluation.agent`. The result records the route, the tools used, any fallback, each tool's full result, the context and the answer.

[`notebooks/02_tools_and_agent.ipynb`](notebooks/02_tools_and_agent.ipynb) runs both tools and the agent live on a few questions, and shows each step:
- the schema description and query rules given to the LLM;
- the generated queries and retries, including a confirmed empty result;
- the Graph2Vector search plan, hits and context, and the effect of the entity-type filter;
- one question for each of the agent's routes.

It makes about 20 OpenAI calls, a few cents; the saved outputs are from one run.

## Task 3: Evaluation

Needs the same `.env`, the populated graph and the vector index. The questions are in [`evaluation/questions.json`](evaluation/questions.json), without reference answers:
- 16 written for Text2SPARQL (`S01`–`S16`: named entities, exact facts, counts, comparisons);
- 16 written for Graph2Vector (`V01`–`V16`: entities described by meaning or interest);
- 6 mixed ones written for both tools (`B01`–`B06`), so the agent's `both` route is scored too.

```bash
uv run evaluate                                   # all three stages
uv run evaluate --questions S01,V01,B01           # a few questions only
uv run evaluate --stage generate|score|summarise  # one stage
```

Stages:
1. **generate:** each tool runs on both the Text2SPARQL and the Graph2Vector questions (a 2×2 grid), and the agent runs on every question.
2. **score:** each run is scored with three reference-free metrics, following the definitions of the RAGAS paper (Es et al., 2023). The judge is `gpt-4.1`; override it with `OPENAI_JUDGE_MODEL`.
   - **Faithfulness:** the share of the answer's claims supported by the context. For Text2SPARQL the context includes its query.
   - **Answer relevance:** the mean similarity between the question and 3 questions generated back from the answer; 0 for a noncommittal answer.
   - **Context relevance:** the share of context units (result rows, or retrieved entities) relevant to the question.
3. **summarise:** mean scores per system and question set, and the agent's tool-selection accuracy against each question's intended tool.

Each stage skips what is already in its output file, so an interrupted run continues where it stopped; delete `outputs/evaluation/` to start over. A full run makes several hundred OpenAI calls. Outputs (git-ignored), in `outputs/evaluation/`:
- `runs.jsonl`: every run with its full result;
- `scores.jsonl`: the judge's claims, verdicts, generated questions and relevant units;
- `scores.csv`: one row of scores per run;
- `routing.csv`: the agent's choice per question;
- `summary.json`, `summary.md`: the tables for the report.

Metric details and their rationale: decisions D8 in [`docs/decisions.md`](docs/decisions.md).

[`notebooks/03_evaluation.ipynb`](notebooks/03_evaluation.ipynb) presents the results from these files, and makes no OpenAI calls. The files are git-ignored, so in a fresh clone the notebook runs only after `uv run evaluate`; its saved outputs show the results of one full run. It shows the score tables, a chart per metric, the 2×2 grid, tool-selection accuracy with its confusion matrix, and case studies with the judge's verdicts (including an answer that is faithful to a wrong query result). Open it with the project's `.venv` kernel; it uses matplotlib, which is a dev dependency installed by `uv sync`.

## Tests

```bash
uv run pytest
```

The tests run on small ESCO-shaped fixtures in `tests/fixtures/esco/`, so they need no download. The Text2SPARQL, Graph2Vector, agent and evaluation tests use a scripted fake LLM, a fake embedder and (for the agent) fake tools, so they need no API key. One test checks that each few-shot example query returns results on the populated graph; it is skipped until `uv run populate-kg` has run.

## Project layout

```
ontologies/   the schema (no instances)
src/qa_agent_development_and_evaluation/
  config.py       shared paths and namespaces
  population.py   Task 1 pipeline (populate-kg)
  graph_store.py  loads the populated graph into Oxigraph, runs SELECT/ASK queries
  schema_description.py  schema description for the LLM
  llm.py          OpenAI chat and embeddings wrappers
  text2sparql.py  Task 2 Text2SPARQL tool (text2sparql)
  graph2vector.py Task 2 Graph2Vector tool (build-vector-index, graph2vector)
  agent.py        Task 2 agent that picks the tool(s) (qa-agent)
  evaluation.py   Task 3 evaluation: runs, judge metrics, summaries (evaluate)
evaluation/   the Task 3 question sets (questions.json)
notebooks/    one notebook per task
tests/        pytest suite and fixtures
docs/         decisions log
data/esco/    the three ESCO CSVs the pipeline reads (committed)
outputs/      generated graphs and results (git-ignored)
```
