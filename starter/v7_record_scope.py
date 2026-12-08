"""Conservative local record selection for explicit full-date queries.

Record selection is not identity resolution, a retrieval expansion, or an ACL
release. Only an already selected complete record may enter the existing
record-scoped answer validation path.
"""
from datetime import date
import re

_FULL_DATE = re.compile(
    r"(?<!\d)(?:(\d{4})\s*년\s*(\d{1,2})\s*월\s*(\d{1,2})\s*일|"
    r"(\d{4})[./-](\d{1,2})[./-](\d{1,2}))(?!\d)"
)


def explicit_dates(text):
    dates, invalid = set(), False
    for m in _FULL_DATE.finditer(text):
        parts = m.groups()[:3] if m.group(1) else m.groups()[3:]
        try:
            dates.add(date(*(int(x) for x in parts)))
        except ValueError:
            invalid = True
    return dates, invalid


def dated_record_scope(payload, subject_names, corpus, allowed, *, record_allowed, project_documents):
    """Return a narrowed packet or None (keep the existing clarification).

    Check every ACL-visible exact-name record, not just the ranked shortlist,
    for competing dates. Do not search outside the current authorized scope.
    A selected record must also pass the existing exact-occurrence/group and
    projected-evidence checks. Restrict this path to a single name condition
    and one full date; leave all other query types to the existing pipeline.
    """
    if (payload.get("identity_state") != "AMBIGUOUS_OR_PENDING_NAME"
            or payload.get("comparison_topics") or payload.get("record_scope")
            or payload.get("query_region_condition_count", 0)):
        return None
    placeholders = payload.get("query_placeholders", [])
    if len(placeholders) != 1 or placeholders[0].get("label") != "person":
        return None
    names = set(subject_names)
    dates, invalid = explicit_dates(payload.get("question", ""))
    if len(names) != 1 or len(dates) != 1 or invalid:
        return None
    name = next(iter(names))
    date_key = next(iter(dates))
    visible = set(corpus.names.get(name, ())) & set(allowed)
    # Missing corpus text is an inconsistent snapshot: fail closed.
    if any(d not in corpus.text for d in visible):
        return None
    matches = {d for d in visible if date_key in explicit_dates(corpus.text[d])[0]}
    if len(matches) != 1:
        return None
    did = next(iter(matches))
    # A record with several distinct dates may need event-level interpretation.
    # Do not turn a mere date mention in that record into a unique selector.
    if explicit_dates(corpus.text[did]) != ({date_key}, False):
        return None
    docs = [d for d in payload.get("documents", []) if d.get("document_id") == did]
    if len(docs) != 1 or docs[0].get("partial_condition"):
        return None
    narrowed = dict(payload, documents=docs, record_scope=True,
                    cross_document_group_hypotheses=[])
    if not record_allowed(narrowed, docs):
        return None
    projected, _ = project_documents(narrowed)
    view = projected.get("documents", [])
    if (len(view) != 1 or view[0].get("document_id") != did
            or explicit_dates(view[0].get("text", "")) != ({date_key}, False)
            or not record_allowed(narrowed, view)):
        return None
    return narrowed
