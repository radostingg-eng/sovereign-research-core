"""A refused run preserves public work without impersonating an admitted conclusion."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess

from runtime.repair_work import attach_repairs, checkpoint_valid, repair_plans
from runtime.work_order import write_next_run

NOW = datetime(2026, 11, 2, 1, 30, tzinfo=timezone.utc)
CYCLE = "cycle-20261102T005700Z-qqqthesis1"
ROOT = Path(__file__).resolve().parents[1]


def refusal(root):
    source = {"cycle_id": CYCLE, "as_of": "2026-11-02T01:10:00Z",
              "thesis_update": {"symbol": "QQQ"},
              "research": [{"finding": "Synthetic unchanged source check",
                            "tool_calls": [{"observed_at": "2026-11-02T01:05:00Z"}]}]}
    blob = json.dumps(source).encode()
    archive = root / "host_staging/rejected/source.json"
    archive.parent.mkdir(parents=True)
    archive.write_bytes(blob)
    event = {"cycle_id": CYCLE, "archive": archive.name,
             "sha256": hashlib.sha256(blob).hexdigest(),
             "candidate_id": CYCLE + ".semantic.json@sha256:" + hashlib.sha256(blob).hexdigest(),
             "codes": ["semantic_tool_call_missing|/evidence_calls/0/tool_call_id"],
             "refused_at": "2026-11-02T01:12:00Z"}
    (archive.parent / "REJECTIONS.jsonl").write_text(json.dumps(event) + "\n")
    return event


def test_next_slot_contains_repair_not_new_research_and_accepted_conclusion_clears_it(tmp_path):
    event = refusal(tmp_path)
    plans = repair_plans(tmp_path, now=NOW)
    assert plans[0]["label"] == "repair " + CYCLE
    assert plans[0]["source"] == "host_staging/rejected/source.json"
    assert plans[0]["corrects_candidate_id"] == event["candidate_id"]
    assert plans[0]["research_as_of"] == "2026-11-02T01:05:00+00:00"
    order = {"duties": [{"symbol": "QQQ", "label": "refresh QQQ thesis"}]}
    attach_repairs(order, plans)
    assert order["duties"][0]["label"].startswith("repair " + CYCLE)
    assert not repair_plans(tmp_path, now=NOW, records=[{
        "record_type": "thesis_version", "payload": {
            "symbol": "QQQ", "written_at": "2026-11-02T01:20:00Z"},
    }])
    inputs = tmp_path / "host_input"
    inputs.mkdir()
    from runtime.host_feedback import write_feedback
    feedback_path = write_feedback(inputs, accepted=[], refusals=[], skipped=[], repair_work=plans)
    feedback = json.loads(feedback_path.read_text())
    assert feedback["repair"][CYCLE]["source"] == "host_staging/rejected/source.json"
    path = write_next_run(inputs, feedback=feedback, now=NOW)
    published = json.loads(path.read_text())
    assert published["repair"][0]["cycle_id"] == CYCLE
    assert published["repair"][0]["detail"] == f"FEEDBACK repair.{CYCLE}"


def test_no_candidate_attestation_gap_reuses_only_public_checkpoint(tmp_path):
    notes = tmp_path / "host_staging/run_notes"
    notes.mkdir(parents=True)
    (notes / f"{CYCLE}.json").write_text(json.dumps({
        "cycle_id": CYCLE, "started_at": "2026-11-02T00:57:00Z",
        "outcome": "other", "summary": "Stopped",
    }))
    checkpoint = {
        "schema_version": 1, "cycle_id": CYCLE, "symbol": "QQQ",
        "research_as_of": "2026-11-02T01:00:00Z",
        "findings": [{"statement": "The issuer's filing left guidance unchanged.",
                      "source": "https://example.com/filing", "observed_at": "2026-11-02T01:00:00Z"}],
        "failed_reads": ["portfolio", "balances"],
    }
    path = tmp_path / "reports/research/checkpoints" / f"{CYCLE}.md"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(checkpoint))
    assert checkpoint_valid(checkpoint)
    plans = repair_plans(tmp_path, now=NOW)
    assert plans[0]["failed_reads"] == ["portfolio", "balances"]
    assert plans[0]["source"] is None
    assert plans[0]["checkpoint"] == str(path.relative_to(tmp_path))
    checkpoint["findings"][0]["statement"] = "Our account balance is 12345."
    assert not checkpoint_valid(checkpoint)
    from runtime.privacy_boundary import _artifact_kind
    assert _artifact_kind(str(path.relative_to(tmp_path))) == "report"


def no_candidate_run(root, cycle, started, *, checkpoint=True):
    notes = root / "host_staging/run_notes"
    notes.mkdir(parents=True, exist_ok=True)
    (notes / f"{cycle}.json").write_text(json.dumps({
        "cycle_id": cycle, "started_at": started, "outcome": "other",
        "summary": "Stopped",
    }))
    if checkpoint:
        path = root / "reports/research/checkpoints" / f"{cycle}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "schema_version": 1, "cycle_id": cycle, "symbol": "QQQ",
            "research_as_of": started, "failed_reads": [],
            "findings": [{"statement": "The issuer's filing left guidance unchanged.",
                          "source": "https://example.com/filing",
                          "observed_at": started}]}))


def test_a_no_candidate_run_with_nothing_retained_is_not_a_repair(tmp_path):
    """#903: no source and no checkpoint leaves nothing to rebuild, also
    when the run's note itself was refused and erased."""
    no_candidate_run(tmp_path, CYCLE, "2026-11-02T00:57:00Z", checkpoint=False)
    assert repair_plans(tmp_path, now=NOW) == []
    ledger = tmp_path / "host_staging/rejected/REJECTIONS.jsonl"
    ledger.parent.mkdir(parents=True)
    ledger.write_text(json.dumps({
        "cycle_id": "cycle-20261102T010000Z-qqqthesis2", "erased": True,
        "codes": ["run_note_invalid:digits:summary"],
        "refused_at": "2026-11-02T01:01:00Z"}) + "\n")
    (tmp_path / "host_staging/run_notes" / f"{CYCLE}.json").unlink()
    assert repair_plans(tmp_path, now=NOW) == []



