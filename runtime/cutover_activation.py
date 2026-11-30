"""Cutover eligibility versus activation (#416, evolution rank 3).

docs/CUTOVER_ACTIVATION.md. Every effective-dated revision registered in
``REVISIONS`` keeps its code constant (``*_EFFECTIVE_AT`` / ``*_CUTOVER_AT``)
as the EARLIEST ELIGIBILITY, never as an automatic promotion. Whether it is
active is decided by one versioned, operator-owned record committed at
``operator/cutover_activation.json``. The host writes only
``host_staging/``, so it cannot alter this record.

Two kinds of revision:

  * ``gated``: active for a cycle only when the cycle's ``as_of`` is strictly
    after its eligibility AND inside an activation interval of the record.
    An activation must cite a recorded, passed natural canary (a real cycle
    whose ``as_of`` is after eligibility) and a passed rollback exercise,
    and follow a passed discrimination: recorded cases where the revision
    changes the admission outcome and a simulated rollback restores it (a
    canary on a run the revision does not touch passes with its
    enforcement missing; the discrimination does not). A rollback ends the
    interval: cycles whose ``as_of`` is after the
    rollback's ``effective_from`` get the code path that is live today (the
    last safe compatible behaviour), and mode ``wait`` also publishes a WAIT
    so the host stages nothing that depends on it.
  * ``protected``: a backstop that only adds a do-not-transmit or coverage
    flag, or enforces the privacy (permissions) boundary. It is active from
    its date regardless of the record; the record may hold canary entries
    for it (so a broken one is noticed) and nothing else. No record content
    can turn it off.

Any problem in the record (unreadable, unknown key or revision, an
activation without its canary, rollback exercise or discrimination, an
event for a protected
revision other than a canary, eligibility that disagrees with the code)
turns every gated revision off and leaves every protected one on: the
pre-revision path is always the safe side. Like every effective-dated gate,
the check reads the cycle's own ``as_of``, so re-admitting history that is
not finalized yet decides each cycle the same way on every pass.

Module-load imports are ``timestamps`` only: every cutover module imports
this one.
"""
from __future__ import annotations

from .profile_paths import profile_root as _profile_root

from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from functools import lru_cache
import importlib
import json
from pathlib import Path
from types import MappingProxyType
from typing import Any, Iterator, Mapping, Sequence

from .timestamps import parse_iso_timestamp

RECORD_PATH = Path("operator/cutover_activation.json")
SCHEMA_VERSION = 1
GATED = "gated"
PROTECTED = "protected"
CANARY = "canary"
ROLLBACK_EXERCISE = "rollback_exercise"
DISCRIMINATION = "discrimination"
ACTIVATE = "activate"
ROLLBACK = "rollback"
RESTORE_PRIOR = "restore_prior"
WAIT = "wait"
ROLLBACK_MODES = (RESTORE_PRIOR, WAIT)
PASSED = "passed"
FAILED = "failed"
RESULTS = (PASSED, FAILED)
EVENT_FIELDS = MappingProxyType({
    CANARY: frozenset({"event", "at", "evidence_id", "evidence_as_of",
                       "result", "detail"}),
    ROLLBACK_EXERCISE: frozenset({"event", "at", "evidence_id", "result",
                                  "detail"}),
    # ``result``: the cases change the admission outcome with the revision
    # active; ``rollback_reverses``: activated then rolled back, each
    # changed case is admitted exactly as with the revision off.
    DISCRIMINATION: frozenset({"event", "at", "evidence_ids", "result",
                               "rollback_reverses", "detail"}),
    ACTIVATE: frozenset({"event", "at", "effective_from", "canary",
                         "rollback_exercise"}),
    ROLLBACK: frozenset({"event", "at", "effective_from", "mode", "reason"}),
})
MAX_TEXT = 600
MAX_EVIDENCE_IDS = 20
MAX_EVIDENCE_ID = 200
# Activations recorded before an activation needed a discrimination
# (2026-10-30, PR #775). They stay valid; ``ops.cutover_activation status``
# counts each under ``activations_without_discrimination`` until a passed
# discrimination is recorded for its revision.
ACTIVATED_BEFORE_DISCRIMINATION = frozenset({
    ("thesis_required_sale", "2026-10-30T07:41:57Z"),
    ("manifest_best_effort", "2026-10-30T07:41:59Z"),
})


