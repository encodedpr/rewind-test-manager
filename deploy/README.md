# Optional private results service

Use a dedicated Linux account with Docker access, Git, systemd user services, Python 3.11 or newer and GNU envsubst. Keep reports, source repositories, credentials and media out of the public source tree. Anyone who can push a branch to the monitored repository can trigger a build. Use a trusted repository and an isolated build host.

## Layout

Choose an absolute disk-backed deployment directory and export it as `VMTEST_ROOT`. Use a fresh source-only copy of the harness at `$VMTEST_ROOT/ci`. Copy `ci/deploy/build` to `$VMTEST_ROOT/build` and follow the [builder instructions](build/README.md). The worker expects a bare object database named `reactos.git` in the deployment directory and fetches the signed push revision from the configured GitHub repository.

From the deployment directory, create the private directories before launching Compose.

```sh
umask 077
mkdir -p ci/results queue status tmp logs
git init --bare reactos.git
export VMTEST_UID="$(id -u)" VMTEST_GID="$(id -g)"
export VMTEST_PORT="${VMTEST_PORT:-8765}"
```

Before enabling the worker, create the runner manifest from the reviewed source checkout. Set `SOURCE` to that checkout and run these commands from the deployment root after installing the listed files. Repeat after each source deployment. Include new Python test files in `deploy/source-files.txt` before shipping them.

```sh
set -eu
test ! -e status/active
(cd "$SOURCE" && xargs -d '\n' sha256sum -- < deploy/source-files.txt) > status/installed.sha256.new
(cd ci && sha256sum --quiet -c ../status/installed.sha256.new)
mv status/installed.sha256.new status/installed.sha256
```

Each test job verifies the installed files against this manifest and uses a read-only copy under its own temporary directory for pytest and the final merge. A viewer deployment cannot change that copy. Cleanup removes it with the scratch disks. The job's `status/<job>.source.sha256` records the files used. Use the build log for compiler output and **Total work** for elapsed processing plus any reused build time.

Use the same non-root account for the worker and viewer. Set the following variables in the trusted host environment.

| Variable | Value |
| --- | --- |
| `VMTEST_REPOSITORY` | Exact GitHub `owner/repository` name of the OS source |
| `VMTEST_KEY_FILE` | Absolute path outside the harness to a high-entropy webhook secret file, at least 32 bytes after trimming |
| `VMTEST_DOMAIN` | Public DNS name without scheme, port or path |
| `VMTEST_TLS_CERT`, `VMTEST_TLS_KEY` | Absolute nginx certificate chain and private key paths |
| `VMTEST_HTPASSWD` | Absolute path to a protected nginx Basic authentication file |
| `VMTEST_ACME_ROOT` | Absolute ACME challenge webroot |

Keep secrets in the protected files. Use trusted template settings without whitespace or shell or nginx metacharacters. The worker needs a private `worker.env` file at the deployment root containing `VMTEST_REPOSITORY=owner/repository` with the same name. Use a separate root and webhook secret for each repository.

The optional worker settings are `VMTEST_ARCH` (i386 or amd64), `VMTEST_WORKERS` (1–99, default 4, limited by two-digit guest IDs), `VMTEST_BUILDER_IMAGE`, `VMTEST_BUILD_CPUS`, `VMTEST_COMPILER_TMP_GIB` (default 0, temporary compiler files only), `VMTEST_BUILD_MEMORY`, `VMTEST_TEST_CPUS`, `VMTEST_TEST_MEMORY` and `VMTEST_FREE_KIB` (minimum free disk space before compiling). Budget test container memory for the configured guests plus QEMU and pytest overhead. Set `VMTEST_VIEWER_MEMORY` in the Compose environment to change the viewer limit.

## Installation and verification

Render templates into the private deployment directory. Limit substitution to the named settings so nginx retains its request variables.

```sh
envsubst '$VMTEST_ROOT' < ci/deploy/reactos-push.service.in > reactos-push.service
envsubst '$VMTEST_DOMAIN $VMTEST_PORT $VMTEST_ACME_ROOT $VMTEST_TLS_CERT $VMTEST_TLS_KEY $VMTEST_HTPASSWD' < ci/deploy/reactos.conf.in > reactos.conf
docker compose -p reactos -f ci/deploy/compose.yaml config --quiet
docker compose -p reactos -f ci/deploy/compose.yaml up -d --build
curl -fsS "http://127.0.0.1:$VMTEST_PORT/api/jobs"
```

Install the rendered service and `ci/deploy/reactos-push.timer` as user units. Run `systemctl --user daemon-reload` and `systemctl --user enable --now reactos-push.timer`. Install the rendered site in nginx, check its configuration, then reload. Verify that anonymous HTTPS requests return 401 and authenticated requests can reach the dashboard.

Register a JSON push webhook at `https://<domain>/hooks/github` with TLS verification enabled and the trimmed webhook secret. Only this POST endpoint bypasses the dashboard login. The viewer verifies the GitHub SHA-256 signature and the configured repository. A successful ping returns 204. Branch pushes return 202 when queued. Tags, deletions and repeated deliveries are ignored.

The single worker saves one receipt in `queue/` per signed payload digest. Stage and log files use the same digest in `status/` and `logs/`. Verify that no job is running before moving a stale status marker aside for a retry. The worker validates the packed revision and image digest. It runs the visible native tests and host checks with container networking disabled and no guest NICs. Review skipped cases and each batch's `stage.json` for unavailable private desktop, installer and router tests. No results are sent to GitHub.


## Managed run lifecycle

The worker runs as a single systemd oneshot. A prepared job uses a local record under `status/manual/` with the same repository, branch, revision and received timestamp fields as a signed receipt. Use a fresh 64-character lowercase hexadecimal job ID and the existing build directory for the exact revision. This path bypasses fetching and building. Never put manual records in the webhook queue.

The worker labels each build and test container with the job ID. It removes those containers, the generated CD directory, output ISOs, transient VM disks and scratch space on exit. The next service invocation recovers the active marker if interrupted. The next build regenerates media. Keep private installation media outside the managed jobs directory.

## Build history

The worker records compiler and packaging output, including standard error, in `status/<job-id>.build.log`. The authenticated Build log link streams that file as plain text. Fetch, host and test runner logs remain private. Keep credentials out of build output.

Time taken measures the worker interval from the first stage to completion. Total work includes that interval plus any recorded build time for reused media. A build inside the worker interval is counted once. For a prepared job, verify the ISO digest and revision before attaching its build log. Store the matching `sha` and an `attempts` array in `status/<job-id>.build.json`. Each attempt records UTC `started` and `ended` timestamps and its `outcome`. Only the recorded intervals contribute to reused build time. Idle gaps between attempts are excluded.

### Retry failed native tests

Use `--failed-from /ci/results/<run>/summary.json` with `scripts/run_isolated.py`
inside the test container. Provide the matching ISO, catalog, revision and worker
limit as for a full run. A retry excludes host checks and refuses a different
revision or architecture. The global summary contains just the retried cases.

Set `slow_cases` in `rostests.toml` to exact `executable.exe:test` names.
The guest and host use `slow_guest_timeout_s` and `slow_case_timeout_s` for
those cases. Repack the test CD after changing the selection or guest timeout.
