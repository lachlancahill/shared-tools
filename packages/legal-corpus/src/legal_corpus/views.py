"""
What a reader page shows of a case or a provision, as plain data (research/0008 D3).

The legal app renders these for Canada from its own process and for New Zealand from
the NZ law service, which calls the same functions; one function builds each page's
data whichever corpus it comes from. The app adds what is its own (a person's
corrections to a brief) and the profile's link style.
"""

import json

from legal_core.citations import base_section

from legal_corpus import graph
from legal_corpus.reader import (
    _roles,
    case_status,
    definitions_used,
    depends_on,
    statute_around,
)
from legal_corpus.resolve import ProvisionRef
from legal_corpus.snapshot import Corpus, _quote


def case_view(corpus: Corpus, case_id: str) -> dict | None:
    """A case with its paragraphs, brief, status and citation panels; None if not held."""
    case = corpus.case(case_id)
    if case is None:
        return None
    units = []
    if case["tier"] == "A":
        units = (
            corpus.search_table.search()
            .where(f"doc_id = {_quote(case_id)} and kind = 'case'")
            .select(["number", "heading", "segment_kind", "segment_authors", "text", "page"])
            .limit(max(case["unit_count"], 1))
            .to_list()
        )
        units.sort(key=lambda u: u["number"])
    roles = _roles(corpus, case_id)
    for unit in units:
        unit["role"] = next((r for f, last, r in roles if f <= unit["number"] <= last), None)
        # A "majority" that half the bench or fewer signed is shown as the plurality it is.
        unit["segment_kind"] = corpus.reasons_kind(
            case_id, unit["segment_authors"], unit["segment_kind"]
        )
    for segment in case["segments"] or []:
        segment["label"] = corpus.reasons_words(case_id, segment["authors"], segment["kind"])
        segment["kind"] = corpus.reasons_kind(case_id, segment["authors"], segment["kind"])
    brief_row = corpus.sql("select brief, reviewed from briefs where case_id = ?", [case_id])
    cites = corpus.sql_dicts(
        "select c.cited_case, k.name, k.dataset, count(*) n, min(c.citing_unit) first_unit "
        "from cites c join cases k on k.case_id = c.cited_case where c.citing_case = ? "
        "group by 1, 2, 3 order by first_unit",
        [case_id],
    )
    return {
        "case": case,
        "units": units,
        "brief": json.loads(brief_row[0][0]) if brief_row else None,
        "reviewed": bool(brief_row and brief_row[0][1]),
        "status": case_status(corpus, case_id),
        "topics": corpus.syllabus.topics_for_case.get(case_id, []),
        "citing": graph.citing_rows(corpus, case_id),
        "cites": cites,
    }


def provision_view(corpus: Corpus, statute_id: str, written: str) -> dict | None:
    """
    A section as written ("91(2)"), the statute around it, what it relies on and the
    decisions citing it; None if the statute or section is not held.
    """
    statute = corpus.statute(statute_id)
    base = base_section(written)
    unit = corpus.provision(statute_id, base) if statute else None
    if unit is None:
        return None
    return {
        "statute": statute,
        "unit": unit,
        "around": statute_around(corpus, statute_id, base),
        "definitions": definitions_used(corpus, statute_id, base, unit["text"]),
        "depends": depends_on(corpus, statute_id, base, unit["text"]),
        "topics": corpus.syllabus.topics_for_provision.get((statute_id, base), []),
        "citing": graph.citing_provision_rows(corpus, ProvisionRef(statute_id, base, written)),
    }
