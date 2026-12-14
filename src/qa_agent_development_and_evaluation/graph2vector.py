"""Task 2, Graph2Vector tool: question -> similarity search over entities -> grounded answer.

Design (decisions D6):
- **Index (D6.1-D6.3).** Every skill and occupation is one document: its preferred name,
  alternative names and descriptions. The documents are embedded once with an OpenAI model
  and cached in ``outputs/vector-index/`` as a normalised NumPy matrix. The cache is rebuilt
  when the documents or the model change.
- **Search (D6.4, D6.5).** An LLM call turns the question into a short search text and an
  entity type (occupation, skill or both). The search text is embedded, and the ``k`` most
  similar entities of that type are found by cosine similarity.
- **Context (D6.1, D6.6).** Each hit is returned with its 1-hop subgraph as text: for an
  occupation all its essential and optional skills, for a skill the occupations requiring it
  (up to ``max_linked`` per list, with the total).
- **Answer (D6.7).** A second LLM call answers only from that context, as in Text2SPARQL.

Build the index with ``uv run build-vector-index`` (or let the first question build it);
ask with ``uv run graph2vector "Which jobs involve working with animals?"``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np
from pyoxigraph import Store

from qa_agent_development_and_evaluation import config, graph_store
from qa_agent_development_and_evaluation.llm import ChatModel, Embedder, OpenAIChat, OpenAIEmbedder

_PREFIXES = f"""PREFIX kg: <{config.KG}>
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
"""
ENTITY_TYPES = {"occupation": "kg:Occupation", "skill": "kg:Skill"}

# --------------------------------------------------------------------------- documents


@dataclass
class Document:
    """One embedded entity. ``text`` is what gets embedded."""

    iri: str
    entity_type: str  # "occupation" or "skill"
    name: str  # kg:preferredLabel
    alt_names: list[str]  # the other rdfs:label values, sorted
    descriptions: list[str]  # rdfs:comment values, sorted

    @property
    def text(self) -> str:
        lines = [f"{self.entity_type.capitalize()}: {self.name}"]
        if self.alt_names:
            lines.append("Also known as: " + "; ".join(self.alt_names))
        if self.descriptions:
            lines.append("Description: " + " ".join(self.descriptions))
        return "\n".join(lines)


def build_documents(store: Store) -> list[Document]:
    """One document per skill and occupation, sorted by IRI so the order is reproducible."""
    docs: dict[str, Document] = {}
    for entity_type, cls in ENTITY_TYPES.items():
        query = f"SELECT ?e ?name WHERE {{ ?e a {cls} ; kg:preferredLabel ?name . }}"
        for row in graph_store.run_query(store, _PREFIXES + query).rows:
            docs[row["e"]] = Document(row["e"], entity_type, row["name"], [], [])
    for prop, attribute in (("rdfs:label", "alt_names"), ("rdfs:comment", "descriptions")):
        query = f"SELECT ?e ?value WHERE {{ ?e {prop} ?value . }}"
        for row in graph_store.run_query(store, _PREFIXES + query).rows:
            doc = docs.get(row["e"])
            if doc is not None and not (attribute == "alt_names" and row["value"] == doc.name):
                getattr(doc, attribute).append(row["value"])
    for doc in docs.values():
        doc.alt_names.sort(key=str.lower)
        doc.descriptions.sort()
    return [docs[iri] for iri in sorted(docs)]


# --------------------------------------------------------------------------- index


@dataclass
class VectorIndex:
    documents: list[Document]
    vectors: np.ndarray  # (n, dim), each row with unit length
    model: str

    def search(self, query_vector: np.ndarray, k: int, entity_type: str | None = None) -> list[tuple[int, float]]:
        """Top-k (document position, cosine similarity), optionally of one entity type only."""
        scores = self.vectors @ (query_vector / np.linalg.norm(query_vector))
        if entity_type is not None:
            mask = np.array([d.entity_type == entity_type for d in self.documents])
            scores = np.where(mask, scores, -np.inf)
        top = np.argsort(-scores, kind="stable")[:k]
        return [(int(i), float(scores[i])) for i in top if np.isfinite(scores[i])]


def _fingerprint(documents: list[Document], model: str) -> str:
    digest = hashlib.sha256(model.encode())
    for doc in documents:
        digest.update(f"\x00{doc.iri}\x00{doc.entity_type}\x00{doc.text}".encode())
    return digest.hexdigest()


def _normalise(vectors: np.ndarray) -> np.ndarray:
    return (vectors / np.linalg.norm(vectors, axis=1, keepdims=True)).astype(np.float32)


def load_or_build_index(
    store: Store,
    embedder: Embedder,
    index_dir: Path = config.VECTOR_INDEX_DIR,
    rebuild: bool = False,
) -> VectorIndex:
    """Load the cached index if it matches the current documents and model; else embed and save."""
    documents = build_documents(store)
    fingerprint = _fingerprint(documents, embedder.model)
    meta_path, vectors_path = index_dir / "meta.json", index_dir / "embeddings.npy"
    if not rebuild and meta_path.is_file() and vectors_path.is_file():
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if meta.get("fingerprint") == fingerprint:
            return VectorIndex(documents, np.load(vectors_path), embedder.model)

    vectors = _normalise(embedder.embed([doc.text for doc in documents]))
    index_dir.mkdir(parents=True, exist_ok=True)
    np.save(vectors_path, vectors)
    meta = {
        "fingerprint": fingerprint,
        "model": embedder.model,
        "documents": len(documents),
        "dimensions": int(vectors.shape[1]),
        "occupations": sum(d.entity_type == "occupation" for d in documents),
        "skills": sum(d.entity_type == "skill" for d in documents),
    }
    meta_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    (index_dir / "documents.jsonl").write_text(
        "".join(json.dumps({"iri": d.iri, "type": d.entity_type, "text": d.text}, ensure_ascii=False) + "\n"
                for d in documents),
        encoding="utf-8",
    )
    return VectorIndex(documents, vectors, embedder.model)


# --------------------------------------------------------------------------- subgraph context


def _linked_names(store: Store, query: str) -> list[str]:
    # The query is DISTINCT over (entity, name), so each linked entity appears once. Names are
    # deliberately not deduplicated: distinct entities can share a preferred label, and merging
    # them would undercount the list.
    return sorted((row["name"] for row in graph_store.run_query(store, _PREFIXES + query).rows), key=str.lower)


def _list_line(title: str, names: list[str], cap: int | None) -> str:
    if not names:
        return f"{title}: none"
    if cap is not None and len(names) > cap:
        return f"{title} ({len(names)} in total; only the first {cap} alphabetically are shown): " + "; ".join(names[:cap])
    return f"{title} ({len(names)}): " + "; ".join(names)


def verbalize(store: Store, doc: Document, max_linked: int) -> str:
    """The entity's document plus its 1-hop links, as text for the answering LLM."""
    lines = [doc.text]
    iri = f"<{doc.iri}>"
    if doc.entity_type == "occupation":
        for relation, title in (("requiresEssentialSkill", "Essential skills"), ("requiresOptionalSkill", "Optional skills")):
            names = _linked_names(store, f"SELECT DISTINCT ?s ?name WHERE {{ {iri} kg:{relation} ?s . ?s kg:preferredLabel ?name }}")
            lines.append(_list_line(title, names, cap=None))  # occupations: full lists (D6.6)
    else:
        for relation, title in (("requiresEssentialSkill", "Essential for occupations"), ("requiresOptionalSkill", "Optional for occupations")):
            names = _linked_names(store, f"SELECT DISTINCT ?o ?name WHERE {{ ?o kg:{relation} {iri} . ?o kg:preferredLabel ?name }}")
            lines.append(_list_line(title, names, cap=max_linked))
    return "\n".join(lines)


