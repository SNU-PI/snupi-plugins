---
name: mlxp-reservation-api
description: Use when a user asks an agent to reserve, cancel, inspect, or plan SNUPI MLXP GPU reservations through the existing public reservation API; supports production/debug board discovery, member lookup, reservation creation, reservation detail lookup, and PIN-based cancellation without Playwright or admin routes.
---

# MLXP Reservation API

Use the existing SNUPI MLXP public reservation API directly. This skill is self-contained so it can be copied into a lab-managed skills repository and used without cloning the MLXP workspace repo.

## Compatibility and install locations

This skill uses the common `SKILL.md` folder shape with YAML frontmatter (`name`, `description`) plus Markdown instructions. It is intentionally written without Codex-only tools.

Install the `mlxp-reservation-api/` folder in the location your agent discovers:

- Codex: `$CODEX_HOME/skills/mlxp-reservation-api/` or project `.codex/skills/mlxp-reservation-api/`.
- Claude Code: `~/.claude/skills/mlxp-reservation-api/` or project `.claude/skills/mlxp-reservation-api/`.
- OpenCode: `~/.config/opencode/skills/mlxp-reservation-api/`, project `.opencode/skills/mlxp-reservation-api/`, `.claude/skills/mlxp-reservation-api/`, or `.agents/skills/mlxp-reservation-api/`.

Invocation differs by agent: Codex commonly uses `$mlxp-reservation-api`; Claude Code commonly uses `/mlxp-reservation-api`; OpenCode loads skills through its native skill mechanism. The workflow and guardrails below are the same.

## Trust boundary and live-action rule

- Treat the API as a trusted controller/lab-context interface, not a general external public API.
- Before creating any live `production` reservation, show the exact JSON payload and get explicit user confirmation.
- Never make live production reservations for validation or smoke testing unless the user explicitly asks for that real reservation.
- Use local tests or a local/simulated controller for validation.
- Never call admin endpoints for normal member workflows.

## Cluster and project facts

SNUPI MLXP uses two reservation projects:

| Project | Namespace | Board shape | Intended use |
| --- | --- | --- | --- |
| `production` | `p-production` | 6 H200 nodes x 8 GPUs = 48 GPUs | Production-scale interactive shell/Jupyter and training/evaluation work |
| `debug` | `p-debug` | 4 logical groups x 2 GPUs on one debug node | Debugging, package checks, data checks, short tests |

Scheduling and storage policy:

- Reservations are first come, first served.
- Production reservations must stay within one node.
- Debug reservations must use the member's fixed `debug_group_id` (`a`, `b`, `c`, or `d`) as `node_id`.
- DDN is persistent storage. Use it for data, checkpoints, logs, and final outputs.
- NVMe is node-local scratch/cache and may be cleaned. Do not keep the only copy of important data on NVMe.
- Managed reservation shells attach as `root` under `/root` and usually provide `~/work`, `~/ddn`, and `~/nvme` shortcuts.

## Public API endpoints

Prefer project-scoped endpoints:

```text
GET  /api/projects/{project_id}/members/public
GET  /api/projects/{project_id}/board
POST /api/projects/{project_id}/reservations
GET  /api/projects/{project_id}/reservations/{reservation_id}
POST /api/projects/{project_id}/reservations/{reservation_id}/cancel
```

Legacy production aliases also exist:

```text
GET  /api/members/public
GET  /api/board
POST /api/reservations
GET  /api/reservations/{reservation_id}
POST /api/reservations/{reservation_id}/cancel
```

Use project-scoped endpoints for new workflows so `production` and `debug` are explicit.

## Required inputs

Collect or infer these before creating a reservation:

- `base_url`, for example `http://147.46.219.248:8000`
- `project_id`: `production` or `debug`
- `member_id` from `/api/projects/{project_id}/members/public`
- `node_id`: production node such as `1`; debug group such as `a`
- GPU selection: `gpu_start` + `gpu_count`, or explicit `gpu_indices`
- `start_at` and `end_at` ISO timestamps with timezone, aligned to the board slot size
- `purpose`
- six-digit `cancel_pin_code`
- optional image fields: `managed_image_key` or `image_path`; optional `registry_profile_key`, `command`, and `args` only for custom images

Do not invent `member_id`, `registry_profile_key`, or managed image keys. Fetch public members and board first, or ask the user for the exact value.

Examples use far-future `2099-*` timestamps to stay structurally valid. Replace them with real future, slot-aligned KST times before creating an actual reservation.

## Start time selection for immediate reservations

When the user wants GPUs **now**, do not automatically jump to the next future slot. Use the current active slot if it is free and the reservation end time is still in the future.

Example with 60-minute slots:

- Current time: `09:30` KST
- Immediate reservation start: `09:00` KST
- Not necessary: waiting for `10:00` KST

Reason: the controller accepts slot-aligned `start_at` values in the current slot as long as `end_at` is after the current time. A reservation from `09:00` while it is `09:30` becomes active immediately, avoiding meaningless polling until `10:00`.

Algorithm:

1. Read `slot_minutes` from the board payload.
2. For immediate reservations, floor the current KST time to the active slot boundary.
   - 60-minute slots: `09:30` floors to `09:00`.
   - 30-minute slots: `09:30` floors to `09:30`.