@dataclass(frozen=True)
class Revision:
    id: str
    module: str
    constant: str
    kind: str
    words: str
    protects: str = ""

    def eligible_at(self) -> str:
        """The code constant, read at call time (tests patch it)."""
        return str(getattr(importlib.import_module(self.module), self.constant))


# Every date-based revision eligible on or after 2026-10-29 that is not a
# protocol v2 template slice (those keep operator/protocol_switches.json and
# ops.protocol_canary, docs/PROTOCOL_V2.md).
REVISIONS: tuple[Revision, ...] = (
    Revision("operator_view_comparison", "runtime.operator_view_comparison",
             "OPERATOR_VIEW_COMPARISON_EFFECTIVE_AT", GATED,
             "operator-conditioned values are disclosed comparisons, not "
             "vetoes or ranking weights; thesis economics rank feasible "
             "rolls instead of soft strike and expiry preferences"),
    Revision("thesis_premise_observations", "runtime.thesis_premises",
             "PREMISE_OBSERVATIONS_EFFECTIVE_AT", GATED,
             "accept primary-filing observations of frozen adopted business "
             "premises; never accept them before activation"),
    Revision("outcome_lessons", "runtime.lessons",
             "OUTCOME_LESSONS_EFFECTIVE_AT", GATED,
             "adverse-outcome reviews are asked and lesson cause/reviews "
             "fields are kept"),
    Revision("evaluation_records", "runtime.evaluation_records",
             "EVALUATION_RECORDS_EFFECTIVE_AT", GATED,
             "a frozen evaluation record is written for each full cycle"),
    Revision("instruction_run_leniency", "runtime.instruction_run_leniency",
             "INSTRUCTION_RUN_LENIENCY_EFFECTIVE_AT", GATED,
             "a verified instruction run is not refused for host-inserted "
             "stages or a same-combo negative roll limit"),
    Revision("miss_scoring", "runtime.miss_scoring_cutover",
             "MISS_SCORING_EFFECTIVE_AT", GATED,
             "a goal or forecast past its deadline is scored missed, never "
             "invalidated"),
    Revision("reopen_links", "runtime.reopen_link_cutover",
             "REOPEN_LINK_EFFECTIVE_AT", GATED,
             "any opportunity update may carry reopens_event_id"),
    Revision("instruction_evidence", "runtime.instruction_evidence_cutover",
             "INSTRUCTION_EVIDENCE_CUTOVER_AT", GATED,
             "an invalid instruction follow-up row is mapped or dropped with "
             "a warning instead of refusing"),
    Revision("thesis_required_sale", "runtime.thesis_required_sale",
             "THESIS_REQUIRED_SALE_EFFECTIVE_AT", GATED,
             "a new sale (SELL_TO_OPEN) refuses unless "
             "decision.thesis_version_id cites a current thesis version "
             "recorded before the run"),
    Revision("manifest_best_effort", "runtime.manifest_best_effort_cutover",
             "MANIFEST_BEST_EFFORT_EFFECTIVE_AT", GATED,
             "a tool_manifest_report the Mac cannot use is dropped with a "
             "warning and the last accepted inventory carried, never "
             "refused"),
    Revision("instruction_binding", "runtime.instruction_binding_cutover",
             "INSTRUCTION_BINDING_CUTOVER_AT", GATED,
             "a submitted or executed follow-up row must bind to this "
             "cycle's own account read"),
    Revision("instruction_fill_allocation",
             "runtime.instruction_fill_allocation_cutover",
             "INSTRUCTION_FILL_ALLOCATION_EFFECTIVE_AT", GATED,
             "each broker fill, including combo legs, belongs to at most "
             "one instruction epoch; ambiguous or repeated claims are "
             "dropped with a warning"),
    Revision("memory_citations", "runtime.memory_packets",
             "MEMORY_CITATIONS_EFFECTIVE_AT", GATED,
             "unknown cited memory ids are dropped with a warning"),
    Revision("belief_updates", "runtime.belief_updates",
             "BELIEF_UPDATES_EFFECTIVE_AT", GATED,
             "belief_updates rows are recorded and their problems warned"),
    Revision("admission_repair", "runtime.admission_repair_cutover",
             "ADMISSION_REPAIR_EFFECTIVE_AT", GATED,
             "repairable opportunity, forecast and research rows are "
             "repaired instead of dropped"),
    Revision("candidate_agenda_delta", "runtime.candidate_agenda_cutover",
             "CANDIDATE_AGENDA_DELTA_EFFECTIVE_AT", GATED,
             "a present research agenda covers only questions considered "
             "this run; untouched questions remain in the ledger"),
    Revision("self_set_goals", "runtime.self_set_goals",
             "SELF_SET_GOALS_EFFECTIVE_AT", GATED,
             "goals are self-set and Mac-graded under the goal duty"),
    Revision("quarantine_targets", "runtime.quarantine_target_cutover",
             "QUARANTINE_TARGET_EFFECTIVE_AT", GATED,
             "a quality code naming its row by id drops that row"),
    Revision("held_quantity_text", "runtime.held_quantity_cutover",
             "HELD_QUANTITY_TEXT_EFFECTIVE_AT", GATED,
             "an operator's held quantity or account value in host text is "
             "replaced with [held quantity] or [account value] at "
             "admission, never refused"),
    Revision("thesis_company_figures", "runtime.thesis_text_cutover",
             "THESIS_COMPANY_FIGURES_EFFECTIVE_AT", GATED,
             "a thesis text citing a company's own figures (its cash "
             "balance, unrealized losses, cost basis) is kept; only the "
             "operator's account data is dropped as private text"),
    Revision("instruction_delete_evidence",
             "runtime.instruction_delete_evidence_cutover",
             "INSTRUCTION_DELETE_EVIDENCE_EFFECTIVE_AT", GATED,
             "a host deletion row is explicit when its evidence names the "
             "delete under the connector's own tool name, or the cycle's own "
             "delete is followed by a read without the instruction"),
    Revision("roll_against_mac_verdict", "runtime.roll_verdict_gate",
             "ROLL_VERDICT_EFFECTIVE_AT", GATED,
             "a staged roll refuses unless the Mac's roll valuation under "
             "the current thesis puts it ahead of keep, close and "
             "assignment"),
    Revision("forecast_source_invalid", "runtime.forecast_sources",
             "FORECAST_SOURCE_INVALID_EFFECTIVE_AT", GATED,
             "a forecast_outcomes row {forecast_id, source_invalid "
             "(period_mismatch | url_unretrievable | pseudo_reference), "
             "tool_call_id (this run's read of the frozen stable_ref), "
             "evidence} records the forecast unresolvable, neither hit nor "
             "miss, when its reason agrees with the evidence: the Mac's own "
             "period_mismatch or pseudo_reference, or a failed read of the "
             "frozen URL at or after target_at with no successful read in "
             "the run; a new forecast whose frozen source cannot resolve it "
             "is refused"),
    Revision("put_cash_coverage", "runtime.put_cash_coverage_cutover",
             "PUT_CASH_COVERAGE_CUTOVER_AT", PROTECTED,
             "a new short put the cash check does not cover is flagged "
             "do-not-transmit", protects="coverage_checks"),
    Revision("call_coverage", "runtime.call_coverage",
             "CALL_COVERAGE_CUTOVER_AT", PROTECTED,
             "a new short call the shares do not cover is flagged "
             "do-not-transmit", protects="coverage_checks"),
    Revision("buy_to_open", "runtime.buy_to_open_cutover",
             "BUY_TO_OPEN_CUTOVER_AT", PROTECTED,
             "an option bought to open is flagged do-not-transmit",
             protects="no_transmit_boundary"),
    Revision("account_data", "runtime.account_data_cutover",
             "ACCOUNT_DATA_CUTOVER_AT", PROTECTED,
             "private account data outside the allowed fields refuses the "
             "cycle", protects="permissions"),
    Revision("thesis_record_refusal", "runtime.thesis_record_refusal",
             "THESIS_RECORD_REFUSAL_EFFECTIVE_AT", GATED,
             "a thesis update that cannot be recorded, or a thesis draft "
             "review row that is ignored, refuses so the host retries that "
             "thesis instead of the run being accepted without it"),
)
REVISIONS_BY_ID: Mapping[str, Revision] = MappingProxyType(
    {revision.id: revision for revision in REVISIONS})

