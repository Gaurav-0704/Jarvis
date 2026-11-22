"""Policy gate tests (issue #9)."""

from __future__ import annotations

import pytest

from jarvis_guardian.policy import (
    Context,
    Decision,
    Policy,
    PolicyError,
    decide,
    default_policy,
    is_outbound,
    load_policy,
)

CTX = Context(owner_id="owner-1")

ALLOW_ALL = """
version = 1
[[rules]]
id = "allow-everything"
actor = "*"
action = "*"
effect = "allow"
reason = "test"
untrusted_ok = true
"""


@pytest.fixture
def policy() -> Policy:
    return default_policy()


def test_default_policy_loads(policy: Policy) -> None:
    assert policy.version == 1
    assert policy.rules


def test_unknown_action_denied(policy: Policy) -> None:
    v = decide(policy, "agent:jarvis", "spaceship.launch", "moon", CTX)
    assert v.decision is Decision.DENY
    assert v.rule_id is None


def test_unknown_actor_denied(policy: Policy) -> None:
    v = decide(policy, "stranger", "settings.update", "settings", CTX)
    assert v.decision is Decision.DENY


def test_no_policy_denies() -> None:
    assert decide(None, "user:1", "settings.update", "x", CTX).decision is Decision.DENY


@pytest.mark.parametrize(
    ("actor", "action", "target"),
    [("", "a.b", "t"), ("user:1", "", "t"), ("user:1", "a.b", "")],
)
def test_empty_fields_denied(actor: str, action: str, target: str) -> None:
    v = decide(load_policy(ALLOW_ALL), actor, action, target, CTX)
    assert v.decision is Decision.DENY


def test_owner_settings_allowed(policy: Policy) -> None:
    v = decide(policy, "user:abc", "settings.update", "settings", CTX)
    assert v.decision is Decision.ALLOW
    assert v.rule_id == "owner-manages-own-settings"


def test_agent_proposal_allowed(policy: Policy) -> None:
    v = decide(policy, "agent:jarvis", "proposal.create", "email.draft", CTX)
    assert v.decision is Decision.ALLOW


def test_agent_execute_denied(policy: Policy) -> None:
    v = decide(policy, "agent:jarvis", "execute.email.send", "x", CTX)
    assert v.decision is Decision.DENY


def test_executor_needs_approval(policy: Policy) -> None:
    v = decide(policy, "executor", "email.draft.create", "x", CTX)
    assert v.decision is Decision.NEEDS_APPROVAL


@pytest.mark.parametrize(
    "action",
    [
        "payment.create",
        "purchase.order",
        "bank.transfer",
        "trade.buy",
        "crypto.send",
        "checkout.submit",
    ],
)
def test_forbidden_domains_denied_even_if_policy_allows(action: str) -> None:
    v = decide(load_policy(ALLOW_ALL), "user:1", action, "x", CTX)
    assert v.decision is Decision.DENY
    assert "forbidden" in v.reason


@pytest.mark.parametrize(
    "action",
    ["email.send", "message.whatsapp", "post.linkedin", "files.delete", "doc.share"],
)
def test_outbound_allow_raised_to_needs_approval(action: str) -> None:
    v = decide(load_policy(ALLOW_ALL), "user:1", action, "x", CTX)
    assert v.decision is Decision.NEEDS_APPROVAL
    assert is_outbound(action)


def test_kill_switch_denies_everything() -> None:
    ctx = Context(owner_id="o", kill_switch=True)
    for action in ("settings.update", "proposal.create", "anything"):
        assert decide(load_policy(ALLOW_ALL), "user:1", action, "x", ctx).decision is (
            Decision.DENY
        )


def test_untrusted_input_blocks_non_untrusted_rules(policy: Policy) -> None:
    ctx = Context(owner_id="o", untrusted_input=True)
    v = decide(policy, "user:1", "settings.update", "x", ctx)
    assert v.decision is Decision.DENY
    assert "untrusted" in v.reason


def test_untrusted_input_still_allows_proposals(policy: Policy) -> None:
    ctx = Context(owner_id="o", untrusted_input=True)
    assert decide(policy, "agent:j", "proposal.create", "x", ctx).decision is (
        Decision.ALLOW
    )


def test_strictest_rule_wins() -> None:
    policy = load_policy(
        """
version = 1
[[rules]]
id = "broad-allow"
actor = "*"
action = "files.*"
effect = "allow"
reason = "broad"
[[rules]]
id = "narrow-deny"
actor = "agent:*"
action = "files.read"
effect = "deny"
reason = "narrow"
"""
    )
    assert decide(policy, "agent:x", "files.read", "t", CTX).rule_id == "narrow-deny"
    assert decide(policy, "user:x", "files.read", "t", CTX).decision is Decision.ALLOW


def test_target_pattern() -> None:
    policy = load_policy(
        """
version = 1
[[rules]]
id = "only-jarvis-calendar"
actor = "agent:*"
action = "calendar.read"
target = "calendar:jarvis"
effect = "allow"
reason = "app-created calendar only"
"""
    )
    assert decide(
        policy, "agent:x", "calendar.read", "calendar:jarvis", CTX
    ).decision is (Decision.ALLOW)
    assert decide(
        policy, "agent:x", "calendar.read", "calendar:primary", CTX
    ).decision is (Decision.DENY)


