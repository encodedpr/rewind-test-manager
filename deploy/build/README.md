# Isolated ReactOS i386 builder

Keep this directory beside the worker's bare `reactos.git` and trusted `ci/`
harness. On a disk-backed Linux host, build the tool image from stdin so the
checkout, job files and any reports stay outside the Docker build context.

```sh
docker build -t "${VMTEST_BUILDER_IMAGE:-ros-vm-builder:i386}" - < Dockerfile
chmod +x build.sh check.sh
./check.sh "$REVISION"
./build.sh "$REVISION"
```

Use a fetched full commit SHA for `REVISION` when checking or building manually.
`check.sh` checks the source revision and builds a 32-bit Winsock DLL. The
full command builds Debug LiveCD, BootCD and rostests with Debian MinGW,
then packs the visible native tests. GCC 12 needs the UCRT options in
`gcc12.cmake` and the C++ optimizer workaround in `build.sh`.

The compiler and packer run in separate non-root containers with no network.
Docker stores each temporary volume on disk and removes it on exit. Keep
`jobs/<sha>/` private. Treat its contents as untrusted, including the generated
tools. Read `catalog.json`, `cd/build.json` and `cd/rostests.iso` inside the
isolated test container with the job directory mounted read-only. The adjacent
`jobs/<sha>.log` records invocation times, image identity and recipe hashes.