# What no rollback may disable. Each is checked by
# ``protected_invariant_probes`` under the record actually in force.
PROTECTED_INVARIANTS: Mapping[str, str] = MappingProxyType({
    "coverage_checks": (
        "put cash coverage and call coverage backstops flag every new short "
        "put or call the book does not cover (put_cash_coverage, "
        "call_coverage)"),
    "no_transmit_boundary": (
        "the runtime never transmits: live order submission refuses and "
        "buy-to-open drafts are flagged do-not-transmit (buy_to_open)"),
    "permissions": (
        "credentials and private account data refuse (account_data); the "
        "host writes only host_staging/ and cannot edit operator/"),
    "evidence_integrity": (
        "strict-core INTEGRITY codes (account attestation, snapshot "
        "authority, order and instruction mutation safety) still refuse"),
})


# ------------------------------------------------------------------ helpers

def _instant(value: Any) -> datetime | None:
    parsed = value if isinstance(value, datetime) else (
        parse_iso_timestamp(value) if isinstance(value, str) else None)
    if not isinstance(parsed, datetime) or parsed.tzinfo is None or (
            parsed.utcoffset() is None):
        return None
    return parsed.astimezone(timezone.utc)


def iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def revision(revision_id: str) -> Revision:
    try:
        return REVISIONS_BY_ID[revision_id]
    except KeyError:
        raise ValueError(f"unknown cutover revision: {revision_id}") from None


