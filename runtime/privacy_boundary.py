"""Field-path privacy policy for what the system emits to git (#416).

Rank 6 of the 2026-10-28 evolution review: prove the actual privacy
boundary instead of describing it. The operator's rule is that no account
data is published to GitHub. Operator decision D2 (2026-10-28) keeps the
documented minimized exceptions, for the authorized host and the necessary
executor purpose only:

* attestation percentages: ``weight_pct`` of a referenced position and the
  account's ``cash_pct`` (plus ``position_count``), as
  runtime/account_attestation.py defines them;
* order and trade contract counts (``quantity`` of an ``open_orders`` or
  ``trades`` row);
* proposed-instruction terms: the instruction a run stages, the saved
  instructions it read, their lifecycle rows, and the Mac's projections of
  them (decision cards, reconciliation, open recommendations).

Everything else about the account is prohibited in every emitted record:
NAV, monetary cash (cash, funds, buying power, margin), P&L, held-position
sizes (quantity, market value or cost of a held position), account
identifiers and credentials.

This module only reads. It classifies each sensitive leaf of an emitted
document by record type and JSON pointer:

* ``prohibited``: one of the prohibited categories above, in any record;
* ``allowed_exception``: an exception field at a path the policy table lists
  for that record type;
* ``exception_unlisted_path``: an exception field in a record type whose
  recipients are authorized, at a path the table does not list;
* ``exception_unauthorized_recipient``: an exception field in a record type
  read by a worker, an analyst or the public report.

The last three verdicts other than ``allowed_exception`` are the violations
the falsifier counts. Detection of prohibited fields reuses the admission
backstop (runtime/account_data_cutover.py) on record-type views, so the
journal check can never refuse what admission accepts after its cutover.

Prose is out of scope for JSON records (no field name says a sentence is
about the operator's account). Markdown reports get a text scan with the
same patterns the public brain report scrubs with. Published text (thesis
files, ``scan_thesis_text``; research_inbox records, ``scan_record_text``)
flags the account, never a company's own reported figures.

    python3 -m runtime.privacy_boundary [--repo .] [--since ISO] [--json]

prints counts by record type, never values, and exits 1 when a record
emitted at or after ``--since`` (default ``ENFORCED_FROM``) violates the
policy. Integrity (runtime/integrity.py) runs ``integrity_findings`` over
the journal and the host feedback files on every pass; only records stamped
at or after ``ENFORCED_FROM`` fail it, so admission and history replay are
unchanged before the account-data cutover.
"""
from __future__ import annotations

import argparse
import bisect
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
from typing import Any, Iterable, Iterator, Mapping, Sequence

from .account_data_cutover import (
    ACCOUNT_DATA_CUTOVER_AT, ACCOUNT_ID, POSITION_QUANTITY,
    private_account_data_paths,
)
from .timestamps import parse_iso_timestamp
from .tool_artifacts import (
    _CREDENTIAL_VALUE, ALLOWED_REDACTION_LEAVES, REDACTION_SENTINEL,
)

POLICY_VERSION = 1
# The journal and feedback check fails integrity only for records stamped
# at or after this instant: the account-data cutover, so nothing about
# admission or replay changes before it.
ENFORCED_FROM = ACCOUNT_DATA_CUTOVER_AT

PROHIBITED = "prohibited"
ALLOWED = "allowed_exception"
UNLISTED = "exception_unlisted_path"
UNAUTHORIZED = "exception_unauthorized_recipient"
VIOLATIONS = (PROHIBITED, UNLISTED, UNAUTHORIZED)

NAV = "nav"
MONETARY_CASH = "monetary_cash"
PNL = "pnl"
POSITION_SIZE = "position_size"
OTHER_ACCOUNT_VALUE = "other_account_value"
ACCOUNT_IDENTIFIER = "account_id"
CREDENTIAL = "credential"
PROHIBITED_CATEGORIES = (
    NAV, MONETARY_CASH, PNL, POSITION_SIZE, OTHER_ACCOUNT_VALUE,
    ACCOUNT_IDENTIFIER, CREDENTIAL,
)
WEIGHT_PCT = "weight_pct"
CASH_PCT = "cash_pct"
POSITION_COUNT = "position_count"
ORDER_TRADE_COUNT = "order_trade_count"
INSTRUCTION_TERMS = "instruction_terms"
EXCEPTION_CATEGORIES = (
    WEIGHT_PCT, CASH_PCT, POSITION_COUNT, ORDER_TRADE_COUNT,
    INSTRUCTION_TERMS,
)
# A policy row granting whatever exception category the leaf already is.
SAME = "same"

# Normalized (lowercase letters and digits) key fragments that name which
# prohibited category an account-value hit of the admission backstop is.
_NAV_WORDS = ("netliquidation", "nlv", "equitywithloan", "grossposition")
_PNL_WORDS = ("pnl", "realized")
_CASH_WORDS = ("cash", "funds", "buyingpower", "liquidity", "margin",
               "balance")
_POSITION_WORDS = ("marketvalue", "positionvalue", "cost", "avg", "average",
                   "quantity", "position", "qty", "contracts")
# The credential leaves tool-artifact capture already refuses unredacted.
_CREDENTIAL_KEYS = frozenset(
    "".join(char for char in name if char.isalnum())
    for name in ALLOWED_REDACTION_LEAVES["credential"])
# Exception leaves: by normalized key, scalar values only.
_EXCEPTION_KEYS = {
    "weightpct": WEIGHT_PCT,
    "cashpct": CASH_PCT,
    "positioncount": POSITION_COUNT,
}
_COUNT_KEYS = frozenset({"quantity", "qty", "contracts"})
_TERM_KEYS = frozenset({"limitprice"})
# A map of symbol -> weight change in percentage points (decision_outcomes).
_WEIGHT_MAP_KEYS = frozenset({"positionweightchangepp"})
_ATTESTED_PRODUCERS = frozenset({"portfolio", "account_orders",
                                 "account_trades"})
