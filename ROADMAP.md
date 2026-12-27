# ros-vm-tests roadmap

The goal is to run native ReactOS tests and desktop compatibility checks against one clean baseline. The host drives each run. Optional drivers and applications live only in disposable copies. Observation requires no permanent guest changes.

See the [implementation plan](PLAN.md) for the next tasks and acceptance criteria. These milestones describe proposed work, without promising release dates.

## Current coverage

The five VirtualBox installer cases share an offline reader. The diskless QEMU network tests use packet observations without requesting a screenshot. The current qualification scope covers ReactOS and Windows Server 2003.

All [1,408 native cases](README.md#registered-reactos-tests) in 200 automatic i386 suites matched guest lists. The [first full run](PLAN.md#4-run-rostests-and-preserve-all-console-output) covered all 1,393 visible cases using an offline LiveCD and up to four concurrent VMs. The next checks cover interrupted transfers, ambiguous summaries, guest failures, live desktop attachment and Win32 observer qualification.

**No reference images are required.** The optional host vision dependencies read transient frames. Installer checks keep text logs. Only application tests retain screenshots. Every test has HTML and JSON results linked from the run report. Prefer serial events, native test output and Win32 controls where available.

## Milestones

| Order | Outcome | Evidence required |
| --- | --- | --- |
| 1 | Protect installed systems | Unknown targets, incorrect media and mismatched disk attachments stop before any power or disk change. Two runs on disposable guests leave the source disk unchanged. |
| 2 | Run router checks without screen capture | Packet assertions, serial output and media identity work with capture disabled. A missing display cannot hide a packet failure. |
| 3 | Qualify installer checks without reference files | Begin with ReactOS and Server 2003. Verify that OCR and OpenCV distinguish adjacent states on live guests. Extend qualification to the remaining installers separately. |
| 4 | Observe an installed desktop | A one-shot Win32 observer reports window and control metadata through a temporary launcher over COM2. The host rejects incomplete observations. COM1 stays available for kernel diagnostics. |
| 5 | Run rostests | Execute API, Wine and kernel cases in the guest. Display all stdout and stderr live and retain separate byte-for-byte logs for every case. Verify assertion counts and flag incomplete captures. |
| 6 | Reproduce the first two legacy regressions | Both [pytest ports](README.md#run-the-reactos-desktop-tests) run in ReactOS. File clipboard passes. Paint exposes a three-pixel shift in the saved bitmap on build `9425bc5`. |
| 7 | Expand comparative coverage | Track each legacy case by suite and case name, application version, prerequisites and result against the same baseline. Record missing inputs separately from failures. |
| 8 | Prepare a public release | A clean source tree collects without local media. Licensing, contributor guidance, safe defaults, privacy review and host-only CI are complete. |

## Router Edition boundary

This repository owns guest orchestration, packet observations and assertions. The ReactOS Router Edition project owns TCP/IP behavior, routing policy, services and OS builds. Keep the stock control and candidate separate. Record the exact ISO hash and both source revisions for each run, including any local changes needed to reproduce the image.

The router lab uses two isolated links. Keep them separate from desktop comparison networks and physical interfaces. A host-mode pass requires correct local replies and no transit forwarding. A forwarding claim requires a separately configured image and successful forwarding checks in both directions.

## Legacy coverage

The [AHK suite](https://github.com/reactos/ahk_tests) at `e204194bfb3c` declares 179 cases across 87 runners. All 83 installation cases and 96 other checks have [Python ports](README.md#run-the-reactos-desktop-tests). Four checks can run with the included guest controls and title programs. The next milestone is live qualification of 175 cases with 84 missing application packages, auxiliary programs and isolated service fixtures.

Keep the install, prepare and exercise sequence where it matters. Prefer guest state or protocol results for assertions. When pixels are the behavior under test, such as in the Paint clipboard regression, compare content generated within the same run. No prebuilt image is needed.
