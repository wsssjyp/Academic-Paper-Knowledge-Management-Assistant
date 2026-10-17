# Phase 24 真实隔离验收（2026-10-17）

结论：**未通过整体验收，不启用应用沙箱，不登记阶段完成。**

后续用户明确授权执行真实验收。本轮仅使用新建的隔离数据库、用户、项目、工作区及沙箱；未迁移、清理或切换原应用数据。阶段 18–23 的状态及结论保持不变。

## 环境与证据范围

- Docker Desktop 29.7.2 / WSL2 Linux 6.18.54.1，PostgreSQL 16.15。
- OpenSandbox Server/SDK 1.1.1、execd 1.1.0、egress 1.1.7。
- 隔离 PostgreSQL：`127.0.0.1:15424/phase24_acceptance`；API：`127.0.0.1:18024`；页面：`127.0.0.1:13024`。
- 独立 Linux 根：`/srv/paper-phase23-acceptance-phase24`；后端、MCP、控制服务使用同一绝对路径。
- 实际执行镜像 ID：`sha256:3923c55b5c3b742579d0612d74be9d455c47b917291a773c21a2828c1f679105`。
- 实例读取真实 cgroup：`memory.max=1073741824`、`cpu.max=100000 100000`，证明 1 GiB / 1 CPU。
- 私有配置文件位于系统临时目录；本报告不包含 API Key、模型密钥或会话凭据。

## 已通过的真实检查

| 范围 | 结果与证据 |
|---|---|
| PostgreSQL | 8 项通过：实际增量迁移、用户绑定唯一性及持久恢复、独立进程竞争三类 advisory lock、派发幂等、并发 claim 上限 2、lease fencing、未知写操作不重放、父取消、真实 PostgresStore 记忆 CAS/恢复/用户隔离。各测试使用 UUID schema 并清理。 |
| 编译与资源 | 1 CPU / 1 GiB 下真实中文 XeLaTeX + BibTeX + PNG 编译；PDF 18,636 bytes。Poppler 渲染及实际文字抽取确认中文、图片和参考文献可读。不是学校模板验收。 |
| 文件权限 | 真实 Shell 的项目只读保护、跨项目访问拒绝、符号链接绕过拒绝；不同用户实例及共享文件隔离。 |
| 生命周期 | 真实每 60 秒续约到 660 秒；跨 Run/项目复用同实例、共享持久文件保留、后台进程清理；Store 连接关闭重开后绑定保留、状态轮询不刷新活动。 |
| 子任务与 fencing | 真实持久子任务 token 验证、自身输出写入、兄弟输出拒绝、过期 token 拒绝；回收后旧 generation 的代理拒绝执行，文件在新实例保留。 |
| 取消未知结果 | 真实执行中取消 SDK 调用，操作记录为 unknown，后续命令拒绝；实例销毁后没有迟到写入，不重发原命令。 |
| HTTP | 真实注册、退出、登录、项目隔离、共享上传/下载/列表/重命名/删除、CAS 409、跨用户 404、项目指令显式确认 422/过期版本 409/不可变发布均通过；prepare 和 recycle 实际成功。 |
| 模型与历史 | 真实模型中文问答、SSE 终态、Checkpoint 消息刷新、跨用户历史拒绝；真实只读子任务完成，父模型读取并审阅结果。原验收断言误用 succeeded，已修正为 completed，并对保留的真实响应/事件/历史进行审核；没有重跑模型或篡改原失败报告。 |
| 浏览器 | Edge + Playwright，真实 API、无拦截：共享文件、指令预览、取消及确认发布、刷新恢复、删除及 recycle，1 项通过。冷启动后编辑器约 6.8 秒可用，见后文限制。 |

真实 15 分钟空闲回收通过，实际等待 905.126 秒；SDK 报告共 16 项 passed，清理 confirmed=true。报告总体为 partial，因为网络中断演练另行执行且恢复仍有部署错误，不能将 SDK 单项通过提升为整体通过。

## 故障演练：未全部通过

控制服务容器暂停 30 秒，真实 SDK 调用超时，持久操作标记 unknown 且拒绝后续执行，确认未自动重放。未知实例随后通过真实 DELETE 销毁。

创建替代实例时，Docker Desktop 返回 `Bind for 127.0.0.1:40021 failed: port is already allocated`，因此**整项断网恢复演练未通过**。真实服务日志记录创建失败并完成 sidecar/volume 清理；操作者再次确认具体 sandbox ID 为 404 后，按精确用户和 operation ID 显式解除预留，保留协调证据。没有依据空列表直接清空未知预留。

