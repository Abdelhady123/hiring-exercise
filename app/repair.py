"""Puts right the orders that are already wrong.

Run it with:

    uv run python -m app.repair

It works on the database named by ORDERS_DB and the provider state named by
PROVIDER_STATE (by default the files in data/), and writes what it does to
SERVICE_LOG. It can run while the service is taking orders: purchases being
placed right now (claimed in the database) are left alone.

Every step looks at how things are now and only acts on what is still wrong,
so running it twice is safe: the second run finds nothing to do. Nothing here
knows about particular order numbers.

What it puts right, in this order:

1. Stock held at the provider. A hold only exists while a request is being
   answered, so a hold whose purchase is not in progress is left over from a
   refused order. Released.
2. A purchase (customer + request_id) stored more than once. The oldest
   confirmed order is kept; the others are cancelled and refunded.
3. Orders at the provider that are not a confirmed order of ours: the extra
   orders left by timed-out tries, and orders whose customer was told the
   purchase failed. Cancelled and refunded. Our cancelled orders get the same
   treatment if the provider still has them live or billed.
4. Prices. Every order's lines and total are worked out again with the
   corrected price list.
5. Billing. Every confirmed order is billed exactly its total: over-billing is
   paid back, and under-billing (mostly one cent lost to rounding) is billed.
   `charged` is then set to what the provider bills.
6. Purchases whose request died (claims older than CLAIM_STALE) are
   forgotten, so they can be tried again from the start.

At the end it checks the rules and prints what it did.
"""

import sqlite3
import sys
import time
from collections import Counter, defaultdict

import provider
from app import config, db, log, pricing, provider_client
from app.provider_client import to_cents


def repair():
    """Run every step. Returns (what was done, what is still wrong)."""
    db.init()
    done = Counter()
    release_holds(done)
    cancel_repeated_purchases(done)
    settle_provider_orders(done)
    reprice_orders(done)
    settle_billing(done)
    forget_dead_claims(done)
    return done, check()


def main():
    done, problems = repair()
    summary = ", ".join("%s=%d" % item for item in sorted(done.items())) or "nothing to do"
    log.info("repair", "finished", **{key: value for key, value in sorted(done.items())}, problems=len(problems))
    print("Repair finished: " + summary)
    for problem in problems:
        print("  PROBLEM: " + problem)
    if problems:
        sys.exit(1)


# --- 1. Held stock -----------------------------------------------------------------

def release_holds(done):
    holds = provider.list_holds().body["holds"]
    _, in_progress = snapshot()                       # read after the holds: see snapshot()
    for hold in holds:
        if hold["reference"] in in_progress:
            continue                                  # an order being placed right now
        provider.release(hold["reference"])
        log.info("repair", "released_hold", reference=hold["reference"],
                 items=",".join("%s:%d" % (i["sku"], i["quantity"]) for i in hold["items"]))
        done["holds_released"] += 1


# --- 2. One purchase stored twice --------------------------------------------------

def cancel_repeated_purchases(done):
    by_purchase = defaultdict(list)
    for order in all_orders():
        if order["status"] == "confirmed":
            by_purchase[(order["customer_id"], order["request_id"])].append(order)
    for (customer_id, request_id), orders in by_purchase.items():
        keep, *extra = sorted(orders, key=lambda order: order["order_id"])
        for order in extra:
            cancel(order, reason="repeat_of_order_%d" % keep["order_id"])
            done["repeat_orders_cancelled"] += 1


# --- 3. Provider orders without a confirmed order of ours --------------------------

