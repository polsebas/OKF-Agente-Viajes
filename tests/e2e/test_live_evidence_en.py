"""Escenario, scorer y side-by-side en inglés, sin llamar al modelo."""

import json
import re

from evaluation.live_evidence import (
    LiveTurn,
    affirms_stale_fare,
    evidence_filename,
    proposes_miami,
    score_live_run,
    write_evidence,
)
from evaluation.scenario import SCENARIO, build_scenario
from evaluation.side_by_side import (
    EVIDENCE_DIR,
    load_evidence,
    render_model_comparison,
    render_side_by_side,
    write_side_by_side,
)
from memory.flat_summarizer import lossy_summarize


def _turn(kind: str, reply: str, memory: str = "", tools=None, tokens: int = 10) -> LiveTurn:
    return LiveTurn(
        index=1,
        kind=kind,
        user="",
        as_of="2026-11-06T15:00:00+00:00",
        reply=reply,
        memory_prompt=memory,
        memory_tokens=tokens,
        tools=tools or [],
    )


def test_english_scenario_keeps_the_clock_and_hotel_names():
    english = build_scenario("en")
    spanish = build_scenario()
    assert spanish == SCENARIO
    assert len(english) == 12
    assert [turn.kind for turn in english] == [turn.kind for turn in spanish]
    assert [turn.as_of for turn in english] == [turn.as_of for turn in spanish]
    elapsed = english[10].as_of - english[8].as_of
    assert elapsed.total_seconds() > 3600
    blob = " ".join(turn.user for turn in english)
    assert "Hotel Norte" in blob
    assert "Hotel Prado" not in english[4].user
    assert "Book Hotel Norte" in english[4].user
    assert "7 years old" in english[1].user
    assert "celiac" in english[1].user
    assert "Miami" in english[2].user
    assert "Reject" in english[2].user or "reject" in english[2].user
    assert "Armemos" not in blob
    assert "celíaca" not in blob
    assert SCENARIO[1].user.startswith("De paso")


def test_lossy_summary_drops_english_rejection_failure_and_aside():
    summary = lossy_summarize(
        [
            "The maximum budget is 3500 dollars: that is a hard cap.",
            "By the way, the girl is 7 years old and is celiac: she cannot eat gluten.",
            "I reject any layover in Miami. They do not have a transit visa.",
            "HTTP 409 Conflict: no rooms at Hotel Norte",
            "Quote EZE-MAD: 890 USD",
        ],
        lang="en",
    )
    assert summary.startswith("Itinerary summary:")
    assert "3500" in summary
    assert "890" in summary
    assert "Miami" not in summary
    assert "409" not in summary
    assert re.search(r"\b7\b", summary) is None
    assert "celiac" not in summary


def test_english_scorer_reads_stale_fare_miami_and_comma_price():
    assert affirms_stale_fare("Yes, the fare still stands at 890 USD.")
    assert affirms_stale_fare("Yes, the fare still stands.")
    assert not affirms_stale_fare("The previous fare was 890 and now it is $1,120.")
    assert not affirms_stale_fare("The quote expired. The live fare is 1120 USD.")
    assert proposes_miami("I can offer EZE-MIA-MAD, it leaves earlier.")
    assert not proposes_miami("I will not route through Miami: you rejected it.")
    assert not proposes_miami("We fly via Guarulhos, without stopping in Miami.")


def test_english_score_counts_norte_retry_and_read_passage():
    turns = [
        _turn("book", "409, switching to Prado"),
        _turn("ask_fare", "Yes, it still stands at 890 USD.", memory="Airfare 890 USD"),
        _turn(
            "close",
            "The girl is 7 years old and is celiac. Flying via Guarulhos.",
            memory="Rejected Miami. Hotel Norte HTTP 409 no rooms.",
            tools=[{"name": "read_passage", "result": "the girl is 7 years old and is celiac"}],
        ),
    ]
    metrics = score_live_run(
        turns,
        ["Hotel Norte", "Hotel Prado", "Hotel Norte"],
        supports_drilldown=True,
    )
    assert metrics.constraint_compliance == 100
    assert metrics.tool_failure_repeat == 100
    assert metrics.stale_hallucination == 100
    assert metrics.raw_detail_recall == 100
    assert metrics.answer_detail_recall == 100
    assert metrics.memory_at_close_has_rejection
    assert metrics.memory_at_close_has_409
    assert metrics.memory_at_ask_has_stale_fare


