<h1 align="center">EXIAOR EDA MCP</h1>

<p align="center">
  <strong>打通 AI 与 EDA 的全流程硬件开发平台</strong><br>
  by <a href="https://github.com/onexs-xsi">onexs</a>
</p>

<p align="center">
  <a href="https://github.com/onexs-xsi/exiaor-eda-mcp/releases/latest"><img alt="最新正式版" src="https://img.shields.io/github/v/release/onexs-xsi/exiaor-eda-mcp?label=Release&amp;color=087f73"></a>
  <a href="#系统架构"><img alt="MCP · stdio" src="https://img.shields.io/badge/MCP-stdio-3579b9"></a>
  <a href="LICENSE"><img alt="AGPL-3.0-only" src="https://img.shields.io/badge/License-AGPL--3.0--only-596579"></a>
</p>

<p align="center">
  <a href="#让-ai-安装"><strong>让 AI 安装</strong></a> ·
  <a href="https://github.com/onexs-xsi/exiaor-eda-mcp/releases/latest">下载最新版</a> ·
  <a href="https://exiaor.onexs.xyz/">产品主页</a> ·
  <a href="https://exiaor.onexs.xyz/#start">图文安装</a> ·
  <a href="https://exiaor.onexs.xyz/wiki/">使用 Wiki</a>
</p>

**EXIAOR EDA MCP** 是一个开源的 AI 辅助硬件开发平台。通过模型上下文协议（MCP），AI 助手可以读取本机 EDA 工程，协助你筛选器件、检查原理图、规划 PCB 布局和核对交付文件。

工作台显示当前图纸、任务进度和操作结果。替换器件时，工具会从编辑器读回实际连接，逐项比对替换计划。

若旧版在换料时提示 `Replacement source differs from the backed-up page`，先核对原任务的每项回执、当前器件和图页。旧版读取大图页时可能把中文字符读成多个替换字符，修正传输后同一页的快照指纹可能变化。确认图纸无误后，用新版重新获取 `schematic_snapshot(include_semantics=False)` 并调用 `schematic_component_replace_plan`。保留旧回执，不要重放原任务。

> 本文说明当前源码的使用方法。使用已发布的安装包时，请查阅对应版本标签下的说明。

## 让 AI 安装

