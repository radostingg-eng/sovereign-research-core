"""Match account order and trade rows to staged IBKR instructions by contract.

Desk validation round 3 (L22, 2026-10-27): IBKR's account orders and trades
reads list no contract ids, so hosts matched transmitted combos by symbol and
two same-symbol combos (QWK 102 and 104) were indistinguishable. A row the
host passes to the STRICT-CORE helper may carry ``conid``: a single contract's
conid, or a combo order's exact ``contract_id_ex`` (``0;;;<conid>/<ratio>,...``,
exchange suffixes ignored). This module is the one place that says when such
a row is an instruction's order or fill:

  * an order matches when its contract identity, side and quantity equal the
    instruction's;
  * fills match when, for every leg, the fills of that leg's conid on the
    leg's side (BUY combo: positive ratio BUY, negative ratio SELL; a SELL
    combo flips both) at or after the instruction's creation_time add up to
    the instruction's quantity times the leg ratio; fills tagged with the
    combo's own ``contract_id_ex`` count per side instead. A partial fill is
    not a match. A symbol never is.

Pure functions over plain mappings, no cutover: admission
(``instruction_binding_cutover``) and the decision cards' read-side
derivation (``derived_lifecycle_records``) both use them.

Desk validation round 8 (L47, 2026-10-28): the read side gave one broker
fill to up to three instructions. Legs 100 and 101 (deleted with read-back
and replaced by combo 102) each took one leg of 102's fill, and 111, a GTC
draft whose saved expiration had passed twelve days earlier, was "filled"
by 102's BUY leg plus 104's SELL leg. ``derived_lifecycle_records`` now
gives each trade row to at most one epoch, never derives a state after an
epoch's saved expiration unless an order read showed it transmitted before
it, and skips an epoch a run deleted with an exact read before and an
absent read back.
"""
from __future__ import annotations

from datetime import datetime, timedelta
import math
import re
from typing import Any, Callable, Iterable, Mapping, NamedTuple, Sequence

from .timestamps import parse_iso_timestamp

COMBO_PREFIX = "0;;;"
_SINGLE = re.compile(r"([1-9]\d*)(?:@[^@\s/,;]+)?")
_COMBO_PART = re.compile(r"([1-9]\d*)(?:@[^@\s/,;]+)?/(-?[1-9]\d*)")
# Same id spellings decision_cards._SAVED_ROW_ID_FIELDS reads.
_ROW_ID_FIELDS = ("id", "instruction_id", "order_instruction_id")
DERIVED_EVENT_PREFIX = "derived-lifecycle"
# A DAY order transmitted at the saved instruction's expiration still ends
# with that session (``life_end``, which ops.flex_fills shares).
DAY_ORDER_GRACE = timedelta(days=1)
_DERIVED_STATES = {"submitted": "account_orders", "executed": "account_trades"}
# Lifecycle to_state -> (evidence tool, rows key) of the account rows it
# cites (instruction_binding_cutover._BOUND_STATES).
_CITED_ROWS = {
    "approved": ("get account orders", "orders"),
    "submitted": ("get account orders", "orders"),
    "executed": ("get account trades", "trades"),
}

Identity = tuple[str, Any]
EpochKey = tuple[str, datetime]


class Terms(NamedTuple):
    """One instruction epoch: what a matching order or fill must equal."""

    instruction_id: str
    identity: Identity
    side: str
    quantity: float
    created: datetime | None
    # A DAY instruction's order lives at most until its saved expiration
    # plus DAY_ORDER_GRACE; None when unbounded or unknown.
    until: datetime | None = None
    # The saved expiration whatever the time in force: the read side never
    # derives a state after it unless an order read showed the epoch
    # transmitted before it.
    expires: datetime | None = None


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        try:
            number = float(value.strip())
        except ValueError:
            return None
    else:
        return None
    return number if math.isfinite(number) else None


def _aware(value: Any) -> datetime | None:
    parsed = parse_iso_timestamp(value) if isinstance(value, str) else None
    return parsed if parsed is not None and parsed.tzinfo is not None else None


