"""The host's verdict on a thesis draft, adopted or rejected (#416, DQ12).

A panel or bootstrap draft (runtime/theses.py, journal ``thesis_draft``)
waits in NEXT_RUN and FEEDBACK ``theses.drafts`` and keeps the
``thesis_review`` duty due until the host adopts it
(``thesis_update.provenance.draft_ids``). A rejection had nowhere to go:
the draft stayed listed, the duty stayed due on it and the next draft was
never offered.

Section. One optional top-level ``thesis_draft_review`` in the candidate::

    [{"draft_id": "<draft id from NEXT_RUN theses.drafts>",
      "verdict": "adopted" | "rejected", "reason": "<one line>"}]

Admission is best-effort: it never refuses and never drops. Each
malformed row is a QUALITY warning
``thesis_draft_review_row_ignored:<index>:<reason>`` (warned only) and is
not recorded. Reasons: ``not_object``, ``draft_id`` (missing or not an
id), ``draft_unknown`` (not a draft the journal held at the cycle's as_of,
so a later pass re-admitting the cycle finds the same answer),
``verdict``, ``reason`` (no words, or private book text), ``duplicate``
(the same draft twice), ``over_limit`` (past ``MAX_ROWS``),
``adopted_not_cited`` (adopted, but this candidate's thesis_update does not
cite the draft: the version is the adoption, the row only adds its reason)
and ``rejected_but_cited`` (rejected while this candidate's thesis_update
adopts it). ``thesis_draft_review_invalid:<reason>`` covers the section:
``not_list``, or ``same_run_as_instruction``: a run that creates an IBKR
instruction reviews no draft, as it edits no thesis, so the run that wants
to sell cannot dismiss the draft that says not to. Nothing is recorded
then.

Source check. Whether the run that adopted (or rejected) a draft recorded
any check of it, computed from its own candidate (``source_check``): a
tool call that returned something in a research row naming the symbol
(question, finding or specialist stage), or any research or evidence call
that reached one of the cited sources (a driver's URL or SEC accession
number, in the draft or the adopted content). A thesis_update adopting a
draft with neither is the QUALITY warning
``thesis_adoption_unchecked:<draft id>`` (warned only: the version is
still recorded).

Record. One journal ``thesis_draft_review`` per adopted draft (every draft
id this cycle's recorded version cites, with or without a review row) and
per valid rejected row, record id
``thesis-draft-review:<cycle_id>:<draft_id>``, appended once and never
rewritten::

    {"schema_version": 1, "draft_id", "symbol" (the draft's), "verdict",
     "reason" (the row's, else null), "cycle_id", "reviewed_at" (the
     cycle's as_of), "version_id" (adopted only: the version citing it),
     "source_check": {"recorded", "tool_calls", "via"
                      ("thesis_research" | "cited_sources" | "none"),
                      "tool_call_ids"}}

Effects. A rejected draft leaves NEXT_RUN and FEEDBACK ``theses.drafts``
(``runtime/theses.open_drafts``), so the ``thesis_review`` duty clears for
it and offers the next draft. FEEDBACK ``theses.draft_verdicts`` lists the
recent verdicts (rejections from these records, adoptions from the
versions citing a draft, each with its source check: the record's, else
computed from the adopting run's accepted input), and
``theses.unchecked_adoptions`` the current versions from any author
whose adopting canonical candidate has no source check. DQ13 uses the same
canonical-input test; stored version or draft-review flags cannot substitute.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from .timestamps import effective_as_of

FIELD = "thesis_draft_review"
RECORD_TYPE = "thesis_draft_review"
RECORD_PREFIX = "thesis-draft-review"
AGENT = "sovereign-host"
SCHEMA_VERSION = 1
ADOPTED = "adopted"
REJECTED = "rejected"
VERDICTS = (ADOPTED, REJECTED)
# The host writes "reject" for "rejected" (QXX review, 2026-10-30). The
# row is the rejection; the short word is recorded as the long one.
_VERDICT_WORDS = {
    "rejected": REJECTED,
    "reject": REJECTED,
    "rejects": REJECTED,
    "adopted": ADOPTED,
    "adopt": ADOPTED,
    "adopts": ADOPTED,
}
MAX_ROWS = 6
REASON_CHARS = 300
MAX_LISTED = 6
MAX_CHECK_IDS = 4
MAX_RECHECK_SOURCES = 10

INVALID_CODE = "thesis_draft_review_invalid"
ROW_CODE = "thesis_draft_review_row_ignored"
UNCHECKED_CODE = "thesis_adoption_unchecked"
_DRAFT_PREFIX = "thesis-draft:"
_URL = re.compile(r"https?://[^\s;,<>\"')\]]+")
_ACCESSION = re.compile(r"\b\d{10}-\d{2}-\d{6}\b")
# A repository path a driver cites (a research_inbox record, a rendered
# thesis, a tool artifact), outside any URL.
_REPO_PATH = re.compile(
    r"(?<![\w/.:-])(?:research_inbox|tool_artifacts|theses|reports|docs|"
    r"host_input)/[A-Za-z0-9_./-]*[A-Za-z0-9_-]")
_SAFE_CYCLE = re.compile(r"cycle-[A-Za-z0-9._-]{1,120}")


def _map(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _text(value: Any) -> str:
    return " ".join(value.split()) if isinstance(value, str) else ""


def _verdict_word(value: Any) -> str:
    word = _text(value).lower()
    return _VERDICT_WORDS.get(word, word)


def _draft_id(value: Any) -> str:
    """The draft id, without the journal record prefix if the host copied
    the record id."""
    from .theses import _SAFE_ID

    ident = _text(value)
    if ident.startswith(_DRAFT_PREFIX):
        ident = ident[len(_DRAFT_PREFIX):]
    return ident if _SAFE_ID.fullmatch(ident) else ""


def _cited_by_update(data: Mapping[str, Any]) -> list[str]:
    from .theses import FIELD as UPDATE_FIELD

    update = _map(data.get(UPDATE_FIELD))
    return list(dict.fromkeys(_text(ident) for ident in _list(
        _map(update.get("provenance")).get("draft_ids")) if _text(ident)))


def _draft_payloads(records: Iterable[Any]) -> dict[str, Mapping[str, Any]]:
    from .theses import DRAFT_RECORD_TYPE, _payload

    out: dict[str, Mapping[str, Any]] = {}
    for record in records:
        if isinstance(record, Mapping) and record.get(
                "record_type") == DRAFT_RECORD_TYPE:
            payload = _payload(record)
            out.setdefault(_text(payload.get("draft_id")), payload)
    return out


# ----------------------------------------------------------- source check

def _source_texts(*contents: Any) -> Iterable[str]:
    for content in contents:
        for scenario in _map(_map(content).get("scenarios")).values():
            for driver in _list(_map(scenario).get("drivers")):
                driver = _map(driver)
                yield _text(driver.get("source")
                            or driver.get("source_url_or_ref"))


def cited_sources(*contents: Any) -> set[str]:
    """URL and SEC accession tokens in the drivers' sources of thesis
    contents (a draft's ``content``, an update, a version). An accession
    also matches in its EDGAR folder form, without dashes."""
    tokens: set[str] = set()
    for text in _source_texts(*contents):
        tokens.update(url.rstrip(".") for url in _URL.findall(text))
        for accession in _ACCESSION.findall(text):
            tokens.update((accession, accession.replace("-", "")))
    return tokens


def recheck_sources(*contents: Any,
                    limit: int = MAX_RECHECK_SOURCES) -> list[str]:
    """The sources a re-check opens, in the drivers' order: each URL, each
    repository path and each SEC filing by accession number."""
    found: list[str] = []
    for text in _source_texts(*contents):
        hits = [(m.start(), m.group().rstrip(".")) for m in _URL.finditer(text)]
        rest = _URL.sub(lambda m: " " * len(m.group()), text)
        hits += [(m.start(), m.group()) for m in _REPO_PATH.finditer(rest)]
        hits += [(m.start(), f"SEC accession {m.group()}")
                 for m in _ACCESSION.finditer(rest)]
        found += [token for _start, token in sorted(hits)]
    return list(dict.fromkeys(found))[:limit]


def _answered(call: Mapping[str, Any]) -> bool:
    result = call.get("result")
    if isinstance(result, str):
        return bool(result.strip())
    return isinstance(result, (Mapping, list)) and bool(result)


def _names(text: str, symbol: str) -> bool:
    return bool(symbol) and re.search(
        rf"(?<![A-Za-z0-9]){re.escape(symbol)}(?![A-Za-z0-9])", text,
        re.IGNORECASE) is not None


def source_check(data: Mapping[str, Any], symbol: str,
                 sources: Iterable[str] = ()) -> dict[str, Any]:
    """Whether the run recorded a check of the thesis on ``symbol``
    (module docstring)."""
    from .theses import slug

    sources = {token for token in sources if token}
    research, cited = [], []
    calls = [(row, call) for row in _list(data.get("research"))
             if isinstance(row, Mapping)
             for call in _list(row.get("tool_calls"))
             if isinstance(call, Mapping)]
    calls += [(None, _map(_map(row).get("call")))
              for row in _list(data.get("evidence_calls"))]
    for row, call in calls:
        if not call or not _answered(call):
            continue
        ident = _text(call.get("tool_call_id")) or "unnamed"
        if row is not None and any(_names(" ".join(
                _text(row.get(key)) for key in (
                    "question", "finding", "specialist_stage_id")), name)
                for name in {symbol, slug(symbol)}):
            research.append(ident)
            continue
        reach = json.dumps(
            [call.get("call"), _map(call.get("provenance")).get(
                "source_refs")], sort_keys=True, default=str)
        if any(token in reach for token in sources):
            cited.append(ident)
    ids = research + cited
    return {"recorded": bool(ids), "tool_calls": len(ids),
            "via": ("thesis_research" if research
                    else "cited_sources" if cited else "none"),
            "tool_call_ids": ids[:MAX_CHECK_IDS]}


def _unchecked_adoptions(data: Mapping[str, Any],
                         records: Sequence[Any] | None) -> list[str]:
    """Draft ids this candidate's thesis_update adopts without a recorded
    source check (journal drafts at the cycle's as_of)."""
    from .theses import FIELD as UPDATE_FIELD, _known, symbol as plain

    update = _map(data.get(UPDATE_FIELD))
    cited = _cited_by_update(data)
    if not cited or records is None:
        return []
    known = _known(data, records)
    name = plain(update.get("symbol")) or ""
    out = []
    for ident in cited:
        draft = known.drafts.get(ident)
        if draft is None:
            continue
        check = source_check(data, name or _text(draft.get("symbol")),
                             cited_sources(update, draft.get("content")))
        if not check["recorded"]:
            out.append(ident)
    return out


# --------------------------------------------------------------- admission

def _rows(data: Mapping[str, Any], records: Sequence[Any] | None
          ) -> tuple[str | None, list[tuple[int, str | None, dict[str, Any]]]]:
    """``(section problem, [(index, row problem, row)])``; ``records``
    None: the journal is not consulted."""
    from .theses import _creates_instruction, _known, private_text
    from .thesis_text_cutover import company_figures_apply

    section = data.get(FIELD)
    if not isinstance(section, list):
        return "not_list", []
    if _creates_instruction(data):
        return "same_run_as_instruction", []
    known = _known(data, records) if records is not None else None
    figures = company_figures_apply(data)
    update_cites = set(_cited_by_update(data))
    seen: set[str] = set()
    out: list[tuple[int, str | None, dict[str, Any]]] = []
    for index, row in enumerate(section):
        if index >= MAX_ROWS:
            out.append((index, "over_limit", {}))
            continue
        if not isinstance(row, Mapping):
            out.append((index, "not_object", {}))
            continue
        ident = _draft_id(row.get("draft_id"))
        verdict = _verdict_word(row.get("verdict"))
        reason = _text(row.get("reason"))
        clean = {"draft_id": ident, "verdict": verdict,
                 "reason": reason[:REASON_CHARS]}
        problem = None
        if not ident:
            problem = "draft_id"
        elif known is not None and ident not in known.drafts:
            problem = "draft_unknown"
        elif verdict not in VERDICTS:
            problem = "verdict"
        elif not reason or private_text(reason, company_figures=figures):
            problem = "reason"
        elif ident in seen:
            problem = "duplicate"
        elif verdict == REJECTED and ident in update_cites:
            problem = "rejected_but_cited"
        elif verdict == ADOPTED and ident not in update_cites:
            problem = "adopted_not_cited"
        if ident:
            seen.add(ident)
        out.append((index, problem, clean))
    return None, out


def review_errors(data: Mapping[str, Any],
                  records: Sequence[Any] | None) -> list[str]:
    """QUALITY codes for ``thesis_draft_review`` and for a thesis_update
    adopting a draft without a recorded source check (validate_input calls
    this). Never INTEGRITY, never raises, and no quarantine handler: each
    code is a warning only."""
    if not isinstance(data, Mapping):
        return []
    errors: list[str] = []
    try:
        errors.extend(f"{UNCHECKED_CODE}:{ident}"
                      for ident in _unchecked_adoptions(data, records))
        if data.get(FIELD) is not None:
            section, rows = _rows(data, records)
            if section is not None:
                errors.append(f"{INVALID_CODE}:{section}")
            else:
                errors.extend(f"{ROW_CODE}:{index}:{problem}"
                              for index, problem, _row in rows
                              if problem is not None)
    except Exception:  # noqa: BLE001 - a best-effort section never sinks admission
        return []
    return errors


# ------------------------------------------------------------- persistence

def record_id(cycle_id: str, draft_id: str) -> str:
    return f"{RECORD_PREFIX}:{cycle_id}:{draft_id}"


def persist_draft_reviews(data: Mapping[str, Any], journal: Any,
                          receipt: Mapping[str, Any]) -> int:
    """After ``persist_thesis_update``: one record per draft this cycle's
    recorded version adopted, and one per valid rejected row, each with
    the run's source check. A record already there is skipped, never
    compared or rewritten."""
    from .theses import _aware, _iso, _payload, version_records

    if not isinstance(data, Mapping):
        return 0
    cycle_id = _text(receipt.get("cycle_id")) or _text(data.get("cycle_id"))
    if not cycle_id:
        return 0
    records = journal.read()
    rows: list[dict[str, Any]] = []
    if data.get(FIELD) is not None:
        section, found = _rows(data, records)
        rows = [row for _index, problem, row in found
                if section is None and problem is None]
    reasons = {row["draft_id"]: row["reason"] for row in rows
               if row["verdict"] == ADOPTED}
    drafts = _draft_payloads(records)
    entries: list[tuple[str, str, Mapping[str, Any] | None]] = []
    for record in version_records(records):
        version = _payload(record)
        if _text(version.get("cycle_id")) != cycle_id:
            continue
        for ident in _list(_map(version.get("provenance")).get("draft_ids")):
            entries.append((_text(ident), ADOPTED, version))
    entries += [(row["draft_id"], REJECTED, None) for row in rows
                if row["verdict"] == REJECTED]
    existing = {_text(record.get("record_id")) for record in records
                if isinstance(record, Mapping)}
    reviewed_at = _iso(_aware(effective_as_of(data)))
    added = 0
    for ident, verdict, version in entries:
        rid = record_id(cycle_id, ident)
        if not ident or rid in existing:
            continue
        draft = drafts.get(ident, {})
        name = (_text(_map(version).get("symbol"))
                or _text(draft.get("symbol")))
        reason = (reasons.get(ident) if verdict == ADOPTED else next(
            row["reason"] for row in rows if row["draft_id"] == ident))
        causes = [ref for ref in (f"cycle-receipt:{cycle_id}",
                                  f"{_DRAFT_PREFIX}{ident}")
                  if ref in existing]
        journal.append_idempotent(
            record_id=rid, record_type=RECORD_TYPE, agent=AGENT,
            caused_by=causes, payload={
                "schema_version": SCHEMA_VERSION,
                "draft_id": ident,
                "symbol": name or None,
                "verdict": verdict,
                "reason": reason or None,
                "cycle_id": cycle_id,
                "reviewed_at": reviewed_at,
                **({"version_id": _map(version).get("version_id")}
                   if verdict == ADOPTED else {}),
                "source_check": source_check(data, name, cited_sources(
                    version, draft.get("content"))),
            })
        existing.add(rid)
        added += 1
    return added


# --------------------------------------------------------------- reading

def review_records(records: Iterable[Any]) -> list[Mapping[str, Any]]:
    return [record for record in records if isinstance(record, Mapping)
            and record.get("record_type") == RECORD_TYPE]


def rejected_draft_ids(records: Iterable[Any]) -> set[str]:
    """Drafts the host rejected with a reason: they leave the drafts
    offered for adoption."""
    return {_text(_map(record.get("payload")).get("draft_id"))
            for record in review_records(records)
            if _map(record.get("payload")).get("verdict") == REJECTED} - {""}


def input_loader(profile_root: Path | str | None
                 ) -> Callable[[str], Mapping[str, Any] | None]:
    """The accepted input ``host_input/<cycle id>.json`` of a profile."""
    def load(cycle_id: str) -> Mapping[str, Any] | None:
        if profile_root is None or not _SAFE_CYCLE.fullmatch(cycle_id or ""):
            return None
        try:
            data = json.loads((Path(profile_root) / "host_input"
                               / f"{cycle_id}.json").read_text("utf-8"))
        except (OSError, UnicodeDecodeError, ValueError):
            return None
        return data if isinstance(data, Mapping) else None
    return load


def adoptions(records: Iterable[Any],
              load: Callable[[str], Mapping[str, Any] | None] | None = None,
              ) -> list[dict[str, Any]]:
    """Every (version, draft) adoption, journal order, with the source
    check of its record, else computed from the adopting run's input
    (``load``), else None (unknown)."""
    from .theses import _payload, version_records

    records = list(records)
    drafts = _draft_payloads(records)
    reviews = {(_text(_payload(r).get("cycle_id")),
                _text(_payload(r).get("draft_id"))): _payload(r)
               for r in review_records(records)}
    out = []
    for record in version_records(records):
        version = _payload(record)
        cycle_id = _text(version.get("cycle_id"))
        name = _text(version.get("symbol"))
        for ident in dict.fromkeys(_text(value) for value in _list(
                _map(version.get("provenance")).get("draft_ids"))):
            if not ident:
                continue
            review = _map(reviews.get((cycle_id, ident)))
            check = review.get("source_check")
            if not isinstance(check, Mapping) and load is not None:
                data = load(cycle_id)
                check = (source_check(data, name, cited_sources(
                    version, _map(drafts.get(ident)).get("content")))
                    if data else None)
            out.append({"version_id": _text(version.get("version_id")),
                        "symbol": name or _text(_map(
                            drafts.get(ident)).get("symbol")),
                        "draft_id": ident, "cycle_id": cycle_id,
                        "at": version.get("written_at"),
                        "reason": _text(review.get("reason")) or None,
                        "source_check": dict(check) if isinstance(
                            check, Mapping) else None})
    return out


def check_word(check: Mapping[str, Any] | None) -> str:
    if not isinstance(check, Mapping):
        return "unknown"
    return "recorded" if check.get("recorded") else "none"


def draft_verdicts(records: Iterable[Any],
                   load: Callable[[str], Mapping[str, Any] | None] | None
                   = None, limit: int = MAX_LISTED) -> list[dict[str, Any]]:
    """FEEDBACK ``theses.draft_verdicts``, newest first: each rejection
    recorded here and each adoption, with its source check word."""
    from .theses import _payload

    records = list(records)
    rows: list[dict[str, Any]] = []
    for record in review_records(records):
        payload = _payload(record)
        if payload.get("verdict") != REJECTED:
            continue
        rows.append({"at": payload.get("reviewed_at"),
                     "draft_id": _text(payload.get("draft_id")),
                     "symbol": payload.get("symbol"), "verdict": REJECTED,
                     "reason": _text(payload.get("reason")),
                     "cycle_id": _text(payload.get("cycle_id")),
                     "source_check": check_word(
                         payload.get("source_check"))})
    for row in adoptions(records, load):
        rows.append({"at": row["at"], "draft_id": row["draft_id"],
                     "symbol": row["symbol"], "verdict": ADOPTED,
                     "reason": row["reason"], "cycle_id": row["cycle_id"],
                     "version_id": row["version_id"],
                     "source_check": check_word(row["source_check"])})
    rows.sort(key=lambda row: (_text(row.get("at")), row["draft_id"]),
              reverse=True)
    return rows[:limit]


def unchecked_rows(records: Iterable[Any],
                   load: Callable[[str], Mapping[str, Any] | None]
                   | None = None) -> list[dict[str, Any]]:
    """Current versions with no check in their adopting canonical input,
    all authors, oldest first. Stored review flags cannot replace a read."""
    from .theses import current_versions, draft_path

    records = list(records)
    drafts = _draft_payloads(records)
    out: list[dict[str, Any]] = []
    for version in current_versions(records).values():
        name = _text(version.get("symbol"))
        cycle_id = _text(version.get("cycle_id"))
        data = load(cycle_id) if load is not None else None
        check = source_check(data or {}, name, cited_sources(version))
        if check["recorded"]:
            continue
        ids = [_text(value) for value in _list(
            _map(version.get("provenance")).get("draft_ids")) if _text(value)]
        draft_id = ids[0] if ids else ""
        draft = _map(drafts.get(draft_id))
        out.append({"version_id": _text(version.get("version_id")),
                    "symbol": name, "draft_id": draft_id,
                    "cycle_id": cycle_id, "at": version.get("written_at"),
                    "source_check": check, "sources": recheck_sources(version),
                    "draft_path": draft_path(draft) if draft else None})
    return sorted(out, key=lambda row: (_text(row["at"]), row["version_id"]))


def unchecked_adoptions(records: Iterable[Any],
                        load: Callable[[str], Mapping[str, Any] | None]
                        | None = None) -> list[str]:
    """FEEDBACK ``theses.unchecked_adoptions``: any author's current
    version with no canonical source check, one line each."""
    return [f"{row['version_id']} adopted "
            + (f"draft {row['draft_id']}" if row["draft_id"] else "thesis")
            + " without a "
            "recorded source check: re-check its cited sources (NEXT_RUN "
            "duty thesis_recheck)"
            for row in unchecked_rows(records, load)[:MAX_LISTED]]


__all__ = [
    "ADOPTED", "FIELD", "INVALID_CODE", "RECORD_TYPE", "REJECTED", "ROW_CODE",
    "UNCHECKED_CODE", "adoptions", "check_word", "cited_sources",
    "recheck_sources", "unchecked_rows",
    "draft_verdicts", "input_loader", "persist_draft_reviews",
    "rejected_draft_ids", "review_errors", "review_records", "source_check",
    "unchecked_adoptions",
]
