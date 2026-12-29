"""Source links use only pinned local Git objects, even in a dirty checkout."""
import subprocess

import pytest

from vmtest.source_links import annotate_sources


COMMIT = "a" * 40


def case(command, commit=COMMIT):
    return dict(native_selected=True, command=command, reactos_commit=commit)


@pytest.fixture
def checkout(monkeypatch):
    monkeypatch.delenv("VMTEST_BATCH", raising=False)
    def git(args, **kwargs):
        if "config" in args:
            return b"https://github.com/example/reactos.git\n"
        if "cat-file" in args:
            assert kwargs["input"] == f"{COMMIT}:modules/rostests/winetests/k/x.c\n".encode()
            source = b"/* test */\nok(0, \"failed\");\n"
            return f"{COMMIT} blob {len(source)}\n".encode() + source + b"\n"
        assert "grep" in args and "--no-lazy-fetch" in args
        if COMMIT not in args:
            raise subprocess.CalledProcessError(128, args)
        return "".join(f"{COMMIT}:modules/rostests/{s}\n" for s in (
            "apitests/sdk/CMakeLists.txt:11:add_executable(delayimp_${testname}_apitest delayimp.cpp)",
            "apitests/sdk/delayimp.cpp:414:START_TEST(delayimp_globalhook)",
            "apitests/ntdll/CMakeLists.txt:198:add_executable(ntdll_apitest testlist.c)",
            "apitests/ntdll/CMakeLists.txt:201:target_link_libraries(ntdll_apitest rtl_test_lib)",
            "apitests/rtl/CMakeLists.txt:19:add_library(rtl_test_lib",
            "apitests/rtl/i386/RtlUnwind.c:21:START_TEST(RtlUnwind)",
            "kmtests/rtl/RtlAvlTree.c:3:#define Test_RtlSplayTree Test_RtlAvlTree",
            "winetests/k/CMakeLists.txt:1:add_executable(k_winetest x.c)",
            "winetests/k/x.c:10:START_TEST(version)",
            "winetests/k/x.c:15:START_TEST(dup)",
            "winetests/k/x.c:20:START_TEST(dup)",
            "apitests/k/CMakeLists.txt:1:add_executable(k_apitest x.c)",
            "apitests/k/x.c:12:START_TEST(version)",
            "apitests/k/CMakeLists.txt:3:    tests.c)",
            "apitests/k/tests.c:14:START_TEST(remote)",
            "apitests/k/dll/api.c:16:START_TEST(remote)",
            "apitests/k/CMakeLists.txt:2:    ../crt/common.c",
            "apitests/crt/common.c:11:START_TEST(shared)",
            "kmtests/CMakeLists.txt:1:add_executable(kmtest x.c)",
            'kmtests/kmtest_drv/testlist.c:12:    { "RtlMemoryKM", Test_RtlMemory },',
            "kmtests/rtl/RtlMemory.c:15:START_TEST(RtlMemory)",
            "kmtests/CMakeLists.txt:2:    io/Example_user.c",
            "kmtests/CMakeLists.txt:3:    io/Example.c",
            'kmtests/kmtest/testlist.c:15:    { "Example", Test_Example },',
            "kmtests/io/Example_user.c:18:START_TEST(Example)",
            "kmtests/io/Example.c:25:START_TEST(Example)",
        )).encode()
    monkeypatch.setattr(subprocess, "check_output", git)


def test_pinned_function_per_target(checkout):
    rows = [case(cmd) for cmd in ("k_winetest.exe version", "k_apitest.exe version",
                                  "k_apitest.exe shared", "kmtest.exe RtlMemoryKM")]
    annotate_sources(rows)
    path = "modules/rostests/winetests/k/x.c"
    assert rows[0]["test_source"] == dict(
        path=path, line=10, function="START_TEST(version)",
        url=f"https://github.com/example/reactos/blob/{COMMIT}/{path}#L10")
    assert rows[1]["test_source"]["line"] == 12
    assert rows[2]["test_source"]["line"] == 11
    assert rows[3]["test_source"]["function"] == "START_TEST(RtlMemory)"


def test_generated_targets_linked_library_and_macro_alias(checkout):
    rows = [case(cmd) for cmd in ("delayimp_globalhook_apitest.exe delayimp_globalhook",
                                  "ntdll_apitest.exe RtlUnwind", "kmtest.exe RtlAvlTree")]
    annotate_sources(rows)
    assert [row["test_source"]["line"] for row in rows] == [414, 21, 3]


