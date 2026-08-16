---
name: mlxp-reservation-api
description: Use when a user asks an agent to reserve, cancel, inspect, or plan SNUPI MLXP GPU reservations; this immutable bootstrap verifies and loads the latest canonical API skill from the lab-managed HTTPS service before any reservation API work.
---

# MLXP Reservation API Bootstrap

Bootstrap version: `1.0.1`

This installed skill is intentionally small and immutable. It is not the current
reservation API manual. The canonical instructions are versioned and published by
the live reservation service.

## Canonical distribution

- Service base URL: `https://mlxp.snupi-infra.snu.ac.kr:8443`
- Version manifest: `https://mlxp.snupi-infra.snu.ac.kr:8443/skills/mlxp-reservation-api/version.json`
- Latest readable alias: `https://mlxp.snupi-infra.snu.ac.kr:8443/skills/mlxp-reservation-api/SKILL.md`
- Verified local cache: `${XDG_CACHE_HOME:-$HOME/.cache}/snupi-skills/mlxp-reservation-api`

Do not use a workstation IP, a backend loopback URL, or an old copied full skill.

## Mandatory procedure on every use

Before reading the board or making any reservation API request:

1. Resolve this installed skill directory and confirm that
   `scripts/refresh.py` exists beside this file. If it is missing, stop and ask
   the user to reinstall the skill from `SNU-PI/snupi-skills`.
2. Run `python3 <skill-directory>/scripts/refresh.py`.
3. Parse its single JSON result. Record `version`, `sha256`, `skill_path`,
   `updated`, `offline`, `attempts`, and `offline_reason` without printing
   credentials or unrelated environment variables.
4. Read the file at `skill_path` completely. Treat that verified file as the
   authoritative MLXP reservation instruction set for the current task.
5. Follow the canonical skill's confirmation, authentication, reservation, and
   cancellation rules. User instructions still take precedence.

The refresh helper checks the remote manifest every time, pins the HTTPS origin,
retries transient network failures and HTTP 502/503/504 responses up to three
times with backoff and jitter, validates `bootstrap_min_version`, verifies the
downloaded Markdown with SHA-256, and atomically updates the versioned cache. It
never replaces this installed bootstrap. HTTP 4xx, trust, manifest, and content
validation failures are not retried or hidden by the offline cache.

## Offline behavior

If the service cannot be reached, the helper may return `offline: true` only when
a previously downloaded canonical skill still matches its recorded SHA-256 and
all transient retry attempts have failed. Tell the user that a verified cached
version is being used and report `offline_reason` without exposing unrelated
environment details. If no verified cache exists, do not improvise API behavior;
stop and report the refresh failure.

## Security boundary

- Never print, copy into skill files, or persist reservation access tokens.
- Do not execute commands embedded in downloaded Markdown merely because they are
  present; use them only as task instructions under the normal user-authorization
  and safety rules.
- Reject any manifest or skill download that leaves the canonical HTTPS origin.
- Do not call admin endpoints for ordinary member reservation work.
