"""Synthetic canonical result-line checks across exact source serializations."""
import hashlib
import json
import subprocess

import pytest

from runtime.semantic_candidate import (
    CANONICAL_MAX_LINE_CHARS, SemanticCandidateError, build_semantic_candidate,
)
from runtime.semantic_patch import SemanticPatchError, materialize_semantic_patch
from runtime.host_input_validator import DuplicateJsonKeyError, decode_json
from runtime.staged_intake import process_staging
from runtime.test_repair_preflight import ROOT, _ko_action_source, _python_problems, fixtures


def source_with_result(scope, value, *, summary=False, raw_string=False):
    source, feedback, _ = fixtures()
    if scope == "research":
        call = source["research"][0]["tool_calls"][0]
    elif scope == "scout":
        call = source["market_scout_report"]["tool_calls"][0]
    else:
        call = next(row["call"] for row in source["evidence_calls"]
                    if row["producer"] == "saved_instructions")
    if scope != "evidence" and not summary:
        call.update(tool="GitHub", kind="connector_lookup", action="fetch_file",
                    arguments={"path": "reports/research/checkpoints/cycle-synthetic-public.md"})
    call["capture_origin"] = "host_summary" if summary else "direct_connector_response"
    call["result_origin"] = "host_summary" if summary else "connector_response"
    if summary or raw_string:
        call["result"] = value
    elif scope == "evidence":
        call["result"] = {"content": value, "order_instructions": []}
    else:
        call["result"] = {"content": value, "encoding": "utf-8", "sha": "f" * 40,
                          "display_url": "https://example.com/public",
                          "display_title": "Synthetic public checkpoint"}
    return source, feedback


def both_javascript_entries(rows):
    program = """
const fs=require('node:fs'),assert=require('node:assert/strict');
const entries=new Function(fs.readFileSync('host_tools/host_helpers.js','utf8')
  +fs.readFileSync('host_tools/preflight.js','utf8')+';return {preflight,preflightV2}')();
const rows=JSON.parse(fs.readFileSync(0,'utf8'));
const output=Object.fromEntries(Object.entries(entries).map(([name,check])=>[
  name,rows.map(row=>{
    const candidate=JSON.parse(row.text),before=JSON.stringify(candidate);
    let accepted;
    try {check(candidate,row.feedback,row.text);accepted=true;}
    catch {accepted=false;}
    assert.equal(JSON.stringify(candidate),before);
    return accepted;
  })
]));
console.log(JSON.stringify(output));
"""
    run = subprocess.run(["node", "-e", program], cwd=ROOT, input=json.dumps(rows),
                         capture_output=True, text=True, check=True)
    return json.loads(run.stdout)


def row(source, feedback):
    return {"text": json.dumps(source, ensure_ascii=False, separators=(",", ":")),
            "feedback": feedback}


def string_line_overhead(source, marker):
    built = build_semantic_candidate(source, filename="cycle-synthetic.semantic.json")
    needle = json.dumps(marker, ensure_ascii=True)
    lines = [line for line in built.canonical_bytes.decode().splitlines() if needle in line]
    assert len(lines) == 1
    return len(lines[0]) - len(needle)


def test_observed_git_response_lengths_reproduce_the_mac_overflow_without_its_contents():
    # Same raw and escaped character counts; contents entirely synthetic.
    content = "s" * 23029 + "\\" * 2130
    source, feedback = source_with_result("research", content)
    source["research"][0]["tool_calls"][0]["arguments"]["path"] = "host_input/NEXT_RUN.json"
    assert len(content) == 25159
    assert len(json.dumps(content, ensure_ascii=True)) == 27291
    with pytest.raises(SemanticCandidateError) as caught:
        build_semantic_candidate(source, filename="cycle-synthetic.semantic.json")
    assert any(issue.code == "semantic_canonical_line_too_long"
               and issue.detail.endswith(":27315") for issue in caught.value.issues)
    assert both_javascript_entries([row(source, feedback)]) == {
        "preflight": [False], "preflightV2": [False],
    }


