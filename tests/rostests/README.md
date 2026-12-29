# Native guest tests

Drop matching i386 or AMD64 ReactOS or Wine test executables here or in subdirectories. The runner reads the linked `.test` table without running the executable on the host. Give each suite a unique filename. Keep installers, drivers, helpers and Python files elsewhere.

From the repository root run `python -B -m pytest --collect-only -q tests/test_rostests.py`. A new or changed executable needs a fresh native CD. See [discovery and packaging](../../README.md#add-tests-by-directory).

The `network/` subdirectory contains C sources for the built-in network probes. The native builder mounts this directory read-only. Automatic test discovery only scans for executables.
