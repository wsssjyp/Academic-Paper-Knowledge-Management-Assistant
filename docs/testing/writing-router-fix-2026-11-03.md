# 写作 Router 行范围修复与定向验证

日期：2026-11-03。

## 修复

- 原工作区/API 使用 `start_line/end_line`，Router 校验却要求 `start/end`。新增严格的 `TargetRange`，统一输出与 JSON Schema 为 `start_line/end_line`，要求正整数且结束行不小于开始行。
- 兼容读取旧 Router Checkpoint 中完整的 `start/end` 对；始终转换为标准字段。混用两套字段、多余字段、字符串/浮点数/布尔值、零或倒序均拒绝。执行授权流程未修改。
- Prompt 升为 `intent-router-v4`，明确字段、范围和不扩大授权要求。
- 每次校验失败保留有界、脱敏的字段路径和错误码；已知固定校验原因映射为固定标识。未知字段名替换为 `<unknown>`，不记录输入值、原始错误消息、异常上下文或模型原文。
- 下一次模型尝试收到上述诊断。仍最多两次调用；两次失败继续走原 `intent_recovery`，不降级执行或绕过权限。成功重试也保留首次失败诊断。

## 验证

```powershell
python -B -m pytest -p no:cacheprovider backend/tests/test_intent_writing_range.py backend/tests/test_intent_primary_normalization.py backend/tests/test_intent_router.py backend/tests/test_intent_repair.py -q
```

结果：**73 passed，10.22 秒，0 失败、0 跳过**。覆盖标准范围、旧范围反序列化、非法范围、复制真实工作区范围、一次纠错成功、两次失败事件、敏感值及未知字段名脱敏，以及已有意图归一化、图恢复、角色、来源和禁止动作回归。相关业务文件 `git diff --check` 通过。

真实模型最小复测：

```powershell
python -B deploy/followup-evaluation/writing_router_probe.py
```

复用原失败写作请求的目标及范围，仅执行只读 Router，不创建应用 Run、数据库记录、沙箱或候选。模型 `deepseek-v4-flash`，**一次调用通过**：`revise_text`、writer 角色、无澄清、`main.tex` 第1–4行保持不变，search/compile 禁止动作保留。耗时8438毫秒，已知用量7230 token，金额未知。证据：[真实调用结果](writing-router-fix-2026-11-03-live.json)。

## 限度与记录纠正

本轮未启动或重启容器、未部署应用、未迁移或清理数据；未重跑候选生成→接受→编译全链路。不以只读 Router 通过替代完整写作交付验收。

原失败没有字段级错误和模型原文，不能追溯证明行范围不一致是当时两次失败的唯一原因；本轮修复了确定存在的契约缺陷，并证明相同目标/范围在当前真实 Router 调用中通过。

此前最小回归报告将失败描述为“授权关口前”不准确：原 `writing.json` 存在 `authorization_resume`，其返回值是 `waiting_for_input/intent_recovery`，应按授权恢复后失败理解。本轮不覆盖原证据或旧分数；此处记录纠正，阶段状态不变。
