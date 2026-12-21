def price(client, items):
    cart = [{"sku": sku, "quantity": quantity} for sku, quantity in items.items()]
    response = client.post("/price", json={"items": cart})
    assert response.status_code == 200
    return response.json()


def test_a_single_item_costs_its_price(client):
    assert price(client, {"KETTLE": 1})["total"] == 19.99


def test_items_without_a_deal_add_up(client):
    assert price(client, {"KETTLE": 1, "TEA-BLACK": 2, "GRINDER": 1})["total"] == 62.49


def test_percent_off(client):
    assert price(client, {"TEAPOT": 1})["total"] == 21.60


def test_three_teaspoons_for_three(client):
    assert price(client, {"SPOON": 3})["total"] == 3.00


def test_a_fourth_teaspoon_costs_the_normal_price(client):
    assert price(client, {"SPOON": 4})["total"] == 4.20


def test_buy_two_mugs_get_the_cheapest_free(client):
    priced = price(client, {"MUG-LARGE": 2, "MUG-SMALL": 1})
    assert priced["total"] == 17.00


def test_two_mugs_are_not_enough_for_the_deal(client):
    assert price(client, {"MUG-LARGE": 1, "MUG-MEDIUM": 1})["total"] == 14.50


def test_the_total_is_the_sum_of_the_lines(client):
    priced = price(client, {"KETTLE": 1, "TEAPOT": 2, "SPOON": 5})
    assert priced["total"] == round(sum(line["line_total"] for line in priced["lines"]), 2)


def test_a_product_listed_twice_becomes_one_line(client):
    response = client.post("/price", json={"items": [{"sku": "TEA-BLACK", "quantity": 1},
                                                    {"sku": "TEA-BLACK", "quantity": 2}]})
    assert response.json()["lines"] == [
        {"sku": "TEA-BLACK", "quantity": 3, "unit_price": 3.80, "line_total": 11.40}
    ]


def test_an_unknown_product_is_refused(client):
    response = client.post("/price", json={"items": [{"sku": "SAMOVAR", "quantity": 1}]})
    assert response.status_code == 422


# --- Percent off is per unit, rounded half up (complaint 3a) ------------------------

def test_four_bags_of_coffee(client):
    # 7.30 less 15% is 6.205 -> 6.21 each, so four are 24.84 (not 24.82).
    assert price(client, {"COFFEE": 4})["total"] == 24.84


def test_green_tea_rounds_half_a_cent_up(client):
    assert price(client, {"TEA-GREEN": 1})["total"] == 4.01
    assert price(client, {"TEA-GREEN": 3})["total"] == 12.03


def test_filters_and_teapots(client):
    assert price(client, {"FILTERS": 3})["total"] == 4.74      # 1.575 -> 1.58 each
    assert price(client, {"TEAPOT": 3})["total"] == 64.80


def test_a_line_shows_the_list_price_and_its_total(client):
    assert price(client, {"COFFEE": 4})["lines"] == [
        {"sku": "COFFEE", "quantity": 4, "unit_price": 7.30, "line_total": 24.84}
    ]


def test_many_teaspoons(client):
    assert price(client, {"SPOON": 7})["total"] == 7.20
    assert price(client, {"SPOON": 1000})["total"] == 1000.20


# --- Buy 2, get 1 free counts every mug (complaint 4) -------------------------------

def test_six_medium_mugs_pay_for_four(client):
    assert price(client, {"MUG-MEDIUM": 6})["total"] == 24.00


def test_five_mugs_get_one_free(client):
    assert price(client, {"MUG-MEDIUM": 5})["total"] == 24.00


def test_the_two_cheapest_mugs_are_free_across_sizes(client):
    priced = price(client, {"MUG-LARGE": 4, "MUG-SMALL": 1, "MUG-MEDIUM": 1})
    # Six mugs: the small (4.50) and the medium (6.00) are free.
    assert priced["total"] == 34.00
    assert {line["sku"]: line["line_total"] for line in priced["lines"]} == {
        "MUG-LARGE": 34.00, "MUG-SMALL": 0.00, "MUG-MEDIUM": 0.00,
    }


def test_free_mugs_can_spill_into_the_next_size(client):
    priced = price(client, {"MUG-LARGE": 3, "MUG-SMALL": 1, "MUG-MEDIUM": 2})
    # Two free: the small and one medium.
    assert {line["sku"]: line["line_total"] for line in priced["lines"]} == {
        "MUG-LARGE": 25.50, "MUG-SMALL": 0.00, "MUG-MEDIUM": 6.00,
    }


def test_mugs_with_other_products(client):
    assert price(client, {"MUG-SMALL": 3, "KETTLE": 1, "COFFEE": 2})["total"] == 9.00 + 19.99 + 12.42


def test_lines_and_totals_are_whole_cents(client):
    priced = price(client, {"TEA-GREEN": 7, "FILTERS": 9, "COFFEE": 11, "TEAPOT": 3, "SPOON": 8,
                            "MUG-LARGE": 2, "MUG-SMALL": 5})
    for line in priced["lines"]:
        assert round(line["line_total"], 2) == line["line_total"]
    assert priced["total"] == round(sum(line["line_total"] for line in priced["lines"]), 2)
