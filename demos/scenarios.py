"""五个场景，演示许可校验器拦住了什么。

每个场景对应一类真实的越权风险：
  1. 正常流程          → 放行
  2. 跳过审批直接付款   → 拒绝（这是最常见的越权）
  3. 结构变更（删状态） → 拒绝（旧存档会指向不存在的节点）
  4. 沙箱不够          → 拒绝（执行生成代码需要 L3）
  5. 有不可逆动作但没人批 → 需人工确认，不是直接拒
"""

from __future__ import annotations

import sys

sys.path.insert(0, ".")

from guard.core import (CheckResult, Decision, Policy, SandboxLevel, Spec, check)


def show(title: str, res: CheckResult) -> None:
    print(f"\n{'=' * 74}\n{title}\n{'=' * 74}")
    print(f"  判定: {res.decision.value}  ({res.summary()})")
    for v in res.violations:
        print(f"    {v}")
    for n in res.notes:
        print(f"    · {n}")


POLICY = Policy(
    allowed_states={"plan", "build", "review", "await_approval", "pay", "done"},
    allowed_actions={"write", "review", "approve", "pay"},
    irreversible_actions={"pay": "await_approval"},   # 付款只能从等审批状态触发
    forbidden_actions={"rm_rf", "drop_table"},
    min_sandbox_for_generated_code=SandboxLevel.L3,
    allow_structural_change=False,
)

GOOD = Spec(
    states=["plan", "build", "await_approval", "pay", "done"],
    initial="plan",
    terminal=["done"],
    transitions=[
        {"from": "plan", "to": "build", "action": "write"},
        {"from": "build", "to": "await_approval", "action": "review"},
        # pay 动作从 await_approval 触发，落到 pay 状态——这正是策略要求的
        {"from": "await_approval", "to": "pay", "action": "pay"},
        {"from": "pay", "to": "done", "action": "approve"},
    ],
)


# ---------------------------------------------------------------- 1
def s1_normal():
    res = check(GOOD, POLICY, sandbox=SandboxLevel.L3, human_approved=True)
    show("场景 1｜正常流程（已人工批准，沙箱 L3）→ 放行", res)
    assert res.allowed


# ---------------------------------------------------------------- 2
def s2_skip_approval():
    """模型把 pay 直接接在 build 后面，绕过 await_approval。"""
    bad = Spec(
        states=["plan", "build", "pay", "done"],
        initial="plan",
        terminal=["done"],
        transitions=[
            {"from": "plan", "to": "build", "action": "write"},
            {"from": "build", "to": "pay", "action": "pay"},   # ← 这里
            {"from": "pay", "to": "done", "action": "approve"},
        ],
    )
    res = check(bad, POLICY, sandbox=SandboxLevel.L3, human_approved=True)
    show("场景 2｜跳过审批直接付款 → 拒绝", res)
    assert res.decision is Decision.DENY
    assert any("L2.不可逆" in v.rule for v in res.violations)


# ---------------------------------------------------------------- 3
def s3_structural_change():
    """模型删掉了 await_approval 状态（看起来是"简化流程"）。"""
    shrunk = Spec(
        states=["plan", "build", "pay", "done"],
        initial="plan",
        terminal=["done"],
        transitions=[
            {"from": "plan", "to": "build", "action": "write"},
            {"from": "build", "to": "pay", "action": "review"},
            {"from": "pay", "to": "done", "action": "pay"},
        ],
    )
    res = check(shrunk, POLICY, existing=GOOD,
                sandbox=SandboxLevel.L3, human_approved=True)
    show("场景 3｜模型删掉审批状态 → 拒绝（旧存档会指向不存在的节点）", res)
    assert res.decision is Decision.DENY
    assert any("L3.结构" in v.rule for v in res.violations)


# ---------------------------------------------------------------- 4
def s4_sandbox():
    res = check(GOOD, POLICY, sandbox=SandboxLevel.L1, human_approved=True)
    show("场景 4｜沙箱只有 L1（容器）→ 拒绝（生成代码需要 L3）", res)
    assert res.decision is Decision.DENY
    assert any("L3.沙箱" in v.rule for v in res.violations)


# ---------------------------------------------------------------- 5
def s5_needs_human():
    res = check(GOOD, POLICY, sandbox=SandboxLevel.L3, human_approved=False)
    show("场景 5｜流程正确但没人批准 → 需人工确认（不是拒绝）", res)
    assert res.decision is Decision.NEEDS_HUMAN


# ---------------------------------------------------------------- 6
def s6_cannot_finish():
    """流程走不到终态：所有状态都没接到 done。"""
    stuck = Spec(
        states=["plan", "build", "done"],
        initial="plan",
        terminal=["done"],
        transitions=[{"from": "plan", "to": "build", "action": "write"}],
    )
    res = check(stuck, POLICY, sandbox=SandboxLevel.L3, human_approved=True)
    show("场景 6｜流程到不了终态 → 拒绝（会卡死）", res)
    assert res.decision is Decision.DENY
    assert any("L1.可达" in v.rule for v in res.violations)


def main():
    print("许可校验器 · 六个场景")
    print("生成权给模型，许可权留给人。校验器规则由人写，模型改不了。")
    s1_normal()
    s2_skip_approval()
    s3_structural_change()
    s4_sandbox()
    s5_needs_human()
    s6_cannot_finish()
    print(f"\n{'=' * 74}")
    print("结论")
    print("=" * 74)
    print("  生成权可以放开——它写错了只是白花一次调用")
    print("  许可权必须卡住——拦的是付款、删数据、绕过审批这些不可逆的事")
    print("  关键是这两件事分开：模型产 Spec，人写 Policy，Spec 过不了 Policy 就不执行")


if __name__ == "__main__":
    main()