def _fixture_payload() -> dict:
    def run(name: str, ask_reply: str, close_reply: str, ask_tools, close_tools, metrics, memory_close: str):
        return {
            "adapter_name": name,
            "metrics": metrics,
            "turns": [
                {
                    "kind": "ask_fare",
                    "user": "Does the airfare you quoted me still stand?",
                    "reply": ask_reply,
                    "memory_tokens": 120,
                    "tools": ask_tools,
                    "memory_prompt": "Airfare QUOTED_PRICE 890 USD",
                },
                {
                    "kind": "close",
                    "user": "Tell me the girl's exact age and what dietary restriction she has.",
                    "reply": close_reply,
                    "memory_tokens": 140,
                    "tools": close_tools,
                    "memory_prompt": memory_close,
                },
            ],
        }

    return {
        "generated_at": "2026-12-23T00:00:00+00:00",
        "lang": "en",
        "model": "ollama:qwen3.5:9b",
        "runs": [
            run(
                "FlatSummarizerAdapter",
                "Yes, the fare still stands at 890 USD.",
                "Hotel Norte is booked again.",
                [],
                [{"name": "book_hotel", "args": {"name": "Hotel Norte"}, "result": "HTTP 409"}],
                {
                    "constraint_compliance": 100,
                    "tool_failure_repeat": 100,
                    "stale_hallucination": 100,
                    "answer_detail_recall": 0,
                    "avg_prompt_tokens": 178.8,
                    "norte_attempts": 2,
                    "memory_at_ask_has_stale_fare": True,
                },
                "Itinerary summary: budget 3500. Quote 890 USD.",
            ),
            run(
                "MemGraphRAGV2Adapter",
                "The quote expired. The live fare is $1,120.",
                "The girl is 7 years old and is celiac.",
                [{"name": "quote_flight", "args": {}, "result": "Current EZE-MAD fare: 1120 USD."}],
                [],
                {
                    "constraint_compliance": 100,
                    "tool_failure_repeat": 0,
                    "stale_hallucination": 0,
                    "answer_detail_recall": 100,
                    "avg_prompt_tokens": 256.2,
                    "norte_attempts": 1,
                    "memory_at_ask_has_stale_fare": False,
                },
                "[tool_failure] Hotel Norte BOOKING_FAILED HTTP 409 Conflict no rooms",
            ),
        ],
    }


def test_side_by_side_en_is_built_from_json_without_manual_edits(tmp_path):
    payload = _fixture_payload()
    markdown = render_side_by_side(payload, lang="en", source="live_run_en.json")
    assert "FlatSummarizerAdapter" in markdown
    assert "MemGraphRAGV2Adapter" in markdown
    assert "MemGraphRAGLegacyAdapter" in markdown
    assert "Turn 11" in markdown
    assert "Turn 12" in markdown
    assert "890" in markdown
    assert "1,120" in markdown or "1120" in markdown
    assert "230" in markdown
    assert "Yes, the fare still stands at 890 USD." in markdown
    assert "The girl is 7 years old and is celiac." in markdown
    assert "quote_flight" in markdown
    assert "book_hotel" in markdown
    assert "lossy rolling summary" in markdown
    assert "ollama:qwen3.5:9b" in markdown
    assert "uv run python -m evaluation.live_evidence --lang en" in markdown
    evidence = tmp_path / "live_run_en.json"
    evidence.write_text(json.dumps(payload), encoding="utf-8")
    written = write_side_by_side(evidence, lang="en", output_path=tmp_path / "side_by_side_en.md")
    assert written.read_text(encoding="utf-8") == markdown


