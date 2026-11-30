"""Tell the host why its input was refused, in terms it can act on.

The host has IBKR access and can commit to the repository, but it cannot run
anything here. When the runner refuses an input, the host never finds out: the
error goes to a terminal nobody is watching, and the next scheduled run repeats
the same mistake because nothing told it there was one. That is a loop that
cannot self-correct, and it stalled exactly that way -- the host drifted at
13:03, the runner refused the file, and the 13:03 cycle was simply lost.

An error CODE alone is not enough either. "missing_research" names what failed
but not what would succeed, so acting on it requires guessing the shape. Every
code therefore carries what the runtime expected and what to do instead, and
the feedback file carries a worked example of a well-formed input.

This writes to the input directory rather than the audit journal on purpose.
The journal is the immutable record of what happened; this is a mutable
message addressed to the next run, and conflating the two would put a file the
host is meant to overwrite inside an append-only chain.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from .profile_paths import code_root
from . import decision_card_file, feedback_diet, held_quantities, run_notes
from .evidence_coverage import EVIDENCE_PRODUCERS
from .refusal_fingerprint import canonical_refusal_codes, refusal_fingerprint
from .research_tree import RESEARCH_TREE_SYNTAX
from .schema_invariants import (
    CANONICAL_EXAMPLE_PATH,
    canonical_schema_status,
    inspect_example,
)
from .semantic_candidate import (
    SEMANTIC_INPUT_SCHEMA_VERSION,
    STAGE_OUTPUT_REQUIRED_FIELDS,
)
from .cutover_activation import HOST_RULE as CUTOVER_HOST_RULE
from .cutover_activation import host_view as cutover_host_view
from .research_agenda_cutover import RESEARCH_AGENDA_OPTIONAL_EFFECTIVE_AT
from .instruction_run_leniency import INSTRUCTION_RUN_LENIENCY_EFFECTIVE_AT
from .instruction_evidence_cutover import INSTRUCTION_EVIDENCE_CUTOVER_AT
from .instruction_binding_cutover import INSTRUCTION_BINDING_CUTOVER_AT
from .admission_repair_cutover import ADMISSION_REPAIR_EFFECTIVE_AT
from .buy_to_open_cutover import TRANSMIT_FLAG as BUY_TO_OPEN_TRANSMIT_FLAG
from .call_coverage import (
    SHORT_FLAG as CALL_SHORT_FLAG, UNKNOWN_FLAG as CALL_UNKNOWN_FLAG,
)
from .option_tick import CARD_NOTE as OPTION_TICK_CARD_NOTE
from .manifest_best_effort_cutover import TOOL_MANIFEST_DROPPED
from .put_cash_coverage_cutover import RIGHT_UNKNOWN_FLAG
from .thesis_required_sale import (
    CARD_KEY as THESIS_CARD_KEY,
    CARD_PREFIX as THESIS_CARD_PREFIX,
    CITE_FIELD as THESIS_CITE_FIELD,
    CODE as THESIS_SALE_CODE,
)
from .market_scout_cutover import (
    MARKET_SCOUT_OPTIONAL_EFFECTIVE_AT,
    market_scout_optional,
)
from .learning_dispositions_cutover import (
    LEARNING_DISPOSITIONS_SPARSE_EFFECTIVE_AT,
    sparse_learning_dispositions_allowed,
)
from .compact_stage_status import (
    COMPACT_ROW_FIELDS,
    COMPACT_STAGE_SHAPE,
    COMPACT_STAGE_STATUS_EFFECTIVE_AT,
    uses_compact_stage_status,
)
from .worker_research_dispositions import (
    WORKER_CEREMONY_RETIRED_EFFECTIVE_AT,
    WORKER_LEAD_TEST_STATUS_DEFAULT,
)

FEEDBACK_FILENAME = "FEEDBACK.json"
# docs/INSTRUCTION_RUNS.md: the cycles the instruction-run leniency covers.
VERIFIED_INSTRUCTION_RUN_TEXT = (
    "a verified instruction run (as_of after "
    f"{INSTRUCTION_RUN_LENIENCY_EFFECTIVE_AT}, decision.status recommended, "
    "and an order_instruction_activity create whose instruction id a later "
    "get in the same candidate lists)"
)
STAGE_PLAN_LENIENCY_TEXT = (
    "In " + VERIFIED_INSTRUCTION_RUN_TEXT + " this is only a warning when "
    "every core stage output is present: the host-inserted stage is dropped "
    "and the core dependencies are rebuilt from the canonical stage graph. "
    "A missing core stage output still refuses."
)
# runtime/instruction_evidence_cutover.py: zero rolls, follow-up words and
# expiry recreates.
AFTER_INSTRUCTION_EVIDENCE_CUTOVER_TEXT = (
    f"For cycles with as_of after {INSTRUCTION_EVIDENCE_CUTOVER_AT}"
)
# runtime/instruction_binding_cutover.py: lifecycle evidence bound to the
# cycle's own account reads, by contract (L22), and absent_from_listing (L23).
AFTER_INSTRUCTION_BINDING_CUTOVER_TEXT = (
    f"For cycles with as_of after {INSTRUCTION_BINDING_CUTOVER_AT}"
)
# How a follow-up row cites account evidence once it is bound (L22).
BOUND_ACCOUNT_EVIDENCE_TEXT = (
    "Give each orders and trades row you pass to buildAccountEvidence a "
    "conid when you can prove it (a single contract's conid; for a combo "
    "order the saved instruction's exact contract_id_ex when the order's "
    "description names the same legs, side and quantity; for each fill "
    "of that combo the conid of the leg on its side). The evidence result "
    "is that orders row (or the list of trades rows) exactly as passed, "
    "without order_id or trade_id."
)
ALLOWED_EVIDENCE_PRODUCERS_TEXT = ", ".join(sorted(EVIDENCE_PRODUCERS))

# These static explanations are already pinned by prompt_invariants.py in the
# standing prompt. Keeping another copy in every FEEDBACK.json repeated about
# 4.8 KB per cycle without adding current evidence. The summary functions keep
# their own documentation for direct callers; only the recurring host payload
# drops the duplicate prose. A section whose meaning the standing prompt no
# longer states (market scout, candidate registry, tool inventory, agenda,
# coverage, goals) keeps its explanation here: FEEDBACK is the only place the
# host learns what those sections mean.
PROMPT_DUPLICATE_GUIDANCE_PATHS: tuple[tuple[str, ...], ...] = (
    ("recent_reasoning",),
    ("recent_input_selection",),
    ("decision_outcomes",),
    ("open_recommendations",),
    ("instruction_reconciliation",),
    ("empirical_calibration",),
    ("open_experiments",),
    ("lessons",),
    # tool_provenance keeps its guidance: "hashes do not prove the connector
    # returned it" is a trust-boundary caveat, not a restatement of the
    # prompt. Removing it would let a reader assume provenance is attestation.
    ("goal_attribution",),
    ("research_value_census",),
    ("opportunity_ledger",),
    ("forecast_outcomes",),
    ("forecast_ledger",),
    ("forecast_assessment",),
    ("learning_dispositions",),
)


def _drop_prompt_duplicate_guidance(payload: dict[str, Any]) -> None:
    """Remove only static guidance whose prompt semantics are gated."""
    for path in PROMPT_DUPLICATE_GUIDANCE_PATHS:
        current: Any = payload
        for key in path:
            if not isinstance(current, dict):
                break
            current = current.get(key)
        else:
            if isinstance(current, dict):
                current.pop("what_this_means", None)


# R8 (#416): a manifest is never repaired, only dropped. The builder
# carries the last finalized inventory forward whenever it is omitted.
TOOL_MANIFEST_FIX = (
    "Remove /tool_manifest_report and never send it again: the Mac carries "
    "the last finalized inventory forward (prompts/host-task.md CANDIDATE). "
    "Keep everything else unchanged, including any IBKR instruction this "
    "run created and its decision."
)

VALIDATION_READ_THIS_FIRST = (
    "This is the staging validator's reply to your last candidate. "
    "Templates and run guidance are in host_input/FEEDBACK.json; "
    "this receipt is not a candidate template. "
    "If 'refused' is non-empty, commit a corrected NEW file under "
    "host_staging/; never write host_input/ directly. "
    "Read retry_contract first, before older refusal history. "
    "Only the strict core refuses: account evidence (portfolio, "
    "account_orders, account_trades, saved_instructions attestations, "
    "projections and bindings), schedule_context, decision.status, "
    "credentials, file/journal integrity, and stage dependency consistency. Everything else (research, "
    "tool calls, Market Scout, agenda, stage outputs, opportunities, "
    "memory, goals, market sessions) is best-effort: a malformed part is "
    "dropped or defaulted and listed in "
    "staging_intake.promoted_with_warnings, and the cycle still runs."
)

# How to rebuild strict-core account evidence. qxvyroll1, dailyriskdigest5
# and dailyriskdigest6 (2026-10-28) were each refused for hand-built or
# mixed account evidence the helpers would have emitted correctly.
REBUILD_ACCOUNT_EVIDENCE_TEXT = (
    "Rebuild the account rows from this run's own IBKR reads: paste the "
    "STRICT-CORE HELPERS, call A=buildAccountEvidence({cycleId, observedAt, "
    "portfolio:{positionCount, cashPct, positions}, orders, trades, "
    "savedInstructionsResult, calls}), then assembleStrictCore(candidate, "
    "{accountEvidence:A, marketSessions:M, scheduleContext:S}) and publish "
    "its evidence_calls unchanged: each row is {producer, projection, call} "
    "with the whole tool call (tool_call_id, kind, tool, call, result, "
    "provenance) nested inside call. If buildAccountEvidence throws, fix "
    "the value it names and call it again (\"positions0.side: long|short\": "
    "IBKR lists LONG or SHORT, pass it lowercased); never hand-write, "
    "flatten or re-wrap a row instead."
)

HOST_HELPER_ASSEMBLY_TEXT = (
    "STRICT-CORE call shapes (helpers stay inline in the brief): "
    "r=await captureRead(()=>tool(...)); calls and market evidence use "
    "read:r, mapped from r.result, never restamped. "
    "calls.action is the observed tool-action string, not a request "
    "descriptor; bind arguments from that same actual request. "
    "A=buildAccountEvidence({cycleId,portfolio:{positionCount,cashPct,positions},"
    "orders,trades,savedInstructionsResult,calls}); "
    "M=buildMarketSessions({cycleId,markets}); markets contains EU and US. "
    "SC=copyScheduleContext(FEEDBACK,{started_at,source_observed_at:r.observed_at,"
    "trigger:'scheduled',intervention:'none',prior_run_outcome}); "
    "assembleStrictCore(candidate,{accountEvidence:A,marketSessions:M,"
    "scheduleContext:SC}); load host_tools/preflight.js, then "
    "preflight(candidate,FEEDBACK) before the write. "
    "Use the TOTAL positionCount and at most twenty-five held attention rows "
    "per next_run_guide.positions. Keep {producer,call:whole tool call}, "
    "not call_id rows or manual projections. schedule_contract.anchor_at, "
    "not anchor_utc; offsets required; expected_slot is derived from this "
    "run, never copied from anchor or a prior slot. Order symbol is the "
    "underlying; conid only when proven (combo: contract_id_ex). "
    "prior_run_outcome: landed only with STAGE CHECK/listing proof, "
    "write_blocked, read_failed:<tool>, code_error:<msg>, or unknown. "
    "A completed stage requires completed dependencies; never invent a "
    "pass. A completed pass with gaps uses partial evidence and blockers, "
    "not skipped."
    " An account_trades attestation may use any successful bounded read "
    "from this run with that read's own arguments and observed_at. A later "
    "empty response does not retract that observed history. State the "
    "window and any disagreement; never claim complete history from a "
    "bounded response. Never mix responses or restamp the earlier one; "
    "an empty list is valid too, "
    "so never drop the account_trades producer."
)

STAGE_WRITE_GUIDANCE = (
    "Paste stageWrite from the inline brief, then preflight the candidate. "
    "Call stageWrite(path, JSON.stringify(candidate), write, read, pause, FEEDBACK) once. "
    "It runs preflight on those exact bytes before any write or read; a "
    "construction error never reaches GitHub. Missing FEEDBACK fails locally. "
    "The final check receives those exact bytes; if text is already "
    "serialized, preflight(candidate,FEEDBACK,text) checks that serialization. "
    "write(path,text) awaits the existing GitHub create_file with exactly "
    "that path and content; read(path) awaits its get_file_contents; "
    "pause(milliseconds) waits without another write. The helper owns the "
    "exact text, checks fixed git-blob vectors before writing, computes "
    "its expected digest itself and verifies the returned blob SHA. Never "
    "type, paste or replace an expected SHA. It records both results even "
    "when a tool throws. Only an exact internal-tool failure plus a "
    "not-found read permits its single retry: it waits thirty seconds, "
    "reads again and retries identical bytes only if still not found. "
    "A false-negative not-found that becomes visible never retries. "
    "Missing pause disables retry. Never a caller retry, alternate "
    "endpoint, re-encoding, or retry after a safety or permission message. "
    "If the whole code call has no surfaced result, report unverified "
    "and leave a run note, never guess that the write failed."
)

# Every code validate_input can emit. The test suite refuses a code with no
# entry here, so a new refusal cannot ship as an unexplained one.
REFUSAL_GUIDANCE: dict[str, dict[str, str]] = {
    "instruction_run_leniency": {
        "means": "In " + VERIFIED_INSTRUCTION_RUN_TEXT + ", a paperwork "
                 "problem at the named pointer that refuses other cycles "
                 "was downgraded: the runtime ran no specialist stage, "
                 "deselected the named specialist or replaced the Market "
                 "Scout report with the empty default, and the cycle and its "
                 "IBKR instruction were recorded.",
        "fix": "Nothing to retry. Next run send that section in its "
               "documented shape. The leniency never covers account "
               "evidence, market sessions, schedule_context, "
               "decision.status, credentials or a missing core stage "
               "output; flat account evidence rows the builder cannot map "
               "still refuse, so build evidence_calls with the STRICT-CORE "
               "HELPERS (buildAccountEvidence).",
    },
    "semantic_best_effort_dropped": {
        "means": "A best-effort part of your semantic candidate (research, "
                 "a tool call, Market Scout, agenda, a stage output label, "
                 "an opportunity update, market-session evidence, ...) was "
                 "malformed. The runtime dropped or defaulted the element at "
                 "the named pointer and the cycle still executed and counts.",
        "fix": "Nothing to retry. Emit that element in the documented shape "
               "next cycle so its content is kept; do not invent values to "
               "fill it.",
    },
    "malformed_json": {
        "means": "The file is not valid JSON, so nothing in it could be read.",
        "fix": "Re-emit the file as strict JSON. The usual causes are a "
               "trailing comma after the last item in an object or array, a "
               "single-quoted string, an unquoted key, a comment, or a "
               "truncated write. The detail includes line, column, character "
               "offset, and escaped nearby text. Extra data with open_depth=0 "
               "means the root object was closed before a later top-level "
               "fragment. Check the closing braces around "
               "tool_manifest_report: manifest_discrepancies and "
               "unreachable_manifest_connectors remain inside it, while "
               "tool_provenance is a later top-level sibling. Rebuild from "
               "the schema and commit a new staging file; nothing else about "
               "the refused cycle was examined.",
    },
    "host_input_not_json_sentinel": {
        "means": "The staged file contains a placeholder word rather than a "
                 "cycle document.",
        "fix": "Create a new candidate from the complete schema. Never commit "
               "PLACEHOLDER, TODO, or TBD as host input.",
    },
    "host_input_not_utf8": {
        "means": "The staged file is not valid UTF-8 text.",
        "fix": "Create a new UTF-8 JSON candidate. The detail gives the first "
               "undecodable byte offset; the original bytes were archived.",
    },
    "duplicate_json_key": {
        "means": "A JSON object repeats a key, so a normal parser would "
                 "silently discard one of the conflicting values.",
        "fix": "Create a new candidate with each object key exactly once. The "
               "detail names the duplicated key.",
    },
    "semantic_patch_invalid": {
        "means": "The compact correction did not materialize a full semantic "
                 "document, so no cycle was validated from it.",
        "fix": "Read the error detail and compare the patch with "
               "schemas/host_semantic_patch_v2.example.json. Verify the "
               "refused archive SHA and base candidate ID, use a new output "
               "filename, and match each pre-image and array identity to "
               "the immutable source. If the base is malformed, supply "
               "bounded, context-checked punctuation edits against the "
               "original archive or submit a complete strict-JSON semantic "
               "source instead.",
    },
    "missing_snapshot": {
        "means": "The top-level 'snapshot' key was absent or was not an object.",
        "fix": "Include 'snapshot' as an object holding the IBKR observation: "
               "source, as_of and order_submission_used. Positions, cash_pct "
               "and position_count come from buildAccountEvidence's "
               "value-free rows; never send balances (net liquidation, cash).",
    },
    "contradictory_source": {
        "means": "Top-level 'source' and snapshot.source disagree.",
        "fix": "State it once. If both appear they must be identical; nothing "
               "here can tell which one is wrong.",
    },
    "contradictory_as_of": {
        "means": "Top-level 'as_of' and snapshot.as_of disagree.",
        "fix": "State it once. Two different observation times mean one of them "
               "does not describe this snapshot.",
    },
    "contradictory_order_submission_used": {
        "means": "Top-level and snapshot 'order_submission_used' disagree.",
        "fix": "State it once, as false. A safety declaration that contradicts "
               "itself is not a declaration.",
    },
    "source_must_be_ibkr": {
        "means": "The snapshot did not declare IBKR as its source.",
        "fix": "Set source to 'ibkr'. Portfolio reasoning runs only against a "
               "live brokerage observation, never against recalled figures.",
    },
    "missing_as_of": {
        "means": "The snapshot did not say when it was observed.",
        "fix": "Set as_of to the observation time in ISO 8601 with an explicit "
               "timezone, for example 2026-09-16T14:01:25Z.",
    },
    "unparseable_as_of": {
        "means": "as_of was present but is not a parseable ISO 8601 timestamp.",
        "fix": "Use ISO 8601 with an explicit timezone, for example "
               "2026-09-16T14:01:25Z. A bare date or a naive local time is "
               "ambiguous in an hourly chain.",
    },
    "as_of_without_timezone": {
        "means": "as_of parsed but carries no timezone, e.g. "
                 "'2026-09-16 14:01:25'.",
        "fix": "Add an explicit offset: 2026-09-16T14:01:25Z. A naive local "
               "time is ambiguous by the offset, so the receipt would be "
               "anchored to a moment that cannot be resolved later.",
    },
    "as_of_in_future": {
        "means": "A newly staged cycle claimed an observation time more than "
                 "15 minutes ahead of the validator clock.",
        "fix": "Refresh current time and evidence, then use the actual "
               "timezone-qualified observation timestamp. Do not copy a "
               "future session time to make a follow-up appear later.",
    },
    "order_submission_declaration_required": {
        "means": "'order_submission_used' was absent.",
        "fix": "State it explicitly as false. Silence is not a denial: an "
               "absent declaration cannot be read as 'no orders were sent'.",
    },
    "live_order_submission_forbidden": {
        "means": "'order_submission_used' was anything other than false.",
        "fix": "This runtime never submits live orders. Propose instructions "
               "for review; do not submit and then declare it.",
    },
    "missing_research": {
        "means": "'research' was absent, empty, or not a list.",
        "fix": "Send a non-empty LIST, one object per research question: "
               "{'question': ..., 'finding': ..., 'tool_calls': [...]}. A "
               "single object with one shared tool_calls array is refused "
               "because it cannot show which evidence produced which finding.",
    },
    "research_entry_not_an_object": {
        "means": "An element of the 'research' list was not an object.",
        "fix": "Each element must be an object with question, finding and "
               "tool_calls.",
    },
    "research_without_question": {
        "means": "A research row did not say what was asked.",
        "fix": "Give each row a non-empty 'question'. A finding with no "
               "question cannot be judged relevant later.",
    },
    "research_without_finding": {
        "means": "A research row did not say what was concluded.",
        "fix": "Give each row a non-empty 'finding' stating what the evidence "
               "showed.",
    },
    "research_without_tool_calls": {
        "means": "A research row carried a conclusion with no evidence.",
        "fix": "Give each row a non-empty 'tool_calls' list recording the calls "
               "that produced the finding. A pass that genuinely used no tools "
               "is not research and should not be reported as research.",
    },
    "tool_call_not_an_object": {
        "means": "An element of a 'tool_calls' list was not an object.",
        "fix": "Each call must be an object: "
               "{'tool': ..., 'call': ..., 'result': ...}.",
    },
    "tool_call_without_tool": {
        "means": "A tool call did not name the tool that was invoked.",
        "fix": "Set a non-empty 'tool', for example 'Interactive Brokers "
               "(IBKR)'. Evidence that cannot be attributed cannot be checked.",
    },
    "tool_call_without_result": {
        "means": "A tool call had no 'result' key.",
        "fix": "Include 'result', even when it is empty. An empty result such "
               "as {'orders': []} is a real answer; an absent one means nothing "
               "came back, and a call that returned nothing is not evidence.",
    },
    "tool_provenance_invalid": {
        "means": "A full-cycle research tool call did not distinguish the "
                 "committed result from its source provenance.",
        "fix": "For schema v4, give every call a stable tool_call_id, kind, "
               "and call object with exact action plus JSON arguments. Add "
               "provenance with result_origin, timezone-qualified observed_at, "
               "source_refs, capture, and web_sources. Connector responses "
               "must be JSON values, never Python-repr strings. Use "
               "host_summary only for host prose and label its capture "
               "host_summary_no_response. Redactions require explicit markers "
               "and cannot target investment-evidence fields. The research "
               "finding remains the separate interpretation.",
    },
    "tool_call_id_conflict": {
        "means": "One tool_call_id described different invocations or "
                 "responses in the same cycle.",
        "fix": "Reuse a tool_call_id only for byte-identical references to "
               "the same call, provenance, and result. Give every distinct "
               "invocation a new stable tool_call_id.",
    },
    "large_tool_result_requires_artifact_ref": {
        "means": "A large connector response was embedded directly and would "
                 "be copied into permanent stage records.",
        "fix": "Store canonical JSON under tool_artifacts/sha256 and replace "
               "result with its schema-1 $artifact reference.",
    },
    "input_artifact_requires_schema_v4": {
        "means": "An out-of-line result reference appeared in a legacy input.",
        "fix": "Use $artifact references only in schema-v4 cycles.",
    },
    "input_artifact_reference_fields": {
        "means": "A result reference had unknown or missing fields.",
        "fix": "Use exactly schema_version, sha256, byte_length, and "
               "media_type under the single $artifact key.",
    },
    "input_artifact_reference_schema": {
        "means": "A result reference used an unsupported schema.",
        "fix": "Set $artifact.schema_version to 1.",
    },
    "input_artifact_reference_sha256": {
        "means": "A result reference lacked a lowercase 64-character digest.",
        "fix": "Hash the exact canonical JSON bytes with SHA-256.",
    },
    "input_artifact_reference_byte_length": {
        "means": "A result reference declared an invalid or oversized length.",
        "fix": "Use the exact canonical byte length within the artifact limit.",
    },
    "input_artifact_reference_media_type": {
        "means": "A result reference did not declare canonical JSON.",
        "fix": "Set media_type to application/json.",
    },
    "input_artifact_missing": {
        "means": "A referenced response is absent from the private store.",
        "fix": "Commit the canonical artifact file in the same staging push.",
    },
    "input_artifact_file_too_large": {
        "means": "A referenced artifact exceeds the private artifact limit.",
        "fix": "Use a bounded connector response or split the evidence into "
               "separate source-backed calls.",
    },
    "input_artifact_size_mismatch": {
        "means": "A referenced artifact's actual and declared sizes differ.",
        "fix": "Recompute the reference from the exact canonical bytes.",
    },
    "input_artifact_hash_mismatch": {
        "means": "A referenced artifact no longer matches its digest.",
        "fix": "Never overwrite content-addressed files. Restore the bytes or "
               "create a new digest and candidate.",
    },
    "input_artifact_not_json": {
        "means": "A referenced connector response is not JSON.",
        "fix": "Store valid canonical JSON or use an explicit host_summary.",
    },
    "input_artifact_not_canonical_json": {
        "means": "A referenced response is JSON but not canonical bytes.",
        "fix": "Use sorted keys, compact separators, UTF-8, and one trailing "
               "newline.",
    },
    "input_artifact_symlink_forbidden": {
        "means": "A referenced artifact path traversed a symbolic link.",
        "fix": "Commit a regular file at the derived content-addressed path.",
    },
    "input_artifact_recursive_reference": {
        "means": "A referenced artifact body was itself another reference.",
        "fix": "References are single-level. Store the final JSON body.",
    },
    "capture_unredacted_credential": {
        "means": "A result or request contained a credential-shaped value "
                 "outside the declared redaction contract. Candidate bytes "
                 "were erased after recording their whole-file digest.",
        "fix": "Replace the value with __SOVEREIGN_REDACTED__ and declare the "
               "typed credential pointer in capture redactions or "
               "request_redactions. Never resend the raw secret.",
    },
    "semantic_candidate_invalid": {
        "means": "The smaller semantic candidate is missing substantive "
                 "content or contains a value the deterministic builder "
                 "cannot map without guessing.",
        "fix": "Change the exact semantic JSON pointer in the retry contract. "
               "Do not add cognitive_stages or canonical provenance wrappers. "
               "Full canonical validation is pending until the builder succeeds.",
    },
    "semantic_input_schema_version_required": {
        "means": "A staged .semantic.json file omitted the required semantic "
                 "input schema version and cannot use the canonical host-input "
                 "contract as an alias.",
        "fix": "For a genuine semantic candidate, add "
               "semantic_input_schema_version 1 to its verified current "
               "source, then repair every other reported target. If this is "
               "canonical input renamed .semantic.json, copy "
               "schemas/host_semantic_v1.example.json and author its "
               "semantic fields instead. Do not emit cognitive_stages.",
    },
    "semantic_json_line_too_long": {
        "means": "The semantic candidate contains a dense line that is hard "
                 "to inspect and has repeatedly correlated with malformed "
                 "nested JSON.",
        "fix": "Re-emit strict pretty-printed JSON with normal indentation.",
    },
    "web_sources_excerpt_total_too_large": {
        "means": "The cycle retained too much source excerpt text.",
        "fix": "Keep each excerpt at 500 characters or less and the cycle "
               "total at 2,000 characters or less. Use locator_only when no "
               "bounded excerpt is needed.",
    },
    "evidence_coverage_schema_version_invalid": {
        "means": "A cycle subject to consequential evidence coverage did not "
                 "declare evidence coverage schema version 1.",
        "fix": "Set evidence_coverage_schema_version to 1 and provide "
               "evidence_calls for every required producer.",
    },
    "evidence_calls_must_be_a_list": {
        "means": "Consequential evidence calls were absent or malformed.",
        "fix": "Provide evidence_calls as a list of producer/projection/call "
               "wrappers. Keep each nested call as the ordinary v4 envelope.",
    },
    "evidence_call_invalid": {
        "means": "A consequential producer call or projection binding was "
                 "malformed, unresolved, redacted, or did not match the cycle.",
        "fix": "Use producer, projection, and call only. Allowed producers: "
               f"{ALLOWED_EVIDENCE_PRODUCERS_TEXT}. Web/research sources go "
               "in provenance.web_sources or research[].tool_calls, not "
               "top-level evidence_calls. Connector rows need json_pointer_v1 "
               "projection; binding source_path must be a byte-identical "
               "structural copy of this cycle's call result at that path, "
               "with same field names, no renaming, never prior-cycle data. "
               "Host summaries use null projection and a stable source ref. "
               "provenance:call_action_required means call.call.action must "
               "be a non-empty observed action string, not an object. It "
               "does not ask for a field named call_action. Rebuild with the "
               "actual action and its bound arguments; never invent either.",
    },
    "carry_forward_fields_must_be_list": {
        "means": "unchanged_from_prior was not a list of field names.",
        "fix": "Use a JSON list containing only market_scout_report, "
               "research_agenda, tool_manifest_report, portfolio_positions, "
               "or portfolio_balances.",
    },
    "carry_forward_forbidden": {
        "means": "The cycle tried to reuse a field that must be fresh.",
        "fix": "Remove the named field from unchanged_from_prior and supply "
               "its current-cycle value.",
    },
    "carry_forward_missing_prior": {
        "means": "No finalized prior cycle can supply the requested field.",
        "fix": "Supply the field in this cycle. Only finalized journal "
               "records are eligible carry sources.",
    },
    "carry_forward_exhausted": {
        "means": "The field reached its consecutive carry limit.",
        "fix": "Refresh the named field from current evidence.",
    },
    "carry_forward_forecast_forbidden": {
        "means": "A carried cycle attempted to register a forecast.",
        "fix": "Refresh every carried field before registering the forecast.",
    },
    "carry_forward_instruction_mutation_forbidden": {
        "means": "A carried cycle attempted a saved-instruction mutation.",
        "fix": "Refresh every carried field before creating or deleting a "
               "saved instruction.",
    },
    "portfolio_carry_forward_invalid": {
        "means": "unchanged_from_prior declared portfolio_positions and/or "
                 "portfolio_balances, but a mechanical guard the runtime "
                 "checks itself refused one of them (the detail names "
                 "which field). The detail's reason: trades_since_prior "
                 "(account_trades shows a fill at or after the prior "
                 "observation of THAT field), trades_unverifiable (a trade "
                 "row has no parseable timestamp, so 'no trade since' "
                 "cannot be proven), prior_too_old (the prior observation "
                 "is older than the age bound -- positions: 72h while every "
                 "market is closed, 24h the moment any market is open; "
                 "balances: always 72h -- or its timestamp is unparseable), "
                 "no_prior (no finalized, accepted prior cycle carries a "
                 "complete snapshot for that field), or "
                 "balances_must_be_fresh_while_market_open "
                 "(portfolio_balances can never be carried while any "
                 "market is open -- net_liquidation_value/cash must be a "
                 "real reading whenever a market could move them).",
        "fix": "Remove the named field from unchanged_from_prior and send "
               "this cycle's value-free portfolio attestation "
               "(buildAccountEvidence) unchanged. The declaration is not a "
               "no-op beside a helper row: the Mac still applies the carry, "
               "and carried positions conflict with the attested list "
               "(account_attestation_invalid:portfolio:snapshot_conflict). "
               "Never declare portfolio_balances and "
               "never send snapshot.net_liquidation_value or cash: the "
               "attestation publishes no balances, and from cycles after "
               "2026-10-31T00:00:00Z a raw balance refuses the cycle "
               "(private_account_data_published).",
    },
    "partial_cycle_forecast_outcome_forbidden": {
        "means": "A research-only partial cycle attempted to settle a "
                 "forecast.",
        "fix": "Correct the evidence advisory first, then submit the outcome "
               "from a complete cycle.",
    },
    "partial_cycle_instruction_mutation_forbidden": {
        "means": "A research-only partial cycle attempted to create or "
                 "delete a saved instruction.",
        "fix": "Correct the evidence advisory before mutating an instruction.",
    },
    "partial_cycle_instruction_lifecycle_forbidden": {
        "means": "A research-only partial cycle attempted to advance a "
                 "consequential instruction lifecycle state.",
        "fix": "Correct the evidence advisory before recording that lifecycle "
               "transition.",
    },
    "partial_cycle_tool_probation_forbidden": {
        "means": "A research-only partial cycle attempted to persist a tool "
                 "probation verdict.",
        "fix": "Correct the evidence advisory before grading the tool.",
    },
    "tool_probations_must_be_a_list": {
        "means": "tool_probations was not a list.",
        "fix": "Use a list with one object per tool verdict.",
    },
    "tool_probations_too_many": {
        "means": "One cycle attempted too many tool verdicts.",
        "fix": "Keep the cycle focused and submit at most eight verdicts.",
    },
    "tool_probations_require_schema_v3": {
        "means": "Tool probation requires a structured full-cycle input.",
        "fix": "Use host_input_schema_version 3 or 4.",
    },
    "tool_probation_invalid": {
        "means": "A tool probation row has an invalid field, inventory "
                 "reference, assessment, capability review, or call.",
        "fix": "Use the exact probation contract and bind it to one finalized "
               "tool inventory plus current-cycle evidence calls.",
    },
    "tool_probation_duplicate_id": {
        "means": "The probation id was already used.",
        "fix": "Use a new probation_id and supersede the active verdict.",
    },
    "tool_probation_duplicate_tool": {
        "means": "One cycle supplied multiple verdicts for the same action.",
        "fix": "Submit one verdict per connector/action pair.",
    },
    "tool_probation_supersession_required": {
        "means": "The action already has an active probation verdict.",
        "fix": "Set supersedes_probation_id to the active verdict id.",
    },
    "tool_probation_supersession_invalid": {
        "means": "The superseded verdict is missing, retired, or for another "
                 "action.",
        "fix": "Supersede the current active verdict for the same connector "
               "and action.",
    },
    "partial_cycle_instruction_expiry_mutation_forbidden": {
        "means": "A research-only partial cycle attempted to delete or "
                 "recreate an expiring saved instruction.",
        "fix": "Correct the evidence advisory before mutating the instruction; "
               "let_expire remains available without a mutation.",
    },
    "instruction_expiry_decisions_must_be_a_list": {
        "means": "instruction_expiry_decisions was not a list.",
        "fix": "Use a list with one standing decision per expiring instruction.",
    },
    "instruction_expiry_decisions_too_many": {
        "means": "One cycle supplied too many expiry decisions.",
        "fix": "Submit at most eight decisions in one cycle.",
    },
    "instruction_expiry_decisions_require_schema_v3": {
        "means": "Expiry decisions require a structured full-cycle input.",
        "fix": "Use host_input_schema_version 3 or 4.",
    },
    "instruction_expiry_decision_invalid": {
        "means": "An expiry decision did not match the captured instruction, "
                 "required activity sequence, evidence, or replacement id.",
        "fix": "Bind the decision to the exact saved-instructions read. Delete "
               "requires delete then get; recreate requires delete, create, "
               "then get with a new id.",
    },
    "instruction_expiry_decision_duplicate_id": {
        "means": "The decision id was already used.",
        "fix": "Use a new decision_id and supersede the active decision.",
    },
    "instruction_expiry_decision_duplicate_instruction": {
        "means": "One cycle supplied multiple decisions for the same observed "
                 "instruction expiration.",
        "fix": "Submit one standing decision for the instruction/expiration.",
    },
    "instruction_expiry_decision_supersession_required": {
        "means": "A standing decision already exists for this expiration.",
        "fix": "Set supersedes_decision_id to the active decision id.",
    },
    "instruction_expiry_decision_supersession_invalid": {
        "means": "The superseded decision is missing, retired, or belongs to "
                 "another instruction/expiration.",
        "fix": "Supersede the active decision for the exact same pair.",
    },
    "evidence_producer_missing": {
        "means": "No evidence_calls row names this required account or "
                 "session producer. Usually the reads were written as flat "
                 "tool-call rows (tool_call_id, kind, tool and result at the "
                 "row's top level, the research[].tool_calls shape) instead "
                 "of the helpers' {producer, projection, call} rows, so the "
                 "Mac cannot map them; otherwise the read was left out.",
        "fix": REBUILD_ACCOUNT_EVIDENCE_TEXT + " Never infer an empty "
               "result from an omitted connector read, and keep research "
               "reads in research[].tool_calls. The instruction-run "
               "leniency does not cover a flat row: even "
               + VERIFIED_INSTRUCTION_RUN_TEXT + " refuses until the "
               "helpers emit the row.",
    },
    "account_attestation_invalid": {
        "means": "A host_attestation portfolio/account_orders/account_trades "
                 "row (#416) failed its value-free shape check: an unknown "
                 "or missing field, a bad schema_version/side/weight_pct/"
                 "quantity/trade_time, a v1 position_count that does not "
                 "equal len(positions), a v2 (attention scope) portfolio "
                 "whose positions_scope is not \"attention\" or whose "
                 "positions list is longer than position_count or than 25 "
                 "rows, a forbidden dollar-shaped key anywhere in "
                 "the result, a host-supplied snapshot value that conflicts "
                 "with the attestation, or an attested-and-raw row for the "
                 "same producer in one cycle.",
        "fix": "Match EVIDENCE_CAPTURE_CONTRACT.md's attestation shape "
               "exactly: position_count/cash_pct/positions for portfolio, "
               "orders for account_orders, trades for account_trades, no "
               "price/avg/cost/pnl/market_value/net_liquidation/nlv/equity/"
               "margin/cash_value/commission/account/balance/value key "
               "anywhere, and no quantity on a position row. Omit snapshot "
               "fields the attestation derives rather than supplying a "
               "different value, and never mix an attested row with a raw "
               "connector_response row for the same producer. Prefer the "
               "portfolio v2 attention scope (attestation_schema_version 2, "
               "positions_scope \"attention\"): position_count is the "
               "account total, and positions lists at most 25 held positions "
               "relevant to this cycle (the ones the research, decision, "
               "opportunity updates, or worker leads reference). It must "
               "never be the full holdings list.",
    },
    "evidence_projection_missing": {
        "means": "A required cycle projection was not bound to its source "
                 "connector response.",
        "fix": "Add a json_pointer_v1 binding from the raw result path to the "
               "named cycle target path. Connector evidence_calls must never "
               "use projection null; only host_summary rows may. The Mac "
               "never guesses a projection, so this still refuses in "
               + VERIFIED_INSTRUCTION_RUN_TEXT + "; use the STRICT-CORE "
               "HELPERS (buildAccountEvidence).",
    },
    "host_summary_result_not_nonempty_string": {
        "means": "A host_summary evidence call used a missing, empty, or "
                 "structured result.",
        "fix": "For result_origin host_summary, call.result must be a plain "
               "non-empty prose string. Put structured numbers in a connector "
               "row with json_pointer_v1 projection, or put them in the "
               "finding; do not use a dict/list as the host_summary result.",
    },
    "order_instruction_projection_conflict": {
        "means": "Multiple order-instruction copies in the cycle disagreed.",
        "fix": "Use one connector result and make every present top-level or "
               "snapshot copy byte-equivalent, or omit redundant copies.",
    },
    "market_session_evidence_tool_call_ids_required": {
        "means": "Market-session rows did not cite their captured evidence "
                 "calls.",
        "fix": "Add evidence_tool_call_ids to each market row and resolve them "
               "to market_sessions evidence_calls.",
    },
    "market_session_evidence_tool_call_id_unresolved": {
        "means": "A market-session evidence ID did not resolve to a captured "
                 "market_sessions producer call.",
        "fix": "Use tool_call_id values from this cycle's market_sessions "
               "evidence_calls.",
    },
    "missing_call": {
        "means": "A persisted tool-provenance index references a source call "
                 "that is absent from the immutable accepted input.",
        "fix": "Treat this as a historical integrity defect. Do not recreate "
               "or renumber the missing call, rewrite the input, or delete "
               "the persisted index. Preserve both artifacts and report the "
               "mismatch for a version-aware recovery.",
    },
    "web_sources_url_refs_mismatch": {
        "means": "URL source references and structured web-source metadata "
                 "did not identify the same sanitized URLs.",
        "fix": "Malformed source_refs entries such as ref_id/source_type "
               "citation markers, missing kind/value, or other non-url "
               "shapes must be removed or replaced with "
               "{\"kind\":\"url\",\"value\":\"<url>\"}. The runtime derives "
               "url source_refs from web_sources automatically. A remaining "
               "url/link source_ref must have a matching web_sources row with "
               "URL, title, nullable published_at, and timezone-qualified "
               "retrieved_at.",
    },
    "order_instructions_required": {
        "means": "The input did not report the IBKR order instructions "
                 "standing at observation time.",
        "fix": "Fetch the current order instructions from IBKR every cycle, "
               "the same way you fetch positions and balances, and send them "
               "as \"order_instructions\": [...]. An empty list is a real "
               "answer and is accepted; omitting the field is not, because "
               "not looking and finding nothing are different facts.",
    },
    "order_instructions_must_be_a_list": {
        "means": "'order_instructions' was present but was not a list.",
        "fix": "Send a list, one object per standing instruction, or [] when "
               "there are none.",
    },
    "order_instruction_activity_must_be_a_list": {
        "means": "Order-instruction tool evidence was not a list.",
        "fix": "Use order_instruction_activity as a list with one object per "
               "get, create, or delete call.",
    },
    "order_instruction_activity_not_object": {
        "means": "An order-instruction activity row was not an object.",
        "fix": "Each activity row needs operation, tool, request when "
               "applicable, result, and instruction_id when returned.",
    },
    "order_instruction_operation_invalid": {
        "means": "An order-instruction activity used an unknown operation.",
        "fix": "Use get, create, or delete. Live order submission is not an "
               "order-instruction operation and remains forbidden.",
    },
    "order_instruction_tool_required": {
        "means": "An order-instruction activity did not identify its tool.",
        "fix": "Record the exact IBKR connector tool name used for the call.",
    },
    "order_instruction_result_required": {
        "means": "An order-instruction tool call omitted its result.",
        "fix": "Include the raw result key even when the connector returned "
               "an empty list or object.",
    },
    "order_instruction_request_required": {
        "means": "A create or delete activity omitted the submitted request.",
        "fix": "Record the exact request sent to the IBKR instruction tool.",
    },
    "recommended_instruction_required": {
        "means": "A recommended decision did not contain a complete order "
                 "instruction.",
        "fix": "Include decision.instruction with action, symbol, quantity, "
               "order type, price fields, time in force, expected effect, "
               "and invalidation.",
    },
    "recommended_instruction_field_required": {
        "means": "A staged instruction omitted an operator-facing execution "
                 "or justification field.",
        "fix": "The detail names the field. Include action, quantity, "
               "order_type, time_in_force, rationale_one_line, "
               "review_condition, and rollback_condition.",
    },
    "recommended_instruction_identity_required": {
        "means": "A staged instruction did not identify its instrument.",
        "fix": "Include symbol, contract_description, or contract_id_ex so the "
               "operator can unambiguously identify the instrument.",
    },
    "recommended_instruction_quantity_invalid": {
        "means": "A staged instruction quantity was absent or not positive.",
        "fix": "Use the positive quantity actually staged in IBKR.",
    },
    "recommended_instruction_limit_price_invalid": {
        "means": "A limit instruction had no positive numeric limit price.",
        "fix": "Include the exact positive limit_price staged in IBKR. For a "
               "roll (combo), decision.instruction.limit_price is the positive "
               "net credit per share; only the IBKR combo request carries the "
               "negative value (host-task ROLL FORMAT signs). In "
               + VERIFIED_INSTRUCTION_RUN_TEXT + ", a negative ROLL limit "
               "whose legs net a credit and whose create request is the same "
               "BUY combo at that limit is normalized to the absolute net "
               "credit and this code is only a warning. "
               + AFTER_INSTRUCTION_EVIDENCE_CUTOVER_TEXT + ", a ROLL may "
               "also be staged at zero net (limit_price 0) when its legs are "
               "one BUY and one SELL that do not net a debit and its verified "
               "create is a BUY combo at limit 0.",
    },
    "recommended_instruction_not_staged": {
        "means": "A recommended decision was not verified as staged in IBKR.",
        "fix": "Call create order instruction, then set instruction_staged "
               "true only after a post-create get confirms it exists.",
    },
    "recommended_instruction_id_required": {
        "means": "A staged recommendation did not carry the IBKR instruction "
                 "identifier.",
        "fix": "Copy the identifier returned by IBKR into "
               "decision.ibkr_instruction_id and the create activity row.",
    },
    "recommended_instruction_create_evidence_required": {
        "means": "A recommended decision had no create-tool evidence.",
        "fix": "Record the actual create order instruction call in "
               "order_instruction_activity.",
    },
    "recommended_instruction_post_get_required": {
        "means": "A recommended decision was not re-read from IBKR after "
                 "creation.",
        "fix": "Call get order instructions after creation, record that call, "
               "and use its result as the committed order_instructions state.",
    },
    "recommended_instruction_missing_from_post_state": {
        "means": "The claimed staged instruction id was absent from the "
                 "post-create IBKR state.",
        "fix": "Do not claim staging. Re-run get order instructions and commit "
               "a new cycle only when the returned list contains the exact id.",
    },
    "instruction_created_without_recommendation": {
        "means": "The host created an instruction while its decision was not "
                 "recommended.",
        "fix": "Do not create canary or speculative instructions. Create one "
               "only for an evidence-backed recommended decision. "
               + AFTER_INSTRUCTION_EVIDENCE_CUTOVER_TEXT + ", a create bound "
               "to a valid instruction_expiry_decisions recreate row (delete, "
               "create, get) is allowed in any decision status when the "
               "create has the original's contract, side, quantity and order "
               "type.",
    },
    "instruction_lifecycle_updates_must_be_a_list": {
        "means": "Instruction lifecycle updates were not a list.",
        "fix": "Use a list with one explicit submission, execution, "
               "modification, deletion, rejection, expiry, or unknown event "
               "per object.",
    },
    "instruction_lifecycle_update_not_object": {
        "means": "An instruction lifecycle update was not an object.",
        "fix": "Each update needs recommendation_id, event_id, from_state, "
               "to_state, evidence_ids, evidence, and optional metadata.",
    },
    "instruction_lifecycle_update_invalid": {
        "means": "An instruction lifecycle update violates the legal state "
                 "machine.",
        "fix": "The detail names the transition error. A matching account "
               "order moves instruction_created to submitted; a matching "
               "trade can move submitted or instruction_created to executed. "
               "invalid_state:staged means a card word was used: a card's "
               "staged is instruction_created, and an instruction that is "
               "still saved and unchanged gets no row at all. from_state is "
               "the lifecycle word: instruction_created when the card says "
               "staged, submitted for transmitted, unknown for unknown or "
               "absent_from_listing. "
               + AFTER_INSTRUCTION_EVIDENCE_CUTOVER_TEXT + " this is only a "
               "warning: a card word in from_state or to_state and a missing "
               "from_state are mapped, and a no-change row or one still "
               "illegal is dropped; a mapped submission or execution still "
               "needs its evidence. "
               + AFTER_INSTRUCTION_BINDING_CUTOVER_TEXT + " absent_from_listing "
               "is mapped to unknown as well.",
    },
    "instruction_lifecycle_evidence_required": {
        "means": "A lifecycle update had no operator or IBKR evidence.",
        "fix": "Write a row only for a real state change, and include at "
               "least one evidence row. Use account-order evidence "
               "for submission, trade evidence for execution, delete/operator "
               "evidence for deletion, and explicit operator or connector "
               "status for rejection. Absence alone is unknown. Evidence "
               "is a list of {\"tool\": ..., \"result\": ...} objects, never "
               "an object keyed by producer. "
               + AFTER_INSTRUCTION_EVIDENCE_CUTOVER_TEXT + ", evidence keyed "
               "by producer ({\"account_orders\": ..., \"account_trades\": "
               "...}) is listed as {tool, result} rows, and a row whose "
               "from_state and to_state are the same state is dropped with "
               "a warning.",
    },
    "instruction_lifecycle_evidence_invalid": {
        "means": "A lifecycle evidence row did not identify a tool and result.",
        "fix": "Each evidence row is an object with the exact tool name and "
               "its returned result.",
    },
    "instruction_submission_requires_account_orders": {
        "means": "An instruction was marked approved or submitted without a "
                 "matching account order.",
        "fix": "Call get account orders and include the matching returned "
               "order. Prefer submitted for this directly observable state; "
               "the existence of an instruction proves only staging. "
               + BOUND_ACCOUNT_EVIDENCE_TEXT,
    },
    "instruction_execution_requires_account_trades": {
        "means": "An instruction was marked executed without matching trade "
                 "evidence.",
        "fix": "Call get account trades and include the matching fill. "
               "Balances, positions, and account summary may verify the "
               "effect but do not replace the trade record. "
               + BOUND_ACCOUNT_EVIDENCE_TEXT,
    },
    "instruction_lifecycle_evidence_unbound": {
        "means": AFTER_INSTRUCTION_BINDING_CUTOVER_TEXT + ", a submitted or "
                 "executed row's get account orders or get account trades "
                 "result was not rows of this run's own orders or trades "
                 "read (free text, an extra key such as instruction_id or "
                 "observed_at, or no conid, side, quantity, and trade_time "
                 "for a fill). The row was dropped; the cycle went through.",
        "fix": BOUND_ACCOUNT_EVIDENCE_TEXT + " Without a conid record "
               "nothing for that instruction: the Mac also infers submitted "
               "or filled itself from rows that carry one.",
    },
    "instruction_lifecycle_contract_unmatched": {
        "means": AFTER_INSTRUCTION_BINDING_CUTOVER_TEXT + ", the cited "
                 "orders or trades rows were not the order or the complete "
                 "fill of the instruction metadata.ibkr_instruction_id names "
                 "(contract identity, side and quantity, every leg of a "
                 "combo), or no accepted saved-instructions read listed that "
                 "id. A symbol never matches. The row was dropped; the cycle "
                 "went through.",
        "fix": "Name the instruction in metadata.ibkr_instruction_id and "
               "cite only rows whose conid is its contract (a combo order: "
               "its contract_id_ex; its fills: each leg's conid on the leg's "
               "side, adding up to the quantity). A partial fill is not "
               "executed yet. " + BOUND_ACCOUNT_EVIDENCE_TEXT,
    },
    "instruction_deletion_requires_explicit_evidence": {
        "means": "A lifecycle row to deleted had no evidence item whose "
                 "tool contains \"delete order instruction\" or "
                 "\"operator confirmation\" with spaces. Connector names "
                 "such as delete_order_instruction do not match yet, so "
                 "a delete the run did make can be refused; the refusal "
                 "does not mean the call was missing. The cycle was "
                 "refused.",
        "fix": "When the host deleted it: call delete order instruction "
               "once for that id, then get order instructions in the same "
               "run; the read without the id is the proof (the delete "
               "returns {}). Keep both in order_instruction_activity and "
               "cite them in the row as evidence [{\"tool\": \"delete order "
               "instruction\", \"result\": <the delete result>}, "
               "{\"tool\": \"get order instructions\", \"result\": <the "
               "read>}] with metadata.ibkr_instruction_id, spelled with "
               "spaces. When the operator deleted it: {\"tool\": "
               "\"operator confirmation\", \"result\": <his words>}. "
               "Disappearance alone stays unknown.",
    },
    "instruction_deletion_conflicts_with_fresh_connector_state": {
        "means": "The lifecycle claimed deletion while the same cycle's "
                 "fresh connector snapshot still contained that instruction "
                 "ID.",
        "fix": "Keep the lifecycle unknown while connector state and the "
               "operator-visible app disagree. If connector cleanup is "
               "intended, call delete once, immediately list instructions "
               "again, and claim deleted only after the ID is absent.",
    },
    "instruction_reconciliations_require_schema_v3": {
        "means": "Instruction reconciliation was supplied outside the "
                 "structured schema-v3/v4 full-cycle contract.",
        "fix": "Use host_input_schema_version 4 with the complete cognitive "
               "cycle, or omit instruction_reconciliations.",
    },
    "instruction_reconciliations_must_be_a_list": {
        "means": "instruction_reconciliations was not a list.",
        "fix": "Use a list of explicit operator/connector reconciliation "
               "rows, or omit the field when no instruction is reconciled.",
    },
    "instruction_reconciliations_too_many": {
        "means": "The cycle attempted more than eight reconciliations.",
        "fix": "Submit only the bounded instructions actually reconciled from "
               "fresh saved-instruction, account-order and trade evidence.",
    },
    "instruction_reconciliation_invalid": {
        "means": "A reconciliation row had an invalid ID or field set.",
        "fix": "Use exactly reconciliation_id, recommendation_id, "
               "instruction_id, supersedes_reconciliation_id, "
               "operator_observation, account_orders_tool_call_id, "
               "account_trades_tool_call_id, and evidence.",
    },
    "instruction_reconciliation_duplicate_id": {
        "means": "A reconciliation ID was reused.",
        "fix": "Choose a new reconciliation_id. Corrections and later fills "
               "use a new record linked through supersedes_reconciliation_id.",
    },
    "instruction_reconciliation_proposal_missing": {
        "means": "No durable frozen proposal exists for the named "
                 "recommendation and instruction.",
        "fix": "Use recommendation_id and instruction_id from a persisted "
               "order_instruction_event. Do not reconstruct missing proposal "
               "terms from memory.",
    },
    "instruction_reconciliation_duplicate_proposal": {
        "means": "The same frozen proposal was reconciled twice in one cycle.",
        "fix": "Keep one reconciliation row per frozen proposal.",
    },
    "instruction_reconciliation_supersession_required": {
        "means": "A prior active reconciliation exists for this proposal.",
        "fix": "Set supersedes_reconciliation_id to the current active record "
               "when new order, trade, or correction evidence advances it.",
    },
    "instruction_reconciliation_supersession_invalid": {
        "means": "The row referenced an unknown, already superseded, or "
                 "different proposal reconciliation.",
        "fix": "Reference the current active reconciliation for the exact "
               "frozen proposal, or use null for its first reconciliation.",
    },
    "instruction_reconciliation_operator_invalid": {
        "means": "The explicit operator observation was incomplete or "
                 "temporally impossible.",
        "fix": "Provide observed_at, disposition accepted/rejected/deleted/"
               "unknown, app_saved_instruction_visible boolean or null, and "
               "the operator's explicit quote. The observation must follow "
               "instruction creation and not exceed cycle as_of.",
    },
    "instruction_reconciliation_tool_invalid": {
        "means": "Account order/trade evidence did not resolve to the required "
                 "current-cycle connector calls.",
        "fix": "Reference research-scope connector-response tool calls for "
               "get_account_orders and get_account_trades. Do not copy values "
               "into lifecycle evidence as a substitute.",
    },
    "instruction_reconciliation_evidence_invalid": {
        "means": "Reconciliation evidence was empty, malformed, duplicated, "
                 "or absent from the current cycle.",
        "fix": "Provide 1-8 unique current-cycle stage:<stage_id> or "
               "finding:<finding_id> references.",
    },
    "belief_updates_not_list": {
        "means": "belief_updates was not a list; the Mac dropped it and "
                 "kept the cycle (runtime/belief_updates.py).",
        "fix": "Send belief_updates as a list of rows, or omit it.",
    },
    "belief_update_invalid": {
        "means": "A belief_updates row was not usable: kind not changed or "
                 "held, no subject, a changed row without new_view or "
                 "change_back, a held row without held_because, more than 8 "
                 "rows, or a bad optional field. The Mac dropped that row "
                 "(or only the bad optional field) and kept the cycle.",
        "fix": "Use {subject, kind, prior_card_id, new_view, evidence_ids, "
               "change_back} for a changed view and {subject, kind \"held\", "
               "prior_card_id, evidence_ids, held_because} when new evidence "
               "did not change it; evidence_ids at most 8, probabilities "
               "0-1 or omitted.",
    },
    "belief_update_prior_unknown": {
        "means": "prior_card_id named no decision card, decision or idea "
                 "record the journal had at this cycle's as_of. The Mac "
                 "dropped the id; the row stays, unlinked.",
        "fix": "Copy the card_id from FEEDBACK decision_cards, or a "
               "cycle-stage:<cycle>:decision or opportunity-event: id from "
               "NEXT_RUN memory_packets, exactly.",
    },
    "belief_update_evidence_unknown": {
        "means": "An evidence id was neither this cycle's own (finding:, "
                 "stage:, condition:, its disputes, forecasts or outcomes) "
                 "nor a journal record the Mac had at this cycle's as_of. "
                 "The Mac dropped only that id.",
        "fix": "Cite ids exactly: finding:<id>, condition:<id>, "
               "forecast-outcome:<forecast_id>, adversarial-dispute:<id> or "
               "a journal record id; never invent one.",
    },
    "thesis_update_invalid": {
        "means": "The optional thesis_update could not be a thesis version, "
                 "so the Mac dropped the whole section and kept the cycle "
                 "(runtime/theses.py). The reason says why: symbol, horizon "
                 "(missing or not after this run), scenarios (bear, base and "
                 "bull each need p and price), p_sum (probabilities must sum "
                 "to 1), price_order (bear <= base <= bull), "
                 "<scenario>_no_sourced_driver, or same_run_as_instruction "
                 "(a run that creates an IBKR instruction never edits a "
                 "thesis).",
        "fix": "Write thesis_update in an off-hours thesis run, one name, in "
               "FEEDBACK theses.write_shape: horizon after today, p summing "
               "to 1, each scenario with at least one driver that has a "
               "claim, a source and a past observed_at.",
    },
    "thesis_update_part_dropped": {
        "means": "One part of thesis_update was dropped and the rest kept: "
                 "a driver without claim, source or past observed_at, a "
                 "signal without a by date, an operator view without words, "
                 "at or how_treated, private book text, a sell price or "
                 "strike (a thesis holds beliefs only), a malformed "
                 "challenger, a dividend estimate without a source, a past "
                 "observed_at or a positive amount or yield, or a "
                 "supersedes that is not the current version.",
        "fix": "Cite a source and date for every driver, date every signal, "
               "quote operator views verbatim with their date, leave strikes "
               "and sell prices out, give a dividend payer's dividend as in "
               "FEEDBACK theses.write_shape (dated and sourced, never a "
               "guess), and copy supersedes from NEXT_RUN theses.versions "
               "(or omit it).",
    },
    "thesis_update_draft_dropped": {
        "means": "A draft id in thesis_update.provenance.draft_ids was not a "
                 "thesis draft or analyst panel record the journal held at "
                 "this cycle's as_of, or was a draft for another name. The "
                 "Mac dropped only that id.",
        "fix": "Copy draft ids exactly from NEXT_RUN or FEEDBACK "
               "theses.drafts (or an analyst panel record id); never invent "
               "one.",
    },
    "thesis_draft_review_invalid": {
        "means": "The optional thesis_draft_review was not recorded "
                 "(runtime/thesis_draft_review.py): not_list, or "
                 "same_run_as_instruction (a run that creates an IBKR "
                 "instruction reviews no draft). The cycle was kept.",
        "fix": "In an off-hours thesis run, write thesis_draft_review as a "
               "list of {draft_id, verdict: adopted|rejected, reason}.",
    },
    "thesis_draft_review_row_ignored": {
        "means": "One thesis_draft_review row was not recorded and the rest "
                 "were: not_object, draft_id, draft_unknown (not a draft the "
                 "journal held at this cycle's as_of), verdict (adopted or "
                 "rejected), reason (missing or private book text), "
                 "duplicate, over_limit, adopted_not_cited (this run's "
                 "thesis_update does not cite the draft) or "
                 "rejected_but_cited (this run's thesis_update adopts it).",
        "fix": "Copy the draft id from NEXT_RUN theses.drafts, give a one "
               "line reason, and adopt only through thesis_update."
               "provenance.draft_ids.",
    },
    "thesis_adoption_unchecked": {
        "means": "thesis_update adopted this draft but the run recorded no "
                 "source check: no tool call that returned something in a "
                 "research row on the name, and none reaching a source the "
                 "draft cites. The version was recorded; FEEDBACK "
                 "theses.unchecked_adoptions lists it and the decision "
                 "quality gates do not count it as checked.",
        "fix": "Before adopting, open at least the filings or pages the "
               "draft cites and record those calls in research.tool_calls "
               "of a research row on the name; say in the finding what "
               "they confirmed.",
    },
    "adversarial_disputes_require_schema_v3": {
        "means": "Adversarial disputes were supplied outside schema v3/v4.",
        "fix": "Use host_input_schema_version 4 or omit adversarial_disputes.",
    },
    "adversarial_disputes_must_be_a_list": {
        "means": "adversarial_disputes was not a list.",
        "fix": "Use a list of explicit disputes or omit the field.",
    },
    "adversarial_disputes_too_many": {
        "means": "The cycle supplied more than eight disputes.",
        "fix": "Keep only material disputes from this cycle.",
    },
    "adversarial_dispute_invalid": {
        "means": "A dispute had invalid identity, fields, positions, "
                 "resolution, or decision-change declaration.",
        "fix": "Provide the exact canonical dispute shape with bounded "
               "emerging/adversarial positions, governance resolution, and "
               "boolean final_decision_changed.",
    },
    "adversarial_dispute_duplicate_id": {
        "means": "A dispute ID was reused.",
        "fix": "Choose a new immutable dispute_id.",
    },
    "adversarial_dispute_opportunity_invalid": {
        "means": "The dispute referenced no known opportunity.",
        "fix": "Use a durable or same-cycle opportunity_id, or null.",
    },
    "adversarial_dispute_claims_invalid": {
        "means": "Disputed claims were absent, malformed, duplicated, or "
                 "unbounded.",
        "fix": "Provide 1-8 stable claim rows with claim_id, emerging_claim, "
               "and adversarial_claim.",
    },
    "adversarial_dispute_evidence_invalid": {
        "means": "Dispute evidence did not resolve inside the current cycle.",
        "fix": "Provide 1-8 unique stage: or finding: evidence refs.",
    },
    "tool_manifest_report_not_an_object": {
        "means": "The host capability inventory was not an object.",
        "fix": "Use the tool_manifest_report object shape published in "
               "delivery_probes.contracts.complete_tool_inventory.",
    },
    "tool_manifest_lookalike_key_unsupported": {
        "means": "A tool inventory used a lookalike top-level key, so the "
                 "runtime could not validate or persist it as evidence.",
        "fix": "Commit a NEW cycle file; never edit the committed input. Use "
               "exactly tool_manifest_report with observed_at, "
               "complete_for_current_session, connectors, "
               "manifest_discrepancies, and unreachable_manifest_connectors. "
               "Every connector action needs name, inputs, returns, and mode. "
               "Do not use tool_manifest, tool_inventory, or another alias.",
    },
    "tool_manifest_lookalike_contract_preview": {
        "means": "The lookalike inventory would still fail after a key-only "
                 "rename; the runtime checked its visible structure without "
                 "accepting or persisting it.",
        "fix": "Use tool_manifest_report and correct every item in the detail "
               "in the same new candidate. missing_fields names envelope "
               "fields to add. missing_known_ibkr lists the exact known IBKR "
               "actions absent from the candidate. Then compare against every "
               "other action visible in the current session because the "
               "known minimum is not a ceiling.",
    },
    "tool_manifest_observed_at_invalid": {
        "means": "The capability inventory had no timezone-qualified "
                 "observation time.",
        "fix": "Set observed_at to the time the host inspected its current "
               "tool list, including Z or an explicit UTC offset.",
    },
    "tool_manifest_not_declared_complete": {
        "means": "The host did not attest that it enumerated the entire "
                 "current-session tool list.",
        "fix": "Inspect every exposed connector action, then set "
               "complete_for_current_session to true. Do not infer tools from "
               "the repository manifest.",
    },
    "tool_manifest_connectors_must_be_nonempty_list": {
        "means": "The capability inventory did not contain connector objects.",
        "fix": "Use a non-empty connectors list with one object per connector.",
    },
    "tool_manifest_connector_not_object": {
        "means": "A connector inventory row was not an object.",
        "fix": "Each connector row needs name and a non-empty actions list.",
    },
    "tool_manifest_connector_name_required": {
        "means": "A connector inventory row did not name the connector.",
        "fix": "Use the exact connector name visible to the host.",
    },
    "tool_manifest_actions_must_be_nonempty_list": {
        "means": "A connector was summarized without enumerating its actions.",
        "fix": "List every invokable action currently exposed by that "
               "connector. Connector-level return summaries do not count.",
    },
    "tool_manifest_action_not_object": {
        "means": "A connector action row was not an object.",
        "fix": "Each action needs name, inputs, returns, and mode.",
    },
    "tool_manifest_actions_must_be_objects": {
        "means": "A connector listed action names as strings instead of "
                 "action contract objects.",
        "fix": "Replace every action string with an object such as "
               "{\"name\":\"get account positions\",\"inputs\":[],"
               "\"returns\":\"current account positions\","
               "\"mode\":\"read\"}. Use write_nontransmitting for IBKR "
               "instruction create/delete actions.",
    },
    "tool_manifest_action_name_required": {
        "means": "An action row did not carry the exact action name.",
        "fix": "Copy the action name as exposed by the connector.",
    },
    "tool_manifest_action_inputs_must_be_list": {
        "means": "An action did not list its input names.",
        "fix": "Use inputs as a list, including [] for an action with no "
               "arguments.",
    },
    "tool_manifest_action_returns_required": {
        "means": "An action did not describe what its result contains.",
        "fix": "Describe the returned evidence or mutation result in returns.",
    },
    "tool_manifest_action_mode_invalid": {
        "means": "An action used an unknown read/write classification.",
        "fix": "Use read, write_nontransmitting, write, or unknown. IBKR "
               "instruction create/delete is write_nontransmitting.",
    },
    "tool_manifest_known_action_mode_mismatch": {
        "means": "A known IBKR action was assigned the wrong read/write mode.",
        "fix": "Use the expected mode named in the detail. Account, market, "
               "search, and lookup actions are read; alerts/watchlists/"
               "feedback mutations are write; create/delete order instruction "
               "is write_nontransmitting.",
    },
    "tool_manifest_duplicate_action": {
        "means": "A connector listed the same action more than once.",
        "fix": "List each exact action once per connector.",
    },
    "tool_manifest_missing_known_ibkr_action": {
        "means": "The claimed complete inventory omitted an IBKR action "
                 "already confirmed by the operator.",
        "fix": "Add the action named in the detail, then continue enumerating "
               "all other actions visible in the current session.",
    },
    "tool_manifest_field_must_be_list": {
        "means": "A manifest discrepancy collection was not a list.",
        "fix": "Use lists for manifest_discrepancies and "
               "unreachable_manifest_connectors, including [] when empty.",
    },
    "staged_input_filename_invalid": {
        "means": "The staging filename is not safe for deterministic "
                 "promotion.",
        "fix": "Commit a new JSON file under host_staging/ using only letters, "
               "digits, dots, underscores, and hyphens in a name no longer "
               "than 125 characters.",
    },
    "staged_input_filename_collision": {
        "means": "A canonical host input already uses this filename.",
        "fix": "Commit a new file under host_staging/ with a unique filename. "
               "Never overwrite or replace the existing canonical file.",
    },
    "staged_cycle_id_collision": {
        "means": "A persisted receipt or another staged candidate already "
                 "uses this cycle_id.",
        "fix": "Commit a new staging file with a unique cycle_id. Never reuse "
               "an earlier cycle identity.",
    },
    "staged_candidate_crash": {
        "means": "The candidate's JSON has a field of the wrong type (detail "
                 "names the exception): validation raised instead of naming "
                 "the field, so the candidate was refused and archived and "
                 "nothing ran.",
        "fix": "Check every field against the template types: an object "
               "where the template has an object, a list where it has a "
               "list, one string from the allowed values where it has an "
               "enum. Then commit a corrected candidate under host_staging/ "
               "with a new filename.",
    },
    "host_input_not_promoted": {
        "means": "A cycle was written directly to the canonical executor "
                 "directory without passing staged validation.",
        "fix": "Do not edit the direct file. Commit a new candidate under "
               "host_staging/ and wait for Host Input Validator to promote "
               "the exact bytes into host_input/.",
    },
    "market_sessions_not_an_object": {
        "means": "A full-cycle input omitted the market-session envelope.",
        "fix": "Include market_sessions with observed_at, EU and US market "
               "rows, and the mechanically derived overlap state.",
    },
    "market_sessions_observed_at_invalid": {
        "means": "Market-session evidence had no timezone-qualified timestamp.",
        "fix": "Set market_sessions.observed_at to the UTC observation time.",
    },
    "market_sessions_observed_at_mismatch": {
        "means": "Market-session evidence was not observed near the cycle's "
                 "portfolio snapshot.",
        "fix": "Fetch current session clocks in the same cycle as the IBKR "
               "snapshot; do not copy a prior cycle's market_sessions block.",
    },
    "market_sessions_markets_must_be_nonempty_list": {
        "means": "The market-session envelope had no market rows.",
        "fix": "Include one EU row and one US row.",
    },
    "market_session_not_object": {
        "means": "A market-session row was not an object.",
        "fix": "Each row needs region, venue, timezone, local_time, status, "
               "is_open, next_open, next_close, and evidence.",
    },
    "market_session_region_invalid": {
        "means": "A market-session row used an unknown region.",
        "fix": "Use EU or US. Put the actual exchange in venue.",
    },
    "market_session_region_duplicate": {
        "means": "The session envelope contained the same region twice.",
        "fix": "Include exactly one aggregate EU row and one aggregate US row.",
    },
    "market_session_region_missing": {
        "means": "The session envelope omitted EU or US.",
        "fix": "The detail names the missing region. Include both each cycle.",
    },
    "market_session_venue_required": {
        "means": "A session row did not identify the observed venue.",
        "fix": "Name the actual source venue, such as XETRA or NYSE.",
    },
    "market_session_timezone_invalid": {
        "means": "A session row used an invalid IANA timezone.",
        "fix": "Use an IANA name such as Europe/Berlin or America/New_York.",
    },
    "market_session_local_time_invalid": {
        "means": "A session row had no timezone-qualified local time.",
        "fix": "Include local_time with the venue's current UTC offset.",
    },
    "market_session_local_time_mismatch": {
        "means": "The venue local time did not represent the same instant as "
                 "market_sessions.observed_at.",
        "fix": "Convert observed_at through the declared IANA timezone. Do not "
               "manually copy a fixed offset across DST changes. local_time "
               "may be omitted; the runtime derives it from observed_at and "
               "a valid timezone.",
    },
    "market_session_local_time_offset_mismatch": {
        "means": "The local time used an offset that disagreed with its IANA "
                 "timezone at the observed instant.",
        "fix": "Convert observed_at through the IANA timezone so DST selects "
               "the current offset automatically.",
    },
    "market_session_status_invalid": {
        "means": "A session row used an unknown market status.",
        "fix": "Use open, closed, pre_market, post_market, holiday, auction, "
               "or unknown.",
    },
    "market_session_is_open_not_boolean": {
        "means": "A session row did not state open/closed as a boolean.",
        "fix": "Set is_open to true or false from current calendar/clock "
               "evidence.",
    },
    "market_session_open_status_mismatch": {
        "means": "A row said status open while is_open was false.",
        "fix": "Make status and is_open agree with the source result.",
    },
    "market_session_closed_status_mismatch": {
        "means": "A row said closed or holiday while is_open was true.",
        "fix": "Make status and is_open agree with the source result.",
    },
    "market_session_next_open_invalid": {
        "means": "A session row omitted a timezone-qualified next open.",
        "fix": "Use the source calendar's next_open timestamp.",
    },
    "market_session_next_close_invalid": {
        "means": "A session row omitted a timezone-qualified next close.",
        "fix": "Use the source calendar's next_close timestamp.",
    },
    "market_session_next_open_not_future": {
        "means": "The reported next market open was not after observed_at.",
        "fix": "Use the source calendar's next future open, not the current or "
               "a historical session timestamp.",
    },
    "market_session_next_close_not_future": {
        "means": "The reported next market close was not after observed_at.",
        "fix": "Use the source calendar's next future close, not a historical "
               "session timestamp.",
    },
    "market_session_open_sequence_invalid": {
        "means": "An open market's next close did not precede its next open.",
        "fix": "For an open venue, report the current session's future close "
               "and the following session's future open.",
    },
    "market_session_closed_sequence_invalid": {
        "means": "A closed market's next open did not precede its next close.",
        "fix": "For a closed venue, report the upcoming session's open and "
               "that session's later close.",
    },
    "market_session_evidence_required": {
        "means": "A market status was asserted without calendar or clock "
                 "evidence.",
        "fix": "Include the exact tool and result used for the session state.",
    },
    "market_session_evidence_invalid": {
        "means": "A market-session evidence row lacked a tool or result.",
        "fix": "Each evidence row needs the exact source/tool and returned "
               "result.",
    },
    "market_session_overlap_invalid": {
        "means": "The combined EU/US overlap used an unknown value.",
        "fix": "Use both_open, eu_only, us_only, or none_open.",
    },
    "market_session_overlap_mismatch": {
        "means": "The combined overlap disagreed with the two is_open flags.",
        "fix": "Derive overlap mechanically from EU and US is_open values.",
    },
    "mutation_not_an_object": {
        "means": "'mutation' was present but was not an object.",
        "fix": "Send the proposal as an object with the MutationProposal "
               "fields, or omit 'mutation' entirely when proposing none.",
    },
    "mutation_missing_field": {
        "means": "A proposed mutation omitted a required field.",
        "fix": "A proposal needs all of: mutation_id, parent_version, "
               "mutation_type, targets, rationale, failure_ids, patch, "
               "expected_effect, counter_metrics, sample_requirement, "
               "evaluation_window, rollback_condition, created_at. A partial "
               "proposal cannot be evaluated or rolled back.",
    },
    "mutation_invalid_field": {
        "means": "A proposed mutation field had the wrong type or was empty.",
        "fix": "Use non-empty strings for scalar MutationProposal fields, a "
               "positive integer for sample_requirement, and non-empty lists "
               "of strings for targets, failure_ids, and counter_metrics.",
    },
    "mutation_invalid": {
        "means": "The complete mutation envelope violated an existing "
                 "self-improvement safety validator.",
        "fix": "Correct the detailed mutation validation error. Targets must "
               "stay in the existing candidate allowlist, match paths touched "
               "by the patch, and avoid immutable or broker-execution "
               "boundaries.",
    },
    "memory_distillation_not_an_object": {
        "means": "'memory_distillation' was present but was not an object.",
        "fix": "Use the object shape in MEMORY_DISTILLATION_CONTRACT.md, or "
               "omit the field when this cycle performs no distillation.",
    },
    "memory_distillation_not_performed_object": {
        "means": "The cycle used an object to say memory distillation was not "
                 "performed, which makes the runtime validate it as a real "
                 "but incomplete distillation envelope.",
        "fix": "Set memory_distillation to null when this cycle performs no "
               "distillation. Use an object only when every field in "
               "MEMORY_DISTILLATION_CONTRACT.md contains real evidence.",
    },
    "memory_distillation_missing": {
        "means": "A memory-distillation envelope omitted a required field.",
        "fix": "Include every output named by MEMORY_DISTILLATION_CONTRACT.md. "
               "The detail names the missing field.",
    },
    "memory_distillation_invalid": {
        "means": "A memory-distillation field had the wrong container type.",
        "fix": "Use lists for source/object/claim/proposal/retirement/blocker "
               "collections and ex_post_material. Use objects for bounds, "
               "contradiction groups, reconstruction_spec, and "
               "compression_metrics. The detail names the field.",
    },
    "memory_distillation_item_not_object": {
        "means": "A memory object or Active Brain proposal was not an object.",
        "fix": "Each memory_objects and active_brain_proposals list item must "
               "be a complete object using MEMORY_DISTILLATION_CONTRACT.md.",
    },
    "memory_distillation_duplicate_memory_id": {
        "means": "One distillation collection repeated a memory_id, so the "
                 "runtime could not identify one version unambiguously.",
        "fix": "Use each memory_id at most once in memory_objects and at most "
               "once in active_brain_proposals. A later revision belongs in "
               "a later cycle.",
    },
    "memory_retirement_not_object": {
        "means": "A retirement entry was not an object.",
        "fix": "Use an object with memory_id, status, reason, and source_ids "
               "for every retirement.",
    },
    "memory_retirement_missing": {
        "means": "A retirement entry omitted a required field.",
        "fix": "Include memory_id, status, reason, and source_ids. The detail "
               "names the missing field.",
    },
    "memory_retirement_invalid": {
        "means": "A retirement entry was ambiguous, duplicated, unsupported, "
                 "or exceeded the per-distillation safety limit.",
        "fix": "Use one row per known memory_id, status stale or archived, a "
               "non-empty reason, and a non-empty source_ids list.",
    },
    "lessons_must_be_a_list": {
        "means": "The optional lessons field was not a list.",
        "fix": "Use lessons as a list of lesson objects, or [] when this cycle "
               "produced no durable lesson.",
    },
    "lesson_not_an_object": {
        "means": "A lessons entry was not an object.",
        "fix": "Each lesson must be an object with lesson, evidence, and "
               "falsified_if fields.",
    },
    "lesson_missing_lesson": {
        "means": "A lesson row did not state the durable conclusion.",
        "fix": "Add a non-empty lesson field, or remove the row if no durable "
               "lesson was learned.",
    },
    "lesson_missing_evidence": {
        "means": "A lesson row stated a conclusion without naming the evidence "
                 "that supports it.",
        "fix": "Add a non-empty evidence field citing the current-cycle facts "
               "that produced the lesson. Do not use the rationale itself as "
               "evidence.",
    },
    "lesson_missing_falsified_if": {
        "means": "A lesson row did not say what future evidence would overturn "
                 "it.",
        "fix": "Add a non-empty falsified_if condition so the lesson can be "
               "revised instead of becoming permanent dogma.",
    },
    "lesson_cause_invalid": {
        "means": "An outcome-review lesson had a cause outside the taxonomy, "
                 "or reviewed an outcome without a cause. The lesson was "
                 "quarantined, never the cycle.",
        "fix": "Use exactly one of thesis_wrong, timing, event_gap, "
               "assignment_drift, roll_economics, sizing_concentration, "
               "data_or_quote_error, execution_fill, external_shock, unknown.",
    },
    "lesson_preventable_invalid": {
        "means": "An outcome-review lesson had preventable other than yes, no "
                 "or unknown, or reviewed an outcome without it. The lesson "
                 "was quarantined, never the cycle.",
        "fix": "Set preventable to exactly yes, no or unknown: could a rule "
               "known at decision time have avoided this outcome?",
    },
    "lesson_reviews_invalid": {
        "means": "A lesson's reviews field was not an outcome id. The lesson "
                 "was quarantined and the outcome stays due for review.",
        "fix": "Copy the id of the NEXT_RUN.json outcome_review candidate "
               "verbatim (forecast-outcome:..., evaluation:..., "
               "evaluation-outcome:... or card:...), or omit reviews.",
    },
    "retry_target_unsatisfied": {
        "means": "A correction retry left a previously refused target in the "
                 "same invalid structural state.",
        "fix": "The detail names the exact JSON pointer and required state. "
               "Correct that target before changing unrelated evidence or "
               "committing another retry.",
    },
    "retry_lineage_identifier_invalid": {
        "means": "corrects_candidate_id was present but was not a valid "
                 "candidate identifier.",
        "fix": "Copy retry_contract.corrects_candidate_id verbatim, including "
               "the @sha256 suffix. Never use a bare filename.",
    },
    "retry_lineage_reference_missing": {
        "means": "corrects_candidate_id did not name an exact immutable "
                 "candidate in the refusal ledger.",
        "fix": "Copy retry_contract.corrects_candidate_id verbatim, including "
               "the @sha256 suffix. Never use a bare filename.",
    },
    "retry_lineage_archive_invalid": {
        "means": "The referenced refused source has an unsafe archive path.",
        "fix": "Do not use that archive or change the candidate id. Report "
               "the damaged refusal ledger for deterministic repair.",
    },
    "retry_lineage_archive_missing": {
        "means": "The referenced refused source is missing from its archive.",
        "fix": "Do not reconstruct or relabel the missing source. Report "
               "the missing archive for deterministic repair.",
    },
    "retry_lineage_archive_digest_mismatch": {
        "means": "The referenced refused source no longer matches its "
                 "recorded SHA-256 and candidate id.",
        "fix": "Do not use or edit the damaged archive. Report the mismatch "
               "for deterministic repair.",
    },
    "retry_lineage_reference_invalid": {
        "means": "An ancestor in the declared correction chain had an invalid "
                 "candidate identifier.",
        "fix": "Correct the newest refusal by copying its exact "
               "retry_contract.corrects_candidate_id. Do not reconstruct or "
               "shorten an older lineage value.",
    },
    "retry_lineage_self_reference": {
        "means": "The candidate claimed to correct itself.",
        "fix": "Set corrects_candidate_id to the exact prior refused "
               "candidate id from retry_contract.",
    },
    "retry_lineage_cycle": {
        "means": "The declared correction ancestry formed a cycle.",
        "fix": "Correct the newest refusal only. Copy its exact "
               "retry_contract.corrects_candidate_id and do not point to a "
               "descendant.",
    },
    "memory_object_invalid": {
        "means": "A memory object or Active Brain proposal was structurally "
                 "invalid.",
        "fix": "The detail names the collection, memory id, and exact defect. "
               "Every object needs memory_id, layer, status, as_of, claim, "
               "source_ids, evidence_status, confidence, "
               "reconstruction_status, and claim_ids. Use a documented "
               "status such as validated or experimental for "
               "research_memory, and active for Active Brain. "
               "reconstruction_status is separately one of not_run, passed, "
               "failed, or blocked; validated is a lifecycle status, not a "
               "reconstruction result.",
    },
    "memory_contradiction_group_invalid": {
        "means": "A contradiction group did not map to a list of claim ids.",
        "fix": "Use an object such as "
               "{\"group-id\": [\"claim-a\", \"claim-b\"]}.",
    },
    "memory_reconstruction_missing": {
        "means": "reconstruction_spec omitted a required field.",
        "fix": "Include required_claim_ids, distilled_claim_ids, "
               "source_claim_ids, and distilled_contradiction_groups.",
    },
    "memory_reconstruction_invalid": {
        "means": "A reconstruction field had the wrong container type.",
        "fix": "Use lists for the three claim-id fields and an object mapping "
               "group ids to claim-id lists for "
               "distilled_contradiction_groups.",
    },
    "memory_compression_missing": {
        "means": "compression_metrics omitted a count needed to measure the "
                 "distillation.",
        "fix": "Include positive numeric raw_units and distilled_units.",
    },
    "memory_compression_invalid": {
        "means": "A compression count was not a positive number.",
        "fix": "Set raw_units and distilled_units to positive numeric counts "
               "for the source material and resulting distillation.",
    },
    "mechanical_input_invalid": {
        "means": "A deterministic-analysis input used the wrong top-level "
                 "container type.",
        "fix": "Use objects for portfolio_mechanics/historical_backfill and "
               "lists for expressions/covered_call_candidates. The detail "
               "names the field.",
    },
    "invalid_host_input_schema_version": {
        "means": "'host_input_schema_version' was not an integer.",
        "fix": "Use 3 for new staged cycles. Version 2 remains supported only "
               "for replaying historical full-cycle inputs, and the field may "
               "be omitted only for the legacy three-stage shape.",
    },
    "unsupported_host_input_schema_version": {
        "means": "The input named a schema version this executor does not "
                 "implement.",
        "fix": "Use host_input_schema_version 4 for a new staged cycle. "
               "Versions 2 and 3 remain replayable by the executor.",
    },
    "host_input_schema_version_required": {
        "means": "A newly staged cycle omitted the current schema version "
                 "and could bypass the full cognitive contract.",
        "fix": "Set host_input_schema_version to 4 and copy the complete "
               "current structure from the canonical schema example.",
    },
    "staged_host_input_schema_version_required": {
        "means": "A new staged cycle used a replay-compatible historical "
                 "schema rather than the current canonical schema.",
        "fix": "Set host_input_schema_version to 4 and add the complete "
               "learning_stage_dispositions and tool-capture contracts. "
               "Versions 2 and 3 remain historical replay formats.",
    },
    "schedule_context_required": {
        "means": "The enabled hourly schedule contract applies to this new "
                 "candidate, but the candidate did not identify its run.",
        "fix": "Read runs/SCHEDULE.json and add schedule_context with schema "
               "version 1, its exact task_id, the platform run id, aligned "
               "expected UTC slot, actual start, newest source-observation "
               "time, trigger, and intervention.",
    },
    "schedule_contract_invalid": {
        "means": "The profile's versioned schedule contract is malformed, so "
                 "the runtime cannot identify which schedule applies.",
        "fix": "Repair runs/SCHEDULE.json from the current contract example. "
               "Do not stage another candidate until profile health accepts "
               "the contract.",
    },
    "schedule_context_schema_version": {
        "means": "schedule_context used an unsupported schema version.",
        "fix": "Use schema_version 2 for new cycles. Version 1 remains "
               "readable for historical candidates with a real run id.",
    },
    "schedule_context_task_id": {
        "means": "The candidate's task id did not match the enabled schedule "
                 "contract.",
        "fix": "Copy task_id exactly from runs/SCHEDULE.json. Do not invent "
               "or reuse an id from another profile.",
    },
    "schedule_context_expected_slot": {
        "means": "The expected schedule slot was absent or not a timezone-"
                 "aware timestamp.",
        "fix": "Set expected_slot to the UTC slot assigned by the enabled "
               "schedule contract.",
    },
    "schedule_context_expected_slot_alignment": {
        "means": "The claimed expected slot was not on the contract's anchor "
                 "and cadence.",
        "fix": "Derive expected_slot from runs/SCHEDULE.json anchor_at plus "
               "an integer number of cadence_minutes.",
    },
    "schedule_context_expected_slot_mismatch": {
        "means": "The claimed expected slot does not correspond to the "
                 "reported run start under the contract cadence and grace.",
        "fix": "Call copyScheduleContext with host_input/FEEDBACK.json and "
               "this run's started_at; keep its output unchanged. Never "
               "copy anchor_at or a prior candidate as expected_slot. "
               "Derive the preceding slot from anchor_at and cadence_minutes. "
               "If started_at is within grace_minutes before the next slot, "
               "use that next slot instead.",
    },
    "schedule_context_started_at": {
        "means": "The actual run start was absent or not timezone-aware.",
        "fix": "Record the real platform run start as an ISO-8601 timestamp.",
    },
    "schedule_context_cycle_timestamp": {
        "means": "The cycle id used the structured timestamp form, but its "
                 "UTC timestamp was not a valid calendar time.",
        "fix": "Use cycle-YYYYMMDDTHHMMSSZ-<suffix> with the real UTC cycle "
               "timestamp, or retain an existing opaque legacy cycle id.",
    },
    "schedule_context_cycle_before_started_at": {
        "means": "The structured cycle timestamp predates the reported run "
                 "start by more than the allowed mechanical clock skew.",
        "fix": "Use the actual UTC run start and cycle creation times. Do not "
               "label local wall-clock time with a trailing Z.",
    },
    "schedule_context_cycle_after_commit": {
        "means": "The structured cycle timestamp is later than the Git "
                 "commit that published it beyond mechanical clock skew.",
        "fix": "Use the actual UTC cycle timestamp. It cannot be later than "
               "the commit that already contains the candidate.",
    },
    "schedule_context_source_observed_at": {
        "means": "The newest source observation time was absent or invalid.",
        "fix": "Record the newest direct source observation used by this "
               "cycle as a timezone-aware ISO-8601 timestamp.",
    },
    "schedule_context_trigger": {
        "means": "The run trigger classification was missing or unsupported.",
        "fix": "Use scheduled, manual, or recovery. Never label an operator "
               "retry as scheduled.",
    },
    "schedule_context_intervention": {
        "means": "The intervention classification was missing or unsupported.",
        "fix": "Use none, operator, or automation and report assistance "
               "truthfully.",
    },
    "schedule_context_platform_run_id": {
        "means": "The declared run id does not match its availability status.",
        "fix": "If the platform exposes no run id, use schema_version 2, "
               "platform_run_id null and platform_run_id_status unavailable. "
               "If it exposes a real id, use status observed and copy it "
               "exactly. Never substitute cycle_id or invent an id.",
    },
    "schedule_context_platform_run_id_status": {
        "means": "The run id availability status is missing or inconsistent "
                 "with the schedule_context version.",
        "fix": "In schema_version 2 use observed with the real nonempty "
               "platform_run_id, or unavailable with null. Do not claim "
               "Gate A autonomy from an unavailable id.",
    },
    "learning_dispositions_required": {
        "means": "A schema-v3/v4 cycle omitted the required learning-stage "
                 "disposition list.",
        "fix": "Add learning_stage_dispositions with exactly one row for "
               "learning_audit, meta_research, and self_improvement. Cycles "
               f"after {LEARNING_DISPOSITIONS_SPARSE_EFFECTIVE_AT} send it as "
               "a list with a row only for each stage that carries an "
               "artifact (an empty list when none does).",
    },
    "learning_disposition_invalid": {
        "means": "A learning disposition had an unknown or duplicate stage, "
                 "an unsupported value, an empty or overlong rationale, or "
                 "an unexpected field.",
        "fix": "Use exactly one row per required learning stage. Set "
               "disposition to artifact or no_change and give a non-empty "
               "rationale of at most 600 characters.",
    },
    "learning_disposition_missing_stage": {
        "means": "The schema-v3/v4 cycle omitted one required learning-stage "
                 "disposition.",
        "fix": "Add the named stage using exactly one learning_audit, one "
               "meta_research, and one self_improvement row. Cycles after "
               f"{LEARNING_DISPOSITIONS_SPARSE_EFFECTIVE_AT} built from a "
               "semantic candidate may omit stages without an artifact; the "
               "builder then marks the input learning_dispositions_shape "
               "sparse-v1 and the stage is recorded as no_change.",
    },
    "learning_disposition_artifact_row_missing": {
        "means": "A cycle after the sparse learning-disposition cutover "
                 "omitted learning rows but declared a lesson, goal event, "
                 "memory distillation or mutation that no row cites, so an "
                 "omitted stage could hide that artifact.",
        "fix": "Add a learning_stage_dispositions row with disposition "
               "artifact for the stage that produced it and cite the named "
               "ref in its artifact_refs (mutation:<id> only on "
               "self_improvement), or remove the artifact if it was not "
               "produced this run.",
    },
    "learning_disposition_shape_invalid": {
        "means": "The learning_dispositions_shape marker of a cycle after "
                 "the sparse learning-disposition cutover is not sparse-v1, "
                 "or it marks a cycle that omitted no learning stage.",
        "fix": "Never write learning_dispositions_shape yourself: the Mac's "
               "builder sets it exactly when a learning stage was omitted. "
               "Remove it from the candidate and restage.",
    },
    "learning_disposition_evidence_invalid": {
        "means": "A disposition did not cite a valid current-cycle stage or "
                 "finding reference.",
        "fix": "Provide a non-empty bounded evidence list using only "
               "stage:<stage_id> or finding:<finding_id> values that exist "
               "in this submitted cycle.",
    },
    "learning_disposition_artifact_invalid": {
        "means": "An artifact disposition did not identify a declared "
                 "same-cycle durable artifact, or a no-change row supplied "
                 "artifact references.",
        "fix": "For artifact, provide non-empty artifact_refs using lesson:"
               "<lesson_id>, memory-distillation:<distillation_id>, "
               "goal:<goal_id>, goal:<goal_id>:progress, "
               "goal:<goal_id>:closed, or mutation:<mutation_id>. For "
               "no_change, omit artifact_refs entirely.",
    },
    "learning_artifact_id_reused": {
        "means": "A schema-v3/v4 artifact declaration reused an identifier "
                 "already present in the append-only journal.",
        "fix": "Choose a new lesson, memory-distillation, goal, or mutation "
               "identifier. Never silently attach a new disposition to an "
               "artifact produced by an earlier cycle.",
    },
    "worker_research_dispositions_required": {
        "means": "Fresh completed worker leads were projected into this "
                 "cycle, but their disposition list was absent.",
        "fix": "Copy FEEDBACK.json.research_inbox.projection_id into "
               "worker_research_projection_id, then add one "
               "worker_research_dispositions row for each ID in that "
               "snapshot's adoption_required_record_ids.",
    },
    "worker_research_projection_id_required": {
        "means": "Worker leads were dispositioned without identifying the "
                 "bounded feedback projection they came from.",
        "fix": "Copy FEEDBACK.json.research_inbox.projection_id into "
               "worker_research_projection_id. Disposition only its "
               "adoption_required_record_ids; do not substitute newer leads.",
    },
    "worker_research_projection_unknown": {
        "means": "The worker projection ID was not found in the immutable "
                 "audit journal.",
        "fix": "Use an existing FEEDBACK.json.research_inbox.projection_id "
               "from the feedback actually read; do not invent an ID.",
    },
    "worker_research_projection_invalid": {
        "means": "The worker projection ID or its archived content failed "
                 "the versioned content-hash check.",
        "fix": "Use the exact FEEDBACK.json.research_inbox.projection_id "
               "without editing the archived worker projection.",
    },
    "worker_research_dispositions_must_be_a_list": {
        "means": "worker_research_dispositions was not a JSON list.",
        "fix": "Use a list. Use [] when no completed worker lead was "
               "projected into the cycle.",
    },
    "worker_research_disposition_invalid": {
        "means": "A worker lead disposition had invalid fields, evidence, "
                 "rationale, status, or revisit condition.",
        "fix": "Use exactly worker_record_id, disposition, evidence, "
               "rationale, and revisit_condition. used_as_lead needs "
               "independent current-cycle stage: or finding: evidence; "
               "deferred needs a revisit condition.",
    },
    "worker_research_disposition_duplicate": {
        "means": "A projected worker record was dispositioned more than once.",
        "fix": "Keep exactly one row for the named worker_record_id.",
    },
    "worker_research_disposition_missing": {
        "means": "A completed worker lead projected into the bounded host "
                 "context had no disposition.",
        "fix": "Add exactly one used_as_lead, rejected, or deferred row for "
               "the named worker_record_id.",
    },
    "worker_research_disposition_unexpected": {
        "means": "A disposition named a worker record that was stale, late, "
                 "errored, invalid, or omitted by the bounded projection.",
        "fix": "Disposition only IDs listed in research_inbox."
               "adoption_required_record_ids for this cycle.",
    },
    "worker_research_test_required": {
        "means": "Every projected worker lead was rejected or deferred "
                 "with boilerplate; none was actually tested this cycle.",
        "fix": "Pick the most promising lead, run its cheapest check with "
               "this cycle's own tools, and mark it used_as_lead or "
               "rejected while citing that current-cycle stage: or "
               "finding: evidence.",
    },
    "worker_research_record_authority_forbidden": {
        "means": "A worker record ID was used directly in an evidence or "
                 "authority field.",
        "fix": "Use the worker ID only as worker_record_id in its disposition. "
               "Verify the lead independently and cite current-cycle stage:, "
               "finding:, or connector tool-call evidence as required by the "
               "destination contract.",
    },
    "worker_leads_used_must_be_a_list": {
        "means": "worker_leads_used was not a JSON list, so it was dropped.",
        "fix": "Use a list of research_inbox record_id strings you actually "
               "used, or omit the field when you used none.",
    },
    "worker_leads_used_invalid": {
        "means": "One worker_leads_used entry was not a safe id, repeated an "
                 "earlier entry, exceeded the 12-entry limit, or named a "
                 "worker record no published research_inbox projection "
                 "carried by this cycle's as_of; only that entry was dropped.",
        "fix": "List only record_id values from FEEDBACK.json.research_inbox "
               "items whose lead this run's research actually used, once "
               "each. Omit the field when no lead was used.",
    },
    "research_agenda_invalid": {
        "means": "The research director did not provide a complete data-led "
                 "agenda with fresh drivers, selected work, and a rejected "
                 "alternative.",
        "fix": "Populate research_director.output.research_agenda with "
               "drivers, candidates, one rejected alternative, and a "
               "selection_rationale. Selected candidate IDs must be real "
               "specialist stage IDs. For cycles after "
               f"{RESEARCH_AGENDA_OPTIONAL_EFFECTIVE_AT} the agenda is "
               "optional: omit it whole "
               "and say why this item in decision.rationale. In "
               + VERIFIED_INSTRUCTION_RUN_TEXT + " a selection problem is "
               "only a warning and the cycle runs without a specialist.",
    },
    "research_binding_invalid": {
        "means": "A research row was not traceable to a specialist selected "
                 "by the research director's agenda.",
        "fix": "Set research[].specialist_stage_id to the selected agenda "
               "candidate_id and matching cognitive specialist stage_id. "
               f"For cycles after {RESEARCH_AGENDA_OPTIONAL_EFFECTIVE_AT} it "
               "may be omitted, or "
               "name decision or a stage_outputs key you wrote for that "
               "specialist pass; an unusable value is removed, never the row.",
    },
    "research_allocation_required": {
        "means": "A newly staged cycle omitted the Research Director's "
                 "session-aware allocation plan.",
        "fix": "Add research_agenda.allocation_plan, "
               "allocation_variance, and allocation_factors for every "
               "candidate. The plan must expose ceilings for new opportunity, "
               "existing opportunity, portfolio risk, and follow-up work. "
               f"Cycles after {RESEARCH_AGENDA_OPTIONAL_EFFECTIVE_AT} may "
               "omit the plan.",
    },
    "research_allocation_plan_invalid": {
        "means": "The host-authored research allocation plan was incomplete, "
                 "inconsistent with current market sessions, or larger than "
                 "the Scout specialist budget.",
        "fix": "Provide non-negative ceilings for new_opportunity, "
               "existing_opportunity, portfolio_risk, and follow_up. Copy "
               "market_sessions.overlap into market_session_context and "
               "explain why the current session state supports this mix. "
               "The four ceilings may leave capacity unused but must not "
               "exceed budget.specialist_investigations.",
    },
    "research_allocation_candidate_invalid": {
        "means": "An agenda candidate lacked complete allocation reasoning or "
                 "a selected candidate lacked a unique evidence-linked "
                 "accounting reference.",
        "fix": "Give every candidate allocation_factors with novelty, "
               "portfolio_impact, missing_information, and "
               "expected_information_gain. Resolve portfolio_risk_ref to "
               "portfolio:account, portfolio:cash, portfolio:positions, "
               "portfolio:open_orders, portfolio:instructions, or an "
               "observed position:<symbol-or-contract-id>. Resolve "
               "follow_up_ref to instruction:<current-id>, "
               "opportunity:<known-id>, or candidate:<prior-id>. "
               "target_missing_information_id names an open row of the "
               "candidate's existing opportunity_id: a new idea (no ledger "
               "opportunity yet, including one this candidate creates) has "
               "none, so leave both null. Use "
               "opportunity_id for existing ledger work or "
               "scout_candidate_id for selected new work (cycles after "
               f"{MARKET_SCOUT_OPTIONAL_EFFECTIVE_AT} that send no "
               "market_scout_report need no scout link). Selected "
               "references must be unique. A staged follow-up timestamp must "
               "be later than the durable record it references.",
    },
    "research_allocation_variance_invalid": {
        "means": "Mechanically derived selected work exceeded an allocation "
                 "bucket without an exact variance disclosure, or variance "
                 "was declared when no bucket exceeded its ceiling.",
        "fix": "Compare current-cycle selected allocation usage with allocation_plan. "
               "If a bucket exceeded its ceiling, set allocation_variance.exceeded "
               "to the exact bucket names (for example, portfolio_risk, follow_up), "
               "cite current-cycle evidence, and explain the excess. Otherwise use null; "
               "do not inflate limits to fit selected work.",
    },
    "research_direction_open_question_unaddressed": {
        "means": "The agenda ignored every open missing-information question "
                 "in the durable opportunity ledger.",
        "fix": "Add at least one selected or rejected agenda candidate with "
               "the exact opportunity_id and target_missing_information_id "
               "from FEEDBACK.json.opportunity_ledger. Selection is not "
               "required, but rejection or deferral needs a reason.",
    },
    "research_direction_committed_question_unaddressed": {
        "means": "A durable opportunity's committed next question was not "
                 "explicitly considered in the current research agenda.",
        "fix": "Add a selected or rejected candidate with the exact "
               "opportunity_id and target_missing_information_id shown in "
               "FEEDBACK.json.opportunity_ledger.next_question_metrics. "
               "Use age and prior deferrals as context, not as a ranking.",
    },
    "market_scout_required": {
        "means": "A newly staged schema-v4 cycle omitted the Market Scout "
                 "core stage.",
        "fix": "Add a completed market_scout stage after portfolio. It must "
               "depend only on portfolio and research_director must depend "
               "only on market_scout.",
    },
    "market_scout_stage_invalid": {
        "means": "The Market Scout stage had the wrong phase, dependency, "
                 "required flag, status, or Research Director edge.",
        "fix": "Use phase discovery, depends_on [portfolio], required true, "
               "and status completed. Set research_director.depends_on to "
               "[market_scout].",
    },
    "market_scout_report_invalid": {
        "means": "Market Scout did not provide the canonical discovery "
                 "report shape.",
        "fix": "Set output.market_scout_report to an object containing exactly "
               "scope, budget, tool_calls, candidates, and budget_variance. "
               "A zero-candidate report is valid when its scan is evidenced. "
               f"Cycles after {MARKET_SCOUT_OPTIONAL_EFFECTIVE_AT} may omit "
               "market_scout_report when the run did not scout; a report "
               "that is sent is checked as before. In "
               + VERIFIED_INSTRUCTION_RUN_TEXT + ", a report the runtime "
               "cannot repair row by row is replaced by the empty default "
               "with a warning.",
    },
    "market_scout_budget_invalid": {
        "means": "The host-authored research budget was incomplete or used "
                 "invalid values.",
        "fix": "Provide non-negative integer budgets for specialist "
               "investigations, external searches, deep dives, and "
               "opportunity updates, plus a non-empty rationale.",
    },
    "market_scout_tool_calls_invalid": {
        "means": "The Market Scout report contained no concrete discovery "
                 "tool call.",
        "fix": "Record at least one connector lookup, external search, or "
               "deep dive with a stable tool_call_id and canonical "
               "provenance. If this run did not scout, omit "
               "market_scout_report instead (cycles after "
               f"{MARKET_SCOUT_OPTIONAL_EFFECTIVE_AT}).",
    },
    "market_scout_tool_call_invalid": {
        "means": "A Market Scout tool call had an invalid ID, kind, field "
                 "set, tool name, call, or result.",
        "fix": "Use exactly tool_call_id, kind, tool, call, result, and "
               "provenance. Kinds are connector_lookup, external_search, "
               "or deep_dive.",
    },
    "market_scout_tool_provenance_invalid": {
        "means": "A Market Scout result did not satisfy the same provenance "
                 "contract as research tool calls.",
        "fix": "Provide result_origin, timezone-qualified observed_at, stable "
               "source_refs, and the canonical result hash required by the "
               "existing tool-provenance validator.",
    },
    "market_scout_candidates_invalid": {
        "means": "Market Scout candidates was not a list.",
        "fix": "Use candidates as a list. Use [] with an evidenced scope and "
               "rationale when the scan found no worthwhile candidate.",
    },
    "market_scout_candidate_invalid": {
        "means": "A scout candidate had an invalid ID, identity, duplicate "
                 "identity, trigger, rationale, or field set.",
        "fix": "Use a unique stable candidate_id and the exact five-field "
               "opportunity identity: instrument, instrument_type, "
               "strategy_family, direction, and thesis_key.",
    },
    "market_scout_candidate_evidence_invalid": {
        "means": "A scout candidate did not cite concrete Market Scout tool "
                 "calls from the same report.",
        "fix": "Provide 1-12 unique evidence_tool_call_ids that resolve to "
               "tool_call_id values in market_scout_report.tool_calls.",
    },
    "market_scout_candidate_rediscovery_invalid": {
        "means": "A scout candidate's exact identity matches an unpromoted "
                 "candidate from a prior receipted cycle, but the required "
                 "rediscovery_of reference was missing, not applicable to a "
                 "genuinely new identity, or did not resolve to that exact "
                 "prior occurrence.",
        "fix": "Read FEEDBACK.json.candidate_registry. If this exact "
               "identity appears there, add "
               "rediscovery_of: {cycle_id, candidate_id} naming the "
               "last_seen_cycle_id and last_seen_candidate_id shown for it. "
               "Omit rediscovery_of entirely for a candidate that is not in "
               "the registry.",
    },
    "market_scout_budget_variance_invalid": {
        "means": "Mechanically derived research usage exceeded the declared "
                 "budget without an exact variance disclosure, or variance "
                 "was declared when no category exceeded budget.",
        "fix": "Compare the declared budget with FEEDBACK.json.market_scout."
               "usage. If any category exceeded budget, list exactly those "
               "categories and explain why. Otherwise use null.",
    },
    "market_scout_agenda_link_invalid": {
        "means": "A Research Director agenda row referenced an unknown scout "
                 "candidate.",
        "fix": "Omit scout_candidate_id for unrelated work, or set it to a "
               "candidate_id from this cycle's Market Scout report. Keep "
               "specialist candidate_id separate, and keep instrument and "
               "strategy_family consistent with the linked scout identity. "
               "A cycle without a market_scout_report has no scout "
               "candidate to link.",
    },
    "opportunity_updates_require_schema_v3": {
        "means": "Opportunity lifecycle events were supplied outside the "
                 "structured schema-v3/v4 full-cycle contract.",
        "fix": "Use host_input_schema_version 4 with the complete cognitive "
               "stage contract, or omit opportunity_updates.",
    },
    "opportunity_updates_must_be_a_list": {
        "means": "The opportunity update collection was not a list.",
        "fix": "Use opportunity_updates as a list with one object per "
               "append-only lifecycle event, or [] when nothing changed.",
    },
    "opportunity_update_not_object": {
        "means": "An opportunity update was not an object.",
        "fix": "Each update must be an object containing event_id, "
               "opportunity_id, identity, transition, thesis, rationale, "
               "and current-cycle evidence.",
    },
    "opportunity_update_field_required": {
        "means": "An opportunity event omitted a required identity or "
                 "explanation field.",
        "fix": "Populate the field named in the detail with a non-empty value. "
               "Event and opportunity IDs must be stable identifiers. A new "
               "idea needs both thesis (the claim being researched) and "
               "rationale (why this event); for cycles after "
               f"{ADMISSION_REPAIR_EFFECTIVE_AT} a new idea's missing thesis "
               "is filled from its rationale (action repaired:...thesis="
               "rationale) instead of dropping the idea and its forecasts.",
    },
    "opportunity_update_identity_invalid": {
        "means": "An opportunity or event identifier was malformed, or the "
                 "immutable identity object was incomplete or unsupported.",
        "fix": "Use safe stable IDs and an identity containing exactly "
               "instrument, instrument_type, strategy_family, direction, "
               "and thesis_key. Direction must be long, short, "
               "relative_value, hedge, or mixed.",
    },
    "opportunity_update_text_too_long": {
        "means": "An opportunity thesis or rationale exceeded the bounded "
                 "ledger contract.",
        "fix": "Condense the named field to at most 600 characters while "
               "preserving the decision-relevant claim.",
    },
    "opportunity_research_state_invalid": {
        "means": "An opportunity update omitted or malformed its durable "
                 "missing-information, uncertainty, trigger, or next-question "
                 "state.",
        "fix": "Provide research_state with bounded stable-ID rows for "
               "missing_information, uncertainties, and review_triggers. "
               "Keep every prior row, open or closed, with its question, "
               "description, or condition copied verbatim (record new "
               "understanding in the revisit result summary), and point next_question_id to an open missing-information "
               "row whenever the opportunity still requires research. For "
               "an existing row, you may give only id and status; the "
               "runtime copies the defining text from the prior ledger row. "
               "A new missing_information row is {id, question, "
               "why_it_matters, status}, a new uncertainty {id, description, "
               "status}, a new review trigger {id, condition, status}. "
               "Statuses are open or resolved (missing_information, "
               "uncertainties) and active or retired (review_triggers); "
               "partially_resolved is a revisit result, not a row status. "
               f"For cycles after {ADMISSION_REPAIR_EFFECTIVE_AT} a "
               "partially_resolved row is read as open, a resolved or closed "
               "trigger as retired, a reworded stable text keeps the "
               "ledger's words (opportunity_research_state_restored), and a "
               "new idea's missing_information row without why_it_matters "
               "takes its question (action repaired:...why_it_matters="
               "question) instead of dropping the row, the idea and its "
               "forecasts.",
    },
    "opportunity_research_state_restored": {
        "means": "A research_state row reworded the question, description "
                 "or condition the ledger already holds for that id. The "
                 "Mac kept the ledger's words and your status; the update "
                 "was persisted.",
        "fix": "Give an existing row only its id and status (or copy its "
               "text verbatim). To ask a different question, add a new row "
               "with a new id and resolve or retire the old one.",
    },
    "opportunity_revisit_invalid": {
        "means": "An existing opportunity was researched without a valid "
                 "pre-committed target, trigger, expected information gain, "
                 "or evidence-backed result.",
        "fix": "Target the prior ledger next_question_id and an active prior "
               "review trigger. If fresh evidence genuinely retargets the "
               "work, explain retarget_reason. Use the one-time legacy "
               "initialization flag only when the prior event predates "
               "research_state. trigger_id and "
               "target_missing_information_id must reuse an exact id "
               "already recorded in the ledger's review_triggers/"
               "missing_information rows -- never invent a new one. "
               "result is resolved, partially_resolved, no_new_information "
               "or invalidated; any result except no_new_information must "
               "change research_state (resolve a row, add a narrower one, "
               "retire or add a trigger), or the row fails no_state_change.",
    },
    "opportunity_revisit_evidence_invalid": {
        "means": "A revisit result did not cite valid current-cycle evidence.",
        "fix": "Provide 1-8 unique stage:<stage_id> or finding:<finding_id> "
               "references from this cycle that support the revisit result.",
    },
    "opportunity_revisit_required": {
        "means": "A same-state opportunity event was submitted without a "
                 "research revisit record.",
        "fix": "Add the revisit object with the prior committed question, "
               "activating trigger, expected information gain, result, and "
               "current-cycle evidence, or omit the unchanged event.",
    },
    "opportunity_revisit_repeated_no_information": {
        "means": "The host repeated the same trigger and missing-information "
                 "target immediately after that pair produced no new "
                 "information.",
        "fix": "Do not spend another specialist pass on the unchanged pair. "
               "Advance next_question_id, wait for a different active trigger, "
               "or select another opportunity. Do not copy an unchanged "
               "template revisit row into opportunity_updates: omit the "
               "opportunity instead (it is dropped and records nothing).",
    },
    "opportunity_agenda_link_invalid": {
        "means": "Selected Research Director work ambiguously rediscovered or "
                 "misidentified an existing durable opportunity.",
        "fix": "Set opportunity_id when revisiting the ledger item. If a Scout "
               "candidate is genuinely distinct from same-instrument prior "
               "work, list every matching ID in "
               "distinct_from_opportunity_ids and explain "
               "distinctness_reason. For a linked ledger item, copy "
               "instrument and strategy_family from its identity. "
               "opportunity_id names an opportunity already in the ledger "
               "(detail unknown:<id> means it is not): for an idea this "
               "candidate creates in opportunity_updates leave it null and "
               "link the work through scout_candidate_id.",
    },
    "opportunity_agenda_revisit_required": {
        "means": "A selected existing opportunity consumed specialist work "
                 "without a corresponding append-only event: no linked "
                 "opportunity_updates row is a revisit or a state "
                 "transition.",
        "fix": "Add one opportunity_updates event for the named opportunity "
               "with research_state and either a real state transition "
               "(from_state differs from to_state) or a valid revisit "
               "result, or do not select that opportunity in this cycle.",
    },
    "forecast_registrations_require_schema_v3": {
        "means": "Forecast registrations were supplied outside the canonical "
                 "schema-v3/v4 full-cycle contract.",
        "fix": "Use host_input_schema_version 4 with the complete cognitive "
               "cycle, or omit forecast_registrations.",
    },
    "forecast_registrations_must_be_a_list": {
        "means": "forecast_registrations was not a list.",
        "fix": "Use a list of immutable forecast objects, or omit the field "
               "when no forecast is registered this cycle.",
    },
    "forecast_registrations_too_many": {
        "means": "The cycle attempted to register more than eight forecasts.",
        "fix": "Keep only the bounded forecasts actually selected by the host "
               "for this cycle. Do not register predictions for volume.",
    },
    "forecast_assessment_required": {
        "means": "The cycle did not state whether its decision rests on a "
                 "material falsifiable premise.",
        "fix": "Add decision.forecast_assessment with status required or "
               "not_required, a bounded rationale, material_premise or null, "
               "and forecast_ids.",
    },
    "forecast_assessment_invalid": {
        "means": "The forecast assessment was malformed or disagreed with "
                 "the cycle's forecast registrations.",
        "fix": "For required, state the premise and decision-material "
               "registered forecast IDs. For not_required, use null premise "
               "and an empty material ID list.",
    },
    "decision_stage_forecast_assessment_mismatch": {
        "means": "The decision stage's forecast assessment disagreed with "
                 "the top-level decision.",
        "fix": "Copy decision.forecast_assessment exactly into "
               "stage_outputs.decision.forecast_assessment.",
    },
    "forecast_registration_invalid": {
        "means": "A forecast row had an invalid ID, field set, or required "
                 "bounded text.",
        "fix": "Use the canonical forecast shape exactly. Keep forecast_id "
               "unique and provide thesis, portfolio_context, "
               "invalidation_condition, metric, horizon, expectation, "
               "confidence, optional benchmark/entry context, risk "
               "assumptions, and current-cycle evidence.",
    },
    "forecast_registration_duplicate_id": {
        "means": "A forecast ID was reused in this cycle or already exists in "
                 "the append-only journal.",
        "fix": "Choose a new forecast_id. Never rewrite an earlier forecast; "
               "use supersedes_forecast_id for a visible revision.",
    },
    "forecast_registration_duplicate_key": {
        "means": "The cycle registered the same opportunity, metric source, "
                 "and target horizon more than once.",
        "fix": "Keep one forecast for that measurable event in this cycle.",
    },
    "forecast_opportunity_invalid": {
        "means": "The forecast did not link to a known durable or same-cycle "
                 "opportunity.",
        "fix": "Set opportunity_id to an opportunity in "
               "FEEDBACK.json.opportunity_ledger or one created by this "
               "cycle's opportunity_updates.",
    },
    "forecast_source_invalid": {
        "means": "A metric, benchmark, or entry source was incomplete.",
        "fix": "Provide tool, field, instrument_ref, and stable_ref so the "
               "later outcome must observe the same numeric source and field.",
    },
    "forecast_metric_invalid": {
        "means": "A numeric metric or benchmark had an invalid name, unit, "
                 "baseline, source, or observation timestamp.",
        "fix": "Use a finite baseline observed no later than this cycle. Units "
               "are currency, percent, ratio, count, or basis_points. The "
               "metric has exactly name, unit, baseline_value, "
               "baseline_observed_at and source: never copy "
               "baseline_age_seconds from FEEDBACK forecast_ledger (the "
               "ledger computes it). For cycles after "
               f"{ADMISSION_REPAIR_EFFECTIVE_AT} that key is removed instead "
               "of dropping every forecast.",
    },
    "forecast_expectation_invalid": {
        "means": "The forecast expectation was not deterministically "
                 "resolvable.",
        "fix": "For direction use up or down with null bounds; ties resolve "
               "false. Express a flat view as a range. For range use ordered "
               "inclusive numeric bounds and direction null. Never copy "
               "resolution_rule from FEEDBACK forecast_ledger (the ledger "
               f"derives it; for cycles after {ADMISSION_REPAIR_EFFECTIVE_AT} "
               "it is removed).",
    },
    "forecast_horizon_invalid": {
        "means": "The forecast horizon was malformed or did not end after "
                 "registration.",
        "fix": "Provide a bounded label and timezone-qualified target_at later "
               "than this cycle's effective snapshot time.",
    },
    "forecast_confidence_invalid": {
        "means": "confidence_probability was not a finite number from 0 to 1.",
        "fix": "Provide the host's ex-ante probability from 0 through 1. It is "
               "stored for later calibration, not treated as precision proof.",
    },
    "forecast_entry_context_invalid": {
        "means": "Optional discovery, recommendation, or hypothetical entry "
                 "context was incomplete, future-dated, or non-positive.",
        "fix": "Use null or provide kind, bounded expression, positive price, "
               "timezone-qualified observed_at, and a complete source. This "
               "context never creates an order.",
    },
    "forecast_risk_assumptions_invalid": {
        "means": "Risk assumptions were absent, malformed, or unbounded.",
        "fix": "Provide 1-8 concise assumptions that frame the forecast but do "
               "not change its deterministic resolution rule.",
    },
    "forecast_evidence_invalid": {
        "means": "Forecast evidence was empty, malformed, duplicated, or did "
                 "not resolve inside the current cycle.",
        "fix": "Provide 1-8 unique current-cycle stage:<stage_id> or "
               "finding:<finding_id> references.",
    },
    "forecast_supersession_required": {
        "means": "An open forecast already exists for the same opportunity, "
                 "metric source, and target horizon.",
        "fix": "Do not silently re-forecast. Either omit the new row or set "
               "supersedes_forecast_id to the exact currently open forecast.",
    },
    "forecast_supersession_invalid": {
        "means": "The forecast tried to supersede an unknown, already "
                 "superseded, or different measurable event.",
        "fix": "Reference the currently open forecast with the same "
               "opportunity, metric source, and target_at.",
    },
    "forecast_resolution_invalid": {
        "means": "A forecast's resolution contract was not an exact SEC XBRL "
                 "contract the Mac can score, so only that forecast was "
                 "dropped.",
        "fix": "Use resolution {kind:\"sec_xbrl\", cik (10 digits), "
               "taxonomy:\"us-gaap\", concept (standard us-gaap element), "
               "unit:\"USD\", currency:\"USD\", divisor (1, 1000, 1000000 or "
               "1000000000), period {start, end} (YYYY-MM-DD duration), "
               "forms [\"10-Q\"] or [\"10-K\"] (never /A), baseline_fact "
               "{accn, start, end, value}} copied from SEC companyconcept. "
               "metric.unit must be currency, metric.baseline_value must "
               "equal baseline_fact.value / divisor, range bounds use the "
               "same scale, and period.end must follow baseline_fact.end. "
               "Otherwise omit resolution and keep the forecast "
               "host-measured.",
    },
    "forecast_outcome_lookalike_key_unsupported": {
        "means": "A forecast-outcome-like top-level key would be ignored.",
        "fix": "Use exactly forecast_outcomes as a list. Singular or renamed "
               "keys are refused rather than silently treated as success.",
    },
    "forecast_outcomes_require_schema_v3": {
        "means": "Forecast outcomes were supplied outside the canonical "
                 "schema-v3/v4 full-cycle contract.",
        "fix": "Use host_input_schema_version 4 with the complete cognitive "
               "cycle, or omit forecast_outcomes.",
    },
    "forecast_outcomes_must_be_a_list": {
        "means": "forecast_outcomes was not a list.",
        "fix": "Use a list of forecast outcome observations, or omit the field "
               "when no matured forecast is measured this cycle.",
    },
    "forecast_outcomes_too_many": {
        "means": "The cycle attempted to measure more than eight forecasts.",
        "fix": "Submit only the bounded matured forecasts actually observed "
               "from their frozen sources in this cycle.",
    },
    "forecast_outcome_invalid": {
        "means": "A forecast outcome row had an invalid field set or "
                 "invalidation reason.",
        "fix": "Use exactly forecast_id, tool_call_id, invalidation_reason, "
               "and evidence. The runtime extracts the value and time; do not "
               "supply a grade or observed_value.",
    },
    "forecast_outcome_unknown_forecast": {
        "means": "The outcome referenced no persisted immutable forecast.",
        "fix": "Use a forecast_id from FEEDBACK.json.forecast_ledger.",
    },
    "forecast_outcome_duplicate_forecast": {
        "means": "The same forecast appeared more than once in one outcome "
                 "submission.",
        "fix": "Keep exactly one row per forecast_id.",
    },
    "forecast_outcome_already_measured": {
        "means": "A terminal outcome already exists for this forecast.",
        "fix": "Do not submit another outcome. Terminal measurement is "
               "append-only and keyed by forecast_id.",
    },
    "forecast_outcome_resolver_owned": {
        "means": "The forecast has a sec_xbrl resolution, so only the Mac "
                 "resolver scores it from SEC filings; the host outcome row "
                 "was dropped and not scored.",
        "fix": "Never submit forecast_outcomes for a forecast whose "
               "forecast_ledger item says measured_by mac_resolver. An "
               "invalidation_reason cannot override the resolver outcome.",
    },
    "forecast_source_unresolvable": {
        "means": "A new forecast's frozen metric.source cannot resolve it: "
                 "its stable_ref is not an http(s) document URL "
                 "(pseudo_reference) or the source names an earlier period "
                 "than the target (period_mismatch). The forecast was kept "
                 "with this warning; once revision forecast_source_invalid "
                 "is active it is refused.",
        "fix": "Freeze the document a later run will read at target_at: "
               "its exact http(s) URL, or the issuer's results page for the "
               "target period, never a search or last year's release.",
    },
    "forecast_source_invalid_row": {
        "means": "A source_invalid forecast_outcomes row was dropped: its "
                 "reason disagrees with the evidence (reason_unverified: "
                 "period_mismatch or pseudo_reference the Mac does not find "
                 "in the registration; no_read_error: the cited call is not "
                 "a failed read of the frozen URL; url_read_succeeded: this "
                 "run read that URL), before_target (url_unretrievable "
                 "before target_at), its tool_call_id does not name the "
                 "frozen stable_ref, or the forecast is an IBKR forecast.",
        "fix": "Declare url_unretrievable only at or after target_at, citing "
               "this run's open of the exact frozen URL whose result is the "
               "read error, and only when no read of it succeeded; if it "
               "reads, measure the forecast. IBKR forecasts are measured, "
               "never declared source_invalid.",
    },
    "forecast_outcome_tool_call_invalid": {
        "means": "The outcome did not bind to a current-cycle connector call "
                 "matching the forecast's frozen tool and stable reference.",
        "fix": "Use the current research tool_call_id whose provenance has "
               "result_origin connector_response, the same tool, and the "
               "forecast metric stable_ref, verbatim, as provenance "
               "stable_ref or as a source_refs value.",
    },
    "forecast_outcome_time_invalid": {
        "means": "The connector observation was before target_at, after the "
                 "frozen observation window, or after the cycle snapshot.",
        "fix": "Observe the frozen source only inside target_at through "
               "target_at plus observation_window_seconds. Do not wait for a "
               "later favorable value.",
    },
    "forecast_outcome_value_invalid": {
        "means": "The frozen metric field could not be extracted as a finite "
                 "number from the connector result.",
        "fix": "Use a connector call whose raw result contains the exact "
               "metric.source.field frozen in the forecast.",
    },
    "forecast_outcome_evidence_invalid": {
        "means": "Outcome evidence was empty, malformed, duplicated, or not "
                 "present in the current cycle.",
        "fix": "Provide 1-8 unique current-cycle stage:<stage_id> or "
               "finding:<finding_id> references.",
    },
    "opportunity_event_id_duplicate": {
        "means": "The candidate reused an opportunity event ID within the "
                 "same input.",
        "fix": "Give each lifecycle event a unique event_id. Multiple ordered "
               "events for one opportunity may share opportunity_id, not "
               "event_id.",
    },
    "opportunity_event_id_reused": {
        "means": "The event ID already exists in the immutable journal.",
        "fix": "Create a new event_id for the new transition. Never rewrite "
               "or reuse an already persisted opportunity event.",
    },
    "opportunity_evidence_invalid": {
        "means": "Opportunity evidence was empty, malformed, duplicated, or "
                 "not present in the current cycle.",
        "fix": "Provide 1-8 unique current-cycle references using "
               "stage:<stage_id> or finding:<finding_id> that exactly match "
               "this candidate.",
    },
    "opportunity_initial_state_invalid": {
        "means": "A new opportunity did not begin with the canonical initial "
                 "transition.",
        "fix": "For a previously unseen opportunity_id, set from_state to null "
               "and to_state to new. To place it straight into another "
               "state, add a second event from new in the same candidate; "
               "a quarantine action repaired:...:split_initial_state means "
               "the Mac made that split for you.",
    },
    "opportunity_transition_invalid": {
        "means": "The requested opportunity lifecycle transition is not legal.",
        "fix": "Use the current state from FEEDBACK.json.opportunity_ledger "
               "and follow the documented transition graph. Reopening a "
               "terminal opportunity returns it to new with explicit lineage.",
    },
    "opportunity_duplicate_identity": {
        "means": "A different opportunity_id already owns the same normalized "
                 "instrument, type, family, direction, and thesis key.",
        "fix": "Update the existing opportunity_id instead of creating a "
               "duplicate. Add new evidence through another immutable event.",
    },
    "opportunity_state_mismatch": {
        "means": "The submitted from_state disagrees with the journal's latest "
                 "state for this opportunity.",
        "fix": "from_state may be omitted for an existing opportunity_id: the "
               "runtime fills it from the ledger automatically. If supplied "
               "explicitly it must equal FEEDBACK.json.opportunity_ledger's "
               "current state for this opportunity. For cycles after "
               f"{ADMISSION_REPAIR_EFFECTIVE_AT} a stale from_state is "
               "replaced by the ledger state when your to_state is a legal "
               "move from it (action repaired:...from_state=<state>); "
               "otherwise the update is still dropped.",
    },
    "opportunity_identity_changed": {
        "means": "An update attempted to change the immutable identity of an "
                 "existing opportunity.",
        "fix": "Repeat the existing normalized identity exactly. If the thesis "
               "is genuinely different, create a new opportunity and let the "
               "soft-collision feedback expose the relationship.",
    },
    "opportunity_reopen_invalid": {
        "means": "A terminal opportunity was reopened without exact prior "
                 "event lineage, or (cycles before 2026-10-30) reopen "
                 "metadata appeared on a normal transition.",
        "fix": "Only rejected or invalidated opportunities may reopen to new. "
               "Set reopens_event_id to the latest full opportunity-event "
               "record ID shown in feedback.",
    },
    "opportunity_reopen_link_unknown": {
        "means": "reopens_event_id did not name an earlier opportunity event "
                 "of this opportunity (any earlier event for a new one); the "
                 "Mac dropped only the link and kept the update.",
        "fix": "Copy the reopens_event_id NEXT_RUN shows on the fired_triggers "
               "row you reworked, or the opportunity's id in "
               "next_candidate_template.opportunity_updates_legend."
               "reopens_event_ids; use null for a routine update.",
    },
    "cited_memory_id_unknown": {
        "means": "memory_retrieval cited a memory id the journal did not "
                 "have when this cycle observed the account (or one of the "
                 "cycle's own records). The Mac dropped only that id from "
                 "memory_ids (in a stage_status summary it only warns) and "
                 "kept the cycle.",
        "fix": "Copy ids exactly from NEXT_RUN memory_packets (the keys "
               "inside each group); cite only ids you actually used, never "
               "an id of this run's own findings or stages.",
    },
    "cited_memory_ids_invalid": {
        "means": "memory_retrieval.memory_ids was not a list; the Mac "
                 "dropped the field and kept the cycle.",
        "fix": "Send memory_ids as a list of NEXT_RUN memory_packets ids, "
               "or [] when no packet applied to this run.",
    },
    "cited_memory_change_missing": {
        "means": "The memory_retrieval output did not say what memory "
                 "changed; warned only, nothing was dropped.",
        "fix": "Set memory_retrieval.memory_changed to \"memory changed: "
               "<what it changed in this decision>\" or \"memory changed "
               "nothing because <reason>\" (stage_status: in its summary).",
    },
    "opportunity_update_reconciliation_failed": {
        "means": "An opportunity event no longer matched journal state when "
                 "the executor attempted to persist it.",
        "fix": "Treat this as a concurrency or recovery conflict. Read the "
               "latest opportunity ledger, preserve the candidate, and submit "
               "a new event from the actual current state.",
    },
    "opportunity_event_payload_mismatch": {
        "means": "A retry found the same opportunity event ID with different "
                 "content or causal parents.",
        "fix": "Do not rewrite an event. Restore the exact accepted bytes for "
               "recovery or use a new event_id for a genuinely new update.",
    },
    "opportunity_backfill_chain_invalid": {
        "means": "Opportunity recovery could not safely order the audit chain.",
        "fix": "Preserve the journal and repair its integrity before "
               "backfilling opportunity events.",
    },
    "goal_mode_invalid": {
        "means": "A goal observation could not be routed to a supported "
                 "journal-backed lifecycle operation.",
        "fix": "Send each goal_observations entry as an object with mode "
               "create, progress, or close. Do not omit mode, send a blank "
               "mode, use legacy grade, or invent another mode.",
    },
    "goal_creation_invalid": {
        "means": "A requested open goal was not a unique, current-cycle, "
                 "machine-gradable controllable goal.",
        "fix": "Send at most one goal_observations entry with mode create. "
               "Use finite numeric baseline, partial_target, and "
               "success_target in strict directional order, created_at equal "
               "to this cycle's as_of, a future deadline, and caused_by "
               "evidence from this cycle. Never reuse a prior goal_id. "
               "For cycles after 2026-10-31T00:00:00Z "
               "(runtime/self_set_goals.py) up to three goals may be open: "
               "success_metric must be a key of FEEDBACK "
               "goals.mac_grading.metrics with its direction and "
               "metric_type, plus one of its counters as counter_metric, a "
               "numeric counter_limit, falsified_if and a deadline 7 to 28 "
               "days out.",
    },
    "goal_progress_invalid": {
        "means": "A progress observation did not describe the current open "
                 "goal with finite, current-cycle evidence.",
        "fix": "Send at most one progress row per open goal. Supply goal_id, "
               "observed_at equal to this cycle's as_of, a finite numeric "
               "observed_value, assessment, evidence linked to this cycle, "
               "and caused_by. Do not send a goal snapshot or any terminal "
               "status, grade, result, outcome, verdict, score, or final. "
               "mac_graded_goal: the Mac measures and grades that goal; "
               "send no progress or close row for it.",
    },
    "goal_close_invalid": {
        "means": "A terminal observation could not safely close the current "
                 "journal-backed goal.",
        "fix": "Use mode close once for the open goal. For measurement, wait "
               "until its deadline and provide a finite observed_value. For "
               "invalidation, which only counts before the deadline, omit "
               "observed_value and explain why the premise "
               "became ungradable. Include current-cycle evidence and complete "
               "causal analysis. Never send a goal snapshot or terminal "
               "status; the runtime computes it.",
    },
    "goal_invalidation_after_deadline": {
        "means": "A goal close declared closure_basis invalidated at or "
                 "after the goal's own deadline. A target not reached by its "
                 "deadline is a miss, not an invalid goal, so the runtime "
                 "recorded terminal_status missed (invalidation_declined); "
                 "the close and the cycle were kept.",
        "fix": "After the deadline, close with closure_basis measurement and "
               "the observed_value measured this cycle; the runtime grades "
               "met, partially_met or missed. Use invalidated only before "
               "the deadline, on independent evidence that the goal itself "
               "became ungradable or irrelevant. Poor progress, a missed "
               "target or an expired deadline is never invalidation.",
    },
    "forecast_adverse_invalidation_declined": {
        "means": "A forecast outcome carried invalidation_reason, but the "
                 "measured value resolved the frozen expectation as false. A "
                 "forecast is not invalidated by its own falsifier, so the "
                 "runtime scored it as a miss (invalidated false, "
                 "invalidation_declined) and kept the reason as a note; the "
                 "outcome and the cycle were kept.",
        "fix": "Send invalidation_reason null for an adverse outcome: a miss "
               "is valid calibration evidence. The measurement happens at or "
               "after target_at, so invalidation_reason cannot remove a "
               "measured miss; state any event that broke comparability "
               "(split, ticker change) in the reason and it stays on the "
               "record for review.",
    },
    "put_cash_coverage_violation": {
        "means": "This cycle created a new short put (a verified "
                 "single-contract SELL create of a put, any create of the "
                 "cycle, not only decision.ibkr_instruction_id) although the "
                 "NEXT_RUN it read did not say "
                 "book_feed.put_cash_coverage \"covered\" (the Mac rebuilds "
                 "that word from what it had journaled by the cycle's "
                 "as_of), or decision.instruction.rationale_one_line did not "
                 "say \"cash coverage: covered per Mac check\". The detail is "
                 "<word>:<phrase_present|phrase_missing>:<IBKR instruction "
                 "id>. The instruction already exists in IBKR, so the cycle "
                 "was kept, not refused; its decision card says "
                 "transmit_flag \"staged against the cash-coverage rule: do "
                 "not transmit\".",
        "fix": "In your next run delete that instruction (B7: delete order "
               "instruction once, then get order instructions, both rows in "
               "order_instruction_activity, its cycle in supersedes) unless "
               "NEXT_RUN book_feed.put_cash_coverage is now \"covered\". If "
               "it is covered and you keep the put, say \"cash coverage: "
               "covered per Mac check\" for it under INSTRUCTIONS FOR YOU; "
               "the card keeps its flag, so prefer replacing it with a new "
               "put whose rationale_one_line carries the phrase. While the "
               "word is short or unknown stage no new short put; rolls of "
               "existing puts stay allowed.",
    },
    "put_cash_coverage_right_unknown": {
        "means": "This cycle created a SELL instruction (a verified "
                 "single-contract SELL create the host did not call a close) "
                 "whose put or call the Mac could not read: no "
                 "contract_description with Put or Call (or right), no "
                 "shares word or asset class, and no option-chain or quote "
                 "row of this cycle for its conid (the saved listing has no "
                 "right), while the NEXT_RUN it read did not say "
                 "book_feed.put_cash_coverage \"covered\" or "
                 "decision.instruction.rationale_one_line lacked \"cash "
                 "coverage: covered per Mac check\". The detail is "
                 "<word>:<phrase_present|phrase_missing>:<IBKR instruction "
                 "id>. The cycle was kept, not refused; its decision card "
                 f"says transmit_flag \"{RIGHT_UNKNOWN_FLAG}\".",
        "fix": "If it is a new short put, delete it in your next run as "
               "for put_cash_coverage_violation unless NEXT_RUN "
               "book_feed.put_cash_coverage is now \"covered\". If it is a "
               "call or shares, the card keeps its flag: delete it and stage "
               "it again named, or say what it is under INSTRUCTIONS FOR "
               "YOU. Name every SELL you stage: contract_description \"<SYM> "
               "<expiry> <strike> Put|Call\" or \"<SYM> shares\" in "
               "decision.instruction, and keep the chain or quote read that "
               "lists its conid.",
    },
    "roll_expiry_choice_unstated": {
        "means": "This cycle's decision.instruction is a ROLL whose "
                 "rationale_one_line and decision.rationale say neither "
                 "\"furthest listed expiry\" nor \"nearer than furthest\". "
                 "The operator's default for a roll's new leg is the "
                 "furthest listed expiry that meets the roll rules "
                 "(OPERATOR_PREFERENCES.md \"Roll expiry\"). Warning only: "
                 "the cycle was kept and its decision card says "
                 "expiry_choice \"not stated\".",
        "fix": "Until operator_view_comparison is active, price the "
               "furthest listed expiry first and say \"furthest "
               "listed expiry\" in rationale_one_line, or \"nearer than "
               "furthest: <reason>\" when the furthest has no usable market "
               "or no zero or credit roll. For this roll, state which in your "
               "next chat reply under INSTRUCTIONS FOR YOU. When the "
               "revision is active, thesis economics may justify nearer "
               "terms even with a usable furthest expiry; disclose why.",
    },
    "resale_without_newer_thesis": {
        "means": "This cycle's new sale repeats a contract family the "
                 "operator rejected (same name and right, a similar or "
                 "lower call strike or a similar or higher put strike, the "
                 "same or a similar expiry; runtime/operator_views.py), and "
                 "decision.thesis_version_id names no version of that name "
                 "written after his rejection. The detail is <SYM>:<rejected "
                 "instruction id or ->:<rejection date>. Warning only: the "
                 "cycle was kept and its decision card says resale_check.",
        "fix": "Do not offer that kind of sale again until a thesis version "
               "written after his rejection carries his words in "
               "operator_views with how_treated and the payoff under it is "
               "positive; cite that version_id. When operator_view_comparison "
               "is active, his view is a disclosed comparison, not an extra "
               "payoff veto. For this instruction, say "
               "in your next chat reply under INSTRUCTIONS FOR YOU that it "
               "repeats a sale he rejected, and withdraw it (B7) unless a "
               "newer thesis stands behind it.",
    },
    "resale_check_unavailable": {
        "means": "Staging could not read the operator's verdicts to check "
                 "whether this new sale repeats one he rejected. Warning "
                 "only: the cycle was kept.",
        "fix": "Read operator/instruction_answers.jsonl and "
               "operator/dispositions.jsonl yourself before relying on the "
               "sale, and say whether it repeats a rejected one.",
    },
    "limit_off_tick": {
        "means": "This cycle's decision.instruction.limit_price is on no "
                 "valid option tick: not a whole cent (a single option or a "
                 "combo net), or, for a US single option at or above 3.00, "
                 "not a multiple of 0.05. IBKR rejects or adjusts it at "
                 "transmit, so the operator has to fix it by hand. Warning "
                 "only: the cycle was kept and its decision card says "
                 f"limit_tick \"{OPTION_TICK_CARD_NOTE}\".",
        "fix": "Round a single option's limit toward mid to a valid tick "
               "(US: 0.01 below 3.00 and 0.05 from 3.00 for Penny Program "
               "classes, 0.05 and 0.10 for others; Eurex 0.01) and take a "
               "roll's net from rollCheck (0.01). For this instruction, give "
               "the rounded limit in your next chat reply under INSTRUCTIONS "
               "FOR YOU.",
    },
    "call_not_covered": {
        "means": "This cycle created an instruction that sells a call to "
                 "open (a single contract or a combo leg, netted per name "
                 "across the cycle's creates, so a roll is not counted) on "
                 "a name whose held shares in the Mac's private book do not "
                 "cover it, 100 shares per contract, after every short call "
                 "and every still-live call instruction already on it. The "
                 "detail is short:<SYMBOL>:<IBKR instruction id>. The "
                 "instruction already exists in IBKR, so the cycle was "
                 "kept, not refused; its decision card says transmit_flag "
                 f"\"{CALL_SHORT_FLAG}\".",
        "fix": "In your next run delete that instruction (B7: delete order "
               "instruction once, then get order instructions, both rows in "
               "order_instruction_activity, its cycle in supersedes). Sell "
               "a new call only on a name whose NEXT_RUN premium_hints row "
               "says call_coverage \"covered\" (room for one more "
               "contract; the Mac checks the quantity you stage).",
    },
    "call_coverage_unknown": {
        "means": "This cycle created an instruction that sells a call to "
                 "open, and the Mac could not check that held shares cover "
                 "it: the detail is <reason>:<SYMBOL or ->:<IBKR instruction "
                 "id>, reason no_private_book (not the Mac's primary "
                 "executor), no_current_statement (book_feed not ok, stale "
                 "or not current at your as_of), no_capacity (no private "
                 "check for that statement), right_unknown (a SELL leg, "
                 "here or in a live instruction on the name, whose put or "
                 "call no source reads), symbol_unknown, "
                 "contract_unreadable or a book problem (multi_account, "
                 "nonstandard_multiplier, ambiguous_identity). The cycle was "
                 "kept, not refused; its decision card says transmit_flag "
                 f"\"{CALL_UNKNOWN_FLAG}\".",
        "fix": "Delete it in your next run (B7) unless the operator confirms "
               "the shares under INSTRUCTIONS FOR YOU; the card keeps its "
               "flag. Name every leg you stage (contract_description "
               "\"<SYM> <expiry> <strike> Call\" or a decision leg with its "
               "conid and right) and stage new calls only where NEXT_RUN "
               "premium_hints says call_coverage \"covered\".",
    },
    "cognitive_stages_must_be_nonempty_list": {
        "means": "A v2 full-cycle input did not include cognitive_stages.",
        "fix": "Do not send cognitive_stages in a semantic candidate; the "
               "Mac builder generates the stage list. memory_distillation "
               "is a separate optional top-level field, not a replacement "
               "for cognitive_stages.",
    },
    "cognitive_stage_not_an_object": {
        "means": "A cognitive stage row was not an object.",
        "fix": "Each stage needs stage_id, phase, depends_on, required, "
               "status, tools_used, and output.",
    },
    "cognitive_stage_missing": {
        "means": "A cognitive stage omitted a required field.",
        "fix": "The detail names the stage/field. Include stage_id, phase, "
               "depends_on, required, status, tools_used, and output.",
    },
    "cognitive_stage_output_not_object": {
        "means": "A cognitive stage output was not an object.",
        "fix": "Store the actual structured output for that stage.",
    },
    "cognitive_stage_output_missing": {
        "means": "A completed cognitive stage supplied a placeholder rather "
                 "than the evidence needed to audit it.",
        "fix": "Every stage output includes observations, evidence_status, "
               "blockers, confidence, and next_actions. The detail names the "
               "stage and all missing fields.",
    },
    "cognitive_stage_output_not_list": {
        "means": "A stage output collection was not a list.",
        "fix": "observations, blockers, and next_actions are lists, including "
               "[] when genuinely empty.",
    },
    "cognitive_stage_confidence_invalid": {
        "means": "Stage confidence was not a number from 0 through 1.",
        "fix": "Use a numeric confidence in [0,1], or null when the stage "
               "cannot support one.",
    },
    "cognitive_stage_evidence_status_invalid": {
        "means": "A stage used an evidence-quality label outside the v2 "
                 "contract.",
        "fix": "Use verified, cross_checked, partial, unknown, or "
               "not_applicable. Evidence quality is separate from whether "
               "the stage itself completed.",
    },
    "cognitive_stage_blockers_empty": {
        "means": "A blocked or failed stage did not say what blocked it.",
        "fix": "Keep the stage in the plan and put the exact reasons in "
               "output.blockers.",
    },
    "cognitive_stage_tools_not_list": {
        "means": "A cognitive stage tools_used value was not a list.",
        "fix": "Use the actual list of tools the stage called, including [] "
               "when it used none.",
    },
    "cognitive_stage_dependencies_not_list": {
        "means": "A cognitive stage depends_on value was not a list.",
        "fix": "List the stage ids whose committed outputs this stage used.",
    },
    "cognitive_stage_status_invalid": {
        "means": "A cognitive stage used an unknown status.",
        "fix": "Use completed, blocked, skipped, or failed.",
    },
    "duplicate_cognitive_stage_id": {
        "means": "Two cognitive stage rows used the same stage_id.",
        "fix": "Every stage id must be unique in one cycle. Never select a "
               "core stage (e.g. decision) as an agenda candidate. "
               + STAGE_PLAN_LENIENCY_TEXT,
    },
    # Protocol v2 slice 3 (docs/PROTOCOL_V2.md): compact stage status.
    "stage_status_not_provided": {
        "means": "A compact stage_status row left out summary, evidence, "
                 "blockers or confidence (detail: stage and fields). The "
                 "stage keeps the status you wrote; the missing fields are "
                 "recorded as not_provided, never filled in.",
        "fix": "Nothing to retry. Next cycle give every stage_status row a "
               "one-line summary, 1-8 stage:<id>/finding:<id> evidence refs "
               "from that cycle, blockers ([] when none) and a confidence "
               "(0-1 or null).",
    },
    "stage_status_fields_ignored": {
        "means": "A compact stage_status row carried keys outside the "
                 "compact-v1 shape; they were not kept.",
        "fix": "Use only stage_id, status, summary, evidence, blockers and "
               "confidence in stage_status rows. Put research detail in "
               "research[], findings[] or decision.rationale.",
    },
    "stage_status_ignored": {
        "means": "The candidate sent both stage_outputs and stage_status; "
                 "the full stage_outputs were used and stage_status ignored.",
        "fix": "Send one shape. Use stage_status only when "
               "next_candidate_template contains it; otherwise stage_outputs.",
    },
    "cognitive_stage_compact_output_invalid": {
        "means": "A canonical stage output marked compact-v1 does not have "
                 "the compact shape (detail: stage and field).",
        "fix": "Semantic candidates never hit this: send stage_status rows "
               "and let the Mac expand them. Never hand-write compact-v1 "
               "cognitive_stages.",
    },
    "cognitive_stage_compact_shape_before_cutover": {
        "means": "A stage output claims the compact-v1 shape in a cycle "
                 "before compact stage status took effect "
                 f"({COMPACT_STAGE_STATUS_EFFECTIVE_AT}).",
        "fix": "Earlier cycles use full stage_outputs. Never hand-write "
               "compact-v1 cognitive_stages.",
    },
    "full_cycle_stage_missing": {
        "means": "A v2 cycle omitted a core cognitive stage.",
        "fix": "The detail names it. Full cycles include portfolio, research "
               "director, memory retrieval, arbitration, portfolio fit, "
               "counterfactual, adversarial, governance, decision, learning, "
               "meta-research, and self-improvement.",
    },
    "full_cycle_stage_not_required": {
        "means": "A core full-cycle stage was marked optional.",
        "fix": "Core stages are required. If one cannot run, include it with "
               "status blocked and the exact blocker.",
    },
    "full_cycle_specialist_not_required": {
        "means": "A specialist selected by the Research Director was marked "
                 "optional in a full cycle.",
        "fix": "Mark every selected specialist required. Select only passes "
               "that fit the current host wake and record a real blocker if "
               "a selected pass cannot execute. "
               + STAGE_PLAN_LENIENCY_TEXT,
    },
    "full_cycle_specialist_not_isolated": {
        "means": "A selected specialist depended on another specialist or "
                 "on the wrong stage.",
        "fix": "Make every selected specialist an isolated sibling with "
               "depends_on exactly [\"memory_retrieval\"]. Do not chain "
               "specialists; combine their conclusions only in "
               "evidence_arbitration. "
               + STAGE_PLAN_LENIENCY_TEXT,
    },
    "evidence_arbitration_dependencies_mismatch": {
        "means": "Evidence arbitration did not depend on every selected "
                 "specialist, or depended on the wrong stages.",
        "fix": "Set evidence_arbitration.depends_on to the complete list of "
               "selected specialist stage ids. If there are no specialists, "
               "depend on memory_retrieval. "
               + STAGE_PLAN_LENIENCY_TEXT,
    },
    "cognitive_stage_completed_after_noncompleted_dependency": {
        "means": "A stage claimed completion even though one of its declared "
                 "dependencies was blocked, failed, or skipped.",
        "fix": "Run preflight(candidate,FEEDBACK) before writing. "
               "For research_director, market_scout must be completed; "
               "skipping the scout while completing its consumer refuses. "
               "Never claim an unperformed pass ran. Correct the status "
               "and downstream statuses honestly. If the upstream "
               "pass ran but found incomplete evidence, mark that pass "
               "completed with evidence_status partial and list the evidence "
               "gaps in output.blockers. Use blocked only when the pass "
               "itself could not execute.",
    },
    "cognitive_plan": {
        "means": "The committed stage dependency graph is invalid.",
        "fix": "The detail names a missing, duplicate, self, or cyclic "
               "dependency. "
               + STAGE_PLAN_LENIENCY_TEXT,
    },
    "decision_stage_disagrees_with_decision": {
        "means": "The decision stage output and top-level decision name "
                 "different statuses.",
        "fix": "Make them identical. The executor cannot choose which claim "
               "is the real one.",
    },
    "decision_stage_repetition_review_mismatch": {
        "means": "The decision stage and top-level decision carry different "
                 "repetition reviews.",
        "fix": "Copy decision.repetition_review unchanged into the decision "
               "stage output. Semantic candidates do this automatically.",
    },
    "decision_stage_missing_rationale": {
        "means": "The decision stage did not carry its own rationale.",
        "fix": "Repeat the top-level decision rationale in the committed "
               "decision-stage output.",
    },
    "missing_decision": {
        "means": "'decision' was absent, not an object, or had no status.",
        "fix": "Send {'status': ..., 'rationale': ..., 'rests_on': [...]}. Note "
               "the field is 'status', not 'decision_status'.",
    },
    "decision_status_not_allowed": {
        "means": "The decision status was not one the runtime recognises.",
        "fix": "Use one of: blocked, wait, researching, experiment, "
               "recommended. An unrecognised status is silently recorded as "
               "'blocked', which would misreport what you decided.",
    },
    "decision_without_rationale": {
        "means": "The decision gave no reasoning.",
        "fix": "Set a non-empty 'rationale'. A decision with no stated reason "
               "cannot be reviewed or learned from.",
    },
    "decision_repetition_review_field_required": {
        "means": "A new full-schema candidate omitted the repetition-review "
                 "field, so the runtime cannot distinguish no review from a "
                 "forgotten review.",
        "fix": "Add decision.repetition_review. Use null when there is no "
               "finalized prior decision or the status changed; otherwise "
               "supply the exact review object from the schema contract.",
    },
    "decision_repetition_review_required": {
        "means": "The decision repeats the latest finalized decision status "
               "without reviewing why repetition is warranted.",
        "fix": "Add decision.repetition_review with exactly prior_cycle_id, "
               "disposition, evidence_delta, unresolved_question_ids, and "
               "rationale. The detail names the exact prior cycle and status.",
    },
    "decision_repetition_review_not_object": {
        "means": "decision.repetition_review is not an object.",
        "fix": "Use the exact object shape shown in the schema example.",
    },
    "decision_repetition_review_unexpected": {
        "means": "A non-null repetition review was supplied even though no "
                 "prior finalized decision exists or the status changed.",
        "fix": "Set decision.repetition_review to null. A review is meaningful "
               "only when the current status exactly repeats the latest "
               "finalized prior status.",
    },
    "decision_repetition_review_fields": {
        "means": "The repetition review omitted a required field or added an "
               "unsupported field.",
        "fix": "Use exactly prior_cycle_id, disposition, evidence_delta, "
               "unresolved_question_ids, and rationale. The detail lists "
               "missing and extra fields.",
    },
    "decision_repetition_prior_cycle_mismatch": {
        "means": "The review names a cycle other than the latest finalized "
               "prior cycle derived from the audit journal.",
        "fix": "Set prior_cycle_id to the expected cycle named in the detail. "
               "Do not infer it from filenames or FEEDBACK history.",
    },
    "decision_repetition_disposition_invalid": {
        "means": "The repetition review used an unsupported disposition.",
        "fix": "Use exactly one of new_evidence, bounded_experiment, or "
               "deliberate_wait.",
    },
    "decision_repetition_evidence_delta_not_list": {
        "means": "The repetition review evidence_delta is not a list.",
        "fix": "Set evidence_delta to a list of current-cycle stage:<id> or "
               "finding:<id> references. Use [] when the disposition does "
               "not rely on new evidence.",
    },
    "decision_repetition_evidence_delta_required": {
        "means": "The new_evidence disposition did not identify what changed.",
        "fix": "Add at least one current-cycle stage:<id> or finding:<id> "
               "reference to evidence_delta.",
    },
    "decision_repetition_evidence_ref_invalid": {
        "means": "An evidence_delta entry does not resolve to a current-cycle "
               "stage or finding.",
        "fix": "The runtime already fixes this whenever it safely can: a "
               "bare id that exactly matches a current finding or stage "
               "gets its finding:/stage: prefix restored, and any entry "
               "that still doesn't resolve gets replaced by every current "
               "finding:<id> (with your original text preserved in "
               "rationale) as long as this cycle has at least one finding. "
               "This code still fires only when new_evidence is claimed but "
               "the cycle produced no findings at all -- write at least one "
               "current finding and cite it, or choose a disposition that "
               "matches what you actually did.",
    },
    "decision_repetition_unresolved_question_ids_not_list": {
        "means": "unresolved_question_ids is not a list.",
        "fix": "Use a list of non-empty stable question IDs. Use [] when the "
               "chosen disposition does not depend on unresolved questions.",
    },
    "decision_repetition_unresolved_question_ids_required": {
        "means": "The deliberate_wait disposition did not name unresolved "
               "questions.",
        "fix": "Add at least one non-empty stable question ID to "
               "unresolved_question_ids. A repeated wait remains valid when "
               "the unresolved question and rationale are explicit.",
    },
    "decision_repetition_unresolved_question_id_invalid": {
        "means": "An unresolved question ID is empty or not a string.",
        "fix": "Replace the indexed value with a non-empty stable question ID.",
    },
    "decision_repetition_unresolved_question_id_unknown": {
        "means": "A deliberate_wait review names an ID that is not currently "
                 "open in durable opportunity research_state.",
        "fix": "Use exact IDs from open "
               "FEEDBACK.json.opportunity_ledger.items[].research_state."
               "missing_information entries, or choose another disposition.",
    },
    "decision_repetition_rationale_required": {
        "means": "The repetition review did not explain why the same status "
               "remains warranted.",
        "fix": "Add a non-empty evidence-backed repetition_review.rationale.",
    },
    "experiment_contract_required": {
        "means": "The decision or bounded_experiment review lacks a "
               "falsifiable experiment contract.",
        "fix": "Set decision.experiment to an object with hypothesis, "
               "mechanism, measurement, counter_metric, evaluation_window, "
               "and rollback_condition.",
    },
    "experiment_field_required": {
        "means": "The experiment contract omitted a required field.",
        "fix": "The detail names the missing field. Supply a concrete "
               "hypothesis, mechanism, measurement, counter_metric, "
               "evaluation_window, and rollback_condition.",
    },
    "cannot_verify_input_unchanged": {
        "means": "This cycle_id already has a receipt persisted from content "
                 "that cannot be compared to this file.",
        "fix": "Commit a NEW file with its own unique name. Never rewrite an "
               "input that has already been executed.",
    },
    "input_changed_after_persist": {
        "means": "This cycle_id already has a receipt, and this file differs "
                 "from the content that produced it.",
        "fix": "Commit a NEW file with its own unique name rather than "
               "overwriting a cycle that already ran.",
    },
    "invalid_host_input": {
        "means": "The input failed validation; the specific codes follow it.",
        "fix": "Correct the listed codes and commit a new file.",
    },
    "staging_file_misplaced": {
        "means": "A *.json file was staged one or more directories below "
                 "host_staging/ instead of directly inside it. The intake "
                 "scan only reads host_staging/*.json, so a nested file is "
                 "never read, never promoted, and never explained again "
                 "after this one archival.",
        "fix": "Stage every candidate, semantic source, and patch at the "
               "host_staging/ top level, never in a subdirectory you invent "
               "(host_staging/relay/ and rejected/, accepted_sources/, and "
               "accepted_patches/ are reserved for the runtime itself; "
               "run_notes/ holds run notes only). The "
               "detail names the misplaced relative path; recommit the same "
               "bytes directly under host_staging/ with a new filename.",
    },
    "run_note_invalid": {
        "means": "A file under host_staging/run_notes/ was not a valid run "
                 "note (detail: the broken rules: path, "
                 "name, size, json, keys, type:<key>, cycle_id, "
                 "started_at, outcome, summary, digits:summary, "
                 "number_words:<key>, private_words:<key>, "
                 "account_field:<key>). It was erased, not archived, "
                 "because it may hold account detail.",
        "fix": "Write a run note only as FEEDBACK run_note says: "
               "run_notes/<cycle_id>.json with exactly cycle_id, "
               "started_at, outcome and summary as strings, no digit "
               "outside cycle_id and started_at, no number word, no "
               "ownership or position statement and no account field or "
               "wording; never a candidate there.",
    },
    "decision_card_invalid": {
        "means": "A file under host_staging/cards/ was not a valid decision "
                 "card (detail: the broken rules, such as keys, name, "
                 "card_id, target_required, instruction:<field>, "
                 "digits:rationale, number_words:<key>, private_words:<key>, "
                 "privacy:<category>). It was erased, not archived, because "
                 "it may hold account detail; the decision is not recorded.",
        "fix": "Write a new card under a new n exactly as FEEDBACK "
               "decision_card says: twelve keys, numbers only in contract, "
               "instruction, quote, ids and dates, rationale and mac_verdict "
               "in words.",
    },
    "relay_pointer_invalid": {
        "means": "A host_staging/relay/ pointer could not land its named "
                 "commit. The detail names one reason: shape (strict-parse "
                 "or exact-key-set failure), sha_format (commit is not 40 "
                 "lowercase hex), commit_not_found (the SHA does not "
                 "resolve to a fetchable commit), multi_file (the commit "
                 "changes more than one path against its parent), "
                 "path_mismatch (the commit's one changed path differs "
                 "from the pointer's path), path_not_top_level (path is "
                 "not exactly host_staging/<name>.json, or names "
                 "FEEDBACK.json), not_ancestor (the commit's parent is not "
                 "on current main), too_large (the blob exceeds 1,000,000 "
                 "bytes), conflicting_existing (path already exists on "
                 "main with different bytes), or fetch_failed (the git "
                 "fetch of the commit or its blob timed out or otherwise "
                 "failed; this is an infrastructure hiccup, not a bad "
                 "pointer, so stage a fresh pointer naming the same commit "
                 "sha again next pass).",
        "fix": "A valid pointer is exactly "
               '{"schema_version":1,"commit":"<40 lowercase hex sha>",'
               '"path":"host_staging/<name>.json"} with no other keys, '
               "naming a commit already built with create_blob/create_tree/"
               "create_commit whose parent is on current main and that "
               "changes only that one path. multi_file almost always means "
               "create_tree omitted base_tree: without it the new tree "
               "holds only your one entry, so the commit deletes every "
               "other file in the repository. Always pass "
               "base_tree=<the current commit's tree sha from get_ref> and "
               "one entry for your path. Never edit or reuse an "
               "archived pointer; build a fresh commit and a fresh pointer "
               "filename instead.",
    },
}

for _code in (
    "known_instruction_recovery_source_missing",
    "known_instruction_recovery_source_invalid",
    "known_instruction_recovery_source_hash_mismatch",
):
    REFUSAL_GUIDANCE[_code] = {
        "means": "The immutable r27 recovery authority is unavailable or no "
                 "longer matches its pinned SHA-256.",
        "fix": "This is a repository integrity defect, not permission to "
               "guess or recreate the instruction. Preserve the candidate "
               "and restore the exact canonical r27 source bytes.",
    }

for _code in (
    "known_instruction_recovery_required",
    "known_instruction_recovery_requires_schema_version",
    "known_instruction_recovery_source_cycle_mismatch",
    "known_instruction_recovery_source_hash_required",
    "known_instruction_recovery_decision_status_mismatch",
):
    REFUSAL_GUIDANCE[_code] = {
        "means": "HH-13 is still missing and the candidate did not declare "
                 "the pinned r27 recovery lineage exactly.",
        "fix": "Add staged_order_instruction_recovery to the schema-v4 cycle. "
               "Copy source_cycle_id, source_sha256, and the original source "
               "decision status from the recovery contract without changing "
               "them.",
    }

for _code in (
    "known_instruction_recovery_create_missing",
    "known_instruction_recovery_create_mismatch",
):
    REFUSAL_GUIDANCE[_code] = {
        "means": "The recovery envelope omitted or changed the genuine r27 "
                 "create activity.",
        "fix": "Copy the exact JSON value at the contract's "
               "create_activity_path into "
               "staged_order_instruction_recovery.create_activity. Never "
               "call create order instruction again.",
    }

for _code in (
    "known_instruction_recovery_fresh_get_required",
    "known_instruction_recovery_fresh_get_operation",
    "known_instruction_recovery_fresh_get_tool",
    "known_instruction_recovery_fresh_get_time_invalid",
    "known_instruction_recovery_fresh_get_not_current_cycle",
    "known_instruction_recovery_get_state_mismatch",
):
    REFUSAL_GUIDANCE[_code] = {
        "means": "The recovery envelope did not contain a current-cycle get "
                 "whose exact result matches the committed instruction state.",
        "fix": "Call get order instructions now. Record operation, exact tool, "
               "request, result.order_instructions, and observed_at equal to "
               "this cycle's as_of. Copy the same returned list into the "
               "top-level order_instructions field.",
    }

for _code in (
    "known_instruction_recovery_status_invalid",
    "known_instruction_recovery_present_id_missing",
    "known_instruction_recovery_absent_id_present",
):
    REFUSAL_GUIDANCE[_code] = {
        "means": "The declared recovery status disagreed with the fresh "
                 "instruction state.",
        "fix": "Use status present only when the fresh get and top-level state "
               "both contain the pinned instruction id. Use absent only when "
               "both omit it; absence remains genuine evidence but does not "
               "complete HH-13.",
    }

for _code in (
    "known_instruction_recovery_instruction_required",
    "known_instruction_recovery_instruction_field",
    "known_instruction_recovery_instruction_identity",
    "known_instruction_recovery_instruction_mismatch",
):
    REFUSAL_GUIDANCE[_code] = {
        "means": "A present recovered instruction lacked the normalized "
                 "operator-facing contract or disagreed with r27.",
        "fix": "Provide action, quantity, order_type, limit_price, "
               "time_in_force, canonical instrument identity, "
               "rationale_one_line, review_condition, and rollback_condition. "
               "Trading fields must match the immutable r27 decision and "
               "create request.",
    }

for _code in (
    "learning_disposition_artifact_unresolved",
    "learning_disposition_artifacts_missing",
    "learning_disposition_evidence_missing",
    "learning_disposition_evidence_unresolved",
    "learning_disposition_no_change_has_artifacts",
    "learning_disposition_payload_invalid",
    "learning_disposition_rationale_invalid",
    "learning_disposition_receipt_cause_missing",
    "learning_disposition_record_count",
    "learning_disposition_record_type",
    "learning_disposition_schema_version",
    "learning_disposition_stage_mismatch",
    "learning_disposition_value_invalid",
    # Protocol v2 slice 5: an omitted stage's implied no_change record.
    "learning_disposition_implied_payload_mismatch",
    "learning_disposition_implied_before_cutover",
    "learning_disposition_shape_mismatch",
):
    REFUSAL_GUIDANCE[_code] = {
        "means": "A persisted schema-v3/v4 learning disposition no longer "
               "reconciles with its receipt, evidence, or same-cycle "
               "artifact lineage.",
        "fix": "Treat this as a runtime integrity defect. Preserve the "
               "journal, inspect the named disposition and receipt records, "
               "and do not rewrite or silently skip the mismatch.",
    }

for _code in (
    "host_work_required", "host_work_schema_required", "host_work_schema_version_invalid",
    "host_work_work_id_invalid", "host_work_focus_invalid", "host_work_question_invalid",
    "host_work_status_invalid", "host_work_result_invalid", "host_work_next_step_invalid",
    "host_work_evidence_required", "host_work_evidence_invalid",
    "host_work_blockers_invalid", "host_work_blockers_required",
    "host_work_decision_invalid", "host_work_decision_invalid_status",
    "host_work_decision_rationale_required", "host_work_stage_plan",
    "host_work_stage_payload_mismatch", "host_work_receipt_mode",
    "host_work_blocked_cannot_complete",
):
    REFUSAL_GUIDANCE[_code] = {
        "means": "The focused work identity, continuation, evidence or recorded plan is inconsistent.",
        "fix": "Use next_work_template. Cite only current findings and finalized work "
               "with the same work_id; keep the host's result and blockers exact. "
               "The builder records only portfolio, host_work and decision.",
    }
REFUSAL_GUIDANCE["host_work_resume_invalid"] = {
    "means": "host_work.resumes_cycle_id names a cycle that is not a "
             "finalized cycle whose host_work had this same work_id (or it "
             "names this cycle).",
    "fix": "To continue earlier work, keep its work_id and set "
           "resumes_cycle_id to the finalized cycle that recorded it. For new "
           "work or a new name, use a new work_id and set resumes_cycle_id to "
           "null; never point it at the latest cycle just because it is latest.",
}

for _code in ("host_work_decision_requires_full_cycle", "host_work_full_review_required"):
    REFUSAL_GUIDANCE[_code] = {
        "means": "A focused job attempted a change that requires the full review path.",
        "fix": "Keep the focused decision wait, researching or blocked. Use the "
               "full-cycle template and genuinely performed review stages for "
               "recommendations, experiments or learning-artifact promotion.",
    }

REFUSAL_GUIDANCE["host_work_credential_forbidden"] = {
    "means": "The work record contains a credential.",
    "fix": "Never publish credentials. Remove the secret from the new source "
           "and preserve the existing privacy boundary.",
}

# runtime/buy_to_open_cutover.py (cycles after 2026-10-31T00:00:00Z).
REFUSAL_GUIDANCE["buy_to_open_forbidden"] = {
    "means": "This cycle created an instruction (any verified create of the "
             "cycle, or a leg of a combo) that buys an option, or a contract "
             "no source names as shares, while the book evidence shows no "
             "short of that exact contract: neither this run's portfolio "
             "read nor the latest earlier accepted read listing the conid "
             "has a position row with that conid and side short. The "
             "operator never buys an option to open; a BUY_TO_CLOSE or roll "
             "label alone does not prove a close. The detail is "
             "<opening|close_unverified|instrument_unknown>:<conid>:<IBKR "
             "instruction id>. The instruction already exists in IBKR, so "
             "the cycle was kept, not refused; its decision card says "
             f"transmit_flag \"{BUY_TO_OPEN_TRANSMIT_FLAG}\".",
    "fix": "In your next run delete that instruction (B7: delete order "
           "instruction once, then get order instructions, both rows in "
           "order_instruction_activity, its cycle in supersedes) and say so "
           "in the chat reply. Never stage an opening option buy. If it "
           "really closes a short (a roll's buy-to-close leg or a close the "
           "operator asked for), stage it again in a run whose portfolio "
           "read lists that short with its conid (positions row {symbol, "
           "asset_class, side \"short\", weight_pct, conid}); if it is "
           "shares, name it \"<SYM> shares\".",
}

# runtime/thesis_required_sale.py (gated revision thesis_required_sale,
# eligible after 2026-10-30T00:00:00Z; a warning until it is active).
REFUSAL_GUIDANCE[THESIS_SALE_CODE] = {
    "means": "decision.instruction is a new sale (SELL_TO_OPEN, or SELL of "
             "one option not called a close; never a ROLL, a close, a "
             f"delete or a follow-up row) whose decision.{THESIS_CITE_FIELD} "
             "does not name a current thesis version the Mac recorded for "
             "that name before this run (a thesis written in this run never "
             "counts). The detail is <reason>:<SYM>: no_thesis (no version "
             "of <SYM> recorded before this run), not_cited (decision."
             f"{THESIS_CITE_FIELD} missing), not_recorded (the cited id is no "
             "version of <SYM> recorded before this run), other_symbol (it "
             "is another name's version), superseded (a newer version "
             "exists), stale (stale at this run's as_of: results after it "
             "was written, a price outside its band, a dated signal reached "
             "or the horizon passed; NEXT_RUN theses.versions says why), "
             "symbol_unknown (decision.instruction names no symbol). While "
             "NEXT_RUN cutover_activation lists thesis_required_sale active "
             "the cycle is REFUSED, after the IBKR instruction you created "
             "for it already exists, and no accepted run owns that "
             "instruction. Before that it is a warning only: the cycle was "
             f"kept and its decision card says {THESIS_CARD_KEY} "
             f"\"{THESIS_CARD_PREFIX}: ...\".",
    "fix": "If the cycle was refused, do not retry this sale in a "
           "corrected candidate. Either way, in your next run delete that "
           "saved instruction (B7: delete order instruction "
           "once, then get order instructions, both rows in "
           "order_instruction_activity) and say so in the chat reply. Then "
           "get a current thesis: no_thesis, run an off-hours thesis run "
           "for <SYM> first (one thesis_update, FEEDBACK "
           "theses.write_shape); stale, refresh it with a thesis_update "
           "whose supersedes is the current version_id; not_cited, "
           "not_recorded, other_symbol or superseded, cite the version_id "
           "NEXT_RUN theses.versions lists for <SYM>. Stage the sale again "
           "only in a later pricing run that puts that current version_id "
           f"in decision.{THESIS_CITE_FIELD} and only if it still passes "
           "PREMIUM ENGINE: the payoff check and the challenger review stay "
           "yours to do.",
}

# runtime/manifest_best_effort_cutover.py (gated revision
# manifest_best_effort, eligible after 2026-10-30T00:00:00Z; until it is
# active today's manifest handling holds and is never warned this way).
REFUSAL_GUIDANCE[TOOL_MANIFEST_DROPPED] = {
    "means": "The Mac could not use this run's tool_manifest_report and "
             "dropped it instead of refusing the cycle. The detail is why: "
             "action_unknown:<n> (n action names, listed by name only, that "
             "the last accepted inventory does not have, for example a new "
             "connector's actions), not_an_object, connectors_not_list, "
             "invalid:<check> (the report failed that shape check) or "
             "carry_forward_source_invalid (the inventory to carry is itself "
             "invalid). The last accepted inventory was carried forward, "
             "marked stale (none when there is no valid one). The rest of "
             "the cycle, including any IBKR instruction and its decision, "
             "was kept.",
    # R8 (#416): never invite a manifest; host-task says never send it.
    "fix": "No repair is needed for this cycle and nothing to retry. Omit "
           "tool_manifest_report in later runs and never send it "
           "(prompts/host-task.md CANDIDATE): tool calls are best-effort "
           "and the Mac carries the inventory.",
}

# runtime/held_quantity_cutover.py (gated, eligible after 2026-10-31).
REFUSAL_GUIDANCE["held_quantity_text"] = {
    "means": "A text this run wrote held one of the operator's quantities "
             "(his share, contract or lot count of a name, or any count "
             "written as held, existing, ours or his) or one of his account "
             "values (NLV, cash, buying power, excess liquidity, margin, a "
             "holding's market value, cost basis or P&L). The Mac replaced "
             "the figure with [held quantity] or [account value] and kept "
             "the rest of the cycle; the detail is the JSON pointer of the "
             "text.",
    "fix": "Never write a held quantity or an account value: name the "
           "position by status words (held, covered, uncovered; a large or "
           "small share of the book) and keep counts and money figures of "
           "the account out of every text, including research questions "
           "copied forward. A company's own reported figures are fine. Do "
           "not put the figure back; the bracketed words are the Mac's "
           "redaction.",
}

# runtime/account_data_cutover.py (cycles after 2026-10-31T00:00:00Z).
REFUSAL_GUIDANCE["raw_account_shapes_withheld"] = {
    "means": "The refused candidate carried a raw IBKR position row "
             "(contract description with market value, P&L, average cost "
             "or position) or an account-summary field (net liquidation, "
             "buying power, excess liquidity and the like), anywhere, "
             "including instruction follow-up evidence. Its bytes were kept "
             "off the repository after recording their whole-file digest, so "
             "it cannot be patched; the write itself already published them, "
             "so tell the operator in the chat reply.",
    "fix": "Resend the whole candidate without raw account reads: account "
           "evidence from buildAccountEvidence (value free) and, in "
           "follow-up evidence, the instruction's own order or trade rows "
           "instead of a positions read.",
}
REFUSAL_GUIDANCE["private_account_data_published"] = {
    "means": "The candidate carried private account data in a structured "
             "field outside the PRIVATE BOOK exceptions (host-task.md "
             "PRIVATE BOOK): an account identifier, an account value "
             "(net liquidation, cash, buying power, funds, margin, P&L, "
             "price, cost or market value of the operator's positions, "
             "orders or trades) or a position quantity. The detail is "
             "<account_id|account_value|position_quantity>:<JSON pointer> "
             "(truncated:<n> counts further pointers). The cycle was "
             "refused and its staged bytes erased; the write itself already "
             "published them, so tell the operator in the chat reply.",
    "fix": "Never send raw account reads. Build portfolio, account_orders "
           "and account_trades evidence with buildAccountEvidence (value "
           "free: symbol, asset_class, side, weight_pct, conid; cash_pct "
           "and position_count only) and put the helpers' output into the "
           "candidate unchanged; drop snapshot net_liquidation_value, cash, "
           "balances and account summaries, and every account id. Own-book "
           "numbers go in the chat reply only. The staged instruction, its "
           "order_instruction_activity, the saved-instructions listing and "
           "only the instruction terms are exempt: for position reads in "
           "follow-up evidence, paste host_tools/lifecycle_projection.js "
           "and publish buildPositionPresence's value-free result.",
}

for _code in (
    "focused_learning_metadata_not_processed",
    "focused_worker_metadata_not_processed",
):
    REFUSAL_GUIDANCE[_code] = {
        "means": "Focused work carried optional bookkeeping that does not prove "
                 "an executed learning stage or normalized worker adoption.",
        "fix": "No repair is needed for this warning. The metadata remains in "
               "the canonical input, but no learning/worker disposition records "
               "are fabricated. Omit unused bookkeeping on the next focused run; "
               "actual learning-artifact promotion still requires full review.",
    }

# runtime/cycle_receipt.validate_receipt refusing a cycle admission had
# accepted (a real refusal, 2026-10-29): the reason is
# "invalid_cycle_receipt:<receipt code>:<detail>" and the receipt code is
# kept as the detail (parse_reason).
REFUSAL_GUIDANCE["invalid_cycle_receipt"] = {
    "means": "Admission accepted this candidate, then the Mac's own cycle "
             "receipt failed its check, so no receipt, card or lifecycle row "
             "was journaled. This is a Mac defect, not a fault in your "
             "input. An IBKR instruction the run saved stands in IBKR "
             "meanwhile; the executor retries this unchanged input every "
             "pass and journals the receipt once the runtime is fixed.",
    "fix": "Do not resubmit or correct this candidate, and do not recreate "
           "or delete its IBKR instruction because of this refusal; say in "
           "the chat reply that the cycle waits on a Mac receipt fix.",
}
RECEIPT_CHANGE_CONDITION_FIX = (
    " In later runs give every decision.change_conditions row exactly id, "
    "condition, observation_rule (how the condition will be observed) and "
    "evidence; a row missing one is dropped with a warning.")

CANONICAL_EXAMPLE, _CANONICAL_SCHEMA_IMPORT_VIOLATIONS = inspect_example()


def _canonical_schema_feedback() -> tuple[dict[str, Any], dict[str, Any]]:
    return canonical_schema_status()


def explain(code: str) -> dict[str, str]:
    """What one refusal code means and what to do about it."""
    # Codes are emitted as "name" or "name:detail"; guidance is keyed by name.
    name = code.split(":", 1)[0]
    detail = code.split(":", 1)[1] if ":" in code else ""
    guidance = REFUSAL_GUIDANCE.get(name)
    if guidance is None:
        return {"code": code, "means": "Unrecognised refusal code.",
                "fix": "This is a runtime defect: the code has no guidance "
                       "entry. Report it rather than guessing."}
    entry = {"code": name, "means": guidance["means"], "fix": guidance["fix"]}
    if detail:
        entry["detail"] = detail
    if name.startswith("tool_manifest_") and name != TOOL_MANIFEST_DROPPED:
        entry["fix"] = TOOL_MANIFEST_FIX
    if name == "invalid_cycle_receipt" and detail.startswith(
            "invalid_decision_change_condition"):
        entry["fix"] += RECEIPT_CHANGE_CONDITION_FIX
    if (
        name == "semantic_candidate_invalid"
        and detail.startswith("semantic_capture_origin|")
    ):
        entry["fix"] = (
            "At the named pointer use capture_origin=host_summary for web "
            "search prose, host_transcribed_response for transcribed file "
            "analysis, or direct_connector_response only for exact raw "
            "connector output. connector_response belongs to result_origin, "
            "not capture_origin. Preserve the actual evidence; never "
            "upgrade a summary into a direct capture."
        )
    if (
        name == "semantic_candidate_invalid"
        and detail.startswith("account_attestation_invalid:")
    ):
        attestation_guidance = REFUSAL_GUIDANCE["account_attestation_invalid"]
        entry["fix"] = attestation_guidance["fix"]
    attestation_detail = (
        detail.split("|", 1)[0].removeprefix("account_attestation_invalid:")
        if name == "semantic_candidate_invalid"
        and detail.startswith("account_attestation_invalid:")
        else detail if name == "account_attestation_invalid" else ""
    )
    if attestation_detail.endswith(":snapshot_conflict"):
        # dailyriskdigest5 (2026-10-28): unchanged_from_prior
        # portfolio_positions beside the helper's portfolio row.
        entry["means"] = (
            "After the Mac's own carry-forward, a snapshot value differs "
            "from the attested row of the same producer: either a snapshot "
            "field the candidate sent, or prior-cycle positions the Mac "
            "carried because unchanged_from_prior lists portfolio_positions."
        )
        entry["fix"] = (
            "assembleStrictCore deletes the snapshot fields the helpers "
            "derive (positions, cash_pct, position_count, open_orders, "
            "trades); do not add any back. For portfolio, remove "
            "portfolio_positions from unchanged_from_prior (in a patch: "
            "replace /unchanged_from_prior): beside a buildAccountEvidence "
            "row the Mac still copies the prior cycle's positions into "
            "/snapshot/positions, and they differ from the helper's list. "
            "Keep the helper rows exactly as built; never drop, empty or "
            "hand-edit their positions to make them match."
        )
    if (
        name == "semantic_candidate_invalid"
        and detail.startswith("portfolio_carry_forward_invalid:")
    ):
        portfolio_guidance = REFUSAL_GUIDANCE["portfolio_carry_forward_invalid"]
        entry["means"] = portfolio_guidance["means"]
        entry["fix"] = portfolio_guidance["fix"]
    if name == "evidence_projection_missing" and detail.startswith(
        "portfolio:"
    ):
        # qxvyroll1 -> dailyriskdigest5 (2026-10-28): the old "prefer
        # carry-forward" text here led the next run to declare the carry
        # beside the helper row, which refuses as snapshot_conflict.
        entry["fix"] = (
            "Send the portfolio row buildAccountEvidence builds (value-free "
            "host_attestation) unchanged: the Mac derives /snapshot/"
            "positions, cash_pct and position_count from it, and it needs "
            "no /snapshot/cash or /snapshot/net_liquidation_value. Do not "
            "also list portfolio_positions in unchanged_from_prior (the "
            "carried positions conflict with the helper's list). Never send "
            "a raw portfolio result or net_liquidation_value/cash (from "
            "cycles after 2026-10-31T00:00:00Z they refuse the cycle). "
            + REBUILD_ACCOUNT_EVIDENCE_TEXT
        )
    if name == "evidence_projection_missing" and detail.startswith(
        "saved_instructions:"
    ):
        entry["fix"] = (
            "Pass this run's raw saved listing (post-create when applicable) "
            "as buildAccountEvidence savedInstructionsResult. Copy that "
            "listing exactly into order_instructions, never a placeholder []; "
            "omit redundant snapshot copies. Never hand-write the evidence "
            "row or add a projection. " + REBUILD_ACCOUNT_EVIDENCE_TEXT
        )
    if name == "worker_research_test_required" and detail == "primary":
        entry["fix"] = (
            "FEEDBACK.json.worker_lead_test.primary_record_ids lists the "
            "acceptable primary worker records. Mark one of those primary "
            "IDs used_as_lead or rejected with non-empty current-cycle "
            "stage: or finding: evidence."
        )
    if (
        name == "worker_research_test_required"
        and detail == "consecutive_skip"
    ):
        entry["fix"] = (
            "The previous finalized accepted projection-bearing cycle "
            "skipped testing. This cycle must mark at least one projected "
            "worker record used_as_lead or rejected with non-empty "
            "current-cycle stage: or finding: evidence."
        )
    if (
        name == "semantic_candidate_invalid"
        and detail.startswith("semantic_market_session_evidence_time_mismatch|")
    ):
        entry["fix"] = (
            "The named market-session connector call was captured outside the "
            "same bounded observation window as the cycle's market_sessions "
            "envelope. Fetch the EU/US session clocks in the current cycle and "
            "set each call's timezone-qualified observed_at to the actual "
            "capture time. Keep market_sessions.observed_at consistent with "
            "those current calls; never copy a stale regional clock or invent "
            "a timestamp. The 15-minute boundary is inclusive."
        )
    if (
        name == "semantic_candidate_invalid"
        and detail.startswith("semantic_tool_call_id_conflict|")
    ):
        entry["fix"] = (
            "The named tool_call_id describes different call contents at "
            "the named pointer and the prior pointer. Reconcile both with "
            "the actual captured response: one real call keeps one ID and "
            "one exact result, while distinct real calls need distinct IDs. "
            "Preserve all genuine observations. Never copy a result, change "
            "an ID, or drop evidence merely to silence this refusal. "
            "Full canonical validation remains pending."
        )
    if (
        name == "semantic_candidate_invalid"
        and (
            detail.startswith("semantic_evidence_target_missing|")
            or detail.startswith("semantic_evidence_producer_invalid|")
        )
    ):
        entry["fix"] = (
            "Build every top-level evidence_calls row with the STRICT-CORE "
            "HELPERS in host-task.md (buildAccountEvidence and the session "
            "helper), which emit the nested {call, producer, projection} "
            "rows; never hand-write flat call rows. "
            "Top-level evidence_calls can project only portfolio, "
            "saved_instructions, account_orders, account_trades, or "
            "market_sessions. Research and option-price observations "
            "belong in research[].tool_calls with their actual result and "
            "provenance, not in a renamed portfolio evidence wrapper. "
            "Reconcile any reused tool_call_id before changing the wrapper; "
            "never discard genuine observations or invent a projection. "
            "Full canonical validation remains pending."
        )
    if (
        name == "semantic_candidate_invalid"
        and detail.startswith("semantic_selected_specialist_required|")
    ):
        entry["means"] = (
            "The research_agenda selects no candidate; while the template "
            "asks for the agenda, exactly one candidate must be selected."
        )
        entry["fix"] = (
            "Select exactly one agenda candidate and add a stage_outputs "
            "entry under its candidate_id (status, evidence_status, "
            "observations, blockers, next_actions, confidence, tools_used), "
            "outside the core chain. In a duty run such as the roll run, add "
            "a candidate for the duty itself (candidate_id "
            "agenda-roll-census-<YYYYMMDD>, instrument BOOK, strategy_family "
            "volatility_options, opportunity_id and "
            "target_missing_information_id null, selected true) and keep "
            "the other candidates unselected. "
            "In " + VERIFIED_INSTRUCTION_RUN_TEXT + " no selection is only "
            "a warning (instruction_run_leniency) and the cycle runs without "
            "a specialist stage."
        )
    if (
        name == "semantic_candidate_invalid"
        and detail.startswith("semantic_evidence_target_missing|")
    ):
        parts = detail.split("|", 2)
        pointer = parts[1] if len(parts) > 1 else ""
        producer = parts[2] if len(parts) > 2 else ""
        if producer == "market_sessions":
            entry["means"] = (
                "The calendar call has no resolvable current-cycle market "
                "target; market_sessions is an allowed evidence producer."
            )
            entry["fix"] = (
                f"At {pointer}, bind the actual calendar call to its confirmed "
                "market_region, or link its exact tool_call_id through exactly "
                "one current market row's evidence_tool_call_ids list. "
                "Ambiguous or missing links remain unresolved. Preserve the "
                "actual structured JSON connector result, not a JSON string, "
                "so the projection can bind the market's is_open value. "
                "Never invent a region, observation, result or timestamp. "
                "Full canonical validation remains pending."
            )
        elif producer in EVIDENCE_PRODUCERS:
            entry["means"] = (
                f"The {producer} call has no available projection target; "
                "its producer is supported."
            )
            entry["fix"] = (
                f"At {pointer}, restore the {producer} target structure from "
                "the current next_candidate_template or semantic example. "
                + (
                    "Send the value-free row buildAccountEvidence builds, "
                    "unchanged, so the builder can derive its snapshot "
                    "fields; never a raw account result. "
                    if producer in ("portfolio", "account_orders",
                                    "account_trades")
                    else "Keep the complete actual connector result and "
                    "provenance so the builder can derive its supported "
                    "snapshot bindings. "
                )
                + "Never discard genuine observations or invent a target "
                "value. Full canonical validation remains pending."
            )
    if (
        name == "semantic_candidate_invalid"
        and detail.startswith("semantic_tool_manifest_action_unknown|")
    ):
        # rollpremium1 (2026-10-28): a new connector's actions, listed by
        # name, refused a run that had already created an IBKR instruction.
        entry["fix"] = (
            TOOL_MANIFEST_FIX + " In a semantic patch use ONE remove "
            "operation on /tool_manifest_report, not one per listed action."
        )
    if (
        name == "semantic_candidate_invalid"
        and detail.startswith("semantic_tool_call_missing|")
    ):
        entry["fix"] = (
            "Name the tool actually called at the named pointer. Do not "
            "guess a tool name or copy a different call's result. If the "
            "producer cannot project this call, fix its placement and any "
            "conflicting tool_call_id before retrying. Full canonical "
            "validation remains pending."
        )
        missing_pointer = detail.split("|", 2)[1] if "|" in detail else ""
        if re.match(r"/evidence_calls/\d+/call/", missing_pointer):
            # dailyriskdigest6 (2026-10-28): producer and the call fields
            # flattened into one hand-built row after the helper threw.
            entry["fix"] = (
                "The Mac found no call result at this pointer: the row was "
                "hand-built, with its call fields beside producer instead "
                "of inside call. Do not re-wrap it by hand (a hand-wrapped "
                "account read is a raw connector_response and still "
                "refuses; session rows come from buildMarketSessions). "
                + REBUILD_ACCOUNT_EVIDENCE_TEXT
            )
    if (
        name == "semantic_candidate_invalid"
        and detail.startswith("semantic_web_source_object|")
    ):
        entry["fix"] = (
            "At the named web_sources index, author an object with url from "
            "the actual source, a nonempty title or explicit 'unknown', "
            "retrieved_at from the real observation, and published_at from "
            "the source or null when unknown. Match source_refs URL values "
            "to the exact web_sources URLs. If the source cannot be verified, "
            "mark the claim unsupported rather than supplying fake metadata. "
            "Do not invent a URL, publication date, or evidence. Follow "
            "schemas/host_semantic_v1.example.json, then recheck the complete "
            "candidate and any pending_builder targets."
        )
    if (
        name == "semantic_candidate_invalid"
        and detail.startswith("semantic_stage_output_missing|")
    ):
        entry["fix"] = (
            "At the named stage_outputs key, author the selected specialist's "
            "status, tools_used, observations, confidence, evidence_status, "
            "blockers, and next_actions from this cycle. Do not invent "
            "research or copy an unrelated specialist's output. If the "
            "investigation did not run, record its honest blocked state or "
            "select a genuinely completed alternative and reconcile the "
            "research agenda and specialist_stage_id references. Follow "
            "schemas/host_semantic_v1.example.json, then revalidate the "
            "complete candidate and every pending_builder target."
        )
        stage_pointer = detail.split("|", 2)[1] if "|" in detail else ""
        stage_id = stage_pointer.rsplit("/", 1)[-1].replace(
            "~1", "/"
        ).replace("~0", "~")
        if stage_id:
            required_fields = ", ".join(sorted(STAGE_OUTPUT_REQUIRED_FIELDS))
            entry["fix"] = (
                f"Add {stage_pointer} for this cycle's selected specialist "
                f"'{stage_id}': an object with {required_fields}, all "
                "authored from this cycle's own work. Do not invent "
                "research or copy an unrelated specialist's output. If the "
                "investigation did not run, record its honest blocked "
                "state there instead of leaving the key absent, or select "
                "a genuinely completed alternative and reconcile the "
                "research agenda and specialist_stage_id references. "
                "Keeping the same specialist_stage_id across same-slot "
                "retries (rather than renaming it each attempt) avoids "
                "this refusal, since the prior stage_outputs entry then "
                "still matches. Follow schemas/host_semantic_v1.example."
                "json, then revalidate the complete candidate and every "
                "pending_builder target."
            )
    if (
        name == "semantic_candidate_invalid"
        and detail.startswith("semantic_stage_status_")
    ):
        entry["fix"] = (
            "Protocol v2 compact stage status (cycles after "
            f"{COMPACT_STAGE_STATUS_EFFECTIVE_AT}): stage_status is a list "
            "with exactly one row per required stage (every core stage plus "
            "each specialist your research binds to or your agenda "
            "selects): stage_id, status completed | blocked | skipped, "
            "summary (one line, at most 300 characters), evidence (1-8 "
            "stage:<id>/finding:<id> refs from this cycle), blockers (list) "
            "and confidence (0-1 or null). The Mac never marks a stage "
            "completed for you: a missing core row or an unknown status "
            "refuses; write blocked or skipped with the reason instead. "
            "Malformed summaries, refs, blockers or confidence are dropped "
            "and reported. Or send full stage_outputs as before."
        )
    if (
        name == "semantic_candidate_invalid"
        and detail.startswith("semantic_selected_specialist_mismatch|")
    ):
        entry["fix"] = (
            "Every research[].specialist_stage_id must equal the selected "
            "research_agenda candidate's candidate_id, which must also be "
            "the stage_outputs key holding that specialist's output. If you "
            "renamed the selected candidate_id, rename its stage_outputs "
            "key and every research[].specialist_stage_id that references "
            "it to match, rather than leaving a stale id behind. The "
            "runtime repairs this only when exactly one candidate is "
            "selected, that id already has a stage_outputs entry, and every "
            "stale specialist_stage_id is genuinely dangling (not another "
            "real stage); any other mismatch must be fixed by hand."
        )
        parts = detail.split("|", 2)
        inner = parts[2] if len(parts) > 2 else ""
        match = re.match(
            r"candidate_id=(?P<candidate_id>.*);"
            r"specialist_stage_ids=(?P<stage_ids>.*)$",
            inner,
        )
        if match:
            candidate_id = match.group("candidate_id")
            stage_ids = [
                stage_id for stage_id in match.group("stage_ids").split("|")
                if stage_id
            ]
            stage_ids_text = (
                ", ".join(stage_ids) if stage_ids else "none currently"
            )
            entry["fix"] = (
                f"The selected candidate '{candidate_id}' has no "
                "research[].specialist_stage_id equal to it; the "
                f"research rows on file instead carry: {stage_ids_text}. "
                f"Give '{candidate_id}' a research row whose "
                "specialist_stage_id equals it, with a matching "
                f"stage_outputs['{candidate_id}'] entry. Either rename "
                "one of the existing research rows and its stage output "
                f"to '{candidate_id}' if that investigation is genuinely "
                f"about this candidate, or unselect '{candidate_id}' in "
                "research_agenda.candidates if it was never actually "
                "researched this cycle. Never invent a research row merely "
                "to satisfy this check."
            )
    if (
        name == "semantic_patch_invalid"
        and detail.startswith("array_guard_not_unique:")
    ):
        entry["fix"] = (
            "The named identity_path value matches more than one sibling in "
            "the array, so an array_guard naming only that value is "
            "ambiguous about which sibling is meant. Add expected_item to "
            "that same guard: the complete current item at array_item_path, "
            "canonical-JSON-equal byte for byte to the exact sibling object "
            "in the refused source. That pins the one item unambiguously; "
            "without it the patch is refused every time this identity is "
            "not unique."
        )
    if name == "semantic_patch_invalid" and detail == "base_schema":
        entry["means"] = (
            "The refused source does not have the semantic schema header "
            "required for compact patch materialization."
        )
        entry["fix"] = (
            "A compact patch cannot supply or change semantic_input_schema_version. "
            "Copy retry_contract.refused_source.path to a unique new filename "
            "and submit a complete semantic source with schema version 1, "
            "not canonical host_input_schema_version 4. Copy the verified "
            "corrects_candidate_id exactly, preserve the real evidence and "
            "reasoning, and run all validation. Never edit the archive or "
            "backdate a later-slot correction."
        )
    if (
        name in {
            "tool_provenance_invalid",
            "market_scout_tool_provenance_invalid",
            "evidence_call_invalid",
        }
        and detail.endswith("web_sources_url_refs_mismatch")
    ):
        entry["fix"] = (
            "Malformed source_refs entries such as ref_id/source_type "
            "citation markers, missing kind/value, or other non-url shapes "
            "must be removed or replaced with "
            "{\"kind\":\"url\",\"value\":\"<url>\"}. The runtime derives url "
            "source_refs from web_sources automatically. A remaining "
            "url/link source_ref must have a matching web_sources row with "
            "URL, title, nullable published_at, and timezone-qualified "
            "retrieved_at."
        )
    if (
        name in {
            "tool_provenance_invalid",
            "market_scout_tool_provenance_invalid",
            "evidence_call_invalid",
        }
        and detail.endswith("host_summary_result_not_nonempty_string")
    ):
        entry["fix"] = REFUSAL_GUIDANCE[
            "host_summary_result_not_nonempty_string"
        ]["fix"]
    if (
        name in {
            "tool_provenance_invalid",
            "market_scout_tool_provenance_invalid",
            "evidence_call_invalid",
        }
        and re.search(r"published_at$", detail) is not None
    ):
        entry["fix"] = (
            "The runtime already reformats a bare YYYY-MM-DD published_at "
            "into a timezone-qualified timestamp, so this still fires only "
            "when the value is missing or genuinely unparseable: supply the "
            "real publication date and time, or null when it is unknown."
        )
    if (
        name == "research_allocation_candidate_invalid"
        and detail.endswith("portfolio_risk_ref_unresolved")
    ):
        entry["fix"] = (
            "The runtime already resolves position:<symbol> against a "
            "position's symbol, contract_id_ex, contract_id, conid, or "
            "contractId field, and also fills a stock position's symbol "
            "from contract_description when the position is asset_class "
            "STK and none of those id fields is set, so this still fires "
            "only when portfolio_risk_ref names something the account "
            "doesn't actually hold: reference an id that is genuinely in "
            "snapshot.positions, or use portfolio:account, portfolio:cash, "
            "portfolio:positions, portfolio:open_orders, or "
            "portfolio:instructions instead."
        )
    if (
        name in {
            "opportunity_evidence_invalid",
            "opportunity_revisit_evidence_invalid",
        }
        and ":dangling_ref:" in detail
    ):
        match = re.match(
            r"^\d+:dangling_ref:(?P<ref>.+):available=(?P<available>.*)$",
            detail,
        )
        if match:
            ref = match.group("ref")
            available_ids = sorted(
                item for item in match.group("available").split(";") if item
            )
            available_text = (
                ", ".join(available_ids)
                if available_ids
                else "none registered this cycle"
            )
            entry["fix"] = (
                f"The evidence ref '{ref}' does not match any current-"
                "cycle stage:<stage_id> or finding:<finding_id> anchor in "
                f"this candidate. Anchors actually available this cycle: "
                f"{available_text}. Cite one of those, or give the "
                "missing investigation a real cognitive_stages/findings "
                "entry this cycle before referencing it. Never invent a "
                "stage or finding id that was not genuinely produced this "
                "cycle."
            )
    if (
        name == "opportunity_revisit_invalid"
        and ":trigger_unknown:available=" in detail
    ):
        match = re.match(
            r"^\d+:trigger_unknown:available=(?P<available>.*)$", detail,
        )
        if match:
            available_ids = sorted(
                item for item in match.group("available").split(";") if item
            )
            available_text = (
                ", ".join(available_ids)
                if available_ids
                else "none currently active on this opportunity's ledger row"
            )
            entry["fix"] = (
                "trigger_id must reuse an id already recorded as an active "
                "review_triggers row on this opportunity's ledger entry. "
                f"Active trigger ids available: {available_text}. Never "
                "invent a new trigger id -- add the missing review_trigger "
                "through a prior revisit first if none of these matches "
                "what actually happened this cycle."
            )
    if name == "opportunity_identity_changed" and "|" in detail:
        _, _, field_detail = detail.partition("|")
        mismatches = []
        for part in field_detail.split("|"):
            match = re.match(
                r"^(?P<field>[a-z_]+):expected=(?P<expected>.*):supplied="
                r"(?P<supplied>.*)$",
                part,
            )
            if match:
                mismatches.append(
                    f"{match.group('field')} (ledger has "
                    f"'{match.group('expected')}', candidate supplied "
                    f"'{match.group('supplied')}')"
                )
        if mismatches:
            entry["fix"] = (
                "This opportunity_id already exists with a different, "
                "non-blank identity than what this row supplied, so the "
                "runtime cannot tell whether this is the same opportunity "
                "with a correction or a genuinely different one: "
                + "; ".join(mismatches)
                + ". Reuse the ledger's exact identity if this is the same "
                "opportunity, or give a new opportunity_id if the identity "
                "genuinely changed. Never silently overwrite an existing "
                "opportunity's stable identity."
            )
    if (
        name == "opportunity_research_state_invalid"
        and ":changed:" in detail
        and "|expected=" in detail
    ):
        match = re.match(
            r"^\d+:(?P<section>[a-z_]+):changed:(?P<item_id>[^:]+):"
            r"(?P<field>[a-z_]+)\|expected=(?P<expected>.*)\|supplied="
            r"(?P<supplied>.*)$",
            detail,
        )
        if match:
            entry["fix"] = (
                f"The {match.group('section')} row '{match.group('item_id')}"
                f"'.{match.group('field')} is immutable once recorded: the "
                f"ledger has '{match.group('expected')}', but this row "
                f"supplied '{match.group('supplied')}'. Resend the row "
                "with the ledger's exact text (omit the field entirely to "
                "keep it unchanged), or resolve/retire this row via its "
                "status and open a new missing_information/uncertainty/"
                "review_trigger id instead of rewriting this one's text."
            )
    if name == "research_direction_committed_question_unaddressed" and ":" in detail:
        opportunity_id, _, question_id = detail.partition(":")
        if opportunity_id and question_id:
            entry["fix"] = (
                f"Opportunity '{opportunity_id}' has a committed next "
                f"question '{question_id}' (from FEEDBACK.json."
                "opportunity_ledger.next_question_metrics) that this "
                "cycle's research_agenda.candidates never selected or "
                "rejected. Add a candidate for exactly that opportunity_id "
                "and target_missing_information_id, selected or explicitly "
                "rejected with a reason."
            )
    return entry


def _split_validation_codes(body: str) -> list[str]:
    """Split validator codes without splitting commas inside details."""
    keys = sorted(REFUSAL_GUIDANCE, key=len, reverse=True)
    if not keys:
        return [body] if body else []
    pattern = re.compile(
        r",(?=(?:" + "|".join(re.escape(key) for key in keys)
        + r")(?=:|,|$))"
    )
    return [part for part in pattern.split(body) if part]


def parse_reason(reason: str) -> list[dict[str, str]]:
    """Split a refusal message into its individual explained codes."""
    # A refusal that is not a validation code is an exception string, e.g.
    # "JSONDecodeError: Expecting property name ... line 116 column 9". It
    # used to fall through to the unknown-code branch and tell the host its
    # own malformed file was a runtime defect to report, which is both wrong
    # and unactionable on the single most likely thing to go wrong.
    if reason.startswith("JSONDecodeError"):
        entry = explain("malformed_json")
        entry["detail"] = reason.split(": ", 1)[-1]
        return [entry]
    body = reason.split(": ", 1)[-1]
    if body.startswith("invalid_cycle_receipt:"):
        # invalid_cycle_receipt:<receipt code>[,<receipt code>...]
        return [explain(body)]
    if body.startswith("invalid_host_input:"):
        # invalid_host_input:<file>:<code>,<code>...
        parts = body.split(":", 2)
        body = parts[2] if len(parts) > 2 else ""
        return [explain(code) for code in _split_validation_codes(body)]
    return [explain(body.split(":", 1)[0] + (":" + body.split(":", 2)[2]
                                             if body.count(":") >= 2 else ""))]


def _full_refusal_code(entry: Mapping[str, Any]) -> str:
    code = str(entry.get("code", ""))
    detail = str(entry.get("detail", ""))
    return f"{code}:{detail}" if detail else code


def _refusal_fingerprint_for_row(row: Mapping[str, Any]) -> str | None:
    raw_codes = row.get("codes")
    if isinstance(raw_codes, Sequence) and not isinstance(
        raw_codes, (str, bytes)
    ):
        try:
            return refusal_fingerprint(raw_codes)
        except ValueError:
            pass
    entries = parse_reason(str(row.get("reason", "")))
    codes = [_full_refusal_code(entry) for entry in entries]
    if not codes:
        return None
    try:
        return refusal_fingerprint(codes)
    except ValueError:
        return None


# The host reads FEEDBACK.json through a connector that fails on large files.
# Refusal history used to publish every candidate id and input name per code
# and per class (~700 KB). Counts stay exact; only the newest identities and
# the classes/codes seen inside the recent window keep detail rows.
REFUSAL_IDENTITY_LIMIT = 3
REFUSAL_DETAIL_WINDOW_DAYS = 14
REFUSAL_RECURRENCE_STATE_FILENAME = ".refusal_recurrence_state.json"


def _refused_at_datetime(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _latest_identities(values: Sequence[Any], limit: int) -> list[str]:
    """Return the newest distinct values, oldest first, from a chronological
    sequence. A value that recurs counts at its most recent position."""
    newest_first: list[str] = []
    seen: set[str] = set()
    for value in reversed(values):
        text = str(value)
        if not text or text in seen:
            continue
        seen.add(text)
        newest_first.append(text)
        if len(newest_first) >= limit:
            break
    return newest_first[::-1]


def _detail_cutoff(latest_values: Sequence[Any]) -> datetime | None:
    """Anchor the detail window on the newest refusal, not the wall clock,
    so an idle refresh projects the same bytes and a quiet week still shows
    the refusals the host produced last."""
    parsed = [
        moment for moment in map(_refused_at_datetime, latest_values)
        if moment is not None
    ]
    if not parsed:
        return None
    return max(parsed) - timedelta(days=REFUSAL_DETAIL_WINDOW_DAYS)


def _is_stale(latest_refused_at: Any, cutoff: datetime | None) -> bool:
    if cutoff is None:
        return False
    moment = _refused_at_datetime(latest_refused_at)
    return moment is not None and moment < cutoff


REFUSAL_DETAIL_RULE = (
    "Counts are exact for every class/code. Detail rows cover only those "
    f"last seen within {REFUSAL_DETAIL_WINDOW_DAYS} days of the newest "
    "refusal: every recurring one plus the "
    f"{REFUSAL_IDENTITY_LIMIT} newest single refusals, each listing at most "
    f"its {REFUSAL_IDENTITY_LIMIT} newest identities."
)


def bounded_refusal_classes(summary: Mapping[str, Any]) -> dict[str, Any]:
    """Project a refusal class summary to its published, bounded form.

    Idempotent, and accepts the earlier unbounded shape (full candidate_ids
    and inputs lists) so preserved feedback can be migrated in place.
    counts_by_fingerprint keeps every class with its exact count. Detail rows
    keep exact distinct counts and at most REFUSAL_IDENTITY_LIMIT newest
    identities; they are shown for recurring classes inside the detail window
    and for the newest REFUSAL_IDENTITY_LIMIT single-occurrence ones.
    """
    raw_classes = summary.get("classes_by_fingerprint")
    classes = {
        str(fingerprint): group
        for fingerprint, group in (
            raw_classes.items() if isinstance(raw_classes, Mapping) else ()
        )
        if isinstance(group, Mapping)
    }
    raw_counts = summary.get("counts_by_fingerprint")
    counts = (
        dict(raw_counts) if isinstance(raw_counts, Mapping)
        else {
            fingerprint: group.get("occurrences", 0)
            for fingerprint, group in classes.items()
        }
    )
    cutoff = _detail_cutoff([
        group.get("latest_refused_at") for group in classes.values()
    ])
    recent = {
        fingerprint: group for fingerprint, group in classes.items()
        if not _is_stale(group.get("latest_refused_at"), cutoff)
    }
    newest_singles = set(sorted(
        (
            fingerprint for fingerprint, group in recent.items()
            if int(group.get("occurrences") or 0) <= 1
        ),
        key=lambda fingerprint: (
            _refused_at_datetime(recent[fingerprint].get("latest_refused_at"))
            or datetime.min.replace(tzinfo=timezone.utc),
            fingerprint,
        ),
    )[-REFUSAL_IDENTITY_LIMIT:])
    shown: dict[str, dict[str, Any]] = {}
    not_shown = int(summary.get("classes_not_shown") or 0)
    not_shown_occurrences = int(
        summary.get("occurrences_not_shown") or 0
    )
    for fingerprint, raw_group in classes.items():
        if fingerprint not in recent or (
            int(raw_group.get("occurrences") or 0) <= 1
            and fingerprint not in newest_singles
        ):
            not_shown += 1
            not_shown_occurrences += int(raw_group.get("occurrences") or 0)
            continue
        group = dict(raw_group)
        for field, count_field in (
            ("candidate_ids", "candidate_id_count"),
            ("inputs", "input_count"),
        ):
            values = group.get(field)
            values = list(values) if isinstance(values, list) else []
            if count_field not in group:
                group[count_field] = len({str(value) for value in values})
            group[field] = _latest_identities(values, REFUSAL_IDENTITY_LIMIT)
        shown[fingerprint] = {
            key: group.get(key)
            for key in (
                "codes", "occurrences", "candidate_id_count", "input_count",
                "candidate_ids", "inputs", "latest_candidate_id",
                "latest_input", "latest_refused_at",
            )
        }
    return {
        "refusal_fingerprint_schema_version": summary.get(
            "refusal_fingerprint_schema_version", 1
        ),
        "counts_by_fingerprint": counts,
        "classes_by_fingerprint": shown,
        "repeated_fingerprints": [
            {
                "fingerprint": fingerprint,
                "occurrences": group["occurrences"],
                "codes": group["codes"],
                "latest_input": group["latest_input"],
                "latest_candidate_id": group["latest_candidate_id"],
            }
            for fingerprint, group in shown.items()
            if (group.get("occurrences") or 0) > 1
        ],
        "classes_not_shown": not_shown,
        "occurrences_not_shown": not_shown_occurrences,
        "detail_rule": REFUSAL_DETAIL_RULE,
    }


def refusal_class_summary(
    refusals: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Group refusal events by immutable root-cause class fingerprint."""
    groups: dict[str, dict[str, Any]] = {}
    for refusal in refusals:
        fingerprint = _refusal_fingerprint_for_row(refusal)
        if fingerprint is None:
            continue
        raw_codes = refusal.get("codes")
        if isinstance(raw_codes, Sequence) and not isinstance(
            raw_codes, (str, bytes)
        ):
            codes = canonical_refusal_codes(raw_codes)
        else:
            entries = parse_reason(str(refusal.get("reason", "")))
            codes = canonical_refusal_codes(
                [_full_refusal_code(entry) for entry in entries]
            )
        group = groups.setdefault(
            fingerprint,
            {
                "codes": list(codes),
                "occurrences": 0,
                "candidate_ids": [],
                "inputs": [],
                "latest_candidate_id": None,
                "latest_input": None,
                "latest_refused_at": "",
            },
        )
        group["occurrences"] += 1
        candidate_id = str(refusal.get("candidate_id", "")).strip()
        input_name = str(refusal.get("input", "")).strip()
        refused_at = str(
            refusal.get("refused_at", refusal.get("at", ""))
        ).strip()
        if candidate_id:
            group["candidate_ids"].append(candidate_id)
        if input_name:
            group["inputs"].append(input_name)
        latest_key = (
            refused_at,
            candidate_id,
            input_name,
        )
        current_key = (
            str(group.get("latest_refused_at", "")),
            str(group.get("latest_candidate_id") or ""),
            str(group.get("latest_input") or ""),
        )
        if latest_key > current_key:
            group["latest_refused_at"] = refused_at
            group["latest_candidate_id"] = candidate_id or None
            group["latest_input"] = input_name or None

    ordered = dict(sorted(
        groups.items(),
        key=lambda item: (-item[1]["occurrences"], item[0]),
    ))
    return bounded_refusal_classes({
        "refusal_fingerprint_schema_version": 1,
        "counts_by_fingerprint": {
            fingerprint: group["occurrences"]
            for fingerprint, group in ordered.items()
        },
        "classes_by_fingerprint": ordered,
    })


