"""One purchase is placed once, even across workers and after a crash (the claim lives in the database)."""

import threading
import time

import pytest

import provider
from app import config, db, orders
from tests.conftest import place


def make_stale(customer_id="cust-1", request_id="req-1"):
    connection = db.connect()
    connection.execute("UPDATE purchases SET claimed_at = claimed_at - 3600 WHERE customer_id = ? AND request_id = ?",
                       (customer_id, request_id))
    connection.commit()
    connection.close()


def claims():
    connection = db.connect()
    rows = connection.execute("SELECT * FROM purchases").fetchall()
    connection.close()
    return [dict(row) for row in rows]


def test_a_finished_order_leaves_no_claim(client):
    place(client, {"KETTLE": 1})
    assert claims() == []


def test_a_copy_waits_for_another_worker_and_gets_its_order(client):
    # Another worker has claimed this purchase and is talking to the provider.
    assert db.claim_purchase("cust-1", "req-1", "ref-other", config.CLAIM_STALE) == "ref-other"

    def other_worker_finishes():
        time.sleep(0.3)
        at_provider = provider.create_order("ref-other", "cust-1", [{"sku": "KETTLE", "quantity": 1}], 1999)
        db.save_order("cust-1", "req-1", at_provider.body["order"]["id"],
                      [{"sku": "KETTLE", "quantity": 1, "unit_price": 19.99, "line_total": 19.99}], 19.99, 19.99)

    worker = threading.Thread(target=other_worker_finishes)
    worker.start()
    response = place(client, {"KETTLE": 1})
    worker.join()
    assert response.status_code == 200
    assert len(provider.list_orders().body["orders"]) == 1


def test_a_copy_gives_up_if_the_other_worker_takes_too_long(client, monkeypatch):
    monkeypatch.setattr(config, "CLAIM_WAIT", 0.2)
    db.claim_purchase("cust-1", "req-1", "ref-other", config.CLAIM_STALE)
    assert place(client, {"KETTLE": 1}).status_code == 503
    assert provider.calls() == []


def test_after_a_crash_the_retry_finds_the_order_instead_of_making_another(client):
    # A worker claimed the purchase, the provider made the order, then the worker died.
    db.claim_purchase("cust-1", "req-1", "ref-dead", config.CLAIM_STALE)
    provider.create_order("ref-dead", "cust-1", [{"sku": "KETTLE", "quantity": 1}], 1999)
    make_stale()
    response = place(client, {"KETTLE": 1})
    assert response.status_code == 201
    assert len(provider.list_orders().body["orders"]) == 1
    assert response.json()["provider_order_id"] == provider.find_order("ref-dead").body["order"]["id"]
    assert claims() == []


def test_a_crash_while_saving_keeps_the_claim_and_the_retry_charges_once(client, monkeypatch):
    real_save = db.save_order

    def crash(*args, **kwargs):
        raise RuntimeError("disk full")

    monkeypatch.setattr(db, "save_order", crash)
    with pytest.raises(RuntimeError):
        orders.create_order("cust-1", "req-1", [{"sku": "KETTLE", "quantity": 1}])
    assert len(claims()) == 1                       # kept: the reference is still needed

    monkeypatch.setattr(db, "save_order", real_save)
    make_stale()
    order, created = orders.create_order("cust-1", "req-1", [{"sku": "KETTLE", "quantity": 1}])
    assert created
    assert len(provider.list_orders().body["orders"]) == 1


def test_a_dead_claim_whose_order_was_undone_starts_afresh(client):
    db.claim_purchase("cust-1", "req-1", "ref-dead", config.CLAIM_STALE)
    made = provider.create_order("ref-dead", "cust-1", [{"sku": "KETTLE", "quantity": 1}], 1999).body["order"]
    provider.cancel_order(made["id"])
    provider.set_amount(made["id"], 0)
    make_stale()
    assert place(client, {"KETTLE": 1}).status_code == 503       # the old reference cannot be used
    response = place(client, {"KETTLE": 1})                      # the next try uses a new one
    assert response.status_code == 201
    live = [o for o in provider.list_orders().body["orders"] if o["status"] == "live"]
    assert [o["id"] for o in live] == [response.json()["provider_order_id"]]


def test_an_out_of_stock_refusal_frees_the_purchase(client):
    provider.reset(stock={"GRINDER": 0})
    assert place(client, {"GRINDER": 1}).status_code == 409
    assert claims() == []


def test_a_fresh_claim_is_not_taken_over(client):
    assert db.claim_purchase("c", "r", "ref-1", config.CLAIM_STALE) == "ref-1"
    assert db.claim_purchase("c", "r", "ref-2", config.CLAIM_STALE) is None
    assert db.claim_purchase("c", "r", "ref-3", stale_after=-1) == "ref-1"     # stale: keeps its reference