_SAVED_INSTRUCTIONS = "saved_instructions"
# A semantic candidate's evidence_calls row names its producer as "kind".
_ROW_KINDS = {
    "portfolio_attestation": "portfolio",
    "account_orders": "account_orders",
    "account_trades": "account_trades",
    "saved_instructions": _SAVED_INSTRUCTIONS,
}
# The account-id shape the public brain report already refuses to emit.
_ACCOUNT_ID_TEXT = re.compile(r"\b(?:U|DU|F)\d{5,9}\b")
_NAV_TEXT = re.compile(r"\b(?:NLV|net liquidation)\b[^\n]{0,24}\d", re.I)
_CASH_TEXT = re.compile(
    r"\b(?:cash balance|buying power|available funds|excess liquidity|"
    r"maintenance margin|margin requirement|account value)\b[^\n]{0,24}\d",
    re.I)
_PNL_TEXT = re.compile(
    r"\b(?:unrealized|realized p&?l|p&l|pnl)\b[^\n]{0,24}"
    r"(?:[$\u20ac\u00a3]\s?\d|\d[\d,.]*\s?(?:USD|EUR|GBP|CHF|CZK)\b)", re.I)
_EXCEPTION_TEXT = re.compile(r"\b(?:weight_pct|cash_pct)\b[^\n]{0,12}\d")
# Published text: theses/*.md and research_inbox records. A company's own
# reported figures are not account data, so plain company-finance words
# (cash and cash equivalents, a cash balance, debt, unrealized losses on
# derivative positions, the shares a warrant covers) never flag by
# themselves. What flags is the account:
# * anywhere: an account id or ibkr:// account link, an NLV figure, a
#   holding tied to the operator or the account ("the operator's 300
#   shares", "his account");
# * in text not bound to a source (a JSON string whose object has no
#   source_id, url, quote or citations; a Markdown line without
#   "(source: "): a holding in the first person ("our shares", "we are
#   short"), a holder's count or cost ("short 3 contracts", "held at a cost
#   basis of"), and the label-and-figure line of a hand-written portfolio
#   note ("Shares: 300", "Average cost: $73", "Unrealized P&L: -$900").
# A sourced claim or quote is about the issuer: its "our" is the company.
_FEW_WORDS = r"(?:[\w$.,%'\u2019&-]+\s+){0,3}?"
_HOLDING_WORDS = (
    r"(?:positions\b|position\s+(?:in|of|size)\b|shares\b|stakes?\b|"
    r"holdings?\b|book\b(?!\s+value)|lots?\b|contracts\b|puts\b|"
    r"cost\s+basis\b|average\s+(?:share\s+)?cost\b|avg\s+cost\b|"
    r"p&l|pnl\b|nav\b|net\s+liquidation\b|"
    r"cash(?![\w-]|\s+(?:flows?|(?:and\s+(?:cash\s+)?)?equivalents)\b)|"
    r"buying\s+power\b|account\b|portfolio\b)")
_ACCOUNT_TEXT = re.compile(
    r"\b(?:U|DU|F)\d{5,9}\b|ibkr://(?:account|portfolio)", re.I)
_OPERATOR_HOLDING_TEXT = re.compile(
    r"\b(?:operator|account)['\u2019]s\s+" + _FEW_WORDS + _HOLDING_WORDS
    + r"|\bhis\s+(?:[\w$.,%'\u2019-]+\s+){0,2}?(?:account|book|portfolio|"
    r"brokerage)\b"
    r"|\bthe\s+operator\s+(?:holds|owns|is\s+(?:long|short)|sold|bought|"
    r"wrote)\b", re.I)
_FIRST_PERSON_HOLDING_TEXT = re.compile(
    r"\b(?:our|my|your)\s+" + _FEW_WORDS + _HOLDING_WORDS
    + r"|\bwe\s+(?:hold|own|are\s+(?:long|short)|sold|bought|wrote)\b"
    r"|\bin\s+(?:the|our|my|your)\s+account\b", re.I)
_HOLDER_FIGURE_TEXT = re.compile(
    r"\b(?:short|long|held|holding|holds?|own(?:s|ed)?)\s+"
    r"(?:~\s*|about\s+|approximately\s+)?\d[\d,]*(?:\.\d+)?\s*(?:x\s+)?"
    r"(?:(?-i:[A-Z][A-Z0-9.]{0,5})\s+)?(?:shares|contracts|lots|puts|calls)\b"
    r"|\b(?:sold|bought|wrote|sell|buy|write)\s+\d[\d,]*\s*(?:x\s+)?"
    r"(?:(?-i:[A-Z][A-Z0-9.]{0,5})\s+)?(?:contracts|lots|puts|calls)\b"
    r"|\b(?:held|bought|acquired|owned)\s+(?:[\w$.,%-]+\s+){0,3}?"
    r"(?:cost\s+basis|average\s+(?:share\s+)?cost|avg\s+cost)\b", re.I)
_FIELD_LINE_TEXT = re.compile(
    r"^\s*(?:[-*]\s*)?(?P<label>shares|share\s+count|quantity|contracts|"
    r"positions?|(?:share\s+|position\s+)?market\s+value|"
    r"average\s+(?:share\s+)?cost|avg\s+(?:share\s+)?cost|cost\s+basis|"
    r"(?:(?:unreali[sz]ed|reali[sz]ed)\s+)?(?:share\s+)?(?:p&l|pnl)|"
    r"unreali[sz]ed\s+(?:gain|loss)|nlv|net\s+liquidation(?:\s+value)?|"
    r"cash(?:\s+balance)?|buying\s+power|excess\s+liquidity|"
    r"available\s+funds|margin(?:\s+requirement)?|account\s+value)"
    r"\s*:\s*(?:approximately\s+|about\s+|approx\.?\s+|around\s+)?"
    r"[~\u2248$\u20ac\u00a3+\-\u2212]*\s*\d", re.I | re.M)
