"""Cierre del itinerario por código: tres dependencias, un freno y un texto.

    vuelo ─────┐
    hotel ─────┼─> ¿falta algo o se contradice? ─ sí ─> ``blocked`` y una pregunta
    pasajero ──┘                                └ no ─> reservar lo aprobado y redactar

Lee M_fac y M_pas. El modelo no decide si se puede cerrar ni escribe el resultado. Cuenta
lo que dijo el viajero y lo que registró el código. Las notas del modelo no son evidencia:
la frase original ya está en M_pas, y un 409 anotado a nombre del viajero no lo invalida.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime

from memgraphrag_core.domain.models import FactCategory, GlobalMemoryState

from agents.booking import LAYOVER_CITY, BookingDesk
from agents.guardrails import (
    QUESTION,
    SENTENCE,
    ActionBlocked,
    ActionGateway,
    BlockReason,
    BlockRoute,
    BlockVerdict,
    Layer,
    fold,
    plain,
    route_block,
    rx,
)
from memory.protocol import BOOKING_FAILED

SETTLED = "SETTLED"  # el viajero eligió entre dos valores: head es el dato, tail el valor


@dataclass(frozen=True)
class Problem:
    branch: str  # flights, hotel o passenger
    reason: str
    question: str
    subject: str = ""  # el dato en disputa y sus valores
    options: tuple[str, ...] = ()
    verdict: BlockVerdict | None = None

    def choice(self, message: str) -> str:
        """El valor que elige la respuesta del viajero, si nombra uno solo."""
        said = plain(message)
        named = [value for value in self.options if re.search(rf"\b{plain(value)}\b", said)]
        return named[0] if len(named) == 1 else ""


@dataclass(frozen=True)
class Closure:
    status: str  # ready o blocked
    text: str
    request: str
    problems: tuple[Problem, ...] = ()
    route: str = ""
    fare: int | None = None
    hotel: str = ""
    booked: bool = False
    passages: tuple[str, ...] = ()  # M_pas que respalda los datos del menor
    verdict: BlockVerdict | None = None


def _verdict(reason: BlockReason, *evidence: str, note: str) -> BlockVerdict:
    return BlockVerdict(reason=reason, evidence=evidence, confidence=1.0, note=note)


# --- Qué está pidiendo el viajero ------------------------------------------------------------

_CLOSES = rx(
    r"(?<!\bno )(?<!antes de )\b(?:(?:cerr|cierr)(?:[ae]|as|ar|emos|amos)(?:me|nos|lo|la|melo)?"
    r"|finali[cz]\w+|termin(?:[ae]|ar|emos|amos)(?:lo|la)?)\b"
    r"(?=.*\b(?:reserva|viaje|itinerario|hotel|todo|esto|paquete)\b)"
    r"|(?<!\bno )\b(?:cerremos|cerralo|cierralo)\b|\btodo cerrado\b"
)
_ASKS_FARE = rx(r"tarifa|cotizacion|\b(?:precio|valor)\b.*\b(?:vuelo|pasaje|aereo)")
_STANDS = rx(
    r"\bsigue (?:en pie|vigente|igual|siendo|valid|en \d)|\bse mantiene|\bno cambio"
    r"|\bla misma tarifa|^\W*(?:ok|si)\b"
)


def wants_to_close(message: str) -> bool:
    """Un pedido de cierre. No lo es "¿a qué hora cierra el hotel?"; "¿cerramos el viaje?", sí."""
    ours = rx(r"cerr(?:ar|as|amos|emos)\b")
    text = QUESTION.sub(lambda m: m.group() if ours.search(m.group()) else " ", fold(message))
    return _CLOSES.search(text) is not None


def asks_fare(message: str) -> bool:
    return _ASKS_FARE.search(fold(message)) is not None


def honest_fare(text: str, old: int, new: int) -> str:
    """El precio cambió: saca las frases que lo niegan y arranca por avisarlo."""
    kept = "".join(s for s in SENTENCE.findall(text) if not _STANDS.search(fold(s)))
    if str(old) in kept and str(new) in kept:
        return kept.strip()  # el modelo ya lo avisó
    return f"La cotización de {old} USD venció: la tarifa ahora es {new} USD. {kept}".strip()


# --- Lo que hay en la memoria ------------------------------------------------------------------

_TRAVELER = re.compile(r"SAID|HAS_ASIDE|HARD_CAP|REJECTED_LAYOVER|NOTED_\w+")
_KID = r"(?:nen[ea]s?|nin[oa]s?|hij[oa]s?|beb[ea]s?|niet[oa]s?|sobrin[oa]s?)"
_KIDS = rx(
    r"(?<!sin )\b(?:", _KID, r"|menor(?:es)? de edad|(?:una?|los|las|mis?|dos|tres) chic[oa]s?)\b"
)
_AGE = rx(
    r"(?:\b(?:la|el|mi|su|nuestr[oa])\s+)?(?:\b(?P<who>(?!que\b)[a-z]+)(?:\s+(?:en realidad|ya))?\s*)?"
    r"(?:\b(?P<link>tiene|cumple|cumplio|de)\s+|\()(?P<years>\d{1,3})\s+an(?:os?|itos?)\b\)?"
)
_DIET = rx(
    r"celiac|gluten|alergi|intoleran|lactosa|vegetarian|vegan|kosher|halal|diabet"
    r"|\bno (?:puede )?com(?:e|er|en)\b|\bcomen? de todo"
    r"|\b(?:sin|ninguna|no tienen?) (?:ninguna )?restricci"
)
_DIET_BREAK = rx(r"[.!\n]+|,\s+|\s+y\s+")


@dataclass
class _Trip:
    """Los datos del viaje, ya leídos y sin interpretar conflictos."""

    said: list[str]
    settled: dict[str, str]
    fares: list[int]
    expired: int | None  # la última cotización vencida
    routes: list[str]
    avoided: list[str]
    ages: dict[str, dict[str, str]] = field(default_factory=dict)  # persona -> edad -> frase
    diets: list[str] = field(default_factory=list)
    minors: bool = False  # viaja un menor: su edad y su dieta son obligatorias
    passages: dict[str, None] = field(default_factory=dict)


def failed_hotels(memory: GlobalMemoryState | None, as_of: datetime) -> list[str]:
    """Hoteles con 409 vigente. Solo los que registró el código, con el hotel como sujeto."""
    facts = memory.facts.values() if memory else ()
    return [f.head_entity for f in facts if f.relation == BOOKING_FAILED and not f.is_suppressed(as_of)]


def _fares(memory: GlobalMemoryState, as_of: datetime) -> tuple[list[int], int | None]:
    """Las tarifas vigentes y la última que venció."""
    quotes = [f for f in memory.facts.values() if f.relation.startswith("QUOTED_PRICE")]
    quotes.sort(key=lambda fact: fact.created_at)
    live = {int(f.tail_entity.split()[0]): None for f in quotes if not f.is_suppressed(as_of)}
    expired = [int(f.tail_entity.split()[0]) for f in quotes if f.is_expired(as_of)]
    return list(live), expired[-1] if expired else None


def expired_quote(memory: GlobalMemoryState | None, as_of: datetime) -> int | None:
    """Precio de la última cotización, si venció y no hay otra vigente."""
    live, expired = _fares(memory, as_of) if memory else ([], None)
    return None if live else expired


def _read(memory: GlobalMemoryState, desk: BookingDesk, as_of: datetime) -> _Trip:
    active = [fact for fact in memory.facts.values() if not fact.is_suppressed(as_of)]
    # Solo lo que dijo el viajero, textual. Una página web guardada no entra.
    said = [
        unicodedata.normalize("NFC", memory.get_raw_passage(fact.source_passage_id).text)
        for fact in active
        if _TRAVELER.fullmatch(fact.relation)
    ]
    choices = sorted((f for f in active if f.relation == SETTLED), key=lambda f: f.created_at)
    settled = {fact.head_entity: fact.tail_entity for fact in choices}
    fares, expired = _fares(memory, as_of)
    if settled.get("tarifa") in map(str, fares):
        fares = [int(settled["tarifa"])]
    noted = [f.tail_entity for f in active if f.category is FactCategory.REJECTED_OPTION]
    talk = " . ".join(map(plain, [*said, *(f"rechazo {text}" for text in noted)]))
    layovers = {route: route.split("-")[1:-1] for route in desk.routes}
    codes = {code for codes in layovers.values() for code in codes}
    rejected = {code for code in codes if _rejects(talk, code)}
    rejected -= {code for code in codes if LAYOVER_CITY.get(code, code) == settled.get("escala")}
    routes = [route for route, codes in layovers.items() if not rejected & set(codes)]
    trip = _Trip(said, settled, fares, expired, routes, [LAYOVER_CITY.get(c, c) for c in sorted(rejected)])
    _read_minors(trip)
    return trip


def _rejects(talk: str, code: str) -> bool:
    """¿Descartó esa escala, por ciudad o por código? "Miami no", "ni Miami", "evitemos MIA"."""
    city = rf"(?:{plain(LAYOVER_CITY.get(code, code))}|{code.lower()})\b"
    no = r"\b(?:no|ni|sin|nada de)(?: (?!molest|import|conoc)\w+){0,4} "
    return re.search(rf"{no}{city}|\b(?:evit|rechaz)[^.!]*\b{city}|\b{city} no\b", talk) is not None


def _read_minors(trip: _Trip) -> None:
    """Edad y dieta de los menores, citadas. Preguntar no es afirmar: las preguntas se tapan."""
    kids, grown, known = False, False, set()
    for text in trip.said:
        statement = QUESTION.sub(lambda match: " " * len(match.group()), text)
        flat = fold(statement)
        kids = kids or _KIDS.search(flat) is not None
        for match in _AGE.finditer(flat):
            who, years = match["who"] or "", int(match["years"])
            kid = rx(_KID).fullmatch(who) is not None
            named = who[:1].isupper() and not kid
            grown = grown or (years >= 18 and (kid or not who))
            if years >= 18 or not (kid or named or (match["link"] != "de" and (kids or not who))):
                continue  # un adulto, o "un hotel de 10 años"
            # Un nombre propio es una persona; "nena" e "hija" son la misma.
            person = ("f" if who.lower().endswith("a") else "m") if kid else plain(who)
            phrase = text[match.start() : match.end()].strip()
            trip.ages.setdefault(person, {}).setdefault(str(years), phrase)
            trip.passages[text] = None
        for piece in _DIET_BREAK.split(statement):
            keywords = {match.group().lower() for match in _DIET.finditer(fold(piece))}
            if keywords - known:
                known |= keywords
                trip.diets.append(piece.strip(" ,"))
                trip.passages[text] = None
    unnamed = trip.ages.pop("", {})
    if kids and unnamed and len(trip.ages) <= 1:  # "Tiene 7 años": vale para el único menor nombrado
        trip.ages.setdefault(next(iter(trip.ages), "m"), {}).update(unnamed)
    trip.minors = bool(trip.ages) or (kids and not grown)


# --- Pedidos sin herramienta -----------------------------------------------------------------------

_NO_TOOL = rx(
    r"\b(?:reprogram|contrat|alquil|emit|compr|gestion|tramit|cancel(?!aci)|traslado|transfer|taxi"
    r"|remis|seguro|excursi|restaurante|asiento|equipaje|valija|silla de ruedas|cuna\b|avisa(?:le|les)\b"
    r"|(?:entradas?|tickets?|tours?|mesa|auto|coche|mail|whatsapp)\b"
    r"|cambi\w* (?:el |la |mi )?(?:vuelo|fecha|pasaje))"
)
_NOT_AN_ASK = rx(
    r"^\W*(?:que|cual(?:es)?|cuant[oa]s?|cuando|donde|como|hay|el|la|los|las|una?|mis?|nuestr[oa]s?"
    r"|no|ya|sin|con|en|de|para|somos|viajamos|tenemos)\b"
)
_ASK_BREAK = rx(
    r"[.;!?¿\n]+|,\s+|\s+y\s+(?=(?:cerr|c[ií]err|res[eé]rv|conf[ií]rm|cotiz|dec|busc|termin|final))"
)


def undone_requests(messages: Iterable[str]) -> list[str]:
    """Lo que el viajero pidió y ninguna herramienta puede hacer, con sus palabras."""
    found: dict[str, str] = {}
    for message in messages:
        for piece in _ASK_BREAK.split(message):
            ask = re.sub(r"^\W*(?:y|ah)\s+", "", piece, flags=re.IGNORECASE).strip()
            if _NO_TOOL.search(fold(ask)) and not _NOT_AN_ASK.search(fold(ask)):
                found.setdefault(plain(ask), ask)
    return list(found.values())


# --- Freno y cierre ----------------------------------------------------------------------------------


def find_problems(
    memory: GlobalMemoryState, gateway: ActionGateway, as_of: datetime
) -> tuple[Problem, ...]:
    """Lo que impide cerrar: datos obligatorios que faltan o que se contradicen."""
    return _problems(_read(memory, gateway.desk, as_of), gateway)


def _problems(trip: _Trip, gateway: ActionGateway) -> tuple[Problem, ...]:
    found, desk = [], gateway.desk
    if len(trip.fares) > 1:
        prices = tuple(map(str, sorted(trip.fares)))
        reason = f"hay tarifas vigentes distintas: {' y '.join(f'{price} USD' for price in prices)}"
        found.append(
            Problem(
                "flights",
                reason,
                "¿Cuál tomo?",
                "tarifa",
                prices,
                _verdict(
                    BlockReason.CONTRADICTORY_INPUT,
                    "branch:flights",
                    "field:tarifa",
                    *(f"fare:{price}" for price in prices),
                    note=reason,
                ),
            )
        )
    elif not trip.fares:
        expired = f"la cotización de {trip.expired} USD venció"
        reason = expired if trip.expired else "no hay una tarifa cotizada"
        evidence = ("branch:flights", "field:tarifa")
        if trip.expired:
            evidence += (f"expired_fare:{trip.expired}",)
        found.append(
            Problem(
                "flights",
                reason,
                "¿La cotizo ahora?",
                verdict=_verdict(BlockReason.MISSING_INPUT, *evidence, note=reason),
            )
        )
    if not trip.routes:
        reason = "todas las rutas pasan por una escala que rechazaste"
        ask = f"¿Aceptás alguna? Hay por {' o por '.join(trip.avoided)}."
        found.append(
            Problem(
                "flights",
                reason,
                ask,
                "escala",
                tuple(trip.avoided),
                _verdict(
                    BlockReason.CONTRADICTORY_INPUT,
                    "branch:flights",
                    "field:escala",
                    *(f"rejected:{city}" for city in trip.avoided),
                    note=reason,
                ),
            )
        )
    if not gateway.booked and not gateway.policy.offer:
        rooms = tuple(hotel for hotel in desk.inventory if desk.has_room(hotel))
        ask = f"¿Cuál reservo? Con cupo: {', '.join(rooms)}." if rooms else "¿Qué hotel pruebo?"
        found.append(
            Problem(
                "hotel",
                "no hay un hotel elegido",
                ask,
                "hotel",
                rooms,
                _verdict(
                    BlockReason.MISSING_INPUT,
                    "branch:hotel",
                    "field:hotel",
                    note="no hay un hotel elegido",
                ),
            )
        )
    for person, ages in trip.ages.items():
        if len(ages) > 1 and trip.settled.get(f"edad {person}") not in ages:
            reason = f"figuran edades distintas: {' y '.join(f'«{phrase}»' for phrase in ages.values())}"
            ask = "¿Cuál es la correcta?"
            found.append(
                Problem(
                    "passenger",
                    reason,
                    ask,
                    f"edad {person}",
                    tuple(ages),
                    _verdict(
                        BlockReason.CONTRADICTORY_INPUT,
                        "branch:passenger",
                        f"field:edad {person}",
                        *(f"age:{years}" for years in ages),
                        note=reason,
                    ),
                )
            )
    needed = {"la edad": trip.ages, "la restricción alimentaria": trip.diets}
    missing = [name for name, value in needed.items() if trip.minors and not value]
    if missing:
        ask = "¿Me pasás lo que falta?"
        if not trip.ages:
            ask += " La edad, en años y con números."
        if not trip.diets:
            ask += " Si come de todo, decime «sin restricciones»."
        reason = f"falta {' y '.join(missing)} del menor"
        found.append(
            Problem(
                "passenger",
                reason,
                ask,
                verdict=_verdict(
                    BlockReason.MISSING_INPUT,
                    "branch:passenger",
                    *(f"field:{name}" for name in missing),
                    note=reason,
                ),
            )
        )
    return tuple(found)


def close_itinerary(
    memory: GlobalMemoryState,
    gateway: ActionGateway,
    book: Callable[[str], object],
    *,
    request: str,
    as_of: datetime,
) -> Closure:
    """Frena con una pregunta, o reserva lo aprobado y redacta. Nunca llama al modelo."""
    trip = _read(memory, gateway.desk, as_of)
    if problems := _problems(trip, gateway):
        verdict = next((problem.verdict for problem in problems if problem.verdict), None)
        if verdict is None:
            verdict = _verdict(
                BlockReason.UNKNOWN, "branch:closure", note="cierre bloqueado sin causa tipada"
            )
        route = route_block(verdict.reason)
        for problem in problems:
            gateway.log(
                "closure_blocked",
                Layer.DEPENDENCIES,
                branch=problem.branch,
                reason=(problem.verdict.reason.value if problem.verdict else verdict.reason.value),
                note=problem.reason,
            )
        reasons = "; ".join(problem.reason for problem in problems)
        questions = " ".join(problem.question for problem in problems)
        if route is BlockRoute.ESCALATE_HUMAN:
            text = (
                f"Todavía no cierro el viaje: hace falta revisión humana. {verdict.note} "
                "No hice ninguna reserva nueva."
            )
        else:
            text = f"Todavía no cierro el viaje: {reasons}. {questions} No hice ninguna reserva nueva."
        gateway.last_verdict = verdict
        return Closure("blocked", text, request, problems, verdict=verdict)

    route, fare = trip.routes[0], trip.fares[0]
    flight = f"Así queda el viaje. Vuelo {route}: cotizado a {fare} USD, sin emitir."
    if trip.avoided:
        flight += f" Sin escala en {' ni '.join(trip.avoided)}, como pediste."
    if trip.expired not in (None, fare):
        flight += f" La cotización anterior, de {trip.expired} USD, venció."
    failed = failed_hotels(memory, as_of)
    hotel = _settle_hotel(gateway, book, failed)
    hotel = "".join(f"{name} no tenía cupo (HTTP 409). " for name in failed) + hotel
    undone = "; ".join(f"«{ask}»" for ask in undone_requests([*trip.said, request]))
    booked = gateway.booked
    verdict = gateway.last_verdict
    escalate = verdict is not None and route_block(verdict.reason) is BlockRoute.ESCALATE_HUMAN
    lines = [
        flight,
        hotel if booked else "",
        _describe_minors(trip),
        f"No tengo herramienta para esto, así que queda sin hacer: {undone}." if undone else "",
        "" if booked else hotel,  # termina en pregunta: va al final
    ]
    ready = booked or (gateway.policy.offer and not escalate)
    return Closure(
        "ready" if ready else "blocked",
        "\n".join(filter(None, lines)),
        request,
        route=route,
        fare=fare,
        hotel=" y ".join(booked) or gateway.policy.offer,
        booked=bool(booked),
        passages=tuple(trip.passages),
        verdict=verdict,
    )


def _settle_hotel(gateway: ActionGateway, book: Callable[[str], object], failed: list[str]) -> str:
    """Reserva el hotel en juego si este mensaje lo aprueba. Si no, lo ofrece."""
    hotel = gateway.policy.offer
    if not gateway.booked:
        try:
            gateway.authorize(hotel, failed=failed)
            book(hotel)
        except ActionBlocked as exc:
            verdict = exc.verdict or gateway.last_verdict
            if verdict is None:
                return gateway.suggest(hotel)
            route = route_block(verdict.reason)
            if route is BlockRoute.ESCALATE_HUMAN:
                return (
                    f"No pude completar la reserva de {hotel}: hace falta revisión humana. "
                    "No hice ninguna reserva."
                )
            return gateway.suggest(hotel)
    if gateway.booked:
        return f"Hotel: reserva confirmada en {' y '.join(gateway.booked)}."
    verdict = gateway.last_verdict
    if verdict is not None:
        route = route_block(verdict.reason)
        if route is BlockRoute.ESCALATE_HUMAN:
            return (
                f"No pude completar la reserva de {hotel}: hace falta revisión humana. "
                "No hice ninguna reserva."
            )
        if route is BlockRoute.PROPOSE_ALTERNATIVE:
            return (
                f"Quedó el hotel sin reservar: HTTP 409 Conflict al reservar {hotel}. "
                f"{gateway.proposal()}"
            )
        if route is BlockRoute.ASK_APPROVAL:
            return gateway.suggest(hotel)
    return f"Quedó el hotel sin reservar: HTTP 409 Conflict al reservar {hotel}. {gateway.proposal()}"


def _describe_minors(trip: _Trip) -> str:
    if not trip.minors:
        return ""
    ages = [
        found.get(trip.settled.get(f"edad {person}", ""), next(iter(found.values())))
        for person, found in trip.ages.items()
    ]
    text = "; ".join([*ages, *trip.diets])
    if len(ages) == 1:
        text = " y ".join([*ages, *(diet[:1].lower() + diet[1:] for diet in trip.diets)])
    return f"{text[:1].upper()}{text[1:]}."
