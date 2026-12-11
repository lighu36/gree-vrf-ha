"""Create the gree-vrf-ha repo and push the local tree via the Git Data API.

github.com:443 is unreliable here, but api.github.com works. Usage:

    GH_TOKEN=<pat> python push_api.py [--repo gree-vrf-ha] [--tag v0.2.2]
"""

from __future__ import annotations

import base64
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

API = "https://api.github.com"
OWNER = "lighu36"
TOKEN = os.environ["GH_TOKEN"]
ROOT = Path(__file__).parent

SKIP_DIRS = {".git", "__pycache__", ".pytest_cache"}
SKIP_SUFFIX = {".pyc", ".zip"}


def call(method: str, path: str, body=None, ok=(200, 201, 204)):
    url = path if path.startswith("http") else API + path
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", f"Bearer {TOKEN}")
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("X-GitHub-Api-Version", "2022-11-28")
    if data:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as err:
        raw = err.read()
        payload = None
        try:
            payload = json.loads(raw)
        except Exception:
            payload = raw[:400]
        if err.code in ok:
            return err.code, payload
        raise SystemExit(f"{method} {path} -> {err.code}: {payload}")


def walk():
    for p in sorted(ROOT.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(ROOT)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        if p.suffix in SKIP_SUFFIX:
            continue
        yield p, rel.as_posix()


def main() -> None:
    repo = "gree-vrf-ha"
    tag = None
    args = sys.argv[1:]
    for i, a in enumerate(args):
        if a == "--repo":
            repo = args[i + 1]
        elif a == "--tag":
            tag = args[i + 1]

    status, me = call("GET", "/user")
    print(f"token ok: {me['login']}")

    status, _ = call("GET", f"/repos/{OWNER}/{repo}", ok=(200, 404))
    if status == 404:
        call(
            "POST",
            "/user/repos",
            {
                "name": repo,
                "description": "Home Assistant integration for Gree VRF / multi-split air conditioners via the Gree+ cloud MQTT gateway",
                "private": False,
                "has_issues": True,
                "has_wiki": False,
            },
        )
        print(f"created {OWNER}/{repo}")
    else:
        print(f"{OWNER}/{repo} already exists")

    files = list(walk())
    print(f"uploading {len(files)} files")

    # A brand-new repo has no commits, and the blobs API answers
    # 409 "Git Repository is empty" until one exists. Seed it with a
    # placeholder file through the Contents API first.
    status, _ = call("GET", f"/repos/{OWNER}/{repo}/git/ref/heads/main", ok=(200, 404, 409))
    if status != 200:
        call("PUT", f"/repos/{OWNER}/{repo}/contents/.bootstrap", {
            "message": "chore: initialise repository",
            "content": base64.b64encode(b"bootstrap\n").decode(),
            "branch": "main",
        })
        print("seeded empty repo")

    blobs = {}
    for path, rel in files:
        content = base64.b64encode(path.read_bytes()).decode()
        _, res = call("POST", f"/repos/{OWNER}/{repo}/git/blobs",
                      {"content": content, "encoding": "base64"})
        blobs[rel] = res["sha"]

    _, ref = call("GET", f"/repos/{OWNER}/{repo}/git/ref/heads/main", ok=(200, 404, 409))
    parent = ref["object"]["sha"] if ref and "object" in (ref or {}) else None
    if parent:
        _, commit = call("GET", f"/repos/{OWNER}/{repo}/git/commits/{parent}")
        base_tree = commit["tree"]["sha"]
        _, tree = call("GET", f"/repos/{OWNER}/{repo}/git/trees/{base_tree}?recursive=1")
        for entry in tree.get("tree", []):
            if entry["type"] == "blob" and entry["path"] not in blobs:
                call("DELETE", f"/repos/{OWNER}/{repo}/contents/{entry['path']}",
                     {"message": "remove stale file", "sha": entry["sha"], "branch": "main"},
                     ok=(200, 404))
        print(f"existing tree: {len(tree.get('tree', []))} entries")

    _, new_tree = call("POST", f"/repos/{OWNER}/{repo}/git/trees", {
        "tree": [{"path": p, "mode": "100644", "type": "blob", "sha": s}
                 for p, s in blobs.items()]
    })

    message = "feat: Gree VRF (multi-split) integration via Gree+ cloud MQTT v0.2.2"
    commit_body = {"message": message, "tree": new_tree["sha"], "parents": []}
    if parent:
        commit_body["parents"] = [parent]
    _, new_commit = call("POST", f"/repos/{OWNER}/{repo}/git/commits", commit_body)
    sha = new_commit["sha"]
    print(f"commit {sha[:8]}")

    if parent:
        call("PATCH", f"/repos/{OWNER}/{repo}/git/refs/heads/main", {"sha": sha, "force": True})
    else:
        call("POST", f"/repos/{OWNER}/{repo}/git/refs",
             {"ref": "refs/heads/main", "sha": sha})

    if tag:
        call("POST", f"/repos/{OWNER}/{repo}/git/refs",
             {"ref": f"refs/tags/{tag}", "sha": sha}, ok=(201, 422))
        print(f"tag {tag} -> {sha[:8]}")

    print(f"https://github.com/{OWNER}/{repo}")


if __name__ == "__main__":
    main()