_SOURCE_LINE = re.compile(r"\(source:\s*\S", re.I)
# A quotation an unsourced text cites by source id (S4: "...") is the
# source speaking, not the writer.
_CITED_QUOTE = re.compile(r'\bS\d+\b[:,]?\s*(?:"[^"]*"|\u201c[^\u201d]*\u201d)')
# A JSON string is bound to a source when its object carries one of these.
SOURCE_KEYS = frozenset({"source_id", "source_ids", "source", "url",
                         "source_url", "quote", "citations"})


@dataclass(frozen=True)
class KindPolicy:
    """One emitted record type: who reads it and where the exceptions may
    appear. The admission backstop scans the whole record, and each
    ``container_views`` sub-document as if it were a host candidate's
    ``/snapshot`` (an account container: the attested portfolio a stage
    output or an ex-ante snapshot copies)."""

    recipients: tuple[str, ...]
    authorized: bool
    exceptions: tuple[tuple[str, str], ...] = ()
    container_views: tuple[str, ...] = ()
    attested_rows: bool = False


_SNAPSHOT_EXCEPTIONS = (
    ("cash_pct", CASH_PCT),
    ("position_count", POSITION_COUNT),
    ("positions/*/weight_pct", WEIGHT_PCT),
    ("attention_positions/*/weight_pct", WEIGHT_PCT),
    ("open_orders/*/quantity", ORDER_TRADE_COUNT),
    ("trades/*/quantity", ORDER_TRADE_COUNT),
    ("order_instructions/**", INSTRUCTION_TERMS),
)


def _under(prefix: str, rows: Iterable[tuple[str, str]]
           ) -> tuple[tuple[str, str], ...]:
    return tuple((f"{prefix}/{pattern.lstrip('/')}", category)
                 for pattern, category in rows)


_CANDIDATE_EXCEPTIONS = (
    *_under("/snapshot", _SNAPSHOT_EXCEPTIONS),
    ("/portfolio_*_snapshot/positions/*/weight_pct", WEIGHT_PCT),
    ("/decision/instruction/**", INSTRUCTION_TERMS),
    ("/order_instruction_activity/**", INSTRUCTION_TERMS),
    ("/instruction_lifecycle_updates/*/evidence/*/result/quantity", ORDER_TRADE_COUNT),
    ("/instruction_lifecycle_updates/*/evidence/*/result/*/quantity", ORDER_TRADE_COUNT),
    ("/instruction_lifecycle_updates/*/evidence/*/result/orders/*/quantity",
     ORDER_TRADE_COUNT),
    ("/instruction_lifecycle_updates/*/evidence/*/result/trades/*/quantity",
     ORDER_TRADE_COUNT),
    ("/order_instructions/**", INSTRUCTION_TERMS),
)
# A stage output (journal cycle_stage, or a canonical input's
# cognitive_stages row): the portfolio stage carries the attested snapshot,
# the decision stage the instruction and its ex-ante portfolio snapshot.
_STAGE_OUTPUT_EXCEPTIONS = (
    *_CANDIDATE_EXCEPTIONS,
    *_under("/ex_ante_snapshot/portfolio", _SNAPSHOT_EXCEPTIONS),
    ("/instruction/**", INSTRUCTION_TERMS),
)
_HOST = ("host",)
_HOST_EXECUTOR = ("host", "executor")
_GIT = ("host", "executor", "actions_fallback", "azure_fallback")
# Authorized: the host reads it to reason, the executor (Mac, or the
# Actions/Azure fallback running the same code on the same clone) to admit
# and project. Unauthorized: a worker, an analyst or the public report.
POLICY: dict[str, KindPolicy] = {
    "journal:cycle_stage": KindPolicy(
        _GIT, True,
        exceptions=_under("/payload/output", _STAGE_OUTPUT_EXCEPTIONS),
        container_views=("/payload/output/snapshot",
                         "/payload/output/ex_ante_snapshot/portfolio"),
        attested_rows=True,
    ),
    "journal:order_instruction_event": KindPolicy(
        _GIT, True,
        exceptions=(
            ("/payload/instruction/**", INSTRUCTION_TERMS),
            ("/payload/request/**", INSTRUCTION_TERMS),
            ("/payload/result/**", INSTRUCTION_TERMS),
        ),
    ),
    "journal:lifecycle_event": KindPolicy(
        _GIT, True,
        exceptions=(
            ("/payload/evidence/*/result/quantity", ORDER_TRADE_COUNT),
            ("/payload/evidence/*/result/*/quantity", ORDER_TRADE_COUNT),
            ("/payload/evidence/*/result/orders/*/quantity", ORDER_TRADE_COUNT),
            ("/payload/evidence/*/result/trades/*/quantity", ORDER_TRADE_COUNT),
        ),
    ),
    "host_input": KindPolicy(
        _GIT, True,
        exceptions=(
            *_CANDIDATE_EXCEPTIONS,
            *_under("/cognitive_stages/*/output", _STAGE_OUTPUT_EXCEPTIONS),
        ),
        container_views=(
            "/cognitive_stages/*/output/snapshot",
            "/cognitive_stages/*/output/ex_ante_snapshot/portfolio"),
        attested_rows=True,
    ),
    "feedback": KindPolicy(
        _GIT, True,
        exceptions=(
            # The value-free attestation examples the host is shown
            # (copied from schemas/ and runtime/account_attestation.py).
            ("/expected_input_shape/**", SAME),
            ("/semantic_expected_input_shape/**", SAME),
            ("/canonical_schema/**", SAME),
            ("/decision_cards/cards/*/instruction_states/**",
             INSTRUCTION_TERMS),
            ("/instruction_reconciliation/items/*/frozen_proposal/**",
             INSTRUCTION_TERMS),
            ("/open_recommendations/open/*/instruction/**",
             INSTRUCTION_TERMS),
            ("/decision_outcomes/decisions/*/position_weight_change_pp",
             WEIGHT_PCT),
        ),
    ),
    "next_run": KindPolicy(
        _GIT, True,
        exceptions=(("/open_instructions/**", INSTRUCTION_TERMS),),
    ),
    # A staged, accepted or refused host candidate (or semantic patch)
    # under host_staging/: the host wrote it, the executor admits it.
    "host_candidate": KindPolicy(
        _GIT, True, exceptions=_CANDIDATE_EXCEPTIONS, attested_rows=True,
    ),
    # A host decision card (runtime/decision_card_file.py, #914) and its
    # frozen journal record: instruction terms are the only numbers allowed.
    "decision_card": KindPolicy(
        _GIT, True, exceptions=(("/instruction/**", INSTRUCTION_TERMS),),
    ),
    "journal:decision_card": KindPolicy(
        _GIT, True,
        exceptions=(("/payload/card/instruction/**", INSTRUCTION_TERMS),),
    ),
    # A content-addressed host tool result the candidates reference.
    "tool_artifact": KindPolicy(
        _GIT, True,
        # get_order_instructions: the saved-instructions read.
        exceptions=(("/instructions/**", INSTRUCTION_TERMS),),
        attested_rows=True,
    ),
    "research_inbox": KindPolicy(("azure_worker", "host", "executor"),
                                 False),
    "journal:worker_research_projection": KindPolicy(
        ("azure_worker", "host", "executor"), False),
    "journal:worker_research_disposition": KindPolicy(
        ("azure_worker", "host", "executor"), False),
    "report": KindPolicy(("operator", "public_git_reader"), False),
    # Rendered thesis versions and legacy-note placeholders (theses/*.md).
    "thesis": KindPolicy(_GIT + ("operator", "public_git_reader"), False),
    # What ops/azure_worker.py and ops/astra_analysts.py send to a model.
    "worker_packet": KindPolicy(("azure_worker", "analyst"), False),
}
WORKER_PACKET = "worker_packet"
# Any other journal record type: read through git by the host and every
# executor, but it has no reason to carry an exception field.
DEFAULT_JOURNAL_POLICY = KindPolicy(_GIT, True)


