# Implementation plan

Start with the [current tests](README.md) and track outcomes against the [roadmap](ROADMAP.md). Checked items have host-side evidence. Unchecked items remain open.

**Current scope — ReactOS and Windows Server 2003.** The host suite runs with vision imports blocked. Installer checks use offline OCR on isolated VirtualBox guests with 1 GiB RAM, two CPUs, fresh 8 GiB IDE disks and no network adapters. Native tests use QEMU, a private test CD, a fresh FAT32 volume and no network. Installed desktop disks stay detached from the test guests.

| Validation | Evidence | Remaining check |
| --- | --- | --- |
| [Host tests](README.md#discover-tests-safely) | 246 passed across fourteen modules with Pillow available and OCR, OpenCV, NumPy and Torch blocked. Pixel checks skip without Pillow. | Recheck on other VirtualBox versions. |
| [Observer and console receiver](README.md#guest-output-format) | A local process sent 5 MiB per stream in alternating chunks. Both the mirrors and files matched every byte. The test preserved exit code 9. Live COM2 captures included nonempty stderr. | Qualify large interleaved streams on the live COM2 connection. |
| [ReactOS native tests](README.md#registered-reactos-tests) | All 200 guest lists matched the 1,408 registered cases. The offline run covered all 1,393 visible cases. Pytest recorded 743 passes, 608 failures and 42 skips. | Triage assertion failures, exception exits, interrupted transfers and missing or ambiguous summaries separately. |
| ReactOS | Both tests passed on consecutive boots in VirtualBox 7.2.22. The LiveCD reached the menu. The installer selected FAT32, confirmed the destination and reached active file copying. Both captured COM1 output. | Full installation and installed desktop checks remain separate. |
| Server 2003 | Enterprise SP2 x86 setup passed on a fresh boot. The screen showed the install and Recovery Console choices. The host trace and screenshot were retained. | Setup sent no COM1 bytes. Guest debug output needs a serial-enabled boot. |

### Live media

| Build | ISO SHA-256 |
| --- | --- |
| ReactOS 0.4.17-x86-dev, i386 Debug, `20261223-9425bc5`, stock `bootcd.iso`, Live Debug | `450e1716eed871f002648cc230675b2ecc16ddd82f13961e9ec8fa4d15064ecc` |
| Private LiveCD, same i386 OS with kernel32 Wine and API binaries from `20261227-9425bc5` | `fe72c4527b6196040ead8a6de20d848295636345da04c3b5f43c1af0035b9096` |
| Private LiveCD, same i386 OS with all visible native tests from `20261227-9425bc5` | `31bcd5aec24d32486aa6f46a0ca4b24796cd94ddfa8907d1236f5d7326e0f1c0` |
| Private UI LiveCD, i386 Debug `20261223-9425bc5` | `bee49d391ebdb0e4453a87edcbd6c23fccdb6a4f97f902cbe6f9f9084897fc69` |
| Private UI LiveCD with desktop controls, title fixtures and sample media, i386 Debug `20261223-9425bc5` | `06316a854ea689ebf77c49853c220c4c2f85f97a0d424fbb6f3e5cad7eb890f9` |
| Windows Server 2003 Enterprise SP2 x86, `I386/NTDLL.DLL` 5.2.3790.3959 | `e5e17fdfeb5103373d0a65969495f2a7f49f7fafd1c049049d2354314d571bcb` |

Reproduce the host checks with the [offline pytest command](README.md#discover-tests-safely). The process-pipe exercise and installer replay were separate local checks. The source suite needs no captured frames.

Keep **one clean desktop baseline**. Pin its image hash, build and VM settings. Start every case from a disposable copy. Apply any optional drivers, applications or test files there and discard those changes after the run. Do not maintain separate driver or application snapshots.

## 1. Make live runs explicit

- [x] Reject absent inputs, non-disposable targets, running or unknown guests, wrong identities, unexpected media, swapped disk and ISO paths and aliased files before restoring a disk or starting a guest. Verify with fake hypervisor responses.
- [x] Require explicit target selection and a disposable marker for the installer fixture and LiveCD explorer. Check the powered-off guest name and actual VDI and ISO attachments.
- [x] Route all five standalone helpers through the shared VirtualBox checks. Validate arguments before input. Use fresh diagnostic folders and serial log paths. Verify that attachment to a running guest never takes ownership of its lifecycle.
- [x] Exercise the [offline desktop copy](src/vmtest/drivers/disk.py) with temporary files. Pin and verify the base hash, verify the copied contents and check the source again after success, timeout and interruption. A second copy starts clean.
- [x] Attach a pinned private desktop disk through a QEMU overlay. The registered VirtualBox disk stays offline. Each worker copies one [prepared desktop](README.md#reuse-one-clean-desktop) per target and restores the same machine state before every case.
- [x] Verify the isolation marker across two desktop starts. The [preparation script](scripts/prepare_desktop.py) observed the marker after creation and verified its absence after restore on ReactOS LiveCD, installed ReactOS and installed Server 2003.

## 2. Remove reference images from every test

Require **zero reference images** in a clean checkout or local setup. No PNG fixtures, screen crops, stored templates or first-run recording step. Installer OCR uses temporary frames. Only application tests retain screenshots. VM installation media and the clean disk baseline are separate inputs.

- [x] Remove display capture from `tests/test_router.py`. A fake guest with no display method produces JSON and preserves a failing transit assertion.
- [ ] Exercise both host-mode targets from a private copy of [the router profile](targets-router.example.toml). Verify local replies before and after the probes. Preserve separate counts for crossings, correctly forwarded packets and incorrect local replies. Compare stock and candidate results without weakening the expected behavior for a failing control.
- [ ] Prefer fresh serial checkpoints, native test output and Win32 control state. Run router checks and rostests with screen capture disabled. Keep observation, input and test execution independent of vision libraries.
- [x] Declare a host-only `vision` extra. Use offline EasyOCR and OpenCV for transient installer observations. Disable automatic model downloads in the reader and watcher. Load the models before any VM action in the installer fixture.
- [x] Remove template lookups from the shared fixture, both ReactOS wizards, Windows smoke tests and the LiveCD explorer. Save matched installer frames, final timeout frames and a per-case step log. Discard intermediate polling frames.
- [x] Require the Server 2003 setup and recovery choices and an active ReactOS file-copy message. Test ambiguous text, wrong destinations, format overlays, timeout and conflicting frames. Require two successive observations for each critical ReactOS step and check the confirmation box independently of its label.
- [x] Run host checks in a source-only copy without `tests/data/`, OCR models or vision imports.
- [x] Qualify the two ReactOS cases and Server 2003 smoke test on disposable guests. Record the guest build, ISO hash and test outcomes. Stop before confirming a format if the selected filesystem cannot be read. Leave other Windows targets for a separate session.

## 3. Qualify the guest observer

The prototype writes one `WINDOW` line, zero or more `CONTROL` lines and a final `END` to inherited stdout. It exits after one observation. It cannot reach host Python on its own.

- [ ] Start the observer hidden on the interactive desktop from read-only media. Have a temporary guest launcher read its stdout through an anonymous pipe and forward the records and exit status over virtual COM2 to a local host pipe. Reserve COM1 for kernel debug output. Verify that focus stays unchanged. No guest network, shared folders, clipboard sharing, service or OS patches are required.
- [x] Parse one bounded observation in Python. Require a successful exit and a final `END` record. Reject malformed, truncated and contradictory records and the observer's foreground-change failure status.
- [x] Accept only class names, numeric identifiers, enabled state and focus. Separate observer and test payloads so test output containing `END` cannot complete an observation.
- [ ] Qualify the actual foreground and focus checks, hidden startup, host input and retry behavior on both guests.

## 4. Run rostests and preserve all console output

- [x] Link native cases and matching console diagnostics to the exact tested revision. Distinguish clean zero-check exits, guest debugger stops and incomplete transfers.

- [x] [Stage and run the full ReactOS suite](README.md#stage-and-run-the-full-reactos-suite) directly from matching compiled trees. Regenerate the native catalog per batch, verify cached CDs and desktop snapshots, honor the shared VM limit and combine native, desktop and host reports with links to original evidence.

- [x] Register all 200 i386 suites in pytest. Match their 1,408 names to the actual guest lists, including 15 hidden kernel names. Preserve the two original kernel32 node IDs and restrict each boot to its packaged commands.
- [x] [Discover dropped suites](README.md#add-tests-by-directory) without changing the stock catalog. Collection found one new Python test and 33 cases from a renamed i386 Wine suite. The native CD rejected a stale selection before boot. The repacked guest ran the version case with 103 checks passed and three skipped.
- [x] Restore one staged QEMU snapshot per visible case. Keep a writable working directory and temporary directory, bounded COM2 transfers and partial COM1 evidence. Record the full booted ReactOS commit in summaries and case data.
- [x] Configure the VM limit and worker settings in [rostests.toml](rostests.toml). Check existing guests under a shared launch lock. Record the effective settings in `workers.json` and identify the worker on each result. Four isolated workers ran with one CPU and 1 GiB each.
- [x] Run every visible case on ReactOS `9425bc517909906e8299c99653e2558c618a48bd`. The first 480 ran serially and the remaining 913 ran on four workers using the same ISO. Of the 608 failed cases, 492 reported assertion failures, 25 returned exception codes, 8 timed out and 83 had incomplete results. The 15 hidden kernel cases stayed excluded.
- [x] Verify the console logs against COM2. All 1,364 complete transfers matched, as did the available frames for 29 interrupted transfers. The interruptions account for the 8 timeouts and 21 incomplete results. The other 62 incomplete results had missing or ambiguous summaries or reported no checks. Every failed case had a screenshot.
- [x] Exercise one case per family on build `9425bc5`. The five-case CD reported 234 passed assertions, five failures and three skips. `tcpip_drvtest.exe InterfaceInfo` reported error 2 opening both `\\.\Tcp` and `\\.\Ip`.

- [x] Generate a [global run summary](README.md#global-run-summary) for each pytest execution. Group tests by module and suite, filter by target, count each case once, and link local output, skip reasons, failures and available VM evidence. Distinguish incomplete sessions from successful ones.
- [x] Generate offline HTML and JSON for the full run and each selected test. Compare equivalent runs and link screenshots, step logs, stdout, stderr, process status and capture evidence. Test native outcomes using synthetic framed streams and verify historical kernel summaries separately.
- [x] Highlight host messages and COM1 bytes received during each test. Check phase boundaries, long boot logs and startup errors with simulated guests.
- [x] Connect the native result fixture to a real launcher. Verify complete stdout and stderr, assertion counts and screenshot evidence where applicable.
- [x] Preserve nested native summaries and count only eligible terminal results. Accept forwarded printer output, exclude interrupted and crashed processes from assertion totals, flag conflicting diagnostics and expose native outcomes and coverage in the run reports.
- [x] Recheck nine cases on the same i386 ISO after fixing the parser. Five passed. Two reported terminal assertion failures, `LoadImage` had an earlier failure and `ucrtbase` crashed. Eight terminal summaries contributed 2,582 executed assertions and 36 failures. The first full run remains unchanged.

- [x] Build both kernel32 targets with `-DENABLE_ROSTESTS=ON`. Package only those test executables in `%WINDIR%\bin` alongside a launcher tag. Run `--list` (33 Wine and 48 API cases), then `kernel32_winetest.exe version` and `kernel32_apitest.exe GetCurrentDirectory`. The latter requires a C drive. Without it, SetCurrentDirectory returned error 3. The Wine case skipped GetProductInfo, newer Windows version behavior and PackageIdFromFullName.
- [x] Run `kmtest.exe KeDeviceQueue` inside a disposable ReactOS guest with the matching driver. All 45 assertions passed. Even listing kernel tests can start the driver. Record assertion counts independently of the exit code.
- [ ] Detect possible kernel result buffer truncation even when a summary is present.
- [x] Launch each test directly with separate inherited stdout and stderr pipes. Close unused write handles and drain both pipes concurrently through EOF. Send length-delimited chunks over COM2 with a case ID, stream ID and sequence number. Verify final byte counts and exit status.
- [x] Implement the host receiver for the [binary frame format](README.md#guest-output-format). Mirror stdout and stderr separately, retain both raw logs and record transfer status and exit code in `capture.json`.
- [x] Check fragmented and interleaved binary streams, embedded NULs, empty streams, partial lines, timeout, stale IDs, sequence errors, truncated frames, incorrect totals and crash status. Verify incomplete evidence cannot acquire a complete status.
- [x] Integrate rostests with the run summary. Use host-assigned `evidence-NNNN` directories indexed by module, suite and test. Record command, ISO hash, session start, duration, outcome and COM1 diagnostics. Fail incomplete captures at the configured case or batch deadline.
- [ ] Check direct console writes that bypass redirected handles and record guest-side timing separately from host boot and capture time.

## 5. Desktop application ports

All 179 cases from `ahk_tests` revision `e204194bfb3c` have [Python tests](README.md#run-the-reactos-desktop-tests). Python controls test order, waits and assertions. The guest adapter performs individual Win32 operations. The four package-free cases run separately from the 83 installer and 92 application cases below.

The private qualification CD `702216f42c65e6d13840c1eeab1054b44e13e730bb75cf2f25c8cfc9d0c0e422` supplied 34 of 84 requested packages. Both targets ran from verified [desktop snapshots](README.md#reuse-one-clean-desktop). The ReactOS target used LiveCD commit `9425bc517909906e8299c99653e2558c618a48bd`. Server 2003 used a writable overlay on a private copy.

| Target | Passed | Failed | Missing package | Missing guest fixture |
| --- | ---: | ---: | ---: | ---: |
| ReactOS LiveCD | 23 | 44 | 94 | 14 |
| Server 2003 | 28 | 42 | 94 | 11 |

Separate installed ReactOS check on the same commit and CD. A fresh offline QEMU ACPI install with the [COM2 workaround](README.md#installed-reactos-serial-checks) passed three cold starts. Ten restores of one frozen desktop completed 530 commands and cleared a file written under `C:\ReactOS` between cases. The five installers and five Notepad++ application tests passed. A second worker repeated three of the installers successfully. The table above retains the full LiveCD results.

The 81 attempts per target include installations that failed before the application steps. Resolve installer wait conditions, profile and shortcut paths, and pre-existing system DLLs before attributing differences to OS compatibility. Supply missing profiles and offline services inside the guest. Keep the 50 unavailable packages out of the CD until exact approved inputs are verified.

- [x] `TestClipboard::test_copy_file` passed live. Host checks reject text, a different path and a second file.
- [x] `TestPaint::test_SaveScreenShot` reached Save As and relaunched Calculator. Host checks reject invalid window bounds, wrong dimensions, blank, altered and shifted pixels.
- [ ] Resolve the live Paint failure on `9425bc5`. The 260×252 BMP starts with red, green and blue pixels in bottom-up order. The remaining pixels match Calculator with the final three missing. The bytes on the disposable disk matched COM2 exactly. Keep the comparison strict.

| Legacy case | Required behavior | Negative check |
| --- | --- | --- |
| `ReactOS/clipboard` · `1.copy_file` | In a separate guest test, create a temporary file, set a real `CF_HDROP` file list and verify the exact path returned inside the guest. | Reject text-only clipboard contents and a different path. |
| `ReactOS/Paint` · `1.SaveScreenShot` | Capture Calculator with guest Alt+PrintScreen, paste into a 10×10 Paint canvas, save the BMP, reopen it and compare with the relaunched Calculator window. Preserve the CORE-6093 regression link. | Reject a blank, stale or missing bitmap and a capture of the entire desktop. |

Keep these tests separate from the read-only observer. Record the guest build, application version, step, elapsed time and failure evidence. Compare the candidate against the single selected baseline. Distinguish a test failure, crash, timeout, missing prerequisite, unsupported case and harness error.

- [x] Match all 87 launcher paths and 179 numbered case labels to collected pytest nodes. Record the original case in JSON and HTML.
- [x] Exercise both trailing-space title cases in live guests and reject trimmed titles in host tests.
- [x] Exercise every installer sequence against a missing output and reject a pre-existing target. Verify media, file, clipboard, Notepad edit and Save As operations over COM2.
- [ ] Qualify the 175 application-dependent cases with their versioned packages and negative checks. Confirm desktop profile paths and writable system-directory requirements for each version.
- [x] Select 7-Zip 9.20 from its publisher archive. Verify its executable and registry entry on both targets and run the archive creation test independently. Keep all application media outside the source tree.

## 6. Prepare a source-only release

- [ ] Test a sanitized configuration example on a fresh checkout. Keep local disk paths, machine names, credentials and application media out of the published tree.
- [ ] Run discovery and host tests in CI without a hypervisor. Keep live tests opt-in and local artifacts out of uploads.
- [ ] Review source ownership, license selection, third-party notices and contributor instructions. Audit every file and revision in the proposed public history. Publish only after a separate release decision.
