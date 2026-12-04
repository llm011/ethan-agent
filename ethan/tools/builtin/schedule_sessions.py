"""Select isolated execution sessions without changing the task-creation chat."""
from ethan.memory.session_classification import is_scheduled_session


def matching_schedule_job(scheduler, job_id: str, firing_kwargs: dict | None):
    """Resolve a firing's job, not a replacement that happens to reuse its ID.

    New registrations have a generation preserved by modify_kwargs/rotation.
    Persisted legacy jobs use execution parameters (not the rotating session ID
    or editable display title) until they are registered again.
    """
    job = scheduler._scheduler.get_job(job_id)
    if not job or firing_kwargs is None:
        return job
    current = job.kwargs or {}
    generation = firing_kwargs.get("schedule_generation")
    current_generation = current.get("schedule_generation")
    if generation or current_generation:
        return job if generation and generation == current_generation else None
    defaults = {"user_id": "", "prompt": "", "channel": "web", "channel_context": "{}"}
    return job if all(
        firing_kwargs.get(key, default) == current.get(key, default)
        for key, default in defaults.items()
    ) else None


async def ensure_schedule_session(store, session_id: str, model: str, title: str,
                                  job_id: str = "", firing_kwargs: dict | None = None):
    scheduler = None
    if job_id:
        from ethan.scheduler.cron import get_scheduler
        scheduler = get_scheduler()
        # One-shot jobs may already be removed; a replaced job is unrelated.
        job = matching_schedule_job(scheduler, job_id, firing_kwargs)
        if job:
            session_id = (job.kwargs or {}).get("session_id") or session_id
        else:
            scheduler = None
    existing = await store.load(session_id) if session_id else None
    if existing and is_scheduled_session(existing):
        if existing.source != "schedule":
            await store.update_source(existing.id, "schedule")
            existing.source = "schedule"
        return existing

    execution_title = f"[定时] {title or '未命名任务'}"
    if session_id and not existing:
        session = await store.create_with_id(session_id, model, source="schedule", title=execution_title)
    else:
        session = await store.create(model, source="schedule", title=execution_title)
    if scheduler:
        try:
            # Creation awaited DB I/O: recheck in case replacement occurred meanwhile.
            if matching_schedule_job(scheduler, job_id, firing_kwargs):
                if not scheduler.modify_kwargs(job_id, session_id=session.id):
                    raise RuntimeError(f"Could not bind schedule session for {job_id}")
        except Exception:
            await store.delete(session.id)
            raise
    return session