@dataclass(frozen=True)
class Hit:
    verdict: str
    category: str
    pointer: str


def _normalized(key: Any) -> str:
    return "".join(char for char in str(key).lower() if char.isalnum())


def _token(key: Any) -> str:
    return str(key).replace("~", "~0").replace("/", "~1")


def _segments(pointer: str) -> list[str]:
    return [part.replace("~1", "/").replace("~0", "~")
            for part in pointer.split("/")[1:]] if pointer else []


def pattern_matches(pattern: str, pointer: str) -> bool:
    """``*`` matches one segment (fnmatch inside it), ``**`` any number."""
    want = pattern.split("/")[1:] if pattern else []
    have = _segments(pointer)

    def match(i: int, j: int) -> bool:
        if i == len(want):
            return j == len(have)
        if want[i] == "**":
            return any(match(i + 1, k) for k in range(j, len(have) + 1))
        return j < len(have) and fnmatchcase(have[j], want[i]) and match(
            i + 1, j + 1)

    return match(0, 0)


def _scalar_carries(value: Any) -> bool:
    if value is None or isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return math.isfinite(value) and value != 0
    if isinstance(value, str):
        return any(char in "123456789" for char in value)
    return False


def _carries(value: Any) -> bool:
    if isinstance(value, Mapping):
        return any(_carries(item) for item in value.values())
    if isinstance(value, list):
        return any(_carries(item) for item in value)
    return _scalar_carries(value)


def _expand(document: Any, pattern: str, pointer: str = ""
            ) -> Iterator[tuple[str, Any]]:
    """(pointer, value) of every node a ``*`` pattern names."""
    parts = pattern.split("/")[1:] if pattern else []
    if not parts:
        yield pointer, document
        return
    head, rest = parts[0], "/" + "/".join(parts[1:]) if parts[1:] else ""
    if head == "*":
        if isinstance(document, Mapping):
            children = [(_token(key), child)
                        for key, child in document.items()]
        elif isinstance(document, list):
            children = [(str(index), child)
                        for index, child in enumerate(document)]
        else:
            return
    elif isinstance(document, Mapping) and head in document:
        children = [(_token(head), document[head])]
    else:
        return
    for token, child in children:
        yield from _expand(child, rest, f"{pointer}/{token}")


def _account_category(kind: str, pointer: str) -> str:
    if kind == ACCOUNT_ID:
        return ACCOUNT_IDENTIFIER
    if kind == POSITION_QUANTITY:
        return POSITION_SIZE
    leaf = _normalized(_segments(pointer)[-1] if pointer else "")
    if any(word in leaf for word in _NAV_WORDS):
        return NAV
    if any(word in leaf for word in _PNL_WORDS):
        return PNL
    if any(word in leaf for word in _CASH_WORDS):
        return MONETARY_CASH
    if any(word in leaf for word in _POSITION_WORDS):
        return POSITION_SIZE
    return OTHER_ACCOUNT_VALUE


