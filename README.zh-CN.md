<p align="center">
  <img src="assets/logo.svg" width="680" alt="AutoDL Research Pilot">
</p>

<p align="center">
  <strong>让 Codex 判断何时租用 AutoDL、选择哪张 GPU，以及这次实验大约需要多少时间和费用。</strong>
</p>

<p align="center">
  <a href="https://github.com/chengxi271-commits/autodl-research-pilot/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/chengxi271-commits/autodl-research-pilot/actions/workflows/ci.yml/badge.svg"></a>
  <img alt="Python 3.11+" src="https://img.shields.io/badge/Python-3.11%2B-3776AB">
  <a href="LICENSE"><img alt="Apache-2.0" src="https://img.shields.io/badge/License-Apache--2.0-green.svg"></a>
</p>

<p align="center">
  <a href="README.md">English</a> · <strong>简体中文</strong>
</p>

# AutoDL Research Pilot

AutoDL Research Pilot 是一个面向 Codex 的 AutoDL 科研 GPU 调度插件，同时提供 Python CLI。给它一份实验工作量、一组可用资源以及预算或截止时间，它会比较本地 GPU、已有实例和新租实例，给出推荐方案、Pareto 备选、期望/保守时间与费用，并生成可检查的 AutoDL 请求预览。

显卡每小时价格很容易误导。环境启动、数据传输、多卡效率和实际吞吐叠加后，单价更高的 GPU 可能更快拿到结果，总费用也可能更低。Research Pilot 把这些因素放进同一份计划，最终租用决定由研究者确认。

## 主要功能

- **统一比较本地与云端资源。** 本地 GPU、已有实例和 AutoDL 报价使用同一套调度模型。
- **按真实工作量估算。** 运行时间包含同工作负载性能、启动、传输、排队和多卡效率。
- **先处理硬约束。** 显存、库存、卡数、预算和截止时间会在排序前检查；新租候选还需要实验已经准备就绪。
- **同时给出期望值和保守值。** 性能依据越弱，启发式时间与费用余量越大。
- **四种调度档位。** 内置 `economy`、`balanced`、`time`，也可自定义成本/时间权重。
- **在付费动作前交给人确认。** 创建、关机和释放默认先预览请求，研究者检查后再用 `--confirm` 执行。
- **CLI、MCP 与 Codex Skill 使用同一套规划结果。** 规划入口共用调度器，账户和生命周期工具直接使用 AutoDL 客户端。

## 快速开始

### Windows PowerShell

```powershell
git clone https://github.com/chengxi271-commits/autodl-research-pilot.git
cd autodl-research-pilot

python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[mcp]"

autodl-pilot plan --project examples/project.toml --offers examples/offers.toml --profile balanced --output example.plan.json
autodl-pilot apply-plan --plan example.plan.json
```

### Linux / macOS

```bash
git clone https://github.com/chengxi271-commits/autodl-research-pilot.git
cd autodl-research-pilot

python -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[mcp]"

autodl-pilot plan --project examples/project.toml --offers examples/offers.toml --profile balanced --output example.plan.json
autodl-pilot apply-plan --plan example.plan.json
```

仓库样例全程离线，报价仅用于演示；生成的计划可以查看，但无法直接创建付费实例。

## 调度的重点是总成本与完成时间

样例工作量在参考 GPU 上需要 30 小时，最低显存为 24 GB，必须在 30 小时内完成，预算为 ¥140。`balanced` 档最终选择了每小时价格最高的双卡方案：

| 候选资源 | 保守完成时间 | 已建模费用 | 结果 |
|---|---:|---:|---|
| 本地 16 GB GPU | 51.56 h | ¥0.00 | 显存和截止时间均不满足 |
| 1 × 32 GB 快速卡 | 24.82 h | ¥99.28 | Pareto 备选 |
| 2 × 48 GB 均衡卡 | 22.26 h | ¥106.87 | Pareto 备选 |
| **2 × 32 GB 快速卡** | **14.51 h** | **¥116.12** | **最终选择** |

