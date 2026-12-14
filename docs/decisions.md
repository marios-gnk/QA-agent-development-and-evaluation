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