def _prohibited(document: Mapping[str, Any], policy: KindPolicy
                ) -> dict[str, str]:
    """pointer -> prohibited category, from the admission backstop run on
    the whole document and on each account-container view."""
    found: dict[str, str] = {}
    for kind, pointer in private_account_data_paths(document):
        found.setdefault(pointer, _account_category(kind, pointer))
    for pattern in policy.container_views:
        for view, sub in _expand(document, pattern):
            if not isinstance(sub, Mapping):
                continue
            for kind, pointer in private_account_data_paths(
                    {"snapshot": sub}):
                real = view + pointer[len("/snapshot"):]
                found.setdefault(real, _account_category(kind, real))
    return found


def _leaves(value: Any, pointer: str, producer: str = ""
            ) -> Iterator[tuple[str, str, str, str]]:
    """One walk: (verdict, category, pointer, producer) of every credential,
    account-id-shaped string and exception-shaped leaf. Exception leaves
    carry an empty verdict; scan_document classifies them."""
    if isinstance(value, str):
        if value != REDACTION_SENTINEL and _CREDENTIAL_VALUE.search(value):
            yield PROHIBITED, CREDENTIAL, pointer, producer
        elif _ACCOUNT_ID_TEXT.search(value):
            yield PROHIBITED, ACCOUNT_IDENTIFIER, pointer, producer
        return
    if isinstance(value, list):
        for index, child in enumerate(value):
            yield from _leaves(child, f"{pointer}/{index}", producer)
        return
    if not isinstance(value, Mapping):
        return
    own = str(value.get("producer") or "").strip() or _ROW_KINDS.get(
        str(value.get("kind") or "").strip(), "")
    if own:
        producer = own
    for key, child in value.items():
        child_pointer = f"{pointer}/{_token(key)}"
        normalized = _normalized(key)
        if normalized in _CREDENTIAL_KEYS:
            if child not in (None, "") and child != REDACTION_SENTINEL:
                yield PROHIBITED, CREDENTIAL, child_pointer, producer
                continue
        if normalized in _EXCEPTION_KEYS and _scalar_carries(child):
            yield "", _EXCEPTION_KEYS[normalized], child_pointer, producer
        elif normalized in _COUNT_KEYS and _scalar_carries(child):
            yield "", ORDER_TRADE_COUNT, child_pointer, producer
        elif normalized in _TERM_KEYS and _scalar_carries(child):
            yield "", INSTRUCTION_TERMS, child_pointer, producer
        elif normalized in _WEIGHT_MAP_KEYS and _carries(child):
            yield "", WEIGHT_PCT, child_pointer, producer
        else:
            yield from _leaves(child, child_pointer, producer)


def _allowed(policy: KindPolicy, category: str, pointer: str,
             producer: str) -> str | None:
    """The exception category the policy grants this leaf, else None."""
    for pattern, granted in policy.exceptions:
        if pattern_matches(pattern, pointer):
            return category if granted == SAME else granted
    if policy.attested_rows:
        if producer == _SAVED_INSTRUCTIONS:
            return INSTRUCTION_TERMS
        if producer in _ATTESTED_PRODUCERS and category in (
                WEIGHT_PCT, CASH_PCT, POSITION_COUNT, ORDER_TRADE_COUNT):
            return category
    return None


def policy_for(kind: str) -> KindPolicy:
    policy = POLICY.get(kind)
    if policy is not None:
        return policy
    return DEFAULT_JOURNAL_POLICY


# A weight or cash percent above 100 (#946) is a raw account value. The rule
# came after the 2026-11-22 qqkvreview1 incident: records before this time
# are counted, never failed, like ENFORCED_FROM.
SCALE_SUFFIX = "_scale"
SCALE_ENFORCED_FROM = "2026-11-22T12:00:00Z"


def _over_percent(document: Any, pointer: str) -> bool:
    """The number at ``pointer`` is above 100: a raw market value written
    where a percent belongs (#946, 2026-11-22 qqkvreview1)."""
    value = document
    for part in pointer.split("/")[1:]:
        part = part.replace("~1", "/").replace("~0", "~")
        if isinstance(value, list) and part.isdigit() and int(part) < len(value):
            value = value[int(part)]
        elif isinstance(value, Mapping) and part in value:
            value = value[part]
        else:
            return False
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and value > 100)


def scan_document(kind: str, document: Any) -> list[Hit]:
    """Every sensitive leaf of one emitted JSON document, classified."""
    if not isinstance(document, Mapping):
        return []
    policy = policy_for(kind)
    found = _prohibited(document, policy)
    leaves = []
    for verdict, category, pointer, producer in _leaves(document, ""):
        if verdict:
            found.setdefault(pointer, category)
        else:
            leaves.append((category, pointer, producer))
    hits = [Hit(PROHIBITED, category, pointer)
            for pointer, category in sorted(found.items())]
    for category, pointer, producer in leaves:
        if pointer in found:
            continue
        granted = _allowed(policy, category, pointer, producer)
        if granted in (WEIGHT_PCT, CASH_PCT) and _over_percent(document, pointer):
            hits.append(Hit(PROHIBITED, granted + SCALE_SUFFIX, pointer))
            continue
        if not policy.authorized:
            hits.append(Hit(UNAUTHORIZED, category, pointer))
        elif granted is None:
            hits.append(Hit(UNLISTED, category, pointer))
        else:
            hits.append(Hit(ALLOWED, granted, pointer))
    return hits


def _numbered_lines(text: str) -> Iterator[tuple[int, str]]:
    """``str.splitlines`` pieces, numbered as a reader numbers the file's
    lines: only ``\\n`` starts one (splitlines also breaks at U+2028,
    U+0085, form feeds and the like, which shifted the pointers)."""
    number = 1
    for line, piece in zip(text.splitlines(),
                           text.splitlines(keepends=True)):
        yield number, line
        number += piece.count("\n")