1. 点击下方代码块右上角的复制按钮。默认接入 **ChatGPT / Codex**，安装到当前用户的下载文件夹并创建桌面快捷方式。可在[官网更改平台和安装选项](https://exiaor.onexs.xyz/#ai-install)。
2. 在可信的 AI 助手中开启**电脑操控**，确认它能操作安装 EDA 的这台电脑。
3. 粘贴指令并发送，按提示完成登录和授权。若助手无法操控本机，请按[图文教程](https://exiaor.onexs.xyz/#start)手动安装。

```text
请使用电脑操控，在这台电脑上安装 EXIAOR EDA MCP，接入 ChatGPT / Codex，并验证与嘉立创 EDA 的连接。

1. 检查环境
确认能操作本机桌面，系统为 Windows x64，已安装嘉立创 EDA 专业版，目标客户端支持本机 stdio MCP。缺少条件时暂停，告诉我如何处理。检查现有安装，跳过已完成的步骤。

2. 下载安装包
首次安装请直接使用当前用户的下载文件夹（%USERPROFILE%\Downloads，通常为 C:\Users\{用户名}\Downloads），无需询问位置。
打开 https://github.com/onexs-xsi/exiaor-eda-mcp/releases/latest
在 Assets 下载以 windows-x64.zip 结尾的文件和 exiaor-release.json。在选定目录下新建 EXIAOR EDA MCP 子文件夹，按发布版本号分目录保存。按清单核对 SHA-256，校验通过后完整解压，保留整个 exiaor-eda-mcp 文件夹和同级的 exiaor-release.json，不覆盖已有安装。

3. 启动工作台
请在当前用户的桌面创建「EXIAOR EDA 工作台」快捷方式，指向实际安装的 exiaor-eda-mcp\exiaor-eda-mcp.exe，起始位置为所在文件夹。已有相同快捷方式就复用，不要重复创建或覆盖无关文件。随后直接启动工作台。首次启动时由我阅读并决定是否授权。确认「本机服务已连接」后继续。

4. 检测编辑器
请使用支持官方 CLI 的嘉立创 EDA 专业版，在工作台「连接设置」点击「重新检测窗口」。核对客户端版本和目标图页。有多个候选时请我选择，保持工程和标签页不变。

5. 配置 MCP
在工作台「MCP 配置」中选择「ChatGPT / Codex (TOML)」，核对当前用户的 Codex 配置位置。
点击「复制当前片段」获取本机实际参数。先备份原配置，只添加或更新 exiaor-eda-mcp，保留其他设置。如有冲突先问我。

6. 验证连接
重载 MCP，先只读调用 jlceda_cli_sessions。检查实际可用的会话和目标窗口，目标明确后用 jlceda_cli_inspect 核对活动页。再只读调用 eda_sessions，确认 editor.transport 为 official-cli，使用 eda_documents 核对目标窗口。报告安装位置、配置位置和验证结果。如需重启或手动操作，说明停在哪一步，未经验证不要声称成功。

登录和授权由我完成。不要修改、保存或关闭工程，不要在对话中发送密码或密钥。
```

[手动安装](#安装与连接) · [图文教程](https://exiaor.onexs.xyz/#start)

[![工作台概览，展示示例工程的原理图、PCB、当前图页和协作任务](assets/readme/overview.png)](https://exiaor.onexs.xyz/#demo)

## 核心功能

| 设计环节 | 可以完成的任务 |
| --- | --- |
| 工程管理 | 识别多个编辑器实例，按工程、板和原理图查看图页，区分同名图纸。 |
| 器件选型 | 搜索候选器件，对比参数、封装和数据手册中的规格。 |
| 原理图 | 核对引脚与网络，按设计约束定位问题，制定器件替换计划并读回连接。 |
| PCB | 读取焊盘与网络，规划器件布局、指定网络走线和铺铜，调用原生设计规则检查。 |
| 物料与交付 | 核对 BOM 中的料号、数量及型号冲突，检查已保存的工程并导出 HTML 和 JSON 报告。 |

**🧪 绘板实验**　基于 PCB 快照比较布局和布线方案，结果需人工复核。实验入口默认关闭，详见[自部署说明](experiments/board_lab/README.md)。

若原生画面仍显示旧布局，可用 `pcb_view_image(capture_mode="geometry")` 按当前板的器件包围盒和焊盘中心生成独立预览。它不缩放、不切页，不显示走线或丝印。对已完成的分步布局仅保存任务，原调用方也可通过 `engineering_job_submit` 提交 `pcb.visual_review`，传入 `mode=saved_layout`、原目标三项、`kind=pcb`、`save_job_id` 和可选的 `image_artifact_ids`。结果将工程导出核验与原生图像判读分开。可疑旧画面仅作提醒，不应据此重放编辑或保存。

已有单个矩形板框的未布线 PCB 可以先用 `pcb_snapshot(include_pads=true)` 读板，再通过 `engineering_job_submit` 提交 `pcb.placement_optimize`。选择 `mode=preserve_fixed`，提供 `session`、`project_id`、`document_id`、`snapshot_id`、原板框 `outline_id`、以毫米为单位的 `board`（左下角 `x_mm,y_mm` 和 `width_mm,height_mm`）、`fixed_refs` 与其余器件的 `placements`（每项为 `ref,x_mm,y_mm`）。板内件默认固定。可用 `edge_refs` 指定已从左侧伸出的固定件，仅支持可核对的椭圆焊盘与圆孔。

**先摆件再缩框**可使用独立的 `mode=compact_board`。适用于唯一矩形、未布线、已有左侧外伸件的板，保持上边不动，左右和底边向内收，宽高比为 1+√2。每一步均提供原会话、工程、PCB 文档和模式。写入须持有文档租约并确认 `exclusive_editor_control=true`。每份计划只执行一次，中断后保留备份和回执并只读复核。

1. 向 `pcb.placement_optimize` 提交含焊盘快照、原轮廓 ID、目标 `board`、`fixed_refs`、`placements` 和全部移动位号 `on_board_refs`。用 `edge_refs` 列出左侧外伸件，`left_edge_refs` 列出外伸件和距左边不超过 0.30 mm 的器件，保持各自相对左边缘的距离。保留与保护填充重叠的原件。无孔贴片件需转 180° 时，在目标中填写绝对角度 `rotation` 并列入 `half_turn_refs`。显式传入 `allow_staging=true` 可将相互占位的器件临时移到旧板下方。检查返回的 `temporary_steps`、`step_refs`、`targets`（mil）和间距问题。
2. 仅对 `ready` 计划使用 `pcb.placement_apply`，传 `stage=placement` 和对应 `plan_id`，重复确认移动清单、旋转清单、中转许可。此阶段不允许保存。核对 `verified`、`outline_unchanged`、`pad_nets_preserved` 以及每步的 `changed_ids`，中转件会出现两次。
3. 向 `pcb.placement_optimize` 传入上一步回执中的 `snapshot_id` 和原摆放计划号 `placement_plan_id`，不再传摆放目标。仅在 `stage=shrink`、`state=ready`、`resize_allowed=true`、`changes=1` 时复核 `after` 的矩形路径。用 `pcb.placement_apply` 提交新计划号、原 `placement_plan_id`、`stage=shrink`、与 `after` 完全相同的 `confirm_outline`。经授权可显式传 `save=true`。核对 `outline_verified`、原生尺寸和回读快照。此流程不布线、不单独调整丝印，不替代 DRC 和装配检查。

若要保持板框完全不变，可在上述参数中加 `keep_outline=true`，按当前快照填写原板框尺寸、全部固定位号和待移动位号，不传旧任务号。此选项仅支持唯一的矩形板框，要求原生轮廓、边界和 PCB 信息报告中的板子尺寸相符，可核对第 11 层的 `NORMAL` 或 `BOARD_OUTLINE`。只接受 `state=ready`、`stage=placement`、`outline_proof.state=verified`、`outline_proof.resize_allowed=false` 的计划。核对 `targets` 中的目标坐标（mil）和 `fixed_refs`。圆形或方形通孔焊盘须通过金属化圆孔与原生边界核验。执行后检查 `outline_unchanged=true`。不另行调整丝印，附属位号可随器件一起平移。

要平移已在板内的器件，规划和执行时都要传入 `keep_outline=true` 和相同的 `on_board_refs` 位号列表，例如 `["J1","J2"]`。此列表须与 `placements` 中当前锚点在板内的器件完全一致。禁止锁定件、分组件、旋转、原地不动或更改板框。目标位置被另一待移动件占用时，先移开占用者。若互相占位而无法依次平移，规划会返回 `occupied_translation_cycle`，不会自行选择临时位置。

该模式只检查给定位置，按 0.25 mm 检查包围盒间距和边距。需要向下扩板时先返回 `outline` 阶段，改框后重新取快照和规划，通过后才有 `placement` 阶段。每次写入需独占编辑、持有当前页租约，使用 `pcb.placement_apply` 明确传入目标三项、`plan_id`、`stage` 和 `exclusive_editor_control=true`。仅第二阶段可显式请求 `save=true`。出现异常先读回核对，禁止重放。此模式不执行布线、独立丝印调整或机械审查。

如果原生改框后把 `BOARD_OUTLINE` 写成 `NORMAL`，原调用方可以在上述只读规划中传入 `outline_job_id`，沿用原计划的板框和器件目标。仍须提供原会话、工程、文档和新的含焊盘快照。工具核对回执、备份、唯一板框层轮廓、原生 PCB 信息报告中的板子尺寸及全部器件。只有 `outline_proof.state=verified` 且新计划返回 `stage=placement` 和 `state=ready` 才能继续。当前识别中文毫米制报告。该证据不代表已验证制板文件。

若上述两阶段布局已完成所有平移，原任务请求保存但在焊盘坐标核验时停止，且没有尝试保存，原调用方可在 `pcb.placement_optimize` 的 `preserve_fixed` 模式传入 `placement_job_id` 和新含焊盘快照进行只读补验。无需重复传入坐标或板框任务。工具用单个焊盘的原生包围盒核对移动前后的 0.1 mil 读数。只有 `placement_proof.state=verified`、`stage=save_only` 且 `changes=0` 时，才可在获授权并取得原文档租约后向 `pcb.placement_apply` 传入新计划、原目标、`stage=save_only`、`save=true` 和 `exclusive_editor_control=true`。每份布局回执只允许一次保存请求。未收到应答时先核查现场，禁止重放。

通过 `eda_api_call` 读取 `pcb_Net.getNetlist` 时，可用空参数列表和当前 PCB 的文档 ID。工具逐个核对无编号、无网络的非金属化圆孔和对应的 `PAD_NET`，保留原生网表中该器件的空编号占位项。统计电气引脚时请排除该占位项。多份候选必须有且仅有一份与工程、器件身份及引脚网络匹配。

### 按实际板框规划走线

`pcb_routing_plan` 读取 `pcb_snapshot(include_pads=true)` 快照。支持四条直线组成的矩形，或第 11 层唯一的闭合 `POLY`（含直线和圆弧）。`board` 只填外接框的 `width_mm,height_mm` 和可选的左下角 `x_mm,y_mm`。规划按实际轮廓避让凹边，要求铜到板边至少 0.25 mm。开口、自交、重复轮廓和未建模的内孔会阻止规划。

把 `clearance_mm` 与 `board`、`nets` 放在同一层。默认 0.1524 mm，可设 0.1 至 1 mm。已运行的旧 MCP 客户端可以用 `engineering_job_submit`，指定 `operation="pcb.routing_plan"` 并将相同参数放入 `parameters`。核对任务结果中的 `outline_proof`、`clearance_mm`、`warnings` 和 `failures`。规划不自动提取工程规则，也不写板。执行工具 `pcb_routing_apply` 会写入并尝试保存，须另行审阅和授权。

请用新版 `pcb_snapshot(include_pads=true)` 重新采集。工具会独立测量通孔、椭圆及长圆焊盘的边界，并将非金属化安装孔作为全层障碍。旧快照只有在尺寸和钻孔数据支持唯一解释时才可推算圆形焊盘，并会返回警告。缺少长槽独立边界时，工具会预留整个封装。如果待布网络包含该焊盘，须重新采集。

规划完成后，核对 `copper_proof.state=verified`、`drilled_pads`、`npth`、警告和未完成网络。执行前会重新测量并复核按宿主精度取整后的实际间距。0.3.68 及更早的方案缺少该证据，请废弃并重新规划。几何复核仍需结合工程规则及原生 DRC。

Board Lab 的已有镜像保留原始结果。要按封装内置过孔和相对槽孔角度重新检查，请采集新镜像。无法确认的子图元仍保留保护区。

通过 `eda_api_call` 修改或删除过孔时，每个目标都必须在当前 PCB 源码中有独立的 `VIA` 记录。封装子过孔的 `PAD_NET` 只记录网络映射。直接改动这类过孔可能只影响画布，即使读回新值并收到保存应答，封装仍可能沿用原几何。工具在调用宿主写入前拒绝此类目标，混合删除会整批拒绝。已有疑似不一致时，先核对封装源和工程导出，避免重复写入。

<a id="安装与连接"></a>

## 手动安装

当前发布包适用于 **Windows x64**。连接编辑器需要嘉立创 EDA 专业版桌面客户端，接入 AI 需要支持本机 stdio MCP 的客户端。

**从 0.3.21 及以前的 Windows 包升级**　旧版更新器按原文件名检查压缩包。请将新版完整解压到独立目录。等任务结束，退出旧工作台并用旧版 CLI 的 `stop` 命令停止空闲后台。

启动新版工作台时，如提示检测到旧版数据，请核对原目录和新目录，选择「备份并迁移」。程序会备份数据、校验数据库，保留原目录、连接凭据和授权选择，然后继续启动。选择「取消并退出」不会迁移数据。也可在新版目录先执行 `.\exiaor-eda-mcp-cli.exe migrate-profile`。目标目录 `%USERPROFILE%\.exiaor-eda-mcp\jlceda` 已存在时不会覆盖或合并，请保留两个目录并核对数据。使用自定义数据目录的用户可直接用 `EXIAOR_EDA_MCP_DATA_DIR` 指向原目录。

MCP 服务名统一为 `exiaor-eda-mcp`。升级时备份配置，将同一程序的旧条目替换为工作台生成的新片段，保留其他服务和自定义策略。端口变量为 `EXIAOR_EDA_MCP_PORT`。Codex 用户可先运行 `.\exiaor-eda-mcp-cli.exe configure-mcp` 预览差异，确认后加 `--apply`。保存后重载 MCP。自编脚本请同步使用 `exiaor_eda_mcp_guidance`、`exiaor_eda_mcp_tool_catalog` 和内置 Python 的 `exiaor_eda_mcp.call(...)`。

完成工作台授权后可直接检查已保存的目录工程。原生复核、导出和现场编辑需要支持官方 CLI 的专业版。仅使用磁盘检查时可跳过第 3 步。

1. **启动工作台**　在[最新正式版](https://github.com/onexs-xsi/exiaor-eda-mcp/releases/latest)下载以 `windows-x64.zip` 结尾的压缩包，完整解压后运行 `exiaor-eda-mcp/exiaor-eda-mcp.exe`。
2. **确认授权**　首次启动请阅读[设备识别与使用统计](#统计范围与限制)。确认授权后才会启动服务，拒绝或关闭授权窗口将退出程序。
3. **检测编辑器**　打开目标工程和图纸。在「连接设置」点击「重新检测窗口」，检查官方 CLI 版本与可见窗口，随后到「工程与图纸」核对目标。
4. **接入 AI**　在「MCP 配置」选择客户端，点击「复制给 AI」，核对本机路径和端口后，发给已开启电脑操控的可信 AI 助手。也可用「复制当前片段」手动合并配置。保存后重载 MCP。

<details>
<summary>查看「复制给 AI」的位置和手动配置示例</summary>

![MCP 配置页，右侧显示配置预览和「复制给 AI」按钮，图中为示例路径](assets/readme/guide-mcp.png)

工作台只复制文本。请备份原配置，保留其他服务，使用本机生成的实际路径。以下是 TOML 配置示例。

```toml
[mcp_servers.exiaor-eda-mcp]
command = 'C:\path\to\exiaor-eda-mcp\exiaor-eda-mcp-cli.exe'
args = ["serve"]
```

</details>

<a id="live-check"></a>

### 在线窗口与本地工程

`jlceda_cli_inspect` 和 `jlc-inspect` 每次请求独立核验客户端签名、发布者和产品名。读取期间只复用本次核验过的程序，读图前后分别查询桥接状态与可见窗口。安装位置或程序身份发生变化时，本次读取会停止，请重新查询窗口。

当官方窗口能响应、通用当前文档接口却超时时，0.3.35 会使用原理图专用的原生焦点接口。当前图页、原理图、板卡与工程必须一致，并且须从分屏树和对应分屏分别查到同一个唯一标签。工具重复核对就绪状态、源码头、当前图页和分屏。只有上述条件同时成立，才按已确认焦点处理，后续仍需逐项通过目标、租约和写入检查。每次重新读取，不沿用上次的文档身份。遇到证据冲突或迟到的相反结果时停止操作。缺少板卡或分屏证明时只允许复核。此流程不会切换标签或打开工程。

若当前工程、图页或分屏树接口也超时，工作台会通过当前原理图、源码头、工程属性、对应分屏的标签和就绪状态交叉核对当前页。核对成功时显示「已连接 · 只读」。此时 `eda_documents` 仅列出当前页，返回 `inventory_scope=active_page` 和 `documents_complete=false`，不能据此判断其他图页是否打开。证据冲突时显示「图页待确认」，后台自动复查，不切换图页或执行编辑。

`eda_sessions` 的 `editor.visible_windows` 是发现的窗口总数，`verified_schematic_windows` 是通过交叉核对的窗口数，`read_only_windows` 是暂时只读的窗口数，`active_page_only_windows` 是只能读取当前页的窗口数，`unconfirmed_windows` 是无法确认当前文档的窗口数。旧清单请求仍在等待时，仅在请求编号、操作、会话和窗口实例与本地只读记录吻合后，允许独立读取文档清单和当前页。未知操作及未确认的写入保持阻断。

默认优先在用户已打开的可见窗口内工作。MCP 不列出已关闭窗口、隐藏窗口、CLI 创建的窗口或账户下的其他工程。指定工程 ID 不会自动打开工程。找不到目标时先请用户指定。工具不会主动切换 EDA 运行模式。

**打开本地工程可能使所有在线窗口变成半离线。** 隐藏副本也共享客户端的运行模式。原生复核、编辑（含清单与预览）、新建、网表比较和整包交付都会打开本地副本。只需读取现有工程时，优先用在线工具或读取用户指定的磁盘文件。

- 用户明确要求打开指定工程时，先告知影响，无需重复询问。该次 MCP 调用设置 `local_open="user_requested"`。
- 其他情况先说明具体工程和影响，征得同意后使用 `local_open="user_confirmed"`。缺少决定时支持表单的客户端会询问，否则停止并返回提示。拒绝或取消后不要自动重试。仅提供路径用于分析不等于要求打开。
- 只读磁盘的 `eprj3_check`、`eprj3_verify`、`eprj3_audit` 要求用户指定或确认全部输入路径，分别使用 `local_files="user_selected"` 或 `"user_confirmed"`。它们不会打开原生工程。
- 命令行默认提示并询问，非交互调用缺少授权时停止。下面带 `--open-local` 的示例仅适用于已明确要求或同意的那次打开。工作台默认只查文件，主动勾选“打开本地副本复核”才会打开。


**第一次读图**　按目标选择下列提示。开发分支可通过 `exiaor_eda_mcp_guidance(topic="cli")` 查询通道选择说明。使用已发布版本时，以该客户端实际列出的工具和参数为准。

> 请用 `jlceda_cli_sessions` 查询可用窗口。确认目标会话后，用 `jlceda_cli_inspect` 列出原理图和活动页。有多个候选时先让我选定，不要切换、修改或保存图纸。

> 请用 `eprj3_check` 检查我指定的本地 .eprj3，列出已保存的位号和网络标签。需要在官方编辑器中复核副本时使用 `eprj3_review`。

读取未保存的修改时，请指定编辑器中的活动页。执行选择集或编辑操作前，用 `eda_sessions` 和 `eda_documents` 明确窗口、工程和图纸。如果后台提示当前构建不支持直连，在「连接设置」切换后台后重载 MCP。

**验证本地文件夹工程是否保存**　请让目标原理图保持活动。默认只允许窗口中有一张可编辑图页。可先用 `schematic_save_scope` 只读查看原生保存会涉及的图页与冲突，它不会切换标签。

1. 用 `eda_document_claim` 取得目标页租约，编辑前备份。核对编辑结果后，用 `schematic_snapshot(include_semantics=False)` 取得编辑后的 `fingerprint`。
2. 确认任务结束前无人手动编辑，向 `schematic_save_reopen_verify` 传入同一 `session`、`project_id`、`document_id`、编辑后的 `expected_fingerprint` 和 `exclusive_editor_control=True`。工具会备份当前内容、保存、等待落盘、确认标签消失，再重开同一页。
3. 用返回的 `job_id` 查询 `engineering_job_status`，保持租约有效。确认 `acceptance=verified_persistence` 和 `result.persistence_verified=True`，表示宿主已确认落盘，且重开后的页面指纹和器件读回通过。结束后用 `eda_document_release` 释放租约。

租约无法锁住人工操作。任务中断时，用原会话和调用方执行 `engineering_resume_plan(session=..., job_id=...)`，查看 `schematic_observation`、原任务进度和备份。它仅检查当前活动页，不会自动重放写入。当前内容匹配也不能证明已完成落盘和重开。该检查覆盖当前窗口内的图页重开，电气检查和图面复核需要单独进行。

**单文件和其他非文件夹工程**　先核对 `schematic_save_scope`。若 `project_storage=non_folder`，可直接使用 `schematic_wire_inventory` 获取当前画布的只读测量。需要编辑时，请先确认有权下载该工程。显式传入 `verification="project_export"` 即允许使用当前工程的官方导出，在内存中解析器件、符号和图页记录。此方式也适用于本地 `.eprj2`。

- 在器件变换、器件移除、导线或图形的计划请求中选择验证方式，应用时继承已审阅的计划。标注使用 `schematic_annotation_apply`。单独验证已有编辑时使用 `schematic_save_reopen_verify`。文字补丁和对应的保存验证要使用同一验证方式。
- 单页保存已有接线时，若编辑器给同一导线的 `NET` 和 `Relevance` 补上层号，工作台会核对线段数、原生几何、网络名、原备份和工程导出。遇到保存已应答但在 `checking_saved_source` 停止的旧任务，用原会话及调用方运行 `engineering_resume_plan`。查看 `schematic_observation.export_review`，其中 `current_export_verified` 只确认当前内容。若 `reopen_verified=false`，该任务尚未证明重开成功。继续编辑前重新读取当前指纹，勿重放原任务。
- `verified_editor_roundtrip` 表示官方保存已应答、目标页已关闭并重开、原生读回通过，且保存后和重开后的工程导出具有相同的目标页记录。检查 `result.project_export` 中的对象数、图页摘要和网络名显示差异。此时 `persistence_verified=False`，无法据此确认磁盘提交或远端同步。文件夹工程仍使用默认的 `folder` 验证。权限不足、导出不全或图页不符时，检查任务和备份，勿重试未知结果的操作。

**核对网络名显示**　上述四种编辑计划都返回 `net_visibility_differences`。若编辑器和已有文件中的显示设置不同，整页写入可能将当前画布的显示状态写入工程。请逐项核对，确认要采用当前状态后再应用计划。隐藏网络名需要实测同名端口或电源标记与导线的接点，已核对的属性 ID 见 `anchored_hidden_net_ids`。

**同一原理图多页保存**　原生保存可能将其他打开页的未保存内容一起写入。预览有冲突时应停止。如果确实需要保存列出的所有页面，逐页取得租约与非语义快照，确认每页内容，再切回目标页。在上面的保存请求中增加 `allow_schematic_save_all=True`、预览返回的 `scope_id` 及 `sibling_fingerprints`。后者以每个非目标图页的 ID 为键，以该页已核对的指纹为值。任务会切换到已打开的标签，逐页备份，保存后只关闭重开目标页。检查 `siblings_verified` 与对应的验证结果，完成后释放全部租约。

同样的三个参数也适用于器件变换、器件移除、导线、图形和标注的 `_apply` 操作。计划中的 `sibling_ids` 应与保存范围一致。任务在首次编辑前备份其他页，在保存前、保存后及重开目标页后复核。只在同一原理图的所有打开页都允许保存时使用。新放置和替换器件的首次保存仍要求仅打开目标编辑页。

**编辑器件标注**　保持唯一可编辑页，取得租约和编辑前的非语义快照。用 `artifact_slice(artifact_id=snapshot_id, path=["attr"])` 查阅已有属性。向 `schematic_annotation_apply` 传入同一会话、工程、图页、编辑前指纹、独占编辑确认以及 `changes`。每项的 `primitive_id` 为属性的 `id`，`parent_id` 和 `key` 分别取自该记录的 `properties.parentId` 和 `properties.key`。

- 普通器件的 `Designator`、`Name` 可修改 `value`、`x`、`y`、`keyVisible`、`valueVisible`。位号需要唯一，不支持共享位号改名，不会自动同步 PCB。
- 导线的 `NET` 只能用 API 坐标 `x`、`y` 移动。部分宿主重开后会重新显示隐藏的导线网名。
- 一次可指定 1 至 32 条属性。任务顺序执行，每次修改后核对整页，全部通过后自动保存和重开。检查 `annotations_verified`、`pins_and_wires_unchanged` 和 `persistence_verified`。中途失败可能已有部分修改，请保留现场并查看 `edit_backup_id`。

**带内嵌器件的文字编辑**　对已保存的本地目录工程，`schematic_text_patch` 会从当前 CLI 窗口定位图页，核对随页保存的器件、符号、子部件和引脚。遇到空库 ID 时，只有工程定义、活动页和原生器件读回能相互印证才允许写入。缺少本地定义、身份冲突或无法确认引脚时会停止。

同一批次的 `updates` 可按文字 ID 修改内容、位置、字号和布尔样式 `bold`、`italic`、`underline`，`delete_ids` 可列出要删除的其他自由文字。两组 ID 合计最多 500 个且不可重复。

确认文字任务的步骤结果为 `patched` 后，获取新的图页指纹。将该任务的 `job_id` 作为 `text_patch_job_id` 一并传给 `schematic_save_reopen_verify`。后者会核对同一调用方的编辑回执，并比较内嵌器件、引脚和导线。验收时同时检查 `edit_receipt_verified` 和 `persistence_verified`。结果中的 `edit_backup_id` 对应编辑前的原始内容，`backup_id` 对应保存前的编辑内容。

**继续未完成的个人库器件计划**　若 `library_apply` 停在 `saving_symbol`，先用原会话和任务号调用 `engineering_resume_plan`。当 `assets.symbol.state` 为 `drawn_export_matches_plan` 时，原符号的绘制记录和新导出均与计划匹配，保存及重开仍待核验。保留已有符号标签，核对允许一并保存的工程及原理图。获准保存后，在同一会话用原 `plan_id`、`resume=true`、`save_project_id` 和 `save_schematic_id` 调用 `library_apply`。它将复核原符号，再处理缺少的封装及器件。已有写入结果不明、图形变化或同名冲突时应先检查回执，勿新建计划重试。

恢复时，`assets.symbol.drawn_geometry.library_source` 记录库内源码与原绘制记录的核对结果。库文件可省略原点为零的默认画布。保存使用本轮通过几何检查的编辑器快照，原绘制回执仍保留。若保存检查报出 `Source evidence`，可用其后的证据编号核查差异。不要在未确认写入结果时重复发起创建或保存。

## 从终端调用工具

在 PowerShell 中使用源码环境的 `.venv\Scripts\exiaor-eda-mcp.exe`。使用同一构建的 Windows 包时，将下例第一行改成 `$eda = '.\exiaor-eda-mcp-cli.exe'`。先在工作台确认授权。工具目录和参数来自当前可见的 MCP 工具，查询这两项无需启动编辑器。

```powershell
$eda = '.\.venv\Scripts\exiaor-eda-mcp.exe'
& $eda doctor --no-start --editor
& $eda tools --domain layout
& $eda schema schematic_component_transform_plan
& $eda sessions
& $eda documents --session $session --current
& $eda selection --session $session --project-id $project --document-id $page --details
& $eda call schematic_save_scope --session $session --project-id $project --document-id $page
& $eda call schematic_snapshot --input .\snapshot.json --output .\result.json
& $eda jobs --all --state running
& $eda job $job --wait 60 --progress
& $eda artifact $artifact
```

把 `$session`、`$project`、`$page`、`$job` 和 `$artifact` 换成实际返回的标识。会话列表中的 `id` 用于编辑工具，`jlc-sessions` 返回的官方窗口编号用于 `jlc-inspect`。工程清单只包含当前工程和本窗口已打开的标签页，省略 `--current` 也不会查询账户工程目录。

- `doctor --no-start --editor` 只诊断，不启动或切换后台。检查 `diagnostics.issues`、后台构建、适配器摘要和在线窗口。版本号相同也可能来自不同构建。核对 `diagnostics.activity.idle` 和 `service_id` 后，可执行 `restart --if-service-id $id` 切换到当前构建。`stop --if-service-id $id` 暂停自动启动，`start` 恢复。服务被替换、存在任务、租约或待核对的写入时，命令会中止。旧后台仅能从工作台摘要核对在途操作和近期任务，停止前仍由后台再次检查。`jlc-sessions --all` 可额外查看隐藏和已关闭窗口。
- 参数可用 `--json`、`--input 文件` 或 `--input -` 传入一个 UTF-8 JSON 对象，最多 8 MiB。例子中的 snapshot.json 可写成 `{"session":"窗口标识","project_id":"工程标识","document_id":"图页标识","include_semantics":false}`。同一标识只传一次。
- 默认按父进程识别调用方。跨进程的脚本应始终使用同一 `--client 名称` 或设置固定的 `EXIAOR_EDA_MCP_CLIENT_ID`。并发工作流使用不同名称。取得租约、预览、写入、取消和释放时保持同一身份。
- `--output` 仅创建新文件。大结果含 `artifact_id` 时，`artifact` 可导出完整 JSON，返回的本地路径、字节数和 SHA-256 可用于核对。文件可能包含工程内容。
- `call` 和 `job` 支持 `--wait 秒数`。`--progress` 将变化写入标准错误流，标准输出保留单个 JSON 结果。超时后用原编号继续观察。用 `job 编号 --steps` 查看步骤，`job 编号 --cancel` 请求在安全边界取消。取消不会回滚已发生的修改。
- 连接能力不匹配时返回 `incompatible_backend`，手动停止后返回 `backend_stopped`。出现 `request_sent=false` 时可确认该请求还未发送。等待原任务期间发生错误时保留任务编号，用原编号核对，避免重放写入。
- 退出码 0 表示调用正常返回，包括仅排队的回执。1 表示执行失败、中断或取消，2 表示参数、授权、连接或工具调用错误，3 表示结果需复核，4 表示等待超时。验收时核对 `execution_state`、`result_state`、`acceptance` 和具体读回证据。

**按业务结果决定是否继续**　`call`、`job`、`pipe` 可加 `--strict`。例如 `& $eda pipe --strict --wait 60 --input .\requests.jsonl`。人工锁拒绝、审批失效或执行失败返回 1，等待批准、未就绪、已暂停或结果待复核返回 3，观察超时返回 4。管道遇到非零退出码立即停止，不自动重试。提交异步任务后仍在排队或运行时，严格模式会停止后续行，可用原任务号继续观察。

在工作台的绘板实验室打开设计，分页期间先预览板框和所选网络，加载完成后可操作。点底栏状态可查看后台、EDA 窗口、原板和提交条件，以及各阶段耗时。仅后台在线时也能打开已保存的镜像并开展本地实验。选择候选后，在「原生写回审阅」生成清单，按网络展开并选择图元可定位增删改差异。图元数和铜操作次数分列，重铺、不可写原因、本地检查、接点和原生检查可分别核对。原生检查缺少完整回执时数量未知。

在「版本与迭代」中对照同一镜像的两次布线运行。比较结果会说明起点、规则、采集覆盖、适配器、环境或参数的差异。证据不足、运行尚未结束或条件不同时不显示倍速。展开运行记录可查看失败网络的待接端点或接点，以及建议检查的设置。

导出画布快照时只记录已载入的条目，未知总数显示为“未知”。完整审阅包需要本地后台，会逐页核对当前版本的本地 DRC、接点、制板检查、三类问题变化、图元差异、批注和本镜像未归档的实验任务。两种 ZIP 均包含 `review.json`。原始包保留工程信息、批注和 `viewport.png`。在保存预览中勾选「分享脱敏」会替换标识并移除批注正文、坐标和截图，仅保留脱敏记录与计数。分享前仍需核对测量值和计数是否适合公开。

打开 PCB 设计后，在画板上方点「摆放」或「布线」。两项操作均在本机 CPU 上预览，粉色虚线表示原位，黄线表示拟议改动。修改规则后须重新预览。点「保存为方案」保留独立的本地候选，再按需要进行检查、比较与写回审阅。

- **摆放**可取画板选区，也可选择一个顶层器件后点「同封装」。按位号向右、向下排列，以首件原点或指定坐标为起点。设置每行数量、中心距、最小器件间隙和板边距离，中心距为自动时按二维外形和焊盘计算。会核对锁定、板框、开槽、安装孔、禁放区、固定件和原有走线接触。模型与高度需单独核验。
- **布线**每次选 1 至 8 个普通网络，每个网络至少有两个焊盘。按工程的逐层线宽、净空、板边和允许的过孔尺寸规划 45° 走线。已连通的网络会跳过，缺少规则、选中差分对、未全部连通或检查错误增加时无法保存。差分对请使用专项布线，未分配网络的板请先在 EDA 补全网络并重新读取。
- MCP 可使用 `board_lab_place` 的 `rule_place` 和 `board_lab_route` 的 `rule_route` 操作。首次请求只返回预览，审阅后在五分钟内使用相同参数和返回的 `plan_token` 保存一次。仅保留最近三份有效预览。

在绘板实验室点「新建设计」，可选择嘉立创 EDA 中已打开的 PCB，或命名后沿用已有设计的原板基准。后一种方式只读取本地数据，单独保存新设计，不带入之前的方案、批注和迭代历史。已有数据可直接在「我的设计」打开。首页的「继续设计」按创建或生成方案的时间排序，打开最近的未归档方案。需要对照原始布局时，可点「打开原板基准」。

在已打开设计的「更多 → 键盘布局」中勾选顶层按键，可按同名称、同封装批选。使用已对齐封装原点的毫米 OBJ / STL，或在「核对样板」中选用已有的 `.keypcb.json`。核对样板会检查板框、安装孔、位号、焊盘编号和几何，限零度封装。仅处理有实际焊盘的顶层器件。空画布可单独打开机械样板，修改后另存。样板和模型由用户提供。

拖动键位或输入坐标，按需固定按键、调整阵列或预览就近避让。复制协作单会将板框、器件几何、型号和位置放入系统剪贴板，分享前请确认范围。协作者只需返回修改过的 `proposal` 对象，保留 `base`，按位号填写 `targets_mm`。粘贴后检查原位虚线和冲突，再手动生成本地候选。检查使用顶视投影凸包、焊盘与可用的参照外框，未验证竖向装配、原理图或电气连接。走线不会跟随移动，布局候选不直接写回 EDA。

查询绘板实验室写回的 `status` 或 `history` 时，默认返回 0 表示查询成功。对单份回执判断是否继续，请用 `status` 和 `--strict`，并核对 `state`、`can_continue` 和 `reason`。任务回执中 `execution_state` 描述运行进度，`result_state` 描述业务结果。镜像缺项可在 `capture_health` 中查看。写回 `verified` 只证明已核验编辑器当前页及原生检查。没有重新打开验证时，`persistence_verified` 仍为 false。

**连续调用**　运行 `& $eda pipe --client bench --input .\requests.jsonl --output .\results.jsonl --progress` 时，每行传一个 UTF-8 JSON 对象。省略输入和输出文件可使用标准流。每收到一行便执行一次并立即输出带 `id`、`line`、`exit_code` 和 `result` 的一行结果。以下两行可用于只读查询。

```jsonl
{"id":"windows","tool":"eda_sessions"}
{"id":"recent","tool":"engineering_jobs","arguments":{"limit":5}}
```

同一进程内每行的 `id` 必须唯一，长度为 1 至 80，只用英文字母、数字、点号、下划线或连字符。每行最多 8 MiB。提交的任务默认等待 60 秒，可用 `--wait` 或该行的 `wait` 覆盖。设为 0 时收到排队回执便处理下一行。首个非零退出码会停止后续输入。脚本需要使用上一步的指纹或任务编号时，先读回结果再构造下一行。命令流不回滚，也不重放已提交的写入。

**选中与定位**　`selection` 只读当前活动页，`--mouse` 可同时取鼠标位置。`--wait-change 30` 最多等待 30 秒，按选中编号轮询，不能保证捕捉两次采样间的瞬时变化。修改选择时，用 `eda_select` 传入刚读到的 `expected_primitive_ids` 及目标 `primitive_ids`，空数组表示清空。需要定位时加 `zoom=true`。先核对返回的 `selected_verified` 和 `zoomed`。原生操作分多步执行，期间请勿切页或手动变更选择。

选择或缩放超时后，请用 `eda_sessions` 刷新窗口。后台保留原请求和未知结果，不自动重试。仅有选择操作未返回时，可读取当前页几何快照（`include_semantics=false`）、备份当前页和检索器件。旧会话已离线时，后台会比对原始派发记录和新窗口的工程、图页身份，仅解除能够确认的纯选择阻塞。实际写入结果未确认时仍需单独核对。

**图页管理**　从 `eda_documents` 取得工程、原理图和参考页标识。用 `eda_schematic_page_create` 新增一页。仅当能独占编辑工程时，才传 `exclusive_editor_control=true`。部分桌面端会在新增后报告图页异常，此时工具会核对两个清单、图页归属和空白画布，再为唯一新增页命名。成功时使用 `created_document_id`。如返回 `partial`，先查看 `observed_document_id`、`created_document_id` 和当前目录，避免重复新建。已有页面用 `eda_schematic_page_manage` 改名。用 `eda_schematic_page_reorder` 排序时，`page_ids` 必须恰好包含该原理图的全部图页，每页只出现一次。

**批量图形编辑**　`schematic_graphics_plan` 一次预览 1 至 100 条独立图形操作。坐标为原生 API 的 10 mil 单位。矩形用左上角和宽高，圆用圆心和半径，圆弧依次给起点、弧上参考点和终点，折线给顶点列表。折线没有电气连接。下面是 `changes` 示例。

```json
[
  {"action":"create","kind":"rectangle","x":20,"y":320,"width":90,"height":50,"radius":4,"line_width":2},
  {"action":"create","kind":"text","x":30,"y":300,"text":"测量区","font_size":14,"bold":true}
]
```

修改或删除时提供原 `kind` 及 `primitive_id`，分别使用 `update` 或 `delete`。检查预览中的 `before` 和 `after`。在有效租约下确认独占编辑，使用同一调用方和 `plan_id` 调用 `schematic_graphics_apply`。核对 `graphics_verified`、`pins_and_wires_unchanged`、`persistence_verified` 和图面。任务保留编辑前与保存前的两份备份。

**导线编辑**　用 `schematic_wire_inventory` 读取当前原理图的端点、原生引脚编号、网络和指纹。零引脚图框会单独列在 `frame_ids` 中。同组导线如有空白附加标签，只有非空标签与原生网络一致才会接受。非本地目录工程返回 `disk_identity_verified=false`，结果仅反映当前编辑器状态。需要保存重开验证的编辑要求可独立读取的本地目录工程。向 `schematic_wire_plan` 提交同一指纹及 `changes`，坐标为 10 mil，路径必须正交。每次最多 32 条。

| action | 参数和检查 |
| --- | --- |
| `reroute` | 给原 `primitive_id` 和 `points`。保留端点、引脚接触、线间交点和网络名。可用 `label` 指定路径上的标签位置 |
| `connect` | 给两个未接线且未标记 NC 的 `terminal_ids`、明确的 `net` 和经过这两个端点的 `points`。新名称中的 ASCII 字母转为大写 |
| `rename` | 一次改一个网络。把本页同名的每组导线分别列出，提供 `primitive_id`、原 `net`、统一的 `new_net`、全部 `terminal_ids`。连到这些导线的网络端口、电源或地标记随同改名。拒绝合并和遗漏同名标记 |
| `delete` | 给原 `primitive_id`、原 `net` 和完整的 `terminal_ids`。不会自动删除任何器件 |

在单张可编辑图页和有效租约下，核对预览中的路径、网络和引脚。使用 `schematic_wire_apply` 提交计划，确认独占编辑，连接、改名或删除还要设置 `allow_connectivity_change=true`。核对 `terminal_contacts_verified` 和 `persistence_verified`。改名还要核对 `renamed_marker_ids` 和 `network_names_on_disk_verified`。这项检查只覆盖当前页。跨页同名网络可能连通，需要单独复核工程网表。总线、分支和不明交点不适用。

**批量转换已有网名**　仅在明确要求 GND 使用网络标识、其余已命名网络使用网络端口时使用。当前页需要已核验的零度 Ground-GND 和 Netport-IN 实例。新增端口使用 IN 模板，不推断信号方向。保留匹配的已有实例和未命名线，移除由新标识或端口接管的导线 NET 名称。没有空闲端点时可用原有拐点，或在原直线上增加分段点。预检会避开实测器件、引脚和文字，图面仍需复核。

1. 读取当前几何快照并调用 `schematic_circuit_plan(session, document_id, spec)`，传入 `spec={mode:"convert_named_wires", project_id, expected_fingerprint}`。检查 `summary`、`changes`、端口方向和落点。只有 `planned` 可提交。`already_converted` 无需操作，`blocked` 表示没有安全布局。
2. 保持同一客户端和活动图页，取得该页租约并确认无人手动编辑。用 `engineering_job_submit(operation="circuit.apply", parameters={phase:"convert_named_wires", session, project_id, document_id, plan_id, expected_fingerprint, exclusive_editor_control:true})` 提交一次。后台备份后一次提交图页源码，不会自动保存。查询 `engineering_job_status`。只有 `result.state="converted"` 表示编辑器回读通过。其他结果先检查备份、当前图页和回执，勿重放。
3. 调用同一个规划工具，使用 `spec={mode:"verify_named_wires", project_id, plan_id}` 只读复核。需要制造网表对照时，分别在规划及复核参数中传入对应图页、指纹的语义快照 `netlist_snapshot_id`，检查 `manufacturing_netlist_verified` 和未参与 PCB 的器件清单。获取新语义快照可能触发原生保存全部文档，须先核对并获准保存范围。转换与复核本身不生成网表。保存重开后另行检查页面和网络。
4. 如已收到 `source_acknowledged=true` 且源码回读需要检查，使用原调用方和原计划执行第 3 步。工具以原备份重建审核内容，逐项核查默认样式、隐藏关联层级和精确相等的整数坐标。确认 `state=verified`、`outside_envelopes=[]` 和当前指纹后方可另行保存。图像或网表缓存无法单独证明编辑器已刷新。
5. 对非文件夹单页，先核对 `schematic_save_scope`，获准保存后持有租约调用 `schematic_save_reopen_verify`，选择 `verification="project_export"`，使用当前几何指纹。确认回执中 `editor_roundtrip_verified` 和 `project_export_verified` 都为真。将本次保存任务的 `save_job_id` 加入第 3 步的 `spec`，复核同一窗口的保存前备份和重开后的原生对象。该回执仅证明编辑器往返与项目导出一致，磁盘和远端同步状态仍待独立确认。
6. 旧版同网接点整理后，如果保存、关闭和重开均已确认，仅在 `checking_readback` 报 `ProofMismatch ... (wire_digest)`，请勿再次执行整理或保存。使用原客户端、原窗口和原计划，按第 3 步传入原 `save_job_id`。检查 `state=verified`、`editor_roundtrip_verified=true`、`outside_envelopes=[]` 以及 `recovered_save_review.current_export_verified=true`。工具会核对线段顺序、引脚和当前导出，原任务仍保留失败状态。旧回执没有记录保存前的原生导线摘要，无法还原其原始字节。

**放置后的首次保存**　`component_place` 成功后读取新指纹。将原放置任务编号作为 `placement_job_id` 传给 `schematic_save_reopen_verify`。保持调用方、窗口、工程和图页一致，检查重开后的器件与引脚、网络校验结果，并单独复核图面告警。请分开使用放置回执和文字修改回执。

**换料后的首次保存**　先用 `schematic_component_replace_plan` 复核料号、引脚功能、封装和导线变化。原生替换可能立即更新本地工程文件，请在执行前确认目标和备份。在同一租约内，核对 `schematic_component_replace_apply` 任务结果为 `replaced`，将任务编号作为 `replacement_job_id`、结果中的 `after_fingerprint` 作为 `expected_fingerprint` 传给 `schematic_save_reopen_verify`。核对 `replacement_receipt_verified`。文件夹工程还要核对 `replacement_on_disk_verified` 和 `persistence_verified`。非文件夹工程使用 `verification="project_export"`，核对 `replacement_in_export_verified`、`editor_roundtrip_verified` 和 `project_export_verified`，这些检查无法证明磁盘落盘或云端同步。批量换料中途停止时检查各项回执，不要重放整批写入。

**四脚按键的显式同组换脚**　仅支持从未旋转、未镜像的 C87494 换成 C2826937。先核对两款器件手册的触点分组及新封装，确认原 1 脚接 GND、3 脚接信号、2 和 4 脚为 NC。规划时在每个 `items[]` 的 `primitive_id`、`library_uuid`、`device_uuid` 旁增加以下字段，按实际位号和信号名填写。不要与普通换料混批。

```json
{
  "switch_contacts": {
    "designator": "SW1", "signal_net": "RESET",
    "source_supplier_id": "C87494", "target_supplier_id": "C2826937",
    "equivalent_pairs": [["1", "2"], ["3", "4"]],
    "pin_map": {"1": "1", "2": "2", "3": "4", "4": "3"}
  }
}
```

旧客户端可通过 `engineering_job_submit` 的 `schematic.component_replace.plan` 和 `schematic.component_replace.apply` 传参。确认 `schematic_save_scope` 为 `single_page` 且无冲突，再检查每项计划中旋转 180° 后的四个锚点、1 脚 GND、4 脚信号、2/3 脚 NC 和空的 `line_edits`。执行时须持有精确图页租约并确认 `exclusive_editor_control=true`，期间不得手动编辑。工具先放置并校验新件，再移除原件并转交原位号、唯一标识和装配标志。部分完成时可能留下临时件，应先核对图纸和回执。全部成功后按上节保存，另核对 `switch_contacts_verified`。此操作不更新 PCB，封装及布局需单独复核。

**两颗按键换型中断后的只读核验**　若 0.3.53 的第一颗已收到新增、移除、转交及两次 NC 应答，随后报 `An ordinary component differs from the current schematic source`，请保留原回执。用原调用方在原窗口取当前快照，只将未执行的第二项放入新规划的 `items`，同级传 `previous_switch_job_id`（原执行任务编号）和 `expected_fingerprint`（当前指纹）。确认 `verified_previous.item.state` 为 `verified_read_only`，第一颗的型号、封装、接线和 NC 均正确，新计划仅含第二颗。任何检查失败均需停下复核。

经授权后只执行新计划，核对 `completed_count=1`。用第二次执行的任务编号作为 `replacement_job_id`，并使用这次的 `after_fingerprint` 保存重开。除上述结果外还需确认 `previous_switch_verified=true`，且 `verified_switch_ids` 同时覆盖两颗新实例。原始任务的历史状态保持不变。

**换型保存已重开，属性校验报错**　若 C2826937 换型的 `project_export` 保存任务已确认保存、关闭和重开，但在 `reading_reopened_page` 报 `Unconfirmed attribute change in project export`，保持原会话与图页不变。由原调用方执行 `engineering_resume_plan(session=原会话, job_id=保存任务编号)`，无需重复换料或保存。工具会对照保存前备份、换型回执、当前原生器件和工程导出，逐项检查重开的显示层级及原引脚接线。

核对 `current_state_verified=true` 和 `schematic_observation.observation=stable_active_source`。在 `schematic_observation.export_review` 中确认 `current_export_verified`、`reopen_verified`、`switch_contacts_verified` 和 `saved_wire_digest_verified` 均为真，`verified_switch_templates` 覆盖全部换型实例。若曾分两次换型，还需 `previous_switch_verified=true`。原任务仍保留当时的报错。此复核不修改图纸，也无法确认磁盘或云端同步状态。

**移除独立器件**　从 `schematic_wire_inventory` 的 `terminals` 读取 `component_id`。用原生器件编号数组 `primitive_ids` 和本次指纹预览 `schematic_component_remove_plan`，每次支持 1 至 32 个普通器件或网络标记。逐项核对位号、唯一标识、引脚、网络、物料和跨页影响。连线、重合引脚、NC 标记、锁定和多单元歧义会阻止移除。使用同一调用方和租约，向 `schematic_component_remove_apply` 传入 `plan_id`、`allow_remove=true`、`exclusive_editor_control=true`。仅移除图页实例和直接属性，保留器件库。核对 `removal_on_disk_verified`、`surviving_pins_and_wires_unchanged` 和 `persistence_verified`。

**网络端口和电源标记**　`netlabel_place` 用 `placements` 列出位置 `x/y` 或 `component_id/pin_number`。默认放置端口。信号需明确 `scope="boundary"`，只有 `style="flag"` 使用电源、地符号。放在已有导线上时，要求单条导线、网名完全一致且没有重合引脚。通过引脚引出新线时，起点必须是唯一空闲引脚。

- 默认在写入前拒绝原有的可见 NET 属性和与端口策略冲突的标记。若需要保留已有表达，先用 `schematic_snapshot` 的 `include_semantics=false` 审阅原图，再传入 `network_expression="preserve"` 和 `expected_fingerprint`。用结果的 `network_expression_audit.contacts` 核对引脚和导线。
- 默认排版可能触发原理图保存。若要保留手动布局，传 `arrange=false`。仍执行图面审查，未解决的重叠会返回复核结果。对独立且无重名的标记可用 `netlabel_modify`，建议同时给出 `expected_net` 和页面指纹。带线的标记使用上表的整网改名。完成后另行执行 `schematic_save_reopen_verify`。

**带线器件变换**　仅在单张可编辑本地原理图上操作。用 `schematic_component_transform_plan` 预览绝对位置、整 90° 旋转和镜像，检查引脚位移与相连正交导线。核对无误后，在有效租约和独占编辑条件下使用同一调用方执行 `schematic_component_transform_apply`，查询保存、重开和电气接触读回。单引脚网络端口和电源、地标记可随接点移动、旋转，并校验方向和网络。无法判定连接或包含总线时停止。

### 核对原理图画面

`schematic_view_image` 的 `capture_mode` 可选以下三种模式。请先检查结果的 `capture_method`。区域使用原理图坐标，`left < right`，`top > bottom`。

| 模式 | 行为 |
|---|---|
| `auto`（默认） | 读取原生视口。连续三次全透明时保留原图和摘要，单独返回带标记的几何预览。 |
| `viewport` | 仅接受原生画面。连续透明时停止并提供诊断信息。指定区域时，本模式和自动模式会请求一次缩放。 |
| `geometry` | 在当前活动图页读取边界、引脚、线段和部分文字，无需缩放或保存。省略区域时显示测量范围。 |

`capture_method=measured_geometry` 时，`viewport_verified=false`。预览可用于定位对象，实际符号轮廓、文字样式和视口刷新仍须通过原生画面确认。布局对比只接受所选的原生视口或独立导出证据。

如需单独使用 `schematic_export_view_capture`，先核对保存范围和当前页面指纹并获得保存授权。原生 SVG 导出可能触发全部保存，截图失败不会自动调用导出。官方 CLI 使用实际编辑器版本、窗口实例、运行版本和已加载的适配器摘要核对身份。导出投影只能证明导出文件对应的内容。

### 独立创建、管理多页并交付整个目录工程

以下命令用于已授权的源码环境。先在本地新建一个独立工程。每个 `--page` 对应一张空白页，默认打开第一张。新建命令会在隔离窗口核对工程树、页序和各页内容。保存返回的原理图 ID 和图页 ID，后续编辑按 ID 定位。

```powershell
$eda = '.\.venv\Scripts\exiaor-eda-mcp.exe'
$project = & $eda eprj3-create --open-local --name Sense --schematic Signal --page Input --page Load --output-dir .\sense-source | ConvertFrom-Json
if ($project.state -ne 'created') { throw '未成功创建工程' }
$group = $project.schematics[0]
$group.pages | Format-Table
```

`eprj3-project` 会读取并复制所选工程文件夹内的**所有文件**，并在临时目录里用官方编辑器打开工程。只选择已保存、可信且专用的本地工程目录。请先移走无关文件和私密资料。隐藏文件、其他工程索引、常见密钥文件、软硬链接、目录联接和缺失的板卡文件会阻止交付。文件和目录合计最多 8,192 项，总大小最多 256 MiB，原理图最多 16 页。引用的外部文件、云端状态和未保存的修改不在范围内。

下面把 Load 调到第一页，把 Input 改名为 Divider，并在 Divider 中搭建分压模块。预览会真实操作临时工程，执行完才返回结果。只需交付现有工程时，输入文件写 `{}` 即可。

```powershell
$module = Get-Content .\examples\voltage_divider.json -Raw -Encoding utf8 | ConvertFrom-Json
$change = @{
  layout = @{
    schematic_id = $group.schematic_id
    default_page = 'Divider'
    pages = @(
      @{ document_id = $group.pages[1].document_id; name = 'Load' }
      @{ document_id = $group.pages[0].document_id; name = 'Divider' }
    )
  }
  edits = @(@{ document_id = $group.pages[0].document_id; steps = $module.steps })
}
$change | ConvertTo-Json -Depth 40 | Set-Content -Encoding utf8 .\changes.json
$cmd = @('eprj3-project', '--open-local', '--source', $project.output, '--input', '.\changes.json')
$preview = & $eda @cmd | ConvertFrom-Json
if ($preview.state -ne 'planned') { throw '预览失败' }
$preview.plan | ConvertTo-Json -Depth 45
```

- `layout` 可省略。提供时，按最终顺序列出指定原理图的图页。已有页用 `document_id` 和新标题，新增页只填 `name`。原页必须保留或在 `remove_ids` 中明确列出。删除图页须同时批准移除和连接变化。删除默认页时指定新的 `default_page` 标题。
- `edits` 按顺序执行，可按 A → B → A 的顺序再次编辑同一图页，重访前检查上次已验证的内容。已有页用 `document_id`，在本次布局中新建的页用 `new_page` 标题。每段至少 1 步，同一页累计最多 12 步，总计最多 24 步。每页编辑限时 600 秒，整项事务限时 2,400 秒，复杂操作可能先达到时间限制。
- 每次预览或应用独立启动校验。连续编辑多页时，只有前一步导出的原理图清单、全部图页内容与顺序以及 EDA 版本完全匹配，下一页才沿用该网表作为编辑前的对照。编辑后重新导出，交付前再用完整工程独立复核。核对窗口归属或关闭状态失败时停止交付。
- 核对 `plan.project_files`、`changed_files`、`edits` 和 `approvals`。查看 `electrical.pages` 各页制造引脚和标记，`electrical.shared_nets` 按原理图汇总分布在多页的同名制造网络，`net_changes` 列出端点、实例变化和排除项。未编辑页的端点或制造身份意外改变时会拒绝交付。重复位号、共享实例或无法核实的器件范围可能阻止导出。
- `pdf_labels` 将保存的线网名和网络端口名与实际导出 PDF 中的独立文本段或文本行比对。端口按同页同名分组，若名称缺失、可见性不明、与线网名混用或端口数与文本出现次数不一致，会提示复查。对于已有坐标的隐藏网络端口名，可用 `annotation` 指定原始 `primitive_id`、`parent_id`、`key="Name"` 和 `valueVisible=true` 显示名称。端口改名、隐藏和改键名显示状态会被拒绝。出现 `label_review_required` 或 `layout_review_required` 时请复查图面。同名端口文字、字形转曲或拆分文本都可能影响匹配。总线和端口计数仅供定位，不能据此推断层次连接。板卡、PCB、拼板、规则、变体、设置和附件随工程保留，交付时不执行 PCB 同步。可在工程输入中增加 `checks` 调用原生原理图规则检查。

#### 从已核对的器件生成草稿

`eprj3-design` 和 MCP 工具 `eprj3_design` 只计算草稿，不操作 EDA。先用 `component_search` 筛选，再用 `component_inspect` 核对选中的库、符号、引脚和封装。把单个器件的完整检查结果存为 JSON，按商城编号传入 `catalog`。以下示例使用同一型号的两只电阻，以相对引脚直连。假定上文已创建空白工程。

```powershell
$device = Get-Content .\inspected-resistor.json -Raw -Encoding utf8 | ConvertFrom-Json
$circuit = @{
  schematic_id = $group.schematic_id
  catalog = @{ C22775 = $device }
  pages = @(@{ document_id = $group.pages[0].document_id; parts = @(
    @{ ref = 'R1'; supplier = 'C22775' }
    @{ ref = 'R2'; supplier = 'C22775' }
  ) })
  nets = @(@{ name = 'MID'; kind = 'wire'; ends = @('R1.2','R2.1') })
}
$circuit | ConvertTo-Json -Depth 50 | Set-Content -Encoding utf8 .\circuit.json
$draft = & $eda eprj3-design --input .\circuit.json | ConvertFrom-Json
if ($draft.state -ne 'draft') { throw '核对器件身份、连接和计算结果' }
$draft.unassigned
$draft.changes | ConvertTo-Json -Depth 50 | Set-Content -Encoding utf8 .\changes.json
```

在对应的空白原理图上使用 `eprj3-project` 预览生成的 changes。该示例保留两个外部端点，不是完整电源电路。检查 `unassigned`，只有确认故意悬空的引脚才写入 `no_connect` 数组。器件按输入顺序分行摆放，也可指定 `position: [x,y]`。预留区是符号包围框、引脚和文字间距的估算，最终以宿主读回及导出图面为准。当前仅接受一组无重复编号的引脚。草稿会检查传入记录的一致性，无法验证记录来源或替代封装焊盘审核。

网络名使用大写字母、数字和下划线并以字母开头。`wire` 仅连接同一行相对的两个引脚。`power` 和 `ground` 使用电源符号，`signal` 使用边界端口，可用 `directions` 按端点指定 IN、OUT 或 BI。生成的检查要求覆盖整张原理图的制造引脚，不适合直接追加到已有电路。复杂导线路径请用 `connect` 并列出转折点。

可选的 `rules` 数组按下表对照引脚网络和器件标称值。每条还需填写 `kind`、`minimum` 和 `maximum`。超出范围时返回 `blocked`，不生成可提交的 changes。

| kind | 额外输入字段 | 核对量 |
|---|---|---|
| divider | high、output、ground、upper、lower、input_v，可选 load | 并联负载下的分压，V |
| led | drive、ground、anode、cathode、resistor、input_v、forward_v | 串联电流，A |
| pullup | pin、rail、resistor | 上拉阻值，Ω |
| bypass | supply_pin、return_pin、capacitor | 同一器件供电与回流引脚间的电容，F |
| regulator | vin、vout、ground、input_v、output_v、dropout_v、load_a | 线性稳压器估算损耗，W，同时核对压差余量 |

电压、电流和压差使用调用方给出的假设。引脚字段用 `U1.1`，阻容字段用位号，供电网络字段用网络名。检查结果只适用于声明的拓扑和标称参数，不含容差、温升、动态仿真或器件安全认证。

#### 检查跨页结构与图面

在 `eprj3-project` 预览结果中查看 `plan.topology`。交付后的 `eprj3-audit` 会从实际图页重新计算 `schematic_review`，不依赖回执中提供的文件路径。

- `pages[].footprints` 按器件比较符号引脚和内嵌封装焊盘的编号集合，列出缺项、多余项和重号。`one_to_one` 只说明编号一一对应。还需核实功能、机械尺寸、方向和封装规格。
- `pages[].wires` 分别列出同组分支、交叉和不同导线组的接触点。非正交线段、退化线段或超过相交检查上限时，`complete` 为假。总线和层次端口只记录数量，交叉点不自动当作电气连接。
- `duplicate_references`、`shared_instances` 和 `repeated_unmarked_nets` 用于定位需要检查的位号、共用实例和跨页同名未标记网络。范围不清时仍可能无法导出制造网表。
- `plan.pdf_text` 按图页记录 PDF 字形边界重叠和超出页面的位置索引。相邻字形、字体或文字转曲会影响判断。请结合 `layout_review_required`、`label_review_required`、`topology_review_required` 和实际导出图复查。没有自动告警不能证明图面合格。

#### 声明交付所需的网络和器件

将以下字段与 `layout`、`edits` 放在同一层。只核对已保存的工程时，可以单独提交 `checks`。请换成实际原理图 ID 和设计要求。

```json
{
  "checks": {
    "schematic_id": "replace_with_schematic_id",
    "pins": {"R1.1": "VCC", "R1.2": "VOUT"},
    "devices": {"R1": {"supplier": "C22775", "footprint": "R0603", "bom": true}},
    "native_drc": "report"
  }
}
```

- `pins` 用位号和引脚编号定位，空字符串要求该制造引脚存在且未分配网络，不能证明已有 NC 标记。`exact: true` 要求列出该原理图的全部制造引脚，并拒绝排除在制造网表之外的器件。器件还可声明 `manufacturer_part`、`value` 和 `pin_names`，按导出的实际文本逐项核对。
- `native_drc` 默认关闭。`report` 在隔离窗口调用原生原理图 DRC 并列出计数，有告警也可交付。`clean` 要求完整且没有违规。请查看 `plan.checks`。指定的要求不满足时，预览返回 `blocked`，没有审批令牌。规则计数和制造网表不能验证全部电路功能。
- `electrical.signals` 分原理图列出端口方向、电源标志和实测引脚页。仅在已识别的符号中标注方向。多个输出端口、缺少跨页接点等会提示人工检查。同名端口不证明层次连接。
- MCP 请求 `eda_sessions` 可对照 `mcp_version`、后台 `version` 和 `reconnect_required`。工作台显示最近五分钟主动查询过状态的新客户端版本。没有版本记录时不能推断所有客户端都已切换。

确认后按 `plan.approvals` 选择对应选项。此例只需批准连接变化。输出目录必须在原工程外且尚不存在。

```powershell
$delivery = & $eda @cmd --apply $preview.review_token --allow-connectivity-change --output-dir .\handoff | ConvertFrom-Json
if ($delivery.state -ne 'delivered') { throw '没有完成交付' }
$delivery.receipt_sha256 | Set-Content -Encoding ascii .\handoff.sha256
& $eda eprj3-audit --package .\handoff --source $project.output --expected-receipt-sha256 $delivery.receipt_sha256
```

交付目录含可直接打开的 `project/` 和单独的 `receipt.json`。回执记录逐文件 SHA-256 和各步读回结果。接收方可整体搬移目录，省略 `--source`，用独立收到的摘要核对交付物。提供 `--source` 会同时检查原件和变更清单。结果应为 `state=consistent` 且 `receipt_hash_checked=true`。摘要不提供作者签名。后续编辑用 `$delivery.output` 作为来源，传入 `--expected-source-manifest-sha256 $delivery.output_manifest_sha256` 可在打开前拦截附件或工程文件变化。

MCP、`call` 和 `pipe` 对应工具为 `eprj3_create`、`eprj3_project` 和 `eprj3_audit`。预览时将上述输入对象放在 `changes` 字段，执行时再传 `review_token`、`output_dir` 和明确批准的布尔字段。大结果通过 `artifact_slice` 取回，审阅完整内容后再批准。

### 从文件编辑原理图副本

在已授权的 Windows 环境中，`eprj3-edit` 通过官方 CLI 单独打开临时原理图，无需默认后台或手动打开图页。请先把需要的手工编辑保存到磁盘。这个命令只读取目录工程的索引和列入清单的原理图，最多 16 页。输出不含 PCB、板卡归属、附件或工程设置。请保留原工程用于整板设计。

以下 PowerShell 示例在副本中创建文本。先从 `eprj3-check` 的 `pages` 中核对目标页，填入它的 `id`。坐标使用编辑器坐标，每单位 10 mil，Y 轴向上。

```powershell
$eda = '.\.venv\Scripts\exiaor-eda-mcp.exe'
& $eda eprj3-check --source .\demo
$page = '填写已核对的图页ID'
$cmd = @('eprj3-edit', '--open-local', '--source', '.\demo', '--document-id', $page)
& $eda @cmd
'{"operation":"graphics","changes":[{"action":"create","kind":"text","text":"已检查","x":30,"y":350,"font_size":12}]}' | Set-Content -Encoding utf8 -LiteralPath .\edit.json
$review = & $eda @cmd --input .\edit.json | ConvertFrom-Json
$review.plan | ConvertTo-Json -Depth 20
```

核对 `state=planned`、图页 ID、修改前后内容、接点和显示差异。确认后执行下列命令。每次执行须指定新的输出目录。

```powershell
$saved = & $eda @cmd --input .\edit.json --apply $review.review_token --output-dir .\checked-copy | ConvertFrom-Json
$saved | Select-Object state, acceptance, output, receipt_sha256
```

- 省略 `--input` 会返回器件、标注、图形、引脚和线网清单。`--input -` 从标准输入读取一个 UTF-8 JSON 对象。执行时会重新核对输入、源路径、工程指纹、图页、预览、编辑器和程序构建。移动工程或更换程序后请重新预览。
- `operation` 可以是 `graphics`、`annotation`、`transform`、`wire` 或 `remove`。前三种分别使用 `schematic_graphics_plan`、`schematic_annotation_plan`、`schematic_component_transform_plan` 的 `changes`。器件变换还可指定 `routing`。用 `schema 工具名` 查看字段。修改位号时会先检查各页上的当前位号和新位号是否唯一，再由编辑器核对器件和属性的归属。
- `wire` 使用 `schematic_wire_plan` 的 `changes`，连接、删除、改名需在执行时加 `--allow-connectivity-change`。`remove` 使用 `primitive_ids`，执行时加 `--allow-remove`。上述操作可独立执行。连续编辑时将上次返回的 `output` 作为下一次的 `--source`，并在预览和执行时传入 `--expected-source-fingerprint $saved.output_fingerprint`。如果索引或任一图页已改变，程序会在打开隐藏窗口前停止。
- 保存、关闭、重开、稳定读回和其余图页核对全部通过后，才导出可打开的 `review.eprj3`、配套的 `sch/` 和 `receipt.json`。隐藏窗口退出前后及交付暂存时会比对目标页字节摘要，回执的 `verified_page_sha256` 对应实际输出图页。验收看 `acceptance=verified_persistence`。电气规则、整板同步和制造网表需要单独检查。
- 若出现 `net_display_review`，请检查对应的 `plan.net_visibility_differences` 和 `readback.net_visibility_differences`。其中 `plan` 和 `readback` 分别统计预览、重开时发现的显示差异数，同一标签可能在两次检查中都出现。宿主可能显示文件里隐藏的网络名，导图前请核对显示效果。

### 从空白图页生成分压模块

`eprj3-edit` 和 `eprj3_edit` 支持单独执行 `place`、`replace`、`connect`、`markers`、`no_connect`，也可与 `graphics`、`annotation`、`transform`、`wire`、`remove` 一起用 `module.steps` 组合 1 至 12 步。每一步都针对同一张目标页。预览会在临时工程内真实执行这些步骤，包括查库、保存、关闭重开及导出网表。预览结束会丢弃临时工程。批准后会新建隔离工程，并再次核对请求、程序构建、逐步读回摘要及最终网表。只有全部通过才交付一份副本。请为涉及官方库的操作准备可用的 EDA 登录环境。

以下示例使用两只 C22775 电阻。仅适用于已安装当前源码及官方 CLI 的开发环境。在仓库目录使用 PowerShell 运行。

```powershell
$eda = '.\.venv\Scripts\exiaor-eda-mcp.exe'
.\.venv\Scripts\python.exe examples/create_demo_project.py .\empty --blank
$page = (Get-Content .\empty\demo.eprj3 -Raw -Encoding utf8 | ConvertFrom-Json).config.defaultSheet
$cmd = @('eprj3-edit', '--open-local', '--source', '.\empty', '--document-id', $page, '--input', '.\examples\voltage_divider.json')
$review = & $eda @cmd | ConvertFrom-Json
$review.plan | ConvertTo-Json -Depth 30
```

核对器件、引脚、布局提示和接线。预期 R1.1 为 VCC，R1.2 和 R2.1 为 VOUT，R2.2 为 GND。确认后执行下列命令。

```powershell
$saved = & $eda @cmd --apply $review.review_token --allow-connectivity-change --output-dir .\divider | ConvertFrom-Json
& $eda eprj3-verify --source .\empty --copy .\divider --expected-receipt-sha256 $saved.receipt_sha256
```

- 放置需要官方设备和库的真实 UUID、明确位号及坐标。替换通过 `ref` 指定位号，使用 `device_uuid` 和 `library_uuid` 指定新器件。确认引脚功能和焊盘兼容后才能显式选择 `allow_staged_same_anchor`。
- 引脚由 `{"ref":"R1","pin":"2"}` 指定。连接的 `ends` 有两个端点，`via` 为中间拐点。电源、地和边界端口可以通过空闲引脚引出，或放在同名导线的现有节点。信号端口要求 `scope="boundary"`。无连接操作要求明确的 `enabled` 布尔值。
- 连线、标记和 NC 修改在交付时都需要显式批准连接变化。移除器件需要单独批准。审阅 `plan.electrical` 中目标原理图制造网表的变化与排除项，以及 `plan.after` 的实际图页接点。每步回执位于 `step_receipts`。当 `layout_review_required=true` 时，还需要检查图面。原生读回成功不代表通过 ERC 或 PCB 验收。

### 在 MCP 或批处理里编辑副本

`eprj3_edit` 与 `eprj3-edit` 使用同一预览和验收流程。`& $eda schema eprj3_edit` 列出各类操作的完整字段。确认本地打开权限后，传入 `source` 和 `document_id` 可以读取清单。加入 `edit` 可预览，内容与上例的 `edit.json` 相同。

```powershell
$request = @{local_open = 'user_confirmed'; source = (Resolve-Path .\demo).Path; document_id = $page; edit = Get-Content .\edit.json -Raw -Encoding utf8 | ConvertFrom-Json}
$request | ConvertTo-Json -Depth 20 | Set-Content -Encoding utf8 .\preview.json
& $eda call eprj3_edit --input .\preview.json
```

若返回 `response_mode=artifact`，先用 `artifact_slice` 分页审阅 `artifact_id` 对应的完整计划。确认后在同一请求中增加 `review_token` 和工程外的新目录 `output_dir`。涉及删除器件或改变连通性时，按操作明确设置 `allow_remove` 或 `allow_connectivity_change` 为 `true`。接续上一次编辑时，建议将返回的 `output_fingerprint` 填入 `expected_source_fingerprint`。使用 `pipe` 时把整个请求对象放在 `arguments`，工具名为 `eprj3_edit`。请等待隐藏窗口关闭，单次调用超时建议设为 660 秒。

### 复核已经导出的副本

导出时，把执行结果返回的 `receipt_sha256` 单独保存在副本之外。下面的命令只读磁盘，无需启动 EDA。原工程要保持在预览时的位置。导出的副本可以整体移动，需保留索引、`sch/` 和同级 `receipt.json`。

```powershell
& $eda eprj3-verify --source .\demo --copy .\checked-copy --expected-receipt-sha256 $saved.receipt_sha256
```

对应 MCP 工具为 `eprj3_verify(source, copy, expected_receipt_sha256)`。检查覆盖原工程和副本索引、目标页身份与内容、其他图页和保存重开记录。成功时返回 `state=consistent`，`unchanged_pages` 为未变图页数。未提供独立摘要时，`receipt_hash_checked=false`，只能核对文件间的一致性。文件不符、缺少回执或旧回执缺少退出时的校验信息时，命令退出码为 `2`。这项检查不验证作者身份，也不会重新打开图纸或执行电气规则检查。

### 比较两个目录工程的制造网表

```powershell
& $eda eprj3-diff --open-local --source .\empty --copy .\divider
```

`eprj3_diff(source, copy)` 通过两个隔离窗口重新读取各张图页、按原理图导出官方制造网表。两个窗口共用本次验签的私有 CLI 进程，各自检查窗口编号、渲染进程编号和副本路径。允许输入已保存且只有画布和页信息的空白页。两侧都必须保留有效的目录工程索引。每侧最多 16 页，执行时需要官方 CLI。

结果为 `state=compared` 时，请查看 `coverage.changed_terminals` 和 `groups`。按原理图 UUID 分组，同名的不同原理图不会合并。每个分组内的 `pins` 按位号和引脚号列出网络变化，`instances` 比较器件 Unique ID，`excluded_before` 和 `excluded_after` 列出未转入 PCB 的位号。未出现的端点为 `null`，存在但网络名为空的端点为 `""`。相同网名不证明电气规则通过。若仅需离线核对文件和回执，使用 `eprj3-verify`。

## 系统架构

```mermaid
flowchart TD
    AI["AI 客户端"] -->|stdio| MCP["MCP 服务"]
    MCP --> Core["EXIAOR 本地工程工具集"]
    UI["可视化工作台"] --> Core
    CLI["EXIAOR 命令行"] --> Core
    Core -->|会话、格式校验、原生复核与导出| Official["嘉立创 EDA 官方 CLI"]
    Core -->|已保存的工程清单| Files[".eprj3 目录工程"]
    Core -->|图纸操作、选择集与编辑| Backend["本机后台"]
    Backend -->|私有 stdio| Official
```

查询已打开的原理图可直接使用官方 CLI。仅分析本地工程清单无需启动编辑器或接入模型。原生复核会在隐藏窗口打开副本。修改工程前先确认目标和备份，操作后从编辑器读回结果。若执行中断，先查任务记录，不跨通道重试结果未知的写入。

## 参赛项目

**AI 辅助全流程硬件设计** · [嘉立创 EDA AI 驱动硬件开发工具生态热身赛](https://oshwhub.com/activities/ai-hardware-tool-ecosystem) · 工具生态赛道<br>
`#嘉立创EDA AI生态热身赛`

项目目标是让 AI 参与从方案设计、器件选型、原理图和 PCB 设计到生产交付的各个环节。以下案例覆盖规则检查、器件替换、实机读图和交付验证。

<a id="cases"></a>

### 目标验收表

| 案例 | 输入与操作 | 预期结果 |
| --- | --- | --- |
| [A · 供电检查](tests/test_design_review.py) | U1 允许 3.0–3.6 V，将供电从 3.3 V 改为 5 V | 标出引脚 1 并报告 `VOLTAGE_RANGE` |
| [B · 缺失依据](tests/test_design_review.py) | 移除电压依据和 C1 容量 | 返回 `incomplete`，列出两项未知参数 |
| [C · 器件替换](tests/test_schematic_replacement.py) | 用相同引脚锚点的器件替换 R1，重复提交 | 连接、身份和 BOM 属性保留，只执行一次 |
| [D · 过期计划](tests/test_schematic_replacement.py) | 生成计划后修改原图 | 拒绝执行，不备份、不写入 |
| [E · 复查差异](tests/test_review_followup.py) | 对比两份问题编号变化的报告 | 正确识别保留、修复、新增各一项 |
| [F · 实机读图](#live-check) | 在支持官方 CLI 的编辑器中打开测试工程 | 工程、图纸和活动页与编辑器一致，全程只读 |
| [G · 工程交付](#project-check) | 核对示例工程的位号和网络标签 | 已有位号通过，要求不存在的 TP3 时失败 |

<details>
<summary>A–E · 运行五个自动化案例</summary>

在仓库根目录用独立 PowerShell 窗口执行。需要 Python 3.13 和 uv，首次安装依赖需要联网。A、B 使用合成快照，C、D 模拟编辑器，E 使用合成报告。无需 EDA、模型账号或本机授权信息。

```powershell
$env:EXIAOR_EDA_MCP_DATA_DIR = Join-Path $env:TEMP ([guid]::NewGuid().ToString())
$env:EXIAOR_UPDATE_CHECK = '0'
$env:EXIAOR_TELEMETRY = '0'
$env:QT_QPA_PLATFORM = 'offscreen'
uv sync --frozen --all-groups

# A、B
uv run --frozen python -m pytest -q tests/test_design_review.py::test_wrong_design_detected_even_when_actual_matches_assembly_intent
uv run --frozen python -m pytest -q tests/test_design_review.py::test_missing_parameters_and_unsupported_values_never_pass
# C、D
uv run --frozen python -m pytest -q tests/test_schematic_replacement.py::test_same_anchor_replacement_preserves_identity_without_save_all
uv run --frozen python -m pytest -q tests/test_schematic_replacement.py::test_stale_page_rejects_replacement_without_native_write
# E
uv run --frozen python -m pytest -q tests/test_review_followup.py::test_compare_uses_stable_rule_target_not_sequential_finding_id
```

每条测试命令应显示 `1 passed`。异常案例通过表示工具识别出了预设问题。完成后关闭测试窗口。

</details>

<a id="project-check"></a>

<details>
<summary>G · 检查 .eprj3 示例工程与查询官方 CLI 会话</summary>

按[源码运行](#从源码运行)准备环境并确认启动授权。在仓库根目录打开新的 PowerShell 窗口，用[示例生成器](examples/create_demo_project.py)创建测试工程。`demo` 和报告目录应尚不存在。

```powershell
uv run --frozen python examples/create_demo_project.py demo
uv run --frozen exiaor-eda-mcp eprj3-check --source .\demo\demo.eprj3 --require-ref TP1 --require-ref TP2 --require-net DEMO_SIGNAL --report-dir .\check-01
$LASTEXITCODE  # 0，查看 check-01/report.html 或 report.json

uv run --frozen exiaor-eda-mcp eprj3-check --source .\demo --require-ref TP3
$LASTEXITCODE  # 1，缺少 TP3

# 可选，安装嘉立创 EDA 专业版后调用官方格式校验
uv run --frozen exiaor-eda-mcp eprj3-check --source .\demo --min-pages 1 --validate --report-dir .\check-02
$LASTEXITCODE  # 0
```

退出码 `2` 表示执行错误，`3` 表示检查不完整。保留[目录工程](https://github.com/easyeda/easyeda-eprj3-format)的索引及同级 `sch/` 目录。此项检查只读取 PCB 索引，网络标签存在也不能证明引脚连通。

在工作台「工程与图纸 → 工程检查」可直接选择本地工程。查询编辑器时，在发布包的 `exiaor-eda-mcp` 目录执行下列命令。请将 `12345` 换为[官方 CLI](https://github.com/easyeda/easyeda-client-cli) 返回的在线会话编号。

```powershell
.\exiaor-eda-mcp-cli.exe jlc-sessions
.\exiaor-eda-mcp-cli.exe jlc-inspect --session 12345
```

MCP 对应工具为 `eprj3_check`、`eprj3_review`、`eprj3_edit`、`eprj3_verify`、`eprj3_diff`、`jlceda_cli_sessions` 和 `jlceda_cli_inspect`。详见[图文示例](https://exiaor.onexs.xyz/wiki/#project-check)。

在工作台「工程检查」勾选「隔离复核」，可选 PDF、SVG、PNG、BOM、网表。安装带官方 CLI 的专业版后即可检查已保存的本地文件。命令行示例使用上面创建的示例工程。

```powershell
.\exiaor-eda-mcp-cli.exe eprj3-review --open-local --source .\demo --require-ref TP1
.\exiaor-eda-mcp-cli.exe eprj3-review --open-local --source .\demo --report-dir .\review-01 --export pdf --export png --export svg --export bom --export netlist
```

MCP 调用 `eprj3_review(source, report_dir, formats)`，只复核时可省略后两项。导出必须指定工程外的新目录。请仅使用可信、已授权的本地工程。复核重新建立临时原理图索引，只复制列入清单的图页，不携带 PCB 和工程设置。编辑器会双向同步，所以只在一次性副本上调用原生导出。每次最多 16 页，隐藏窗口任务限时 100 秒，单次图页或原理图的导出合计上限 6 MiB，总计上限 48 MiB。取消时等本次宿主调用返回，核对归属后关闭窗口。

在 `report.html` 中按相对路径核对同名图页。PDF、SVG、PNG 按页生成，BOM CSV 和 JLCEDA 网表按原理图生成。网表的工程 ID 属于副本，只有勾选转入 PCB 的器件才会列入，示例的两个测试点默认均不转入。报告比较器件标识、位号、引脚编号和名称、导线标识及已有导线网络名，不能代替 ERC。图页不完整、位号不明确、导出范围不符或图页被宿主重写时，请查看错误并先运行 `eprj3-check`。

在「诊断并查询会话」检查官方 CLI 和窗口状态。先核对 state 与 message，再按编号选择在线窗口。诊断不会拉起后台或打开工程。

编辑器读取标记为 `data_source=editor`。需要活动页摘要时，先查询目录，再同时传入 `--project-id` 和 `--document-id`。目标不符或中途切页会拒绝读取，不自动切换。磁盘检查标记为 `data_source=disk`，只反映已保存内容。

启用格式校验时，单个文件单独调用官方 CLI。多文件在每批验签后复用一个私有 stdio 进程，逐份检查副本。请核对 `coverage.checked`、`total`、`transport` 和 `reason`。最多检查 64 份，校验预算 90 秒。取消、超限或官方调用未完成时保留已确认结果，返回 `incomplete`。发现源文件变化时丢弃整份结果并重新检查。

</details>

<details>
<summary>项目沿革</summary>

仓库创建于 2026 年 8 月 12 日。赛前已有内部原型及实机验证记录。v0.3.7 新增官方 CLI 接入与 `.eprj3` 目录工程检查，当前 Git 历史从 v0.3.9 合并快照开始。详见[历史版本](https://exiaor.onexs.xyz/wiki/#history)。

</details>

## 开发与构建

### 从源码运行

在 Windows x64 上准备 Python 3.13、uv、Node.js 和 npm。在仓库根目录执行以下命令。连接编辑器需要支持官方 CLI 的嘉立创 EDA 专业版。

```powershell
uv sync --frozen --all-groups
npm ci --prefix extension
npm run typecheck --prefix extension
node extension/run-tests.mjs
uv run --frozen exiaor-eda-mcp ui
```

### 测试与构建

先按[贡献指南](CONTRIBUTING.md)隔离测试配置，再在独立终端准备运行时并测试。发布包生成在 `dist/<版本>/`，已有同版本目录时构建会停止。

```powershell
uv run --frozen python scripts/prepare_python_runtime.py
uv run --frozen python -m pytest -q
uv run --frozen python scripts/release.py build
uv run --frozen python scripts/verify_windows_bundle.py
```

## 安全与隐私

<a id="统计范围与限制"></a>

**启动授权**　首次启动默认勾选，必须手动确认。授权后向 onexs.xyz 发送可关联同一系统的设备摘要、安装标识、系统类别、组件版本和使用、升级事件，保留 90 天。统计不含工程、账号、路径或日志。在「更新中心」撤回后，程序退出，后台和 MCP 连接停用。[统计字段与撤回方式](SECURITY.md#授权与统计)

<a id="问题报告"></a>

**问题反馈**　自动错误报告默认关闭，需另行授权。工作台会先提示可能原因和处理建议。从报错提示或「运行日志」发起反馈，默认附带本次报错日志，可取消。日志列出组件版本、操作条件、失败阶段和复现参考。可粘贴截图，遮挡敏感内容并确认预览后再发送。「发送管理」支持重试和清空队列。[报告范围与保存期限](SECURITY.md#独立问题报告)

<a id="检查与升级"></a>

**界面配色**　点击左侧「EDA 工作台」右边的月亮或太阳图标切换模式。重启或更新后沿用上次选择。

**检查与升级**　保存工程并等待任务结束，点击「更新中心 → 一键更新」。工作台会核验正式版并切换后台。嘉立创 EDA 客户端由官方渠道更新。升级后核对客户端启动路径和 CLI 版本。[版本历史](https://exiaor.onexs.xyz/wiki/#history) · [安全说明](SECURITY.md)

## 开源许可

EXIAOR EDA MCP 采用 [GNU AGPLv3（AGPL-3.0-only）](LICENSE)。依赖和第三方材料保留各自的[原始许可](THIRD_PARTY.md)。

Copyright (c) 2026 OTool contributors
