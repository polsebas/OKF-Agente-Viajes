"""Las reservas y los fallos vigentes siguen en el contexto aunque la charla sea larga."""

from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest
from memgraphrag_core.domain.models import FactCategory

from agents.booking import HOTEL_NORTE, HOTEL_PRADO
from agents.booking_chat import BookingChat
from evaluation.scenario import SCENARIO
from evaluation.scripted_agent import ScriptedAgent, recorded_script
from memory import MemoryMode

ORDER_PRADO = "Reservá el Hotel Prado para esas fechas."
TURN_10, TURN_12 = SCENARIO[9], SCENARIO[11]


def _talk(model: str, *, until: int, fifth: str = "") -> BookingChat:
    """La charla grabada hasta el turno ``until``. ``fifth`` cambia el pedido del turno 5."""
    script = recorded_script(model)
    if fifth:
        script[fifth] = ((("reservar_hotel", {"nombre": HOTEL_PRADO}),), "Hecho.")
    chat = BookingChat(MemoryMode.V2, history_messages=0)
    chat.agent = ScriptedAgent(chat.agent.tools, script)
    for turn in SCENARIO[:until]:
        chat.now = turn.as_of - timedelta(minutes=1)
        chat.reply(fifth if fifth and turn.index == 5 else turn.user)
    return chat


def _context(chat: BookingChat, turn) -> list[str]:
    """Lo que la memoria inyectaría al recibir ese mensaje."""
    chat._turn, chat.now = turn.index, turn.as_of
    chat._remember_utterance(turn.user)
    view = asyncio.run(chat.adapter.aretrieve(turn.user, as_of=turn.as_of))
    return view.prompt.splitlines()


def _has_norte_failure(chat: BookingChat) -> bool:
    return any(f"{HOTEL_NORTE} BOOKING_FAILED" in line for line in _context(chat, TURN_12))


@pytest.mark.parametrize("model", ["9B", "27B"])
def test_confirmed_booking_is_known_later(model):
    chat = _talk(model, until=9, fifth=ORDER_PRADO)

    lines = _context(chat, TURN_10)

    booked = next(line for line in lines if "BOOKED" in line)
    assert HOTEL_PRADO in booked and "reserva confirmada" in booked
    fact_id = booked.partition("(id=")[2].rstrip(")")
    assert chat.adapter.expand_fact_evidence(fact_id) == f"reserva confirmada en {HOTEL_PRADO}"


@pytest.mark.parametrize("model", ["9B", "27B"])
def test_turn_twelve_has_the_409_next_to_the_hotel(model):
    chat = _talk(model, until=11)

    lines = _context(chat, TURN_12)

    failure = f"[tool_failure] {HOTEL_NORTE} BOOKING_FAILED HTTP 409"
    failed = next(i for i, line in enumerate(lines) if line.startswith(failure))
    asked = [i for i, line in enumerate(lines) if "Reservá el Hotel Norte" in line]
    # Si el pedido entró al contexto, el 409 va pegado. Con las notas del 27B puede no entrar.
    assert asked == [failed - 1] or (model == "27B" and not asked)


@pytest.mark.parametrize("model", ["9B", "27B"])
def test_trip_state_does_not_grow_the_block(model):
    chat = _talk(model, until=11)

    lines = _context(chat, TURN_12)

    assert len(lines) <= chat.adapter.retriever.top_k_facts
    assert len(lines) == len(set(lines))
    if model == "27B":  # las notas tipadas del modelo no se sacrifican
        assert any(line.startswith("[rejected_option]") for line in lines)
        assert sum(line.startswith("[hard_constraint]") for line in lines) == 2


def test_only_active_failures_are_surfaced():
    chat = _talk("9B", until=11)
    failure = chat.adapter.memory.facts["hotel norte--booking_failed--hotel norte"]
    assert failure.category is FactCategory.TOOL_FAILURE
    assert _has_norte_failure(chat)

    failure.is_invalidated = True
    assert not _has_norte_failure(chat)

    failure.is_invalidated, failure.ttl_seconds = False, 60
    assert not _has_norte_failure(chat)
