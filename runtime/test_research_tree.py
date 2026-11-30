"""TREE findings are the only durable state a research-tree node ever gets;
these tests pin the parsing grammar, the per-cycle fold, the ordering and
budget caps, and that write_feedback always carries the key."""

import json
import pathlib
import tempfile
import unittest

from .host_feedback import write_feedback
from .research_tree import (
    MAX_NODES_SHOWN,
    RESEARCH_TREE_SYNTAX,
    _parse_tree_statement,
    load_all_accepted_inputs,
    research_tree_summary,
)
from .run_host_cycle import main
from .test_run_host_cycle import full_cycle_input


def finding(statement, finding_id="f1"):
    return {"id": finding_id, "statement": statement}


def cycle(cycle_id, as_of, *statements):
    return {
        "cycle_id": cycle_id,
        "as_of": as_of,
        "findings": [
            finding(stmt, finding_id=f"{cycle_id}-{index}")
            for index, stmt in enumerate(statements)
        ],
    }


class ParsingTests(unittest.TestCase):
    def test_valid_statement_with_status(self):
        parsed = _parse_tree_statement(
            "TREE venue/prediction-markets [exploring] Looked at Polymarket."
        )
        self.assertEqual(
            parsed,
            ("venue/prediction-markets", "exploring", "Looked at Polymarket."),
        )

    def test_blocked_status_recognised(self):
        parsed = _parse_tree_statement(
            "TREE strategy/covered-premium [blocked] Needs a borrow desk."
        )
        self.assertEqual(parsed[1], "blocked")

    def test_missing_status_bracket_leaves_status_none(self):
        parsed = _parse_tree_statement(
            "TREE venue/prediction-markets looked again, nothing new."
        )
        self.assertEqual(
            parsed,
            (
                "venue/prediction-markets", None,
                "looked again, nothing new.",
            ),
        )

    def test_unrecognised_status_word_is_treated_as_missing(self):
        parsed = _parse_tree_statement(
            "TREE venue/prediction-markets [bogus] free text"
        )
        self.assertEqual(parsed, ("venue/prediction-markets", None, "free text"))

    def test_trailing_colon_after_bracket_is_tolerated(self):
        parsed = _parse_tree_statement(
            "TREE venue/x [exploring]: looked into it"
        )
        self.assertEqual(parsed, ("venue/x", "exploring", "looked into it"))

    def test_trailing_colon_after_path_with_no_bracket_is_tolerated(self):
        parsed = _parse_tree_statement("TREE venue/x: more free text")
        self.assertEqual(parsed, ("venue/x", None, "more free text"))

    def test_case_insensitive_keyword(self):
        parsed = _parse_tree_statement("tree venue/x [open] note")
        self.assertEqual(parsed, ("venue/x", "open", "note"))

    def test_path_is_folded_to_lowercase(self):
        parsed = _parse_tree_statement("TREE Strategy/GARP [open] note")
        self.assertEqual(parsed[0], "strategy/garp")

    def test_underscore_segment_is_valid(self):
        parsed = _parse_tree_statement(
            "TREE strategy/deep_value_fcf [open] note"
        )
        self.assertEqual(parsed[0], "strategy/deep_value_fcf")

    def test_non_tree_statement_ignored(self):
        self.assertIsNone(_parse_tree_statement("TREEHOUSE renovation plans"))
        self.assertIsNone(_parse_tree_statement("Just a regular finding."))

    def test_invalid_path_ignored(self):
        self.assertIsNone(
            _parse_tree_statement("TREE -bad-start [open] note")
        )
        self.assertIsNone(
            _parse_tree_statement("TREE a/b/c/d/e/f [open] too many segments")
        )
        # A lone word is a malformed statement, not a node.
        self.assertIsNone(_parse_tree_statement("TREE bad path!! [open] x"))

    def test_non_string_statement_ignored(self):
        self.assertIsNone(_parse_tree_statement(None))
        self.assertIsNone(_parse_tree_statement(42))


