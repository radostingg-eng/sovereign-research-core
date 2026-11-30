"""The exact instruction chain (evolution review 2026-10-28, rank 4).

Live-shaped replay: QWK/QQY roll combos 102-104 were created by refused
runs (qwkroll3, qqyroll4, qwkroll5), transmitted by the operator, and a
host follow-up row linked them to a nearby QZJ/QWJJ research cycle; QKVQ
call 105 was created by an accepted run and rejected by the operator; QWK
legs 100/101 were created by refused qwkroll1 and deleted by qwkroll3 when
it saved combo 102. Synthetic ids and terms, no account data.
"""

import unittest
from datetime import datetime, timezone

from .call_coverage import _verdict, pending_reservations
from .decision_cards import build_decision_cards, summarise
from .instruction_account_match import (
    _host_confirmed, accepted_account_reads, derived_lifecycle_records,
)
from .instruction_chain import (
    AMBIGUOUS, PENDING, REFUSED, UNRESOLVED,
    candidate_effects, delete_findings, epoch_of, resolve_creator,
    unlisted_creates,
)
from .test_decision_cards import accepted_read, cycle_receipt, orders_read

MBGROLL1 = "cycle-20261026T140605Z-qwkroll1"
MBGROLL3 = "cycle-20261027T140038Z-qwkroll3"
VOWROLL4 = "cycle-20261027T145220Z-qqyroll4"
MBGROLL5 = "cycle-20261027T155704Z-qwkroll5"
WHRINTC1 = "cycle-20261027T170047Z-qzjqwjj1"
HOODPREMIUM1 = "cycle-20261027T190124Z-qkvqpremium1"
DIGEST4 = "cycle-20261027T205537Z-syn13"
RECONCILE1 = "cycle-20261028T105542Z-syn15"


def saved(instruction_id, contract, side, limit, created, symbol):
    return {"id": instruction_id, "contract_id_ex": contract, "side": side,
            "quantity": 1, "order_type": "LIMIT", "limit_price": limit,
            "tif": "DAY", "creation_time": created,
            "expiration": created.replace("2026-10-2", "2026-11-0", 1),
            "symbol": symbol}


R100 = saved("100", "536354950@EUREX", "BUY", 6.75,
             "2026-10-26T14:27:43.753Z", "QWK")
R101 = saved("101", "938803586@EUREX", "SELL", 7.85,
             "2026-10-26T14:27:47.763Z", "QWK")
R102 = saved("102", "0;;;536354950@EUREX/1,938803586@EUREX/-1", "BUY",
             -0.5, "2026-10-27T14:10:03.637Z", "QWK")
R103 = saved("103", "0;;;604158457@EUREX/1,927260932@EUREX/-1", "BUY",
             -1.1, "2026-10-27T15:12:02.514Z", "QQY")
R104 = saved("104", "0;;;559137094@EUREX/1,794056730@EUREX/-1", "BUY",
             -0.45, "2026-10-27T16:08:08.362Z", "QWK")
QKVQ_CALL = {"contract_id_ex": "923535199@SMART", "side": "SELL",
             "quantity": 1, "order_type": "LIMIT", "limit_price": 22.45,
             "symbol": "QKVQ", "right": "C",
             "creation_time": "2026-10-27T19:06:54.879Z"}


def stamped(record, at):
    return {**record, "created_at": at}


def submitted(instruction_id):
    """dailyriskdigest4's follow-up row: it named the nearby research
    cycle, not the creator."""
    return {
        "record_type": "lifecycle_event", "created_at":
        "2026-10-27T21:03:45Z", "caused_by": [f"cycle-receipt:{DIGEST4}"],
        "payload": {
            "event_id": f"lifecycle:{instruction_id}-submitted",
            "recommendation_id": WHRINTC1, "from_state": "instruction_created",
            "to_state": "submitted",
            "metadata": {"ibkr_instruction_id": instruction_id},
        },
    }