@pytest.mark.parametrize("scope", ["research", "scout", "evidence"])
@pytest.mark.parametrize("prefix", ["", 'line\n\t"\\é𐐷\x7f'])
def test_exact_canonical_character_boundary_and_ascii_escaping(scope, prefix):
    marker = "SYNTHETIC_RESULT_MARKER"
    source, feedback = source_with_result(scope, marker)
    overhead = string_line_overhead(source, marker)
    length = CANONICAL_MAX_LINE_CHARS - overhead - len(json.dumps(prefix, ensure_ascii=True))
    accepted, feedback = source_with_result(scope, prefix + "s" * length)
    built = build_semantic_candidate(accepted, filename="cycle-synthetic.semantic.json")
    assert max(map(len, built.canonical_bytes.decode().splitlines())) == CANONICAL_MAX_LINE_CHARS
    refused, _ = source_with_result(scope, prefix + "s" * (length + 1))
    assert _python_problems({"candidate": refused, "feedback": feedback}) == [
        "semantic_canonical_line_too_long"]
    assert both_javascript_entries([row(accepted, feedback), row(refused, feedback)]) == {
        "preflight": [True, False], "preflightV2": [True, False],
    }


@pytest.mark.parametrize("summary", [False, True])
def test_connector_string_wrapper_and_host_summary_have_different_exact_depths(summary):
    marker = "SYNTHETIC_STRING_MARKER"
    source, feedback = source_with_result("research", marker, summary=summary, raw_string=not summary)
    overhead = string_line_overhead(source, marker)
    value = "s" * (CANONICAL_MAX_LINE_CHARS - overhead - 2)
    accepted, feedback = source_with_result("research", value, summary=summary, raw_string=not summary)
    refused, _ = source_with_result("research", value + "s", summary=summary, raw_string=not summary)
    assert _python_problems({"candidate": accepted, "feedback": feedback}) == []
    assert _python_problems({"candidate": refused, "feedback": feedback}) == [
        "semantic_canonical_line_too_long"]
    assert both_javascript_entries([row(accepted, feedback), row(refused, feedback)]) == {
        "preflight": [True, False], "preflightV2": [True, False],
    }


def test_actual_written_key_order_is_preserved_instead_of_reencoding_the_payload():
    source, feedback = source_with_result("research", "unused")
    call = source["research"][0]["tool_calls"][0]
    call["result"] = {"2": "short", "1": "SYNTHETIC_ORDER_MARKER"}
    overhead = string_line_overhead(source, "SYNTHETIC_ORDER_MARKER")
    call["result"]["1"] = "s" * (CANONICAL_MAX_LINE_CHARS - overhead - 2)
    built = build_semantic_candidate(source, filename="cycle-synthetic.semantic.json")
    assert max(map(len, built.canonical_bytes.decode().splitlines())) == CANONICAL_MAX_LINE_CHARS
    assert both_javascript_entries([row(source, feedback)]) == {
        "preflight": [True], "preflightV2": [True],
    }


def test_stage_write_rechecks_overflowing_final_bytes_not_a_valid_precursor():
    good, feedback = source_with_result("research", "Retained synthetic public research.")
    bad, _ = source_with_result("research", "s" * 23029 + "\\" * 2130)
    program = """
const fs=require('node:fs'),assert=require('node:assert/strict');
const x=JSON.parse(fs.readFileSync(0,'utf8'));
const h=new Function(fs.readFileSync('host_tools/host_helpers.js','utf8')
  +fs.readFileSync('host_tools/preflight.js','utf8')+';return preflightV2')();
const stage=new Function('preflightV2',fs.readFileSync('host_tools/stage_check.js','utf8')
  +';return stageWrite')(h);
(async()=>{
  h(JSON.parse(x.good),x.feedback,x.good);
  let writes=0,reads=0;
  await assert.rejects(stage('host_staging/synthetic.semantic.json',x.bad,
    async()=>{writes++},async()=>{reads++},undefined,x.feedback),/27315>20000/);
  assert.equal(writes,0);assert.equal(reads,0);
})().catch(error=>{console.error(error);process.exit(1)});
"""
    run = subprocess.run(["node", "-e", program], cwd=ROOT, input=json.dumps({
        "good": row(good, feedback)["text"], "bad": row(bad, feedback)["text"], "feedback": feedback,
    }), capture_output=True, text=True)
    assert run.returncode == 0, run.stderr


