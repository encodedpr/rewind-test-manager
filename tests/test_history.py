"""Compare only completed, equivalent local pytest sessions."""

import json

import pytest

from vmtest.history import compare_runs


def summary(second, *outcomes, target="host", **fields):
    cases = [dict(nodeid=f"tests/test_example.py::test_{i}", target=target, outcome=outcome)
             for i, outcome in enumerate(outcomes)]
    return {"started_utc": f"2026-12-26T12:00:{second:02d}+00:00",
            "cases": cases, "collection_errors": [], **fields}


def save(root, name, data):
    folder = root / name
    folder.mkdir()
    (folder / "summary.json").write_text(json.dumps(data), encoding="utf-8")
    return folder


def test_transitions_ignore_case_order_and_do_not_modify_history(tmp_path):
    old = summary(1, "passed", "passed", "error", "failed", "skipped", "passed",
                  "failed", "xfailed", "xpassed", "passed")
    old["cases"].reverse()
    folder = save(tmp_path, "run-before", old)
    now = summary(2, "failed", "error", "passed", "passed", "passed", "skipped",
                  "error", "xfailed", "passed", "passed")
    current = save(tmp_path, "run-now", now)
    ids = [row["nodeid"] for row in now["cases"]]
    assert compare_runs(current, now) == {
        "previous": "run-before", "regressions": ids[:2], "recoveries": ids[2:4],
        "unchanged": 2, "other_changes": 4,
    }
    assert json.loads((folder / "summary.json").read_text()) == old


def test_most_recent_earlier_matching_selection(tmp_path):
    save(tmp_path, "run-zz", summary(1, "passed", target="ws2003"))
    save(tmp_path, "run-aa", summary(2, "failed", target="ws2003"))
    save(tmp_path, "run-reactos", summary(3, "passed", target="reactos"))
    save(tmp_path, "run-host", summary(4, "passed"))
    save(tmp_path, "run-extra", summary(5, "passed", "passed", target="ws2003"))
    save(tmp_path, "run-future", summary(8, "passed", target="ws2003"))
    now = summary(6, "passed", target="ws2003")
    current = save(tmp_path, "run-now", summary(5, "passed", target="ws2003"))
    result = compare_runs(current, now)
    assert result["previous"] == "run-aa"
    assert result["recoveries"] == [now["cases"][0]["nodeid"]]


@pytest.mark.parametrize("invalid", [
    summary(1, "passed", collection_errors=["collection.txt"]),
    summary(1, "skipped"), summary(1, "not_run"), summary(1, "invalid"), summary(1),
    summary(1, "passed", replay=True), summary(1, "passed", mode="replay"),
    summary(1, "passed", status="incomplete"), summary(1, "passed", exit_code=2),
    summary(1, "passed", started_utc="bad timestamp"),
    summary(1, "passed", cases=[None]), summary(1, "passed", target=[]),
    summary(1, "passed", cases=summary(1, "passed")["cases"] * 2),
    None, [], {},
])
def test_invalid_run_on_either_side_is_ignored(tmp_path, invalid):
    old = save(tmp_path, "run-old", invalid)
    current = save(tmp_path, "run-now", summary(2, "passed"))
    assert compare_runs(current, summary(2, "passed")) is None
    (old / "summary.json").write_text(json.dumps(summary(0, "passed")))
    assert compare_runs(current, invalid) is None


def test_skip_unsafe_paths_and_partial_json(tmp_path):
    save(tmp_path, "run-unsafe [link]", summary(1, "passed"))
    unrelated = save(tmp_path, "replay-history", summary(2, "passed"))
    partial = save(tmp_path, "run-partial", {})
    (partial / "summary.json").write_bytes(b'{"incomplete":')
    linked = tmp_path / "run-linked"
    linked.mkdir()
    (linked / "summary.json").hardlink_to(unrelated / "summary.json")
    current = tmp_path / "run-now"
    current.mkdir()
    assert compare_runs(current, summary(4, "failed")) is None
