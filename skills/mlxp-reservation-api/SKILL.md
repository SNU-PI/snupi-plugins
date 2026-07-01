---
name: mlxp-reservation-api
description: Use when a user asks an agent to reserve, cancel, inspect, or plan SNUPI MLXP GPU reservations through the authenticated reservation API; supports production/debug board discovery, reservation creation, reservation detail lookup, owner/admin cancellation, my-page data lookup, and personal API token workflows without Playwright.
---

# MLXP Reservation API

Use the authenticated SNUPI MLXP reservation API directly.

## Trust boundary and live-action rule

- Treat the API as an internal SNUPI controller/lab-context interface, not a public internet API.
- Before creating any live `production` reservation, show the exact JSON payload and get explicit user confirmation.
- Never make live production reservations for validation unless the user explicitly asks for that real reservation.
- Prefer personal API tokens for CLI/script workflows.
- Do not use admin override endpoints for normal member tasks.

## Auth model

- Browser/UI auth uses `POST /api/auth/login` and a session cookie.
- API/CLI auth uses `Authorization: Bearer <personal-api-token>`.
- Personal API tokens are created, revoked, and regenerated through `/api/me/tokens` after an authenticated session exists.
- If the user does not already have a token, instruct them to sign in through the web UI and create one from **My Page**, or use the login endpoint with a cookie jar only when they explicitly want a script-managed session bootstrap.
- First-login password rotation can block board access until the user changes the admin-issued initial password.

## Cluster and project facts

| Project | Namespace | Board shape | Intended use |
| --- | --- | --- | --- |
| `production` | `p-production` | 6 H200 nodes x 8 GPUs = 48 GPUs | Production-scale interactive shell/Jupyter and training/evaluation work |
| `debug` | `p-debug` | 1 H200 node x 8 GPUs = 8 GPUs | Debugging, package checks, data checks, short tests |

Scheduling and storage policy still hold:

- Production reservations must stay within one node.
- Debug reservations use the single `debug` node and may select any free GPU indices `0..7`.
- Debug reservation admission enforces the authenticated member's `debug_gpu_quota` concurrent GPU cap, normally `2` GPUs.
- DDN is persistent storage; NVMe is volatile node-local scratch/cache.
- Managed reservation shells attach as `root` under `/root` and usually provide `~/work`, `~/ddn`, and `~/nvme` shortcuts.

## Preferred endpoints

```text
POST /api/auth/login
POST /api/auth/logout
GET  /api/auth/me
POST /api/auth/change-password
GET  /api/projects/{project_id}/board
POST /api/projects/{project_id}/reservations
GET  /api/projects/{project_id}/reservations/{reservation_id}
POST /api/projects/{project_id}/reservations/{reservation_id}/cancel
GET  /api/me
GET  /api/me/requests
POST /api/me/requests
GET  /api/me/tokens
POST /api/me/tokens
DELETE /api/me/tokens/{token_id}
POST /api/me/tokens/{token_id}/regenerate
```

Legacy production aliases for board/create/detail/cancel still exist, but prefer project-scoped endpoints for new workflows.

## Required inputs

Collect or infer these before creating a reservation:

- `base_url`, for example `http://147.46.219.248:8000`
- auth mode:
  - preferred: `api_token`
  - optional interactive/script bootstrap: `login` + `password` with cookie jar
- `project_id`: `production` or `debug`
- `node_id`: production node such as `1`; for debug use `debug`
- GPU selection: `gpu_start` + `gpu_count`, or explicit `gpu_indices`
- `start_at` and `end_at` ISO timestamps with timezone, aligned to the board slot size
- `purpose`
- optional image fields: `managed_image_key` or `image_path`; optional `registry_profile_key`, `command`, and `args` only for custom images

Do not invent `managed_image_key` or `registry_profile_key`. Read them from the board payload.

For normal non-admin flows, do not depend on inventing `member_id`; the controller binds creates/cancels to the authenticated principal.

Use `POST /api/me/requests` rather than board payload hacks when the user needs:

- more production GPU quota (`gpu_quota_increase`)
- reviewed extra DDN (`extra_ddn`)

Debug quota is not connected to the request flow. Do not create production quota requests to increase debug capacity.

## Guardrails

- Never call `/api/admin/...` for normal member workflows.
- Never rely on legacy cancellation PIN logic for current workflows.
- Never use both `managed_image_key` and `image_path`.
- Never set `registry_profile_key` without explicit `image_path`.
- Never set `command` or `args` without explicit `image_path`.
- For `debug`, use `node_id: "debug"` and choose only free GPU indices from `0..7`.
- For `debug`, overlapping reservations for the same member must not exceed the member's `debug_gpu_quota`; quota changes, overrides, grants, and GPU-hours budgets do not apply.
- For `production`, reservations must stay within one node and may still be rejected with `409` if they exceed quota or conflict.
- If `GET /api/auth/me` says `requires_password_change=true`, stop normal board/API work and direct the user to rotate the password first.

## Workflow: session bootstrap (only when needed)

