# atoms-demo backend/worker runtime image (owned by Atoms - Ops).
# One image is used for the backend API (`python -m atoms_backend`), the
# generation worker (`python -m atoms_backend.worker`), the migrator
# (`alembic upgrade head`), and out-of-band RBAC bootstrap/backfill CLI runs
# (`python -m atoms_backend.cli` via `docker compose exec -T backend ...`).
# Never bake user passwords, PBKDF2 hashes, or runtime secrets into this image.
# Contains: Python 3.12 + locked backend deps, Node.js 26.x, pnpm 12.x,
# pinned static ffmpeg/ffprobe (Linux x64; media assets validation/remux), and
# deepseek-harness-sdk (Linux x64; provides the `dsh` runtime for generation).
# Image default user is non-root uid/gid 10001 (used by the migrator); compose
# runs backend/worker as root with restricted capability sets for the trust
# boundary described in ops/compose.yaml and docs/ARCHITECTURE.md.
# Build context: repository root (see ops/compose.yaml).

FROM node:26-trixie-slim AS node

FROM python:3.12-slim-trixie AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/backend \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/usr/local \
    UV_PYTHON_DOWNLOADS=never \
    UV_NO_MANAGED_PYTHON=1 \
    npm_config_registry=https://registry.npmmirror.com

# The python:3.12-slim-trixie base already provides libstdc++6, libgcc_s,
# ca-certificates, and pip; no apt packages are needed (Debian mirrors are very
# slow from this ECS). Install uv from the Aliyun PyPI mirror (pypi.org is
# extremely slow from mainland China).
RUN pip install --no-cache-dir --timeout 60 --retries 5 \
      --index-url https://mirrors.aliyun.com/pypi/simple/ "uv==0.11.7"

# Node.js 26.x + pnpm 12.x from the official Node image. Node needs
# libatomic.so.1, which is not in the Python base image.
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
COPY --from=node /usr/lib/x86_64-linux-gnu/libatomic.so* /usr/lib/x86_64-linux-gnu/
RUN ln -sf /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
 && ln -sf /usr/local/lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
 && npm install --global --registry=https://registry.npmmirror.com pnpm@12.29.0 \
 && node --version && pnpm --version