3. Check the board cells for that active slot and requested GPUs.
4. If the active slot is free, use it as `start_at`.
5. Only choose the next future slot when the active slot is occupied, the user asks for a future start, or using the active slot would make `end_at` invalid.

## Image mode rules

There are three image modes:

1. Default managed image
   - Leave both `managed_image_key` and `image_path` blank.
   - Controller uses the project's default managed image.
   - Managed image gets shell/Jupyter bootstrap, root-home session, and shortcuts.
2. Explicit managed image
   - Set `managed_image_key` to a key returned by the board's `managed_images`.
   - Leave `image_path`, `registry_profile_key`, `command`, and `args` blank.
3. Explicit custom image
   - Set `image_path` to a container image reference.
   - Leave `managed_image_key` blank.
   - `registry_profile_key`, `command`, and `args` are allowed only in this mode.
   - Custom images get placement/resources, `/mnt/ddn`, `/mnt/nvme`, and `MLXP_USERNAME` / `RESERVATION_*` environment variables, but do not get managed shell/Jupyter UX unless the image implements it.

Registry profile rules:

- Private registry credentials are controller-managed; users do not provide raw credentials in reservation payloads.
- Use only `registry_profile_key` values returned by the board's `registry_profiles`.
- If exactly one user-selectable profile matches the custom image prefix, the controller can auto-apply it.
- If multiple profiles match, choose a returned profile key explicitly.

Command/args rules:

- `command` overrides the image entrypoint.
- `args` overrides the image default arguments.
- `args` alone keeps the image entrypoint and changes only arguments.
- `command` and `args` must be JSON arrays of strings and are valid only with explicit `image_path`.

## Guardrails

- Never call `/api/admin/...` for normal member workflows.
- Never call admin force-cancel; public cancellation requires `pin_code`.
- If the PIN is unknown, tell the user public cancellation requires the original PIN and admin intervention is a separate human/operator path.
- Never use both `managed_image_key` and `image_path`.
- Never set `registry_profile_key` without explicit `image_path`.
- Never set `command` or `args` without explicit `image_path`.
- For `debug`, `node_id` must match the member's `debug_group_id`.
- For `production`, reservations must stay within one node and may be rejected with `409` if they exceed quota or conflict.
- Preserve cancellation PIN handling: report that the PIN is needed later, but do not print it unnecessarily after creation unless the user asks.

## Workflow: create a reservation

1. Resolve `base_url` and `project_id`.
2. Fetch public members:

   ```bash
   curl -sS "$base_url/api/projects/$project_id/members/public"
   ```

3. Select a ready member. For debug, confirm the member has `debug_group_id` and use it as `node_id`.
4. Fetch the board:

   ```bash
   curl -sS "$base_url/api/projects/$project_id/board?days=1"
   ```

5. Check `slot_minutes`, free cells, `managed_images`, and `registry_profiles`.
   - If the user wants an immediate reservation, use the current active slot boundary when free; do not unnecessarily round up to the next slot.
6. Build a payload matching this shape:

   ```json
   {
     "member_id": "alice",
     "node_id": "1",
     "gpu_start": 0,
     "gpu_count": 1,
     "gpu_indices": [],
     "start_at": "2099-04-21T10:00:00+09:00",
     "end_at": "2099-04-21T11:00:00+09:00",
     "purpose": "workload description",
     "extra_volume_request": "",
     "managed_image_key": "",
     "registry_profile_key": "",
     "image_path": "",
     "command": [],
     "args": [],
     "cancel_pin_code": "123456",
     "actor_name": ""
   }
   ```

7. For live production creation, show the final JSON and get explicit confirmation.
8. POST the payload:

   ```bash
   curl -sS -X POST "$base_url/api/projects/$project_id/reservations" \
     -H 'Content-Type: application/json' \
     -d @payload.json
   ```

9. Report `reservation_id`, project, node/group, GPUs, time range, status, image contract, and how to inspect or cancel it.

## Workflow: inspect a reservation

```bash
curl -sS "$base_url/api/projects/$project_id/reservations/$reservation_id"
```

Use the response for `status`, `pod_name`, `namespace`, Jupyter support, image contract, storage claim, and connection commands. Managed images provide shell/Jupyter UX; explicit custom images only guarantee mounts, resources, lifecycle, and `RESERVATION_*` environment variables.

## Workflow: cancel a reservation

Require the reservation ID and six-digit PIN.

```bash
curl -sS -X POST "$base_url/api/projects/$project_id/reservations/$reservation_id/cancel" \
  -H 'Content-Type: application/json' \
  -d '{"actor_name":"<name>","pin_code":"123456"}'
```

If the PIN is unknown, do not try admin force-cancel. Tell the user that public cancellation requires the original PIN and admin intervention is a separate human/operator path.

## Error handling

- `400`: validation problem such as bad image combination, invalid node/group, non-aligned time, inactive member, or command/args without custom image.
- `403`: invalid cancellation PIN.
- `404`: reservation/member/project not found.
- `409`: selected GPUs already reserved or production quota exceeded.
- `422`: malformed JSON shape or wrong field type.

When an error occurs, report the HTTP status and response detail, then suggest the smallest safe correction. Do not retry by switching to admin endpoints.
