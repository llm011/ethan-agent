/** 定时会话与定时任务列表之间的匹配/定位工具（Web 与 Desktop 共用）。 */

export interface ScheduleSessionJobLike {
  id: string;
  name: string;
  session_id?: string;
}

/** 仅剥离旧版 `[定时] ` 前缀，保留用户重命名后的标题。 */
export function scheduleSessionTitle(title: string): string {
  return title.startsWith("[定时]") ? title.slice("[定时]".length).trimStart() : title;
}

/**
 * 按可靠性顺序把定时会话关联回对应任务：
 * 1. session_id（最可靠，任务执行与该会话一一对应）；
 * 2. 标题里的任务 id；
 * 3. 标题里的任务名称。
 */
export function findScheduleJob<T extends ScheduleSessionJobLike>(
  schedules: T[],
  sessionId: string | null | undefined,
  title: string,
): T | undefined {
  if (sessionId) {
    const bySession = schedules.find(job => job.session_id === sessionId);
    if (bySession) return bySession;
  }
  const key = scheduleSessionTitle(title).trim();
  if (!key) return undefined;
  return schedules.find(job => job.id === key) ?? schedules.find(job => job.name === key);
}

/** 定时任务列表页的定位链接（列表页读取 `?job=` 并高亮对应任务）。 */
export function scheduleJobLink(jobId: string): string {
  return `/schedule?job=${encodeURIComponent(jobId)}`;
}
