"""Edge cases found in a QC pass over the tests: limits, boundaries and paths not covered elsewhere."""

import time
from datetime import datetime, timezone

import provider
from app import clock
from tests.conftest import place


def live_orders():
    return [o for o in provider.list_orders().body["orders"] if o["status"] == "live"]


# --- Trying the provider ------------------------------------------------------------

def test_the_provider_is_tried_exactly_3_times(client):
    provider.set_plan(["timeout"] * 5)
    assert place(client, {"KETTLE": 1}).status_code == 503
    assert len(provider.calls()) == 3


def test_a_wait_of_exactly_2_seconds_is_waited_out(client):
    provider.set_plan([("busy", 2)])
    started = time.monotonic()
    assert place(client, {"KETTLE": 1}).status_code == 201
    assert time.monotonic() - started >= 2


def test_orders_go_through_again_once_the_wait_is_over(client):
    provider.set_plan([("busy", 2.5)])
    response = place(client, {"KETTLE": 1}, request_id="a")
    assert response.status_code == 503 and response.headers["Retry-After"] == "3"
    time.sleep(2.6)
    assert place(client, {"KETTLE": 1}, request_id="b").status_code == 201


def test_the_same_request_after_a_503_can_still_succeed(client):
    provider.set_plan([("busy", 30)])
    assert place(client, {"KETTLE": 1}).status_code == 503
    from app import provider_client
    provider_client.clear_wait()               # as if the 30 seconds had passed
    provider.reset()
    response = place(client, {"KETTLE": 1})
    assert response.status_code == 201
    assert len(live_orders()) == 1


# --- What an order may contain ------------------------------------------------------

def test_quantity_must_be_between_1_and_1000(client):
    assert place(client, {"KETTLE": 0}, request_id="a").status_code == 422
    assert place(client, {"KETTLE": 1001}, request_id="b").status_code == 422
    assert place(client, {"KETTLE": 1000}, request_id="c").status_code == 201


def test_an_order_with_an_unknown_product_is_refused(client):
    response = client.post("/orders", json={"customer_id": "cust-1", "request_id": "r",
                                            "items": [{"sku": "SAMOVAR", "quantity": 1}]})
    assert response.status_code == 422
    assert provider.list_orders().body["orders"] == []


def test_an_order_without_items_or_request_id_is_refused(client):
    assert client.post("/orders", json={"customer_id": "c", "request_id": "r", "items": []}).status_code == 422
    assert client.post("/orders", json={"customer_id": "c",
                                        "items": [{"sku": "KETTLE", "quantity": 1}]}).status_code == 422


def test_a_product_listed_twice_in_an_order_is_one_line(client):
    response = client.post("/orders", json={"customer_id": "cust-1", "request_id": "r", "items": [
        {"sku": "COFFEE", "quantity": 1}, {"sku": "KETTLE", "quantity": 1}, {"sku": "COFFEE", "quantity": 3}]})
    order = response.json()
    assert [(line["sku"], line["quantity"]) for line in order["lines"]] == [("COFFEE", 4), ("KETTLE", 1)]
    assert order["total"] == 44.83
    at_provider = provider.get_order(order["provider_order_id"]).body["order"]
    assert at_provider["items"] == [{"sku": "COFFEE", "quantity": 4}, {"sku": "KETTLE", "quantity": 1}]


def test_money_is_returned_as_a_number(client):
    order = place(client, {"KETTLE": 1}).json()
    assert isinstance(order["total"], float) and order["total"] == 19.99
    assert isinstance(order["charged"], float)
    assert isinstance(order["lines"][0]["unit_price"], float)


def test_a_repeated_request_returns_exactly_the_same_order(client):
    first = place(client, {"KETTLE": 1, "MUG-SMALL": 3})
    second = place(client, {"KETTLE": 1, "MUG-SMALL": 3})
    assert (first.status_code, second.status_code) == (201, 200)
    assert second.json() == first.json()


# --- Out of stock and cancelling ----------------------------------------------------

def test_out_of_stock_stores_no_order(client):
    provider.reset(stock={"GRINDER": 0})
    assert place(client, {"GRINDER": 1}).status_code == 409
    assert client.get("/customers/cust-1").json()["orders"] == []
    assert live_orders() == []


def test_cancelling_an_order_that_does_not_exist(client):
    assert client.post("/orders/99999/cancel").status_code == 404


def test_cancelling_puts_all_the_stock_back(client):
    order = place(client, {"KETTLE": 2, "MUG-LARGE": 3}).json()
    client.post("/orders/%d/cancel" % order["order_id"])
    assert provider.stock("KETTLE") == 1000 and provider.stock("MUG-LARGE") == 1000


# --- Bigger carts -------------------------------------------------------------------

def test_a_thousand_of_each_deal(client):
    def total(items):
        return client.post("/price", json={"items": [{"sku": s, "quantity": q} for s, q in items.items()]}).json()["total"]
    assert total({"TEA-GREEN": 1000}) == 4010.00
    assert total({"MUG-SMALL": 1000}) == 3001.50          # 333 free
    assert total({"MUG-LARGE": 1, "MUG-MEDIUM": 1, "MUG-SMALL": 1}) == 14.50


# --- The report ---------------------------------------------------------------------

def test_the_report_covers_one_date_only(client, monkeypatch):
    for day, request_id in ((3, "a"), (4, "b"), (4, "c")):
        monkeypatch.setattr(clock, "now", lambda day=day: datetime(2026, 11, day, 12, 0, tzinfo=timezone.utc))
        place(client, {"KETTLE": 1}, request_id=request_id)
    assert client.get("/reports/daily", params={"date": "2026-11-03"}).json()["orders"] == 1
    assert client.get("/reports/daily", params={"date": "2026-11-04"}).json()["revenue"] == 39.98


def test_a_badly_written_date_is_refused(client):
    assert client.get("/reports/daily", params={"date": "3 November"}).status_code == 422


# --- Credit -------------------------------------------------------------------------

def test_credit_must_be_more_than_zero(client):
    assert client.post("/customers/cust-7/credit", json={"amount": 0, "note": "x"}).status_code == 422


def test_a_customer_at_the_limit_gets_no_more(client):
    client.post("/customers/cust-7/credit", json={"amount": 25, "note": "Sorry"})
    assert client.post("/customers/cust-7/credit", json={"amount": 0.01, "note": "x"}).status_code == 409
