# Access and Credentials

Part of the [Aliyun operations index](../../ALIYUN.md). Read the key rules there first. Environment details: [Environment and preflight](environment.md).

## Aliyun CLI

Check that the CLI and profile exist:

```bash
command -v aliyun
aliyun configure list          # shows the profile list; the active one is marked *
aliyun sts GetCallerIdentity   # proves the active credentials work
```

- Use the active profile. The current profile is `default` (AK mode, `cn-hangzhou`); still confirm with `aliyun configure list` before acting. If another profile must be selected, use `aliyun --profile <name> ...` and record the name in local, git-ignored `ops/target.env`.
- `aliyun configure list` masks the access key. Never run commands that print `access-key-secret` or `sts-token`, never `cat ~/.aliyun/config.json`, and never paste credentials into an issue, PR, Orca message, terminal log, or `ops/target.env`.
- If the profile is missing, invalid, or expired, stop and ask the owner. Do not run `aliyun configure`, create a RAM user/AccessKey, or switch accounts on your own.
- Prefer least-privilege RAM credentials/roles already set up by the owner. Never use the root account's AccessKey.
- The Alibaba Cloud CLI profile is for the **control plane** (discovery, security groups, instance state). The approved shell path is Workbench CLI; public SSH 22 is closed. Do not create new SSH keys or reopen 22/3389 without owner approval.

## Workbench CLI

Workbench CLI is installed and is the shell path. Its configuration is separate from the Aliyun CLI profile:

```bash
workbench list ecs -r "$REGION_ID"
workbench exec -i "$INSTANCE_ID" -r "$REGION_ID" -c "hostname && cat /etc/os-release"
workbench upload <local-file> <remote-path> -i "$INSTANCE_ID" -r "$REGION_ID"
workbench download <remote-path> [local-path] -i "$INSTANCE_ID" -r "$REGION_ID"
```

- Workbench has its own `~/.workbench/config.json` and AccessKey. Rotating the Aliyun CLI AccessKey does not update Workbench. If Workbench reports `InvalidAccessKeyId`, check its stored AccessKey; if it reports `EntityNotExist.Role`, check its `ram_role_arn`.
- The current Workbench profile uses `RamRoleArn` with `admin-role`. `workbench config --mode AliyunCLI` is an alternative that reuses the valid `~/.aliyun/config.json` profile.
- `workbench list`/`exec`/`upload` were verified on 2026-12-18; see [Environment and preflight](environment.md).
- Keep local credential/config directories at `0700` and their config files at `0600`. Never commit them or copy their contents into the repo.

## No public SSH

- Only 80/443 (plus ICMP) are public; SSH 22 and RDP 3389 are closed.
- Use Workbench for shell access. Do not reopen 22/3389 without explicit owner approval; if an exception is approved, remove it immediately after use.
- Do not create or install new SSH keys or credentials on the server without owner approval.
