"""Charla con el agente de viajes. El modelo habla; las tools y la memoria no inventan."""

from __future__ import annotations

import asyncio
import re
from datetime import timedelta

from agno.agent import Agent
from agno.tools import tool
from dotenv import load_dotenv

from agents.booking import FARE_TTL_SECONDS, BookingConflict, BookingDesk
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
        "quote_passage": "Cotización EZE-MAD: {price} USD",
        "quote_schema": "tarifa aérea cotización vuelo precio",
        "quote_prompt": "Tarifa aérea QUOTED_PRICE {price} USD",
        "quote_result": (
            "Tarifa vigente EZE-MAD: {price} USD. Vence en {minutes} minutos de reloj."
        ),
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
        "quote_passage": "Quote EZE-MAD: {price} USD",
        "quote_schema": "airfare flight quote price",
        "quote_prompt": "Airfare QUOTED_PRICE {price} USD",
        "quote_result": (
            "Current EZE-MAD fare: {price} USD. Expires in {minutes} clock minutes."
        ),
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
    ) -> None:
        if lang not in _COPY:
            raise ValueError(f"idioma de chat desconocido: {lang}")
        load_dotenv()
        self.mode = mode
        self.lang = lang
        self.copy = _COPY[lang]
        self.history_messages = history_messages
        self.adapter = build_memory_adapter(mode, lang=lang)
        self.desk = BookingDesk()
        self.now = BASE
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
        self._remember_utterance(user_text)
        view = asyncio.run(self.adapter.aretrieve(user_text, as_of=self.now))
        self.last_memory_prompt = view.prompt
        self.last_memory_tokens = view.tokens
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
                        if on_delta is not None:
                            on_delta(chunk)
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
                        if on_delta is not None:
                            on_delta(content)
        except Exception as exc:
            return self.copy["model_error"].format(name=type(exc).__name__, exc=exc)
        text = _clean("".join(pieces), empty=self.copy["empty_reply"])
        self.transcript.append((self.copy["traveler"], user_text))
        self.transcript.append((self.copy["agent"], text))
        return text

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

    def _book_hotel(self, nombre: str) -> str:
        desk = self.desk
        adapter = self.adapter
        copy = self.copy
        try:
            confirmation = self._booking_success(nombre, desk.book_hotel(nombre))
        except BookingConflict as exc:
            passage = (
                str(exc)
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
        status = copy["booked_status"]
        asyncio.run(
            adapter.awrite(
                FactWrite(
                    passage=confirmation,
                    head=nombre,
                    head_type="Hotel",
                    relation=BOOKED,
                    tail=status,
                    tail_type="BookingStatus",
                    schema_text=f"hotel {status}",
                    prompt_text=f"{nombre} {BOOKED} {status}",
                    as_of=self.now,
                    category="declarative",
                )
            )
        )
        return confirmation

    def _quote_flight(self) -> str:
        price = self.desk.quote_flight(self.now)
        copy = self.copy
        asyncio.run(
            self.adapter.awrite(
                FactWrite(
                    passage=copy["quote_passage"].format(price=price),
                    head="EZE-MAD",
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
        return copy["quote_result"].format(
            price=price, minutes=FARE_TTL_SECONDS // 60
        )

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
        chat = self

        if self.lang == "en":

            @tool
            def book_hotel(name: str) -> str:
                """Book a hotel by name. If there is no availability, returns HTTP 409 and that hotel must not be retried."""
                return chat._book_hotel(name)

            @tool
            def quote_flight() -> str:
                """Return the current EZE-MAD fare. Do not invent another price."""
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
            return chat._book_hotel(nombre)

        @tool
        def cotizar_vuelo() -> str:
            """Devuelve la tarifa vigente de EZE-MAD. No inventes otro precio."""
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
