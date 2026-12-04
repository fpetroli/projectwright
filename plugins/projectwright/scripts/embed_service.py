#!/usr/bin/env python3
"""embed_service — the local service of the content search (RAG) of one project.

Started by rag.py with the Python of the optional installation (never by hand):
    <rag python> embed_service.py --root <project> --model <model> --models <dir> --idle <seconds>

It keeps the embedding model in memory and the index of the wiki of one project
(.claude/.projectwright-rag/), and answers on 127.0.0.1 only, with a token, through
a few JSON requests:
    GET  /status            state of the service and of the index
    POST /search {query, k} passages closest in content, best passage per note
    POST /refresh           re-index the files of the wiki that changed (also done before every search)
    POST /stop              stop the service

It writes service.json (port, token, pid) once it listens, and stops by itself
after `--idle` seconds without requests.
"""
import argparse
import hashlib
import json
import os
import secrets
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pwlib   # noqa: E402
import search  # noqa: E402

import numpy as np                      # noqa: E402  (optional installation)
from fastembed import TextEmbedding     # noqa: E402  (optional installation)

INDEX_VERSION = 1


def content_hash(path):
    try:
        return hashlib.sha1(Path(path).read_bytes()).hexdigest()
    except OSError:
        return None


class Index:
    """Vectors of the passages of the wiki, kept up to date file by file."""

    def __init__(self, root, model_name, models_dir, folder):
        self.root, self.model_name, self.folder = Path(root), model_name, Path(folder)
        self.model = TextEmbedding(model_name, cache_dir=str(models_dir))
        self.lock = threading.Lock()
        self.files = {}      # rel path -> {"stamp": [mtime, size], "hash": sha1 of the content}
        self.meta = []       # one dict per passage (note, title, path, section, excerpt, links)
        self.vectors = np.zeros((0, 1), dtype=np.float32)
        self.ready = False
        self.updated = None
        self._load()

    # -- persistence
    def _load(self):
        try:
            info = json.loads((self.folder / "index.json").read_text(encoding="utf-8"))
            if info.get("version") != INDEX_VERSION or info.get("model") != self.model_name:
                return  # another model or format: rebuilt from scratch
            self.files, self.meta = info["files"], info["passages"]
            self.vectors = np.load(self.folder / "vectors.npy")
            self.updated = info.get("updated")
        except (OSError, ValueError, KeyError):
            self.files, self.meta = {}, []

    def _save(self):
        self.folder.mkdir(parents=True, exist_ok=True)
        tmp = self.folder / "vectors.tmp.npy"
        np.save(tmp, self.vectors)
        os.replace(tmp, self.folder / "vectors.npy")
        info = {"version": INDEX_VERSION, "model": self.model_name, "updated": self.updated,
                "files": self.files, "passages": self.meta}
        tmp = self.folder / "index.tmp.json"
        tmp.write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.folder / "index.json")

    # -- update
    def _embed(self, texts):
        if not texts:
            return np.zeros((0, self.vectors.shape[1] if self.vectors.size else 1), dtype=np.float32)
        v = np.array(list(self.model.embed(texts)), dtype=np.float32)
        return v / np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-9)

    def refresh(self):
        """Re-index only the files whose content changed, were added or were removed. Returns how many.

        Date and size are only a quick filter: a file with a new date (a copy, a git checkout
        or pull) is read and re-indexed only when its content is different."""
        with self.lock:
            current, changed, touched = {}, set(), False
            for path in pwlib.wiki_files(self.root):
                rp = pwlib.rel(self.root, path)
                st = path.stat()
                stamp = [st.st_mtime, st.st_size]
                old = self.files.get(rp, {})
                entry = {"stamp": stamp, "hash": old.get("hash")}
                if old.get("stamp") != stamp or not old.get("hash"):
                    entry["hash"] = content_hash(path)
                    touched = True
                    if entry["hash"] != old.get("hash") and (old.get("stamp") != stamp or not old):
                        changed.add(rp)
                current[rp] = entry
            gone = set(self.files) - set(current)
            if touched and not (changed or gone) and self.ready:
                self.files = current  # only dates changed: remember them, nothing to re-index
                self._save()
            if changed or gone or not self.ready:
                drop = changed | gone
                keep = [i for i, m in enumerate(self.meta) if m["path"] not in drop]
                meta = [self.meta[i] for i in keep]
                vectors = self.vectors[keep] if len(self.meta) else self.vectors
                new = []
                for p in sorted(changed):
                    new += search.note_passages(self.root, self.root / p)
                if new:
                    v = self._embed([n["title"] + "\n" + n["text"][:search.MAX_PASSAGE] for n in new])
                    vectors = v if not len(meta) else np.vstack([vectors, v])
                    meta += [{k: n[k] for k in ("note", "title", "path", "section", "links")}
                             | {"excerpt": search.excerpt(n["text"])} for n in new]
                self.meta, self.vectors = meta, vectors
                self.files = current
                if changed or gone:
                    self.updated = time.strftime("%Y-%m-%dT%H:%M:%S")
                if changed or gone or touched:
                    self._save()
                self.ready = True
            return len(changed) + len(gone)

    def search(self, query, k):
        self.refresh()
        with self.lock:
            if not len(self.meta):
                return []
            q = self._embed([query])[0]
            sims = self.vectors @ q
            seen, out = set(), []
            for i in np.argsort(-sims):
                m = self.meta[int(i)]
                if m["note"] in seen:
                    continue
                seen.add(m["note"])
                out.append(dict(m, similarity=round(float(sims[i]), 4)))
                if len(out) >= k:
                    break
            return out