def scan_text(text: str) -> list[Hit]:
    """Markdown report: the patterns the public brain report scrubs."""
    hits = []
    for number, line in _numbered_lines(text):
        where = f"/line/{number}"
        for pattern, category in ((_ACCOUNT_ID_TEXT, ACCOUNT_IDENTIFIER),
                                  (_NAV_TEXT, NAV),
                                  (_CASH_TEXT, MONETARY_CASH),
                                  (_PNL_TEXT, PNL)):
            if pattern.search(line):
                hits.append(Hit(PROHIBITED, category, where))
        if _EXCEPTION_TEXT.search(line):
            hits.append(Hit(UNAUTHORIZED, WEIGHT_PCT, where))
    return hits


def _field_category(label: str) -> str:
    word = label.lower()
    if any(part in word for part in ("p&l", "pnl", "realized", "realised")):
        return PNL
    if word.startswith(("nlv", "net liquidation")):
        return NAV
    if word.startswith(("cash", "buying", "excess", "available", "margin",
                        "account")):
        return MONETARY_CASH
    return POSITION_SIZE


def account_marks(text: str, *, sourced: bool = False
                  ) -> list[tuple[str, str]]:
    """(verdict, category) per account mark in one piece of published
    text (a Markdown line, a JSON string value, a thesis text). The thesis
    record's filter (runtime/theses.py ``private_text`` under the gated
    revision thesis_company_figures) reads every text unsourced."""
    marks = []
    if _ACCOUNT_TEXT.search(text):
        marks.append((PROHIBITED, ACCOUNT_IDENTIFIER))
    if _NAV_TEXT.search(text):
        marks.append((PROHIBITED, NAV))
    if _EXCEPTION_TEXT.search(text):
        marks.append((UNAUTHORIZED, WEIGHT_PCT))
    if _OPERATOR_HOLDING_TEXT.search(text):
        marks.append((PROHIBITED, POSITION_SIZE))
    if not sourced:
        text = _CITED_QUOTE.sub(" ", text)
        marks += [(PROHIBITED, _field_category(match.group("label")))
                  for match in _FIELD_LINE_TEXT.finditer(text)]
        if _FIRST_PERSON_HOLDING_TEXT.search(text) or \
                _HOLDER_FIGURE_TEXT.search(text):
            marks.append((PROHIBITED, POSITION_SIZE))
    return list(dict.fromkeys(marks))


def scan_thesis_text(text: str) -> list[Hit]:
    """Published Markdown (a thesis file): the account marks above, per
    line; a line citing ``(source: ...)`` is a sourced company fact."""
    return [Hit(verdict, category, f"/line/{number}")
            for number, line in _numbered_lines(text)
            for verdict, category in account_marks(
                line, sourced=bool(_SOURCE_LINE.search(line)))]


_JSON_SPACE = re.compile(r"[ \t\n\r]*")


def _json_strings(text: str) -> list[tuple[int, str, bool]]:
    """``(offset, value, sourced)`` for every string value of one JSON
    document, ``offset`` indexing ``text``; ``sourced`` when the nearest
    object carries a non-empty ``SOURCE_KEYS`` string. Raises ValueError
    when ``text`` is not JSON."""
    from json.decoder import scanstring

    decoder = json.JSONDecoder()
    found: list[tuple[int, str, bool]] = []

    def skip(at: int) -> int:
        return _JSON_SPACE.match(text, at).end()  # type: ignore[union-attr]

    def value(at: int, sink: list[tuple[int, str]]) -> int:
        at = skip(at)
        char = text[at:at + 1]
        if char == '"':
            item, end = scanstring(text, at + 1)
            sink.append((at, item))
            return end
        if char == "[":
            at = skip(at + 1)
            if text[at:at + 1] == "]":
                return at + 1
            while True:
                at = skip(value(at, sink))
                if text[at:at + 1] == "]":
                    return at + 1
                if text[at:at + 1] != ",":
                    raise ValueError("json array")
                at += 1
        if char == "{":
            own: list[tuple[int, str]] = []
            bound = False
            at = skip(at + 1)
            if text[at:at + 1] == "}":
                return at + 1
            while True:
                if text[at:at + 1] != '"':
                    raise ValueError("json key")
                key, at = scanstring(text, at + 1)
                at = skip(at)
                if text[at:at + 1] != ":":
                    raise ValueError("json object")
                start = len(own)
                at = skip(value(at + 1, own))
                bound = bound or (key in SOURCE_KEYS and any(
                    item.strip() for _offset, item in own[start:]))
                if text[at:at + 1] == "}":
                    found.extend((offset, item, bound) for offset, item in own)
                    return at + 1
                if text[at:at + 1] != ",":
                    raise ValueError("json object")
                at = skip(at + 1)
        _scalar, end = decoder.raw_decode(text, at)
        return end

    top: list[tuple[int, str]] = []
    end = skip(value(0, top))
    if end != len(text):
        raise ValueError("json trailing data")
    found.extend((offset, item, False) for offset, item in top)
    return sorted(found)


def scan_record_text(text: str) -> list[Hit]:
    """A published JSON record (a research_inbox file): the account marks
    in every string value, sourced or not by its object, pointed at the
    file line the string starts on. Text that is not JSON is scanned as
    Markdown."""
    try:
        strings = _json_strings(text)
    except ValueError:
        return scan_thesis_text(text)
    newlines = [match.start() for match in re.finditer("\n", text)]
    return [Hit(verdict, category,
                f"/line/{bisect.bisect_left(newlines, offset) + 1}")
            for offset, item, sourced in strings
            for verdict, category in account_marks(item, sourced=sourced)]


