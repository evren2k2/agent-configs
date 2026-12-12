#!/usr/bin/env python3
"""vault-mcp — STDIO-based MCP server for the Obsidian vault.
Wraps the existing logic in bin/vault to expose native tools.
"""

import json
import sys
import os
import traceback
from pathlib import Path

# Add current bin directory to path so we can import vault
BIN_DIR = Path(__file__).parent.absolute()
if str(BIN_DIR) not in sys.path:
    sys.path.append(str(BIN_DIR))

from venv_bootstrap import ensure_venv
ensure_venv()  # relaunch under ~/.venv if one exists (semantic-search deps live there)

import vault

# Every tool result stays under this many characters. Claude Code replaces a larger text
# result with a preview and a file path (seen at 58.7 KB; the documented threshold is
# 50,000 characters), and the agent then spends two or three more calls reading that file
# back. A vault of any size must still answer in one inline result, so each tool collapses
# what it can and says what it left out; `_fit` is the last line of defence for all.
TOOL_BUDGET = 40_000
MORE = "… "          # prefix of every "left out" marker


def _dump(obj) -> str:
    return json.dumps(obj, separators=(",", ":"), default=str, ensure_ascii=False)


def _is_marker(x) -> bool:
    return isinstance(x, str) and x.startswith(MORE)


def shrink_json(obj, budget: int = TOOL_BUDGET):
    """Shorten `obj` in place until it serialises within `budget` characters, keeping it
    valid JSON. The largest list loses items from its end and gains a "… N more" entry —
    a list with no long list inside it first, so entries go before whole groups. With no
    list left to shorten, the longest string is cut and ends in "…"."""
    for _ in range(500):
        over = len(_dump(obj)) - budget
        if over <= 0:
            break
        lists, strings = [], []

        def walk(o, holder=None, key=None) -> bool:
            if isinstance(o, list):
                inner = False
                for i, x in enumerate(o):
                    inner = walk(x, o, i) or inner
                if sum(1 for x in o if not _is_marker(x)) > 1:
                    lists.append((not inner, len(_dump(o)), o))
                    return True
                return inner
            if isinstance(o, dict):
                inner = False
                for k, v in o.items():
                    inner = walk(v, o, k) or inner
                return inner
            if isinstance(o, str) and not _is_marker(o) and len(o) > 200 and holder is not None:
                strings.append((len(o), holder, key))
            return False

        walk(obj)
        if lists:
            lst = max(lists, key=lambda e: (e[0], e[1]))[2]
            prior = int(lst.pop()[len(MORE):].split()[0]) if _is_marker(lst[-1]) else 0
            dropped = freed = 0
            while len(lst) > 1 and freed < over:
                freed += len(_dump(lst.pop())) + 1
                dropped += 1
            lst.append(f"{MORE}{prior + dropped} more")
        elif strings:
            n, holder, key = max(strings, key=lambda e: e[0])
            holder[key] = holder[key][:max(200, n - over - 20)].rstrip() + "…"
            if len(holder[key]) >= n:
                break
        else:
            break
    return obj


def _fit(text: str, budget: int = TOOL_BUDGET) -> str:
    """Last resort for any result: cut at a line end and say how much is not shown."""
    if len(text) <= budget:
        return text
    cut = text.rfind("\n", 0, budget - 300)
    if cut < budget // 2:
        cut = budget - 300
    return (text[:cut] + f"\n{MORE}[result cut: {len(text) - cut:,} of {len(text):,} characters not "
            "shown. Narrow the request: a smaller limit, a folder or note scope, fewer checkpoints.]")


def get_vault_root():
    return vault.vault_root()

