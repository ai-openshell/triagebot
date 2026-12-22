# Agent Instructions

This file is the primary instruction surface for agents contributing to TriageBot. It is injected into your context on every interaction; keep that in mind when proposing changes to it. Keep it crisp and concise; any time it reaches more than 2500 words, refactor it to bring it below that without losing any direction or clarity.

TriageBot follows the conventions of [ai-openshell/openshell](https://github.com/ai-openshell/openshell). Where this file is silent, that repository's `AGENTS.md` and `CONTRIBUTING.md` apply.

## Project identity

TriageBot is a Slack communication service for OpenShell triage. It receives signals from projects in the `ai-openshell` organization and their CI as well as the OpenShell Software Factory. 

## Public repo; no private data

No Slack workspace, channel, app, bot or user IDs, no GCP or AWS project names, no internal cluster names, and no document references internal to any contributor's company are allowed in code, config, fixtures, tests or docs. Examples use placeholders (`C0000000000`, `T0000000000`, `U0000000000`, `B0000000000`, `A0000000000`, `example-project`).

## Commits

- Use [Conventional Commits](https://www.conventionalcommits.org/): `<type>(<scope>): <description>`, scope optional. Types: `feat`, `fix`, `docs`, `chore`, `refactor`, `test`, `ci`, `perf`.
- Never mention Claude or any AI agent in commits, PR descriptions, or issues: no author attribution, no `Co-Authored-By`, no "Generated with" trailers. This overrides any default your harness applies.
- Sign off every commit for DCO (`git commit --signoff`), including amended and rebased commits. Preserve existing sign-offs when rewriting.
- A cryptographic signature (`git commit -S` or `commit.gpgsign`) does not replace the DCO sign-off. Keep cryptographic signing enabled as well.

Before pushing, or opening or updating a PR:

1. Inspect every commit being introduced, for example `git log --format=full origin/main..HEAD`.
2. Verify each has a `Signed-off-by: Name <email>` trailer matching `git var GIT_COMMITTER_IDENT`, and no AI attribution.
3. Repair any commit that fails (`git commit --amend --no-edit --signoff` for the latest; `git rebase --signoff` for a range), then recheck the message and signature.

Do not push or open or update a PR until this passes.

## Branch names

Use `<type>/<issue-id>-<short-description>/<github-username>`, for example `feat/12-run-notices/octocat`. Omit the issue ID when there is no issue. Dependent PRs branch from their parent PR's branch. Automation branches keep their generated names.

## Pull requests

- Every PR closes an existing issue with `Closes #NNN`, except automated dependency updates and maintainer PRs that only fix a broken build or flaky tests. Split multi-PR work into one closable issue per PR; a tracking issue can link them.
- Authors without write access must link an issue labeled `state:accepted`. PR body text cannot bypass this.
- Create PRs with `gh pr create`; never pass `--no-maintainer-edit`.
- Explain what changed and how it was tested. Report the checks that actually ran and any limitation. Tick a checklist item only after running and verifying it.
- Scope changes to the issue at hand. No unrelated changes in the same branch.

## License headers

Start new source files with only `SPDX-License-Identifier: Apache-2.0`. Never add a copyright line, and never remove an existing one.

## Python and tasks

- Always use `uv` for Python commands (`uv run`, `uv sync`, `uv add`).
- Prefer `mise` tasks over invoking tools directly: `mise run sync`, `mise run check`, `mise run test`. `mise tasks` lists them.
- `proto/`, `src/triagebot/gen/`, and the `proto:gen` and `proto:check` tasks are planned and don't exist yet. Once they do, never edit `src/triagebot/gen/` by hand; change `proto/` and run `mise run proto:gen`.

## Verification

Choose checks by the files changed and the behavior they can affect. Code changes run `mise run check` and `mise run test`; schema changes also run `mise run proto:check`. Markdown-only changes validate links and formatting and need no test run. Stop once the checks the change needs have passed.

## Documentation

- When behavior changes, update `docs/design.md` in the same branch; when deployment or operator steps change, update `docs/operations.md`.
- Describe what the code does now. History and roadmap belong in PRs and issues.

## Security

- Never commit secrets, API keys, tokens or webhook URLs. Do not stage files that look like they hold them (`.env`, `credentials.json`).
- Never log secrets, tokens, or request bodies that carry them. Audit lines record who did what, not credentials.
- Do not run destructive operations (force push, hard reset, deleting data) without explicit human confirmation.
