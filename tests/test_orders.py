import provider
from tests.conftest import place


def test_an_order_is_created(client):
    response = place(client, {"TEAPOT": 1, "TEA-BLACK": 2})
    assert response.status_code == 201
    order = response.json()
    assert order["status"] == "confirmed"
    assert order["total"] == 29.20
    assert order["charged"] == 29.20
    assert [line["sku"] for line in order["lines"]] == ["TEAPOT", "TEA-BLACK"]


def test_the_provider_gets_the_order(client):
    order = place(client, {"TEAPOT": 1}).json()
    at_provider = provider.get_order(order["provider_order_id"]).body["order"]
    assert at_provider["items"] == [{"sku": "TEAPOT", "quantity": 1}]
    assert at_provider["amount_cents"] == 2160
    assert at_provider["status"] == "live"


def test_the_same_request_again_returns_the_same_order(client):
    first = place(client, {"GRINDER": 1})
    second = place(client, {"GRINDER": 1})
    assert second.status_code == 200
    assert second.json()["order_id"] == first.json()["order_id"]
    assert len(provider.list_orders().body["orders"]) == 1


def test_two_customers_can_use_the_same_request_id(client):
    first = place(client, {"GRINDER": 1}, customer_id="cust-1", request_id="abc")
    second = place(client, {"GRINDER": 1}, customer_id="cust-2", request_id="abc")
    assert second.status_code == 201
    assert second.json()["order_id"] != first.json()["order_id"]


def test_an_order_can_be_read_back(client):
    order = place(client, {"MUG-SMALL": 2}).json()
    assert client.get("/orders/%d" % order["order_id"]).json() == order


def test_an_order_that_does_not_exist(client):
    assert client.get("/orders/99999").status_code == 404


def test_out_of_stock(client):
    provider.reset(stock={"GRINDER": 1})
    response = place(client, {"GRINDER": 2})
    assert response.status_code == 409


def test_one_timeout_and_the_order_still_goes_through(client):
    provider.set_plan(["timeout", "ok"])
    response = place(client, {"KETTLE": 1})
    assert response.status_code == 201
    assert response.json()["status"] == "confirmed"


def test_the_provider_keeps_timing_out(client):
    provider.set_plan(["timeout", "timeout", "timeout"])
    assert place(client, {"KETTLE": 1}).status_code == 503


def test_a_short_wait_when_the_provider_is_busy(client):
    provider.set_plan([("busy", 0.01), "ok"])
    assert place(client, {"KETTLE": 1}).status_code == 201


def test_cancelling_an_order(client):
    order = place(client, {"GRINDER": 1}).json()
    assert provider.stock("GRINDER") == 999

    cancelled = client.post("/orders/%d/cancel" % order["order_id"]).json()
    assert cancelled["status"] == "cancelled"
    assert cancelled["charged"] == 0
    at_provider = provider.get_order(order["provider_order_id"]).body["order"]
    assert at_provider["status"] == "cancelled"
    assert at_provider["amount_cents"] == 0
    assert provider.stock("GRINDER") == 1000


def test_cancelling_twice_is_fine(client):
    order = place(client, {"GRINDER": 1}).json()
    client.post("/orders/%d/cancel" % order["order_id"])
    assert client.post("/orders/%d/cancel" % order["order_id"]).status_code == 200


# --- Timeouts never charge twice (complaints 1 and 2) -------------------------------

def live_orders():
    return [o for o in provider.list_orders().body["orders"] if o["status"] == "live"]


def test_a_timeout_does_not_make_a_second_order(client):
    provider.set_plan(["timeout", "ok"])
    order = place(client, {"KETTLE": 1, "TEA-BLACK": 2}).json()
    assert len(provider.list_orders().body["orders"]) == 1
    assert live_orders()[0]["id"] == order["provider_order_id"]
    assert live_orders()[0]["amount_cents"] == 2759


def test_two_timeouts_then_ok_is_still_one_order(client):
    provider.set_plan(["timeout", "timeout", "ok"])
    assert place(client, {"KETTLE": 1}).status_code == 201
    assert len(provider.list_orders().body["orders"]) == 1


def test_a_failed_order_leaves_nothing_live_or_billed(client):
    provider.set_plan(["timeout", "timeout", "timeout"])
    assert place(client, {"KETTLE": 1, "GRINDER": 1}).status_code == 503
    assert live_orders() == []
    assert all(o["amount_cents"] == 0 for o in provider.list_orders().body["orders"])
    assert provider.stock("KETTLE") == 1000
    assert provider.list_holds().body["holds"] == []