class VaultMCPServer:
    def __init__(self):
        self.vault_path = get_vault_root()
        self.index = None
        # Semantic search: loaded once per process on first use.
        self.semantic = None        # (encode, (vectors, meta)) or None
        self.semantic_tried = False

    def ensure_index(self):
        """Load/refresh the lexical index. If a semantic store is already loaded,
        keep it in step with the index incrementally (only changed notes re-embed;
        the encoder is already in memory) so mid-session edits stay searchable.
        The expensive first build stays lazy — it only runs on a real query."""
        prev_keys = set(self.index["notes"]) if self.index else set()
        self.index = vault.load_index(self.vault_path)
        # _changed counts reparses; a pure deletion reparses nothing, so also compare
        # the key set — else a deleted note's passages linger in the semantic store.
        changed = bool(self.index.get("_changed")) or set(self.index["notes"]) != prev_keys
        if self.semantic is not None and changed:
            try:
                import vault_embed
                encode, _ = self.semantic
                _, meta = self.semantic[1]
                model = meta.get("model") or vault_embed.DEFAULT_MODEL
                vault_embed.build_vectors(self.vault_path, self.index,
                                          model_name=model, encode=encode)
                vectors, meta = vault_embed.load_store(self.vault_path, model)
                if vectors is not None:
                    self.semantic = (encode, (vectors, meta))
            except Exception as e:
                print(f"vault-mcp: semantic refresh skipped — {e}", file=sys.stderr, flush=True)
        return self.index

    def handle_request(self, request):
        method = request.get("method")
        params = request.get("params", {})
        request_id = request.get("id")

        try:
            if method == "initialize":
                return self.on_initialize(params)
            elif method == "tools/list":
                return self.on_list_tools()
            elif method == "tools/call":
                return self.on_call_tool(params)
            else:
                return {"error": {"code": -32601, "message": f"Method not found: {method}"}}
        except Exception as e:
            return {"error": {"code": -32603, "message": str(e), "data": traceback.format_exc()}}

    def on_initialize(self, params):
        # Echo client's requested version — makes server compatible with any MCP client version
        protocol_version = params.get("protocolVersion", "2024-11-05")
        return {
            "protocolVersion": protocol_version,
            "capabilities": {
                "tools": {}
            },
            "serverInfo": {
                "name": "vault-mcp",
                "version": "0.1.0"
            }
        }

    def on_list_tools(self):
        return {
            "tools": [
                {
                    "name": "vault_find",
                    "description": "Search for notes in the vault using lexical ranking (BM25).",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "query": {"type": "string", "description": "Search query terms"},
                            "limit": {"type": "integer", "default": 10},
                            "fuzzy": {"type": "boolean", "default": False}
                        },
                        "required": ["query"]
                    }
                },
                {
                    "name": "vault_project",
                    "description": ("List notes in a project as a lean, sub-folder-grouped "
                                    "overview (counts instead of full link lists; frontmatter "
                                    "trimmed to type/status/tags). The archive/ sub-folder is "
                                    "collapsed to a count by default — pass expand_archive=true "
                                    "to list it. A project too large for one result shows its "
                                    "largest folders as counts too; open one with `folder`. "
                                    "Built for orientation: enumerate, then "
                                    "vault_show / Read the few notes you need."),
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string", "description": "Project name (e.g. 'brawlstars-ranked-app')"},
                            "depth": {"type": "integer", "default": 1,
                                      "description": ("How many sub-folder levels under projects/<name>/ "
                                                      "to use for grouping. 1 (default) groups by the "
                                                      "immediate sub-folder (logs, decisions, archive, ...); "
                                                      "higher descends further; 0 collapses all in-folder notes "
                                                      "into one '(root)' group (notes matched only by project: "
                                                      "frontmatter that live outside the folder stay under '(other)').")},
                            "folder": {"type": "string",
                                       "description": ("Optional: list only this sub-folder of the project "
                                                       "(e.g. 'logs' or 'logs/exchange'), grouped one level "
                                                       "below it. Use it to open a folder shown as a count.")},
                            "expand_archive": {"type": "boolean", "default": False,
                                               "description": ("By default the archive/ sub-folder is shown as a "
                                                               "one-line count ({folder, count, collapsed:true}) "
                                                               "instead of listing every archived note. Set true "
                                                               "to list the archive/ notes in full.")}
                        },
                        "required": ["name"]
                    }
                },
                {
                    "name": "vault_show",
                    "description": "Show metadata, links, and the first paragraph of a specific note.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "note": {"type": "string", "description": "Note name or path"}
                        },
                        "required": ["note"]
                    }
                },
                {
                    "name": "vault_links",
                    "description": "Get incoming and outgoing links for a note.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "note": {"type": "string", "description": "Note name or path"}
                        },
                        "required": ["note"]
                    }
                },
                {
                    "name": "vault_semantic_search",
                    "description": ("Semantic (vector) search over note paragraphs — a "
                                    "concept-aware grep. Returns the specific passages that "
                                    "match a concept by meaning, across all projects, each "
                                    "with its file path and line range. Multiple passages "
                                    "from the same note may appear. Each hit carries a cosine "
                                    "`score`. With the current model the scale is narrow: "
                                    "text unrelated to the query scores about 0.55-0.65, "
                                    "related text 0.67-0.87, and passages under 0.65 are "
                                    "withheld (the result says how many; `min_score=0` shows "
                                    "them). A high score means related, not useful: read the "
                                    "passage. An empty result means the vault probably holds "
                                    "nothing on the query. Complements "
                                    "vault_find (BM25 lexical); prefer vault_find for exact "
                                    "symbol/name/project-ID lookups. Pass `note` to search "
                                    "inside one note (a Tier-2 read of a large note) or "
                                    "`folder` to search one folder recursively; the scope is "
                                    "applied before ranking, so `limit` hits still come back. "
                                    "Five passages by default; pass `limit` for more. Up to two more may come from the log of what the owner typed (`source: owner-message-log`): the owner's own words, with the time to cite them by; aim `folder` at a `said` folder to search only that log."),
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "query": {"type": "string", "description": "Natural-language query / concept"},
                            "limit": {"type": "integer", "default": 5},
                            "note": {"type": "string",
                                     "description": "Optional: only this note (stem, qualified key or path)"},
                            "folder": {"type": "string",
                                       "description": "Optional: only notes under this vault-relative folder, recursively (e.g. projects/rtlgen/evaluation)"},
                            "min_score": {"type": "number",
                                          "description": "Optional: withhold passages scoring below this. Default: the model's floor (0.65), none when `note` is given. 0 shows everything."}
                        },
                        "required": ["query"]
                    }
                },
                {
                    "name": "vault_checkpoint",
                    "description": ("Recover a project's context after a compaction or "
                                    "across sessions. For a project WITHOUT a node tree: its "
                                    "most recent working-context checkpoint(s) VERBATIM — "
                                    "the agent's own dump of goal, plan, progress, "
                                    "decisions, active files and blockers from a previous "
                                    "session; it returns just the checkpoint entries, "
                                    "not the whole working-context.md, so there is no "
                                    "reason to Read that file or to delegate the read "
                                    "to a subagent. Omit `project` for the unscoped "
                                    "agent/working-context.md. Pass headers=true for a "
                                    "one-line-per-checkpoint index. A project with a node "
                                    "tree is rebuilt by topic: the result is the tree "
                                    "nodes the checkpoint was written in (root first), the "
                                    "owner's words they cite, what was in flight and what "
                                    "the owner typed since; pass `node` to rebuild another "
                                    "topic, `items` to print named pieces of the record."),
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "project": {"type": "string",
                                        "description": ("Vault project name, e.g. 'rtlgen'. "
                                                        "Omit for agent/working-context.md.")},
                            "n": {"type": "integer", "default": 1,
                                  "description": "How many checkpoints, newest last. 0 = all."},
                            "node": {"type": "string",
                                     "description": "Tree projects: the id of the node (topic) to rebuild instead of the checkpoint's own; several ids separated by commas are rebuilt together, their shared path printed once."},
                            "items": {"type": "string",
                                      "description": "Only these pieces of the owner's record: item numbers and/or message-log times, e.g. '23, 32-34, 2026-12-09 15:44'."},
                            "headers": {"type": "boolean", "default": False,
                                        "description": "Return only checkpoint headers, one per line."}
                        }
                    }
                }
            ]
        }

    def on_call_tool(self, params):
        name = params.get("name")
        arguments = params.get("arguments", {})

        # Checkpoint reads open one known file — no index needed, so answer before
        # paying for a load/refresh (which on a cold server also builds the index).
        if name == "vault_checkpoint":
            return self._bounded(self.tool_checkpoint(arguments))

        # Ensure index is ready before any tool execution
        idx = self.ensure_index()

        if name == "vault_find":
            res = self.tool_find(idx, arguments)
        elif name == "vault_project":
            res = self.tool_project(idx, arguments)
        elif name == "vault_show":
            res = self.tool_show(idx, arguments)
        elif name == "vault_links":
            res = self.tool_links(idx, arguments)
        elif name == "vault_semantic_search":
            res = self.tool_semantic_search(idx, arguments)
        else:
            return {"error": {"code": -32601, "message": f"Tool not found: {name}"}}
        return self._bounded(res)

    def _bounded(self, res: dict) -> dict:
        """Keep every tool result under TOOL_BUDGET. JSON is shortened as JSON (lists
        end in "… N more"); anything else, or anything still too long, is cut at a line
        end with a note. A result that already fits is returned untouched."""
        for block in res.get("content", []):
            text = block.get("text")
            if not isinstance(text, str) or len(text) <= TOOL_BUDGET:
                continue
            try:
                text = _dump(shrink_json(json.loads(text)))
            except ValueError:
                pass
            block["text"] = _fit(text)
        return res

    def _call_capturing(self, fn, mock, idx, fallback):
        """Run a vault.cmd_* handler capturing stdout AND stderr. The handlers
        print 'Not found: X' to stderr and return non-zero on failure; surface
        that message instead of returning an empty {"text": ""} to the model."""
        import io
        from contextlib import redirect_stdout, redirect_stderr
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = fn(mock, idx)
        text = out.getvalue()
        if rc:
            text = err.getvalue().strip() or fallback
        return {"content": [{"type": "text", "text": text}]}

    def tool_find(self, idx, args):
        query = args.get("query")
        limit = args.get("limit", 10)
        fuzzy = args.get("fuzzy", False)

        class MockArgs:
            def __init__(self, q, l, f):
                self.query = q
                self.limit = l
                self.fuzzy = f
                self.json = True

        return self._call_capturing(vault.cmd_find, MockArgs(query, limit, fuzzy), idx,
                                    f"No matches for: {query}")

    def tool_project(self, idx, args):
        name = args.get("name")
        depth = args.get("depth", 1)
        expand_archive = args.get("expand_archive", False)
        folder = (args.get("folder") or "").strip().strip("/") or None
        result = vault.project_compact(idx, name, depth, expand_archive, folder)
        # rtlgen's 781 notes were 193k characters and overflowed on every call: collapse
        # the largest folders to counts until the listing fits one result.
        result = vault.fit_project(result, TOOL_BUDGET - 500)
        # Minified: this payload is consumed by the model, so drop indent whitespace
        # to keep large projects parseable. (The CLI `project` text view is for humans.)
        return {
            "content": [{"type": "text", "text": json.dumps(result, separators=(",", ":"), default=str)}]
        }

    def tool_show(self, idx, args):
        note = args.get("note")
        class MockArgs:
            def __init__(self, n):
                self.note = n
                self.json = True
        return self._call_capturing(vault.cmd_show, MockArgs(note), idx,
                                    f"Not found: {note}")

    def tool_links(self, idx, args):
        note = args.get("note")
        class MockArgs:
            def __init__(self, n):
                self.note = n
                self.json = True
                self.from_only = False
                self.to_only = False
        return self._call_capturing(vault.cmd_links, MockArgs(note), idx,
                                    f"Not found: {note}")

    def tool_checkpoint(self, args):
        """Scoped verbatim read of working-context checkpoints. Parsing lives in
        bin/checkpoint.py — the single ---CHECKPOINT--- implementation."""
        import checkpoint as cp

        project = args.get("project") or None
        n = args.get("n", 1)
        ctx = cp.context_path(self.vault_path, project)
        label = project or "agent"

        if not ctx.exists():
            return {"content": [{"type": "text",
                                 "text": f"No working context for '{label}' ({ctx})."}]}

        _, entries = cp.split_document(ctx.read_text(encoding="utf-8"))
        if not entries:
            return {"content": [{"type": "text",
                                 "text": f"'{label}' has a working context but no checkpoints yet."}]}

        if args.get("headers"):
            body = "\n".join(cp.entry_header(e) for e in entries)
            return {"content": [{"type": "text",
                                 "text": f"{len(entries)} checkpoint(s) in {ctx}:\n{body}"}]}

        # One renderer for the CLI and the tool: the ledger-gap defence lives there.
        return {"content": [{"type": "text",
                             "text": cp.render_read(ctx, entries, n if n else 0,
                                                    node=args.get("node") or None,
                                                    items=args.get("items") or None)}]}

    def _ensure_semantic(self, idx):
        """Load the embedding model + vector store once per process. Returns
        (encode, store) or None if semantic search is unavailable here."""
        if not self.semantic_tried:
            self.semantic_tried = True
            try:
                import vault_embed
                # Use the store's OWN model, not DEFAULT_MODEL — else a custom-model
                # store fails the model check and gets silently rebuilt with the default.
                model = vault_embed.stored_model(self.vault_path) or vault_embed.DEFAULT_MODEL
                encode = vault_embed.make_encoder(model)
                vec_path, _ = vault_embed.store_paths(self.vault_path)
                if not vec_path.exists():
                    print("vault-mcp: Building vector store...", file=sys.stderr, flush=True)
                # Sync the store to the current index (incremental: near-instant when
                # already fresh, a full build when absent) so the first query isn't
                # served from a between-session-stale or missing store.
                vault_embed.build_vectors(self.vault_path, idx, model_name=model, encode=encode)
                vectors, meta = vault_embed.load_store(self.vault_path, model)
                if vectors is not None:
                    self.semantic = (encode, (vectors, meta))
            except Exception as e:
                print(f"vault-mcp: semantic search disabled — {e}",
                      file=sys.stderr, flush=True)
        return self.semantic

    def tool_semantic_search(self, idx, args):
        query = args.get("query")
        # Five passages by default, not ten: measured over the transcripts of 2026-11-06 →
        # 12-09 the median result was 10,209 characters, eight times a vault grep's, and it
        # stays in context for the rest of the session. A passage is up to 350 words, so
        # five is still a few thousand characters; ask for more with `limit` when needed.
        limit = args.get("limit", 5)
        if not query:
            return {"content": [{"type": "text", "text": "Error: 'query' is required."}]}
        sem = self._ensure_semantic(idx)
        if sem is None:
            return {"content": [{"type": "text", "text": (
                "Semantic search unavailable: the dependencies (see requirements.txt) "
                "are not installed, or the vector store has not been built "
                "(run `vault embed`). Fall back to vault_find for this query.")}]}
        path = None
        if args.get("note"):
            # Keys are bare stems unless ambiguous, so a path ("agent/session-log")
            # never resolves as a key; match it against note paths first.
            want = args["note"].strip().strip("/").removesuffix(".md") + ".md"
            by_path = [k for k, n in idx["notes"].items()
                       if n["path"] == want or n["path"].endswith("/" + want)]
            key = by_path[0] if len(by_path) == 1 else \
                vault.resolve_key(idx, args["note"].removesuffix(".md"))
            if key is None:
                return {"content": [{"type": "text", "text": (
                    f"Error: no single note matches {args['note']!r} — qualify it with "
                    f"more folder levels, or find it with vault_find.")}]}
            path = idx["notes"][key]["path"]
        folder = (args.get("folder") or "").strip().strip("/").removeprefix("./") or None
        import vault_embed
        encode, store = sem
        # The floor is the model's own (vault_embed.SCORE_FLOORS). A search inside one
        # note is exempt: there the best passage of that note is wanted whatever it scores.
        floor = args.get("min_score")
        if floor is None:
            floor = 0.0 if path else vault_embed.score_floor(store[1].get("model"))
        info: dict = {}
        hits = vault_embed.search(query, k=limit, encode=encode, store=store,
                                  path=path, folder=folder, min_score=float(floor), info=info)
        results = []
        for h in hits:
            n = idx["notes"].get(h["key"])
            fm = n["frontmatter"] if n else {}
            results.append({
                "score": round(h["score"], 4),
                "path": h["path"],
                "lines": f'{h["line_start"]}-{h["line_end"]}',
                "title": n.get("title") if n else None,
                "project": fm.get("project"),
                "text": h["text"],
            })
            if h.get("source"):
                # What the owner typed (bin/said.py), not a note: shown in addition to
                # the `limit` note passages, never instead of one.
                results[-1]["source"] = h["source"]
        if info.get("withheld"):
            results.append({"note": (
                f"{info['withheld']} more passage(s) scored below the floor of {floor:g} (best "
                f"{info['best_withheld']:.3f}) and are not shown: with this model that is the range of "
                f"text unrelated to the query" + ("" if results else ", so the vault probably holds nothing on it")
                + ". Pass min_score=0 to see them.")})
        return {"content": [{"type": "text", "text": json.dumps(results, indent=1, ensure_ascii=False)}]}

    def run(self):
        # Simple JSON-RPC loop over stdio
        for line in sys.stdin:
            if not line.strip():
                continue
            try:
                request = json.loads(line)
                if not isinstance(request, dict):
                    continue   # JSON-RPC batch arrays / bare scalars: skip, don't crash
                # Notifications have no "id" — must not send a response
                if "id" not in request:
                    self.handle_request(request)
                    continue
                response_data = self.handle_request(request)

                response = {
                    "jsonrpc": "2.0",
                    "id": request.get("id"),
                    "result": response_data
                }
                if "error" in response_data:
                    response["error"] = response_data.pop("error")
                    del response["result"]

                print(json.dumps(response), flush=True)
            except json.JSONDecodeError:
                continue

if __name__ == "__main__":
    try:
        server = VaultMCPServer()
        server.run()
    except Exception as e:
        print(f"vault-mcp fatal error: {e}", file=sys.stderr, flush=True)
        traceback.print_exc(file=sys.stderr)
        sys.exit(1)
