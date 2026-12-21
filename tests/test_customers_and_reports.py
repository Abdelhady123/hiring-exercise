from app import clock
from tests.conftest import place


def test_a_customer_sees_their_orders(client):
    place(client, {"KETTLE": 1}, customer_id="cust-7", request_id="a")
    place(client, {"SPOON": 3}, customer_id="cust-7", request_id="b")
    place(client, {"SPOON": 3}, customer_id="cust-8", request_id="a")
    customer = client.get("/customers/cust-7").json()
    assert [order["total"] for order in customer["orders"]] == [19.99, 3.00]
    assert customer["credit"] == 0


def test_shop_credit_adds_up(client):
    client.post("/customers/cust-7/credit", json={"amount": 5, "note": "Late delivery"})
    response = client.post("/customers/cust-7/credit", json={"amount": 2.5, "note": "Broken mug"})
    assert response.json() == {"customer_id": "cust-7", "credit": 7.50}
    assert client.get("/customers/cust-7").json()["credit"] == 7.50


def test_the_stock_of_every_product(client):
    place(client, {"KETTLE": 2})
    stock = client.get("/stock").json()
    assert stock["KETTLE"] == 998
    assert stock["TEAPOT"] == 1000


def test_the_daily_report(client):
    place(client, {"KETTLE": 1}, request_id="a")
    place(client, {"TEAPOT": 1, "SPOON": 3}, request_id="b")
    report = client.get("/reports/daily").json()
    assert report == {
        "date": clock.today(),
        "orders": 2,
        "revenue": 44.59,
        "units_sold": {"KETTLE": 1, "TEAPOT": 1, "SPOON": 3},
    }


def test_the_report_for_a_day_without_orders(client):
    report = client.get("/reports/daily", params={"date": "2020-01-01"}).json()
    assert report["orders"] == 0
    assert report["revenue"] == 0


def test_cancelled_orders_are_not_in_the_report(client):
    place(client, {"KETTLE": 1}, request_id="a")
    cancelled = place(client, {"GRINDER": 2, "KETTLE": 1}, request_id="b").json()
    place(client, {"TEAPOT": 1}, request_id="c")
    client.post("/orders/%d/cancel" % cancelled["order_id"])
    report = client.get("/reports/daily").json()
    assert report["orders"] == 2
    assert report["revenue"] == 41.59
    assert report["units_sold"] == {"KETTLE": 1, "TEAPOT": 1}


def test_revenue_adds_up_to_the_cent(client):
    for n in range(10):
        place(client, {"TEA-GREEN": 1, "FILTERS": 1}, request_id="r%d" % n)  # 4.01 + 1.58
    assert client.get("/reports/daily").json()["revenue"] == 55.90


def test_credit_up_to_25_is_allowed(client):
    client.post("/customers/cust-7/credit", json={"amount": 20, "note": "Late delivery"})
    response = client.post("/customers/cust-7/credit", json={"amount": 5, "note": "Broken mug"})
    assert response.status_code == 200
    assert response.json()["credit"] == 25.00


def test_credit_above_25_is_refused(client):
    client.post("/customers/cust-7/credit", json={"amount": 24.99, "note": "Late delivery"})
    response = client.post("/customers/cust-7/credit", json={"amount": 0.02, "note": "Sorry"})
    assert response.status_code == 409
    assert client.get("/customers/cust-7").json()["credit"] == 24.99


def test_one_credit_above_25_is_refused(client):
    assert client.post("/customers/cust-7/credit", json={"amount": 25.01, "note": "Big"}).status_code == 409
    assert client.get("/customers/cust-7").json()["credit"] == 0


def test_the_limit_is_per_customer(client):
    client.post("/customers/cust-7/credit", json={"amount": 25, "note": "Sorry"})
    assert client.post("/customers/cust-8/credit", json={"amount": 25, "note": "Sorry"}).status_code == 200


def test_credit_requests_at_the_same_time_cannot_pass_the_limit(client):
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(8) as pool:
        codes = list(pool.map(lambda n: client.post("/customers/cust-9/credit",
                                                    json={"amount": 10, "note": "n%d" % n}).status_code, range(8)))
    assert codes.count(200) == 2
    assert client.get("/customers/cust-9").json()["credit"] == 20.00
