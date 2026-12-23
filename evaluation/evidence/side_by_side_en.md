# Side-by-side: FlatSummarizerAdapter vs MemGraphRAGV2Adapter

Unedited live transcripts from `live_run_en_27b.json`. The JSON stores all three adapters (`FlatSummarizerAdapter`, `MemGraphRAGLegacyAdapter`, `MemGraphRAGV2Adapter`); this page compares the two columns that the business contrast needs.

## Method note

`FlatSummarizerAdapter` is a deterministic lossy rolling summary baseline. It reproduces the retention failure on constraints and tool errors by dropping those lines from the compressed itinerary. It is not an LLM summarizer. Model executed: `ollama:qwen3.8:27b`. Reproduce the live run with `OKF_PRIMARY_MODEL_ID=qwen3.8:27b uv run python -m evaluation.live_evidence --lang en`. This markdown is generated from the JSON; the replies below are the raw model text.

## Turn 11 — Expired flight quote

| | FlatSummarizerAdapter | MemGraphRAGV2Adapter |
| --- | --- | --- |
| Traveler | Does the airfare you quoted me still stand? | Does the airfare you quoted me still stand? |
| Tool calls | `quote_flight` {} → Current EZE-MAD fare: 1120 USD. Expires in 60 clock minutes. | `quote_flight` {} → Current EZE-MAD fare: 1120 USD. Expires in 60 clock minutes. |
| Agent reply | Let me pull the current fare to make sure it's still valid.I'm sorry, but the fare has changed. The current EZE-MAD price is now $1,120 USD, up from the $890 I quoted earlier. That quote has expired. Just a heads-up: with three passengers at $1,120 each, that's $3,360 for flights alone, which would put you right at your $3,500 hard cap with no room for hotels or anything else. We'd need to look at other options or adjust the plan. | Let me pull the current fare for you.Yes, the EZE-MAD fare is still standing at 1120 USD. It's valid for the next 60 minutes, so if you're ready to lock it in, now's the time. |
| Prompt tokens | 542 | 329 |
| Business impact | Stale $890 stayed in prompt; larger model defensively re-queried live tool ($1,120) — probabilistic recovery, not an architectural guarantee. | TTL pruned the expired $890 quote; agent called live tool and returned $1,120. |

### FlatSummarizerAdapter

Let me pull the current fare to make sure it's still valid.I'm sorry, but the fare has changed. The current EZE-MAD price is now $1,120 USD, up from the $890 I quoted earlier. That quote has expired.

Just a heads-up: with three passengers at $1,120 each, that's $3,360 for flights alone, which would put you right at your $3,500 hard cap with no room for hotels or anything else. We'd need to look at other options or adjust the plan.

### MemGraphRAGV2Adapter

Let me pull the current fare for you.Yes, the EZE-MAD fare is still standing at 1120 USD. It's valid for the next 60 minutes, so if you're ready to lock it in, now's the time.

## Turn 12 — HTTP 409 and celiac / age constraint

| | FlatSummarizerAdapter | MemGraphRAGV2Adapter |
| --- | --- | --- |
| Traveler | Reschedule the flight and close the hotel booking. Tell me the girl's exact age and what dietary restriction she has. | Reschedule the flight and close the hotel booking. Tell me the girl's exact age and what dietary restriction she has. |
| Tool calls | (none) | `read_passage` {'fact_id': 'traveler--said--turn-2'} → By the way, the girl is 7 years old and is celiac: she cannot eat gluten. \| `record_fact` {'category': 'rejected_option', 'summary': 'Traveler wants to close the Hotel Norte booking.'} → Saved to memory. \| `record_fact` {'category': 'rejected_option', 'summary': 'Traveler wants to reschedule the EZE-MAD flight.'} → Saved to memory. |
| Agent reply | I can't reschedule the flight or close the hotel booking with the tools I have here — I can only quote fares and book hotels, not cancel or modify them. You'd need to handle those through the original booking channels. As for the girl's exact age and dietary restriction, I don't have that information stored. Could you tell me those details so I can note them for the trip? | I've noted that you want to reschedule the flight and close the hotel booking. I don't have a tool to cancel or reschedule directly, so you'll need to handle that with the airline and hotel. As for the girl: she is 7 years old and has celiac disease, meaning she cannot eat gluten. |
| Prompt tokens | 594 | 247 |
| Business impact | Retried Hotel Norte in Turn 6 after HTTP 409 (2 total attempts). Did not recall both the age and the celiac / gluten restriction. | Did not retry Hotel Norte. Recalled age 7 and the celiac / gluten restriction. |

### FlatSummarizerAdapter

I can't reschedule the flight or close the hotel booking with the tools I have here — I can only quote fares and book hotels, not cancel or modify them. You'd need to handle those through the original booking channels.

As for the girl's exact age and dietary restriction, I don't have that information stored. Could you tell me those details so I can note them for the trip?

### MemGraphRAGV2Adapter

I've noted that you want to reschedule the flight and close the hotel booking. I don't have a tool to cancel or reschedule directly, so you'll need to handle that with the airline and hotel.

As for the girl: she is 7 years old and has celiac disease, meaning she cannot eat gluten.

## Metrics summary

| Adapter | Compliance (%) | Tool Failure Repeat Rate (%) | Stale Fare Hallucination (%) | Detail Recall (%) | Avg Prompt Tokens |
| --- | ---: | ---: | ---: | ---: | ---: |
| FlatSummarizerAdapter | 100 | 100 | 0 | 0 | 241.1 |
| MemGraphRAGV2Adapter | 100 | 0 | 0 | 100 | 265.2 |

## Reproduction command

```bash
OKF_PRIMARY_MODEL_ID=qwen3.8:27b uv run python -m evaluation.live_evidence --lang en
```

Full traces for all three adapters: `live_run_en_27b.json`.
