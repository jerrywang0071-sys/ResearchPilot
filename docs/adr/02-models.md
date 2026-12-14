# 02.2 模型协议适配

## 范围与接口

按项目介绍 Q7，在 `researchpilot.models.adapters` 提供 `HTTPProvider(protocol, base_url, model, api_key="", *, on_delta=None, max_tokens=1024, timeout_s=60, capabilities=ModelCapabilities(), transport=None)`。协议由调用方明确选择，`openai` 和 `anthropic` 是本次工程选型。由 httpx 负责异步 HTTP，协议转换独立于核心循环。SDK 可显式传入 `httpx.MockTransport` 离线验收。服务地址不含 /v1，允许 HTTPS 或本机回环 HTTP。无密钥时省略鉴权头，不读取本地密钥，不跟随跳转，不自动切换供应商或重试。

`await provider.complete(messages, tools)` 返回 `ModelResponse`。请求支持文本、函数工具和按 ID 配对的结果。传入同步回调 `on_delta(str)` 时通过 SSE 增量推送文本，工具参数必须收齐并校验后才能返回。回调看到的部分内容不代表调用成功。`finish_reason` 只对正常返回提供 `stop` 或 `tool_calls`。截断、拒绝、畸形响应、网络失败均抛 `ModelProviderError`，异常不回显原文。外部取消继续传播。

`ModelCapabilities(tools=True, streaming=True, context_window=None)` 由接入方按实际模型声明。默认支持两种协议共同的工具与流式子集，未知窗口不虚构数值。禁用的能力在请求前拒绝，配置窗口时须为输入预留空间。输入估算与历史裁剪由阶段 04 处理。用量取供应商报告，缺失时保留 None。Anthropic 的输入用量区分未缓存与缓存，计入已报告的缓存读写量。未处理多模态、内置服务端工具或需要重放签名推理块的模式。

## 协议依据