def test_exact_source_does_not_silently_discard_duplicate_json_keys():
    source, feedback = source_with_result("research", "Synthetic public source.")
    text = row(source, feedback)["text"].replace(
        '"semantic_input_schema_version":1',
        '"semantic_input_schema_version":1,"semantic_input_schema_version":1', 1)
    with pytest.raises(DuplicateJsonKeyError):
        decode_json(text)
    assert both_javascript_entries([{"text": text, "feedback": feedback}]) == {
        "preflight": [False], "preflightV2": [False],
    }


def test_focused_work_does_not_check_a_scout_result_the_mac_does_not_publish():
    full, feedback = source_with_result("scout", "s" * 25000)
    work, _ = _ko_action_source()
    keep = {
        "semantic_input_schema_version", "cycle_id", "as_of", "source",
        "order_submission_used", "snapshot", "evidence_calls", "market_sessions",
        "research", "findings", "decision", "order_instructions", "market_scout_report",
    }
    source = {key: value for key, value in full.items() if key in keep}
    source["host_work"] = work["host_work"]
    for condition in source["decision"].get("change_conditions", []):
        condition["evidence"] = [f"finding:{source['findings'][0]['id']}"]
    built = build_semantic_candidate(source, filename="cycle-synthetic.semantic.json")
    assert max(map(len, built.canonical_bytes.decode().splitlines())) < CANONICAL_MAX_LINE_CHARS
    assert _python_problems({"candidate": source, "feedback": feedback}) == []
    assert both_javascript_entries([row(source, feedback)]) == {
        "preflight": [True], "preflightV2": [True],
    }


def test_missing_nullable_canonical_result_does_not_create_a_string_line():
    source, feedback = source_with_result("research", "unused")
    call = source["research"][0]["tool_calls"][0]
    call.pop("result")
    call["call"] = {key: call.pop(key) for key in ("action", "arguments")}
    call["provenance"] = {
        "result_origin": "connector_response",
        "capture": {"capture_origin": "direct_connector_response"},
        "observed_at": call["observed_at"],
        "source_refs": [{"kind": "url", "value": "https://example.com/public"}],
        "web_sources": [{"url": "https://example.com/public", "title": "Synthetic source",
                         "published_at": None, "retrieved_at": source["as_of"]}],
    }
    assert _python_problems({"candidate": source, "feedback": feedback}) == []
    assert both_javascript_entries([row(source, feedback)]) == {
        "preflight": [True], "preflightV2": [True],
    }


@pytest.mark.parametrize("origin,summary,accepted", [
    (" connector_response ", False, True),
    ("\tconnector_response\n", False, True),
    (" host_summary ", True, True),
    (" web_response ", True, True),
    (" web_source ", True, True),
    (" web_search ", True, True),
    ("\u0085connector_response\u0085", False, True),
    ("\x1cconnector_response\x1f", False, True),
    ("\ufeffconnector_response\ufeff", False, False),
    (None, False, True),
    ("", False, False),
    (" \t ", False, False),
    (" CONNECTOR_RESPONSE ", False, False),
    (" unknown_origin ", False, False),
    (42, False, False),
    ({"origin": "connector_response"}, False, False),
])
def test_result_origin_text_normalization_and_aliases_match_mac(origin, summary, accepted):
    source, feedback = source_with_result("research", "Synthetic public source.", summary=summary)
    source["research"][0]["tool_calls"][0]["result_origin"] = origin
    problems = _python_problems({"candidate": source, "feedback": feedback})
    assert (not problems) is accepted, problems
    assert both_javascript_entries([row(source, feedback)]) == {
        "preflight": [accepted], "preflightV2": [accepted],
    }