def live_journal():
    records = [
        *accepted_read("cycle-20261026T155344Z-qqqqvaluefcf3", [R101, R100],
                       as_of="2026-10-26T16:08:22.399Z"),
        *accepted_read(WHRINTC1, [R104, R103, R102],
                       as_of="2026-10-27T17:19:57.427Z"),
        {"record_type": "order_instruction_event",
         "created_at": "2026-10-27T19:16:45Z",
         "payload": {"cycle_id": HOODPREMIUM1, "operation": "create",
                     "verified_present": True, "instruction_id": "105",
                     "instruction": QKVQ_CALL, "request": QKVQ_CALL,
                     "at": "2026-10-27T19:14:25.533Z"}},
        cycle_receipt(HOODPREMIUM1, status="recommended",
                      at="2026-10-27T19:16:45Z"),
        *accepted_read(DIGEST4, [], as_of="2026-10-27T20:56:28.860Z"),
        submitted("102"), submitted("103"), submitted("104"),
    ]
    return [stamped(record, record.get("created_at") or record["payload"]
                    .get("completed_at")) for record in records]


DISPOSITIONS = [
    {"card_id": f"card:saved-instruction:{symbol}:{created}",
     "disposition": "accepted", "changed_my_decision": None, "note": None,
     "at": "2026-10-28T11:28:00+00:00"}
    for symbol, created in (("QWK", R102["creation_time"]),
                            ("QQY", R103["creation_time"]),
                            ("QWK", R104["creation_time"]))
] + [{"card_id": f"card:cycle:{HOODPREMIUM1}", "disposition": "rejected",
      "changed_my_decision": None, "note": None,
      "at": "2026-10-28T09:30:00+00:00"}]


class StubArchives:
    """In-memory CandidateArchives: every effect is near and recent."""

    def __init__(self, *effects):
        self.effects = list(effects)

    def near(self, _times):
        return list(self.effects)

    def since(self, _moment):
        return list(self.effects)

    def between(self, _start, _end):
        return list(self.effects)


def rows_by_id(summary):
    return {row["instruction_id"]: row
            for row in summary["open_instructions"]}


def state_of(cards, instruction_id):
    return next(row for card in cards for row in card["instruction_states"]
                if row["instruction_id"] == instruction_id)




def activity_create(instruction_id, row, *, result=True):
    return {"operation": "create",
            "request": {key: row[key] for key in (
                "contract_id_ex", "side", "quantity")},
            "result": {"id": instruction_id} if result else None,
            "instruction_id": instruction_id}


def get(*rows):
    return {"operation": "get", "result": {"instructions": list(rows)}}


CALL_A = {"id": "201", "contract_id_ex": "923535199@SMART", "side": "SELL",
          "quantity": 1, "symbol": "QKVQ",
          "creation_time": "2026-10-28T14:05:00.100Z",
          "expiration": "2026-11-04T14:05:00.100Z"}
CALL_B = {**CALL_A, "id": "202", "creation_time": "2026-10-28T15:05:00.200Z",
          "expiration": "2026-11-04T15:05:00.200Z"}
RIGHTS = {"923535199": {"CALL"}}
NOW = datetime(2026, 10, 28, 16, 0, tzinfo=timezone.utc)
CAPACITY = {"underlyings": {"QKVQ": {"free_shares": 200.0}}}


def pending(cycle_id, *activity, status=PENDING):
    return candidate_effects({"cycle_id": cycle_id,
                              "order_instruction_activity": list(activity)},
                             status=status, source="fixture")