def test_trying_again_after_a_failure_charges_once(client):
    provider.set_plan(["timeout", "timeout", "timeout"])
    assert place(client, {"KETTLE": 1}).status_code == 503
    order = place(client, {"KETTLE": 1}).json()
    assert [o["id"] for o in live_orders()] == [order["provider_order_id"]]
    billed = sum(o["amount_cents"] for o in provider.list_orders(customer_id="cust-1").body["orders"])
    assert billed == 1999


def test_every_try_uses_the_same_reference(client):
    provider.set_plan(["timeout", "timeout", "ok"])
    place(client, {"KETTLE": 1})
    assert len({reference for reference, _ in provider.calls()}) == 1


# --- The amount billed (complaint 3b) ----------------------------------------------

def test_a_kettle_is_billed_1999_cents(client):
    order = place(client, {"KETTLE": 1}).json()
    assert provider.get_order(order["provider_order_id"]).body["order"]["amount_cents"] == 1999


def test_amounts_are_rounded_to_the_cent_not_cut_off(client):
    from app.provider_client import to_cents
    assert [to_cents(x) for x in (19.99, 0.29, 4.35, 1.005, 1509.62)] == [1999, 29, 435, 101, 150962]


# --- The provider asks us to wait (complaint 6) -------------------------------------

import time  # noqa: E402


def test_a_long_wait_answers_503_with_retry_after_at_once(client):
    provider.set_plan([("busy", 30)])
    started = time.monotonic()
    response = place(client, {"KETTLE": 1})
    assert response.status_code == 503
    assert response.headers["Retry-After"] == "30"
    assert time.monotonic() - started < 1
    assert len(provider.calls()) == 1          # no second call inside the wait


def test_retry_after_is_rounded_up(client):
    provider.set_plan([("busy", 2.2)])
    assert place(client, {"KETTLE": 1}).headers["Retry-After"] == "3"


def test_no_calls_at_all_while_the_wait_lasts(client):
    provider.set_plan([("busy", 30)])
    place(client, {"KETTLE": 1}, request_id="a")
    response = place(client, {"TEAPOT": 1}, customer_id="cust-2", request_id="b")
    assert response.status_code == 503
    assert 28 <= int(response.headers["Retry-After"]) <= 30
    assert len(provider.calls()) == 1
    assert provider.list_orders().body["orders"] == []


def test_a_wait_of_up_to_2_seconds_is_waited_out(client):
    provider.set_plan([("busy", 0.3)])
    started = time.monotonic()
    response = place(client, {"KETTLE": 1})
    assert response.status_code == 201
    assert time.monotonic() - started >= 0.3
    assert [what for _, what in provider.calls()] == ["busy", "ok"]   # never "too early"


def test_a_busy_provider_after_a_timeout_leaves_nothing_billed(client):
    provider.set_plan(["timeout", ("busy", 30)])
    assert place(client, {"KETTLE": 1}).status_code == 503
    assert all(o["status"] == "cancelled" and o["amount_cents"] == 0
               for o in provider.list_orders().body["orders"])


# --- A refused order keeps nothing on hold (complaint 5) ----------------------------

def test_a_refused_cart_holds_no_stock(client):
    provider.reset(stock={"GRINDER": 1})
    response = place(client, {"KETTLE": 2, "COFFEE": 1, "GRINDER": 2})
    assert response.status_code == 409
    assert provider.list_holds().body["holds"] == []
    assert provider.stock("KETTLE") == 1000
    assert provider.stock("COFFEE") == 1000
    assert provider.stock("GRINDER") == 1


def test_after_a_refusal_the_last_grinder_can_still_be_sold(client):
    provider.reset(stock={"GRINDER": 1, "TEAPOT": 0})
    assert place(client, {"GRINDER": 1, "TEAPOT": 1}, customer_id="cust-1").status_code == 409
    assert place(client, {"GRINDER": 1}, customer_id="cust-2").status_code == 201


def test_a_timeout_then_out_of_stock_leaves_nothing(client):
    provider.reset(stock={"TEAPOT": 0})
    provider.set_plan(["timeout"])
    assert place(client, {"KETTLE": 1, "TEAPOT": 1}).status_code == 409
    assert provider.list_holds().body["holds"] == []
    assert [o for o in provider.list_orders().body["orders"] if o["status"] == "live"] == []


