# 独立真实验收

本目录只操作 `paper-followup-evaluation-20261102` 项目；API 为 127.0.0.1:28880，控制服务为 28890，数据库为 followup_acceptance。普通应用不部署、不迁移、不切换目录。

`launch.py --prepare-only` 仅生成 Compose；启动前需要显式提供精确供应商与模型能力配置。测试凭据仅在子进程环境传入，不写入编排或证据。Docker Desktop 的实际可执行文件和独立 Compose 插件路径可通过 FOLLOWUP_DOCKER/FOLLOWUP_COMPOSE 覆盖。

验收脚本：

- probe.py synthetic：原六类固定输入各三次。必须保留失败、暂停和运行超时；专业任务要求明确 goal_completed、审核接受和最终交付。
- corpus.py：下载固定版本六论文，冻结 PDF SHA256、9查询及6专业任务。
- probe.py papers：仅通过生产上传/解析/标签/索引链路入库；--ingest-only 不计为专业交付。
- probe.py retrieval-service：真实混合检索服务，明确不等同于 MCP/Agent 验收。
- budget_postgres_probe.py：真实 PG 事务、并发预留及结算，不代表 HTTP 续行验收。
- budget_http_probe.py：额度停止及显式续行，Checkpoint 应从会话 state 接口获取。
- sandbox_probe.py：独立用户中文编译、权限、SSE、产物及回收。
- foundation_probe.py / restart_probe.py：真实记忆、上下文整理回读及重启持久性。
- writing_chain_probe.py：写作授权、模型候选、明确接受和确定性编译。遇到未知写结果不得自动重放。

新输出独占创建；已有运行证据不能覆盖。generated-compose.json 是本机生成文件，不作为普通部署配置。失败的辅助脚本尝试和恢复运行需分别列明，不能只保留最终通过结果。