# Pinned static Linux x64 ffmpeg & ffprobe for custom media assets (#183).
# Follows the no-slow-Debian-apt pattern (same as landlock-run below): uses
# Python's stdlib urllib/tarfile (with built-in lzma) so no apt packages
# (curl/wget/xz-utils) are required, extracts ONLY the two static binaries
# (no docs/manpages/models), verifies exact sha256sum of the tarball and both
# binaries, and deletes /tmp/ffmpeg-pkg in the same layer to keep image size
# minimal. Pass --build-arg FFMPEG_STATIC_URL=<mirror-url> if an internal
# mirror is used; sha256 verification is always enforced unconditionally.
ARG FFMPEG_STATIC_URL=https://johnvansickle.com/ffmpeg/releases/ffmpeg-7.0.2-amd64-static.tar.xz
RUN set -eu \
 && test "$(uname -m)" = "x86_64" \
 && mkdir -p /tmp/ffmpeg-pkg \
 && python3 -c "$(printf '%s\n' \
      'import os, pathlib, shutil, sys, time, urllib.error, urllib.request' \
      'primary = os.environ["FFMPEG_STATIC_URL"]' \
      'default_primary = "https://johnvansickle.com/ffmpeg/releases/ffmpeg-7.0.2-amd64-static.tar.xz"' \
      'urls = [primary]' \
      'if primary == default_primary:' \
      '    urls.append("https://johnvansickle.com/ffmpeg/old-releases/ffmpeg-7.0.2-amd64-static.tar.xz")' \
      'for url in urls:' \
      '    if not url.startswith(("https://", "http://")):' \
      '        sys.exit(f"unsupported FFMPEG_STATIC_URL scheme: {url}")' \
      'dest = pathlib.Path("/tmp/ffmpeg-pkg/ffmpeg-static.tar.xz")' \
      'last_err = None' \
      'for url in urls:' \
      '    for attempt in range(1, 4):' \
      '        try:' \
      '            req = urllib.request.Request(url, headers={"User-Agent": "atoms-demo-docker-build/1.0"})' \
      '            with urllib.request.urlopen(req, timeout=120) as resp, dest.open("wb") as out:' \
      '                shutil.copyfileobj(resp, out, length=1024 * 1024)' \
      '            sys.exit(0)' \
      '        except urllib.error.HTTPError as exc:' \
      '            last_err = exc' \
      '            if exc.code == 404:' \
      '                break' \
      '            time.sleep(attempt * 2)' \
      '        except Exception as exc:' \
      '            last_err = exc' \
      '            time.sleep(attempt * 2)' \
      'sys.exit(f"failed to download static ffmpeg tarball: {last_err}")' \
    )" \
 && printf '%s  %s\n' \
      'abda8d77ce8309141f83ab8edf0596834087c52467f6badf376a6a2a4c87cf67' \
      '/tmp/ffmpeg-pkg/ffmpeg-static.tar.xz' | sha256sum -c - \
 && python3 -c "$(printf '%s\n' \
      'import pathlib, shutil, sys, tarfile' \
      'wanted = {' \
      '    "ffmpeg-7.0.2-amd64-static/ffmpeg": pathlib.Path("/tmp/ffmpeg-pkg/ffmpeg"),' \
      '    "ffmpeg-7.0.2-amd64-static/ffprobe": pathlib.Path("/tmp/ffmpeg-pkg/ffprobe"),' \
      '}' \
      'extracted = set()' \
      'with tarfile.open("/tmp/ffmpeg-pkg/ffmpeg-static.tar.xz", mode="r:xz") as tf:' \
      '    for member in tf.getmembers():' \
      '        dest = wanted.get(member.name)' \
      '        if dest is None:' \
      '            continue' \
      '        if not member.isfile():' \
      '            sys.exit(f"refusing non-regular archive member: {member.name}")' \
      '        src = tf.extractfile(member)' \
      '        if src is None:' \
      '            sys.exit(f"failed to read archive member: {member.name}")' \
      '        with src, dest.open("wb") as out:' \
      '            shutil.copyfileobj(src, out, length=1024 * 1024)' \
      '        extracted.add(member.name)' \
      'missing = sorted(set(wanted) - extracted)' \
      'if missing:' \
      '    sys.exit(f"missing expected binaries in archive: {missing}")' \
    )" \
 && printf '%s  %s\n%s  %s\n' \
      'e7e7fb30477f717e6f55f9180a70386c62677ef8a4d4d1a5d948f4098aa3eb99' '/tmp/ffmpeg-pkg/ffmpeg' \
      '4f231a1960d83e403d08f7971e271707bec278a9ae18e21b8b5b03186668450d' '/tmp/ffmpeg-pkg/ffprobe' \
      | sha256sum -c - \
 && install -m 0555 /tmp/ffmpeg-pkg/ffmpeg /usr/local/bin/ffmpeg \
 && install -m 0555 /tmp/ffmpeg-pkg/ffprobe /usr/local/bin/ffprobe \
 && test -x /usr/local/bin/ffmpeg \
 && test -x /usr/local/bin/ffprobe \
 && /usr/local/bin/ffmpeg -version >/tmp/ffmpeg-pkg/ffmpeg.ver \
 && head -n 1 /tmp/ffmpeg-pkg/ffmpeg.ver \
 && /usr/local/bin/ffprobe -version >/tmp/ffmpeg-pkg/ffprobe.ver \
 && head -n 1 /tmp/ffmpeg-pkg/ffprobe.ver \
 && rm -rf /tmp/ffmpeg-pkg

WORKDIR /app

# Install locked backend dependencies first for layer caching. The lockfile
# pins files.pythonhosted.org URLs, which are extremely slow from this ECS;
# rewrite those URLs to the Tsinghua TUNA PyPI mirror inside the image build only
# (uv still verifies the lockfile's sha256 hashes; the repo lock is untouched).
COPY backend/pyproject.toml backend/uv.lock backend/README.md /app/backend/
RUN cd /app/backend \
 && sed -i 's#https://files.pythonhosted.org/#https://pypi.tuna.tsinghua.edu.cn/#g; s#https://pypi.org/simple#https://pypi.tuna.tsinghua.edu.cn/simple#g' uv.lock \
 && uv sync --frozen --no-install-project --no-dev

