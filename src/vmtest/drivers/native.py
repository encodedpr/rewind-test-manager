"""Classify one captured ReactOS Wine, API or kernel test case."""

import re


_SUMMARY = re.compile(
    rb"^([^:\r\n]+): ([0-9]{1,10}) tests executed \(([0-9]{1,10}) marked as todo, "
    rb"([0-9]{1,10}) (failures?)\), ([0-9]{1,10}) skipped\.\r{0,2}\n",
    re.MULTILINE,
)


def _assertions(match):
    executed, todo, failed, skipped = map(int, match.group(2, 3, 4, 6))
    passed = executed - todo - failed
    if passed < 0 or max(executed, skipped) > 0x7fffffff:
        return None
    # Wine uses "1 failure". KMT always prints "failures" with zero TODOs.
    if match[5] == b"failure" and failed != 1:
        return None
    if match[5] == b"failures" and failed == 1 and todo:
        return None
    return dict(executed=executed, passed=passed, failed=failed, todo=todo, skipped=skipped)


def _summaries(case_name, stdout):
    observed = []
    end = 0
    for match in _SUMMARY.finditer(stdout):
        counts = _assertions(match)
        if counts is not None:
            observed.append(dict(name=match[1].decode("utf-8", "replace"), assertions=counts))
            end = match.end()
    # Reject malformed or truncated siblings and output after a child summary.
    terminal = (observed and len(observed) == stdout.count(b" tests executed (")
                and all(s["name"] == case_name for s in observed)
                and not stdout[end:].strip() and observed[-1] not in observed[:-1])
    return observed, observed[-1]["assertions"] if terminal else None


def classify_native(case_name: str, stdout: bytes, exit_code: int | None, *,
                    complete: bool, timed_out: bool = False, debugger_stop: bool = False) -> dict:
    """Preserve observations separately from the single summary eligible for totals."""
    summaries, terminal = _summaries(case_name, stdout)
    warnings = []
    counts = None
    category = None
    if debugger_stop:
        outcome, detail = "failed", "ReactOS entered the kernel debugger before capture completed"
        category = "guest_debugger"
    elif timed_out:
        outcome, detail = "timeout", "Case deadline exceeded"
    elif not complete or exit_code is None:
        outcome, detail = "incomplete", "Missing capture completion or exit status"
    elif 0xc0000000 <= exit_code <= 0xffffffff:
        outcome, detail = "crash", f"Exception status 0x{exit_code:08x}"
    elif terminal is None:
        outcome, detail = "incomplete", "Missing, ambiguous or invalid native summary"
    else:
        failed = terminal["failed"]
        # Wine caps the process status at 255. KMT can return zero on failure.
        mismatch = exit_code != min(failed, 255)
        if mismatch:
            warnings.append(f"Exit code {exit_code} differs from the status expected for {failed} failures.")
        # A probe can print a failure without adding it to the native counter.
        messages = stdout.count(b"Test failed:")
        if messages > failed:
            warnings.append(f"Console contains {messages} failure messages. Final summary reports {failed}.")
        if len(summaries) > 1 and mismatch:
            outcome, detail = "incomplete", "Exit status cannot confirm the final summary"
        else:
            counts = terminal
            if failed:
                outcome, detail = "failed", "Native assertions failed"
                category = "assertion_failure"
            elif any(s["assertions"]["failed"] for s in summaries[:-1]):
                outcome, detail = "failed", "Earlier summary reported failed assertions"
                warnings.append("The final summary omits an earlier failure.")
                category = "earlier_failure"
            elif exit_code:
                outcome, detail = "failed", f"Process exited with code {exit_code}"
                category = "exit_failure"
            elif counts["executed"]:
                outcome, detail = "passed", "No assertion failures"
            elif counts["skipped"]:
                outcome, detail = "skipped", "All checks skipped"
            elif messages:
                outcome, detail = "incomplete", "Failure diagnostics without any counted checks"
            else:
                outcome, detail = "skipped", "Clean exit with no runtime checks"
                category = "no_checks"
    counted = bool(counts and (counts["executed"] or counts["skipped"]))
    return dict(outcome=outcome, category=category or outcome, assertions=counts, counted=counted,
                summaries=summaries, warnings=warnings, detail=detail)
