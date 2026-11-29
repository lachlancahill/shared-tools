"""Adapters from the shared NZ tools to this turn's read history and charges."""

from chat_kit import legal
from chat_kit.tools.context import ToolContext


def nz_keyword_search(
    query: str, context: ToolContext, within: int = 0, limit: int = 10, **filters
) -> str:
    """Exact-word search; importing this adapter does not import LanceDB."""
    from legal_corpus.search import Filters, keyword_search

    return keyword_search(legal.corpus(), query, Filters(**filters), within, limit)


def nz_semantic_search(query: str, context: ToolContext, limit: int = 10, **filters) -> str:
    """Use chat-owned model clients and bill their costs with this message."""
    from legal_corpus.search import Filters, semantic_search

    from chat_kit.llm.retrieval import embed_query, rerank

    text, cost = semantic_search(
        legal.corpus(), query, Filters(**filters), limit, embed_query=embed_query, rerank=rerank
    )
    context.charges.append(cost)
    return text


def nz_read(
    citation: str,
    context: ToolContext,
    paragraphs: list[int] | None = None,
    cursor: int | None = None,
) -> str:
    """Record exactly the units the shared reader returned in context."""
    from legal_corpus.reader import read

    result = read(legal.corpus(), citation, paragraphs, cursor)
    context.read_ids.update(result.unit_ids)
    return result.text


def nz_cases_citing(
    case: str,
    context: ToolContext,
    courts: list[str] | None = None,
    since: int | None = None,
    page: int = 1,
) -> str:
    """Later held judgments discussing this case."""
    from legal_corpus.graph import cases_citing

    return cases_citing(legal.corpus(), case, courts, since, None, page)


def nz_cases_citing_provision(
    provision: str,
    context: ToolContext,
    courts: list[str] | None = None,
    since: int | None = None,
    page: int = 1,
) -> str:
    """Held judgments citing this section or rule."""
    from legal_corpus.graph import cases_citing_provision

    return cases_citing_provision(legal.corpus(), provision, courts, since, page)


def nz_case_links(case: str, relation: str, context: ToolContext) -> str:
    """Authorities and recorded treatment; not a complete citator."""
    from legal_corpus.graph import case_links

    return case_links(legal.corpus(), case, relation)
