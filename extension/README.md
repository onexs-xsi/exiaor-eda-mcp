# EXIAOR 官方 CLI 适配器

此目录提供工作台和后台使用的 TypeScript 图纸操作。入口为 `src/cli-host.ts`。命令只接受已登记的动作和结构化参数，由本机后台调用固定的适配器。进入图纸操作前确认工作台授权、官方客户端、窗口、工程、图页和标签身份。

从项目根目录执行以下命令。

```powershell
npm ci --prefix extension
npm run typecheck --prefix extension
npm run build --prefix extension
node extension/run-tests.mjs
```

测试命令会启动各组独立的 Node 进程，使用模拟的编辑器接口验证图纸、库、选择、并发和写入回读。只检查入口时可使用 `node extension/test-cli-host.mjs`。

默认构建将脚本写入本目录的 `dist/cli-host.js`，输出字节数和 SHA-256。源码服务与 Windows 包通过 `build-cli.mjs` 取得相同字节。脚本只供本机服务调用。入口不建立网络连接，不接收外部脚本文本。未确认写入请先查任务、备份和官方编辑器现场。

自有代码采用 AGPL-3.0-only。第三方哈希库保留原许可证。