def test_a_refused_decision_card_is_never_a_repair(tmp_path):
    """#914: a card is not a candidate. Its refusal with a checkpoint on
    record must not send the next run to repair the erased card."""
    no_candidate_run(tmp_path, CYCLE, "2026-11-02T00:57:00Z")
    (tmp_path / "host_staging/run_notes" / f"{CYCLE}.json").unlink()
    ledger = tmp_path / "host_staging/rejected/REJECTIONS.jsonl"
    ledger.parent.mkdir(parents=True)
    ledger.write_text(json.dumps({
        "cycle_id": CYCLE, "erased": True, "input": f"{CYCLE}.c1.json",
        "candidate_id": f"cards/{CYCLE}.c1.json@sha256:" + "a" * 64,
        "codes": ["decision_card_invalid:number_words:rationale"],
        "refused_at": "2026-11-02T01:01:00Z"}) + "\n")
    assert repair_plans(tmp_path, now=NOW) == []

def test_a_no_candidate_repair_is_offered_once_per_episode(tmp_path):
    """#903: the repair's own no-candidate note never becomes the next
    repair of the same name; a refused candidate starts a new episode."""
    no_candidate_run(tmp_path, CYCLE, "2026-11-02T00:57:00Z")
    assert [p["cycle_id"] for p in repair_plans(tmp_path, now=NOW)] == [CYCLE]
    again = "cycle-20261102T011000Z-qqqthesis2"
    no_candidate_run(tmp_path, again, "2026-11-02T01:10:00Z")
    assert repair_plans(tmp_path, now=NOW) == []
    event = refusal(tmp_path)
    event["refused_at"] = "2026-11-02T01:15:00Z"
    (tmp_path / "host_staging/rejected/REJECTIONS.jsonl").write_text(
        json.dumps(event) + "\n")
    latest = "cycle-20261102T012000Z-qqqthesis3"
    no_candidate_run(tmp_path, latest, "2026-11-02T01:20:00Z")
    assert [p["cycle_id"] for p in repair_plans(tmp_path, now=NOW)] == [latest]


