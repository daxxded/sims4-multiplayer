"""Mod list fingerprinting so every player runs the same mods.

Mods are compared by content hash, not by folder, so players may sort their
Mods folder however they like. Hashes are cached by (path, size, mtime)
because a Mods folder can hold many gigabytes.
"""

import hashlib
import json
import os

MOD_EXTS = (".package", ".ts4script")


def _cache_path():
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    d = os.path.join(base, "S4MP")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, "modhash_cache.json")


def _hash_file(path):
    h = hashlib.blake2b(digest_size=12)
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1 << 20)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def scan_mods(mods_dir, cache_file=None):
    """Return a sorted list of {"name", "hash", "size"} for every mod file."""
    if not mods_dir or not os.path.isdir(mods_dir):
        return []
    cache_file = cache_file or _cache_path()
    try:
        with open(cache_file, "r", encoding="utf-8") as f:
            cache = json.load(f)
    except (OSError, ValueError):
        cache = {}
    new_cache = {}
    mods = []
    for root, _dirs, files in os.walk(mods_dir):
        for n in files:
            if not n.lower().endswith(MOD_EXTS):
                continue
            p = os.path.join(root, n)
            try:
                st = os.stat(p)
            except OSError:
                continue
            key = "%s|%d|%d" % (p, st.st_size, int(st.st_mtime))
            digest = cache.get(key)
            if digest is None:
                try:
                    digest = _hash_file(p)
                except OSError:
                    continue
            new_cache[key] = digest
            mods.append({"name": n, "hash": digest, "size": st.st_size})
    try:
        with open(cache_file, "w", encoding="utf-8") as f:
            json.dump(new_cache, f)
    except OSError:
        pass
    mods.sort(key=lambda m: (m["name"].lower(), m["hash"]))
    return mods


def mods_fingerprint(mods):
    h = hashlib.blake2b(digest_size=8)
    for m in sorted(x["hash"] for x in mods):
        h.update(m.encode("ascii"))
    return h.hexdigest()


def diff_mods(host_mods, client_mods):
    """Return (missing_on_client, extra_on_client) as lists of names."""
    host = {m["hash"]: m["name"] for m in host_mods}
    client = {m["hash"]: m["name"] for m in client_mods}
    missing = sorted(host[h] for h in host if h not in client)
    extra = sorted(client[h] for h in client if h not in host)
    return missing, extra


def describe_mismatch(missing, extra, limit=6):
    parts = []
    if missing:
        parts.append("missing %d mod(s): %s%s" % (len(missing), ", ".join(missing[:limit]),
                                                   " ..." if len(missing) > limit else ""))
    if extra:
        parts.append("%d mod(s) the host does not have: %s%s" % (len(extra), ", ".join(extra[:limit]),
                                                                  " ..." if len(extra) > limit else ""))
    return "; ".join(parts)
