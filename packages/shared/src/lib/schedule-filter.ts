/** Literal, case-insensitive frontend search; never mutates source tasks. */
export function filterScheduleJobs<T extends { name: string; prompt?: string }>(jobs: T[], query: string): T[] {
  const keyword = query.trim().toLocaleLowerCase();
  if (!keyword) return jobs;
  return jobs.filter(job => [job.name, job.prompt ?? ""].some(value => value.toLocaleLowerCase().includes(keyword)));
}
