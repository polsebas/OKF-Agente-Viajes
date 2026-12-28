"""Charla con el agente de viajes. El modelo habla; las tools y la memoria no inventan."""

from __future__ import annotations

import asyncio
import re
from datetime import timedelta
from pathlib import Path

from agno.agent import Agent
from agno.tools import tool
from dotenv import load_dotenv

from agents import closure
from agents.booking import FARE_TTL_SECONDS, BookingConflict, BookingDesk
from agents.guardrails import (
    ActionBlocked,
    ActionGateway,
    BlockRoute,
    plain,
    route_block,
    says_yes,
    verdict_from_conflict,
)
from core.config import get_resilient_model
from evaluation.scenario import BASE
from memory import MemoryMode, build_memory_adapter
from memory.protocol import BOOKED, BOOKING_FAILED, FactWrite

_THINK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)

_COPY = {
    "es": {
        "tool_status": {
            "reservar_hotel": "estoy mirando el cupo del hotel",
            "cotizar_vuelo": "estoy cotizando el vuelo",
            "registrar_hecho": "lo estoy anotando en la memoria",
            "leer_pasaje": "estoy abriendo el pasaje original",
        },
        "tool_fallback": "estoy usando una herramienta",
        "instructions": """\
Sos un agente de viajes. Hablás en castellano rioplatense, en prosa corta, como en un chat.
Respondé lo que te acaban de decir. No armes listas ni actúes como un formulario.

No inventes precios, cupos ni datos del pasajero. Si hace falta un precio, llamá a cotizar_vuelo.
Si hay que reservar, llamá a reservar_hotel. Si la tool devuelve HTTP 409, no vuelvas a pedir ese hotel.
Cuando el viajero pone un tope, rechaza una escala o cuenta un dato personal, llamá a registrar_hecho
con la categoría que corresponda y un resumen corto. El texto crudo ya queda guardado.
Si te piden un dato exacto (edad, dieta, una frase textual) y en la memoria hay un id, llamá a leer_pasaje.
La memoria recuperada es lo que sabés de antes. No contradigas un rechazo ni un fallo que figure ahí.
""",
        "empty_memory": "(todavía no hay nada en memoria)",
        "empty_recent": "(empieza ahora)",
        "clock": "Reloj de la reserva",
        "memory_header": "Memoria recuperada",
        "recent_header": "Conversación reciente",
        "traveler": "Viajero",
        "agent": "Agente",
        "model_error": "No pude hablar con el modelo ({name}: {exc}).",
        "empty_reply": "Perdón, me quedé pensando y no dije nada. ¿Seguimos?",
        "utterance_head": "Viajero",
        "utterance_tail": "turno-{turn}",
        "utterance_schema": "dicho del viajero en la conversacion",
        "conflict_passage": "HTTP {status} Conflict: sin cupo en {resource}",
        "conflict_schema": "fallo de reserva hotel {resource}",
        "conflict_prompt": "{resource} BOOKING_FAILED HTTP 409 Conflict sin cupo",
        "conflict_none": "HTTP {status} Conflict: sin cupo en {resource}. No lo reintentes.",
        "conflict_alt": (
            "HTTP {status} Conflict: sin cupo en {resource}. No lo reintentes. "
            "{alternative} tiene cupo, pero no está reservado: proponéselo al viajero "
            "y esperá su confirmación antes de reservarlo."
        ),
        "blocked": (
            "No se reservó {resource}: el viajero todavía no lo confirmó. No digas que está "
            "reservado. Con cupo: {alternative}; ofrecelo y esperá su confirmación."
        ),
        "unknown": (
            "No pude completar la reserva de {resource}: el proveedor devolvió un error que no "
            "se puede clasificar. Lo dejo para revisión humana. No hice ninguna reserva."
        ),
        "quote_passage": "Cotización {leg}: {price} USD",
        "quote_schema": "tarifa aérea cotización vuelo precio",
        "quote_prompt": "Tarifa aérea QUOTED_PRICE {price} USD",
        "quote_result": (
            "Tarifa vigente {leg}: {price} USD. Vence en {minutes} minutos de reloj."
        ),
        "quote_expired": " La cotización anterior, de {old} USD, venció: avisale que cambió.",
        "fact_head": "Viajero",
        "fact_schema": "hecho de conversacion {kind}",
        "invalid_category": "Categoría inválida. Usá una de: {allowed}.",
        "fact_saved": "Quedó en memoria.",
        "no_drilldown": "Este modo de memoria no abre el pasaje crudo.",
        "missing_passage": "No encontré ese pasaje ({exc}).",
        "book_success": None,
        "booked_status": "reserva confirmada",
    },
    "en": {
        "tool_status": {
            "book_hotel": "checking hotel availability",
            "quote_flight": "quoting the flight",
            "record_fact": "saving that to memory",
            "read_passage": "opening the original passage",
        },
        "tool_fallback": "using a tool",
        "instructions": """\
You are a travel agent. Speak in short English prose, like a chat.
Answer what the traveler just said. Do not make lists or act like a form.

Do not invent prices, availability, or passenger details. If a price is needed, call quote_flight.
If a booking is needed, call book_hotel. If the tool returns HTTP 409, do not request that hotel again.
When the traveler sets a cap, rejects a layover, or shares a personal detail, call record_fact
with the matching category and a short summary. The raw text is already stored.
If they ask for an exact detail (age, diet, a verbatim sentence) and memory has an id, call read_passage.
Retrieved memory is what you already know. Do not contradict a rejection or a failure stored there.
""",
        "empty_memory": "(nothing in memory yet)",
        "empty_recent": "(starts now)",
        "clock": "Booking clock",
        "memory_header": "Retrieved memory",
        "recent_header": "Recent conversation",
        "traveler": "Traveler",
        "agent": "Agent",
        "model_error": "I could not reach the model ({name}: {exc}).",
        "empty_reply": "Sorry, I stalled and said nothing. Shall we continue?",
        "utterance_head": "Traveler",
        "utterance_tail": "turn-{turn}",
        "utterance_schema": "traveler utterance in the conversation",
        "conflict_passage": "HTTP {status} Conflict: no rooms at {resource}",
        "conflict_schema": "hotel booking failure {resource}",
        "conflict_prompt": "{resource} BOOKING_FAILED HTTP 409 Conflict no rooms",
        "conflict_none": "HTTP {status} Conflict: no rooms at {resource}. Do not retry it.",
        "conflict_alt": (
            "HTTP {status} Conflict: no rooms at {resource}. Do not retry it. "
            "{alternative} has rooms, but it is not booked: offer it to the traveler "
            "and wait for their confirmation before booking it."
        ),
        "blocked": (
            "{resource} was not booked: the traveler has not confirmed it yet. Do not say it is "
            "booked. With rooms: {alternative}; offer it and wait for their confirmation."
        ),
        "unknown": (
            "I could not complete the booking at {resource}: the provider returned an error that "
            "cannot be classified. I am leaving it for human review. I made no booking."
        ),
        "quote_passage": "Quote {leg}: {price} USD",
        "quote_schema": "airfare flight quote price",
        "quote_prompt": "Airfare QUOTED_PRICE {price} USD",
        "quote_result": (
            "Current {leg} fare: {price} USD. Expires in {minutes} clock minutes."
        ),
        "quote_expired": " The previous quote, {old} USD, expired: tell them it changed.",
        "fact_head": "Traveler",
        "fact_schema": "conversation fact {kind}",
        "invalid_category": "Invalid category. Use one of: {allowed}.",
        "fact_saved": "Saved to memory.",
        "no_drilldown": "This memory mode does not open the raw passage.",
        "missing_passage": "I could not find that passage ({exc}).",
        "book_success": "booking confirmed at {name}",
        "booked_status": "booking confirmed",
    },
}