# --------------------------------------------------------------------------- prompts

PLAN_SYSTEM_PROMPT = """\
You prepare a similarity search over a knowledge graph of occupations and skills.
Each occupation and each skill is indexed by its name, alternative names and a short description. Each occupation found is shown with its essential and optional skills; each skill found is shown with the occupations that require it.

Given a question, return a JSON object with two keys:
- "entity_type": "occupation" if the entities to find are occupations (jobs, professions), "skill" if they are skills or areas of knowledge, or "both" if the question needs both kinds or is unclear.
- "search_text": a short phrase describing the entities to find, written like a name or description of them. Leave out question words and phrases such as "which jobs" or "what should I learn".

Examples:
Question: Which jobs involve looking after animals?
{"entity_type": "occupation", "search_text": "caring for and handling animals"}
Question: What skills help with resolving conflicts between people?
{"entity_type": "skill", "search_text": "resolving conflicts and mediating disputes"}
Question: I like being outdoors and working with plants. What could I do?
{"entity_type": "both", "search_text": "outdoor work with plants, gardening and landscaping"}

Return only the JSON object."""

ANSWER_SYSTEM_PROMPT = """\
You answer questions about occupations and skills using only entries retrieved from a knowledge graph by a similarity search.
Rules:
- Use only facts present in the entries. Do not add knowledge of your own.
- The entries were found by similarity, so some may be irrelevant to the question: ignore those.
- If no entry helps to answer the question, say that the knowledge graph entries retrieved contain no information that answers it.
- Refer to occupations and skills by the names used in the entries.
- If an entry says that a list shows only some items, say that the list is partial and give the total.
- Be concise."""


def answer_user_prompt(question: str, context: str) -> str:
    return f"Question: {question}\n\nRetrieved entries:\n{context}"


_JSON_OBJECT = re.compile(r"\{.*\}", re.DOTALL)


@dataclass
class SearchPlan:
    search_text: str
    entity_type: str  # "occupation", "skill" or "both"
    error: str | None = None  # set when the LLM's reply was unusable and the fallback was used