def settle_provider_orders(done):
    provider_orders = provider.list_orders().body["orders"]
    orders, in_progress = snapshot()                  # read after the provider: see snapshot()
    ours = {order["provider_order_id"]: order for order in orders}
    for at_provider in provider_orders:
        order = ours.get(at_provider["id"])
        still_open = at_provider["status"] == "live" or at_provider["amount_cents"] != 0

        if order is None:
            if at_provider["reference"] in in_progress:
                continue                              # being placed right now; it will be stored
            if still_open:
                provider_client.cancel_and_refund(at_provider["id"])
                log.info("repair", "cancelled_extra_provider_order", provider_order=at_provider["id"],
                         customer=at_provider["customer_id"], refunded_cents=at_provider["amount_cents"])
                done["extra_provider_orders_cancelled"] += 1
        elif order["status"] == "cancelled":
            if still_open:
                provider_client.cancel_and_refund(at_provider["id"])
                log.info("repair", "refunded_cancelled_order", order=order["order_id"],
                         refunded_cents=at_provider["amount_cents"])
                done["cancelled_orders_refunded"] += 1
        elif at_provider["status"] != "live":
            # The provider no longer has it, so it will not ship: ours is cancelled too.
            cancel(order, reason="cancelled_at_provider")
            done["orders_cancelled_at_provider"] += 1


# --- 4. Prices ---------------------------------------------------------------------

def reprice_orders(done):
    connection = db.connect()
    try:
        for order in all_orders():
            priced = pricing.price_cart([{"sku": line["sku"], "quantity": line["quantity"]}
                                         for line in order["lines"]])
            new_lines = {line["sku"]: line for line in priced["lines"]}
            changed = False
            for line in order["lines"]:
                new = new_lines[line["sku"]]
                if (cents(line["unit_price"]), cents(line["line_total"])) != (cents(new["unit_price"]),
                                                                               cents(new["line_total"])):
                    connection.execute(
                        "UPDATE order_lines SET unit_price = ?, line_total = ? WHERE order_id = ? AND sku = ?",
                        (new["unit_price"], new["line_total"], order["order_id"], line["sku"]),
                    )
                    changed = True
            if cents(order["total"]) != cents(priced["total"]):
                connection.execute("UPDATE orders SET total = ? WHERE id = ?", (priced["total"], order["order_id"]))
                changed = True
            if changed:
                log.info("repair", "repriced", order=order["order_id"], old_total=order["total"],
                         new_total=priced["total"])
                done["orders_repriced"] += 1
        connection.commit()
    finally:
        connection.close()


# --- 5. Billing --------------------------------------------------------------------

def settle_billing(done):
    connection = db.connect()
    try:
        for order in all_orders():
            at_provider = provider.get_order(order["provider_order_id"])
            if at_provider.status != 200:
                continue  # reported by check()
            billed = at_provider.body["order"]["amount_cents"]

            if order["status"] == "confirmed":
                should_bill = to_cents(order["total"])
                if billed != should_bill:
                    reply = provider.set_amount(order["provider_order_id"], should_bill)
                    if reply.status == 200:
                        log.info("repair", "rebilled", order=order["order_id"],
                                 provider_order=order["provider_order_id"], old_cents=billed, new_cents=should_bill)
                        done["orders_refunded" if should_bill < billed else "orders_billed_shortfall"] += 1
                        billed = should_bill
                    else:
                        # Reported by check(); charged below still records what is really billed.
                        log.error("repair", "set_amount_failed", order=order["order_id"], status=reply.status)

            if cents(order["charged"]) != billed:
                connection.execute("UPDATE orders SET charged = ? WHERE id = ?", (billed / 100, order["order_id"]))
                done["charged_corrected"] += 1
        connection.commit()
    finally:
        connection.close()


# --- 6. Purchases whose request died ------------------------------------------------

def forget_dead_claims(done):
    """A claim older than CLAIM_STALE belongs to a request that died. Whatever it
    left at the provider was settled in step 3, so the purchase can start afresh."""
    connection = db.connect()
    try:
        removed = connection.execute("DELETE FROM purchases WHERE claimed_at <= ?",
                                     (time.time() - config.CLAIM_STALE,)).rowcount
        connection.commit()
    finally:
        connection.close()
    if removed:
        log.info("repair", "forgot_dead_purchases", count=removed)
        done["dead_purchases_forgotten"] += removed


