export function normalizeScheduleTags(tags: string[] = []): string[] {
  return [...new Set(tags.map(tag => tag.trim()).filter(Boolean))];
}

export function validateScheduleTags(tags: string[]): string | null {
  if (tags.length > 10) return "最多添加 10 个标签";
  if (tags.some(tag => tag.length > 32)) return "每个标签最多 32 个字符";
  if (tags.some(tag => /[\x00-\x1f\x7f]/.test(tag))) return "标签不能包含控制字符";
  return null;
}

/** Fixed palette: fully literal Tailwind classes are scanned in both clients. */
const TAG_BACKGROUNDS = [
  "bg-blue-500/10 dark:bg-blue-400/15",
  "bg-emerald-500/10 dark:bg-emerald-400/15",
  "bg-amber-500/10 dark:bg-amber-400/15",
  "bg-violet-500/10 dark:bg-violet-400/15",
  "bg-rose-500/10 dark:bg-rose-400/15",
  "bg-cyan-500/10 dark:bg-cyan-400/15",
];

export function scheduleTagBackground(tags: string[] = [], scene = "work"): string {
  // Custom labels override the two built-in scene colors; locale-independent sort.
  const first = normalizeScheduleTags(tags).filter(tag => !["工作", "生活", "work", "life"].includes(tag)).sort()[0];
  if (!first) return scene === "life" ? TAG_BACKGROUNDS[1] : TAG_BACKGROUNDS[0];
  return tagHashBackground(first);
}

function tagHashBackground(tag: string): string {
  let hash = 2166136261;
  for (const char of tag) hash = Math.imul(hash ^ char.codePointAt(0)!, 16777619);
  return TAG_BACKGROUNDS[(hash >>> 0) % TAG_BACKGROUNDS.length];
}

/** 每个标签 chip 自己的背景色：工作/生活用固定色，自定义标签按名字稳定 hash。 */
export function scheduleTagColor(tag: string): string {
  const normalized = tag.trim();
  if (["生活", "life"].includes(normalized)) return TAG_BACKGROUNDS[1];
  if (["工作", "work"].includes(normalized)) return TAG_BACKGROUNDS[0];
  return tagHashBackground(normalized);
}

export function scheduleSceneLabel(scene = "work"): string {
  return scene === "work" ? "工作" : scene === "life" ? "生活" : scene;
}

export function scheduleLabels(job: { scene?: string; tags?: string[] }): string[] {
  return normalizeScheduleTags([scheduleSceneLabel(job.scene || "work"), ...(job.tags ?? [])]);
}

/** Built-in scene keys cannot collide with arbitrary custom tag names. OR matching. */
export function filterScheduleTags<T extends { scene?: string; tags?: string[] }>(jobs: T[], selected: string[]): T[] {
  if (!selected.length) return jobs;
  return jobs.filter(job => selected.some(key => key === `scene:${job.scene || "work"}` ||
    normalizeScheduleTags(job.tags).some(tag => key === `tag:${tag}`)));
}

export function filterPausedSchedules<T extends { status?: string }>(jobs: T[], showPaused: boolean): T[] {
  return showPaused ? jobs : jobs.filter(job => job.status !== "paused");
}
