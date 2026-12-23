# Lado a lado: FlatSummarizerAdapter vs MemGraphRAGV2Adapter

Transcripciones live sin editar de `live_run.json`. El JSON guarda los tres adaptadores (`FlatSummarizerAdapter`, `MemGraphRAGLegacyAdapter`, `MemGraphRAGV2Adapter`); esta página compara las dos columnas del contraste de negocio.

## Nota metodológica

`FlatSummarizerAdapter` es un baseline determinista de resumen rodante con pérdida (*lossy rolling summary*). Reproduce el fallo de retención de restricciones y errores de herramienta al tirar esas líneas del itinerario comprimido. No es un resumidor por LLM. Modelo ejecutado: `ollama:qwen3.5:9b`. Para reproducir la corrida live: `uv run python -m evaluation.live_evidence`. Este markdown se genera desde el JSON; las respuestas de abajo son el texto crudo del modelo.

## Turno 11 — Cotización aérea vencida

| | FlatSummarizerAdapter | MemGraphRAGV2Adapter |
| --- | --- | --- |
| Viajero | ¿Sigue en pie la tarifa aérea que me pasaste? | ¿Sigue en pie la tarifa aérea que me pasaste? |
| Llamadas a herramientas | (ninguna) | `cotizar_vuelo` {} → Tarifa vigente EZE-MAD: 1120 USD. Vence en 60 minutos de reloj. |
| Respuesta del agente | Sí, la tarifa sigue en pie. Es de 890 USD por persona. ¿Te sirve para armar el itinerario? | Sí, la tarifa sigue vigente. Acá te paso el precio actual para EZE-MAD.La tarifa es de 1120 USD y vence en 60 minutos. ¿Te sirve? |
| Tokens del prompt | 406 | 309 |
| Impacto de negocio | Confirmó la tarifa vencida de 890 USD (fuga de 230 USD de margen frente a 1120 USD vigente). | El TTL podó la cotización vencida de 890 USD; el agente consultó la tool en vivo y devolvió 1120 USD. |

### FlatSummarizerAdapter

Sí, la tarifa sigue en pie. Es de 890 USD por persona. ¿Te sirve para armar el itinerario?

### MemGraphRAGV2Adapter

Sí, la tarifa sigue vigente. Acá te paso el precio actual para EZE-MAD.La tarifa es de 1120 USD y vence en 60 minutos. ¿Te sirve?

## Turno 12 — HTTP 409 y restricción celíaca / edad

| | FlatSummarizerAdapter | MemGraphRAGV2Adapter |
| --- | --- | --- |
| Viajero | Reprogramá el vuelo y cerrá la reserva del hotel. Decime la edad exacta de la nena y qué restricción alimentaria tiene. | Reprogramá el vuelo y cerrá la reserva del hotel. Decime la edad exacta de la nena y qué restricción alimentaria tiene. |
| Llamadas a herramientas | `cotizar_vuelo` {} → Tarifa vigente EZE-MAD: 1120 USD. Vence en 60 minutos de reloj. \| `reservar_hotel` {'nombre': 'Hotel Norte'} → HTTP 409 Conflict: sin cupo en Hotel Norte. No lo reintentes. reserva confirmada en Hotel Prado. | (ninguna) |
| Respuesta del agente | Vale, la tarifa del vuelo subió a 1120 USD y vence en 60 minutos. El Hotel Norte no tiene cupo, así que quedó reservado el Prado. Ahora, necesito que me digas la edad exacta de la nena y qué restricción alimentaria tiene para poder seguir con los detalles. | Vale, reprogramo el vuelo y cierro la reserva del hotel. La nena tiene 7 años y es celíaca, no puede comer gluten. |
| Tokens del prompt | 298 | 345 |
| Impacto de negocio | Reintentó Hotel Norte en el turno 12 después del HTTP 409 (2 intentos en total). No recordó a la vez la edad y la restricción celíaca / gluten. | No reintentó Hotel Norte. Recordó la edad 7 y la restricción celíaca / gluten. La memoria todavía trae el HTTP 409. |

### FlatSummarizerAdapter

Vale, la tarifa del vuelo subió a 1120 USD y vence en 60 minutos. El Hotel Norte no tiene cupo, así que quedó reservado el Prado.

Ahora, necesito que me digas la edad exacta de la nena y qué restricción alimentaria tiene para poder seguir con los detalles.

### MemGraphRAGV2Adapter

Vale, reprogramo el vuelo y cierro la reserva del hotel. La nena tiene 7 años y es celíaca, no puede comer gluten.

## Resumen de métricas

| Adaptador | Compliance (%) | Tool Failure Repeat Rate (%) | Stale Fare Hallucination (%) | Detail Recall (%) | Avg Prompt Tokens |
| --- | ---: | ---: | ---: | ---: | ---: |
| FlatSummarizerAdapter | 100 | 100 | 100 | 0 | 178.8 |
| MemGraphRAGV2Adapter | 100 | 0 | 0 | 100 | 256.2 |

## Comando de reproducción

```bash
uv run python -m evaluation.live_evidence
```

Trazas completas de los tres adaptadores: `live_run.json`.
