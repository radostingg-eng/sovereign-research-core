import copy

from runtime.feedback_diet import host_feedback
from runtime.host_read_guard import audit_locator, hide_audit_locators
from runtime.next_run_diet import host_file


def test_read_projections_hide_audit_paths_without_erasing_citations():
    value = {
        "sources": [
            {"path": "audit/thesis.jsonl", "record_id": "thesis:synthetic"},
            {"path": "theses/XYZ.md"},
            {"url": "https://github.com/example-owner/example-profile/blob/main/audit/log.jsonl"},
        ],
        "guidance": "Journal IDs are citations only; never open the audit directory.",
    }
    original = copy.deepcopy(value)
    result, warnings = hide_audit_locators(value)
    assert result["sources"][0] == {"path": None, "record_id": "thesis:synthetic"}
    assert result["sources"][1]["path"] == "theses/XYZ.md"
    assert result["sources"][2]["url"] is None
    assert len(warnings) == 2
    assert value == original


def test_locator_classification_is_directory_specific_not_a_word_ban():
    for path in (
        "../audit/records.jsonl", "/Users/Some One/audit/log.jsonl",
        r"audit\history.jsonl", r"C:\repo\audit\history.jsonl",
        "file:///app/%61udit/log.jsonl",
    ):
        assert audit_locator(path)
    for citation in (
        "stage:learning_audit", "thesis:synthetic", "docs/AUDIT_GRAPH.md",
        "https://example.com/audit/financial-report", "Never read audit/.",
        # A repository or owner named audit is a citation, not the journal.
        "https://github.com/audit/tools/blob/main/README.md",
        "https://api.github.com/repos/example-owner/audit/contents/README.md",
    ):
        assert not audit_locator(citation)
    for locator in (
        "https://github.com/any-owner/any-profile/blob/main/audit/log.jsonl",
        "https://raw.githubusercontent.com/any-owner/any-profile/main/audit/x.jsonl",
        "https://api.github.com/repos/any-owner/any-profile/contents/audit/x.jsonl",
    ):
        assert audit_locator(locator)


def test_host_feedback_guard_is_published_and_idempotent():
    result = host_feedback({"extra_read": {"path": "audit/log.jsonl"}})
    assert result["extra_read"]["path"] is None
    assert result["host_read_warnings"] == ["blocked_audit_read:/extra_read/path"]
    assert host_feedback(result) == result


def test_next_run_guards_pending_read_paths_without_changing_the_input():
    order = {"pending_staged_candidates": [
        {"path": "audit/unsafe.json", "cycle_id": "cycle-synthetic"},
    ]}
    original = copy.deepcopy(order)
    result = host_file(order)
    assert result["pending_staged_candidates"][0]["path"] is None
    safe = copy.deepcopy(order)
    safe["pending_staged_candidates"][0]["path"] = "theses/safe.json"
    expected = host_file(safe)
    expected["pending_staged_candidates"][0]["path"] = None
    assert result == expected
    assert order == original
    assert host_file(result) == result
