# Consequential evidence capture

Schema-v4 cycles at or after `2026-09-19T04:00:00Z`, or cycles declaring
`evidence_coverage_schema_version: 1`, use `evidence_calls`.

Each row wraps an unchanged v4 call:

```json
{
  "producer": "saved_instructions",
  "projection": {
    "extractor": "json_pointer_v1",
    "bindings": [
      {
        "source_path": "/order_instructions",
        "target_path": "/order_instructions"
      }
    ]
  },
  "call": {
    "tool_call_id": "stable-invocation-id",
    "kind": "connector_lookup",
    "tool": "Interactive Brokers (IBKR)",
    "call": {"action": "get_order_instructions", "arguments": {}},
    "result": {"order_instructions": []},
    "provenance": {
      "result_origin": "connector_response",
      "observed_at": "2026-09-19T04:00:00Z",
      "source_refs": [
        {"kind": "uri", "value": "ibkr://account/order-instructions/current"}
      ],
      "capture": {
        "schema_version": 1,
        "representation": "canonical_response",
        "redactions": []
      },
      "web_sources": []
    }
  }
}
```

Producers are `portfolio`, `saved_instructions`, `account_orders`,
`account_trades`, and `market_sessions`. Capture empty connector results; do
not infer emptiness from an omitted call.

For web evidence, write URL refs as `{"kind":"url","value":"https://example.com/report"}`.
Do not use citation markers such as `{"ref_id":"turn0search6","source_type":"web"}`.

Connector responses bind raw result values to the accepted cycle through
`json_pointer_v1`. Values must match canonically and cannot be redacted.
Every present copy of order instructions must match the same captured result.
Connector rows must never use `projection: null`; only host_summary and
host_attestation rows may.

## Value-free account attestation (#416)

`portfolio`, `account_orders`, and `account_trades` rows may use
`provenance.result_origin: "host_attestation"` instead of
`"connector_response"`. The host still reads live IBKR and reports exactly
what it saw, but reports only non-monetary shape: no dollar value, net
liquidation value, cash amount, or P&L may appear anywhere in the result,
checked recursively and case-insensitively by key name. `projection` is
`null`; the runtime derives `/snapshot/positions`, `/snapshot/cash_pct`, and
`/snapshot/position_count` (portfolio), `/snapshot/open_orders` (account_
orders), or `/snapshot/trades` (account_trades) from the attestation itself,
and never invents `/snapshot/net_liquidation_value` or `/snapshot/cash`. A
host-supplied snapshot value that conflicts with the attestation is refused,
as is an attested-and-raw row for the same producer in one cycle.

Shapes (`attestation_schema_version: 1`, exact keys only):

- `portfolio`: `{"position_count": int, "cash_pct": number, "positions":
  [{"symbol": str, "conid": str|int (optional), "asset_class": str, "side":
  "long"|"short", "weight_pct": number}]}`. `position_count` must equal
  `len(positions)`; a position row never carries `quantity`.

Portfolio attention scope (`attestation_schema_version: 2`, portfolio only,
recommended default for new candidates):

```json
{"attestation_schema_version": 2, "position_count": 221, "cash_pct": 4.2,
 "positions_scope": "attention",
 "positions": [{"symbol": "...", "asset_class": "STK", "side": "long",
                "weight_pct": 1.3}]}
```

Publishing the complete holdings list (every held position) trips the
ChatGPT publication safety block and the GitHub write never lands, so v2
publishes only the positions that matter to this cycle. `position_count` is
still the account's TOTAL number of positions. `positions_scope` must be
exactly `"attention"`. `positions` uses the v1 row shape and rules (no
`quantity`, same forbidden-key scan) but lists at most 25 held positions
relevant to this cycle: every held position the research, decision,
opportunity updates, or worker leads reference. It must never be the full
holdings list, `len(positions)` must not exceed `position_count`, and
`position_count` is not compared for equality with `len(positions)`.
Research may only cite `position:<symbol>` for a held position that appears
in this subset, so include every referenced held position. The runtime
derives `/snapshot/positions` from the subset and `/snapshot/position_count`
from the total; a v2 cycle is complete evidence, not partial.
`account_orders` and `account_trades` stay on version 1.
- `account_orders`: `{"orders": [{"order_id": str, "symbol": str, "conid"
  (optional), "side": "BUY"|"SELL", "order_type": str, "status": str,
  "quantity": number}]}`.
- `account_trades`: `{"trades": [{"trade_id": str, "symbol": str, "conid"
  (optional), "side": "BUY"|"SELL", "quantity": number, "trade_time":
  tz-aware ISO}]}`.