class SummaryTests(unittest.TestCase):
    def test_touches_counts_distinct_cycles_not_findings(self):
        inputs = [
            cycle(
                "c1", "2026-09-01T00:00:00Z",
                "TREE venue/prediction-markets [exploring] first look",
                "TREE venue/prediction-markets [exploring] same cycle update",
            ),
            cycle(
                "c2", "2026-09-02T00:00:00Z",
                "TREE venue/prediction-markets looked again",
            ),
        ]
        result = research_tree_summary(inputs)
        node = result["nodes"][0]
        self.assertEqual(node["touches"], 2)
        self.assertEqual(node["latest"], "looked again")

    def test_same_path_twice_in_one_cycle_last_one_wins(self):
        inputs = [
            cycle(
                "c1", "2026-09-01T00:00:00Z",
                "TREE venue/x [exploring] draft note",
                "TREE venue/x [parked] final note",
            ),
        ]
        node = research_tree_summary(inputs)["nodes"][0]
        self.assertEqual(node["status"], "parked")
        self.assertEqual(node["latest"], "final note")
        self.assertEqual(node["touches"], 1)

    def test_first_seen_and_last_touched_span_cycles(self):
        inputs = [
            cycle("c1", "2026-09-01T00:00:00Z", "TREE venue/x [open] a"),
            cycle("c2", "2026-09-05T00:00:00Z", "TREE venue/x b"),
        ]
        node = research_tree_summary(inputs)["nodes"][0]
        self.assertEqual(node["first_seen"], "2026-09-01T00:00:00Z")
        self.assertEqual(node["last_touched"], "2026-09-05T00:00:00Z")
        self.assertEqual(node["cycle_id"], "c2")

    def test_missing_status_keeps_prior_status(self):
        inputs = [
            cycle("c1", "2026-09-01T00:00:00Z", "TREE venue/x [exploring] a"),
            cycle("c2", "2026-09-02T00:00:00Z", "TREE venue/x no bracket here"),
        ]
        node = research_tree_summary(inputs)["nodes"][0]
        self.assertEqual(node["status"], "exploring")

    def test_new_node_without_a_status_defaults_to_open(self):
        inputs = [cycle("c1", "2026-09-01T00:00:00Z", "TREE venue/x no bracket")]
        node = research_tree_summary(inputs)["nodes"][0]
        self.assertEqual(node["status"], "open")

    def test_non_tree_findings_do_not_create_nodes(self):
        inputs = [cycle("c1", "2026-09-01T00:00:00Z", "Ordinary finding text.")]
        result = research_tree_summary(inputs)
        self.assertEqual(result["node_count"], 0)
        self.assertEqual(result["nodes"], [])

    def test_ordering_active_before_done_most_recent_first(self):
        inputs = [
            cycle("c1", "2026-09-01T00:00:00Z", "TREE a/old [done] finished"),
            cycle("c2", "2026-09-02T00:00:00Z", "TREE b/recent [exploring] going"),
            cycle("c3", "2026-09-03T00:00:00Z", "TREE c/newest [open] fresh"),
        ]
        result = research_tree_summary(inputs)
        paths = [node["path"] for node in result["nodes"]]
        # Active nodes (open/exploring) sort before the done one, and within
        # the active group the more recently touched node comes first.
        self.assertEqual(paths, ["c/newest", "b/recent", "a/old"])

    def test_shown_cap_and_omitted_nodes_listed(self):
        inputs = [
            cycle(
                f"c{i}", f"2026-09-{i + 1:02d}T00:00:00Z",
                f"TREE venue/node-{i:03d} [exploring] touch {i}",
            )
            for i in range(MAX_NODES_SHOWN + 5)
        ]
        result = research_tree_summary(inputs)
        self.assertEqual(result["node_count"], MAX_NODES_SHOWN + 5)
        self.assertEqual(result["shown"], MAX_NODES_SHOWN)
        self.assertEqual(result["omitted"], 5)
        self.assertEqual(len(result["nodes"]), MAX_NODES_SHOWN)
        self.assertEqual(len(result["omitted_nodes"]), 5)
        # Omitted nodes are the least-recently-touched of the active group,
        # listed compactly as "<path> [<status>]".
        self.assertTrue(
            all(" [" in row and row.endswith("]") for row in result["omitted_nodes"])
        )

    def test_latest_text_is_truncated(self):
        long_text = "x" * 1000
        inputs = [cycle("c1", "2026-09-01T00:00:00Z", f"TREE venue/x [open] {long_text}")]
        node = research_tree_summary(inputs)["nodes"][0]
        self.assertEqual(len(node["latest"]), 400)
        self.assertTrue(node["latest"].endswith("..."))

    def test_syntax_and_depth_root_are_reported(self):
        inputs = [
            cycle(
                "c1", "2026-09-01T00:00:00Z",
                "TREE venue/options/mechanics/early-assignment [open] note",
            ),
        ]
        result = research_tree_summary(inputs)
        self.assertEqual(result["syntax"], RESEARCH_TREE_SYNTAX)
        node = result["nodes"][0]
        self.assertEqual(node["root"], "venue")
        self.assertEqual(node["depth"], 4)

    def test_malformed_inputs_are_skipped_without_raising(self):
        result = research_tree_summary([
            {"findings": "not a list"},
            {"findings": [None, {"id": "x"}, {"statement": 5}]},
            "not even a mapping",
        ])
        self.assertEqual(result["node_count"], 0)