持久标记文件仅为 `started`，没有重复 started 或迟到 late。该观察支持不重放和销毁隔离，不代替替代实例成功创建的证据。

## 未解决问题

### P1：应用确定性编译被新授权校验拒绝

用户点击编译按钮创建的 Run `f97e77fe-27d7-4e33-8097-940951e6d6af` 最终 failed，错误为 `403: Approved workspace task required`。

`CompilationService.execute` 仅构造 `task_authorized=True` 上下文，未建立 `WorkspaceTaskAuthorization` 持久记录；`PersistentSandboxManager._authorize` 实时查询批准记录后拒绝。真实数据库 LEFT JOIN 确认该编译 Run 没有授权记录。离线替身未覆盖这条接线差异。

后续修复必须将用户确定性编译请求绑定到固定草稿、主文件和持久授权，继续保留服务端实时授权及 Run 守卫；不能通过删除校验或仅信任上下文布尔值修复。

本项失败使应用编译产物、编译 Run SSE 重连、latest PDF 刷新恢复的整条链路未能完成验收。

### P2：预热与草稿首次读取仍有锁耦合

真实浏览器中其他项目读取约 1.4 秒完成，但 draft 请求在 prepare 完成后约 6.8 秒才返回。首次默认 5 秒断言失败，给予真实启动等待后功能通过。尚不能声称冷预热完全不阻塞草稿加载；应补故障/慢预热情况下的非阻塞回归。

### P2：Docker Desktop 端口冲突后的完整恢复待复验

失败预留按设计占用容量且拒绝自动重建，显式协调能释放。仍需排查端口分配/释放冲突，并再次验证断连后替代实例与新任务的完整恢复。

## 本轮修复与定向验证

- 增加 `SANDBOX_DOCKER_DESKTOP=true`：execd 映射只绑定 `127.0.0.1`，控制容器通过 `host.docker.internal` 代理；Linux 默认仍使用私有桥接地址。实际修复 Desktop 无法绑定 VM bridge IP 的创建错误。
- 后端传输改用 `shlex.join` 的命令字符串，兼容 execd 1.1.0；原生 argv 请求曾返回 400。保持固定 Python runner、base64 payload 和 uid/gid 1000。
- Landlock 增加 `/var/lib/texmf`、`/var/cache/fontconfig` 专用只读范围，解决真实 `xelatex.fmt` 不可读；未放开通用 `/var` 访问或写入。
- 旧项目 prepare 对 SandboxBusy 返回 423，对 SandboxUnavailable 返回 503。
- 相关沙箱离线回归 52 passed；控制服务配置/备份回归 6 passed。浏览器真实测试 1 passed；TypeScript `tsc --noEmit` 通过。
- 已按项目限定修复轮次停止扩大自动修复，保留上述 P1/P2，阶段继续进行中。

## 证据文件

- `D:/private/phase24-app-full-run5.json`：应用按钮 403 和其余真实 HTTP 检查。
- `D:/private/phase24-app-chat.json`：原始真实模型响应、事件、历史和子任务；保留原失败断言。
- `D:/private/phase24-app-chat-audit.json`：原始响应 SHA-256 与状态断言修正审核。
- `D:/private/phase24-sdk-preview.pdf`、`phase24-sdk-preview.png`：实际编译 PDF 及 Poppler 渲染。
- `D:/private/phase24-live-run2.png`、`phase24-live-browser-run2/`：真实浏览器截图与结果。
- `D:/private/phase24-transport-run2.json`、`phase24-failed-create-coordination-2.json`：断网结果及具体失败创建的 404 协调证据。
- `D:/private/phase24-sdk-final.json`：16 项真实检查和 905.126 秒空闲回收、最终清理证据；原件位于 Linux 根下 `evidence/phase24-real-run4.json`。

收尾时 `app.user_sandboxes` 的 9 个测试绑定均为 absent，Docker 未留下执行沙箱或 egress 实例。已停止本次隔离 API/MCP/Redis/Qdrant、Postgres、控制服务及测试页面进程；保留镜像、测试容器数据、目录和报告用于复查。原应用容器和数据未改变。

本轮不运行应用数据迁移、目录切换或学校模板验收。整体未通过前，普通部署保留 `SANDBOX_USER_ENABLED=false`。
