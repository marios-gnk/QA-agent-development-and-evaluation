# Decisions log

Running record of the project's design decisions: the options considered, the choice, and why. Newest entries at the bottom.

---

## D1. Schema revision (`ontologies/skills-and-occupations.rdf`), 2026-12-14

The schema from earlier assignments had five gaps. All changes are to the schema only; it still contains no instances. A summary table of every change is at the end of this entry.

### D1.1 Namespace and naming
- **Problem:** the terms lived under Protégé's default `…/2026/10/untitled-ontology-17#`, which says nothing about the content. No class or property had an `rdfs:label`.
- **Options:**
  1. Add `rdfs:label`s only and keep the IRIs. Stays compatible with earlier assignments.
  2. Add labels **and** move to a meaningful namespace.
- **Choice:** option 2. The namespace is now `http://www.semanticweb.org/mario/ontologies/2026/10/skills-and-occupations#` (prefix `kg:`), and the ontology IRI is the same without the `#`. Local names are unchanged. Every class and property has one English `rdfs:label`.
- **Rationale:** the IRIs appear in every generated SPARQL query and in the schema description given to the LLM, so a self-describing namespace helps both people and the LLM. Labels give the LLM and the vectorizer natural-language names for each term. The cost is that the IRIs no longer match earlier assignments; nothing in this project depends on the old ones.

### D1.2 Namespace consistency (`/` vs `#`)
- **Problem:** the default namespace (`xmlns`) and `xml:base` ended in `…17/`, while every term used `…17#`. Nothing broke, because every IRI was written in full, but any relative IRI would have resolved to the wrong namespace.
- **Choice:** the default namespace is now the term namespace (`…#`). `xml:base` is now the ontology IRI. This follows Protégé's usual layout.

### D1.3 Optional skills
- **Problem:** the schema could only express essential skills. Task 1 must also link occupations to optional skills.
- **Options:**
  1. Add a separate `kg:requiresOptionalSkill` only.
  2. Also add a parent property `kg:requiresSkill`, with both skill properties as its `rdfs:subPropertyOf`.
- **Choice:** option 2. All three properties have domain `Occupation` and range `Skill`.
- **Rationale:** questions that don't care about the essential/optional distinction ("which skills does X need?") get one property to use. The hierarchy also documents that the two relations are kinds of one link.
- **Consequence:** no reasoner runs over the graph, so the population pipeline must **write the `kg:requiresSkill` triple explicitly** next to each essential or optional link. Otherwise SPARQL over `kg:requiresSkill` returns nothing.

