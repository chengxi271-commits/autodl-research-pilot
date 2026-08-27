<p align="center">
  <img src="assets/logo.svg" width="680" alt="AutoDL Research Pilot">
</p>

<p align="center">
  <strong>面向科研 Agent 的 API-first AutoDL 调度器。</strong><br>
  从实时库存生成有价格上限的 GPU 方案，计费开始前由人确认。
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

AutoDL Research Pilot 帮 Codex 回答两个实际问题：**这项实验现在要不要租 GPU？实时可用的卡里，哪一张值得租？**

企业弹性部署流程直接从 AutoDL 官方 API 开始：读取账户余额，按地区、CUDA、CPU、内存和价格范围查询 GPU 库存；Token 有相应权限时，也会带回已有部署与私有镜像。调度器再结合这项工作负载的吞吐证据，比较总完成时间与总费用，生成一份完整的 `Container` 请求。研究者确认前，请求只停留在本地预览。

时价高不等于总费用高。一张更快的卡若能把 30 小时的训练压到 8 小时，可能更早完成，也可能更省钱；一张顶级 GPU 若一直等 DataLoader，则只会按更高单价空转。这个项目估算整次运行，不做静态显卡排行榜。

## 功能

- **官方 API 是控制主线。** 企业账户的发现、规划、创建、查询、停止和删除都有 CLI 与 MCP 入口。
- **库存条件可直接执行。** 查询库存时使用的地区、CUDA、CPU/内存、GPU 型号和 `price_to` 会原样进入部署请求。
- **比较整次实验。** 运行、启动、传输、排队、真实工作负载吞吐、不确定性和已知固定费用共同进入成本—时间模型。
- **科研约束优先。** 显存、预算、截止时间、库存和运行准备状态是硬约束；不会为了塞进便宜卡而暗改模型、数据、精度、seed、batch 语义或评测方式。
- **提供四种常用偏好。** `economy` 选保守总费用最低，`time` 在预算内选完成最快，`balanced` 做成本—时间折中，`custom` 接受自定义权重。
- **付费操作先预览。** 所有变更默认只预览。确认创建 Elastic 部署前，会再次检查余额、同名运行、私有镜像访问与存在性、全部候选库存和截止时间。
- **同时提供 CLI、MCP 和 Codex Skill。** Skill 还包含 GPU 瓶颈判断、存储、镜像、前台命令、checkpoint，以及 Pro 与 Elastic 的生命周期差异。

## 快速开始：企业弹性部署

### 安装

```bash
git clone https://github.com/chengxi271-commits/autodl-research-pilot.git
cd autodl-research-pilot
python -m venv .venv
```

Windows PowerShell：

```powershell
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[mcp]"
$env:AUTODL_TOKEN = "YOUR_TOKEN"
```

Linux / macOS：

```bash
source .venv/bin/activate
python -m pip install -e '.[mcp]'
export AUTODL_TOKEN='YOUR_TOKEN'
```

Token 只放进当前进程环境。项目不需要把它写进 TOML、JSON、命令参数或 Git 仓库。

### 描述这次运行

复制企业样例，并替换镜像、命令、地区、资源范围、工作负载性能系数和价格上限：

```bash
cp examples/elastic.project.toml my-run.project.toml
cp examples/elastic.catalog.toml my-run.catalog.toml
```

Catalog 只列出你确实愿意使用的 GPU 档位，不负责收录 AutoDL 的全部型号。账户私有镜像将 `image_source` 设为 `private`，从 AutoDL API 文档附录复制的公共镜像 UUID 则设为 `public`。如果 `dc_list` 跨越多个地区，请先在每个地区准备输入与输出存储，否则只保留已准备好的地区。每个 `performance_factor` 应来自同工作负载短跑，或明确标为低置信估计；`price_ceiling_cny` 是你愿意接受的最高时价，不是项目声称的实时市场报价。

### 发现、规划、预览

```bash
autodl-pilot discover --catalog my-run.catalog.toml --output live-context.json

autodl-pilot live-plan --project my-run.project.toml --catalog my-run.catalog.toml --profile balanced --output run.plan.json

autodl-pilot apply-live-plan --plan run.plan.json
```

`live-plan` 默认自己执行实时发现，因此第一条 `discover` 可以省略。需要查看 API 到底返回了什么，或想固定一份只读快照供讨论时，再单独运行它。

