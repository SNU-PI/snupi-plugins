# SNUPI Lab Agent Plugins

To install SNUPI Lab's official agent skills from GitHub, you need access to
the public `SNU-PI/snupi-plugins` repository.
The repository rename preserves the `SNUPI` marketplace and the
`snupi-skills@SNUPI` plugin ID.

## Available skills

| Skill | Purpose |
| --- | --- |
| `snupi-guide` | Check SNUPI project storage usage, limits and paths before downloads, extraction or training. |
| `mlxp-reservation-api` | Install an immutable bootstrap that securely refreshes the current SNUPI MLXP reservation API instructions on every use. |
| `snupi-presentation-slides-en` | Generate English SNUPI Lab research presentation decks with the lab HTML slide template and `slides-grab` workflow. |
| `snupi-presentation-slides-ko` | Generate Korean SNUPI Lab research presentation decks with the lab HTML slide template and `slides-grab` workflow. |

## Choose an installation method

Use one installation method per agent. If you already have the skill,
skip the second installation.

`snupi-guide` requires SNUPI CLI 1.3.5 or later. Check for an existing copy
before installing. Version 1.3.5 may have added it automatically to an
existing `skills` directory, or you may have run `skills sync` explicitly.
Your copy stays installed and is not automatically changed or removed.
For a new installation, choose the plugin or the individual skill.

If the skill is missing from the list right after installation, check again
in a new session.

## Install the plugin

Use the commands below for one agent. To install the plugin for both Codex
and Claude Code, run `bash scripts/install.sh` from the repository root.
The script requires both CLIs.

### Claude Code

Run these commands in Claude Code.

```text
/plugin marketplace add SNU-PI/snupi-plugins
/plugin install snupi-skills@SNUPI
```

### Codex

Run these commands in a terminal.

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

On every use the agent runs `snupi skill refresh snupi-guide` without a login.
The CLI verifies the guide from `https://snupi-infra.snu.ac.kr:8443/skills/snupi-guide/` with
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

## Troubleshooting GitHub access

If installation fails with a permission or not-found error, check that you
can reach `SNU-PI/snupi-plugins` on GitHub. If your environment requires
authentication, sign in locally before retrying.

## Maintaining this repository

- Keep one skill per folder under `skills/`.
- Keep each skill self-contained: `SKILL.md`, optional `agents/openai.yaml`, and any required `references/`, `scripts/`, or `assets/`.
- Do not commit generated dependency folders such as `node_modules/`; document setup steps inside the skill instead.