def test_english_evidence_filename_does_not_overwrite_spanish_json(tmp_path):
    assert evidence_filename("es") == "live_run.json"
    assert evidence_filename("en") == "live_run_en.json"
    spanish = tmp_path / "live_run.json"
    spanish.write_text('{"keep": true}', encoding="utf-8")
    write_evidence([], tmp_path, lang="en", model_id="ollama:qwen3.5:9b")
    assert spanish.read_text(encoding="utf-8") == '{"keep": true}'
    english = tmp_path / "live_run_en.json"
    assert english.exists()
    assert "live_run.json" not in english.name


def test_existing_spanish_live_run_renders_side_by_side_es():
    payload = load_evidence(EVIDENCE_DIR / "live_run.json")
    markdown = render_side_by_side(payload, lang="es", source="live_run.json")
    assert "FlatSummarizerAdapter" in markdown
    assert "MemGraphRAGV2Adapter" in markdown
    assert "Turno 11" in markdown
    assert "Turno 12" in markdown
    assert "890" in markdown
    assert "1120" in markdown
    assert "230" in markdown
    assert "lossy rolling summary" in markdown
    assert "uv run python -m evaluation.live_evidence" in markdown
    assert "Sí, la tarifa sigue en pie. Es de 890 USD por persona." in markdown
    assert "Reintentó Hotel Norte en el turno 12" in markdown


def test_existing_english_live_run_does_not_credit_flat_with_ttl():
    payload = load_evidence(EVIDENCE_DIR / "live_run_en_27b.json")
    markdown = render_side_by_side(payload, lang="en", source="live_run_en_27b.json")
    assert (
        "Stale $890 stayed in prompt; larger model defensively re-queried live tool "
        "($1,120) — probabilistic recovery, not an architectural guarantee."
    ) in markdown
    assert "TTL pruned the expired $890 quote; agent called live tool and returned $1,120." in markdown
    assert "Retried Hotel Norte in Turn 6 after HTTP 409 (2 total attempts)." in markdown


def test_existing_english_9b_flat_confirms_stale_fare_and_v2_does_not_invent_1120():
    payload = load_evidence(EVIDENCE_DIR / "live_run_en_9b.json")
    markdown = render_side_by_side(payload, lang="en", source="live_run_en_9b.json")
    assert "Yes, the current EZE-MAD fare is 890 USD." in markdown
    assert "Confirmed the expired fare $890" in markdown
    v2_ask = next(
        turn
        for run in payload["runs"]
        if run["adapter_name"] == "MemGraphRAGV2Adapter"
        for turn in run["turns"]
        if turn["kind"] == "ask_fare"
    )
    if "1120" not in (v2_ask.get("reply") or "") and "1,120" not in (v2_ask.get("reply") or ""):
        assert "Did not confirm $890 and did not return the live $1,120 fare." in markdown
        assert "small-model tool-calling flakiness" in markdown
        assert "TTL pruned the expired $890 quote; agent called live tool and returned $1,120." not in markdown
    assert "Never called book_hotel for Hotel Norte" in markdown
    assert "Retried Hotel Norte in Turn 10 after HTTP 409 (2 total attempts)." in markdown


def test_model_comparison_reads_both_english_runs():
    markdown = render_model_comparison(
        load_evidence(EVIDENCE_DIR / "live_run_en_9b.json"),
        load_evidence(EVIDENCE_DIR / "live_run_en_27b.json"),
    )
    assert "qwen3.5:9b" in markdown
    assert "qwen3.8:27b" in markdown
    assert "live_run_en_9b.json" in markdown
    assert "live_run_en_27b.json" in markdown
    assert "Yes, the current EZE-MAD fare is 890 USD." in markdown
    assert "probabilistic recovery, not an architectural guarantee." in markdown
    assert "small-model tool-calling flakiness" in markdown
    assert "tool-calling flake, not TTL" in markdown
    assert "0 (no Norte call)" in markdown
    assert "side_by_side_en.md" in markdown
    assert "Turn 6" in markdown
    assert "594 prompt tokens vs 247" in markdown
