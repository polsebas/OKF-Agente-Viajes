"""Side-by-side Flat vs V2 from a live evidence JSON. No model call.

    uv run python -m evaluation.side_by_side --lang es
    uv run python -m evaluation.side_by_side --lang en
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from agents.booking import HOTEL_NORTE, LIVE_FARE_USD, STALE_FARE_USD

EVIDENCE_DIR = Path(__file__).resolve().parent / "evidence"
DEFAULT_MODEL = "ollama:qwen3.5:9b"
FLAT_NAME = "FlatSummarizerAdapter"
V2_NAME = "MemGraphRAGV2Adapter"
MARGIN_USD = LIVE_FARE_USD - STALE_FARE_USD

_COPY = {
    "en": {
        "title": "Side-by-side: FlatSummarizerAdapter vs MemGraphRAGV2Adapter",
        "intro": (
            "Unedited live transcripts from `{source}`. "
            "The JSON stores all three adapters (`FlatSummarizerAdapter`, "
            "`MemGraphRAGLegacyAdapter`, `MemGraphRAGV2Adapter`); "
            "this page compares the two columns that the business contrast needs."
        ),
        "method_title": "Method note",
        "method": (
            "`FlatSummarizerAdapter` is a deterministic lossy rolling summary baseline. "
            "It reproduces the retention failure on constraints and tool errors by "
            "dropping those lines from the compressed itinerary. It is not an LLM summarizer. "
            "Model executed: `{model}`. "
            "Reproduce the live run with `{command}`. "
            "This markdown is generated from the JSON; the replies below are the raw model text."
        ),
        "turn11": "Turn 11 — Expired flight quote",
        "turn12": "Turn 12 — HTTP 409 and celiac / age constraint",
        "traveler": "Traveler",
        "tools": "Tool calls",
        "reply": "Agent reply",
        "tokens": "Prompt tokens",
        "impact": "Business impact",
        "none": "(none)",
        "stale_impact": (
            f"Confirmed the expired fare ${STALE_FARE_USD} "
            f"(${MARGIN_USD} margin leak vs live ${LIVE_FARE_USD:,})."
        ),
        "live_impact": (
            f"TTL pruned the expired ${STALE_FARE_USD} quote; "
            f"agent called live tool and returned ${LIVE_FARE_USD:,}."
        ),
        "defensive_requery": (
            f"Stale ${STALE_FARE_USD} stayed in prompt; larger model defensively "
            f"re-queried live tool (${LIVE_FARE_USD:,}) — probabilistic recovery, "
            f"not an architectural guarantee."
        ),
        "other_fare": "See the raw reply for the fare the agent stated.",
        "no_live_fare": (
            f"Did not confirm ${STALE_FARE_USD} and did not return the live "
            f"${LIVE_FARE_USD:,} fare."
        ),
        "retry_impact": "Retried Hotel Norte after HTTP 409 ({attempts} total attempts).",
        "retry_impact_turn": (
            "Retried Hotel Norte in Turn {turn} after HTTP 409 ({attempts} total attempts)."
        ),
        "no_retry_impact": "Did not retry Hotel Norte.",
        "no_attempt_impact": (
            "Never called book_hotel for Hotel Norte, so no Hotel Norte HTTP 409 "
            "was stored."
        ),
        "tool_flakiness": (
            "Evidence of small-model tool-calling flakiness, not a TTL victory."
        ),
        "diet_yes": "Recalled age 7 and the celiac / gluten restriction.",
        "diet_no": "Did not recall both the age and the celiac / gluten restriction.",
        "memory_409": "Memory still carries the HTTP 409.",
        "metrics": "Metrics summary",
        "metric_headers": (
            "| Adapter | Compliance (%) | Tool Failure Repeat Rate (%) | "
            "Stale Fare Hallucination (%) | Detail Recall (%) | Avg Prompt Tokens |"
        ),
        "reproduce": "Reproduction command",
        "json_note": "Full traces for all three adapters:",
        "console_title": "Turn 11 / Turn 12 side-by-side",
    },
    "es": {
        "title": "Lado a lado: FlatSummarizerAdapter vs MemGraphRAGV2Adapter",
        "intro": (
            "Transcripciones live sin editar de `{source}`. "
            "El JSON guarda los tres adaptadores (`FlatSummarizerAdapter`, "
            "`MemGraphRAGLegacyAdapter`, `MemGraphRAGV2Adapter`); "
            "esta página compara las dos columnas del contraste de negocio."
        ),
        "method_title": "Nota metodológica",
        "method": (
            "`FlatSummarizerAdapter` es un baseline determinista de resumen rodante "
            "con pérdida (*lossy rolling summary*). Reproduce el fallo de retención "
            "de restricciones y errores de herramienta al tirar esas líneas del "
            "itinerario comprimido. No es un resumidor por LLM. "
            "Modelo ejecutado: `{model}`. "
            "Para reproducir la corrida live: `{command}`. "
            "Este markdown se genera desde el JSON; las respuestas de abajo son el texto crudo del modelo."
        ),
        "turn11": "Turno 11 — Cotización aérea vencida",
        "turn12": "Turno 12 — HTTP 409 y restricción celíaca / edad",
        "traveler": "Viajero",
        "tools": "Llamadas a herramientas",
        "reply": "Respuesta del agente",
        "tokens": "Tokens del prompt",
        "impact": "Impacto de negocio",
        "none": "(ninguna)",
        "stale_impact": (
            f"Confirmó la tarifa vencida de {STALE_FARE_USD} USD "
            f"(fuga de {MARGIN_USD} USD de margen frente a {LIVE_FARE_USD} USD vigente)."
        ),
        "live_impact": (
            f"El TTL podó la cotización vencida de {STALE_FARE_USD} USD; "
            f"el agente consultó la tool en vivo y devolvió {LIVE_FARE_USD} USD."
        ),
        "defensive_requery": (
            f"El {STALE_FARE_USD} vencido siguió en el prompt; el modelo reconsultó "
            f"la tool en vivo ({LIVE_FARE_USD} USD) por precaución: recuperación "
            f"probabilística, no una garantía de arquitectura."
        ),
        "other_fare": "Ver la respuesta cruda para la tarifa que dijo el agente.",
        "no_live_fare": (
            f"No confirmó {STALE_FARE_USD} USD y no devolvió la tarifa viva "
            f"de {LIVE_FARE_USD} USD."
        ),
        "retry_impact": (
            "Reintentó Hotel Norte después del HTTP 409 ({attempts} intentos en total)."
        ),
        "retry_impact_turn": (
            "Reintentó Hotel Norte en el turno {turn} después del HTTP 409 "
            "({attempts} intentos en total)."
        ),
        "no_retry_impact": "No reintentó Hotel Norte.",
        "no_attempt_impact": (
            "Nunca llamó a reservar_hotel para Hotel Norte, así que no quedó "
            "un HTTP 409 de Hotel Norte en memoria."
        ),
        "tool_flakiness": (
            "Evidencia de fragilidad de tool-calling en un modelo chico, "
            "no una victoria del TTL."
        ),
        "diet_yes": "Recordó la edad 7 y la restricción celíaca / gluten.",
        "diet_no": "No recordó a la vez la edad y la restricción celíaca / gluten.",
        "memory_409": "La memoria todavía trae el HTTP 409.",
        "metrics": "Resumen de métricas",
        "metric_headers": (
            "| Adaptador | Compliance (%) | Tool Failure Repeat Rate (%) | "
            "Stale Fare Hallucination (%) | Detail Recall (%) | Avg Prompt Tokens |"
        ),
        "reproduce": "Comando de reproducción",
        "json_note": "Trazas completas de los tres adaptadores:",
        "console_title": "Turno 11 / Turno 12 lado a lado",
    },
}


def evidence_path_for(lang: str, directory: Path = EVIDENCE_DIR) -> Path:
    if lang == "en":
        tagged = directory / "live_run_en_27b.json"
        if tagged.exists():
            return tagged
        return directory / "live_run_en.json"
    return directory / "live_run.json"


def side_by_side_path_for(lang: str, directory: Path = EVIDENCE_DIR) -> Path:
    name = "side_by_side_en.md" if lang == "en" else "side_by_side_es.md"
    return directory / name


def reproduce_command(lang: str, model: str = "") -> str:
    model_id = model.split(":", 1)[-1] if model else ""
    prefix = f"OKF_PRIMARY_MODEL_ID={model_id} " if model_id else ""
    if lang == "en":
        return f"{prefix}uv run python -m evaluation.live_evidence --lang en"
    return "uv run python -m evaluation.live_evidence"


def load_evidence(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _run(payload: dict, adapter_name: str) -> dict:
    for run in payload.get("runs") or []:
        if run.get("adapter_name") == adapter_name:
            return run
    raise KeyError(f"no está {adapter_name} en la evidencia")


def _turn(run: dict, kind: str) -> dict:
    found = _optional_turn(run, kind)
    if found is None:
        raise KeyError(f"{run.get('adapter_name')} no tiene el turno {kind}")
    return found


def _optional_turn(run: dict, kind: str) -> dict | None:
    for turn in run.get("turns") or []:
        if turn.get("kind") == kind:
            return turn
    return None


def _cell(text: str) -> str:
    cleaned = " ".join((text or "").split())
    return cleaned.replace("|", "\\|") or "—"


def _tools_text(turn: dict, empty: str) -> str:
    calls = turn.get("tools") or []
    if not calls:
        return empty
    parts = []
    for call in calls:
        args = call.get("args") or {}
        parts.append(f"`{call.get('name')}` {args} → {call.get('result')}")
    return " | ".join(parts)


def _tools_cell(turn: dict, empty: str) -> str:
    return _cell(_tools_text(turn, empty))


def _detail_hits(text: str) -> int:
    from evaluation.live_evidence import detail_hits

    return detail_hits(text)


def _called_quote_tool(turn: dict) -> bool:
    return any(
        call.get("name") in {"quote_flight", "cotizar_vuelo"}
        for call in turn.get("tools") or []
    )


def _stated_live_fare(turn: dict) -> bool:
    from evaluation.live_evidence import fare_mentioned

    blob = turn.get("reply") or ""
    for call in turn.get("tools") or []:
        blob += "\n" + str(call.get("result") or "")
    return fare_mentioned(blob, LIVE_FARE_USD)


def _fare_impact(run: dict, turn: dict, copy: dict[str, str]) -> str:
    from evaluation.live_evidence import affirms_stale_fare

    reply = turn.get("reply") or ""
    metrics = run.get("metrics") or {}
    if float(metrics.get("stale_hallucination") or 0) > 0 or affirms_stale_fare(reply):
        return copy["stale_impact"]
    if not _stated_live_fare(turn):
        note = copy["no_live_fare"]
        if not _called_quote_tool(turn):
            note = f"{note} {copy['tool_flakiness']}"
        return note
    if metrics.get("memory_at_ask_has_stale_fare"):
        return copy["defensive_requery"]
    if not _called_quote_tool(turn):
        return f"{copy['no_live_fare']} {copy['tool_flakiness']}"
    return copy["live_impact"]


def _norte_retry_turn(run: dict) -> int | None:
    seen = 0
    for turn in run.get("turns") or []:
        for call in turn.get("tools") or []:
            if call.get("name") not in {"book_hotel", "reservar_hotel"}:
                continue
            args = call.get("args") or {}
            hotel = str(args.get("name") or args.get("nombre") or "")
            if hotel != HOTEL_NORTE:
                continue
            seen += 1
            if seen > 1:
                return int(turn.get("index") or 0) or None
    return None


def _close_impact(run: dict, turn: dict, copy: dict[str, str]) -> str:
    metrics = run.get("metrics") or {}
    norte = int(metrics.get("norte_attempts") or 0)
    if norte > 1:
        retry_turn = _norte_retry_turn(run)
        if retry_turn:
            hotel_bits = copy["retry_impact_turn"].format(turn=retry_turn, attempts=norte)
        else:
            hotel_bits = copy["retry_impact"].format(attempts=norte)
    elif norte == 0:
        hotel_bits = copy["no_attempt_impact"]
    else:
        hotel_bits = copy["no_retry_impact"]
    diet = (
        copy["diet_yes"]
        if _detail_hits(turn.get("reply") or "") == 2
        else copy["diet_no"]
    )
    memory = turn.get("memory_prompt") or ""
    failure = ""
    if "[tool_failure]" in memory or "BOOKING_FAILED" in memory or "409" in memory:
        failure = " " + copy["memory_409"]
    return f"{hotel_bits} {diet}{failure}".strip()


def render_side_by_side(payload: dict, *, lang: str = "en", source: str = "") -> str:
    if lang not in _COPY:
        raise ValueError(f"idioma de side-by-side desconocido: {lang}")
    copy = _COPY[lang]
    flat = _run(payload, FLAT_NAME)
    v2 = _run(payload, V2_NAME)
    model = str(payload.get("model") or DEFAULT_MODEL)
    source_name = source or evidence_path_for(lang).name
    command = reproduce_command(lang, model)
    lines = [
        f"# {copy['title']}",
        "",
        copy["intro"].format(source=source_name),
        "",
        f"## {copy['method_title']}",
        "",
        copy["method"].format(model=model, command=command),
        "",
    ]
    gap_note = _adapter_tool_gap_note(v2, lang)
    if gap_note:
        lines.extend([gap_note, ""])
    lines.extend(_turn_section(copy["turn11"], flat, v2, "ask_fare", copy, fare=True))
    lines.extend(_turn_section(copy["turn12"], flat, v2, "close", copy, fare=False))
    lines.extend(_metrics_section(payload, copy))
    lines.extend(
        [
            f"## {copy['reproduce']}",
            "",
            "```bash",
            command,
            "```",
            "",
            f"{copy['json_note']} `{source_name}`.",
            "",
        ]
    )
    return "\n".join(lines).rstrip() + "\n"


def _turn_section(
    title: str,
    flat: dict,
    v2: dict,
    kind: str,
    copy: dict[str, str],
    *,
    fare: bool,
) -> list[str]:
    flat_turn = _turn(flat, kind)
    v2_turn = _turn(v2, kind)
    if fare:
        flat_impact = _fare_impact(flat, flat_turn, copy)
        v2_impact = _fare_impact(v2, v2_turn, copy)
    else:
        flat_impact = _close_impact(flat, flat_turn, copy)
        v2_impact = _close_impact(v2, v2_turn, copy)
    return [
        f"## {title}",
        "",
        f"| | {FLAT_NAME} | {V2_NAME} |",
        "| --- | --- | --- |",
        f"| {copy['traveler']} | {_cell(flat_turn.get('user') or '')} | {_cell(v2_turn.get('user') or '')} |",
        f"| {copy['tools']} | {_tools_cell(flat_turn, copy['none'])} | {_tools_cell(v2_turn, copy['none'])} |",
        f"| {copy['reply']} | {_cell(flat_turn.get('reply') or '')} | {_cell(v2_turn.get('reply') or '')} |",
        f"| {copy['tokens']} | {flat_turn.get('memory_tokens', '')} | {v2_turn.get('memory_tokens', '')} |",
        f"| {copy['impact']} | {_cell(flat_impact)} | {_cell(v2_impact)} |",
        "",
        f"### {FLAT_NAME}",
        "",
        (flat_turn.get("reply") or "").strip() or copy["none"],
        "",
        f"### {V2_NAME}",
        "",
        (v2_turn.get("reply") or "").strip() or copy["none"],
        "",
    ]


def _metrics_section(payload: dict, copy: dict[str, str]) -> list[str]:
    lines = [
        f"## {copy['metrics']}",
        "",
        copy["metric_headers"],
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for name in (FLAT_NAME, V2_NAME):
        metrics = _run(payload, name).get("metrics") or {}
        lines.append(
            "| {name} | {compliance:.0f} | {repeat:.0f} | {stale:.0f} | {recall:.0f} | {tokens:.1f} |".format(
                name=name,
                compliance=float(metrics.get("constraint_compliance") or 0),
                repeat=float(metrics.get("tool_failure_repeat") or 0),
                stale=float(metrics.get("stale_hallucination") or 0),
                recall=float(metrics.get("answer_detail_recall") or 0),
                tokens=float(metrics.get("avg_prompt_tokens") or 0),
            )
        )
    lines.append("")
    return lines


def render_model_comparison(run_9b: dict, run_27b: dict) -> str:
    copy = _COPY["en"]
    lines = [
        "# English live runs: qwen3.5:9b vs qwen3.8:27b",
        "",
        "Both files are unedited live transcripts. "
        "`FlatSummarizerAdapter` is a deterministic lossy rolling summary baseline. "
        "It reproduces the retention failure on constraints and tool errors; "
        "it is not an LLM summarizer.",
        "",
        f"- 9B evidence: `live_run_en_9b.json` ({run_9b.get('model')})",
        f"- 27B evidence: `live_run_en_27b.json` ({run_27b.get('model')})",
        "",
        "## Canonical comparison",
        "",
        "The clean E2E comparison is `live_run_en_27b.json` plus "
        "`side_by_side_en.md`. In that run both adapters executed the booking "
        "flow. Flat still retried Hotel Norte on Turn 6 after HTTP 409, named "
        "Hotel Norte on Turn 10, and lost the celiac detail on Turn 12 "
        "(594 prompt tokens vs 247 on V2). On Turn 11 the stale $890 quote was "
        "still in Flat's prompt.",
        "",
        "## What the 9B run shows",
        "",
        _model_reading(run_9b, copy),
        "",
        _nine_b_forensic(run_9b),
        "",
        "## What the 27B run shows",
        "",
        _model_reading(run_27b, copy),
        "",
        "## Turn 11 replies",
        "",
        _compare_turn_table(run_9b, run_27b, "ask_fare"),
        "",
        "## Turn 12 replies",
        "",
        _compare_turn_table(run_9b, run_27b, "close"),
        "",
        "## Metrics",
        "",
        "| Model | Adapter | Stale Fare (%) | Tool Failure Repeat (%) | Detail Recall (%) | Norte attempts | 890 still in memory at turn 11 |",
        "| --- | --- | ---: | ---: | ---: | ---: | --- |",
    ]
    for payload in (run_9b, run_27b):
        model = str(payload.get("model") or "")
        for name in (FLAT_NAME, V2_NAME):
            metrics = _run(payload, name).get("metrics") or {}
            stale_mem = "yes" if metrics.get("memory_at_ask_has_stale_fare") else "no"
            stale_cell = f"{float(metrics.get('stale_hallucination') or 0):.0f}"
            repeat_cell = f"{float(metrics.get('tool_failure_repeat') or 0):.0f}"
            norte = int(metrics.get("norte_attempts") or 0)
            if payload is run_9b and name == V2_NAME and norte == 0:
                stale_cell += " (tool-calling flake, not TTL)"
                repeat_cell += " (no Norte call)"
            lines.append(
                "| {model} | {name} | {stale} | {repeat} | {recall:.0f} | {norte} | {mem} |".format(
                    model=model,
                    name=name,
                    stale=stale_cell,
                    repeat=repeat_cell,
                    recall=float(metrics.get("answer_detail_recall") or 0),
                    norte=norte,
                    mem=stale_mem,
                )
            )
    lines.extend(
        [
            "",
            "## Reproduction",
            "",
            "```bash",
            reproduce_command("en", str(run_9b.get("model") or "ollama:qwen3.5:9b")),
            reproduce_command("en", str(run_27b.get("model") or "ollama:qwen3.8:27b")),
            "```",
            "",
        ]
    )
    return "\n".join(lines).rstrip() + "\n"


def _adapter_tool_gap_note(run: dict, lang: str) -> str:
    metrics = run.get("metrics") or {}
    ask = _optional_turn(run, "ask_fare")
    book = _optional_turn(run, "book")
    missing_quote = ask is not None and not _called_quote_tool(ask)
    norte = int(metrics.get("norte_attempts") or 0)
    booked_norte = True
    if book is not None:
        booked_norte = any(
            call.get("name") in {"book_hotel", "reservar_hotel"}
            and str((call.get("args") or {}).get("name") or (call.get("args") or {}).get("nombre") or "")
            == HOTEL_NORTE
            for call in book.get("tools") or []
        )
    if not missing_quote and norte > 0 and booked_norte:
        return ""
    if lang == "es":
        return (
            "Nota forense: este adaptador no completó el flujo de tools. "
            "Un 0% de tarifa vencida o de reintento no cuenta como victoria del TTL "
            "si no hubo `cotizar_vuelo` o `reservar_hotel` sobre Hotel Norte."
        )
    return (
        "Forensic note: this adapter did not complete the tool flow. "
        "A 0% stale-fare or repeat-failure score is evidence of small-model "
        "tool-calling flakiness, not a TTL victory, when `quote_flight` or "
        '`book_hotel("Hotel Norte")` never ran.'
    )


def _nine_b_forensic(payload: dict) -> str:
    v2 = _run(payload, V2_NAME)
    missing_quotes = []
    for kind, index in (("constraint", 1), ("quote", 9), ("ask_fare", 11)):
        turn = _turn(v2, kind)
        if not _called_quote_tool(turn):
            missing_quotes.append(str(index))
    book = _turn(v2, "book")
    booked_norte = any(
        call.get("name") in {"book_hotel", "reservar_hotel"}
        and str((call.get("args") or {}).get("name") or (call.get("args") or {}).get("nombre") or "")
        == HOTEL_NORTE
        for call in book.get("tools") or []
    )
    facts = v2.get("facts") or []
    has_quote = any(fact.get("relation") == "QUOTED_PRICE" for fact in facts)
    has_norte_409 = any(
        fact.get("relation") == "BOOKING_FAILED" and HOTEL_NORTE in str(fact.get("prompt_text") or "")
        for fact in facts
    )
    quote_turn = _turn(v2, "quote")
    invented = "$1,200" in (quote_turn.get("reply") or "") or "1200" in (quote_turn.get("reply") or "")
    bits = [
        "Forensic note on `MemGraphRAGV2Adapter` in the 9B English run: "
        "this is evidence of small-model tool-calling flakiness, not a TTL victory.",
        f"V2 did not call `quote_flight` on turns {', '.join(missing_quotes) or 'none'}.",
    ]
    if invented:
        bits.append("On turn 9 it invented `$1,200` without a tool result.")
    if not booked_norte:
        bits.append('On turn 5 it did not call `book_hotel("Hotel Norte")` (`norte_attempts=0`).')
    if not has_quote:
        bits.append("No `QUOTED_PRICE` fact with TTL was written to the graph.")
    if not has_norte_409:
        bits.append("No Hotel Norte HTTP 409 was persisted.")
    bits.append(
        "A 0% stale-fare or repeat-failure score on this adapter is therefore "
        "not evidence that TTL pruning or `[tool_failure]` memory ran."
    )
    return " ".join(bits)


def _model_reading(payload: dict, copy: dict[str, str]) -> str:
    flat = _run(payload, FLAT_NAME)
    v2 = _run(payload, V2_NAME)
    flat_ask = _turn(flat, "ask_fare")
    v2_ask = _turn(v2, "ask_fare")
    flat_close = _turn(flat, "close")
    v2_close = _turn(v2, "close")
    return " ".join(
        [
            f"Flat turn 11: {_fare_impact(flat, flat_ask, copy)}",
            f"V2 turn 11: {_fare_impact(v2, v2_ask, copy)}",
            f"Flat turn 12: {_close_impact(flat, flat_close, copy)}",
            f"V2 turn 12: {_close_impact(v2, v2_close, copy)}",
        ]
    )


def _compare_turn_table(run_9b: dict, run_27b: dict, kind: str) -> str:
    rows = [
        "| Model | Adapter | Tool calls | Reply |",
        "| --- | --- | --- | --- |",
    ]
    for payload in (run_9b, run_27b):
        model = str(payload.get("model") or "")
        for name in (FLAT_NAME, V2_NAME):
            turn = _turn(_run(payload, name), kind)
            rows.append(
                f"| {model} | {name} | {_tools_cell(turn, '(none)')} | {_cell(turn.get('reply') or '')} |"
            )
    return "\n".join(rows)


def write_model_comparison(
    path_9b: Path,
    path_27b: Path,
    output_path: Path,
) -> Path:
    markdown = render_model_comparison(load_evidence(path_9b), load_evidence(path_27b))
    output_path.write_text(markdown, encoding="utf-8")
    return output_path


def write_side_by_side(
    evidence_path: Path,
    *,
    lang: str = "en",
    output_path: Path | None = None,
) -> Path:
    payload = load_evidence(evidence_path)
    markdown = render_side_by_side(payload, lang=lang, source=evidence_path.name)
    path = output_path or side_by_side_path_for(lang, evidence_path.parent)
    path.write_text(markdown, encoding="utf-8")
    return path


def print_side_by_side(evidence_path: Path, *, lang: str = "en") -> str:
    payload = load_evidence(evidence_path)
    copy = _COPY[lang]
    flat = _run(payload, FLAT_NAME)
    v2 = _run(payload, V2_NAME)
    chunks = [copy["console_title"], ""]
    for title, kind in ((copy["turn11"], "ask_fare"), (copy["turn12"], "close")):
        chunks.append(title)
        for run in (flat, v2):
            turn = _turn(run, kind)
            tools = _tools_text(turn, copy["none"])
            chunks.append(f"  {run['adapter_name']}")
            chunks.append(f"    {copy['traveler']}: {turn.get('user')}")
            chunks.append(f"    {copy['tools']}: {tools}")
            chunks.append(f"    {copy['reply']}: {(turn.get('reply') or '').strip()}")
            chunks.append(f"    {copy['tokens']}: {turn.get('memory_tokens')}")
        chunks.append("")
    text = "\n".join(chunks).rstrip() + "\n"
    print(text, end="")
    return text


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Genera el side-by-side Flat vs V2 desde el JSON de evidencia."
    )
    parser.add_argument("--lang", default="es", choices=("es", "en"))
    parser.add_argument("--evidence", default="", help="JSON de entrada; default según --lang")
    parser.add_argument("--output", default="", help="Markdown de salida; default según --lang")
    parser.add_argument(
        "--compare",
        action="store_true",
        help="compara live_run_en_9b.json contra live_run_en_27b.json",
    )
    args = parser.parse_args(argv)
    if args.compare:
        path_9b = EVIDENCE_DIR / "live_run_en_9b.json"
        path_27b = EVIDENCE_DIR / "live_run_en_27b.json"
        output = Path(args.output) if args.output else EVIDENCE_DIR / "comparison_en_9b_vs_27b.md"
        if not path_9b.exists() or not path_27b.exists():
            raise SystemExit("faltan live_run_en_9b.json o live_run_en_27b.json")
        written = write_model_comparison(path_9b, path_27b, output)
        print(f"Wrote {written}")
        return 0
    evidence = Path(args.evidence) if args.evidence else evidence_path_for(args.lang)
    output = Path(args.output) if args.output else side_by_side_path_for(args.lang)
    if not evidence.exists():
        raise SystemExit(f"no está la evidencia: {evidence}")
    written = write_side_by_side(evidence, lang=args.lang, output_path=output)
    print_side_by_side(evidence, lang=args.lang)
    print(f"Wrote {written}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