REFUSAL_CORRECTION_JOIN_RULE = (
    "A correction is a cycle receipt whose corrects_candidate_id names the "
    "candidate_id of a journal refusal recorded no later than the receipt. "
    "Counts and corrected_by (newest correction cycle per fingerprint) cover "
    f"the whole journal; recent lists the {REFUSAL_IDENTITY_LIMIT} newest "
    "joins."
)


def refusal_correction_join(
    records: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Join refusal fingerprints to the later receipts that correct them.

    Both identities are immutable journal fields: host_input_refusal
    candidate_id (with its refusal_fingerprint) and cycle_receipt
    corrects_candidate_id. A projection only; nothing is persisted.
    """
    refused: dict[str, tuple[str, datetime | None]] = {}
    fingerprints: set[str] = set()
    for record in records:
        payload = record.get("payload")
        if (
            record.get("record_type") != "host_input_refusal"
            or not isinstance(payload, Mapping)
        ):
            continue
        fingerprint = (
            str(payload.get("refusal_fingerprint") or "").strip()
            or _refusal_fingerprint_for_row(payload)
        )
        if not fingerprint:
            continue
        fingerprints.add(fingerprint)
        candidate_id = str(payload.get("candidate_id") or "").strip()
        if candidate_id:
            refused[candidate_id] = (
                fingerprint,
                _refused_at_datetime(
                    payload.get("at") or record.get("created_at")),
            )
    joins: list[dict[str, Any]] = []
    for record in records:
        payload = record.get("payload")
        if (
            record.get("record_type") != "cycle_receipt"
            or not isinstance(payload, Mapping)
        ):
            continue
        candidate_id = payload.get("corrects_candidate_id")
        if not isinstance(candidate_id, str) or candidate_id not in refused:
            continue
        fingerprint, refused_at = refused[candidate_id]
        corrected_at = _refused_at_datetime(record.get("created_at"))
        if refused_at and corrected_at and corrected_at < refused_at:
            continue
        joins.append({
            "fingerprint": fingerprint,
            "corrects_candidate_id": candidate_id,
            "corrected_by": str(payload.get("cycle_id", "")).strip() or None,
            "corrected_at": str(record.get("created_at", "")),
        })
    joins.sort(key=lambda join: (
        _refused_at_datetime(join["corrected_at"])
        or datetime.min.replace(tzinfo=timezone.utc),
        join["corrected_by"] or "",
    ))
    latest = {join["fingerprint"]: join["corrected_by"] for join in joins}
    return {
        "refused_fingerprints": len(fingerprints),
        "corrected_fingerprints": len(latest),
        "corrected_refusals": len({
            join["corrects_candidate_id"] for join in joins
        }),
        "corrected_by": dict(sorted(latest.items())),
        "recent": joins[-REFUSAL_IDENTITY_LIMIT:],
        "recent_not_shown": max(0, len(joins) - REFUSAL_IDENTITY_LIMIT),
        "rule": REFUSAL_CORRECTION_JOIN_RULE,
    }


def with_refusal_corrections(
    patterns: Any,
    correction_join: Mapping[str, Any] | None,
) -> Any:
    """Attach the correction join to a refusal_patterns view and link each
    shown fingerprint class to its newest correction cycle (None: none)."""
    if correction_join is None or not isinstance(patterns, Mapping):
        return patterns
    corrected_by = correction_join.get("corrected_by")
    corrected_by = corrected_by if isinstance(corrected_by, Mapping) else {}
    result = dict(patterns)
    classes = patterns.get("classes_by_fingerprint")
    if isinstance(classes, Mapping):
        result["classes_by_fingerprint"] = {
            fingerprint: (
                {**group, "corrected_by": corrected_by.get(fingerprint)}
                if isinstance(group, Mapping) else group
            )
            for fingerprint, group in classes.items()
        }
    result["correction_join"] = dict(correction_join)
    return result


def _explained_refusal(row: Mapping[str, Any]) -> list[dict[str, str]]:
    targets = {
        str(target.get("code", "")): target
        for target in row.get("correction_targets", ())
        if isinstance(target, Mapping) and target.get("code")
    }
    explained = []
    for entry in parse_reason(str(row.get("reason", ""))):
        enriched = dict(entry)
        target = targets.get(_full_refusal_code(entry))
        if target is not None:
            for field in ("json_pointer", "required_state"):
                if target.get(field):
                    enriched[field] = str(target[field])
        explained.append(enriched)
    if row.get("erasure_reason") == "raw_account_shapes":
        # Refused bytes with a raw IBKR row were kept off the repository
        # (runtime/staged_intake.py); the reason itself is unchanged.
        explained.append(explain("raw_account_shapes_withheld"))
    return explained


def _refused_slot(
    latest: Mapping[str, Any],
    *,
    history: Sequence[Mapping[str, Any]] = (),
) -> str | None:
    """Best-effort expected_slot for the refused candidate's own cycle.

    ``latest`` (the in-memory refusal row) does not always carry
    ``schedule_context`` inline; the durable REJECTIONS ledger (``history``)
    does. Prefer whatever ``latest`` already has (e.g. after
    ``refresh_validation_feedback`` merges the ledger event in), otherwise
    look the matching ledger event up by candidate_id, falling back to the
    input filename.
    """
    context = latest.get("schedule_context")
    if not isinstance(context, Mapping):
        candidate_id = str(latest.get("candidate_id", "")).strip()
        input_name = str(latest.get("input", "")).strip()
        event = next(
            (
                event for event in reversed(history)
                if isinstance(event, Mapping)
                and (
                    (
                        candidate_id
                        and event.get("candidate_id") == candidate_id
                    )
                    or (input_name and event.get("input") == input_name)
                )
            ),
            None,
        )
        context = event.get("schedule_context") if event else None
    if isinstance(context, Mapping):
        slot = context.get("expected_slot")
        if isinstance(slot, str) and slot.strip():
            return slot.strip()
    return None


def _slot_scope_instruction(refused_slot: str | None) -> str:
    if refused_slot is None:
        return (
            "retry_contract.refused_slot could not be determined for this "
            "refusal: treat the slot as unknown, do not assume this run "
            "shares it, and stage a fresh candidate for your own slot from "
            "next_candidate_template, applying these what_to_fix lessons, "
            "unless you can independently confirm this run's schedule slot "
            "matches the refused candidate. Fresh means a new submission "
            "identity, not repeated research: retain verified public work "
            "via NEXT_RUN.repair; refresh only failed or stale reads."
        )
    return (
        "Same-slot only: repair this candidate only if your run's schedule "
        f"slot equals retry_contract.refused_slot ({refused_slot}). In any "
        "later slot, do not repair it; stage a fresh candidate for your own "
        "slot from next_candidate_template, applying these what_to_fix "
        "lessons. Fresh means a new submission identity, not repeated "
        "research: retain verified public work via NEXT_RUN.repair and "
        "refresh only failed or stale reads. Never patch the old slot."
    )


def _failed_patch_retention(
    latest: Mapping[str, Any],
) -> tuple[bool, str | None]:
    """Whether the refused patch's own bytes are still available to read."""
    if latest.get("erased") is True:
        return False, None
    provenance = latest.get("patch_provenance")
    if isinstance(provenance, Mapping):
        archive = provenance.get("archive")
        if isinstance(archive, str) and archive.strip():
            return True, archive.strip()
    return False, None


def _retry_contract(
    refusals: Sequence[Mapping[str, Any]],
    *,
    staging_dir: Path,
    history: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any] | None:
    if not refusals:
        return None
    latest = refusals[-1]
    if str(latest.get("input", "")).endswith(".semantic-patch.json"):
        base_id = latest.get("base_candidate_id")
        parent = next(
            (
                event for event in reversed(history)
                if isinstance(event, Mapping)
                and event.get("candidate_id") == base_id
                and str(event.get("input", "")).endswith(".semantic.json")
            ),
            None,
        )
        if parent is None:
            return None
        prior = _retry_contract(
            [parent], staging_dir=staging_dir, history=history
        )
        if prior is None or "refused_source" not in prior:
            return None
        prior["failed_patch_input"] = str(latest["input"])
        prior["instruction"] = (
            (
                "The last compact patch was refused. Repair the reported patch "
                "error against the same SHA-verified source; never treat that "
                "patch as an accepted candidate. "
            )
            if "semantic_patch" in prior
            else (
                "The last compact patch was refused. Its base requires a "
                "complete semantic source, not another patch. "
            )
        ) + prior["instruction"]
        # The patch schema never carries its own schedule_context, so the
        # base candidate's slot, already inherited as prior["refused_slot"]
        # from the recursive call above, is the only signal available and
        # the slot-scope sentence it produced already reflects it.
        retained, retained_path = _failed_patch_retention(latest)
        prior["failed_patch_retained"] = retained
        if retained_path is not None:
            prior["failed_patch_path"] = retained_path
        prior["instruction"] += " " + (
            (
                f"The refused patch bytes are retained at {retained_path}; "
                "reuse them as reference only, never resubmit them "
                "unmodified."
            )
            if retained
            else (
                "The refused patch bytes are not retained and are not "
                "needed. "
                + (
                    "Within the same slot, author a new patch against "
                    "refused_source from this run's own evidence (a new "
                    "submission, not fabrication), or stage a fresh candidate."
                    if "semantic_patch" in prior
                    else (
                        "Within the same slot, stage a new complete semantic "
                        "source from this run's own evidence; in a later slot, "
                        "stage a fresh candidate for that slot."
                    )
                )
            )
        )
        return prior
    targets: list[dict[str, str]] = []
    seen: set[tuple[str, str, str, str]] = set()
    for refusal in refusals:
        for target in refusal.get("correction_targets", ()):
            if not isinstance(target, Mapping):
                continue
            pointer = str(target.get("json_pointer", ""))
            required_state = str(target.get("required_state", ""))
            code = str(target.get("code", ""))
            detail = str(target.get("detail", ""))
            if not pointer or not required_state:
                continue
            identity = (pointer, required_state, code, detail)
            if identity in seen:
                continue
            seen.add(identity)
            row = {
                "code": code,
                "json_pointer": pointer,
                "required_state": required_state,
            }
            if detail:
                row["detail"] = detail
            if target.get("verification_status") == "pending_builder":
                row["verification_status"] = "pending_builder"
            targets.append(row)
    latest = refusals[-1]
    refused_slot = _refused_slot(latest, history=history)
    semantic_refusal = str(
        latest.get("input", "")
    ).endswith(".semantic.json")
    if not targets and not semantic_refusal:
        return None
    patch_base = _retry_patch_base(staging_dir)
    if patch_base is None:
        return None
    if targets:
        instruction = (
            "Read patch_base.path and patch that exact semantic source. "
            "If patch_base.structural_template_only is true, use it only as "
            "a structural template: replace every exemplar value with "
            "current real research and never treat it as an accepted prior "
            "cycle. Produce a complete, self-contained semantic document. "
            "Every tool call must remain a full object with all required "
            "fields; bare ID strings are not acceptable references, and no "
            "section may be compacted away. "
            "Compare preservation_manifest before committing and retain every "
            "required top-level key, core stage output, learning disposition, "
            "and selected specialist stage output. Follow evidence_call_shape; "
            "flat means call fields belong directly on each evidence_calls row "
            "and no nested call wrapper is allowed. "
            "Satisfy every target in this list before committing. Preserve "
            "already-correct evidence and reasoning instead of rebuilding "
            "the document from memory. Re-read FEEDBACK and iterate again "
            "inside this slot until refused is empty or productive time ends."
        )
    else:
        instruction = (
            "The refused semantic file could not be parsed, so pointer targets "
            "are unavailable. Read patch_base.path, rebuild a complete "
            "pretty-printed document from that accepted source or structural "
            "template, replace its evidence with current real observations, "
            "and retry inside this slot."
        )
    contract: dict[str, Any] = {
        "refused_input": str(latest.get("input", "")),
        "corrects_candidate_id": str(
            latest.get("candidate_id", "")
        ) or None,
        "patch_base": patch_base,
        "preservation_manifest": _retry_preservation_manifest(
            staging_dir,
            patch_base,
        ),
        "must_change_paths": [target["json_pointer"] for target in targets],
        "targets": targets,
        "instruction": instruction,
    }
    refused_source = _retry_refused_source(staging_dir, latest, targets)
    mixed_keys = _refused_canonical_keys(staging_dir, latest)
    if mixed_keys:
        contract["refused_shape"] = {
            "canonical_only_keys": mixed_keys,
            "repair_base": False,
        }
        contract["instruction"] = (
            "The refused file mixed canonical-only fields ("
            + ", ".join(mixed_keys)
            + ") into a semantic candidate, so it is not repair material. "
            "Do not copy it or your previous candidate. Build a new file "
            "from host_input/FEEDBACK.json next_candidate_template plus "
            "schemas/host_semantic_v1.example.json, compare structure with "
            "patch_base.path, include every preservation_manifest "
            "required_top_level_keys entry, use only current observations, "
            "and omit the canonical-only fields. " + contract["instruction"]
        )
    if refused_source is not None:
        contract["refused_source"] = refused_source
        contract["instruction"] = (
            "The feedback publisher verified refused_source.sha256 against "
            "the immutable archive; no host-side SHA-256 tool is required, so "
            "copy refused_source.path to a unique new host_staging/ filename. "
            "Repair the copy only; never edit the archive. Satisfy every "
            "target. Produce a complete, self-contained semantic document. "
            "Every tool call must remain a full object; bare ID strings are "
            "not acceptable references, and no section may be compacted away. "
            "Compare preservation_manifest before committing and follow "
            "evidence_call_shape; flat means no nested call wrapper. Compare "
            "trusted patch_base.path for structural comparison only, without "
            "rebuilding current research from the older source. If "
            "patch_base.structural_template_only is true, replace every "
            "exemplar value with current real research. "
            "Copy corrects_candidate_id exactly, strict-parse the complete "
            "new document, and commit that new candidate. Re-read FEEDBACK "
            "inside this slot; refused_source.path is repair_only and "
            "unaccepted, not a promotion candidate."
        )
        if any(
            target["code"] == "duplicate_json_key"
            for target in targets
        ):
            contract["instruction"] += (
                " Remove or merge the named duplicate key so it appears "
                "once; never append another occurrence."
            )
        elif refused_source["semantic_patch_supported"] is False:
            contract["instruction"] = (
                "A compact patch cannot supply or change "
                "semantic_input_schema_version. Submit a NEW complete semantic "
                f"source with schema version {SEMANTIC_INPUT_SCHEMA_VERSION}, "
                "not canonical host_input_schema_version 4. Preserve the "
                "verified correction lineage and all actual evidence and "
                "reasoning; the full validator still applies. "
                + contract["instruction"]
            )
        else:
            contract["semantic_patch"] = {
                "schema_version": 2,
                "example_path": "schemas/host_semantic_patch_v2.example.json",
                "base_candidate_id": refused_source["candidate_id"],
                "staging_suffix": ".semantic-patch.json",
                "materialized_suffix": ".semantic.json",
                "operations": ["add", "replace", "remove"],  # backward-compatible shorthand
                "allowed_operation_kinds": ["add", "replace", "remove"],
                "operations_shape": (
                    "This contract field's operations list is a legacy shorthand "
                    "for allowed operation kinds. In the patch document, top-level "
                    "operations must be an array of objects matching example_path; "
                    "each object's op must be in allowed_operation_kinds."
                ),
                "full_validator_required": True,
                **(
                    {
                        "lexical_edits_if_malformed": {
                            "max_edits": 16,
                            "op": "insert or delete one of } ] { [ , :",
                            "offset": "optional zero-based byte offset in the original refused source; otherwise context must match exactly once",
                            "expected": "existing punctuation for delete",
                            "value": "new punctuation for insert",
                            "before": "8-64 exact preceding UTF-8 chars",
                            "after": "8-64 exact chars after deleted byte or insertion point",
                        },
                    }
                    if (
                        "malformed_json" in latest.get("codes", ())
                        or str(latest.get("reason", "")).startswith(
                            "JSONDecodeError"
                        )
                    )
                    else {}
                ),
            }
            contract["instruction"] = (
                "Preferred: stage only a small v2 semantic patch "
                "(semantic_patch.staging_suffix) bound to "
                "refused_source.candidate_id and shaped like "
                "semantic_patch.example_path, with one add, replace, or "
                "remove operation per target, instead of rewriting the whole "
                "file. The "
                "validator materializes the full semantic document and runs "
                "every existing gate; patch bytes are never accepted as a "
                "full source. Omit lexical_edits unless the source is "
                "malformed JSON; for malformed JSON, bounded hash-bound "
                "punctuation insertions/deletions against the original archive "
                "must restore strict parsing before any semantic edits. "
                "Fallback only if a patch cannot express the fix: "
                + contract["instruction"]
            )
    if any(
        target.get("verification_status") == "pending_builder"
        for target in targets
    ):
        contract["instruction"] += (
            " Canonical targets marked pending_builder could not be checked "
            "while the semantic builder failed. Repair the builder defect "
            "first, then recheck those targets without assuming they passed "
            "or failed."
        )
    contract["refused_slot"] = refused_slot
    contract["instruction"] += " " + _slot_scope_instruction(refused_slot)
    return contract


def _verified_refused_archive(
    path: Path,
    *,
    expected_digest: str,
    candidate_id: str,
) -> tuple[bytes, str]:
    content = path.read_bytes()
    digest = hashlib.sha256(content).hexdigest()
    if (
        not path.name.endswith(f"-{digest}.json")
        or (expected_digest and expected_digest != digest)
        or (candidate_id and not candidate_id.endswith(f"@sha256:{digest}"))
    ):
        raise ValueError(f"refused_source_archive_digest_mismatch:{path.name}")
    return content, digest


def _refused_canonical_keys(
    staging_dir: Path,
    latest: Mapping[str, Any],
) -> list[str]:
    from .semantic_candidate import canonical_only_keys

    archive = str(latest.get("archive", "")).strip()
    path = staging_dir / "rejected" / archive
    if not archive or not path.is_file():
        return []
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, ValueError):
        return []
    return canonical_only_keys(value)


