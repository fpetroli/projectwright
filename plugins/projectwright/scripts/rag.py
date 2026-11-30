#!/usr/bin/env python3
"""rag — the optional content search (RAG) of the wiki: installation and local service.

Usage (from the project root, or with --root):
    python3 rag.py install            installs the optional part once for the user (a Python
                                      environment with the embedding library, and the model)
    python3 rag.py status [--format md|json]
    python3 rag.py start | stop       start or stop the service of this project by hand
    python3 rag.py set idle-stop-minutes <N>
                                      a setting of the user's machine, for all projects
    python3 rag.py --hook session-start|session-end|refresh
                                      hooks: start the service in the background at the start of
                                      a session, stop it when the last session ends, re-index a
                                      file of the wiki after Claude writes it; never fail

The installation lives in the user's folder (~/.claude/projectwright/rag/, or
$CLAUDE_CONFIG_DIR/projectwright/rag/) and is shared by all projects. Each project
has its own service and index in .claude/.projectwright-rag/ (never versioned).
Without the installation nothing changes: search.py uses the word search only.

Settings: those of the project in project.yaml (`rag.enabled`, `rag.min_wiki_files`,
changed with /projectwright:change-setting); those of the user's machine in
settings.json beside the installation (`idle_stop_minutes`).

Recovery: when a search finds the service down or not answering, the first attempt
to start it again is waited for (at most FIRST_WAIT seconds); if it fails, searches
go on with the word search and the service is started again in the background, at
growing intervals (RETRY_AFTER), up to len(RETRY_AFTER) times; then a warning is
given once. A new session starts over.

This script uses the standard library only; the service (embed_service.py) runs
with the Python of the installation.
"""
import argparse
import json
import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pwlib  # noqa: E402

LIBRARY = "fastembed==0.9.1"
MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
IDLE_STOP = 3600              # default seconds without requests before the service stops by itself
FIRST_WAIT = 15               # seconds a search waits for the first start of the service
RETRY_AFTER = [60, 300, 900]  # seconds before each further start in the background
MIN_WIKI_FILES = 30           # default size of the wiki from which it is used (kept low on purpose)
PROJECT_DIR = ".claude/.projectwright-rag"


# -- places

def home():
    base = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")
    return Path(base) / "projectwright" / "rag"


