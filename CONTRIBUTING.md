# Contributing to TriageBot

## Setup

Install [mise](https://mise.jdx.dev/), then install the pinned tools and the
development dependencies:

```shell
mise install
mise run sync
```

mise reads the Python version from `.python-version`, and uv manages the
virtual environment. `mise tasks` lists every task. The ones you need most:

| Task | What it does |
|------|--------------|
| `mise run check` | Lint and format check |
| `mise run test` | Unit tests |

## Commits and pull requests

- Use [Conventional Commits](https://www.conventionalcommits.org/):
  `<type>(<scope>): <description>`.
- Sign off every commit (`git commit --signoff`) for the [Developer Certificate
  of Origin](https://developercertificate.org/).
- Every change goes through a pull request. The `OpenShell / Maintainer Approval`
  check runs on every PR; it becomes required once it is enabled in the org's
  infrastructure config.
- A maintainer listed in [MAINTAINERS.md](MAINTAINERS.md) can approve a PR.
- New files need only the license line `SPDX-License-Identifier: Apache-2.0`
  in a comment. Keep the existing headers as they are.
- Don't commit Slack workspace, channel, app or bot IDs, cloud project names,
  internal cluster names, or references to internal documents. Use
  placeholders such as `C0000000000`.
