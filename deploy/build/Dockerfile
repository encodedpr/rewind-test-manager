FROM debian:bookworm-slim@sha256:8fc23199a66929a35c183c2592c022cd5a99f07fd512fc0e1b9cee4b7329fe2c
RUN apt-get update && apt-get install -y --no-install-recommends \
    bison build-essential cmake flex g++-mingw-w64-i686-win32 g++-mingw-w64-x86-64-win32 git ninja-build \
    python3 python3-venv zlib1g-dev ca-certificates \
    && python3 -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir 'pytest>=8' \
    && apt-get clean
ENV PATH="/opt/venv/bin:${PATH}" PYTHONDONTWRITEBYTECODE=1
RUN apt-get update && apt-get install -y --no-install-recommends \
    procps util-linux qemu-system-x86 qemu-utils \
    && pip install --no-cache-dir 'pillow>=10' && apt-get clean
# The AMD64 SEH host plugin includes GCC's GMP, MPFR and MPC headers.
RUN apt-get update && apt-get install -y --no-install-recommends libmpc-dev && apt-get clean
