"""Builds the schema description given to the Text2SPARQL LLM (decision D5.2).

The description is generated from the schema file, not written by hand, so it can't drift
from the ontology. It covers only the populated part of the schema: the classes and
properties that have instances or links in the graph. ``Person``, ``JobPosition`` and
``DegreeAward`` and their properties have none, and describing them would invite queries
that can only return nothing.

``rdfs:label`` and ``rdfs:comment`` are standard RDF terms that the schema file doesn't
describe, so their one-line descriptions are fixed here.
"""

from __future__ import annotations

from pathlib import Path

from rdflib import OWL, RDF, RDFS, Graph, URIRef

from qa_agent_development_and_evaluation import config
from qa_agent_development_and_evaluation.config import KG

PREFIXES = {
    "kg": str(KG),
    "rdf": str(RDF),
    "rdfs": str(RDFS),
}

# The populated part of the schema, in the order it is described.
INCLUDED_CLASSES = [KG.Occupation, KG.Skill]
INCLUDED_OBJECT_PROPERTIES = [KG.requiresSkill, KG.requiresEssentialSkill, KG.requiresOptionalSkill]
INCLUDED_ANNOTATION_PROPERTIES = [KG.preferredLabel]

STANDARD_TERMS = {
    "rdfs:label": "Every name of an entity (its preferred name and all alternative names, "
    "synonyms and spelling variants), as language-tagged strings (@en). An entity usually "
    "has several.",
    "rdfs:comment": "A textual description of an entity (@en). An entity may have more than one.",
}


def _qname(term: URIRef) -> str:
    for prefix, namespace in PREFIXES.items():
        if str(term).startswith(namespace):
            return f"{prefix}:{str(term)[len(namespace):]}"
    return f"<{term}>"


def _one(graph: Graph, subject: URIRef, predicate: URIRef) -> str:
    values = list(graph.objects(subject, predicate))
    if len(values) != 1:
        raise ValueError(f"{subject} should have exactly one {predicate}, has {len(values)}")
    return str(values[0])


def describe_schema(schema_path: Path = config.SCHEMA_PATH) -> str:
    """Return the compact, prompt-ready description of the populated part of the schema."""
    graph = Graph().parse(schema_path, format="xml")
    lines = ["Prefixes:"]
    lines += [f"PREFIX {prefix}: <{namespace}>" for prefix, namespace in PREFIXES.items()]

    lines += ["", "Classes:"]
    for cls in INCLUDED_CLASSES:
        if (cls, RDF.type, OWL.Class) not in graph:
            raise ValueError(f"{cls} is not a class in the schema")
        lines.append(f"- {_qname(cls)} ({_one(graph, cls, RDFS.label)}): {_one(graph, cls, RDFS.comment)}")

    lines += ["", "Relations between entities (object properties):"]
    for prop in INCLUDED_OBJECT_PROPERTIES:
        if (prop, RDF.type, OWL.ObjectProperty) not in graph:
            raise ValueError(f"{prop} is not an object property in the schema")
        domain = _qname(URIRef(_one(graph, prop, RDFS.domain)))
        range_ = _qname(URIRef(_one(graph, prop, RDFS.range)))
        parents = [_qname(p) for p in graph.objects(prop, RDFS.subPropertyOf)]
        parent_text = f", sub-property of {', '.join(parents)}" if parents else ""
        lines.append(
            f"- {_qname(prop)} ({domain} -> {range_}{parent_text}): {_one(graph, prop, RDFS.comment)}"
        )

    lines += ["", "Names and descriptions (literal values):"]
    for prop in INCLUDED_ANNOTATION_PROPERTIES:
        if (prop, RDF.type, OWL.AnnotationProperty) not in graph:
            raise ValueError(f"{prop} is not an annotation property in the schema")
        parents = [_qname(p) for p in graph.objects(prop, RDFS.subPropertyOf)]
        parent_text = f", sub-property of {', '.join(parents)}" if parents else ""
        lines.append(f"- {_qname(prop)} (string@en{parent_text}): {_one(graph, prop, RDFS.comment)}")
    lines += [f"- {term}: {text}" for term, text in STANDARD_TERMS.items()]
    return "\n".join(lines)


if __name__ == "__main__":
    print(describe_schema())
