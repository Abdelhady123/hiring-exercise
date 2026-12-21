"""Stores orders and customer credit in a SQLite file (see config.orders_db)."""

import sqlite3
import time

from app import clock, config


def connect():
    connection = sqlite3.connect(config.orders_db())
    connection.row_factory = sqlite3.Row
    return connection


def init():
    """Create the tables if they are not there yet."""
    connection = connect()
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS orders (
            id                INTEGER PRIMARY KEY AUTOINCREMENT,
            customer_id       TEXT NOT NULL,
            request_id        TEXT NOT NULL,
            status            TEXT NOT NULL,      -- 'confirmed' or 'cancelled'
            provider_order_id TEXT NOT NULL,
            total             REAL NOT NULL,      -- what the order costs
            charged           REAL NOT NULL,      -- what the customer has paid for it
            created_at        TEXT NOT NULL       -- 2026-11-03T14:02:11Z
        );
        CREATE TABLE IF NOT EXISTS order_lines (
            order_id   INTEGER NOT NULL REFERENCES orders (id),
            sku        TEXT NOT NULL,
            quantity   INTEGER NOT NULL,
            unit_price REAL NOT NULL,
            line_total REAL NOT NULL
        );
        -- A purchase being placed right now. It makes one request at a time per
        -- customer + request_id, across threads, workers and restarts, and keeps
        -- the provider reference so a retry after a crash reuses it.
        CREATE TABLE IF NOT EXISTS purchases (
            customer_id TEXT NOT NULL,
            request_id  TEXT NOT NULL,
            reference   TEXT NOT NULL,
            claimed_at  REAL NOT NULL,              -- seconds since 1970
            PRIMARY KEY (customer_id, request_id)
        );
        -- Until when the provider asked us not to call it (seconds since 1970).
        -- Shared by every worker; one row at most.
        CREATE TABLE IF NOT EXISTS provider_wait (
            id    INTEGER PRIMARY KEY CHECK (id = 1),
            until REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS credits (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            customer_id TEXT NOT NULL,
            amount      REAL NOT NULL,
            note        TEXT NOT NULL,
            created_at  TEXT NOT NULL
        );
        """
    )
    # Order numbers start at 1001.
    if connection.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 0:
        connection.execute("DELETE FROM sqlite_sequence WHERE name = 'orders'")
        connection.execute("INSERT INTO sqlite_sequence (name, seq) VALUES ('orders', 1000)")
    connection.commit()
    connection.close()


# --- Orders ----------------------------------------------------------------------

def save_order(customer_id, request_id, provider_order_id, lines, total, charged):
    """Insert a confirmed order with its lines and return its id. Ends the purchase's claim, in the same commit."""
    connection = connect()
    cursor = connection.execute(
        "INSERT INTO orders (customer_id, request_id, status, provider_order_id, total, charged, created_at)"
        " VALUES (?, ?, 'confirmed', ?, ?, ?, ?)",
        (customer_id, request_id, provider_order_id, total, charged, clock.timestamp()),
    )
    order_id = cursor.lastrowid
    for line in lines:
        connection.execute(
            "INSERT INTO order_lines (order_id, sku, quantity, unit_price, line_total) VALUES (?, ?, ?, ?, ?)",
            (order_id, line["sku"], line["quantity"], line["unit_price"], line["line_total"]),
        )
    connection.execute("DELETE FROM purchases WHERE customer_id = ? AND request_id = ?", (customer_id, request_id))
    connection.commit()
    connection.close()
    return order_id


def get_order(order_id):
    """The order with this id, or None."""
    connection = connect()
    row = connection.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    order = to_order(connection, row)
    connection.close()
    return order


def find_order(customer_id, request_id):
    """The order this customer already made with this request_id, or None."""
    connection = connect()
    row = connection.execute(
        "SELECT * FROM orders WHERE customer_id = ? AND request_id = ?"
        " ORDER BY status = 'confirmed' DESC, id LIMIT 1",  # old data may hold a cancelled repeat
        (customer_id, request_id),
    ).fetchone()
    order = to_order(connection, row)
    connection.close()
    return order


def orders_of_customer(customer_id):
    """All of a customer's orders, oldest first."""
    connection = connect()
    rows = connection.execute(
        "SELECT * FROM orders WHERE customer_id = ? ORDER BY id", (customer_id,)
    ).fetchall()
    orders = [to_order(connection, row) for row in rows]
    connection.close()
    return orders


def orders_on(date):
    """The orders placed on a date (text like 2026-11-03), oldest first."""
    connection = connect()
    rows = connection.execute(
        "SELECT * FROM orders WHERE substr(created_at, 1, 10) = ? ORDER BY id", (date,)
    ).fetchall()
    orders = [to_order(connection, row) for row in rows]
    connection.close()
    return orders


def mark_cancelled(order_id, charged=0):
    """The order is cancelled; charged is what the customer is still billed for it (normally 0)."""
    connection = connect()
    connection.execute("UPDATE orders SET status = 'cancelled', charged = ? WHERE id = ?", (charged, order_id))
    connection.commit()
    connection.close()


def to_order(connection, row):
    if row is None:
        return None
    lines = connection.execute(
        "SELECT sku, quantity, unit_price, line_total FROM order_lines WHERE order_id = ? ORDER BY rowid",
        (row["id"],),
    ).fetchall()
    return {
        "order_id": row["id"],
        "customer_id": row["customer_id"],
        "request_id": row["request_id"],
        "status": row["status"],
        "provider_order_id": row["provider_order_id"],
        "created_at": row["created_at"],
        "lines": [dict(line) for line in lines],
        "total": row["total"],
        "charged": row["charged"],
    }


# --- Purchases in progress ------------------------------------------------------

def claim_purchase(customer_id, request_id, reference, stale_after):
    """Claim a purchase before calling the provider. Returns the reference to use, or None.

    None means the purchase is being handled by another request right now, or
    already has an order. A claim older than stale_after seconds was left by a request that
    died: it is taken over, keeping its reference, so that an order the dead
    request may have made is found again instead of made twice.
    """
    connection = connect()
    try:
        connection.execute("BEGIN IMMEDIATE")
        # Checked under the same lock as the claim: an order saved since the
        # caller last looked means there is nothing left to place.
        if connection.execute("SELECT 1 FROM orders WHERE customer_id = ? AND request_id = ?",
                              (customer_id, request_id)).fetchone():
            connection.rollback()
            return None
        row = connection.execute(
            "SELECT reference, claimed_at FROM purchases WHERE customer_id = ? AND request_id = ?",
            (customer_id, request_id),
        ).fetchone()
        now = time.time()
        if row is None:
            connection.execute(
                "INSERT INTO purchases (customer_id, request_id, reference, claimed_at) VALUES (?, ?, ?, ?)",
                (customer_id, request_id, reference, now),
            )
        elif now - row["claimed_at"] > stale_after:
            reference = row["reference"]
            connection.execute(
                "UPDATE purchases SET claimed_at = ? WHERE customer_id = ? AND request_id = ?",
                (now, customer_id, request_id),
            )
        else:
            reference = None
        connection.commit()
        return reference
    finally:
        connection.close()


def release_purchase(customer_id, request_id):
    """The purchase ended without an order (refused or failed): free it for a new try."""
    connection = connect()
    connection.execute("DELETE FROM purchases WHERE customer_id = ? AND request_id = ?", (customer_id, request_id))
    connection.commit()
    connection.close()


def purchases_in_progress(fresh_within):
    """{reference: claimed_at} of purchases claimed in the last fresh_within seconds."""
    connection = connect()
    rows = connection.execute("SELECT reference, claimed_at FROM purchases WHERE claimed_at > ?",
                              (time.time() - fresh_within,)).fetchall()
    connection.close()
    return {row["reference"]: row["claimed_at"] for row in rows}


# --- The provider's wait ---------------------------------------------------------

def provider_wait_until():
    """Until when (seconds since 1970) we must not call the provider; 0 if we may."""
    connection = connect()
    row = connection.execute("SELECT until FROM provider_wait WHERE id = 1").fetchone()
    connection.close()
    return row["until"] if row else 0.0


def extend_provider_wait(until):
    """Do not call the provider before this time (keeps the later of the two times)."""
    connection = connect()
    connection.execute(
        "INSERT INTO provider_wait (id, until) VALUES (1, ?)"
        " ON CONFLICT (id) DO UPDATE SET until = MAX(until, excluded.until)",
        (until,),
    )
    connection.commit()
    connection.close()


def clear_provider_wait():
    connection = connect()
    connection.execute("DELETE FROM provider_wait")
    connection.commit()
    connection.close()


# --- Customer credit ---------------------------------------------------------------

MAX_CREDIT_CENTS = 2500  # a customer never holds more than 25.00 of shop credit


class CreditLimit(Exception):
    """The credit would take the customer above MAX_CREDIT_CENTS."""


def add_credit(customer_id, amount, note):
    """Give a customer credit to spend in the shop. Returns the new balance.

    Raises CreditLimit if that would take them above 25.00. The check and the
    insert happen under one write lock, so two at once cannot both slip through.
    """
    connection = connect()
    try:
        connection.execute("BEGIN IMMEDIATE")
        held = connection.execute(
            "SELECT COALESCE(SUM(amount), 0) FROM credits WHERE customer_id = ?", (customer_id,)
        ).fetchone()[0]
        if round(held * 100) + round(amount * 100) > MAX_CREDIT_CENTS:
            connection.rollback()
            raise CreditLimit()
        connection.execute(
            "INSERT INTO credits (customer_id, amount, note, created_at) VALUES (?, ?, ?, ?)",
            (customer_id, amount, note, clock.timestamp()),
        )
        connection.commit()
    finally:
        connection.close()
    return credit_balance(customer_id)


def credit_balance(customer_id):
    connection = connect()
    row = connection.execute(
        "SELECT COALESCE(SUM(amount), 0) FROM credits WHERE customer_id = ?", (customer_id,)
    ).fetchone()
    connection.close()
    return round(row[0], 2)