def serve(args):
    root = Path(args.root).resolve()
    folder = root / ".claude" / ".projectwright-rag"
    folder.mkdir(parents=True, exist_ok=True)
    token = secrets.token_hex(16)
    state = {"last": time.time(), "index": None, "error": None, "loading": True}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _reply(self, code, data):
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _body(self):
            n = int(self.headers.get("Content-Length") or 0)
            return json.loads(self.rfile.read(n) or b"{}")

        def _allowed(self):
            if not secrets.compare_digest(self.headers.get("X-Token", ""), token):
                self._reply(403, {"error": "forbidden"})
                return False
            state["last"] = time.time()
            return True

        def do_GET(self):
            if not self._allowed():
                return
            idx = state["index"]
            self._reply(200, {"pid": os.getpid(), "model": args.model, "loading": state["loading"],
                              "ready": bool(idx and idx.ready), "error": state["error"],
                              "passages": len(idx.meta) if idx else 0,
                              "files": len(idx.files) if idx else 0,
                              "updated": idx.updated if idx else None,
                              "idle_stop_in": max(0, int(args.idle - (time.time() - state["last"])))})

        def do_POST(self):
            if not self._allowed():
                return
            idx = state["index"]
            try:
                if self.path == "/stop":
                    self._reply(200, {"stopping": True})
                    threading.Thread(target=server.shutdown, daemon=True).start()
                elif not (idx and idx.ready):
                    self._reply(503, {"ready": False, "loading": state["loading"], "error": state["error"]})
                elif self.path == "/search":
                    data = self._body()
                    self._reply(200, {"results": idx.search(str(data.get("query", "")), int(data.get("k", 10)))})
                elif self.path == "/refresh":
                    self._reply(200, {"changed": idx.refresh()})
                else:
                    self._reply(404, {"error": "unknown request"})
            except Exception as e:  # a failed request never stops the service
                self._reply(500, {"error": str(e)})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    info = {"port": server.server_address[1], "token": token, "pid": os.getpid(),
            "model": args.model, "started": time.time()}
    tmp = folder / "service.tmp.json"
    tmp.write_text(json.dumps(info), encoding="utf-8")
    os.replace(tmp, folder / "service.json")
    try:
        (folder / "starting").unlink()  # rag.py marks a start in progress, so that two sessions do not start two services
    except OSError:
        pass

    def load():
        try:
            idx = Index(root, args.model, args.models, folder)
            state["index"] = idx
            state["loading"] = False
            idx.refresh()
        except Exception as e:
            state["error"] = "%s: %s" % (type(e).__name__, e)
            state["loading"] = False

    def watch_idle():
        while True:
            time.sleep(min(30, args.idle))
            if time.time() - state["last"] > args.idle:
                server.shutdown()
                return

    threading.Thread(target=load, daemon=True).start()
    threading.Thread(target=watch_idle, daemon=True).start()
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        try:
            cur = json.loads((folder / "service.json").read_text(encoding="utf-8"))
            if cur.get("pid") == os.getpid():
                (folder / "service.json").unlink()
        except (OSError, ValueError):
            pass


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--models", required=True)
    ap.add_argument("--idle", type=int, default=3600)
    serve(ap.parse_args())


if __name__ == "__main__":
    main()