class WriteFeedbackIncludesResearchTreeTests(unittest.TestCase):
    def test_default_payload_carries_the_key(self):
        directory = pathlib.Path(
            tempfile.mkdtemp(prefix="research-tree-feedback-")
        )
        path = write_feedback(
            directory, accepted=[], refusals=[], skipped=[],
        )
        payload = json.loads(path.read_text(encoding="utf-8"))
        self.assertIn("research_tree", payload)
        self.assertEqual(payload["research_tree"]["syntax"], RESEARCH_TREE_SYNTAX)
        self.assertEqual(payload["research_tree"]["nodes"], [])

    def test_explicit_research_tree_summary_is_threaded_through(self):
        directory = pathlib.Path(
            tempfile.mkdtemp(prefix="research-tree-feedback-")
        )
        summary = research_tree_summary([
            cycle("c1", "2026-09-01T00:00:00Z", "TREE venue/x [open] note"),
        ])
        path = write_feedback(
            directory, accepted=[], refusals=[], skipped=[],
            research_tree=summary,
        )
        payload = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(payload["research_tree"]["node_count"], 1)
        self.assertEqual(payload["research_tree"]["nodes"][0]["path"], "venue/x")


class RefusedInputsExcludedAtTheLoaderTests(unittest.TestCase):
    """A refused cycle's TREE finding must never reach the projection: the
    loader determines acceptance from a causal cycle-receipt match, same as
    every other durable read model."""

    def test_refused_cycle_tree_finding_does_not_shape_the_tree(self):
        directory = pathlib.Path(tempfile.mkdtemp(prefix="research-tree-loader-"))
        inputs = directory / "host_input"
        inputs.mkdir()
        journal_path = directory / "journal.jsonl"

        accepted = full_cycle_input(
            cycle_id="cycle-accepted",
            as_of="2026-09-16T14:00:00Z",
            findings=[finding(
                "TREE venue/prediction-markets [exploring] accepted touch",
            )],
        )
        refused = full_cycle_input(
            cycle_id="cycle-refused",
            as_of="2026-09-16T14:05:00Z",
            findings=[finding(
                "TREE venue/prediction-markets [done] refused touch should"
                " vanish",
            )],
        )
        refused["decision"]["status"] = "nonsense"
        (inputs / "a-accepted.json").write_text(
            json.dumps(accepted), encoding="utf-8")
        (inputs / "z-refused.json").write_text(
            json.dumps(refused), encoding="utf-8")

        self.assertEqual(
            main(["--input-dir", str(inputs), "--journal", str(journal_path)]),
            1,
        )
        feedback = json.loads(
            (inputs / "FEEDBACK.json").read_text(encoding="utf-8"))
        tree = feedback["research_tree"]
        self.assertEqual(tree["node_count"], 1)
        node = tree["nodes"][0]
        self.assertEqual(node["path"], "venue/prediction-markets")
        self.assertEqual(node["status"], "exploring")
        self.assertEqual(node["latest"], "accepted touch")

    def test_load_all_accepted_inputs_sees_every_accepted_cycle(self):
        directory = pathlib.Path(tempfile.mkdtemp(prefix="research-tree-all-"))
        inputs = directory / "host_input"
        inputs.mkdir()
        journal_path = directory / "journal.jsonl"

        for index in range(25):
            data = full_cycle_input(
                cycle_id=f"cycle-{index:03d}",
                as_of=f"2026-09-{index + 1:02d}T00:00:00Z",
                findings=[finding(
                    f"TREE venue/node-{index:03d} [open] touch {index}",
                )],
            )
            (inputs / f"a-{index:03d}.json").write_text(
                json.dumps(data), encoding="utf-8")

        self.assertEqual(
            main(["--input-dir", str(inputs), "--journal", str(journal_path)]),
            0,
        )
        from .audit_store import AuditJournal

        journal = AuditJournal(journal_path)
        all_inputs = load_all_accepted_inputs(str(inputs), journal.read())
        # recent_reasoning/strategy_coverage only see the last 20 accepted
        # cycles; the research tree must see all 25.
        self.assertEqual(len(all_inputs), 25)


if __name__ == "__main__":
    unittest.main()
