"""Synthetic stage formats must agree with the unchanged Mac admission rules."""
from copy import deepcopy
import json
import subprocess

from runtime.semantic_candidate import host_preflight
from runtime.test_repair_preflight import (
    ROOT, _javascript_verdicts, _python_problems, _python_verdict, fixtures,
)


def compact_source():
    source, feedback, _ = fixtures()
    full = source.pop("stage_outputs")
    source["stage_status"] = [{
        "stage_id": stage_id, "status": row["status"],
        "summary": row.get("memory_changed") or "Synthetic recorded stage.",
        "evidence": ["stage:portfolio"], "blockers": [],
        "confidence": 0.5,
    } for stage_id, row in full.items()]
    feedback["next_candidate_template"]["preflight"] = host_preflight(
        source["as_of"], compact_stage_status=True)
    return source, feedback


def test_observed_partial_compact_stage_is_rejected_before_publication():
    source, feedback = compact_source()
    arbitration = next(row for row in source["stage_status"] if row["stage_id"] == "evidence_arbitration")
    arbitration["status"] = "partial"
    row = {"name": "rollcensus3 structural shape", "candidate": source, "feedback": feedback}
    assert _python_problems(row) == ["semantic_stage_status_invalid"]
    assert _javascript_verdicts([row]) == [False]

    # A terminal partial row has no downstream dependency to mask the
    # vocabulary bug in the former union of both formats' statuses.
    arbitration["status"] = "completed"
    next(row for row in source["stage_status"] if row["stage_id"] == "self_improvement")["status"] = "partial"
    assert _python_problems(row) == ["semantic_stage_status_invalid"]
    assert _javascript_verdicts([row]) == [False]


def test_full_and_compact_status_vocabularies_have_mac_js_parity():
    rows, expected = [], []
    for compact in (False, True):
        source, feedback = compact_source() if compact else fixtures()[:2]
        for status in (
            "completed", "blocked", "skipped", "failed", "partial", "incomplete",
            "in_progress", "degraded", "skipped_with_reason", " Partial ",
            "Completed", " skipped ", "unknown",
        ):
            candidate = deepcopy(source)
            stage = (next(row for row in candidate["stage_status"] if row["stage_id"] == "self_improvement") if compact
                     else candidate["stage_outputs"]["self_improvement"])
            stage["status"] = status
            stage["blockers"] = ["Synthetic stage not complete."] if status != "completed" else []
            if not compact:
                stage["summary"] = "Synthetic recorded stage."
            rows.append({"name": f"{'compact' if compact else 'full'}:{status}",
                         "candidate": candidate, "feedback": feedback})
            expected.append(status in (
                {"completed", "blocked", "skipped", "skipped_with_reason"} if compact else
                {"completed", "blocked", "skipped", "failed", "partial", "incomplete",
                 "in_progress", "degraded", " Partial "}
            ))
    python = [_python_verdict(row) for row in rows]
    javascript = _javascript_verdicts(rows)
    assert python == expected, [
        (row["name"], _python_problems(row)) for row, mac, want in zip(rows, python, expected) if mac != want
    ]
    assert javascript == python, [
        (row["name"], js, mac) for row, js, mac in zip(rows, javascript, python) if js != mac
    ]


def test_source_format_not_template_preference_controls_stage_semantics():
    rows = []
    for compact in (False, True):
        for template_compact in (False, True):
            source, feedback = compact_source() if compact else fixtures()[:2]
            feedback["next_candidate_template"]["preflight"] = host_preflight(
                source["as_of"], compact_stage_status=template_compact)
            rows.append({"name": f"source={compact}; template={template_compact}",
                         "candidate": source, "feedback": feedback})
    assert [_python_verdict(row) for row in rows] == [True] * 4
    assert _javascript_verdicts(rows) == [True] * 4

    source, feedback, _ = fixtures()
    source["stage_status"] = [{"stage_id": "unused", "status": "partial"}]
    row = {"name": "full wins when both shapes exist", "candidate": source, "feedback": feedback}
    assert _python_problems(row) == []
    assert _javascript_verdicts([row]) == [True]


