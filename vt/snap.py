"""Transactional snapshots of deliverable files inside the task container.

save TAG paths    -> copy each existing path (file or directory) to SNAP_ROOT/TAG
hash paths        -> {"hashes": {path: sha256 | "absent"}}
restore TAG paths -> put every path back exactly as saved (deleting paths that
                     did not exist at save time)
"""

import hashlib
import json
import os
import shutil

SNAP_ROOT = os.environ.get("VT_SNAP_ROOT", "/tmp/vt_snap")


def digest(path):
    if not os.path.exists(path):
        return "absent"
    h = hashlib.sha256()
    if os.path.isdir(path):
        for root, dirs, files in os.walk(path):
            dirs.sort()
            for f in sorted(files):
                p = os.path.join(root, f)
                h.update(os.path.relpath(p, path).encode())
                with open(p, "rb") as fh:
                    for chunk in iter(lambda: fh.read(1 << 20), b""):
                        h.update(chunk)
        return "dir:" + h.hexdigest()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def hashes(paths):
    return {"hashes": {p: digest(p) for p in paths}}


def _slot(tag, path):
    return os.path.join(SNAP_ROOT, tag, hashlib.sha1(path.encode()).hexdigest())


def save(tag, paths):
    base = os.path.join(SNAP_ROOT, tag)
    if os.path.exists(base):
        shutil.rmtree(base)
    os.makedirs(base)
    manifest = {}
    for p in paths:
        d = digest(p)
        manifest[p] = d
        if d == "absent":
            continue
        dst = _slot(tag, p)
        if os.path.isdir(p):
            shutil.copytree(p, dst, symlinks=True)
        else:
            shutil.copy2(p, dst)
    with open(os.path.join(base, "manifest.json"), "w") as f:
        json.dump(manifest, f)
    return {"tag": tag, "hashes": manifest}


def restore(tag, paths=None):
    base = os.path.join(SNAP_ROOT, tag)
    with open(os.path.join(base, "manifest.json")) as f:
        manifest = json.load(f)
    restored, removed, unchanged = [], [], []
    for p, d in manifest.items():
        if paths is not None and p not in paths:
            continue
        if digest(p) == d:
            unchanged.append(p)
            continue
        if os.path.isdir(p):
            shutil.rmtree(p)
        elif os.path.exists(p):
            os.remove(p)
        if d == "absent":
            removed.append(p)
            continue
        src = _slot(tag, p)
        os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
        if os.path.isdir(src):
            shutil.copytree(src, p, symlinks=True)
        else:
            shutil.copy2(src, p)
        restored.append(p)
    return {"tag": tag, "restored": restored, "removed": removed, "unchanged": unchanged}
