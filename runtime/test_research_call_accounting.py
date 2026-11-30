from runtime.research_call_accounting import budget_from_brief, summarize


def call(identity, url="https://example.com/report", action="open", tool="Web"):
    return {
        "tool_call_id": identity, "tool": tool,
        "call": {"action": action, "arguments": {}},
        "provenance": {"web_sources": [{"url": url}]},
    }


def test_same_document_pages_are_one_unit_not_one_publisher():
    result = summarize({"research": [{"tool_calls": [
        call("first", "https://example.com/report?page=1"),
        call("second", "https://example.com/report?page=2#section"),
        call("third", "https://example.com/other-report"),
    ]}], "research_call_count": 2}, 20)
    assert result["evidenced_tool_calls"] == 3
    assert result["evidenced_lookup_units"] == 2
    assert result["warnings"] == []


def test_duplicate_references_and_local_builds_are_not_more_research():
    source = call("same")
    result = summarize({
        "market_scout_report": {"tool_calls": [source]},
        "research": [{"tool_calls": [source, call("build", tool="Code runtime")]}],
    }, 20)
    assert result["evidenced_tool_calls"] == 1
    assert result["evidenced_lookup_units"] == 1


def test_compact_semantic_calls_use_their_top_level_source_fields():
    calls = [
        call("first", "https://example.com/report?page=1"),
        call("second", "https://example.com/report?page=2"),
    ]
    for row in calls:
        row.update(row.pop("provenance"))
        row["action"] = row.pop("call")["action"]
    result = summarize({"research": [{"tool_calls": calls}]}, 20)
    assert result["evidenced_tool_calls"] == 2
    assert result["evidenced_lookup_units"] == 1


def test_searches_count_individually_and_mismatch_is_warning_only():
    result = summarize({"research": [{"tool_calls": [
        call(f"search-{index}", action="search") for index in range(21)
    ]}], "research_call_count": 19}, 20)
    assert result["evidenced_lookup_units"] == 21
    assert result["warning_only"] is True
    assert result["warnings"] == [
        "reported_research_call_count_differs_from_evidence",
        "evidenced_research_budget_exceeded",
    ]
    assert "lower bound" in result["what_this_means"]


def test_missing_ids_and_invalid_parts_never_certify_full_session_count():
    result = summarize({"research": [
        {"tool_calls": [{"tool": "Web"}, call("bad-url", "http://[")]},
        {"tool_calls": 42},
    ], "research_call_count": "untracked"}, None)
    assert result["evidenced_tool_calls"] == 1
    assert "unidentified_calls_not_counted" in result["warnings"]
    assert "reported_research_call_count_invalid" in result["warnings"]


def test_budget_comes_from_the_brief_not_a_new_admission_threshold(tmp_path):
    brief = tmp_path / "host-task.md"
    brief.write_text("At most 20 research calls. Other constraints stay intact.")
    assert budget_from_brief(brief) == 20
    brief.write_text("At most 25 research calls.")
    assert budget_from_brief(brief) == 25
    brief.write_text("<=20 research calls; stage on decision.")
    assert budget_from_brief(brief) == 20
