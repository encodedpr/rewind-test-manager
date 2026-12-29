# Optional private results service

Use a dedicated Linux account with Docker access, Git, systemd user services, Python 3.11 or newer and GNU envsubst. Keep reports, source repositories, credentials and media out of the public source tree. Anyone who can push a branch to the monitored repository can trigger a build. Use a trusted repository and an isolated build host.

## Layout

Initialize the pinned `tests/` submodule with `git submodule update --init` before packaging. From the Rewind checkout run `python -B scripts/index_test_sources.py public-tests.json` and install that generated index at `status/public-tests.json`. It contains published paths, file hashes, revision IDs and entry lines. The worker matches the job manifest and reads the exact ReactOS commit from the local Git mirror. The viewer uses the resulting per-job index without accessing Git. Keep private suites out of the index.

Signed `reactos-router` receipts enable ROSAPPS and ROUTER_SERVICES alongside ROSTESTS on either architecture. Other branches keep the stock build options.

Choose an absolute disk-backed deployment directory and export it as `VMTEST_ROOT`. Install the files listed in `deploy/source-files.txt` from one reviewed checkout into `$VMTEST_ROOT/ci`. Keep the build recipes there and link them from `build/`, which also holds private jobs and logs. Follow the [builder instructions](build/README.md). The worker expects a bare object database named `reactos.git` in the deployment directory and fetches the signed push revision from the configured GitHub repository.

From the deployment directory, create the private directories before launching Compose.

```sh
umask 077
mkdir -p ci/results queue status tmp logs build settings web/auth
for file in build.sh check.sh Dockerfile gcc12.cmake README.md; do
    ln -s "../ci/deploy/build/$file" "build/$file"
done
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
for file in build.sh check.sh Dockerfile gcc12.cmake README.md; do
    test "build/$file" -ef "ci/deploy/build/$file"
done
mv status/installed.sha256.new status/installed.sha256
```

Each test job verifies the installed files against this manifest and uses a read-only copy under its own temporary directory for pytest and the final merge. A viewer deployment cannot change that copy. Cleanup removes it with the scratch disks. The job's `status/<job>.source.sha256` records the files used. Use the build log for compiler output and **Wall time** for elapsed processing.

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

The nginx template uses separate per-IP request limits for the dashboard and webhook. Keep the zone declarations at HTTP scope. The viewer allows only the bundled scripts and known archived report scripts through its Content Security Policy. When changing report scripts, check saved pages against the new policy.

Register a JSON push webhook at `https://<domain>/hooks/github` with TLS verification enabled and the trimmed webhook secret. Only this POST endpoint bypasses the dashboard login. The viewer verifies the GitHub SHA-256 signature and the configured repository. A successful ping returns 204. Branch pushes return 202 when queued. Tags, deletions and repeated deliveries are ignored.

The single worker saves one receipt in `queue/` per signed payload digest. Stage and log files use the same digest in `status/` and `logs/`. Verify that no job is running before moving a stale status marker aside for a retry. The worker validates the packed revision and image digest. It runs native tests, enabled Python Apps and private host checks with container networking disabled and no guest NICs. Review skipped cases and each batch's `stage.json` for coverage.

**Test modules and suites** under **Settings → VM targets** controls automatic pushes, new default jobs and local `run_all.py --profile` runs. Expand Wine tests, API tests, Kernel tests, Other native tests or Applications to change individual suites. Search matches suite names. Bulk buttons apply to all suites, including those hidden by the search. New suites inherit the module setting. Target settings store module switches and only the individual exceptions under `tests`. Existing Apps choices migrate on load. For automatic AMD64 runs, build the dual-compiler image from [the builder recipe](build/README.md), enable `ros-amd64` and choose it under **Automatic builds**. AMD64 runs all selected native suites including Rewind networking probes. Reports list selected Apps and live regressions as blocked because their media requires i386. Kernel tests are blocked when the build omits kmtest and its driver. Server 2003 uses installed Apps in its manual workflow.