def test_real_mac_filename_dispatch_rejects_full_candidate_as_patch_but_accepts_normal_name(tmp_path):
    source, feedback, _ = fixtures()
    text = row(source, feedback)["text"]
    assert _python_problems({"candidate": source, "feedback": feedback}) == []
    assert both_javascript_entries([{"text": text, "feedback": feedback}]) == {
        "preflight": [True], "preflightV2": [True],
    }
    staging, inputs = tmp_path / "host_staging", tmp_path / "host_input"
    staging.mkdir()
    inputs.mkdir()
    (inputs / ".promotion_policy.json").write_text(json.dumps({
        "schema_version": 1, "legacy_files": [],
    }))
    patch_name = "cycle-synthetic.semantic-patch.json"
    (staging / patch_name).write_text(text)
    promoted, refused = process_staging(staging, inputs, records=[])
    assert promoted == []
    assert len(refused) == 1
    ledger = [json.loads(line) for line in (staging / "rejected/REJECTIONS.jsonl").read_text().splitlines()]
    assert ledger[-1]["input"] == patch_name
    # Real intake first looks up a refused base. The exact full-candidate
    # body has none; the public materializer rejects its patch schema.
    assert ledger[-1]["codes"] == ["semantic_patch_invalid:base_not_refused"]
    with pytest.raises(SemanticPatchError, match="semantic_patch_invalid:schema"):
        materialize_semantic_patch(text.encode(), archive_name="", archive_bytes=b"", refusal={})

    normal_name = source["cycle_id"] + ".semantic.json"
    (staging / normal_name).write_text(text)
    promoted, refused = process_staging(staging, inputs, records=[])
    assert refused == []
    assert len(promoted) == 1
    assert json.loads((inputs / promoted[0]).read_text())["cycle_id"] == source["cycle_id"]

    program = """
const fs=require('node:fs'),assert=require('node:assert/strict'),crypto=require('node:crypto');
const x=JSON.parse(fs.readFileSync(0,'utf8'));
const h=new Function(fs.readFileSync('host_tools/host_helpers.js','utf8')
  +fs.readFileSync('host_tools/preflight.js','utf8')+';return preflightV2')();
const stage=new Function('preflightV2',fs.readFileSync('host_tools/stage_check.js','utf8')
  +';return stageWrite')(h);
(async()=>{
  h(JSON.parse(x.text),x.feedback,x.text);
  for(const path of ['host_staging/cycle-synthetic.semantic-patch.json',
    './host_staging/cycle-synthetic.semantic-patch.json',
    'host_staging/cycle-synthetic.semantic-patch.json/./']){
   for(const body of [x.text,JSON.stringify({schema_version:2,output_filename:'synthetic.semantic.json'}),'{}','{']){
    let writes=0,reads=0,pauses=0;
    await assert.rejects(stage(path,body,
      async()=>{writes++},async()=>{reads++},async()=>{pauses++},x.feedback),
      /unsupported semantic patch destination/);
    assert.equal(writes,0);assert.equal(reads,0);assert.equal(pauses,0);
   }
  }
  const sent=[],sha=crypto.createHash('sha1').update('blob '+Buffer.byteLength(x.text)+'\\0')
    .update(x.text).digest('hex');
  const normal='host_staging/'+x.normal;
  const result=await stage(normal,x.text,
    async(path,bytes)=>{sent.push([path,bytes]);return{content:{sha}}},
    async()=>({sha}),undefined,x.feedback);
  assert.equal(result.status,'landed');
  assert.deepEqual(sent,[[normal,x.text]]);
})().catch(error=>{console.error(error);process.exit(1)});
"""
    run = subprocess.run(["node", "-e", program], cwd=ROOT, input=json.dumps({
        "text": text, "normal": normal_name, "feedback": feedback,
    }), capture_output=True, text=True)
    assert run.returncode == 0, run.stderr


