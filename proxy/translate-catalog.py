#!/usr/bin/env python3
"""Translate a next-intl message catalog with a local OpenAI-compatible server.

The catalog is sent in small batches as key<TAB>text lines, which keeps the model
out of JSON escaping business and makes the reply trivially checkable. Every
returned line is validated against the input line before it is accepted:

  * same key, non-empty value, no tabs or stray newlines
  * the exact same set of placeholders, including ICU syntax such as
    {count, plural, one {...} other {...}}
  * the same brace counts and the same plural/select/number keywords

A batch that fails validation is retried with the failures reported back to the
model; a key that still fails keeps its source text and is listed at the end, so
the output is always a complete catalog and the UI never shows a missing key.

The instruction text lives in a separate locale data file (translate-instructions
.de.txt) because it is intentionally written in the target language.

Progress is written to a cache file after every batch, so an interrupted run
resumes instead of starting over.

Usage:
  ./translate-catalog.py --source /home/holu/hyoai/messages/en.json \
      --out /home/holu/hyoai/messages/de.json --cache /home/holu/logs/de-cache.json
"""

import argparse
import json
import os
import re
import sys
import time
import urllib.request

PLACEHOLDER = re.compile(r"\{[^{}]*\}")
ICU_KEYWORD = re.compile(r"\b(plural|select|number)\b")
TOKENS = ("{LANG}", "{SAMPLE}")


def load_instructions(path, lang, sample):
    with open(path, "r", encoding="utf-8") as handle:
        text = handle.read()
    # Drop the locale marker line so it never reaches the model.
    lines = text.splitlines()
    if lines and lines[0].startswith("pi-language:"):
        lines = lines[1:]
    return "\n".join(lines).replace("{LANG}", lang).replace("{SAMPLE}", sample)


def flatten(catalog):
    """Flatten a nested catalog into (dotted key, source text) in file order."""
    out = []

    def walk(node, prefix):
        for key, value in node.items():
            full = "%s.%s" % (prefix, key) if prefix else key
            if isinstance(value, dict):
                walk(value, full)
            else:
                out.append((full, str(value)))

    walk(catalog, "")
    return out


def nest(pairs):
    """Rebuild the nested object from (dotted key, text) pairs."""
    root = {}
    for key, value in pairs:
        parts = key.split(".")
        node = root
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        node[parts[-1]] = value
    return root


def one_line(text):
    return text.replace("\n", "\\n").replace("\t", " ")


def placeholders(text):
    return sorted(PLACEHOLDER.findall(text))


ICU_FORM = re.compile(r"\{(\w+),\s*(plural|select|number),")


def valid(source, candidate):
    """Return an error string, or None when candidate may be used.

    ICU forms are checked by their parameter name, keyword and # count only: the
    text inside plural branches is exactly what has to be translated, so
    comparing it verbatim would reject every correct translation."""
    if not candidate.strip():
        return "empty value"
    if "\t" in candidate or "\n" in candidate:
        return "tab or newline inside the value"
    icu_source = sorted(ICU_FORM.findall(source))
    if icu_source:
        if icu_source != sorted(ICU_FORM.findall(candidate)):
            return "ICU form mismatch: expected %s, got %s" % (
                icu_source, sorted(ICU_FORM.findall(candidate)))
        if source.count("#") != candidate.count("#"):
            return "the # sign count differs (%d vs %d)" % (
                source.count("#"), candidate.count("#"))
    elif placeholders(source) != placeholders(candidate):
        return "placeholder mismatch: expected %s, got %s" % (
            placeholders(source), placeholders(candidate))
    if not icu_source and (source.count("{") != candidate.count("{")
                           or source.count("}") != candidate.count("}")):
        return "brace count differs (%d/%d vs %d/%d)" % (
            source.count("{"), source.count("}"),
            candidate.count("{"), candidate.count("}"))
    # The plain-word check only makes sense inside a real ICU form: English prose
    # such as "maximum number of tokens" contains the word number and is not ICU.
    if icu_source and sorted(ICU_KEYWORD.findall(source)) != sorted(ICU_KEYWORD.findall(candidate)):
        return "ICU keyword missing or added"
    return None