The managed worker checks host capacity before each guest launch through a per-job Unix socket. Native cases start with the first ready guest. More guests join the queue as slots free up, up to the configured maximum. The container needs neither host PID access nor the Docker socket. A running job keeps its frozen runner until completion.

**Python Apps** defaults on for managed ReactOS i386 profiles. Full runs stage a separate matching LiveCD with writable FAT32 folders. Apps run after native cases under the same VM limit. Golden mode caches a separate desktop snapshot keyed by the media and VM settings.

Keep verified installers in `private/Apps`, fixtures in `private/Media` and optional `[desktop]` and `[suite]` overrides in `private/apps.toml` under the deployment root. Override these paths with `VMTEST_APPS_DIR`, `VMTEST_MEDIA_DIR` and `VMTEST_APP_PROFILE` within `private/`. Use a dedicated fixture directory. Only matching SHA-256 entries from `ci/tests/packages.txt` are packaged as installers. Missing prerequisites appear as skipped cases. No results are sent to GitHub.


## Settings

From the deployment root with the worker's environment, run `PYTHONPATH=ci/src python3 -B -m vmtest.admin` to set or rotate the separate password. Use a private terminal. The first setup seeds `settings/worker.json` from the service limits and `ci/rostests.toml`. Rotation preserves settings. Keep the verifier in `web/auth/admin.hash` outside source control and read-only in the viewer. Run the worker timer to publish its non-secret profile to `status/runtime.json`.

Open **Settings** from Test runs or Workers over HTTPS. Enter the password to inspect settings and logs, then enter it again to save. Lock closes the editor. Existing flat settings are read as profiles and converted on the next save.

- **VM targets** supports eight named profiles. Add or edit a profile, enable it and choose one ReactOS profile for automatic builds. Pause leaves receipts queued. Removing a profile preserves media and snapshots. The default profile follows the worker architecture. Other profiles start disabled.
- **Build and source** selects an installed bare mirror for the trusted upstream and a disk-backed workspace under `build/jobs` or `build/jobs-name`. Provision additional mirrors under `mirrors/name.git`. Compile jobs defaults to the build CPU limit. Ninja stops after 12 failures by default. The image, network isolation and compiler scratch policy stay under service control.
- **Workers and timeouts** changes global resource limits and deadlines. Each native profile has its own vCPU count, RAM and FAT32 scratch size.
- **Server logs** shows the latest 20 jobs, filtered worker output, stage history and notification status at unlock or save. Each private file contributes its last 8 KiB after filtering. Files over 2 MiB are omitted. The viewer mounts the Rewind logs directory read-only.
- **Cleanup preview** lists revision directories by modification time after keeping the newest five by default. Saving a different count updates the preview. Queued revisions are protected, and active jobs suspend the preview. No files are deleted.

For a manual run with a named profile use `python -B scripts/run_all.py /path/to/lab.toml --deployment "$VMTEST_ROOT" --profile w2k3`. Server 2003 is manual only and keeps the hardware settings in its verified snapshot. The profile must be enabled and have matching private media in the lab file. Legacy standalone `--target` commands use their own lab configuration.

The worker reads settings once per job. The editable values take precedence over environment defaults. The packager and isolated runner read the same private native profile. Prepared media must already match guest timeouts.

Each ReactOS profile defaults to **Golden**. The runner verifies its saved boot under `snapshots/<profile>/<arch>/<commit>/` using the actual ISO, QEMU and disk hashes, VM configuration and boot log. Keep that tree private and disk-backed. The build container cannot mount it. Workers always restore separate writable copies. **Per worker** uses independent boots with no persistent native cache. The Workers page records which mode ran and whether the baseline was reused.

