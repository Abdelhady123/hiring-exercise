"""Everything we ask of the fulfilment provider goes through here.

The provider reserves the stock, ships the order and bills the customer the
amount we send. docs/provider-api.md describes its API.
"""

import time
import uuid
from decimal import ROUND_HALF_UP, Decimal

import provider
from app import config, log


class OutOfStock(Exception):
    pass


class ProviderUnavailable(Exception):
    pass


def to_cents(amount):
    """Money as a whole number of cents, rounded (19.99 -> 1999, never 1998)."""
    return int((Decimal(str(amount)) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def place_order(customer_id, priced):
    """Ask the provider to create the order, trying again if it fails. Returns the provider's order.

    The provider processes a request even when it times out, so every try for
    one purchase uses the same reference: a repeat is answered with
    duplicate_reference and the order that already exists, never a second order.
    """
    items = [{"sku": line["sku"], "quantity": line["quantity"]} for line in priced["lines"]]
    amount_cents = to_cents(priced["total"])
    reference = uuid.uuid4().hex

    for attempt in range(1, config.MAX_ATTEMPTS + 1):
        log.info("provider", "create_order", attempt=attempt, reference=reference,
                 customer=customer_id, amount_cents=amount_cents)
        try:
            reply = provider.create_order(reference, customer_id, items, amount_cents,
                                          timeout=config.PROVIDER_TIMEOUT)
        except provider.ProviderTimeout:
            log.warn("provider", "timeout", reference=reference)
            time.sleep(config.RETRY_PAUSE)
            continue

        if reply.status == 200:
            log.info("provider", "reply", status=200, provider_order=reply.body["order"]["id"])
            return reply.body["order"]
        if reply.status == 409 and reply.body.get("error") == "duplicate_reference":
            # An earlier try of ours went through after all (it had timed out).
            existing = reply.body.get("order") or find_by_reference(reference)
            if existing is not None:
                log.info("provider", "reply", status=409, error="duplicate_reference",
                         provider_order=existing["id"])
                return existing
        if reply.status == 422:
            log.info("provider", "reply", status=422, error=reply.body["error"], sku=reply.body.get("sku"))
            raise OutOfStock(reply.body.get("sku"))
        if reply.status == 429:
            log.warn("provider", "reply", status=429, retry_after=reply.retry_after)
        else:
            log.warn("provider", "reply", status=reply.status)
        time.sleep(config.RETRY_PAUSE)

    # We are about to tell the customer it failed, so nothing may stay live or
    # billed at the provider for this purchase.
    undo(reference)
    raise ProviderUnavailable()


def find_by_reference(reference):
    """The provider's order made under this reference, or None."""
    reply = provider.find_order(reference)
    return reply.body["order"] if reply.status == 200 else None


def undo(reference):
    """Take back whatever a failed purchase left at the provider: its order, its money, its held stock."""
    existing = find_by_reference(reference)
    if existing is not None:
        log.warn("provider", "undo", reference=reference, provider_order=existing["id"])
        cancel_and_refund(existing["id"])
    release(reference)


def release(reference):
    reply = provider.release(reference)
    if reply.status == 200 and reply.body.get("released"):
        log.info("provider", "release", reference=reference, items=len(reply.body["released"]))


def cancel_and_refund(provider_order_id):
    """Cancel an order at the provider (the stock goes back) and give the customer their money back."""
    reply = provider.cancel_order(provider_order_id)
    log.info("provider", "cancel_order", provider_order=provider_order_id, status=reply.status)
    reply = provider.set_amount(provider_order_id, 0)
    log.info("provider", "set_amount", provider_order=provider_order_id, amount_cents=0, status=reply.status)


def stock_levels(skus):
    """Units of each product the provider can still sell."""
    return {sku: provider.stock(sku) for sku in skus}