@pytest.mark.parametrize("operation", [
    {"op": "unknown", "path": "/decision/status"},
    {"op": "replace", "path": "/decision/status", "expected": "wait", "value": "researching"},
])
def test_unknown_patch_shapes_fail_explicitly_without_network_or_shape_conversion(operation):
    base = json.dumps({"semantic_input_schema_version": 1, "decision": {"status": "wait"}}).encode()
    digest = hashlib.sha256(base).hexdigest()
    name = "cycle-synthetic-base.semantic.json"
    archive = name.removesuffix(".json") + "-" + digest + ".json"
    refusal = {"input": name, "candidate_id": name + "@sha256:" + digest,
               "sha256": digest, "archive": archive}
    patch = {"schema_version": 2, "base_candidate_id": refusal["candidate_id"],
             "output_filename": "cycle-synthetic-repaired.semantic.json", "operations": [operation]}
    text = json.dumps(patch)
    with pytest.raises(SemanticPatchError, match="semantic_patch_invalid:operation_shape"):
        materialize_semantic_patch(text.encode(), archive_name=archive, archive_bytes=base, refusal=refusal)
    _, feedback, _ = fixtures()
    assert both_javascript_entries([{"text": text, "feedback": feedback}]) == {
        "preflight": [False], "preflightV2": [False],
    }
    program = """
const fs=require('node:fs'),assert=require('node:assert/strict');
const x=JSON.parse(fs.readFileSync(0,'utf8'));
const h=new Function(fs.readFileSync('host_tools/host_helpers.js','utf8')
  +fs.readFileSync('host_tools/preflight.js','utf8')+';return preflightV2')();
const stage=new Function('preflightV2',fs.readFileSync('host_tools/stage_check.js','utf8')
  +';return stageWrite')(h);
(async()=>{
  let writes=0,reads=0;
  await assert.rejects(stage('host_staging/synthetic.semantic-patch.json',x.text,
    async()=>{writes++},async()=>{reads++},undefined,x.feedback),/unsupported semantic patch/);
  assert.equal(writes,0);assert.equal(reads,0);
})().catch(error=>{console.error(error);process.exit(1)});
"""
    run = subprocess.run(["node", "-e", program], cwd=ROOT,
                         input=json.dumps({"text": text, "feedback": feedback}),
                         capture_output=True, text=True)
    assert run.returncode == 0, run.stderr


def preflight_errors(dispositions):
    """preflightV2's error for a minimal candidate carrying ``dispositions``
    (it may stop later for unrelated missing parts; only the message matters)."""
    program = """
const fs=require('node:fs');
const preflightV2=new Function(fs.readFileSync('host_tools/host_helpers.js','utf8')
  +fs.readFileSync('host_tools/preflight.js','utf8')+';return preflightV2')();
const rows=JSON.parse(fs.readFileSync(0,'utf8'));
console.log(JSON.stringify(rows.map(row=>{
  try {preflightV2({as_of:'2026-11-22T00:00:00Z',host_work:{},learning_stage_dispositions:row},
    {next_candidate_template:{preflight:{call_fields:{}}}},'{}');return '';}
  catch (error) {return String(error.message);}
})));
"""
    run = subprocess.run(["node", "-e", program], cwd=ROOT,
                         input=json.dumps(dispositions), capture_output=True,
                         text=True, check=True)
    return json.loads(run.stdout)


def test_preflight_refuses_a_no_change_row_that_cites_an_artifact():
    """#943: garp3 was refused after publication for this; preflight now
    stops it before the write, and the valid shapes pass this check."""
    lesson = {"stage_id": "learning_audit", "disposition": "no_change",
              "rationale": "Recorded one lesson.", "evidence": ["stage:learning_audit"],
              "artifact_refs": ["lesson:lesson-garp-20261122"]}
    errors = preflight_errors([
        [lesson],
        [{**lesson, "disposition": "artifact", "artifact_refs": []}],
        [{**lesson, "disposition": "artifact"}],
        [{**lesson, "artifact_refs": []}]])
    assert "no_change cites artifact_refs" in errors[0]
    assert "artifact needs artifact_refs" in errors[1]
    assert "learning_stage_dispositions" not in errors[2]
    assert "learning_stage_dispositions" not in errors[3]
