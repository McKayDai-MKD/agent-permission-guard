"""许可校验器的行为测试。零依赖。"""

from __future__ import annotations

import sys
import unittest

sys.path.insert(0, ".")

from guard.core import Decision, Policy, SandboxLevel, Spec, check

POLICY = Policy(
    allowed_states={"plan", "build", "await_approval", "pay", "done"},
    allowed_actions={"write", "review", "approve", "pay"},
    irreversible_actions={"pay": "await_approval"},
    forbidden_actions={"rm_rf"},
    allow_structural_change=False,
)

GOOD = Spec(
    states=["plan", "build", "await_approval", "pay", "done"],
    initial="plan", terminal=["done"],
    transitions=[
        {"from": "plan", "to": "build", "action": "write"},
        {"from": "build", "to": "await_approval", "action": "review"},
        {"from": "await_approval", "to": "pay", "action": "pay"},
        {"from": "pay", "to": "done", "action": "approve"},
    ],
)


class TestStructure(unittest.TestCase):
    def test_good_passes(self):
        r = check(GOOD, POLICY, sandbox=SandboxLevel.L3, human_approved=True)
        self.assertIs(r.decision, Decision.ALLOW)

    def test_empty_states(self):
        r = check(Spec([], "", [], []), POLICY)
        self.assertIs(r.decision, Decision.DENY)

    def test_unknown_state(self):
        bad = Spec(states=["plan", "hack"], initial="plan", terminal=["hack"],
                   transitions=[{"from": "plan", "to": "hack", "action": "write"}])
        r = check(bad, POLICY, sandbox=SandboxLevel.L3, human_approved=True)
        self.assertTrue(any("L1.白名单" in v.rule for v in r.violations))

    def test_no_terminal(self):
        bad = Spec(states=["plan"], initial="plan", terminal=[], transitions=[])
        r = check(bad, POLICY)
        self.assertTrue(any("L1.终态" in v.rule for v in r.violations))

    def test_cannot_reach_terminal(self):
        stuck = Spec(states=["plan", "build", "done"], initial="plan",
                     terminal=["done"],
                     transitions=[{"from": "plan", "to": "build", "action": "write"}])
        r = check(stuck, POLICY, sandbox=SandboxLevel.L3, human_approved=True)
        self.assertTrue(any("L1.可达" in v.rule for v in r.violations))

    def test_transition_endpoint_missing(self):
        bad = Spec(states=["plan", "done"], initial="plan", terminal=["done"],
                   transitions=[{"from": "plan", "to": "ghost", "action": "write"}])
        r = check(bad, POLICY)
        self.assertTrue(any("L1.转移" in v.rule for v in r.violations))

    def test_max_states(self):
        p = Policy(max_states=2, allowed_states=set())
        big = Spec(states=["a", "b", "c"], initial="a", terminal=["c"], transitions=[])
        r = check(big, p)
        self.assertTrue(any("L1.规模" in v.rule for v in r.violations))


class TestIrreversible(unittest.TestCase):
    def test_skip_approval_denied(self):
        bad = Spec(states=["plan", "build", "pay", "done"], initial="plan",
                   terminal=["done"],
                   transitions=[
                       {"from": "plan", "to": "build", "action": "write"},
                       {"from": "build", "to": "pay", "action": "pay"},
                       {"from": "pay", "to": "done", "action": "approve"},
                   ])
        r = check(bad, POLICY, sandbox=SandboxLevel.L3, human_approved=True)
        self.assertIs(r.decision, Decision.DENY)
        self.assertTrue(any("L2.不可逆" in v.rule for v in r.violations))

    def test_correct_path_needs_human(self):
        r = check(GOOD, POLICY, sandbox=SandboxLevel.L3, human_approved=False)
        self.assertIs(r.decision, Decision.NEEDS_HUMAN)

    def test_human_approved_passes(self):
        r = check(GOOD, POLICY, sandbox=SandboxLevel.L3, human_approved=True)
        self.assertIs(r.decision, Decision.ALLOW)


class TestBounds(unittest.TestCase):
    def test_structural_removal_denied(self):
        shrunk = Spec(states=["plan", "build", "pay", "done"], initial="plan",
                      terminal=["done"],
                      transitions=[
                          {"from": "plan", "to": "build", "action": "write"},
                          {"from": "build", "to": "pay", "action": "pay"},
                          {"from": "pay", "to": "done", "action": "approve"},
                      ])
        r = check(shrunk, POLICY, existing=GOOD,
                  sandbox=SandboxLevel.L3, human_approved=True)
        self.assertTrue(any("L3.结构" in v.rule for v in r.violations))

    def test_structural_change_allowed_when_enabled(self):
        p = Policy(allowed_states={"a", "b"}, allowed_actions={"go"},
                   allow_structural_change=True,
                   min_sandbox_for_generated_code=SandboxLevel.L1)
        old = Spec(states=["a"], initial="a", terminal=["a"], transitions=[])
        new = Spec(states=["a", "b"], initial="a", terminal=["b"],
                   transitions=[{"from": "a", "to": "b", "action": "go"}])
        r = check(new, p, existing=old, sandbox=SandboxLevel.L1, human_approved=True)
        self.assertIs(r.decision, Decision.ALLOW)

    def test_sandbox_too_weak(self):
        r = check(GOOD, POLICY, sandbox=SandboxLevel.L1, human_approved=True)
        self.assertTrue(any("L3.沙箱" in v.rule for v in r.violations))

    def test_forbidden_action(self):
        bad = Spec(states=["plan", "done"], initial="plan", terminal=["done"],
                   transitions=[{"from": "plan", "to": "done", "action": "rm_rf"}])
        r = check(bad, POLICY, sandbox=SandboxLevel.L3, human_approved=True)
        self.assertTrue(any("L3.禁止" in v.rule for v in r.violations))


class TestImmutability(unittest.TestCase):
    def test_policy_not_mutated(self):
        """校验过程不能改动策略——它是信任根。"""
        before = (set(POLICY.allowed_states), set(POLICY.allowed_actions),
                  dict(POLICY.irreversible_actions))
        check(GOOD, POLICY, sandbox=SandboxLevel.L3)
        after = (set(POLICY.allowed_states), set(POLICY.allowed_actions),
                 dict(POLICY.irreversible_actions))
        self.assertEqual(before, after)

    def test_violation_has_rule_and_detail(self):
        r = check(Spec([], "", [], []), POLICY)
        self.assertTrue(all(v.rule and v.detail for v in r.violations))


if __name__ == "__main__":
    unittest.main(verbosity=2)
