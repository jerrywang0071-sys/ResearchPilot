# 09 安装复现与持续检查

## 固定依赖

[`requirements.lock`](../../requirements.lock) 从已验证的虚拟环境读取发行包元数据，按标准化包名排序，保留运行、开发和演示依赖共 47 个精确版本。排除了 pip 与本地可编辑安装的 researchpilot。用 `-c` 添加强制约束，由 [pyproject.toml](../../pyproject.toml) 的选项决定安装哪些包。普通开发验证使用 `[dev]`，演示录制可另选 `[dev,demo]`。默认环境无需安装浏览器。

约束文件不包含包文件哈希，也未固定 Python 解释器、pip 或隔离构建时的 setuptools。它能复现已知的 Python 依赖版本，不保证二进制文件逐字节一致。修改项目依赖后，应在干净环境复验并同步刷新约束。前端按 [package-lock.json](../../web/package-lock.json) 安装，首次准备依赖需可达 Python 包源和前端锁文件指定的 npm 镜像，或提前准备相应缓存。

## 在 E 盘安装与验证

在 E 盘项目根目录的 PowerShell 中使用既有 Python 3.13。每次创建新目录，不会覆盖开发环境。下列方法构建 wheel、安装其中的 SDK 和后端，随后从项目外运行离线示例。Web 静态资源单独构建。

~~~powershell
$repo = (Get-Location).Path
$work = Join-Path $repo ('.local\install-' + [guid]::NewGuid().ToString('N'))
$env:TEMP = (New-Item -ItemType Directory -Path "$work\tmp" -Force).FullName
$env:TMP = $env:TEMP
$env:PIP_CACHE_DIR = Join-Path $repo '.local\pip-cache'
$env:npm_config_cache = Join-Path $repo '.local\npm'
python -m venv "$work\venv"
$py = Join-Path $work 'venv\Scripts\python.exe'
& $py -m pip wheel --no-deps --wheel-dir "$work\wheel" .
$wheel = Get-Item "$work\wheel\researchpilot-*.whl"
& $py -m pip install -c requirements.lock "$($wheel.FullName)[dev]"
& $py -m pip check
Push-Location (Split-Path $repo -Parent)
try {
    & $py -I -B "$repo\examples\minimal_agent.py"
} finally {
    Pop-Location
}
& $py -m pytest -q
~~~

在尚未生成 `web/node_modules` 的新检出目录运行前端命令。`npm ci` 会重建已有依赖目录。构建通过后，项目根目录下的后端进程会读取 `web/dist`，默认监听 127.0.0.1 的 8765 端口。若单独部署 wheel，请将 `RP_WEB_DIST` 设置为已构建资源的路径。

~~~powershell
npm --prefix web ci --ignore-scripts --no-audit --no-fund
npm --prefix web test
npm --prefix web run build
$env:RP_HOME = Join-Path $work 'app-data'
& $py -m researchpilot.api
~~~

## CI 边界

[检查工作流](../../.github/workflows/check.yml) 在推送、拉取请求或手工触发时并行运行两个 Windows 作业。Python 作业安装项目及 dev 依赖，检查依赖、在检出目录外引导 SDK 和 API，并运行默认 pytest。前端作业运行 npm ci、测试、生产构建。默认测试可使用本机回环服务，不需要外部模型密钥、外网测试站点或 Docker。
