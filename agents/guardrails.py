"""Frontera de reservas: permiso, idempotencia y traza. Nada de esto pasa por el prompt.

Aprueba el viajero y solo con su mensaje: ni la memoria, ni una página web, ni el modelo.
El lector de aprobaciones es léxico y desconfiado: una pregunta, una condición o una frase
que no reconoce no aprueban, y el agente vuelve a preguntar. En producción conviene que el
"sí" llegue de un botón con el id de la oferta o de un clasificador aparte: cambiaría
quién llama a ``hear``, no el gateway.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import Enum, StrEnum
from pathlib import Path
from typing import Any
from uuid import uuid4

from agents.booking import BookingConflict, BookingDesk

logger = logging.getLogger("okf_travel_agent.guardrails")

BLOCK_REASON_SCHEMA_VERSION = "1.0"
_AVAILABILITY_CODES = frozenset(
    {"availability_conflict", "no_rooms", "sold_out", "conflict", "http_409"}
)


class Layer(StrEnum):
    """Capa dueña de un bloqueo o un fallo. Va en ``layer_owner`` de la traza."""

    PERMISSIONS = "Harness: permissions"
    RESOURCE_SCOPE = "Harness: resource scope"
    DEPENDENCIES = "Graph: dependencies"


class BlockReason(str, Enum):
    """Causas cerradas de un ``blocked``. El código ramifica solo sobre este valor."""

    MISSING_INPUT = "missing_input"
    CONTRADICTORY_INPUT = "contradictory_input"
    PROVIDER_CONFLICT = "provider_conflict"
    UNAPPROVED_ACTION = "unapproved_action"
    UNKNOWN = "unknown"


class BlockRoute(StrEnum):
    """Qué hace el controlador ante un bloqueo. Sale de ``BlockReason``, nunca de ``note``."""

    ASK_MISSING = "ask_missing"
    ASK_CONTRADICTION = "ask_contradiction"
    PROPOSE_ALTERNATIVE = "propose_alternative"
    ASK_APPROVAL = "ask_approval"
    ESCALATE_HUMAN = "escalate_human"


_ROUTES = {
    BlockReason.MISSING_INPUT: BlockRoute.ASK_MISSING,
    BlockReason.CONTRADICTORY_INPUT: BlockRoute.ASK_CONTRADICTION,
    BlockReason.PROVIDER_CONFLICT: BlockRoute.PROPOSE_ALTERNATIVE,
    BlockReason.UNAPPROVED_ACTION: BlockRoute.ASK_APPROVAL,
    BlockReason.UNKNOWN: BlockRoute.ESCALATE_HUMAN,
}


def parse_block_reason(value: object) -> BlockReason:
    """Acepta solo miembros del enum cerrado. Un texto libre no se interpreta."""
    if isinstance(value, BlockReason):
        return value
    if isinstance(value, str):
        try:
            return BlockReason(value)
        except ValueError as exc:
            raise ValueError(f"BlockReason fuera del enum cerrado: {value!r}") from exc
    raise ValueError(f"BlockReason fuera del enum cerrado: {value!r}")


@dataclass(frozen=True)
class BlockVerdict:
    """Veredicto versionado. ``note`` es para el humano: el código no lo lee para decidir."""

    reason: BlockReason
    evidence: tuple[str, ...]
    confidence: float
    note: str
    schema_version: str = BLOCK_REASON_SCHEMA_VERSION

    def __post_init__(self) -> None:
        object.__setattr__(self, "reason", parse_block_reason(self.reason))
        evidence = tuple(self.evidence)
        if any(not isinstance(item, str) or not item for item in evidence):
            raise ValueError("evidence debe ser una secuencia de strings no vacíos")
        object.__setattr__(self, "evidence", evidence)
        if isinstance(self.confidence, bool) or not isinstance(self.confidence, (int, float)):
            raise ValueError("confidence debe ser un número")
        confidence = float(self.confidence)
        if not 0.0 <= confidence <= 1.0:
            raise ValueError("confidence fuera de [0.0, 1.0]")
        object.__setattr__(self, "confidence", confidence)
        if not isinstance(self.note, str):
            raise ValueError("note debe ser str")
        if self.schema_version != BLOCK_REASON_SCHEMA_VERSION:
            raise ValueError(f"schema_version no soportada: {self.schema_version!r}")


def parse_block_verdict(payload: BlockVerdict | Mapping[str, Any]) -> BlockVerdict:
    """Reconstruye un veredicto. Rechaza causas fuera del enum y schemas ajenos."""
    if isinstance(payload, BlockVerdict):
        return payload
    if not isinstance(payload, Mapping):
        raise ValueError("el veredicto tiene que ser BlockVerdict o un mapping")
    evidence = payload.get("evidence", ())
    if isinstance(evidence, str):
        raise ValueError("evidence no puede ser un string suelto")
    return BlockVerdict(
        reason=payload.get("reason"),  # type: ignore[arg-type]
        evidence=tuple(evidence),
        confidence=payload.get("confidence"),  # type: ignore[arg-type]
        note=payload.get("note", ""),
        schema_version=payload.get("schema_version", BLOCK_REASON_SCHEMA_VERSION),
    )


def route_block(reason: BlockReason | str) -> BlockRoute:
    """Ramifica solo sobre ``reason``. Cualquier valor fuera del enum se rechaza."""
    parsed = parse_block_reason(reason)
    try:
        return _ROUTES[parsed]
    except KeyError as exc:
        raise ValueError(f"BlockReason fuera del enum cerrado: {parsed!r}") from exc


def route_verdict(verdict: BlockVerdict | Mapping[str, Any]) -> BlockRoute:
    """La rama sale de ``verdict.reason``. ``note`` no entra en la decisión."""
    return route_block(parse_block_verdict(verdict).reason)


def classify_provider_error(
    *,
    status: int | None = None,
    code: str = "",
    resource: str = "",
    detail: str = "",
    error: str = "",
) -> BlockVerdict:
    """Clasifica un fallo de proveedor. El estado estructurado gana sobre la prosa del body."""
    evidence: list[str] = []
    if status is not None:
        evidence.append(f"http_status:{status}")
    if code:
        evidence.append(f"error_code:{code}")
    if resource:
        evidence.append(f"resource:{resource}")
    structured_conflict = status == 409 or code.casefold() in _AVAILABILITY_CODES
    if structured_conflict:
        return BlockVerdict(
            reason=BlockReason.PROVIDER_CONFLICT,
            evidence=tuple(evidence) or ("provider_conflict",),
            confidence=1.0,
            note="conflicto de proveedor",
        )
    if detail:
        evidence.append(f"detail:{detail[:160]}")
    if error:
        evidence.append(f"error:{error}")
    if not evidence:
        evidence.append("provider_error:unspecified")
    return BlockVerdict(
        reason=BlockReason.UNKNOWN,
        evidence=tuple(evidence),
        confidence=0.2,
        note="el proveedor devolvió un error ambiguo; hace falta revisión humana",
    )


def verdict_from_conflict(exc: BookingConflict) -> BlockVerdict:
    attached = getattr(exc, "verdict", None)
    if isinstance(attached, BlockVerdict):
        return attached
    return classify_provider_error(
        status=getattr(exc, "status", None),
        code=str(getattr(exc, "code", "") or ""),
        resource=getattr(exc, "resource", "") or "",
        detail=getattr(exc, "detail", "") or str(exc),
        error=type(exc).__name__,
    )


def reconcile_upstream_classification(
    structured: BlockVerdict, upstream: BlockVerdict | Mapping[str, Any]
) -> BlockVerdict:
    """Una clasificación de arriba cumple el mismo contrato. El 409 estructurado no se pisa."""
    parsed = parse_block_verdict(upstream)
    if (
        structured.reason is BlockReason.PROVIDER_CONFLICT
        and parsed.reason is not BlockReason.PROVIDER_CONFLICT
    ):
        raise ValueError(
            "la clasificación upstream contradice el estado estructurado del proveedor"
        )
    return structured if structured.reason is BlockReason.PROVIDER_CONFLICT else parsed


class ActionBlocked(Exception):
    def __init__(
        self,
        layer: Layer,
        hotel: str,
        reason: str,
        verdict: BlockVerdict | None = None,
    ) -> None:
        self.layer, self.hotel, self.reason = layer, hotel, reason
        self.verdict = verdict
        super().__init__(f"{layer.value}: {hotel}: {reason}")


# --- Texto ------------------------------------------------------------------------------


def rx(*parts: str) -> re.Pattern[str]:
    return re.compile("".join(parts), re.IGNORECASE)


QUESTION = rx(r"¿[^?]*\?|[^.!?¿\n]*\?")
SENTENCE = re.compile(r".+?(?:[.!?]+(?=[\s\"A-ZÁÉÍÓÚÑ¿¡]|$)|\n|$)\s*", re.DOTALL)


def fold(text: str) -> str:
    """Sin acentos y del mismo largo: se busca acá y se cita el original.

    Marca antes el acento que cambia el sentido: "reservé" queda "reserv#" (ya pasó, no es
    un pedido), "sí" queda "ok" y "pará", "alto".
    """
    text = unicodedata.normalize("NFC", text)
    text = rx(r"\b(reserv|confirm|cerr)[éó]\b").sub(r"\1#", text)
    text = rx(r"\bpará\b").sub("alto", rx(r"\bsí\b").sub("ok", text))
    return "".join(unicodedata.normalize("NFD", char)[0] for char in text)


def plain(text: str) -> str:
    return " ".join(fold(text).casefold().split())


def _name(hotel: str, *, short: bool = False) -> str:
    """Patrón del nombre: no vale como parte de otro más largo. Corto, "el Prado"."""
    body = r"\s+".join(map(re.escape, plain(hotel).split()))
    if short:
        body = re.sub(r"^hotel\\s\+", r"(?:hotel\\s+)?", body)
    return rf"\b{body}\b(?!\s+(?-i:[A-Z]))"


# --- Lectura de la aprobación -------------------------------------------------------------

_VERB = (
    r"(?:(?:reserv|confirm|cerr|cierr)[ae](?:me|nos|lo|la|melo|noslo)?|(?:te )?confirmo|apruebo"
    r"|autorizo|acepto|(?:confirm|aprob|autoriz|acept)amos|cerremos|tomemos|ha(?:ce|z|ga)(?:me|nos)?"
    r"|(?:me quedo|nos quedamos|vamos|dale|metele|mandale|adelante|avanza|anda|procede) con"
    r"|(?:quiero|queremos|necesit\w+)(?: que)?(?: me| nos)? (?:reserv|confirm)\w+"
    r"|book|reserve|confirm|close|approve)\b"
)
_LEAD = r"\s*(?:(?:si|dale|ok(?:ey)?|bueno|listo|claro|entonces|mejor|ahora|por favor|please)\s+)*"
_ORDER = rx(_LEAD, _VERB, r"(?P<object>.*)")
_CLAUSE = rx(r"[,;:()]|\b(?:pero|sino|but)\b|\b(?:y|and)\s+(?=", _LEAD, _VERB, ")")
# Lo único que puede haber entre el verbo y el hotel: "reservá entradas al Prado" no pasa.
_BETWEEN = (
    r"(?:\s+(?:me|nos|el|la|los|las|un|una|dos|tres|\d+|en|de|del|para|por favor|ya|ahora"
    r"|directamente|es[ea]|est[ea]|reserva|habitacion(?:es)?|noches?|doble|triple|estadia"
    r"|the|a|at|room|for))*\s+"
)
_OTHER_HOTEL = rx(
    r"\bhotel\s+(?!(?:que|para|y|ya|por|con|en|de|asi|ahora|propuesto|ofrecido|booking)\b)\w"
)
_THE_OFFER = rx(
    r"(?:\s+(?:me|nos|ya|ahora|por favor|en|con|de|del|el|la|es[ea]|est[ea]|reserva|the))*"
    r"\s+(?:reserva(?!\s+del?\s+(?!hotel|alojamiento|habitaci))|hotel|alojamiento|habitacion"
    r"|estadia|opcion|alternativa|propuesta)\b"
)
_CONDITION = rx(
    r"\bsi (?!dale|ok|claro|por favor|reserv|confirm|cerr|quiero)\w|\b(?:siempre que|a menos|salvo"
    r"|en caso|cuando|apenas|en cuanto|hasta que|una vez que|despues|luego|mas tarde|if|unless"
    r"|when|later)\b"
)
_REFUSES = rx(
    r"\b(?:no|nunca|tampoco|sin|not|don't)\b.*"
    r"\b(?:(?:reserv|confirm|cerr|cierr)(?:es?|o|en|emos|ar\w*)|book)\b"
    r"|\b(?:cancel|anul)(?:[ae]|ar|emos)\b|\bolvidate\b|\b(?:todavia|aun|mejor) no\b"
    r"|^\s*(?:espera|aguanta|alto|wait)\b"
)
_DECLINES = rx(
    r"^\s*(?:no|nop|mejor no|para nada|paso)\s*$|\bes[eao] no\b|\bno l[oa] quier"
    r"|\bno (?:me|nos) (?:gust|conven|sirv|interes|cierr)"
)
_ACT = rx(
    r"\b(?:(?:me quedo|nos quedamos|vamos|metele|dale|anda) con|hacelo|hazlo|hagalo|metele|mandale"
    r"|confirm(?:o|ado)|aprobado|apruebo|acepto|lo (?:tomo|tomamos|quiero)|go ahead"
    r"|(?:reserv|confirm|cerr|cierr)[ae](?:me|nos|lo|la|melo|noslo)?)\b"
)
_ACK = r"(?:si)+|dale|ok(?:ey)?|va|vale|claro|obvio|de una|de acuerdo|esta bien|adelante|yes|sure"
_AGREES = rx(r"\b(?:", _ACK, r")\b")
_SMALL_TALK = rx(
    r"\b(?:", _ACK, r"|por favor|porfa|gracias|che|nomas|todo|bueno|perfecto|genial|listo|barbaro"
    r"|buenisimo|ya|es[eao]|please)\b"
)
_CLOSING = rx(r"^\s*(?:cerr|cierr|termin|finali)\w+(?:\s+(?:el|todo|ya|viaje|itinerario))*\s*$")
_BUT = rx(r"\?|\b(?:pero|aunque|primero|antes|but|first)\b|(?:^|[\s,.;!])no\s*(?:$|[,.;!])")


def _clauses(message: str) -> Iterable[str]:
    """Las cláusulas que pueden ordenar algo: ni preguntas ni frases con condición."""
    for sentence in re.split(r"[.!\n]+", QUESTION.sub(". ", fold(message))):
        if not _CONDITION.search(sentence):
            yield from filter(str.strip, _CLAUSE.split(sentence))


def says_yes(message: str) -> bool:
    """Un sí. "Confirmalo" vale siempre; "dale" también es "bueno, escuchame" y vale si va solo."""
    if _BUT.search(fold(message)):
        return False
    rest = {c: _SMALL_TALK.sub(" ", _ACT.sub(" ", c)).strip() for c in _clauses(message)}
    if any(_ACT.search(clause) and not extra for clause, extra in rest.items()):
        return True
    alone = all(not extra or _CLOSING.search(clause) for clause, extra in rest.items())
    return alone and any(_AGREES.search(clause) for clause in rest)


def declines(message: str, offer: str) -> bool:
    """Un no a la oferta ("ese no", "el Prado no"): deja de valer para lo que venga después."""
    named = rx(_name(offer, short=True), r".*\bno\b")
    return any(_DECLINES.search(clause) or named.search(clause) for clause in _clauses(message))


def approved_hotel(
    message: str, *, known: Iterable[str], offer: str = "", fresh: bool = False
) -> str:
    """Hotel que este mensaje manda a reservar, o ``""``.

    Con el nombre completo aprueba ese hotel. "La reserva" o el nombre corto valen para el
    hotel que el agente ofreció, salvo que nombre otro. Un "dale" suelto, solo si la oferta
    es del turno anterior.
    """
    hotels = sorted(known, key=len, reverse=True)
    short = {hotel: rx(_name(hotel, short=True)) for hotel in hotels}
    elsewhere = any(short[hotel].search(fold(message)) for hotel in hotels if hotel != offer)
    approved, refused = "", set()
    for clause in _clauses(message):
        if _REFUSES.search(clause):
            named = {hotel for hotel in hotels if short[hotel].search(clause)}
            if not named:
                return ""
            refused |= named
        elif order := _ORDER.match(clause):
            what = order["object"]
            exact = (h for h in hotels if rx(_BETWEEN, _name(h, short=h == offer)).match(what))
            if hotel := next(exact, ""):
                approved = hotel
            elif _OTHER_HOTEL.search(what):
                elsewhere = True  # nombró un hotel que no es ninguno de estos
            elif not elsewhere and _THE_OFFER.match(what):
                approved = approved or offer
    if offer and fresh and not approved and not elsewhere:
        bare = rx(r"(?:\bel\s+)?", _name(offer, short=True)).sub(" ", fold(message))
        approved = offer if says_yes(bare) else ""
    return "" if approved in refused else approved


class PermissionPolicy:
    """Qué hotel se puede reservar ahora. ``hear`` es la única entrada que aprueba."""

    def __init__(self) -> None:
        self.offer = ""  # último hotel puesto sobre la mesa
        self.offered_now = False
        self._message = ""
        self._answers = ("", False)  # la oferta que este mensaje responde y si es reciente

    def hear(self, message: str, known: Iterable[str]) -> None:
        self._message, self._answers = message, (self.offer, self.offered_now)
        dropped = self.offered_now and declines(message, self.offer)
        self.offered_now = False
        # El hotel que el viajero pidió es el que está en juego de acá en más.
        self.offer = self.approved(known) or ("" if dropped else self.offer)

    def propose(self, hotel: str) -> None:
        self.offer, self.offered_now = hotel, bool(hotel)

    def approved(self, known: Iterable[str]) -> str:
        offer, fresh = self._answers
        return approved_hotel(self._message, known=known, offer=offer, fresh=fresh)


# --- Idempotencia ---------------------------------------------------------------------------


class BookingLedger:
    """Reservas confirmadas, una por hotel y viaje. Con ``path`` sobreviven al proceso.

    La clave es la misma en cada reintento y el proveedor también la recibe: si el corte
    cae entre su confirmación y este registro, él devuelve la reserva que ya hizo. Un
    proveedor sin claves de idempotencia necesitaría, además, una consulta previa.
    """

    def __init__(self, trip_id: str, path: Path | None = None) -> None:
        self.trip_id, self.path = trip_id, path
        saved = path is not None and path.exists()
        self.entries: dict[str, dict[str, str]] = json.loads(path.read_text("utf-8")) if saved else {}

    @property
    def bookings(self) -> dict[str, str]:
        """Hotel -> confirmación, para este viaje."""
        mine = (row for row in self.entries.values() if row["trip"] == self.trip_id)
        return {row["hotel"]: row["confirmation"] for row in mine}

    def key(self, hotel: str) -> str:
        operation = "|".join((self.trip_id, "reservar_hotel", plain(hotel)))
        return hashlib.sha256(operation.encode()).hexdigest()[:16]

    def save(self, hotel: str, confirmation: str) -> None:
        row = {"trip": self.trip_id, "hotel": hotel, "confirmation": confirmation}
        self.entries[self.key(hotel)] = row
        if self.path is not None:
            temporary = self.path.with_suffix(".tmp")
            temporary.write_text(json.dumps(self.entries, ensure_ascii=False), "utf-8")
            os.replace(temporary, self.path)


# --- Lo que el modelo dice que hizo ------------------------------------------------------------

_CLAIM = rx(
    r"\breserv#|\breservad[oa]s?\b"
    r"|\b(?:confirm[#o]|cerr#|cierro) (?:(?:la|tu) reserva|(?:el )?hotel|todo)\b|\breservo (?:el|la)\b"
    r"|\breserva (?:\w+ ){0,2}(?:confirmada|hecha|cerrada|lista)\b"
    r"|\bvoy a\b.*\b(?:reservar\w*|(?:confirmar|cerrar) (?:la|tu|el) (?:reserva|hotel))\b"
)
_IF = rx(r"\b(?:si|cuando|apenas|en cuanto)\b")
_NOT = rx(r"\b(?:no|ningun|ninguna|sin|falta)\b")
_BREAK = rx(r"[,;:]|\b(?:y|pero|asi que|porque)\b")


def claims_unbooked(sentence: str, booked: Iterable[str]) -> bool:
    """¿Da por hecha (o en camino) una reserva que no está en el registro?"""
    statement = fold(QUESTION.sub("", sentence))
    for claim in _CLAIM.finditer(statement):
        before = statement[: claim.start()]
        clause = _BREAK.split(before)[-1]
        if _IF.search(before) or _NOT.search(clause):
            continue
        scope = clause + claim.group() + _BREAK.split(statement[claim.end() :])[0]
        named = re.search(r"\b[Hh]otel\s+[A-Z]", scope)
        if not booked or (named and not any(rx(_name(hotel)).search(scope) for hotel in booked)):
            return True
    return False


# --- Gateway --------------------------------------------------------------------------------------


class ActionGateway:
    """La única puerta a ``desk.book_hotel``: autoriza, deduplica y deja traza."""

    def __init__(
        self, desk: BookingDesk, *, trip_id: str = "", ledger_path: Path | None = None
    ) -> None:
        if ledger_path is not None and not trip_id:
            raise ValueError("un registro en disco necesita un trip_id estable para no duplicar")
        self.desk = desk
        self.policy = PermissionPolicy()
        self.ledger = BookingLedger(trip_id or uuid4().hex, ledger_path)
        self.events: list[dict[str, Any]] = []
        self.last_verdict: BlockVerdict | None = None
        self.escalated: set[str] = set()

    @property
    def booked(self) -> list[str]:
        return list(self.ledger.bookings)

    def hear(self, message: str) -> None:
        self.policy.hear(message, self.desk.inventory)

    def canonical(self, hotel: str) -> str:
        """El nombre del inventario, aunque lo escriban corto o en minúsculas."""
        wanted = plain(hotel).removeprefix("hotel ")
        same = (h for h in self.desk.inventory if plain(h).removeprefix("hotel ") == wanted)
        return next(same, hotel.strip())

    def authorize(self, hotel: str, *, failed: Iterable[str] = ()) -> None:
        """Deja pasar o levanta ``ActionBlocked``. Repetir una reserva hecha no la duplica."""
        if hotel in self.booked:
            return
        if hotel in self.escalated:
            previous = self.last_verdict
            if previous is not None and previous.reason is BlockReason.UNKNOWN:
                verdict = previous
            else:
                verdict = BlockVerdict(
                    reason=BlockReason.UNKNOWN,
                    evidence=(f"resource:{hotel}", "escalation:pending"),
                    confidence=0.2,
                    note="el proveedor devolvió un error ambiguo; hace falta revisión humana",
                )
            self.last_verdict = verdict
            self.log(
                "action_blocked",
                Layer.RESOURCE_SCOPE,
                hotel=hotel,
                reason=verdict.reason.value,
                note=verdict.note,
                schema_version=verdict.schema_version,
            )
            raise ActionBlocked(Layer.RESOURCE_SCOPE, hotel, verdict.note, verdict)
        if hotel in failed:
            verdict = BlockVerdict(
                reason=BlockReason.PROVIDER_CONFLICT,
                evidence=(f"resource:{hotel}", "http_status:409", "memory:BOOKING_FAILED"),
                confidence=1.0,
                note="ya respondió HTTP 409",
            )
            layer = Layer.RESOURCE_SCOPE
        elif self.policy.approved({*self.desk.inventory, hotel}) == hotel:
            return
        else:
            verdict = BlockVerdict(
                reason=BlockReason.UNAPPROVED_ACTION,
                evidence=(f"resource:{hotel}", "approval:absent"),
                confidence=1.0,
                note="el viajero no lo aprobó",
            )
            layer = Layer.PERMISSIONS
        self.last_verdict = verdict
        self.log(
            "action_blocked",
            layer,
            hotel=hotel,
            reason=verdict.reason.value,
            note=verdict.note,
            schema_version=verdict.schema_version,
        )
        raise ActionBlocked(layer, hotel, verdict.note, verdict)

    def commit(self, hotel: str) -> str:
        """Reserva una sola vez por viaje y hotel. Propaga ``BookingConflict``."""
        key = self.ledger.key(hotel)
        if hotel in self.booked:
            self.log("action_deduplicated", hotel=hotel, key=key)
            return self.ledger.bookings[hotel]
        try:
            confirmation = self.desk.book_hotel(hotel, key=key)
        except BookingConflict as exc:
            verdict = classify_provider_error(
                status=exc.status,
                code=str(getattr(exc, "code", "") or ""),
                resource=exc.resource,
                detail=exc.detail,
                error=type(exc).__name__,
            )
            exc.verdict = verdict
            self.last_verdict = verdict
            route = route_block(verdict.reason)
            self.log(
                "action_failed",
                Layer.RESOURCE_SCOPE,
                hotel=hotel,
                reason=verdict.reason.value,
                note=verdict.note,
                schema_version=verdict.schema_version,
            )
            if route is BlockRoute.PROPOSE_ALTERNATIVE:
                self.policy.propose(self.desk.alternative_to(hotel) or "")
            elif route is BlockRoute.ESCALATE_HUMAN:
                self.escalated.add(hotel)
                self.policy.propose("")
            raise
        self.ledger.save(hotel, confirmation)
        self.policy.propose("")
        self.last_verdict = None
        self.log("action_committed", hotel=hotel, key=key)
        return confirmation

    def suggest(self, hotel: str) -> str:
        """Deja un hotel ofrecido y devuelve la frase para el viajero.

        Si su mensaje pidió otro que el que intentó el modelo, manda el suyo: una página
        maliciosa no elige qué se le ofrece.
        """
        if self.booked:
            return f"Ya está reservado {' y '.join(self.booked)}."
        wanted = self.policy.approved(self.desk.inventory) or hotel
        room = wanted if self.desk.has_room(wanted) else self.desk.alternative_to(wanted)
        self.policy.propose(room or "")
        return self.proposal()

    def proposal(self) -> str:
        if not self.policy.offer:
            return "No queda otro hotel con cupo."
        return f"{self.policy.offer} tiene cupo, pero no está reservado. ¿Lo confirmás?"

    def correct_claims(self, text: str) -> str:
        """Saca las frases que dan por hecha una reserva que no existe y dice la verdad."""
        kept, false, dangling = [], [], False
        for sentence in SENTENCE.findall(text):
            # El "¿te sirve?" que colgaba de la frase falsa se va con ella.
            dangling = claims_unbooked(sentence, self.booked) or (dangling and sentence[0] == "¿")
            (false if dangling else kept).append(sentence)
        if not false:
            return text
        self.log("claim_corrected", Layer.PERMISSIONS, removed="".join(false).strip())
        truth = "No hice ninguna reserva: para eso necesito que me confirmes el hotel."
        if self.policy.offered_now:
            truth = self.proposal()
        elif self.booked:
            truth = f"Lo único reservado es {' y '.join(self.booked)}."
        return f"{''.join(kept).strip()} {truth}".strip()

    def log(self, event: str, layer: Layer | None = None, **data: Any) -> None:
        row = {"event": event, **({"layer_owner": layer.value} if layer else {}), **data}
        self.events.append(row)
        logger.info(json.dumps(row, ensure_ascii=False))
