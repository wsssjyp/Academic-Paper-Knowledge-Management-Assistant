# 统一评测：真实沙箱与确定性编译

开始：2026-11-02T16:33:39.964963+08:00
结束：2026-11-02T16:34:09.055225+08:00

结果：passed

本轮为真实 HTTP/PostgreSQL/Redis/OpenSandbox/TeX，无模型调用或接口替身。
编译从首次授权入队到完成交付耗时：12906.0 ms。
下表耗时仅计检查动作自身，整链路编译耗时以上述 compilation_wall_ms 为准。

| 检查 | 结果 | 耗时 ms |
|---|---|---:|
| isolated_api_readiness | passed | 546.0 |
| project_cross_user_denied | passed | 32.0 |
| user_sandbox_enabled | passed | 93.0 |
| real_sandbox_prepare | passed | 11594.0 |
| same_manifest_reuses_logical_id_and_generation | passed | 235.0 |
| compilation_requires_explicit_confirmation | passed | 31.0 |
| confirmed_compilation_admission | passed | 219.0 |
| compilation_idempotency | passed | 78.0 |
| real_application_chinese_compile | passed | 0.0 |
| persisted_sse_terminal_and_exact_cursor_replay | passed | 63.0 |
| compile_run_cross_user_denied | passed | 31.0 |
| real_pdf_download | passed | 47.0 |
| source_zip_matches_pinned_revision | passed | 16.0 |
| pdf_artifact_cross_user_denied | passed | 0.0 |
| latest_pdf_refresh_stable | passed | 94.0 |
| persisted_compile_completed_event | passed | 0.0 |
| own_user_sandbox_recycle | passed | 1625.0 |
| own_user_sandbox_after_recycle | passed | 31.0 |

未测：真实15分钟空闲回收、破坏性故障、API重启、模型驱动写作编译及学校模板。
仅使用本次新注册用户、项目、独立卷；未接受正文、未修改普通应用数据。原始事件、回执和失败原因见 sandbox-results.json。