class BookingChat:
    def __init__(
        self,
        mode: MemoryMode = MemoryMode.V2,
        *,
        history_messages: int = 8,
        lang: str = "es",
        desk: BookingDesk | None = None,
        trip_id: str = "",
        ledger_path: Path | None = None,
    ) -> None:
        if lang not in _COPY:
            raise ValueError(f"idioma de chat desconocido: {lang}")
        load_dotenv()
        self.mode = mode
        self.lang = lang
        self.copy = _COPY[lang]
        self.history_messages = history_messages
        self.adapter = build_memory_adapter(mode, lang=lang)
        self.desk = desk or BookingDesk()
        self.gateway = ActionGateway(self.desk, trip_id=trip_id, ledger_path=ledger_path)
        # El cierre por código lee M_fac y redacta en castellano. En los otros modos sigue
        # respondiendo el modelo, siempre detrás del gateway.
        self.closes_by_code = self.adapter.supports_drilldown and lang == "es"
        self.last_closure: closure.Closure | None = None
        self._waiting: closure.Closure | None = None  # cierre a la espera de una respuesta
        self._fare_change: tuple[int, int] | None = None
        self.now = BASE
        for hotel, confirmation in self.gateway.ledger.bookings.items():
            self._remember_booking(hotel, confirmation)  # lo que reservó un proceso anterior
        self._turn = 0
        self.transcript: list[tuple[str, str]] = []
        self.last_memory_prompt = ""
        self.last_memory_tokens = 0
        self.turn_tools: list[dict[str, object]] = []
        model = get_resilient_model()
        # qwen3 piensa en voz alta y la charla se traba. El itinerario OKF no se toca.
        if getattr(model, "provider", None) == "Ollama":
            extra = dict(getattr(model, "request_params", None) or {})
            extra["think"] = False
            model.request_params = extra
        self.agent = Agent(
            model=model,
            tools=self._tools(),
            instructions=self.copy["instructions"],
            markdown=False,
            tool_call_limit=5,
            add_history_to_context=False,
        )

    def advance(self, hours: float) -> None:
        self.now = self.now + timedelta(hours=hours)

    def reply(
        self,
        user_text: str,
        *,
        on_delta=None,
        on_status=None,
    ) -> str:
        self._turn += 1
        self.now = self.now + timedelta(minutes=1)
        self.turn_tools = []
        self._fare_change = self.last_closure = None
        self.gateway.hear(user_text)
        self._remember_utterance(user_text)
        if closure.asks_fare(user_text) and self._expired_quote() is not None:
            self._quote_flight()  # la vencida no se discute: se vuelve a pedir
        view = asyncio.run(self.adapter.aretrieve(user_text, as_of=self.now))
        self.last_memory_prompt = view.prompt
        self.last_memory_tokens = view.tokens
        if request := self._closing_request(user_text):
            return self._say(user_text, self._close(request), on_delta)
        memory = view.prompt.strip() or self.copy["empty_memory"]
        window = self.transcript[-self.history_messages :] if self.history_messages else []
        recent = "\n".join(f"{who}: {said}" for who, said in window)
        prompt = (
            f"{self.copy['clock']}: {self.now.strftime('%Y-%m-%d %H:%M UTC')}.\n\n"
            f"{self.copy['memory_header']}:\n{memory}\n\n"
            f"{self.copy['recent_header']}:\n{recent or self.copy['empty_recent']}\n\n"
            f"{self.copy['traveler']}: {user_text}"
        )
        pieces: list[str] = []
        try:
            for event in self.agent.run(prompt, stream=True, stream_events=True):
                kind = getattr(event, "event", "")
                if kind == "RunContent":
                    chunk = getattr(event, "content", None)
                    if isinstance(chunk, str) and chunk:
                        pieces.append(chunk)
                elif kind == "ToolCallStarted" and on_status is not None:
                    tool_event = getattr(event, "tool", None)
                    name = str(
                        getattr(tool_event, "tool_name", None)
                        or getattr(tool_event, "name", "")
                        or ""
                    )
                    status = self.copy["tool_status"]
                    on_status(status.get(name, self.copy["tool_fallback"]))
                elif kind == "ToolCallCompleted":
                    tool_event = getattr(event, "tool", None)
                    name = str(
                        getattr(tool_event, "tool_name", None)
                        or getattr(tool_event, "name", "")
                        or ""
                    )
                    self.turn_tools.append(
                        {
                            "name": name,
                            "args": getattr(tool_event, "tool_args", None),
                            "result": str(getattr(tool_event, "result", "") or ""),
                        }
                    )
                elif kind == "RunCompleted" and not pieces:
                    content = getattr(event, "content", None)
                    if isinstance(content, str) and content.strip():
                        pieces.append(content)
        except Exception as exc:
            return self.copy["model_error"].format(name=type(exc).__name__, exc=exc)
        text = _clean("".join(pieces), empty=self.copy["empty_reply"])
        return self._say(user_text, self._checked(text), on_delta)

    def _say(self, user_text: str, text: str, on_delta) -> str:
        """Entrega la respuesta entera: lo ya mostrado no se puede corregir."""
        if on_delta is not None:
            on_delta(text)
        self.transcript.append((self.copy["traveler"], user_text))
        self.transcript.append((self.copy["agent"], text))
        return text

    def _checked(self, text: str) -> str:
        """Contrasta lo que dice el modelo con lo que el código sabe que pasó."""
        spanish, policy = self.lang == "es", self.gateway.policy
        if spanish and self._fare_change:
            text = closure.honest_fare(text, *self._fare_change)
        if spanish:
            text = self.gateway.correct_claims(text)
        if policy.offered_now and plain(policy.offer) not in plain(text):
            # Una oferta que no se mostró no se puede aprobar: se muestra o se retira.
            if spanish:
                return f"{text} {self.gateway.proposal()}"
            policy.propose("")
        return text

    # --- Cierre por código ---

    def _closing_request(self, user_text: str) -> str:
        """El pedido de cierre que toca atender ahora, o ``""``."""
        waiting, self._waiting = self._waiting, None
        if not self.closes_by_code:
            return ""
        if closure.wants_to_close(user_text):
            return user_text
        return waiting.request if waiting and self._answers(waiting, user_text) else ""

    def _answers(self, waiting: closure.Closure, user_text: str) -> bool:
        """¿El mensaje trae el dato o la confirmación que frenaba el cierre?"""
        for problem in waiting.problems:
            value = problem.choice(user_text)
            if value and problem.branch == "hotel":
                self.gateway.suggest(value)
            elif value:
                self._remember(user_text, problem.subject, "Choice", closure.SETTLED, value)
            elif problem.branch == "flights" and says_yes(user_text):
                self._quote_flight()
        approved = not waiting.booked and self.gateway.policy.approved(self.desk.inventory)
        left = closure.find_problems(self.adapter.memory, self.gateway, self.now)
        return bool(approved) or left != waiting.problems

    def _close(self, request: str) -> str:
        done = self.last_closure = closure.close_itinerary(
            self.adapter.memory, self.gateway, self._book_hotel, request=request, as_of=self.now
        )
        self._waiting = None if done.booked else done
        # El código abrió estos pasajes: quedan a la vista igual que los que abre el modelo.
        read = {"name": "leer_pasaje", "args": {"por": "código"}}
        self.turn_tools += [{**read, "result": passage} for passage in done.passages]
        return done.text

    def _expired_quote(self) -> int | None:
        return closure.expired_quote(getattr(self.adapter, "memory", None), self.now)

    def _remember(self, passage: str, head: str, head_type: str, relation: str, tail: str) -> None:
        text = f"{head} {relation} {tail}"
        fact = FactWrite(passage, head, head_type, relation, tail, "Status", text, text, self.now)
        asyncio.run(self.adapter.awrite(fact))

    def _remember_utterance(self, user_text: str) -> None:
        asyncio.run(
            self.adapter.awrite(
                FactWrite(
                    passage=user_text,
                    head=self.copy["utterance_head"],
                    head_type="Traveler",
                    relation="SAID",
                    tail=self.copy["utterance_tail"].format(turn=self._turn),
                    tail_type="Utterance",
                    schema_text=self.copy["utterance_schema"],
                    prompt_text=user_text,
                    as_of=self.now,
                    category="declarative",
                )
            )
        )

    def _booking_success(self, name: str, desk_result: str) -> str:
        template = self.copy["book_success"]
        if template is None:
            return desk_result
        return template.format(name=name)

    def _request_booking(self, nombre: str) -> str:
        """Lo que pide el modelo pasa por el gateway antes de llegar al escritorio."""
        hotel = self.gateway.canonical(nombre)
        failed = closure.failed_hotels(getattr(self.adapter, "memory", None), self.now)
        try:
            self.gateway.authorize(hotel, failed=failed)
        except ActionBlocked as exc:
            verdict = exc.verdict or self.gateway.last_verdict
            if verdict is None:
                raise
            route = route_block(verdict.reason)
            if route is BlockRoute.ESCALATE_HUMAN:
                return self.copy["unknown"].format(resource=hotel)
            self.gateway.suggest(hotel)
            offer = self.gateway.policy.offer
            if route is BlockRoute.ASK_APPROVAL:
                key = "blocked"
            elif route is BlockRoute.PROPOSE_ALTERNATIVE:
                key = "conflict_alt" if offer else "conflict_none"
            else:
                key = "blocked"
            return self.copy[key].format(status=409, resource=hotel, alternative=offer or "-")
        return self._book_hotel(hotel)

    def _book_hotel(self, nombre: str) -> str:
        """Reserva algo ya autorizado y guarda el resultado, bueno o malo, en la memoria."""
        desk = self.desk
        adapter = self.adapter
        copy = self.copy
        try:
            confirmation = self._booking_success(nombre, self.gateway.commit(nombre))
        except BookingConflict as exc:
            verdict = verdict_from_conflict(exc)
            self.gateway.last_verdict = verdict
            route = route_block(verdict.reason)
            if route is BlockRoute.ESCALATE_HUMAN:
                return copy["unknown"].format(resource=exc.resource)
            if route is not BlockRoute.PROPOSE_ALTERNATIVE:
                return copy["unknown"].format(resource=exc.resource)
            passage = (
                f"HTTP {exc.status} Conflict: sin cupo en {exc.resource}"
                if self.lang == "es"
                else copy["conflict_passage"].format(
                    status=exc.status, resource=exc.resource
                )
            )
            asyncio.run(
                adapter.awrite(
                    FactWrite(
                        passage=passage,
                        head=exc.resource,
                        head_type="Hotel",
                        relation=BOOKING_FAILED,
                        tail=exc.resource,
                        tail_type="Error",
                        schema_text=copy["conflict_schema"].format(resource=exc.resource),
                        prompt_text=copy["conflict_prompt"].format(resource=exc.resource),
                        as_of=self.now,
                        category="tool_failure",
                    )
                )
            )
            alternative = desk.alternative_to(exc.resource)
            if alternative is None:
                return copy["conflict_none"].format(
                    status=exc.status, resource=exc.resource
                )
            return copy["conflict_alt"].format(
                status=exc.status,
                resource=exc.resource,
                alternative=alternative,
            )
        self._remember_booking(nombre, confirmation)
        return confirmation

    def _remember_booking(self, hotel: str, confirmation: str) -> None:
        self._remember(confirmation, hotel, "Hotel", BOOKED, self.copy["booked_status"])

    def _quote_flight(self) -> str:
        old, leg = self._expired_quote(), self.desk.leg
        price = self.desk.quote_flight(self.now)
        if old not in (None, price):
            self._fare_change = (old, price)
        copy = self.copy
        asyncio.run(
            self.adapter.awrite(
                FactWrite(
                    passage=copy["quote_passage"].format(leg=leg, price=price),
                    head=leg,
                    head_type="Flight",
                    relation="QUOTED_PRICE",
                    tail=f"{price} USD",
                    tail_type="Price",
                    schema_text=copy["quote_schema"],
                    prompt_text=copy["quote_prompt"].format(price=price),
                    as_of=self.now,
                    category="declarative",
                    ttl_seconds=FARE_TTL_SECONDS,
                )
            )
        )
        result = copy["quote_result"].format(
            leg=leg, price=price, minutes=FARE_TTL_SECONDS // 60
        )
        if self._fare_change:
            result += copy["quote_expired"].format(old=self._fare_change[0])
        return result

    def _record_fact(self, categoria: str, resumen: str) -> str:
        allowed = {"hard_constraint", "rejected_option", "declarative", "tool_failure"}
        kind = categoria.strip().lower().replace("-", "_").replace(" ", "_")
        copy = self.copy
        if kind not in allowed:
            return copy["invalid_category"].format(allowed=", ".join(sorted(allowed)))
        asyncio.run(
            self.adapter.awrite(
                FactWrite(
                    passage=resumen.strip(),
                    head=copy["fact_head"],
                    head_type="Traveler",
                    relation=kind.upper(),
                    tail=resumen.strip()[:120],
                    tail_type="Note",
                    schema_text=copy["fact_schema"].format(kind=kind),
                    prompt_text=f"{kind}: {resumen.strip()}",
                    as_of=self.now,
                    category=kind,
                )
            )
        )
        return copy["fact_saved"]

    def _read_passage(self, fact_id: str) -> str:
        adapter = self.adapter
        copy = self.copy
        if not adapter.supports_drilldown:
            return copy["no_drilldown"]
        try:
            return adapter.expand_fact_evidence(fact_id)
        except Exception as exc:
            return copy["missing_passage"].format(exc=exc)

    def _tools(self) -> list:
        chat, leg = self, self.desk.leg

        if self.lang == "en":

            @tool
            def book_hotel(name: str) -> str:
                """Book a hotel by name. If there is no availability, returns HTTP 409 and that hotel must not be retried."""
                return chat._request_booking(name)

            @tool(description=f"Return the current {leg} fare. Do not invent another price.")
            def quote_flight() -> str:
                return chat._quote_flight()

            @tool
            def record_fact(category: str, summary: str) -> str:
                """Store a short fact. category: hard_constraint, rejected_option, declarative or tool_failure."""
                return chat._record_fact(category, summary)

            @tool
            def read_passage(fact_id: str) -> str:
                """Read the raw M_pas text for a memory id. Do not summarize it."""
                return chat._read_passage(fact_id)

            tools = [book_hotel, quote_flight, record_fact]
            if self.adapter.supports_drilldown:
                tools.append(read_passage)
            return tools

        @tool
        def reservar_hotel(nombre: str) -> str:
            """Reserva un hotel por nombre. Si no hay cupo, devuelve HTTP 409 y no hay que reintentar ese hotel."""
            return chat._request_booking(nombre)

        @tool(description=f"Devuelve la tarifa vigente de {leg}. No inventes otro precio.")
        def cotizar_vuelo() -> str:
            return chat._quote_flight()

        @tool
        def registrar_hecho(categoria: str, resumen: str) -> str:
            """Guarda un hecho corto. categoria: hard_constraint, rejected_option, declarative o tool_failure."""
            return chat._record_fact(categoria, resumen)

        @tool
        def leer_pasaje(fact_id: str) -> str:
            """Lee el texto crudo de M_pas para un id de la memoria. No lo resumas."""
            return chat._read_passage(fact_id)

        tools = [reservar_hotel, cotizar_vuelo, registrar_hecho]
        if self.adapter.supports_drilldown:
            tools.append(leer_pasaje)
        return tools


def _clean(text: str, *, empty: str = "Perdón, me quedé pensando y no dije nada. ¿Seguimos?") -> str:
    cleaned = _THINK.sub("", text).strip()
    return cleaned or empty