def contract_identity(value: Any) -> Identity | None:
    """``("single", conid)`` or ``("combo", ((conid, ratio), ...))`` with the
    legs sorted; ``None`` for anything that is not an exact contract id."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return ("single", str(value)) if value > 0 else None
    if isinstance(value, float):
        return (("single", str(int(value)))
                if value.is_integer() and value > 0 else None)
    text = _text(value)
    if text.startswith(COMBO_PREFIX):
        legs = []
        for part in text[len(COMBO_PREFIX):].split(","):
            found = _COMBO_PART.fullmatch(part.strip())
            if found is None:
                return None
            legs.append((found.group(1), int(found.group(2))))
        if len(legs) < 2 or len({conid for conid, _ in legs}) != len(legs):
            return None
        return ("combo", tuple(sorted(legs)))
    found = _SINGLE.fullmatch(text)
    return ("single", found.group(1)) if found else None


def _side(value: Any) -> str:
    text = _text(value).upper()
    if text.startswith("BUY"):
        return "BUY"
    if text.startswith("SELL"):
        return "SELL"
    return ""


def _row_id(row: Mapping[str, Any]) -> str:
    for field in _ROW_ID_FIELDS:
        value = row.get(field)
        if value is not None and not isinstance(value, bool) and str(value).strip():
            return str(value).strip()
    return ""


def instruction_terms(
    row: Any, instruction_id: str = "",
) -> Terms | None:
    """The terms of a saved-instructions row (or a create request when
    ``instruction_id`` is given); ``None`` without an exact contract id, a
    side or a positive quantity."""
    if not isinstance(row, Mapping):
        return None
    identity = None
    for field in ("contract_id_ex", "contract_id", "conid"):
        if row.get(field) is not None:
            identity = contract_identity(row.get(field))
            break
    side = _side(row.get("side") or row.get("action"))
    quantity = _number(row.get("quantity"))
    instruction_id = instruction_id or _row_id(row)
    if (identity is None or not side or quantity is None or quantity <= 0
            or not instruction_id):
        return None
    created = _aware(_text(row.get("creation_time"))
                     or _text(row.get("created_at")))
    expiration = _aware(row.get("expiration"))
    tif = _text(row.get("tif") or row.get("time_in_force")).upper()
    until = (expiration + DAY_ORDER_GRACE
             if tif == "DAY" and expiration is not None else None)
    return Terms(instruction_id, identity, side, abs(quantity), created, until,
                 expiration)


def order_matches(order: Any, terms: Terms) -> bool:
    """An account order row is the instruction's order."""
    if not isinstance(order, Mapping):
        return False
    quantity = _number(order.get("quantity"))
    return (
        contract_identity(order.get("conid")) == terms.identity
        and _side(order.get("side")) == terms.side
        and quantity is not None
        and math.isclose(abs(quantity), terms.quantity, abs_tol=1e-9)
    )


def _flip(side: str) -> str:
    return "SELL" if side == "BUY" else "BUY"


def _close(left: float, right: float) -> bool:
    return math.isclose(left, right, abs_tol=1e-9)


def fill_time(trades: Iterable[Any], terms: Terms) -> datetime | None:
    """The time of the instruction's complete fill in ``trades`` (the latest
    matching trade_time), else ``None``. Fills before the instruction's
    creation_time or after a DAY instruction's last session, of another
    contract or side, never count."""
    match = _fill_match(trades, terms)
    return match[0] if match is not None else None


