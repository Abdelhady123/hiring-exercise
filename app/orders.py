"""Creates and cancels orders."""

import threading

from app import db, log, pricing, provider_client
from app.provider_client import OutOfStock, ProviderBusy, ProviderUnavailable  # noqa: F401  (main.py catches these)


class NoSuchOrder(Exception):
    pass


class DifferentCart(Exception):
    """This customer already used this request_id for a different cart."""


# One purchase (customer + request_id) is handled by one thread at a time, so
# two copies of a request arriving together make one order. A fixed set of
# locks keeps memory flat; two purchases sharing a lock only wait for each other.
_purchase_locks = [threading.Lock() for _ in range(256)]


def _lock_for(customer_id, request_id):
    return _purchase_locks[hash((customer_id, request_id)) % len(_purchase_locks)]


def create_order(customer_id, request_id, items):
    """Returns (order, created). created is False if the order already existed."""
    with _lock_for(customer_id, request_id):
        return _create_order(customer_id, request_id, items)


def _create_order(customer_id, request_id, items):
    log.info("orders", "request", customer=customer_id, request_id=request_id,
             items=",".join("%s:%d" % (item["sku"], item["quantity"]) for item in items))

    existing = db.find_order(customer_id, request_id)
    if existing is not None:
        if not same_cart(existing, items):
            log.info("orders", "refused", reason="different_cart", order=existing["order_id"])
            raise DifferentCart()
        log.info("orders", "seen_before", order=existing["order_id"])
        return existing, False

    priced = pricing.price_cart(items)
    try:
        provider_order = provider_client.place_order(customer_id, priced)
    except OutOfStock as refused:
        log.info("orders", "refused", reason="out_of_stock", sku=refused)
        raise
    except ProviderBusy as busy:
        log.error("orders", "failed", reason="provider_busy", retry_after=busy.retry_after,
                  customer=customer_id, request_id=request_id)
        raise
    except ProviderUnavailable:
        log.error("orders", "failed", reason="provider_unavailable", customer=customer_id, request_id=request_id)
        raise

    # charged is what the provider really billed, not what we meant to bill.
    charged = provider_order["amount_cents"] / 100
    order_id = db.save_order(customer_id, request_id, provider_order["id"], priced["lines"], priced["total"], charged)
    log.info("orders", "stored", order=order_id, total=priced["total"], provider_order=provider_order["id"])
    return db.get_order(order_id), True


def cancel_order(order_id):
    """The customer changed their mind. Cancelling twice is fine."""
    order = db.get_order(order_id)
    if order is None:
        raise NoSuchOrder()
    if order["status"] == "cancelled":
        return order
    at_provider = provider_client.cancel_and_refund(order["provider_order_id"])
    db.mark_cancelled(order_id, charged=at_provider["amount_cents"] / 100)
    log.info("orders", "cancelled", order=order_id)
    return db.get_order(order_id)


def same_cart(order, items):
    """Is this cart the one the order was made from? Repeated products count as one line."""
    ordered = {line["sku"]: line["quantity"] for line in order["lines"]}
    return ordered == pricing.merge_quantities(items)
