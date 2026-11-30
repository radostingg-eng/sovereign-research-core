"""The exact instruction chain: one epoch key, real creators, pending effects.

Evolution review 2026-10-28, rank 4 (stage 4 finding A7, repair R11). The
read side attached the QWK/QQY roll combos 102-104 to a QZJ/QWJJ research
cycle: their creating runs (qwkroll3, qqyroll4, qwkroll5) were refused at
intake, so the first accepted cycle that listed them, and a host follow-up
row that named a nearby cycle, stood in for the creator. This module is the
existing path's missing join, not a new store. Read side only: admission
does not call it, so no admission outcome changes.

* ``InstructionEpoch``: account scope, IBKR instruction id, contract (legs,
  exchange suffixes dropped, combo legs sorted) and creation epoch
  (``book_events.instruction_epoch`` of IBKR's creation_time). IBKR reuses
  ids, so every join here (decision cards, lifecycle rows, reservations,
  fills) needs the id and the creation epoch to agree, and the contract and
  account scope wherever both sides carry them. A missing creation time is
  never an identity.
* ``candidate_effects``: what one host candidate did to IBKR's saved
  instructions, from its own ``order_instruction_activity``: each create
  with its read-back (a later get in the same candidate listing the id
  with compatible terms gives the creation time), each delete with the
  read before it, the read back after it and the reason the evidence
  supports. Accepted, refused (``host_staging/rejected/``) and pending
  (top-level ``host_staging/*.json``) candidates all count: a refused or
  unpublished candidate still changed IBKR.
* ``resolve_creator``: the candidate that created an epoch. An accepted
  journal create wins (its ``recovered_from_cycle`` when it recovered
  another run's create); else the one archived candidate whose read-back
  create has the exact epoch. Two different cycles claiming the same epoch
  are ``ambiguous``; none is ``unresolved``. Neither is ever replaced by a
  nearby research cycle.
* ``destructive_finding``: a delete is grounded only with an exact read of
  the instruction before it (one listed row for the id, with a creation
  time), a read back that no longer lists it, and a reason from broker or
  portfolio evidence (a combo created in the same run with exactly the
  deleted legs, a B8 expiry decision, an identical duplicate draft). It
  says so in one phone-readable sentence. An uncertain identity is a
  finding, never evidence of what was deleted.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, NamedTuple, Sequence

from .book_events import instruction_epoch
from .timestamps import parse_iso_timestamp

ACCEPTED, REFUSED, PENDING = "accepted", "refused", "pending"
UNRESOLVED, AMBIGUOUS = "unresolved", "ambiguous"
PROFILE_SCOPE = "profile"
CREATE_OPERATIONS = frozenset({"create", "recovered_create"})
# A creating run starts before its create and stages after it; archives
# outside this window around an epoch's creation time cannot be its creator.
CREATOR_WINDOW_BEFORE = timedelta(hours=6)
CREATOR_WINDOW_AFTER = timedelta(hours=1)
# IBKR keeps a saved instruction for a week: an older candidate's create
# cannot still be a live draft.
PENDING_LOOKBACK = timedelta(days=8)
GROUNDED_REASONS = ("replaced_by_combo", "expiry_decision", "duplicate_of")
_ID_FIELDS = ("id", "instruction_id", "order_instruction_id", "order_id",
              "orderId")
_ACCOUNT_FIELDS = ("account", "account_id", "acct_id", "accountId")
_SINGLE = re.compile(r"([1-9]\d*)(?:@[^@\s/,;]+)?")
_COMBO_PART = re.compile(r"([1-9]\d*)(?:@[^@\s/,;]+)?/(-?[1-9]\d*)")
_CYCLE_START = re.compile(r"^cycle-(\d{8}T\d{6})", re.IGNORECASE)
_EXPIRY_DELETE_WORDS = frozenset({
    "delete", "deleted", "delete_expired", "replace", "replaced",
    "recreate", "cancel",
})


class InstructionEpoch(NamedTuple):
    account_scope: str
    instruction_id: str
    contract: str | None
    creation_epoch: str | None


def _text(value: Any) -> str:
    if isinstance(value, bool) or value is None:
        return ""
    if isinstance(value, (int, float)):
        return str(value)
    return value.strip() if isinstance(value, str) else ""


def _aware(value: Any) -> datetime | None:
    parsed = value if isinstance(value, datetime) else parse_iso_timestamp(
        value)
    if parsed is None or parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        return abs(float(value))
    except (TypeError, ValueError):
        return None


def _mappings(value: Any) -> list[Mapping[str, Any]]:
    return [row for row in value if isinstance(row, Mapping)] if isinstance(
        value, list) else []


def account_scope(*sources: Any) -> str:
    """``profile`` (this executor profile's one IBKR session) unless a
    source names an account, then a short digest of it: no account number
    ever leaves this function."""
    for source in sources:
        if not isinstance(source, Mapping):
            continue
        for field in _ACCOUNT_FIELDS:
            value = _text(source.get(field))
            if value:
                digest = hashlib.sha256(value.encode("utf-8")).hexdigest()
                return f"account:{digest[:12]}"
    return PROFILE_SCOPE


def contract_identity(value: Any) -> str | None:
    """``<conid>`` for one contract, ``0;;;<conid>/<ratio>,...`` (legs
    sorted, exchanges dropped) for an IBKR combo, else None."""
    raw = str(value) if isinstance(value, int) and not isinstance(
        value, bool) else _text(value)
    single = _SINGLE.fullmatch(raw)
    if single:
        return single.group(1)
    if not raw.startswith("0;;;"):
        return None
    parts = [_COMBO_PART.fullmatch(part.strip()) for part in raw[4:].split(",")]
    if len(parts) < 2 or not all(parts):
        return None
    legs = sorted((part.group(1), int(part.group(2))) for part in parts)
    return "0;;;" + ",".join(f"{conid}/{ratio}" for conid, ratio in legs)


def contract_conids(identity: Any) -> frozenset[str] | None:
    """The conids an instruction trades (every leg of a combo)."""
    normalized = contract_identity(identity)
    if normalized is None:
        return None
    if not normalized.startswith("0;;;"):
        return frozenset({normalized})
    return frozenset(part.split("/")[0] for part in normalized[4:].split(","))


def _terms_contract(terms: Mapping[str, Any]) -> str | None:
    for field in ("contract_id_ex", "contract", "contract_id", "conid"):
        identity = contract_identity(terms.get(field))
        if identity:
            return identity
    return None


def epoch_of(instruction_id: Any, creation_time: Any, contract: Any = None,
             *, scope: str = PROFILE_SCOPE) -> InstructionEpoch:
    return InstructionEpoch(
        scope, _text(instruction_id), contract_identity(contract),
        instruction_epoch(creation_time))


def same_instruction(left: InstructionEpoch, right: InstructionEpoch) -> bool:
    """One IBKR instruction: same scope, id and exact creation epoch, and
    the same contract wherever both name one."""
    return bool(
        left.instruction_id and left.creation_epoch
        and left.account_scope == right.account_scope
        and left.instruction_id == right.instruction_id
        and left.creation_epoch == right.creation_epoch
        and (left.contract is None or right.contract is None
             or left.contract == right.contract))


def _row_id(row: Mapping[str, Any]) -> str:
    for field in _ID_FIELDS:
        value = _text(row.get(field))
        if value:
            return value
    return ""


def _listing(result: Any) -> list[Mapping[str, Any]] | None:
    if isinstance(result, list):
        return _mappings(result)
    if isinstance(result, Mapping):
        for field in ("instructions", "order_instructions"):
            if isinstance(result.get(field), list):
                return _mappings(result[field])
    return None


def _compatible(row: Mapping[str, Any], *, contract: str | None,
                side: str, quantity: float | None) -> bool:
    listed = _terms_contract(row)
    listed_side = _text(row.get("side")).upper()
    listed_quantity = _number(row.get("quantity"))
    return not (
        (contract and listed and contract != listed)
        or (side and listed_side and side != listed_side)
        or (quantity is not None and listed_quantity is not None
            and quantity != listed_quantity))


def _create_id(row: Mapping[str, Any]) -> str:
    result = row.get("result")
    return (_text(row.get("instruction_id"))
            or (_row_id(result) if isinstance(result, Mapping) else ""))


def candidate_effects(
    data: Any, *, status: str, source: str, cycle_id: str | None = None,
) -> dict[str, Any]:
    """Creates and deletes one candidate made, in activity order (module
    docstring). Its top-level ``order_instructions`` listing counts as a
    final read."""
    data = data if isinstance(data, Mapping) else {}
    cycle_id = _text(cycle_id) or _text(data.get("cycle_id"))
    activity = _mappings(data.get("order_instruction_activity"))
    reads: list[tuple[int, list[Mapping[str, Any]]]] = []
    for index, row in enumerate(activity):
        if _text(row.get("operation")).lower() == "get":
            rows = _listing(row.get("result"))
            if rows is not None:
                reads.append((index, rows))
    final = _listing(data.get("order_instructions"))
    if final is not None:
        reads.append((len(activity), final))
    snapshot = data.get("snapshot")
    scope = account_scope(snapshot if isinstance(snapshot, Mapping) else None)
    creates: list[dict[str, Any]] = []
    for index, row in enumerate(activity):
        if _text(row.get("operation")).lower() not in CREATE_OPERATIONS:
            continue
        request = row.get("request")
        request = request if isinstance(request, Mapping) else {}
        instruction_id = _create_id(row)
        contract = _terms_contract(request)
        side = _text(request.get("side")).upper()
        quantity = _number(request.get("quantity"))
        listed = next((
            item for position, rows in reads if position > index
            for item in rows
            if instruction_id and _row_id(item) == instruction_id
            and _text(item.get("creation_time") or item.get("created_at"))
            and _compatible(item, contract=contract, side=side,
                            quantity=quantity)), None)
        listed = listed or {}
        created = _text(listed.get("creation_time")
                        or listed.get("created_at")) or None
        contract = contract or _terms_contract(listed)
        creates.append({
            "index": index, "instruction_id": instruction_id or None,
            "epoch": epoch_of(instruction_id, created, contract, scope=scope),
            "creation_time": created, "read_back": created is not None,
            "contract": contract, "side": side or _text(
                listed.get("side")).upper() or None,
            "quantity": quantity if quantity is not None else _number(
                listed.get("quantity")),
            "symbol": (_text(listed.get("symbol"))
                       or _text(request.get("symbol"))).upper() or None,
            "expiration": _text(listed.get("expiration")) or None,
        })
    deletes = []
    for index, row in enumerate(activity):
        if _text(row.get("operation")).lower() != "delete":
            continue
        request = row.get("request")
        request = request if isinstance(request, Mapping) else {}
        instruction_id = _text(row.get("instruction_id")) or _row_id(request)
        before = next((rows for position, rows in reversed(reads)
                       if position < index), None)
        after = next((rows for position, rows in reads
                      if position > index), None)
        deletes.append(_delete_effect(
            data, instruction_id, before=before, after=after,
            creates=creates, scope=scope, index=index))
    return {
        "cycle_id": cycle_id or None, "status": status, "source": source,
        "started": cycle_start(cycle_id),
        "scope": scope, "creates": creates, "deletes": deletes,
        "lifecycle_reports": _lifecycle_reports(data),
    }


def _delete_effect(
    data: Mapping[str, Any], instruction_id: str, *,
    before: Sequence[Mapping[str, Any]] | None,
    after: Sequence[Mapping[str, Any]] | None,
    creates: Sequence[Mapping[str, Any]], scope: str, index: int,
) -> dict[str, Any]:
    matches = [row for row in before or () if _row_id(row) == instruction_id]
    exact = (len(matches) == 1 and bool(_text(
        matches[0].get("creation_time") or matches[0].get("created_at"))))
    prior = matches[0] if exact else {}
    epoch = epoch_of(instruction_id, prior.get("creation_time")
                     or prior.get("created_at"), _terms_contract(prior),
                     scope=scope) if exact else None
    if after is None:
        read_back = "missing"
    elif any(_row_id(row) == instruction_id for row in after):
        read_back = "still_listed"
    else:
        read_back = "absent"
    reason, ref = _delete_reason(data, instruction_id, prior, before or (),
                                 creates)
    return {
        "index": index, "instruction_id": instruction_id or None,
        "epoch": epoch,
        "before": ("exact" if exact else "missing" if not matches
                   else "uncertain"),
        "read_back": read_back, "reason": reason, "reason_ref": ref,
        "grounded": bool(exact and read_back == "absent"
                         and reason in GROUNDED_REASONS),
    }


def _delete_reason(
    data: Mapping[str, Any], instruction_id: str, prior: Mapping[str, Any],
    before: Sequence[Mapping[str, Any]],
    creates: Sequence[Mapping[str, Any]],
) -> tuple[str, str | None]:
    """The broker or portfolio evidence a delete rests on, else ``none``.
    Free-text intent (a web page, a plan) is not a reason here."""
    legs = contract_conids(_terms_contract(prior)) if prior else None
    if legs:
        for create in creates:
            combo = contract_conids(create["contract"])
            if (create["read_back"] and combo and len(combo) >= 2
                    and legs <= combo):
                return "replaced_by_combo", create["instruction_id"]
    for row in _mappings(data.get("instruction_expiry_decisions")):
        decision = _text(row.get("decision")).lower()
        if _text(row.get("instruction_id")) == instruction_id and (
                decision in _EXPIRY_DELETE_WORDS):
            return "expiry_decision", decision
    if prior:
        contract = _terms_contract(prior)
        for row in before:
            other = _row_id(row)
            if (other and other != instruction_id and contract
                    and _terms_contract(row) == contract
                    and _text(row.get("side")).upper()
                    == _text(prior.get("side")).upper()
                    and _number(row.get("quantity"))
                    == _number(prior.get("quantity"))):
                return "duplicate_of", other
    return "none", None


def _lifecycle_reports(data: Mapping[str, Any]) -> list[dict[str, str]]:
    """The candidate's own follow-up rows: (instruction id, to_state). For
    a refused candidate they are observations nobody admitted, kept apart
    from the card's broker state."""
    reports = []
    for row in _mappings(data.get("instruction_lifecycle_updates")):
        metadata = row.get("metadata")
        metadata = metadata if isinstance(metadata, Mapping) else {}
        instruction_id = _text(metadata.get("ibkr_instruction_id")
                               or row.get("instruction_id"))
        to_state = _text(row.get("to_state")).lower()
        if instruction_id and to_state:
            reports.append({"instruction_id": instruction_id,
                            "to_state": to_state})
    return reports


def cycle_start(name: Any) -> datetime | None:
    """The run start a ``cycle-YYYYMMDDTHHMMSS...`` id or filename encodes."""
    match = _CYCLE_START.match(_text(name))
    if not match:
        return None
    try:
        return datetime.strptime(match.group(1).upper(),
                                 "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


class CandidateArchives:
    """Accepted (``host_staging/accepted_sources/``), refused
    (``host_staging/rejected/``) and pending (top-level
    ``host_staging/*.json``) candidates, read lazily by run start and
    cached. Read-only: nothing here writes or moves a file."""

    def __init__(self, staging_dir: Path | str | None) -> None:
        self.staging_dir = Path(staging_dir) if staging_dir else None
        self._index: list[tuple[Path, str, datetime | None]] | None = None
        self._loaded: dict[Path, dict[str, Any] | None] = {}

    def _paths(self) -> list[tuple[Path, str, datetime | None]]:
        if self._index is None:
            index: list[tuple[Path, str, datetime | None]] = []
            root = self.staging_dir
            if root is not None and root.is_dir():
                for folder, status in (("accepted_sources", ACCEPTED),
                                       ("rejected", REFUSED)):
                    if (root / folder).is_dir():
                        index.extend(
                            (path, status, cycle_start(path.name))
                            for path in sorted((root / folder).glob("*.json")))
                index.extend(
                    (path, PENDING, cycle_start(path.name))
                    for path in sorted(root.glob("*.json"))
                    if path.name != "FEEDBACK.json")
            self._index = index
        return self._index

    def _effects(self, path: Path, status: str) -> dict[str, Any] | None:
        if path not in self._loaded:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, ValueError):
                data = None
            effects = None
            if isinstance(data, Mapping) and (
                    data.get("order_instruction_activity") is not None
                    or data.get("instruction_lifecycle_updates")):
                rel = path.relative_to(self.staging_dir.parent).as_posix()
                effects = candidate_effects(data, status=status, source=rel)
            self._loaded[path] = effects
        return self._loaded[path]

    def near(self, times: Iterable[datetime | None]) -> list[dict[str, Any]]:
        """Effects of candidates that started within the creator window of
        any of ``times`` (pending candidates always)."""
        moments = [moment for moment in times if moment is not None]
        found = []
        for path, status, start in self._paths():
            if status == PENDING or (start is not None and any(
                    moment - CREATOR_WINDOW_BEFORE <= start
                    <= moment + CREATOR_WINDOW_AFTER for moment in moments)):
                effects = self._effects(path, status)
                if effects is not None:
                    found.append(effects)
        return found

    def since(self, moment: datetime) -> list[dict[str, Any]]:
        """Effects of candidates that started at or after ``moment``, and
        every pending candidate."""
        found = []
        for path, status, start in self._paths():
            if status == PENDING or (start is not None and start >= moment):
                effects = self._effects(path, status)
                if effects is not None:
                    found.append(effects)
        return found

    def between(self, start: datetime, end: datetime) -> list[dict[str, Any]]:
        found = []
        for path, status, begun in self._paths():
            if begun is not None and start <= begun <= end:
                effects = self._effects(path, status)
                if effects is not None:
                    found.append(effects)
        return found


def resolve_creator(
    epoch: InstructionEpoch, *, accepted: Sequence[Mapping[str, Any]] = (),
    archived: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """``{"status", "cycle_id", "candidate", "source"}`` of the candidate that
    created ``epoch`` (module docstring). ``accepted``: journal creates of
    this exact epoch as ``{"cycle_id", "candidate"}``."""
    if not epoch.instruction_id or not epoch.creation_epoch:
        return {"status": UNRESOLVED}
    claims: dict[str, dict[str, Any]] = {}
    for row in accepted:
        cycle_id = _text(row.get("cycle_id"))
        if cycle_id:
            claims.setdefault(cycle_id, {
                "cycle_id": cycle_id,
                "candidate": row.get("candidate") or ACCEPTED,
                "source": "journal"})
    if not claims:
        for effects in archived:
            cycle_id = _text(effects.get("cycle_id"))
            if not cycle_id:
                continue
            for create in effects.get("creates") or ():
                if create["read_back"] and same_instruction(
                        create["epoch"], epoch):
                    previous = claims.get(cycle_id)
                    # A retry copy of the same refused run is one creator;
                    # its pending copy never outranks the archive.
                    if previous is None or previous["candidate"] == PENDING:
                        claims[cycle_id] = {
                            "cycle_id": cycle_id,
                            "candidate": effects["status"],
                            "source": effects["source"]}
    if not claims:
        return {"status": UNRESOLVED}
    if len(claims) > 1:
        return {"status": AMBIGUOUS,
                "cycle_ids": sorted(claims)}
    claim = next(iter(claims.values()))
    return {"status": claim["candidate"], **claim}


def proven_delete(delete: Mapping[str, Any]) -> bool:
    """A delete of one exact epoch that the same run proved: an exact read
    of it before (``before`` exact, so ``epoch`` is set) and a read after
    the call that no longer lists the id (``read_back`` absent), whatever
    the delete call returned. The run's status does not matter: a refused
    run's tool activity is still what happened in IBKR. The decision cards
    and DQ7 read the host's deletions through it."""
    return (delete.get("before") == "exact"
            and delete.get("read_back") == "absent"
            and isinstance(delete.get("epoch"), InstructionEpoch))


def destructive_finding(
    effects: Mapping[str, Any], delete: Mapping[str, Any],
) -> dict[str, Any]:
    """One delete as a card shows it: who, whether it was grounded, the
    before and after evidence words and a sentence for the phone."""
    cycle_id = effects.get("cycle_id") or "?"
    status = effects.get("status") or "?"
    instruction_id = delete.get("instruction_id") or "?"
    epoch = delete.get("epoch")
    created = epoch.creation_epoch if isinstance(
        epoch, InstructionEpoch) else None
    reason = delete.get("reason")
    ref = delete.get("reason_ref")
    because = {
        "replaced_by_combo": f"replaced by combo {ref} with these legs",
        "expiry_decision": f"expiry decision {ref}",
        "duplicate_of": f"duplicate of saved instruction {ref}",
    }.get(reason, "no reason grounded in broker or portfolio evidence")
    if delete.get("before") != "exact":
        sentence = (
            f"Run {cycle_id} ({status}) deleted instruction "
            f"{instruction_id} without an exact read of which instruction "
            "it was: identity uncertain, so it should not have run.")
    else:
        sentence = (
            f"Run {cycle_id} ({status}) deleted saved instruction "
            f"{instruction_id} (created {created}); read before, read back "
            f"{delete.get('read_back')}; {because}.")
    return {
        "cycle_id": cycle_id, "candidate": status,
        "instruction_id": instruction_id, "creation_epoch": created,
        "before": delete.get("before"), "read_back": delete.get("read_back"),
        "reason": reason, "grounded": bool(delete.get("grounded")),
        "explanation": sentence,
    }


def delete_findings(
    effects_list: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Every delete of these candidates as ``destructive_finding`` rows,
    ungrounded ones first."""
    rows = [destructive_finding(effects, delete)
            for effects in effects_list
            for delete in effects.get("deletes") or ()]
    rows.sort(key=lambda row: (row["grounded"], row["cycle_id"],
                               row["instruction_id"]))
    return rows


def unlisted_creates(
    effects_list: Sequence[Mapping[str, Any]], *,
    known: Iterable[InstructionEpoch], at: datetime,
) -> list[dict[str, Any]]:
    """Creates of refused or pending candidates that no decision card
    epoch holds yet: the broker effect of a publication that failed or has
    not landed. One row per exact epoch (a retry that repeats a create is
    one row); a create with no read-back is kept per run, keyed by its
    request, since a failed read is no proof that nothing was saved. Rows
    a later candidate deleted with an absent read-back, or whose saved
    expiration is at or before ``at``, are left out."""
    known = list(known)
    deleted = [delete["epoch"] for effects in effects_list
               for delete in effects.get("deletes") or ()
               if delete["epoch"] is not None
               and delete["read_back"] == "absent"]
    rows: list[dict[str, Any]] = []
    seen_epochs: list[InstructionEpoch] = []
    seen_requests: set[tuple] = set()
    for effects in effects_list:
        if effects.get("status") not in (REFUSED, PENDING):
            continue
        for create in effects.get("creates") or ():
            epoch = create["epoch"]
            expiration = _aware(create.get("expiration"))
            if expiration is not None and expiration <= at:
                continue
            if create["read_back"]:
                if any(same_instruction(epoch, other)
                       for other in (*known, *seen_epochs, *deleted)):
                    continue
                seen_epochs.append(epoch)
            else:
                identity = (effects.get("cycle_id"), create["instruction_id"],
                            create["contract"], create["side"],
                            create["quantity"])
                if identity in seen_requests or (
                        create["instruction_id"] and any(
                            other.instruction_id == create["instruction_id"]
                            for other in (*known, *seen_epochs))):
                    continue
                seen_requests.add(identity)
            rows.append({
                "instruction_id": create["instruction_id"],
                "creation_epoch": epoch.creation_epoch,
                "contract": create["contract"], "side": create["side"],
                "quantity": create["quantity"], "symbol": create["symbol"],
                "cycle_id": effects.get("cycle_id"),
                "candidate": effects.get("status"),
                "read_back": create["read_back"],
            })
    return rows


__all__ = [
    "ACCEPTED", "AMBIGUOUS", "CandidateArchives", "InstructionEpoch",
    "PENDING", "REFUSED", "UNRESOLVED", "account_scope", "candidate_effects",
    "contract_conids", "contract_identity", "cycle_start", "delete_findings",
    "destructive_finding", "epoch_of", "proven_delete", "resolve_creator",
    "same_instruction", "unlisted_creates",
]
