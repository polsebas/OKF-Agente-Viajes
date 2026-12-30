"""Una cotización nueva trae su propia ventana de vigencia.

El precio puede repetirse. Lo que no puede repetirse es el plazo de la
observación anterior: si a los 80 s llega otra oferta de 45 € válida por
10 s, vence a los 90 s. Retransmitir el payload ya vencido no la revive.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from memory.memgraph_adapters import MemGraphRAGV2Adapter
from memory.protocol import FactWrite

T0 = datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc)
OFFER = "La Rochelle"
PRICE = "45 EUR"
QUERY = "precio 45 EUR"


def _at(seconds: int) -> datetime:
    return T0 + timedelta(seconds=seconds)


def _quote(*, as_of: datetime, ttl_seconds: int, passage: str) -> FactWrite:
    return FactWrite(
        passage=passage,
        head=OFFER,
        head_type="Offer",
        relation="QUOTED_PRICE",
        tail=PRICE,
        tail_type="Price",
        schema_text="oferta cotizacion precio",
        prompt_text=f"Oferta QUOTED_PRICE {PRICE}",
        as_of=as_of,
        category="declarative",
        ttl_seconds=ttl_seconds,
    )


def _stored(adapter: MemGraphRAGV2Adapter):
    return next(iter(adapter.memory.facts.values()))


def _prompt(adapter: MemGraphRAGV2Adapter, as_of: datetime) -> str:
    return asyncio.run(adapter.aretrieve(QUERY, as_of=as_of)).prompt


def test_independent_requote_uses_its_own_ttl_window():
    adapter = MemGraphRAGV2Adapter()
    first = _quote(as_of=T0, ttl_seconds=60, passage="Primera cotización: 45 EUR, vale 60 s.")
    asyncio.run(adapter.awrite(first))

    live = _stored(adapter)
    assert live.ttl_seconds == 60
    assert live.created_at == T0
    assert not live.is_suppressed(_at(59))
    assert PRICE in _prompt(adapter, _at(59))
    assert live.is_suppressed(_at(60))
    assert PRICE not in _prompt(adapter, _at(60))

    second = _quote(
        as_of=_at(80),
        ttl_seconds=10,
        passage="Cotización independiente: 45 EUR, vale 10 s.",
    )
    asyncio.run(adapter.awrite(second))

    renewed = _stored(adapter)
    assert renewed.created_at == _at(80)
    assert renewed.ttl_seconds == 10
    assert not renewed.is_suppressed(_at(80))
    assert PRICE in _prompt(adapter, _at(80))
    assert not renewed.is_suppressed(_at(89))
    assert PRICE in _prompt(adapter, _at(89))
    # Vence a los 90 s: ni a los 140 s ni conservando los 60 s desde T=0.
    assert renewed.is_suppressed(_at(90))
    assert PRICE not in _prompt(adapter, _at(90))
    assert renewed.is_suppressed(_at(95))
    assert PRICE not in _prompt(adapter, _at(95))
    assert PRICE not in _prompt(adapter, _at(140))


def test_replaying_expired_quote_does_not_revive_it():
    adapter = MemGraphRAGV2Adapter()
    original = _quote(as_of=T0, ttl_seconds=60, passage="Primera cotización: 45 EUR, vale 60 s.")
    asyncio.run(adapter.awrite(original))
    assert _stored(adapter).is_suppressed(_at(80))
    assert PRICE not in _prompt(adapter, _at(80))

    # Mismo payload y misma vigencia original: es retransmisión, no una cotización nueva.
    asyncio.run(adapter.awrite(original))

    replayed = _stored(adapter)
    assert replayed.created_at == T0
    assert replayed.ttl_seconds == 60
    assert replayed.is_suppressed(_at(80))
    assert PRICE not in _prompt(adapter, _at(80))
    assert replayed.is_suppressed(_at(95))
    assert PRICE not in _prompt(adapter, _at(95))
