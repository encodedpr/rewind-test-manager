#!/usr/bin/env bash
set -euo pipefail
umask 077
cd "$(dirname "$0")"
(( EUID != 0 && $(id -g) != 0 )) || { echo "Run as a non-root user" >&2; exit 1; }
sha=${1:-}
mode=${2:-full}
[[ $sha =~ ^[0-9a-f]{40}$ && ( $mode == full || $mode == smoke ) && $# -le 3 ]] ||
    { echo "usage: build.sh SHA [smoke]" >&2; exit 2; }
root=$(realpath ..)
arch=${VMTEST_ARCH:-i386}
workspace=${VMTEST_WORKSPACE:-build/jobs}
mirror=${VMTEST_MIRROR:-reactos.git}
[[ $workspace =~ ^build/jobs(-[a-z0-9][a-z0-9_-]{0,31})?$ ]] || exit 2
[[ $mirror =~ ^(reactos\.git|mirrors/[a-z0-9][a-z0-9_-]{0,31}\.git)$ ]] || exit 2
jobs="$root/$workspace"
case $arch in
    i386) prefix=i686 ;;
    amd64) prefix=x86_64; jobs+=/amd64 ;;
    *) echo "Unsupported VMTEST_ARCH" >&2; exit 2 ;;
esac
test ! -L "$jobs"
job="$jobs/$sha"
repo="$root/$mirror"
test "$(realpath -m "$jobs")" = "$jobs"
test "$(realpath "$repo")" = "$repo"
test "$(git -C "$repo" rev-parse --verify "$sha^{commit}")" = "$sha"
case $(findmnt -n -o FSTYPE -T "$PWD") in ramfs|tmpfs) exit 1;; esac
test "$(df -Pk . | awk 'NR==2 {print $4}')" -gt "${VMTEST_FREE_KIB:-52428800}"
mkdir -p "$jobs"
exec 9>"$jobs/$sha.lock"
flock -n 9
for path in "$job" "$job"/{source,source/.git,output}; do
    test ! -L "$path"
done
mkdir -p "$job/output"
export TMPDIR="$jobs"
# Host Git only touches a new checkout. Repeat builds inspect it inside Docker.
if [[ ! -d $job/source ]]; then
    git init -q "$job/source"
    git -C "$job/source" fetch --quiet --depth=1 --no-tags "$repo" "$sha"
    git -C "$job/source" checkout --quiet --detach "$sha"
fi
test -d "$job/source/.git"
image=$(docker image inspect --format '{{.Id}}' "${VMTEST_BUILDER_IMAGE:-ros-vm-builder:i386}")
cpus=${VMTEST_BUILD_CPUS:-4}
memory=${VMTEST_BUILD_MEMORY:-12g}
[[ $cpus =~ ^[1-9][0-9]*$ ]] || exit 2
parallel=${VMTEST_BUILD_JOBS:-$cpus}
fail_limit=${VMTEST_FAIL_LIMIT:-12}
[[ $parallel =~ ^[1-9][0-9]*$ && $fail_limit =~ ^[1-9][0-9]*$ ]] || exit 2
run=(docker run --rm --network none --read-only --cap-drop ALL
     --security-opt no-new-privileges --user "$(id -u):$(id -g)"
     --cpus "$cpus" --memory "$memory" --memory-swap "$memory" --pids-limit 512
     -e VMTEST_ARCH="$arch" -e PREFIX="$prefix" -e CMAKE_BUILD_PARALLEL_LEVEL="$parallel"
     -e VMTEST_FAIL_LIMIT="$fail_limit"
     -e TMPDIR=/tmp -e HOME=/tmp -v /tmp)
