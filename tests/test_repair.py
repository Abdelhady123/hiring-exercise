"""The repair, on a small made-up week that has every kind of problem in it."""

import provider
from app import db, repair
from app.repair import check


def old_order(customer_id, request_id, cart, total, billed_cents, status="live"):
    """Store an order the way the old service did, with its provider order."""
    reference = "ref-%s-%s-%d" % (customer_id, request_id, len(provider.list_orders().body["orders"]))
    items = [{"sku": sku, "quantity": quantity} for sku, quantity in cart.items()]
    at_provider = provider.create_order(reference, customer_id, items, billed_cents).body["order"]
    lines = [{"sku": sku, "quantity": quantity, "unit_price": 0, "line_total": 0} for sku, quantity in cart.items()]
    order_id = db.save_order(customer_id, request_id, at_provider["id"], lines, total, total)
    return order_id, at_provider


def broken_week():
    # Complaint 3a: four bags of coffee at the old price.
    coffee, _ = old_order("cust-1", "a", {"COFFEE": 4}, 24.82, 2482)
    # Complaint 3b: a kettle billed 1998 cents.
    kettle, _ = old_order("cust-2", "a", {"KETTLE": 1}, 19.99, 1998)
    # Complaint 4: six mugs, paid for five.
    mugs, _ = old_order("cust-3", "a", {"MUG-MEDIUM": 6}, 30.00, 3000)
    # Complaints 1 and 2: a timed-out try left an extra billed order at the provider.
    provider.create_order("timed-out-try", "cust-4", [{"sku": "KETTLE", "quantity": 1}], 1998)
    kept, _ = old_order("cust-4", "a", {"KETTLE": 1}, 19.99, 1998)
    # Told it failed and never tried again: billed, but no order of ours.
    provider.create_order("failed-purchase", "cust-5", [{"sku": "TEAPOT", "quantity": 1}], 2160)
    # One purchase stored twice.
    first, _ = old_order("cust-6", "a", {"TEA-BLACK": 2}, 7.60, 760)
    second, _ = old_order("cust-6", "a", {"TEA-BLACK": 2}, 7.60, 760)
    # Complaint 5: stock held by a refused cart.
    provider.create_order("refused", "cust-7", [{"sku": "GRINDER", "quantity": 1},
                                                 {"sku": "TEAPOT", "quantity": 10**6}], 100)
    return {"coffee": coffee, "kettle": kettle, "mugs": mugs, "kept": kept, "first": first, "second": second}


def test_the_made_up_week_is_broken(client):
    broken_week()
    assert len(check()) >= 6


def test_repair_puts_everything_right(client):
    ids = broken_week()
    done, problems = repair.repair()
    assert problems == []

    coffee = db.get_order(ids["coffee"])
    assert coffee["total"] == coffee["charged"] == 24.84
    assert coffee["lines"] == [{"sku": "COFFEE", "quantity": 4, "unit_price": 7.30, "line_total": 24.84}]
    assert provider.get_order(coffee["provider_order_id"]).body["order"]["amount_cents"] == 2484

    kettle = db.get_order(ids["kettle"])
    assert provider.get_order(kettle["provider_order_id"]).body["order"]["amount_cents"] == 1999

    mugs = db.get_order(ids["mugs"])
    assert mugs["total"] == mugs["charged"] == 24.00
    assert provider.get_order(mugs["provider_order_id"]).body["order"]["amount_cents"] == 2400

    for reference in ("timed-out-try", "failed-purchase"):
        extra = provider.find_order(reference).body["order"]
        assert (extra["status"], extra["amount_cents"]) == ("cancelled", 0)
    assert db.get_order(ids["kept"])["status"] == "confirmed"

    assert db.get_order(ids["first"])["status"] == "confirmed"
    second = db.get_order(ids["second"])
    assert (second["status"], second["charged"]) == ("cancelled", 0)
    assert provider.get_order(second["provider_order_id"]).body["order"]["amount_cents"] == 0

    assert provider.list_holds().body["holds"] == []
    assert provider.stock("GRINDER") == 1000


def test_repair_twice_changes_nothing_the_second_time(client):
    broken_week()
    repair.repair()
    orders_after_first = provider.list_orders().body["orders"]
    done, problems = repair.repair()
    assert done == {} and problems == []
    assert provider.list_orders().body["orders"] == orders_after_first


def test_the_service_works_after_the_repair(client):
    from tests.conftest import place
    broken_week()
    repair.repair()
    again = place(client, {"TEA-BLACK": 2}, customer_id="cust-6", request_id="a")
    assert again.status_code == 200
    assert again.json()["status"] == "confirmed"
    assert place(client, {"KETTLE": 1}, customer_id="cust-9", request_id="new").status_code == 201
    assert repair.repair() == ({}, [])


def test_repair_on_an_empty_database(client):
    assert repair.repair() == ({}, [])


def test_an_order_the_provider_cancelled_is_cancelled_here_too(client):
    order_id, at_provider = old_order("cust-1", "a", {"KETTLE": 1}, 19.99, 1999)
    provider.cancel_order(at_provider["id"])
    done, problems = repair.repair()
    assert problems == []
    order = db.get_order(order_id)
    assert (order["status"], order["charged"]) == ("cancelled", 0)
    assert provider.get_order(at_provider["id"]).body["order"]["amount_cents"] == 0


def test_a_cancelled_order_still_billed_is_refunded(client):
    order_id, at_provider = old_order("cust-1", "a", {"KETTLE": 1}, 19.99, 1999)
    db.mark_cancelled(order_id)                      # ours says cancelled, the provider was never told
    done, problems = repair.repair()
    assert problems == []
    theirs = provider.get_order(at_provider["id"]).body["order"]
    assert (theirs["status"], theirs["amount_cents"]) == ("cancelled", 0)


def test_no_order_is_ever_deleted(client):
    broken_week()
    before = [order["order_id"] for order in repair.all_orders()]
    repair.repair()
    assert [order["order_id"] for order in repair.all_orders()] == before


def test_the_repair_command_on_a_copy_of_the_real_data(tmp_path):
    """Runs `python -m app.repair` twice, the way it will be run, on a copy of data/original."""
    import os
    import shutil
    import subprocess
    import sys
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for name in ("orders.db", "provider-state.json", "service.log"):
        shutil.copy(os.path.join(root, "data", "original", name), tmp_path / name)
    env = dict(os.environ, ORDERS_DB=str(tmp_path / "orders.db"),
               PROVIDER_STATE=str(tmp_path / "provider-state.json"), SERVICE_LOG=str(tmp_path / "service.log"))

    def run():
        return subprocess.run([sys.executable, "-m", "app.repair"], cwd=root, env=env,
                              capture_output=True, text=True, timeout=120)

    first, second = run(), run()
    assert first.returncode == 0, first.stdout + first.stderr
    assert "extra_provider_orders_cancelled=54" in first.stdout
    assert "holds_released=22" in first.stdout
    assert second.returncode == 0 and "nothing to do" in second.stdout
    assert " repair " in (tmp_path / "service.log").read_text()
