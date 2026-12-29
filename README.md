# Rewind Test Manager

Run pytest and ReactOS guest tests in disposable QEMU workers. Each worker restores a clean snapshot before each case. Reports are files on disk. No database is required.

See the [guest client](guest/README.md) for the Python API and COM2 protocol, or the [script index](scripts/README.md) for command-line tools.

## Start here

Guest tests live in [reactos-rewind-tests](https://github.com/encodedpr/reactos-rewind-tests), pinned under `tests/`. Clone with `git clone --recurse-submodules https://github.com/encodedpr/rewind-test-manager.git`. In an existing checkout run `git submodule update --init` after updating Rewind. Keep private inputs outside the submodule.

Use Python 3.11+ and pytest 8+. From the repository root, list tests or check the host without booting a guest.

```sh
python -B -m pytest --collect-only -q
python -B -m pytest -q -p no:cacheprovider checks
```

For guest runs install QEMU with qemu-img and use an appropriate RosBE or MinGW toolchain. Build Debug `livecd`, `bootcd` and `modules/rostests/all` with `ENABLE_ROSTESTS=ON`. The OS and tests must match in revision and architecture.

Save your own `results/lab.toml`. Relative paths start at the repository root. One test-enabled build can supply both paths.

```toml
source = "../reactos"
stock = "../reactos/output-MinGW-i386"
tests = "../reactos/output-MinGW-i386"
cache = "results/cache"
results = "results"
settings = "results/vm.toml"
desktops = false
snapshot_policy = "golden" # Or "worker" for an independent boot per native worker.
# Paste iso and catalog from --stage-only here for the i386 run.
apps = "results/Apps"
media = "../ahk_tests/Media"
packages = "tests/packages.txt"
app_report = "results/app-requirements.json"
toolchain = ['C:\RosBE\i386\bin', 'C:\RosBE\bin']

[target.ros-amd64]
# Use a separate iso and catalog from the AMD64 staging step.
stock = "../reactos/output-MinGW-amd64"
tests = "../reactos/output-MinGW-amd64"
toolchain = ['C:\RosBE\amd64\bin', 'C:\RosBE\bin']

[target.w2k3]
desktop_iso = "results/windows/cd/ahk.iso"
installed = "results/windows/ws2003-run.toml"
```

Create `results/vm.toml` with a `[rostests]` table. Override [VM defaults](rostests.toml) such as `max_parallel = 4`, `memory_mb = 1024`, `cpus`, `qemu`, `qemu_img`, `compiler` and `native_dirs`. Set architecture-specific paths in the matching target profile or use PATH. AMD64 defaults to qemu64 and qemu-system-x86_64.

```sh
python -B scripts/run_all.py results/lab.toml --stage-only
python -B scripts/run_all.py results/lab.toml --target ros-amd64 --stage-only
# Copy the printed paths into the matching profile before running.
python -B scripts/run_all.py results/lab.toml
python -B scripts/run_all.py results/lab.toml --target ros-amd64
python -B scripts/run_all.py results/lab.toml --check-apps
python -B scripts/download_apps.py results/lab.toml
python -B scripts/run_all.py results/lab.toml --target w2k3
```

Runs skip targets without a readable, nonempty ISO. Staging refreshes the catalog and reuses unchanged media without starting guests. Set `iso` and `catalog` per ReactOS architecture. Add `desktop_iso` for Apps.

For native runs, `golden` saves one clean boot per target and build under `cache/snapshots`. Workers restore private copies before every case. Retries reuse it if the media, QEMU and VM settings still match. Override `snapshot_policy` inside a target table or in **Admin → VM targets** for managed jobs.

ReactOS uses FAT32. AMD64 runs the native tests supplied by the build and eight Rewind networking probes. The summary lists blocked modules separately. MinGW AMD64 omits kmtests, and Apps and the private live lab require i386. Server 2003 runs the installed App cases on a verified private snapshot and accepts NTFS. Use a prepared `[installed]` profile with `target = "ws2003"`, pinned raw disk, startup sequence and the `[desktop.baseline]` printed by [prepare_desktop.py](scripts/prepare_desktop.py). Keep the CD, snapshot and isolation proof together.

## Add tests by directory

Put pytest files under `tests/test_*.py` or matching guest executables under [tests/rostests](tests/rostests/). The runner discovers build outputs, checks cached media and rebuilds changed inputs. Never execute guest tests on the host.

On the [managed worker](deploy/README.md), full ReactOS i386 jobs include Python Apps by default. Open **Settings → VM targets → Test modules and suites** to set each target's defaults. Expand a module to change individual suites. In **Jobs**, choose **Choose modules and suites** to narrow one run. Disabled suites stay locked until the target is edited. Local `run_all.py --profile` uses the same settings. In history, **Only changed results** hides unchanged tests and timing-only differences. Assertion deltas remain visible even when the test outcome stays the same.

For local i386 Apps, set `desktops = true` and supply `installed` and `live` preparation profiles without a baseline. Set package, fixture program and service overrides under `[suite."7-Zip/9.20"]` or the appropriate [suite name](tests/plugins/applications/catalog.json). Keep passwords in the environment. `--check-apps` lists missing inputs. The downloader verifies SHA-256, leaves existing files alone and exits nonzero for incomplete lists. Entries with dashes need manual verification. Use a dedicated Apps folder. Every file in it goes on the CD.

Router tests require a dedicated isolated `VMTEST_TARGETS` file and explicit `VMTEST_TARGET`. Installer tests can overwrite a disposable disk. Keep those targets separate from installed desktops.

## Live regressions

New i386 builds include `rewind_network.exe` in the normal native pool. The eight ConnectEx and UDP checks use guest loopback with no NIC. See **Networking** in the report. The suite follows **Other native** and its target or job override. Existing CDs keep their original catalog until repacked.

On Skynet, full i386 jobs also run the private Linux QEMU lab when installed. Under **Settings → Test modules and suites → Live regressions**, select kernel, links, native, performance, platform or services. Job overrides respect target locks. Missing functions or services in a stock build appear as skipped with their prerequisite. The lab uses isolated Ethernet peers and a separate disposable guest for each workload. The live suites share the configured worker pool. Cases sharing a fixture use the same boot and each guest counts toward the VM limit. See [Linux lab setup](deploy/README.md#linux-guest-regressions).

For an external lab with a trusted `vmtests/` suite, add `live_config = "../../router-private/live.toml"` under `[networking]` below. Run `python -B scripts/run_all.py results/networking.local.toml --networking-live` explicitly. Use `--live-filter native_batch` for a single pytest selection. This gives the suite a private, empty evidence directory and writes separate `live-networking-*/summary.html` and JSON reports. The external suite owns VM admission, isolation and cleanup. Keep its paths and evidence private.

## Local lab replay

Use a trusted external pytest checkout and a separate private evidence directory. For sibling checkouts, create `results/networking.local.toml` with these paths relative to the config file.

```toml
[networking]
suite = "../../reactos-router-tests"
replay = "../../router-private/replay"
```

```powershell
python -B scripts/run_all.py results/networking.local.toml --networking-replay
python -B scripts/run_all.py results/networking.local.toml --networking-replay --router-source ../reactos-router --router-base HEAD
python -B scripts/run_all.py results/networking.local.toml --networking-replay --router-changed base/services/dnsd/service.c
```

With no comparison requested, the full offline suite runs. **Any code change runs every offline case**, including platform and performance checks. The DNS example above runs the same cases as the first command. A documentation-only change or an explicitly clean Git comparison runs infrastructure checks only.

Repeat `--router-changed` for multiple paths. The external suite combines them with any Git diff. For recurring jobs set `source`, `base` and `changed = ["path"]` in `[networking]`. Command-line options override corresponding config values. CLI source paths are relative to the working directory.

Replay forces `ROUTER_QA_LIVE=0`, excludes live service trials and runs offline checks including loopback and simulated peers. Open the printed `replay-networking-*/summary.html` for grouped results or `summary.json` for automation. The replay outcome describes the current validation. Original status and recorded metrics come from the saved experiment. Private evidence stays in place. Replay reports stay separate from fresh OS runs, comparisons and merged summaries.

## Read results

Open the printed `progress.html`, then `summary.html` or `summary.json`. Expand modules and suites for details, logs and App screenshots. Each COM1 log includes the boot output and messages for that test. On a ReactOS debugger stop Rewind requests a backtrace with `bt`. Use `index.html` to compare runs. Keep private reports, media and profiles out of Git. See [deployment](deploy/README.md) for managed workers.

App scenarios adapt work by Edijs Kolesnikovics and ReactOS contributors. [COPYING.LESSER](COPYING.LESSER) applies to components marked LGPL-2.1-or-later. No project-wide license has been selected.