这次选择的期望结果为 11.69 小时、¥93.49；考虑性能估计的不确定性后，保守结果为 14.51 小时、¥116.12。两组数字都会保留在计划中，方便研究者按自己的时间压力做决定。

## 调度过程

### 1. 描述实验

项目文件记录参考运行时间、最低显存、有效卡数、多卡效率、预算、截止时间和准备状态。比较资源期间，模型、数据、seed、精度、batch 语义和评测设置保持不变。

### 2. 加入候选资源

每个候选项包含资源类型、GPU、显存、时价、可用卡数、启动/传输时间，以及相对参考工作量的性能系数。`performance_factor` 最好来自同一工作负载的短跑或历史记录；显卡峰值 FLOPS 通常不足以预测真实实验速度。

### 3. 选择偏好

违反硬约束的候选会连同原因一起返回。剩余候选构成成本—时间 Pareto 前沿，再由所选档位决定最终方案。

| 档位 | 偏好 |
|---|---|
| `economy` | 总费用最低，同价时选择更快方案 |
| `balanced` | 默认按成本 45%、时间 55% 权衡 |
| `time` | 预算范围内完成时间最短 |
| `custom` | 使用自定义的归一化成本/时间权重 |

完整算法见[决策策略](skills/autodl-research-pilot/references/decision-policy.md)和[设计说明](docs/DESIGN.md)。

## 从计划到真实实例

### 1. 准备当前数据

复制仓库样例，将工作量、镜像、地区和候选报价换成这次实验的真实信息。个人 Pro API 暂时没有公开的租前实时报价目录，因此时价需要从 AutoDL 控制台填入。

CLI 与 MCP 从环境变量读取 Token：

```powershell
$env:AUTODL_TOKEN = "YOUR_TOKEN"
```

```bash
export AUTODL_TOKEN="YOUR_TOKEN"
```

运行计划前可以读取账户信息：

```bash
autodl-pilot doctor --live
autodl-pilot api wallet
autodl-pilot api images
autodl-pilot api instances
```

### 2. 生成并确认计划

```bash
autodl-pilot plan --project live.project.toml --offers live.offers.toml --output live.plan.json
autodl-pilot apply-plan --plan live.plan.json
```

第二条命令只展示创建请求。检查 GPU、卡数、镜像、地区、启动命令、预计费用和截止时间后，再确认同一份计划：

```bash
autodl-pilot apply-plan --plan live.plan.json --confirm
```

实例创建后，用 snapshot 查看分配实例的当前时价。实验结束时关机，结果和 checkpoint 取回后再释放实例：

```bash
autodl-pilot api snapshot INSTANCE_UUID
autodl-pilot api status INSTANCE_UUID
autodl-pilot power-off INSTANCE_UUID
autodl-pilot power-off INSTANCE_UUID --confirm
autodl-pilot release INSTANCE_UUID
autodl-pilot release INSTANCE_UUID --confirm
```

不带 `--confirm` 的命令用于预览。CLI 不记录先前的确认状态，这个先预览、再执行的顺序由研究者或 Codex Skill 保持。`release` 会删除实例，通常放在结果取回之后执行。

## 配置示例

一份精简的工作量配置如下：

```toml
[project]
name = "paper-ablation"
reference_runtime_hours = 30
prediction_confidence = 0.75
min_vram_gb = 24
max_gpus = 2
scaling_efficiency = 0.82
budget_cny = 140
deadline_hours = 30
profile = "balanced"

image_uuid = "IMAGE_UUID"
cuda_v_from = 118
expand_system_disk_by_gb = 20
data_center_list = ["REGION"]
stop_policy = "Power off after completion, failure, or deadline"

[project.admission]
scientific_go = true
smoke_passed = true
data_ready = true
environment_ready = true
checkpoint_ready = true
```

再加入一个租用候选：