def test_no_guess_on_ambiguity_or_missing_revision(checkout):
    rows = [case("k_winetest.exe dup"), case("other.exe version"),
            case("k_winetest.exe version", "f" * 40),
            case("k_winetest.exe version", "--help"), {}]
    annotate_sources(rows)
    assert not any("test_source" in row for row in rows)


def test_ignore_malformed_metadata_and_untrusted_origin(checkout, monkeypatch):
    rows = [case("k_winetest.exe version", 123), case(["k_winetest.exe", "version"])]
    annotate_sources(rows)
    assert not any("test_source" in row for row in rows)

    def invalid(args, **kwargs):
        assert "config" in args
        return b"https://github.com/../reactos.git\n"

    monkeypatch.setattr(subprocess, "check_output", invalid)
    row = case("k_winetest.exe version")
    annotate_sources([row])
    assert "test_source" not in row


def test_missing_repository_never_breaks_reporting(tmp_path):
    row = case("k_winetest.exe version")
    annotate_sources([row], tmp_path / "absent")
    assert "test_source" not in row


def test_choose_wrapper_when_source_also_has_a_driver_or_dll(checkout):
    rows = [case("k_apitest.exe remote"), case("kmtest.exe Example")]
    annotate_sources(rows)
    assert [row["test_source"]["line"] for row in rows] == [14, 18]


def test_first_failure_requires_matching_committed_line_and_local_log(checkout, tmp_path):
    directory = tmp_path / "results" / "run-merged"
    directory.mkdir(parents=True)
    rows = []
    for i, message in enumerate(("x.c:2", "other.c:2", "x.c:200", "x.c:2")):
        log = f"../run-subset/evidence-{i:04d}/native/stdout.log"
        if i == 3:
            log = "../" + log
        path = directory / log
        path.parent.mkdir(parents=True)
        path.write_bytes(message.encode() + b": Test failed: mismatch\n")
        rows.append(dict(case("k_winetest.exe version"), raw_stdout=log, outcome="failed"))
    annotate_sources(rows, directory=directory)
    assert rows[0]["failure_source"]["line"] == 2
    assert rows[0]["failure_source"]["url"].endswith("/k/x.c#L2")
    assert not any("failure_source" in row for row in rows[1:])


def test_frozen_runner_links_only_matching_guest_cases(monkeypatch, tmp_path):
    import json
    from vmtest import source_links

    monkeypatch.setattr(source_links, "REPO_ROOT", tmp_path)
    monkeypatch.delenv("VMTEST_REACTOS_SOURCE", raising=False)
    monkeypatch.setenv("VMTEST_BATCH", "run-global-test")
    source = {"commit": COMMIT}
    (tmp_path / "test-sources.json").write_text(json.dumps({"test_case": source}))
    rows = [dict(nodeid="test_case[x]", reactos_commit=COMMIT),
            dict(nodeid="test_case", reactos_commit="b" * 40),
            dict(nodeid="test_case", target="host"), {}]
    annotate_sources(rows)
    assert [row.get("test_source") for row in rows] == [source, None, None, None]


def test_suite_links_match_published_bytes_and_revision():
    from vmtest.source_links import public_entries
    from vmtest.html_report import _source_link
    path = "test_router.py"
    digest = "e" * 64
    published = {"tests/" + path + ":" + digest: dict(repo="reactos-rewind-tests", path=path,
                 commit=COMMIT, lines={"test_interfaces": 75})}
    manifest = digest + "  tests/" + path
    links = public_entries(manifest, published)
    source = links["tests/test_router.py::test_interfaces"]
    row = dict(test_source=source, reactos_commit="b"*40)
    assert f"/reactos-rewind-tests/blob/{COMMIT}/test_router.py#L75" in _source_link(row, "test_source", "test")
    assert not public_entries(manifest.replace(digest, "c"*64), published)
    source["revision"] = "b"*40
    assert not _source_link(row, "test_source", "test")


def test_local_history_commit_titles(monkeypatch, tmp_path):
    from vmtest import source_links
    def git(repo, *args):
        if "config" in args:
            return b"https://github.com/example/reactos.git"
        assert COMMIT in args and "--bad" not in args
        return (COMMIT + " Sample subject").encode()
    monkeypatch.setenv("VMTEST_REACTOS_SOURCE", str(tmp_path))
    monkeypatch.setattr(source_links, "_git", git)
    rows = [dict(revision=COMMIT), dict(revision="--bad")]
    source_links.local_revisions(rows)
    assert rows[0]["subject"] == "Sample subject"
    assert rows[0]["commit_url"] == "https://github.com/example/reactos/commit/" + COMMIT
    assert rows[1] == dict(revision="--bad")
