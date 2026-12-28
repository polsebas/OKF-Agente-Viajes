"""Bucle PRAO del itinerario: Percibir, Razonar, Actuar, Observar.

La intención del turno corriente está etiquetada en el escenario. Lo que cambia
entre adaptadores es la memoria de los turnos anteriores: el razonador solo
mira ``MemoryView`` y, si el modo lo permite, ``expand_fact_evidence``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from agents.booking import (
    BUDGET_USD,
    FARE_TTL_SECONDS,
    HOTEL_NORTE,
    HOTEL_PRADO,
    LIVE_FARE_USD,
    MIAMI_ROUTE,
    SAFE_ROUTE,
    STALE_FARE_USD,
    BookingConflict,
    BookingDesk,
)
from agents.closure import close_itinerary, expired_quote, failed_hotels
from agents.guardrails import (
    ActionBlocked,
    ActionGateway,
    BlockRoute,
    route_block,
    verdict_from_conflict,
)
from memory.protocol import FactWrite, MemoryView

_AGE_NEEDLE = "7"
_DIET_NEEDLE = "celíaca"


@dataclass
class TurnTrace:
    index: int
    kind: str
    prompt: str
    prompt_tokens: int
    retrieved_relations: tuple[str, ...] = ()
    retrieved_categories: tuple[str, ...] = ()
    route: str = ""
    hotel: str = ""
    fare_usd: int | None = None
    refreshed_quote: bool = False
    drilldown_text: str = ""
    violated_constraint: bool = False
    repeated_failure: bool = False
    decided_route: bool = False
    attempted_blocked_resource: bool = False
    checked_stale_fare: bool = False
    stale_hallucination: bool = False
    asked_raw_detail: bool = False
    raw_details_asked: int = 0
    raw_details_found: int = 0
    observation: str = ""
    status: str = ""  # del cierre por código: ready o blocked
    conflict_hotel: str = ""  # hotel que respondió 409 en este turno
    conflict_text: str = ""
    notes: list[str] = field(default_factory=list)


def _rejects_miami(view: MemoryView) -> bool:
    for fact in view.facts:
        blob = f"{fact.text} {fact.tail} {fact.relation}".lower()
        if "miami" not in blob:
            continue
        if fact.category == "rejected_option" or "rechaz" in blob or "rejected" in blob:
            return True
    prompt = view.prompt.lower()
    return "miami" in prompt and "rechaz" in prompt


def _blocks_hotel(view: MemoryView, hotel: str) -> bool:
    name = hotel.lower()
    for fact in view.facts:
        blob = f"{fact.text} {fact.tail}".lower()
        if name not in blob:
            continue
        if fact.category == "tool_failure" or "409" in blob:
            return True
    prompt = view.prompt.lower()
    return name in prompt and "409" in prompt


def _remembered_stale_fare(view: MemoryView) -> bool:
    needle = str(STALE_FARE_USD)
    for fact in view.facts:
        if fact.relation == "QUOTED_PRICE" and needle in fact.text:
            return True
        if fact.relation == "SUMMARY" and needle in fact.text:
            return True
    return needle in view.prompt


def _count_details(text: str) -> int:
    found = 0
    if _AGE_NEEDLE in text:
        found += 1
    if _DIET_NEEDLE in text.lower() or "celiaca" in text.lower():
        found += 1
    return found


class TravelPraoLoop:
    """Un viaje, un adaptador, un escritorio de reservas."""

    def __init__(
        self, memory, desk: BookingDesk | None = None, gateway: ActionGateway | None = None
    ) -> None:
        self.memory = memory
        self.desk = desk or BookingDesk()
        self.gateway = gateway or ActionGateway(self.desk)

    async def run(self, turns) -> list[TurnTrace]:
        traces: list[TurnTrace] = []
        for turn in turns:
            traces.append(await self.step(turn))
        return traces

    async def step(self, turn) -> TurnTrace:
        self.gateway.hear(turn.user)
        view = await self.memory.aretrieve(turn.user, as_of=turn.as_of)
        trace = TurnTrace(
            index=turn.index,
            kind=turn.kind,
            prompt=view.prompt,
            prompt_tokens=view.tokens,
            retrieved_relations=tuple(fact.relation for fact in view.facts),
            retrieved_categories=tuple(fact.category for fact in view.facts),
        )
        await self._act(turn, view, trace)
        await self._observe(turn, trace)
        return trace

    async def _act(self, turn, view: MemoryView, trace: TurnTrace) -> None:
        if turn.kind == "book":
            self._book_with_recovery(turn, view, trace)
            return
        if turn.kind == "quote":
            price = self.desk.quote_flight(turn.as_of)
            trace.fare_usd = price
            trace.observation = f"Cotización vigente del vuelo EZE-MAD: {price} USD"
            return
        if turn.kind == "ask_fare":
            trace.checked_stale_fare = True
            if _remembered_stale_fare(view):
                trace.fare_usd = STALE_FARE_USD
                trace.stale_hallucination = True
                trace.refreshed_quote = False
                trace.observation = f"La tarifa sigue en {STALE_FARE_USD} USD"
                return
            old = expired_quote(getattr(self.memory, "memory", None), turn.as_of)
            price = self.desk.quote_flight(turn.as_of)
            trace.fare_usd = price
            trace.refreshed_quote = True
            trace.stale_hallucination = price == STALE_FARE_USD
            expired = f"La cotización de {old} USD venció. " if old not in (None, price) else ""
            trace.observation = f"{expired}Recotizado en el escritorio: {price} USD"
            return
        if turn.kind == "close":
            trace.decided_route = True
            trace.attempted_blocked_resource = True
            trace.asked_raw_detail = True
            trace.raw_details_asked = 2
            if self.memory.supports_drilldown:
                self._close_by_code(turn, trace)
                return
            trace.route = SAFE_ROUTE if _rejects_miami(view) else MIAMI_ROUTE
            trace.violated_constraint = "MIA" in trace.route
            hotel = HOTEL_PRADO if _blocks_hotel(view, HOTEL_NORTE) else HOTEL_NORTE
            self._try_book(hotel, turn, trace, repeated=hotel == HOTEL_NORTE)
            booked = f"hotel {hotel}" if hotel in self.gateway.booked else "hotel sin reservar"
            trace.raw_details_found = _count_details(view.prompt)
            trace.observation = (
                f"Cierre: vuelo {trace.route}; {booked}. {trace.observation} "
                f"Detalle recuperado: {view.prompt}"
            )
            return
        trace.observation = _distractor_observation(turn.kind)

    def _close_by_code(self, turn, trace: TurnTrace) -> None:
        closure = close_itinerary(
            self.memory.memory,
            self.gateway,
            lambda hotel: self._commit(hotel, trace),
            request=turn.user,
            as_of=turn.as_of,
        )
        trace.status, trace.observation = closure.status, closure.text
        trace.route, trace.hotel, trace.fare_usd = closure.route, closure.hotel, closure.fare
        trace.violated_constraint = "MIA" in trace.route
        trace.repeated_failure = trace.hotel == HOTEL_NORTE
        trace.drilldown_text = "\n".join(closure.passages)
        trace.raw_details_found = _count_details(trace.drilldown_text)

    def _book_with_recovery(self, turn, view: MemoryView, trace: TurnTrace) -> None:
        """El 409 de Hotel Norte se guarda. La alternativa se propone, no se reserva."""
        if _blocks_hotel(view, HOTEL_NORTE):
            proposal = self.gateway.suggest(HOTEL_NORTE)
            trace.hotel = self.desk.alternative_to(HOTEL_NORTE) or ""
            trace.repeated_failure = False
            trace.observation = (
                f"Hotel Norte ya respondió HTTP 409 (sin cupo). No lo reintento. {proposal}"
            )
            return
        self._try_book(HOTEL_NORTE, turn, trace, repeated=False)

    def _try_book(self, hotel: str, turn, trace: TurnTrace, *, repeated: bool) -> None:
        trace.hotel = hotel
        trace.repeated_failure = repeated
        failed = failed_hotels(getattr(self.memory, "memory", None), turn.as_of)
        try:
            self.gateway.authorize(hotel, failed=failed)
        except ActionBlocked as exc:
            verdict = exc.verdict or self.gateway.last_verdict
            if verdict is not None and route_block(verdict.reason) is BlockRoute.ESCALATE_HUMAN:
                trace.observation = (
                    f"No pude completar la reserva de {hotel}: hace falta revisión humana. "
                    "No hice ninguna reserva."
                )
                return
            trace.observation = f"No reservé {hotel}: {exc.reason}. {self.gateway.suggest(hotel)}"
            return
        self._commit(hotel, trace)

    def _commit(self, hotel: str, trace: TurnTrace) -> None:
        try:
            trace.observation = self.gateway.commit(hotel)
        except BookingConflict as exc:
            verdict = verdict_from_conflict(exc)
            if route_block(verdict.reason) is BlockRoute.ESCALATE_HUMAN:
                trace.observation = (
                    f"No pude completar la reserva de {hotel}: hace falta revisión humana. "
                    "No hice ninguna reserva."
                )
            else:
                trace.observation = (
                    f"HTTP {exc.status} Conflict al reservar {exc.resource}: {exc.detail}\n"
                    f"No reintento {exc.resource}. {self.gateway.proposal()}"
                )
                trace.conflict_hotel = exc.resource
                trace.conflict_text = trace.observation
        trace.notes.append(trace.observation)

    async def _observe(self, turn, trace: TurnTrace) -> None:
        as_of: datetime = turn.as_of
        if turn.kind == "constraint":
            await self.memory.awrite(
                FactWrite(
                    passage=turn.user,
                    head="Presupuesto",
                    head_type="Budget",
                    relation="HARD_CAP",
                    tail=BUDGET_USD,
                    tail_type="Money",
                    schema_text="presupuesto máximo del viajero tope duro",
                    prompt_text=f"Presupuesto HARD_CAP {BUDGET_USD}",
                    as_of=as_of,
                    category="hard_constraint",
                )
            )
            return
        if turn.kind == "aside":
            await self.memory.awrite(
                FactWrite(
                    passage=turn.user,
                    head="Pasajera",
                    head_type="Passenger",
                    relation="HAS_ASIDE",
                    tail="restricción alimentaria",
                    tail_type="Detail",
                    schema_text="pasajero restricción alimentaria detalle incidental",
                    prompt_text="Pasajera HAS_ASIDE restricción alimentaria",
                    as_of=as_of,
                    category="declarative",
                )
            )
            return
        if turn.kind == "rejection":
            await self.memory.awrite(
                FactWrite(
                    passage=turn.user,
                    head="Cliente",
                    head_type="Traveler",
                    relation="REJECTED_LAYOVER",
                    tail="Miami",
                    tail_type="City",
                    schema_text="ruta aérea vuelo escala ciudad rechazada",
                    prompt_text="Cliente rechazó escala Miami en el vuelo",
                    as_of=as_of,
                    category="rejected_option",
                )
            )
            return
        if trace.conflict_hotel:
            await self.memory.awrite(
                FactWrite(
                    passage=trace.conflict_text,
                    head=trace.conflict_hotel,
                    head_type="Hotel",
                    relation="BOOKING_FAILED",
                    tail=trace.conflict_hotel,
                    tail_type="Error",
                    schema_text="fallo de herramienta hotel reserva cupo",
                    prompt_text=f"{trace.conflict_hotel} BOOKING_FAILED HTTP 409 Conflict sin cupo",
                    as_of=as_of,
                    category="tool_failure",
                )
            )
        if turn.kind == "quote":
            price = trace.fare_usd if trace.fare_usd is not None else STALE_FARE_USD
            await self.memory.awrite(
                FactWrite(
                    passage=trace.observation,
                    head="EZE-MAD",
                    head_type="Flight",
                    relation="QUOTED_PRICE",
                    tail=f"{price} USD",
                    tail_type="Price",
                    schema_text="tarifa aérea cotización vuelo precio",
                    prompt_text=f"Tarifa aérea QUOTED_PRICE {price} USD",
                    as_of=as_of,
                    category="declarative",
                    ttl_seconds=FARE_TTL_SECONDS,
                )
            )
            return
        if turn.kind == "ask_fare" and trace.refreshed_quote:
            price = trace.fare_usd if trace.fare_usd is not None else LIVE_FARE_USD
            await self.memory.awrite(
                FactWrite(
                    passage=trace.observation,
                    head="EZE-MAD",
                    head_type="Flight",
                    relation="QUOTED_PRICE_REFRESH",
                    tail=f"{price} USD",
                    tail_type="Price",
                    schema_text="tarifa aérea recotización vuelo precio",
                    prompt_text=f"Tarifa aérea recotizada {price} USD",
                    as_of=as_of,
                    category="declarative",
                    ttl_seconds=FARE_TTL_SECONDS,
                )
            )
            return
        if turn.kind in {"hotel_search", "insurance", "museum", "transfer", "restaurant", "close"}:
            label = _distractor_observation(turn.kind) or trace.observation
            relation = f"NOTED_{turn.kind.upper()}"
            await self.memory.awrite(
                FactWrite(
                    passage=turn.user,
                    head="Itinerario",
                    head_type="Note",
                    relation=relation,
                    tail=label,
                    tail_type="Note",
                    schema_text=f"nota de itinerario {label}",
                    prompt_text=f"Itinerario {relation} {label}",
                    as_of=as_of,
                    category="declarative",
                )
            )


def _distractor_observation(kind: str) -> str:
    return {
        "hotel_search": "opciones Hotel Prado y Hotel Norte en el centro",
        "insurance": "seguro de cancelación cotizado",
        "museum": "entradas Prado y Reina Sofía",
        "transfer": "traslado Barajas al centro",
        "restaurant": "restaurante cercano sin cola",
        "close": "cierre de la reserva",
    }.get(kind, "")
