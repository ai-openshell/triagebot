# TriageBot

TriageBot is a Slack communication and signalling service for OpenShell maintainers. It gives each issue or release failure one top-level message, with agent results, status reactions and human decisions in its thread.

It runs no LLM. The OpenShell software factory does the work and reports events through a one-way queue; TriageBot shows them in Slack. A maintainer's request in Slack becomes a label change on GitHub, made as that maintainer.

## Development

Install [mise](https://mise.jdx.dev/), then:

```shell
mise install
mise run check   # ruff lint and format check
mise run test    # pytest
```

See [CONTRIBUTING.md](CONTRIBUTING.md), the [design](docs/design.md), and the [implementation issue](https://github.com/ai-openshell/triagebot/issues/1).
