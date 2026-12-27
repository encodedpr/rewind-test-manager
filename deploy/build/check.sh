#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
test -x build.sh
if ./build.sh '../bad'; then exit 1; fi
sha=$(git -C ../reactos.git rev-parse --verify --end-of-options "${1:-HEAD}^{commit}")
./build.sh "$sha" smoke
docker run --rm --network none --read-only --cap-drop ALL \
    --security-opt no-new-privileges --user "$(id -u):$(id -g)" \
    -v "$PWD/jobs/$sha/output:/output:ro" -w /output -e SHA="$sha" \
    "${VMTEST_BUILDER_IMAGE:-ros-vm-builder:i386}" bash -ec '
    grep -F KERNEL_VERSION_COMMIT_HASH sdk/include/reactos/buildno.h | grep -F "$SHA"
    i686-w64-mingw32-objdump -f dll/win32/ws2_32/ws2_32.dll | grep -F pei-i386
    sha256sum dll/win32/ws2_32/ws2_32.dll
'
