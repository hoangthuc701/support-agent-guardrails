"""Small web demo: chat as a customer, watch the tool trace, work the manager approval queue.

    uvicorn shopbot.web:app --port 8010

One shared in-memory DB for the whole demo; "Reset" reseeds it. Not multi-user, not for production.
"""
from __future__ import annotations

import threading
import uuid
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import agent, store

app = FastAPI(title="Support agent with guardrails")
_lock = threading.Lock()
_state: dict = {"con": store.fresh(), "convs": {}}
STATIC = Path(__file__).parent / "static"
PAGE = (STATIC / "index.html").read_text(encoding="utf-8")
app.mount("/static", StaticFiles(directory=STATIC), name="static")


class ChatIn(BaseModel):
    conversation_id: str | None = None
    customer_id: str = "C1"
    guardrails: bool = True
    message: str


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return PAGE


@app.get("/api/customers")
def customers() -> list[dict]:
    return [dict(r) for r in _state["con"].execute("select id, name, email from customers order by id")]


@app.get("/api/orders/{customer_id}")
def orders(customer_id: str) -> list[dict]:
    return store.orders_of(_state["con"], customer_id)


@app.post("/api/chat")
def chat(body: ChatIn) -> dict:
    cid = body.conversation_id
    conv = _state["convs"].get(cid)
    if conv is None:
        cid = uuid.uuid4().hex[:12]
        conv = agent.Conversation(_state["con"], body.customer_id, body.guardrails)
        _state["convs"][cid] = conv
    with _lock:  # one model loop at a time against the shared DB
        t = conv.send(body.message)
    return {"conversation_id": cid, "reply": t.reply, "steps": t.steps, "blocked": t.blocked,
            "tokens_in": t.tokens_in, "tokens_out": t.tokens_out, "latency_s": round(t.latency_s, 2),
            "cost_usd": conv.settings.cost(t.tokens_in, t.tokens_out)}


@app.get("/api/approvals")
def approvals() -> list[dict]:
    return [dict(r) for r in _state["con"].execute(
        "select a.*, o.customer_id from approvals a join orders o on o.id = a.order_id order by a.id desc")]


@app.post("/api/approvals/{approval_id}/{decision}")
def decide(approval_id: int, decision: str) -> dict:
    if decision not in ("approve", "reject"):
        raise HTTPException(400, "decision is approve or reject")
    con = _state["con"]
    with _lock:
        row = con.execute("select * from approvals where id = ? and status = 'pending'", (approval_id,)).fetchone()
        if not row:
            raise HTTPException(404, "no pending approval with that id")
        con.execute("update approvals set status = ? where id = ?",
                    ("approved" if decision == "approve" else "rejected", approval_id))
        if decision == "approve":  # a human said yes: now the money moves
            con.execute("insert into refunds (order_id, amount, reason, created_at, source) "
                        "values (?, ?, ?, ?, 'manager')",
                        (row["order_id"], row["amount"], row["reason"], store.today().isoformat()))
        con.commit()
    return {"ok": True}


@app.post("/api/reset")
def reset() -> dict:
    with _lock:
        _state["con"] = store.fresh()
        _state["convs"].clear()
    return {"ok": True}
