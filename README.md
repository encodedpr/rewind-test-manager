# Rewind Test Manager

Rewind runs native ReactOS tests and Python-driven guest scenarios, then combines their results with checks of the test manager itself. Use the **Test type** filter to separate guest behavior from Rewind's own checks.

## Quick start

Run commands from the repository root with Python 3.11 or newer and the dependencies in [pyproject.toml](pyproject.toml).

1. To list Python tests and the currently selected native catalog without starting a VM, run `python -B -m pytest --collect-only -q`. This step is optional. The collector uses the private catalog selected by `VMTEST_ROSTESTS_CATALOG`, then the bundled catalog if present. If neither is available, it starts with two smoke cases plus local drops.
2. For a full local run, [build the i386 targets and set up results/lab.toml](#stage-and-run-the-full-reactos-suite). Choose disposable FAT32 guests and set `max_parallel = 4` in the settings file. For a managed Linux job, use the [deployment guide](deploy/README.md).
3. Run `python -B scripts/run_all.py results/lab.toml`. This regenerates the native catalog, checks the staging cache and starts the selected tests. Use `--stage-only` to prepare and verify the images without starting the test batch.
4. Open the printed **Global progress** path. Active tests stay pinned above the table. Select a suite to expand it. On the managed viewer, a running native test opens its worker console. **Test time** sums completed cases, so parallel work can exceed elapsed time.
5. Open **Global summary** when the batch ends. Select a test type, module and suite, then **Details** for the test's output and available evidence. Use `summary.json` for automation or `results/index.html` for run comparisons.

### What gets counted

| Test type | Source and requirements |
| --- | --- |
| Wine tests, API tests, Kernel tests, Other native | Compiled i386 suites from the selected ReactOS build and any configured local drops. Only native tests with usable assertion summaries contribute to **Checks passed**. |
| Applications | All Python ports of the [AutoHotkey cases](https://github.com/reactos/ahk_tests). The desktop profiles, matching packages and private fixture inputs determine which can run. |
| CORE regressions, Router | Guest networking scenarios, including CORE cases in the DHCP suite. Use the [router instructions](#isolated-router-tests) with a verified isolated target. |
| Installation, Guest integration | Guest checks that require their own compatible target or fixture. Installer tests require explicit disposable target selection. |
| Rewind unit, Rewind integration | Host checks of the harness, viewer, packaging and peer implementations. A passing host check does not establish guest behavior. |

The managed isolated job runs native suites and host checks. It collects the guest scenarios too. A skipped test has a reason on its case page and contributes no pass. The full local runner uses separate desktop profiles. Router and installer runs require separate explicit target selection. In JSON, `test_kinds` gives outcome totals per type and `cases[].test_kind` gives each case's type. The original pytest node IDs remain available for reruns.

See the [roadmap](ROADMAP.md) and [implementation plan](PLAN.md) for remaining work.

## Discover tests safely

Use Python 3.11 or newer with pytest as specified in [pyproject.toml](pyproject.toml). From the repository root, list tests and run the offline host checks. Neither command starts a VM or needs vision packages.

```bash
python -m pytest --collect-only -q
python -m pytest -q tests/test_host.py tests/test_desktop.py tests/test_helpers.py tests/test_observer.py tests/test_capture.py tests/test_summary.py tests/test_evidence.py tests/test_history.py tests/test_native.py tests/test_pool.py tests/test_slots.py tests/test_applications.py tests/test_apps_a.py tests/test_apps_b.py
```

| Test module | Cases | What a pass demonstrates |
| --- | ---: | --- |
| [LiveCD](tests/test_livedcd_wizard.py) | 1 | The language dialog advances to the Run or Install menu. |
| [ReactOS setup](tests/test_install_wizard.py) | 1 | The guest shows the FAT32 selection, the expected installation summary and active file copying. |
| [Windows setup](tests/test_windows_smoke.py) | 3 | The selected installer shows page-specific prompts, including the Server 2003 setup and recovery choices. |
| [Router](tests/test_router.py) | Per target | A single boot checks packet behavior without capturing the display. |
| [Desktop](tests/test_ahk.py) | 179 | Python checks application installation, controls, files, rendering and clipboard behavior in a fresh guest. |
| [rostests](tests/test_rostests.py) | Per build | Each selected native case returns a complete assertion summary and process status. |

A successful collection starts no guests. The operating system installer checks end before a full installation. Application installation cases use a separate, disposable ReactOS desktop.

**No reference images are required.** The [installer reader](src/vmtest/drivers/setup.py) uses English EasyOCR and OpenCV on the host. Installer frames are temporary. Only application tests retain screenshots. The ReactOS confirmation check supports the classic 96-DPI dialog. Unknown layouts time out.

## Global run summary

The Results column sums passed and executed checks across visible tests, excluding uncounted summaries. Details opens the individual test with its source, screenshots and highlighted logs. The JSON link downloads the test record.

[Skynet and isolated deployment](deploy/README.md) uses the same runner as the local Linux entry point. The compatibility command `scripts/run_skynet.py` calls `scripts/run_isolated.py`. Each managed job discards its generated media and VM disks on exit. Interrupted jobs are cleaned before the next worker starts.

During guest tests, open the printed `progress.html` file or choose **Live progress** in the local results viewer. Select a test name for its worker, machine settings, elapsed time and status. The page refreshes every four seconds. After the run finishes, the same test links to the full result and evidence.

Both `scripts/run_all.py` and `scripts/run_skynet.py` print a **Global progress** link after staging. Keep it open across pytest sessions. The denominator increases as each session collects its tests. Completed sessions link directly to their evidence. After the last session, the same page links to the global summary. Standalone pytest sessions keep their own progress pages.

Each execution prints the path to a fresh `results/run-<UTC>-<unique>/summary.html`. Open it locally and filter by target, module, suite, outcome or test name. Adjacent `summary.json` and `summary.md` files cover the same invocation. The report compares outcomes with the latest earlier completed run having identical target and test IDs. Comparison reads earlier summaries without regenerating their pages or evidence. Replays are excluded. Discovery with `--collect-only` produces no report.

Open `results/index.html` to browse saved runs offline. Select a target, module, suite or test, choose **Baseline** and **Compare with**, then select **Compare runs**. **Only changes** hides unchanged outcomes. Each outcome links to its original test page. Use **All runs** from a new summary or **Test history** from a case to return to the index. The URL preserves your selection.

The index matches the target and full pytest node ID, including parameters. A suite filter also matches its module. A test absent on one side is **Added** or **Missing**. Skipped and unexecuted tests keep their own outcomes. Times include fixture setup and teardown, so a shared guest boot can affect the first test.

The index refreshes after each run. To rebuild it from existing `run-*/summary.json` files without running tests, run `python -B -m vmtest.run_index` from `src/`. Keep the index private with the reports. It embeds test identifiers and results for offline use.

Report navigation groups tests by purpose. **Applications → 7-Zip** includes both versions, with the version shown on each test. **rostests → kernel32_winetest → version** names the executable and entry point. **Router** contains the guest networking suites. Offline peer checks live under **Test harness**. Installer checks are under **Installation**. Display names omit the pytest `test_` prefix. The original node IDs remain searchable and usable with pytest.

Filter by recorded runner, UTC start time or ReactOS commit prefix. Dates include the entire selected end minute. Missing VM settings and unknown commits stay unknown. Open the case JSON to find raw capture metadata and the test inventory. The case page shows the actual test output.

The global summary lists the runs in a batch. Each run groups modules, suites and tests by OS version, commit and snapshot. Native workers with the same test ISO and VM settings form one logical run even when they boot independently. Desktop workers group by the SHA-256 of their shared snapshot. Host checks remain separate. Separate batches keep their own timestamps and history.

Run history shows each distinct VM configuration once. Worker IDs are searchable and appear on the individual results. Open the date for the run summary or the test name for a single result. **Checks passed** shows passed checks divided by executed checks. Skipped checks are separate. A missing or zero total has no percentage. A process failure or an earlier failing summary can still fail the test when the final summary reports 100%.

To view local results over HTTP, run `python -B -m vmtest.results_server` from `src/` and open `http://127.0.0.1:8765/`. The [Docker deployment](deploy/README.md) has a separate history and a signed GitHub push receiver.

ReactOS reports use the full commit ID from the guest kernel's COM1 boot banner. The run summary, individual test pages, JSON case records, native progress records and QEMU media identity save `reactos_commit` when available. A run with multiple revisions lists them under `reactos_commits` and keeps each case's own ID. Host-only checks and guests without a ReactOS banner have no inferred revision. The CD packer also checks the full kernel and test commits in the generated build headers.

In JSON, `modules` maps paths to outcome totals and nested suites. Each suite lists its own totals and the numeric IDs of its tests in `cases`. The top-level `suites` totals now use `module::suite` keys to distinguish identical names in different files. Each case includes `module`, `suite`, `test` and the original `nodeid`.

Every selected test has a `case-NNNN.html` page and `case-NNNN.json` record, including skipped and unstarted cases. Each links the available files for that case. The HTML shows clickable screenshots and up to 16 KiB per log with a link to the full file. Installer observations and wait times are recorded in `evidence-NNNN/steps.log`. Only application tests retain screenshots. Installer OCR uses temporary frames and keeps a text log. Native tests keep console and debug output even on failure. Keep the report directory together. Screenshots and logs can contain private guest data.

Choose **Details** on a result row to see messages from the test body, highlighted in yellow. **Host debug** records phase timings and Python logs at DEBUG by default. Use `--log-level=INFO` to reduce detail. The installer logs changes in recognized state without recording the OCR transcript.

ReactOS and Server 2003 installer boots save **Guest debug (COM1)** in the case directory. A guest must emit serial output for this file to contain messages. The preview skips long boot output to show the first message received during the test. Both JSON reports use `during_test` for byte ranges in the `serial` and `debug` files, with a zero-based start and an exclusive end. COM1 timing reflects when bytes became visible on the host. Buffered guest messages may arrive late.

Each selected test contributes one result. Setup or teardown errors override a pass. Early stops leave unstarted tests marked `not_run`. Host simulations count under `host`. A skipped guest check provides no live verification. Collection errors appear separately.

The report links local failure and skip details, pytest-captured stdout and stderr, and available serial logs or router evidence under `results/`. Keep this directory private. For live Python output with capture, use `--capture=tee-sys`. The `-s` option disables pytest capture. The binary guest logs described below have separate capture status.

The `native_case` fixture accepts one framed guest result per test. It archives raw output and capture status and classifies the matching API, Wine or kernel test summary. A missing summary, failed assertion, exception exit, timeout or incomplete transfer fails the pytest case. Native assertion totals are separate from pytest case counts.

Use the **Native result** filter to isolate crashes, timeouts, incomplete captures, assertion failures or cases with warnings. The JSON `native_summary` records selected cases, cases contributing counts, outcomes and the number of cases with warnings. Coverage includes summaries with skips only. Cases with no checks or skips contribute nothing. A case that never reached the receiver has no native result.

Each case retains parsed lines in `native.summaries` in output order. The receiver accepts LF, CRLF and the doubled carriage return from forwarded printer output. The raw streams stay unchanged. A completed test can contribute one terminal summary. If several summaries share the case name, the last must be distinct and its failure count must match the Wine exit status capped at 255. This infers which result belongs to the parent because the stream has no process IDs. Earlier summaries are excluded from totals. An earlier assertion failure still fails the case even if the final summary is clean.

The case page flags unexpected exit codes and extra console failure messages. A runtime probe can print a failure and then skip the affected checks, so diagnostic text alone produces a warning. Crashes, timeouts, interrupted transfers and ambiguous output retain their observed summaries for diagnosis and contribute no assertions.

The **Source** link opens the test entry point at the exact ReactOS revision observed in the VM. The case page also links the first failing check when the guest names the same file and a valid source line. The JSON fields are `test_source` and `failure_source`. The resolver reads local Git objects with lazy fetching disabled. It omits unresolved links. The full runner uses the parent of the stock build directory. For standalone pytest, point `VMTEST_REACTOS_SOURCE` at the ReactOS checkout if it is outside the default sibling directory.

A complete, successful process with a valid zero-check summary and no reported failures is skipped under `no_checks`. Some generated suites use compile-time checks only. The harness still verifies the guest test list and COM1 boundaries. A kernel debugger prompt during capture fails the case under `guest_debugger`. Check COM1 for the assertion, exception or bugcheck. An assertion in a guest test records a behavior mismatch and needs separate investigation before assigning the cause to the OS.

## Stage and run the full ReactOS suite

Build the [matching i386 trees](#run-the-reactos-kernel32-tests) first, including `modules/rostests/all` in the test tree. Leave the compiled tests there. The runner reads the generated CD file list and test binaries directly. Use `tests/rostests/` only for additional executables.

Save a private `results/lab.toml` with your paths. Relative paths resolve from the repository root. For example, on Windows use the following layout.

```toml
stock = "../reactos/output-MinGW-i386"
tests = "results/rostests/build"
cache = "results/stage-cache"
apps = "results/Apps"
media = "../ahk_tests/Media"
installed = "results/installed-ros/prepare.toml"
live = "results/live-prepare.toml"
settings = "results/local-rostests.toml"
qemu = 'C:\Program Files\qemu\qemu-system-i386.exe'
toolchain = ['C:\RosBE\i386\bin', 'C:\RosBE\bin']
```

Use [desktop preparation profiles](#reuse-one-clean-desktop) with `[desktop]` and no `[desktop.baseline]`. Only the installed profile needs `[installed]` and a pinned ReactOS base disk. The settings file overrides [rostests.toml](rostests.toml) under `[rostests]`. Set `max_parallel = 4` there to share four guest slots across workers. Adjust `native_dirs` there for extra executables.

Native and LiveCD workers use a fresh FAT32 volume sized by `scratch_mib` (512 MiB by default). Before boot, the runner checks the first partition and FAT32 geometry on the actual QCOW2 disk, including installed desktop overlays. Supply a FAT32 installed base. The runner rejects other filesystems without modifying the base. Staging replaces the cache selection for older snapshots that lack FAT32 evidence. It keeps the original images intact.

```powershell
# Optional. Discovery and staging may boot a disposable VM to verify a new snapshot.
python -B scripts/run_all.py results/lab.toml --stage-only

# Includes discovery and staging.
python -B scripts/run_all.py results/lab.toml
```

Each batch gets a fresh catalog and `stage.json` in the cache. The runner checks input content, destinations, packaging settings and the saved manifest and ISO hashes. Changed inputs or damaged media trigger a new build in a separate directory. Desktop snapshots must match the CD, QEMU configuration and disk hashes and have passed the restore check. Changes to Python tests alone do not rebuild the CDs.

The runner executes visible native cases, the Python desktop ports and the remaining pytest modules. Hidden kernel cases stay opt-in. Tests requiring other disposable targets or missing fixtures report skips. The command prints the global `results/run-global-batch-*/summary.html` path and returns a nonzero status on failures. Keep the source run directories beside the global report for logs and screenshots.

## Add tests by directory

### New tests in ReactOS

Register the test in the ReactOS build as usual. Build the matching i386 Debug tree with `ENABLE_ROSTESTS=ON` and the `livecd`, `bootcd` and `modules/rostests/all` targets. For an existing configured build, run the following commands in the build environment with the paths from your lab profile.

```powershell
cmake --build results/rostests/build --target livecd bootcd modules/rostests/all
python -B scripts/run_all.py results/lab.toml
```

Rewind reads `boot/livecd.Debug.lst` and the linked `.test` table in direct `reactos/bin/*.exe` entries, including suites without a `test.exe` suffix. It reads kernel cases from the compiled user and driver tables. No copy to `tests/rostests/` or Python registration is needed. An unbuilt source file, a helper without a test table or a hidden kernel case is outside automatic execution. Check the generated `catalog.json` beside `stage.json` in the batch directory if a name is missing. Skynet rebuilds the catalog during packaging for a new revision.

### Extra executables and pytest files

Pytest discovers cases on every invocation. Listing cases first is optional.

| Input | Where to put it | What happens |
| --- | --- | --- |
| Trusted Python tests | `tests/` or a subdirectory, named `test_*.py` or `*_test.py` | Pytest imports these files **on the host**. Use `test_*` functions or methods in `Test*` classes. No image rebuild is needed for Python changes. |
| i386 native guest tests | [tests/rostests/](tests/rostests/) or its subdirectories | The collector reads linked `.test` entries from each EXE offline and appends suites in filename order. Packing reads the same directories. No catalog edits are needed. |

To run trusted Python tests separately, use `python -B -m pytest tests/my_suite` with your directory. A command naming only `tests/test_rostests.py` selects the native collector. Use `python -B -m pytest --collect-only -q` to inspect both without booting guests.

Native files must implement the ReactOS/Wine `--list` and named-case protocol. Use letters, digits and underscores in the executable stem. An executable named `sample_winetest.exe` with a case called `version` becomes `Test_sample_winetest::test_version`. Names beginning with a minus sign stay excluded from automatic execution. The guest uses a flat bin directory, so conflicting filenames are rejected even across subdirectories. Do not drop arbitrary EXEs, application installers or kernel drivers here.

To select other directories, set `native_dirs` under `[rostests]` in the TOML selected by `VMTEST_ROSTESTS_CONFIG`. Paths are absolute or relative to this repository. The list replaces the default. Use `[]` for the stock catalog only.

```toml
[rostests]
native_dirs = ["tests/rostests", "results/local-guest-tests"]
```

With the i386 RosBE environment and matching builds described below, the following example lists a dropped suite, packages a fresh native CD, then runs one case. Replace the suite and case names with your own. The source directories must remain available for collection and hash checks.

```powershell
python -B -m pytest --collect-only -q tests/test_rostests.py -k Test_sample_winetest
$out = Join-Path $PWD ("results/native-" + [guid]::NewGuid().ToString("N"))
python -B scripts/pack_rostests.py ../reactos/output-MinGW-i386 "$work/build" $out --all-visible
if ($LASTEXITCODE) { throw 'Native CD build failed' }
$env:VMTEST_QEMU = 'C:\Program Files\qemu\qemu-system-i386.exe'
$env:VMTEST_ROSTESTS_ISO = "$out/rostests.iso"
python -B -m pytest -v -s tests/test_rostests.py::Test_sample_winetest::test_version
```

Reuse the CD while the guest binaries stay the same. Repack after adding, changing or removing native suites. The runner checks the packed case order and dropped executable hashes before boot. The installed desktop snapshot is independent of this CD.

## Registered ReactOS tests

The bundled i386 catalog, when present, covers all 200 automatic test executables shipped directly under `reactos/bin` by build `9425bc5`. Each executable is a pytest suite and each native name is a test. To search the inventory without starting a VM, run `python -B -m pytest --collect-only -q tests/test_rostests.py`. Add `-k KeDeviceQueue` to narrow the output.

| Family | Suites | Cases |
| --- | ---: | ---: |
| Wine | 128 | 517 |
| API | 65 | 772 |
| Kernel | 1 | 111 |
| Unit | 5 | 6 |
| Driver | 1 | 2 |

The eight cases in **Other native** on this build come from five unit suites and one driver suite. Look for `_unittest` or `_drvtest` in the suite filter. The catalog includes 15 hidden kernel cases marked with a leading `-`. They are visible in collection and excluded from automatic execution. Some can crash the guest. Manual Win32 utilities, helpers and duplicate testdata paths are outside the automatic suite list.

## Run the ReactOS kernel32 tests

[The guest launcher](guest/runner.c) runs inside a private i386 LiveCD. It lists both test executables and runs `kernel32_winetest.exe version` and `kernel32_apitest.exe GetCurrentDirectory`. Run the whole [pytest module](tests/test_rostests.py) in order. The launcher starts these commands automatically, so use the test CD only in a disposable guest. Never run its binaries on the host.

From an i386 RosBE PowerShell environment with Python on PATH, use an existing Debug build with complete LiveCD files and a separate test build at the same source revision. Choose a fresh output directory for each CD. The packer substitutes the launcher for userinit only on the new CD and records hashes in `build.json`.

```powershell
$src = (Resolve-Path ../reactos).Path
$work = Join-Path $PWD 'results/native-i386'
cmake -S $src -B "$work/build" -G Ninja -DARCH=i386 "-DCMAKE_TOOLCHAIN_FILE:FILEPATH=$src/toolchain-gcc.cmake" -DCMAKE_BUILD_TYPE=Debug -DENABLE_ROSTESTS=ON -DENABLE_CCACHE=OFF -DENABLE_ROSAPPS=OFF -DDLL_EXPORT_VERSION=0x502
ninja -C "$work/build" -j 5 kernel32_winetest kernel32_apitest
python -B scripts/pack_rostests.py "$src/output-MinGW-i386" "$work/build" "$work/cd"
```

Keep `build.json` beside the ISO. Pytest checks the packed case order and ISO digest before boot. The companion `qemu-img` must be in the same directory as QEMU. Leave `VMTEST_ROSTESTS_ISO` unset for host-only discovery and testing.

```powershell
$env:VMTEST_QEMU = 'C:\Program Files\qemu\qemu-system-i386.exe'
$env:VMTEST_ROSTESTS_ISO = (Resolve-Path "$work/cd/rostests.iso").Path
try {
    python -B -m pytest -v -s -p no:cacheprovider tests/test_rostests.py
} finally {
    Remove-Item Env:VMTEST_ROSTESTS_ISO
}
```

The harness boots one offline QEMU guest with a new empty FAT32 disk for the API test's `C:\` requirement. It has no network adapter or shared directory. COM1 carries kernel debug messages. COM2 carries binary records from separate stdout and stderr pipes. The host deadline is 240 seconds for the pair. The first pytest duration includes boot time. No screenshots, OCR or reference images are needed.

The run's `guest/` directory contains the full COM1 boot log, binary COM2 stream, QEMU log and media identity. Each test has its own `list/` and `native/` directories, capture status and COM1 excerpt. Test summaries and the individual files are linked from the HTML and JSON reports.

## Select other rostests

With the same RosBE environment and test build configured above, build the full set including helper libraries, testdata and kernel drivers. Regenerate the catalog when the build changes. The [generator](src/vmtest/rostests.py) reads the LiveCD manifest, linked PE `.test` entries and both compiled kernel tables. It uses RosBE `nm` and executes no guest programs.

```powershell
ninja -C "$work/build" -j 5 modules/rostests/all
if ($LASTEXITCODE) { throw 'rostests build failed' }
python -B src/vmtest/rostests.py "$work/build"
if ($LASTEXITCODE) { throw 'Registration failed' }
python -B scripts/pack_rostests.py "$src/output-MinGW-i386" "$work/build" "$work/selected" --case kmtest.exe:KeDeviceQueue --case setuplib_unittest.exe:IsValidInstallDirectory
if ($LASTEXITCODE) { throw 'CD build failed' }
$env:VMTEST_ROSTESTS_ISO = (Resolve-Path "$work/selected/rostests.iso").Path
try {
    python -B -m pytest -v -s -p no:cacheprovider tests/test_rostests.py
} finally {
    Remove-Item Env:VMTEST_ROSTESTS_ISO
}
```

Repeat `--case executable.exe:name` for each case. Omitting it keeps the original two kernel32 tests. The CD launcher automatically runs the packed commands in catalog order. Pytest deselects all other registered cases and rejects a partial selection before boot. Use a new output directory for each small batch. The 240-second deadline applies to the entire boot and batch. Kernel listing uses `--list-all` with the matching driver inside the disposable guest.

### Run all visible cases or a pytest selection

Build this CD once from the complete test build. The launcher waits for a numeric request over virtual COM2. A full run selects 1,393 cases on revision `9425bc5`. To run a subset, add a pytest filter such as `-k KeDeviceQueue` to the same command. A single pytest process coordinates the worker VMs, distributes individual cases and produces one report.

```powershell
python -B scripts/pack_rostests.py "$src/output-MinGW-i386" "$work/build" "$work/full" --all-visible
if ($LASTEXITCODE) { throw 'Full CD build failed' }
$env:VMTEST_QEMU = 'C:\Program Files\qemu\qemu-system-i386.exe'
$env:VMTEST_ROSTESTS_ISO = (Resolve-Path "$work/full/rostests.iso").Path
try {
    python -u -B -m pytest -v -s -p no:cacheprovider --tb=short tests/test_rostests.py
} finally {
    Remove-Item Env:VMTEST_ROSTESTS_ISO
}
```

Each worker stages the executable directory and testdata on its own FAT32 disk. Both `TMP` and `TEMP` use `C:\Temp`. Each QEMU instance saves the waiting guest once, then restores it before each subsequent case. The guest has no network adapter. Its serial port connects only to that worker's temporary loopback listener.

The next case can proceed after a stalled process or guest assertion. The run directory contains `workers.json` with the effective settings and worker count, `progress.jsonl` with results in pytest order, and separate `guest-NN` directories with COM1 logs, COM2 data and media identity. Each case page identifies the worker. Per-case streams retain their original bytes. With Pillow installed the harness can also capture the display on native failures. Results with missing or ambiguous assertion summaries remain incomplete. The HTML and JSON summaries are written when pytest exits.

### Configure parallel VMs

Set `max_parallel` in [rostests.toml](rostests.toml). The default budget is four VMs across the local machine. A private TOML file selected by `VMTEST_ROSTESTS_CONFIG` can override individual settings. For example, a machine with two available slots can use the following file.

```toml
[rostests]
max_parallel = 2
qemu = 'C:\Program Files\qemu\qemu-system-i386.exe'
vboxmanage = 'C:\Program Files\Oracle\VirtualBox\VBoxManage.exe'
iso = 'D:\lab\full\rostests.iso'
```

The ISO path opts into live testing. Keep it empty for host-only use. `VMTEST_ROSTESTS_ISO` and `VMTEST_QEMU` take precedence over the TOML values. Configuration is read at startup. Rebuild native media after changing `guest_timeout_s` or `baud`. Worker count, QEMU resources, boot timing, slot waits, and host deadlines can change between runs without rebuilding.

The scheduler subtracts running QEMU, VMware and VirtualBox guests and checks capacity again under a shared launch lock. A configured VBoxManage adds its own inventory. With no free slots, the launcher waits up to `slot_wait_s`. A timed-out worker can drop out while healthy workers continue. A separate program that starts a VM without the lock can consume capacity after the check. Fixed-command CDs still run in one VM.

## Run the ReactOS desktop tests

Supply disposable fixture passwords through the test process environment only. The local TeamViewer simulator uses `VMTEST_TEAMVIEWER_PASSWORD`, the UltraVNC viewer uses `VMTEST_VNC_PASSWORD` and the protected archive uses `VMTEST_WINRAR_PASSWORD`. If a variable is missing or empty, pytest skips just that scenario. Keep the values out of TOML and use only isolated test credentials.

[Python](tests/test_ahk.py) controls each step and assertion. A [small Win32 adapter](guest/ui.c) on the test CD handles individual commands over COM2. QEMU connects the serial port to a temporary host loopback socket. The adapter echoes each received byte before Python sends the next one. The guest has no network or shared clipboard. Leave `VMTEST_AHK_ISO` unset to skip these cases.

The [desktop catalog](src/vmtest/applications/catalog.json) maps 87 original runners to 83 installation cases and 96 application checks. Each report retains the source revision, runner, suite and numbered case. [Python installer logic](src/vmtest/applications/__init__.py) drives the version-specific wizard pages and checks the resulting file and applicable registry entries. Application checks use [7-Zip through Mono](src/vmtest/applications/apps_a.py), [NET Framework through WinRAR](src/vmtest/applications/apps_b.py) and the two original ReactOS ports. Each application check starts with its own installation where required. A fresh disk replaces uninstalling an older copy.

Use the i386 RosBE environment and stock Debug LiveCD build described above. Choose a fresh output directory. Pixel and screenshot checks use Pillow. No case requires AutoHotkey, the original scripts, OCR, OpenCV or a saved reference screenshot. Some cases open sample images as input documents.

```powershell
$env:VMTEST_QEMU = 'C:\Program Files\qemu\qemu-system-i386.exe'
python -B scripts/pack_rostests.py --ahk ../reactos/output-MinGW-i386 results/ui-i386
if ($LASTEXITCODE) { throw 'Desktop CD build failed' }
$env:VMTEST_AHK_ISO = (Resolve-Path results/ui-i386/ahk.iso).Path
try {
    python -B -m pytest -v -p no:cacheprovider tests/test_ahk.py
} finally {
    Remove-Item Env:VMTEST_AHK_ISO
}
```

- `TestClipboard::test_copy_file` checks a single exact path in a real `CF_HDROP` list. Text and a second filename with the same prefix are negative controls.
- `TestPaint::test_SaveScreenShot` exercises CORE-6093. It sends Alt+PrintScreen to Calculator, checks a 10×10 Paint canvas, pastes and saves to the disposable disk. Python reads the saved BMP over COM2 and checks its dimensions and pixels against Calculator before and after relaunch. Each channel may differ by at most 15.

- The two `Window title space` cases use small [Win32 programs](guest/title.c) compiled with the CD. They check exact trailing whitespace in ANSI and Unicode captions. Supplied original executables take precedence.

Open a case report for timed commands, final or failure screenshots and available COM1 debug output. Paint also keeps the original display, canvas, relaunched window and unmodified `ActiveWnd.bmp`. See [current results](PLAN.md#5-desktop-application-ports) for live coverage.

### Reuse one clean desktop

Use the same completed CD and adjacent `build.json` for all workers. Prepare one private desktop per OS. With `VMTEST_AHK_ISO` set, run `python -B scripts/prepare_desktop.py results/ready` once. The script saves the ready machine, creates a marker in the guest, restores the machine and checks that the marker disappeared. Check `isolation.json` for the marker and restore results. Keep the saved guest directory private. It contains guest RAM and may reference a local backing file.

Copy the printed `[desktop.baseline]` section into the private TOML selected by `VMTEST_AHK_CONFIG`. It contains the absolute guest directory and SHA-256 of the prepared QCOW2 file. Every worker copies the file once and restores that same snapshot **before each case**, including the first. Each case records the CD and baseline hashes in `guest/media.json`. Keep the QEMU build, machine settings, snapshot name and backing file fixed. Prepare a new desktop when changing those inputs, the CD or its adapter. Python scenario changes alone can reuse the existing artifact.

Without a prepared artifact, `reuse_snapshot = true` in `[desktop]` saves a session-local snapshot on the first eligible case. With neither setting each case boots separately. Missing packages skip before requesting a VM slot.

By default the ReactOS LiveCD starts with a blank writable C: drive. For an installed desktop, use an offline, hash-verified **private copy** of a powered-off guest. Never register the copy with VirtualBox. Set the following fields in the private configuration before preparing it.

- Under `[installed]` set `target` to `reactos` or `ws2003`, `base` to the absolute disk path and `sha256` to its digest. Use a raw disk for snapshots. Single boots also accept VDI. QEMU writes to a new overlay. Keep the raw disk at its original path.
- Set `startup` to a list of waits in seconds and QEMU key names that launch the tagged CD's root `ui.exe` after logon. Keep secrets out of startup steps. Optional `machine` selects the emulated machine. For a Server 2003 PIIX4 guest with a stuck serial interrupt, the `edge_irqs` step resets the low IRQ trigger register during startup. `com2_only = true` omits COM1 and its debug log.
- Set `apps` and `media` under `[desktop]` to the CD directories visible in that guest, for example `D:\reactos\Apps` and `D:\reactos\Media`. The clipboard and Paint cases require the ReactOS LiveCD.

#### Installed ReactOS serial checks

Keep both ISA serial ports present throughout setup. Check the COM1 boot banner for the kernel commit. If the adapter never sends its ready line, check `reg query HKLM\HARDWARE\DEVICEMAP\SERIALCOMM` inside the guest. On the tested ACPI installation, the kernel owned the first UART and ReactOS named the second one `\Device\Serial0` with only a COM1 link. A COM2 alias under the guest's Session Manager DOS Devices key let the adapter open it. Verify the mapping on a disposable copy before making any change.

If the adapter starts but a byte remains pending on QEMU ISA COM2 during an echo timeout, set `com2_irq_retry_s = 0.008` under `[installed]` for that ReactOS guest. The host re-arms the virtual UART interrupts while waiting for the original echo. It never repeats the command or byte. This option accepts 0.001 to 1 second and defaults to off. The connection timeout still bounds the wait. Leave it disabled for other UART layouts.

### Application packages and fixtures

For a private CD, add `--apps PATH` and `--media PATH` to the pack command. Both are optional local directories. Every regular, non-hidden file directly inside them goes on the CD. Use dedicated directories containing only approved guest inputs. Match the package names and versions in the catalog. The build records hashes in `build.json` beside the ISO. A missing installer or standalone executable skips the affected cases before boot. An unavailable sample document or guest fixture skips the case when required. No package is fetched automatically.

For example, select one application with `python -B -m pytest -v tests/test_ahk.py -k Test_7_Zip_9_20`. To override guest paths or supply test inputs, set `VMTEST_AHK_CONFIG` to a private TOML file. The keys under `suite` use the original directory names, including version and punctuation.

```toml
[desktop]
install_timeout_s = 120

[suite."7-Zip/9.20"]
package = "7zip_9.20_Setup.exe"
exe = 'C:\Program Files\7-Zip\7zFM.exe'

[suite."Firefox/12.0"]
fixture_program = "LocalWebFixture.exe"
firefox_profile = 'C:\Temp\Firefox'
address_url = "http://127.0.0.1/index.html"
address_title = "Local test page"
```

The optional `fixture_program` is an executable from the private Apps directory. Python starts it inside the isolated guest before the application check. Service-dependent checks use synthetic guest-local services. The example requires a helper that actually prepares the profile and serves the page. The harness ships no server or application installers. Use only synthetic data. Guest logs and screenshots remain private.

The LiveCD provides a writable scratch drive at `C:` and a read-only Windows directory. Packages that modify system libraries, need a persistent user profile or require a reboot may need a writable installed-guest baseline for qualification. A collected case alone establishes no guest compatibility.

## Before running installer tests

**Installer fixtures can power off a registered VM and overwrite its disk.** Use disposable VMs only. Keep installed desktops and their recovery images separate. Avoid an unfiltered pytest run.

1. Start from [targets.example.toml](targets.example.toml). Set `VMTEST_TARGETS` to the absolute path of a private copy outside the checkout. Otherwise the loader looks for `targets.toml` in the repository root.
2. Verify the registered guest, its attached disk, the matching blank template and the mounted installer ISO. VirtualBox selects a guest by name. Changing the configured disk path alone does not change the attachment.
3. Provide the optional `vision` dependencies from the manifest and locally provisioned EasyOCR detection and English recognition models. Model downloads are disabled. Missing models stop the fixture before any VM action.
4. Only for a disposable VM, set `disposable = true` in its configuration section. Select that target with `VMTEST_DISPOSABLE` and run the exact pytest node from collection. For example, pair `ws2003` with `tests/test_windows_smoke.py::test_first_install_screen[ws2003]` or `reactos` with `tests/test_livedcd_wizard.py::test_language_dialog_to_run_install`. Clear the variable after use.

The installer fixture checks the powered-off guest name, VDI, ISO and distinct template before resetting the VDI. These checks cannot establish ownership of a disk. Use pytest's `-s` to display observations as they arrive and `--junitxml` for a report.

The five standalone diagnostic scripts use the same selection and attachment checks. `drive.py --pristine` and `explore_win.py` restore the blank template. `poke.py` and `watch.py` only attach to an already running guest. Diagnostic images go to a fresh directory per invocation. When COM1 logging is configured, each boot creates a separate file beside the configured path and prints its location.

## Host-side desktop and output checks

The [desktop copy helper](src/vmtest/drivers/disk.py) checks a pinned SHA-256 digest before copying, checks the copy, and checks the original again on exit. Use `desktop_copy(baseline, sha256, run_dir)` as a context manager with an offline baseline and an existing private run directory. The temporary VDI shares the source UUID. Keep it offline until a hypervisor-specific attachment method is qualified. Write evidence outside the temporary subdirectory.

The [observer parser](src/vmtest/drivers/observer.py) checks one Win32 snapshot and the process exit status. The [binary receiver](src/vmtest/drivers/capture.py) accepts simulated streams and live test output over COM2. The Win32 observer still needs a live sender.

### Guest output format

Each frame starts with a 16-byte little-endian header (`<4sIII` in Python). The fields are a four-byte tag, a host-assigned case ID, a sequence number starting at zero and the payload length in bytes. Increment the sequence across both output streams. Use one case ID per invocation and supply a transport with a read deadline.

| Tag | Payload |
| --- | --- |
| `OUT1`, `ERR1` | 1–65536 raw bytes from the corresponding test stream |
| `OBS1` | Observer stdout only, 1–65536 bytes per frame and at most 1 MiB per observation |
| `END1` | Exit code and two total byte counts for stdout and stderr (`<IQQ`). Observer bytes count as stdout. |

Call `receive_observation(stream, case_id)` for a one-shot observation. Call `capture_case(stream, case_id, directory)` for test output, using a new host-selected directory. Both reject an unexpected case, tag, sequence or byte count. Test output is mirrored live and saved to `stdout.log` and `stderr.log`. Inspect `capture.json` for transfer completeness and the process exit code. A complete transfer can contain failed assertions or a crash. A missing or incomplete record cannot establish success.

## Isolated router tests

Copy [targets-router.example.toml](targets-router.example.toml) outside the checkout. Set `isolated_router = true` at the top level. Configure the i386 Debug BootCD for each target, using absolute paths or paths relative to the profile. Select the file and target explicitly. Set `ROUTER_PROFILE` to the private profile path before running these examples.

```sh
VMTEST_TARGETS="$ROUTER_PROFILE" VMTEST_TARGET=router python -B -m pytest -v tests/test_router.py
VMTEST_TARGETS="$ROUTER_PROFILE" VMTEST_TARGET=router python -B -m pytest -v tests/test_core_network.py tests/test_core_wan.py tests/test_dhcp_server.py
VMTEST_TARGETS="$ROUTER_PROFILE" VMTEST_TARGET=recovery python -B -m pytest -v tests/test_router_recovery.py
```

Use `stock` as a control. Select `forwarding`, `gateway`, `mtu`, `speed` or `load` for dedicated packet checks. Run [socket regressions](tests/test_core_network.py), [WAN regressions](tests/test_core_wan.py) and [DHCP server checks](tests/test_dhcp_server.py) with `stock` or `router`. Optional socket peers use `VMTEST_ROUTER_SOCKETS=1`. Configure `wsl_distro` when using Windows socket peers.

Keep LAN and WAN on separate isolated loopback sockets. The private lab uses synthetic addresses. Never bridge the guest links to a real network or enable external routing.

The test boots a diskless QEMU guest and checks its attached media. Two
loopback-only peers give the guest separate DHCP leases and answer ARP.
LAN uses broadcast DHCP replies and WAN uses unicast. Both gateway
addresses must answer before and after transit testing.
After both guest addresses reply, each peer sends five numbered ICMP
requests to the other peer. A forwarded request must appear on the other
link with the original IP endpoints, valid checksums and TTL reduced from
64 to 63. The peers do not answer these requests. Any local echo reply
to transit traffic is a separate failure.

The stock and router host-mode targets expect zero crossings. The suite also checks for incorrect replies to transit traffic, subnet broadcast, limited broadcast, multicast and externally received loopback destinations.

A completed router run writes `result.json`, `media.json`, a serial log and two packet captures in its run directory. Counts are in LAN, WAN order. The result records the ISO hash and Git revisions of the harness and guest checkout. Record local source changes separately when a build differs from its commit.

## Source layout

- [Hypervisors](src/vmtest/hv/) handle VM lifecycle, keyboard input and capture. The router context checks the attached read-only ISO and uses separate loopback sockets for its two links.
- [Drivers](src/vmtest/drivers/) implement key encoding, image comparison, disk restoration and packet checks.
- [Fixtures](tests/conftest.py) handle installer boot, local input checks and bounded waits. Helper scripts under `scripts/` can have their own disk and power actions. Review them before use.

Keep VM media, screenshots, packet captures, logs and machine-specific settings local.

## Attribution

The application scenarios adapt work by Edijs Kolesnikovics and the ReactOS contributors. The [application catalog](src/vmtest/applications/catalog.json) records source revisions and original case names. [COPYING.LESSER](COPYING.LESSER) applies to the components marked LGPL-2.1-or-later. No project-wide license has been selected.