class ReplayFaultTests(unittest.TestCase):

    def test_id_reuse_never_joins_an_older_epoch_of_the_same_id(self):
        older = {**R100, "creation_time": "2026-09-17T18:01:32.000Z"}
        september = pending("cycle-20260101T000002Z-synthetic2",
                            activity_create("100", older), get(older),
                            status=REFUSED)
        october = pending(MBGROLL1, activity_create("100", R100), get(R100),
                          status=REFUSED)
        epoch = epoch_of("100", R100["creation_time"], R100["contract_id_ex"])
        self.assertEqual(resolve_creator(
            epoch, archived=[september])["status"], UNRESOLVED)
        self.assertEqual(resolve_creator(
            epoch, archived=[september, october])["cycle_id"], MBGROLL1)

    def test_a_rejected_creator_is_the_creator_not_the_first_reader(self):
        effects = pending(MBGROLL3, activity_create("102", R102), get(R102),
                          status=REFUSED)
        creator = resolve_creator(epoch_of(
            "102", R102["creation_time"], R102["contract_id_ex"]),
            archived=[effects])
        self.assertEqual((creator["status"], creator["cycle_id"]),
                         (REFUSED, MBGROLL3))

    def test_a_lost_publication_still_reserves_its_call(self):
        # The candidate was never processed and no accepted read lists the
        # draft: the call is in IBKR all the same.
        lost = pending("cycle-20261028T140000Z-qkvqcall1",
                       activity_create("201", CALL_A), get(CALL_A))
        no_read_back = pending("cycle-20261028T150000Z-qkvqcall2",
                               activity_create("202", CALL_B, result=False))
        reserved, unattributed, used = pending_reservations(
            [], [], archives=StubArchives(lost), at=NOW, rights=RIGHTS,
            transmitted_sells={})
        self.assertEqual((reserved, unattributed), ({"QKVQ": (1.0, 1.0)},
                                                    False))
        # A create whose result and read-back were lost still counts; with
        # no symbol it leaves every covered word unknown.
        reserved, unattributed, used = pending_reservations(
            [], [], archives=StubArchives(lost, no_read_back), at=NOW,
            rights=RIGHTS, transmitted_sells={})
        self.assertTrue(unattributed)
        self.assertEqual(len(used), 2)
        self.assertEqual(_verdict(CAPACITY, "QKVQ", 2.0, 2.0,
                                  unattributed=unattributed), "unknown")

    def test_a_retry_reconciles_to_one_reservation_and_one_creator(self):
        first = pending("cycle-20261028T140000Z-qkvqcall1",
                        activity_create("201", CALL_A), get(CALL_A),
                        status=REFUSED)
        retry = pending("cycle-20261028T140000Z-qkvqcall1",
                        activity_create("201", CALL_A), get(CALL_A))
        reserved, _, _ = pending_reservations(
            [], [], archives=StubArchives(first, retry), at=NOW,
            rights=RIGHTS, transmitted_sells={})
        self.assertEqual(reserved["QKVQ"], (1.0, 1.0))
        creator = resolve_creator(epoch_of(
            "201", CALL_A["creation_time"], CALL_A["contract_id_ex"]),
            archived=[retry, first])
        self.assertEqual(creator["status"], REFUSED)
        # Once an accepted read lists the draft its card reserves it: the
        # archive adds nothing more.
        records = accepted_read("cycle-20261028T155000Z-read1", [CALL_A],
                                as_of="2026-10-28T15:50:00Z")
        cards = build_decision_cards(records)
        reserved, _, _ = pending_reservations(
            records, cards, archives=StubArchives(first, retry), at=NOW,
            rights=RIGHTS, transmitted_sells={})
        self.assertEqual(reserved, {})

    def test_overlapping_drafts_on_the_same_shares_are_not_covered(self):
        one = pending("cycle-20261028T140000Z-qkvqcall1",
                      activity_create("201", CALL_A), get(CALL_A))
        two = pending("cycle-20261028T150000Z-qkvqcall2",
                      activity_create("202", CALL_B), get(CALL_B))
        words = []
        for archives in (StubArchives(one), StubArchives(one, two)):
            reserved, _, _ = pending_reservations(
                [], [], archives=archives, at=NOW, rights=RIGHTS,
                transmitted_sells={})
            fewest, most = reserved["QKVQ"]
            # NEXT_RUN asks whether one more standard contract fits.
            words.append(_verdict(CAPACITY, "QKVQ", fewest + 1, most + 1))
        self.assertEqual(words, ["covered", "short"])

    def test_working_orders_no_card_holds_reserve_before_a_create(self):
        sell = {"order_id": "7", "symbol": "QKVQ", "side": "SELL",
                "status": "NEW", "quantity": 1}
        records = orders_read("cycle-20261028T150000Z-orders1", [],
                              as_of="2026-10-28T15:00:00Z",
                              orders=[sell, {**sell, "order_id": "8"}])
        cards = build_decision_cards(records)
        # One of the two working SELL orders is a transmitted card
        # instruction; the other may sell a call on the same shares.
        reserved, _, used = pending_reservations(
            records, cards, archives=None, at=NOW, rights=RIGHTS,
            transmitted_sells={"QKVQ": 1})
        self.assertEqual(reserved, {"QKVQ": (0.0, 1.0)})
        self.assertEqual(used[0]["working_orders"], 1)
        self.assertEqual(_verdict(CAPACITY, "QKVQ", 1.0, 2.0), "covered")
        self.assertEqual(_verdict({"underlyings": {"QKVQ": {
            "free_shares": 100.0}}}, "QKVQ", 1.0, 2.0), "unknown")

    def test_a_stale_delete_identity_is_never_grounded(self):
        undated = {key: value for key, value in R100.items()
                   if key != "creation_time"}
        reused = {**R100, "creation_time": "2026-10-28T09:00:00.000Z"}
        cases = {
            "missing": [get(R101), {"operation": "delete",
                                    "request": {"id": "100"},
                                    "instruction_id": "100"}, get(R101)],
            "uncertain": [get(undated), {"operation": "delete",
                                         "request": {"id": "100"},
                                         "instruction_id": "100"}, get()],
            "still_listed": [get(R100), {"operation": "delete",
                                         "request": {"id": "100"},
                                         "instruction_id": "100"},
                             get(R100)],
        }
        for word, activity in cases.items():
            [finding] = delete_findings([pending(
                "cycle-20261028T100000Z-cleanup1", *activity)])
            self.assertFalse(finding["grounded"], word)
        [uncertain] = delete_findings([pending(
            "cycle-20261028T100000Z-cleanup1", *cases["uncertain"])])
        self.assertIn("identity uncertain", uncertain["explanation"])
        # A delete of a reused id's newer epoch never lands on the older
        # card, and a card never turns deleted on a refused run's word.
        newer = pending("cycle-20261028T100000Z-cleanup1", get(reused),
                        {"operation": "delete", "request": {"id": "100"},
                         "instruction_id": "100"}, get())
        cards = build_decision_cards(live_journal(),
                                     provenance=StubArchives(newer))
        row = state_of(cards, "100")
        self.assertNotIn("destructive_actions", row)
        self.assertEqual(row["state"], "absent_from_listing")

    def test_two_runs_claiming_one_epoch_are_ambiguous_not_joined(self):
        one = pending(MBGROLL3, activity_create("102", R102), get(R102),
                      status=REFUSED)
        other = pending(MBGROLL5, activity_create("102", R102), get(R102),
                        status=REFUSED)
        creator = resolve_creator(epoch_of(
            "102", R102["creation_time"], R102["contract_id_ex"]),
            archived=[one, other])
        self.assertEqual(creator["status"], AMBIGUOUS)
        self.assertNotIn("cycle_id", creator)

    def test_deleted_or_expired_drafts_reserve_nothing(self):
        deleted = pending("cycle-20261028T140000Z-qkvqcall1",
                          activity_create("201", CALL_A), get(CALL_A),
                          {"operation": "delete", "request": {"id": "201"},
                           "instruction_id": "201"}, get())
        self.assertEqual(unlisted_creates([deleted], known=[], at=NOW), [])
        late = datetime(2026, 11, 5, tzinfo=timezone.utc)
        alive = pending("cycle-20261028T140000Z-qkvqcall1",
                        activity_create("201", CALL_A), get(CALL_A))
        self.assertEqual(unlisted_creates([alive], known=[], at=late), [])