def test_erased_or_tampered_sources_never_become_repair_evidence(tmp_path):
    event = refusal(tmp_path)
    archive = tmp_path / "host_staging/rejected/source.json"
    archive.write_text('{"thesis_update":{"symbol":"QQQ"}}')
    plans = repair_plans(tmp_path, now=NOW)
    assert plans[0]["source"] is None
    event.update(erased=True, archive=None)
    (archive.parent / "REJECTIONS.jsonl").write_text(json.dumps(event) + "\n")
    assert repair_plans(tmp_path, now=NOW)[0]["erased"]


def test_repair_helper_preserves_research_refreshes_only_failed_or_stale_reads_and_reports_delta():
    program = """
const fs=require('node:fs'),assert=require('node:assert/strict');
const h=new Function(fs.readFileSync('host_tools/repair.js','utf8')
  +';return {beginRepair,repairReadPlan,repairReport,makeResearchCheckpoint}')();
const source={cycle_id:'old',as_of:'old',research:[{finding:'unchanged'}],evidence_calls:[]};
const plan={cycle_id:'old',symbol:'QQQ',corrects_candidate_id:'hash-bound',research_as_of:'original'};
const next=h.beginRepair(source,plan,'fresh');
assert.deepEqual(next.research,source.research);assert.equal(source.cycle_id,'old');
assert.equal(next.corrects_candidate_id,'hash-bound');
const row=(producer,observed_at)=>({producer,call:{provenance:{observed_at}}});
const reads=h.repairReadPlan([row('account_orders','2026-11-02T01:00:00Z'),
  row('account_trades','2026-11-01T22:00:00Z')],['portfolio','balances'],'2026-11-02T01:10:00Z',30);
assert.deepEqual(reads.refresh,['portfolio','balances','account_trades']);
assert.equal(reads.reusable.length,1);
const quote=row('public_quote','2026-11-02T01:09:00Z');
quote.call.call={action:'get_price_snapshot'};
assert.deepEqual(h.repairReadPlan([quote],[],'2026-11-02T01:10:00Z',30).refresh,['public_quote']);
assert.equal(h.repairReadPlan([quote],[],'2026-11-02T01:10:00Z',30,()=>true).reusable.length,1);
assert.deepEqual(h.repairReadPlan([quote],[],'2026-11-02T01:10:00Z',30,()=>false).refresh,['public_quote']);
assert.equal(h.repairReport(plan).mode,'delta');
assert.match(h.repairReport(plan).text,/research unchanged since original/);
assert.equal(h.repairReport(plan,{thesisChanged:true}).mode,'full');
assert.throws(()=>h.beginRepair(source,{...plan,erased:true},'fresh'),/non-erased/);
"""
    run = subprocess.run(["node", "-e", program], cwd=ROOT, capture_output=True, text=True)
    assert run.returncode == 0, run.stderr


