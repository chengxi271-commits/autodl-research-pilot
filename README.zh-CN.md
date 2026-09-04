<p align="center">
  <img src="assets/logo.svg" width="680" alt="AutoDL Research Pilot">
</p>

<p align="center">
  <strong>面向 Codex 科研工作流的任务感知 AutoDL 调度器。</strong><br>
  先估算任务、选择地区与 GPU，再检查远程运行环境，由研究者决定何时开始计费。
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

AutoDL Research Pilot 为 Codex 补齐租卡决策需要的上下文：实验约束、峰值磁盘需求、已准备数据的地区、传输条件、实时库存、任务吞吐证据、预算和截止时间。它先生成可审阅计划，得到确认后再创建资源；实例分配完成后，还能通过 SSH 检查真实运行环境，避免实验启动后才发现空间或网络不合适。

v0.3 将租用流程延伸为完整的运行闭环：

- Developer API 只读请求具备结构化故障诊断和有界重试；
- 支持操作系统 keyring，以及明确启用的 Pro 网页兼容控制面；
- 用一份带类型的清单查看 Pro 与 Elastic 资源；
- 租前检查磁盘、持久化、地区、运行方式与网络需求；
- 采集文件系统、CPU、内存、GPU 和有界网络探测结果；
- 付费操作遵循预览 → 确认 → 回执。