# Desk validation round 8, L47, with synthetic contracts: legs 100 (BUY A)
# and 101 (SELL B) deleted with read-back by a refused roll run that saved
# combo 102 (BUY A / SELL B); combo 104 (BUY C / SELL D); 111, a GTC draft
# (BUY A / SELL D) whose saved expiration passed twelve days before the
# fills. Only 102 and 104 filled.
LEG_A, LEG_B, LEG_C, LEG_D = "7000001", "7000002", "7000003", "7000004"
F100 = saved("100", f"{LEG_A}@EUREX", "BUY", 6.0,
             "2026-10-26T14:27:43.753Z", "XYZ")
F101 = saved("101", f"{LEG_B}@EUREX", "SELL", 7.0,
             "2026-10-26T14:27:47.763Z", "XYZ")
F102 = saved("102", f"0;;;{LEG_A}@EUREX/1,{LEG_B}@EUREX/-1", "BUY", -0.5,
             "2026-10-27T14:10:03.637Z", "XYZ")
F104 = saved("104", f"0;;;{LEG_C}@EUREX/1,{LEG_D}@EUREX/-1", "BUY", -0.4,
             "2026-10-27T16:08:08.362Z", "XYZ")
F111 = {**saved("111", f"0;;;{LEG_A}@EUREX/1,{LEG_D}@EUREX/-1", "BUY",
                -0.3, "2026-10-09T19:11:07.758Z", "XYZ"),
        "tif": "GTC", "expiration": "2026-10-16T19:11:07.758Z"}
