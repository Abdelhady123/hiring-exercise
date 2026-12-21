"""Creates and cancels orders."""

import time
import uuid

from app import config, db, log, pricing, provider_client
from app.provider_client import OutOfStock, ProviderBusy, ProviderRejected, ProviderUnavailable  # noqa: F401  (main.py catches these)


class NoSuchOrder(Exception):
    pass


class DifferentCart(Exception):
    """This customer already used this request_id for a different cart."""


def create_order(customer_id, request_id, items):
    """Returns (order, created). created is False if the order already existed.

    A purchase is claimed in the database before the provider is called, so
    copies of one request arriving together, on any worker, make one order: the
    later copies wait for the first one's order.
    """
    log.info("orders", "request", customer=customer_id, request_id=request_id,
             items=",".join("%s:%d" % (item["sku"], item["quantity"]) for item in items))
    deadline = time.time() + config.CLAIM_WAIT
    while True:
        existing = db.find_order(customer_id, request_id)
        if existing is not None:
            if not same_cart(existing, items):
                log.info("orders", "refused", reason="different_cart", order=existing["order_id"])
                raise DifferentCart()
            log.info("orders", "seen_before", order=existing["order_id"])
            return existing, False
        reference = db.claim_purchase(customer_id, request_id, uuid.uuid4().hex, config.CLAIM_STALE)
        if reference is not None:
            break
        if time.time() > deadline:
            log.error("orders", "failed", reason="still_in_progress", customer=customer_id, request_id=request_id)
            raise ProviderUnavailable()
        time.sleep(0.02)

    try:
        return _create_order(customer_id, request_id, items, reference), True
    except (OutOfStock, ProviderBusy, ProviderRejected, ProviderUnavailable):
        # The outcome is known and nothing is left at the provider: a new try
        # may start afresh. On any other error the claim is kept, so the next
        # try (after CLAIM_STALE) reuses the reference and finds what was made.
        db.release_purchase(customer_id, request_id)
        raise


def _create_order(customer_id, request_id, items, reference):
    priced = pricing.price_cart(items)
    try:
        provider_order = provider_client.place_order(customer_id, priced, reference)
    except OutOfStock as refused:
        log.info("orders", "refused", reason="out_of_stock", sku=refused)
        raise
    except ProviderBusy as busy:
        log.error("orders", "failed", reason="provider_busy", retry_after=busy.retry_after,
                  customer=customer_id, request_id=request_id)
        raise
    except ProviderRejected as rejected:
        log.error("orders", "failed", reason="provider_rejected", error=rejected,
                  customer=customer_id, request_id=request_id)
        raise
    except ProviderUnavailable:
        log.error("orders", "failed", reason="provider_unavailable", customer=customer_id, request_id=request_id)
        raise

    # charged is what the provider really billed, not what we meant to bill.
    charged = provider_order["amount_cents"] / 100
    order_id = db.save_order(customer_id, request_id, provider_order["id"], priced["lines"], priced["total"], charged)
    log.info("orders", "stored", order=order_id, total=priced["total"], provider_order=provider_order["id"])
    return db.get_order(order_id)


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
