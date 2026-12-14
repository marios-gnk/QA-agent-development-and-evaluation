"""Task 1: populate the skills-and-occupations schema with ESCO data.

Reads the ESCO English CSV package (skills, occupations, occupation-skill relations),
adds to the schema only what the assignment asks for, validates the result and writes
it to ``outputs/`` as Turtle. The schema file in ``ontologies/`` is never modified.

What is added per ESCO concept (its ESCO IRI is reused as-is):
- ``rdf:type kg:Skill`` or ``rdf:type kg:Occupation``
- ``rdfs:label`` (@en) for the preferred label and every alternative label
- ``kg:preferredLabel`` (@en) for the preferred label as well (decisions D3)
- ``rdfs:comment`` (@en) for the description and the definition, where present
and per occupation-skill relation:
- ``kg:requiresEssentialSkill`` or ``kg:requiresOptionalSkill``, plus their parent
  ``kg:requiresSkill`` written explicitly, since no reasoner runs (decisions D1.3).

Run with ``uv run populate-kg``.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd
from rdflib import RDF, RDFS, BNode, Graph, Literal, URIRef
from rdflib.compare import isomorphic

from qa_agent_development_and_evaluation import config
from qa_agent_development_and_evaluation.config import KG

CONCEPT_COLUMNS = ["conceptUri", "preferredLabel", "altLabels", "description", "definition"]
RELATION_COLUMNS = ["occupationUri", "relationType", "skillUri"]

# ESCO relationType value -> our schema property.
RELATION_PROPERTIES = {
    "essential": KG.requiresEssentialSkill,
    "optional": KG.requiresOptionalSkill,
}
SKILL_PROPERTIES = {KG.requiresSkill, *RELATION_PROPERTIES.values()}
LABEL_PROPERTIES = {RDFS.label, KG.preferredLabel}
ALLOWED_PREDICATES = {RDF.type, RDFS.comment, *LABEL_PROPERTIES, *SKILL_PROPERTIES}


class PopulationError(Exception):
    """Raised when the input data or the populated graph fails a check."""


def _check(condition: bool, message: str) -> None:
    # Explicit checks rather than `assert`, which `python -O` would strip.
    if not condition:
        raise PopulationError(message)


# --------------------------------------------------------------------------- loading


def _read_csv(path: Path, columns: list[str]) -> pd.DataFrame:
    if not path.is_file():
        raise PopulationError(
            f"Missing ESCO file: {path}\n"
            "Download the ESCO English CSV package and unzip it into data/esco/ (see README)."
        )
    # Read everything as text; missing cells become "" rather than NaN.
    frame = pd.read_csv(path, dtype=str, keep_default_na=False)
    missing = [c for c in columns if c not in frame.columns]
    _check(not missing, f"{path.name} lacks expected columns: {missing}")
    frame = frame[columns].apply(lambda col: col.str.strip())
    return frame.drop_duplicates().reset_index(drop=True)


def _split_lines(value: str) -> list[str]:
    """ESCO stores alternative labels newline-separated in one cell."""
    return [line.strip() for line in value.splitlines() if line.strip()]


def load_concepts(path: Path) -> pd.DataFrame:
    """Load ESCO skills or occupations: one row per concept, ``altLabels`` as a list."""
    concepts = _read_csv(path, CONCEPT_COLUMNS)
    _check(not concepts["conceptUri"].eq("").any(), f"{path.name}: rows without conceptUri")
    _check(not concepts["preferredLabel"].eq("").any(), f"{path.name}: rows without preferredLabel")
    duplicated = concepts.loc[concepts["conceptUri"].duplicated(), "conceptUri"]
    _check(duplicated.empty, f"{path.name}: conflicting rows for {list(duplicated[:5])}")
    concepts["altLabels"] = concepts["altLabels"].map(_split_lines)
    return concepts


def load_relations(path: Path) -> pd.DataFrame:
    """Load ESCO occupation-skill relations, with ``relationType`` lower-cased."""
    relations = _read_csv(path, RELATION_COLUMNS)
    relations["relationType"] = relations["relationType"].str.lower()
    unknown = set(relations["relationType"]) - RELATION_PROPERTIES.keys()
    _check(not unknown, f"{path.name}: unknown relationType values {sorted(unknown)}")
    _check(
        not (relations["occupationUri"].eq("") | relations["skillUri"].eq("")).any(),
        f"{path.name}: relations with an empty occupationUri or skillUri",
    )
    return relations.drop_duplicates().reset_index(drop=True)


# --------------------------------------------------------------------------- building


@dataclass
class Population:
    """The populated graph plus what is needed to validate and report on it."""

    graph: Graph
    schema_triples: set
    skill_uris: set[URIRef]
    occupation_uris: set[URIRef]
    kept_relations: pd.DataFrame
    skipped_relations: pd.DataFrame = field(default_factory=pd.DataFrame)
    stats: dict = field(default_factory=dict)


def _add_concepts(graph: Graph, concepts: pd.DataFrame, cls: URIRef) -> set[URIRef]:
    uris = set()
    for row in concepts.itertuples(index=False):
        uri = URIRef(row.conceptUri)
        uris.add(uri)
        graph.add((uri, RDF.type, cls))
        # The preferred label is both kg:preferredLabel and (like every other name) rdfs:label.
        graph.add((uri, KG.preferredLabel, Literal(row.preferredLabel, lang="en")))
        for label in [row.preferredLabel, *row.altLabels]:
            graph.add((uri, RDFS.label, Literal(label, lang="en")))
        # A graph is a set, so a definition identical to the description is stored once.
        for text in (row.description, row.definition):
            if text:
                graph.add((uri, RDFS.comment, Literal(text, lang="en")))
    return uris


def build_graph(
    schema_path: Path,
    skills: pd.DataFrame,
    occupations: pd.DataFrame,
    relations: pd.DataFrame,
) -> Population:
    """Parse the schema and add the ESCO skills, occupations and their links."""
    graph = Graph()
    graph.parse(schema_path, format="xml")
    schema_triples = set(graph)
    graph.bind("kg", KG)
    graph.bind("esco-skill", config.ESCO_SKILL)
    graph.bind("esco-occupation", config.ESCO_OCCUPATION)

    skill_uris = _add_concepts(graph, skills, KG.Skill)
    occupation_uris = _add_concepts(graph, occupations, KG.Occupation)

    known = relations["occupationUri"].isin({str(u) for u in occupation_uris}) & relations[
        "skillUri"
    ].isin({str(u) for u in skill_uris})
    kept, skipped = relations[known], relations[~known]

    for row in kept.itertuples(index=False):
        occupation, skill = URIRef(row.occupationUri), URIRef(row.skillUri)
        graph.add((occupation, RELATION_PROPERTIES[row.relationType], skill))
        graph.add((occupation, KG.requiresSkill, skill))

    return Population(
        graph=graph,
        schema_triples=schema_triples,
        skill_uris=skill_uris,
        occupation_uris=occupation_uris,
        kept_relations=kept.reset_index(drop=True),
        skipped_relations=skipped.reset_index(drop=True),
    )


# --------------------------------------------------------------------------- validation


def validate(population: Population) -> None:
    """Check that exactly the intended triples were added. Raises PopulationError."""
    graph = population.graph
    skills, occupations = population.skill_uris, population.occupation_uris

    _check(population.schema_triples <= set(graph), "Some schema triples are missing")
    _check(not skills & occupations, "Some IRIs are both a skill and an occupation")
    _check(set(graph.subjects(RDF.type, KG.Skill)) == skills, "kg:Skill instances != input skills")
    _check(
        set(graph.subjects(RDF.type, KG.Occupation)) == occupations,
        "kg:Occupation instances != input occupations",
    )

    concepts = skills | occupations
    for s, p, o in set(graph) - population.schema_triples:
        _check(p in ALLOWED_PREDICATES, f"Unexpected predicate {p} on {s}")
        if p == RDF.type:
            _check(o in (KG.Skill, KG.Occupation), f"Unexpected type {o} on {s}")
        elif p in (*LABEL_PROPERTIES, RDFS.comment):
            _check(s in concepts, f"{p} on a non-ESCO subject {s}")
            _check(isinstance(o, Literal) and o.language == "en", f"Non-English {p} on {s}")
        else:
            _check(s in occupations and o in skills, f"{p} link {s} -> {o} is not occupation -> skill")

    # Each essential/optional link has its parent link, and each parent link has a child.
    children = set()
    for prop in RELATION_PROPERTIES.values():
        children |= set(graph.subject_objects(prop))
    parents = set(graph.subject_objects(KG.requiresSkill))
    _check(children == parents, "kg:requiresSkill links do not match essential + optional links")

    # The links are exactly the (kept) input relations.
    for relation_type, prop in RELATION_PROPERTIES.items():
        expected = population.kept_relations.query("relationType == @relation_type")
        expected_pairs = {(URIRef(o), URIRef(s)) for o, s in zip(expected.occupationUri, expected.skillUri)}
        _check(set(graph.subject_objects(prop)) == expected_pairs, f"{relation_type} links != input")

    # Exactly one preferred label per entity, and it is also one of its rdfs:labels.
    for uri in concepts:
        preferred = list(graph.objects(uri, KG.preferredLabel))
        _check(len(preferred) == 1, f"{uri} has {len(preferred)} preferred labels")
        _check((uri, RDFS.label, preferred[0]) in graph, f"{uri}: preferred label is not an rdfs:label")

    # Every label and comment literal is non-empty.
    for p in (*LABEL_PROPERTIES, RDFS.comment):
        _check(all(str(o) for o in graph.objects(None, p)), f"Empty {p} literal")


def graphs_equal(a: Graph, b: Graph) -> bool:
    """Compare two graphs, matching blank nodes (from the schema axioms) up to renaming."""

    def split(g: Graph) -> tuple[set, Graph]:
        ground, with_bnodes = set(), Graph()
        for t in g:
            if any(isinstance(term, BNode) for term in t):
                with_bnodes.add(t)
            else:
                ground.add(t)
        return ground, with_bnodes

    ground_a, bnodes_a = split(a)
    ground_b, bnodes_b = split(b)
    return ground_a == ground_b and isomorphic(bnodes_a, bnodes_b)


# --------------------------------------------------------------------------- reporting


def statistics(population: Population) -> dict:
    """Counts for the report, computed from the final graph."""
    graph = population.graph
    essential = set(graph.subject_objects(KG.requiresEssentialSkill))
    optional = set(graph.subject_objects(KG.requiresOptionalSkill))

    def count(predicate, subjects):
        return sum(1 for s in graph.subjects(predicate, None) if s in subjects)

    skills, occupations = population.skill_uris, population.occupation_uris
    return {
        "skills": len(skills),
        "occupations": len(occupations),
        "skill_labels": count(RDFS.label, skills),
        "occupation_labels": count(RDFS.label, occupations),
        "skill_comments": count(RDFS.comment, skills),
        "occupation_comments": count(RDFS.comment, occupations),
        "essential_links": len(essential),
        "optional_links": len(optional),
        "requires_skill_links": len(set(graph.subject_objects(KG.requiresSkill))),
        "pairs_both_essential_and_optional": len(essential & optional),
        "occupations_without_skills": len(occupations - set(graph.subjects(KG.requiresSkill, None))),
        "skills_not_required_by_any_occupation": len(skills - set(graph.objects(None, KG.requiresSkill))),
        "skipped_relations": len(population.skipped_relations),
        "schema_triples": len(population.schema_triples),
        "total_triples": len(graph),
    }


# --------------------------------------------------------------------------- entry point


def run(
    esco_dir: Path = config.ESCO_DIR,
    schema_path: Path = config.SCHEMA_PATH,
    output_path: Path = config.POPULATED_GRAPH_PATH,
    stats_path: Path = config.POPULATION_STATS_PATH,
) -> Population:
    """Load, build, validate, save and reload-check. Returns the population with its stats."""
    skills = load_concepts(esco_dir / config.ESCO_SKILLS_CSV.name)
    occupations = load_concepts(esco_dir / config.ESCO_OCCUPATIONS_CSV.name)
    relations = load_relations(esco_dir / config.ESCO_RELATIONS_CSV.name)

    population = build_graph(schema_path, skills, occupations, relations)
    validate(population)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    population.graph.serialize(destination=output_path, format="turtle", encoding="utf-8")
    reloaded = Graph().parse(output_path, format="turtle")
    _check(graphs_equal(population.graph, reloaded), f"{output_path} does not reload to the same graph")

    population.stats = statistics(population)
    stats_path.parent.mkdir(parents=True, exist_ok=True)
    stats_path.write_text(json.dumps(population.stats, indent=2) + "\n", encoding="utf-8")
    return population


def main() -> None:
    parser = argparse.ArgumentParser(description="Populate the schema with ESCO data (Task 1).")
    parser.add_argument("--esco-dir", type=Path, default=config.ESCO_DIR)
    parser.add_argument("--output", type=Path, default=config.POPULATED_GRAPH_PATH)
    parser.add_argument("--stats", type=Path, default=config.POPULATION_STATS_PATH)
    args = parser.parse_args()
    try:
        stats = run(esco_dir=args.esco_dir, output_path=args.output, stats_path=args.stats).stats
    except PopulationError as error:
        sys.exit(f"Population failed: {error}")
    for key, value in stats.items():
        print(f"{key:>40}: {value:,}")
    print(f"\nWrote {args.output} and {args.stats}")


if __name__ == "__main__":
    main()