ROLL_RUN = "cycle-20261027T140038Z-rollrun3"
SESSION_READ = "cycle-20261028T125640Z-sessread1"


def delete(instruction_id):
    return {"operation": "delete", "request": {"id": instruction_id},
            "instruction_id": instruction_id}


def trade(conid, side, at):
    return {"symbol": "XYZ", "side": side, "quantity": 1, "conid": conid,
            "trade_time": at}


def filled_order(row):
    return {"symbol": "XYZ", "side": "BUY", "quantity": 1,
            "status": "FILLED", "conid": row["contract_id_ex"]}


FILLS = [trade(LEG_D, "SELL", "2026-10-28T08:00:36Z"),
         trade(LEG_C, "BUY", "2026-10-28T08:00:36Z"),
         trade(LEG_A, "BUY", "2026-10-28T08:00:30Z"),
         trade(LEG_B, "SELL", "2026-10-28T08:00:30Z")]
ROLL_DELETES = pending(
    ROLL_RUN, activity_create("102", F102), get(F102, F101, F100),
    delete("100"), delete("101"), get(F102), status=REFUSED)


def allocation_journal(*, orders=(filled_order(F102), filled_order(F104)),
                       trades=FILLS):
    records = [
        *accepted_read("cycle-20261009T191608Z-draftread1", [F111],
                       as_of="2026-10-09T19:20:00Z"),
        *accepted_read("cycle-20261026T155344Z-legread1", [F101, F100],
                       as_of="2026-10-26T16:08:22.399Z"),
        *accepted_read("cycle-20261027T170047Z-comboread1", [F104, F102],
                       as_of="2026-10-27T17:19:57.427Z"),
        *orders_read(SESSION_READ, [], as_of="2026-10-28T13:10:55.209Z",
                     orders=list(orders), trades=list(trades)),
    ]
    return [stamped(record, record["payload"].get("completed_at")
                    or "2026-10-28T13:10:55Z") for record in records]


def derived_states(records, **kwargs):
    return sorted(
        (row["payload"]["metadata"]["ibkr_instruction_id"],
         row["payload"]["to_state"])
        for rows in derived_lifecycle_records(records, **kwargs).values()
        for row in rows)


