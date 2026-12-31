---
title: Code style
reviewers: Dr Marcus Baw, Dr Simon Chapman
---

## Check Python changes

After [setting up Docker](docker-setup.md), run these commands from the repository root. They use the version of [Ruff](https://docs.astral.sh/ruff/) pinned in `requirements/requirements.txt` inside the Django container.

```bash
s/lint --check  # Check formatting and lint without rewriting source files
s/lint          # Format files and apply automatic fixes
```

Both commands cover the whole checkout. Review `git diff` after applying fixes, resolve any remaining diagnostics and repeat `s/lint --check`. The PR and deployment workflows run the same check. Avoid running `s/pr-check` in your development checkout: it replaces `envs/.env` and removes Compose volumes.

## Python conventions

Follow [PEP 8](https://peps.python.org/pep-0008/) and the project settings in `pyproject.toml`. Ruff targets Python 3.12. Its formatter uses double quotes, spaces and an 88-character target. Long lines can remain where the formatter cannot split them; the separate `E501` check is disabled.

Group imports in this order, separated by blank lines: standard library, third-party packages, then project imports. Let Ruff sort within each group.

```python
from datetime import date

from django.utils import timezone

from project.npda.models import AuditPeriod
```

| Ruff rules | What they check |
| --- | --- |
| `E`, `W`, `F` | Python style, undefined names and unused imports |
| `I`, `UP` | Import order and syntax for the supported Python version |
| `B`, `C4` | Common bugs and unnecessary work in comprehensions |
| `S` | Potential security problems |

Ruff excludes migrations. Check the per-file exceptions in `pyproject.toml` before suppressing a warning. Keep any new exception specific and explain why it is needed. Review naming and type annotations during code review: CI does not run the `N` naming rules or a static type checker.

## Django templates

Use [djLint](https://djlint.com/) for Django HTML. The repository's `.djlintrc` sets two-space indentation, an 80-character line target and custom attributes for HTMX and Alpine. Run these checks manually. Neither `s/lint` nor CI runs djLint.

```bash
docker compose run --rm --no-deps django djlint project/npda/templates --configuration .djlintrc --lint
docker compose run --rm --no-deps django djlint project/npda/templates --configuration .djlintrc --check
```

For a single template, replace the directory with its path. Use `--reformat` in place of `--check` to rewrite it. Review the rendered page after changing whitespace around inline text or template tags.

## VS Code

Install the recommended Ruff and djLint extensions from `.vscode/extensions.json`. The workspace formats Python and Django HTML on save. An explicit Python save also applies Ruff fixes and organises imports. Pylance type checking is off. Run the container checks before pushing, even if the editor reports no issues.

See the [RCPCH Playbook](https://playbook.rcpch.tech/) for wider team conventions.