```toml
[[offers]]
id = "autodl-candidate"
name = "Current AutoDL quote"
kind = "rent"
provider = "autodl"
gpu_model = "GPU_MODEL"
gpu_spec_uuid = "GPU_SPEC_UUID"
vram_gb = 48
available_gpus = 2
price_per_gpu_hour = 2.40
performance_factor = 1.0
performance_confidence = 0.8
setup_hours = 0.3
transfer_hours = 0.4
multi_gpu_efficiency = 0.88
quote_source = "current_console_quote"
quote_is_current = true
```

带注释的完整配置见 [`examples/project.toml`](examples/project.toml) 和 [`examples/offers.toml`](examples/offers.toml)。数据盘或其他已知费用可以通过 `fixed_cost` 加入估算。

## Codex 与 MCP

安装 `mcp` extra 后，项目会提供调度、账户读取、实例查询和生命周期操作工具。仓库内的 Codex Skill 会引导 Codex 收集工作量依据、比较候选方案，并在需要付费或删除实例时询问研究者。

- [`.mcp.json`](.mcp.json)：Windows 配置，从仓库虚拟环境启动服务。
- [`docs/mcp.unix.json`](docs/mcp.unix.json)：Linux/macOS 配置；在这些平台加载本地插件前，将它复制为仓库根目录的 `.mcp.json`。
- [`skills/autodl-research-pilot/SKILL.md`](skills/autodl-research-pilot/SKILL.md)：Codex 工作流。

把仓库作为本地 Codex 插件加载后，可以直接这样描述任务：

> 根据当前工作量和 AutoDL 报价，按 balanced 档规划这次实验。列出 Pareto 备选和创建请求预览，等我确认后再创建实例。

## CLI 速查

| 命令 | 用途 |
|---|---|
| `autodl-pilot plan` | 比较候选资源并生成计划 |
| `autodl-pilot doctor` | 检查本地配置及可选 API 连接 |
| `autodl-pilot api ...` | 读取余额、实例、镜像、库存、状态或 snapshot |
| `autodl-pilot apply-plan` | 预览或创建所选租用实例 |
| `autodl-pilot power-on` | 在 v0.1 中预览实例开机请求 |
| `autodl-pilot power-off` | 预览或关闭实例 |
| `autodl-pilot release` | 预览或删除实例 |

完整参数可通过 `autodl-pilot --help` 或 `autodl-pilot COMMAND --help` 查看。正常命令结果和受控错误采用 JSON，方便脚本组合。

## 当前状态

`0.1.0` 已覆盖调度和 AutoDL Pro 实例生命周期操作。目前的限制包括：

- 个人 Pro 的租前价格由用户填写，分配实例时仍可能变化。
- 预算、截止时间和 stop policy 用于计划与审批；当前版本没有后台监控或自动关机。
- 文件传输、远程任务监管和 checkpoint 拉取尚未集成。
- CLI 与 MCP 中的 `power-on` 目前只提供请求预览。
- 数据盘等额外费用只有写入 `fixed_cost` 后才会进入估算。

API 覆盖范围和金额单位见 [AutoDL API 说明](docs/AUTODL_API_BOUNDARIES.md)。这是一个社区项目，与 AutoDL 没有关联。

## 开发与贡献

```bash
python -m unittest discover -s tests -v
```

测试覆盖调度器、配置、计划执行、API 客户端、CLI 和 MCP 工具发现；CI 在 Python 3.11、3.12 与 3.13 上运行。

欢迎提交改进。参与方式见 [CONTRIBUTING.md](CONTRIBUTING.md)、[SECURITY.md](SECURITY.md) 和 [Issues](https://github.com/chengxi271-commits/autodl-research-pilot/issues)。影响本项目设计的既有工作收录在 [ACKNOWLEDGEMENTS.md](ACKNOWLEDGEMENTS.md)。

## 许可证

[Apache-2.0](LICENSE)

