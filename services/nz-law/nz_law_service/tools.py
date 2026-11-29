"""
The NZ tools, run on this process's corpus (research/0008 D3).

The six of `nz_law.skill.TOOLS`, which every chat app offers, and `nz_canon`, which
only the tutor does. Each takes its arguments by the names the contracts give them,
so an unknown or missing argument is a TypeError the route answers with 400. Each
returns the text for the model, the units it showed (an app records them as read, so
the checker can tell a pinpoint read in context from one only seen in a snippet), and
its charge.
"""

from legal_corpus import graph, reader, search
from nz_law.client import ToolResult

from nz_law_service import retrieval
from nz_law_service.corpus import corpus


def _filters(kind: str | None, courts: list[str] | None, since: int | None, until: int | None):
    return search.Filters(kind=kind or "all", courts=courts or [], since=since, until=until)


def nz_keyword_search(
    query: str,
    within: int = 0,
    limit: int = 10,
    kind: str | None = None,
    courts: list[str] | None = None,
    since: int | None = None,
    until: int | None = None,
) -> ToolResult:
    filters = _filters(kind, courts, since, until)
    return ToolResult(search.keyword_search(corpus(), query, filters, within, limit), [], 0.0)


def nz_semantic_search(
    query: str,
    limit: int = 10,
    kind: str | None = None,
    courts: list[str] | None = None,
    since: int | None = None,
    until: int | None = None,
) -> ToolResult:
    text, cost = search.semantic_search(
        corpus(),
        query,
        _filters(kind, courts, since, until),
        limit,
        embed_query=retrieval.embed_query,
        rerank=retrieval.rerank,
    )
    return ToolResult(text, [], cost)


def nz_read(
    citation: str, paragraphs: list[int] | None = None, cursor: int | None = None
) -> ToolResult:
    result = reader.read(corpus(), citation, paragraphs, cursor)
    return ToolResult(result.text, list(result.unit_ids), 0.0)


def nz_cases_citing(
    case: str, courts: list[str] | None = None, since: int | None = None, page: int = 1
) -> ToolResult:
    return ToolResult(graph.cases_citing(corpus(), case, courts, since, None, page), [], 0.0)


def nz_cases_citing_provision(
    provision: str, courts: list[str] | None = None, since: int | None = None, page: int = 1
) -> ToolResult:
    text = graph.cases_citing_provision(corpus(), provision, courts, since, page)
    return ToolResult(text, [], 0.0)


def nz_case_links(case: str, relation: str) -> ToolResult:
    return ToolResult(graph.case_links(corpus(), case, relation), [], 0.0)


def nz_canon(subject: str, topic: str | None = None) -> ToolResult:
    """The tutor's NZ comparison canon for an NCA subject (legal research/0024)."""
    return ToolResult(graph.syllabus(corpus(), subject, topic), [], 0.0)


TOOLS = {
    f.__name__: f
    for f in (
        nz_keyword_search,
        nz_semantic_search,
        nz_read,
        nz_cases_citing,
        nz_cases_citing_provision,
        nz_case_links,
        nz_canon,
    )
}