预览会展示唯一运行名、GPU、可用地区、镜像及来源、前台命令、CPU/内存范围和价格上限，不发出任何变更请求。先检查 `selected.execution_ready`；如果为 `false`，`selected.needs_input` 会列出尚缺的账户权限、镜像或科研准入项。确认一份已具备执行条件的请求后运行：

```bash
autodl-pilot apply-live-plan --plan run.plan.json --confirm
```

确认阶段会重新读取余额、同名活动部署、选定的私有镜像和 Catalog 中全部库存过滤条件，检查保守运行时长是否仍能赶上冻结的截止时间，然后调用 `POST /api/v1/dev/deployment`。如果选定档位已经无货，或原本无货的候选重新出现，程序会回到规划状态，不会用过期排序创建，也不会擅自换卡或改动已批准的地区集合。

## 调度方法

对于 GPU 档位 `g`，调度器从参考运行时间出发：

```text
计算时间 = 参考运行时间 / 同工作负载性能系数
总时间   = 排队 + 启动 + 传输 + 计算时间
总费用   = 固定费用 + 计费时间 × 时价上限 × GPU 数量
```

性能证据置信度越低，保守时间与费用余量越大。违反硬约束的候选不会进入档位评分；剩余候选组成 Pareto 前沿，前沿中的每一项都不会同时比另一项更慢、更贵。

| 档位 | 选择规则 |
|---|---|
| `economy` | 保守总费用最低；同价时选更快方案 |
| `balanced` | 比较归一化成本遗憾值与时间遗憾值，默认权重 45% / 55% |
| `time` | 在预算范围内完成时间最短 |
| `custom` | 使用项目策略中的归一化权重 |

库存 API 返回空闲卡数，不返回精确价格，也不提供工作负载性能。因此项目把三类事实分开：

1. AutoDL API 证明指定价格范围内当前有库存。
2. Catalog 保存显存与同工作负载性能证据。
3. Elastic `price_to` 限制部署可接受的最高时价；调度器按该上限估算保守账单。

当前实时规划器只生成单卡 `Container`。AutoDL 文档说明库存查询默认按单卡判断，多张空闲卡可能分布在不同主机。多卡决策应先测真实任务的扩展效率，并确认同机容量，不能把库存数字直接相加。

## 如何让选卡真正变聪明

AutoDL 官方性能表适合做初始先验，但测试使用单卡和内存中的合成数据，没有 CPU 预处理与额外 I/O。最终应优先使用相同模型、精度、batch 语义和数据管线的短跑结果。

Skill 采用一条直接的瓶颈判断路线：

- GPU 利用率为 0：先检查是否调用 GPU，以及框架/CUDA 是否兼容。
- GPU 长时间稳定在约 90% 以上：更快 GPU 或经过实测的单机多卡可能有效。
- GPU 利用率低且波动：先查 CPU、DataLoader、存储和同步。
- CUDA OOM：先清理残留进程并测试 batch size 1，再判断是否需要更大显存。
- 进程在内存接近上限时被 `Killed`：需要更多容器内存，不是更多显存。

一次可比的成功运行结束后，把计算时长、启动/传输开销、容器实际时价和实测瓶颈写回对应 Catalog 档位。后续选卡依赖这份工作负载历史，逐轮减少对通用跑分的依赖。

存储同样属于调度的一部分。热数据适合放 `/root/autodl-tmp`，需要保留的 checkpoint 和结果必须在 Elastic 命令退出前进入 `/root/autodl-fs` 等持久化存储。完整的官方文档映射见 [AutoDL 科研运行指南](skills/autodl-research-pilot/references/autodl-field-guide.md)。

## 个人 Pro 账户

官方 Pro API 能读取余额、实例、状态、snapshot 和私有镜像，也能创建、开关机和释放实例；它没有公开的租前市场目录或库存 API。创建新 Pro 实例时，应从控制台取得当前报价，再使用离线规划入口：

```bash
autodl-pilot api wallet
autodl-pilot api instances
autodl-pilot api images
autodl-pilot plan --project project.toml --offers current-offers.toml --output pro.plan.json
autodl-pilot apply-plan --plan pro.plan.json
```

当前 Pro snapshot 文档虽提供 `payg_price` 原始字段，却没有声明单位；客户端会保留原值，不擅自换算。长跑前请到控制台核对实际价格。Pro API 只能按量创建，一次支持 1–4 张 GPU，公开的扩容参数是系统盘；API 开机只支持有卡模式，不支持控制台里的无卡模式。