def _retry_refused_source(
    staging_dir: Path,
    latest: Mapping[str, Any],
    targets: Sequence[Mapping[str, Any]],
) -> dict[str, Any] | None:
    """Expose a verified current-cycle source only as repair material."""
    input_name = str(latest.get("input", "")).strip()
    if not input_name.endswith(".semantic.json") or latest.get("erased") is True:
        return None
    duplicate_key = any(
        str(target.get("code", "")) == "duplicate_json_key"
        for target in targets
    )
    malformed = (
        "malformed_json" in latest.get("codes", ())
        or str(latest.get("reason", "")).startswith("JSONDecodeError")
    )
    archive = str(latest.get("archive", "")).strip()
    if not archive:
        return None
    archive_path = staging_dir / "rejected" / archive
    if not archive_path.is_file():
        return None
    candidate_id = str(latest.get("candidate_id", "")).strip()
    expected_digest = str(latest.get("sha256", "")).strip()
    content, digest = _verified_refused_archive(
        archive_path,
        expected_digest=expected_digest,
        candidate_id=candidate_id,
    )
    semantic_patch_supported = not any(
        target.get("code") == "semantic_schema_version"
        and target.get("json_pointer") == "/semantic_input_schema_version"
        for target in targets
    )
    if not duplicate_key and not malformed:
        from .host_input_validator import (
            DuplicateJsonKeyError,
            decode_json,
        )
        from .semantic_candidate import (
            canonical_only_keys,
            is_semantic_candidate,
        )

        try:
            value = decode_json(content.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, DuplicateJsonKeyError):
            return None
        if not is_semantic_candidate(value, filename=input_name):
            return None
        if canonical_only_keys(value):
            return None
        semantic_patch_supported = (
            value.get("semantic_input_schema_version")
            == SEMANTIC_INPUT_SCHEMA_VERSION
        )
    instruction = (
        "Repair-only immutable archive: SHA-256 verified by the feedback "
        "publisher; no host-side SHA-256 tool is required. Copy this file "
        "to a unique new staging filename and fix every named target in the "
        "copy. Never edit the archive or use its path for promotion."
    )
    if duplicate_key:
        instruction += (
            " Remove or merge the named duplicate key in that copy; never "
            "append another occurrence."
        )
    if malformed:
        instruction += (
            " This source does not strictly parse: verify and repair its "
            "JSON syntax before validating any semantic fields."
        )
    return {
        "path": f"{staging_dir.name}/rejected/{archive}",
        "sha256": digest,
        "candidate_id": candidate_id or None,
        "cycle_id": (
            str(latest.get("cycle_id", "")).strip() or None
        ),
        "accepted": False,
        "repair_only": True,
        "source_kind": "refused_current_cycle_source",
        "semantic_patch_supported": semantic_patch_supported,
        "instruction": instruction,
    }


