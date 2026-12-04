---
title: "<repo>"
type: component
status: decided
area: <CODE>
created: YYYY-MM-DD
updated: YYYY-MM-DD
source:
  - "[[<card-or-note>]]"
code: <CODE>
component_status: planned        # planned | active | retired
release:                         # last release, quoted (e.g. "1.2.0"); empty until the first one
in_development:                  # version being developed, quoted (e.g. "1.3.0-dev"); empty when none
repository: <repo>
related: []
---

# <repo> — <one line: what it is>

## Cardinal points

- <scope: what it does and what it does not do>
- <load-bearing choices, with links to the ADRs>
- <known traps>
- The release state lives only in the fields `release` and `in_development` above: the dashboard and the board compute it from there; never copy it in a note.

## Before touching… read…

| Before touching | Read |
|---|---|
| <area of the code> | [[<repo>-<feature>]], [[ADR-<CODE>-NNNN-…]] |

## Features (one note each)

| Note | What it covers |
|---|---|
| [[<repo>-<feature>]] | <one line> |

## Roadmap

[[<repo>-roadmap]]
