"""runtime.raw_account_shapes: raw IBKR position rows and account-summary
fields in committed data files. Every symbol and figure is invented."""
import json

from runtime.raw_account_shapes import shape_pointers, text_shapes

POSITIONS = {"result": [
    {"contract_description": "QRS", "position": 70707, "market_value": 7777.77,
     "unrealized_pnl": -5555.55},
    {"contractDesc": "ABC", "marketValue": "0", "unrealizedPnl": 0},
    {"contractDesc": "XYZ", "avgCost": "66666.6"},
]}
SUMMARY = {"summary": {"netliquidation": {"amount": 98765.43, "currency": "USD"},
                       "BuyingPower": "8888.8", "excess_liquidity": 0,
                       "accountcode": "placeholder"}}


def test_position_rows_and_summary_fields_are_found_without_values():
    assert shape_pointers(POSITIONS) == ["/result/0", "/result/2"]
    assert shape_pointers(SUMMARY) == ["/summary/netliquidation",
                                       "/summary/BuyingPower"]
    found = text_shapes("x.json", json.dumps({**POSITIONS, **SUMMARY}))
    assert len(found) == 4 and not any("7777" in where for where in found)
    lines = "\n".join(json.dumps(row) for row in POSITIONS["result"])
    assert text_shapes("x.jsonl", lines) == ["/line/1", "/line/3"]
    assert text_shapes("note.txt", "contractDesc QRS market_value: 7777.77\n"
                       "NLV words only\nnet_liquidation = 88888\n") == [
        "/line/1", "/line/3"]


def test_synthetic_examples_without_figures_pass():
    assert shape_pointers({"contract_description": "QRS", "position": 0}) == []
    assert text_shapes("doc.md", "Net liquidation and buying power are "
                       "account fields; never publish them.") == []


def test_committed_fixture_shapes_are_all_declared_synthetic():
    """Every raw shape under runtime/fixtures sits in a file declared
    synthetic with its current digest. Changed a fixture? Check its
    figures are synthetic and update its sha256 in the declaration."""
    import hashlib
    from pathlib import Path

    from runtime.raw_account_shapes import DATA_SUFFIXES, declared_synthetic

    root = Path(__file__).resolve().parent.parent
    # The shared core ships no fixture with a raw shape, so its declaration
    # may be empty; any shape that appears must still be declared.
    declared = declared_synthetic(root)
    undeclared = []
    for path in sorted((root / "runtime" / "fixtures").rglob("*")):
        if not path.is_file() or not path.name.endswith(DATA_SUFFIXES):
            continue
        relative = path.relative_to(root).as_posix()
        text = path.read_text(encoding="utf-8", errors="replace")
        if text_shapes(relative, text) and (
                declared.get(relative)
                != hashlib.sha256(path.read_bytes()).hexdigest()):
            undeclared.append(relative)
    assert undeclared == []


def _spellings(key):
    yield key
    yield key.upper()
    yield "_".join(key)
    yield "-".join(key)
    yield key[:3] + "-" + key[3:]


def test_every_key_the_parser_knows_is_found_in_every_spelling():
    """Round 5: the hand-written prefilter missed accrued_cash and
    hyphenated spellings the parser reads, so intake archived such a row
    and DQ2 passed. The prefilter and the text detectors now derive from
    the parser's keys; this walks all of them."""
    from runtime import raw_account_shapes as ras

    for key in sorted(ras.KNOWN_KEYS):
        for spelled in _spellings(key):
            if key in ras._SUMMARY:
                docs = [{spelled: 98765.43}, {spelled + "-s": 98765.43}]
                line = f"{spelled}: 98765.43"
            elif key in ras._DESCRIPTION:
                docs = [{spelled: "QRS", "market_value": 7777.77}]
                line = f"{spelled} QRS market_value 7777.77"
            else:
                docs = [{"contract_description": "QRS", spelled: 7777.77}]
                line = f"contract_desc QRS {spelled}: 7777.77"
            for doc in docs:
                text = json.dumps(doc)
                escaped = text.replace(
                    f'"{spelled}', '"\\u%04x' % ord(spelled[0])
                    + spelled[1:], 1)
                for name, body in (("x.json", text), ("x.jsonl", text),
                                   ("x.json", escaped)):
                    assert text_shapes(name, body), (key, spelled, name)
            assert text_shapes("x.txt", line), (key, spelled)


def test_the_exempt_records_only_shrink():
    """ops/raw_shape_exempt_records.json pins the hash-bound files and
    journal lines with a raw shape that were on main before 2026-10-30.
    Adding to either list would exempt a new leak: never raise these."""
    from pathlib import Path

    listed = json.loads((Path(__file__).resolve().parent.parent / "ops"
                         / "raw_shape_exempt_records.json").read_text())
    for name, most in (("sha256", 591), ("line_sha256", 161)):
        digests = listed[name]
        assert digests == sorted(set(digests))
        assert all(len(item) == 64 and int(item, 16) >= 0
                   for item in digests)
        assert len(digests) <= most, name
