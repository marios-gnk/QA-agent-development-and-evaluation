"""Loads the populated graph into Oxigraph and runs read-only SPARQL over it (decision D5.1).

rdflib (used by the Task 1 pipeline) takes about 45 s for a case-insensitive label filter
over this graph; Oxigraph takes about 0.04 s, which is what makes generated queries that
match names this way practical.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from pyoxigraph import BlankNode, Literal, NamedNode, QueryBoolean, QuerySolutions, RdfFormat, Store

from qa_agent_development_and_evaluation import config


class QueryError(Exception):
    """Raised when a query is not a SELECT/ASK query or fails to parse or run."""


@dataclass
class QueryResult:
    """A SELECT result (``columns`` + ``rows``) or an ASK result (``boolean``)."""

    columns: list[str]
    rows: list[dict[str, str | None]]  # variable -> value as text; None when unbound
    boolean: bool | None = None

    @property
    def is_empty(self) -> bool:
        return self.boolean is None and not self.rows

    def to_text(self, max_rows: int) -> str:
        """Render as a tab-separated table for a prompt, cut to ``max_rows`` rows."""
        if self.boolean is not None:
            return f"ASK result: {str(self.boolean).lower()}"
        if not self.rows:
            return "The query returned no rows."
        # The count comes first, so a reader neither mistakes a cut table for the whole result
        # nor has to count the rows (an LLM miscounts them).
        total = len(self.rows)
        if total > max_rows:
            lines = [f"{total} rows; only the first {max_rows} are shown."]
        else:
            lines = [f"{total} row{'s' if total != 1 else ''}; all are shown."]
        lines.append("\t".join(self.columns))
        for row in self.rows[:max_rows]:
            lines.append("\t".join("" if row[c] is None else row[c] for c in self.columns))
        return "\n".join(lines)


def load_store(path: Path = config.POPULATED_GRAPH_PATH) -> Store:
    """Load a Turtle file into a new in-memory Oxigraph store."""
    if not path.is_file():
        raise FileNotFoundError(f"{path} not found. Run `uv run populate-kg` first (Task 1).")
    store = Store()
    store.bulk_load(path=str(path), format=RdfFormat.TURTLE)
    return store


@lru_cache(maxsize=1)
def default_store() -> Store:
    """The populated graph from Task 1, loaded once per process."""
    return load_store(config.POPULATED_GRAPH_PATH)


def _term_text(term) -> str | None:
    if term is None:
        return None
    if isinstance(term, NamedNode):
        # Our own terms (e.g. a property bound to a variable) are shortened to kg:name.
        kg = str(config.KG)
        return "kg:" + term.value[len(kg) :] if term.value.startswith(kg) else term.value
    if isinstance(term, Literal):
        return term.value
    if isinstance(term, BlankNode):
        return f"_:{term.value}"
    return str(term)


def run_query(store: Store, query: str) -> QueryResult:
    """Run a SELECT or ASK query. Oxigraph's ``query`` never modifies the store."""
    try:
        result = store.query(query)
    except (SyntaxError, OSError, ValueError) as error:
        raise QueryError(str(error)) from error
    if isinstance(result, QueryBoolean):
        return QueryResult(columns=[], rows=[], boolean=bool(result))
    if not isinstance(result, QuerySolutions):
        raise QueryError("Only SELECT or ASK queries are allowed, not CONSTRUCT or DESCRIBE.")
    columns = [v.value for v in result.variables]
    try:
        rows = [{c: _term_text(solution[c]) for c in columns} for solution in result]
    except (OSError, ValueError) as error:  # evaluation errors surface while iterating
        raise QueryError(str(error)) from error
    return QueryResult(columns=columns, rows=rows)