仓库原有的离线样例仍适合在没有 Token 时测试调度器：

```bash
autodl-pilot plan --project examples/project.toml --offers examples/offers.toml --profile balanced
```

其中报价都是样本，不会通过当前报价执行门槛。

## 管理部署

```bash
autodl-pilot api deployments
autodl-pilot api containers --payload '{"deployment_uuid":"DEPLOYMENT_UUID","page_index":1,"page_size":10}'
autodl-pilot api events --payload '{"deployment_uuid":"DEPLOYMENT_UUID","page_index":1,"page_size":10,"offset":0}'

autodl-pilot deployment-stop DEPLOYMENT_UUID
autodl-pilot deployment-stop DEPLOYMENT_UUID --confirm

autodl-pilot deployment-delete DEPLOYMENT_UUID
autodl-pilot deployment-delete DEPLOYMENT_UUID --confirm
```

Elastic 训练命令应在前台运行；`cmd` 结束，容器随之停止。写成 `python train.py &` 会让训练进程与容器生命周期脱节。本地数据在停止后不具备持久性：未启用复用时会立即释放；复用缓存可能带回残留，但既不保证保留，也不能重启原容器。`cmd_before_shutdown` 也只有 5 秒，因此 checkpoint 持久化必须进入训练命令本身。

通过 SSH 启动 Pro 长跑时，使用 `screen`、`tmux` 或 Jupyter terminal，并把日志写进明确文件。先取回并验证结果，再执行 `release`；停止 GPU 计费和删除可恢复状态是两个不同动作。

## CLI 一览

| 命令 | 用途 |
|---|---|
| `discover` | 读取企业余额与过滤后的库存；有权限时附带部署和镜像 |
| `live-plan` | 实时发现并选择带价格上限的 Elastic 方案 |
| `apply-live-plan` | 预览或确认 Elastic 创建请求 |
| `plan` | 离线比较本地、已有实例和 Pro 候选 |
| `apply-plan` | 预览或确认 Pro 创建请求 |
| `doctor` | 检查 Python、Token 配置和可选 API 访问 |
| `api ...` | 读取余额、Pro 状态、Elastic 库存/镜像/部署/容器/事件 |
| `power-on`、`power-off`、`image-save`、`release` | 预览或确认 Pro 生命周期动作 |
| `deployment-stop`、`deployment-delete` | 预览或确认 Elastic 生命周期动作 |

正常结果和可控错误统一输出 JSON。完整参数见 `autodl-pilot --help`。

## Codex 与 MCP

安装 `mcp` extra 后，可将仓库作为本地 Codex plugin 加载。[`.mcp.json`](.mcp.json) 用于 Windows，[`docs/mcp.unix.json`](docs/mcp.unix.json) 用于 Linux/macOS。MCP 与 CLI 提供相同的发现、实时规划、预览、确认、读取和生命周期操作。

Codex Skill 位于 [`skills/autodl-research-pilot/SKILL.md`](skills/autodl-research-pilot/SKILL.md)。可以从这句话开始：

> 使用 AutoDL API 查看当前 Elastic 库存，按平衡档比较我支持的 GPU，并展示完整部署预览；得到我确认后再创建。

## 当前范围

版本 `0.2.0` 已实现 API-first 的企业单卡 `Container` 主线，同时保留 Pro 与离线规划。API 客户端负责控制面；SSH 传输、工作负载执行、训练指标和 checkpoint 取回属于由 Skill 协调的数据面。Catalog 回填由 Skill 引导完成，尚未接入自动遥测。只有显式写入 `fixed_cost` 的存储费用才会进入当前账单估算；已购 Elastic 时长包余额尚未建模，因此有时会高估边际现金费用。

端点与单位边界见 [AutoDL API Boundaries](docs/AUTODL_API_BOUNDARIES.md)。本项目由社区维护，与 AutoDL 官方无隶属关系。

## 开发

```bash
python -m unittest discover -s tests -v
```

CI 在 Python 3.11、3.12 和 3.13 上运行测试。贡献方式见 [CONTRIBUTING.md](CONTRIBUTING.md)、[SECURITY.md](SECURITY.md) 和 [Issues](https://github.com/chengxi271-commits/autodl-research-pilot/issues)。

## License

[Apache-2.0](LICENSE)