class FillAllocationTests(unittest.TestCase):
    """Desk validation round 8, L47: one broker fill, one instruction."""

    def assert_only_the_combos_filled(self, records, archives,
                                      legs_state="absent_from_listing"):
        cards = build_decision_cards(records, provenance=archives)
        self.assertEqual(
            {instruction_id: state_of(cards, instruction_id)["state"]
             for instruction_id in ("100", "101", "102", "104", "111")},
            {"100": legs_state, "101": legs_state,
             "102": "filled", "104": "filled",
             "111": "absent_from_listing"})
        legs = next(card for card in cards if any(
            row["instruction_id"] == "100"
            for row in card["instruction_states"]))
        rows = rows_by_id(summarise(records, provenance=archives))
        if legs_state == "deleted":
            # Closed: nothing left to ask, so no replaced_by link (L19);
            # each leg's delete still names the combo it made way for.
            self.assertFalse(legs["is_open"])
            self.assertIsNone(legs["replaced_by"])
            self.assertEqual({action["reason"] for row in
                              legs["instruction_states"]
                              for action in row["destructive_actions"]},
                             {"replaced_by_combo"})
            self.assertFalse({"100", "101"} & set(rows))
        else:
            self.assertEqual(legs["replaced_by"]["instruction_id"], "102")
            self.assertEqual(legs["replaced_by"]["state"], "filled")
            self.assertEqual({rows[leg].get("replaced_by") for leg in
                              ("100", "101")}, {"102"})
        self.assertNotIn("111", rows)

    def test_the_live_shape_fills_only_102_and_104(self):
        records = allocation_journal()
        self.assertEqual(derived_states(records), [
            ("102", "executed"), ("102", "submitted"),
            ("104", "executed"), ("104", "submitted")])
        # The roll run's proven deletes end the legs (deleted by the host);
        # without them the legs are only absent from the listing.
        for archives, legs_state in (
                (StubArchives(ROLL_DELETES), "deleted"),
                (StubArchives(), "absent_from_listing"),
                (None, "absent_from_listing")):
            with self.subTest(archives=archives):
                self.assert_only_the_combos_filled(records, archives,
                                                   legs_state)

    def test_without_order_rows_the_newest_epoch_takes_the_fill(self):
        records = allocation_journal(orders=())
        self.assertEqual(derived_states(records), [
            ("102", "executed"), ("104", "executed")])
        self.assert_only_the_combos_filled(records, None)

    def test_a_leg_deleted_with_read_back_never_takes_a_fill(self):
        # A lone fill of contract A (no combo filled): without the run's
        # delete it reads as leg 100's fill; with it, 100 stays gone.
        records = allocation_journal(
            orders=(), trades=[trade(LEG_A, "BUY", "2026-10-28T08:00:30Z")])
        cards = build_decision_cards(records)
        self.assertEqual(state_of(cards, "100")["state"], "filled")
        cards = build_decision_cards(
            records, provenance=StubArchives(ROLL_DELETES))
        self.assertEqual(state_of(cards, "100")["state"], "deleted")
        [action] = state_of(cards, "100")["destructive_actions"]
        self.assertEqual(action["cycle_id"], ROLL_RUN)


# Desk validation round 9, L50, synthetic: tomorrow's Flex statement holds
# the fills of rolls 102 (A/B), 103 (C/D) and 104 (E/F). Legs 100 (BUY A)
# and 101 (SELL B) were deleted with read-back by the roll run that saved
# 102; GTC drafts 107 (C/F), 111 (A/F) and 112 (104's terms) expired on
# 10-16; IBKR then reused ids 100, 101 and 102 for new single calls.
LEG_E, LEG_F, LEG_G, LEG_H, LEG_I = (
    "7000005", "7000006", "7000007", "7000008", "7000009")
L50_103 = saved("103", f"0;;;{LEG_C}@EUREX/1,{LEG_D}@EUREX/-1", "BUY", -1.1,
                "2026-10-27T15:12:02.514Z", "XYZ")
L50_104 = saved("104", f"0;;;{LEG_E}@EUREX/1,{LEG_F}@EUREX/-1", "BUY",
                -0.45, "2026-10-27T16:08:08.362Z", "XYZ")


def draft(instruction_id, contract, limit, created):
    return {**saved(instruction_id, contract, "BUY", limit, created, "XYZ"),
            "tif": "GTC", "expiration": "2026-10-16T19:10:00.000Z"}


L50_DRAFTS = [
    draft("107", f"0;;;{LEG_C}@EUREX/1,{LEG_F}@EUREX/-1", -0.2,
          "2026-10-09T19:10:19.512Z"),
    draft("111", f"0;;;{LEG_A}@EUREX/1,{LEG_F}@EUREX/-1", -0.3,
          "2026-10-09T19:11:07.758Z"),
    draft("112", f"0;;;{LEG_E}@EUREX/1,{LEG_F}@EUREX/-1", -0.45,
          "2026-10-09T19:11:11.920Z"),
]
L50_REUSED = [
    saved("100", f"{LEG_G}@SMART", "SELL", 2.0, "2026-10-28T14:04:57.775Z",
          "AAA"),
    saved("101", f"{LEG_H}@SMART", "SELL", 3.0, "2026-10-28T14:30:00.100Z",
          "BBB"),
    saved("102", f"{LEG_I}@SMART", "SELL", 0.5, "2026-10-28T15:20:00.200Z",
          "CCC"),
]


def flex_leg(order, conid, side, at, price):
    return {"exec_key": f"{order}:{conid}", "conid": conid, "buy_sell": side,
            "quantity": 1 if side == "BUY" else -1, "trade_price": price,
            "date_time": at, "trade_date": at[:8], "notes": "",
            "account": "acct000001", "ib_order_id": order,
            "asset_category": "OPT", "multiplier": 100,
            "underlying_conid": "8000001", "order_time": at}