### D1.4 Descriptions (`rdfs:comment`)
- **Problem:** `Skill`, `Occupation`, `JobPosition`, `heldBy`, `involvesOccupation` and `requiresEssentialSkill` had no description. `Person` ("A person involved in…") and `DegreeAward` ("A degree earned…") defined themselves with their own name.
- **Choice:** every class and property has one English `rdfs:comment`, written to these rules:
  - **Independent of any data source.** ESCO is mentioned nowhere in the schema. ESCO is this project's only data source, but the schema describes the domain, so a better source could later populate it unchanged.
  - **Not copied from ESCO** (some ESCO definitions are circular).
  - **Not circular:** no term is defined with its own name.
  - **Contrastive:** each description says what tells the term apart from its neighbours, for example Occupation (a type of work) vs JobPosition (one concrete employment), and essential (core tasks can't be done without it) vs optional (helps in some jobs, not needed).
- The comments on `awardedTo`, `annualSalary`, `countryCode`, `gpa` and `yearsOfExperience` were already accurate. They were kept and only tagged `@en`.

### D1.5 Additional axioms
- **Options considered:**
  - disjoint classes;
  - functional datatype properties;
  - functional object properties;
  - a format rule for `countryCode`;
  - inverse properties.
- **Choice:** all except inverse properties.
  - `owl:AllDisjointClasses` over `Skill`, `Occupation`, `Person`, `JobPosition` and `DegreeAward`: no entity can belong to two of them.
  - `owl:FunctionalProperty` on `annualSalary`, `countryCode`, `yearsOfExperience`, `gpa`, `heldBy`, `awardedTo` and `involvesOccupation`: at most one value per subject. A job position has one salary, one country, one holder and one occupation; a degree award has one recipient and one GPA; a person has one experience total.
  - The range of `countryCode` is an `xsd:string` restricted with `xsd:pattern "[A-Z]{2}"`.
- **Rationale:** these axioms state the intended meaning precisely, which helps the report and the schema description given to the LLM. A reasoner can also use them to catch bad data. No inverse properties were added: SPARQL can already follow any link in both directions, and a second name for each link would give the Text2SPARQL LLM two equivalent ways to write the same query, plus a second set of triples to keep in sync.

### D1.6 Mapping from ESCO (pipeline concern, recorded here)
Because the schema no longer refers to ESCO, the mapping lives in the Task 1 pipeline:

| ESCO | Our schema |
|---|---|
| `esco:Occupation` / `esco:Skill` instance | same IRI, typed `kg:Occupation` / `kg:Skill` |
| essential-skill relation (`esco:hasEssentialSkill`) | `kg:requiresEssentialSkill` + `kg:requiresSkill` |
| optional-skill relation (`esco:hasOptionalSkill`) | `kg:requiresOptionalSkill` + `kg:requiresSkill` |
| English preferred and alternative labels | `rdfs:label` |
| English preferred label (again) | `kg:preferredLabel` (added in D3) |
| English description and definition | `rdfs:comment` |

The exact ESCO property IRIs will be confirmed against the downloaded data when the pipeline is built.

### Summary of schema changes
| Change | Terms affected |
|---|---|
| Namespace `…/untitled-ontology-17#` → `…/skills-and-occupations#` | all |
| `xmlns`/`xml:base` fixed to the term namespace / ontology IRI | header |
| New object properties | `requiresSkill`, `requiresOptionalSkill` |
| New `rdfs:subPropertyOf kg:requiresSkill` | `requiresEssentialSkill`, `requiresOptionalSkill` |
| `rdfs:label`@en added | every class and property, and the ontology |
| `rdfs:comment`@en added or rewritten | `Skill`, `Occupation`, `JobPosition`, `Person`, `DegreeAward`, `heldBy`, `involvesOccupation`, all three skill properties, the ontology |
| Existing comments tagged `@en` | `awardedTo`, `annualSalary`, `countryCode`, `gpa`, `yearsOfExperience` |
| `owl:AllDisjointClasses` | all 5 classes |
| `owl:FunctionalProperty` | `annualSalary`, `countryCode`, `yearsOfExperience`, `gpa`, `heldBy`, `awardedTo`, `involvesOccupation` |
| `countryCode` range → `xsd:string` with pattern `[A-Z]{2}` | `countryCode` |

---

## D2. Task 1 population pipeline, 2026-12-14

### D2.1 Data source
- **Options:**
  1. The ESCO English CSV package, downloaded once from the ESCO portal.
  2. The ESCO v1.2 SPARQL endpoint on TriplyDB used in the course notebook, queried page by page and cached.
- **Choice:** the CSV package, in `data/esco/`. Only `skills_en.csv`, `occupations_en.csv` and `occupationSkillRelations_en.csv` are read.
- **Rationale:** it works offline, is fast and deterministic, and doesn't depend on a third-party endpoint staying available or accepting about 150k rows of paged queries. The cost is one manual download step, documented in the README.
- **Update (D4):** the three CSVs are now committed, so the manual download step is gone.
- **ESCO version:** v1.2.1 (English CSV package; its files are dated 2025-12-16). Only the three files above are kept in `data/esco/`; the rest of the package was deleted as unused.

### D2.2 Code structure
- **Options:**
  1. The logic in a module, plus a thin notebook.
  2. Everything in one notebook (as in week 3).
- **Choice:** `src/qa_agent_development_and_evaluation/population.py`, run as `uv run populate-kg`. It shares paths and namespaces through `config.py`. `notebooks/01_population.ipynb` calls the same code and presents the results.
- **Rationale:** Tasks 2 and 3 import the same configuration and graph-loading code, the pipeline can be tested (`tests/test_population.py`, on small fixtures), and the whole pipeline runs with one command.

### D2.3 Output format
- **Options:** Turtle, RDF/XML (the schema's format), or both.
- **Choice:** Turtle, `outputs/skills-and-occupations-esco.ttl`. The file contains the schema plus the instances.
- **Rationale:** at about 400k triples, Turtle is far more compact and readable than RDF/XML, and faster to load in Tasks 2 and 3. Protégé can still open it.

### D2.4 Labels (revised by D3)
- **Problem:** the task specifies that preferred and alternative labels both become `rdfs:label`, so the graph can't tell which label is an entity's main name.
- **Options:** follow the specification strictly, or also mark the preferred label with `skos:prefLabel`.
- **Choice:** follow it strictly, using only `rdfs:label`.
- **Consequence for Tasks 2 and 3:** every entity has several names. Text2SPARQL answers must group them (e.g. `SAMPLE`/`GROUP_CONCAT`), and Graph2Vector should use all of them when matching.
- **Outcome:** running the pipeline showed this to be inadequate, so D3 revises it.

### D2.5 Data handling rules
- Only the columns listed in D1.6 are read. Hidden labels, ISCO groups, skill types, reuse levels, hierarchies, statuses and other languages are ignored, so nothing else from ESCO is added.
- Values are trimmed, and `altLabels` is split on newlines.
- A description and a definition with identical text produce one `rdfs:comment`; an RDF graph is a set.
- **The pipeline stops on bad input instead of guessing:**
  - a missing file;
  - a missing column;
  - a concept with no IRI or no preferred label;
  - two different rows with the same IRI;
  - a `relationType` other than `essential` or `optional`.
- A relation whose occupation or skill is not in the CSVs is skipped and counted (`skipped_relations` in the stats), not added, so a link never points to an untyped entity.
- If ESCO lists the same occupation–skill pair as both essential and optional, both links are kept, because both are in the source. They are counted as `pairs_both_essential_and_optional`.
- **Validation runs before saving:**
  - the schema triples are all still present;
  - the instance sets equal the input, and no IRI is both a skill and an occupation (the classes are disjoint);
  - only the allowed predicates were added;
  - every literal is `@en`;
  - every link goes from an occupation to a skill;
  - the essential and optional links together equal the `requiresSkill` links.
- **Reload check:** the saved file is reloaded and compared with the in-memory graph. Blank nodes from the schema's axioms are matched up to renaming.

---

## D3. Preferred label property (revises D2.4), 2026-12-14

- **Evidence:** with only `rdfs:label`, the graph can't say which of an entity's names is its main one, and picking one gives misleading names. ESCO's alternative labels include narrower terms: "computer programming" has 55 alternative labels, including programming languages. In the notebook, choosing each skill's alphabetically first label listed "ALGOL", "Anjuta" and "Bcfg2" as essential skills of a software developer. These are alternative labels of "computer programming", "integrated development environment software" and "tools for software configuration management". The same problem would affect Text2SPARQL answers and Graph2Vector contexts.
- **Options:**
  1. Add a schema property `kg:preferredLabel`, a subproperty of `rdfs:label`.
  2. Reuse `skos:prefLabel`.
  3. Keep the graph strict and fix only the notebook's display.
- **Choice:** option 1. Each skill and occupation also gets `kg:preferredLabel "…"@en` for its preferred label.
- **Rationale:**
  - **Satisfies the task:** every preferred and alternative label is still an `rdfs:label`. The preferred label is additionally marked, so nothing is removed or replaced. Declaring it a subproperty of `rdfs:label` states that a preferred label is a kind of label.
  - **Stays inside our own schema:** `skos:prefLabel` would bring in an external vocabulary, and it is not a subproperty of `rdfs:label`.
  - **Fixes the cause, not just the display:** a notebook-only fix would leave Tasks 2 and 3 without a reliable name for each entity.
- **Modelling detail:** `rdfs:label` is an annotation property in OWL, so `kg:preferredLabel` is declared as an `owl:AnnotationProperty` with `rdfs:subPropertyOf rdfs:label`, which keeps the ontology OWL 2 DL. An annotation property can't be declared functional. "At most one per language" is therefore stated in its description and enforced by the pipeline's validation instead: exactly one preferred label per entity, which is also one of its `rdfs:label`s.
- **Description:** "The single name by which an entity is primarily referred to, chosen among its labels: at most one per language…" It doesn't depend on any data source, in line with D1.4.
- **Cost:** 16,978 extra triples (one per entity).

---

## D4. Committing the ESCO input data (revises D2.1), 2026-12-14

- **Problem:** with `data/` git-ignored, anyone cloning the repository must download the ESCO package by hand before anything runs. The ESCO portal builds the package on request, so there is no stable URL a script could fetch. This hurts reproducibility.
- **Size:** the three files the pipeline reads total 39 MB (largest: `occupationSkillRelations_en.csv`, 28 MB), under GitHub's 50 MB per-file warning; gzipped they would total 7.4 MB.
- **Options:**
  1. Commit the three CSVs unmodified.
  2. Commit gzipped copies and read them with pandas.
  3. Store them with Git LFS.
  4. Keep them ignored, with the manual download (status quo).
- **Choice:** option 1. Only these three files are committed; `.gitignore` keeps everything else under `data/` ignored.
- **Rationale:**
  - **Reproducible out of the box:** clone, `uv sync`, `uv run populate-kg`, with no manual step and no code change.
  - **Verifiable:** the files are byte-identical to the official ESCO v1.2.1 download, so anyone can check them against the source.
  - **Simple:** gzip saves about 32 MB but makes the files harder to inspect and no longer identical to the source; Git LFS needs an extra tool and has tight free quotas.
  - **Allowed:** ESCO may be reused with attribution under Commission Decision 2011/833/EU; the README gives the attribution.
- **Cost:** about 39 MB added to the repository history permanently.


---

## D5. Task 2: Text2SPARQL tool, 2026-12-14

Code: `graph_store.py` (loading and querying), `schema_description.py` (the schema text for the LLM), `llm.py` (OpenAI wrapper), `text2sparql.py` (the tool; `uv run text2sparql "…"`).

### D5.1 SPARQL engine
- **Options:**
  1. rdflib, already used by Task 1.
  2. Oxigraph (`pyoxigraph`), an in-memory store with no server.
  3. An external triplestore (GraphDB, Fuseki) over HTTP.
- **Measured on the populated graph** (437k triples):

  | | Load | Exact preferred-label lookup | Case-insensitive match on any label | Top-5 aggregation |
  |---|---|---|---|---|
  | rdflib | 10.9 s | 0.13 s | 45 s | 2.1 s |
  | Oxigraph | 1.5 s | <0.01 s | 0.04 s | 0.13 s |
- **Choice:** Oxigraph. Task 1 still builds and validates with rdflib; Oxigraph only loads the Turtle file it writes.
- **Rationale:** the name-matching rule (D5.5) needs a case-insensitive filter over all labels. With rdflib each such query takes about 45 s, which makes retries and a 15+ question evaluation impractical. Oxigraph is one pip dependency and needs no server, so the project stays runnable out of the box (unlike option 3).
- **Safety:** Oxigraph's `query` cannot modify the store. The tool also accepts only SELECT and ASK results and rejects CONSTRUCT/DESCRIBE.

### D5.2 Schema description
- **Options:**
  1. A compact description generated from the schema file, limited to the populated part.
  2. The same format, covering the whole schema.
  3. The schema's Turtle, pasted unchanged.
- **Choice:** option 1. `describe_schema()` reads the schema and writes, for each included term, its prefixed name, `rdfs:label`, domain → range, parent property and `rdfs:comment`. Included: `Occupation`, `Skill`, `requiresSkill`, `requiresEssentialSkill`, `requiresOptionalSkill`, `preferredLabel`, plus fixed one-line descriptions of the standard `rdfs:label` and `rdfs:comment`.
- **Rationale:**
  - **No dead ends:** `Person`, `JobPosition`, `DegreeAward` and their properties have no instances, so describing them would only lead to queries that return nothing.
  - **Generated, not hand-written:** the description can't drift from the ontology, and it reuses the D1.4 comments that were written to be contrastive (essential vs optional, occupation vs job position).
  - **Compact:** raw Turtle would add OWL axiom blank nodes (disjointness, datatype restriction) that don't help with writing queries.

### D5.3 Few-shot examples
- **Options:** zero-shot; static few-shot; dynamic few-shot (retrieve similar examples per question).
- **Choice:** six static examples in `text2sparql.FEW_SHOT_EXAMPLES`. Their patterns: one occupation's essential skills; the occupations needing a skill, with essential vs optional; counts per relation type; skills shared by two occupations; top-N aggregation; an occupation's description.
- **Rationale:** the examples teach the conventions the schema can't express on its own: name matching (D5.5), naming results with `kg:preferredLabel`, returning the matched entity's name. Dynamic selection adds an embedding step and blurs into Graph2Vector.
- **Constraints:** every example is checked against the populated graph by the tests. Their entities (web developer, Python, accountant, plumber, heating technician) **must not appear in the Task 3 evaluation questions**, to avoid leaking answers.

### D5.4 LLM access and model
- **Library options:** the OpenAI Python SDK directly; LangChain's SPARQL QA chain; LlamaIndex.
- **Choice:** the OpenAI SDK directly, behind a minimal `ChatModel` interface (`llm.py`).
- **Rationale:** every prompt is in our code and can be quoted in the report. LangChain's chain hides its prompts and targets rdflib. The interface lets the tests use a scripted fake LLM, so they need no key or network.
- **Model options:** gpt-4.1-mini; gpt-5-mini (a reasoning model); gpt-4o-mini.
- **Choice:** `gpt-4.1-mini` at temperature 0, overridable with `OPENAI_MODEL`. It's cheap and good at code, and temperature 0 makes generation as repeatable as the API allows. gpt-5-mini doesn't accept a temperature setting.
- The key is read from `OPENAI_API_KEY`, loaded from a git-ignored `.env` file (`python-dotenv`).

### D5.5 Matching names in questions
- **Options:**
  1. A prompt rule: match any `rdfs:label` case-insensitively and exactly.
  2. A separate entity-linking step that resolves names to IRIs before generation.
  3. An exact match on `kg:preferredLabel`.
- **Choice:** option 1: `?x rdfs:label ?label . FILTER(LCASE(STR(?label)) = "name")`. The rule is in the prompt and in every example.
- **Rationale:** it covers preferred and alternative labels and any capitalisation, which option 3 doesn't, without the extra stage of option 2. Oxigraph makes it fast (D5.1).
- **Known limits:**
  - Typos, plurals and paraphrases don't match. The empty-result retry (D5.6) tells the LLM to try a variant, and Graph2Vector covers fuzzy questions.
  - **One name can match several entities.** "electrician" is a label of 4 occupations, and "plumber" is a label of both "plumber" and "pipe welder". The rule therefore requires returning the matched entity's preferred name, and the answer step is told to keep the entities apart rather than merge them.
- **Update (D5.8):** an entity whose preferred name equals the question's name is now preferred over entities that only share an alternative label.

### D5.6 Failed queries
- **Options:** retry on errors and empty results; retry on errors only; no retry.
- **Choice:** at most 2 retries. On a parse or execution error, or zero rows, the previous reply and the feedback (the error text, or a no-rows message) go back to the LLM in the same conversation. All attempts are recorded.
- **Rationale:** syntax slips and name variants are the most common failures, and both are fixable with feedback. An empty result can still be correct, so the no-rows message lets the LLM confirm its query; if it repeats the query unchanged, the loop stops and the empty result stands.
- **Rule when attempts disagree:** the answer uses the last query that ran.

### D5.7 Tool output
- **Options:** an LLM-written answer from the results; raw results only.
- **Choice:** a second LLM call writes the answer **only from the results**. The tool returns a `Text2SparqlResult` with:
  - the question;
  - the final query and every attempt;
  - the context: the results exactly as shown to the answering LLM (a tab-separated table of at most 50 rows, with the total if rows were cut);
  - the answer;
  - the model.
- **Rationale:** Task 3's reference-free metrics need a question, an answer and the context it was based on. Recording the context exactly as the LLM saw it makes faithfulness measurable. The 50-row cap keeps the prompt small; the answer must say when a list is partial.
- **Update (D5.8):** the cap is now 200 rows, and the context always starts with the row count.

### D5.8 Revision after the first live run: ambiguous names and truncated results
- **Evidence:** "Which essential skills does a data scientist need?" produced a wrong answer, although the query was correct under D5.5:
  - "data scientist" is the preferred name of *data scientist* (63 essential skills) and an alternative name of *bioinformatics scientist* (56), so the query returned 119 rows.
  - The rows were sorted by occupation name, so the 50 shown to the answering LLM were all *bioinformatics scientist*.
  - The answer said the graph had nothing for "data scientist" and gave the wrong total (119 instead of 56).
  
  The answer was faithful to the context it saw, so Task 3's faithfulness metric would not have caught the error.
- **Options:**
  1. Prefer an exact preferred-name match.
  2. Raise the row cap and make the cut explicit.
  3. A separate entity-linking step (rejected in D5.5).
  4. Keep the behaviour and discuss it as a known failure.
- **Choice:** 1 and 2.

**Preferred-name rule (option 1).** Among the entities that have the question's name as any label, keep those whose `kg:preferredLabel` is that name if there are any; otherwise keep all of them. "data scientist" now gives only *data scientist*, and "electrician" only *electrician* (not 4 occupations). "programmer", which is only an alternative name, still finds *software developer*.

**How the rule is written in SPARQL.** The first form tried used a `NOT EXISTS` filter. Oxigraph re-evaluated it for every result row, so every example that matched by name took more than 60 s. The rule is therefore written as:
- a subquery that scores each candidate once (1 = preferred name, 0 = other label) and returns the best score;
- an outer filter that keeps the candidates with that score.

| Form | Time per question (4 test names) |
|---|---|
| `NOT EXISTS` filter | over 60 s |
| `NOT EXISTS` inside a subquery | 3–13 s |
| Score subquery (chosen) | 0.08 s |

The pattern is generated by one helper, `match_by_name()`, so all the examples use exactly the same form. Rule 3 of the prompt describes it, and a test checks on the real graph that "accountant" and "plumber" match only the occupation with that preferred name.

**Context (option 2).**
- The cap is raised from 50 to 200 rows.
- The context now **always** starts with the row count: "63 rows; all are shown." or "119 rows; only the first 50 are shown."
- The answer prompt tells the LLM to use that line for counts, and to call a list partial only when the line says so.
- **Why the count line is always there:** after the first fix, an answer listed all 63 skills but ended with "a partial list showing 70 essential skills". The LLM had invented a cut and miscounted. With the count line, the rerun answered "63 essential skills", which is correct.

**Remaining cost.** Generated queries are longer, so the LLM has more chances to get the pattern wrong. The error and empty-result retries (D5.6) and the Task 3 evaluation will show how often that happens.
