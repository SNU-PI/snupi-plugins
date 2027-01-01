# Contributing to SNUPI Lab plugins

## Choose a home for your skill

Use an [existing bundle](README.md) for related work. A figure-caption helper, for example, fits in `plugins/snupi-research/skills/figure-captions/`. Start a new bundle under `plugins/<bundle>/` if researchers would want to install it separately.

## What to include

Create `plugins/<bundle>/skills/<name>/SKILL.md` and link the skill in the [README table](README.md). Use the folder name for `name` and explain when to use the skill in `description`.

```markdown
---
name: figure-captions
description: Draft captions when a researcher shares a figure and its main finding.
---

Ask for missing units. Describe what the figure shows in one sentence.
```

Optional resources include `agents/openai.yaml` for display settings, `references/` for background, `scripts/` for tools and `assets/` for templates.

Each bundle needs `.claude-plugin/plugin.json` and `.codex-plugin/plugin.json` in its own directory. If a bundle also includes `.antigravity-plugin/plugin.json`, keep the name and version in sync across all manifests and bump them together when updating a bundle.

For a **new bundle**, use [snupi-research](plugins/snupi-research/) as a model. Register the name and `./plugins/<bundle>` path in the [Claude Code](.claude-plugin/marketplace.json) and [Codex](.agents/plugins/marketplace.json) catalogs. Add the bundle to [the installer](scripts/install.sh) and the README commands.

## Syncing snupi-paperhub

`plugins/snupi-paperhub` is mirrored from `snupi-paper-hub/skills/`. Edit the skills there, then run the sync script from `snupi-research-toolkit`:

```bash
python3 scripts/sync-paperhub-skills.py --plugins-repo <path-to-snupi-plugins>
```

The script rejects non-loopback IP addresses, private hostnames and secrets, and keeps each `SKILL.md` under 24 KB. Paper Hub stays org-neutral so it can be distributed as standalone open source. `snupi-plugins` and `snupi-cli` own SNUPI Lab distribution.

## Open a pull request

**This repository is public.** Never commit passwords, tokens, internal IP addresses, private hostnames or personal information. Check examples and screenshots too. Leave out generated folders such as `node_modules/`, `.venv/` and `__pycache__/`.

1. **Branch from the latest `main`.** Use a short name such as `add-figure-captions`.
2. **Check your changes.** Check that the YAML frontmatter parses and includes `name` and `description`. Run `python3 -m json.tool FILE` for each changed JSON file. Review `git status --short` and `git diff --cached` for unintended files or sensitive data before committing.
3. **Open a PR.** Explain when to use the skill and how you tested it. Address feedback so a maintainer can merge the PR after approval.