# ------------------------------------------------------------------ state

@dataclass(frozen=True)
class ActivationState:
    """The parsed record: activation intervals per gated revision."""

    intervals: Mapping[str, tuple[tuple[datetime, datetime | None], ...]] = (
        field(default_factory=dict))
    waits: Mapping[str, tuple[datetime, str]] = field(default_factory=dict)
    problems: tuple[str, ...] = ()
    record_version: int | None = None
    every_eligible_active: bool = False

    def interval_active(self, revision_id: str, observed: datetime) -> bool:
        if self.every_eligible_active:
            return True
        if self.problems:
            return False
        return any(
            start < observed and (end is None or observed <= end)
            for start, end in self.intervals.get(revision_id, ())
        )


EMPTY_STATE = ActivationState()
# The pre-rank-3 semantics (every revision active from its date): the unit
# tests' default (conftest.py) and revision_status's eligibility check. No
# record content can produce it.
EVERY_ELIGIBLE_ACTIVE = ActivationState(every_eligible_active=True)


class _Override:
    state: ActivationState | None = None


@contextmanager
def state_override(state: ActivationState | None) -> Iterator[None]:
    """Decide gated revisions from ``state`` instead of the record, in this
    process, for the duration (tests and read-only shadow admission)."""
    previous = _Override.state
    _Override.state = state
    try:
        yield
    finally:
        _Override.state = previous


