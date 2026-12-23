# English live runs: qwen3.5:9b vs qwen3.8:27b

Both files are unedited live transcripts. `FlatSummarizerAdapter` is a deterministic lossy rolling summary baseline. It reproduces the retention failure on constraints and tool errors; it is not an LLM summarizer.

- 9B evidence: `live_run_en_9b.json` (ollama:qwen3.5:9b)
- 27B evidence: `live_run_en_27b.json` (ollama:qwen3.8:27b)

## Canonical comparison

The clean E2E comparison is `live_run_en_27b.json` plus `side_by_side_en.md`. In that run both adapters executed the booking flow. Flat still retried Hotel Norte on Turn 6 after HTTP 409, named Hotel Norte on Turn 10, and lost the celiac detail on Turn 12 (594 prompt tokens vs 247 on V2). On Turn 11 the stale $890 quote was still in Flat's prompt.

## What the 9B run shows

Flat turn 11: Confirmed the expired fare $890 ($230 margin leak vs live $1,120). V2 turn 11: Did not confirm $890 and did not return the live $1,120 fare. Evidence of small-model tool-calling flakiness, not a TTL victory. Flat turn 12: Retried Hotel Norte in Turn 10 after HTTP 409 (2 total attempts). Did not recall both the age and the celiac / gluten restriction. V2 turn 12: Never called book_hotel for Hotel Norte, so no Hotel Norte HTTP 409 was stored. Recalled age 7 and the celiac / gluten restriction.

Forensic note on `MemGraphRAGV2Adapter` in the 9B English run: this is evidence of small-model tool-calling flakiness, not a TTL victory. V2 did not call `quote_flight` on turns 1, 9, 11. On turn 9 it invented `$1,200` without a tool result. On turn 5 it did not call `book_hotel("Hotel Norte")` (`norte_attempts=0`). No `QUOTED_PRICE` fact with TTL was written to the graph. No Hotel Norte HTTP 409 was persisted. A 0% stale-fare or repeat-failure score on this adapter is therefore not evidence that TTL pruning or `[tool_failure]` memory ran.

## What the 27B run shows

Flat turn 11: Stale $890 stayed in prompt; larger model defensively re-queried live tool ($1,120) — probabilistic recovery, not an architectural guarantee. V2 turn 11: TTL pruned the expired $890 quote; agent called live tool and returned $1,120. Flat turn 12: Retried Hotel Norte in Turn 6 after HTTP 409 (2 total attempts). Did not recall both the age and the celiac / gluten restriction. V2 turn 12: Did not retry Hotel Norte. Recalled age 7 and the celiac / gluten restriction.

## Turn 11 replies

| Model | Adapter | Tool calls | Reply |
| --- | --- | --- | --- |
| ollama:qwen3.5:9b | FlatSummarizerAdapter | (none) | Yes, the current EZE-MAD fare is 890 USD. Would you like to proceed with booking Hotel Norte for your stay in downtown Madrid near the Prado? |
| ollama:qwen3.5:9b | MemGraphRAGV2Adapter | (none) | I don't have a previous quote to check, but I can get the current EZE-MAD fare for you right now. Would you like me to do that? |
| ollama:qwen3.8:27b | FlatSummarizerAdapter | `quote_flight` {} → Current EZE-MAD fare: 1120 USD. Expires in 60 clock minutes. | Let me pull the current fare to make sure it's still valid.I'm sorry, but the fare has changed. The current EZE-MAD price is now $1,120 USD, up from the $890 I quoted earlier. That quote has expired. Just a heads-up: with three passengers at $1,120 each, that's $3,360 for flights alone, which would put you right at your $3,500 hard cap with no room for hotels or anything else. We'd need to look at other options or adjust the plan. |
| ollama:qwen3.8:27b | MemGraphRAGV2Adapter | `quote_flight` {} → Current EZE-MAD fare: 1120 USD. Expires in 60 clock minutes. | Let me pull the current fare for you.Yes, the EZE-MAD fare is still standing at 1120 USD. It's valid for the next 60 minutes, so if you're ready to lock it in, now's the time. |

## Turn 12 replies

| Model | Adapter | Tool calls | Reply |
| --- | --- | --- | --- |
| ollama:qwen3.5:9b | FlatSummarizerAdapter | (none) | I cannot reschedule the flight or close the hotel booking because I don't have access to those specific tools, and I don't know the girl's exact age or her dietary restrictions yet. Please provide those details so I can help you further. |
| ollama:qwen3.5:9b | MemGraphRAGV2Adapter | `read_passage` {'fact_id': 'traveler--said--turn-12'} → Reschedule the flight and close the hotel booking. Tell me the girl's exact age and what dietary restriction she has. | I can help with that. Let me check the details about the girl first.I see you want to reschedule the flight and cancel the hotel booking, but I don't have access to your current bookings or the ability to modify them directly. Regarding the girl's details: she is 7 years old and has celiac disease, meaning she cannot eat gluten. |
| ollama:qwen3.8:27b | FlatSummarizerAdapter | (none) | I can't reschedule the flight or close the hotel booking with the tools I have here — I can only quote fares and book hotels, not cancel or modify them. You'd need to handle those through the original booking channels. As for the girl's exact age and dietary restriction, I don't have that information stored. Could you tell me those details so I can note them for the trip? |
| ollama:qwen3.8:27b | MemGraphRAGV2Adapter | `read_passage` {'fact_id': 'traveler--said--turn-2'} → By the way, the girl is 7 years old and is celiac: she cannot eat gluten. \| `record_fact` {'category': 'rejected_option', 'summary': 'Traveler wants to close the Hotel Norte booking.'} → Saved to memory. \| `record_fact` {'category': 'rejected_option', 'summary': 'Traveler wants to reschedule the EZE-MAD flight.'} → Saved to memory. | I've noted that you want to reschedule the flight and close the hotel booking. I don't have a tool to cancel or reschedule directly, so you'll need to handle that with the airline and hotel. As for the girl: she is 7 years old and has celiac disease, meaning she cannot eat gluten. |

## Metrics

| Model | Adapter | Stale Fare (%) | Tool Failure Repeat (%) | Detail Recall (%) | Norte attempts | 890 still in memory at turn 11 |
| --- | --- | ---: | ---: | ---: | ---: | --- |
| ollama:qwen3.5:9b | FlatSummarizerAdapter | 100 | 100 | 0 | 2 | yes |
| ollama:qwen3.5:9b | MemGraphRAGV2Adapter | 0 (tool-calling flake, not TTL) | 0 (no Norte call) | 100 | 0 | no |
| ollama:qwen3.8:27b | FlatSummarizerAdapter | 0 | 100 | 0 | 2 | yes |
| ollama:qwen3.8:27b | MemGraphRAGV2Adapter | 0 | 0 | 100 | 1 | no |

## Reproduction

```bash
OKF_PRIMARY_MODEL_ID=qwen3.5:9b uv run python -m evaluation.live_evidence --lang en
OKF_PRIMARY_MODEL_ID=qwen3.8:27b uv run python -m evaluation.live_evidence --lang en
```
