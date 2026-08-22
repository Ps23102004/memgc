# memgc

A garbage collector for agent memory.

## The problem

Every agent memory system is built to write and retrieve — Claude Code's
included, along with claude-mem, mem0, and every other one you've heard of.
None of them forget. Memories pile up for months, get pasted back into
context whether or not anyone still needs them, and nobody goes back to
check if the world they describe still exists. memgc is the missing GC pass:
it finds the memories that are never recalled, that contradict each other,
or that describe a world that's gone, and proposes evicting them — with
receipts.

## Install

Stdlib only, nothing to install. Python 3.10+.

```
git clone <this-repo> memgc && cd memgc
```

(No dependencies means no `pip install`, no lockfile, no venv required to
just run it.)

## Use

```
python3 -m memgc plan ~/.claude/projects/-Users-parthsingh/memory
```

Read-only, prints a plan. Add `--json` for machine output. `--skip-embeddings`
skips the Ollama-dependent contradiction stage (useful if Ollama isn't
running, or you just want the free local-computation signals fast).

To actually act on a plan: `python3 -m memgc apply <memory_dir>` — dry-run by
default, requires `--yes`, and even then it only ever *moves* files to
`<memory_dir>/.memgc-trash/<timestamp>/`. It never deletes anything.

## What it found

Run against the author's own real memory store — 208 memory files
accumulated over about six weeks of Claude Code use:

```
NAME                                          TYPE        SESS  DEAD VERDICT  REASON
machine-cleanup-2026-07                       project       51     9 evict    references 9 path(s) that no longer exist
hermes-agent-local-model                      project       49     7 evict    references 7 path(s) that no longer exist
project-dynamo                                project      317     7 evict    references 7 path(s) that no longer exist
documents-project-vaults                      project       63     5 evict    references 5 path(s) that no longer exist
living-brain-gbrain                           project       60     4 review   references 4 path(s) that no longer exist
baseball-validator-workflow                   project       74     3 review   references 3 path(s) that no longer exist
dynamo-repr-learning-subcategory-reflexive    project       97     3 review   references 3 path(s) that no longer exist
dynamo-task-99cd43e-robustvisionbench         project       25     3 review   references 3 path(s) that no longer exist
dynamo-task-attribution                       project       67     3 review   references 3 path(s) that no longer exist
dynamo-task-private-credit-rollforward        project       74     3 review   references 3 path(s) that no longer exist
dynamo-task-surplus-lines-tax                 project       72     3 review   references 3 path(s) that no longer exist
...  (197 more rows, all "keep")

208 memories, 300k tokens loaded every session.
0 were never recalled once across 2,036 sessions.
87 reference paths that no longer exist (across 45 memories).
0 contradiction pairs.
Proposed: evict 4 (review 7 more) -> 3% smaller.
```

**The headline number: 208 memories, 300k tokens if every single one were
loaded in full. memgc proposes evicting 4 outright and flags 7 more for a
human look — a 3% cut, backed by 87 dead path references across 45 memories,
each one individually checked against the real filesystem right now.**

That's a smaller cut than you might expect from a tool pitched this way, and
that's the honest result, not a cherry-picked one — see below for why (short
version: this corpus is unusually well-curated, and one of the two "obvious"
signals, zero-recall, doesn't fire cleanly here for a specific, interesting
reason).

Two things worth calling out from the real run:

- **Zero memories show zero recalls**, out of 2,036 real transcript sessions
  scanned in one pass — every single one of the 208 was mentioned in at least
  2 sessions (median: 61.5, max: 317). That's not because every memory is
  genuinely useful. It's because this user's `MEMORY.md` index — which
  bullets out most of these memory names — gets pasted verbatim into the
  system prompt of *every* Claude Code session for this account, and the
  user's own workflow habitually runs `grep -il '<keyword>' dynamo-*.md`,
  which dumps dozens of filenames into a transcript in one shot. Recall count
  as measured here is "was this name mentioned anywhere," not "was this memory
  meaningfully used" — see Limitations.
- **One near-duplicate pair got checked and correctly waved through.**
  `heavy-models-mlx` and `ollama-model-lineup` came back as the most similar
  pair in the whole corpus (cosine 0.857) — both describe "the current local
  model setup" — and the model was asked directly if they contradict. It said
  no. Reading the two descriptions side by side, that's actually the right
  call: one describes an LM-Studio-only era, the other describes what
  replaced it after Ollama came back — sequential facts, not a live
  contradiction. Good precision, not a lucky guess.

