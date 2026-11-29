"""
Adapters from the NZ law service's tools to this turn's read history and charges.

The corpus lives in the service (shared-tools research/0008); each adapter sends its
arguments by the contract's names, records the units the service showed as read, so
the checker can tell a pinpoint read in context from one seen in a snippet, and bills
the service's charge (semantic search's embedding and rerank) with this message.
"""

from chat_kit import legal
from chat_kit.tools.context import ToolContext


def _run(name: str, context: ToolContext, **arguments) -> str:
    """Call the service with the arguments the model gave (None means not given)."""
    given = {k: v for k, v in arguments.items() if v is not None}
    result = legal.service().tool(name, given)
    context.read_ids.update(result.unit_ids)
    if result.cost:
        context.charges.append(result.cost)
    return result.text


# The parameters are spelled out, not passed through, because the kit checks a call
# against its adapter's signature before running it (tools.run_tool): a misnamed
# argument is the model's to fix, not a failed request to the service.


def nz_keyword_search(
    query: str,
    context: ToolContext,
    within: int | None = None,
    limit: int | None = None,
    kind: str | None = None,
    courts: list[str] | None = None,
    since: int | None = None,
    until: int | None = None,
) -> str:
    """Exact-word search."""
    return _run(
        "nz_keyword_search",
        context,
        query=query,
        within=within,
        limit=limit,
        kind=kind,
        courts=courts,
        since=since,
        until=until,
    )


def nz_semantic_search(
    query: str,
    context: ToolContext,
    limit: int | None = None,
    kind: str | None = None,
    courts: list[str] | None = None,
    since: int | None = None,
    until: int | None = None,
) -> str:
    """Meaning-based search, reranked; billed with this message."""
    return _run(
        "nz_semantic_search",
        context,
        query=query,
        limit=limit,
        kind=kind,
        courts=courts,
        since=since,
        until=until,
    )


def nz_read(
    citation: str,
    context: ToolContext,
    paragraphs: list[int] | None = None,
    cursor: int | None = None,
) -> str:
    """A judgment's paragraphs or a provision, recorded as read."""
    return _run("nz_read", context, citation=citation, paragraphs=paragraphs, cursor=cursor)


def nz_cases_citing(
    case: str,
    context: ToolContext,
    courts: list[str] | None = None,
    since: int | None = None,
    page: int | None = None,
) -> str:
    """Later held judgments discussing this case."""
    return _run("nz_cases_citing", context, case=case, courts=courts, since=since, page=page)


def nz_cases_citing_provision(
    provision: str,
    context: ToolContext,
    courts: list[str] | None = None,
    since: int | None = None,
    page: int | None = None,
) -> str:
    """Held judgments citing this section or rule."""
    return _run(
        "nz_cases_citing_provision",
        context,
        provision=provision,
        courts=courts,
        since=since,
        page=page,
    )


def nz_case_links(case: str, relation: str, context: ToolContext) -> str:
    """Authorities and recorded treatment; not a complete citator."""
    return _run("nz_case_links", context, case=case, relation=relation)