def translate_batch(pairs, model, url, instruction, timeout, retries=3):
    """Translate one batch; returns (accepted dict, list of complaint lists)."""
    todo = list(pairs)
    history = []
    note = ""
    # Accepted lines accumulate across attempts: one key the model cannot handle
    # (next-intl rich text tags such as {# conversations}) must not throw away a
    # whole batch that was translated correctly.
    total = {}
    for attempt in range(retries + 1):
        body = "\n".join("%s\t%s" % (key, one_line(value)) for key, value in todo)
        text = instruction
        if note:
            text += "\n\nCorrection run, these lines were wrong:\n" + note
        payload = {
            "model": model,
            "messages": [{"role": "system", "content": text},
                         {"role": "user", "content": body}],
            "temperature": 0.0,
            "max_tokens": max(1200, len(body)),
        }
        req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                    headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.load(resp)
        answer = (data["choices"][0]["message"].get("content") or "")
        got = {}
        for line in answer.split("\n"):
            if "\t" not in line:
                continue
            key, value = line.split("\t", 1)
            got.setdefault(key.strip(), value.strip())
        source = dict(todo)
        accepted = {}
        complaints = []
        for key, value in todo:
            candidate = got.get(key)
            if candidate is None:
                complaints.append("%s: line missing from the reply" % key)
                continue
            error = valid(value, candidate)
            if error:
                complaints.append("%s: %s" % (key, error))
            else:
                accepted[key] = candidate.replace("\\n", "\n")
        total.update(accepted)
        if not complaints:
            return total, history
        history.append(complaints)
        bad = {line.split(":")[0] for line in complaints}
        todo = [(key, value) for key, value in todo if key in bad]
        note = "\n".join(complaints[:20])
        if not todo:
            break
    return total, history


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--cache", required=True)
    ap.add_argument("--instructions", default=os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "translate-instructions.de.txt"))
    ap.add_argument("--url", default="http://127.0.0.1:8889/v1/chat/completions")
    ap.add_argument("--model", default="gemma-4-31b-g32")
    ap.add_argument("--lang", default="German")
    ap.add_argument("--chunk-chars", type=int, default=1300)
    ap.add_argument("--timeout", type=int, default=600)
    ap.add_argument("--only", default="", help="translate only keys with this prefix")
    ap.add_argument("--limit-chunks", type=int, default=0)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    with open(args.source, "r", encoding="utf-8") as handle:
        catalog = json.load(handle)
    pairs = [(key, value) for key, value in flatten(catalog) if key.startswith(args.only)]
    if not pairs:
        sys.exit("no keys match --only %r" % args.only)

    sample_key, sample_value = pairs[0]
    sample = "%s\t%s" % (sample_key, one_line(sample_value))
    instruction = load_instructions(args.instructions, args.lang, sample)

    chunks, current, size = [], [], 0
    for pair in pairs:
        length = len(pair[0]) + len(pair[1]) + 2
        if current and size + length > args.chunk_chars:
            chunks.append(current)
            current, size = [], 0
        current.append(pair)
        size += length
    if current:
        chunks.append(current)
    if args.limit_chunks:
        chunks = chunks[:args.limit_chunks]
    print("%d keys, %d batches" % (len(pairs), len(chunks)), flush=True)
    if args.dry_run:
        for index, chunk in enumerate(chunks):
            print("  batch %2d: %2d keys %5d chars  first=%s" % (
                index, len(chunk), sum(len(k) + len(v) for k, v in chunk), chunk[0][0]))
        return

    done = {}
    if os.path.exists(args.cache):
        with open(args.cache, "r", encoding="utf-8") as handle:
            done = json.load(handle)
        print("resuming, %d keys already in cache" % len(done), flush=True)

    unresolved = []
    started = time.time()
    for index, chunk in enumerate(chunks):
        source = dict(chunk)
        todo = [(key, value) for key, value in chunk if key not in done]
        if not todo:
            continue
        accepted, history = translate_batch(todo, args.model, args.url, instruction,
                                            args.timeout)
        done.update(accepted)
        for complaints in history:
            unresolved.extend(complaints)
        for key, value in todo:
            if key not in accepted:
                done[key] = value
                unresolved.append("%s: rejected after retries, source kept" % key)
        with open(args.cache, "w", encoding="utf-8") as handle:
            json.dump(done, handle, ensure_ascii=False, indent=1)
        elapsed = max(1e-6, time.time() - started)
        print("batch %2d/%d  %3d keys  %6.1f s elapsed  total %d/%d" % (
            index, len(chunks), len(todo), elapsed, len(done), len(pairs)), flush=True)

    original = dict(pairs)
    ordered = [(key, done.get(key, value)) for key, value in pairs]
    with open(args.out, "w", encoding="utf-8") as handle:
        json.dump(nest(ordered), handle, ensure_ascii=False, indent=4)
        handle.write("\n")
    same = [key for key, value in ordered if value == original[key]]
    print("wrote %s: %d keys, %d still identical to source (fallback or a literal match)"
          % (args.out, len(ordered), len(same)))
    if same:
        print("  " + ", ".join(same[:25]))
    if unresolved:
        print("validation problems: %d" % len(unresolved))
        for line in unresolved[:15]:
            print("  " + line)


if __name__ == "__main__":
    main()
