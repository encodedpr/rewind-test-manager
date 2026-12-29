# Rewind scripts

Run from the repository root with Python 3.11 or later. Use `python -B scripts/run_all.py --help` for runner options. The [project guide](../README.md) covers configuration and staging.

| Script | Purpose |
| --- | --- |
| `run_all.py` | Stage a selected build, run tests locally and assemble the global report. |
| `run_isolated.py` | Verify a packed build and schedule tests in the Linux worker environment. |
| `run_skynet.py` | Existing command name for the isolated runner. |
| `push_worker.py` | Process queued jobs from the deployment root. The worker service starts this script. |
| `pack_rostests.py` | Assemble native or desktop test media and hash its inputs. |
| `prepare_desktop.py` | Boot a desktop image and verify that a snapshot restore discards a marker file. |
| `delete_runs.py` | Validate confirmed run deletions and remove unshared data in the worker. |
| `download_apps.py` | Populate the private installer folder from the configured package list. |
| `index_test_sources.py` | Map published test source hashes to GitHub revisions and function lines. |
| `merge_runs.py` | Combine disjoint result folders and link their original evidence. |

## VirtualBox diagnostics

Use only a configured disposable guest. Select it with `VMTEST_DISPOSABLE`. A restore replaces the guest's working disk.

| Script | Previous name | Guest behavior |
| --- | --- | --- |
| `open_reactos_setup.py` | `explore_install.py` | Open the ReactOS setup wizard and leave it running. |
| `capture_windows_setup.py` | `explore_win.py` | Restore the Windows target and capture setup frames. |
| `replay_keys.py` | `drive.py` | Start a powered-off guest and replay timed input steps. |
| `send_keys.py` | `poke.py` | Send keys to a running guest and save one frame. |
| `watch_screen.py` | `watch.py` | Record distinct frames from a running guest, optionally using offline English OCR. |

`_diagnostics.py` contains shared validation and output-folder helpers. The five diagnostic commands retain their original options and output locations.
