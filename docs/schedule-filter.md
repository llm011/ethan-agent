# 定时任务页搜索

Web 与 Desktop 在页面顶部提供搜索框，输入即在前端按任务名称或完整任务内容做字面子串过滤，忽略大小写及首尾空白，不发送额外搜索请求。

保留工作/生活等分类切换，分类计数同步关键词；搜索期间展示当前分类所有日期的匹配任务（含暂停、远期折叠任务），避免默认「今天」窗口隐藏结果。时间轴与列表使用相同过滤数据，顶部显示当前分类匹配数；无结果时明确提示，点击清除恢复原日期视图。

不筛选右侧的历史执行对话记录，也不修改任务或执行状态。

实现：`packages/shared/src/lib/schedule-filter.ts` 的 `filterScheduleJobs()`；Web `web/components/schedule-view.tsx` 与 Desktop `desktop/src/components/schedule-view.tsx` 均复用它。数据仍来自已认证的 `/api/schedule` 列表；搜索不提供额外权限或后端全文检索。