Use only when the user explicitly wants script-managed login rather than an existing token.

```bash
curl -sS -X POST "$base_url/api/auth/login" \
  -H 'Content-Type: application/json' \
  -c cookies.txt \
  -d '{"login":"alice","password":"secret"}'
```

Then inspect auth state:

```bash
curl -sS "$base_url/api/auth/me" -b cookies.txt
```

If the response requires password change, do not continue with reservations or token minting until the password is updated.

## Workflow: create or rotate a token

From an authenticated session:

```bash
curl -sS -X POST "$base_url/api/me/tokens" \
  -H 'Content-Type: application/json' \
  -b cookies.txt \
  -d '{"label":"cli"}'
```

The returned raw token is shown only once. Store it securely.

## Workflow: inspect the board

With a token:

```bash
curl -sS "$base_url/api/projects/$project_id/board?days=1" \
  -H "Authorization: Bearer $RESERVATION_API_TOKEN"
```

Check:

- `slot_minutes` / `slot_label`
- free cells in `rows[].cells[]`
- `managed_images`
- `registry_profiles`

## Workflow: create a reservation

1. Resolve `base_url` and `project_id`.
2. Confirm auth state (`/api/auth/me`) or use a personal API token.
3. Fetch the board.
4. Build a payload matching this shape:

```json
{
  "node_id": "1",
  "gpu_start": 0,
  "gpu_count": 1,
  "gpu_indices": [],
  "start_at": "2099-04-21T10:00:00+09:00",
  "end_at": "2099-04-21T11:00:00+09:00",
  "purpose": "workload description",
  "managed_image_key": "",
  "registry_profile_key": "",
  "image_path": "",
  "command": [],
  "args": [],
  "actor_name": ""
}
```

5. For live production creation, show the exact payload and get explicit confirmation.
6. POST the payload:

```bash
curl -sS -X POST "$base_url/api/projects/$project_id/reservations" \
  -H 'Content-Type: application/json' \
  -H "Authorization: Bearer $RESERVATION_API_TOKEN" \
  -d @payload.json
```

7. Report `reservation_id`, project, node, GPUs, time range, status, image contract, and how to inspect or cancel it.

## Workflow: create a reviewed member request

GPU quota increase:

```bash
curl -sS -X POST "$base_url/api/me/requests" \
  -H 'Content-Type: application/json' \
  -H "Authorization: Bearer $RESERVATION_API_TOKEN" \
  -d '{
    "request_type": "gpu_quota_increase",
    "requested_gpu_quota": 4,
    "requested_hours": 8,
    "reason": "multi-node training",
    "checklist_gpu_count_not_overestimated": true,
    "checklist_multi_gpu_ready": true,
    "checklist_high_utilization_expected": true
  }'
```

Extra DDN:

```bash
curl -sS -X POST "$base_url/api/me/requests" \
  -H 'Content-Type: application/json' \
  -H "Authorization: Bearer $RESERVATION_API_TOKEN" \
  -d '{
    "request_type": "extra_ddn",
    "requested_size": "5Ti",
    "reason": "shared project dataset"
  }'
```

## Workflow: inspect a reservation

```bash
curl -sS "$base_url/api/projects/$project_id/reservations/$reservation_id" \
  -H "Authorization: Bearer $RESERVATION_API_TOKEN"
```

Use the response for `status`, `pod_name`, `namespace`, Jupyter support, image contract, storage claim, and connection commands.

## Workflow: cancel a reservation

Current cancellation is owner-or-admin authorized; PINs are not part of the normal flow.

```bash
curl -sS -X POST "$base_url/api/projects/$project_id/reservations/$reservation_id/cancel" \
  -H 'Content-Type: application/json' \
  -H "Authorization: Bearer $RESERVATION_API_TOKEN" \
  -d '{"actor_name":"Alice"}'
```

If the request returns `403`, do not try admin override unless the user explicitly asked for an admin workflow and the caller truly is an admin.

## Workflow: inspect my-page data

```bash
curl -sS "$base_url/api/me" \
  -H "Authorization: Bearer $RESERVATION_API_TOKEN"
```

Use this for:

- current reservations
- production quota / budget / utilization data
- recent resource requests
- personal or dedicated DDN claim summaries when available
- authenticated user info

## Error handling

- `400`: validation problem such as bad image combination, invalid node, non-aligned time, or password-change validation.
- `401`: missing or invalid session/token.
- `403`: password change required, non-owner trying to cancel, or non-admin using admin routes.
- `404`: reservation/token/member-scoped resource not found.
- `409`: selected GPUs already reserved, production quota exceeded, or debug concurrent GPU cap exceeded.
- `410`: retired legacy behavior such as shared admin unlock.
- `422`: malformed JSON shape or wrong field type.

When an error occurs, report the HTTP status and response detail, then suggest the smallest safe correction. Do not switch to admin endpoints automatically.

## References

- `docs/reservation-api-guide.md`
- `docs/overview.md`
- `docs/user-guide.md`
- `docs/custom-image-guide.md`