router=OFF
if [[ $# == 3 ]]; then
    [[ $3 =~ ^[0-9a-f]{64}$ ]] || exit 2
    # Only a matching queue receipt can select the router build preset.
    if [[ -f $root/queue/$3.json ]]; then
        router=$(python3 -I -c 'import json, sys
with open(sys.argv[1]) as f:
    job = json.load(f)
if job.get("sha") != sys.argv[2]:
    sys.exit("Build revision does not match receipt")
print("ON" if job.get("branch") == "reactos-router" else "OFF")' "$root/queue/$3.json" "$sha")
    fi
    run+=(--label "vmtest.job=$3")
fi
run+=(-e ROUTER_BUILD="$router")
echo "ReactOS $arch: ENABLE_ROSTESTS=ON ENABLE_ROSAPPS=$router ENABLE_ROUTER_SERVICES=$router"
record="$jobs/$sha.log"
{
    echo "$(date -u +%FT%TZ) $(hostname) $(id -un) $mode $sha $image"
    sha256sum build.sh Dockerfile gcc12.cmake
} >> "$record"
pack=("${run[@]}" -v "$root/ci/src:/ci/src:ro" -v "$root/ci/scripts:/ci/scripts:ro"
      -v "$root/ci/tests/rostests:/ci/tests/rostests:ro" -v "$root/ci/guest:/ci/guest:ro"
      -v "$root/ci/rostests.toml:/ci/rostests.toml:ro" -w /ci -e JOB="$job"
      -e VMTEST_ROSTESTS_CATALOG="$job/catalog.json" -e PYTHONPATH=/ci/src:/ci/scripts)
if [[ -n ${VMTEST_JOB_PROFILE:-} ]]; then
    test -f "$VMTEST_JOB_PROFILE"
    pack+=(-v "$VMTEST_JOB_PROFILE:/native.toml:ro" -e VMTEST_ROSTESTS_CONFIG=/native.toml)
fi
if [[ $mode == full && -d $job/cd ]]; then
    "${pack[@]}" -v "$job:$job:ro" -i "$image" python3 -B - <<'PY'
import os
from pathlib import Path
from run_isolated import native_settings, read, sha256, verify

job = Path(os.environ["JOB"])
image = job / "cd/rostests.iso"
state = verify(image, native_settings())
if state["reactos_commit"] != job.name or (
    read(image.with_name("build.json"))["sha256"]["runner.c"] != sha256(Path("/ci/guest/runner.c"))
):
    raise ValueError("Existing CD revision or launcher mismatch")
print("Reusing verified CD", state)
PY
    exit 0
fi
targets=(livecd bootcd modules/rostests/all)
if [[ $mode == smoke ]]; then targets=(ws2_32); fi
# Only the build container gets this mount. Docker releases it on exit.
tmp_gib=${VMTEST_COMPILER_TMP_GIB:-0}
[[ $tmp_gib =~ ^(0|[1-9][0-9]{0,2})$ ]] || exit 2
compiler=()
if (( tmp_gib )); then
    compiler=(--tmpfs "/compiler-tmp:rw,nodev,nosuid,noexec,size=${tmp_gib}g,mode=1777"
              -e VMTEST_COMPILER_TMP_GIB="$tmp_gib")
fi
# An identical completed build can supply the files again after ISO cleanup.
recipe=$(printf '%s\n' "$sha" "$arch" "$router" "$image" "$(sha256sum build.sh gcc12.cmake)" | sha256sum)
stamp="$job/compiled.sha256"
if [[ $mode == full && -f $stamp && ! -L $stamp && $(<"$stamp") == "$recipe" &&
      -x $job/output/host-tools/bin/mkisofs && -f $job/output/boot/livecd.Debug.lst ]]; then
    echo "Reusing compiled output $sha ($arch), regenerating private CD"
else
    test ! -L "$stamp"
    rm -f -- "$stamp"
# lwIP generates init.h and lwip.Doxyfile in the source tree.
"${run[@]}" "${compiler[@]}" -v "$job/source:$job/source" -v "$job/source/.git:$job/source/.git:ro" \
    -v "$PWD/gcc12.cmake:/gcc12.cmake:ro" -v "$job/output:$job/output" \
    -w "$job" -e SHA="$sha" "$image" bash -ec '
    test "$(git -C source rev-parse HEAD)" = "$SHA"
    for path in source output; do
        case $(findmnt -n -o FSTYPE -T "$path") in tmpfs|ramfs) exit 1;; esac
    done
    df -hT "$TMPDIR" source output
    case $(findmnt -n -o FSTYPE -T "$TMPDIR") in tmpfs|ramfs) exit 1;; esac
    "$PREFIX"-w64-mingw32-gcc --version
    # GCC 12 crashes in the dominator pass on UCRT winapi_thunks.cpp.
    cmake -S source -B output -G Ninja -DCMAKE_TOOLCHAIN_FILE=toolchain-gcc.cmake \
        -DCMAKE_CXX_FLAGS=-fno-tree-dominator-opts \
        -DCMAKE_PROJECT_REACTOS_INCLUDE=/gcc12.cmake \
        -DARCH="$VMTEST_ARCH" -DCMAKE_BUILD_TYPE=Debug -DENABLE_ROSTESTS:BOOL=ON \
        -DENABLE_ROSAPPS:BOOL="$ROUTER_BUILD" -DENABLE_ROUTER_SERVICES:BOOL="$ROUTER_BUILD"
    if [[ -n ${VMTEST_COMPILER_TMP_GIB:-} ]]; then
        export TMPDIR=/compiler-tmp
        test "$(findmnt -n -o FSTYPE -T "$TMPDIR")" = tmpfs
        test "$(findmnt -bn -o SIZE -T "$TMPDIR")" = "$((VMTEST_COMPILER_TMP_GIB << 30))"
        df -hT "$TMPDIR"
    fi
    cmake --build output --target "$@" -- -k "$VMTEST_FAIL_LIMIT"
' build "${targets[@]}"
    if [[ $mode == smoke ]]; then exit 0; fi
    printf '%s\n' "$recipe" > "$stamp"
fi
"${pack[@]}" -v "$job:$job" -v "$job/source:$job/source:ro" -v "$job/output:$job/output:ro" \
    "$image" bash -ec '
    python3 -B -c "from pathlib import Path; from vmtest.rostests import build_identity; import sys
job = Path(sys.argv[1])
if build_identity(job / \"output\")[1] != job.name: sys.exit(\"Wrong source revision\")" "$JOB"
    python3 -B -m vmtest.rostests "$JOB/output" --output "$VMTEST_ROSTESTS_CATALOG"
    python3 -B scripts/pack_rostests.py --reproducible --all-visible "$JOB/output" "$JOB/output" "$JOB/cd"
'
echo "$(date -u +%FT%TZ) packed" >> "$record"
