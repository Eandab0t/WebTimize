# Contributing

Keep changes small, tested and local-first.

## Before opening a change

- Run `python -m pytest -q` with the project test extras installed.
- Run `python -m pip_audit --skip-editable` when dependencies or packaging change.
- Keep reports, captures, experiments and virtual environments under the ignored
  `__development/` directory.
- Do not commit credentials, local paths, generated build trees or raw private evidence.

## Changes to behavior

Add a regression test for every non-trivial behavior or security fix. Preserve deterministic
output, staged promotion and rollback behavior. Test real server snippets in the target Nginx or
Caddy environment before deployment.

## Releases

Do not publish to PyPI, create tags or deploy without maintainer approval. The release workflow
builds and smoke-tests the exact wheel before publication.
