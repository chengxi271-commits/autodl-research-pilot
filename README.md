<p align="center">
  <img src="assets/logo.svg" width="720" alt="AutoDL Research Pilot">
</p>

<p align="center">
  <a href="https://github.com/chengxi271-commits/autodl-research-pilot/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/chengxi271-commits/autodl-research-pilot/actions/workflows/ci.yml/badge.svg"></a>
  <img alt="Python 3.11+" src="https://img.shields.io/badge/Python-3.11%2B-3776AB">
  <a href="LICENSE"><img alt="Apache-2.0" src="https://img.shields.io/badge/License-Apache--2.0-green.svg"></a>
</p>

# AutoDL Research Pilot

面向 Codex 的 **human-in-the-loop AutoDL 科研 GPU 调度与控制插件**。它不只问“哪张卡每小时最便宜”，而是回答：

> 这项实验现在该不该租卡？复用本地/现有实例还是新租？租哪种 GPU、几张卡？保守估计多久、总共多少钱？为什么？

核心调度器把 **本地 GPU、已有实例和 AutoDL 报价**放在同一候选集中，先用显存、预算、截止时间、库存和科研 admission gate 做硬过滤，再在成本—时间 Pareto 前沿上按经济、平衡或时间档选择。创建、开机、关机和释放默认返回真实请求预览；调用方显式传入 `--confirm` / `confirm=true` 才会发送变更请求。CLI/MCP 提供的是默认安全值，预览后再确认的顺序由 Codex Skill 与人工协议执行，并非服务端状态机。

> **当前官方 API 边界：** 个人 Pro API 可以安全管理实例，但没有公开的租前实时价格目录或普通市场库存接口。个人用户需要提供当前报价；企业弹性部署用户可调用官方地区库存和价格过滤。项目不会把网页私有 Cookie 接口伪装成稳定开发者 API。

> **社区声明：** 本项目不是 AutoDL 官方项目，也不代表 AutoDL 背书；API、权限、价格、库存和计费规则以 AutoDL 官方文档与控制台为准。

## 为什么是这个项目

社区项目已分别解决了三个重要切面：

