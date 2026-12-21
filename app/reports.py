"""The daily sales report that finance reads each morning."""

from decimal import Decimal

from app import db


def daily(date):
    """Orders and revenue for one day (date is text like 2026-11-03).

    Only confirmed orders count: a cancelled order was not sold.
    """
    orders = [order for order in db.orders_on(date) if order["status"] == "confirmed"]
    units = {}
    for order in orders:
        for line in order["lines"]:
            units[line["sku"]] = units.get(line["sku"], 0) + line["quantity"]
    revenue = sum((Decimal(str(order["total"])) for order in orders), Decimal(0))
    return {
        "date": date,
        "orders": len(orders),
        "revenue": float(revenue),
        "units_sold": units,
    }
