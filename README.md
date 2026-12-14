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

## Tests

```bash
uv run pytest
```

The tests run the pipeline on small ESCO-shaped fixtures in `tests/fixtures/esco/`, so they need no download.

## Project layout

```
ontologies/   the schema (no instances)
src/qa_agent_development_and_evaluation/
  config.py       shared paths and namespaces
  population.py   Task 1 pipeline (populate-kg)
notebooks/    one notebook per task
tests/        pytest suite and fixtures
docs/         decisions log
data/esco/    the three ESCO CSVs the pipeline reads (committed)
outputs/      generated graphs and results (git-ignored)
```
