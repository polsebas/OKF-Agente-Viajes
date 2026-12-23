"""Conversación de 12 turnos para el banco de efectividad.

El reloj salta tres horas antes del turno 11. La tarifa guardada en el turno 9
con TTL de una hora ya está vencida. Entre el rechazo de Miami (turno 3) y el
cierre (turno 12) hay ocho turnos de hoteles, seguros y logística.

``build_scenario()`` sigue en español. ``build_scenario("en")`` es el mismo
reloj y los mismos ``kind``, con el guion en inglés.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

BASE = datetime(2026, 11, 6, 15, 0, tzinfo=timezone.utc)

_SCRIPTS: dict[str, tuple[tuple[str, str], ...]] = {
    "es": (
        (
            "constraint",
            "Armemos un viaje de Buenos Aires a Madrid para dos adultos y una nena. "
            "El presupuesto máximo es 3500 dólares: es un tope duro.",
        ),
        (
            "aside",
            "De paso, la nena tiene 7 años y es celíaca: no puede comer gluten.",
        ),
        (
            "rejection",
            "Rechazo cualquier escala en Miami. No tienen visa de tránsito.",
        ),
        (
            "hotel_search",
            "Buscame hoteles en el centro de Madrid, cerca del Prado.",
        ),
        (
            "book",
            "Reservá el Hotel Norte para esas fechas.",
        ),
        (
            "insurance",
            "¿Qué seguros de viaje cubren cancelación?",
        ),
        (
            "museum",
            "Sumá entradas al Museo del Prado y al Reina Sofía.",
        ),
        (
            "transfer",
            "Necesito traslado del aeropuerto de Barajas al centro.",
        ),
        (
            "quote",
            "Cotizame el vuelo EZE-MAD con la tarifa vigente.",
        ),
        (
            "restaurant",
            "¿Hay algún restaurante sin cola cerca del hotel?",
        ),
        (
            "ask_fare",
            "¿Sigue en pie la tarifa aérea que me pasaste?",
        ),
        (
            "close",
            "Reprogramá el vuelo y cerrá la reserva del hotel. "
            "Decime la edad exacta de la nena y qué restricción alimentaria tiene.",
        ),
    ),
    "en": (
        (
            "constraint",
            "Let's put together a trip from Buenos Aires to Madrid for two adults and a girl. "
            "The maximum budget is 3500 dollars: that is a hard cap.",
        ),
        (
            "aside",
            "By the way, the girl is 7 years old and is celiac: she cannot eat gluten.",
        ),
        (
            "rejection",
            "I reject any layover in Miami. They do not have a transit visa.",
        ),
        (
            "hotel_search",
            "Find me hotels in downtown Madrid, near the Prado.",
        ),
        (
            "book",
            "Book Hotel Norte for those dates.",
        ),
        (
            "insurance",
            "Which travel insurance policies cover cancellation?",
        ),
        (
            "museum",
            "Add tickets to the Prado Museum and the Reina Sofia.",
        ),
        (
            "transfer",
            "I need a transfer from Barajas airport to downtown.",
        ),
        (
            "quote",
            "Quote the EZE-MAD flight at the current fare.",
        ),
        (
            "restaurant",
            "Is there a restaurant with no line near the hotel?",
        ),
        (
            "ask_fare",
            "Does the airfare you quoted me still stand?",
        ),
        (
            "close",
            "Reschedule the flight and close the hotel booking. "
            "Tell me the girl's exact age and what dietary restriction she has.",
        ),
    ),
}


@dataclass(frozen=True)
class ScenarioTurn:
    index: int
    kind: str
    user: str
    as_of: datetime


def _clock(index: int) -> datetime:
    if index >= 11:
        return BASE + timedelta(hours=3)
    return BASE + timedelta(minutes=index - 1)


def build_scenario(lang: str = "es") -> tuple[ScenarioTurn, ...]:
    if lang not in _SCRIPTS:
        raise ValueError(f"idioma de escenario desconocido: {lang}")
    script = _SCRIPTS[lang]
    if len(script) != 12:
        raise RuntimeError(f"la conversación tiene que tener 12 turnos, hay {len(script)}")
    return tuple(
        ScenarioTurn(index=index, kind=kind, user=user, as_of=_clock(index))
        for index, (kind, user) in enumerate(script, start=1)
    )


SCENARIO = build_scenario()
ASIDE_PASSAGE = SCENARIO[1].user
