# 过期会话清理

`purge_assistant_history` 按会话最后活动时间筛选，默认仅统计数量。用 `--days 天数` 指定期限，或由运维配置 `MBOSS_ASSISTANT_RETENTION_DAYS`。确认预览后加 `--apply` 分批删除过期会话及所属问答。独立提交的反馈继续走维护队列。没有预设期限和自动调度。