def _fill_match(
    trades: Iterable[Any], terms: Terms,
) -> tuple[datetime, frozenset[int]] | None:
    """``fill_time`` and the positions in ``trades`` of the rows that make
    up that fill."""
    rows = []
    for index, row in enumerate(trades):
        if not isinstance(row, Mapping):
            continue
        at = _aware(row.get("trade_time"))
        quantity = _number(row.get("quantity"))
        identity = contract_identity(row.get("conid"))
        if at is None or quantity is None or identity is None:
            continue
        if terms.created is not None and at < terms.created:
            continue
        if terms.until is not None and at > terms.until:
            continue
        rows.append((identity, _side(row.get("side")), abs(quantity), at,
                     index))

    def used(matched: Sequence[tuple]) -> tuple[datetime, frozenset[int]]:
        return (max(row[3] for row in matched),
                frozenset(row[4] for row in matched))

    if terms.identity[0] == "single":
        matched = [row for row in rows
                   if row[0] == terms.identity and row[1] == terms.side]
        if matched and _close(sum(row[2] for row in matched), terms.quantity):
            return used(matched)
        return None
    legs = [
        (("single", conid), terms.side if ratio > 0 else _flip(terms.side),
         terms.quantity * abs(ratio))
        for conid, ratio in terms.identity[1]
    ]
    per_leg = []
    for identity, side, expected in legs:
        matched = [row for row in rows if row[0] == identity and row[1] == side]
        if not matched or not _close(sum(row[2] for row in matched), expected):
            per_leg = []
            break
        per_leg.extend(matched)
    if per_leg:
        return used(per_leg)
    tagged = [row for row in rows if row[0] == terms.identity]
    expected_by_side: dict[str, float] = {}
    for _identity, side, expected in legs:
        expected_by_side[side] = expected_by_side.get(side, 0.0) + expected
    if tagged and all(
        _close(sum(row[2] for row in tagged if row[1] == side), expected)
        for side, expected in expected_by_side.items()
    ) and {row[1] for row in tagged} <= set(expected_by_side):
        return used(tagged)
    return None


def cited_matches(
    payload: Mapping[str, Any], candidates: Sequence[Terms],
) -> list[int] | None:
    """Desk validation round 9, L52: the positions in ``candidates`` whose
    order (``order_matches``) or complete fill (``fill_time``) the account
    rows a submitted, approved or executed lifecycle row cites are; None
    when the row cites no account row with an exact contract id, so there
    is nothing to bind it by. IBKR reuses ids, so the row's id alone names
    no epoch."""
    tool, key = _CITED_ROWS.get(_text(payload.get("to_state")), ("", ""))
    if not tool:
        return None
    evidence = payload.get("evidence")
    if isinstance(evidence, Mapping):
        from .instruction_evidence_cutover import listed_evidence

        evidence = listed_evidence(evidence)
    rows: list[Mapping[str, Any]] = []
    for item in evidence if isinstance(evidence, list) else ():
        if not isinstance(item, Mapping) or tool not in _text(
                str(item.get("tool", ""))).lower():
            continue
        result = item.get("result")
        if isinstance(result, Mapping) and isinstance(result.get(key), list):
            result = result[key]
        rows.extend(row for row in (
            result if isinstance(result, list) else [result])
            if isinstance(row, Mapping))
    if all(contract_identity(row.get("conid")) is None for row in rows):
        return None
    if key == "trades":
        return [index for index, terms in enumerate(candidates)
                if fill_time(rows, terms) is not None]
    return [index for index, terms in enumerate(candidates)
            if any(order_matches(row, terms) for row in rows)]


def listed_terms(rows: Any) -> list[Terms]:
    """Terms of every saved-instructions row with an id and exact terms."""
    if not isinstance(rows, list):
        return []
    return [terms for row in rows
            if (terms := instruction_terms(row)) is not None]


def _payload(record: Mapping[str, Any]) -> Mapping[str, Any]:
    payload = record.get("payload")
    return payload if isinstance(payload, Mapping) else {}


