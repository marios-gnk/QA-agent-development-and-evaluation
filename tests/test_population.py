"""Tests for the Task 1 population pipeline, on tiny ESCO-shaped fixtures."""

import json
import shutil
from pathlib import Path

import pytest
from rdflib import RDF, RDFS, Graph, Literal, URIRef

from qa_agent_development_and_evaluation import config, population
from qa_agent_development_and_evaluation.config import KG

FIXTURES = Path(__file__).parent / "fixtures" / "esco"
S1, S2, S3 = (URIRef(f"http://data.europa.eu/esco/skill/s{i}") for i in (1, 2, 3))
O1, O2 = (URIRef(f"http://data.europa.eu/esco/occupation/o{i}") for i in (1, 2))


@pytest.fixture
def built() -> population.Population:
    return population.build_graph(
        config.SCHEMA_PATH,
        population.load_concepts(FIXTURES / "skills_en.csv"),
        population.load_concepts(FIXTURES / "occupations_en.csv"),
        population.load_relations(FIXTURES / "occupationSkillRelations_en.csv"),
    )


def test_types_and_labels(built):
    g = built.graph
    assert set(g.subjects(RDF.type, KG.Skill)) == {S1, S2, S3}
    assert set(g.subjects(RDF.type, KG.Occupation)) == {O1, O2}
    # Preferred + alternative labels, trimmed; hidden labels are not added.
    assert set(g.objects(S1, RDFS.label)) == {
        Literal(text, lang="en") for text in ("write code", "program software", "develop code")
    }
    assert Literal("hidden one", lang="en") not in set(g.objects(S1, RDFS.label))
    # The preferred label is marked once, and is also an rdfs:label.
    assert set(g.objects(S1, KG.preferredLabel)) == {Literal("write code", lang="en")}


def test_comments(built):
    g = built.graph
    # Identical description and definition are stored once.
    assert set(g.objects(S2, RDFS.comment)) == {Literal("A programming language.", lang="en")}
    # Different description and definition are both kept.
    assert len(set(g.objects(S3, RDFS.comment))) == 2
    # An empty definition adds nothing.
    assert len(set(g.objects(O1, RDFS.comment))) == 1


def test_links_include_parent_property(built):
    g = built.graph
    assert (O1, KG.requiresEssentialSkill, S1) in g
    assert (O1, KG.requiresOptionalSkill, S2) in g
    assert set(g.objects(O1, KG.requiresSkill)) == {S1, S2}
    assert set(g.objects(O2, KG.requiresSkill)) == {S3, S1}


def test_validate_accepts_fixture(built):
    population.validate(built)


@pytest.mark.parametrize(
    "extra",
    [
        (O1, URIRef("http://www.w3.org/2004/02/skos/core#prefLabel"), Literal("x", lang="en")),
        (O1, RDFS.label, Literal("no language tag")),
        (S1, KG.requiresSkill, O1),  # wrong direction
        (O2, KG.requiresEssentialSkill, S2),  # child link without parent link
        (O1, KG.preferredLabel, Literal("coder", lang="en")),  # second preferred label
    ],
)
def test_validate_rejects_tampered_graph(built, extra):
    built.graph.add(extra)
    with pytest.raises(population.PopulationError):
        population.validate(built)


def test_unknown_relation_type_is_rejected(tmp_path):
    bad = tmp_path / "relations.csv"
    bad.write_text("occupationUri,relationType,skillUri\nhttp://o,mandatory,http://s\n")
    with pytest.raises(population.PopulationError, match="mandatory"):
        population.load_relations(bad)


def test_relations_to_unknown_concepts_are_skipped(tmp_path):
    shutil.copytree(FIXTURES, tmp_path / "esco")
    relations = tmp_path / "esco" / "occupationSkillRelations_en.csv"
    with relations.open("a") as f:
        f.write("http://data.europa.eu/esco/occupation/o1,x,essential,x,http://data.europa.eu/esco/skill/missing,x\n")
    stats = population.run(
        esco_dir=tmp_path / "esco",
        output_path=tmp_path / "out.ttl",
        stats_path=tmp_path / "stats.json",
    ).stats
    assert stats["skipped_relations"] == 1


def test_run_writes_reloadable_turtle_and_stats(tmp_path):
    out, stats_path = tmp_path / "out.ttl", tmp_path / "stats.json"
    stats = population.run(esco_dir=FIXTURES, output_path=out, stats_path=stats_path).stats
    assert json.loads(stats_path.read_text()) == stats
    assert stats["skills"] == 3 and stats["occupations"] == 2
    assert stats["essential_links"] == 2 and stats["optional_links"] == 2
    assert stats["requires_skill_links"] == 4
    reloaded = Graph().parse(out, format="turtle")
    assert len(reloaded) == stats["total_triples"]


def test_missing_file_gives_clear_error(tmp_path):
    with pytest.raises(population.PopulationError, match="data/esco"):
        population.run(esco_dir=tmp_path)