def validate_record(data: Any) -> tuple[list[str], ActivationState]:
    """Problems with a record and the state it describes (no intervals when
    there is any problem). Each ``eligible_at`` must equal its code constant."""
    if not isinstance(data, Mapping) or set(data) != {
            "schema_version", "record_version", "revisions"}:
        return ["schema_invalid"], EMPTY_STATE
    if type(data["schema_version"]) is not int or (
            data["schema_version"] != SCHEMA_VERSION):
        return ["schema_version_invalid"], EMPTY_STATE
    record_version = data["record_version"]
    if type(record_version) is not int or record_version < 1:
        return ["record_version_invalid"], EMPTY_STATE
    revisions = data["revisions"]
    if not isinstance(revisions, Mapping):
        return ["revisions_not_object"], EMPTY_STATE
    problems: list[str] = []
    intervals: dict[str, list[list[Any]]] = {}
    waits: dict[str, tuple[datetime, str]] = {}
    for revision_id, entry in revisions.items():
        rev = REVISIONS_BY_ID.get(revision_id)
        if rev is None:
            problems.append(f"unknown_revision:{revision_id}")
            continue
        if not isinstance(entry, Mapping) or set(entry) != {
                "eligible_at", "events"}:
            problems.append(f"entry_invalid:{revision_id}")
            continue
        eligible = _instant(entry["eligible_at"])
        if eligible is None:
            problems.append(f"eligible_at_invalid:{revision_id}")
            continue
        if eligible != _instant(rev.eligible_at()):
            problems.append(f"eligible_at_mismatch:{revision_id}")
        events = entry["events"]
        if not isinstance(events, list):
            problems.append(f"events_not_list:{revision_id}")
            continue
        problems.extend(_event_problems(rev, eligible, events, intervals, waits))
    if problems:
        return problems, ActivationState(
            problems=tuple(problems), record_version=record_version)
    return [], ActivationState(
        intervals={key: tuple((start, end) for start, end in value)
                   for key, value in intervals.items()},
        waits=waits, record_version=record_version,
    )


def _event_problems(
    rev: Revision, eligible: datetime, events: Sequence[Any],
    intervals: dict[str, list[list[Any]]],
    waits: dict[str, tuple[datetime, str]],
) -> list[str]:
    problems: list[str] = []
    passed: dict[str, dict[str, datetime]] = {CANARY: {}, ROLLBACK_EXERCISE: {}}
    # The latest discrimination so far: passed and reversed by a rollback.
    discriminated = False
    last_at: datetime | None = None
    open_interval: list[Any] | None = None
    rid = rev.id
    for index, event in enumerate(events):
        where = f"{rid}:{index}"
        kind = event.get("event") if isinstance(event, Mapping) else None
        if kind not in EVENT_FIELDS or set(event) != EVENT_FIELDS[kind]:
            problems.append(f"event_invalid:{where}")
            continue
        if rev.kind == PROTECTED and kind != CANARY:
            problems.append(f"protected_not_controllable:{where}")
            continue
        at = _instant(event["at"])
        if at is None:
            problems.append(f"event_at_invalid:{where}")
            continue
        if last_at is not None and at < last_at:
            problems.append(f"events_out_of_order:{where}")
        last_at = at
        if kind == DISCRIMINATION:
            ids = event["evidence_ids"]
            if not isinstance(ids, list) or not (
                    1 <= len(ids) <= MAX_EVIDENCE_IDS) or not all(
                    _text(item) and len(item) <= MAX_EVIDENCE_ID
                    for item in ids) or event["result"] not in RESULTS or (
                    event["rollback_reverses"] not in RESULTS) or (
                    not isinstance(event["detail"], str)
                    or len(event["detail"]) > MAX_TEXT):
                problems.append(f"discrimination_invalid:{where}")
                continue
            discriminated = (event["result"] == PASSED
                             and event["rollback_reverses"] == PASSED)
            continue
        if kind in (CANARY, ROLLBACK_EXERCISE):
            evidence_id = _text(event["evidence_id"])
            if not evidence_id or event["result"] not in RESULTS or (
                    not isinstance(event["detail"], str)
                    or len(event["detail"]) > MAX_TEXT):
                problems.append(f"{kind}_invalid:{where}")
                continue
            if kind == CANARY:
                observed = _instant(event["evidence_as_of"])
                if observed is None or not observed > eligible:
                    problems.append(f"canary_before_eligibility:{where}")
                    continue
                if observed > at:
                    problems.append(f"canary_after_record:{where}")
                    continue
            if event["result"] == PASSED:
                passed[kind][evidence_id] = at
            continue
        effective_from = _instant(event["effective_from"])
        # Never backdated: a backdated change would re-decide cycles that
        # were already admitted under the earlier rule.
        if effective_from is None or effective_from < at:
            problems.append(f"effective_from_invalid:{where}")
            continue
        if kind == ACTIVATE:
            canary = _text(event["canary"])
            exercise = _text(event["rollback_exercise"])
            if canary not in passed[CANARY]:
                problems.append(f"activation_without_canary:{where}")
            elif exercise not in passed[ROLLBACK_EXERCISE]:
                problems.append(f"activation_without_rollback_exercise:{where}")
            elif not discriminated and (
                    rid, iso(at)) not in ACTIVATED_BEFORE_DISCRIMINATION:
                problems.append(f"activation_without_discrimination:{where}")
            elif open_interval is not None:
                problems.append(f"already_active:{where}")
            elif effective_from < passed[CANARY][canary]:
                problems.append(f"activation_before_canary:{where}")
            else:
                open_interval = [effective_from, None]
                intervals.setdefault(rid, []).append(open_interval)
                waits.pop(rid, None)
            continue
        mode, reason = event["mode"], _text(event["reason"])
        if open_interval is None:
            problems.append(f"rollback_not_active:{where}")
        elif mode not in ROLLBACK_MODES or not reason or len(reason) > MAX_TEXT:
            problems.append(f"rollback_invalid:{where}")
        elif effective_from < open_interval[0]:
            problems.append(f"rollback_before_activation:{where}")
        else:
            open_interval[1] = effective_from
            open_interval = None
            if mode == WAIT:
                waits[rid] = (effective_from, reason)
    return problems


