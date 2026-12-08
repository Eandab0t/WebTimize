# Releasing WebTimize Compressor

The published GitHub release is the source of truth for the current version. Keep the existing
`v1.0.0` tag and release intact. The next compatible feature release is `v1.1.0`.

## Local preflight

From the repository root:

```bash
python -m pip install --upgrade build twine
python -m pip install -e ".[test]"
python -m pytest -q
python -m build
python -m twine check dist/*
```

Install the wheel in a fresh environment and verify both entry points:

```bash
python -m venv .package-smoke
# Windows: .package-smoke\Scripts\activate
# POSIX:   . .package-smoke/bin/activate
python -m pip install dist/*.whl
webtim --version
webtim-serve --help
```

Do not publish a version until the wheel and source distribution have been tested from the built
files, not only from an editable checkout.

## GitHub Release artifacts

Create a version tag and GitHub Release only after the relevant CI and manual checks pass. The
`release.yml` workflow builds the wheel and source distribution, runs `twine check`, writes
`SHA256SUMS`, attaches the artifacts, and installs the downloaded wheel in a clean environment.

## PyPI Trusted Publishing

The `publish.yml` workflow uses OIDC through `pypa/gh-action-pypi-publish`; it does not use a
long-lived PyPI token. Before enabling it, the owner must configure the following in PyPI:

- Owner: `Eandab0t`
- Repository: `WebTimize`
- Workflow: `.github/workflows/publish.yml`
- GitHub environment: `pypi`

Then set the repository variable `PYPI_PUBLISHING` to `enabled`. The workflow only runs for a
published GitHub Release, verifies that the tag matches `webtim.__version__`, reruns the tests,
builds both distributions, checks their metadata, and smoke-tests the wheel before publishing.

The package name check on 2026-12-07 returned HTTP 404 for `https://pypi.org/pypi/webtim/json`,
so `webtim` was not registered at that time. Recheck availability immediately before the first
publication; never overwrite an existing version.

PyPI account setup, legal acceptance, and the final publication decision remain owner actions.