def test_dependencies_use_mac_normalization_and_actual_specialists():
    source, feedback, _ = fixtures()
    source["stage_outputs"]["market_scout"]["status"] = " Partial "
    valid = {"name": "full partial normalization", "candidate": source, "feedback": feedback}
    assert _python_problems(valid) == []
    assert _javascript_verdicts([valid]) == [True]

    source, feedback, _ = fixtures()
    specialist = source["research"][0]["specialist_stage_id"]
    source["stage_outputs"][specialist].update(
        status="blocked", blockers=["Synthetic source unavailable."])
    blocked = {"name": "arbitration depends on selected specialist",
               "candidate": source, "feedback": feedback}
    assert any("cognitive_stage_completed_after_noncompleted_dependency:evidence_arbitration"
               in code for code in _python_problems(blocked))
    assert _javascript_verdicts([blocked]) == [False]

    source, feedback, _ = fixtures()
    source.pop("research_agenda", None)
    source["research"][0]["specialist_stage_id"] = "decision"
    source["stage_outputs"] = {key: row for key, row in source["stage_outputs"].items()
                               if key in feedback["next_candidate_template"]["preflight"]["stages"]}
    source["stage_outputs"]["memory_retrieval"].update(
        status="skipped", blockers=["Synthetic memory unavailable."])
    missing_memory = {"name": "arbitration without a specialist needs memory",
                      "candidate": source, "feedback": feedback}
    assert any("cognitive_stage_completed_after_noncompleted_dependency:evidence_arbitration:memory_retrieval"
               in code for code in _python_problems(missing_memory))
    assert _javascript_verdicts([missing_memory]) == [False]


def test_stage_write_rejects_bad_final_status_after_a_valid_precursor():
    source, feedback = compact_source()
    bad = deepcopy(source)
    next(row for row in bad["stage_status"] if row["stage_id"] == "self_improvement")["status"] = "partial"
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
  await assert.rejects(stage('host_staging/synthetic.semantic.json',JSON.stringify(input.bad),
    async()=>{writes++},async()=>{reads++},undefined,input.feedback),/invalid status partial/);
  assert.equal(writes,0);assert.equal(reads,0);
})().catch(error=>{console.error(error);process.exit(1)});
"""
    run = subprocess.run(["node", "-e", program], cwd=ROOT, input=json.dumps({
        "good": source, "bad": bad, "feedback": feedback,
    }), capture_output=True, text=True)
    assert run.returncode == 0, run.stderr


def test_carried_agenda_does_not_infer_selection_from_unselected_current_research():
    source, feedback, _ = fixtures()
    agenda = source.pop("research_agenda")
    source["unchanged_from_prior"] = ["research_agenda"]
    source.pop("forecast_registrations", None)
    previous = "cycle-synthetic-prior"
    records = [
        {"record_type": "cycle_stage", "payload": {
            "cycle_id": previous, "agent_id": "research_director",
            "output": {"research_agenda": agenda}}},
        {"record_type": "cycle_finalization", "payload": {"cycle_id": previous}},
    ]
    extra = deepcopy(source["research"][0])
    extra["specialist_stage_id"] = "host_work"
    source["research"].append(extra)
    source["stage_outputs"]["host_work"] = {
        **deepcopy(source["stage_outputs"][source["research"][0]["specialist_stage_id"]]),
        "status": "blocked", "blockers": ["This current lead is not selected."],
    }
    row = {"name": "selection remains in the carried agenda", "candidate": source,
           "feedback": feedback, "records": records}
    assert _python_problems(row) == []
    assert _javascript_verdicts([row]) == [True]


def test_documented_preflight_and_final_byte_gate_share_mac_status_semantics():
    source, feedback, _ = fixtures()
    source["stage_outputs"]["memory_retrieval"]["status"] = "partial"
    rows = [{"name": "documented partial memory workflow",
             "candidate": source, "feedback": feedback}]
    bad_alias = deepcopy(source)
    bad_alias["stage_outputs"]["self_improvement"]["status"] = "skipped_with_reason"
    rows.append({"name": "invalid full alias", "candidate": bad_alias, "feedback": feedback})
    bad_dependency = deepcopy(source)
    bad_dependency["stage_outputs"]["memory_retrieval"].update(
        status="skipped", blockers=["Synthetic memory not performed."])
    rows.append({"name": "invalid dependency", "candidate": bad_dependency, "feedback": feedback})
    compact, compact_feedback = compact_source()
    next(row for row in compact["stage_status"] if row["stage_id"] == "self_improvement")["status"] = "partial"
    rows.append({"name": "invalid compact partial", "candidate": compact, "feedback": compact_feedback})
    python = [_python_verdict(row) for row in rows]
    assert python == [True, False, False, False]
    program = """
const fs=require('node:fs'),assert=require('node:assert/strict');
const entries=new Function(fs.readFileSync('host_tools/host_helpers.js','utf8')
  +fs.readFileSync('host_tools/preflight.js','utf8')+';return {preflight,preflightV2}')();
