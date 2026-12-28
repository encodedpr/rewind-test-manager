# Isolated ReactOS builder

Run these commands from the deployment's `build/` directory using the
[linked recipes](../README.md#layout). On a disk-backed Linux host, build the tool image from stdin so the
checkout, job files and any reports stay outside the Docker build context.

```sh
docker build -t "${VMTEST_BUILDER_IMAGE:-ros-vm-builder:i386}" - < Dockerfile
chmod +x build.sh check.sh
./check.sh "$REVISION"
./build.sh "$REVISION"
```

Set `VMTEST_ARCH=amd64` for the 64-bit toolchain and separate `jobs/amd64/<sha>/` tree. The default is i386. Rebuild the builder image to include both compilers.

Use a fetched full commit SHA for `REVISION` when checking or building manually.
`check.sh` checks the source revision and builds a Winsock DLL for the selected target. The
full command builds Debug LiveCD, BootCD and rostests with Debian MinGW,
then packs the visible native tests. GCC 12 needs the UCRT options in
`gcc12.cmake` and the C++ optimizer workaround in `build.sh`.

The compiler and packer run in separate non-root containers with no network.
By default all build directories are disk-backed. Set `VMTEST_COMPILER_TMP_GIB=10`
to mount a size-limited tmpfs for `cmake --build` inside the build container.
Docker allocates pages on demand and releases them when the container exits.
This counts against `VMTEST_BUILD_MEMORY`. Leave room for compiler processes.
Source, output, configuration, packaging and test runs stay on disk. Set the
value to zero to disable the mount. Keep
`jobs/<sha>/` private. Treat its contents as untrusted, including the generated
tools. Read `catalog.json`, `cd/build.json` and `cd/rostests.iso` inside the
isolated test container with the job directory mounted read-only. The adjacent
`jobs/<sha>.log` records invocation times, image identity and recipe hashes.