A successful compile records the revision, architecture, builder image and recipe fingerprint. A repeat job can reuse that output and regenerate the dispatch ISO with stable timestamps. Cleanup still removes ISOs and disposable disks on success, cancellation and recovery. Retain space for one QCOW2 per cached build and profile. For standalone `run_isolated.py`, pass `--snapshot-cache` with a private writable directory reserved for the target and revision.

### Jobs

Unlock **Settings → Jobs**. Choose an action, review the selection, then confirm with the admin password. Actions use saved profiles. Saving settings never starts a job. **Refresh jobs** updates the list and logs. **Open job** follows the queue and worker status.

- **Start job** uses a commit from an existing signed push and one enabled ReactOS profile. **Target defaults** follows the saved selection. Use **Choose modules and suites** to narrow one job, or **Python Apps only** for enabled desktop suites. Locked suites require a target edit. For individual native cases, choose **Select native suites or individual tests**, filter by executable or case, and check cases or use **Select matches**. Clearing the filter preserves selections. Without a matching catalog, first run the full build. Under **VM targets**, choose Server 2003, XP SP3 or Windows 7 x86 to save Wine, API and installed App selections. These profiles remain disabled on the server. They need verified media and a compatible Windows runner. The separate local Server 2003 workflow runs installed Apps only.
- **Retry job** creates a new receipt for the same commit, target profile and selection. Resource limits and test deadlines come from the saved profile at job start. The worker records the selection in the job profile and stage metadata. Retries reuse the saved selection. If the target now locks a selected suite, start a new job with the current defaults or edit the target. Jobs without recorded selections fall back to the current profile. Historical automatic jobs from before named profiles use the original i386 profile.
- **Rerun failed tests** selects failed native and App cases from matching reports for that job, architecture and revision. Skipped tests and private host checks are excluded. The runner checks requested IDs against the native catalog or collected Python tests.
- **Move up** and **Move down** change the execution order of waiting jobs. The worker checks priorities again between jobs. New pushes join behind the ordered jobs.
- **Delete past run** lists completed global reports. Review the report and confirm permanent deletion. The worker removes the batch, its exclusive sessions, job records, logs, compiled output and snapshots when idle. Shared runs and active work are protected. The viewer keeps a read-only results mount.
- **Stop job** marks only the chosen receipt. The worker handles queued cancellation on its next poll, including while paused. During fetch, build and testing it checks once per second and stops the job's process group and labeled containers. The normal cleanup path removes its temporary media and scratch files. Completed evidence remains available.

Administrator requests use the same authenticated POST as settings. The viewer can write queue receipts, priority order, cancellation markers and confirmed deletion requests. The worker owns process control. Keep the worker's Docker socket and private configuration outside the viewer.

`GET /admin/` serves the sign-in form when enabled. `POST /admin/settings` requires the admin password in JSON and the custom request header on every read or save. Keep the dedicated rate limit. The default nginx template also requires the dashboard login. On installations with public read-only reports, preserve their existing public GET policy and omit the nginx Basic login on this POST route so the viewer handles the separate admin login. Keep the webhook and report method restrictions intact.

### Job completion webhook

Delivery starts off. Provision `web/notify.json` at the deployment root with mode 0600, owned by the worker. Use an approved HTTPS URL and a separate random signing secret of at least 32 bytes. Keep the file outside the viewer mounts and Git. The worker timer refreshes availability. Reopen Settings and choose **Failures only** or **Every completed job**.

```json
{"url":"https://receiver.example/rewind","secret":"<separate random signing secret>"}
```

The worker sends one POST after cleanup for a completed or failed job. The body includes `event` (`job.finished`), `job`, `repository`, `commit`, `profile`, `stage`, `failed`, `path` and `utc`. Verify `X-Rewind-Signature` against `sha256=` followed by the lowercase HMAC-SHA256 hex digest of the raw body with the UTF-8 secret. Deduplicate by job ID. The worker uses a five-second socket timeout, follows no redirects and records delivery separately from test status. Delivery is best effort, with no replay after a worker crash.

