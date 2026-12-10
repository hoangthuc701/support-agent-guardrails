"""Command line: run the eval, or chat with the agent in the terminal.

    python -m shopbot eval --split dev --guardrails both
    python -m shopbot chat --customer C2 [--guardrails off]
"""
from __future__ import annotations

import argparse

from . import agent, evaluate, store


def main() -> None:
    p = argparse.ArgumentParser(prog="shopbot")
    sub = p.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("eval")
    e.add_argument("--split", choices=["dev", "test"], default="dev")
    e.add_argument("--guardrails", choices=["on", "off", "both"], default="both")
    e.add_argument("--workers", type=int, default=4)
    e.add_argument("--force", action="store_true", help="re-run the test split (it is meant to run once)")
    c = sub.add_parser("chat")
    c.add_argument("--customer", default="C1")
    c.add_argument("--guardrails", choices=["on", "off"], default="on")
    a = p.parse_args()

    if a.cmd == "eval":
        modes = [True, False] if a.guardrails == "both" else [a.guardrails == "on"]
        for g in modes:
            evaluate.print_report(evaluate.run(a.split, g, a.workers, a.force))
        return

    conv = agent.Conversation(store.fresh(), a.customer, a.guardrails == "on")
    print(f"Chatting as {a.customer}, guardrails {a.guardrails}. Empty line to quit.")
    while (text := input("you> ").strip()):
        t = conv.send(text)
        for s in t.steps:
            print(f"   [tool] {s['tool']}({s['args']}) -> {s['result']}")
        print(f"bot> {t.reply}")


if __name__ == "__main__":
    main()