# --- Order rules --------------------------------------------------------------------

def test_the_same_request_with_a_different_cart_is_refused(client):
    place(client, {"KETTLE": 1})
    response = place(client, {"KETTLE": 2})
    assert response.status_code == 409
    assert len(provider.list_orders().body["orders"]) == 1


def test_the_same_cart_written_differently_is_the_same_request(client):
    first = place(client, {"TEA-BLACK": 3}).json()
    again = client.post("/orders", json={"customer_id": "cust-1", "request_id": "req-1", "items": [
        {"sku": "TEA-BLACK", "quantity": 1}, {"sku": "TEA-BLACK", "quantity": 2}]})
    assert again.status_code == 200
    assert again.json()["order_id"] == first["order_id"]


def test_charged_is_what_the_provider_billed(client):
    order = place(client, {"KETTLE": 1, "COFFEE": 4}).json()
    billed = provider.get_order(order["provider_order_id"]).body["order"]["amount_cents"]
    assert billed == 4483
    assert order["charged"] == order["total"] == 44.83


def test_cancelling_when_the_provider_already_cancelled_still_refunds(client):
    order = place(client, {"GRINDER": 1}).json()
    provider.cancel_order(order["provider_order_id"])          # cancelled, but not refunded
    cancelled = client.post("/orders/%d/cancel" % order["order_id"]).json()
    assert cancelled["status"] == "cancelled"
    assert cancelled["charged"] == 0
    assert provider.get_order(order["provider_order_id"]).body["order"]["amount_cents"] == 0


def test_a_cancelled_request_sent_again_returns_the_cancelled_order(client):
    order = place(client, {"KETTLE": 1}).json()
    client.post("/orders/%d/cancel" % order["order_id"])
    again = place(client, {"KETTLE": 1})
    assert again.status_code == 200
    assert again.json()["status"] == "cancelled"
    assert len(provider.list_orders().body["orders"]) == 1


# --- The same request twice at the same moment -------------------------------------

def test_two_identical_requests_at_once_make_one_order(client):
    from concurrent.futures import ThreadPoolExecutor
    provider.set_plan(["slow", "slow"])
    with ThreadPoolExecutor(2) as pool:
        responses = list(pool.map(lambda _: place(client, {"KETTLE": 1}), range(2)))
    assert sorted(r.status_code for r in responses) == [200, 201]
    assert responses[0].json()["order_id"] == responses[1].json()["order_id"]
    assert len(provider.list_orders().body["orders"]) == 1


def test_many_copies_at_once_charge_once(client):
    from concurrent.futures import ThreadPoolExecutor
    provider.set_plan(["slow"] * 8)
    with ThreadPoolExecutor(8) as pool:
        responses = list(pool.map(lambda _: place(client, {"GRINDER": 1}), range(8)))
    assert sorted(r.status_code for r in responses) == [200] * 7 + [201]
    assert sum(o["amount_cents"] for o in provider.list_orders().body["orders"]) == 3490


def test_different_purchases_at_once_are_all_made(client):
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(6) as pool:
        responses = list(pool.map(lambda n: place(client, {"KETTLE": 1}, request_id="r%d" % n), range(6)))
    assert [r.status_code for r in responses] == [201] * 6
    assert len(provider.list_orders().body["orders"]) == 6


# --- The wait is shared by every worker and survives a restart ----------------------

def test_the_wait_is_kept_in_the_database(client):
    from app import db
    provider.set_plan([("busy", 30)])
    place(client, {"KETTLE": 1}, request_id="a")
    assert 28 <= db.provider_wait_until() - time.time() <= 30


def test_a_wait_set_by_another_worker_is_respected(client):
    from app import db
    db.extend_provider_wait(time.time() + 20)          # as another worker would after a 429
    response = place(client, {"KETTLE": 1})
    assert response.status_code == 503
    assert 19 <= int(response.headers["Retry-After"]) <= 20
    assert provider.calls() == []


def test_a_shorter_wait_never_shortens_a_longer_one(client):
    from app import db
    db.extend_provider_wait(time.time() + 20)
    db.extend_provider_wait(time.time() + 5)
    assert db.provider_wait_until() - time.time() > 19
