"""What happens when the provider fails in ways the sandbox does not normally show."""

from types import SimpleNamespace

import provider
from app import db, repair
from tests.conftest import place


def reply(status, **body):
    return SimpleNamespace(status=status, body=body, retry_after=None)


# --- Cancelling ---------------------------------------------------------------------

def test_cancelling_when_the_provider_cannot_cancel_answers_503(client, monkeypatch):
    order = place(client, {"KETTLE": 1}).json()
    monkeypatch.setattr(provider, "cancel_order", lambda order_id: reply(500))
    assert client.post("/orders/%d/cancel" % order["order_id"]).status_code == 503
    assert client.get("/orders/%d" % order["order_id"]).json()["status"] == "confirmed"


def test_a_refund_that_fails_can_be_finished_by_cancelling_again(client, monkeypatch):
    order = place(client, {"KETTLE": 1}).json()
    real_set_amount = provider.set_amount
    monkeypatch.setattr(provider, "set_amount", lambda order_id, cents: reply(500))
    assert client.post("/orders/%d/cancel" % order["order_id"]).status_code == 503
    assert client.get("/orders/%d" % order["order_id"]).json()["status"] == "confirmed"   # not marked yet

    monkeypatch.setattr(provider, "set_amount", real_set_amount)
    cancelled = client.post("/orders/%d/cancel" % order["order_id"]).json()
    assert (cancelled["status"], cancelled["charged"]) == ("cancelled", 0)
    assert provider.get_order(order["provider_order_id"]).body["order"]["amount_cents"] == 0


# --- Creating -----------------------------------------------------------------------

def test_a_duplicate_reply_for_an_order_that_cannot_be_found_is_a_failed_try(client, monkeypatch):
    monkeypatch.setattr(provider, "create_order",
                        lambda reference, customer_id, items, amount_cents, timeout=1.0:
                        reply(409, error="duplicate_reference"))
    assert place(client, {"KETTLE": 1}).status_code == 503


# --- The repair command -------------------------------------------------------------

def test_the_repair_says_nothing_to_do_on_good_data(client, capsys):
    place(client, {"KETTLE": 1})
    repair.main()
    assert "nothing to do" in capsys.readouterr().out


def test_the_repair_reports_what_it_cannot_fix_and_fails(client, capsys):
    db.save_order("cust-1", "a", "P-999999",
                  [{"sku": "KETTLE", "quantity": 1, "unit_price": 19.99, "line_total": 19.99}], 19.99, 19.99)
    try:
        repair.main()
        raise AssertionError("the repair should have failed")
    except SystemExit as exit:
        assert exit.code == 1
    assert "PROBLEM: order 1001 has no live provider order" in capsys.readouterr().out


def test_the_repair_carries_on_when_rebilling_fails(client, monkeypatch):
    order = place(client, {"KETTLE": 1}).json()
    provider.set_amount(order["provider_order_id"], 1998)       # billed a cent short
    monkeypatch.setattr(provider, "set_amount", lambda order_id, cents: reply(422, error="invalid_amount"))
    done, problems = repair.repair()
    assert problems == ["order %d costs 19.99 but is billed 1998 cents" % order["order_id"]]


def test_charged_follows_the_provider_even_when_rebilling_fails(client, monkeypatch):
    order = place(client, {"KETTLE": 1}).json()
    provider.set_amount(order["provider_order_id"], 1998)
    monkeypatch.setattr(provider, "set_amount", lambda order_id, cents: reply(500))
    repair.repair()
    assert db.get_order(order["order_id"])["charged"] == 19.98


def test_no_claim_once_the_order_is_saved(client):
    from app import config
    place(client, {"KETTLE": 1})
    assert db.claim_purchase("cust-1", "req-1", "late-copy", config.CLAIM_STALE) is None