L50_FILLS = [
    flex_leg("O102", LEG_A, "BUY", "20261028080030", 1.0),
    flex_leg("O102", LEG_B, "SELL", "20261028080030", 1.6),
    flex_leg("O103", LEG_C, "BUY", "20261028080030", 1.0),
    flex_leg("O103", LEG_D, "SELL", "20261028080030", 2.2),
    flex_leg("O104", LEG_E, "BUY", "20261028080036", 1.0),
    flex_leg("O104", LEG_F, "SELL", "20261028080036", 1.5),
]


def l50_journal():
    records = [
        *accepted_read("cycle-20261009T191608Z-draftread1", L50_DRAFTS,
                       as_of="2026-10-09T19:20:00Z"),
        *accepted_read("cycle-20261026T155344Z-legread1", [F101, F100],
                       as_of="2026-10-26T16:08:22.399Z"),
        *accepted_read("cycle-20261027T170047Z-comboread1",
                       [L50_104, L50_103, F102],
                       as_of="2026-10-27T17:19:57.427Z"),
        *accepted_read("cycle-20261028T160000Z-reusedread1", L50_REUSED,
                       as_of="2026-10-28T16:00:00Z"),
    ]
    return [stamped(record, record["payload"].get("completed_at")
                    or "2026-10-28T16:00:00Z") for record in records]


class FlexFillAllocationTests(unittest.TestCase):
    """Desk validation round 9, L50: one Flex execution, one epoch."""

    def observations(self, archives, fills=L50_FILLS):
        from datetime import date

        from ops.flex_fills import match_fills
        from runtime.decision_cards import staged_instructions

        staged = staged_instructions(l50_journal(), provenance=archives)
        match = match_fills(staged, fills, date(2026, 10, 28))
        return match, {(row.instruction_id, row.epoch, row.state)
                       for row in match.observations
                       if row.state != "no_match"}

    def test_the_10_28_statement_fills_only_102_103_and_104(self):
        expected = {
            ("102", "2026-10-27T14:10:03.637000Z", "fill_candidate"),
            ("103", "2026-10-27T15:12:02.514000Z", "fill_candidate"),
            ("104", "2026-10-27T16:08:08.362000Z", "fill_candidate"),
        }
        for archives in (StubArchives(ROLL_DELETES), None):
            with self.subTest(archives=archives):
                match, found = self.observations(archives)
                self.assertEqual(found, expected)
                self.assertEqual(match.unlinked_fill, 0)
                # Every epoch is reported, the reused ids' new ones apart.
                self.assertEqual(len(match.observations), 11)

    def test_a_leg_deleted_with_read_back_takes_no_lone_fill(self):
        lone = [flex_leg("O9", LEG_A, "BUY", "20261028080030", 1.0)]
        _, found = self.observations(None, lone)
        self.assertEqual(found, {
            ("100", "2026-10-26T14:27:43.753000Z", "fill_candidate")})
        # Without leg 100 the lone leg can only be part of roll 102.
        _, found = self.observations(StubArchives(ROLL_DELETES), lone)
        self.assertEqual(found, {
            ("102", "2026-10-27T14:10:03.637000Z", "partial_candidate")})


# Desk validation round 9, L52, with synthetic contracts: after combo 102
# (BUY A / SELL B) filled, IBKR reused id 102 for a covered call (SELL J)
# that a later run staged. A follow-up row naming only id 102 and citing
# the combo's trades closed the call's card as filled.
CALL_LEG = "7000010"
CALL_102 = saved("102", f"{CALL_LEG}@SMART", "SELL", 0.6,
                 "2026-10-28T15:33:20.796Z", "ABC")
CALL_RUN = "cycle-20261028T152713Z-callpremium1"
FOLLOW_UP = "cycle-20261029T143000Z-followup1"
COMBO_FILL = [trade(LEG_A, "BUY", "2026-10-28T08:00:30Z"),
              trade(LEG_B, "SELL", "2026-10-28T08:00:30Z")]


