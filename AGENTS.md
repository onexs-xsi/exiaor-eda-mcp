# EXIAOR EDA MCP 开发约定

本目录是独立项目。先阅读 [README](README.md)、[贡献指南](CONTRIBUTING.md)和[安全说明](SECURITY.md)。自有代码采用 AGPL-3.0-only，保留第三方材料的原始许可。依据公开 API 和可复现的观察独立实现功能。

## 开发与验证

- Python 包、后台和原生工作台位于 `src/exiaor_eda_mcp/`。官方 CLI 的 TypeScript 适配器位于 `extension/`。实验部署入口位于 `experiments/board_lab/`。使用锁文件安装构建和测试依赖。
- 首次检出先运行 `uv sync --frozen --all-groups` 和 `npm ci --prefix extension`。执行 `npm run typecheck --prefix extension`、`npm run build --prefix extension`、`node extension/test-build.mjs` 和 `node extension/test-cli-host.mjs`。运行 `uv run --frozen python scripts/prepare_python_runtime.py` 准备解释器后再运行 Python 测试。
- 自动化测试使用独立 `EXIAOR_EDA_MCP_DATA_DIR`，设置 `EXIAOR_UPDATE_CHECK=0` 和 `EXIAOR_TELEMETRY=0`。覆盖未授权、明确同意、拒绝、关闭和撤回路径。禁止在用户配置中自动写入同意。
- 未确认授权前不得生成机器码、发送统计或启用工作台、后台、MCP 和编辑器连接。撤回后停止后续上报与服务。只发送已披露的字段。统计和自动报告禁止取用诊断日志和业务参数。手动反馈仅可附带本次报错的脱敏诊断，须允许取消、预览并逐次确认。
- 编辑器写入仅面向用户明确指定的会话、工程及文档。写入前核对当前指纹、坐标单位、身份和备份，写入后从宿主读回。结果未知时先查回执。

## 发布边界

- 新生成的产品组件使用同一三段版本号，已发布版本不可覆盖。运行 `uv run --frozen python scripts/release.py build` 统一生成 `dist/<版本>/`。核对适配器摘要、工作台和后台版本。不得手改生成清单或摘要。
- `reports/`、`lab_runtime/` 和 `dist/` 留在本地，提交前检查 Git 索引。不提交本机凭据、发布密钥、工程样本、调试证据、缓存或生成包。
