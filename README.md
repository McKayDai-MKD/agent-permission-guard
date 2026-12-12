# 许可校验器：模型想出来的流程，得先过这道闸

[![tests](https://github.com/McKayDai-MKD/agent-permission-guard/actions/workflows/tests.yml/badge.svg)](https://github.com/McKayDai-MKD/agent-permission-guard/actions/workflows/tests.yml) [![Python](https://img.shields.io/badge/python-3.9%20%7C%203.10%20%7C%203.11%20%7C%203.12%20%7C%203.13-blue)](https://github.com/McKayDai-MKD/agent-permission-guard/blob/main/pyproject.toml) [![dependencies](https://img.shields.io/badge/dependencies-0-brightgreen)](https://github.com/McKayDai-MKD/agent-permission-guard) [![License: MIT](https://img.shields.io/badge/license-MIT-green)](https://github.com/McKayDai-MKD/agent-permission-guard/blob/main/LICENSE)

约 280 行，零第三方依赖。**它不执行任何东西**，只回答一个问题：

> 这份由模型生成的流程，能不能执行？

## 为什么需要它

你希望 Agent 自己规划流程，因为它比你更了解眼前这个任务。

但流程如果真有毛病呢？比如：

- 把「付款」直接接在「生成订单」后面，跳过了审批
- 为了"简化流程"，删掉了一个状态——而这个状态上有中断点
- 用 L1 容器沙箱去跑它自己生成的代码

**你没法在生成阶段拦住它**——生成是它的强项。你能拦的只有执行。

## 核心：把两件事拆开

```
模型生成 Spec（流程描述）  →  人写的 Policy 校验  →  通过才允许执行
```

| | 谁产 | 能否被模型改动 |
|---|---|---|
| **Spec** | 模型 | 就是这个，本来就是它的输出 |
| **Policy** | 人 | **不能**。模型产不出 Policy |

**这个拆分是全部安全性所在。** 生成权放开（错了只是白花一次调用），执行许可卡住（拦的是付款、删数据、绕过审批）。

这和写代码是同一个逻辑：AI 可以随便写，但合并前必须过 CI。

## 三层校验

| 层 | 查什么 | 例子 |
|---|---|---|
| **L1 结构** | 状态/动作在白名单内、初始态与终态存在、能到达终态 | 流程到不了 `done` → 会卡死 |
| **L2 不可逆** | 危险动作只能从指定状态触发 | `pay` 只能从 `await_approval` 触发 |
| **L3 边界** | 结构变更、禁用动作、沙箱等级 | 删状态 → 旧存档会指向不存在的节点 |

### L2 是最实用的一层

配置方式：

```python
Policy(irreversible_actions={"pay": "await_approval"})
```

意思是：`pay` 这个动作**只能**从 `await_approval` 状态触发。

模型如果把它接在 `build` 后面，直接被拒——**这是最常见的一类越权**，而且很难靠提示词防住。

### L3 里的结构变更检查，接的是实测结论

`allow_structural_change=False`（默认）时，校验器会拿新流程和上一版对比，发现增删状态就拒绝。

**为什么必须拒绝**——这不是保守，是有证据的：

在 [fsm-replay-limits](https://github.com/McKayDai-MKD/fsm-replay-limits) 里实测过（LangGraph 1.2.25）：流程停在「等审批」时把审批节点改个名字，恢复时**不报错，但那个节点被静默跳过了**。

也就是说：删掉或改名一个状态，不只是"流程变了"，而是**已经暂停的任务会在无提示的情况下绕过它**。

## 三个判定，不是两个

```
ALLOW        放行
DENY         拒绝（有 error 级违规）
NEEDS_HUMAN  需人工确认（结构没问题，但含不可逆动作且没人批）
```

**第三个很重要。** 很多系统只有"通过/拒绝"，结果把"需要人点头"的事也硬塞进拒绝里，最后使用者学会了绕过校验。

分开之后：流程有问题就拒，流程没问题但涉及钱就等人批。

## 跑给你看

```bash
python demos/scenarios.py
```

| 场景 | 判定 |
|---|---|
| 正常流程（已批，L3） | 放行 |
| 跳过审批直接付款 | 拒绝（L2.不可逆） |
| 模型删掉审批状态 | 拒绝（L2 + L3.结构） |
| 沙箱只有 L1 | 拒绝（L3.沙箱） |
| 流程正确但没人批 | **需人工确认** |
| 流程到不了终态 | 拒绝（L1.可达） |

```bash
python -m unittest discover -s tests -v    # 16 个测试
```

## 沙箱等级怎么选

`min_sandbox_for_generated_code` 默认是 L3（微虚拟机）。依据：

| 等级 | 隔离边界 | 适合 |
|---|---|---|
| L1 容器 | 共享宿主内核 | 自己写的工具 |
| L2 gVisor | 用户态拦截 syscall | 半受信、多租户 |
| L3 微虚拟机 | 独立内核（硬件虚拟化） | **不可信生成代码** |

Agent 生成任意代码时，业界默认选 L3（Manus、Perplexity 这类都这么选）。

**一个容易忽略的事实**：所有等级的默认网络出口都是开着的，要堵得在基础设施层单独配白名单。

## 它主张什么

1. **Policy 必须是人的资产**。放在代码库里、走 review，不能被模型看到后改写。
2. **不可逆动作必须绑定状态**，不能只绑定"要不要确认"。
3. **结构变更默认拒绝**。想放开，先把版本戳和迁移做好。
4. **需要人批 ≠ 拒绝**。三个判定比两个更贴近现实。

## 它不主张什么

- **不执行任何东西**。它只给判定，执行归你的运行时。
- **不做审计**。判定结果你自己记，这个库不存状态。
- **不替代沙箱**。它只检查"沙箱等级够不够"，真正的隔离由容器/虚拟机做。
- **不解决"Policy 该写什么"**。那是业务问题，代码给不了答案。

## 与已有项目的关系

这类守卫已经有成熟项目，这个仓库不重复造：

| 项目 | 做什么 | 和本仓库的区别 |
|---|---|---|
| [Statewright](https://github.com/statewright/statewright) | Rust 引擎，按阶段限制可用工具 | 它管**工具调用**，这里管**流程结构** |
| [statepilot](https://github.com/studiomeyer-io/statepilot) | Python 装饰器，运行时拦工具调用 | 同上，且它假设状态机是人写好的 |
| [@petriflow/gate](https://yarnpkg.com/package?name=@petriflow/gate) | Petri 网表达有状态约束 | 更强大，但同样不管"结构变更" |

**它们共同的空白**：都假设状态机是人写的、结构是稳定的。**没人管"模型动态生成的结构变了怎么办"**——那正是这个仓库的 L3 结构检查要补的缺口。

## 许可

MIT

## 适用范围与限制

- **它只回答「这份流程能不能执行」，不执行任何东西。** 真正的执行、沙箱、审计在你那侧。
- Policy 的四个检查层（结构 / 不可逆 / 边界 / 结构变更）覆盖的是状态机形态的风险；**它不检查业务正确性**——流程逻辑对不对，它不知道。
- 适合放在「模型生成流程 → 人工或自动审批 → 执行」这条链的中间。
- 与 [`copilot-mcp`](https://github.com/McKayDai-MKD/copilot-mcp) 分工：本仓库管**流程形态**，那个管**数据可达性**。两个都要。