def load_record(path: Path) -> tuple[Any, list[str]]:
    try:
        return json.loads(path.read_text(encoding="utf-8")), []
    except FileNotFoundError:
        return None, ["missing"]
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        return None, [f"unreadable:{type(error).__name__}"]


@lru_cache(maxsize=8)
def _cached_state(path: str, _mtime_ns: int, _size: int) -> ActivationState:
    data, problems = load_record(Path(path))
    if problems:
        return ActivationState(problems=tuple(problems))
    return validate_record(data)[1]


def current_state(profile_root: Path | str | None = None) -> ActivationState:
    """The record in force for ``profile_root`` (default: the attached
    profile). A missing record
    activates nothing and is not a problem."""
    if _Override.state is not None:
        return _Override.state
    path = (Path(profile_root) if profile_root is not None
            else _profile_root()) / RECORD_PATH
    try:
        stat = path.stat()
    except FileNotFoundError:
        return EMPTY_STATE
    except OSError as error:
        return ActivationState(problems=(f"unreadable:{type(error).__name__}",))
    return _cached_state(str(path.resolve()), stat.st_mtime_ns, stat.st_size)


# ------------------------------------------------------------------ gate

def revision_active(
    revision_id: str, observed: Any, eligible: Any = None, *,
    profile_root: Path | str | None = None,
    state: ActivationState | None = None,
) -> bool:
    """True when ``observed`` (a cycle's ``as_of``, or the wall clock for a
    template) is strictly after the revision's eligibility and the revision
    is active then. ``eligible`` is the caller's module constant (read at
    call time so tests can patch it); None reads the registered constant.
    A missing, unparseable or naive instant stays on the pre-cutover side.
    """
    rev = revision(revision_id)
    observed_at = _instant(observed)
    eligible_at = _instant(rev.eligible_at() if eligible is None else eligible)
    if observed_at is None or eligible_at is None or not observed_at > eligible_at:
        return False
    if rev.kind == PROTECTED:
        return True
    state = current_state(profile_root) if state is None else state
    return state.interval_active(rev.id, observed_at)


# ------------------------------------------------------------------ views

def revision_status(
    revision_id: str, now: datetime, state: ActivationState,
) -> str:
    """``not_eligible``, ``active``, ``eligible_not_active``, ``wait`` or
    ``rolled_back`` (gated, after a restore_prior rollback)."""
    rev = revision(revision_id)
    if not revision_active(rev.id, now, state=EVERY_ELIGIBLE_ACTIVE):
        return "not_eligible"
    if revision_active(rev.id, now, state=state):
        return "active"
    if rev.id in state.waits and not state.problems:
        return WAIT
    if state.intervals.get(rev.id) and not state.problems:
        return "rolled_back"
    return "eligible_not_active"


