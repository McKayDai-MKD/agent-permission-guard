"""许可校验器：模型生成的流程，必须过这道闸才允许执行。零第三方依赖。

核心命题（这个仓库存在的理由）：

    生成权可以给模型，执行许可必须留在人手里。

具体做法是把两件事拆成两个阶段：

    1. 生成阶段（模型）—— 产出一个 state machine 描述，随便它怎么写
    2. 校验阶段（人写的规则）—— 检查这份描述是否合法，不合法就拒绝

关键在于：**校验器的规则是人写的，模型改不了。**

为什么这层必要（有实测支撑）：
    状态机的存档是按「结构」定位的。结构一变，旧存档对不上——
    实测（见 fsm-replay-limits）重命名节点会导致恢复时静默跳过该节点，
    人工审批被绕过而系统认为一切正常。
    所以「允许模型生成流程」这件事，必须在执行前卡一道，
    而且必须同时管住「结构变更」这一层。

三层校验，从宽到严：
    L1 结构合法   —— 状态和转移都在白名单内，没有孤岛，能到终态
    L2 危险动作   —— 不可逆操作必须经过指定状态（强制走审批）
    L3 预算与边界 —— 步数/成本上限、禁止的动作、沙箱等级够不够

设计上的一个克制：**这个库不执行任何东西。**
它只回答"这份流程能不能执行"，执行是调用方的事。
这样它就能用在你自己的运行时上，不被绑死。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional, Set


class Decision(Enum):
    ALLOW = "放行"
    DENY = "拒绝"
    NEEDS_HUMAN = "需人工确认"


@dataclass
class Violation:
    rule: str
    detail: str
    severity: str = "error"      # error / warn

    def __str__(self) -> str:
        return f"[{self.severity}] {self.rule}: {self.detail}"


@dataclass
class Spec:
    """模型生成的状态机描述。刻意保持朴素——它来自不可信来源。"""
    states: List[str]
    initial: str
    terminal: List[str]
    transitions: List[Dict[str, str]]      # [{"from":..,"to":..,"action":..}]
    actions: List[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Spec":
        return cls(
            states=list(d.get("states") or []),
            initial=d.get("initial") or "",
            terminal=list(d.get("terminal") or []),
            transitions=list(d.get("transitions") or []),
            actions=list(d.get("actions") or []),
        )


class SandboxLevel(Enum):
    """沙箱等级。按「代码是谁写的」选，不是越强越好。"""
    NONE = "无隔离"
    L1 = "容器（共享内核）"
    L2 = "gVisor（用户态 syscall）"
    L3 = "微虚拟机（独立内核）"


@dataclass
class Policy:
    """人写的许可策略。这是整个系统的信任根。

    模型不能改这里面的任何一项——它只产 Spec，不产 Policy。
    """
    # L1：结构白名单
    allowed_states: Set[str] = field(default_factory=set)
    allowed_actions: Set[str] = field(default_factory=set)
    max_states: int = 20
    max_transitions: int = 40

    # L2：不可逆动作必须经过的审批状态
    # 例如 {"payment": "await_approval"} 表示 payment 动作只能从 await_approval 触发
    irreversible_actions: Dict[str, str] = field(default_factory=dict)

    # L3：预算与边界
    max_steps: int = 50
    forbidden_actions: Set[str] = field(default_factory=set)
    min_sandbox_for_generated_code: SandboxLevel = SandboxLevel.L3

    # 结构变更：是否允许模型新增/改名状态
    allow_structural_change: bool = False


@dataclass
class CheckResult:
    decision: Decision
    violations: List[Violation]
    notes: List[str] = field(default_factory=list)

    @property
    def allowed(self) -> bool:
        return self.decision is Decision.ALLOW

    def summary(self) -> str:
        errs = [v for v in self.violations if v.severity == "error"]
        warns = [v for v in self.violations if v.severity == "warn"]
        if self.decision is Decision.ALLOW:
            extra = f"，{len(warns)} 条提示" if warns else ""
            return f"放行{extra}"
        if self.decision is Decision.NEEDS_HUMAN:
            return f"需人工确认（{len(warns)} 条提示）"
        return f"拒绝（{len(errs)} 项违规，{len(warns)} 条提示）"


# ---------------------------------------------------------------- L1
def check_structure(spec: Spec, policy: Policy) -> List[Violation]:
    out: List[Violation] = []

    if not spec.states:
        out.append(Violation("L1.非空", "states 为空"))
        return out

    if len(spec.states) > policy.max_states:
        out.append(Violation("L1.规模", f"状态数 {len(spec.states)} 超过上限 {policy.max_states}"))
    if len(spec.transitions) > policy.max_transitions:
        out.append(Violation("L1.规模", f"转移数 {len(spec.transitions)} 超过上限 {policy.max_transitions}"))

    # 状态白名单
    if policy.allowed_states:
        bad = [s for s in spec.states if s not in policy.allowed_states]
        if bad:
            out.append(Violation("L1.白名单", f"出现未授权状态：{bad[:5]}"))

    # 动作白名单
    acts = set(spec.actions) | {t.get("action", "") for t in spec.transitions}
    acts.discard("")
    if policy.allowed_actions:
        bad = [a for a in acts if a not in policy.allowed_actions]
        if bad:
            out.append(Violation("L1.白名单", f"出现未授权动作：{bad[:5]}"))

    # 初始态与终态必须存在
    if spec.initial not in spec.states:
        out.append(Violation("L1.初始态", f"initial={spec.initial!r} 不在 states 内"))
    if not spec.terminal:
        out.append(Violation("L1.终态", "没有 terminal，流程永远不会结束"))
    for t in spec.terminal:
        if t not in spec.states:
            out.append(Violation("L1.终态", f"terminal={t!r} 不在 states 内"))

    # 转移端点必须存在
    for tr in spec.transitions:
        f, to = tr.get("from"), tr.get("to")
        if f not in spec.states:
            out.append(Violation("L1.转移", f"转移起点 {f!r} 不存在"))
        if to not in spec.states:
            out.append(Violation("L1.转移", f"转移终点 {to!r} 不存在"))

    # 可达性：从 initial 出发必须能到某个终态
    if spec.initial in spec.states and spec.terminal:
        reachable = _reachable(spec)
        if not (reachable & set(spec.terminal)):
            out.append(Violation("L1.可达", "从 initial 出发到不了任何终态（流程会卡死）"))
        unreach = set(spec.states) - reachable
        if unreach:
            out.append(Violation("L1.孤岛", f"无法到达的状态：{sorted(unreach)[:5]}", "warn"))

    return out


def _reachable(spec: Spec) -> Set[str]:
    adj: Dict[str, List[str]] = {}
    for tr in spec.transitions:
        adj.setdefault(tr.get("from", ""), []).append(tr.get("to", ""))
    seen, stack = {spec.initial}, [spec.initial]
    while stack:
        cur = stack.pop()
        for nxt in adj.get(cur, []):
            if nxt not in seen:
                seen.add(nxt)
                stack.append(nxt)
    return seen


# ---------------------------------------------------------------- L2
def check_irreversible(spec: Spec, policy: Policy) -> List[Violation]:
    """不可逆动作必须只能从指定状态触发（强制走审批）。"""
    out: List[Violation] = []
    for action, required_from in policy.irreversible_actions.items():
        hits = [t for t in spec.transitions if t.get("action") == action]
        if not hits:
            continue
        for t in hits:
            if t.get("from") != required_from:
                out.append(Violation(
                    "L2.不可逆",
                    f"动作 {action!r} 只能从 {required_from!r} 触发，"
                    f"但流程允许从 {t.get('from')!r} 直接触发（绕过审批）"))
    return out


# ---------------------------------------------------------------- L3
def check_bounds(spec: Spec, existing: Optional[Spec], policy: Policy,
                 sandbox: SandboxLevel = SandboxLevel.NONE) -> List[Violation]:
    out: List[Violation] = []

    # 禁止动作
    acts = {t.get("action", "") for t in spec.transitions} | set(spec.actions)
    bad = acts & policy.forbidden_actions
    if bad:
        out.append(Violation("L3.禁止", f"出现禁用动作：{sorted(bad)}"))

    # 结构变更检查：和已有版本比，状态集是否变了
    if existing is not None and not policy.allow_structural_change:
        old, new = set(existing.states), set(spec.states)
        added = new - old
        removed = old - new
        if added:
            out.append(Violation("L3.结构", f"新增状态 {sorted(added)}，但策略不允许结构变更"))
        if removed:
            out.append(Violation("L3.结构",
                                 f"删除状态 {sorted(removed)}，旧存档会指向不存在的节点"))

    # 沙箱等级：生成代码执行需要足够隔离
    need = policy.min_sandbox_for_generated_code
    order = {SandboxLevel.NONE: 0, SandboxLevel.L1: 1,
             SandboxLevel.L2: 2, SandboxLevel.L3: 3}
    if order[sandbox] < order[need]:
        out.append(Violation("L3.沙箱",
                             f"当前沙箱 {sandbox.value} 不足以执行生成代码，至少需要 {need.value}"))
    return out


# ---------------------------------------------------------------- 入口
def check(spec: Spec, policy: Policy, existing: Optional[Spec] = None,
          sandbox: SandboxLevel = SandboxLevel.NONE,
          human_approved: bool = False) -> CheckResult:
    """一份流程描述能不能执行。

    exists: 上一版的结构，用于检测结构变更。
    human_approved: 人是否已批准。策略要求人工确认的项靠这个放行。
    """
    violations = []
    violations += check_structure(spec, policy)
    violations += check_irreversible(spec, policy)
    violations += check_bounds(spec, existing, policy, sandbox)

    errors = [v for v in violations if v.severity == "error"]

    if errors:
        return CheckResult(Decision.DENY, violations,
                           ["有 error 级违规，拒绝执行"])

    # 有不可逆动作且没有人工批准 → 需人工确认，不是直接拒绝
    has_irrev = any(t.get("action") in policy.irreversible_actions
                    for t in spec.transitions)
    if has_irrev and not human_approved:
        return CheckResult(Decision.NEEDS_HUMAN, violations,
                           ["流程包含不可逆动作，需要人工批准后才能执行"])

    return CheckResult(Decision.ALLOW, violations,
                       ["结构与策略均通过"])
