# SNUPI Lab Plugins Repository Guidance

This repository is the public, lab-managed archive for SNUPI Lab's official agent skills.

## Scope

These instructions apply to the entire repository. Follow deeper `AGENTS.md` files if they are added later.

## Repository shape

- Keep each bundle in `plugins/<bundle>/` with `.claude-plugin/plugin.json` and `.codex-plugin/plugin.json`. Keep their names and versions in sync and bump the version when the bundle changes.
- Register each bundle in both `.claude-plugin/marketplace.json` and `.agents/plugins/marketplace.json` with the same name and relative path. Keep `scripts/install.sh` and the README in sync with both catalogs.
- Store installable skills under `plugins/<bundle>/skills/<skill-name>/`.
- Each skill directory must be self-contained and include a required `SKILL.md` with YAML frontmatter containing at least `name` and `description`.
- Optional skill resources may live beside `SKILL.md`, commonly:
  - `agents/openai.yaml` for UI-facing skill metadata
  - `references/` for detailed context loaded only when needed
  - `scripts/` for reusable deterministic tooling
  - `assets/` for templates, images, fonts, examples, or other non-context output resources
- Do not commit generated dependency folders or caches such as `node_modules/`, `.venv/`, `__pycache__/`, build output, or test caches. Document setup requirements in the skill instead.

## Skill discovery rule

Do not hardcode the repository's available skills in this `AGENTS.md`.

When you need to know which skills exist, discover them from the filesystem at task time by scanning `plugins/*/skills/*/SKILL.md` and reading each skill's frontmatter. This keeps `AGENTS.md` stable when skills are added, removed, or renamed.

Useful discovery command:

```bash
find plugins -mindepth 4 -maxdepth 4 -path '*/skills/*/SKILL.md' -print | sort
```

## Adding or updating skills

- Add one skill per directory under `plugins/<bundle>/skills/`.
- Keep skill instructions concise and agent-facing; avoid extra per-skill README files unless explicitly requested.
- Prefer bundled references, scripts, and assets over long `SKILL.md` bodies when the detail is only conditionally needed.
- Preserve existing skill names unless intentionally migrating users to a new name.
- If copying a skill from another workspace, copy only the skill-owned files and exclude generated dependencies/caches.
- Validate copied or edited skills by checking that every `plugins/*/skills/*/SKILL.md` has parseable frontmatter with `name` and `description`.

## README guidance

The repository `README.md` is the user-facing installation guide. Keep it focused on SNUPI Lab usage:

- Keep the marketplace name `SNUPI` and bundle IDs `<bundle>@SNUPI` stable for Claude Code and Codex.
- Use GitHub directory URLs with `$skill-installer` for individual skills.
- Use the pattern `https://github.com/SNU-PI/snupi-plugins/tree/main/plugins/<bundle>/skills/<skill-name>` for install URLs.
- Mention GitHub access to the public `SNU-PI/snupi-plugins` repository and give conditional guidance for permission errors.
- Do not add non-SNUPI public catalog language or unrelated installation paths.

## Verification before finishing

For repository maintenance changes, verify as applicable:

- `git status --short --untracked-files=all`
- `find plugins -mindepth 4 -maxdepth 4 -path '*/skills/*/SKILL.md' -print | sort`
- Parse both JSON catalogs and the plugin manifests. Check that catalog entries resolve to the matching bundle names and paths, and that each skill appears once.
- Parse every skill's YAML frontmatter and any `agents/openai.yaml`. Check that the skill name matches the directory.
- Run `bash -n scripts/install.sh` and test the installer with mock CLIs when changing installation commands.
- No generated dependency/cache directories were added under `plugins/<bundle>/skills/`
- Any copied skill directories match their source, except for intentionally excluded generated files
