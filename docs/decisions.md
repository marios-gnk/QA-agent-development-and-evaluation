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
