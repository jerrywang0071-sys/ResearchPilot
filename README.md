# ResearchPilot

**在同一个对话里，让 2–5 个模型协商分工、并行完成任务，再互相审阅交付物。**

ResearchPilot 是面向本地项目的 AI Agent 工作台，提供 Web 界面和 Python SDK。你可以查看成员为什么接下某项任务、工具读了哪些文件、每次请求还剩多少上下文，并在写入前检查文件内容。

[快速启动](#快速启动) · [接入模型](#接入模型) · [团队协作](#团队协作) · [本地项目与权限](#本地项目与权限) · [架构设计](docs/架构.md)

![ResearchPilot 工作台首页，左侧管理项目与团队，右侧查看模型配置和上下文](docs/demo/start.png)

## 快速启动

建议使用 Windows x64、Python 3.13 和 Node.js 24。Python 最低为 3.12。前端也可选 Node.js 22.13 及以上的 22.x 版本，部分依赖不支持 23.x。以下命令在新下载的项目根目录用 PowerShell 执行。首次安装需要能访问 Python 包源和前端锁文件指定的 `registry.npmmirror.com`，或已有对应缓存。

```powershell
$env:PYTHONUTF8 = '1'
$env:TEMP = (New-Item -ItemType Directory -Force .local/tmp).FullName
$env:TMP = $env:TEMP
$env:PIP_CACHE_DIR = Join-Path $PWD '.local/pip-cache'
$env:npm_config_cache = Join-Path $PWD '.local/npm'

python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -c requirements.lock -e ".[dev]"
npm --prefix web ci --ignore-scripts --no-audit --no-fund
npm --prefix web run build
.\.venv\Scripts\python.exe -m researchpilot.api
```

打开 **[http://127.0.0.1:8765](http://127.0.0.1:8765)**。以后只需运行最后一行，按 Ctrl+C 停止服务。前端源码有更新时，先重新构建。仓库不包含模型权重、推理引擎或已编译的 `web/dist`，启动时不会下载或运行本地大模型。

### 第一次运行

无需 API 密钥或 Docker 即可体验预设任务。在「示例项目」选择「离线演示」，点击任务卡片并发送。打开「运行轨迹」查看工具调用和审批过程，在「上下文」切换请求快照。

想了解分工流程，可以在新项目中打开「团队协作」→「离线团队演示」。离线演示使用脚本模拟成员。自由对话和自定义团队目标需要接入真实模型。

## 接入模型

在「模型设置」中选择服务商，核对请求域名，填写对应的 API 密钥。点击「检测连接」获取模型列表，选择有权限的型号或手填模型 ID，再点击「保存并使用」。列表请求成功后，建议再用简单任务确认推理和工具调用是否可用。

| 内置服务 | 请求域名 | 可选的服务端环境变量 |
| --- | --- | --- |
| OpenAI · GPT | `api.openai.com` | `OPENAI_API_KEY` |
| Anthropic · Claude | `api.anthropic.com` | `ANTHROPIC_API_KEY` |
| Google · Gemini | `generativelanguage.googleapis.com` | `GEMINI_API_KEY` |
| DeepSeek | `api.deepseek.com` | `DEEPSEEK_API_KEY` |
| 月之暗面 · Kimi | `api.moonshot.cn` | `MOONSHOT_API_KEY` |
| 智谱 · GLM | `open.bigmodel.cn` | `ZHIPUAI_API_KEY` |

- 界面输入的密钥仅保存在本地服务进程内，同一服务的标签页共用。移除临时密钥或停止服务即可清除。若启动时设置了环境变量，移除临时密钥后会回到环境配置。
- 内置云端连接遵循系统代理设置，支持 `HTTPS_PROXY`。Kimi 和 GLM 使用国内通用 API。可用型号、工具协议和推理档位取决于具体端点与账号。
- **自建兼容服务**需要在启动前配置 `RP_OPENAI_URL` 和 `RP_OPENAI_MODEL`，密钥可用 `RP_OPENAI_KEY`。Anthropic 兼容服务使用对应的 `RP_ANTHROPIC_*`。基地址不带末尾的 `/v1`，只配置一个协议即可。只有同一服务确实提供两种协议时，才共用 `RP_LOCAL_URL` 和 `RP_LOCAL_MODEL`。

### 上下文与费用

输入框旁按成员显示最近一次请求的输入量、窗口和预留输出。点击额度查看请求快照。**输入余量**按可用输入上限减去最近一次输入计算，尚未计入正在编辑的内容。任务累计用量在「上下文」面板单独统计。

窗口和单次输出上限可手填，留空采用推荐值。`32K` 表示 32,768 tokens。提高本地设置无法扩大服务商实际支持的窗口。输入过长时，工作台压缩较早历史和可省略的背景，保留原始会话记录。若没有成员能容纳完整待审稿，审阅会停止。推理强度和输出上限分别设置，较高档位可能增加费用与耗时。详见[模型协议与预算](docs/adr/02-models.md)。

## 团队协作

在「团队协作」中选择 2–5 个不同模型，指定协调者，给每人设置推理强度。专长提示可留空，让成员自行提案。可以从一个有明确交付物的目标开始。

> 为初学者制作一个可离线打开的学习页面，包含每日计划、知识卡和随堂测验。先约定数据结构和文件分工，再分别实现。互审时检查答错重试会不会重复计分，并给出手工验收步骤。

| 阶段 | 工作台如何处理 |
| --- | --- |
| 提案与拆解 | 每名成员提出擅长的工作，协调者整理任务、接口约定、交付文件和预计输出量。 |
| 独立他评与协商 | 成员先独立给其他人评分，再自评并交换提议。讨论可以调整自评，已提交的他评保持不变。 |
| 分配与执行 | 每人一项。先尽量减少预计超出输出预算的部分，再选全队总分最高的组合。各成员并行执行。 |
| 互审与交付 | 另一名成员审阅完整草稿，原作者按需修订一次。协调者汇总结果，用户逐个确认新文件。 |

**分工评分**采用他评均分 × 70% + 自评 × 30%。仅有一种有效评分时使用该项，两种都缺失时停止分工。展开成员卡片即可查看评分、理由和讨论记录。

**请求上限**留空时不限次数。首次使用付费模型建议设置上限。手动上限最低为 `8 × 人数 + 2`，包含修订预留。多轮读文件会增加用量，请求次数不能直接换算成金额。

**文件与重试**方面，团队只读模式保留草稿。允许写入时，每人最多交付 3 个项目根目录下的新 UTF-8 文本文件，逐文件审批，不覆盖已有文件或执行命令。失败且没有已保存文件或待核对写入时，可在原会话单独发送「继续」，按原目标重新分工并重新计费。[查看团队分工与预算规则](docs/V1团队协作计划.md)

## 本地项目与权限

- 「导入本地项目」支持连接原目录和导入副本。连接原目录后，获准写入会影响原文件。首次使用建议选择「只读」。导入副本最多 32 个 UTF-8 文件，单个不超过 1 MiB，合计不超过 8 MiB。
- 单人模式提供 Chat、Plan、Agent 和 Autonomous。Plan 禁止写入。Autonomous 按行执行目标，遇到失败、取消或预算耗尽时停止。
- 单人终端工具在标准、逐次询问和自动授权模式下使用 Docker，需要事先准备 `python:3.12-alpine` 镜像。「完全访问」允许经确认的宿主机命令，可能产生无法撤销的副作用。MCP 和公开文档读取默认关闭。
- 工作台面向本机单用户。默认数据目录 `.researchpilot/` 包含项目登记、会话和 SQLite 数据，未加密。可用 `RP_HOME` 更改目录，`RP_PORT` 更改端口，`RP_WORKSPACE` 指向独立项目。请将项目和数据目录分开。

> **使用云端前请确认项目可对外共享。** 只读权限仍允许读取文件。参与模型可能收到任务、会话节选、项目摘要、记忆、工具结果、讨论和草稿。常见凭证会被遮蔽，但自由文本可能包含敏感信息。请勿提交密钥、本机数据库、请求日志或项目副本。

## 查看接口操作日志

默认日志为 `.researchpilot/logs/audit.log`。如果设置了 `RP_HOME`，请到该目录下的 `logs` 查看。日志只保存在本机，每行一条 UTF-8 JSON 记录。文件达到约 5 MiB 时轮换，另保留最近 4 个备份。

- 创建项目或会话、导入文件、配置模型、发起任务、批准或取消操作、增删改记忆、切换插件、技能和学习设置等请求都会写入日志。只读查询和事件流不会刷屏。
- `api` 记录包含 UTC 时间、请求编号、HTTP 方法、路由模板、操作、参数摘要、状态码、是否成功、耗时和响应摘要。可按响应头 `X-Request-ID` 查找对应记录。未通过访问检查的请求仅保留接口和失败信息等元数据。
- 任务提交成功只表示工作台已受理。用返回的 `response.id` 查找 `run.finished` 的 `run_id`，核对最终状态、独立验证结果、模型及工具调用次数。不同记录可能交错出现。
- 日志只保留允许的资源编号、开关、受支持的选项、数量或长度等，不复制请求头、密钥、任意路径、对话、记忆、上传文件和模型回复原文。日志含操作时间和资源编号，请勿公开。工作台按本机单用户设计，日志不能区分共用系统账号的不同人员。
- 日志写入失败时，服务会提示检查权限和磁盘，相关接口响应头带有 `X-Audit-Status: unavailable`。已完成的操作仍然有效，重试前请先确认当前数据。

在项目根目录用 PowerShell 查看最近 20 条操作。

```powershell
$dataDir = if ($env:RP_HOME) { $env:RP_HOME } else { '.researchpilot' }
Get-Content -LiteralPath (Join-Path $dataDir 'logs/audit.log') -Encoding UTF8 -Tail 20 |
    ForEach-Object { $_ | ConvertFrom-Json } |
    Format-List
```

使用脚本调用接口时，同样需要通过服务端的来源、令牌、参数、资源归属及操作权限检查。有正文的写请求使用 JSON 对象，普通接口最多 1 MiB，项目文本副本接口最多 20 MiB，解码后仍受上面的文件限制。无参数操作只接受空正文或 `{}`。请勿重复提交同名字段或添加未声明的查询参数。

## 开发与验证

Web 界面使用 Vue 3 和 TypeScript，后端使用 FastAPI 与 SQLite。Python SDK 和 Web 共用自研的 ReAct 循环、工具注册和事件记录。

| 代码入口 | 适合从这里了解 |
| --- | --- |
| [core](src/researchpilot/core) · [tools](src/researchpilot/tools) · [permissions](src/researchpilot/permissions) | 工具调用、执行预算、权限检查 |
| [team](src/researchpilot/team) · [models](src/researchpilot/models) | 分工算法、互审、协议适配 |
| [context](src/researchpilot/context) · [verification](src/researchpilot/verification) · [eval](src/researchpilot/eval) | 上下文压缩、结果验证、独立判分 |
| [api](src/researchpilot/api) · [web](web/src) | 服务接口、会话和工作台界面 |

在项目根目录运行以下命令。默认测试无需真实模型、付费密钥或 Docker。

```powershell
.\.venv\Scripts\python.exe examples/minimal_agent.py
.\.venv\Scripts\python.exe examples/workspace_report.py
.\.venv\Scripts\python.exe -m pytest --strict-config --strict-markers -W error -q
npm --prefix web test
npm --prefix web run build
```

[最小 SDK 示例](examples/minimal_agent.py) 展示一次加法调用和结果回填。[文件示例](examples/workspace_report.py) 在隔离目录生成报告，随后重新读取文件进行验证。内置客观验收覆盖加法、受限目录列表和销售报告。其他目标可能显示「待补充证据」，团队互审也无法替代实际运行和验收。

[安装说明](docs/adr/09-install.md) · [MCP 接入](docs/adr/08-mcp.md) · [架构决策](docs/架构.md)
