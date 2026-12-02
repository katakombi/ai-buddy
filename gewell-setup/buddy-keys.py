#!/usr/bin/env python3
"""Mint and manage the api keys that hyoai-serve.py accepts.

The keys are purely a property of the proxy: gewell itself stays unauthenticated
on loopback and knows nothing about them. The store is a small json file outside
the repository (mode 0600), and hyoai-serve.py re-reads it by mtime, so adding
or revoking a key takes effect on the next request without a restart.

    ./buddy-keys.py list
    ./buddy-keys.py add work-laptop
    ./buddy-keys.py add phone                # paste it there once, per device
    ./buddy-keys.py rotate work-laptop
    ./buddy-keys.py remove work-laptop
    ./buddy-keys.py show phone               # print the value again

The proxy never hands a key to a client, and the site is public, so whoever
wants to use the model enters the key themselves: in HyoAI under
Settings -> Models -> API key (stored in that browser's localStorage) or as
Authorization: Bearer in a script. Values stay plaintext here so an owner can
look theirs up again; anyone who can read this file already owns the machine.
"""

import argparse
import json
import os
import secrets
import sys
import time

PREFIX = "abk_"


def store_path(value):
    return os.path.abspath(os.path.expanduser(value))


def read_store(path):
    if not os.path.exists(path):
        return {"version": 1, "default": None, "keys": []}
    with open(path, "r", encoding="utf-8") as handle:
        store = json.load(handle)
    store.setdefault("version", 1)
    store.setdefault("keys", [])
    store.setdefault("default", None)
    return store


def write_store(path, store):
    """Write atomically and keep the file private (a temp file may be world read)."""
    if os.path.dirname(path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(store, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def find(store, label):
    for entry in store["keys"]:
        if entry.get("label") == label:
            return entry
    return None


def new_key():
    return PREFIX + secrets.token_hex(16)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--keys-file",
                    default=os.environ.get("AI_BUDDY_KEYS", "~/ai-buddy/auth/keys.json"))
    cmd = ap.add_subparsers(dest="command", required=True)
    cmd.add_parser("list")
    add = cmd.add_parser("add")
    add.add_argument("label")
    add.add_argument("--default", action="store_true",
                     help="only records which key is the primary one")
    remove = cmd.add_parser("remove")
    remove.add_argument("label")
    default = cmd.add_parser("default")
    default.add_argument("label")
    rotate = cmd.add_parser("rotate")
    rotate.add_argument("label")
    show = cmd.add_parser("show")
    show.add_argument("label")
    args = ap.parse_args()

    path = store_path(args.keys_file)
    store = read_store(path)

    if args.command == "list":
        if not store["keys"]:
            print("no keys in %s (the proxy leaves its api gate off)" % path)
            return 0
        print("store: %s   default: %s" % (path, store["default"]))
        for entry in store["keys"]:
            marker = "  [default]" if entry["label"] == store["default"] else ""
            print("  %-18s %-18s %s%s" % (
                entry["label"],
                (entry["value"][:9] + "..." + entry["value"][-4:]) if entry.get("value") else "(hash)",
                entry.get("created", ""), marker))
        return 0

    if args.command == "add":
        if find(store, args.label):
            print("label %r already exists, use rotate or remove first" % args.label, file=sys.stderr)
            return 1
        value = new_key()
        store["keys"].append({"label": args.label, "value": value,
                              "created": time.strftime("%Y-%m-%dT%H:%M:%S%z")})
        if args.default or not store["default"]:
            store["default"] = args.label
        write_store(path, store)
        print("added %r to %s" % (args.label, path))
        print("key:  %s" % value)
        print("Use it as:  Authorization: Bearer %s   (or x-api-key)" % value)
        print("Enter it in HyoAI under Settings -> Models -> API key, or send it as")
        print("Authorization: Bearer. The proxy never hands it out by itself.")
        return 0

    if args.command == "remove":
        entry = find(store, args.label)
        if not entry:
            print("no such label: %s" % args.label, file=sys.stderr)
            return 1
        store["keys"].remove(entry)
        if store["default"] == args.label:
            store["default"] = store["keys"][0]["label"] if store["keys"] else None
        write_store(path, store)
        print("removed %r (default is now %s)" % (args.label, store["default"]))
        return 0

    if args.command == "default":
        if not find(store, args.label):
            print("no such label: %s" % args.label, file=sys.stderr)
            return 1
        store["default"] = args.label
        write_store(path, store)
        print("default key: %s" % args.label)
        return 0

    if args.command == "rotate":
        entry = find(store, args.label)
        if not entry:
            print("no such label: %s" % args.label, file=sys.stderr)
            return 1
        entry["value"] = new_key()
        entry["rotated"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        write_store(path, store)
        print("rotated %r" % args.label)
        print("new key: %s" % entry["value"])
        print("Clients still holding the old key get 401 from the next request on.")
        return 0

    if args.command == "show":
        entry = find(store, args.label)
        if not entry:
            print("no such label: %s" % args.label, file=sys.stderr)
            return 1
        if not entry.get("value"):
            print("%s stores only a sha256 digest, the value cannot be recovered" % args.label,
                  file=sys.stderr)
            return 1
        print(entry["value"])
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
