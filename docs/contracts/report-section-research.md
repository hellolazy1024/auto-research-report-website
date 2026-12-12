# 报告章节深研的支持边界（#235）

当前执行 v1 的请求摘要（`server/src/research_workbench/engine_protocol.py`）只绑定 query、days、generationConfig 和 expiresAt；`ResearchStore.enqueue` 也不接受固定报告/章节上下文。报告引用目前只由普通 Agent turn 消费，不能据此声称深研会阅读该来源。

按 #235 允许的降级方案，目录和结构化正文中的“基于此节再做深度研究”均禁用，并在按钮旁说明“暂不支持携带报告章节来源；可先使用‘就这节提问’”。点击不会创建本地确认卡、调用 research-drafts/confirm 或消耗研究次数。普通新研究和携带固定章节引用的普通提问继续可用。

这次没有实现完整派生协议。恢复入口前，须先为草稿、确认哈希、持久化、授权重验和引擎输入建立一致的 reportId/reportVersion/jsonPointer 契约，明确来源失效行为及上下文大小限制；不能只把章节标题填入 query。
