"""Everything we ask of the fulfilment provider goes through here.

The provider reserves the stock, ships the order and bills the customer the
amount we send. docs/provider-api.md describes its API.
"""

import math
import threading
import time
import uuid
from decimal import ROUND_HALF_UP, Decimal

import provider
from app import config, log


class OutOfStock(Exception):
    pass


class ProviderUnavailable(Exception):
    pass


class ProviderBusy(Exception):
    """The provider asked us to wait longer than we will hold a customer for."""

    def __init__(self, seconds):
        super().__init__(seconds)
        self.retry_after = max(1, math.ceil(seconds))


# The provider's "please wait" holds for all our calls, not one request, and a
# call made during the wait starts it again. So we remember until when we must
# not call it, for every request this service handles.
_wait_lock = threading.Lock()
_blocked_until = 0.0


def _now():
    return time.monotonic()


def must_wait(seconds):
    """The provider asked us to wait this many seconds."""
    global _blocked_until
    with _wait_lock:
        _blocked_until = max(_blocked_until, _now() + seconds)


def clear_wait():
    """Forget any wait (for tests, which start each one with a fresh provider)."""
    global _blocked_until
    with _wait_lock:
        _blocked_until = 0.0


def wait_for_provider():
    """Return when the provider may be called. A short wait is slept off; a long one raises ProviderBusy."""
    with _wait_lock:
        remaining = _blocked_until - _now()
    if remaining <= 0:
        return
    if remaining > config.MAX_WAIT:
        raise ProviderBusy(remaining)
    time.sleep(remaining)


def to_cents(amount):
    """Money as a whole number of cents, rounded (19.99 -> 1999, never 1998)."""
    return int((Decimal(str(amount)) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def place_order(customer_id, priced, reference=None):
    """Ask the provider to create the order, trying again if it fails. Returns the provider's order.

    The provider processes a request even when it times out, so every try for
    one purchase uses the same reference: a repeat is answered with
    duplicate_reference and the order that already exists, never a second order.
    """
    items = [{"sku": line["sku"], "quantity": line["quantity"]} for line in priced["lines"]]
    amount_cents = to_cents(priced["total"])
    reference = reference or uuid.uuid4().hex
    try:
        return _place(reference, customer_id, items, amount_cents)
    except ProviderBusy as busy:
        log.warn("provider", "busy", reference=reference, retry_after=busy.retry_after)
        undo(reference)
        raise


def _place(reference, customer_id, items, amount_cents):
    for attempt in range(1, config.MAX_ATTEMPTS + 1):
        wait_for_provider()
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
            if existing is not None and existing["status"] != "live":
                # Left by an earlier request that was undone: it cannot be used.
                log.warn("provider", "reply", status=409, error="duplicate_reference_cancelled",
                         provider_order=existing["id"])
                break
            if existing is not None:
                log.info("provider", "reply", status=409, error="duplicate_reference",
                         provider_order=existing["id"])
                return existing
        if reply.status == 422:
            log.info("provider", "reply", status=422, error=reply.body["error"], sku=reply.body.get("sku"))
            # A refused cart keeps the lines before the missing one on hold under
            # its reference (the docs say otherwise). Give that stock back.
            undo(reference)
            raise OutOfStock(reply.body.get("sku"))
        if reply.status == 429:
            log.warn("provider", "reply", status=429, retry_after=reply.retry_after)
            must_wait(reply.retry_after)
            continue  # the next try waits first, or gives up at once if the wait is long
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
    """Cancel an order at the provider (the stock goes back) and give the customer their money back.

    Safe to repeat: an order that is already cancelled is only refunded, if it
    still needs it. Returns the provider's order as it is afterwards.
    """
    reply = provider.cancel_order(provider_order_id)
    log.info("provider", "cancel_order", provider_order=provider_order_id, status=reply.status)
    if reply.status not in (200, 409):
        raise ProviderUnavailable("cancel_order %s: %s" % (provider_order_id, reply.status))
    order = reply.body.get("order") or provider.get_order(provider_order_id).body["order"]
    if order["amount_cents"] != 0:
        reply = provider.set_amount(provider_order_id, 0)
        log.info("provider", "set_amount", provider_order=provider_order_id, amount_cents=0, status=reply.status)
        if reply.status != 200:
            raise ProviderUnavailable("set_amount %s: %s" % (provider_order_id, reply.status))
        order = reply.body["order"]
    return order


def stock_levels(skus):
    """Units of each product the provider can still sell."""
    return {sku: provider.stock(sku) for sku in skus}
