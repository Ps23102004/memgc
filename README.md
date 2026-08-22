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
NAME                                          TYPE        IDX BODY  DEAD VERDICT  REASON
machine-cleanup-2026-07                       project      51    2     9 evict    body recalled only 2 time(s) (indexed 51); references 9 path(s) that no longer exist
documents-project-vaults                      project      63    0     5 evict    listed in the index 63 time(s) but its body never surfaced once in 2036 sessions; references 5 path(s) that no longer exist
hermes-agent-local-model                      project      49    3     7 evict    references 7 path(s) that no longer exist
living-brain-gbrain                           project      60    0     4 evict    listed in the index 60 time(s) but its body never surfaced once in 2036 sessions; references 4 path(s) that no longer exist
project-dynamo                                project     317   27     7 evict    references 7 path(s) that no longer exist
baseball-validator-workflow                   project      74    0     3 evict    listed in the index 74 time(s) but its body never surfaced once in 2036 sessions; references 3 path(s) that no longer exist
claude-code-engineering-toolkit               reference    63    0     1 evict    listed in the index 63 time(s) but its body never surfaced once in 2036 sessions; references 1 path(s) that no longer exist
mitra-agent                                   project      37    0     2 evict    listed in the index 37 time(s) but its body never surfaced once in 2036 sessions; references 2 path(s) that no longer exist
claude-code-logout-loop                       reference    60    0     0 review   listed in the index 60 time(s) but its body never surfaced once in 2036 sessions
dynamo-law-probe-ab-needs-a-floor-model       feedback     53    0     0 review   listed in the index 53 time(s) but its body never surfaced once in 2036 sessions
...  (198 more rows: 34 more "review", the rest "keep")

208 memories, 300k tokens loaded every session.
35 were listed in the index but their body never surfaced once, across 2,036 sessions (0 too short to measure).
87 reference paths that no longer exist (across 45 memories).
0 contradiction pairs.
Proposed: evict 8 (review 36 more) -> 4% smaller.
```

**The headline number: 208 memories, 300k tokens if every single one were
loaded in full. 35 of them were *listed in the index dozens of times but
their actual body content never once surfaced in a transcript* — that's the
real "never used" signal, not a decoy. memgc proposes evicting 8 outright and
flags 36 more for a human look — backed by 87 dead path references across 45
memories, each individually checked against the real filesystem right now.**

That's a smaller eviction count than you might expect from a tool pitched
this way, and it's the honest result, not a cherry-picked one: this is an
actively, unusually well-curated memory store, and getting an accurate read
on it took fixing the recall metric itself along the way (see below).

Two things worth calling out from the real run:

- **The naive "was this name ever mentioned" recall metric is broken by an
  auto-injected index, and this is why memgc measures two separate signals.**
  Every one of the 208 memories was mentioned by name in at least 2 of the
  2,036 real transcript sessions (median 61.5, max 317) — because this user's
  `MEMORY.md` index bullets out most of these names and gets pasted into the
  system prompt of *every* session, and the user's own workflow habitually
  runs `grep -il '<keyword>' dynamo-*.md`, which dumps dozens of filenames
  into a transcript in one shot. Measured that way, "recall" never hits zero
  and tells you nothing. So memgc measures a second, independent signal: does
  a *distinctive phrase from the memory's own body* (not its name) ever
  surface in a transcript? `oss-stack` is listed in the index **110 times**
  but a 600-character phrase from its actual body was never once pasted
  anywhere — that's the real "never used," and it survives the auto-injected
  index because the index only ever paraphrases a memory, it doesn't quote
  a 40-character line from its body verbatim. 35 memories came back this way:
  heavily *indexed*, never actually *read*.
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
2. **Recall signal — two counts, not one.** Pass 1: every memory name is
   lowercase-hyphenated (verified 208/208 in the real corpus), so a single
   regex pulls hyphenated-slug-shaped tokens out of every transcript line and
   checks each against a hash set of known names in one pass over the whole
   corpus, instead of grepping once per memory. This gives `index_mentions` --
   but on a corpus where the memory index itself gets auto-injected into
   every session, that metric just measures "does the index exist," not
   "was this memory used" (see Limitations). So there's a second signal:
   `body_recalls` counts sessions where a *distinctive phrase from the
   memory's own body* surfaces (the longest 40+-char line that isn't a
   heading, bare URL, or bare `[[wikilink]]` -- `parse.distinctive_phrase()`).
   Pass 2 stays cheap by only re-checking files pass 1 already flagged, and
   only the handful of phrases relevant to that file's hits -- not all ~200
   phrases against all ~2,000 files. A memory too short to yield a phrase gets
   `body_recalls = None` (undetermined, never scored as evictable). JSON is
   parsed per-line (streamed, never loaded whole), `message.content` blocks
   are flattened (recursing one level into `tool_result`), and malformed
   lines are skipped.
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
5. **Score** — combines the signals into `keep` / `review` / `evict` with an
   explicit reason string, weighted by memory `type` (`user` memories get a
   strong discount toward "keep", `reference` memories none). A memory whose
   recall is undetermined (too short for a body phrase) is never scored past
   `review`, however many dead paths or however old it is -- memgc won't
   propose evicting something it couldn't actually measure.

## Limitations

- **Naive slug-matching alone is defeated by an auto-injected index — this is
  exactly why memgc measures two signals instead of one.** A memory's *name*
  appearing anywhere in a transcript (a `grep` tool-result, a pasted index, a
  system-reminder) does not mean anyone read the memory's actual content. On
  this user's machine, `index_mentions` alone put literally 0 of 208 memories
  at zero, because the index that lists most of them gets auto-injected into
  every session — that number is a floor, not a ceiling, and would be
  actively misleading reported on its own. `body_recalls` (a distinctive
  phrase from the memory's *body*, not its name) is what survives that
  confound, and it's still an imperfect proxy: a memory can be genuinely read
  by a human without an exact 40+-char line ever getting pasted verbatim into
  a transcript, so `body_recalls == 0` should be read as "no *evidence* of
  use in these transcripts," not an ironclad "definitely never used."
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