def parse_plan(reply: str, question: str) -> SearchPlan:
    """Read the planner's JSON. On any problem fall back to the raw question and both types."""
    match = _JSON_OBJECT.search(reply)
    try:
        data = json.loads(match.group(0) if match else reply)
        entity_type = str(data["entity_type"]).strip().lower()
        search_text = str(data["search_text"]).strip()
        if entity_type not in (*ENTITY_TYPES, "both") or not search_text:
            raise ValueError(f"invalid plan {data}")
    except (ValueError, KeyError, TypeError) as error:
        return SearchPlan(search_text=question, entity_type="both", error=f"{type(error).__name__}: {error}")
    return SearchPlan(search_text=search_text, entity_type=entity_type)


# --------------------------------------------------------------------------- the tool


@dataclass
class Hit:
    iri: str
    entity_type: str
    name: str
    score: float  # cosine similarity to the search text


@dataclass
class Graph2VectorResult:
    question: str
    answer: str
    search_text: str
    entity_type: str
    hits: list[Hit]
    context: str  # the entries exactly as given to the answer LLM; the context for Task 3
    plan_error: str | None = None
    model: str = ""
    embedding_model: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


class Graph2Vector:
    def __init__(
        self,
        llm: ChatModel | None = None,
        embedder: Embedder | None = None,
        store: Store | None = None,
        index: VectorIndex | None = None,
        k: int = 5,
        max_linked: int = 30,
    ) -> None:
        self.llm = llm or OpenAIChat()
        self.embedder = embedder or OpenAIEmbedder()
        self.store = store if store is not None else graph_store.default_store()
        self.index = index or load_or_build_index(self.store, self.embedder)
        if self.index.model != self.embedder.model:
            raise ValueError(f"Index built with {self.index.model}, but the embedder is {self.embedder.model}")
        self.k = k
        self.max_linked = max_linked

    def plan(self, question: str) -> SearchPlan:
        reply = self.llm.complete(
            [{"role": "system", "content": PLAN_SYSTEM_PROMPT}, {"role": "user", "content": f"Question: {question}"}]
        )
        return parse_plan(reply, question)

    def retrieve(self, search_text: str, entity_type: str) -> list[Hit]:
        query_vector = self.embedder.embed([search_text])[0]
        type_filter = None if entity_type == "both" else entity_type
        hits = []
        for position, score in self.index.search(query_vector, self.k, type_filter):
            doc = self.index.documents[position]
            hits.append(Hit(doc.iri, doc.entity_type, doc.name, round(score, 4)))
        return hits

    def build_context(self, hits: list[Hit]) -> str:
        by_iri = {doc.iri: doc for doc in self.index.documents}
        entries = [
            f"[{number}] (similarity {hit.score:.3f})\n{verbalize(self.store, by_iri[hit.iri], self.max_linked)}"
            for number, hit in enumerate(hits, start=1)
        ]
        return "\n\n".join(entries) if entries else "No entries were retrieved."

    def answer(self, question: str) -> Graph2VectorResult:
        plan = self.plan(question)
        hits = self.retrieve(plan.search_text, plan.entity_type)
        context = self.build_context(hits)
        answer = self.llm.complete(
            [
                {"role": "system", "content": ANSWER_SYSTEM_PROMPT},
                {"role": "user", "content": answer_user_prompt(question, context)},
            ]
        )
        return Graph2VectorResult(
            question=question,
            answer=answer.strip(),
            search_text=plan.search_text,
            entity_type=plan.entity_type,
            hits=hits,
            context=context,
            plan_error=plan.error,
            model=getattr(self.llm, "model", ""),
            embedding_model=self.embedder.model,
        )


# --------------------------------------------------------------------------- entry points


def build_index_main() -> None:
    parser = argparse.ArgumentParser(description="Embed every skill and occupation (Graph2Vector index).")
    parser.add_argument("--rebuild", action="store_true", help="re-embed even if the cache is current")
    args = parser.parse_args()
    embedder = OpenAIEmbedder()
    index = load_or_build_index(graph_store.default_store(), embedder, rebuild=args.rebuild)
    print(f"{len(index.documents):,} documents, {index.vectors.shape[1]} dimensions, model {index.model}")
    print(f"Index in {config.VECTOR_INDEX_DIR}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Answer a question with the Graph2Vector tool (Task 2).")
    parser.add_argument("question")
    parser.add_argument("-k", type=int, default=5, help="number of entities to retrieve")
    parser.add_argument("--json", action="store_true", help="print the full result as JSON")
    args = parser.parse_args()
    result = Graph2Vector(k=args.k).answer(args.question)
    if args.json:
        print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
        return
    print(f"--- search: {result.search_text!r} (type: {result.entity_type})")
    if result.plan_error:
        print(f"    plan fallback: {result.plan_error}")
    for hit in result.hits:
        print(f"    {hit.score:.3f}  {hit.entity_type:<10}  {hit.name}")
    print(f"\n--- answer\n{result.answer}")


if __name__ == "__main__":
    main()
