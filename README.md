# SNUPI Lab plugins

Choose the bundles you need from the **SNUPI** marketplace.

| Bundle | Use it for | Skills |
| --- | --- | --- |
| `snupi-infra` | Project storage usage, limits and paths | [Storage guide](https://github.com/SNU-PI/snupi-plugins/tree/main/plugins/snupi-infra/skills/snupi-guide) |
| `snupi-mlxp` | GPU availability and reservations | [MLXP reservations](https://github.com/SNU-PI/snupi-plugins/tree/main/plugins/snupi-mlxp/skills/mlxp-reservation-api) |
| `snupi-research` | Presentations with the lab slide template | [English](https://github.com/SNU-PI/snupi-plugins/tree/main/plugins/snupi-research/skills/snupi-presentation-slides-en) and [Korean](https://github.com/SNU-PI/snupi-plugins/tree/main/plugins/snupi-research/skills/snupi-presentation-slides-ko) |
| `snupi-paperhub` | Paper registration, Overleaf snapshots and LaTeX revisions | [Author](https://github.com/SNU-PI/snupi-plugins/tree/main/plugins/snupi-paperhub/skills/paperhub-author), [Briefing](https://github.com/SNU-PI/snupi-plugins/tree/main/plugins/snupi-paperhub/skills/paperhub-briefing) and [Reviser](https://github.com/SNU-PI/snupi-plugins/tree/main/plugins/snupi-paperhub/skills/paperhub-reviser) |

The storage guide requires SNUPI CLI 1.3.5 or later. If you already have a standalone copy, you can keep it and skip that bundle.

In `snupi-paperhub`, Briefing gives you a read-only view of review deadlines and verified build packs. Reviser asks for confirmation before editing LaTeX.

If you already installed the private `snupi-research-toolkit` through `SNU-PI/marketplace` or `link.sh`, you already have `paperhub-author`, `paperhub-briefing` and `paperhub-reviser`. Skip `snupi-paperhub@SNUPI` to avoid duplicate skills. Without the toolkit, install `snupi-paperhub@SNUPI` directly from `SNU-PI/snupi-plugins`.

## 1. Register the marketplace

Run the command for your agent once. If you already registered SNUPI, use the update instructions below.

| Where | Command |
| --- | --- |
| In Claude Code | `/plugin marketplace add SNU-PI/snupi-plugins` |
| In a terminal for Codex | `codex plugin marketplace add SNU-PI/snupi-plugins` |

<details>
<summary>Already registered SNUPI? Update the marketplace</summary>

Skip registration. If you have the old `snupi-skills@SNUPI` plugin, remove it first to avoid duplicate skills. Run these commands in a terminal.

| Agent | Remove the old plugin if installed | Refresh the marketplace |
| --- | --- | --- |
| Claude Code | `claude plugin uninstall snupi-skills@SNUPI` | `claude plugin marketplace update SNUPI` |
| Codex | `codex plugin remove snupi-skills@SNUPI` | `codex plugin marketplace upgrade SNUPI` |

</details>

If you get a permission error, check access to the [public GitHub repository](https://github.com/SNU-PI/snupi-plugins) and sign in to GitHub if your environment requires it.

## 2. Install your bundles

Run one line per bundle. In Codex, you can also open `/plugins` and choose from **SNUPI**.

**Claude Code**

```text
/plugin install snupi-infra@SNUPI
/plugin install snupi-mlxp@SNUPI
/plugin install snupi-research@SNUPI
/plugin install snupi-paperhub@SNUPI
```

**Codex CLI**

```sh
codex plugin add snupi-infra@SNUPI
codex plugin add snupi-mlxp@SNUPI
codex plugin add snupi-research@SNUPI
codex plugin add snupi-paperhub@SNUPI
```

Start a new Codex session after installation. For a single skill, give Codex `$skill-installer install` followed by a skill URL from the table above.

## Other installation options

- From the repository root, **Antigravity CLI** users can run `agy plugin install ./plugins/snupi-infra` or `agy plugin install ./plugins/snupi-paperhub`. Substitute the bundle you need.
- For a fresh setup with **both Claude Code and Codex** installed, run `bash scripts/install.sh` from the repository root. It registers the marketplace and installs all four bundles.
- To install the standalone **Paper Hub CLI** into `~/.local/bin`, run `python3 <path-to-snupi-plugins>/plugins/snupi-paperhub/skills/paperhub-author/scripts/paperhub init --install-bin` from `$HOME` (or run `paperhub init --install-bin` inside a paper repository to also set up `AGENTS.md`). You can also use `snupi paperhub` through the SNUPI CLI.

## Contribute

Have a workflow to share? [Add a skill or propose a new bundle](CONTRIBUTING.md).