# Copy the release contents (backend, templates, docs) into the image.
COPY . /app/

# Install the backend project and the DeepSeek Harness Python SDK (which pulls
# deepseek-harness-runtime-bin for Linux x86_64, providing the dsh runtime).
RUN cd /app/backend \
 && sed -i 's#https://files.pythonhosted.org/#https://pypi.tuna.tsinghua.edu.cn/#g; s#https://pypi.org/simple#https://pypi.tuna.tsinghua.edu.cn/simple#g' uv.lock \
 && uv sync --frozen --no-dev \
 && uv pip install --python /usr/local/bin/python3.12 --no-cache \
      --index-url https://pypi.tuna.tsinghua.edu.cn/simple "deepseek-harness-sdk==0.3.0rc2"

# Worker workspace-write sandbox launcher fix (#31). The bundled single-file
# Harness runtime (@yao-pkg/pkg SEA) resolves the Linux Landlock backend to
# /snapshot/node/node_modules/@deepseek-ai/node-addon-system-linux-x64/bin/landlock-run
# inside its embedded VFS, and executes that absolute path via child_process.
# pkg's asset globs only embed *.node files, so the extensionless static
# landlock-run binary from @deepseek-ai/node-addon-system-linux-x64@0.1.2 is
# absent from the snapshot; the Harness functional probe then fails closed and
# every workspace-write bash command errors with "no sandbox backend is usable".
# Materialize the exact pinned launcher on the real container filesystem at the
# resolved path (kernel exec bypasses the JS VFS); this keeps the worker
# capabilities, seccomp/no-new-privileges, mounts, networks, workspace-write
# policy, disabled approvals, and the planning read-only guard unchanged.
# bwrap is not installed: user namespaces are blocked under the worker security
# profile (`unshare -Ur` and bwrap both fail with EPERM), so Landlock is the
# only usable backend on this kernel (ABI 3, partial-enforcement notice).
RUN mkdir -p /tmp/landlock-pkg \
 && cd /tmp/landlock-pkg \
 && npm pack --silent --cache /tmp/landlock-pkg/npm-cache \
      @deepseek-ai/node-addon-system-linux-x64@0.1.2 \
 && printf '%s  %s\n' \
      '77fb771bee2133c3ffd1f96c7b9435ddb1ccaee72b6814f6f4391343a611cc20' \
      'deepseek-ai-node-addon-system-linux-x64-0.1.2.tgz' | sha256sum -c - \
 && tar -xzf deepseek-ai-node-addon-system-linux-x64-0.1.2.tgz \
 && printf '%s  %s\n' \
      'a752bc72f111fcc573c3e61fb90fa544541dac0ca498d2e279e1630d7c659b31' \
      'package/bin/landlock-run' | sha256sum -c - \
 && install -d -m 0755 /snapshot/node/node_modules/@deepseek-ai/node-addon-system-linux-x64/bin \
 && install -m 0555 package/bin/landlock-run \
      /snapshot/node/node_modules/@deepseek-ai/node-addon-system-linux-x64/bin/landlock-run \
 && test -x /snapshot/node/node_modules/@deepseek-ai/node-addon-system-linux-x64/bin/landlock-run \
 && rm -rf /tmp/landlock-pkg

# Non-root runtime user for the image default (migrator). Compose overrides
# backend/worker to root with restricted capability sets; persistent data is
# mounted at /opt/atoms-demo/data (root:root on the host per runtime.md).
# Application code is read-only, but /app/templates keeps owner-write so
# shutil.copytree produces writable session app/ trees after the workspace is
# chowned to the session uid.
RUN groupadd --gid 10001 atoms \
 && useradd --uid 10001 --gid 10001 --home-dir /home/atoms --create-home --shell /bin/bash atoms \
 && chmod -R a-w /app \
 && if [ -d /app/templates ]; then chmod -R u+w /app/templates; fi

USER 10001:10001
WORKDIR /app

EXPOSE 8000
CMD ["python", "-m", "atoms_backend"]
