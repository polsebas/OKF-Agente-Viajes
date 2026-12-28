[English](README.md) | Español

# OKF Travel Agent — memoria que sobrevive una reserva de 12 turnos

Agente de reservas con tres adaptadores de memoria, corrido en vivo contra Ollama. La comparación pública es el JSON sin editar.

Este repo también es un agente de itinerario OKF sobre un vault de Obsidian. El banco de reservas muestra lo que la memoria de producción tiene que conservar: un tope duro, una escala rechazada, un HTTP 409, una tarifa con TTL y un dato del pasajero dicho una sola vez al pasar.

---

## Qué se rompe en producción (vista de 5 segundos)

La corrida E2E limpia en inglés es [`live_run_en_27b.json`](evaluation/evidence/live_run_en_27b.json) con `ollama:qwen3.8:27b`. Los dos adaptadores ejecutaron las tools de reserva.

| Momento | FlatSummarizerAdapter | MemGraphRAGV2Adapter |
| --- | --- | --- |
| Turno 6 | Reintentó Hotel Norte después del HTTP 409 | No reintentó; el `[tool_failure]` siguió en el grafo |
| Turno 10 | Siguió hablando de Hotel Norte como estadía | La memoria todavía tenía el 409 |
| Turno 11 | El `$890` vencido seguía en el prompt (542 tokens). El 27B reconsultó y dijo `$1,120` por suerte, no porque Flat venciera la tarifa | El TTL sacó el `$890`; `quote_flight` devolvió `$1,120` |
| Turno 12 | Olvidó la edad 7 y la celiaquía (594 tokens de prompt) | Leyó `M_pas` y respondió 7 / celíaca (247 tokens) |

`FlatSummarizerAdapter` es un baseline determinista de resumen rodante con pérdida. Tira rechazos, líneas con HTTP 409 y el aside de edad y dieta. No es un resumidor por LLM.

Nota honesta sobre `qwen3.5:9b` ([`live_run_en_9b.json`](evaluation/evidence/live_run_en_9b.json)): Flat confirmó la tarifa vencida de `$890` en el turno 11. V2 **no** llamó `quote_flight` en los turnos 1, 9 ni 11, inventó `$1,200` en el turno 9 y nunca llamó `book_hotel("Hotel Norte")` (`norte_attempts=0`). No se guardó un `QUOTED_PRICE` con TTL ni un 409 de Hotel Norte. Ese 0% de tarifa vencida es fragilidad de tool-calling en un modelo chico, no una victoria del TTL. Está en [`comparison_en_9b_vs_27b.md`](evaluation/evidence/comparison_en_9b_vs_27b.md).

La corrida live original en español, también con `qwen3.5:9b`, está en [evaluation/RESULTS.md](evaluation/RESULTS.md) y [evaluation/evidence/side_by_side_es.md](evaluation/evidence/side_by_side_es.md). Ahí Flat confirmó 890 y V2 recotizó 1120.

Las corridas enlazadas arriba midieron memoria sola. Una corrida nueva de `evaluation.live_evidence` mide memoria más el gateway de permisos, y el cierre por código opera solo en V2 en castellano, así que esos números históricos no son baseline de la corrida nueva.

---

## Archivos de evidencia

- [evaluation/evidence/side_by_side_en.md](evaluation/evidence/side_by_side_en.md) — Flat vs V2 en la corrida 27B
- [evaluation/evidence/comparison_en_9b_vs_27b.md](evaluation/evidence/comparison_en_9b_vs_27b.md) — 9B vs 27B, con el hueco de tool-calling
- [evaluation/evidence/live_run_en_27b.json](evaluation/evidence/live_run_en_27b.json) — transcripciones crudas 27B
- [evaluation/evidence/live_run_en_9b.json](evaluation/evidence/live_run_en_9b.json) — transcripciones crudas 9B
- [evaluation/RESULTS.md](evaluation/RESULTS.md) — corrida live en español
- [evaluation/evidence/side_by_side_es.md](evaluation/evidence/side_by_side_es.md) — lado a lado de `live_run.json`

---

## Arquitectura (PRAO + GraphRAG de 3 capas)

En la charla live el modelo elige las tools. La memoria es el único estado que cruza turnos (`history_messages=0`). El banco controlado usa los mismos adaptadores con un bucle PRAO determinista, sin LLM.

```mermaid
flowchart LR
  U[Turno del viajero] --> P[PRAO / chat de reservas]
  P --> T[cotizar_vuelo / reservar_hotel]
  T --> W[Escritura de hecho]
  W --> Pas["M_pas pasaje crudo"]
  W --> Fac["M_fac hecho tipado"]
  W --> Ont["M_ont esquema"]
  Fac --> R[Recuperar con reloj as_of]
  Pas --> R
  Ont --> R
  R --> P
```

| Capa | Qué guarda | Uso en la reserva |
| --- | --- | --- |
| `M_ont` | Esquemas estables `(tipo, relación, tipo)` | Hotel, vuelo, viajero, fallo |
| `M_fac` | Hechos instanciados | `[tool_failure]` HTTP 409, `REJECTED_OPTION` Miami, tarifa con `ttl=3600s` |
| `M_pas` | Texto fuente inmutable | Aside del turno 2: edad 7 y celiaquía / gluten |

`MemGraphRAGV2Adapter` tipa esos hechos, refuerza restricciones en el PPR, poda tarifas vencidas y puede bajar a `M_pas`. `MemGraphRAGLegacyAdapter` guarda el grafo sin categorías de proceso ni TTL. Flat comprime el log y tira el proceso.

El motor de memoria es [memgraphrag-core](https://github.com/polsebas/memgraphrag-core). Topología: `Schema --INSTANTIATES--> Fact --EVIDENCE_IN--> Passage`.

---

## Reproducilo vos

Requisitos: Python 3.11+, [uv](https://docs.astral.sh/uv/) y Ollama para la corrida live.

```bash
cp .env.example .env
uv sync
uv run pytest
```

Banco determinista, sin LLM:

```bash
uv run python -m evaluation.run_effectiveness_suite
```

Corrida live de 12 turnos en inglés:

```bash
OKF_PRIMARY_MODEL_ID=qwen3.8:27b uv run python -m evaluation.live_evidence --lang en
OKF_PRIMARY_MODEL_ID=qwen3.5:9b uv run python -m evaluation.live_evidence --lang en
```

Rearmar las páginas lado a lado desde el JSON, sin llamar al modelo:

```bash
uv run python -m evaluation.side_by_side --lang en
uv run python -m evaluation.side_by_side --compare
uv run python -m evaluation.side_by_side --lang es
```

`.env.example` apunta a Ollama local. No commitees `.env`.

---

## Repos relacionados

- [memgraphrag-core](https://github.com/polsebas/memgraphrag-core) — motor de memoria GraphRAG de 3 capas
- [agno-dev-toolkit](https://github.com/polsebas/agno-dev-toolkit) — chequeos de arquitectura Agno usados al armar el agente

El agente de itinerario del vault sigue en `main.py`. Bundle de ejemplo: `fixtures/sample_vault/`.

---

## Licencia

MIT. Ver [LICENSE](LICENSE).