def rag_python():
    venv = home() / "venv"
    return venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def installed():
    try:
        return json.loads((home() / "installed.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def folder(root):
    return Path(root) / PROJECT_DIR


def read_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def wiki_size(root):
    return len(pwlib.wiki_files(root))


def project_settings(root):
    try:
        project = pwlib.load_project(root)
    except Exception:
        project = {}
    enabled = pwlib.get(project, "rag.enabled", True)
    size = pwlib.get(project, "rag.min_wiki_files", MIN_WIKI_FILES)
    return {"enabled": enabled is not False, "min_wiki_files": size if isinstance(size, int) else MIN_WIKI_FILES}


def user_settings():
    s = read_json(home() / "settings.json", {})
    minutes = s.get("idle_stop_minutes", IDLE_STOP // 60)
    return {"idle_stop_minutes": minutes if isinstance(minutes, int) and minutes > 0 else IDLE_STOP // 60}


def idle_stop():
    return user_settings()["idle_stop_minutes"] * 60


def in_use(root):
    """(True, "") when the content search should be used in this project, else (False, why)."""
    if not installed():
        return False, "not installed"
    ps = project_settings(root)
    if not ps["enabled"]:
        return False, "turned off for this project (rag.enabled: false in project.yaml)"
    n = wiki_size(root)
    if n < ps["min_wiki_files"]:
        return False, "wiki below %d files (%d): the word search is enough" % (ps["min_wiki_files"], n)
    return True, ""


# -- talking to the service

def request(info, method, path, data=None, timeout=2.0):
    url = "http://127.0.0.1:%d%s" % (info["port"], path)
    body = json.dumps(data or {}).encode("utf-8") if method == "POST" else None
    req = urllib.request.Request(url, data=body, method=method,
                                 headers={"X-Token": info["token"], "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read() or b"{}")
        except ValueError:
            return None
    except (OSError, ValueError):
        return None


def service(root):
    """(info, status) of the running service, or (info or None, None) when it does not answer."""
    info = read_json(folder(root) / "service.json", None)
    if not info:
        return None, None
    return info, request(info, "GET", "/status", timeout=1.5)


def start(root):
    """Starts the service of the project in the background. Never waits."""
    f = folder(root)
    f.mkdir(parents=True, exist_ok=True)
    marker = f / "starting"
    try:
        if marker.exists() and time.time() - marker.stat().st_mtime < FIRST_WAIT * 2:
            return  # another session is starting it
        marker.write_text(str(time.time()), encoding="utf-8")
    except OSError:
        pass
    cmd = [str(rag_python()), str(Path(__file__).with_name("embed_service.py")), "--root", str(root),
           "--model", installed()["model"], "--models", str(home() / "models"), "--idle", str(idle_stop())]
    log = open(f / "service.log", "ab")
    kw = {"stdin": subprocess.DEVNULL, "stdout": log, "stderr": log, "cwd": str(root)}
    if os.name == "nt":
        kw["creationflags"] = 0x00000008 | 0x00000200 | 0x08000000  # detached, new group, no window
    else:
        kw["start_new_session"] = True
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    env.pop("PROJECTWRIGHT_REEXEC", None)
    subprocess.Popen(cmd, env=env, **kw)


def kill_stale(root, info):
    """A service that does not answer: asked to stop, then ended."""
    if not info:
        return
    if request(info, "POST", "/stop", timeout=1.0) is None:
        stamp = folder(root) / "service.json"
        try:
            recent = time.time() - stamp.stat().st_mtime < idle_stop() * 2
        except OSError:
            recent = False
        if recent and info.get("pid"):  # never a pid that may have been reused long after
            try:
                os.kill(int(info["pid"]), signal.SIGTERM)
            except (OSError, ValueError):
                pass
    try:
        (folder(root) / "service.json").unlink()
    except OSError:
        pass


def wait_ready(root, seconds):
    end = time.time() + seconds
    while time.time() < end:
        info, st = service(root)
        if st and st.get("ready"):
            return info
        if st and st.get("error"):
            return None
        time.sleep(0.3)
    return None


def recovery(root):
    return read_json(folder(root) / "state.json", {})


def ensure(root, wait=True):
    """The service ready to search, or None (then the word search is used).

    Applies the recovery: the first start is waited for, the next ones run in the
    background at growing intervals, then a warning is given once.
    """
    ok, _why = in_use(root)
    info, st = service(root)
    if not ok:
        if st:  # turned off, or the wiki shrank: the service of the project is not kept running
            request(info, "POST", "/stop", timeout=1.0)
        return None
    state = recovery(root)
    if st and st.get("ready"):
        if state.get("failures"):
            write_json(folder(root) / "state.json", dict(state, failures=0, next_try=0, gave_up=False, warned=False))
        return info
    if st and st.get("loading") and not st.get("error"):
        return wait_ready(root, FIRST_WAIT) if wait else None
    if st and not st.get("error"):
        return None  # answering, still indexing: the word search for now
    failures = state.get("failures", 0)
    if state.get("gave_up"):
        return None
    if failures == 0:
        kill_stale(root, info)
        start(root)
        ready = wait_ready(root, FIRST_WAIT) if wait else None
        if ready or not wait:
            return ready
        _info, st = service(root)
        if st and not st.get("error"):
            return None  # it started and is still building the index: not a failure
        write_json(folder(root) / "state.json", dict(state, failures=1, next_try=time.time() + RETRY_AFTER[0],
                                                     last_error=(service(root)[1] or {}).get("error")))
        return None
    if time.time() >= state.get("next_try", 0):
        if failures > len(RETRY_AFTER):
            kill_stale(root, info)  # a service left in error is not kept running
            write_json(folder(root) / "state.json", dict(state, gave_up=True))
            return None
        kill_stale(root, info)
        start(root)
        nxt = RETRY_AFTER[min(failures, len(RETRY_AFTER) - 1)]
        write_json(folder(root) / "state.json", dict(state, failures=failures + 1, next_try=time.time() + nxt))
    return None


def warning(root):
    """A warning to give once when the service could not be recovered, else ""."""
    state = recovery(root)
    if not state.get("gave_up") or state.get("warned"):
        return ""
    write_json(folder(root) / "state.json", dict(state, warned=True))
    return ("projectwright: the content search of the wiki (RAG) could not be started again; searches go on "
            "with the word search only. Tell the user in plain words, and suggest /projectwright:rag to see "
            "what happened (details in %s/service.log)." % PROJECT_DIR)


def search(root, query, k=10, wait=True):
    """Passages closest in content, or None when the content search is not available."""
    info = ensure(root, wait=wait)
    if not info:
        return None
    r = request(info, "POST", "/search", {"query": query, "k": k}, timeout=20)
    return r.get("results") if r and "results" in r else None


# -- commands

def install():
    target = home()
    target.mkdir(parents=True, exist_ok=True)
    py = rag_python()
    if not py.exists():
        print("Creating the Python environment in %s …" % (target / "venv"))
        subprocess.run([sys.executable, "-m", "venv", str(target / "venv")], check=True)
    print("Installing %s …" % LIBRARY)
    subprocess.run([str(py), "-m", "pip", "install", "-q", "--disable-pip-version-check", LIBRARY], check=True)
    print("Downloading the model %s …" % MODEL)
    code = ("from fastembed import TextEmbedding; import sys; "
            "list(TextEmbedding(sys.argv[1], cache_dir=sys.argv[2]).embed(['ok']))")
    subprocess.run([str(py), "-c", code, MODEL, str(target / "models")], check=True)
    write_json(target / "installed.json", {"library": LIBRARY, "model": MODEL,
                                           "installed": time.strftime("%Y-%m-%d")})
    print("Content search installed.")


def status(root):
    inst = installed()
    ok, why = in_use(root)
    info, st = service(root)
    state = recovery(root)
    ps, us = project_settings(root), user_settings()
    return {
        "enabled": ps["enabled"], "settings_project": "project.yaml (rag.enabled, rag.min_wiki_files)",
        "settings_user": str(home() / "settings.json"),
        "installed": bool(inst), "library": (inst or {}).get("library"), "model": (inst or {}).get("model"),
        "in_use": ok, "why_not": why or None, "wiki_files": wiki_size(root), "min_wiki_files": ps["min_wiki_files"],
        "service": ("ready" if st and st.get("ready") else "loading" if st and st.get("loading")
                    else "indexing" if st and not st.get("error") else "error" if st else "stopped"),
        "error": (st or {}).get("error") or state.get("last_error"),
        "passages": (st or {}).get("passages"), "index_updated": (st or {}).get("updated"),
        "stops_in_seconds": (st or {}).get("idle_stop_in"), "idle_stop_minutes": us["idle_stop_minutes"],
        "restarts_failed": state.get("failures", 0), "gave_up": bool(state.get("gave_up")),
    }


def render_status(s):
    lines = ["Content search (RAG):",
             "- installed: %s" % ("yes (%s, %s)" % (s["library"], s["model"]) if s["installed"] else "no"),
             "- in use: %s" % ("yes" if s["in_use"] else "no — " + s["why_not"]),
             "- turned on for this project: %s" % ("yes" if s["enabled"] else "no"),
             "- wiki: %d files (in use from %d)" % (s["wiki_files"], s["min_wiki_files"]),
             "- service: %s" % s["service"],
             "- stops after: %d min without use" % s["idle_stop_minutes"]]
    if s["service"] == "ready":
        lines.append("- index: %s passages, updated %s" % (s["passages"], s["index_updated"] or "—"))
        lines.append("- stops by itself in: %d min, if not used" % ((s["stops_in_seconds"] or 0) // 60))
    if s["error"]:
        lines.append("- last error: %s" % s["error"])
    if s["restarts_failed"]:
        lines.append("- failed starts: %d%s" % (s["restarts_failed"], " (gave up until the next session)" if s["gave_up"] else ""))
    lines.append("- settings: project in %s; this machine in %s" % (s["settings_project"], s["settings_user"]))
    return "\n".join(lines)


def session_start(root, session):
    state = recovery(root)
    sessions = sorted(set(state.get("sessions", [])) | ({session} if session else set()))
    write_json(folder(root) / "state.json", {"sessions": sessions})  # a new session starts over
    if in_use(root)[0]:
        info, st = service(root)
        if not st:
            kill_stale(root, info)
            start(root)


def session_end(root, session):
    state = recovery(root)
    sessions = [s for s in state.get("sessions", []) if s != session]
    write_json(folder(root) / "state.json", dict(state, sessions=sessions))
    if not sessions:
        info, st = service(root)
        if st:
            request(info, "POST", "/stop", timeout=1.0)


def refresh(root, data):
    path = (data.get("tool_input") or {}).get("file_path") or ""
    if not path:
        return
    p = Path(path) if os.path.isabs(path) else Path(root) / path
    rel = pwlib.rel(root, p)
    if not rel.startswith(("wiki/", "wiki-sources/")) or not rel.endswith(".md"):
        return
    info, st = service(root)
    if st and st.get("ready"):
        request(info, "POST", "/refresh", timeout=0.5)  # not waited for: the next search re-indexes anyway


def run_hook(event):
    pwlib.setup_output()
    try:
        data = json.loads(sys.stdin.read() or "{}")
        root = pwlib.find_root(None, hook=True)
        if root is None or pwlib.check_python():
            return 0
        session = data.get("session_id")
        if event == "session-start":
            session_start(root, session)
        elif event == "session-end":
            session_end(root, session)
        elif event == "refresh":
            refresh(root, data)
    except Exception:
        pass
    return 0


def main():
    pwlib.ensure_python()
    if "--hook" in sys.argv[1:]:
        args = [a for a in sys.argv[1:] if a != "--hook"]
        return run_hook(args[0] if args else "")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["install", "status", "start", "stop", "set"])
    ap.add_argument("key", nargs="?", choices=["idle-stop-minutes"])
    ap.add_argument("value", nargs="?", type=int)
    ap.add_argument("--format", choices=["md", "json"], default="md")
    ap.add_argument("--root")
    args = ap.parse_args()
    if args.command == "install":
        pwlib.setup_output()
        install()
        return 0
    if args.command == "set":
        pwlib.setup_output()
        if args.key != "idle-stop-minutes" or not args.value or args.value < 1:
            print("Usage: rag.py set idle-stop-minutes <minutes, 1 or more>")
            return 2
        write_json(home() / "settings.json", dict(read_json(home() / "settings.json", {}), idle_stop_minutes=args.value))
        print("The service will stop after %d min without use (from its next start)." % args.value)
        return 0
    root, _project, _schema = pwlib.start(args.root)
    if args.command == "status":
        s = status(root)
        print(json.dumps(s, ensure_ascii=False, indent=2) if args.format == "json" else render_status(s))
    elif args.command == "start":
        if not installed():
            print("Not installed: run rag.py install first.")
            return 1
        write_json(folder(root) / "state.json", dict(recovery(root), failures=0, gave_up=False, warned=False))
        info = ensure(root, wait=True)
        print("Service ready." if info else "Service starting (or failed): see rag.py status.")
    elif args.command == "stop":
        info, st = service(root)
        if st:
            request(info, "POST", "/stop", timeout=2.0)
        print("Service stopped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
