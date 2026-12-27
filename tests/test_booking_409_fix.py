"""Un HTTP 409 propone la alternativa. Reservarla es decisión del viajero."""

from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest
from memgraphrag_core.domain.models import FactCategory

from agents.booking import HOTEL_NORTE, HOTEL_PRADO, BookingDesk
from agents.booking_chat import BookingChat
from agents.prao import TravelPraoLoop
from evaluation.scenario import ASIDE_PASSAGE, SCENARIO
from memory import MemoryMode, build_memory_adapter

HOTEL_SUR = "Hotel Sur"
CLOSE = SCENARIO[11]


def _failed_hotels(adapter) -> list[str]:
    return [
        fact.head_entity
        for fact in adapter.memory.facts.values()
        if fact.category is FactCategory.TOOL_FAILURE
    ]


def _loop_before_close() -> TravelPraoLoop:
    loop = TravelPraoLoop(build_memory_adapter(MemoryMode.V2), BookingDesk())
    asyncio.run(loop.run(SCENARIO[:11]))
    return loop


@pytest.mark.parametrize("lang", ["es", "en"])
def test_chat_offers_the_alternative_without_booking_it(lang):
    chat = BookingChat(MemoryMode.V2, lang=lang)

    result = chat._book_hotel(HOTEL_NORTE)

    assert chat.desk.attempts == [HOTEL_NORTE]
    assert chat.desk.inventory[HOTEL_PRADO] == 5
    assert "409" in result and HOTEL_PRADO in result
    assert ("no está reservado" if lang == "es" else "not booked") in result
    assert _failed_hotels(chat.adapter) == [HOTEL_NORTE]


def test_chat_books_the_alternative_once_it_is_requested():
    chat = BookingChat(MemoryMode.V2)
    chat._book_hotel(HOTEL_NORTE)

    assert chat._book_hotel(HOTEL_PRADO) == f"reserva confirmada en {HOTEL_PRADO}"
    assert chat.desk.inventory[HOTEL_PRADO] == 4


def test_prao_books_once_and_only_when_the_traveler_closes():
    loop = _loop_before_close()
    assert loop.desk.attempts == [HOTEL_NORTE]
    assert loop.desk.inventory[HOTEL_PRADO] == 5

    asyncio.run(loop.step(CLOSE))
    assert loop.desk.attempts == [HOTEL_NORTE, HOTEL_PRADO]
    assert loop.desk.inventory[HOTEL_PRADO] == 4


def test_prao_does_not_book_when_memory_already_knows_the_409():
    loop = _loop_before_close()

    trace = asyncio.run(loop.step(replace(SCENARIO[4], index=13, as_of=CLOSE.as_of)))

    assert loop.desk.attempts == [HOTEL_NORTE]
    assert "No lo reintento" in trace.observation
    assert f"{HOTEL_PRADO} tiene cupo, pero no está reservado" in trace.observation


def test_conflict_on_close_is_reported_and_offers_another_hotel():
    loop = _loop_before_close()
    loop.desk.inventory.update({HOTEL_PRADO: 0, HOTEL_SUR: 2})

    trace = asyncio.run(loop.step(CLOSE))

    assert f"HTTP 409 Conflict al reservar {HOTEL_PRADO}" in trace.observation
    assert "hotel sin reservar" in trace.observation
    assert f"{HOTEL_SUR} tiene cupo, pero no está reservado" in trace.observation
    assert loop.desk.inventory[HOTEL_SUR] == 2
    assert _failed_hotels(loop.memory) == [HOTEL_NORTE, HOTEL_PRADO]
    assert trace.drilldown_text == ASIDE_PASSAGE  # el resto del turno se completa


def test_conflict_on_close_without_alternatives_says_so():
    loop = _loop_before_close()
    loop.desk.inventory[HOTEL_PRADO] = 0

    trace = asyncio.run(loop.step(CLOSE))

    assert "No queda otro hotel con cupo." in trace.observation
