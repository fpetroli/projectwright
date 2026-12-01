---
title: Development workflow
type: note
status: decided
area: STD
created: YYYY-MM-DD
updated: YYYY-MM-DD
source: "default workflow of the framework, then the cards, ADRs and working sessions that adapt it"
related: []
---

# Development workflow

How the team takes a change from a branch to a release: branches, commits, merge requests, review, merge and releases. Claude follows it whenever it prepares git commands or the text of a merge request; **in the code repositories commits, pushes, tags and merge requests are always run by people** (root `CLAUDE.md`, rule 8). The basic settings — main and development branch, commit convention, required scope — are in the `git` section of `project.yaml` and are not repeated here.

Branches, commit messages, tags and merge requests belong to the delivered repositories: they **never contain IDs of the wiki** (`ADR-…`, `Q-…`, `T-…`) nor names of people (constitution, rule 11). They may carry the issue key of the external tracker, when there is one; a task of the wiki records its commits, not the other way round.

Created at setup with the **default workflow of the framework** — development on the development branch, the main branch only for releases with an annotated tag — and adapted to the team whenever its real workflow is known (setup, a repository's contributing guide, a decision): the team can change anything. A change to it is a decision (`ADR` in the `STD` area) and this note is updated. Delete the sections that do not apply; a placeholder nobody can fill yet stays as it is.

## Branches

- **Main branch** (`git.main_branch`, default `main`): only releases. Nobody works on it directly; it receives the development branch when a version is released, and urgent fixes.
- **Development branch** (`git.dev_branch`, default `dev`): where development happens, created from the main branch at the first release or when the repository is added. Small changes can go on it directly; larger ones go through a work branch.

| Kind of work | Branch name | Created from | Merged into |
|---|---|---|---|
| Feature | `feature/<short-description>` (with a tracker: `feature/<issue-key>-<short-description>`) | development branch | development branch |
| Fix | `fix/<short-description>` | development branch | development branch |
| Urgent fix of a release | `hotfix/<short-description>` | main branch | main branch (new patch release), then the development branch |

## Commits

<What the convention of `project.yaml` does not say: for example the issue key of the tracker in the footer (`Refs: <ISSUE-KEY>`), one commit per logical change, language of the messages.>

## Merge requests

- **When**: <for example when the acceptance criteria of the task are met and the tests pass>.
- **Target branch**: the development branch (the main branch only for a release or an urgent fix).
- **Title**: <for example the same form as the commit messages>.
- **Description**: <the sections it must have — what changes, why, how to test, link to the issue of the tracker if there is one>.
- **Checklist before opening**: <tests, lint, documentation, no secrets>.
- **Reviewers**: <by role, never by name — for example "the architecture lead for changes to the data model">.
- **Labels and other fields**: <if the team uses them>.

## Review and merge

- **Approvals needed**: <number and roles>.
- **Merge method**: <merge commit, squash or rebase>; <delete the branch after the merge or not>.
- **After the merge**: <for example move the task to done and record the commit in its `commits` field, update the changelog>.

## Releases

- A version is released by merging the development branch into the main branch and marking the merge with an **annotated tag** `vX.Y.Z` ([semantic versioning](https://semver.org/)), whose message says what the version brings; then the tag is pushed.
- After an urgent fix on the main branch, the main branch is merged back into the development branch.
- <What else a release needs: changelog, version numbers in the files, release notes, publication.>

## Differences between repositories

<Only when a repository works differently from the rest: repository → what changes.>