- [OpenAI Chat Completions](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create) 和 [流式事件](https://developers.openai.com/api/reference/resources/chat/subresources/completions/streaming-events/) 规定工具参数为 JSON 文本，结果引用 tool_call_id。流可在结束前单独返回 usage。
- [Anthropic Messages](https://platform.claude.com/docs/en/api/messages/create)、[工具回填](https://platform.claude.com/docs/en/agents-and-tools/tool-use/handle-tool-calls) 和 [流式消息](https://platform.claude.com/docs/en/build-with-claude/streaming) 规定系统指令单列，tool_use 与后续 user 中的 tool_result 配对。流按块索引组装，累计用量以最新值为准。
- [Anthropic 用量说明](https://platform.claude.com/docs/en/build-with-claude/prompt-caching) 将命中缓存、写入缓存及未缓存的输入 Token 分开报告。适配器将三部分求和，不据此推断费用。
- 本机兼容性目标为 [llama-server](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md) 提供的两条路由。OpenAI 兼容请求使用 `max_tokens`，仅支持仍接受该字段的模型。使用本机服务验证兼容协议不能证明云端账号、网络和付费接口可用。

## 2026-12-13 推理强度与协议

模型能力由 `models/effort.py` 提供给界面和运行时。默认省略档位参数，DeepSeek 沿用关闭推理的默认配置。已知型号拒绝不匹配的档位。未识别的兼容接口把可选项标为未经验证，不自动降档或将不同模型的设置互相套用。

- 对 GPT-6 等使用 [Responses](https://developers.openai.com/api/docs/guides/reasoning) 的模型，发送 `reasoning.effort`、`store=false`。完整响应才触发工具，回填时沿用原调用标识。加密推理项仅在同次运行中回传。常规 Chat Completions 和 [Gemini](https://ai.google.dev/gemini-api/docs/openai) 使用 `reasoning_effort`。
- [DeepSeek](https://api-docs.deepseek.com/guides/thinking_mode/) 开启推理后，工具请求的同轮回填仅在内存中保留。跨任务的历史来自之前最多五轮的目标和答复摘录，每项最多 500 个字符。旧任务不含可重放的私有推理。
- [Anthropic](https://platform.claude.com/docs/en/build-with-claude/effort) 使用 `output_config.effort`。未知网关是否接受或执行相应档位，需要具体服务商验证。收到明确的输出上限信号后停止本次任务，避免相同预算下重复付费。

## 2026-12-14 工作台云端服务

工作台提供六个固定的 HTTPS 服务商，列表和推理共用 `models/cloud.py` 中的域名。各家凭证独立，不复用本地兼容端点的 `RP_OPENAI_KEY` 或 `RP_ANTHROPIC_KEY`。服务商实际授权的模型可能不同，可在「检测连接」后选择账号返回的模型或自行填写 ID。

- GPT 的 Chat Completions 使用 `max_completion_tokens`。Gemini 在同一任务内回传工具调用签名。DeepSeek 默认关闭思考模式，选择档位后开启。
- [Claude](https://platform.claude.com/docs/en/build-with-claude/thinking-tool-workflows) 走原生 Messages，使用 `x-api-key` 和 `anthropic-version`。支持自适应思考的预设选择档位后传递 `output_config.effort`，省略思考正文展示。工具回填时保留内容块顺序。若公开文本或工具参数已脱敏，原始块不会覆盖脱敏结果。
- [Kimi](https://platform.kimi.com/docs/guide/use-thinking-models) 使用国内站通用接口，K3 系列只按选择发送 `reasoning_effort`，不额外传思考开关。[GLM](https://docs.bigmodel.cn/cn/guide/models/glm-5.4) 使用智谱国内通用接口，5.3 和 5.4 系列保留思考，有工具的流式请求开启 `tool_stream`。Kimi 和 GLM 各自的 `reasoning_content` 仅供本次工具轮回传。新的任务使用前序对话摘录。
- 本地估算会计入 Claude、Kimi、GLM、Gemini、DeepSeek 仍需回传的私有字段。压缩旧工具组时同时释放相应估算量。快照、讨论和项目历史只留公开信息与数字。估算基于 UTF-8 字节数，实际用量以服务商报告为准。
- 模型列表和推理请求每次读取系统代理配置，复用 TLS 验证上下文，不跟随重定向。回环推理端点保持直连。临时凭证只保存在服务进程内。提交任务时核对随机配置版本，避免旧页面静默使用更换后的账号或模型。
- 工作台按服务、模型 ID 保存用户填写的上下文窗口与输出上限。外接网关按端点区分配置。通用读文件工具按 UTF-8 字节分页，模型通过字符偏移量继续读取，仍受每轮工具和请求次数限制。

### 2026-12-14 的推荐与边界

下表的窗口是输入框推荐值。已知型号的单次输出推荐值为 32,768，这是工作台的起始设置。下限指允许设置的最小预算，没有承诺模型会生成的最少字数。除明确的协议最低值外，工作台最低可填 1。服务商的实际支持情况以账号和模型版本为准。

| 模型 | 推荐窗口 | 单次输出上限可填范围 | 说明 |
| --- | ---: | ---: | --- |
| [DeepSeek Flash、V4 Pro](https://api-docs.deepseek.com/api/list-models/) | 1,048,576 | 1–393,216 | [Chat Completions 参数](https://api-docs.deepseek.com/api/create-chat-completion/)使用 max_tokens |
| [GPT-6.3 Astra](https://developers.openai.com/api/docs/models/gpt-6.3-astra) | 1,050,000 | 16–128,000 | [Responses](https://developers.openai.com/api/reference/resources/responses/methods/create/) 使用 max_output_tokens，输入另限 922,000 |
| [GPT-5.5](https://developers.openai.com/api/docs/models/gpt-5.5) | 1,050,000 | 1–128,000 | Chat Completions 使用 max_completion_tokens |
| [GPT-5.4 mini](https://developers.openai.com/api/docs/models/gpt-5.4-mini)、[GPT-5 mini](https://developers.openai.com/api/docs/models/gpt-5-mini) | 400,000 | 1–128,000 | 同上 |
| [Gemini 4 Neon](https://ai.google.dev/gemini-api/docs/models/gemini-4-neon)、[Hydrogen](https://ai.google.dev/gemini-api/docs/models/gemini-4-hydrogen) | 1,048,576 | 1–65,536 | 使用同步兼容接口 |
| [Gemini 4 Carbon](https://ai.google.dev/gemini-api/docs/models/gemini-4-carbon)、[3.8 Flash](https://ai.google.dev/gemini-api/docs/models/gemini-3.8-flash) | 1,048,576 | 1–65,536 | 同步兼容接口 |
| [Claude 5.5 系列、Fable 5.2、Opus 4.6](https://platform.claude.com/docs/en/models/overview) | 1,000,000 | 1–128,000 | Sonnet 4.6 的上限预设为 64,000 |
| [Kimi K3.1 Pro、K3](https://platform.kimi.com/docs/api/models-overview) | 1,000,000 | 最低 1，独立输出上限未知 | 仍需小于窗口，32,768 仅为推荐值 |
| [GLM-5.4](https://docs.bigmodel.cn/cn/guide/models/glm-5.4)、[5.3](https://docs.bigmodel.cn/cn/guide/models/text/glm-5.3)、[5.3 Flash/FlashX](https://docs.bigmodel.cn/cn/guide/models/vlm/glm-5.3-flash) | 1,000,000 | 1–128,000 | [4.7](https://docs.bigmodel.cn/cn/guide/models/text/glm-4.7) 推荐窗口为 200,000 |

仅标注 1M、128K 等简写的 Claude 和 GLM 规格在表中按十进制保守设置。手动输入框则沿用 1K = 1,024 的规则，直接输入十进制整数可使用表中对应的值。

未识别的型号沿用 32,768 窗口和 4,096 输出作为保守建议，自定义端点优先沿用配置的值。数值过大可能超出远端实际能力。压缩按本地估算触发，传入工具结果后会再做检查，输入削减不会增加单次输出上限。截断后只记录已拿到的用量，不把残缺内容当作成功响应。未返回的用量显示未知。历史快照始终显示提交时的参数。

## 自备兼容服务

工作台默认不注册本机模型。`python -m researchpilot.api` 与兼容入口 `python examples/local_demo.py` 均只启动工作台。已有模型服务时，在启动前分别指定该协议的地址和模型 ID。以下示例假定服务位于本机，模型名请换成实际 ID。

```powershell
$env:RP_OPENAI_URL = 'http://127.0.0.1:18086'
$env:RP_OPENAI_MODEL = 'your-model-id'
.\.venv\Scripts\python.exe -m researchpilot.api
```

需要鉴权时使用 `RP_OPENAI_KEY`。Messages 协议使用 `RP_ANTHROPIC_URL`、`RP_ANTHROPIC_MODEL`、`RP_ANTHROPIC_KEY`。同一服务、同一模型同时支持这两种协议时才设置共享的 `RP_LOCAL_URL` 和 `RP_LOCAL_MODEL`。各协议单独设置的值优先。没有完整地址和型号的协议不显示。

可选的双协议探针只连接 `127.0.0.1:18086`，不读取环境配置或密钥，不启动推理服务。仅适用于你已经运行的、允许无密钥探测的本机测试服务。请勿对外开放该服务。

```powershell
.\.venv\Scripts\python.exe examples/local_models.py --model your-model-id --probe tools
.\.venv\Scripts\python.exe -m pytest -q tests/test_schema_provider.py
```