def accepted_account_reads(
    records: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Accepted cycles' portfolio-stage reads in receipt order, the rule
    decision_cards._accepted_saved_instruction_reads applies: ``cycle_id``,
    ``position`` (the receipt's journal index), ``at`` (snapshot as_of),
    ``saved`` (order_instructions, ``None`` when the cycle did not read
    them), ``orders`` and ``trades`` (the account rows, ``[]`` when
    absent)."""
    receipts: dict[str, int] = {}
    for position, record in enumerate(records):
        if record.get("record_type") == "cycle_receipt":
            cycle_id = _text(_payload(record).get("cycle_id"))
            if cycle_id and cycle_id not in receipts:
                receipts[cycle_id] = position
    stages: dict[str, Mapping[str, Any]] = {}
    for position, record in enumerate(records):
        payload = _payload(record)
        cycle_id = _text(payload.get("cycle_id"))
        if (record.get("record_type") == "cycle_stage"
                and _text(payload.get("stage_id")) == "portfolio"
                and position < receipts.get(cycle_id, -1)):
            stages[cycle_id] = record
    reads = []
    for cycle_id, position in sorted(receipts.items(), key=lambda item: item[1]):
        record = stages.get(cycle_id)
        if record is None:
            continue
        payload = _payload(record)
        output = payload.get("output")
        snapshot = output.get("snapshot") if isinstance(output, Mapping) else None
        if not isinstance(snapshot, Mapping):
            continue
        saved = snapshot.get("order_instructions")
        orders = snapshot.get("open_orders")
        trades = snapshot.get("trades")
        reads.append({
            "cycle_id": cycle_id,
            "position": position,
            "at": (_aware(snapshot.get("as_of"))
                   or _aware(payload.get("completed_at"))
                   or _aware(record.get("created_at"))),
            "saved": saved if isinstance(saved, list) else None,
            "orders": [row for row in orders if isinstance(row, Mapping)]
            if isinstance(orders, list) else [],
            "trades": [row for row in trades if isinstance(row, Mapping)]
            if isinstance(trades, list) else [],
        })
    return reads


def _listed_keys(rows: Sequence[Any]) -> tuple[set[tuple[str, datetime]], set[str]]:
    """(id, creation_time) pairs a read lists, and ids it lists without a
    creation_time (inconclusive for every epoch of that id)."""
    listed: set[tuple[str, datetime]] = set()
    inconclusive: set[str] = set()
    for row in rows:
        if not isinstance(row, Mapping) or not _row_id(row):
            continue
        created = _aware(_text(row.get("creation_time"))
                         or _text(row.get("created_at")))
        if created is None:
            inconclusive.add(_row_id(row))
        else:
            listed.add((_row_id(row), created))
    return listed, inconclusive


def derived_lifecycle_records(
    records: Sequence[Mapping[str, Any]],
    *,
    deleted: Callable[[Terms], bool] | None = None,
) -> dict[int, list[dict[str, Any]]]:
    """Read-side lifecycle evidence the Mac infers on its own, keyed by the
    journal index of the accepted read's receipt (process right after it).

    For each accepted read, an instruction epoch (exact id and
    creation_time) that an earlier accepted read listed and this read no
    longer lists (conclusively) is:

      * ``submitted`` when one of this read's account orders matches it
        (contract identity, side, quantity), the read is within its life
        and no other such live epoch has the same terms;
      * ``executed`` when trade rows of this read that no other epoch took
        fill it completely within its life (``fill_time``) and no other
        such epoch with the same terms could own that fill.

    An epoch's life ends with a DAY instruction's last session (saved
    expiration plus DAY_ORDER_GRACE) and otherwise, GTC included, with its
    saved expiration, unless an earlier or this read's order showed it
    transmitted by then. ``deleted(terms)`` true (a run deleted that exact
    epoch with an exact read before and an absent read back) means no
    state at all, and the epoch neither takes a fill nor blocks a twin.

    Each trade row goes to at most one epoch, in this order: epochs a
    journal lifecycle row moved to executed (``_host_confirmed``) or this
    pass already derived executed, then epochs with an order of their exact
    contract identity in this read (or combo-tagged trades), then the rest;
    newest creation first within each group. Twins that cannot be told
    apart take the fill from everyone and derive nothing.

    Each state is derived once per epoch, at the first read that shows it.
    Rows without a conid never match, so reads before hosts carried one
    derive nothing. Nothing is persisted; admission does not change.
    """
    reads = accepted_account_reads(records)
    confirmed = _host_confirmed(records, reads)
    derived: dict[int, list[dict[str, Any]]] = {}
    known: dict[EpochKey, Terms] = {}
    done: set[tuple[str, datetime, str]] = set()
    transmitted: dict[EpochKey, datetime] = {}
    removed: dict[EpochKey, bool] = {}

    def alive(key: EpochKey) -> bool:
        if key not in removed:
            removed[key] = bool(deleted is not None and deleted(known[key]))
        return not removed[key]

    def bound(key: EpochKey) -> datetime | None:
        return _bound(known[key], transmitted.get(key))

    def contends(key: EpochKey, at: datetime | None) -> bool:
        return (_within(at, bound(key))
                and (at is None or key[1] <= at) and alive(key))

    for read in reads:
        saved = read["saved"]
        if saved is None:
            continue
        seen = {
            "submitted": {contract_identity(row.get("conid"))
                          for row in read["orders"]} - {None},
            "executed": {contract_identity(row.get("conid"))
                         for row in read["trades"]} - {None},
        }
        if seen["submitted"] or seen["executed"]:
            listed, inconclusive = _listed_keys(saved)
            gone = [
                key for key in known
                if key not in listed and key[0] not in inconclusive
                and (read["at"] is None or key[1] <= read["at"])
            ]
            by_terms: dict[tuple[Any, str, float], list[EpochKey]] = {}
            for key in gone:
                by_terms.setdefault(_terms_key(known[key]), []).append(key)

            def twins(key: EpochKey) -> list[EpochKey]:
                return [other for other in by_terms[_terms_key(known[key])]
                        if other != key]

            for key in gone:
                terms = known[key]
                if ((*key, "submitted") in done or read["at"] is None
                        or not _touches(terms, seen["submitted"])
                        or not contends(key, read["at"])
                        or any(contends(other, read["at"])
                               for other in twins(key))
                        or not any(order_matches(order, terms)
                                   for order in read["orders"])):
                    continue
                done.add((*key, "submitted"))
                transmitted.setdefault(key, read["at"])
                derived.setdefault(read["position"], []).append(
                    _derived_record(terms, "submitted",
                                    _DERIVED_STATES["submitted"], read,
                                    read["at"]))
            if seen["executed"]:
                for key, at in _allocate_fills(
                        read, [key for key in gone
                               if _touches(known[key], seen["executed"])
                               and alive(key)],
                        known, first={key for key in gone
                                      if key in confirmed
                                      or (*key, "executed") in done},
                        bound=bound):
                    if (*key, "executed") in done or (
                            key not in confirmed
                            and any(contends(other, at)
                                    for other in twins(key))):
                        continue
                    done.add((*key, "executed"))
                    derived.setdefault(read["position"], []).append(
                        _derived_record(known[key], "executed",
                                        _DERIVED_STATES["executed"], read,
                                        at))
        for terms in listed_terms(saved):
            if terms.created is not None:
                known.setdefault((terms.instruction_id, terms.created), terms)
    return derived


def _allocate_fills(
    read: Mapping[str, Any], candidates: Sequence[EpochKey],
    known: Mapping[EpochKey, Terms], *, first: set[EpochKey],
    bound: Callable[[EpochKey], datetime | None],
) -> list[tuple[EpochKey, datetime]]:
    """(epoch, fill time) for each candidate a complete fill of still
    untaken trade rows of ``read`` matches, in priority order
    (``derived_lifecycle_records``); each matched epoch takes its rows."""
    trades = list(read["trades"])

    def group(key: EpochKey) -> int:
        terms = known[key]
        if key in first:
            return 0
        exact = any(order_matches(order, terms) for order in read["orders"])
        tagged = terms.identity[0] == "combo" and any(
            contract_identity(row.get("conid")) == terms.identity
            for row in trades)
        return 1 if exact or tagged else 2

    ranked = sorted(candidates,
                    key=lambda key: (group(key), -key[1].timestamp()))
    taken: set[int] = set()
    matched: list[tuple[EpochKey, datetime]] = []
    for key in ranked:
        match = _fill_match(
            [None if index in taken else row
             for index, row in enumerate(trades)],
            known[key]._replace(until=bound(key)))
        if match is None:
            continue
        at, rows = match
        taken |= rows
        matched.append((key, at))
    return matched


def _host_confirmed(
    records: Sequence[Mapping[str, Any]],
    reads: Sequence[Mapping[str, Any]],
) -> set[EpochKey]:
    """Listed epochs a journal lifecycle row moved to executed. The row
    names an id IBKR reuses, so it confirms the epoch with its
    creation_time when it gives one, else the epoch whose contract identity
    is the order it cites, else the newest epoch of that id created before
    the row was written; when its cited trade rows carry a conid, only an
    epoch they fill (``cited_matches``, L52)."""
    epochs: dict[str, dict[datetime, Terms]] = {}
    for read in reads:
        for terms in listed_terms(read["saved"]):
            if terms.created is not None:
                epochs.setdefault(terms.instruction_id, {}).setdefault(
                    terms.created, terms)
    confirmed: set[EpochKey] = set()
    for record in records:
        payload = _payload(record)
        if (record.get("record_type") != "lifecycle_event"
                or _text(payload.get("to_state")) != "executed"):
            continue
        metadata = payload.get("metadata")
        metadata = metadata if isinstance(metadata, Mapping) else {}
        instruction_id = _row_id({"id": metadata.get("ibkr_instruction_id")})
        created = _aware(metadata.get("creation_time"))
        identity = _cited_order(payload)
        written = _aware(record.get("created_at"))
        found = [
            terms for terms in epochs.get(instruction_id, {}).values()
            if (created is None or terms.created == created)
            and (identity is None or terms.identity == identity)
            and (written is None or terms.created <= written)
        ]
        cited = cited_matches(payload, found)
        if cited is not None:
            found = [found[index] for index in cited]
        if found:
            newest = max(found, key=lambda terms: terms.created)
            confirmed.add((instruction_id, newest.created))
    return confirmed


def _cited_order(payload: Mapping[str, Any]) -> Identity | None:
    """The contract identity of the account order a lifecycle row cites."""
    evidence = payload.get("evidence")
    for item in evidence if isinstance(evidence, list) else ():
        result = item.get("result") if isinstance(item, Mapping) else None
        if (isinstance(result, Mapping)
                and "order" in _text(item.get("tool")).lower()):
            identity = contract_identity(result.get("conid"))
            if identity is not None:
                return identity
    return None


def _terms_key(terms: Terms) -> tuple[Any, str, float]:
    return terms.identity, terms.side, round(terms.quantity, 9)


def _touches(terms: Terms, identities: set[Identity]) -> bool:
    """A read row could be this instruction's order or one of its fills."""
    if terms.identity in identities:
        return True
    return terms.identity[0] == "combo" and any(
        ("single", conid) in identities for conid, _ in terms.identity[1])


def life_end(expiration: datetime | None, time_in_force: Any,
             transmitted_at: datetime | None = None) -> datetime | None:
    """The last moment an order or fill can be an epoch's (L47, L50): a DAY
    instruction's last session (saved expiration plus DAY_ORDER_GRACE);
    else, GTC included, its saved expiration, unless an order read showed
    it transmitted by then (a working order outlives the saved
    instruction); None when unknown. The read side and ops.flex_fills
    both bound epochs with it."""
    if expiration is None:
        return None
    if _text(time_in_force).upper() == "DAY":
        return expiration + DAY_ORDER_GRACE
    if transmitted_at is not None and transmitted_at <= expiration:
        return None
    return expiration


def _bound(terms: Terms, transmitted_at: datetime | None) -> datetime | None:
    """``life_end`` of a terms row (``until`` is set for DAY only)."""
    if terms.until is not None:
        return terms.until
    return life_end(terms.expires, "GTC", transmitted_at)


def _within(at: datetime | None, bound: datetime | None) -> bool:
    return bound is None or at is None or at <= bound


def _derived_record(
    terms: Terms, to_state: str, producer: str, read: Mapping[str, Any],
    at: datetime,
) -> dict[str, Any]:
    created = terms.created.isoformat() if terms.created else None
    return {
        "record_type": "lifecycle_event",
        "derived": True,
        "payload": {
            "recommendation_id": read["cycle_id"],
            "event_id": (f"{DERIVED_EVENT_PREFIX}:{terms.instruction_id}:"
                         f"{created}:{to_state}:{read['cycle_id']}"),
            "from_state": "unknown",
            "to_state": to_state,
            "evidence_ids": [],
            "metadata": {
                "ibkr_instruction_id": terms.instruction_id,
                "creation_time": created,
                "at": at.isoformat(),
                "derived_from": producer,
                "read_cycle_id": read["cycle_id"],
            },
        },
    }


__all__ = [
    "Terms",
    "accepted_account_reads",
    "cited_matches",
    "contract_identity",
    "derived_lifecycle_records",
    "fill_time",
    "instruction_terms",
    "life_end",
    "listed_terms",
    "order_matches",
]
