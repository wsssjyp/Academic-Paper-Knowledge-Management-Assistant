# 本机工作区资源恢复与 Runtime 修复部署

## 现象与原因

数据库清理修复后，编译研究任务仍在准备工作区时中断，提示
`Execution stopped; workspace commands will not be replayed`。

检查确认本机运行镜像没有包含提交 `bf541ac` 的 Runtime 修复：准备失败时
再次取消正在退出的 holder，导致原始异常被替换为取消状态。
最初的资源错误是草稿引用的四个内容寻址二进制资源在容器目录中缺失，
而文件仍保存在仓库根目录下的本机 `workspace_storage/projects` 中。

## 本机修复

- 按已授权任务固定草稿清单，核对 `eg1.jpg`、`cbam1.png`、
  `KaiTi/SIMKAI.TTF`、`SimSun/SIMSUN.TTC` 的 SHA-256 与字节数。
- 备份到私密目录后，仅向原容器持久卷的同用户、同项目 assets 目录补入
  缺失的四个文件，原有文件未覆盖，数据库及草稿内容未修改。
- 基于前次数据库清理修复镜像，将已提交源码中的 `_prepare_workspace`
  和 `_invoke_graph` 两个方法部署到专用镜像。其他后端功能和 MCP 契约未切换。
- 本机 `runtime.yml` 引用 `paper-assistant-backend:workspace-ready-20261025`；
  原配置和资源备份保存在 `D:/private/paper-sandbox-enable-20261017-212352/`。

## 验证与边界

- 部署镜像的两项离线验证通过：用户级开关分别开启/关闭时，准备失败保留
  原始 HTTP 错误，解锁与连接关闭按顺序完成，holder 与 stack 均释放。
- 容器内四个资源重新读取并通过哈希和大小校验。
- 真实 PostgreSQL Store 下，失败任务所固定的草稿修订已成功生成工作区快照。
- 未自动重放失败或中断 Run，未执行模型、编译或其他沙箱命令。
  完整编译仍待新任务验证，不据此改变阶段验收状态。