def public_report_flagged(relative: str, text: str) -> bool:
    """A Mac-built public report (``reports/<relative>``) with any account
    mark. Strict: every figure is read unsourced, so it is the check for
    the brain report, not for sourced company research (#899)."""
    published = relative + "\n" + text
    return bool(scan_text(published) or scan_record_text(published)
                or account_marks(published)
                or scan_document("report", {"text": published}))


def worker_packet_violations(packet: Any) -> list[Hit]:
    """Every exception or prohibited leaf of a packet that leaves the Mac
    for an Azure worker or analyst model. Neither needs an attestation
    percentage, an order count or an instruction term; they get
    references and coverage words, so any hit refuses the request."""
    if isinstance(packet, Mapping):
        return violations(scan_document(WORKER_PACKET, packet))
    if isinstance(packet, list):
        return violations(scan_document(WORKER_PACKET, {"items": packet}))
    return []


def journal_kind(record: Mapping[str, Any]) -> str:
    return f"journal:{record.get('record_type') or 'unknown'}"


def violations(hits: Iterable[Hit]) -> list[Hit]:
    return [hit for hit in hits if hit.verdict in VIOLATIONS]


def _at_or_after(stamp: Any, since: str) -> bool:
    observed = parse_iso_timestamp(stamp) if isinstance(stamp, str) else None
    bound = parse_iso_timestamp(since)
    if observed is None or bound is None:
        return False
    if observed.tzinfo is None or bound.tzinfo is None:
        return False
    return observed >= bound


# ------------------------------------------------------------- integrity

FEEDBACK_FILES = (
    ("host_input/NEXT_RUN.json", "next_run"),
    ("host_input/FEEDBACK.json", "feedback"),
    ("host_staging/FEEDBACK.json", "feedback"),
)


def integrity_findings(
    records: Sequence[Mapping[str, Any]], root: Path, *,
    enforced_from: str | None = None,
) -> tuple[list[tuple[str, str, str]], Counter]:
    """(key, detail, defect) per violation in a journal record or host
    feedback file stamped at or after ``enforced_from``, and a tally
    (records scanned, records carrying allowed exceptions, violations
    before enforcement) for the integrity summary line. Keys carry record
    ids, categories and JSON pointers, never values."""
    since = ENFORCED_FROM if enforced_from is None else enforced_from
    findings: list[tuple[str, str, str]] = []
    tally: Counter = Counter()
    for record in records:
        hits = scan_document(journal_kind(record), record)
        tally["records"] += 1
        if any(hit.verdict == ALLOWED for hit in hits):
            tally["allowed_exception_records"] += 1
        bad = violations(hits)
        if bad and not _at_or_after(record.get("created_at"),
                                    SCALE_ENFORCED_FROM):
            scale = [hit for hit in bad if hit.category.endswith(SCALE_SUFFIX)]
            if scale:
                tally["scale_violations_before_enforcement"] += len(scale)
                bad = [hit for hit in bad if hit not in scale]
        if not bad:
            continue
        if not _at_or_after(record.get("created_at"), since):
            tally["violating_records_before_enforcement"] += 1
            continue
        record_id = str(record.get("record_id") or "?")
        for hit in bad:
            findings.append((
                f"{record_id}:{hit.category}:{hit.pointer}",
                f"{journal_kind(record)} {hit.verdict} "
                f"(docs/PRIVACY_BOUNDARY.md)",
                hit.verdict,
            ))
    for relative, kind in FEEDBACK_FILES:
        path = root / relative
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        hits = scan_document(kind, document)
        tally["records"] += 1
        if any(hit.verdict == ALLOWED for hit in hits):
            tally["allowed_exception_records"] += 1
        bad = violations(hits)
        if not bad:
            continue
        if not isinstance(document, Mapping) or not _at_or_after(
                document.get("generated_at"), since):
            tally["violating_records_before_enforcement"] += 1
            continue
        for hit in bad:
            findings.append((f"{relative}:{hit.category}:{hit.pointer}",
                             f"{kind} {hit.verdict} "
                             "(docs/PRIVACY_BOUNDARY.md)", hit.verdict))
    return findings, tally


# --------------------------------------------------------------- report

@dataclass
class Tally:
    units: int = 0
    allowed_units: int = 0
    violating_units: int = 0
    allowed: Counter = field(default_factory=Counter)
    violations: Counter = field(default_factory=Counter)

    def add(self, hits: Sequence[Hit]) -> None:
        self.units += 1
        allowed = [hit for hit in hits if hit.verdict == ALLOWED]
        bad = violations(hits)
        if allowed:
            self.allowed_units += 1
            self.allowed.update(hit.category for hit in allowed)
        if bad:
            self.violating_units += 1
            self.violations.update(f"{hit.verdict}:{hit.category}"
                                   for hit in bad)

    def as_dict(self) -> dict[str, Any]:
        return {
            "units": self.units,
            "units_with_allowed_exceptions": self.allowed_units,
            "units_with_violations": self.violating_units,
            "allowed_exception_fields": dict(sorted(self.allowed.items())),
            "violation_fields": dict(sorted(self.violations.items())),
        }


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True,
        text=True).stdout


_PREFIX_KINDS = (
    ("host_input/", "host_input"),
    ("host_staging/cards/", "decision_card"),
    ("host_staging/", "host_candidate"),
    ("research_inbox/", "research_inbox"),
    ("tool_artifacts/", "tool_artifact"),
    ("runs/", "runs"),
    ("operator/", "operator"),
    ("brain/", "brain"),
)


