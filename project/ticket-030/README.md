# Ticket 030: Disable repo-local governance plugin in pytest-wheel CI

- **ID**: ticket-030
- **Owner**: agent:antigravity
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-26

## Goal and scope

In `.github/workflows/test.yml` (`pytest-wheel`), `-o pythonpath=[]` removes the repository root from `sys.path`, so pytest fails to load `addopts = ["-p", "wellmanifest_governance", "--import-mode=prepend"]` from `pyproject.toml`. Override `addopts` with `-o addopts=--import-mode=prepend` so the installed-wheel suite runs cleanly without importing the repo-local governance plugin.

## Acceptance criteria

- [x] AC-01: `.github/workflows/test.yml` passes YAML parse and overrides `addopts` in `pytest-wheel`.
- [x] AC-02: `./project/governance-check.sh` passes (`GOV-PASS`).