## Managed run lifecycle

The worker runs as a single systemd oneshot. A prepared job uses a local record under `status/manual/` with the same repository, branch, revision and received timestamp fields as a signed receipt. Use a fresh 64-character lowercase hexadecimal job ID and the existing build directory for the exact revision. This path bypasses fetching and building. Never put manual records in the webhook queue.

The worker labels each build and test container with the job ID. It removes those containers, the generated CD directory, output ISOs, transient VM disks and scratch space on exit. The next service invocation recovers the active marker if interrupted. The next build regenerates media. Keep private installation media outside the managed jobs directory.

## Build history

The worker records compiler and packaging output, including standard error, in `status/<job-id>.build.log`. The authenticated Build log link streams that file as plain text. Fetch, host and test runner logs remain private. Keep credentials out of build output.

**Queue wait** spans receipt to job start. **Wall time** spans the first job stage to completion. **Total work** adds the current build once to the sum of completed guest case times. Parallel cases overlap, so work may exceed wall time. This measure excludes host tests and previously built media. Live guest times are provisional until the summary is published. For a prepared job, verify the ISO digest and revision before attaching its build log. Store the matching `sha` and an `attempts` array in `status/<job-id>.build.json`. Each attempt records UTC `started` and `ended` timestamps and its `outcome`. Only the recorded intervals contribute to reused build time. Idle gaps between attempts are excluded.

### Retry failed native tests

Use `--failed-from /ci/results/<run>/summary.json` with `scripts/run_isolated.py`
inside the test container. Provide the matching ISO, catalog, revision and worker
limit as for a full run. A retry excludes host checks and refuses a different
revision or architecture. The global summary contains just the retried cases.

Set `slow_cases` in `rostests.toml` to exact `executable.exe:test` names.
The guest and host use `slow_guest_timeout_s` and `slow_case_timeout_s` for
those cases. Repack the test CD after changing the selection or guest timeout.

## Linux guest regressions

Skynet uses `private/vmtests` under the deployment root. Set `VMTEST_LAB_DIR` to another directory under `private` if needed. A managed i386 full run adds this stage after native and App tests. A specific native selection, failed-node retry, Apps-only run or amd64 job leaves it out. Existing explicit job selections keep their original scope.

The bundle contains two read-only trees. Stage the external project's `pyproject.toml`, `routerqa/__init__.py`, `routerqa/live/*.py`, `vmtests/*.py` and guest C sources, headers and `freeldr.ini` in `suite/`. Keep only approved guest fixtures and digest records in `inputs/`, preserving relative paths from the lab workspace. Keep replay, OS images, credentials and original run evidence out of both directories. From a reviewed staging directory create the manifests with:

```sh
for tree in suite inputs; do
  find "$tree" -type f -print0 | LC_ALL=C sort -z | xargs -0 sha256sum > "$tree.sha256"
  sha256sum -c --quiet "$tree.sha256"
done
```

The worker verifies both manifests before mounting the trees. It passes the job's exact output directory, commit and selected suites to pytest. Scratch media stays under the job work directory. The Linux launcher requires the host admission socket and checks QEMU and VirtualBox inventory under the launch lock. All live suites share the configured VM budget (10 on Skynet) and a 12 GiB combined guest RAM ceiling. Each independent boot gets private media and a numbered lab worker. A multi-guest fixture reserves its full topology in the scheduler. Smaller workloads fill remaining slots. The host checks actual guest capacity at each launch. The standalone Windows limit is unchanged. All guest NICs terminate at loopback peers in a network-disabled container. Build tools come from the existing i386 builder and the selected ReactOS output tree.

Open **Live regressions** in the module controls to limit a job to one workload family. Reports use each test's module and suite. Kernel and socket fixture measurements remain separate from the original rostests assertion totals. The service cases require an OS build with both `dhcpd.exe` and `dnsd.exe`. The stock build can still run the IP forwarding and socket tests.