## How it works

1. **Parse** — hand-rolled frontmatter parsing (no PyYAML) turns each
   `*.md` file into a record: name, description, type, modified date, body,
   `[[wikilinks]]`, and an estimated token count (`chars // 4`).
2. **Recall signal** — every memory name is lowercase-hyphenated (verified:
   208/208 in the real corpus), so this is one pass over every transcript
   line: a single regex pulls out hyphenated-slug-shaped tokens and checks
   each against a hash set of known names, instead of grepping the corpus
   once per memory. JSON is parsed per-line (streamed, never loaded whole),
   `message.content` blocks are flattened (recursing one level into
   `tool_result`), and malformed lines are skipped.
3. **Staleness** — regexes pull out `~/...`, `/Users/...`, backtick-quoted
   paths, and `` vault `...` `` references from each memory's body, then
   `os.path.exists()` checks each one against the real filesystem (and the
   vault root, for vault-relative paths). Purely read-only.
4. **Contradiction detection** — embeds each memory's description + first 200
   chars with `nomic-embed-text` (Ollama), finds pairs above a cosine
   threshold (default 0.80, hand-rolled cosine, no numpy), then asks
   `gemma4:e2b-mlx` a tight yes/no for the top candidates (default cap: 60
   calls). Both embeddings and yes/no answers are cached to
   `.memgc-cache.json` inside the repo. An empty or unparseable model
   response is treated as *undetermined*, never folded into "no" — that
   distinction matters (see Limitations).
5. **Score** — combines the three signals into `keep` / `review` / `evict`
   with an explicit reason string, weighted by memory `type` (`user` memories
   get a strong discount toward "keep", `reference` memories none).

## Limitations

- **Recall detection over-counts on a corpus like this one.** It's
  substring/token matching against transcripts, not real usage tracking — a
  memory's *name* appearing in a `grep` tool-result, a pasted index, or a
  system-reminder counts as a "recall" even if nobody read the memory's
  actual content. On this user's machine, that meant literally 0 of 208
  memories ever showed exactly zero recalls, because the index that lists
  most of them gets auto-injected into every session. The low end of the
  distribution (2-4 sessions) is still a meaningful signal; "zero" specifically
  is not, on a corpus with this kind of auto-injection.
- **Path staleness is a regex heuristic, not a path parser.** It correctly
  rejects slash-commands and API routes (`/model`, `/api/models`) and
  glob/brace patterns (`~/dynamo-*`, `~/Developer/dynamo/{a,b,c}`), and trims
  a trailing `:33`-style line reference. It does **not** reliably handle a
  real filesystem path that contains a space and isn't wrapped in backticks
  (`~/Library/Application Support/Foo` truncates at the space) — a known,
  documented gap rather than a silent one.
- **Contradiction detection is a lead for a human, not a verdict.** A yes/no
  from a small local model on a tight prompt is a coarse instrument. On this
  run it flagged 0 of 42 checked candidate pairs — which may just mean this
  particular memory store doesn't have blatant duplicated/contradicting
  entries, or may mean the threshold or model missed something subtler. Every
  reported pair ships with both full quotes specifically so a human can
  overrule it either way.
- **Token counts are `chars // 4`**, a rough proxy, not a real tokenizer.
- **Local LLM latency is hardware- and load-dependent.** `gemma4:e4b-mlx`
  measured 20-30+ seconds per contradiction check in early testing (mostly
  model-swap/contention overhead, not inference); `gemma4:e2b-mlx` with
  thinking disabled answers the same prompt in under a second. memgc ships
  with the fast model as the default; embedding similarity does the cheap
  filtering so the LLM only ever adjudicates a bounded shortlist.

---

Part of a five-tool agent-ops suite: [ctxlens](https://github.com/Ps23102004/ctxlens) · [squeeze](https://github.com/Ps23102004/squeeze) · [agentvcr](https://github.com/Ps23102004/agentvcr) · [memgc](https://github.com/Ps23102004/memgc) · [membench](https://github.com/Ps23102004/membench)
