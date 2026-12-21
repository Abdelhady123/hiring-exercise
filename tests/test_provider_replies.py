"""Every kind of reply the provider can give to create_order, including ones the sandbox rarely sends."""

from types import SimpleNamespace

import provider
from tests.conftest import place


def fake_replies(monkeypatch, *replies):
    """Answer the next create_order calls with these fake replies, then call the real provider."""
    queue = list(replies)
    real = provider.create_order

    def create_order(reference, customer_id, items, amount_cents, timeout=1.0):
        if queue:
            return queue.pop(0)
        return real(reference, customer_id, items, amount_cents, timeout=timeout)

    monkeypatch.setattr(provider, "create_order", create_order)


def reply(status, **body):
    return SimpleNamespace(status=status, body=body, retry_after=None)


def test_short_waits_do_not_use_up_the_3_tries(client):
    provider.set_plan(["timeout", "timeout", ("busy", 0.05), "ok"])
    assert place(client, {"KETTLE": 1}).status_code == 201
    assert len(provider.list_orders().body["orders"]) == 1


def test_several_short_waits_in_a_row_still_succeed(client):
    provider.set_plan([("busy", 0.05)] * 3 + ["ok"])
    assert place(client, {"KETTLE": 1}).status_code == 201


def test_a_provider_that_never_stops_asking_to_wait_gives_503(client):
    provider.set_plan([("busy", 0.02)] * 20)
    response = place(client, {"KETTLE": 1})
    assert response.status_code == 503
    assert len(provider.calls()) == 6                 # 1 + 5 short waits waited out
    assert provider.list_orders().body["orders"] == []


def test_an_unexpected_error_reply_is_tried_again(client, monkeypatch):
    fake_replies(monkeypatch, reply(500, error="internal"))
    assert place(client, {"KETTLE": 1}).status_code == 201


def test_three_unexpected_error_replies_give_503(client, monkeypatch):
    fake_replies(monkeypatch, reply(500), reply(502), reply(500))
    assert place(client, {"KETTLE": 1}).status_code == 503


def test_an_invalid_request_is_not_called_out_of_stock(client, monkeypatch):
    fake_replies(monkeypatch, reply(422, error="invalid_amount"))
    response = place(client, {"KETTLE": 1})
    assert response.status_code == 502
    assert client.get("/customers/cust-1").json()["orders"] == []


def test_a_duplicate_reply_without_the_order_looks_it_up(client, monkeypatch):
    real = provider.create_order
    state = {"calls": 0}

    def timeout_then_bare_duplicate(reference, customer_id, items, amount_cents, timeout=1.0):
        state["calls"] += 1
        if state["calls"] == 1:
            real(reference, customer_id, items, amount_cents)   # processed...
            raise provider.ProviderTimeout()                    # ...but the reply was lost
        return reply(409, error="duplicate_reference")          # no order in the body

    monkeypatch.setattr(provider, "create_order", timeout_then_bare_duplicate)
    response = place(client, {"KETTLE": 1})
    assert response.status_code == 201
    assert len(provider.list_orders().body["orders"]) == 1
