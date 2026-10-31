# 编译传输超时、诊断丢失及执行镜像依赖修复

## 真实失败证据

Run `6957acc3-bd5e-4ab8-96c4-cbe2c7c9031f` 的编译处理器在约 90.1 秒时超时，
工具回执为 error，但错误字符串为空、输出为空。持久沙箱操作记录只有
`aupload_files / unknown`，编译器未启动，不能据静态章节解析警告判断源码错误。

原实现将约 30 MB 图片和字体再次通过 32 KiB 分块命令上传，即使资源已存在于
本次任务的固定只读快照中，也会产生约千次远程调用。随后完成守卫拒绝有
未知操作的 Run，恢复逻辑却优先尝试完成图，导致后台反复报错。

## 修改

- 用户级沙箱的编译资源直接在隔离环境内从固定 formal 视图复制，逐文件验证
  SHA-256；正文仍由指定快照/候选上传。来源和写目录继续受现有 Landlock 范围限制。
- 准备、执行阶段均保留诊断；未决操作输出明确的阶段及异常类型，并提供持久日志
  与完整源码 ZIP。Governance 保留编译异常携带的产物，超时错误不再为空字符串。
- 编译工具整体期限改为 210 秒，其中准备与执行内层期限 150 秒，单条命令仍最多
  60 秒。未知结果禁止自动重放，任务级 600 秒累计预算不变。
- 普通完成及恢复路径先检查未决沙箱操作，再尝试完成；有未决操作则合法转为
  interrupted 并释放会话活动标记，保留操作记录，不自动续跑或清除未知结果。
- 执行镜像补齐 TeX 包和字体，并增加构建期依赖检查；运行时不安装包。
  原镜像首先缺少 `biblatex.sty`，补齐后发现 `newtxtext` 还依赖 `binhex.tex`，
  后者由 [Debian texlive-plain-generic](https://packages.debian.org/bookworm/all/texlive-plain-generic/filelist) 提供。

## 验证

- 编译传输、编译工具、Runtime 恢复、目标绑定及状态机定向回归：221 passed。
  随后异常措辞微调，新增传输回归单独复跑 7 passed。
- 一项旧 Runtime 克隆测试将不可赋属性的 object 替身修正为 SimpleNamespace，
  不改变生产 Runtime 克隆逻辑。
- 固定草稿第 5 修订的只读副本，使用真实离线 runner、uid 1000、断网、cap-drop ALL、
  no-new-privileges、1 CPU / 1 GiB，完整 XeLaTeX/Biber/latexmk 编译退出码 0。
- 编译与容器启动合计 44.28 秒，生成 9 页 PDF，1,237,977 bytes，SHA-256：
  `c9c99040cfe9a97a2e875804de8013091c7d2077652979067edf0b8156507f33`。
- 论文正文、图片和字体未修改。证据及产物在私密目录
  `D:/private/paper-sandbox-enable-20261017-212352/compile-transport-probe-20261025/`。

## 本机部署与边界

- 后端/MCP 使用 `paper-assistant-backend:compile-transport-20261025`。
- 私密配置显式指定 `SANDBOX_IMAGE=paper-assistant-sandbox:compile-ready-20261025`，
  继续沿用原持久卷、overlay 和启动脚本；配置变更前已备份。
- 原受影响 Run 已通过既有事务入口转为 interrupted，会话不再被活动标记占用；
  其未知上传记录、Checkpoint 和历史保留，未重放原命令。
- 本次成功编译是独立隔离 Docker runner 验证，未经过新的模型审批 Run 和完整
  OpenSandbox SDK 端到端链路；不冒充应用全链路、学校格式或阶段验收通过。
