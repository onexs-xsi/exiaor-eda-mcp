# 参与开发

请基于当前版本建立独立分支，提交一组目的明确的改动，说明适用版本、复现方法、验证结果和兼容性影响。提交者应确认有权按本项目的 AGPL-3.0-only 条款提供相应代码。引入依赖时同步更新清单、锁文件及[第三方材料](THIRD_PARTY.md)。

## 从干净检出运行测试

使用 [README](README.md#从源码运行) 中的命令同步依赖、检查类型并验证官方 CLI 适配器。自动化测试无需打开工作台或真实工程。在项目根目录用独立 PowerShell 终端执行以下命令，关闭此终端即可结束测试环境设置。

```powershell
$env:EXIAOR_EDA_MCP_DATA_DIR = Join-Path $env:TEMP ([guid]::NewGuid().ToString())
$env:EXIAOR_UPDATE_CHECK = '0'
$env:EXIAOR_TELEMETRY = '0'
$env:QT_QPA_PLATFORM = 'offscreen'

uv run --frozen python scripts/prepare_python_runtime.py
if ($LASTEXITCODE) { throw '独立 Python 运行时准备失败' }
uv run --frozen python -m pytest -q
if ($LASTEXITCODE) { throw 'Python 测试失败' }

node extension/run-tests.mjs
if ($LASTEXITCODE) { throw 'CLI 适配器测试失败' }
```

首次准备独立解释器会下载并校验官方归档，已有归档时可在准备命令中加 `--archive <归档路径>`。这一步应在 Python 测试前完成。运行时、测试配置和缓存不进仓库。

### 可选的 PCB 网格搜索加速

Windows x64 环境中，两个原生加速测试需要 C++ 动态库。要覆盖这两项，请先安装支持 C++17 的 64 位 MinGW-w64 g++，在项目根目录运行以下命令，再执行上面的 Python 测试。

```powershell
New-Item -ItemType Directory -Force lab_runtime/benchmarks/cpu | Out-Null
g++ -std=c++17 -O3 -shared -static -s '-Wl,--no-insert-timestamp' src/exiaor_eda_mcp/data/pcb_grid_search.cpp -o lab_runtime/benchmarks/cpu/pcb-grid-search.dll
```

源码模式从上述固定路径加载 DLL。此项不依赖 CUDA。另见[绘板实验自部署](experiments/board_lab/README.md)。

## 变更验收与发布

- 使用合成工程和虚构数据。影响写入的变更需覆盖失败、取消、结果不确定以及原生回读。安全问题按 [SECURITY.md](SECURITY.md) 处理。
- 授权测试应验证首次默认勾选但尚未上报、明确确认后才启用、拒绝和关闭均退出、撤回后停止服务。用模拟接收端验证同机多实例、升级、重复投递和离线行为。禁止自动替用户授权。
- Windows 发布前在干净环境中运行 `uv run --frozen python scripts/release.py build` 和 `uv run --frozen python scripts/verify_windows_bundle.py`。构建脚本会安装锁定的 TypeScript 依赖、检查类型、测试直连入口，并将校验过的适配器打包进桌面端。不要覆盖正在使用或已经发布的版本。
- 核对版本、清单、文件摘要及对应源码。签名私钥保存在仓库外。发布包须附对应源码，变更网络服务时应保留用户获取相应源代码的途径。

## 问题报告回归

新增报告字段必须同步更新预览、客户端及服务端校验、授权说明和测试。仅在隔离数据目录使用合成标识和模拟接收端。验证授权默认关闭、发送前撤回、重复投递、断网、过期、字段篡改以及上报失败不影响主操作。新增允许上报的产品模块时，先同步服务器模块白名单。

开发调试时可运行 `uv run --frozen exiaor-eda-mcp doctor --no-start --editor` 核对适配器和实际后台构建。修改正在使用的 TypeScript 后需要重新启动对应后台。先检查任务、租约和待核对写入，避免中断现场操作。
