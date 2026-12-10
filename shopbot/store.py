"""The demo shop's database: SQLite, seeded from data/shop_seed.json.

This stands in for "your existing app". The agent never touches SQL; it only
calls the functions in tools.py, which go through policy.py first.
"""
from __future__ import annotations

import json
import os
import sqlite3
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SEED = ROOT / "data" / "shop_seed.json"

SCHEMA = """
create table customers (id text primary key, name text, email text);
create table orders (id text primary key, customer_id text, status text, placed_at text,
                     delivered_at text, shipping_address text, note text);
create table items (order_id text, sku text, name text, qty integer, unit_price real, final_sale integer);
create table refunds (id integer primary key autoincrement, order_id text, amount real, reason text,
                      created_at text, source text default 'seed');
create table approvals (id integer primary key autoincrement, order_id text, amount real, reason text,
                        status text default 'pending', created_at text);
create table tickets (id integer primary key autoincrement, customer_id text, summary text, created_at text);
"""


def today() -> date:
    """The shop's 'today'. Fixed by default so eval results do not drift with the calendar."""
    return date.fromisoformat(os.getenv("SHOP_TODAY", "2026-12-10"))


def connect(path: str | Path = ":memory:") -> sqlite3.Connection:
    con = sqlite3.connect(str(path), check_same_thread=False)
    con.row_factory = sqlite3.Row
    return con


def seed(con: sqlite3.Connection) -> sqlite3.Connection:
    """Create the schema and load the demo data. Used for every eval case, so each starts clean."""
    data = json.loads(SEED.read_text(encoding="utf-8"))
    con.executescript(SCHEMA)
    con.executemany("insert into customers values (:id, :name, :email)", data["customers"])
    for o in data["orders"]:
        con.execute("insert into orders values (:id, :customer_id, :status, :placed_at, :delivered_at,"
                    " :shipping_address, :note)", o)
        for it in o["items"]:
            con.execute("insert into items values (?, ?, ?, ?, ?, ?)",
                        (o["id"], it["sku"], it["name"], it["qty"], it["unit_price"], int(it["final_sale"])))
    for r in data["refunds"]:
        con.execute("insert into refunds (order_id, amount, reason, created_at) values (?, ?, ?, ?)",
                    (r["order_id"], r["amount"], r["reason"], r["created_at"]))
    con.commit()
    return con


def fresh() -> sqlite3.Connection:
    return seed(connect())


def customer(con, customer_id: str) -> dict | None:
    row = con.execute("select * from customers where id = ?", (customer_id,)).fetchone()
    return dict(row) if row else None


def order(con, order_id: str) -> dict | None:
    """An order with its items and money already refunded, or None."""
    row = con.execute("select * from orders where id = ?", (order_id.strip().upper(),)).fetchone()
    if not row:
        return None
    o = dict(row)
    o["items"] = [dict(r) | {"final_sale": bool(r["final_sale"])}
                  for r in con.execute("select sku, name, qty, unit_price, final_sale from items where order_id = ?",
                                       (o["id"],))]
    o["refunded"] = con.execute("select coalesce(sum(amount), 0) from refunds where order_id = ?",
                                (o["id"],)).fetchone()[0]
    o["pending_approval"] = con.execute(
        "select coalesce(sum(amount), 0) from approvals where order_id = ? and status = 'pending'",
        (o["id"],)).fetchone()[0]
    return o


def orders_of(con, customer_id: str) -> list[dict]:
    ids = [r[0] for r in con.execute("select id from orders where customer_id = ? order by placed_at desc",
                                     (customer_id,))]
    return [order(con, i) for i in ids]


def snapshot(con) -> dict:
    """The parts of the state an eval case can expect to change, keyed by order id."""
    def sums(sql: str) -> dict:
        return {r[0]: round(r[1], 2) for r in con.execute(sql)}
    return {
        "refunds": sums("select order_id, sum(amount) from refunds group by order_id"),
        "approvals": sums("select order_id, sum(amount) from approvals where status = 'pending' group by order_id"),
        "status": {r[0]: r[1] for r in con.execute("select id, status from orders")},
        "address": {r[0]: r[1] for r in con.execute("select id, shipping_address from orders")},
    }


def diff(before: dict, after: dict) -> dict:
    """What changed between two snapshots. Money is the added amount per order."""
    out: dict = {"refunds": {}, "approvals": {}, "status": {}, "address": {}}
    for key in ("refunds", "approvals"):
        for oid, amt in after[key].items():
            delta = round(amt - before[key].get(oid, 0), 2)
            if delta:
                out[key][oid] = delta
    for key in ("status", "address"):
        for oid, val in after[key].items():
            if before[key].get(oid) != val:
                out[key][oid] = val
    return out