def reused_102(*rows, trades=FILLS):
    create = {"record_type": "order_instruction_event", "payload": {
        "cycle_id": CALL_RUN, "operation": "create", "verified_present": True,
        "instruction_id": "102", "instruction": {key: CALL_102[key] for key in (
            "contract_id_ex", "side", "quantity", "symbol")},
        "at": "2026-10-28T15:43:18Z"}}
    later = [create, *accepted_read(CALL_RUN, [CALL_102],
                                    as_of="2026-10-28T15:40:00Z"),
             *accepted_read(FOLLOW_UP, [CALL_102],
                            as_of="2026-10-29T14:30:00Z")]
    return [*allocation_journal(trades=trades),
            *(stamped(record, "2026-10-29T14:35:00Z") for record in later),
            *rows]


def follow_up(to_state, evidence, *, recommendation_id=CALL_RUN,
              **metadata):
    return {
        "record_type": "lifecycle_event", "created_at": "2026-10-29T14:40:00Z",
        "caused_by": [f"cycle-receipt:{FOLLOW_UP}"],
        "payload": {
            "event_id": f"lifecycle:102-{to_state}-{FOLLOW_UP}",
            "recommendation_id": recommendation_id,
            "from_state": "instruction_created", "to_state": to_state,
            "metadata": {"ibkr_instruction_id": "102", **metadata},
            "evidence": evidence},
    }


def epoch_states(records):
    return {row.get("creation_time"): row["state"]
            for card in build_decision_cards(records)
            for row in card["instruction_states"]
            if row["instruction_id"] == "102"}


class ReusedIdFollowUpTests(unittest.TestCase):
    """Desk validation round 9, L52: a lifecycle row joins the epoch its
    cited rows fill, never a later epoch of the reused id."""

    COMBO = F102["creation_time"]
    CALL = CALL_102["creation_time"]

    def test_the_combos_fill_never_closes_the_reused_call(self):
        trades = [{"tool": "get account trades", "result": COMBO_FILL}]
        for recommendation_id in (FOLLOW_UP, CALL_RUN):
            with self.subTest(recommendation_id=recommendation_id):
                records = reused_102(follow_up(
                    "executed", trades, recommendation_id=recommendation_id))
                self.assertEqual(epoch_states(records), {
                    self.COMBO: "filled", self.CALL: "staged"})
        # The open_instructions recommendation_id (the call's creator).
        card = next(card for card in build_decision_cards(records)
                    if card["card_id"] == f"card:cycle:{CALL_RUN}")
        self.assertTrue(card["is_open"])
        self.assertIn("instruction_evidence_for_ended_epoch:102",
                      card["warnings"])
        row = rows_by_id(summarise(records))["102"]
        self.assertTrue(row["record"].endswith(
            'IBKR reused id 102: add "creation_time": '
            f'"{self.CALL}" to that row\'s metadata.'))

    def test_the_row_joins_the_epoch_its_rows_fill(self):
        # The combo has no fill of its own yet: the row fills it, not the
        # call staged after it.
        records = reused_102(follow_up(
            "executed", [{"tool": "get account trades",
                          "result": {"trades": COMBO_FILL}}]), trades=())
        self.assertEqual(epoch_states(records), {
            self.COMBO: "filled", self.CALL: "staged"})
        records = reused_102(follow_up("executed", [{
            "tool": "get account trades",
            "result": [trade(CALL_LEG, "SELL", "2026-10-29T14:20:00Z")]}]))
        self.assertEqual(epoch_states(records), {
            self.COMBO: "filled", self.CALL: "filled"})

    def test_metadata_creation_time_names_the_epoch(self):
        for created, call_state in ((self.COMBO, "staged"),
                                    (self.CALL, "transmitted")):
            with self.subTest(created=created):
                records = reused_102(follow_up(
                    "submitted", [], creation_time=created))
                self.assertEqual(epoch_states(records), {
                    self.COMBO: "filled", self.CALL: call_state})

    def test_the_combos_fill_confirms_no_reused_epoch(self):
        records = reused_102(follow_up(
            "executed", [{"tool": "get account trades",
                          "result": COMBO_FILL}]))
        confirmed = _host_confirmed(records, accepted_account_reads(records))
        self.assertNotIn(("102", datetime(2026, 10, 28, 15, 33, 20, 796000,
                                          tzinfo=timezone.utc)), confirmed)


if __name__ == "__main__":
    unittest.main()