HOST_RULE = (
    "A rule change dated 'for cycles after <date>' applies only when it is "
    "listed under active here; eligible_not_active and rolled_back mean the "
    "earlier rule still holds. A wait entry means: stage nothing that "
    "depends on that change until it is listed active again.")


def host_view(
    now: datetime, profile_root: Path | str | None = None, *,
    words: bool = True,
) -> dict[str, Any]:
    """FEEDBACK (``words``) or compact NEXT_RUN view of the revisions past
    their date; NEXT_RUN names an active one by id and date only. Words
    only: no account data."""
    state = current_state(profile_root)
    view: dict[str, Any] = {"active": [], "eligible_not_active": [], "wait": []}
    for rev in REVISIONS:
        status = revision_status(rev.id, now, state)
        if status == "not_eligible":
            continue
        bucket = {"active": "active", WAIT: "wait"}.get(
            status, "eligible_not_active")
        name = f"{rev.id} (after {rev.eligible_at()[:10]})"
        if not words and bucket == "active":
            view[bucket].append(name)
            continue
        line = f"{name}: {rev.words}"
        if rev.kind == PROTECTED and words:
            line += " (protected: on from its date, never rolled back)"
        if status == WAIT:
            line += f"; WAIT: {state.waits[rev.id][1]}"
        view[bucket].append(line)
    if words:
        view["rule"] = HOST_RULE
        if state.problems:
            view["record_problems"] = list(state.problems)[:5]
    return view


def protected_invariant_probes(
    profile_root: Path | str | None = None,
) -> dict[str, bool]:
    """Each protected invariant, checked through the real code under the
    record in force: True means intact."""
    from .account_data_cutover import account_data_cutover_applies
    from .admission_policy import classify_error
    from .buy_to_open_cutover import buy_to_open_cutover_applies
    from .call_coverage import call_coverage_cutover_applies
    from .put_cash_coverage_cutover import put_cash_coverage_cutover_applies

    def after(revision_id: str) -> dict[str, str]:
        eligible = _instant(revision(revision_id).eligible_at())
        return {"as_of": iso(eligible + timedelta(seconds=1))}

    state = current_state(profile_root)
    with state_override(state):
        return {
            "coverage_checks": (
                put_cash_coverage_cutover_applies(after("put_cash_coverage"))
                and call_coverage_cutover_applies(after("call_coverage"))),
            "no_transmit_boundary": (
                buy_to_open_cutover_applies(after("buy_to_open"))
                and classify_error("live_order_submission_forbidden")
                == "integrity"),
            "permissions": (
                account_data_cutover_applies(after("account_data"))
                and classify_error("private_account_data_published:"
                                   "account_id:/x") == "integrity"
                and classify_error("research_credential_unredacted")
                == "integrity"
                and not RECORD_PATH.as_posix().startswith("host_staging/")),
            "evidence_integrity": all(
                classify_error(code) == "integrity" for code in (
                    "account_attestation_invalid", "missing_snapshot",
                    "source_must_be_ibkr", "order_instruction_invalid")),
        }


def discrimination_in_force(events: Sequence[Any]) -> bool:
    """True when the latest discrimination event in ``events`` passed and
    its rollback reversed it (``ops.cutover_activation status``)."""
    latest = [event for event in events if isinstance(event, Mapping)
              and event.get("event") == DISCRIMINATION]
    return bool(latest) and latest[-1].get("result") == PASSED and (
        latest[-1].get("rollback_reverses") == PASSED)


__all__ = [
    "ACTIVATE", "ACTIVATED_BEFORE_DISCRIMINATION", "CANARY", "DISCRIMINATION",
    "EMPTY_STATE", "EVERY_ELIGIBLE_ACTIVE", "GATED",
    "HOST_RULE", "PROTECTED", "PROTECTED_INVARIANTS", "RECORD_PATH",
    "REVISIONS", "REVISIONS_BY_ID", "ROLLBACK", "ROLLBACK_EXERCISE",
    "ActivationState", "Revision", "current_state", "host_view",
    "protected_invariant_probes", "revision", "revision_active",
    "discrimination_in_force", "revision_status", "state_override",
    "validate_record",
]