const rows=JSON.parse(fs.readFileSync(0,'utf8'));
const verdicts=Object.fromEntries(Object.entries(entries).map(([name,check])=>[
  name,rows.map(row=>{
    const candidate=JSON.stringify(row.candidate),feedback=JSON.stringify(row.feedback);
    let accepted,result;
    try {result=check(row.candidate,row.feedback);accepted=true;}
    catch {accepted=false;}
    if(accepted)assert.equal(result,row.candidate);
    assert.equal(JSON.stringify(row.candidate),candidate);
    assert.equal(JSON.stringify(row.feedback),feedback);
    return accepted;
  })
]));
console.log(JSON.stringify(verdicts));
"""
    run = subprocess.run(["node", "-e", program], cwd=ROOT, input=json.dumps(rows),
                         capture_output=True, text=True, check=True)
    verdicts = json.loads(run.stdout)
    assert verdicts == {"preflight": python, "preflightV2": python}


PRIVATE_TEXT_CASES = [
    "What premium is there against the existing 1,234-share position?",
    "The bounded chain contains the exact held December 15, 2028 65 put contract.",
    "The chain contains our held QRS 2026-12-18 123 put.",
    "Our held contract is QRS261218P00123000.",
    "Net liquidation is $1,234,567.",
    "- Cash balance: $12,000",
    "FixtureQjz held $352.3B in cash at quarter end.",
    "The IBKR public chain lists the 123 put contract.",
    "Agree with holding and rejecting a $600 call.",
    "A covered call at the 600 strike earns 1.2% a month.",
    "Diluted shares outstanding: 1,234,567 at quarter end.",
    "A 1:2 share conversion.",
    "Q3 free cash flow was $1.069 billion, down 22% year over year, while "
    "nine-month free cash flow was $7.820 billion, up 2%.",
    "The fresh positions read shows no QRS holding. The account's cash "
    "percentage is small; the scan's $350 strike implies $35,000 notional "
    "per contract.",
    "Our position is \uff11\uff12\uff13 shares.",
    "\u00e9my 100 shares were sold by the fund.",
    "\U0001f4c8 We hold 300 shares of QRS.",
    "Rates are 3.83% above USD 10k for the tier.",
    "The weighted horizon value is $384 versus the $322.44 IBKR last.",
    "A probability-weighted 19 January 2029 share price of $384.00.",
    "The GLD market value/share of $380.84 against the IBKR last.",
    "IBKR chain: a bid at or below $145.00, yield and assignment cash.",
    "IBKR shows cash of $50,000 in the account.",
    "IBKR: cash $52,000 against the puts.",
    "My cost basis is $120 per share.",
    "IBKR last reported cash of $52,000.",
    "My cash flow from the brokerage this month was $12,345.",
    "My cost basis was last quoted at $12,345.",
    "",
]


def _private_text_js(documents, source="host_tools/private_text.js"):
    program = """
const fs=require('node:fs');const src=fs.readFileSync(process.argv[1],'utf8');
const f=new Function(src.slice(src.indexOf('// PRIVATE TEXT v1'),src.indexOf('// END PRIVATE TEXT'))
  +';return privateTextPointers')();
console.log(JSON.stringify(JSON.parse(fs.readFileSync(0,'utf8')).map(d=>f(d).sort())));
"""
    run = subprocess.run(["node", "-e", program, source], cwd=ROOT, check=True,
                         input=json.dumps(documents), capture_output=True,
                         text=True)
    return json.loads(run.stdout)


def test_host_private_text_check_matches_the_mac_matcher():
    """#950: host_tools/private_text.js finds what DQ2 fails on
    (runtime/held_quantities private_spans without the book, and
    contract_spans), string by string and over a whole document. Not wired
    into preflight until the host's engine runs it (#956)."""
    from runtime.held_quantities import contract_pointers, private_pointers

    document = {"research": [{"tool_calls": [{"result": text}]}
                             for text in PRIVATE_TEXT_CASES],
                "cycle_id": PRIVATE_TEXT_CASES[1],
                "source_url": PRIVATE_TEXT_CASES[0]}
    documents = [[text] for text in PRIVATE_TEXT_CASES] + [document]
    mac = [sorted({pointer for pointer, _ in private_pointers(value)}
                  | set(contract_pointers(value))) for value in documents]
    assert _private_text_js(documents) == mac
    flagged = [text for text, hits in zip(PRIVATE_TEXT_CASES, mac) if hits]
    assert PRIVATE_TEXT_CASES[1] in flagged and PRIVATE_TEXT_CASES[2] in flagged
    assert PRIVATE_TEXT_CASES[6] not in flagged
    assert PRIVATE_TEXT_CASES[8] not in flagged