- [AUTODL-PLUGIN](https://github.com/wuzihuang/AUTODL-PLUGIN)：Codex Skill、typed MCP、预览确认和凭据脱敏；
- [remote-gpu-trainer](https://github.com/Hanyuyuan6/remote-gpu-trainer)：远程科研任务的 smoke → run → checkpoint → retrieve → stop 生命周期；
- [autodl-cli](https://github.com/Raymond1800/autodl-cli)：简洁 CLI、JSON 输出和 dry-run。

AutoDL Research Pilot 没有复制它们的代码；它补上的原创层是 **研究工作量合同 + 同工作负载性能证据 + 总成本/完成时间决策 + 有界计划审批**。详见 [ACKNOWLEDGEMENTS.md](ACKNOWLEDGEMENTS.md)。

## 功能

- **什么时候租：** 科研 go/no-go、smoke、数据、环境和 checkpoint 未就绪时不启动计费。
- **租什么：** 显存、预算、截止时间、库存、卡数和多卡效率硬过滤。
- **不迷信低时价：** 启动、传输、保守吞吐和卡数都计入已建模成本；更贵但快很多的 GPU 可以胜出。
- **四种策略：** `economy`、默认 `balanced`（成本 45% / 时间 55%）、`time`、自定义归一化权重。
- **证据有等级：** workload 实测优先；低置信度估计自动扩大时间与成本区间并显示来源。
- **一个纯函数核心：** CLI、MCP 和 Codex Skill 使用同一调度结果。
- **官方 AutoDL 控制面：** 钱包、Pro 列表/详情/状态/创建/开关机/释放/镜像列表，以及企业 GPU 库存。
- **执行门：** fixture 报价、缺失地区/stop instruction、非 AutoDL provider、未通过 admission 或超过 Pro 1–4 卡/0–500 GB 范围的计划不能确认创建；已有实例的裸 power-on 在 v0.1 仅预览。
- **preview-first 默认值：** mutation 默认零网络预览；`--confirm` / `confirm=true` 才执行。
- **默认脱敏：** `root_password`、`jupyter_token` 和嵌套 token/password 字段不进入普通输出。
- **零核心依赖：** 调度器和 CLI 只使用 Python 标准库；MCP 是可选 extra。

## 快速开始

```powershell
git clone https://github.com/chengxi271-commits/autodl-research-pilot.git
cd autodl-research-pilot

python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[mcp]"

autodl-pilot plan `
  --project examples/project.toml `
  --offers examples/offers.toml `
  --profile balanced `
  --output example.plan.json
```

Linux/macOS 把激活命令换成 `source .venv/bin/activate`。

仓库样例完全离线，价格是明确标注的 fixture。当前样例的平衡档结果为：

| 结果 | 值 |
|---|---:|
| 决策 | 新租 `autodl-fast` |
| GPU 数 | 2 |
| 期望完成时间 / 已建模成本 | 11.69 h / ¥93.49 |
| 保守完成时间 / 已建模成本 | 14.51 h / ¥116.12 |
| 报价来源 | `illustrative_fixture` |
| 可确认执行 | 否；需当前报价确认 |

同一 Pareto 前沿还保留了 ¥99.28 / 24.82 h 和 ¥106.87 / 22.26 h 的选择；用户切换 `economy` 或 `time` 就会改变最终偏好。16 GB 本地 GPU 因低于 24 GB 显存硬要求而被明确淘汰，而不是被模糊评分掩盖。

### Fixture 预览与真实执行

```powershell
# 只生成将要发送的 create 请求；不读取 Token，不产生网络 mutation。
# 仓库 fixture 的 quote_is_current=false，因此即使误加 --confirm 也会被阻止。
autodl-pilot apply-plan --plan example.plan.json
```

真实付费执行前，复制 fixture 配置并完成以下事实：

1. 用 `autodl-pilot api images` 取得自己的 `image_uuid`，并从控制台抄录当前候选报价；
2. 设置 `quote_is_current=true`、精确地区、镜像、CUDA、磁盘、绝对截止时间与人工 stop instruction；
3. 重新生成计划，检查 `execution_ready=true`、`approval_context` 与请求预览；
4. 人明确批准这一版计划后再确认创建。

```powershell
$env:AUTODL_TOKEN = "你的开发者 Token"
autodl-pilot plan --project LIVE_PROJECT.toml --offers LIVE_OFFERS.toml --output live.plan.json
autodl-pilot apply-plan --plan live.plan.json
autodl-pilot apply-plan --plan live.plan.json --confirm

# 关机与释放同样默认预览
autodl-pilot power-off pro-xxxxxxxxxxxx
autodl-pilot power-off pro-xxxxxxxxxxxx --confirm
autodl-pilot release pro-xxxxxxxxxxxx
```

Token 只从 `AUTODL_TOKEN` 读取，不支持把 Token 放进命令行参数或项目配置。

`--create-payload` 只能补齐计划中缺失的部署字段，不能改写已冻结的 GPU、卡数、镜像、地区或命令；需要改变这些值时应重新生成计划。个人 Pro create 没有价格锁，`budget_cny`、deadline 与 `stop_policy` 在 v0.1 是估算/审批条件，不是运行期自动关机保证。创建后应立即读取 snapshot 的 `payg_price_cny`，确认实际时价；不符时按已批准的人工流程关机。

## 配置

### 工作负载合同

```toml
[project]
name = "my-ablation"
reference_runtime_hours = 30   # 在 performance_factor=1.0 的单卡上
prediction_confidence = 0.75
min_vram_gb = 24
max_gpus = 2
scaling_efficiency = 0.82
budget_cny = 140
deadline_hours = 30
# 若用户说“明晚”，先确认具体时刻并写成带时区的绝对值；计划会冻结 planned_at，
# 并以 deadline_hours 与绝对剩余时间中更严格者做硬过滤。
# deadline_at = "REPLACE_WITH_FUTURE_ISO_8601_TIMESTAMP"
profile = "balanced"
stop_policy = "human_power_off_on_completion_failure_or_deadline" # v0.1 人工执行说明

# 只有这些值完整时，计划才能变成 Pro create 请求；缺失时会 needs_input，不会猜。
image_uuid = "IMAGE_UUID"
cuda_v_from = 118
expand_system_disk_by_gb = 20
data_center_list = ["westDC3"]
# start_command 可省略，表示创建后人工启动；不要填未经 smoke 的示例命令。

[project.admission]
scientific_go = true
smoke_passed = true
data_ready = true
environment_ready = true
checkpoint_ready = true
```

调度器不会为了适配便宜卡而静默修改模型、数据集、seed、precision、batch 语义或评估协议。

### 候选资源

```toml
[[offers]]
id = "autodl-candidate"
name = "Current AutoDL quote"
kind = "rent"                 # local | existing | rent
provider = "autodl"
gpu_model = "GPU_MODEL"
gpu_spec_uuid = "GPU_SPEC_UUID"
vram_gb = 48
available_gpus = 2
price_per_gpu_hour = 2.40
performance_factor = 1.0       # 相对同一 workload 的 reference
performance_confidence = 0.8
setup_hours = 0.3
transfer_hours = 0.4
multi_gpu_efficiency = 0.88
quote_source = "current_console_quote"
quote_source_note = "Checked by human at 2026-08-27 20:00+08:00"
quote_is_current = true          # 只有人工确认的当前报价才允许 confirm create
fixed_cost = 0                   # 把已知数据盘/文件存储/镜像等额外费用显式计入这里
```

`performance_factor` 应优先来自同一 workload 的短跑或历史观测，不是显卡峰值 FLOPS 排行。`available_gpus=2` 也不等于官方保证两卡同机；需要同机多卡时仍以创建结果为准。这里的 `cost` 是“本计划已建模成本”，不是账户全部支出；本地数据盘、文件存储等独立费用只有写入 `fixed_cost` 才会进入预算判断。

v0.1 把传入的 offer 视为已人工验证能运行该 workload；它不会仅凭 GPU 型号推断驱动、CUDA 或镜像兼容性。兼容性未确认时，不要把该资源写成可用 offer。

## 决策模型

对候选 GPU `g` 和卡数 `n`：

```text
effective_speed = performance_factor_g × (1 + (n-1) × scaling_efficiency × offer_multi_gpu_efficiency)
compute_time    = reference_runtime / effective_speed
expected_time   = queue + setup + transfer + compute_time
expected_cost   = fixed_cost + billed(setup + transfer + compute_time) × hourly_price × n
conservative_time = queue + setup + transfer + conservative_multiplier × compute_time
conservative_cost = fixed_cost + billed(setup + transfer + conservative_compute) × hourly_price × n
```

保守倍数随 workload 与 offer 的最低置信度下降而上升。AutoDL 按秒计时且单次最低计费 ¥0.01；默认模型按秒取整后对使用费应用这一金额下限。候选先通过硬约束，再计算成本—时间 Pareto 前沿：

| 档位 | 选择规则 |
|---|---|
| `economy` | 前沿上总成本最低；同价选更快 |
| `balanced` | 最小化 `0.45 × cost_regret + 0.55 × time_regret` |
| `time` | 预算内最短；同速选更便宜 |
| `custom` | 使用 `[project.custom_weights]` 的归一化成本/时间权重 |

完整说明见 [decision-policy.md](skills/autodl-research-pilot/references/decision-policy.md) 和 [DESIGN.md](docs/DESIGN.md)。

## CLI

```text
autodl-pilot plan --project PROJECT.toml --offers OFFERS.toml [--profile PROFILE] [--output PLAN.json]
autodl-pilot doctor [--live]
autodl-pilot api wallet
autodl-pilot api instances [--page-index N --page-size N]
autodl-pilot api images [--page-index N --page-size N]
autodl-pilot api status INSTANCE_UUID
autodl-pilot api snapshot INSTANCE_UUID
autodl-pilot api stock --payload REQUEST.json
autodl-pilot apply-plan --plan PLAN.json [--create-payload JSON_OR_FILE] [--confirm]
autodl-pilot power-on INSTANCE_UUID [--start-command COMMAND]  # v0.1 只预览
autodl-pilot power-off INSTANCE_UUID [--confirm]
autodl-pilot release INSTANCE_UUID [--confirm]
```

所有输出都是稳定 JSON，便于 Codex、shell 和 notebook 组合。

## Codex / MCP

安装 `.[mcp]` 后，仓库根目录提供：

- `.codex-plugin/plugin.json`：插件发现与 UI 元数据；
- `.mcp.json`：Windows 通过系统 PowerShell launcher 定位仓库 `.venv/Scripts/python.exe` 启动 MCP；
- `skills/autodl-research-pilot/SKILL.md`：科研合同、决策和审批语义；
- 11 个 MCP tools：plan、wallet、instances、images、stock、status、snapshot、create-from-plan、power-on、power-off、release。

按快速开始在仓库 `.venv` 安装 `.[mcp]` 后，把仓库根目录作为本地插件加载；Windows launcher 通过脚本位置定位解释器，不依赖 Codex 进程能解析 `python`。Linux/macOS 可把 [`docs/mcp.unix.json`](docs/mcp.unix.json) 复制为 `.mcp.json`。Mutation MCP tool 的 `confirm` 默认都是 `false`。

典型对话：

```text
参考这个项目的 workload 和当前报价，按平衡模式判断是否应租 AutoDL；
先给我 Pareto 候选、保守时间/成本和 create 请求预览，不要执行。
```

## AutoDL API 边界

实现依据当前官方 [Pro API](https://www.autodl.com/docs/instance_pro_api/)、[弹性部署 API](https://www.autodl.com/docs/esd_api_doc/)、[通用 API](https://www.autodl.com/docs/common_api/) 和[计费说明](https://api.autodl.com/docs/price/)：

- Pro API 需要个人实名认证或企业认证；企业弹性部署/库存接口需要企业认证。先确认权限，再排查 Token/客户端。
- Host 为 `https://api.autodl.com`；`Authorization` 使用 raw token；业务成功要求 `code == "Success"`。
- Pro `snapshot/status` 官方写作 GET + JSON body；设置 `AUTODL_GET_PAYLOAD_MODE=query` 可切换 query 模式。
- Pro 创建当前仅支持按量、1–4 张卡和 0–500 GB 系统盘扩容；公开 API 没有租前报价目录，也没有 max-price 参数。snapshot 的实际折扣价发生在分配之后，计划报价不是锁价。
- 企业库存是单卡口径，不能据此声称多卡同机。
- 钱包与 snapshot 原始金额字段是千分之一元；客户端保留 raw 值，并增加 `*_cny` 和单位字段，避免差 1000 倍。
- API 没有公开的账户预算锁；预算、deadline 和 stop policy 是本项目审批合同，不是平台强制额度。v0.1 没有定时 monitor/自动关机守护进程。
- 已有实例重新开机会恢复计费，但 v0.1 尚不能把 instance UUID、当前 snapshot 价格和原 run plan 可靠重绑定，因此 CLI/MCP 的 power-on 即使传 `confirm=true` 也只返回阻断结果；底层 Python client 保留官方 API 封装。
- GPU 关机停止 GPU 按量计费，但本地数据盘/文件存储等可能独立继续计费；只有显式写入 `fixed_cost` 的费用会进入本项目预算模型。
- `start_command` 失败不会自动关机；关机才停止按量 GPU 计费，release 会删除实例。

详见 [AUTODL_API_BOUNDARIES.md](docs/AUTODL_API_BOUNDARIES.md)。

## Human-in-the-loop 边界

```mermaid
flowchart LR
    A[本地 smoke / 数据 / 环境就绪] --> P[离线 plan]
    P --> Q[只读余额/库存/实例]
    Q --> V[mutation preview]
    V --> H{人批准有界计划?}
    H -->|否| P
    H -->|是| R[创建/开机/运行]
    R --> S[人工按审批说明关机]
    S --> L[拉回并读出预期结果]
    L --> D{单独确认 release?}
```

一个批准覆盖一个明确计划，不逐步重复确认；GPU、数量、镜像、命令、预算、deadline 或科研合同变化时才重新审批。这里的批准协议由人和 Skill 执行，CLI 不保存“已预览”状态。v0.1 的 stop instruction 只展示给操作者，不会自动监听预算、失败或截止时间；释放发生在结果事实已知之后，因此单独确认，不确定时先关机保留。

## 测试

这组检查会捕捉真正改变选择、费用或 API 行为的失败：

```powershell
python -m unittest discover -s tests -v
```

当前 48 个测试覆盖：显存/预算/deadline/库存硬过滤、transfer 与按秒最低计费、三档选择、Pareto 归一化、贵卡短跑总价反转、Pro 卡数/磁盘/API schema、多卡效率、本地资源胜出、严格 admission、非有限数拒绝、fixture/override 执行门、mutation preview 零网络、HTTP method/path/body、金额单位、业务错误、raw Authorization、Token 不泄漏、默认凭据脱敏、CLI policy 贯通和 MCP 工具发现。Python 3.12 CI 另启动真实 stdio server 并发现 11 个 tools；CI 不使用真实账户做 mutation。

## 当前范围

`0.1.0` 聚焦 **决策层 + AutoDL 官方 API 客户端 + Codex 入口**。SSH 代码/数据同步、tmux 任务启动、checkpoint 拉回、实际价自动核验和 bounded monitor 只在 Skill 中给出人工生命周期，尚未实现为 runner；因此 stop policy、预算和 deadline 不会自动关机。下一阶段会在不改变科研合同的前提下加入可替换的数据面，并优先支持可恢复训练与可执行的截止/价格守卫。

## Contributing

见 [CONTRIBUTING.md](CONTRIBUTING.md)、[SECURITY.md](SECURITY.md) 和 [CHANGELOG.md](CHANGELOG.md)。

## English summary

AutoDL Research Pilot is a community Codex plugin and Python CLI that decides whether a research workload should run locally, reuse an existing instance, or rent an AutoDL GPU. It filters hard constraints, reports expected and conservative modeled cost/time, exposes the Pareto frontier, and defaults every mutation to a zero-network preview. Personal Pro pricing remains a human-confirmed input because the official API has neither a live pre-allocation price catalog nor a max-price field. Version 0.1 does not enforce budgets, deadlines, or stop instructions at runtime.

## License

[Apache-2.0](LICENSE)
