import hashlib
import hmac
import json
import secrets
import threading
from http.client import HTTPConnection

import pytest

from vmtest.results_server import make_server


@pytest.mark.parametrize("repository", [None, "missing-owner", "a/../b", "a/<script>"])
def test_webhook_requires_one_valid_repository(tmp_path, repository):
    with pytest.raises(ValueError, match="repository"):
        make_server(tmp_path, 0, queue=tmp_path, key=secrets.token_bytes(32), repository=repository)


def test_signed_push(tmp_path):
    key = secrets.token_bytes(32)
    queue = tmp_path / "queue"
    queue.mkdir()
    with make_server(tmp_path, 0, queue=queue, key=key, repository="sample/testing-os") as server:
        def deliver(ref="refs/heads/router/main", repo="sample/testing-os", secret=key,
                    event="push", deleted=False):
            body = json.dumps(dict(repository=dict(full_name=repo), ref=ref, deleted=deleted,
                                   after="a" * 40)).encode()
            sig = hmac.new(secret, body, hashlib.sha256).hexdigest()
            conn = HTTPConnection(*server.server_address, timeout=2)
            try:
                conn.request("POST", "/hooks/github", body, {
                    "X-Hub-Signature-256": "sha256=" + sig, "X-GitHub-Event": event,
                    "Content-Type": "application/json"})
                return conn.getresponse().status
            finally:
                conn.close()
        threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
        try:
            assert deliver(secret=b"wrong") == 403
            assert deliver(repo="other/reactos") == 403
            assert deliver(event="ping") == 204
            assert deliver(ref="refs/tags/v1") == 204
            assert deliver(deleted=True) == 204
            assert not list(queue.iterdir())
            assert deliver() == 202
            assert deliver() == 204
            assert deliver(ref="refs/heads/master") == 202
            assert len(list(queue.iterdir())) == 2
            conn = HTTPConnection(*server.server_address, timeout=2)
            try:
                conn.request("GET", "/")
                assert b"sample/testing-os" in conn.getresponse().read()
                conn.request("GET", "/api/jobs")
                jobs = json.loads(conn.getresponse().read())
                assert {job["branch"] for job in jobs} == {"master", "router/main"}
                assert all(job["stage"] == "Queued" for job in jobs)
                assert all(job["repository"] == "sample/testing-os" for job in jobs)
            finally:
                conn.close()
        finally:
            server.shutdown()