def test_checkpoint_writer_checks_exact_json_and_the_repair_reader_reuses_it(tmp_path):
    checkpoint = {
        "schema_version": 1, "cycle_id": CYCLE, "symbol": "QQQ",
        "research_as_of": "2026-11-02T01:00:00Z",
        "findings": [{"statement": "The issuer's filing left guidance unchanged.",
                      "source": "https://example.com/filing",
                      "observed_at": "2026-11-02T01:00:00Z"}],
        "failed_reads": ["account_trades"],
    }
    assert checkpoint_valid(checkpoint)
    for stamp in ("2026-11-02T01:00:00", "2026-02-30T01:00:00Z",
                  "2026-11-02T24:00:00Z"):
        assert not checkpoint_valid({**checkpoint, "research_as_of": stamp})
    name = f"reports/research/checkpoints/{CYCLE}.md"
    program = """
const fs=require('node:fs'),assert=require('node:assert/strict');
const input=JSON.parse(fs.readFileSync(0,'utf8'));
const h=new Function(fs.readFileSync('host_tools/repair.js','utf8')
  +fs.readFileSync('host_tools/stage_check.js','utf8')+';return {stageWrite,blobSha}')();
(async()=>{
  const text=JSON.stringify(input.checkpoint,null,2)+'\\n',sha=h.blobSha(text);
  let written,writes=0,reads=0,pauses=0;
  const receipt=await h.stageWrite(input.name,text,async(path,bytes)=>{
    writes++;assert.equal(path,input.name);written=bytes;return {content:{sha}};
  },async()=>{reads++;return {sha}},async()=>{pauses++});
  assert.equal(receipt.status,'landed');assert.equal(written,text);
  assert.equal(writes,1);assert.equal(reads,1);assert.equal(pauses,0);
  const bad=[
    [input.name,'# QQQ public checkpoint\\nResearch retained.'],
    [input.name,JSON.stringify({...input.checkpoint,schema_version:2})],
    [input.name,JSON.stringify({...input.checkpoint,positions:[]})],
    [input.name,JSON.stringify({...input.checkpoint,research_as_of:'2026-11-02T01:00:00'})],
    [input.name,JSON.stringify({...input.checkpoint,research_as_of:'2026-02-30T01:00:00Z'})],
    [input.name,JSON.stringify({...input.checkpoint,research_as_of:'2026-11-02T24:00:00Z'})],
    [input.name,JSON.stringify({...input.checkpoint,findings:[
      {...input.checkpoint.findings[0],quantity:7}]})],
    [input.name,JSON.stringify({...input.checkpoint,findings:[
      {...input.checkpoint.findings[0],statement:'Our account balance is unknown.'}]})],
    [input.name.replace(input.checkpoint.cycle_id,'cycle-20261102T005700Z-other'),text],
    [input.name.replace('/checkpoints/','/checkpoints/../'),text],
    [input.name,JSON.stringify({semantic_input_schema_version:1,snapshot:{positions:[]}})],
  ];
  for(const [path,bytes] of bad){
    let callbacks=0;const io=async()=>{callbacks++};
    await assert.rejects(h.stageWrite(path,bytes,io,io,io));
    assert.equal(callbacks,0,path);
  }
  let blockedWrites=0,blockedPauses=0;
  const denied=await h.stageWrite(input.name,text,async()=>{
    blockedWrites++;return {error:'Permission denied',status:403};
  },async()=>({status:404}),async()=>{blockedPauses++});
  assert.equal(denied.status,'unverified');
  assert.equal(blockedWrites,1);assert.equal(blockedPauses,0);
  console.log(JSON.stringify({written,receipt}));
})().catch(error=>{console.error(error);process.exit(1)});
"""
    run = subprocess.run(["node", "-e", program], cwd=ROOT, input=json.dumps({
        "checkpoint": checkpoint, "name": name,
    }), capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    written = json.loads(run.stdout.splitlines()[-1])["written"]
    path = tmp_path / name
    path.parent.mkdir(parents=True)
    path.write_text(written)
    notes = tmp_path / "host_staging/run_notes"
    notes.mkdir(parents=True)
    (notes / f"{CYCLE}.json").write_text(json.dumps({
        "cycle_id": CYCLE, "started_at": "2026-11-02T00:57:00Z",
        "outcome": "read_failed", "summary": "Trades unavailable",
    }))
    plans = repair_plans(tmp_path, now=NOW)
    assert plans[0]["checkpoint"] == name
    assert plans[0]["research_as_of"] == checkpoint["research_as_of"]
    assert plans[0]["failed_reads"] == ["account_trades"]
    assert json.loads(written) == checkpoint


def test_a_spaced_thesis_concludes_a_dotted_repair(tmp_path):
    """#936: the checkpoint said QJZ.B, the thesis QJZ B; the repair stayed."""
    no_candidate_run(tmp_path, CYCLE, "2026-11-02T00:57:00Z")
    path = tmp_path / "reports/research/checkpoints" / f"{CYCLE}.md"
    saved = json.loads(path.read_text())
    path.write_text(json.dumps({**saved, "symbol": "QJZ.B"}))
    assert [p["symbol"] for p in repair_plans(tmp_path, now=NOW)] == ["QJZ B"]
    assert repair_plans(tmp_path, now=NOW, records=[{
        "record_type": "thesis_version", "payload": {
            "symbol": "QJZ B", "written_at": "2026-11-02T01:20:00Z"}}]) == []
