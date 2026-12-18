# Contributing to Wattpilot API Python Library

Thank you for your interest in the Wattpilot API Python Library. This project accepts contributions from human developers and from autonomous AI coding agents.

The library is a Python asynchronous library that communicates with Fronius Wattpilot EV chargers.

All contributors must follow the standard development and governance workflow that follows. This workflow has these goals:

- Keep the code quality high.
- Protect the time of the maintainers.
- Prevent maintainer burnout.

---

## Code of Conduct and Standards

- Be respectful, constructive, and collaborative.
- Zero secrets policy: Do not commit passwords, tokens, API keys, private certificates, or personal data.
- Anti-burnout principle: Do full due diligence locally before you open a pull request or ask for a review.

---

## Development Workflow

All contributions must follow this step-by-step workflow. This rule applies to contributions from humans and from AI agents.

### 1. Open a GitHub Issue First
- Start each bug fix, feature, or enhancement with an issue.
- Use the applicable GitHub Issue Form:
  - Bug Report (`01-bug-report.yml`)
  - Enhancement Request (`02-enhancement-request.yml`)
- You cannot open a blank or unstructured issue.
- If a pull request has no related issue, the maintainers will close it.

### 2. Create a Dedicated Branch
- Create a feature or bugfix branch from `main`:
  - Features: `git checkout -b feat/<issue-number>-<short-description>`
  - Fixes: `git checkout -b fix/<issue-number>-<short-description>`
  - Documentation: `git checkout -b docs/<issue-number>-<short-description>`
- Do not commit directly to the default branch (`main`).

### 3. Implementation and Local Validation
- Make the changes. Follow the project conventions and the approved plan.
- In `CHANGELOG.md`, under `## [Unreleased]`, write what changed and why.
- Run all the necessary local validation checks: tests with coverage, linters, type checkers, and formatters.
- Make sure that all checks pass with zero errors and zero warnings.

### 4. Follow the Pull Request Template
- Use `.github/PULL_REQUEST_TEMPLATE.md` to open a Pull Request.
- Complete all sections in the template:
  - Summary of changes
  - Linked issue keywords (`Fixes #<issue>`, `Closes #<issue>`, `Addresses #<issue>`)
  - Verification steps and pasted terminal output
  - Mandatory Pre-Submission Governance checklist (check each box)

### 5. Open PR as DRAFT First
- Open each pull request in Draft mode. Use `gh pr create --draft`, or select "Create draft pull request" in GitHub.
- In a draft PR, the CI workflows run in isolation. Reviewers do not get notifications too early, and the review time is not used unnecessarily.
- Make sure that all CI checks pass in draft mode.
- Make sure that everything works as you expect.

### 6. Mark Ready for Review
- When all local checks and draft CI checks pass, change the pull request to "Ready for Review". Do not do this before.
- If a "Ready for Review" pull request has one of these problems, the maintainers will change it back to draft or close it:
  - Checks that fail
  - An incomplete template
  - Changes that you did not verify

### 7. Automated Quality Gates and Merge Criteria
A pull request must pass all automated quality gates before the maintainers can merge it:

- GitHub Copilot Code Review: The review must pass with no blocking feedback.
- Codecov Coverage Reports: The reports must pass with zero errors and zero warnings. The coverage must not decrease below the repository target.
- Branch Ruleset Checks: All the necessary status checks in the default branch ruleset must pass.

---

## Local Development and Verification

### Prerequisites and Setup

- Python 3.12 or later
- Dependencies that you install with `uv sync` or `pip install -e ".[test,dev]"`
- Pre-commit (`pre-commit install`)

### Validation Commands

```bash
# Run test suite with pytest
pytest -v

# Run tests with code coverage
pytest --cov=src --cov-report=term-missing

# Lint and check formatting with ruff
ruff check .
ruff format --check .

# Static type checking with mypy
mypy src

# Run pre-commit checks
pre-commit run --all-files
```

---

## Commit Message Guidelines

This project uses Conventional Commits:

- `feat(<scope>): <description>` — New feature
- `fix(<scope>): <description>` — Bug fix
- `docs(<scope>): <description>` — Documentation changes
- `test(<scope>): <description>` — Adding or updating tests
- `refactor(<scope>): <description>` — Code restructuring without functional change
- `chore(<scope>): <description>` — Tooling, dependencies, or repository maintenance

---

## Pull Request Governance Summary

- No spam or back-to-back PRs: Put related changes into one PR.
- Before you submit an AI-assisted PR, a human must verify it and test it locally.
- Confirm all template checkboxes.
- Keep a PR in Draft until you verify it.

## Issue and Pull Request Governance

These rules apply to all contributors, including AI coding agents. The full rules for the organization are in
[GOVERNANCE.md](https://github.com/tinkerologie/.github/blob/main/GOVERNANCE.md).

1. **Issue first.** Before you open a pull request, open an issue with the bug or enhancement
   template. Keep the title prefix `[Bug]:` or `[Enhancement]:`, then a space and the title.
   If the automation can identify the type, it adds the `bug` or `enhancement` label. The labeler
   does not change issues that have the label `question`, `duplicate`, `invalid`, `wontfix`, or
   `no-type`. If a maintainer removed a type label, the labeler does not add it again.
2. **Link the issue.** Write the link in the **Related Issues** section of the PR.
   - If the PR fully solves the issue, write `Closes #<number>` (or `Fixes` or `Resolves`).
     These keywords close the issue at merge.
   - For partial work, use `Part of #<number>` or `Related to #<number>`.
   - The linked issue must exist. You can link an issue in a different public repository
     (`owner/repo#123`).
   - Only authors with write access or higher (maintainers) can write `None`. They use it for
     housekeeping, for example CI, documentation, or dependency updates. PR governance rejects
     `None` from all other authors.
3. **One change at a time.**
   - A contributor without write access can have a maximum of 2 open, non-draft pull requests
     here. GitHub applies this limit. Draft pull requests are not part of the count.
   - Do not open a PR that edits the same files as a different open PR. Examples are
     `CHANGELOG.md`, translations, `README.md`, or generated bundles. Wait until the maintainers
     merge the first PR. Then rebase and continue.
4. **Act on the Tinkerologie-Bot report.** If PR governance fails, Tinkerologie-Bot posts one comment.
   The comment shows each problem as a numbered item. To fix an item, edit the PR description or push
   the missing change. The check then runs again, and the comment changes to passed.
5. **Rebase before review.** Before you mark a PR ready for review, rebase on `main`.
6. **Resolve conflicts first.** If a PR gets the `conflicts` label, do these steps before all other work:
   1. Rebase on `main`.
   2. Resolve the conflicts. Keep each `CHANGELOG.md` entry under `[Unreleased]`.
   3. Run the tests again.
   4. Force-push.
7. **Coverage.** `codecov/patch` must pass.
   - Tests must cover a minimum of 90% of the added or changed lines. The gate is the percentage.
   - But add tests for the uncovered lines that the Codecov PR comment shows. If you leave a line
     uncovered, explain why in the PR description.
   - Do not decrease coverage targets to make the check pass. Do not add coverage ignore rules to
     make the check pass.
8. **Stale items.** If an issue or PR has no activity for 14 days, it gets the `stale` label.
   If there is no new activity in the next 30 days, the automation closes it. Items with these labels are exempt:
   - Issues: `pinned`, `security`, `confirmed`, `work-in-progress`, `priority: critical`, `priority: high`.
   - Pull requests: `pinned`, `security`, `work-in-progress`.
