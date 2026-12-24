# SNUPI Lab Agent Plugins

To install SNUPI Lab's official agent skills from GitHub, you need access to
the public `SNU-PI/snupi-plugins` repository.
Choose one or more bundles from the `SNUPI` marketplace.

## Available bundles

| Bundle | Skill | Purpose |
| --- | --- | --- |
| `snupi-infra` | `snupi-guide` | Check project storage usage, limits and paths before downloads, extraction or training. |
| `snupi-mlxp` | `mlxp-reservation-api` | Manage GPU reservations with the lab's MLXP API. |
| `snupi-research` | `snupi-presentation-slides-en` | Create English research presentations with the lab HTML template and `slides-grab`. |
| `snupi-research` | `snupi-presentation-slides-ko` | Create Korean presentations with the same template and workflow. |

## Avoid duplicate skills

Keep one copy of each skill per agent. The research bundle includes both languages.

- If you use the old `snupi-skills@SNUPI` plugin, uninstall it before switching
  to bundles. Use `claude plugin uninstall snupi-skills@SNUPI` or
  `codex plugin remove snupi-skills@SNUPI` in the terminal for the relevant CLI.
  Refresh an existing marketplace with `claude plugin marketplace update SNUPI`
  or `codex plugin marketplace upgrade SNUPI` and skip the marketplace add step.
- If you installed an individual skill, keep it and skip its bundle, or remove
  that copy before installing the bundle.
- `snupi-guide` requires SNUPI CLI 1.3.5 or later. If version 1.3.5 added the
  guide at login or you ran `snupi skills sync`, you can keep that copy and
  skip `snupi-infra`. Upgrading the CLI leaves it untouched.

## Install bundles

For a fresh setup of **all three bundles in both Codex and Claude Code**,
run `bash scripts/install.sh` from the repository root. The script requires
both CLIs. For one agent or a subset of bundles, follow the instructions
below. Run all three install lines for all bundles, or just the lines you need.

### Claude Code

Add the marketplace once in Claude Code, then install your chosen bundles.

```text
/plugin marketplace add SNU-PI/snupi-plugins
/plugin install snupi-infra@SNUPI
/plugin install snupi-mlxp@SNUPI
/plugin install snupi-research@SNUPI
```

### Codex

Add the marketplace once in a terminal.

```sh
codex plugin marketplace add SNU-PI/snupi-plugins
```

Open `/plugins` in Codex and select bundles from `SNUPI`, or install them
directly in the terminal.

```sh
codex plugin add snupi-infra@SNUPI
codex plugin add snupi-mlxp@SNUPI
codex plugin add snupi-research@SNUPI
```

Start a new Codex session to use the bundled skills.

### Antigravity CLI

From a local checkout of this repository, run the
[local directory install commands](https://antigravity.google/docs/plugins/?tab=cli)
for your chosen bundles.

```sh
agy plugin install ./plugins/snupi-infra
agy plugin install ./plugins/snupi-mlxp
agy plugin install ./plugins/snupi-research
```

Antigravity converts each Claude Code plugin during installation. Use
`agy plugin list --json` to check the installed skills. The native
`agy plugin validate --strict` command rejects the Claude marketplace and
unconverted source directories. To validate a bundle, use the installed
path from the list.

## Install an individual skill in Codex

Give Codex the `$skill-installer` line for the skill you need.

```text
$skill-installer install https://github.com/SNU-PI/snupi-plugins/tree/main/plugins/snupi-infra/skills/snupi-guide
$skill-installer install https://github.com/SNU-PI/snupi-plugins/tree/main/plugins/snupi-mlxp/skills/mlxp-reservation-api
$skill-installer install https://github.com/SNU-PI/snupi-plugins/tree/main/plugins/snupi-research/skills/snupi-presentation-slides-en
$skill-installer install https://github.com/SNU-PI/snupi-plugins/tree/main/plugins/snupi-research/skills/snupi-presentation-slides-ko
```

If the skill is missing from the list right after installation, check again
in a new session.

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

The reservation service publishes API updates at the following URL.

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

- Keep one skill per folder under `plugins/<bundle>/skills/`.
- Keep each skill self-contained with `SKILL.md`, optional `agents/openai.yaml`, and any required `references/`, `scripts/`, or `assets/`.
- Do not commit generated dependency folders such as `node_modules/`. Document setup steps inside the skill instead.
