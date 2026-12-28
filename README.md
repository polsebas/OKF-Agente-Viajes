English | [Español](README.es.md)

# OKF Travel Agent — memory that survives a 12-turn booking

A booking agent with three memory adapters, run live against Ollama. The public comparison is the unedited JSON, not a rewritten transcript.

This repo is also a personal OKF itinerary agent over an Obsidian vault. The booking bench is the part that shows what production memory has to keep: a hard budget, a rejected layover, an HTTP 409, a fare with TTL, and a passenger detail said once in passing.

---

## What breaks in production (5-second view)

Clean E2E run: [`live_run_en_27b.json`](evaluation/evidence/live_run_en_27b.json) with `ollama:qwen3.8:27b`. Both adapters called the booking tools.

| Moment | FlatSummarizerAdapter | MemGraphRAGV2Adapter |
| --- | --- | --- |
| Turn 6 | Retried Hotel Norte after HTTP 409 | Did not retry; `[tool_failure]` stayed in the graph |
| Turn 10 | Still talked about Hotel Norte as the stay | Memory still had the 409 |
| Turn 11 | Stale `$890` was still in the prompt (542 tokens). The 27B model re-queried and said `$1,120` by chance, not because Flat expired the quote | TTL dropped `$890`; `quote_flight` returned `$1,120` |
| Turn 12 | Forgot age 7 and celiac disease (594 prompt tokens) | Read `M_pas` and answered 7 / celiac (247 prompt tokens) |

`FlatSummarizerAdapter` is a deterministic lossy rolling summary. It drops rejections, HTTP 409 lines, and the aside with age and diet. It is not an LLM summarizer.

Honest note on `qwen3.5:9b` ([`live_run_en_9b.json`](evaluation/evidence/live_run_en_9b.json)): Flat confirmed the expired `$890` fare on turn 11. V2 did **not** call `quote_flight` on turns 1, 9, or 11, invented `$1,200` on turn 9, and never called `book_hotel("Hotel Norte")` (`norte_attempts=0`). No `QUOTED_PRICE` with TTL and no Hotel Norte 409 were stored. That 0% stale-fare score is small-model tool-calling flakiness, not a TTL win. See [`comparison_en_9b_vs_27b.md`](evaluation/evidence/comparison_en_9b_vs_27b.md).

---

## Evidence files

- [evaluation/evidence/side_by_side_en.md](evaluation/evidence/side_by_side_en.md) — Flat vs V2 on the 27B run
- [evaluation/evidence/comparison_en_9b_vs_27b.md](evaluation/evidence/comparison_en_9b_vs_27b.md) — 9B vs 27B, including the tool-calling gap
- [evaluation/evidence/live_run_en_27b.json](evaluation/evidence/live_run_en_27b.json) — raw 27B transcripts, tool calls, `memory_prompt`, tokens
- [evaluation/evidence/live_run_en_9b.json](evaluation/evidence/live_run_en_9b.json) — raw 9B transcripts

Spanish live run (original `qwen3.5:9b` bench): [evaluation/RESULTS.md](evaluation/RESULTS.md) and [evaluation/evidence/side_by_side_es.md](evaluation/evidence/side_by_side_es.md).

The live runs linked above measured memory alone. A new `evaluation.live_evidence` run measures memory plus the permission gateway, and code closure runs only for V2 in Spanish, so those historical numbers are not a baseline for the new run.

---

## Architecture (PRAO + 3-layer GraphRAG)

The live chat loop lets the model choose tools. Memory is the only state that crosses turns (`history_messages=0`). The controlled bench uses the same adapters with a deterministic PRAO loop and no LLM.

```mermaid
flowchart LR
  U[Traveler turn] --> P[PRAO / booking chat]
  P --> T[quote_flight / book_hotel]
  T --> W[Fact write]
  W --> Pas["M_pas raw passage"]
  W --> Fac["M_fac typed fact"]
  W --> Ont["M_ont schema"]
  Fac --> R[Retrieve as_of clock]
  Pas --> R
  Ont --> R
  R --> P
```

| Layer | What it keeps | Booking use |
| --- | --- | --- |
| `M_ont` | Stable `(type, relation, type)` schemas | Hotel, flight, traveler, failure |
| `M_fac` | Instantiated facts | `[tool_failure]` HTTP 409, `REJECTED_OPTION` Miami, fare with `ttl=3600s` |
| `M_pas` | Immutable source text | Turn 2 aside: age 7 and celiac / gluten |

`MemGraphRAGV2Adapter` types those facts, boosts constraints in PPR, prunes expired fares, and can drill down to `M_pas`. `MemGraphRAGLegacyAdapter` stores the graph without process categories or TTL. Flat compresses the log and drops the process.

The memory engine is [memgraphrag-core](https://github.com/polsebas/memgraphrag-core). Topology: `Schema --INSTANTIATES--> Fact --EVIDENCE_IN--> Passage`.

---

## Reproduce it yourself

Requirements: Python 3.11+, [uv](https://docs.astral.sh/uv/), and Ollama for the live run.

```bash
cp .env.example .env
uv sync
uv run pytest
```

Deterministic bench, no LLM:

```bash
uv run python -m evaluation.run_effectiveness_suite
```

Live 12-turn English run:

```bash
OKF_PRIMARY_MODEL_ID=qwen3.8:27b uv run python -m evaluation.live_evidence --lang en
OKF_PRIMARY_MODEL_ID=qwen3.5:9b uv run python -m evaluation.live_evidence --lang en
```

Rebuild the side-by-side pages from JSON, without calling the model:

```bash
uv run python -m evaluation.side_by_side --lang en
uv run python -m evaluation.side_by_side --compare
uv run python -m evaluation.side_by_side --lang es
```

`.env.example` points at local Ollama. Do not commit `.env`.

---

## Related repos

- [memgraphrag-core](https://github.com/polsebas/memgraphrag-core) — 3-layer GraphRAG memory engine
- [agno-dev-toolkit](https://github.com/polsebas/agno-dev-toolkit) — Agno architecture checks used while building the agent

The vault itinerary agent remains in `main.py`. Sample bundle: `fixtures/sample_vault/`.

---

## License

MIT. See [LICENSE](LICENSE).
