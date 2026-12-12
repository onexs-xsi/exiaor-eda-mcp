# 第三方材料

## 官方 EDA 类型签名

- 来源：`@jlceda/pro-api-types`，版本 `0.4.30`。
- 发布者：JLCEDA。
- 用途：TypeScript 编译期类型，以及由本项目 Python 生成器提取的公共 API 签名索引。
- 许可证：Apache-2.0。
- 随 Python 包分发的许可证位于 `src/exiaor_eda_mcp/data/licenses/pro-api-types-Apache-2.0.txt`。
- 本项目只提取公共签名并重新组织为索引；未复制官方注释中的示例。

## 软件依赖

### 插件运行时哈希

- `@noble/hashes` 2.5.0，作者 Paul Miller，MIT 许可证。
- 只捆绑 SHA-256 和所需字节辅助函数，用于运行更新的内容校验；不构成发布者数字签名。
- 上游地址：https://github.com/paulmillr/noble-hashes 。实际依赖固定在 `extension/package-lock.json`。
- `.eext` 随包保留 `licenses/noble-hashes-MIT.txt`，内容来自安装依赖的原始 LICENSE。

Python 依赖的实际版本记录在 `uv.lock`，插件开发依赖记录在 `extension/package-lock.json`。各依赖保留自身许可证；本项目的 AGPL-3.0-only 不改变它们的授权条款。

插件包不捆绑 Node、TypeScript 或官方类型运行库。Python wheel 依赖由包管理器安装。Windows 发行包在 licenses 目录保留依赖许可，PySide6 和 Shiboken6 使用可替换的动态库。Qt 源码及对应组件可从 https://download.qt.io/official_releases/ 获取。
# 内置执行解释器

Windows 发布包随附 CPython 3.15.2 x64 官方 embeddable distribution。来源：https://www.python.org/ftp/python/3.15.2/python-3.15.2-embed-amd64.zip 。上游 PSF 与所含组件许可证保留在 `python/LICENSE.txt`，官方 ZIP 的 SHA-256 固定为 `d012f3aa29cf07436dae8aea1fec0fd195c2612a0b059b1f915ae0afb9ad1f62`，逐文件核验见 `python/runtime-manifest.json`。EXIAOR 自有 worker 与 SDK 属于本项目，不属于上游 CPython 发行内容。
