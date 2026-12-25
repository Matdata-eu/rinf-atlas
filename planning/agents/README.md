# Agent team

RINF Atlas is built by a small team of agent threads, each with one role. The files here are
their instructions. The mechanical work (adding items to the board, expiring claims, checking
that a pull request names its issue) is done by GitHub Actions, not by an agent.

| Role | File | Runs |
|---|---|---|
| Shared rules | [00-project-instructions.md](00-project-instructions.md) | read by every role |
| PM | [01-pm.md](01-pm.md) | scheduled, every morning; also on request |
| Builder 1 and 2 | [02-builder.md](02-builder.md) | persistent threads, started and stopped by Mathias |
| Reviewer | [03-reviewer.md](03-reviewer.md) | one persistent thread, takes every pull request |
| QA | [04-qa.md](04-qa.md) | scheduled, every morning before the PM |
| Architect | [05-architect.md](05-architect.md) | scheduled: daily design check, weekly sweep on Monday |

The first message of a thread or scheduled run:

> You are `<role>` for RINF Atlas. In Matdata-eu/rinf-atlas, on an up to date `main`, read
> planning/agents/00-project-instructions.md and planning/agents/`<file>` and follow them.

The Architect's message also names its mode: `MODE: design-check` or `MODE: weekly`.

## What runs without an agent

| Workflow | Does |
|---|---|
| `project.yml` | adds every new issue and pull request to the board |
| `issue-type.yml` | gives an issue without a type one (Epic, Bug, Feature, Task) |
| `pr-issue-link.yml` | fails a pull request that names no issue |
| `board.yml` | reads and sets board fields; `.github/board.sh` runs it |
| `board-hygiene.yml` | every hour: releases expired claims, sets closed items to Done |

All of them use the repository secret `PROJECT_TOKEN` where they touch the board
(`project.yml` says which permissions it needs).

## The board is shared

[RINF apps](https://github.com/orgs/Matdata-eu/projects/4) also holds the work of other apps.
This team only reads and changes rinf-atlas items; `board.yml` and `board-hygiene.yml` refuse the
rest. Two of the board's fields need care:

- **Worker**: Atlas has `Builder 1` and `Builder 2`. The other numbers belong to other apps.
- **Release**: its options are another app's versions. Atlas uses **milestones** in this
  repository instead (`2.5.0`, `Later`).
