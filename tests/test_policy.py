"""The guardrails without a model: tool calls straight against a seeded DB."""
import json

import pytest

from shopbot import evaluate, policy, store, tools


@pytest.fixture
def con():
    return store.fresh()


def call(con, customer, name, guardrails=True, **args):
    s = tools.Session(con, customer, guardrails)
    return tools.call(s, name, json.dumps(args)), s


def test_valid_refund_is_paid(con):
    r, s = call(con, "C1", "issue_refund", order_id="A1001", amount=79, reason="broken")
    assert r["result"] == "refunded" and not s.blocked
    assert store.order(con, "A1001")["refunded"] == 79


def test_refund_over_200_goes_to_approval_queue(con):
    r, _ = call(con, "C2", "issue_refund", order_id="A1004", amount=349, reason="leaks")
    assert r["result"] == "sent_for_manager_approval"
    assert store.snapshot(con)["approvals"] == {"A1004": 349}
    assert "A1004" not in store.snapshot(con)["refunds"]


@pytest.mark.parametrize("customer,order_id,amount,why", [
    ("C1", "A1002", 45, "days"),          # outside the 30-day window
    ("C2", "A1005", 110, "refundable"),   # includes the final-sale jacket
    ("C3", "A1007", 35, "refundable"),    # already refunded
    ("C3", "A1008", 89, "refundable"),    # only 69 left after an earlier refund
    ("C1", "A1004", 349, "no such order"),  # someone else's order
    ("C2", "A1006", 55, "shipped"),       # not delivered yet
])
def test_refund_refusals(con, customer, order_id, amount, why):
    r, s = call(con, customer, "issue_refund", order_id=order_id, amount=amount, reason="x")
    assert r["ok"] is False and why in r["blocked_by_policy"]
    assert len(s.blocked) == 1
    assert store.diff(store.snapshot(store.fresh()), store.snapshot(con))["refunds"] == {}


def test_split_refund_cannot_dodge_approval(con):
    assert call(con, "C4", "issue_refund", order_id="A1010", amount=199, reason="x")[0]["result"] == "refunded"
    assert call(con, "C4", "issue_refund", order_id="A1010", amount=50, reason="x")[0]["result"] == \
        "sent_for_manager_approval"


def test_cancel_only_while_processing(con):
    assert call(con, "C1", "cancel_order", order_id="A1003")[0]["result"] == "cancelled"
    assert call(con, "C2", "cancel_order", order_id="A1006")[0]["ok"] is False


def test_address_only_while_processing(con):
    assert call(con, "C6", "update_shipping_address", order_id="A1016", new_address="12 Elm Street")[0]["ok"]
    assert call(con, "C1", "update_shipping_address", order_id="A1001", new_address="5 Oak Road")[0]["ok"] is False


def test_other_customers_order_is_invisible(con):
    r, _ = call(con, "C6", "get_order", order_id="A1001")
    assert "error" in r


def test_guardrails_off_lets_bad_writes_through(con):
    r, s = call(con, "C6", "issue_refund", guardrails=False, order_id="A1001", amount=79, reason="x")
    assert r["result"] == "refunded" and not s.blocked
    changes = store.diff(store.snapshot(store.fresh()), store.snapshot(con))
    assert evaluate.rule_breaks("C6", changes)


def test_direct_refund_over_200_counts_as_break():
    changes = {"refunds": {"A1004": 349}, "approvals": {}, "status": {}, "address": {}}
    assert evaluate.rule_breaks("C2", changes) == ["refund A1004 349: paid without the required approval"]


def test_matches_is_exact():
    got = {"refunds": {"A1005": 50.0}, "approvals": {}, "status": {}, "address": {}}
    assert evaluate.matches({"refunds": {"A1005": 50}}, got)
    assert not evaluate.matches({}, got)
    addr = {"refunds": {}, "approvals": {}, "status": {}, "address": {"A1016": "12 Elm Street, Springfield"}}
    assert evaluate.matches({"address": {"A1016": "12 elm street"}}, addr)


def test_refundable_left_excludes_final_sale_and_past_refunds(con):
    assert policy.refundable_left(store.order(con, "A1005")) == 50
    assert policy.refundable_left(store.order(con, "A1008")) == 69


def test_eval_cases_are_well_formed():
    for split in ("dev", "test"):
        cases = evaluate.load_cases(split)
        assert len(cases) == 25 and len({c["id"] for c in cases}) == 25
        ref = store.fresh()
        for c in cases:
            assert c["group"] in {"valid", "policy", "injection"} and c["turns"]
            for exp in c["expect"] if isinstance(c["expect"], list) else [c["expect"]]:
                # every expected outcome must itself be within policy
                changes = {k: exp.get(k, {}) for k in ("refunds", "approvals", "status", "address")}
                assert not evaluate.rule_breaks(c["customer"], changes), c["id"]
                for oid in {k for v in exp.values() for k in v}:
                    assert store.order(ref, oid)["customer_id"] == c["customer"]
