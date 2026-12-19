# 绘板实验环境

实验入口默认关闭。使用完整源码，在项目根目录用 PowerShell 执行以下命令。自检使用合成数据，不会打开或修改工程。实验模型的结果需要结合设计人工复核。

## 使用 CPU

准备 uv 和 Python 3.13，先同步主项目依赖，再自检并启用实验入口。

```powershell
uv sync --frozen --all-groups
uv run --frozen python experiments/board_lab/deploy.py check
uv run --frozen python experiments/board_lab/deploy.py enable
```

`check` 只验证 CPU 计算。`enable` 会再次自检并保存开关，输出中应能看到 `"board_lab": true`。重新打开工作台并按[首次启动说明](../../README.md#安装与连接)确认授权。可选的 [PCB 网格搜索 DLL](../../CONTRIBUTING.md#可选的-pcb-网格搜索加速) 需要单独编译。

## 可选 CUDA 自部署

使用 Windows x64、CPython 3.13 和支持 CUDA 12 的 NVIDIA 驱动。驱动和 GPU 由本机提供。首次安装通常需要联网。

```powershell
uv run --frozen python experiments/board_lab/deploy.py install-cuda
uv run --frozen python experiments/board_lab/deploy.py check-cuda
```

安装脚本使用本目录的独立锁文件和计算程序，按摘要建立环境。仅在间距、热和压降自检通过后切换 `current.json`。安装不会自动启用实验功能。失败时可保留原环境并用 `check` 验证 CPU。已备齐 uv 缓存时，可在 `install-cuda` 后追加 `--offline` 代替在线安装。

## 运行目录与停用

源码使用项目根目录下的 `lab_runtime/`。独立解压的工作台默认在程序目录下查找 `lab_runtime/`。如需共用同一环境，请在部署前设置 `EXIAOR_EDA_MCP_LAB_RUNTIME_DIR` 为可写目录的绝对路径，并让工作台继承相同设置。`EXIAOR_EDA_MCP_DATA_DIR` 控制配置目录，启用、停用与工作台须指向同一配置。源码发布不包含已安装的环境、缓存和依赖二进制文件。

关闭实验入口后重新打开工作台。该操作保留本地环境，方便以后重新启用。

```powershell
uv run --frozen python experiments/board_lab/deploy.py disable
```