_GOOD_RULE = {
    "id": "'a'",
    "actor": "'*'",
    "action": "'*'",
    "effect": "'allow'",
    "reason": "'r'",
}


def _rule(drop: tuple[str, ...] = (), **override: str) -> str:
    """Build one [[rules]] table; values are raw TOML."""
    fields = {k: v for k, v in {**_GOOD_RULE, **override}.items() if k not in drop}
    return "[[rules]]\n" + "\n".join(f"{k} = {v}" for k, v in fields.items())


@pytest.mark.parametrize(
    ("text", "error"),
    [
        ("not toml = = =", "invalid TOML"),
        (f"version = 2\n{_rule()}", "version"),
        ("version = 1", "at least one"),
        (f"version = 1\nextra = 1\n{_rule()}", "unknown top-level"),
        (f"version = 1\n{_rule(effect="'maybe'")}", "effect"),
        (f"version = 1\n{_rule(drop=('reason',))}", "missing"),
        (f"version = 1\n{_rule(wild='1')}", "unknown keys"),
        (f"version = 1\n{_rule(actor="''")}", "non-empty"),
        (f"version = 1\n{_rule(id="'Bad Id'")}", "id must match"),
        (f"version = 1\n{_rule(untrusted_ok="'yes'")}", "boolean"),
        (f"version = 1\n{_rule()}\n{_rule(effect="'deny'")}", "duplicate"),
        (f"version = 1\n{_rule(action=repr('x' * 201))}", "too long"),
    ],
)
def test_malformed_policy_rejected(text: str, error: str) -> None:
    with pytest.raises(PolicyError, match=error):
        load_policy(text)


@pytest.mark.parametrize(
    "action",
    [
        "p\u0430yment.create",
        "PAYMENT.create",
        "Email.send",
        "email..send",
        ".email",
        "email.send ",
        "*",
    ],
)
def test_malformed_action_denied(action: str) -> None:
    v = decide(load_policy(ALLOW_ALL), "executor", action, "x", CTX)
    assert v.decision is Decision.DENY


@pytest.mark.parametrize(
    "actor", [" user:1", "*", "User:1", "user:", "agent:j\u0430rvis"]
)
def test_malformed_actor_denied(actor: str) -> None:
    v = decide(load_policy(ALLOW_ALL), actor, "settings.update", "x", CTX)
    assert v.decision is Decision.DENY


def test_untrusted_input_never_drops_a_deny(policy: Policy) -> None:
    trusted = decide(policy, "agent:a", "execute.email.read", "x", CTX)
    untrusted = decide(
        policy,
        "agent:a",
        "execute.email.read",
        "x",
        Context(owner_id="o", untrusted_input=True),
    )
    assert trusted.decision is Decision.DENY
    assert untrusted.decision is Decision.DENY


@pytest.mark.parametrize(
    "action",
    [
        "payment",
        "stripe.payment.create",
        "shop.purchase",
        "wallet.transfer",
        "plaid.bank_transfer.create",
        "amazon.buy-now",
    ],
)
def test_forbidden_word_in_any_segment(action: str) -> None:
    v = decide(load_policy(ALLOW_ALL), "executor", action, "x", CTX)
    assert v.decision is Decision.DENY
    assert "forbidden" in v.reason


@pytest.mark.parametrize(
    "action",
    [
        "email.reply",
        "email.forward",
        "slack.post",
        "file.upload",
        "sms.text",
        "brand.new.action",
        "settings.share",
        "email.read.forward",
    ],
)
def test_unlisted_actions_are_outbound(action: str) -> None:
    assert is_outbound(action)
    v = decide(load_policy(ALLOW_ALL), "user:1", action, "x", CTX)
    assert v.decision is Decision.NEEDS_APPROVAL


@pytest.mark.parametrize(
    "action", ["email.read", "drive.files.list", "proposal.create", "settings.update"]
)
def test_internal_actions_not_outbound(action: str) -> None:
    assert not is_outbound(action)


@pytest.mark.parametrize(
    "action",
    ["stripe.createpayment", "paypal.charge", "venmo.sendmoney", "shop.order.create"],
)
def test_forbidden_run_together_and_providers(action: str) -> None:
    assert decide(load_policy(ALLOW_ALL), "executor", action, "x", CTX).decision is (
        Decision.DENY
    )


@pytest.mark.parametrize(
    "action",
    ["gmail.message.read", "drive.share.list", "blog.post.get", "display.read"],
)
def test_outbound_nouns_in_read_actions_stay_internal(action: str) -> None:
    assert not is_outbound(action)
    assert decide(load_policy(ALLOW_ALL), "user:1", action, "x", CTX).decision is not (
        Decision.DENY
    )


def test_untrusted_needs_every_matching_rule_flagged() -> None:
    policy = load_policy(
        """
version = 1
[[rules]]
id = "broad-read-untrusted-ok"
actor = "agent:*"
action = "*.read"
effect = "allow"
reason = "broad"
untrusted_ok = true
[[rules]]
id = "secrets-read-needs-approval"
actor = "agent:*"
action = "vault.read"
effect = "needs_approval"
reason = "narrow, not untrusted_ok"
"""
    )
    ctx = Context(owner_id="o", untrusted_input=True)
    assert decide(policy, "agent:a", "vault.read", "x", ctx).decision is Decision.DENY
    assert decide(policy, "agent:a", "email.read", "x", ctx).decision is Decision.ALLOW