# --- Checks --------------------------------------------------------------------------

def check():
    """The rules from the README, as they stand now. Returns what is still wrong."""
    problems = []
    provider_orders = provider.list_orders().body["orders"]
    orders, in_progress = snapshot()
    at_provider = {o["id"]: o for o in provider_orders if o["reference"] not in in_progress}
    confirmed = [order for order in orders if order["status"] == "confirmed"]

    purchases = Counter((order["customer_id"], order["request_id"]) for order in confirmed)
    problems += ["purchase %s stored %d times" % (key, n) for key, n in purchases.items() if n > 1]

    linked = Counter(order["provider_order_id"] for order in confirmed)
    for order in confirmed:
        theirs = at_provider.get(order["provider_order_id"])
        if theirs is None or theirs["status"] != "live":
            problems.append("order %d has no live provider order" % order["order_id"])
        elif theirs["amount_cents"] != to_cents(order["total"]):
            problems.append("order %d costs %s but is billed %d cents"
                            % (order["order_id"], order["total"], theirs["amount_cents"]))
    for theirs in at_provider.values():
        if theirs["status"] == "live" and linked[theirs["id"]] != 1:
            problems.append("live provider order %s belongs to %d confirmed orders"
                            % (theirs["id"], linked[theirs["id"]]))

    for order in orders:
        theirs = at_provider.get(order["provider_order_id"])
        if theirs is not None and cents(order["charged"]) != theirs["amount_cents"]:
            problems.append("order %d says charged %s, provider bills %d cents"
                            % (order["order_id"], order["charged"], theirs["amount_cents"]))

    billed = Counter()
    for theirs in at_provider.values():
        billed[theirs["customer_id"]] += theirs["amount_cents"]
    costs = Counter()
    for order in confirmed:
        costs[order["customer_id"]] += to_cents(order["total"])
    problems += ["customer %s paid %d cents for orders costing %d" % (c, billed[c], costs[c])
                 for c in billed if billed[c] > costs[c]]

    holds = [h for h in provider.list_holds().body["holds"] if h["reference"] not in in_progress]
    if holds:
        problems.append("%d holds left at the provider" % len(holds))
    return problems


# --- Helpers -----------------------------------------------------------------------

def snapshot():
    """Our orders and the references of purchases being placed right now, read together.

    Read the provider first and this second: an order the service saves in
    between is then either in our orders or still in progress, so it is never
    mistaken for an order that is not ours. (Saving an order and ending its
    claim happen in one commit.)
    """
    connection = db.connect()
    try:
        connection.execute("BEGIN")
        rows = connection.execute("SELECT * FROM orders ORDER BY id").fetchall()
        orders = [db.to_order(connection, row) for row in rows]
        in_progress = {row["reference"] for row in connection.execute(
            "SELECT reference FROM purchases WHERE claimed_at > ?", (time.time() - config.CLAIM_STALE,))}
        connection.rollback()
        return orders, in_progress
    finally:
        connection.close()


def all_orders():
    connection = db.connect()
    try:
        rows = connection.execute("SELECT * FROM orders ORDER BY id").fetchall()
        return [db.to_order(connection, row) for row in rows]
    finally:
        connection.close()


def cancel(order, reason):
    """Cancel one of our orders: at the provider, with a refund, and in our database."""
    at_provider = provider_client.cancel_and_refund(order["provider_order_id"])
    db.mark_cancelled(order["order_id"], charged=at_provider["amount_cents"] / 100)
    log.info("repair", "cancelled_order", order=order["order_id"], reason=reason,
             refunded_cents=to_cents(order["charged"]) - at_provider["amount_cents"])


def cents(amount):
    return to_cents(amount)


if __name__ == "__main__":
    print("Repairing %s and %s" % (config.orders_db(), config.provider_state()))
    try:
        main()
    except sqlite3.Error as problem:
        sys.exit("Database error: %s" % problem)
