"""Synthetic November refusal shapes must fail locally before publication."""
from copy import deepcopy
from datetime import date, timedelta
import json
from pathlib import Path
import subprocess

from runtime.semantic_candidate import host_preflight, probe_semantic_candidate
from runtime.semantic_candidate import build_semantic_candidate, SemanticCandidateError
from runtime.account_data_cutover import private_account_data_errors
from runtime.refusal_audit import retry_lineage_errors
from runtime.run_host_cycle import validate_input
from runtime.schedule_ledger import validate_schedule_context
from runtime.test_semantic_candidate import attention_attested_semantic_candidate

ROOT = Path(__file__).resolve().parents[1]
NOW = "2026-11-01T16:00:00Z"


def _november_dates(value):
    if isinstance(value, dict):
        return {key: _november_dates(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_november_dates(item) for item in value]
    if isinstance(value, str):
        try:
            shifted = date.fromisoformat(value[:10]) + timedelta(days=45)
        except ValueError:
            return value
        return shifted.isoformat() + value[10:]
    return value


def fixtures():
    base = _november_dates(attention_attested_semantic_candidate(position_count=2, rows=2))
    base["stage_outputs"]["memory_retrieval"]["memory_changed"] = (
        "memory changed nothing because this synthetic question has no prior records")
    feedback = {"next_candidate_template": {"preflight": host_preflight(base["as_of"])}}
    cases = []

    def case(name, mutate):
        source = deepcopy(base)
        mutate(source)
        cases.append({"name": name, "candidate": source, "feedback": feedback})

    case("as_of", lambda c: c.pop("as_of"))
    case("six tool_call_id fields", lambda c: [
        row["call"].pop("tool_call_id", None) for row in c["evidence_calls"]])
    case("fourteen stage statuses", lambda c: [
        row.pop("status", None) for row in c["stage_outputs"].values()])
    case("three learning dispositions", lambda c: c.update(learning_stage_dispositions=[]))
    case("capture origin", lambda c: c["evidence_calls"][0]["call"].update(
        capture_origin="connector_response"))
    case("tool_calls list", lambda c: c["research"][0].update(tool_calls={"id": "not-a-list"}))
    case("dependency order", lambda c: c["stage_outputs"]["market_scout"].update(status="skipped"))
    case("retry lineage reference", lambda c: c.update(corrects_candidate_id="cycle-not-a-candidate-hash"))
    case("QZ misplaced public quote", lambda c: c["snapshot"].update(
        last_price=123.45, last_price_timestamp=NOW))
    def aapl_hand_built(c):
        c.pop("as_of")
        for row in c["evidence_calls"]:
            row["call"].pop("tool_call_id", None)
        for row in c["stage_outputs"].values():
            row.pop("status", None)
        c["learning_stage_dispositions"] = []
    case("QXYZ hand-built combined refusal", aapl_hand_built)
    slot = deepcopy(base)
    slot["schedule_context"] = {
        "schema_version": 2, "task_id": "synthetic-task", "platform_run_id": None,
        "platform_run_id_status": "unavailable", "started_at": NOW,
        "expected_slot": "2026-09-16T13:57:00Z", "source_observed_at": NOW,
        "trigger": "scheduled", "intervention": "none",
    }
    scheduled_feedback = deepcopy(feedback)
    scheduled_feedback["schedule_contract"] = {
        "task_id": "synthetic-task", "anchor_at": "2026-09-16T00:57:00Z",
        "cadence_minutes": 60, "grace_minutes": 30,
    }
    scheduled_feedback["next_candidate_template"]["schedule_context"] = slot["schedule_context"]
    cases.append({"name": "slot match", "candidate": slot, "feedback": scheduled_feedback})
    return base, feedback, cases


def test_refusal_shapes_fail_inside_stage_write_even_when_caller_skips_preflight():
    base, feedback, cases = fixtures()
    program = """
const fs=require('node:fs'),assert=require('node:assert/strict');
const input=JSON.parse(fs.readFileSync(0,'utf8'));
const h=new Function(fs.readFileSync('host_tools/host_helpers.js','utf8')
  +fs.readFileSync('host_tools/preflight.js','utf8')+';return preflightV2')();
const stage=new Function('preflightV2',fs.readFileSync('host_tools/stage_check.js','utf8')+';return stageWrite')(h);
(async()=>{
  assert.equal(h(input.base,input.feedback),input.base);
  for(const row of input.cases){
    let writes=0,reads=0;
    await assert.rejects(stage('host_staging/synthetic.semantic.json',JSON.stringify(row.candidate),
      async()=>{writes++},async()=>{reads++},undefined,row.feedback),undefined,row.name);
    assert.equal(writes,0,row.name);assert.equal(reads,0,row.name);
  }
  await assert.rejects(stage('x',JSON.stringify(input.base),async()=>{},async()=>{}),/FEEDBACK/);
  const unloaded=new Function(fs.readFileSync('host_tools/stage_check.js','utf8')+';return stageWrite')();
  let calls=0;
  await assert.rejects(unloaded('x',JSON.stringify(input.base),async()=>{calls++},
    async()=>{calls++},undefined,input.feedback),/preflightV2/);
  assert.equal(calls,0);
  const repaired=structuredClone(input.cases[0].candidate);
  repaired.as_of=input.base.as_of;
  const repairFeedback={...input.feedback,retry_contract:{
    corrects_candidate_id:'cycle-synthetic.semantic.json@sha256:'+'a'.repeat(64)}};
  repaired.corrects_candidate_id=repairFeedback.retry_contract.corrects_candidate_id;
  assert.deepEqual(repaired.research,input.base.research);
  const crypto=require('node:crypto'),text=JSON.stringify(repaired);
  const sha=crypto.createHash('sha1').update('blob '+Buffer.byteLength(text)+'\\0').update(text).digest('hex');
  let written;
  const accepted=await stage('host_staging/synthetic.semantic.json',text,
    async(path,bytes)=>{written=bytes;return {content:{sha}}},async()=>({sha}),undefined,repairFeedback);
  assert.equal(accepted.status,'landed');assert.equal(written,text);
  console.log(input.cases.length+' refusal shapes rejected before any IO');
})().catch(e=>{console.error(e);process.exit(1)});
"""
    run = subprocess.run(["node", "-e", program], cwd=ROOT, input=json.dumps({
        "base": base, "feedback": feedback, "cases": cases,
    }), capture_output=True, text=True, check=False)
    assert run.returncode == 0, run.stderr
    assert "11 refusal shapes" in run.stdout


def test_shared_structural_rules_reject_the_same_synthetic_shapes_on_the_mac():
    _, _, cases = fixtures()
    for row in cases[:6]:
        issues = probe_semantic_candidate(row["candidate"], filename="synthetic.semantic.json")
        assert issues, row["name"]


def _javascript_verdicts(rows):
    program = """
const fs=require('node:fs'),assert=require('node:assert/strict');
const preflight=new Function(fs.readFileSync('host_tools/host_helpers.js','utf8')
  +fs.readFileSync('host_tools/preflight.js','utf8')+';return preflightV2')();
const rows=JSON.parse(fs.readFileSync(0,'utf8'));
console.log(JSON.stringify(rows.map(row=>{
  const original=structuredClone(row.candidate);
  let accepted;
  try {preflight(row.candidate,row.feedback);accepted=true;}
  catch {accepted=false;}
  assert.deepEqual(row.candidate,original);
  return accepted;
})));
"""
    run = subprocess.run(["node", "-e", program], cwd=ROOT, input=json.dumps(rows),
                         capture_output=True, text=True, check=True)
    return json.loads(run.stdout)


def _python_problems(row):
    """Run the actual Mac validators for the same host-visible context."""
    candidate, feedback = row["candidate"], row["feedback"]
    records = row.get("records", [])
    problems = private_account_data_errors(candidate)
    problems += [issue.code for issue in probe_semantic_candidate(
        candidate, filename="cycle-synthetic.semantic.json", records=records)]
    if problems:
        return problems
    try:
        built = build_semantic_candidate(candidate, filename="cycle-synthetic.semantic.json", records=records)
    except SemanticCandidateError as error:
        return [issue.code for issue in error.issues]
    problems = validate_input(built.canonical, built.target_name, records=records, require_full_schema=True)
    contract = feedback.get("schedule_contract")
    if contract:
        problems += validate_schedule_context(
            candidate.get("schedule_context"), contract={"enabled": True, **contract},
            candidate_as_of=candidate.get("as_of"), candidate_cycle_id=candidate.get("cycle_id"))
    references = [
        feedback.get("retry_contract", {}).get("corrects_candidate_id"),
        *(item.get("candidate_id") for item in feedback.get("refused", [])),
        *(item.get("corrects_candidate_id") for item in feedback.get("repair", {}).values()),
    ]
    return problems + retry_lineage_errors(candidate, candidate_id="synthetic-current",
                                           refusals=[{"candidate_id": ref} for ref in references if ref])


def _python_verdict(row):
    return not _python_problems(row)


def test_an_older_pending_repair_survives_another_names_later_refusal():
    base, feedback, _ = fixtures()
    old_id = "cycle-synthetic-older.semantic.json@sha256:" + "a" * 64
    latest_id = "cycle-synthetic-latest.semantic.json@sha256:" + "b" * 64
    feedback.update({
        "retry_contract": {"corrects_candidate_id": latest_id},
        "refused": [{"codes": ["semantic_tool_call_missing"]}],
        "repair": {
            "older": {"symbol": "QQQ", "corrects_candidate_id": old_id},
            "latest": {"symbol": "XYZ", "corrects_candidate_id": latest_id},
        },
    })
    base["corrects_candidate_id"] = feedback["repair"]["older"]["corrects_candidate_id"]
    older = {"name": "older pending repair", "candidate": base, "feedback": feedback}
    unknown = deepcopy(older)
    unknown["candidate"]["corrects_candidate_id"] = "cycle-unknown.semantic.json@sha256:" + "c" * 64
    assert _javascript_verdicts([older, unknown]) == [True, False]
    assert [_python_verdict(row) for row in (older, unknown)] == [True, False], _python_problems(older)


def test_november_refusal_shapes_and_capture_precedence_match_mac_verdicts():
    base, feedback, cases = fixtures()
    rows = [{"name": "valid", "candidate": base, "feedback": feedback}, *cases]
    for nested_request in (False, True):
        for flat, nested in (
            ("invalid_flat_origin", "host_attestation"),
            ("host_attestation", "invalid_nested_origin"),
            ("host_attestation", "host_attestation"),
        ):
            candidate = deepcopy(base)
            call = candidate["evidence_calls"][0]["call"]
            call["capture_origin"] = flat
            call["provenance"] = {"capture": {"capture_origin": nested},
                                  "observed_at": call["observed_at"]}
            if nested_request:
                call["call"] = {"action": call.pop("action"),
                                "arguments": call.pop("arguments")}
            rows.append({"name": f"nested={nested_request}; flat={flat}; capture={nested}",
                         "candidate": candidate, "feedback": feedback})
    for array_field in ("call", "provenance"):
        candidate = deepcopy(base)
        call = candidate["evidence_calls"][0]["call"]
        call["capture_origin"] = "invalid_flat_origin"
        call["provenance"] = {"capture": {"capture_origin": "host_attestation"}}
        call[array_field] = []
        rows.append({"name": f"array is not a request mapping: {array_field}",
                     "candidate": candidate, "feedback": feedback})
    python = [_python_verdict(row) for row in rows]
    javascript = _javascript_verdicts(rows)
    assert python[0] is True
    assert python[1:12] == [False] * 11
    assert python[12:15] == [False, True, True]
    assert python[15:18] == [True, False, True]
    assert python[18:] == [False, False]
    assert javascript == python, [
        (row["name"], js, mac) for row, js, mac in zip(rows, javascript, python) if js != mac
    ]


def _ko_action_source():
    """Synthetic value-free calls with the retained QZ request nesting."""
    base, feedback, _ = fixtures()
    keep = {
        "semantic_input_schema_version", "cycle_id", "as_of", "source",
        "order_submission_used", "snapshot", "evidence_calls",
        "market_sessions", "research", "findings", "decision", "order_instructions",
    }
    source = {key: deepcopy(value) for key, value in base.items() if key in keep}
    source["host_work"] = {
        "schema_version": 1, "work_id": "synthetic-action-repair",
        "focus": "repair the observed request shape",
        "question": "Can the retained public work be delivered without repeating it?",
        "status": "in_progress", "result": "Research is unchanged.",
        "next_step": "Correct only the request representation.",
        "resumes_cycle_id": None, "evidence": ["stage:portfolio"], "blockers": [],
    }
    for condition in source["decision"].get("change_conditions", []):
        condition["evidence"] = [f"finding:{source['findings'][0]['id']}"]
    producers = ("portfolio", "account_orders", "account_trades", "saved_instructions")
    rows = {row["producer"]: row for row in source["evidence_calls"] if row["producer"] in producers}
    source["evidence_calls"] = [
        *(rows[producer] for producer in producers),
        *(row for row in source["evidence_calls"] if row["producer"] not in producers),
    ]
    for row in source["evidence_calls"][:4]:
        call = row["call"]
        arguments = {"scope": "synthetic-window"} if row["producer"] in {
            "account_orders", "account_trades"} else {}
        observed_request = {"action": call["action"], "arguments": arguments}
        row["call"] = {
            **{key: deepcopy(call[key]) for key in ("tool_call_id", "kind", "tool", "result")},
            "call": {"action": observed_request, "arguments": {}},
            "provenance": {
                "capture": {"capture_origin": call["capture_origin"]},
                "observed_at": call["observed_at"],
                "source_refs": deepcopy(call.get("source_refs", [])),
                "web_sources": deepcopy(call.get("web_sources", [])),
            },
        }
    return source, feedback


def test_ko_nested_action_shape_and_observed_request_repairs_match_mac():
    malformed, feedback = _ko_action_source()
    bad = {"name": "QZ double-wrapped action", "candidate": malformed, "feedback": feedback}
    assert _python_problems(bad) == [
        f"evidence_call_invalid:{index}:provenance:call_action_required" for index in range(4)
    ]
    repaired = deepcopy(malformed)
    for row in repaired["evidence_calls"][:4]:
        observed_request = row["call"]["call"]["action"]
        row["call"]["call"] = deepcopy(observed_request)
    good = {"name": "observed action and bound arguments", "candidate": repaired, "feedback": feedback}
    assert _python_problems(good) == []
    assert _javascript_verdicts([bad, good]) == [False, True]
    assert repaired["research"] == malformed["research"]
    assert repaired["findings"] == malformed["findings"]
    for row in repaired["evidence_calls"][1:3]:
        assert row["call"]["call"]["arguments"] == {"scope": "synthetic-window"}


def test_action_values_and_nested_request_aliases_have_python_js_parity():
    source, feedback = _ko_action_source()
    for row in source["evidence_calls"][:4]:
        row["call"]["call"] = deepcopy(row["call"]["call"]["action"])
    cases = []
    for action in (None, "", "  ", 42, [], {"action": "read_synthetic", "arguments": {}},
                   "read_synthetic"):
        candidate = deepcopy(source)
        candidate["evidence_calls"][0]["call"]["call"]["action"] = action
        cases.append({"candidate": candidate, "feedback": feedback})
    for alias in ("call", "action", "name"):
        candidate = deepcopy(source)
        call = candidate["evidence_calls"][0]["call"]
        request = call.pop("call")
        if alias == "name":
            call["action"] = {"name": request["action"], **request["arguments"]}
        else:
            call[alias] = request
        cases.append({"candidate": candidate, "feedback": feedback})
    python = [_python_verdict(case) for case in cases]
    assert python == [False] * 6 + [True] * 4
    assert _javascript_verdicts(cases) == python


def test_stage_write_rechecks_final_ko_bytes_after_a_valid_precursor():
    malformed, feedback = _ko_action_source()
    good = deepcopy(malformed)
    for row in good["evidence_calls"][:4]:
        row["call"]["call"] = deepcopy(row["call"]["call"]["action"])
    program = """
const fs=require('node:fs'),assert=require('node:assert/strict');
const input=JSON.parse(fs.readFileSync(0,'utf8'));
const h=new Function(fs.readFileSync('host_tools/host_helpers.js','utf8')
  +fs.readFileSync('host_tools/preflight.js','utf8')+';return preflightV2')();
const stage=new Function('preflightV2',fs.readFileSync('host_tools/stage_check.js','utf8')
  +';return stageWrite')(h);
(async()=>{
  h(input.good,input.feedback);
  let writes=0,reads=0;
  await assert.rejects(stage('host_staging/synthetic.semantic.json',JSON.stringify(input.final),
    async()=>{writes++},async()=>{reads++},undefined,input.feedback),/call_action_required/);
  assert.equal(writes,0);assert.equal(reads,0);
})().catch(error=>{console.error(error);process.exit(1)});
"""
    run = subprocess.run(["node", "-e", program], cwd=ROOT, input=json.dumps({
        "good": good, "final": malformed, "feedback": feedback,
    }), capture_output=True, text=True)
    assert run.returncode == 0, run.stderr


def test_account_call_producer_refuses_action_descriptors():
    program = """
const fs=require('node:fs'),assert=require('node:assert/strict');
const {K,buildAccountEvidence}=new Function(fs.readFileSync('host_tools/host_helpers.js','utf8')
  +';return {K,buildAccountEvidence}')();
for(const action of [{action:'read_synthetic',arguments:{}},null,'  ',42,[]]){
  assert.throws(()=>K('synthetic','Synthetic',{action,arguments:{}},{},'host_attestation',
    '2026-11-02T11:00:00Z','synthetic://read'),/observed action/);
}
const request={action:'read_synthetic',arguments:{scope:'synthetic-window'}};
const call=K('synthetic','Synthetic',request,{},'host_attestation',
  '2026-11-02T11:00:00Z','synthetic://read');
assert.deepEqual(call.call,request);
const read={observed_at:'2026-11-02T11:00:00Z',result:[]};
const input={cycleId:'cycle-20261102T110000Z-synthetic',
  portfolio:{positionCount:0,cashPct:0,positions:[]},orders:[],trades:[],savedInstructionsResult:[],
  calls:Object.fromEntries(['portfolio','orders','trades','savedInstructions'].map(
    name=>[name,{...request,read}]))};
assert.equal(buildAccountEvidence(input).length,4);
input.calls.portfolio.action=request;
assert.throws(()=>buildAccountEvidence(input),/observed action/);
"""
    run = subprocess.run(["node", "-e", program], cwd=ROOT, capture_output=True, text=True)
    assert run.returncode == 0, run.stderr


def test_saved_listing_copies_match_mac_derivation_before_final_write():
    base, feedback, _ = fixtures()
    listing = [{"instruction_id": "synthetic-listing", "text": "synthetic wait"}]
    saved = next(row for row in base["evidence_calls"]
                 if row["producer"] == "saved_instructions")
    saved["call"]["result"] = {"instructions": listing}
    base["order_instructions"] = deepcopy(listing)
    base["snapshot"].pop("order_instructions", None)
    rows = []

    def add(name, mutate, accepted):
        candidate = deepcopy(base)
        mutate(candidate)
        rows.append({"name": name, "candidate": candidate, "feedback": feedback,
                     "accepted": accepted})

    add("derived snapshot", lambda c: None, True)
    add("stale empty placeholder", lambda c: c.update(order_instructions=[]), False)
    add("conflicting snapshot", lambda c: c["snapshot"].update(
        saved_order_instructions=[]), False)
    add("matching explicit copies", lambda c: c["snapshot"].update(
        order_instructions=deepcopy(listing),
        saved_order_instructions=deepcopy(listing)), True)
    add("bare connector listing", lambda c: next(
        row for row in c["evidence_calls"] if row["producer"] == "saved_instructions"
    )["call"].update(result=deepcopy(listing)), True)
    add("alternate connector key", lambda c: next(
        row for row in c["evidence_calls"] if row["producer"] == "saved_instructions"
    )["call"].update(result={"order_instructions": deepcopy(listing)}), True)
    def empty_listing(candidate):
        candidate["order_instructions"] = []
        next(row for row in candidate["evidence_calls"]
             if row["producer"] == "saved_instructions")["call"]["result"] = {"instructions": []}
    add("observed empty listing", empty_listing, True)
    def conflicting_reads(candidate):
        second = deepcopy(next(row for row in candidate["evidence_calls"]
                               if row["producer"] == "saved_instructions"))
        second["call"]["tool_call_id"] += "-second"
        second["call"]["result"] = {"instructions": []}
        candidate["evidence_calls"].append(second)
    add("conflicting observed listings", conflicting_reads, False)
    assert [_python_verdict(row) for row in rows] == [row["accepted"] for row in rows]
    assert "order_instruction_projection_conflict" in _python_problems(rows[1])

    program = """
const fs=require('node:fs'),assert=require('node:assert/strict');
const helpers=new Function(fs.readFileSync('host_tools/host_helpers.js','utf8')
  +fs.readFileSync('host_tools/preflight.js','utf8')+';return {preflight,preflightV2}')();
const stage=new Function('preflightV2',fs.readFileSync('host_tools/stage_check.js','utf8')
  +';return stageWrite')(helpers.preflightV2);
(async()=>{
  for(const row of JSON.parse(fs.readFileSync(0,'utf8'))){
    const text=JSON.stringify(row.candidate),feedback=JSON.stringify(row.feedback);
    for(const entry of Object.values(helpers)){
      if(row.accepted) assert.equal(entry(row.candidate,row.feedback),row.candidate,row.name);
      else assert.throws(()=>entry(row.candidate,row.feedback),
        /order_instruction_projection_conflict|semantic_snapshot_derivation_ambiguous/,row.name);
    }
    assert.equal(JSON.stringify(row.candidate),text);
    assert.equal(JSON.stringify(row.feedback),feedback);
    if(!row.accepted){
      let callbacks=0;
      const callback=async()=>{callbacks++};
      await assert.rejects(stage('host_staging/synthetic.semantic.json',text,
        callback,callback,callback,row.feedback),
        /order_instruction_projection_conflict|semantic_snapshot_derivation_ambiguous/);
      assert.equal(callbacks,0,row.name);
    }
  }
})().catch(error=>{console.error(error);process.exit(1)});
"""
    run = subprocess.run(["node", "-e", program], cwd=ROOT, input=json.dumps(rows),
                         capture_output=True, text=True)
    assert run.returncode == 0, run.stderr


def test_legacy_research_request_without_provenance_matches_mac_lifting():
    source, feedback, _ = fixtures()
    call = source["research"][0]["tool_calls"][0]
    call["call"] = {key: call.pop(key) for key in ("action", "arguments")}
    row = {"name": "reviewer legacy request", "candidate": source, "feedback": feedback}
    assert _python_problems(row) == []
    assert _javascript_verdicts([row]) == [True]


def test_legacy_research_and_scout_request_lifting_matches_mac_precedence():
    base, feedback, _ = fixtures()
    rows, expected = [], []

    def add(scope, name, mutate, accepted):
        source = deepcopy(base)
        call = (source["research"][0]["tool_calls"][0] if scope == "research"
                else source["market_scout_report"]["tool_calls"][0])
        mutate(call)
        rows.append({"name": f"{scope}: {name}", "candidate": source, "feedback": feedback})
        expected.append(accepted)

    def request(call):
        return {key: deepcopy(call[key]) for key in ("action", "arguments")}

    def nested_only(call):
        call["call"] = {key: call.pop(key) for key in ("action", "arguments")}

    def matching_mixed(call):
        call["call"] = request(call)

    def null_mixed(call):
        call["call"] = request(call)
        call["action"] = call["arguments"] = None

    def conflict_with_valid_flat(call):
        call["call"] = {"action": {"action": "not-a-string", "arguments": {}},
                        "arguments": {"other": "synthetic"}}

    def conflict_with_invalid_flat(call):
        call["call"] = request(call)
        call["action"] = {"action": "not-a-string", "arguments": {}}

    def conflicting_partial(call):
        call["call"] = {"action": "different_synthetic_action", "arguments": {}}
        del call["arguments"]

    def reordered_equal_arguments(call):
        call["arguments"] = {"flags": {"archived": False, "depth": 1},
                             "tags": ["alpha", "beta"]}
        call["call"] = {"action": call.pop("action"),
                        "arguments": {"tags": ["alpha", "beta"],
                                      "flags": {"depth": 1, "archived": 0}}}

    def explicit_null_provenance(call):
        nested_only(call)
        call["provenance"] = None

    def extra_nested_field(call):
        nested_only(call)
        call["call"]["extra"] = "not-liftable"

    def ko_action_object(call):
        nested_only(call)
        call["call"]["action"] = {"action": call["call"]["action"], "arguments": {}}

    for scope in ("research", "scout"):
        for name, mutate, accepted in (
            ("flat", lambda call: None, True),
            ("nested", nested_only, True),
            ("matching mixed", matching_mixed, True),
            ("null mixed", null_mixed, True),
            ("flat action with nested arguments",
             lambda call: call.update(call={"arguments": call.pop("arguments")}), True),
            ("flat arguments with nested action",
             lambda call: call.update(call={"action": call.pop("action")}), True),
            ("conflicting nested action cannot replace valid flat", conflict_with_valid_flat, True),
            ("valid nested action cannot replace invalid flat", conflict_with_invalid_flat, False),
            ("conflict prevents partial fill", conflicting_partial, False),
            ("dictionary equality ignores order and matches Python scalars", reordered_equal_arguments, True),
            ("explicit null provenance is not invented", explicit_null_provenance, False),
            ("extra nested keys are not silently dropped", extra_nested_field, False),
            ("QZ action objects still fail", ko_action_object, False),
        ):
            add(scope, name, mutate, accepted)
    python = [_python_verdict(row) for row in rows]
    javascript = _javascript_verdicts(rows)
    assert python == expected, [
        (row["name"], _python_problems(row)) for row, mac, want in zip(rows, python, expected) if mac != want
    ]
    assert javascript == python, [
        (row["name"], js, mac) for row, js, mac in zip(rows, javascript, python) if js != mac
    ]


def test_explicit_canonical_wrapper_provenance_keeps_mac_request_precedence():
    source, feedback = _ko_action_source()
    for wrapper in source["evidence_calls"][:4]:
        wrapper["call"]["call"] = deepcopy(wrapper["call"]["call"]["action"])
    wrapper = source["evidence_calls"][0]
    wrapper["provenance"] = wrapper["call"].pop("provenance")
    row = {"name": "explicit wrapper provenance", "candidate": source, "feedback": feedback}
    assert _python_problems(row) == []
    assert _javascript_verdicts([row]) == [True]

    wrapper["call"]["provenance"] = None
    assert _python_verdict(row) is False
    assert _javascript_verdicts([row]) == [False]

    canonical = deepcopy(source)
    call = canonical["evidence_calls"][0]["call"]
    call["provenance"] = canonical["evidence_calls"][0].pop("provenance")
    call["action"] = {"action": "invalid_flat_descriptor", "arguments": {}}
    call["arguments"] = "invalid_flat_arguments"
    mixed = {"name": "canonical request wins conflicting flat fields",
             "candidate": canonical, "feedback": feedback}
    assert _python_problems(mixed) == []
    assert _javascript_verdicts([mixed]) == [True]
    call["action"] = "valid_flat_action"
    call["arguments"] = {}
    call["call"]["action"] = {"action": "invalid_nested_descriptor", "arguments": {}}
    assert _python_verdict(mixed) is False
    assert _javascript_verdicts([mixed]) == [False]
