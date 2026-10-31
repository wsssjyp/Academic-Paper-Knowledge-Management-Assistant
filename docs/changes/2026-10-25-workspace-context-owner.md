# 工作区异步上下文所有者修复

报错：`Token ... workspace_user_locks ... was created in a different Context`。

原因：`user_execution_lock` 使用 ContextVar token 标识可重入的用户锁。旧任务级沙箱分支在 LangGraph 工具节点中进入 AsyncExitStack，却由图调用外层退出，两个异步 Context 不同；持久沙箱原有的专用 owner 任务未覆盖该分支。

调整：

- 任务级和持久沙箱统一由一个 owner 任务进入、保持并退出全部工作区上下文。
- LangGraph 节点仅绑定执行上下文引用，不跨 Context 重置 owner 的 token。
- 移除外层直接关闭工作区栈的路径，保证锁和沙箱 token 在原创建任务内重置。
- 准备失败时等待 owner 完成清理，不再取消正在退出的锁；仅在调用方取消时向 owner 发送一次取消信号，避免掩盖原始异常。

验证：`python -m pytest tests/test_phase24_subtasks.py tests/test_phase22_runtime.py tests/test_workspace_preparation.py -q`，**45 passed**。

回归使用实际 `user_execution_lock` 实现与隔离数据库传输，验证不同 LangGraph 节点可共享受控执行视图、进入/退出为同一任务、锁释放且父上下文不残留锁标记。两种沙箱模式均覆盖正常退出、准备失败、准备中取消和 owner 撤销。未创建真实沙箱、重放失败命令或修改应用数据；阶段验收状态不变。
