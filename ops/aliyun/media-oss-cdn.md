# Media Assets — Aliyun OSS + CDN Provisioning, Security & Migration Runbook

Part of the [Aliyun operations index](../../ALIYUN.md). Related modules: [Runtime stack](runtime.md), [Deployment](deployment.md), [Verification](verification.md), [Routine operations and guardrails](operations.md).

This runbook documents the lightweight production Aliyun OSS + Aliyun CDN setup, least-privilege RAM policy, cost guardrails, backup/reconciliation checks, and zero-downtime `local_fs` ↔ `aliyun_oss` migration procedure for Custom Session Image & MP4 Video Assets (frozen contract: `docs/API_CONTRACT.md`, issue #183).

> **Owner approval gate:** Per [Routine operations and guardrails](operations.md), creating paid cloud resources (OSS bucket, storage packs, CDN acceleration domain, RAM user/AccessKey, DNS CNAME record) requires explicit **Human Owner approval**. Never provision cloud resources or edit live DNS/ECS without owner sign-off.

## 1. Architecture & Isolation Overview

- **Storage backends:** the backend API uses a pluggable `BlobStore` (`local_fs` default, or `aliyun_oss` for production). Every `media_blobs` database row records its own `storage_backend`, enabling automatic per-blob dual-read during migration.
- **Single private OSS bucket** in the **same region as the ECS** (`cn-hangzhou`, matching ECS `i-bp1fuj3q71x01gqxg6un` in [Environment and preflight](environment.md)):
  - **Zero public-read ACLs** on the bucket or any object (`Block Public Access` enabled).
  - **Strict key-prefix isolation:**
    - `private/blobs/...` (`ATOMS_OSS_PRIVATE_PREFIX=private`) — content-addressed canonical & draft blobs. Accessed **only** by the trusted `backend` container over the ECS internal endpoint (or via short-lived `<= 300s` presigned GET redirects for authenticated console `/api/sessions/{id}/assets/{asset_id}/content`). **Never** exposed through CDN.
    - `public/m/<public_token>/<variant>.<ext>` (`ATOMS_OSS_PUBLIC_PREFIX=public`) — immutable published media snapshots only (`<public_token>` is opaque ≥128-bit random; `agent_preview` is never published). Accessed publicly **only** through Aliyun CDN (`assets.aether.treezh.com/m/...`) with Private Bucket Origin Auth scoped strictly to `public/m/*`.
- **Two OSS endpoints (zero ECS egress fees):**
  - `ATOMS_OSS_INTERNAL_ENDPOINT=https://oss-cn-hangzhou-internal.aliyuncs.com` — used for all backend server-side I/O (`PutObject`, `CopyObject`, `DeleteObject`, `ListObjects`, `GetObject`). Same-region ECS ↔ OSS internal traffic carries **0 RMB/GB** egress fee.
  - `ATOMS_OSS_ENDPOINT=https://oss-cn-hangzhou.aliyuncs.com` — used only to sign short-lived (`<= 300s`) browser-reachable presigned GET URLs for authenticated draft console preview/playback.
- **Trust boundary:** `backend` is the **only** container with `ATOMS_OSS_*` credentials or media volume mounts. `worker` has **zero** OSS credentials and **zero** media mounts (`workspaces/` + `staging/` only). `proxy` mounts only `data/published-media:/srv/media:ro` for LocalFS parity/fallback and has zero OSS credentials or access to `media-blobs/`/`media-uploads/`.

## 2. Step-by-Step Private OSS Bucket Setup (Owner-Approved)

Create one private bucket in `cn-hangzhou` (for example `aether-media-prod-hz`, globally unique across Aliyun OSS):

| Setting | Required Value | Why |
|---|---|---|
| Region | **华东1（杭州） `cn-hangzhou`** | Same region as ECS `i-bp1fuj3q71x01gqxg6un` for free internal endpoint I/O |
| Storage Class | **标准存储 (Standard)** | Supports immediate hot reads, Range/206 playback, and CDN origin fetch without restore delay |
| Redundancy | **本地冗余存储 (LRS)** | Lowest cost for single-region demo workload |
| Bucket ACL | **私有 (Private)** | Zero anonymous access; required by contract |
| Block Public Access (`阻止公共访问`) | **开启 (ON)** | Hard guardrail preventing accidental public ACL or public bucket policy |
| Versioning (`版本控制`) | **关闭 (Disabled)** | Private blobs are content-addressed (`sha256`); published objects use fresh immutable `<public_token>` per publish |
| Server-Side Encryption | **OSS 完全托管 (AES256)** (recommended) | Encryption at rest with zero extra KMS fee |
| CORS | **Not configured (closed)** | Published media serves from CDN; draft presigned `<img>`/`<video>` loads without CORS |

### Optional Cost Pack & Lifecycle Hygiene

- **Optional 40 GB Annual Storage Pack:** Purchase a `40 GB` Standard (LRS) China Mainland storage resource pack (`标准(LRS)本地冗余存储包`) if desired (~9 RMB/year) to keep idle storage costs negligible.
- **Lifecycle rule (Abort Incomplete Multipart Uploads):** Add one lifecycle rule matching the entire bucket (or prefixes `private/` and `public/`) that aborts incomplete multipart uploads **1 day** after initiation (`碎片管理：1 天后删除`), preventing leaked multipart fragments from accruing storage charges.

## 3. Least-Privilege RAM User & Scoped JSON Policy

Never use the root account AccessKey or a broad `AliyunOSSFullAccess` policy for the backend container.

1. In Aliyun RAM Console, create a dedicated RAM user (for example `atoms-demo-media-backend`) with **OpenAPI Access (`使用永久 AccessKey 访问`)** only (console login disabled).
2. Create a custom RAM policy (for example `AtomsDemoMediaBucketRW`) scoped strictly to the single bucket `<BUCKET_NAME>`:

```json
{
  "Version": "1",
  "Statement": [
    {
      "Sid": "ListSingleMediaBucket",
      "Effect": "Allow",
      "Action": [
        "oss:ListObjects",
        "oss:ListMultipartUploads"
      ],
      "Resource": [
        "acs:oss:*:*:<BUCKET_NAME>"
      ]
    },
    {
      "Sid": "ReadWriteSingleMediaBucketObjects",
      "Effect": "Allow",
      "Action": [
        "oss:GetObject",
        "oss:PutObject",
        "oss:DeleteObject",
        "oss:AbortMultipartUpload"
      ],
      "Resource": [
        "acs:oss:*:*:<BUCKET_NAME>/*"
      ]
    }
  ]
}
```

- Replace `<BUCKET_NAME>` with the exact bucket name (no `*` bucket wildcards).
- `oss:GetObject` + `oss:PutObject` authorizes server-side `CopyObject` inside the same bucket during publish snapshotting.
- Explicitly omitted: `oss:DeleteBucket`, `oss:PutBucketAcl`, `oss:PutBucketPolicy`, `oss:PutObjectAcl`, and any non-OSS permissions.
- Attach **only** this policy to `atoms-demo-media-backend`, generate one AccessKey pair, and store `ATOMS_OSS_ACCESS_KEY_ID` and `ATOMS_OSS_ACCESS_KEY_SECRET` solely in `/opt/atoms-demo/.env` (mode `0600`, root-owned) on the ECS. Never commit, print, or pass them to `worker`.

### Defense-in-Depth Bucket Policy (CDN Service Role Prefix Isolation)

After authorizing Aliyun CDN's Private Bucket Origin Auth (`私有 Bucket 回源`) in Section 4, Aliyun's one-click authorization creates the RAM role `AliyunCDNAccessingPrivateOSSRole` (and `AliyunCDNTransCNAccessingPrivateOSSRole` if cross-border / trans-CN acceleration routes are used) with broad account-wide OSS read/list grants. **Confirm the exact role ARN/principal ID created in the RAM Console** after one-click authorization, then attach an OSS Bucket Policy to `<BUCKET_NAME>` that enforces prefix isolation as a second defense layer behind CDN edge rules:

1. **Object-level Explicit Deny** of `oss:GetObject` on `acs:oss:*:<ACCOUNT_UID>:<BUCKET_NAME>/private/*` (prevents CDN from ever reading private blobs even if an edge rule is misconfigured).
2. **Bucket-level Explicit Deny** of `oss:ListObjects` on `acs:oss:*:<ACCOUNT_UID>:<BUCKET_NAME>` (bucket-level resource; CDN only fetches known object keys and never needs bucket listing).
3. **Object-level Allow** of `oss:GetObject` strictly on `acs:oss:*:<ACCOUNT_UID>:<BUCKET_NAME>/public/m/*`.

Example OSS Bucket Policy JSON (replace `<ACCOUNT_UID>` with your Aliyun UID, `<BUCKET_NAME>` with the bucket name, and confirm/include `AliyunCDNTransCNAccessingPrivateOSSRole` in `Principal` if trans-CN acceleration is enabled):

```json
{
  "Version": "1",
  "Statement": [
    {
      "Sid": "DenyCDNReadPrivatePrefix",
      "Effect": "Deny",
      "Principal": [
        "arn:sts::<ACCOUNT_UID>:assumed-role/AliyunCDNAccessingPrivateOSSRole/*"
      ],
      "Action": [
        "oss:GetObject"
      ],
      "Resource": [
        "acs:oss:*:<ACCOUNT_UID>:<BUCKET_NAME>/private/*"
      ]
    },
    {
      "Sid": "DenyCDNListMediaBucket",
      "Effect": "Deny",
      "Principal": [
        "arn:sts::<ACCOUNT_UID>:assumed-role/AliyunCDNAccessingPrivateOSSRole/*"
      ],
      "Action": [
        "oss:ListObjects"
      ],
      "Resource": [
        "acs:oss:*:<ACCOUNT_UID>:<BUCKET_NAME>"
      ]
    },
    {
      "Sid": "AllowCDNReadPublicMediaPrefix",
      "Effect": "Allow",
      "Principal": [
        "arn:sts::<ACCOUNT_UID>:assumed-role/AliyunCDNAccessingPrivateOSSRole/*"
      ],
      "Action": [
        "oss:GetObject"
      ],
      "Resource": [
        "acs:oss:*:<ACCOUNT_UID>:<BUCKET_NAME>/public/m/*"
      ]
    }
  ]
}
```

## 4. Aliyun CDN Acceleration Domain (`assets.aether.treezh.com`)

Configure one Aliyun CDN acceleration domain `assets.aether.treezh.com` under the owner's ICP-filed `treezh.com` zone.

### 4.1 Critical Billing Warning — Origin Type MUST Be `OSS 域名`

> **CRITICAL BILLING PITFALL:** When adding the origin in Aliyun CDN, you **MUST** set **Origin Type (`源站信息类型`) = `OSS 域名`** and select `<BUCKET_NAME>.oss-cn-hangzhou.aliyuncs.com` (Port `443`).
>
> **DO NOT** choose generic `源站域名` (Origin Domain) or `IP`! Using generic `源站域名` causes Aliyun OSS to bill CDN back-to-origin fetches as **external public internet egress (~0.50 RMB/GB)** instead of the much cheaper **CDN back-to-origin OSS rate (~0.15 RMB/GB)**, AND prevents native **Private Bucket Origin Auth (`私有 Bucket 回源`)** from working.

### 4.2 Exact CDN Configuration Checklist

Verify every setting below before pointing DNS CNAME or enabling `ATOMS_MEDIA_PUBLIC_BASE_URL`:

1. **Domain & Origin:**
   - Acceleration domain: `assets.aether.treezh.com` (Business type: `图片小文件` or `大文件下载`; Acceleration region: Mainland China `中国内地` or Global per owner preference).
   - Origin Type: **`OSS 域名`** → `<BUCKET_NAME>.oss-cn-hangzhou.aliyuncs.com`, Protocol: `HTTPS`, Port: `443`.
   - Origin Host (`回源 HOST`): `<BUCKET_NAME>.oss-cn-hangzhou.aliyuncs.com`.
2. **Private Bucket Origin Auth (`私有 Bucket 回源`):**
   - Enable **`私有 Bucket 回源` = ON** (confirm the `AliyunCDNAccessingPrivateOSSRole` — and `AliyunCDNTransCNAccessingPrivateOSSRole` if trans-CN routes apply — authorization in the RAM Console, and pair it with the Defense-in-Depth Bucket Policy in Section 3).
3. **Public Prefix Isolation (`public/m/*` ONLY; deny `private/*`):**
   - **Origin URL Rewrite (`回源配置` → `回源 URL 改写`):**
     - Match rule (regex, scoped strictly to the contract's finite public variant filenames): `^/m/([A-Za-z0-9_-]{22,48}/(?:web\.(?:webp|gif)|thumb\.webp|poster\.webp|source\.(?:jpg|png|webp|gif|mp4)))$` → Rewrite target: `/public/m/$1` (Flag: `break`).
   - **Edge Path Guard (CDN `访问控制` / `EdgeScript` / Rule Engine):**
     - Reject any request whose path does **not** match `^/m/[A-Za-z0-9_-]{22,48}/(?:web\.(?:webp|gif)|thumb\.webp|poster\.webp|source\.(?:jpg|png|webp|gif|mp4))$` with HTTP `404` or `403` at the CDN edge — explicitly blocking `/`, `/m`, `/m/`, bare `/m/<token>`, `/private/*`, `/public/*`, `.`/`..` dot-segment tricks, and internal variants like `agent_preview` before back-to-origin ever runs.
   - Combined with the OSS Bucket Policy denying `private/*` `oss:GetObject` and bucket-level `oss:ListObjects` for `AliyunCDNAccessingPrivateOSSRole`, `private/blobs/*` can never be served by CDN even if a rule is misconfigured.
4. **Range Back-to-Origin (`Range 回源`) & Compression:**
   - **Range Back-to-Origin (`性能优化` → `Range 回源`):** **ON** (mandatory for HTML5 `<video>` seeking and `206 Partial Content` without downloading full 100 MiB MP4s on origin fetch).
   - **Smart Compression (`智能压缩` Gzip / Brotli):** **OFF** for this media-only domain (prevents CPU waste and avoids breaking `Content-Length` / `Accept-Ranges` / `206` responses).
5. **Caching & Required Security Response Headers:**
   - **Cache TTL (`缓存配置`):**
     - Directory `/m`: TTL `31536000` seconds (365 days), weight high (`ignore` query string if desired since variants are path-addressed).
     - **Status Code Caching (`状态码过期时间`):** Keep `404`/`403`/`5xx` negative caching **disabled** (or `<= 10` seconds) so newly published tokens or immediately revoked tokens never get stuck stale at the edge.
   - **`Cache-Control: public, max-age=31536000, immutable` (200/206 ONLY — never blanket on error statuses):**
     - **DO NOT** set `Cache-Control: public, max-age=31536000, immutable` as an unconditional blanket domain-level CDN Custom HTTP Response Header (`自定义 HTTP 响应头`) — Aliyun CDN appends domain-level custom response headers to `404`/`403` responses too, which would cause browsers to cache missing/revoked errors for 1 year.
     - Instead, supply `Cache-Control: public, max-age=31536000, immutable` via **OSS object metadata** on `public/m/...` objects (written by the backend on publish; returned by OSS only on `200`/`206` object hits and never on `404`/`403`), OR scope it explicitly to `200`/`206` responses via CDN Rules Engine.
   - **Custom HTTP Response Headers (`自定义 HTTP 响应头`, safe on all statuses):**
     - `X-Content-Type-Options`: `nosniff`
     - `Content-Security-Policy`: `default-src 'none'; sandbox`
     - `Referrer-Policy`: `no-referrer-when-downgrade`
6. **Referer Anti-Hotlink (`访问控制` → `Referer 防盗链`):**
   - Mode: **Whitelist (`白名单`)**.
   - Allowed domains: `aether.treezh.com`, `atoms.treezh.com` (add localhost only if explicitly needed for staging, not production).
   - **Allow Empty Referer (`允许空 Referer`):** **ON (MANDATORY)** — per `docs/API_CONTRACT.md`, social share crawlers (WeChat, Twitter/X, Slack) fetching `og:image` and clients sending `Referrer-Policy: no-referrer` send an empty `Referer` header and must not receive `403`.
7. **Per-IP Rate Limit (`单 IP 限频` / `QPS 限流`):**
   - Enable per-IP QPS limit (recommended starting point: **60–100 QPS per client IP**, returning `403`/`429` on bursts) to prevent scraping or accidental hotloop amplification.
8. **Cost Guardrails — Usage Cap / Bandwidth Cap + Budget Alert:**
   - **CDN Usage Cap (`用量封顶`):** Enable a hard daily/5-minute cap suitable for the demo (for example, peak bandwidth cap `50 Mbps` or daily traffic cap `50 GB` with action **Stop Serving / Return 403** so a viral leak or DDoS cannot generate runaway bills).
   - **Aliyun Billing Budget Alert (`费用与成本` → `预算管理` + `余额预警`):** Create a monthly budget alert covering OSS + CDN (for example, SMS/email alerts at `50 RMB` and `100 RMB`).
9. **HTTPS Certificate & DNS CNAME:**
   - Enable HTTPS on `assets.aether.treezh.com` using a free DV SSL certificate (Aliyun SSL Certificates / Let's Encrypt), enable **Force HTTPS Redirect (`HTTPS 强制跳转`: HTTP → HTTPS)**, **HTTP/2 = ON**, and **TLS 1.2+ only** (disable TLS 1.0/1.1).
   - With owner approval, add a single DNS **CNAME** record in Alibaba Cloud DNS (`treezh.com` zone):
     - `assets.aether.treezh.com` → `<Aliyun CDN assigned CNAME>` (TTL `600`).
     - Never modify existing `@`, `www`, `MX`, `aether`, or `atoms` records.
10. **CDN Purge on Revocation (`take_site_offline`):**
    - Because `<public_token>` is unique per publish snapshot and never reused, active published URLs never need cache invalidation on update.
    - When a session is taken offline or republished and an old `public/m/<old_token>/...` object is deleted from OSS, purge the revoked prefix via Aliyun CDN `RefreshObjectCaches` (`ObjectType=Directory`, `ObjectPath=https://assets.aether.treezh.com/m/<old_token>/`) if immediate edge eviction is required before natural eviction.

## 5. Server `.env` & Host Directory Preparation

### 5.1 Host Media Directories (Backend + Proxy LocalFS Parity)

Prepare the dedicated media host directories once on the ECS (owned by `root:root`, matching `ops/compose.yaml` and `docs/API_CONTRACT.md`):

```bash
workbench exec -i "$INSTANCE_ID" -r "$REGION_ID" -c "
set -e
install -d -m 0700 /opt/atoms-demo/data/media-blobs
install -d -m 0700 /opt/atoms-demo/data/media-uploads
install -d -m 0755 /opt/atoms-demo/data/published-media /opt/atoms-demo/data/published-media/m
chown -R root:root /opt/atoms-demo/data/media-blobs /opt/atoms-demo/data/media-uploads /opt/atoms-demo/data/published-media
stat -c '%a %U:%G %n' /opt/atoms-demo/data/media-blobs /opt/atoms-demo/data/media-uploads /opt/atoms-demo/data/published-media
"
```

Expected modes and mount visibility:
- `data/media-blobs` (`0700 root:root`): `backend` only — **NEVER** mounted in `worker` or `proxy`.
- `data/media-uploads` (`0700 root:root`): `backend` only — **NEVER** mounted in `worker` or `proxy`.
- `data/published-media` (`0755 root:root`): `backend` rw (via parent `/opt/atoms-demo/data` mount, preserving same-mount hardlink/atomic-rename semantics), `proxy` **read-only** (`/srv/media:ro`) — **NEVER** mounted in `worker`.

### 5.2 Canonical Backend Environment Variables

All media and OSS environment variables are wired in `ops/compose.yaml` to **`backend` ONLY** (and documented in `ops/.env.example`):

| Variable | Default (`local_fs`) | Production (`aliyun_oss` + CDN) | Secret? |
|---|---|---|---|
| `ATOMS_MEDIA_STORAGE_BACKEND` | `local_fs` | `aliyun_oss` | No |
| `ATOMS_MEDIA_PUBLIC_BASE_URL` | *(empty — same-origin `/m/...`)* | `https://assets.aether.treezh.com` | No |
| `ATOMS_MEDIA_BLOBS_DIR` | `/opt/atoms-demo/data/media-blobs` *(fixed in compose)* | `/opt/atoms-demo/data/media-blobs` | No |
| `ATOMS_MEDIA_UPLOADS_DIR` | `/opt/atoms-demo/data/media-uploads` *(fixed in compose)* | `/opt/atoms-demo/data/media-uploads` | No |
| `ATOMS_PUBLISHED_MEDIA_DIR` | `/opt/atoms-demo/data/published-media` *(fixed in compose)* | `/opt/atoms-demo/data/published-media` | No |
| `ATOMS_MEDIA_DISK_MIN_FREE_PCT` | `20` | `20` | No |
| `ATOMS_MEDIA_PRESIGN_TTL_SECONDS` | `300` | `300` (hard max `300`) | No |
| `ATOMS_MEDIA_MAX_CONCURRENT_JOBS` | `2` | `2` | No |
| `ATOMS_OSS_ENDPOINT` | *(empty)* | `https://oss-cn-hangzhou.aliyuncs.com` | No |
| `ATOMS_OSS_INTERNAL_ENDPOINT` | *(empty)* | `https://oss-cn-hangzhou-internal.aliyuncs.com` | No |
| `ATOMS_OSS_BUCKET` | *(empty)* | `<BUCKET_NAME>` | No |
| `ATOMS_OSS_REGION` | *(empty)* | `cn-hangzhou` | No |
| `ATOMS_OSS_ACCESS_KEY_ID` | *(empty)* | `<RAM AccessKey ID>` | **Yes** |
| `ATOMS_OSS_ACCESS_KEY_SECRET` | *(empty)* | `<RAM AccessKey Secret>` | **Yes** |
| `ATOMS_OSS_PRIVATE_PREFIX` | `private` | `private` | No |
| `ATOMS_OSS_PUBLIC_PREFIX` | `public` | `public` | No |

Write OSS secrets directly into `/opt/atoms-demo/.env` (mode `0600`, root-owned) via a mode-`0600` temp file uploaded with `workbench upload` (never echo secrets to stdout or logs). Verify only variable names (`grep -v '^#' /opt/atoms-demo/.env | cut -d= -f1`).

## 6. Pre-Deploy Backup, Reconciliation & Zero-Downtime Migration

### 6.1 Pre-Deploy Backup & DB ↔ Storage Reconciliation

Before deploying any media schema migration or storage switch:

1. **PostgreSQL backup** (mandatory before running `alembic upgrade head`):
   ```bash
   workbench exec -i "$INSTANCE_ID" -r "$REGION_ID" --timeout 300 -c \
     "cd /opt/atoms-demo && mkdir -p backups && \
      docker compose --env-file .env -f current/ops/compose.yaml exec -T postgres \
      sh -c 'pg_dump -U \"\$POSTGRES_USER\" \"\$POSTGRES_DB\"' > backups/pre-$DEPLOY_SHA.sql && \
      ls -lh backups/pre-$DEPLOY_SHA.sql"
   ```
2. **Local media inventory snapshot** (when existing `local_fs` blobs exist):
   ```bash
   workbench exec -i "$INSTANCE_ID" -r "$REGION_ID" --timeout 300 -c \
     "du -sh /opt/atoms-demo/data/media-blobs /opt/atoms-demo/data/published-media /opt/atoms-demo/data/media-uploads && \
      df -h /opt/atoms-demo/data"
   ```
3. **DB ↔ BlobStore reconciliation check:** After the release is up, run the backend's media reconciliation helper inside `backend` to verify zero missing blobs for active DB rows and report any orphaned objects/files (never delete objects blindly before inspecting the report).

### 6.2 Zero-Downtime Migration: `local_fs` → `aliyun_oss`

Because every `media_blobs` row stores its own `storage_backend` (`local_fs` or `aliyun_oss`), dual-read is automatic whenever OSS credentials are configured alongside the mounted local directories:

1. **Provision & preflight OSS + CDN** (Sections 2–4) and verify ECS internal endpoint reachability from `backend` (TCP 443 to `oss-cn-hangzhou-internal.aliyuncs.com`) without printing credentials.
2. **Switch default writer to `aliyun_oss` (dual-read active):**
   - Update `/opt/atoms-demo/.env` (mode `0600`) with:
     - `ATOMS_MEDIA_STORAGE_BACKEND=aliyun_oss`
     - `ATOMS_MEDIA_PUBLIC_BASE_URL=https://assets.aether.treezh.com`
     - `ATOMS_OSS_ENDPOINT`, `ATOMS_OSS_INTERNAL_ENDPOINT`, `ATOMS_OSS_BUCKET`, `ATOMS_OSS_REGION`, `ATOMS_OSS_ACCESS_KEY_ID`, `ATOMS_OSS_ACCESS_KEY_SECRET`
   - Keep `data/media-blobs` and `data/published-media` mounted so existing `local_fs` blobs and existing `/m/...` published sites keep serving with zero interruption.
   - Recreate `backend` only:
     ```bash
     workbench exec -i "$INSTANCE_ID" -r "$REGION_ID" --timeout 300 -c \
       "cd /opt/atoms-demo/current && \
        ATOMS_DEMO_VERSION=$DEPLOY_SHA docker compose --env-file /opt/atoms-demo/.env -f ops/compose.yaml up -d --force-recreate backend"
     ```
   - New uploads now write to `aliyun_oss`; existing `local_fs` blobs still stream transparently via per-blob `storage_backend` dispatch.
3. **Run idempotent backfill with SHA-256 verification:**
   - Execute the backend's backfill helper inside `backend` to copy every `storage_backend = 'local_fs'` blob into `private/blobs/...` in OSS, verify exact SHA-256 match, mirror active `published_snapshot` objects into `public/m/<public_token>/...` in OSS, and atomically flip each verified `media_blobs.storage_backend` row to `'aliyun_oss'`.
   - Re-run until `0` rows remain on `local_fs`:
     ```bash
     workbench exec -i "$INSTANCE_ID" -r "$REGION_ID" -c \
       "cd /opt/atoms-demo/current && \
        docker compose --env-file /opt/atoms-demo/.env -f ops/compose.yaml exec -T postgres \
        sh -c 'psql -U \"\$POSTGRES_USER\" -d \"\$POSTGRES_DB\" -c \"SELECT storage_backend, count(*) FROM media_blobs GROUP BY storage_backend;\"'"
     ```
4. **Verify reconciliation & CDN delivery** (Section 7 below).
5. **Decommission old local blobs safely:**
   - Once `local_fs = 0` in `media_blobs` and reconciliation passes cleanly, old files in `data/media-blobs/` may be archived and removed with owner approval.
   - **Important for `data/published-media/`:** Sites published *before* switching `ATOMS_MEDIA_PUBLIC_BASE_URL` embedded root-relative `/m/<public_token>/...` URLs in their static `dist/` bundles. Keep Caddy's `/m/*` route and `data/published-media/m/` read-only until all such legacy published sites have been republished (updating their bundles to `https://assets.aether.treezh.com/m/...`) or deleted.

### 6.3 Zero-Downtime Reverse Migration / Rollback: `aliyun_oss` → `local_fs`

If OSS/CDN must be rolled back without downtime:

1. Ensure host disk free space under `/opt/atoms-demo/data` has ample headroom (`>> 20%` watermark after copying OSS blobs back).
2. Keep `ATOMS_OSS_*` credentials in `/opt/atoms-demo/.env` (so dual-read continues serving existing `aliyun_oss` rows), flip `ATOMS_MEDIA_STORAGE_BACKEND=local_fs` and `ATOMS_MEDIA_PUBLIC_BASE_URL=`, and recreate `backend`.
3. Run reverse backfill (`aliyun_oss` → `local_fs`) verifying SHA-256 for every private blob and mirroring active `public/m/<public_token>/...` objects into `data/published-media/m/`.
4. Verify `SELECT storage_backend, count(*) FROM media_blobs GROUP BY storage_backend;` reports `aliyun_oss = 0` and confirm `/m/<token>/...` serves `200`/`206` via Caddy.
5. Only after all active sites and blobs are served locally, remove `ATOMS_OSS_*` credentials from `/opt/atoms-demo/.env` and recreate `backend`.

## 7. Post-Provisioning Verification Checklist

Run these checks after enabling OSS + CDN (never print credentials or secret headers):

1. **Public CDN immutable delivery & `Range`/`206`:**
   ```bash
   # Full GET headers on a published image/video variant:
   curl -sSI "https://assets.aether.treezh.com/m/<public_token>/source.mp4"
   # Expect: HTTP/2 200, Accept-Ranges: bytes, Content-Type: video/mp4,
   # Cache-Control: public, max-age=31536000, immutable,
   # X-Content-Type-Options: nosniff,
   # Content-Security-Policy: default-src 'none'; sandbox,
   # Referrer-Policy: no-referrer-when-downgrade, and NO Content-Encoding: gzip/br.

   # Range request (video seeking):
   curl -sS -D - -o /dev/null -H "Range: bytes=0-65535" \
     "https://assets.aether.treezh.com/m/<public_token>/source.mp4"
   # Expect: HTTP/2 206, Content-Range: bytes 0-65535/<total>, Content-Length: 65536.
   ```
2. **Prefix isolation (`private/*` denied) & no immutable caching on `404`:**
   ```bash
   for p in '/' '/m' '/m/' '/m/does-not-exist-0123456789/..' '/private/' '/private/blobs/test' '/public/m/'; do
     curl -sS -o /dev/null -w "$p -> %{http_code}\n" "https://assets.aether.treezh.com$p"
   done
   # Expect: 403 or 404 for every path (NEVER 200 or XML bucket listing).

   # Verify missing object 404 does NOT carry immutable Cache-Control:
   curl -sSI "https://assets.aether.treezh.com/m/does-not-exist-0123456789/web.webp"
   # Expect: HTTP/2 404 and NO `Cache-Control: ... immutable` header.
   ```
3. **Referer anti-hotlink (empty allowed, foreign blocked):**
   ```bash
   # Empty Referer (social share crawler / no-referrer client) -> 200
   curl -sS -o /dev/null -w "empty -> %{http_code}\n" \
     "https://assets.aether.treezh.com/m/<public_token>/web.webp"
   # Canonical origin Referer -> 200
   curl -sS -o /dev/null -w "aether -> %{http_code}\n" \
     -H "Referer: https://aether.treezh.com/" \
     "https://assets.aether.treezh.com/m/<public_token>/web.webp"
   # Foreign Referer -> 403
   curl -sS -o /dev/null -w "foreign -> %{http_code}\n" \
     -H "Referer: https://evil.example.com/" \
     "https://assets.aether.treezh.com/m/<public_token>/web.webp"
   ```
4. **Worker & Proxy isolation + Log hygiene:**
   - Confirm `worker` container env names contain ZERO `ATOMS_OSS_*`, `ATOMS_MEDIA_*`, or `ATOMS_PUBLISHED_MEDIA_DIR`, and `worker` mounts ONLY `workspaces` + `staging`.
   - Confirm `proxy` mounts ONLY `published` + `published-media` read-only (never `media-blobs` or `media-uploads`).
   - Run the secret/header log scan in [Verification](verification.md) confirming zero OSS AccessKey ID/Secret values or presigned URL query strings appear in any container log.
