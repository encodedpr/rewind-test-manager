import json
from datetime import datetime, timezone

from vmtest.report import RunSummary, write_reports


def test_pinned_source_and_review_in_reports(tmp_path, monkeypatch):
    from vmtest import source_links
    revision = "c" * 40
    url = f"https://github.com/example/reactos/blob/{revision}/modules/rostests/file.c#L23"
    def sources(rows, **kwargs):
        assert kwargs["directory"] == tmp_path
        rows[0]["test_source"] = dict(url=url, path="modules/rostests/file.c", line=23,
                                      function="START_TEST(example)")
        rows[1]["test_source"] = dict(url="javascript:bad", path="wrong", line=1, function="bad")
    monkeypatch.setattr(source_links, "annotate_sources", sources)
    rows = [dict(id=i, nodeid=f"test_file.py::test_{i}", suite="Functions", module="test_file.py",
                 test=f"test_{i}", outcome="failed", target="reactos", reactos_commit=revision,
                 duration_s=1, native_selected=True) for i in (1, 2)]
    rows[0]["review"] = dict(group="Guest stop", note="x < y", previous="../original/case-0001.html")
    data = RunSummary.summarize(rows, [], datetime.now(timezone.utc), 2, 1)
    write_reports(tmp_path, data)
    for name in ("case-0001.html", "summary.html"):
        page = (tmp_path / name).read_text(encoding="utf8")
        assert "Guest stop" in page
        if name == "summary.html":
            assert url not in page and 'href="case-0001.html">Details</a>' in page
        else:
            assert f'href="{url}"' in page
        assert "javascript:bad" not in page
    assert "x &lt; y" in (tmp_path / "case-0001.html").read_text(encoding="utf8")
    assert json.loads((tmp_path / "case-0001.json").read_text())["test_source"]["line"] == 23
