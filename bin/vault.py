#!/usr/bin/env python3
"""vault — graph-aware CLI for an Obsidian vault.

Subcommands:
  stats                          Vault overview
  find <query>                   Lexical (BM25-ish) ranker over notes
  query [--tag --status --type --project]
                                 Frontmatter filter
  project <name>                 Notes with `project: <name>` frontmatter
  tag <tag>                      Notes carrying a tag
  recent [--days N]              Recently modified notes
  orphans                        Notes with no incoming links
  show <note>                    Frontmatter + link counts + first paragraph
  links <note> [--to|--from]     Backlinks / forward links
  neighbors <note> [--depth N]   BFS k-hop neighborhood
  path <a> <b>                   Shortest wikilink path
  index [--rebuild]              Inspect / rebuild the cached index
  embed [--rebuild]              (Re-)build the semantic vector store

Index is cached per-vault at $XDG_CACHE_HOME/agent-vault/<hash>/index.json.
Core is stdlib-only; the optional `embed` subcommand additionally requires
sentence-transformers + numpy (see bin/vault_embed.py).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sys
import time
from collections import defaultdict, deque
from pathlib import Path

INDEX_VERSION = 4  # 4: deep-collision-safe key assignment (_assign_keys)
DEFAULT_VAULT = Path.home() / "obsidian_notes"

# Full note body is cached in the index for lexical search. Capped so a runaway
# note can't bloat index.json — semantic search (vault_embed) covers long notes.
BODY_CAP = 16000

FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.DOTALL)
WIKILINK_RE = re.compile(r"\[\[([^\]]+)\]\]")
H1_RE = re.compile(r"^#\s+(.+)$", re.MULTILINE)
STOPWORDS = {
    "the","a","an","of","in","on","at","to","for","and","or","is","are","was",
    "were","be","this","that","it","as","by","with","from","vs","not","no",
}


# ---------------------------------------------------------------- paths ----

def vault_root(override: str | None = None) -> Path:
    return Path(override or os.environ.get("VAULT_PATH") or DEFAULT_VAULT).expanduser().resolve()

def cache_dir(vault: Path) -> Path:
    h = hashlib.sha256(str(vault).encode("utf-8")).hexdigest()[:12]
    base = Path(os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache"))
    d = base / "agent-vault" / h
    d.mkdir(parents=True, exist_ok=True)
    return d

def index_path(vault: Path) -> Path:
    return cache_dir(vault) / "index.json"

def _atomic_write_text(path: Path, text: str) -> None:
    """Write via a temp file in the SAME dir + os.replace, so a concurrent reader
    (or a second writer: one MCP server per session + cron) never sees a torn file."""
    tmp = path.with_name(f"{path.name}.tmp.{os.getpid()}")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


# ---------------------------------------------------------------- parse ----

def normalize_key(s: str) -> str:
    """Canonical key for a note: lowercase, hyphenated, no extension."""
    s = s.strip()
    if s.lower().endswith(".md"):
        s = s[:-3]
    return s.lower().replace(" ", "-").replace("_", "-")

def parse_frontmatter(text: str) -> tuple[dict, str]:
    """Shallow YAML-ish parser. Handles the subset this vault uses: scalars,
    inline arrays `[a, b, c]`, and block-style lists (the Obsidian Properties
    default), e.g. `tags:` followed by indented `- foo` / `- bar` lines.
    """
    m = FRONTMATTER_RE.match(text)
    if not m:
        return {}, text
    block, body = m.group(1), text[m.end():]
    fm: dict = {}
    lines = block.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i].rstrip()
        i += 1
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or line[:1] in (" ", "\t") or ":" not in line:
            continue
        k, _, v = line.partition(":")
        k = k.strip()
        v = v.strip()
        if v.startswith("[") and v.endswith("]"):
            inner = v[1:-1].strip()
            fm[k] = [x.strip().strip('"').strip("'") for x in inner.split(",") if x.strip()]
        elif v:
            fm[k] = v.strip('"').strip("'")
        else:
            # Empty scalar → consume any block-style "- item" lines that follow.
            # Only indented dash-items are captured, so a nested key won't be.
            items = []
            while i < len(lines) and lines[i][:1] in (" ", "\t") and lines[i].strip().startswith("-"):
                items.append(lines[i].strip()[1:].strip().strip('"').strip("'"))
                i += 1
            if items:
                fm[k] = items
    return fm, body

def extract_wikilinks(body: str) -> list[tuple[str, str | None]]:
    """Return list of (stem, folder_hint) tuples. folder_hint is the explicit
    folder from [[folder/note]] if given, else None.
    """
    out: list[tuple[str, str | None]] = []
    for m in WIKILINK_RE.finditer(body):
        raw = m.group(1).strip()
        raw = raw.split("|", 1)[0]
        raw = raw.split("#", 1)[0]
        raw = raw.split("^", 1)[0]
        raw = raw.strip()
        if not raw:
            continue
        folder_hint: str | None = None
        if "/" in raw:
            parts = raw.split("/")
            folder = [normalize_key(p) for p in parts[:-1] if p.strip()]
            folder_hint = "/".join(folder) or None   # full folder path, not just parent
            raw = parts[-1]
        stem = normalize_key(raw)
        if stem:
            out.append((stem, folder_hint))
    return out

def extract_title(body: str) -> str | None:
    m = H1_RE.search(body)
    return m.group(1).strip() if m else None

def first_paragraph(body: str, max_chars: int = 320) -> str:
    for chunk in re.split(r"\n\s*\n", body.strip()):
        chunk = chunk.strip()
        if not chunk or chunk.startswith("#"):
            continue
        cleaned = re.sub(r"\s+", " ", chunk)
        return cleaned[:max_chars]
    return ""


# ---------------------------------------------------------------- index ----

def scan_vault(vault: Path):
    for path in vault.rglob("*.md"):
        rel = path.relative_to(vault)
        if any(part.startswith(".") for part in rel.parts[:-1]):
            continue
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        yield path, mtime

def parse_note(path: Path, vault: Path) -> dict | None:
    try:
        text = path.read_text(encoding="utf-8-sig")
        mtime = path.stat().st_mtime
    except (OSError, UnicodeDecodeError):
        return None   # vanished/unreadable mid-scan — drop it, don't crash the build
    # Normalize CRLF → LF so frontmatter regex matches cleanly.
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    fm, body = parse_frontmatter(text)
    title = extract_title(body) or path.stem
    rel = str(path.relative_to(vault)).replace("\\", "/")
    if not isinstance(fm.get("tags"), list):
        fm["tags"] = []
    raw_links = extract_wikilinks(body)
    return {
        "path": rel,
        "mtime": mtime,
        "title": title,
        "frontmatter": fm,
        "_raw_links": raw_links,
        "first_paragraph": first_paragraph(body),
        "body": body.strip()[:BODY_CAP],
    }

def _folder_components(rel_path: str) -> list[str]:
    """Normalized folder components of a vault-relative path (filename dropped)."""
    return [normalize_key(p) for p in rel_path.replace("\\", "/").split("/")[:-1]]

def _assign_keys(files: list[tuple[Path, float, Path]]) -> tuple[dict[Path, str], dict[str, list[str]]]:
    """Decide a canonical key per file. Unique stems key bare; colliding stems get
    qualified with the fewest trailing folder components that make every key unique.
    This lets projects nest arbitrarily deep without keys colliding — without it, two
    notes sharing a stem *and* immediate-parent name across branches (e.g.
    projects/x/impl/v1/spec.md and projects/x/archive/v1/spec.md) would both key to
    "v1/spec" and one would silently overwrite the other in the index.
    Returns (path -> key) and (bare_stem -> [canonical_keys]) for wikilink resolution.
    """
    by_stem: dict[str, list[tuple[Path, Path]]] = defaultdict(list)
    for path, _, rel in files:
        by_stem[normalize_key(path.stem)].append((path, rel))

    path_to_key: dict[Path, str] = {}
    stem_to_keys: dict[str, list[str]] = defaultdict(list)
    for stem, items in by_stem.items():
        if len(items) == 1:
            path, _rel = items[0]
            path_to_key[path] = stem
            stem_to_keys[stem].append(stem)
            continue
        # Collision: normalized folder components per file (filename dropped).
        folders = [[normalize_key(p) for p in str(rel).replace("\\", "/").split("/")[:-1]]
                   for _path, rel in items]
        # Smallest trailing-folder depth that disambiguates. Starting at depth 1 keeps
        # existing one-level keys (e.g. "foo/working-context") byte-identical.
        keys = [stem] * len(items)
        for d in range(1, max((len(f) for f in folders), default=0) + 1):
            keys = ["/".join(f[-d:] + [stem]) if f else stem for f in folders]
            if len(set(keys)) == len(keys):
                break
        # Pathological: folder paths normalize-identical — append an index to break ties.
        if len(set(keys)) != len(keys):
            seen: dict[str, int] = {}
            deduped = []
            for k in keys:
                seen[k] = seen.get(k, 0) + 1
                deduped.append(k if seen[k] == 1 else f"{k}-{seen[k]}")
            keys = deduped
        for (path, _rel), key in zip(items, keys):
            path_to_key[path] = key
            stem_to_keys[stem].append(key)
    return path_to_key, stem_to_keys

def _is_suffix(short: list[str], full: list[str]) -> bool:
    """True if `short` is a trailing segment of `full` (folder-path suffix)."""
    return len(short) <= len(full) and full[len(full) - len(short):] == short

def _common_prefix_len(a: list[str], b: list[str]) -> int:
    n = 0
    for x, y in zip(a, b):
        if x != y:
            break
        n += 1
    return n

def _resolve_link(stem: str, folder_hint: str | None, source_folders: list[str],
                  stem_to_keys: dict[str, list[str]],
                  key_to_folders: dict[str, list[str]]) -> str:
    """Map a raw wikilink (stem, folder_hint) to a canonical key.

    Disambiguation, in order of trust:
      1. Explicit hint — the linked folder path must be a trailing segment of a
         candidate's real folder path (full-suffix match). A unique match wins.
      2. Same subtree — the candidate sharing the longest folder-path prefix with
         the source note (the nearest note in the same project branch).
    If neither yields a unique answer the link is genuinely ambiguous, so we leave
    it unresolved (bare stem) rather than fabricate a wrong edge into the graph.
    """
    candidates = stem_to_keys.get(stem, [])
    if not candidates:
        return stem                          # broken link / note doesn't exist
    if len(candidates) == 1:
        return candidates[0]
    # 1. Explicit folder hint: full-suffix match against each candidate's real path.
    if folder_hint:
        hint = [h for h in folder_hint.split("/") if h]
        matches = [c for c in candidates if _is_suffix(hint, key_to_folders.get(c, []))]
        if len(matches) == 1:
            return matches[0]
        if matches:
            candidates = matches             # narrow, then break ties by source branch
    # 2. Nearest in the same subtree: longest common folder prefix with the source.
    if source_folders:
        best, best_len, tie = None, 0, False
        for c in candidates:
            n = _common_prefix_len(source_folders, key_to_folders.get(c, []))
            if n > best_len:
                best, best_len, tie = c, n, False
            elif n == best_len and best is not None:
                tie = True
        if best is not None and not tie:
            return best
    return stem                              # ambiguous — do not guess

def build_index(vault: Path, existing: dict | None = None, verbose: bool = False) -> dict:
    files: list[tuple[Path, float, Path]] = []
    for path, mtime in scan_vault(vault):
        files.append((path, mtime, path.relative_to(vault)))
    path_to_key, stem_to_keys = _assign_keys(files)
    key_to_folders: dict[str, list[str]] = {
        path_to_key[path]: _folder_components(str(rel)) for path, _mtime, rel in files
    }

    prev_notes = (existing or {}).get("notes", {}) if existing else {}
    new_notes: dict[str, dict] = {}
    changed = 0
    for path, mtime, rel in files:
        key = path_to_key[path]
        rel_s = str(rel).replace("\\", "/")
        prev = prev_notes.get(key)
        if prev and prev.get("path") == rel_s and abs(prev.get("mtime", 0) - mtime) < 0.5:
            new_notes[key] = prev
            continue
        parsed = parse_note(path, vault)
        if parsed:
            new_notes[key] = parsed
            changed += 1
            if verbose:
                print(f"  reparsed: {rel_s}", file=sys.stderr)

    # Resolve wikilinks against the full key vocabulary
    for key, n in new_notes.items():
        source_folders = _folder_components(n["path"])
        raw = n.get("_raw_links") or []
        resolved: list[str] = []
        for entry in raw:
            if isinstance(entry, (list, tuple)) and len(entry) == 2:
                stem, hint = entry
            else:
                # Older cached entries may be bare strings; treat as no hint.
                stem, hint = entry, None
            resolved.append(_resolve_link(stem, hint, source_folders, stem_to_keys, key_to_folders))
        # de-dup while preserving order
        seen: set[str] = set()
        n["forward_links"] = [x for x in resolved if not (x in seen or seen.add(x))]

    backlinks: dict[str, list[str]] = defaultdict(list)
    for key, n in new_notes.items():
        for target in n["forward_links"]:
            if target and target != key:
                backlinks[target].append(key)
    backlinks_clean = {k: sorted(set(v)) for k, v in backlinks.items()}

    tag_index: dict[str, list[str]] = defaultdict(list)
    project_index: dict[str, list[str]] = defaultdict(list)
    folder_project_index: dict[str, list[str]] = defaultdict(list)
    for key, n in new_notes.items():
        for tag in n["frontmatter"].get("tags", []) or []:
            if isinstance(tag, str):
                tag_index[tag.lower()].append(key)
        proj = n["frontmatter"].get("project")
        if proj:
            project_index[proj].append(key)
        # Folder-based fallback: notes under projects/<name>/ get grouped by folder name
        parts = n["path"].split("/")
        if len(parts) >= 3 and parts[0] == "projects":
            folder_project_index[parts[1]].append(key)

    return {
        "version": INDEX_VERSION,
        "vault_path": str(vault),
        "built_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "notes": new_notes,
        "backlinks": backlinks_clean,
        "tag_index": {k: sorted(set(v)) for k, v in tag_index.items()},
        "project_index": {k: sorted(set(v)) for k, v in project_index.items()},
        "folder_project_index": {k: sorted(set(v)) for k, v in folder_project_index.items()},
        "_changed": changed,
    }

def load_index(vault: Path, force_rebuild: bool = False, verbose: bool = False) -> dict:
    path = index_path(vault)
    existing: dict | None = None
    if not force_rebuild and path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if data.get("version") == INDEX_VERSION and data.get("vault_path") == str(vault):
                existing = data
        except Exception:
            existing = None
    idx = build_index(vault, existing=existing, verbose=verbose)
    prev_keys = set((existing or {}).get("notes", {}).keys())
    new_keys = set(idx["notes"].keys())
    deleted = prev_keys - new_keys
    if existing is None or idx["_changed"] > 0 or deleted or force_rebuild:
        # Strip transient fields before persisting.
        to_persist = {k: v for k, v in idx.items() if k != "_changed"}
        _atomic_write_text(path, json.dumps(to_persist, indent=2, default=str))
        if verbose:
            print(f"Index written ({idx['_changed']} reparsed, {len(deleted)} removed): {path}", file=sys.stderr)
    return idx


# ---------------------------------------------------------------- query ----

def resolve_key(idx: dict, name: str) -> str | None:
    # Accept "folder/note" qualified keys or bare stems.
    if "/" in name:
        k = "/".join(normalize_key(p) for p in name.split("/"))
    else:
        k = normalize_key(name)
    if k in idx["notes"]:
        return k
    # Trailing-component (path-suffix) match: bare "spec" resolves any single note
    # ending in that stem; "v1/spec" resolves "impl/v1/spec" when unambiguous.
    q = k.split("/")
    matches = [nk for nk in idx["notes"] if nk.split("/")[-len(q):] == q]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        print(f"Ambiguous: '{name}' matches {matches}. Qualify with more folder levels.", file=sys.stderr)
        return None
    # Try title match
    for nk, n in idx["notes"].items():
        if normalize_key(n.get("title") or "") == k:
            return nk
    return None

def tokenize(s: str) -> list[str]:
    return [t for t in re.split(r"[^a-z0-9]+", (s or "").lower()) if t and t not in STOPWORDS]


# --------------------------------------------------------------- output ----

def fmt_note_line(key: str, n: dict, in_c: int, out_c: int) -> str:
    fm = n.get("frontmatter") or {}
    bits: list[str] = [fm.get("type", "?"), fm.get("status", "?")]
    if fm.get("project"):
        bits.append(f"@{fm['project']}")
    tags = ",".join((fm.get("tags") or [])[:3])
    if tags:
        bits.append(f"#{tags}")
    return f"  {key}  ({n['path']})  [{in_c}in/{out_c}out]\n    " + " • ".join(bits)

def emit_keys(args, idx, keys, header):
    if getattr(args, "json", False):
        out = []
        for k in keys:
            n = idx["notes"][k]
            out.append({
                "key": k,
                "path": n["path"],
                "title": n.get("title"),
                "frontmatter": n["frontmatter"],
                "in_count": len(idx["backlinks"].get(k, [])),
                "out_count": len(n["forward_links"]),
            })
        print(json.dumps(out, indent=2))
        return
    print(header + "\n")
    for k in keys:
        n = idx["notes"][k]
        in_c = len(idx["backlinks"].get(k, []))
        out_c = len(n["forward_links"])
        print(fmt_note_line(k, n, in_c, out_c))


# ----------------------------------------------------------- subcommands ----

def cmd_stats(args, idx):
    notes = idx["notes"]
    by_folder: dict[str, int] = defaultdict(int)
    by_type: dict[str, int] = defaultdict(int)
    by_status: dict[str, int] = defaultdict(int)
    for n in notes.values():
        parts = n["path"].split("/")
        by_folder["(root)" if len(parts) == 1 else parts[0]] += 1
        by_type[n["frontmatter"].get("type", "?")] += 1
        by_status[n["frontmatter"].get("status", "?")] += 1
    top_tags = sorted(
        ((t, len(ks)) for t, ks in idx["tag_index"].items()), key=lambda x: -x[1]
    )[:10]
    orphans = [k for k in notes if k not in idx["backlinks"]]
    out = {
        "total": len(notes),
        "by_folder": dict(by_folder),
        "by_type": dict(by_type),
        "by_status": dict(by_status),
        "top_tags": dict(top_tags),
        "orphan_count": len(orphans),
        "index_path": str(index_path(Path(idx["vault_path"]))),
    }
    if args.json:
        print(json.dumps(out, indent=2))
        return
    print(f"Vault: {idx['vault_path']}")
    print(f"Total notes: {out['total']}")
    print(f"By folder:  {dict(by_folder)}")
    print(f"By type:    {dict(by_type)}")
    print(f"By status:  {dict(by_status)}")
    print(f"Top tags:   {top_tags[:5]}")
    print(f"Orphans:    {len(orphans)}")
    print(f"Index:      {out['index_path']}")

def _project_group_key(path: str, name: str, depth: int) -> str:
    """Group key for a note within a project, capped at `depth` folder levels.

    Notes under projects/<name>/ are keyed by their leading sub-folders relative
    to the project root (e.g. "logs", "logs/2026" at depth 2). Root-level notes
    get "(root)"; notes matched only via project: frontmatter but living
    elsewhere in the vault get "(other)".
    """
    prefix = f"projects/{name}/"
    if not path.startswith(prefix):
        return "(other)"
    rel = path[len(prefix):]
    folders = rel.split("/")[:-1]  # drop the filename
    key_parts = folders[:max(depth, 0)]
    return "/".join(key_parts) if key_parts else "(root)"


def project_compact(idx: dict, name: str, depth: int = 1, expand_archive: bool = False,
                    folder: str | None = None) -> dict:
    """Lean, sub-folder-grouped view of a project for orientation.

    Drops the verbose per-note link lists (keeps in/out counts) and trims
    frontmatter to type/status/tags. Notes are grouped by sub-folder up to
    `depth` levels deep. The archive/ sub-folder is collapsed to a one-line
    count ({"folder": "archive", "count": N, "collapsed": true}) unless
    `expand_archive` is set, since archived notes are rarely needed for
    orientation. This is what the MCP vault_project tool returns; the CLI
    `project --json` contract (cmd_project) is unchanged.
    """
    fm_keys = set(idx["project_index"].get(name, []))
    folder_keys = set(idx.get("folder_project_index", {}).get(name, []))
    keys = sorted(fm_keys | folder_keys)
    if folder:
        # One sub-folder only (the way to open a folder that `fit_project` showed as a
        # count), grouped one level below it.
        under = f"projects/{name}/{folder}/"
        keys = [k for k in keys if idx["notes"][k]["path"].startswith(under)]
        depth = max(depth, folder.count("/") + 2)
        expand_archive = expand_archive or folder == "archive" or folder.startswith("archive/")

    groups: dict[str, list[dict]] = defaultdict(list)
    for k in keys:
        n = idx["notes"][k]
        fm = n.get("frontmatter") or {}
        gk = _project_group_key(n["path"], name, depth)
        groups[gk].append({
            "key": k,
            "path": n["path"],
            "title": n.get("title"),
            "type": fm.get("type"),
            "status": fm.get("status"),
            "tags": fm.get("tags") or [],
            "in": len(idx["backlinks"].get(k, [])),
            "out": len(n["forward_links"]),
            "frontmatter_project_match": k in fm_keys,  # False => found by folder only
        })

    # Order: (root) first, named sub-folders alphabetically, (other) last.
    def group_order(g: str):
        return (0 if g == "(root)" else 2 if g == "(other)" else 1, g)

    out_groups = []
    for gk in sorted(groups, key=group_order):
        notes = sorted(groups[gk], key=lambda d: (d["status"] or "", d["key"]))
        is_archive = gk == "archive" or gk.startswith("archive/")
        if is_archive and not expand_archive:
            out_groups.append({"folder": gk, "count": len(notes), "collapsed": True})
        else:
            out_groups.append({"folder": gk, "count": len(notes), "notes": notes})

    return {
        "project": name,
        "total": len(keys),
        "depth": depth,
        "folder_only_count": len(folder_keys - fm_keys),
        "groups": out_groups,
    }


def fit_project(result: dict, budget: int) -> dict:
    """Collapse a project listing until it serialises within `budget` characters.

    The largest listed folder becomes a count, one folder at a time. If the folder list
    is itself too long, it is cut and a last entry says how many folders and notes
    follow. Whatever was collapsed, `note` says how to open it — so a project of any
    size answers in one result and never silently drops a folder.
    """
    def chars(o) -> int:
        return len(json.dumps(o, separators=(",", ":"), default=str))
    groups = result["groups"]
    # Sizes are kept per folder and updated as folders collapse, so a project with
    # thousands of folders is fitted in one pass rather than re-serialised each step.
    sizes = [chars(g) + 1 for g in groups]
    total = chars({**result, "groups": []}) + 400 + sum(sizes)
    collapsed = False
    for i in sorted((i for i, g in enumerate(groups) if "notes" in g),
                    key=lambda i: -len(groups[i]["notes"])):
        if total <= budget:
            break
        del groups[i]["notes"]
        groups[i]["collapsed"] = True
        total += chars(groups[i]) + 1 - sizes[i]
        sizes[i] = chars(groups[i]) + 1
        collapsed = True
    if total > budget:                        # too many folders, even as counts
        kept, used = [], total - sum(sizes) + 100
        for g, n in zip(groups, sizes):
            if used + n > budget:
                break
            kept.append(g)
            used += n
        rest = groups[len(kept):]
        kept.append({"folder": "…", "more_folders": len(rest),
                     "notes": sum(g["count"] for g in rest)})
        result["groups"] = kept
        collapsed = True
    if collapsed:
        result["note"] = ("Folders shown as a count did not fit in one result. Open one with "
                          "vault_project(name=..., folder=\"<folder>\"), or search with "
                          "vault_find / vault_semantic_search(folder=...).")
    return result


def cmd_project(args, idx):
    fm_keys = set(idx["project_index"].get(args.name, []))
    folder_keys = set(idx.get("folder_project_index", {}).get(args.name, []))
    keys = sorted(fm_keys | folder_keys)
    if not keys:
        print(f"No notes for project: {args.name}", file=sys.stderr)
        return 1

    if args.json:
        out = []
        for k in keys:
            n = idx["notes"][k]
            out.append({
                "key": k, "path": n["path"], "title": n.get("title"),
                "frontmatter": n["frontmatter"],
                "in_links": idx["backlinks"].get(k, []),
                "out_links": n["forward_links"],
                "frontmatter_project_match": k in fm_keys,
                "folder_match": k in folder_keys,
            })
        print(json.dumps(out, indent=2))
        return

    only_folder = folder_keys - fm_keys
    print(f"# project: {args.name} ({len(keys)} notes)")
    if only_folder:
        print(f"  ({len(only_folder)} found by folder only — missing `project:` frontmatter)")
    print()
    grouped: dict[str, list[str]] = defaultdict(list)
    for k in keys:
        grouped[idx["notes"][k]["frontmatter"].get("status", "?")].append(k)
    for status in sorted(grouped):
        print(f"## status: {status}")
        for k in sorted(grouped[status]):
            n = idx["notes"][k]
            marker = "" if k in fm_keys else "  [no fm]"
            print(fmt_note_line(k, n, len(idx["backlinks"].get(k, [])), len(n["forward_links"])) + marker)
        print()

def cmd_tag(args, idx):
    keys = sorted(idx["tag_index"].get(args.tag.lower(), []))
    emit_keys(args, idx, keys, f"# tag: {args.tag} ({len(keys)} notes)")

def cmd_query(args, idx):
    keys = []
    for key, n in idx["notes"].items():
        fm = n["frontmatter"]
        if args.tag and args.tag.lower() not in {t.lower() for t in (fm.get("tags") or [])}:
            continue
        if args.status and fm.get("status") != args.status:
            continue
        if args.type and fm.get("type") != args.type:
            continue
        if args.project and fm.get("project") != args.project:
            continue
        keys.append(key)
    keys.sort()
    if args.limit:
        keys = keys[: args.limit]
    parts = [
        f"tag={args.tag}" if args.tag else None,
        f"status={args.status}" if args.status else None,
        f"type={args.type}" if args.type else None,
        f"project={args.project}" if args.project else None,
    ]
    desc = " ".join(p for p in parts if p) or "(all)"
    emit_keys(args, idx, keys, f"# query {desc} → {len(keys)} notes")

def cmd_recent(args, idx):
    cutoff = time.time() - args.days * 86400
    keys = [k for k, n in idx["notes"].items() if n.get("mtime", 0) >= cutoff]
    keys.sort(key=lambda k: -idx["notes"][k]["mtime"])
    if args.limit:
        keys = keys[: args.limit]
    emit_keys(args, idx, keys, f"# recent (last {args.days}d) → {len(keys)} notes")

def cmd_orphans(args, idx):
    keys = sorted(k for k in idx["notes"] if k not in idx["backlinks"])
    emit_keys(args, idx, keys, f"# orphans ({len(keys)} notes with no incoming links)")

def cmd_show(args, idx):
    key = resolve_key(idx, args.note)
    if not key:
        print(f"Not found: {args.note}", file=sys.stderr)
        return 1
    n = idx["notes"][key]
    in_links = idx["backlinks"].get(key, [])
    if args.json:
        print(json.dumps({
            "key": key, "path": n["path"], "title": n.get("title"),
            "frontmatter": n["frontmatter"],
            "in_links": in_links,
            "out_links": n["forward_links"],
            "first_paragraph": n.get("first_paragraph", ""),
        }, indent=2))
        return
    print(f"# {n.get('title') or key}")
    print(f"path:        {n['path']}")
    print(f"frontmatter: {n['frontmatter']}")
    print(f"in_links  ({len(in_links)}): {in_links}")
    print(f"out_links ({len(n['forward_links'])}): {n['forward_links']}")
    if n.get("first_paragraph"):
        print(f"\n{n['first_paragraph']}")

def cmd_links(args, idx):
    key = resolve_key(idx, args.note)
    if not key:
        print(f"Not found: {args.note}", file=sys.stderr)
        return 1
    out_links = idx["notes"][key]["forward_links"]
    in_links = idx["backlinks"].get(key, [])
    # --to suppresses out-links; --from suppresses in-links. Default: show both.
    show_in = not args.from_only
    show_out = not args.to_only
    result: dict[str, list[str]] = {}
    if show_in:
        result["in"] = in_links
    if show_out:
        result["out"] = out_links
    if args.json:
        print(json.dumps(result, indent=2))
        return
    if "in" in result:
        print(f"# {key} ← in ({len(result['in'])})")
        for k in result["in"]:
            print(f"  {k}")
        print()
    if "out" in result:
        print(f"# {key} → out ({len(result['out'])})")
        for k in result["out"]:
            print(f"  {k}")

def cmd_neighbors(args, idx):
    key = resolve_key(idx, args.note)
    if not key:
        print(f"Not found: {args.note}", file=sys.stderr)
        return 1
    visited = {key: 0}
    queue: deque = deque([(key, 0)])
    while queue:
        cur, d = queue.popleft()
        if d >= args.depth:
            continue
        nbs = set(idx["notes"].get(cur, {}).get("forward_links", [])) | set(idx["backlinks"].get(cur, []))
        for nb in nbs:
            if nb in idx["notes"] and nb not in visited:
                visited[nb] = d + 1
                queue.append((nb, d + 1))
    by_depth: dict[int, list[str]] = defaultdict(list)
    for k, d in visited.items():
        if k != key:
            by_depth[d].append(k)
    if args.json:
        print(json.dumps({"center": key, "by_depth": {str(d): sorted(ks) for d, ks in by_depth.items()}}, indent=2))
        return
    print(f"# neighbors of {key} (depth {args.depth})")
    for d in sorted(by_depth):
        ks = sorted(by_depth[d])
        print(f"\n## depth {d} ({len(ks)})")
        for k in ks:
            print(f"  {k}")

def cmd_path(args, idx):
    a = resolve_key(idx, args.a)
    b = resolve_key(idx, args.b)
    if not a:
        print(f"Not found: {args.a}", file=sys.stderr); return 1
    if not b:
        print(f"Not found: {args.b}", file=sys.stderr); return 1
    parent: dict[str, str | None] = {a: None}
    queue: deque = deque([a])
    while queue:
        cur = queue.popleft()
        if cur == b:
            break
        nbs = set(idx["notes"].get(cur, {}).get("forward_links", [])) | set(idx["backlinks"].get(cur, []))
        for nb in nbs:
            if nb in idx["notes"] and nb not in parent:
                parent[nb] = cur
                queue.append(nb)
    if b not in parent:
        print(f"No path between {a} and {b}", file=sys.stderr)
        return 1
    chain: list[str] = []
    cur: str | None = b
    while cur is not None:
        chain.append(cur)
        cur = parent[cur]
    chain.reverse()
    if args.json:
        print(json.dumps({"from": a, "to": b, "path": chain}, indent=2))
        return
    print(" → ".join(chain))

def cmd_find(args, idx):
    query = " ".join(args.query) if isinstance(args.query, list) else args.query
    tokens = tokenize(query)
    if not tokens:
        print("Empty query", file=sys.stderr)
        return 1
    docs: dict[str, dict[str, list[str]]] = {}
    for key, n in idx["notes"].items():
        fm = n.get("frontmatter") or {}
        docs[key] = {
            "filename": tokenize(key),
            "title": tokenize(n.get("title") or ""),
            "tags": [t.lower() for t in (fm.get("tags") or [])],
            "meta": tokenize(" ".join([fm.get("type") or "", fm.get("status") or "", fm.get("project") or ""])),
            "body": tokenize(n.get("body") or n.get("first_paragraph") or ""),
        }
    N = max(1, len(docs))
    df: dict[str, int] = defaultdict(int)
    for d in docs.values():
        seen: set[str] = set()
        for field_tokens in d.values():
            seen.update(field_tokens)
        for t in seen:
            df[t] += 1
    def idf(t: str) -> float:
        return math.log(1 + (N - df.get(t, 0) + 0.5) / (df.get(t, 0) + 0.5))

    WEIGHTS = {"filename": 4.0, "title": 3.0, "tags": 3.0, "meta": 2.0, "body": 1.0}
    avg_len = {f: max(1.0, sum(len(d[f]) for d in docs.values()) / N) for f in WEIGHTS}
    k1, b_param = 1.2, 0.5

    scored: list[tuple[float, str]] = []
    for key, doc in docs.items():
        score = 0.0
        for t in tokens:
            it = idf(t)
            for field, w in WEIGHTS.items():
                tf = doc[field].count(t)
                if tf == 0:
                    continue
                dl = len(doc[field])
                norm = tf * (k1 + 1) / (tf + k1 * (1 - b_param + b_param * dl / avg_len[field]))
                score += w * it * norm
        if score > 0:
            scored.append((score, key))

    if not scored and args.fuzzy:
        import difflib
        candidates = difflib.get_close_matches(query.lower(), list(docs.keys()), n=args.limit, cutoff=0.5)
        scored = [(1.0, c) for c in candidates]

    scored.sort(key=lambda x: -x[0])
    scored = scored[: args.limit]

    if args.json:
        out = []
        for s, key in scored:
            n = idx["notes"][key]
            out.append({
                "score": round(s, 3), "key": key, "path": n["path"], "title": n.get("title"),
                "frontmatter": n["frontmatter"],
                "in_count": len(idx["backlinks"].get(key, [])),
                "out_count": len(n["forward_links"]),
                "snippet": (n.get("first_paragraph") or "")[:240],
            })
        print(json.dumps(out, indent=2))
        return

    print(f"# find: {query} → {len(scored)} results\n")
    for i, (s, key) in enumerate(scored, 1):
        n = idx["notes"][key]
        in_c = len(idx["backlinks"].get(key, []))
        out_c = len(n["forward_links"])
        fm = n["frontmatter"]
        tag_str = ",".join((fm.get("tags") or [])[:4])
        print(f"{i}. {key}  (score {s:.2f})  [{in_c}in/{out_c}out]")
        print(f"   {n['path']}  • {fm.get('type','?')}/{fm.get('status','?')}  • #{tag_str}")
        snip = (n.get("first_paragraph") or "")[:160].strip()
        if snip:
            print(f"   {snip}")
        print()

def cmd_index(args, idx):
    p = index_path(Path(idx["vault_path"]))
    if args.json:
        print(json.dumps({
            "rebuilt": bool(args.rebuild),
            "notes": len(idx["notes"]),
            "backlink_edges": sum(len(v) for v in idx["backlinks"].values()),
            "path": str(p), "built_at": idx["built_at"],
        }, indent=2))
        return
    print(f"Index path:     {p}")
    print(f"Notes:          {len(idx['notes'])}")
    print(f"Backlink edges: {sum(len(v) for v in idx['backlinks'].values())}")
    print(f"Built at:       {idx['built_at']}")

def cmd_embed(args, idx):
    # Optional feature: lazy-import so the core CLI keeps working without the
    # semantic-search dependencies installed.
    bin_dir = str(Path(__file__).parent.absolute())
    if bin_dir not in sys.path:
        sys.path.append(bin_dir)
    try:
        import vault_embed
    except ImportError as e:
        print(f"Semantic search unavailable: {e}", file=sys.stderr)
        print("Install: python -m pip install -r requirements.txt  (in the agent-configs repo)",
              file=sys.stderr)
        return 1
    model = args.model or vault_embed.DEFAULT_MODEL
    try:
        stats = vault_embed.build_vectors(Path(idx["vault_path"]), idx,
                                          model_name=model, rebuild=args.rebuild)
    except ImportError as e:
        # numpy present but sentence-transformers absent — only reached when
        # notes actually need encoding.
        print(f"Semantic search unavailable: {e}", file=sys.stderr)
        print("Install: python -m pip install -r requirements.txt  (in the agent-configs repo)",
              file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(stats, indent=2))
        return 0
    print(f"# embed: {stats['embedded']} re-embedded, {stats['removed']} removed, "
          f"{stats['unchanged']} unchanged")
    print(f"  notes: {stats['notes']}  chunks: {stats['chunks']}  model: {stats['model']}")
    return 0


# ----------------------------------------------------------------- main ----

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="vault", description="Graph-aware Obsidian vault CLI")
    p.add_argument("--vault", help="Override vault path (default $VAULT_PATH or ~/obsidian_notes)")
    p.add_argument("--verbose", "-v", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("stats"); s.add_argument("--json", action="store_true")
    s = sub.add_parser("project"); s.add_argument("name"); s.add_argument("--json", action="store_true")
    s = sub.add_parser("tag"); s.add_argument("tag"); s.add_argument("--json", action="store_true")

    s = sub.add_parser("query")
    s.add_argument("--tag"); s.add_argument("--status"); s.add_argument("--type"); s.add_argument("--project")
    s.add_argument("--limit", type=int, default=50); s.add_argument("--json", action="store_true")

    s = sub.add_parser("recent")
    s.add_argument("--days", type=int, default=7)
    s.add_argument("--limit", type=int, default=20); s.add_argument("--json", action="store_true")

    s = sub.add_parser("orphans"); s.add_argument("--json", action="store_true")
    s = sub.add_parser("show"); s.add_argument("note"); s.add_argument("--json", action="store_true")

    s = sub.add_parser("links")
    s.add_argument("note")
    s.add_argument("--to", dest="to_only", action="store_true", help="Only show in-links (who links to note)")
    s.add_argument("--from", dest="from_only", action="store_true", help="Only show out-links (who note links to)")
    s.add_argument("--json", action="store_true")

    s = sub.add_parser("neighbors")
    s.add_argument("note"); s.add_argument("--depth", type=int, default=1); s.add_argument("--json", action="store_true")

    s = sub.add_parser("path")
    s.add_argument("a"); s.add_argument("b"); s.add_argument("--json", action="store_true")

    s = sub.add_parser("find")
    s.add_argument("query", nargs="+")
    s.add_argument("--limit", type=int, default=10)
    s.add_argument("--fuzzy", action="store_true"); s.add_argument("--json", action="store_true")

    s = sub.add_parser("index")
    s.add_argument("--rebuild", action="store_true"); s.add_argument("--json", action="store_true")

    s = sub.add_parser("embed")
    s.add_argument("--model", default=None, help="Embedding model (default: bge-small-en-v1.5)")
    s.add_argument("--rebuild", action="store_true", help="Re-embed every note from scratch")
    s.add_argument("--json", action="store_true")
    return p


HANDLERS = {
    "stats": cmd_stats, "project": cmd_project, "tag": cmd_tag, "query": cmd_query,
    "recent": cmd_recent, "orphans": cmd_orphans, "show": cmd_show, "links": cmd_links,
    "neighbors": cmd_neighbors, "path": cmd_path, "find": cmd_find, "index": cmd_index,
    "embed": cmd_embed,
}


def main(argv: list[str] | None = None) -> int:
    # Force UTF-8 stdout on Windows cp1252 consoles.
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):
        pass
    args = build_parser().parse_args(argv)
    vault = vault_root(args.vault)
    if not vault.exists():
        print(f"Vault not found: {vault}", file=sys.stderr)
        return 1
    idx = load_index(vault, force_rebuild=getattr(args, "rebuild", False), verbose=args.verbose)
    return HANDLERS[args.cmd](args, idx) or 0


if __name__ == "__main__":
    sys.exit(main())
