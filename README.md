# QA-agent-development-and-evaluation
Development and evaluation of an agent that retrieves information from a knowledge graph about occupations and skills.

Assignment 4 of *Knowledge Graphs with Large Language Models* (MSc in AI and Data Science, AUEB). Design decisions and their rationale are logged in [`docs/decisions.md`](docs/decisions.md).

## Setup

Requirements: [uv](https://docs.astral.sh/uv/). uv installs Python 3.13 itself if needed.

```bash
uv sync            # creates .venv with all dependencies, including dev tools
```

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

Needs an OpenAI API key and the populated graph from Task 1. Create a `.env` file at the project root (it is git-ignored):

```bash
OPENAI_API_KEY=sk-...
# OPENAI_MODEL=gpt-4.1-mini   # optional; this is the default
```

Then ask a question:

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
- each one is returned with its links: an occupation's essential and optional skills, or the occupations that need a skill (at most 30 per list, with the total);
- a second LLM call answers only from these entries.

In Python: `Graph2Vector().answer(question)`, from `qa_agent_development_and_evaluation.graph2vector`.

## Tests

```bash
uv run pytest
```

The tests run on small ESCO-shaped fixtures in `tests/fixtures/esco/`, so they need no download. The Text2SPARQL and Graph2Vector tests use a scripted fake LLM and a fake embedder, so they need no API key. One test checks that each few-shot example query returns results on the populated graph; it is skipped until `uv run populate-kg` has run.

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
notebooks/    one notebook per task
tests/        pytest suite and fixtures
docs/         decisions log
data/esco/    the three ESCO CSVs the pipeline reads (committed)
outputs/      generated graphs and results (git-ignored)
```
