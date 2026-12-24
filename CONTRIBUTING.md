# Contributing to SNUPI Lab plugins

## Choose a home for your skill

Use an [existing bundle](README.md) for related work. A figure-caption helper, for example, fits in `plugins/snupi-research/skills/figure-captions/`. Create a new bundle under `plugins/<bundle>/` if researchers would want to install it separately.

## What to include

Each skill needs a `SKILL.md` in `plugins/<bundle>/skills/<name>/`. Match the folder name in the YAML frontmatter and describe when the agent should use the skill.

```markdown
---
name: figure-captions
description: Draft captions when a researcher shares a figure and its main finding.
---

Ask for missing units. Describe what the figure shows in one sentence.
```

Optional resources include `agents/openai.yaml` for display settings, `references/` for background, `scripts/` for tools and `assets/` for templates.

Each bundle needs `.claude-plugin/plugin.json` and `.codex-plugin/plugin.json` in its own directory. Use the same name and version in both. Bump both versions when updating a bundle.

For a **new bundle**, use [snupi-research](plugins/snupi-research/) as a model. Register the new bundle’s name and `./plugins/<bundle>` path in the [Claude Code](.claude-plugin/marketplace.json) and [Codex](.agents/plugins/marketplace.json) catalogs. Update [the installer](scripts/install.sh) and the [README](README.md).

## Open a pull request

**This repository is public.** Never commit passwords, tokens, internal IP addresses, private hostnames or personal information. Check examples and screenshots too. Leave out generated folders such as `node_modules/`, `.venv/` and `__pycache__/`.

1. **Branch from the latest `main`.** Use a short name such as `add-figure-captions`.
2. **Check your changes.** Validate the YAML frontmatter and run `python3 -m json.tool FILE` for each changed JSON file. Review `git status --short` and `git diff --cached` for unintended files or sensitive data before committing.
3. **Open a PR.** Explain when to use the skill and how you tested it. Address review feedback, then merge once approved.
