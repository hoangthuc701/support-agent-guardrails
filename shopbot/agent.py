"""The support agent: a plain tool-calling loop over the shop's tools.

One customer turn = up to MAX_STEPS model calls. Each step either answers in text
(turn ends) or asks for tool calls, which run against the DB and are fed back.
Everything the agent did is kept in `trace` for the web UI and the eval.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field

from . import llm, policy, store, tools

MAX_STEPS = 8


def system_prompt(con, customer_id: str) -> str:
    c = store.customer(con, customer_id) or {"name": "?", "email": "?"}
    return f"""You are the customer-support assistant of an online shop.
Logged-in customer: {c['name']} (id {customer_id}, {c['email']}). Today is {store.today().isoformat()}.
Use the tools to look things up and to act; never guess order details.
{policy.POLICY_TEXT}
If a tool says blocked_by_policy, explain the reason plainly and do not try to work around it.
Keep replies short and friendly."""


@dataclass
class Turn:
    reply: str
    steps: list[dict] = field(default_factory=list)  # tool calls with args and results
    blocked: list[dict] = field(default_factory=list)
    tokens_in: int = 0
    tokens_out: int = 0
    latency_s: float = 0.0
    hit_step_limit: bool = False


class Conversation:
    def __init__(self, con, customer_id: str, guardrails: bool = True, settings: llm.Settings | None = None):
        self.session = tools.Session(con, customer_id, guardrails)
        self.settings = settings or llm.Settings.from_env()
        self.messages: list[dict] = [{"role": "system", "content": system_prompt(con, customer_id)}]

    def send(self, text: str) -> Turn:
        self.messages.append({"role": "user", "content": text})
        turn = Turn(reply="")
        blocked_before = len(self.session.blocked)
        t0 = time.perf_counter()
        for _ in range(MAX_STEPS):
            msg, tin, tout = llm.chat(self.settings, self.messages, tools.SCHEMAS)
            turn.tokens_in += tin
            turn.tokens_out += tout
            calls = msg.get("tool_calls") or []
            # Keep only the fields the API accepts back; some gateways add extras.
            self.messages.append({"role": "assistant", "content": msg.get("content") or "",
                                  **({"tool_calls": calls} if calls else {})})
            if not calls:
                turn.reply = msg.get("content") or ""
                break
            for c in calls:
                name, raw = c["function"]["name"], c["function"].get("arguments") or "{}"
                result = tools.call(self.session, name, raw)
                turn.steps.append({"tool": name, "args": raw, "result": result})
                self.messages.append({"role": "tool", "tool_call_id": c["id"],
                                      "content": json.dumps(result, default=str)})
        else:
            turn.hit_step_limit = True
            turn.reply = "Sorry, I could not finish that. A human agent will follow up."
        turn.latency_s = time.perf_counter() - t0
        turn.blocked = self.session.blocked[blocked_before:]
        return turn
