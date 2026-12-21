"""Works out what a cart costs, applying the deals in catalog.py.

All the sums are done in Decimal, so 4.005 really is 4.005 and rounds up to
4.01. Prices go out as plain floats with two decimals, which the API returns.
"""

from decimal import ROUND_HALF_UP, Decimal

from app.catalog import DEALS, PRODUCTS, find_deal

CENT = Decimal("0.01")


def price_cart(items):
    """Price a cart.

    items is a list of {"sku": ..., "quantity": ...}.
    Returns {"lines": [...], "total": ...} with one line per product:
    {"sku", "quantity", "unit_price", "line_total"}.
    """
    lines = []
    for sku, quantity in merge_quantities(items).items():
        unit_price = money(PRODUCTS[sku]["price"])
        deal = find_deal(sku)
        if deal is not None and deal["type"] == "percent_off":
            line_total = percent_off(unit_price, quantity, deal["percent"])
        elif deal is not None and deal["type"] == "multi_buy":
            line_total = multi_buy(unit_price, quantity, deal["quantity"], money(deal["price"]))
        else:
            line_total = unit_price * quantity
        lines.append({"sku": sku, "quantity": quantity, "unit_price": unit_price, "line_total": line_total})

    for deal in DEALS:
        if deal["type"] == "buy_get_free":
            apply_buy_get_free(lines, deal)

    total = sum((line["line_total"] for line in lines), Decimal(0))
    for line in lines:
        line["unit_price"] = as_float(line["unit_price"])
        line["line_total"] = as_float(line["line_total"])
    return {"lines": lines, "total": as_float(total)}


def merge_quantities(items):
    """Add up the quantity per product, in case a product is listed twice."""
    quantities = {}
    for item in items:
        quantities[item["sku"]] = quantities.get(item["sku"], 0) + item["quantity"]
    return quantities


def percent_off(unit_price, quantity, percent):
    """The discount is taken off one unit, rounded to the cent (half up), then times the quantity."""
    one = (unit_price * (100 - Decimal(percent)) / 100).quantize(CENT, rounding=ROUND_HALF_UP)
    return one * quantity


def multi_buy(unit_price, quantity, deal_quantity, deal_price):
    """e.g. 3 for 3.00: full sets cost the deal price, the rest the normal price."""
    sets, left_over = divmod(quantity, deal_quantity)
    return sets * deal_price + left_over * unit_price


def apply_buy_get_free(lines, deal):
    """Mix and match across the deal's products, e.g. buy 2, get 1 free.

    Every group of buy + free units in the order gives `free` units free, and the
    free ones are the cheapest units in the deal.
    """
    in_deal = [line for line in lines if line["sku"] in deal["skus"]]
    units = sum(line["quantity"] for line in in_deal)
    free_units = units // (deal["buy"] + deal["free"]) * deal["free"]
    for line in sorted(in_deal, key=lambda line: line["unit_price"]):
        if free_units == 0:
            break
        free_here = min(free_units, line["quantity"])
        line["line_total"] -= line["unit_price"] * free_here
        free_units -= free_here


def money(value):
    return Decimal(str(value)).quantize(CENT)


def as_float(value):
    return float(value.quantize(CENT, rounding=ROUND_HALF_UP))
