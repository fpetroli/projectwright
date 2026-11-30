---
name: rag
description: Shows and changes the content search of the wiki (RAG) — whether it is installed and in use in this project (and why not), whether its local service is running, when it will stop, when its index was updated, any error — and changes its settings — turned on or off for the project, from what size of the wiki it is used, how long the service waits before it stops — or installs it. Use when the user asks about the RAG or the content search, wants to see if it works, or wants to change how it behaves.
---

# Content search of the wiki (RAG)

User input: $ARGUMENTS

The content search finds passages of the wiki close in meaning to what is searched, together with the word search (`scripts/search.py`). It is optional: it needs a one-time installation for the user, and it runs in a small local service per project that starts, stops and recovers by itself (`scripts/rag.py`). This skill is the user's window on it.

## Status (no input, or "how is it going?")

Run `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/rag.py" status --format json` and tell the user, in plain words and in their language:
- installed or not; turned on for this project or not; in use or not, and **why not** (not installed, turned off, wiki still small);
- the service: running and ready, starting, building its index, stopped (normal when not used: it starts again by itself at the next search), or in error;
- when it will stop if not used, and when the index was last updated;
- an error, in plain words, with what to do (the details are in `.claude/.projectwright-rag/service.log`);
- where the settings live.

Never show tokens, ports or process ids.

## Changes

| Request | What to do |
|---|---|
| Install it ("turn on the RAG", and it is not installed) | Say what it downloads (a Python environment with the embedding library and a model, about 500 MB, once for all projects, in the user's folder) and wait for the yes; then `rag.py install`. It is used by itself from the next search. |
| Turn it off or on **for this project**, or change from what size of the wiki it is used | It is a setting of the project (`rag.enabled`, `rag.min_wiki_files` in `project.yaml`): apply it through `/projectwright:change-setting`, which records the reason. |
| How long the service waits before it stops (all projects of this machine) | `rag.py set idle-stop-minutes <N>`; it applies from the next start of the service. |
| Start it again now (for example after an error the user fixed) | `rag.py start`: it also clears the failed attempts. |
| Stop it now | `rag.py stop`: it starts again by itself at the next search, unless it is turned off. |

Confirm each change in one line, then show the status again.