默认控制面是 [AutoDL 官方 Developer API](https://www.autodl.com/docs/common_api/)。网页会话兼容能力单独实现，调用时会明确显示，且必须主动开启。

## 快速开始

### 安装

```bash
git clone https://github.com/chengxi271-commits/autodl-research-pilot.git
cd autodl-research-pilot
python -m venv .venv
```

Windows PowerShell：

```powershell
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[full]"
```

Linux / macOS：

```bash
source .venv/bin/activate
python -m pip install -e '.[full]'
```

`full` 包含 MCP、操作系统 keyring 和 SSH 依赖。只需要其中一项时，可分别安装 `.[auth]`、`.[remote]` 或 `.[mcp]`。

### 保存 Developer Token

推荐使用以下登录命令。终端不会回显 Token，凭据保存在操作系统 keyring 的固定服务 `autodl-research-pilot` 中：

```bash
autodl-pilot auth login
autodl-pilot auth status
autodl-pilot doctor --live
```

不再使用时，执行 `autodl-pilot auth logout` 删除保存的 Developer Token。

临时终端也可以使用 `AUTODL_TOKEN`。环境变量的优先级高于 keyring，而且每次请求都会重新读取。

```powershell
$env:AUTODL_TOKEN = "YOUR_TOKEN"
```

```bash
export AUTODL_TOKEN='YOUR_TOKEN'
```

项目 TOML、计划、回执、日志和请求预览都不会写入 Token。

### 租用前描述任务

```bash
cp examples/elastic.project.toml my-run.project.toml
cp examples/elastic.catalog.toml my-run.catalog.toml
autodl-pilot workload-inspect --project my-run.project.toml
```

项目文件包含四组简洁约束：

- `runtime`：`mode`、`audition` 或 `full` 阶段，以及启动策略。跨产品
  比较时使用 `product_default`：Pro 解析为
  `manual_after_preflight`，Elastic 解析为 `embedded_preflight`；
- `capacity`：系统环境、热工作区、缓存、持久化输出和余量分别占用多少
  空间，以及工作区/持久化 inode、CPU、总 RAM、RAM working set、GPU
  数量与显存下限；
- `storage`：工作区、缓存与持久化输出的实际路径。路径决定每项容量由
  哪个文件系统承担，同时记录已经准备好的地区；
- `network`：总下载量、所有数据源、用于计算传输 ETA 的主下载源、缓存
  状态，以及各地区的实测速率。

`workload-inspect` 返回可用产品集合。只有恰好一个产品适配时才填写
`recommended_backend`；Pro 与 Elastic 都适配时，该值保持为空，同时返回
`requires_cost_time_comparison=true`，此时应生成两份候选计划并运行
`portfolio-plan`，不能默认选 Elastic。尚未测量的信息会原样列出。

### 生成并比较候选计划

```bash
autodl-pilot discover --catalog my-run.catalog.toml --output live-context.json
autodl-pilot live-plan \
  --project my-run.project.toml \
  --catalog my-run.catalog.toml \
  --profile balanced \
  --output elastic.plan.json

# 仅在本地展示请求，不修改远端状态
autodl-pilot apply-live-plan --plan elastic.plan.json
```

实时规划将每个 GPU 档位与地区的组合视为独立候选。最终请求绑定一个已经观测到库存的地区，并携带 Catalog 中的 `price_to` 上限。确认时会重新检查余额、库存、部署名称、镜像、任务约束、地区存储、预算和截止时间，然后才调用创建接口。

当 `launch_policy = "product_default"` 时，Elastic 会采用嵌入式
preflight。Catalog 必须提供 `preflight_cmd`，最终前台命令等价于
`preflight_cmd && cmd`。preflight 应在大文件下载或模型加载前检查挂载、
实际剩余空间与 inode、运行环境和冻结输入；失败时科研命令不会启动，有限
任务容器随前台命令退出。

如果 workload inspection 表明两种产品都适配，应使用同一个项目约束和
当前 Pro 报价再生成一份 Pro/local 计划：

```bash
autodl-pilot plan \
  --project my-run.project.toml \
  --offers current-offers.toml \
  --profile balanced \
  --output pro.plan.json

autodl-pilot portfolio-plan \
  --plan pro.plan.json \
  --plan elastic.plan.json \
  --profile balanced \
  --output portfolio.json
```

按照 `portfolio.json.next_action` 继续。如果获胜候选不是其来源计划中已经
选中且可执行的候选，应回到对应 planner 重建该计划。来源计划更新后，只
确认最终获胜的一份；若 Elastic 获胜：

```bash
autodl-pilot apply-live-plan --plan elastic.plan.json
autodl-pilot apply-live-plan \
  --plan elastic.plan.json \
  --receipt runs/my-run.receipt.json \
  --confirm
```

未满足显存、预算、截止时间、库存或科研准入条件的候选会在评分前移除。其余候选的总时间包含排队、启动、传输和按任务性能修正的计算时间；总费用使用保守计费时长与已经批准的时价上限。AutoDL Pro 候选的传输时间至少等于获批地区中最慢的主下载源实测 ETA，避免 offer 中过小的冷启动估计绕过预算或截止时间。`economy` 选择保守总费用最低的方案，`time` 选择可行候选中最快的方案，`balanced` 在 Pareto 前沿上按费用 45%、时间 55% 计算遗憾值，`custom` 使用项目权重。性能系数应来自相同模型、精度、batch 语义和数据路径的短跑。

### 检查已经分配的运行环境

```bash
autodl-pilot resources

autodl-pilot resource-inspect elastic DEPLOYMENT_UUID \
  --container-uuid CONTAINER_UUID \
  --runtime

autodl-pilot runtime-preflight elastic DEPLOYMENT_UUID \
  --container-uuid CONTAINER_UUID \
  --project my-run.project.toml \
  --plan elastic.plan.json \
  --network

autodl-pilot resource-watch elastic DEPLOYMENT_UUID \
  --container-uuid CONTAINER_UUID \
  --samples 6 \
  --interval 60 \
  --runtime
```

`runtime-preflight` 会定位工作区、缓存和持久化输出所在的真实文件系统，
将落在同一设备上的路径合并后，再比较总字节/inode 需求与实际剩余容量。
传入获批的 `--plan` 后，还会核对 GPU 数量、型号与地区：Elastic 必须
等于计划中的精确单区，Pro 必须位于获批的 `data_center_list` 集合内。
SSH 探测同时采集 CPU/load、内存、文件系统和 GPU 使用率。连接凭据
只在建立会话时存在，对外结果会脱敏。

完整 Pro 任务使用 `product_default` 时会解析为
`manual_after_preflight`。不要预设 `start_command`：先创建或开机，使用
获批计划执行 `runtime-preflight --plan`，通过后再从 SSH 启动大任务。
AutoDL 明确说明 Pro 的 `start_command` 失败不影响实例开机，因此
`running` 状态不等于科研任务已经通过准入。

## API 为什么会“突然失灵”

一次失败不足以说明原因。v0.3 在每个 `AutoDLError` 中保留可行动的分类：

| 分类 | 常见信号 | 客户端处理 |
|---|---|---|
| `configuration` | 没有可用凭据来源 | 在发起网络请求前停止，并指向 `auth login` 或 `AUTODL_TOKEN` |
| `auth` | `AuthorizeFailed`、HTTP 401、Token 无效 | 不重试，由人更新 Developer Token |
| `permission` | HTTP 403、产品或子账号访问错误 | 其他可用能力继续工作，只报告受影响的产品权限 |
| `transient` | 传输失败、HTTP 408/429/5xx | 只读调用最多尝试三次，并执行退避 |
| `request-shape` / `contract` | 请求格式被拒、返回结构或端点发生变化 | 保留 `code`、`msg`、HTTP 状态和 `request_id` |

变更请求始终只尝试一次。创建、开关机、停止或删除发生超时后，远端可能已经完成操作；正确动作是先核对资源状态，再决定是否重发。

[Pro API 文档](https://www.autodl.com/docs/instance_pro_api/)将 `snapshot` 和 `status` 定义为携带 JSON body 的 GET 请求，部分 HTTP 链路会拒绝这种形态。默认 `auto` 模式先发送官方写法；只有收到明确的 400、405、422 或 request-shape 错误，才改用 query 参数兼容形式。认证和权限错误不会触发切换。可以设置 `AUTODL_GET_PAYLOAD_MODE=json` 强制使用官方格式，或设置为 `query` 直接选择兼容形式。

AutoDL 公开文档说明了 Developer Token 的获取位置，但没有公布 refresh 接口或 Token 有效期契约。v0.3 每次请求都会重新读取环境变量或 keyring；需要更新时执行 `autodl-pilot auth login`。客户端不会从网页自动抓取新 Token。

`autodl-pilot auth status --live` 与 `doctor --live` 会分别探测各项能力。余额可读不代表 Pro 实例、Elastic 部署、镜像和库存拥有同一组权限。AutoDL 分别规定了 [Pro](https://www.autodl.com/docs/instance_pro_api/)、[Elastic](https://www.autodl.com/docs/esd_api_doc/)和[子账号](https://www.autodl.com/docs/c_user/)的使用条件。

`auth status` 还会显示实际生效的凭据来源。`AUTODL_TOKEN` 与 keyring 同时
存在时，环境变量优先，并返回 `keyring_shadowed_by_environment=true`；更新
keyring 后应先清除旧环境变量，否则请求仍会使用旧 Token。

`auth status` 还会把 JWT 形态中的 `aud`、`tenant` 和 `exp` 作为未经验证的路由提示展示；账户标识与凭据本身不会输出，这些提示也不能替代真实 capability 探测。

## 显式开启 Pro 网页兼容控制面

当官方 Pro 端点不可用，而已登录网页仍然可以管理同一个实例时，v0.3 可以使用由人提供的浏览器会话凭据：

```bash
autodl-pilot auth console-login --app-version APP_VERSION

# 优先 Developer API；符合条件的 Pro 读取故障才切换网页兼容层
autodl-pilot --pro-control-plane auto resources
autodl-pilot --pro-control-plane auto resource-inspect pro PRO_UUID --runtime

# 直接指定兼容控制面
autodl-pilot --pro-control-plane console api instances

# 已关机 Pro 根文件系统的补救路径；每次先显示网页端价格预览
autodl-pilot --pro-control-plane auto pro-disk-expand PRO_UUID \
  --required-free-gib REQUIRED_FREE_GIB
autodl-pilot --pro-control-plane auto pro-disk-expand PRO_UUID \
  --required-free-gib REQUIRED_FREE_GIB \
  --current-free-gib CURRENT_FREE_GIB --confirm

autodl-pilot auth console-logout
```

`console-login` 会提示输入当前浏览器会话的 `Authorization`，并与 `AppVersion` 一起存入操作系统 keyring。使用已观察到的子账号路由时，设置 `AUTODL_CONSOLE_SUB_USER=1`。

对于已经关机的 Pro，`--required-free-gib` 表示根文件系统所需的剩余空间，不是创建时的扩容
增量。命令会从 snapshot 读取当前根盘剩余量，再计算
`ceil(required - current)`；只有 snapshot 没有可用根盘数据、而
`runtime-preflight` 已经测得该值时，才传 `--current-free-gib`。这个命令
不会扩 `/root/autodl-tmp` 或外部挂载。

这些前端路由**不属于 AutoDL 已发布的 Developer API**，可能随网页版本变化，也没有公开的稳定性承诺。只有显式传入 `--pro-control-plane console` 或 `auto` 才会启用。对于 Pro 读取，`auto` 会在 auth、permission、contract 和 request-shape 故障时切换；Developer API 的短暂网络故障仍会原样呈现。已经确认的开关机操作不会通过另一控制面再次发送：应先核对状态，如仍需操作，再显式选择 `console` 并重新预览。Elastic 操作与 Pro 创建继续使用官方 Developer API。

## 三套资源控制面

AutoDL 的三类资源使用不同标识和生命周期：

| 控制面 | 本项目的观察方式 | 适合的任务 |
|---|---|---|
| **容器实例 Pro** | `/api/v1/dev/instance/pro/*`；API 列表、状态、snapshot 和生命周期 | 可重启或交互式任务、Jupyter、创建时设置系统盘 |
| **企业 Elastic** | `/api/v1/dev/deployment/*`；部署、容器、事件和过滤库存 | 前台批处理任务与弹性服务 |
| **普通算力市场实例** | 网页手工控制面；公开文档没有提供 Developer API 枚举 | 手工挑选主机和使用算力市场的数据盘扩容流程 |

官方[弹性部署说明](https://www.autodl.com/docs/elastic_deploy/)明确列出了它与算力市场实例的差异：Elastic 本地数据盘固定为 50GB，没有 Jupyter 入口，停止后不能重新开机，生命周期结束后也不保留本地数据。Pro 使用独立端点族和 `pro-*` 标识。某台实例没有出现在普通“容器实例”页面中，不代表它不存在或没有产生费用。

`autodl-pilot resources` 将 Pro 实例、Elastic 部署和容器合并为带类型的 JSON，保留 `kind`、`resource_id`、父部署、状态、地区、GPU 和控制面来源。同时会明确返回 `manual_market_instances.discovered=false`，因为当前没有可引用的普通算力市场公开枚举 API。

## 磁盘与地区准入

磁盘需求在发出租用请求前确定：

- **路径映射：** `system_required_gb` 始终由根文件系统承担。
  `local_hot_required_gb`、`cache_required_gb` 与
  `persistent_required_gb` 分别跟随 `storage.workspace`、
  `storage.cache` 和 `storage.persistent_output` 所在的文件系统。
  `/root/autodl-tmp` 属于本地数据盘，`/root/autodl-fs` 与
  `/root/autodl-nas` 属于外部持久化存储，其他可写路径按系统盘处理。
  运行时会把实际落在同一设备上的路径合并，需求求和后只加一次余量。
- **Pro：** 创建时系统盘扩容量为
  `ceil(系统盘角色需求 + headroom - 30GB)`，结果最低为零。把缓存或
  workspace 放在系统盘还是 `/root/autodl-tmp` 会直接改变扩容量。
  [Pro 创建 API](https://www.autodl.com/docs/instance_pro_api/)支持扩
  0–500GB 系统盘；本地数据盘需求超过默认 50GB 时，扩系统盘并不会自动
  解决，因为 Developer API 没有数据盘容量字段。
- **Elastic：** 映射到 `/root/autodl-tmp` 的 workspace 与 cache 需求
  加上余量必须装进固定 50GB 本地盘；持久化输出必须映射到选定地区已经
  准备好的持久挂载。任一条件不满足都会在分配前排除。
- **文件存储：** `/root/autodl-fs` 是按地区挂载的共享存储，需要在每个候选地区提前初始化；它便于持久化与共享，I/O 低于本地盘，官方给出的 inode 上限是 20 万。参见[文件存储](https://www.autodl.com/docs/fs/)和[实例目录说明](https://www.autodl.com/docs/env/)。

Elastic Catalog 可以配置多个 `dc_list` 地区。库存会逐地区查询，每个 `(profile, region)` 结果独立保留；只要任务需要持久化输出，选定地区就必须出现在 `prepared_regions` 中，否则不能确认执行。

Pro 的公开 API 没有租前实时库存或市场报价端点，因此 Pro 方案应从账户的当前报价开始：

```bash
autodl-pilot plan \
  --project examples/project.toml \
  --offers current-offers.toml \
  --profile balanced \
  --output pro.plan.json

autodl-pilot apply-plan --plan pro.plan.json
autodl-pilot apply-plan \
  --plan pro.plan.json \
  --receipt runs/pro-run.receipt.json \
  --confirm
```

工作负载准入结果会写进计划，其中包含推导出的系统盘扩容量。确认创建成功后，回执记录资源 UUID 和获批方案，不包含连接密码，可用于后续 Codex 会话交接。

## 适配 AutoDL 网络

AutoDL 采用地区共享带宽，官方给出的地区总带宽约为 3–10Gbps，因此单台实例看到的链路会随负载变化（[网络说明](https://www.autodl.com/docs/network/)）。`workload-inspect` 会读取下载量、全部来源、`primary_download_source`、缓存状态和 `observed_mbps_by_region`；只有一个已准备地区时可以使用 `observed_mbps` 简写。runtime preflight 要求每个声明来源都有内置或调用者提供的探测地址，并分别测试；只有主下载源在该地区的观测用于计算传输 ETA。完整任务在选定地区没有主源观测时，会先要求短网络试跑。

完成可比的短跑后，可把实测计算与传输时间换算成地区化调度输入；人工确认工作量比例和实验语义一致后，再更新配置并重新规划：

```bash
autodl-pilot audition-calibrate \
  --project my-run.project.toml \
  --profile-id fast-24gb \
  --region westDC2 \
  --work-fraction 0.1 \
  --compute-seconds 900 \
  --download-bytes 1073741824 \
  --download-seconds 120
```

这里的下载样本必须来自项目声明的 `primary_download_source`；生成的地区
Mbps/ETA 会绑定该来源，不会泛化到其他下载源。

给 `runtime-preflight` 加 `--network` 后，它会探测 `sources` 中声明的
来源；单独调用 `resource-inspect` 时仍传一个不含凭据的
`--network-url`。每条路线使用 `Range: bytes=0-1048575`，最多接收 1MiB；
CLI 默认超时 10 秒，底层有界探针的硬上限为 30 秒，每次 preflight 最多
处理 8 个来源。Hugging Face 与 GitHub 可各测 direct 和命令级
`/etc/network_turbo`，因此每个来源最多 2MiB；其他来源只测一条路线。
所有声明的来源都是必需项。没有内置映射的来源会阻断网络 preflight，
直到为真实来源提供不含凭据的探测对象；多个自定义来源可以重复传参：

```bash
autodl-pilot runtime-preflight elastic DEPLOYMENT_UUID \
  --container-uuid CONTAINER_UUID \
  --project my-run.project.toml --plan elastic.plan.json --network \
  --network-source-url private_oss=https://HOST/PATH/probe.bin
```

普通容量/遥测检查可以不传 `--network`，但这种结果不能证明完整下载已经
就绪。代理变量不会遗留到依赖安装和训练阶段。

仓库自带的大文件下载器会先验证服务端是否支持字节范围，保留已经完成的分块，并通过原子改名发布最终文件：

```bash
autodl-resumable-http \
  "https://HOST/PATH/model.bin" \
  "/root/autodl-tmp/models/model.bin" \
  --workers 4
```

如果探测结果显示 GitHub 或 Hugging Face 适合走学术代理，将代理限制在这条下载命令中：

```bash
bash -lc 'source /etc/network_turbo && autodl-resumable-http "https://HOST/PATH/model.bin" "/root/autodl-tmp/models/model.bin" --workers 4'
```

[学术资源加速文档](https://www.autodl.com/docs/network_turbo/)说明该服务只覆盖受支持的学术域名，并且不承诺稳定性。pip/conda 依赖适合使用可切换的国内[软件源](https://www.autodl.com/docs/source/)，执行前不应继承学术代理。如果 `/root/autodl-tmp` 确实存在且容量充足，可设置 `HF_HOME=/root/autodl-tmp/cache`，避免 Hugging Face 缓存占满系统盘（[Hugging Face 指南](https://www.autodl.com/docs/huggingface/)）。

非空对象只有在服务器提供 strong ETag 或 Last-Modified，或调用者提供
权威 `--sha256` 时才允许断点复用。`.parts/object-identity.json` 会绑定
脱敏 URL、长度、validator 和可选摘要；分块请求使用 `If-Range`，对象
身份变化时拒绝旧分块。URL query 与凭据不会写入身份记录或 JSON 输出。
大型数据集优先放入同地区文件存储或对象存储，再将热数据复制到本地盘；
没有权威摘要时不会额外生成 checksum 文件。

## 监测与生命周期

Pro snapshot 提供 CPU、内存、系统盘/数据盘、连接信息和镜像进度；Elastic 列表与事件 API 提供资源分配和生命周期状态。动态 GPU 指标来自数据面：SSH、NVML/`nvidia-smi`，或企业账户可用的容器内 `127.0.0.1:2022` 接口（[性能指标监控](https://www.autodl.com/docs/metric_monitor/)）。

`resource-watch` 每次只采集 1–60 个样本。`--hourly-price-cny` 表示**单卡
每小时**价格；同时传入获批的 `--gpu-count`，费用估计按
`运行小时 × 单卡时价 × GPU 数量` 计算。计费开始时间、预算和截止时间会
生成需要人工处理的提醒，返回值保持 `automatic_stop=false`。

```bash
autodl-pilot resource-watch pro PRO_UUID \
  --samples 3 --interval 60 --runtime \
  --hourly-price-cny PRICE_PER_GPU --gpu-count GPU_COUNT \
  --billing-started-at ISO_TIME --budget-cny BUDGET
```

停止动作继续使用预览与确认：

```bash
autodl-pilot container-stop CONTAINER_UUID
autodl-pilot container-stop CONTAINER_UUID --no-cache --confirm

autodl-pilot deployment-stop DEPLOYMENT_UUID
autodl-pilot deployment-stop DEPLOYMENT_UUID --confirm

autodl-pilot power-off PRO_UUID
autodl-pilot power-off PRO_UUID --confirm
```

Elastic 的 `cmd` 决定容器生命周期：前台命令退出，容器随之停止。checkpoint 应在运行期间持续写入持久化位置；官方关机钩子只有 5 秒。容器复用可能带回旧文件，因此复用部署应先初始化独立运行目录。参见[弹性部署最佳实践](https://www.autodl.com/docs/elastic_deploy_practice/)。

## CLI 一览

| 命令 | 用途 |
|---|---|
| `auth`、`doctor` | 管理凭据来源并逐产品诊断 API 能力 |
| `workload-inspect` | 检查运行方式、磁盘、持久化、地区与网络需求 |
| `audition-calibrate` | 将可比短跑换算为地区化性能输入 |
| `portfolio-plan` | 当 Pro 与 Elastic 都适配时比较两边候选 |
| `discover`、`live-plan`、`apply-live-plan` | 读取 Elastic 库存、选择方案、预览或创建 |
| `plan`、`apply-plan` | 比较离线/本地/Pro 候选，预览或创建 Pro |
| `resources` | 在一份带类型清单中查看 Pro 与 Elastic |
| `resource-inspect`、`runtime-preflight` | 读取控制面状态，并可通过 SSH 检查实例 |
| `resource-watch` | 采集有限次观测，并给出预算/截止时间提醒 |
| `api ...` | 直接读取官方余额、Pro 与 Elastic 端点 |
| `power-on`、`power-off`、`image-save`、`release` | 预览或确认 Pro 生命周期动作 |
| `pro-disk-expand` | 显式使用网页兼容层预览价格并扩 Pro 系统盘 |
| `container-stop`、`deployment-stop`、`deployment-delete` | 预览或确认 Elastic 生命周期动作 |

正常结果和可控故障统一输出 JSON。完整参数见 `autodl-pilot --help`。

## Codex 与 MCP

安装 `mcp` extra 后，可将仓库作为本地 Codex plugin 加载。[`.mcp.json`](.mcp.json) 用于 Windows，[`docs/mcp.unix.json`](docs/mcp.unix.json) 用于 Unix。Codex 工作流位于 [`skills/autodl-research-pilot/SKILL.md`](skills/autodl-research-pilot/SKILL.md)。

MCP 的 `preflight_run` 默认 `network=false`，普通容量探测不会访问下载源。
完整网络 gate 需要传 `network=true`、`approved_plan`，并将自定义来源写成
`network_source_urls={"SOURCE":"https://HOST/PATH/probe.bin"}`。此时 workload
声明的每个来源都必须有探测结果。

可以从这句话开始：

> 检查这项任务的工作负载约束，比较已经准备好的 AutoDL 地区，并给我查看最终请求与运行时 preflight；任何付费或删除动作都先询问我。

## 当前边界

- 实时调度器目前创建单卡 Elastic `Container`；Job、ReplicaSet 和多卡策略需要单独的任务证据。
- Pro 公开 API 没有实时租前目录，Pro 规划依赖用户提供的当前报价。
- 普通算力市场实例没有文档化的 Developer API 枚举，因此不会出现在自动发现结果中。
- 网页兼容层只覆盖已实现的 Pro 读取和生命周期操作；它依赖当前人工提供的网页凭据，前端变化可能使其失效。
- 运行时检查只执行固定探测，不提供通用远程 shell 或训练执行器。
- `resource-watch` 只给出人工处理提醒，不会自动停止实例。
- Provider 价格字段与已购时长包尚未组成完整账单；长时间运行应以平台账单为准。

端点与单位说明见 [AutoDL API Boundaries](docs/AUTODL_API_BOUNDARIES.md)。本项目由社区维护，与 AutoDL 官方无隶属关系。

## 开发

```bash
python -m unittest discover -s tests -v
```

贡献方式见 [CONTRIBUTING.md](CONTRIBUTING.md)、[SECURITY.md](SECURITY.md) 和 [Issues](https://github.com/chengxi271-commits/autodl-research-pilot/issues)。

## License

[Apache-2.0](LICENSE)