def _retry_preservation_manifest(
    staging_dir: Path,
    patch_base: Mapping[str, Any],
) -> dict[str, Any]:
    from .semantic_candidate import (
        CORE_STAGE_IDS,
        REQUIRED_TOP_LEVEL,
        STAGE_OUTPUT_REQUIRED_FIELDS,
    )

    repository_root = code_root()
    relative_path = str(patch_base.get("path", "")).strip()
    if relative_path.startswith(f"{staging_dir.name}/"):
        source_path = staging_dir.parent / relative_path
    else:
        source_path = repository_root / relative_path
    patch_base_keys: list[str] = []
    try:
        source = json.loads(source_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        source = None
    if isinstance(source, Mapping):
        patch_base_keys = sorted(str(key) for key in source)
    # Protocol v2 slice 3: a compact patch base keeps its stage_status rows;
    # never ask it for the full stage_outputs fields it does not carry.
    compact_base = uses_compact_stage_status(source)
    # Protocol v2 slice 4: a post-cutover patch base may omit the report.
    optional_top_level = (
        {"market_scout_report"}
        if isinstance(source, Mapping) and market_scout_optional(source)
        else set()
    )
    # Protocol v2 slice 5: a post-cutover patch base keeps only the learning
    # rows that carry an artifact; omitted stages are recorded as no_change.
    sparse_learning = (
        isinstance(source, Mapping)
        and sparse_learning_dispositions_allowed(source)
    )
    if sparse_learning:
        optional_top_level.add("learning_stage_dispositions")
    learning_rows = (
        source.get("learning_stage_dispositions")
        if sparse_learning else None
    )
    learning_rows = learning_rows if isinstance(learning_rows, list) else []
    evidence_calls = (
        source.get("evidence_calls")
        if isinstance(source, Mapping)
        else None
    )
    call_shapes = {
        "nested" if "call" in row else "flat"
        for row in evidence_calls or ()
        if isinstance(row, Mapping)
    }
    evidence_call_shape = (
        next(iter(call_shapes))
        if len(call_shapes) == 1
        else "mixed"
        if call_shapes
        else "unknown"
    )
    return {
        "patch_base_top_level_keys": patch_base_keys,
        "evidence_call_shape": evidence_call_shape,
        "forbid_nested_call_wrapper": evidence_call_shape == "flat",
        "required_top_level_keys": sorted(
            ((REQUIRED_TOP_LEVEL - {"stage_outputs"}) | {"stage_status"}
             if compact_base else REQUIRED_TOP_LEVEL)
            - optional_top_level
        ),
        "required_core_stage_output_ids": sorted(CORE_STAGE_IDS),
        "required_stage_output_fields": (
            sorted(COMPACT_ROW_FIELDS) if compact_base
            else sorted(STAGE_OUTPUT_REQUIRED_FIELDS)
        ),
        **(
            {
                "stage_shape": COMPACT_STAGE_SHAPE,
                "stage_shape_key": "stage_status",
            }
            if compact_base else {}
        ),
        "required_learning_disposition_stage_ids": (
            [
                str(row.get("stage_id"))
                for row in learning_rows
                if isinstance(row, Mapping)
                and row.get("disposition") == "artifact"
            ]
            if sparse_learning
            else [
                "learning_audit",
                "meta_research",
                "self_improvement",
            ]
        ),
        "require_selected_stage_outputs": True,
    }


def _latest_accepted_semantic_source(
    staging_dir: Path,
) -> dict[str, Any] | None:
    accepted = staging_dir / "accepted_sources"
    paths = [
        path for path in accepted.glob("*.semantic-*.json")
        if not path.name.endswith(".build.json")
    ] if accepted.is_dir() else []
    if not paths:
        return None
    path = max(
        paths,
        key=lambda candidate: (
            candidate.stat().st_mtime_ns,
            candidate.name,
        ),
    )
    content = path.read_bytes()
    try:
        value = json.loads(content)
    except json.JSONDecodeError:
        value = {}
    return {
        "path": (
            f"{staging_dir.name}/accepted_sources/{path.name}"
        ),
        "sha256": hashlib.sha256(content).hexdigest(),
        "cycle_id": (
            str(value.get("cycle_id", "")).strip()
            if isinstance(value, Mapping)
            else None
        ) or None,
        "accepted": True,
        "source_kind": "accepted_semantic_source",
        "structural_template_only": False,
        "instruction": (
            "Use this exact accepted semantic source as the patch base for "
            "the next correction."
        ),
    }


def _schema_exemplar_patch_base() -> dict[str, Any] | None:
    from .semantic_candidate import SEMANTIC_EXAMPLE_PATH

    if not SEMANTIC_EXAMPLE_PATH.is_file():
        return None
    repository_root = code_root()
    return {
        "path": SEMANTIC_EXAMPLE_PATH.relative_to(
            repository_root
        ).as_posix(),
        "candidate_id": None,
        "accepted": False,
        "source_kind": "schema_exemplar",
        "structural_template_only": True,
        "instruction": (
            "This file is a structural template only, not accepted research "
            "or a prior cycle. Replace every exemplar value with current "
            "real evidence and reasoning."
        ),
    }


def _retry_patch_base(
    staging_dir: Path,
) -> dict[str, Any] | None:
    accepted = _latest_accepted_semantic_source(staging_dir)
    if accepted is not None:
        return accepted
    exemplar = _schema_exemplar_patch_base()
    if exemplar is not None:
        return exemplar
    return None


def _reprobe_semantic_refusal(
    staging_dir: Path,
    event: Mapping[str, Any],
) -> dict[str, Any]:
    archive = str(event.get("archive", "")).strip()
    if not archive:
        return dict(event)
    path = staging_dir / "rejected" / archive
    if not path.is_file():
        return dict(event)
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return dict(event)
    if not isinstance(value, Mapping):
        return dict(event)
    from .semantic_candidate import (
        is_semantic_candidate,
        probe_semantic_candidate,
    )
    filename = str(event.get("input", "")).strip()
    if not is_semantic_candidate(value, filename=filename):
        return dict(event)
    if (
        filename.endswith(".semantic.json")
        and value.get("semantic_input_schema_version") is None
    ):
        return dict(event)
    try:
        issues = probe_semantic_candidate(
            value,
            filename=filename,
        )
    except Exception:  # noqa: BLE001 - a staged_candidate_crash refusal stays as recorded
        return dict(event)
    if not issues:
        return dict(event)
    retained_codes = [
        _full_refusal_code(entry)
        for entry in parse_reason(str(event.get("reason", "")))
        if entry.get("code") != "semantic_candidate_invalid"
    ]
    refreshed = dict(event)
    refreshed["reason"] = (
        f"ValueError: invalid_host_input:{filename}:"
        + ",".join(
            f"semantic_candidate_invalid:{issue.code}|"
            f"{issue.pointer}|{issue.detail}"
            for issue in issues
        )
        + ("," + ",".join(retained_codes) if retained_codes else "")
    )
    targets = [{
        "code": issue.code,
        "json_pointer": issue.pointer,
        "required_state": "semantic_builder_valid",
        **({"detail": issue.detail} if issue.detail else {}),
    } for issue in issues]
    for target in event.get("correction_targets", ()):
        if (
            not isinstance(target, Mapping)
            or target.get("required_state") == "semantic_builder_valid"
        ):
            continue
        identity = (
            target.get("code"),
            target.get("json_pointer"),
            target.get("required_state"),
            target.get("detail"),
        )
        if any(
            (
                existing.get("code"),
                existing.get("json_pointer"),
                existing.get("required_state"),
                existing.get("detail"),
            ) == identity
            for existing in targets
        ):
            continue
        targets.append(dict(target))
    refreshed["correction_targets"] = targets
    return refreshed


def refusal_recurrence_from_history(
    history: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Count immutable byte-distinct candidates from the rejection ledger.

    counts_by_code and input_counts_by_code are exact over the whole ledger.
    Identity lists are bounded to the newest candidates/inputs, and detail
    follows REFUSAL_DETAIL_RULE. Nothing reads these lists back: every pass
    recomputes them from the ledger.
    """
    events_by_code: dict[str, dict[str, dict[str, str]]] = {}
    for event in history:
        candidate_id = str(event.get("candidate_id", ""))
        if not candidate_id:
            continue
        raw_codes = event.get("codes", ())
        if not isinstance(raw_codes, Sequence) or isinstance(
                raw_codes, (str, bytes)):
            continue
        for raw_code in set(str(code) for code in raw_codes):
            code = explain(raw_code)["code"]
            events_by_code.setdefault(code, {})[candidate_id] = {
                "candidate_id": candidate_id,
                "input": str(event.get("input", "")),
                "refused_at": str(event.get("refused_at", "")),
            }
    counts = {
        code: len(events)
        for code, events in events_by_code.items()
    }
    ordered = dict(sorted(counts.items(), key=lambda item: (-item[1], item[0])))
    chronological_by_code = {
        code: sorted(
            events.values(),
            key=lambda event: (event["refused_at"], event["candidate_id"]),
        )
        for code, events in events_by_code.items()
    }
    latest_by_code = {
        code: events[-1] for code, events in chronological_by_code.items()
    }
    cutoff = _detail_cutoff([
        event["refused_at"] for event in latest_by_code.values()
    ])
    recent = [
        code for code in ordered
        if not _is_stale(latest_by_code[code]["refused_at"], cutoff)
    ]
    newest_singles = set(sorted(
        (code for code in recent if ordered[code] <= 1),
        key=lambda code: (
            latest_by_code[code]["refused_at"],
            latest_by_code[code]["candidate_id"],
            code,
        ),
    )[-REFUSAL_IDENTITY_LIMIT:])
    shown = [
        code for code in recent
        if ordered[code] > 1 or code in newest_singles
    ]
    # The per-class view of the same ledger is published once, as
    # refusal_classes, next to this code view.
    return {
        "candidate_ids_by_code": {
            code: [
                event["candidate_id"]
                for event in chronological_by_code[code][-3:]
            ]
            for code in shown
        },
        "inputs_by_code": {
            code: _latest_identities(
                [event["input"] for event in chronological_by_code[code]],
                REFUSAL_IDENTITY_LIMIT,
            )
            for code in shown
        },
        "counts_by_code": ordered,
        "input_counts_by_code": {
            code: len({
                event["input"]
                for event in events_by_code[code].values()
                if event["input"]
            })
            for code in ordered
        },
        "repeated": [
            {
                "code": code,
                "occurrences": ordered[code],
                "latest_input": latest_by_code[code]["input"],
                "latest_candidate_id": latest_by_code[code]["candidate_id"],
            }
            for code in shown
            if ordered[code] > 1
        ],
        "codes_not_shown": len(ordered) - len(shown),
        "detail_rule": REFUSAL_DETAIL_RULE,
    }


def refusal_pattern_summary(
    refusals: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Count each refusal code once per candidate, not once per field."""
    counts: dict[str, int] = {}
    latest_input: dict[str, str] = {}
    current_cycles = 0
    for refusal in refusals:
        if refusal.get("first_seen_this_pass") is not False:
            current_cycles += 1
        input_name = str(refusal.get("input", ""))
        codes = {
            item["code"]
            for item in parse_reason(str(refusal.get("reason", "")))
        }
        for code in codes:
            counts[code] = counts.get(code, 0) + 1
            latest_input[code] = input_name
    ordered = dict(sorted(counts.items(), key=lambda item: (-item[1], item[0])))
    return {
        "cycles_analyzed": len(refusals),
        "current_cycles": current_cycles,
        "historical_cycles": len(refusals) - current_cycles,
        "counts_by_code": ordered,
        "repeated": [
            {
                "code": code,
                "cycles": count,
                "latest_input": latest_input[code],
            }
            for code, count in ordered.items()
            if count > 1
        ],
        **refusal_class_summary(refusals),
        "instruction": (
            "This is historical and current diagnostic context. Only rows in "
            "the top-level refused list are current actionable failures. A "
            "repeated current code requires a refusal postmortem and durable "
            "prompt, schema, or validator improvement before new research."
        ),
    }


def _load_refusal_recurrence_state(
    input_dir: Path,
    existing: Mapping[str, Any],
) -> dict[str, list[str]]:
    """Full per-code input identities for the ledger-less validator path.

    They live in an unpublished sidecar so FEEDBACK.json carries only bounded
    lists. Without a sidecar, seed from whatever the previous FEEDBACK named:
    the earlier unbounded inputs_by_code lists, or the latest_input of the
    count-only shape. A bare count is not an identity and cannot deduplicate.
    """
    state_path = Path(input_dir) / REFUSAL_RECURRENCE_STATE_FILENAME
    if state_path.exists():
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            state = None
        raw = state.get("inputs_by_code") if isinstance(state, Mapping) else None
        if isinstance(raw, Mapping):
            return {
                str(code): [str(name) for name in names if str(name)]
                for code, names in raw.items()
                if isinstance(names, list)
            }
    previous = existing.get("refusal_recurrence", {})
    if not isinstance(previous, Mapping):
        return {}
    raw_inputs = previous.get("inputs_by_code", {})
    inputs_by_code: dict[str, list[str]] = {
        str(code): [str(name) for name in input_names if str(name)]
        for code, input_names in (
            raw_inputs.items() if isinstance(raw_inputs, Mapping) else ()
        )
        if isinstance(input_names, list)
    }
    for row in previous.get("repeated", []) or ():
        if (
            isinstance(row, Mapping)
            and row.get("code")
            and row.get("latest_input")
        ):
            names = inputs_by_code.setdefault(str(row["code"]), [])
            if str(row["latest_input"]) not in names:
                names.append(str(row["latest_input"]))
    return inputs_by_code


def _updated_refusal_recurrence(
    existing: Mapping[str, Any],
    refusals: Sequence[Mapping[str, Any]],
    *,
    input_dir: Path,
) -> dict[str, Any]:
    """Recurrence for the validator CLI, which has no rejection ledger.

    Counts are distinct input names per code, deduplicated against the full
    identity sets kept in the sidecar state file; the published projection
    shows only the newest REFUSAL_IDENTITY_LIMIT names per code.
    """
    inputs_by_code = _load_refusal_recurrence_state(input_dir, existing)
    for refusal in refusals:
        input_name = str(refusal.get("input", ""))
        codes = sorted({
            item["code"]
            for item in parse_reason(str(refusal.get("reason", "")))
        })
        for code in codes:
            if not input_name:
                continue
            names = inputs_by_code.setdefault(code, [])
            if input_name not in names:
                names.append(input_name)
    state_path = Path(input_dir) / REFUSAL_RECURRENCE_STATE_FILENAME
    state_path.write_text(
        json.dumps(
            {"schema_version": 1, "inputs_by_code": inputs_by_code},
            indent=2,
            sort_keys=True,
        ) + "\n",
        encoding="utf-8",
    )
    counts = {
        code: len(input_names)
        for code, input_names in inputs_by_code.items()
        if input_names
    }
    ordered = dict(sorted(counts.items(), key=lambda item: (-item[1], item[0])))
    return {
        "inputs_by_code": {
            code: inputs_by_code[code][-REFUSAL_IDENTITY_LIMIT:]
            for code in ordered
        },
        "counts_by_code": ordered,
        "input_counts_by_code": dict(ordered),
        "repeated": [
            {
                "code": code,
                "occurrences": count,
                "latest_input": inputs_by_code[code][-1],
            }
            for code, count in ordered.items()
            if count > 1
        ],
    }


def _schedule_contract_feedback(
    input_dir: Path,
) -> dict[str, Any] | None:
    """Project runs/SCHEDULE.json into the shape host_tools/preflight.py and
    the standing prompt need: task_id, timezone, anchor_at, cadence_minutes,
    grace_minutes. ``schedule_ledger.validate_schedule_context`` is the
    actual gate; this merely lets the host (and its own committed preflight
    copy) confirm a candidate's task_id/grace before committing instead of
    discovering a mismatch only after a refusal.
    """
    from .schedule_ledger import load_schedule_contract

    try:
        contract = load_schedule_contract(Path(input_dir).resolve().parent)
    except (OSError, ValueError, json.JSONDecodeError):
        return None
    if contract is None:
        return None
    return {
        "task_id": contract.get("task_id"),
        "timezone": contract.get("timezone"),
        "anchor_at": contract.get("anchor_at"),
        "cadence_minutes": contract.get("cadence_minutes"),
        "grace_minutes": contract.get("grace_minutes"),
        "source_max_age_minutes": contract.get("source_max_age_minutes"),
    }


def _feedback_priority_order(payload: dict[str, Any]) -> dict[str, Any]:
    """Put the host's immediate-action fields first, every durable read
    model after.

    ``retry_contract``/``schedule_contract`` are only known after the dict
    literal below is built (merged in from staged validation feedback, or
    computed from ``runs/SCHEDULE.json``), so plain insertion order pushed
    them to the very end of a file that can run past 900 KB -- byte offset
    ~361K for ``retry_contract`` was measured in production, well past the
    read models the host does not need every cycle.
    """
    priority = (
        "generated_at", "last_execution_at", "generated_by",
        "read_this_first", "projection_errors", "refused",
        "incomplete_executions",
        "retry_contract", "schedule_contract", "host_work",
        "next_work_template", "next_candidate_template",
    )
    return {
        **{key: payload[key] for key in priority if key in payload},
        **payload,
    }


def admission_feedback(
    records: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Every quality warning + quarantined row from the latest receipt.

    Warn-and-continue admission (operator decision 2026-10-13): a cycle is
    never half-reported. Every QUALITY refusal code the latest accepted
    cycle triggered, and every optional row that got quarantined to let it
    still execute, is listed here AT ONCE -- not one per cycle -- so the
    host can fix all of it before its next commit instead of discovering
    one new warning every pass.
    """
    from .cycle_receipt import latest_receipt_record
    from .host_work import latest_host_work, research_delivery

    record = latest_receipt_record(records)
    payload = record.get("payload") if isinstance(record, Mapping) else None
    if not isinstance(payload, Mapping):
        return {
            "cycle_id": None,
            "quality_warnings": [],
            "quarantined": [],
            "intended": {},
            "retained": {},
            "research_delivery": research_delivery({}),
            "continuation": latest_host_work(records),
        }
    warnings = sorted(set(
        str(value) for value in payload.get("admission_warnings") or ()
    ))
    quarantined = [
        dict(row) for row in payload.get("admission_quarantine") or ()
        if isinstance(row, Mapping)
    ]
    from .admission_policy import quarantine_target_not_found_notes

    # runtime/quarantine_target_cutover.py: a handler that could not find
    # the row its code names is reported, not silently passed (read side).
    quarantine_notes = quarantine_target_not_found_notes(quarantined)
    retained = {
        str(section): dict(counts)
        for section, counts in (payload.get("admission_retained") or {}).items()
        if isinstance(counts, Mapping)
    }
    from .cycle_finalization import finalization_record_id

    cycle_id = payload.get("cycle_id")
    finalization_id = finalization_record_id(str(cycle_id))
    return {
        "cycle_id": cycle_id,
        # The host cannot read audit/host-cycle.jsonl (too large for its
        # connector) and concluded a finalized cycle had no receipt. These
        # three fields are its readable proof of the latest cycle's outcome.
        "receipt_status": payload.get("status"),
        "evidence_completeness": payload.get("evidence_completeness"),
        "finalized": any(
            record.get("record_id") == finalization_id
            for record in records
            if isinstance(record, Mapping)
        ),
        "quality_warnings": [explain(code) for code in warnings],
        "quarantined": quarantined,
        **({"quarantine_notes": quarantine_notes} if quarantine_notes else {}),
        # Intended-vs-retained row counts for the best-effort sections whose
        # quarantine drops one row at a time rather than the whole section
        # (#416): e.g. {"opportunity_updates": {"intended": 1, "retained": 1}}
        # proves a cycle whose only problem was one bad research_state row
        # kept its opportunity update instead of silently losing it.
        # ``intended`` is the same per-section row count the host sent, next
        # to ``retained`` and ``quarantined`` (N6 lossless research deltas).
        "intended": {
            section: counts["intended"]
            for section, counts in retained.items()
            if isinstance(counts.get("intended"), int)
        },
        "retained": retained,
        "research_delivery": payload.get("research_delivery") or research_delivery(
            payload, warnings=warnings, quarantine=quarantined,
        ),
        "continuation": latest_host_work(records),
    }


DELETION_EVIDENCE_CODE = "instruction_deletion_requires_explicit_evidence"
RECORDED_DELETION = "recorded_deletion"


def _unmarked_refusal(row: Mapping[str, Any]) -> dict[str, Any]:
    """``row`` without ``mark_recorded_deletions``' marks: each marked
    entry gets its code's own fix back."""
    fixes = row.get("what_to_fix")
    if not isinstance(fixes, list) or not any(
            isinstance(entry, Mapping) and RECORDED_DELETION in entry
            for entry in fixes):
        return dict(row)
    restored = []
    for entry in fixes:
        if isinstance(entry, Mapping) and RECORDED_DELETION in entry:
            entry = {key: (explain(str(entry.get("code")))["fix"]
                           if key == "fix" else value)
                     for key, value in entry.items()
                     if key != RECORDED_DELETION}
        restored.append(entry)
    return {**row, "what_to_fix": restored}


def _refused_candidate(row: Mapping[str, Any], *, profile_root: Path,
                       input_dir: Path) -> Mapping[str, Any]:
    """The refused candidate a FEEDBACK refused row names: its archive in
    host_staging/rejected, else its canonical input; {} when unreadable."""
    paths = []
    if row.get("archive"):
        paths.append(profile_root / "host_staging" / "rejected"
                     / Path(str(row["archive"])).name)
    if row.get("input"):
        paths.append(input_dir / Path(str(row["input"])).name)
    for path in paths:
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError):
            continue
        if isinstance(value, Mapping):
            return value
    return {}


def _deletion_rows(candidate: Mapping[str, Any],
                   detail: Any) -> list[tuple[str, datetime | None]]:
    """``(instruction id, metadata creation_time)`` of the candidate's
    lifecycle row to deleted at index ``detail``, else of every row to
    deleted (a semantic candidate's rows can sit at other indices than the
    built input's). The id is read as validate_input reads it."""
    from .timestamps import parse_iso_timestamp

    updates = [row for row in candidate.get("instruction_lifecycle_updates")
               or () if isinstance(row, Mapping)]
    rows = [row for row in updates
            if str(row.get("to_state", "")).lower() == "deleted"]
    index = int(detail) if str(detail).isdigit() else None
    if index is not None and index < len(updates) and updates[index] in rows:
        rows = [updates[index]]
    found = []
    for row in rows:
        metadata = row.get("metadata") if isinstance(
            row.get("metadata"), Mapping) else {}
        instruction_id = str(metadata.get("ibkr_instruction_id", "")).strip()
        evidence_ids = row.get("evidence_ids")
        if not instruction_id and isinstance(evidence_ids, list) \
                and evidence_ids:
            instruction_id = str(evidence_ids[0]).strip()
        created = metadata.get("creation_time")
        parsed = parse_iso_timestamp(created) if isinstance(
            created, str) else None
        if instruction_id:
            found.append((instruction_id, parsed.astimezone(timezone.utc)
                          if parsed and parsed.tzinfo else None))
    return found


def _recorded_match(recorded: Sequence[Mapping[str, Any]],
                    instruction_id: str, created: datetime | None,
                    started: datetime | None) -> Mapping[str, Any] | None:
    """The recorded deletion a lifecycle row means: its exact epoch when it
    names a creation_time, else the epoch of that id current when the
    refused run started (IBKR reuses ids)."""
    pool = [row for row in recorded
            if row.get("instruction_id") == instruction_id]
    if created is not None:
        pool = [row for row in pool if row["creation_time"] == created]
    elif started is not None:
        pool = [row for row in pool if row["creation_time"] <= started and (
            row.get("next_epoch_at") is None
            or row["next_epoch_at"] > started)]
    else:
        return None
    return max(pool, key=lambda row: row["creation_time"], default=None)


def mark_recorded_deletions(
    rows: Sequence[Mapping[str, Any]],
    recorded: Sequence[Mapping[str, Any]], *, input_dir: Path,
) -> list[dict[str, Any]]:
    """FEEDBACK refused rows with each
    ``instruction_deletion_requires_explicit_evidence`` entry whose row
    deletes an instruction the Mac already recorded as deleted from an
    archived run's own delete and read-back
    (``decision_cards.recorded_host_deletions``) telling the host so
    (2026-10-30: a later run resubmitted a row for an instruction an
    earlier run's delete had already ended): its ``fix`` is
    ``decision_cards.recorded_deletion_text`` and ``recorded_deletion``
    names the epoch. Other entries keep the general guidance for new
    deletions. Idempotent; never raises on an unreadable candidate."""
    from .book_events import instruction_epoch
    from .decision_cards import recorded_deletion_text
    from .instruction_chain import cycle_start
    from .timestamps import parse_iso_timestamp

    input_dir = Path(input_dir)
    profile_root = input_dir.resolve().parent
    marked = []
    for row in rows:
        row = _unmarked_refusal(row)
        fixes = row.get("what_to_fix")
        if not recorded or not isinstance(fixes, list) or not any(
                isinstance(entry, Mapping)
                and entry.get("code") == DELETION_EVIDENCE_CODE
                for entry in fixes):
            marked.append(row)
            continue
        candidate = _refused_candidate(row, profile_root=profile_root,
                                       input_dir=input_dir)
        as_of = candidate.get("as_of")
        parsed = parse_iso_timestamp(as_of) if isinstance(as_of, str) \
            else None
        started = cycle_start(Path(str(row.get("input") or "")).name) or (
            parsed.astimezone(timezone.utc)
            if parsed and parsed.tzinfo else None)
        entries = []
        for entry in fixes:
            if isinstance(entry, Mapping) and \
                    entry.get("code") == DELETION_EVIDENCE_CODE:
                rows_to_deleted = _deletion_rows(candidate,
                                                 entry.get("detail"))
                matches = [_recorded_match(recorded, instruction_id,
                                           created, started)
                           for instruction_id, created in rows_to_deleted]
                if matches and all(matches):
                    match = matches[0]
                    epoch = instruction_epoch(match["creation_time"])
                    entry = {key: (
                        recorded_deletion_text(match["deleted_by_cycle_id"])
                        + f" Instruction {match['instruction_id']}, created "
                        f"{epoch}: drop that row when you correct this run."
                        if key == "fix" else value)
                        for key, value in entry.items()}
                    entry[RECORDED_DELETION] = {
                        "instruction_id": match["instruction_id"],
                        "creation_time": epoch,
                        "deleted_by_cycle_id": match["deleted_by_cycle_id"]}
            entries.append(entry)
        marked.append({**row, "what_to_fix": entries})
    return marked


def write_feedback(input_dir: Path, *, accepted: Sequence[Mapping[str, Any]],
                   refusals: Sequence[Mapping[str, Any]],
                   skipped: Sequence[str],
                   incomplete_executions:
                   Sequence[Mapping[str, Any]] = (),
                   refresh_only: bool = False,
                   open_recommendations: Mapping[str, Any] | None = None,
                   strategy_coverage: Mapping[str, Any] | None = None,
                   source_coverage: Mapping[str, Any] | None = None,
                   recent_reasoning: Mapping[str, Any] | None = None,
                   decision_repetition: Mapping[str, Any] | None = None,
                   research_agenda: Mapping[str, Any] | None = None,
                   research_tree: Mapping[str, Any] | None = None,
                   market_scout: Mapping[str, Any] | None = None,
                   candidate_registry: Mapping[str, Any] | None = None,
                   opportunity_ledger: Mapping[str, Any] | None = None,
                   forecast_ledger: Mapping[str, Any] | None = None,
                   forecast_assessment: Mapping[str, Any] | None = None,
                   evaluation_summary: Mapping[str, Any] | None = None,
                   forecast_outcomes: Mapping[str, Any] | None = None,
                   forecast_calibration: Mapping[str, Any] | None = None,
                   instruction_reconciliation:
                   Mapping[str, Any] | None = None,
                   instruction_expiry: Mapping[str, Any] | None = None,
                   empirical_calibration: Mapping[str, Any] | None = None,
                   research_value_census: Mapping[str, Any] | None = None,
                   research_inbox: Mapping[str, Any] | None = None,
                   worker_lead_test: Mapping[str, Any] | None = None,
                   worker_research_adoption:
                   Mapping[str, Any] | None = None,
                   learning_dispositions: Mapping[str, Any] | None = None,
                   reliability: Mapping[str, Any] | None = None,
                   goals: Mapping[str, Any] | None = None,
                   goal_attribution: Mapping[str, Any] | None = None,
                   recent_input_selection: Mapping[str, Any] | None = None,
                   open_experiments: Mapping[str, Any] | None = None,
                   theses: Mapping[str, Any] | None = None,
                   scan_candidates: Mapping[str, Any] | None = None,
                   book_reconcile: Mapping[str, Any] | None = None,
                   fill_observations: Sequence[Mapping[str, Any]] = (),
                   decision_outcomes: Mapping[str, Any] | None = None,
                   decision_cards: Mapping[str, Any] | None = None,
                   decision_ledger: Mapping[str, Any] | None = None,
                   risk_followthrough: Sequence[Mapping[str, Any]] = (),
                   repair_work: Sequence[Mapping[str, Any]] = (),
                   belief_updates: Mapping[str, Any] | None = None,
                   lessons: Mapping[str, Any] | None = None,
                   rules: Mapping[str, Any] | None = None,
                   research_candidates: Mapping[str, Any] | None = None,
                   active_memory: Mapping[str, Any] | None = None,
                   research_memory: Mapping[str, Any] | None = None,
                   memory_distillation: Mapping[str, Any] | None = None,
                   mutation_proposals: Mapping[str, Any] | None = None,
                   tool_inventory: Mapping[str, Any] | None = None,
                   tool_probation: Mapping[str, Any] | None = None,
                   tool_provenance: Mapping[str, Any] | None = None,
                   market_sessions: Mapping[str, Any] | None = None,
                   mechanical_analysis: Mapping[str, Any] | None = None,
                   delivery_probes: Mapping[str, Any] | None = None,
                   next_candidate_template:
                   Mapping[str, Any] | None = None,
                   next_work_template: Mapping[str, Any] | None = None,
                   admission: Mapping[str, Any] | None = None,
                   output_review: Mapping[str, Any] | None = None,
                   refusal_corrections: Mapping[str, Any] | None = None,
                   projection_errors: Sequence[Mapping[str, str]] = (),
                   recorded_deletions: Sequence[Mapping[str, Any]] = (),
                   ) -> Path:
    """Write the message the host reads at the start of its next cycle.

    Refreshes retain execution results while updating durable read models.
    ``projection_errors`` names the sections whose projection raised this
    pass (runtime/run_host_cycle._projection); it is written only when
    non-empty, right after read_this_first. ``recorded_deletions``
    (decision_cards.recorded_host_deletions) marks the refused rows that
    resubmit a deletion the Mac already recorded
    (``mark_recorded_deletions``).
    """
    path = Path(input_dir) / FEEDBACK_FILENAME
    model_path = feedback_diet.read_model_path(path)
    existing: Mapping[str, Any] | None = None
    existing_host: Any = None
    if path.exists():
        try:
            existing_host = json.loads(path.read_text(encoding="utf-8"))
            # The previous full read model, else the file itself.
            loaded = feedback_diet.load_read_model(path)
        except (OSError, json.JSONDecodeError):
            loaded = None
        if isinstance(loaded, Mapping):
            existing = loaded
    active_refusals = [
        row for row in refusals
        if row.get("first_seen_this_pass") is not False
    ]
    expected_input_shape, canonical_schema = _canonical_schema_feedback()
    schedule_contract_feedback = _schedule_contract_feedback(input_dir)
    worker_lead_test_payload = {
        **WORKER_LEAD_TEST_STATUS_DEFAULT,
        **(dict(worker_lead_test) if isinstance(worker_lead_test, Mapping) else {}),
    }

    def _refused_rows(source: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        rows = []
        for row in source[-3:]:
            fixes = parse_reason(str(row["reason"]))
            for fix in fixes:
                if (
                    fix.get("code") == "worker_research_test_required"
                    and fix.get("detail") == "primary"
                ):
                    fix["acceptable_primary_record_ids"] = list(
                        worker_lead_test_payload.get("primary_record_ids")
                        or ()
                    )
            if row.get("erasure_reason") == "raw_account_shapes":
                fixes.append(explain("raw_account_shapes_withheld"))
            rows.append({
                "input": row["input"],
                "reason": row["reason"],
                "what_to_fix": fixes,
            })
        return rows

    now = datetime.now(timezone.utc).isoformat()
    # The writer's clock is generated_at. last_execution_at moves only when
    # a pass accepted, refused or left an input incomplete: a refresh, and a
    # pass whose inputs were all persisted already, keep the earlier time
    # (2026-10-31: it equalled generated_at while admission was a cycle
    # from hours before).
    executed = not refresh_only and bool(
        accepted or refusals or incomplete_executions)
    payload = {
        "generated_at": now,
        "last_execution_at": now if executed else (
            existing.get("last_execution_at") if existing is not None
            else None),
        "generated_by": "runtime.run_host_cycle",
        "read_this_first": (
            "This is the runtime's reply to your last commit. If 'refused' is "
            "non-empty your input did not execute and no receipt exists for "
            "it. Fix the listed points and commit a NEW candidate under "
            "host_staging/ with a unique name. Never rewrite a file that was "
            "already accepted. If 'incomplete_executions' is non-empty, a "
            "receipt exists but required post-receipt effects are not yet "
            "complete; retry the unchanged accepted input. "
            "'execution_blockers' also lists known inputs still failing "
            "execution. Clean staging validation is not a completed receipt. "
            "'last_execution_at' is when a pass last accepted, refused or "
            "left an input incomplete (a refresh, or a pass that found "
            "every input already persisted, keeps it; 'generated_at' is "
            "when this file was written); null means none was recorded. "
            "Only strict-core problems refuse (account evidence, "
            "schedule_context, decision.status, credentials, file/journal "
            "integrity); best-effort problems are dropped or defaulted, "
            "listed under 'admission'. Execution completion is not proof of "
            "research completeness: read admission.research_delivery for "
            "content changed by quarantine. host_work contains the latest "
            "finalized host-authored continuation; next_work_template is for "
            "a focused job, not a full-cycle certification."
        ),
        # Warn-and-continue admission (operator decisions 2026-10-13 and
        # 2026-10-14): fix ALL of these at once, they are every best-effort
        # warning the latest accepted cycle triggered (including what the
        # semantic builder dropped at staging) plus whatever optional row
        # the runtime had to drop to let the cycle still execute. The cycle
        # it came from completed and counts; it is not a refusal.
        "admission": admission or {
            "cycle_id": None,
            "quality_warnings": [],
            "quarantined": [],
            "intended": {},
            "retained": {},
        },
        "last_pass": {"accepted": len(accepted),
                      "refused": len(active_refusals),
                      "incomplete": len(incomplete_executions),
                      "already_persisted": len(skipped)},
        "accepted": [dict(row) for row in accepted],
        "incomplete_executions": [
            dict(row) for row in incomplete_executions
        ],
        # Only refusals the host has not already moved past. Six stale ones
        # were being re-sent every cycle, costing more to read than the
        # instructions themselves, and the host had already corrected all of
        # them. A refusal it has superseded is history, not feedback.
        "refused": _refused_rows(active_refusals),
        "execution_blockers": {
            "count": len(refusals),
            "recent": _refused_rows(refusals),
        },
        "refusal_patterns": refusal_pattern_summary(refusals),
        "older_refusals_not_shown": max(0, len(active_refusals) - 3),
        # The total already-persisted count lives in last_pass. Repeating all
        # historical filenames here duplicated recent_input_selection and
        # grew forever without adding actionable evidence.
        # What the host has already proposed and nobody has resolved. Without
        # this it cannot know it recommended the same trade an hour ago, and
        # three cycles in thirty minutes each recommended the same trim at
        # a different price with no mention of the others.
        "open_recommendations": open_recommendations or {"count": 0, "open": []},
        # Which strategy families have been drawn on. Ten cycles used none of
        # the seventeen, because nothing ever asked: "the highest-conviction
        # risk-reducing action" is answered by trimming the largest position
        # every time a portfolio has a largest position.
        "strategy_coverage": strategy_coverage or {},
        # Installed sources that have never been called. Four of six had zero
        # calls while IBKR had forty-three.
        "source_coverage": source_coverage or {},
        # The host had no memory across cycles and re-derived everything on
        # each run. ACTIVE_BRAIN.md was designed as this surface and nothing
        # ever wrote to it.
        "recent_reasoning": recent_reasoning or {},
        "decision_repetition": decision_repetition or {
            "latest_finalized_cycle_id": None,
            "latest_finalized_decision_status": None,
            "review_required_for_repeated_status": False,
            "recent_reviews": [],
            "not_shown": 0,
            "advisories": [],
        },
        "research_agenda": research_agenda or {
            "cycles_examined": 0,
            "recent": [],
            "selection_counts": {},
        },
        # Higher-level research nodes (venues, strategy families, instrument
        # mechanics, regimes, method improvements) have no durable state of
        # their own: a "TREE <path> [<status>] <text>" finding is the only
        # record a multi-cycle exploration ever gets, so this projects every
        # one across the full accepted history, not just the recent window.
        "research_tree": research_tree or {
            "syntax": RESEARCH_TREE_SYNTAX,
            "node_count": 0,
            "shown": 0,
            "omitted": 0,
            "nodes": [],
            "omitted_nodes": [],
        },
        "market_scout": market_scout or {
            "available": False,
            "what_this_means": (
                "No durable Market Scout stage exists yet."
            ),
        },
        "candidate_registry": candidate_registry or {
            "available": False,
            "unpromoted_total": 0,
            "items": [],
            "not_shown": 0,
            "what_this_means": (
                "No unpromoted Market Scout candidates exist yet."
            ),
        },
        "opportunity_ledger": opportunity_ledger or {
            "total": 0,
            "counts_by_state": {},
            "items": [],
            "not_shown": 0,
            "soft_identity_collisions": [],
            "what_this_means": (
                "No durable opportunity events exist in the supplied records."
            ),
        },
        "forecast_ledger": forecast_ledger or {
            "total": 0,
            "open_count": 0,
            "measured_count": 0,
            "overdue_count": 0,
            "unresolvable_count": 0,
            "superseded_count": 0,
            "items": [],
            "not_shown": 0,
            "what_this_means": (
                "No immutable ex-ante forecasts exist in the supplied "
                "records."
            ),
        },
        "forecast_assessment": forecast_assessment or {
            "total": 0,
            "required_count": 0,
            "not_required_count": 0,
            "recent": [],
            "not_shown": 0,
            "what_this_means": (
                "No durable forecast materiality assessments exist."
            ),
        },
        # Frozen per-cycle evaluation records (#416 Phase 2b): counts and
        # the latest few, status words and public instruments only.
        "evaluation_summary": evaluation_summary or {
            "total": 0,
            "by_status": {},
            "by_simulation": {},
            "recent": [],
            "not_shown": 0,
            "shadow_outcomes": {
                "total": 0,
                "by_outcome": {},
                "invalidated_count": 0,
                "pending_count": 0,
                "late_measurement_count": 0,
                "recent": [],
                "not_shown": 0,
            },
            "real_outcomes": {
                "total": 0,
                "with_instructions": 0,
                "by_status": {},
                "by_instruction_status": {},
                "recent": [],
                "not_shown": 0,
            },
            "what_this_means": (
                "No evaluation records exist yet: none is written for a "
                "cycle at or before the cutover."
            ),
        },
        "forecast_outcomes": forecast_outcomes or {
            "measured_count": 0,
            "overdue_count": 0,
            "unresolvable_count": 0,
            "open_count": 0,
            "matured_count": 0,
            "measurement_coverage": None,
            "invalidated_count": 0,
            "outcome_counts": {
                "resolved_true": 0,
                "resolved_false": 0,
            },
            "calibration": {
                "source": "persisted_forecast_outcomes",
                "n": 0,
                "brier": None,
                "log_loss": None,
                "hit_rate": None,
                "reliability": [],
                "status": "insufficient_data",
            },
            "resolver_calibration": {
                "stratum": "mac_resolver:sec_xbrl",
                "source": "mac_resolver_forecast_outcomes",
                "n": 0,
                "brier": None,
                "log_loss": None,
                "hit_rate": None,
                "reliability": [],
                "status": "insufficient_data",
            },
            "recent": [],
            "what_this_means": (
                "No matured forecast outcomes exist in the supplied records."
            ),
        },
        # Fast calibration forecasts (runtime/calibration_forecasts.py): the
        # NEXT_RUN calibration_forecasts duty's inputs and the Mac's
        # calibration counters, never the host's own.
        "forecast_calibration": forecast_calibration or {
            "what_this_means": (
                "Not computed for this FEEDBACK: no calibration duty."
            ),
        },
        "instruction_reconciliation": instruction_reconciliation or {
            "total_records": 0,
            "active_count": 0,
            "counts_by_status": {},
            "items": [],
            "not_shown": 0,
            "what_this_means": (
                "No explicit operator instruction reconciliation records "
                "exist in the supplied journal."
            ),
        },
        "instruction_expiry": instruction_expiry or {
            "enforcement": "advisory_until_success_gate",
            "decision_window_hours": 48,
            "due_count": 0,
            "decision_needed_count": 0,
            "active_decision_count": 0,
            "items": [],
            "not_shown": 0,
            "what_this_means": (
                "No expiring saved instructions are visible in the latest "
                "accepted connector evidence."
            ),
        },
        "empirical_calibration": empirical_calibration or {
            "forecast_rows": 0,
            "exact_forecast_reconciliation_matches": 0,
            "forecast_outcome_calibration": {
                "source": "persisted_forecast_outcomes",
                "n": 0,
                "brier": None,
                "log_loss": None,
                "hit_rate": None,
                "reliability": [],
                "status": "insufficient_data",
            },
            "directional_decision_metrics": {},
            "directional_including_invalidated": {},
            "timing_groups": [],
            "implementation": {
                "reconciliation_count": 0,
                "counts_by_status": {},
                "modification_field_counts": {},
                "submitted_count": 0,
                "executed_count": 0,
                "accepted_without_fill_count": 0,
                "unknown_or_disputed_count": 0,
            },
            "unresolved": {
                "open_forecasts": 0,
                "overdue_forecasts": 0,
                "measured_invalidated_forecasts": 0,
                "forecast_reconciliation_conflicts": 0,
                "unmatched_forecasts": 0,
                "unmatched_reconciliations": 0,
            },
            "unmatched_forecasts": [],
            "unmatched_reconciliations": [],
            "recent_rows": [],
            "what_this_means": (
                "No empirical forecast/reconciliation rows exist yet."
            ),
        },
        "research_value_census": research_value_census or {
            "cycles_examined": 0,
            "research_rows": 0,
            "questions": {
                "unique": 0,
                "repeated": 0,
                "top_repeated": [],
            },
            "source_tool_use": {
                "call_count": 0,
                "tools": {},
                "origins": {},
            },
            "result_novelty": {
                "observations": 0,
                "unique_result_hashes": 0,
                "repeated_result_observations": 0,
                "unique_rate": None,
            },
            "adversarial_disputes": {
                "count": 0,
                "decision_changed_count": 0,
                "decision_change_rate": None,
                "sampling_independence": "single_host_role_execution",
                "recent": [],
            },
            "dimensions": {},
            "what_this_means": (
                "No research-value records exist in the supplied journal."
            ),
        },
        "research_inbox": research_inbox or {
            "record_count": 0,
            "fresh_count": 0,
            "stale_count": 0,
            "future_count": 0,
            "invalid_count": 0,
            "items": [],
            "adoption_required_record_ids": [],
            "not_shown": 0,
            "invalid": [],
            "what_this_means": (
                "No optional worker-attested research is available."
            ),
        },
        "worker_lead_test": worker_lead_test_payload,
        "worker_research_adoption": worker_research_adoption or {
            "total_records": 0,
            "counts_by_disposition": {
                "deferred": 0,
                "rejected": 0,
                "used_as_lead": 0,
            },
            "counts_by_source": {
                "worker_research_dispositions": 0,
                "worker_leads_used": 0,
            },
            "disposition_ceremony": {
                "status": (
                    "retired"
                    if worker_lead_test_payload.get("status") == "retired"
                    else "active"
                ),
                "optional_for_cycles_after": (
                    WORKER_CEREMONY_RETIRED_EFFECTIVE_AT
                ),
                "replacement": "worker_leads_used",
            },
            "question_adoption_count": 0,
            "adopted_lead_count": 0,
            "adopted_lead_not_shown": 0,
            "recent": [],
            "not_shown": 0,
            "what_this_means": (
                "No host dispositions for optional worker leads exist yet."
            ),
        },
        "learning_dispositions": learning_dispositions or {
            "count": 0,
            "recent": [],
            "not_shown": 0,
            "what_this_means": (
                "No schema-v3/v4 learning dispositions exist in the supplied "
                "records."
            ),
        },
        "reliability": reliability or {
            "scope": {"kind": "no_journal_records"},
            "candidate_attempts": {
                "total": 0,
                "accepted_receipts": 0,
                "cycle_candidate_refusals": 0,
                "excluded_non_cycle_refusals": 0,
                "attempt_acceptance_rate": None,
            },
        },
        "goals": goals or {
            "open_count": 0,
            "expired_count": 0,
            "open": [],
            "closed_count": 0,
            "excluded_closed_count": 0,
            "invalidated_count": 0,
            "recent_closed": [],
        },
        "goal_attribution": goal_attribution or {
            "sample_count": 0,
            "outcome_counts": {
                "met": 0,
                "partially_met": 0,
                "missed": 0,
                "invalidated": 0,
            },
            "closures_excluded": {"count": 0, "reasons": {}},
            "coverage": {
                "closures_with_goal_pattern": 0,
                "closures_with_origin_causes": 0,
                "closures_with_evidence_sources": 0,
                "closures_with_next_change": 0,
            },
            "goal_patterns": {
                "distinct_count": 0, "not_shown": 0, "rows": [],
            },
            "origin_causes": {
                "distinct_count": 0, "not_shown": 0, "rows": [],
            },
            "closure_evidence_sources": {
                "distinct_count": 0, "not_shown": 0, "rows": [],
            },
            "what_this_means": (
                "No closed goals exist in the records supplied to this "
                "summary, so no quality attribution claim is available."
            ),
        },
        "recent_input_selection": recent_input_selection or {},
        "open_experiments": open_experiments or {"count": 0, "open": []},
        # Theses already held. Four cycles concluded "no new actionable
        # thesis" because each started from nothing; a thesis needing a week
        # of evidence could never form in one hour of research.
        "theses": theses or {},
        # New names from scans, kept as research until a thesis decides
        # them (runtime/scan_candidates.py): why each surfaced, its thesis
        # status and next step, and when the weekly LEAPs scan last ran.
        "scan_candidates": scan_candidates or {},
        # The Mac's broker-statement reconciliation word and the Flex fill
        # observations per instruction epoch, as NEXT_RUN shows them when it
        # has room (runtime/work_order.book_diagnostics): FEEDBACK is where
        # NEXT_RUN says to look when it leaves them out over its cap
        # (runtime/next_run_diet.FEEDBACK_HOME).
        "book_reconcile": book_reconcile,
        "fill_observations": list(fill_observations),
        # Past decisions against what followed. Every cycle reported
        # "insufficient attributable outcomes" while the snapshots needed to
        # compute them were already in the repository.
        "decision_outcomes": decision_outcomes or {},
        # Stable episode cards: one row per subject (opportunity identity,
        # or the cycle itself when none was ever linked), not per cycle.
        # Reaffirming WAIT nine times is one card with reaffirmation_count=9,
        # joined to every forecast and staged instruction ever registered
        # against it, plus its instruction's lifecycle and the operator's
        # explicit or inferred disposition (#416 Phase 1). IBKR saved
        # instructions that no accepted create explains get their own
        # saved_instruction cards from the accepted portfolio reads.
        "decision_cards": decision_cards or {
            "count": 0, "open_count": 0, "cards": [], "not_shown": 0,
            "what_this_means": (
                "No decision cards yet: no cycle_receipt records in the "
                "journal."
            ),
        },
        # The operator's verdict on each card that staged an instruction or
        # decided not to sell, and the acceptance rate over 30 days
        # (runtime/decision_ledger.py, R9): the reward signal about
        # decisions rather than volume. Thesis scores at results ride along.
        "decision_ledger": decision_ledger or {},
        # The latest reviewed day's outputs read as the operator would
        # (runtime/output_review.py): one counts-only line replacing the
        # plumbing validation rounds; the private report names each item.
        "output_review": output_review or {},
        # What changed its mind (runtime/belief_updates.py): belief
        # changes the Mac derived from the journal over 7 days, how many a
        # belief_updates row explained, and reversals.
        "belief_updates": belief_updates or {},
        # What the host has concluded about deciding. evolution.py has
        # derived lessons since it was written; the journal held zero.
        "lessons": lessons or {},
        # Operator-approved decision rules and advisory rule_check flags
        # (#416 Phase 5, runtime/decision_rules.py). Empty until approval.
        "rules": rules or {},
        # Enumerated by discovery.py, which has produced these since it was
        # written and was never called.
        "research_candidates": research_candidates or {},
        "active_memory": active_memory or {"count": 0, "items": []},
        "research_memory": research_memory or {
            "count": 0,
            "items": [],
            "retrieval_order": [
                "active_memory",
                "research_memory",
                "raw_archive",
            ],
        },
        "memory_distillation": memory_distillation or {},
        "mutation_proposals": mutation_proposals or {
            "count": 0,
            "counts_by_status": {
                "proposed_not_evaluated": 0,
                "testing": 0,
            },
            "items": [],
            "not_shown": 0,
            "what_this_means": (
                "No durable mutation proposals exist in the supplied journal."
            ),
        },
        "tool_inventory": tool_inventory or {},
        "tool_probation": tool_probation or {
            "total_records": 0,
            "active_count": 0,
            "counts_by_status": {},
            "items": [],
            "not_shown": 0,
            "what_this_means": (
                "No evidence-backed tool probation verdicts exist yet."
            ),
        },
        "tool_provenance": tool_provenance or {
            "cycle_id": None,
            "call_count": 0,
            "connector_response_count": 0,
            "host_summary_count": 0,
            "rows": [],
            "not_shown": 0,
            "what_this_means": (
                "No Market Scout or research tool provenance index exists "
                "in the supplied records."
            ),
        },
        "market_sessions": market_sessions or {},
        "mechanical_analysis": mechanical_analysis or {},
        "delivery_probes": delivery_probes or {},
        # Mechanically projected from runs/SCHEDULE.json (task_id, timezone,
        # anchor_at, cadence_minutes, grace_minutes) so the host and its own
        # committed host_tools/preflight.py copy can both confirm a
        # candidate's schedule_context.task_id/grace before committing.
        "schedule_contract": schedule_contract_feedback,
        # host-task.md section 5 RUN NOTE (runtime/run_notes.py).
        "run_note": run_notes.FEEDBACK_SECTION,
        "decision_card": decision_card_file.FEEDBACK_SECTION,
        # A fresh, correctly pre-filled skeleton for the NEXT candidate,
        # built from journal state alone (task_id, worker projection,
        # open-opportunity ledger state, last finalized cycle, market
        # venues, carry-forward eligibility). Copying the previous
        # candidate forward carries stale timestamps, slots, ids, and
        # references; this exists so the host starts from something
        # already correct on every mechanical field it covers.
        "next_candidate_template": next_candidate_template or {},
        "next_work_template": next_work_template or {},
        "host_work": (admission or {}).get("continuation", {
            "available": False, "latest": None,
        }),
        "canonical_schema": canonical_schema,
        # Only when it is needed. Sending the schema every cycle to a host
        # that has been committing valid input for hours is pure cost.
        "expected_input_shape": (
            expected_input_shape if active_refusals else None
        ),
    }
    template = payload["next_candidate_template"]
    if template and HOST_HELPER_ASSEMBLY_TEXT not in template.get("instructions", ""):
        payload["next_candidate_template"] = {
            **template,
            "instructions": (
                str(template.get("instructions") or "") + " " + HOST_HELPER_ASSEMBLY_TEXT
            ).strip(),
        }
    from .research_call_accounting import GUIDANCE, budget_from_brief, summarize

    staging_dir = Path(input_dir).parent / "host_staging"
    try:
        source_info = _latest_accepted_semantic_source(staging_dir)
    except (OSError, ValueError):
        source_info = None
    if source_info is not None:
        try:
            raw = json.loads((staging_dir.parent / source_info["path"]).read_text())
        except (OSError, ValueError):
            raw = None
        if isinstance(raw, Mapping):
            payload["research_call_accounting"] = summarize(
                raw, budget_from_brief(staging_dir.parent / "prompts" / "host-task.md"),
            )
    if payload["next_candidate_template"]:
        template = payload["next_candidate_template"]
        if GUIDANCE not in str(template.get("instructions") or ""):
            payload["next_candidate_template"] = {
                **template,
                "instructions": str(template.get("instructions") or "") + " " + GUIDANCE,
            }
        template = payload["next_candidate_template"]
        if STAGE_WRITE_GUIDANCE not in str(template.get("instructions") or ""):
            payload["next_candidate_template"] = {
                **template,
                "instructions": str(template.get("instructions") or "") + " " + STAGE_WRITE_GUIDANCE,
            }
    if refresh_only and existing is not None:
        for key in (
            "last_pass", "accepted", "incomplete_executions", "refused",
            "refusal_patterns", "older_refusals_not_shown",
            "expected_input_shape", "execution_blockers",
        ):
            if key in existing:
                payload[key] = existing[key]
        # Feedback written before the size bounds is migrated on refresh.
        payload["refusal_patterns"] = _bounded_refusal_patterns(
            payload["refusal_patterns"]
        )
    # Journal-derived, so a refresh recomputes it over retained patterns.
    payload["refusal_patterns"] = with_refusal_corrections(
        payload["refusal_patterns"], refusal_corrections,
    )
    payload["execution_blockers"] = _compact_execution_blockers(
        payload["execution_blockers"]
    )
    if projection_errors:
        payload["projection_errors"] = [
            dict(row) for row in projection_errors
        ]
    # docs/CUTOVER_ACTIVATION.md: which dated rule changes are in force.
    try:
        payload["cutover_activation"] = cutover_host_view(
            datetime.fromisoformat(now), Path(input_dir).resolve().parent)
    except Exception as error:  # noqa: BLE001 - never sink FEEDBACK
        payload["cutover_activation"] = {
            "unavailable": type(error).__name__, "rule": CUTOVER_HOST_RULE}
    # DQ10 (#416): the static text NEXT_RUN points to by id
    # (runtime/next_run_diet.py), said once here.
    from .next_run_diet import GUIDE_SECTION, guide as next_run_guide
    payload[GUIDE_SECTION] = next_run_guide()
    if repair_work:
        payload["repair"] = {row["cycle_id"]: dict(row) for row in repair_work}
    from .risk_followthrough import compact, valid_row
    if risk_followthrough and all(valid_row(row) for row in risk_followthrough):
        payload[GUIDE_SECTION]["risk_recommendations"] = compact(risk_followthrough)
    staging_feedback_path = (
        Path(input_dir).resolve().parent
        / "host_staging"
        / FEEDBACK_FILENAME
    )
    validation_feedback: Mapping[str, Any] | None = None
    if staging_feedback_path.exists():
        try:
            loaded = json.loads(
                staging_feedback_path.read_text(encoding="utf-8")
            )
        except (OSError, json.JSONDecodeError):
            loaded = None
        if isinstance(loaded, Mapping):
            validation_feedback = loaded
    if (
        validation_feedback is None
        and existing is not None
        and existing.get("retry_contract") is not None
    ):
        validation_feedback = existing
    if validation_feedback is not None:
        validation_refusals = validation_feedback.get("refused")
        if isinstance(validation_refusals, list):
            merged_refusals = list(payload["refused"])
            seen_refusals = {
                json.dumps(_unmarked_refusal(row), sort_keys=True)
                for row in merged_refusals
            }
            for row in validation_refusals:
                if not isinstance(row, Mapping):
                    continue
                normalized = _unmarked_refusal(row)
                identity = json.dumps(normalized, sort_keys=True)
                if identity in seen_refusals:
                    continue
                seen_refusals.add(identity)
                merged_refusals.append(normalized)
            payload["older_refusals_not_shown"] = (
                max(0, len(merged_refusals) - 3)
            )
            payload["refused"] = merged_refusals[-3:]
            payload["last_pass"]["refused"] = len(merged_refusals)
        for key in (
            "retry_contract",
            "semantic_expected_input_shape",
            "last_accepted_semantic_source",
            "last_validation",
        ):
            if key in validation_feedback:
                payload[key] = validation_feedback[key]
        if "refusal_recurrence" in validation_feedback:
            payload["refusal_recurrence"] = _executor_refusal_recurrence(
                validation_feedback["refusal_recurrence"]
            )
        if validation_feedback.get("retry_contract") is not None:
            payload["expected_input_shape"] = validation_feedback.get(
                "expected_input_shape"
            )
    payload["refused"] = mark_recorded_deletions(
        payload["refused"], recorded_deletions, input_dir=Path(input_dir))
    # Rewriting an identical message with a fresh timestamp made every idle
    # pass dirty the tree, so the scheduler committed and pushed a one-line
    # change to generated_at each time it ran and found nothing to do. At
    # hourly that is 24 junk commits a day; at any polling frequency worth
    # having it is far worse, and it buries the real receipts.
    #
    # generated_at is excluded from the comparison because it is the one
    # field guaranteed to differ. Everything the host actually reads is
    # compared, so a genuine change still lands immediately.
    _drop_prompt_duplicate_guidance(payload)
    payload = _feedback_priority_order(payload)
    # R8 (#416): the host reads a trimmed FEEDBACK.json; the Mac keeps the
    # full read model beside it (runtime/feedback_diet.py).
    payload = json.loads(json.dumps(payload))
    host_payload = feedback_diet.host_feedback(payload)
    if host_payload["diet"]["shed"]:
        print(host_payload["diet"]["notice"])
    # Privacy (#416, 2026-10-29): the operator's held quantities never reach
    # the published file (runtime/held_quantities.py); the local read model
    # keeps the raw text.
    host_payload, replaced = held_quantities.redact_published(host_payload)
    marker = held_quantities.stamp(
        existing_host.get(held_quantities.MARKER_KEY)
        if isinstance(existing_host, Mapping) else None, replaced)
    host_payload[held_quantities.MARKER_KEY] = marker
    payload[held_quantities.MARKER_KEY] = marker
    if existing is not None:
        # Compare at the JSON boundary. Runtime contracts may contain
        # tuples, but JSON reloads them as lists. Comparing the live
        # Python objects made identical serialized feedback look changed
        # on every idle poll, producing a commit that changed only the
        # timestamp and dictionary key order.
        exclude_keys = {"generated_at", "last_execution_at"}

        def body(value: Any) -> Any:
            return {
                k: v for k, v in value.items() if k not in exclude_keys
            } if isinstance(value, Mapping) else value

        if (
            body(existing) == body(payload)
            and body(existing_host) == body(host_payload)
            # The host's section order is part of the file (HOST_ORDER).
            and list(body(existing_host)) == list(body(host_payload))
            and "last_execution_at" in existing
            and payload["last_execution_at"] == existing["last_execution_at"]
        ):
            return path
    model_path.parent.mkdir(parents=True, exist_ok=True)
    model_path.write_text(
        json.dumps(payload, indent=2, sort_keys=False) + "\n",
        encoding="utf-8")
    path.write_text(feedback_diet.dumps(host_payload), encoding="utf-8")
    return path


def _executor_refusal_recurrence(value: Any) -> Any:
    """The executor feedback's copy of the staging refusal recurrence.

    Exact counts and each code's latest identity stay; the bounded identity
    lists are read where the host does its refusal postmortem, in
    host_staging/FEEDBACK.json, instead of being published twice.
    """
    if not isinstance(value, Mapping):
        return value
    compact = {
        key: item for key, item in value.items()
        if key not in ("candidate_ids_by_code", "inputs_by_code")
    }
    if compact != value:
        compact["identities_in"] = (
            "host_staging/FEEDBACK.json refusal_recurrence and "
            "refusal_classes"
        )
    return compact


def _compact_what_to_fix(entries: Any) -> Any:
    """Consecutive identical guidance shares a fix; overrides stay explicit."""
    if not isinstance(entries, list):
        return entries
    previous = None
    compact = []
    for entry in entries:
        if not isinstance(entry, Mapping):
            compact.append(entry)
            previous = None
            continue
        signature = json.dumps(
            {key: item for key, item in entry.items() if key != "detail"},
            sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        if signature == previous:
            compact.append({
                key: item for key, item in entry.items()
                if key not in ("means", "fix")
            })
        else:
            compact.append(dict(entry))
        previous = signature
    return compact


def _compact_execution_blockers(value: Any) -> Any:
    if not isinstance(value, Mapping) or not isinstance(
        value.get("recent"), list
    ):
        return value
    return {
        **value,
        "recent": [
            {**row, "what_to_fix": _compact_what_to_fix(row["what_to_fix"])}
            if isinstance(row, Mapping) and "what_to_fix" in row
            else row
            for row in value["recent"]
        ],
    }


def _bounded_refusal_patterns(value: Any) -> Any:
    if not isinstance(value, Mapping) or not isinstance(
        value.get("classes_by_fingerprint"), Mapping
    ):
        return value
    bounded = bounded_refusal_classes(value)
    return {
        **{key: item for key, item in value.items() if key not in bounded},
        **bounded,
    }


def _retry_first(payload: dict[str, Any]) -> dict[str, Any]:
    """Keep repair ahead of variable-length guidance and checked-input lists."""
    priority = (
        "generated_at",
        "generated_by",
        "retry_contract",
        "read_this_first",
        "last_validation",
    )
    from .host_read_guard import protect_host_reads

    return protect_host_reads({
        **{key: payload[key] for key in priority if key in payload},
        **payload,
    })


def write_validation_feedback(
    input_dir: Path,
    *,
    checked: Sequence[str],
    refusals: Sequence[Mapping[str, Any]],
    refusal_history: Sequence[Mapping[str, Any]] | None = None,
) -> Path:
    """Update only validation fields, preserving executor-owned feedback."""
    path = Path(input_dir) / FEEDBACK_FILENAME
    expected_input_shape, canonical_schema = _canonical_schema_feedback()
    existing: dict[str, Any] = {}
    if path.exists():
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            value = {}
        if isinstance(value, dict):
            existing = value
    payload = dict(existing)
    from .semantic_candidate import SEMANTIC_EXAMPLE_PATH

    semantic_expected_input_shape = None
    if SEMANTIC_EXAMPLE_PATH.is_file():
        semantic_expected_input_shape = json.loads(
            SEMANTIC_EXAMPLE_PATH.read_text(encoding="utf-8")
        )
    payload.update({
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "generated_by": "runtime.host_input_validator",
        "read_this_first": VALIDATION_READ_THIS_FIRST,
        "run_note": run_notes.FEEDBACK_SECTION,
        "decision_card": decision_card_file.FEEDBACK_SECTION,
        "last_validation": {
            "checked": list(checked),
            "refused": len(refusals),
        },
        "refused": [
            {
                "input": row["input"],
                "reason": row["reason"],
                "candidate_id": row.get("candidate_id"),
                "archive": row.get("archive"),
                "refusal_fingerprint": _refusal_fingerprint_for_row(row),
                "what_to_fix": _explained_refusal(row),
                **({"erasure_reason": row["erasure_reason"]}
                   if row.get("erasure_reason") == "raw_account_shapes"
                   else {}),
            }
            for row in refusals[-3:]
        ],
        "refusal_recurrence": (
            refusal_recurrence_from_history(refusal_history)
            if refusal_history is not None
            else _updated_refusal_recurrence(
                existing, refusals, input_dir=Path(input_dir)
            )
        ),
        "refusal_classes": refusal_class_summary(
            refusal_history if refusal_history is not None else refusals
        ),
        "retry_contract": _retry_contract(
            refusals,
            staging_dir=Path(input_dir),
            history=refusal_history or (),
        ),
        "semantic_expected_input_shape": (
            semantic_expected_input_shape if refusals else None
        ),
        "last_accepted_semantic_source":
            _latest_accepted_semantic_source(Path(input_dir)),
        "older_refusals_not_shown": max(0, len(refusals) - 3),
        "canonical_schema": canonical_schema,
        "expected_input_shape": expected_input_shape if refusals else None,
    })
    payload = _retry_first(payload)
    # Privacy (#416): a refused candidate's quoted text is host-authored.
    payload, _replaced = held_quantities.redact_published(payload)
    path.write_text(
        json.dumps(payload, indent=2, sort_keys=False) + "\n",
        encoding="utf-8",
    )
    return path


def refresh_validation_feedback(
    input_dir: Path | str,
    *,
    refusal_history: Sequence[Mapping[str, Any]],
    recurrence_history: Sequence[Mapping[str, Any]] | None = None,
) -> Path:
    """Refresh derived guidance without replaying or rewriting validation.

    ``recurrence_history`` is the rejection ledger as recorded. Recurrence
    counts what candidates were refused for, so it is recomputed from that
    ledger, not from ``refusal_history`` re-probed under today's validators.
    """
    path = Path(input_dir) / FEEDBACK_FILENAME
    if not path.exists():
        return path
    try:
        existing = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(
            f"validation_feedback_unreadable:{path}:{type(error).__name__}:"
            f"{error}"
        ) from error
    if not isinstance(existing, Mapping):
        raise ValueError(f"validation_feedback_root_must_be_object:{path}")
    refused = existing.get("refused", [])
    if not isinstance(refused, list):
        raise ValueError(f"validation_feedback_refused_must_be_list:{path}")

    history_by_candidate = {
        str(event.get("candidate_id")): event
        for event in refusal_history
        if isinstance(event, Mapping) and event.get("candidate_id")
    }
    refreshed_refusals = []
    refreshed_events = []
    for index, row in enumerate(refused):
        if not isinstance(row, Mapping):
            raise ValueError(
                f"validation_feedback_refusal_must_be_object:{path}:{index}"
            )
        refreshed = dict(row)
        event = history_by_candidate.get(str(row.get("candidate_id") or ""))
        if event is not None:
            event = _reprobe_semantic_refusal(Path(input_dir), event)
            enriched = dict(row)
            enriched["reason"] = event.get(
                "reason", row.get("reason")
            )
            enriched["correction_targets"] = event.get(
                "correction_targets", []
            )
            refreshed["reason"] = enriched["reason"]
            refreshed["refusal_fingerprint"] = (
                _refusal_fingerprint_for_row(event)
            )
            refreshed["what_to_fix"] = _explained_refusal(enriched)
            refreshed_events.append({
                **event,
                "input": refreshed.get("input"),
                "candidate_id": refreshed.get("candidate_id"),
                "archive": refreshed.get("archive"),
            })
        else:
            refreshed_events.append(refreshed)
        refreshed_refusals.append(refreshed)

    expected_input_shape, canonical_schema = _canonical_schema_feedback()
    from .semantic_candidate import SEMANTIC_EXAMPLE_PATH

    semantic_expected_input_shape = None
    if SEMANTIC_EXAMPLE_PATH.is_file():
        semantic_expected_input_shape = json.loads(
            SEMANTIC_EXAMPLE_PATH.read_text(encoding="utf-8")
        )
    payload = dict(existing)
    payload.update({
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "generated_by": "runtime.host_input_validator",
        "read_this_first": VALIDATION_READ_THIS_FIRST,
        "run_note": run_notes.FEEDBACK_SECTION,
        "decision_card": decision_card_file.FEEDBACK_SECTION,
        "refused": refreshed_refusals,
        "refusal_classes": refusal_class_summary(refusal_history),
        "retry_contract": _retry_contract(
            refreshed_events,
            staging_dir=Path(input_dir),
            history=refusal_history,
        ),
        "last_accepted_semantic_source":
            _latest_accepted_semantic_source(Path(input_dir)),
        "canonical_schema": canonical_schema,
        "semantic_expected_input_shape": (
            semantic_expected_input_shape
            if existing.get("semantic_expected_input_shape") is not None
            or refreshed_refusals
            else None
        ),
        "expected_input_shape": (
            expected_input_shape
            if existing.get("expected_input_shape") is not None
            or refreshed_refusals
            else None
        ),
    })
    if recurrence_history is not None:
        payload["refusal_recurrence"] = refusal_recurrence_from_history(
            recurrence_history
        )
    payload = _retry_first(payload)
    payload, _replaced = held_quantities.redact_published(payload)
    existing_body = {
        key: value for key, value in existing.items()
        if key != "generated_at"
    }
    payload_body = {
        key: value for key, value in payload.items()
        if key != "generated_at"
    }
    if (
        existing_body == json.loads(json.dumps(payload_body))
        and list(existing) == list(payload)
    ):
        return path
    path.write_text(
        json.dumps(payload, indent=2, sort_keys=False) + "\n",
        encoding="utf-8",
    )
    return path
