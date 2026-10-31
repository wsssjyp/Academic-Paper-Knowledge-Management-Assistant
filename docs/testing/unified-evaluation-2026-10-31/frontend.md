# 前端独立回归

日期：2026-10-31（Asia/Shanghai）。

TypeScript --noEmit --incremental false 退出码 0。最终 Edge 批次：42 个唯一用例，42 通过、0 失败、0 flaky、0 跳过；重试次数为 0。

| 文件 | 唯一用例 | 通过 | 失败 | 跳过 |
|---|---:|---:|---:|---:|
| context-management.spec.ts | 9 | 9 | 0 | 0 |
| intent-recognition.spec.ts | 4 | 4 | 0 | 0 |
| phase23-chat.spec.ts | 2 | 2 | 0 | 0 |
| phase23-draft.spec.ts | 9 | 9 | 0 | 0 |
| phase26-memory.spec.ts | 11 | 11 | 0 | 0 |
| research-process.spec.ts | 7 | 7 | 0 | 0 |

Playwright 报告时长 219155.392 ms；最终批次外层耗时 220.484 秒。原 web 源码前后哈希一致：True。

隔离方式：复制当前 web 源码到本次独立目录，复用已安装依赖；独立 Next 端口 28580，reuseExistingServer=false，API 代理指向无服务的本地端口 1。用例中的 API 全部由夹具响应，不接触普通应用。

保留了两次前置编排错误：grepInvert 类型错误，以及 Windows shell 对 Unicode 转义绝对路径的处理错误。两次均发生在用例执行前；定向修正独立配置后仅运行最终一个浏览器批次，不把编排错误算成功用例，也不重跑失败断言。

排除 memory 的一个诊断截图导出用例，因其会写到仓库级 .taste-skill；其余指定文件按现有断言执行。截图和失败 trace 保存在 frontend-artifacts；这些结果仅证明模拟 API 下的交互，不代表真实模型/数据库/MCP/编译全链路或完整视觉验收。

完整命令、版本和源码哈希：frontend-metadata.json；原始浏览器结果：frontend-playwright.json；逐用例结果：frontend-summary.json；TS/最终浏览器日志：frontend-tsc.log、frontend-playwright-final.log。

独立 Next 服务已退出，28580 无监听。限域清理临时副本的命令被工具自动审查以 `blocked by policy` 拒绝，整条命令未执行；副本 frontend-app 及其指向原 web/node_modules 的 Junction 仍保留，未换方式绕过。清理限制和精确路径见 frontend-cleanup.json，结果与复制截图已独立保留。
