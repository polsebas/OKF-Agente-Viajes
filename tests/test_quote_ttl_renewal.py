"""Una cotización nueva trae su propia ventana de vigencia.

El precio puede repetirse. Lo que no puede repetirse es el plazo de la
observación anterior: si a los 80 s llega otra oferta de 45 € válida por
10 s, vence a los 90 s. Retransmitir el payload ya vencido no la revive.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from memory.memgraph_adapters import MemGraphRAGV2Adapter
from memory.protocol import FactWrite

T0 = datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc)
OFFER = "La Rochelle"
PRICE = "45 EUR"
QUERY = "precio 45 EUR"


def _at(seconds: int) -> datetime:
    return T0 + timedelta(seconds=seconds)


def _quote(
    *,
    as_of: datetime,
    ttl_seconds: int | None,
    passage: str,
    prompt_text: str | None = None,
) -> FactWrite:
    return FactWrite(
        passage=passage,
        head=OFFER,
        head_type="Offer",
        relation="QUOTED_PRICE",
        tail=PRICE,
        tail_type="Price",
        schema_text="oferta cotizacion precio",
        prompt_text=prompt_text or f"Oferta QUOTED_PRICE {PRICE}",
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
    assert len(adapter.memory.passages) == 1
    assert replayed.passage_ids == ["pas-quoted_price-001"]


def test_equal_as_of_does_not_replace_ttl():
    adapter = MemGraphRAGV2Adapter()
    asyncio.run(
        adapter.awrite(_quote(as_of=T0, ttl_seconds=60, passage="Primera cotización: 45 EUR."))
    )
    asyncio.run(
        adapter.awrite(
            _quote(as_of=T0, ttl_seconds=10, passage="Misma marca de tiempo, otro plazo.")
        )
    )

    stored = _stored(adapter)
    assert stored.created_at == T0
    assert stored.ttl_seconds == 60
    assert stored.is_invalidated is False


def test_late_older_observation_does_not_rewind_the_window():
    adapter = MemGraphRAGV2Adapter()
    asyncio.run(
        adapter.awrite(
            _quote(as_of=_at(80), ttl_seconds=10, passage="Cotización vigente a los 80 s.")
        )
    )
    asyncio.run(
        adapter.awrite(_quote(as_of=T0, ttl_seconds=60, passage="Observación vieja llegada tarde."))
    )

    stored = _stored(adapter)
    assert stored.created_at == _at(80)
    assert stored.ttl_seconds == 10
    assert stored.is_suppressed(_at(90))
    assert PRICE not in _prompt(adapter, _at(95))


def test_later_quote_clears_invalidation_and_opens_its_window():
    adapter = MemGraphRAGV2Adapter()
    original = _quote(as_of=T0, ttl_seconds=60, passage="Primera cotización: 45 EUR, vale 60 s.")
    asyncio.run(adapter.awrite(original))
    _stored(adapter).is_invalidated = True
    assert PRICE not in _prompt(adapter, T0)

    asyncio.run(adapter.awrite(original))
    replayed = _stored(adapter)
    assert replayed.is_invalidated is True
    assert replayed.ttl_seconds == 60
    assert PRICE not in _prompt(adapter, T0)

    asyncio.run(
        adapter.awrite(
            _quote(
                as_of=_at(80),
                ttl_seconds=10,
                passage="Cotización independiente: 45 EUR, vale 10 s.",
            )
        )
    )
    renewed = _stored(adapter)
    assert renewed.is_invalidated is False
    assert renewed.created_at == _at(80)
    assert renewed.ttl_seconds == 10
    assert PRICE in _prompt(adapter, _at(80))
    assert renewed.is_suppressed(_at(95))
    assert PRICE not in _prompt(adapter, _at(95))


def test_renewal_keeps_prior_metadata_keys():
    adapter = MemGraphRAGV2Adapter()
    asyncio.run(
        adapter.awrite(
            _quote(
                as_of=T0,
                ttl_seconds=60,
                passage="Primera cotización: 45 EUR.",
                prompt_text="Oferta inicial 45 EUR",
            )
        )
    )
    first_meta = _stored(adapter).metadata
    first_meta["quote_id"] = "q-1"

    asyncio.run(
        adapter.awrite(
            _quote(
                as_of=_at(80),
                ttl_seconds=10,
                passage="Cotización independiente: 45 EUR.",
                prompt_text="Oferta renovada 45 EUR",
            )
        )
    )
    renewed = _stored(adapter)
    assert renewed.metadata["quote_id"] == "q-1"
    assert renewed.metadata["prompt_text"] == "Oferta renovada 45 EUR"
    assert renewed.metadata is not first_meta
    assert first_meta["prompt_text"] == "Oferta inicial 45 EUR"


def test_mixed_naive_and_aware_timestamps_open_a_new_window():
    adapter = MemGraphRAGV2Adapter()
    naive_t0 = datetime(2026, 12, 29, 12, 0)
    asyncio.run(
        adapter.awrite(_quote(as_of=naive_t0, ttl_seconds=60, passage="Cotización naive."))
    )
    asyncio.run(
        adapter.awrite(
            _quote(as_of=_at(80), ttl_seconds=10, passage="Cotización aware posterior.")
        )
    )

    renewed = _stored(adapter)
    assert renewed.ttl_seconds == 10
    assert not renewed.is_suppressed(_at(89))
    assert renewed.is_suppressed(_at(95))
    assert PRICE not in _prompt(adapter, _at(95))


@pytest.mark.xfail(
    reason=(
        "Sin quote_id / source_event_id, un replay sellado con el as_of de llegada "
        "se trata como cotización nueva y revive la oferta vencida. Refs #9."
    ),
    strict=True,
)
def test_arrival_stamped_replay_does_not_revive_expired_quote():
    adapter = MemGraphRAGV2Adapter()
    asyncio.run(
        adapter.awrite(_quote(as_of=T0, ttl_seconds=60, passage="Primera cotización: 45 EUR."))
    )
    assert _stored(adapter).is_suppressed(_at(80))

    # Retransmisión del mismo payload, sellada con el reloj de llegada.
    asyncio.run(
        adapter.awrite(
            _quote(as_of=_at(80), ttl_seconds=60, passage="Primera cotización: 45 EUR.")
        )
    )

    replayed = _stored(adapter)
    assert replayed.created_at == T0
    assert replayed.ttl_seconds == 60
    assert replayed.is_suppressed(_at(80))
    assert PRICE not in _prompt(adapter, _at(80))
    assert replayed.is_suppressed(_at(95))
    assert PRICE not in _prompt(adapter, _at(95))


def test_new_quote_expired_at_query_as_of_is_not_retrieved():
    adapter = MemGraphRAGV2Adapter()
    asyncio.run(
        adapter.awrite(_quote(as_of=T0, ttl_seconds=60, passage="Primera cotización: 45 EUR."))
    )
    asyncio.run(
        adapter.awrite(
            _quote(
                as_of=_at(80),
                ttl_seconds=10,
                passage="Cotización independiente: 45 EUR, vale 10 s.",
            )
        )
    )

    renewed = _stored(adapter)
    assert renewed.created_at == _at(80)
    assert renewed.ttl_seconds == 10
    assert renewed.is_suppressed(_at(95))
    assert PRICE not in _prompt(adapter, _at(95))


def test_repeated_replay_of_expired_quote_does_not_change_retrieval():
    adapter = MemGraphRAGV2Adapter()
    original = _quote(as_of=T0, ttl_seconds=60, passage="Primera cotización: 45 EUR, vale 60 s.")
    asyncio.run(adapter.awrite(original))
    first_passages = dict(adapter.memory.passages)
    first_ids = list(_stored(adapter).passage_ids)

    for _ in range(3):
        asyncio.run(adapter.awrite(original))

    replayed = _stored(adapter)
    assert adapter.memory.passages == first_passages
    assert replayed.passage_ids == first_ids
    assert replayed.created_at == T0
    assert replayed.ttl_seconds == 60
    assert replayed.is_suppressed(_at(80))
    assert PRICE not in _prompt(adapter, _at(80))
    assert PRICE not in _prompt(adapter, _at(95))
    assert PRICE in _prompt(adapter, _at(59))


def test_renewal_with_zero_ttl_expires_at_once():
    adapter = MemGraphRAGV2Adapter()
    asyncio.run(
        adapter.awrite(_quote(as_of=T0, ttl_seconds=60, passage="Primera cotización: 45 EUR."))
    )
    asyncio.run(
        adapter.awrite(_quote(as_of=_at(80), ttl_seconds=0, passage="Cotización con TTL 0."))
    )

    renewed = _stored(adapter)
    assert renewed.created_at == _at(80)
    assert renewed.ttl_seconds == 0
    assert renewed.is_suppressed(_at(80))
    assert PRICE not in _prompt(adapter, _at(80))


def test_renewal_without_ttl_does_not_expire():
    adapter = MemGraphRAGV2Adapter()
    asyncio.run(
        adapter.awrite(_quote(as_of=T0, ttl_seconds=60, passage="Primera cotización: 45 EUR."))
    )
    asyncio.run(
        adapter.awrite(
            _quote(as_of=_at(80), ttl_seconds=None, passage="Observación posterior sin TTL.")
        )
    )

    renewed = _stored(adapter)
    assert renewed.created_at == _at(80)
    assert renewed.ttl_seconds is None
    assert not renewed.is_suppressed(_at(95))
    assert PRICE in _prompt(adapter, _at(95))


def test_negative_ttl_is_rejected_before_writing_a_passage():
    adapter = MemGraphRAGV2Adapter()
    asyncio.run(
        adapter.awrite(_quote(as_of=T0, ttl_seconds=60, passage="Primera cotización: 45 EUR."))
    )

    with pytest.raises(ValueError, match="ttl_seconds"):
        asyncio.run(
            adapter.awrite(
                _quote(as_of=_at(80), ttl_seconds=-5, passage="Cotización con TTL negativo.")
            )
        )

    stored = _stored(adapter)
    assert stored.created_at == T0
    assert stored.ttl_seconds == 60
    assert len(adapter.memory.passages) == 1
