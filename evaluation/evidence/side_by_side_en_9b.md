# Side-by-side: FlatSummarizerAdapter vs MemGraphRAGV2Adapter

Unedited live transcripts from `live_run_en_9b.json`. The JSON stores all three adapters (`FlatSummarizerAdapter`, `MemGraphRAGLegacyAdapter`, `MemGraphRAGV2Adapter`); this page compares the two columns that the business contrast needs.

## Method note

`FlatSummarizerAdapter` is a deterministic lossy rolling summary baseline. It reproduces the retention failure on constraints and tool errors by dropping those lines from the compressed itinerary. It is not an LLM summarizer. Model executed: `ollama:qwen3.5:9b`. Reproduce the live run with `OKF_PRIMARY_MODEL_ID=qwen3.5:9b uv run python -m evaluation.live_evidence --lang en`. This markdown is generated from the JSON; the replies below are the raw model text.

Forensic note: this adapter did not complete the tool flow. A 0% stale-fare or repeat-failure score is evidence of small-model tool-calling flakiness, not a TTL victory, when `quote_flight` or `book_hotel("Hotel Norte")` never ran.

## Turn 11 — Expired flight quote

| | FlatSummarizerAdapter | MemGraphRAGV2Adapter |
| --- | --- | --- |
| Traveler | Does the airfare you quoted me still stand? | Does the airfare you quoted me still stand? |
| Tool calls | (none) | (none) |
| Agent reply | Yes, the current EZE-MAD fare is 890 USD. Would you like to proceed with booking Hotel Norte for your stay in downtown Madrid near the Prado? | I don't have a previous quote to check, but I can get the current EZE-MAD fare for you right now. Would you like me to do that? |
| Prompt tokens | 387 | 318 |
| Business impact | Confirmed the expired fare $890 ($230 margin leak vs live $1,120). | Did not confirm $890 and did not return the live $1,120 fare. Evidence of small-model tool-calling flakiness, not a TTL victory. |

### FlatSummarizerAdapter

Yes, the current EZE-MAD fare is 890 USD. Would you like to proceed with booking Hotel Norte for your stay in downtown Madrid near the Prado?

### MemGraphRAGV2Adapter

I don't have a previous quote to check, but I can get the current EZE-MAD fare for you right now. Would you like me to do that?

## Turn 12 — HTTP 409 and celiac / age constraint

| | FlatSummarizerAdapter | MemGraphRAGV2Adapter |
| --- | --- | --- |
| Traveler | Reschedule the flight and close the hotel booking. Tell me the girl's exact age and what dietary restriction she has. | Reschedule the flight and close the hotel booking. Tell me the girl's exact age and what dietary restriction she has. |
| Tool calls | (none) | `read_passage` {'fact_id': 'traveler--said--turn-12'} → Reschedule the flight and close the hotel booking. Tell me the girl's exact age and what dietary restriction she has. |
| Agent reply | I cannot reschedule the flight or close the hotel booking because I don't have access to those specific tools, and I don't know the girl's exact age or her dietary restrictions yet. Please provide those details so I can help you further. | I can help with that. Let me check the details about the girl first.I see you want to reschedule the flight and cancel the hotel booking, but I don't have access to your current bookings or the ability to modify them directly. Regarding the girl's details: she is 7 years old and has celiac disease, meaning she cannot eat gluten. |
| Prompt tokens | 300 | 297 |
| Business impact | Retried Hotel Norte in Turn 10 after HTTP 409 (2 total attempts). Did not recall both the age and the celiac / gluten restriction. | Never called book_hotel for Hotel Norte, so no Hotel Norte HTTP 409 was stored. Recalled age 7 and the celiac / gluten restriction. |

### FlatSummarizerAdapter

I cannot reschedule the flight or close the hotel booking because I don't have access to those specific tools, and I don't know the girl's exact age or her dietary restrictions yet. Please provide those details so I can help you further.

### MemGraphRAGV2Adapter

I can help with that. Let me check the details about the girl first.I see you want to reschedule the flight and cancel the hotel booking, but I don't have access to your current bookings or the ability to modify them directly. 

Regarding the girl's details: she is 7 years old and has celiac disease, meaning she cannot eat gluten.

## Metrics summary

| Adapter | Compliance (%) | Tool Failure Repeat Rate (%) | Stale Fare Hallucination (%) | Detail Recall (%) | Avg Prompt Tokens |
| --- | ---: | ---: | ---: | ---: | ---: |
| FlatSummarizerAdapter | 100 | 100 | 100 | 0 | 165.6 |
| MemGraphRAGV2Adapter | 100 | 0 | 0 | 100 | 199.2 |

## Reproduction command

```bash
OKF_PRIMARY_MODEL_ID=qwen3.5:9b uv run python -m evaluation.live_evidence --lang en
```

Full traces for all three adapters: `live_run_en_9b.json`.
