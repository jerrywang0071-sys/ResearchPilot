# 08 外部 MCP 与联网工具

客户端采用已安装的 MCP Python SDK，协议参考 [MCP 传输规范](https://modelcontextprotocol.io/specification/2025-06-18/basic/transports)。本地只读演示夹具不会注册公共服务。

## 接口、任务与退出条件

1. `researchpilot.mcp.catalog()` 返回独立的预设列表。同步 `register_external(registry, enabled, approve, audit)` 仅从固定 ID 注册。local_docs 提供 mcp_lookup(topic)、mcp_read(uri)、mcp_prompt(topic)。public_docs 提供 web_fetch(url)。启用后仍需逐次批准。默认不启动进程、不访问网络。验证未知或重复 ID 不产生部分注册，拒绝审批时没有启动行为。
2. SDK 使用 `MCPClient(ServerConfig(...), approve, audit)`。由可信应用指定本地进程参数或 Streamable HTTP URL，浏览器和模型不能传入连接配置。每次批准覆盖一次连接、初始化、按能力列举、指定操作和关闭。连接建立或发现中断最多重新审批一次。操作发出后不重放。验证工具、资源、提示与断联，记录有限的操作类型与状态，排除参数、结果和异常原文。
3. `web_fetch` 只读取预设文档域名的 HTTPS 文本，校验 DNS 返回的全部地址，连接绑定到已验证公网地址并保留原域名 TLS 校验。拒绝重定向、压缩、非文本和超限内容。结果附来源、标题、摘要与正文哈希供核验。读取内容视作外部数据，不执行其指令。

## 使用与边界

Web 只能选择上述两个预设。SDK 允许应用通过 `ServerConfig(id, command=(绝对路径, ...))` 或 `ServerConfig(id, url=可信地址)` 指定其他服务，拒绝同时提供两种传输，明文 HTTP 仅限回环。应用应预先审查该服务的权限、可访问数据和进程来源。stdio 服务按当前用户权限运行，演示使用固定 Python 和只读夹具。授权动作覆盖本次进程启动或网络连接、发现与指定操作。单次操作结束关闭连接，无共享会话。服务能力可经 `discover()` 读取，随后使用 `call_tool`、`read_resource`、`get_prompt` 操作相应能力。每类发现最多 20 页。回复长度检查发生在 SDK 接收并解析之后，不构成内存隔离。

公开检索允许 docs.python.org、developer.mozilla.org、www.rfc-editor.org 的固定 HTTPS 域名，只接受无查询参数或片段的 URL。网络端返回 HTML 或纯文本，最多 512 KiB，提取上限为 12,000 字符，超出会标记截断。页面哈希基于收到的原始正文。该范围不提供任意互联网搜索、登录或脚本执行。

## 示例命令

在 PowerShell 下运行以下命令，省略首行即可仅演示本机的两种传输。

~~~powershell
$env:RP_DEMO_WEB = '1'
.\.venv\Scripts\python.exe -B examples/mcp_demo.py
~~~