- `conid` on an order or trade row is its contract identity (IBKR's orders
  and trades reads list none, so the host adds it only when it can prove
  it): a single contract's conid; for a combo order the staged
  instruction's exact `contract_id_ex` (`0;;;<conid>/<ratio>,...`); for each
  fill of that combo the conid of the leg on the fill's side. From cycles
  after 2026-10-31T00:00:00Z submitted and executed lifecycle rows must cite
  these rows and match the instruction by it
  (`runtime/instruction_binding_cutover.py`), and decision cards infer
  submitted or filled from them (`runtime/instruction_account_match.py`).

`saved_instructions` and `market_sessions` are unaffected; operator
instructions and session clocks are never attested. For `portfolio`,
`account_orders` and `account_trades` the raw `connector_response` form is
kept for historical replay only. Send these three as attestations (the
STRICT-CORE helpers build them): from cycles after 2026-10-31T00:00:00Z a
candidate whose structured fields carry net liquidation, cash, balances,
prices, P&L, position quantities or an account id outside the staged
instruction and the saved-instructions read is refused
(`private_account_data_published`, `runtime/account_data_cutover.py`).

Compute `weight_pct`/`cash_pct` in whichever language the host sandbox runs
(Python or JavaScript); nothing here requires hashing or byte-precise
encoding, so a JS host does not need `crypto` or `TextEncoder`.

A JavaScript host can build the strict core with `host_tools/host_helpers.js`
(plain ES2020, no dependencies): `buildAccountEvidence` emits the four account
rows above, `buildMarketSessions` emits `market_sessions` plus its linked
evidence rows, `copyScheduleContext` fills `schedule_context` from
`next_candidate_template`, and `assembleStrictCore` places them in the
candidate. `node host_tools/js_helpers_test.mjs` rebuilds real accepted
sources through these helpers.

Host summaries use `projection: null`, retain a stable source locator, and are
explicitly not raw connector capture. Each market row cites its session-source
calls through `evidence_tool_call_ids`.

Canonical tool calls use the nested shape shown above: `tool_call_id`, `kind`,
`tool`, `call.action`, `call.arguments`, `result`, and `provenance.*`. Flat
semantic tool-call fields remain accepted for legacy semantic inputs, but new
evidence should use the canonical nested envelope.

Repeated `tool_call_id` values are references to one invocation and therefore
must carry an identical nested call envelope. Different invocations use
different IDs.

## What refuses and what is best-effort (2026-10-14)

Focused host work uses canonical schema 5 with the same account-capture
and private-artifact checks as schema 4. `host_work` is a host-authored
record, not permission to omit account evidence or invent a result.
Its identity, current evidence references, finalized continuation and
non-recommendation decision are validated. For a cycle effective after
2026-10-28T00:00:00Z, an evidence reference that resolves to no current
finding or recorded stage is dropped with a warning
(`dropped:host_work.evidence[<i>]`) while another reference still resolves;
with none left the run is refused. It records only its declared
work, not a full cognitive cycle. See `LLM_HOST_CONTRACT.md`.

Only the strict core refuses a cycle: the `portfolio`, `account_orders`,
`account_trades` and `saved_instructions` rows (attestation shape and
forbidden keys, mixed attested/raw origin, required producers present, their
projections and bindings to `/snapshot/*` and `/order_instructions`), any
unredacted credential, `schedule_context`, a decision with a valid status,
and file/journal integrity (JSON, duplicate keys, cycle id, retry lineage,
input artifacts, order/instruction mutation safety, learning dispositions).

Research and Market Scout tool calls (and their provenance, source refs and
web sources), `market_sessions` evidence rows, and every other research
bookkeeping section are best-effort. A malformed element is dropped or
defaulted, the receipt and FEEDBACK name it as
`semantic_best_effort_dropped:<code>|<pointer>` (or the validator code with
its quarantine action), and the cycle still executes. Dropped evidence is
gone from the cycle, so send it in the documented shape to keep it.

Large connector responses use a single-level result reference:

```json
{"$artifact":{"schema_version":1,"sha256":"<64hex>","byte_length":123,
"media_type":"application/json"}}
```

Store the exact canonical JSON bytes at
`tool_artifacts/sha256/<first-two-hex>/<sha256>.json` in the same private
staging push. Missing, mutable, noncanonical, recursive, symlinked, legacy, or
oversized references fail before a receipt. The journal retains the reference,
not the response body.