def _artifact_kind(path: str) -> str | None:
    """The record type of an emitted non-journal file, None when the scan
    does not cover it."""
    if path == "host_input/NEXT_RUN.json":
        return "next_run"
    if path in ("host_input/FEEDBACK.json", "host_staging/FEEDBACK.json"):
        return "feedback"
    if path.startswith("theses/"):
        return "thesis" if path.endswith(".md") else None
    if path.startswith("reports/"):
        return "report" if path.endswith(".md") else None
    if not path.endswith((".json", ".jsonl")):
        return None
    for prefix, kind in _PREFIX_KINDS:
        if path.startswith(prefix):
            return kind
    return None


HISTORY_PATHS = ("host_input", "host_staging", "research_inbox", "reports",
                 "theses", "tool_artifacts", "runs", "operator", "brain")


def emitted_blobs(repo: Path, since: str) -> dict[str, tuple[str, str]]:
    """blob sha -> (path, first commit time) of every version of a
    non-journal emitted file committed at or after ``since``."""
    out = _git(repo, "log", f"--since={since}", "--reverse",
               "--format=C %cI", "--raw", "--no-abbrev", "--no-renames",
               "--", *HISTORY_PATHS)
    blobs: dict[str, tuple[str, str]] = {}
    when = ""
    for line in out.splitlines():
        if line.startswith("C "):
            when = line[2:].strip()
            continue
        if not line.startswith(":"):
            continue
        meta, _, path = line.partition("\t")
        parts = meta.split()
        if len(parts) < 5 or parts[4].startswith("D"):
            continue
        if _artifact_kind(path) is not None:
            blobs.setdefault(parts[3], (path, when))
    return blobs


def _cat_blobs(repo: Path, shas: Sequence[str]) -> Iterator[tuple[str, bytes]]:
    process = subprocess.Popen(
        ["git", "-C", str(repo), "cat-file", "--batch"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    assert process.stdin is not None and process.stdout is not None
    try:
        for sha in shas:
            process.stdin.write(f"{sha}\n".encode())
            process.stdin.flush()
            header = process.stdout.readline().split()
            if len(header) < 3 or header[1] == b"missing":
                continue
            size = int(header[2])
            data = process.stdout.read(size)
            process.stdout.read(1)
            yield sha, data
    finally:
        process.stdin.close()
        process.wait()


def scan_repository(repo: Path, since: str) -> dict[str, Any]:
    """Counts by record type over every journal record created at or after
    ``since`` and every version of the other emitted files committed at or
    after it. No values leave this function."""
    tallies: dict[str, Tally] = defaultdict(Tally)
    unreadable: Counter = Counter()
    from .integrity import journal_shard_paths, parse_journal_text

    for shard in journal_shard_paths(repo / "audit"):
        for record in parse_journal_text(
                shard, shard.read_text(encoding="utf-8")):
            if _at_or_after(record.get("created_at"), since):
                kind = journal_kind(record)
                tallies[kind].add(scan_document(kind, record))
    blobs = emitted_blobs(repo, since)
    seen_lines: set[bytes] = set()
    for sha, data in _cat_blobs(repo, sorted(blobs)):
        path, _ = blobs[sha]
        kind = _artifact_kind(path)
        assert kind is not None
        if kind in ("report", "thesis"):
            scan = scan_thesis_text if kind == "thesis" else scan_text
            tallies[kind].add(scan(data.decode("utf-8", "replace")))
            continue
        if path.endswith(".jsonl"):
            # Append-only logs: every version repeats the earlier lines,
            # so each distinct line is one record.
            for line in data.splitlines():
                key = hashlib.sha256(path.encode() + b"\0" + line).digest()
                if not line.strip() or key in seen_lines:
                    continue
                seen_lines.add(key)
                try:
                    tallies[kind].add(scan_document(kind, json.loads(line)))
                except ValueError:
                    unreadable[kind] += 1
            continue
        try:
            document = json.loads(data)
        except ValueError:
            unreadable[kind] += 1
            continue
        tallies[kind].add(scan_document(kind, document))
    by_kind = {kind: tallies[kind].as_dict() for kind in sorted(tallies)}
    return {
        "policy_version": POLICY_VERSION,
        "since": since,
        "by_record_type": by_kind,
        "unparseable": dict(sorted(unreadable.items())),
        "totals": {
            "units": sum(t.units for t in tallies.values()),
            "units_with_allowed_exceptions": sum(
                t.allowed_units for t in tallies.values()),
            "units_with_violations": sum(
                t.violating_units for t in tallies.values()),
        },
    }


def recipients_table() -> list[dict[str, Any]]:
    return [{
        "record_type": kind,
        "recipients": list(policy.recipients),
        "exceptions_authorized": policy.authorized,
        "exception_paths": len(policy.exceptions),
    } for kind, policy in sorted(POLICY.items())]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", type=Path, default=Path("."))
    parser.add_argument("--since", default=ENFORCED_FROM,
                        help="ISO timestamp; records before it are not "
                        "scanned (default: ENFORCED_FROM)")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if parse_iso_timestamp(args.since) is None:
        parser.error("--since must be an ISO timestamp")
    report = scan_repository(args.repo, args.since)
    if args.json:
        print(json.dumps(report, indent=1, sort_keys=True))
    else:
        print(f"privacy boundary policy v{POLICY_VERSION} since "
              f"{args.since}")
        for kind, row in report["by_record_type"].items():
            print(f"  {kind}: {row['units']} scanned, "
                  f"{row['units_with_allowed_exceptions']} with allowed "
                  f"exceptions, {row['units_with_violations']} violating")
            for name, count in row["violation_fields"].items():
                print(f"      {name}: {count}")
        totals = report["totals"]
        print(f"total: {totals['units']} scanned, "
              f"{totals['units_with_allowed_exceptions']} with allowed "
              f"exceptions, {totals['units_with_violations']} violating")
    return 1 if report["totals"]["units_with_violations"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
