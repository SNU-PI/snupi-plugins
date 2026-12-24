# SNUPI Lab Agent Plugins

SNUPI Lab distributes its official agent skills through the private
`SNU-PI/snupi-plugins` repository. You need GitHub access before installing.
The repository rename preserves the `SNUPI` marketplace and the
`snupi-skills@SNUPI` plugin ID.

## Available skills

| Skill | Purpose |
| --- | --- |
| `snupi-guide` | Check SNUPI project storage usage, limits and paths before downloads, extraction or training. |
| `mlxp-reservation-api` | Install an immutable bootstrap that securely refreshes the current SNUPI MLXP reservation API instructions on every use. |
| `snupi-presentation-slides-en` | Generate English SNUPI Lab research presentation decks with the lab HTML slide template and `slides-grab` workflow. |
| `snupi-presentation-slides-ko` | Generate Korean SNUPI Lab research presentation decks with the lab HTML slide template and `slides-grab` workflow. |

## Install the plugin

To install all skills together, use the commands for your agent.

### Claude Code

Run these commands in Claude Code.

```text
/plugin marketplace add SNU-PI/snupi-plugins
/plugin install snupi-skills@SNUPI
```

### Codex

Run these commands in a terminal. If Codex cannot discover the marketplace, use the individual skill URLs below.

```sh
codex plugin marketplace add SNU-PI/snupi-plugins
codex plugin add snupi-skills@SNUPI
```

## Install an individual skill in Codex

Give Codex the `$skill-installer` line for the skill you need.

```text
$skill-installer install https://github.com/SNU-PI/snupi-plugins/tree/main/skills/snupi-guide
$skill-installer install https://github.com/SNU-PI/snupi-plugins/tree/mlxp-reservation-api-bootstrap-v1.0.1/skills/mlxp-reservation-api
$skill-installer install https://github.com/SNU-PI/snupi-plugins/tree/main/skills/snupi-presentation-slides-en
$skill-installer install https://github.com/SNU-PI/snupi-plugins/tree/main/skills/snupi-presentation-slides-ko
```

## Skill updates

### SNUPI storage guide

Install or update the SNUPI CLI before using `snupi-guide`. On every use the
agent runs `snupi skill refresh snupi-guide` without a login. The CLI verifies
the guide from `https://snupi-infra.snu.ac.kr:8443/skills/snupi-guide/` with
SHA-256 and caches it. If the CLI returns a verified offline copy, the agent
reports the cached version and `offline_reason`. If refresh fails or returns
an invalid result, the agent stops.

### MLXP reservation skill

`mlxp-reservation-api` is installed only once. Its local `SKILL.md` records the
bootstrap version and runs the bundled `scripts/refresh.py` before each use. The
helper checks the lab-managed HTTPS version manifest, verifies the canonical
skill with SHA-256, and stores versioned instructions under
`~/.cache/snupi-skills/mlxp-reservation-api` (or `$XDG_CACHE_HOME`).
Transient connection failures and HTTP 502/503/504 responses are retried up to
three times with backoff and jitter before a verified cache is used.

API changes are published by the reservation service at:

```text
https://mlxp.snupi-infra.snu.ac.kr:8443/skills/mlxp-reservation-api/version.json
```

Members do not need to copy a new `SKILL.md` for normal API instruction updates.
Reinstallation is required only when the manifest reports that the installed
bootstrap version is too old.

## Example usage

Invoke an installed skill by name in your Codex prompt.

```text
Use $snupi-guide to explain how to check my project's free space and where to extract a 100 GB dataset.
```

```text
Using $mlxp-reservation-api skill, reserve 2 GPUs in the production project. You can use any available node inside the production project.
```

```text
Using $snupi-presentation-slides-en skill, create an English research presentation deck from paper.pdf
```

```text
Using $snupi-presentation-slides-ko skill, create a Korean seminar presentation deck from presentation_brief.md
```

## Troubleshooting private repository access

If installation fails with a permission or not-found error, confirm your
GitHub account has access to `SNU-PI/snupi-plugins` and authenticate locally
before retrying.

## Maintaining this repository

- Keep one skill per folder under `skills/`.
- Keep each skill self-contained: `SKILL.md`, optional `agents/openai.yaml`, and any required `references/`, `scripts/`, or `assets/`.
- Do not commit generated dependency folders such as `node_modules/`; document setup steps inside the skill instead.
