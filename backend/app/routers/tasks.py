import json
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import delete, select

from ..auth import CurrentUser, get_current_user
from ..conversation_service import ensure_conversation_access
from ..database import SessionLocal
from ..heartbeat_service import (
    create_standing_instruction,
    ensure_user_heartbeat_setup,
    instruction_to_response,
    run_heartbeat_for_user,
    state_to_response,
)
from ..inngest_service import queue_task_event, send_heartbeat_user_event
from ..message_artifacts import schedule_artifact
from ..models import (
    AgentRun,
    BrowserRun,
    HeartbeatState,
    Message,
    MessageArtifact,
    Notification,
    ProactiveFeedItem,
    ScheduledTask,
    StandingInstruction,
    TaskMetadata,
    TaskRun,
    TaskSchedule,
    UserMemory,
    UserSettings,
)
from ..schedule_service import calculate_next_run_at
from ..schemas import (
    HeartbeatSettingsResponse,
    HeartbeatSettingsUpdate,
    NotificationResponse,
    ProactiveFeedItemResponse,
    ScheduleConfirmationCreate,
    SettingsResponse,
    SettingsUpdate,
    StandingInstructionCreate,
    StandingInstructionResponse,
    StandingInstructionUpdate,
    TaskCreate,
    TaskResponse,
    TaskRunResponse,
    UserMemoryResponse,
)
from ..task_runtime import apply_task_schedule, create_task_run_record, make_task_response, make_task_run_response, parse_task_input, schedule_text_from_rule, task_schedule_rule
from datetime import date
from ..model_config import _create_client_for_provider, _get_model_name_for_provider


router = APIRouter()


@router.get("/api/tasks", response_model=list[TaskResponse])
def get_tasks(current_user: CurrentUser = Depends(get_current_user)):
    with SessionLocal() as database:
        tasks = database.scalars(
            select(ScheduledTask)
            .where(ScheduledTask.user_id == current_user.id)
            .order_by(ScheduledTask.updated_at.desc())
        ).all()
        return [make_task_response(database, task) for task in tasks]


@router.get("/api/tasks/{task_id}", response_model=TaskResponse)
def get_task(task_id: int, current_user: CurrentUser = Depends(get_current_user)):
    with SessionLocal() as database:
        task = database.get(ScheduledTask, task_id)

        if task is None or task.user_id != current_user.id:
            raise HTTPException(status_code=404, detail="Task not found")

        return make_task_response(database, task)


@router.post("/api/tasks", response_model=TaskResponse, status_code=201)
def create_task(payload: TaskCreate, current_user: CurrentUser = Depends(get_current_user)):
    values = parse_task_input(payload)

    with SessionLocal() as database:
        task = ScheduledTask(
            user_id=current_user.id,
            title=values["title"],
            schedule=values["schedule_text"],
            runs=0,
            active=True,
        )
        database.add(task)
        database.flush()
        schedule = TaskSchedule(task_id=task.id, prompt=values["prompt"])
        apply_task_schedule(schedule, values)
        database.add(schedule)
        database.commit()
        database.refresh(task)
        response = make_task_response(database, task)

    queue_task_event(task.id)
    return response


@router.post("/api/tasks/confirm", response_model=TaskResponse, status_code=201)
def confirm_schedule(
    payload: ScheduleConfirmationCreate,
    current_user: CurrentUser = Depends(get_current_user),
):
    confirmation = payload.confirmation
    rule = confirmation.get("scheduleRule")
    task_payload = confirmation.get("taskPayload")

    if not isinstance(rule, dict) or not isinstance(task_payload, dict):
        raise HTTPException(status_code=422, detail="Schedule confirmation is invalid")

    schedule_text = schedule_text_from_rule(rule)
    prompt = str(
        task_payload.get("browserTask")
        or task_payload.get("task")
        or task_payload.get("prompt")
        or confirmation.get("originalPrompt")
        or ""
    ).strip()
    execution_mode = "browser" if task_payload.get("browserTask") else "assistant"
    delivery = str(confirmation.get("delivery") or "chat").strip().lower()
    values = parse_task_input(
        TaskCreate(
            title=str(confirmation.get("title") or "Scheduled Cooper AI task"),
            schedule=schedule_text,
            prompt=prompt,
            timezone=str(confirmation.get("timezone") or "UTC"),
            execution_mode=execution_mode,
        )
    )

    with SessionLocal() as database:
        artifact = None

        if payload.source_message_id is not None:
            message = database.get(Message, payload.source_message_id)

            if message is None:
                raise HTTPException(status_code=404, detail="Schedule confirmation not found")

            conversation = ensure_conversation_access(
                database,
                message.conversation_id,
                current_user.id,
            )
            artifact = database.get(MessageArtifact, message.id)

            if conversation is None or artifact is None:
                raise HTTPException(status_code=404, detail="Schedule confirmation not found")

            artifact_data = schedule_artifact(database, message.id) or {}
            existing_task_id = artifact_data.get("scheduledTaskId")

            if artifact.status == "confirmed" and existing_task_id:
                existing_task = database.get(ScheduledTask, int(existing_task_id))

                if existing_task and existing_task.user_id == current_user.id:
                    return make_task_response(database, existing_task)

            if artifact.status != "pending":
                raise HTTPException(status_code=409, detail="This schedule is no longer pending")

        task = ScheduledTask(
            user_id=current_user.id,
            title=values["title"],
            schedule=values["schedule_text"],
            runs=0,
            active=True,
        )
        database.add(task)
        database.flush()
        schedule = TaskSchedule(task_id=task.id, prompt=values["prompt"])
        apply_task_schedule(schedule, values)
        database.add(schedule)
        database.add(
            TaskMetadata(
                task_id=task.id,
                delivery=delivery[:30] or "chat",
                payload_json=json.dumps(task_payload),
                source_message_id=payload.source_message_id,
            )
        )

        if artifact:
            artifact_data = schedule_artifact(database, artifact.message_id) or confirmation
            artifact_data["scheduledTaskId"] = task.id
            artifact.data_json = json.dumps(artifact_data)
            artifact.status = "confirmed"
            artifact.updated_at = datetime.now(UTC)
            status_note = f"\n\n✅ Scheduled: {task.title} ({task.schedule})."
            if status_note.strip() not in (message.text or ""):
                message.text = f"{(message.text or '').strip()}{status_note}".strip()

        database.commit()
        database.refresh(task)
        response = make_task_response(database, task)

    queue_task_event(task.id)
    return response


@router.put("/api/tasks/{task_id}", response_model=TaskResponse)
def update_task(
    task_id: int,
    payload: TaskCreate,
    current_user: CurrentUser = Depends(get_current_user),
):
    values = parse_task_input(payload)

    with SessionLocal() as database:
        task = database.get(ScheduledTask, task_id)

        if task is None or task.user_id != current_user.id:
            raise HTTPException(status_code=404, detail="Task not found")

        schedule = database.get(TaskSchedule, task.id)

        if schedule is None:
            schedule = TaskSchedule(task_id=task.id, prompt=values["prompt"])
            database.add(schedule)

        task.title = values["title"]
        task.schedule = values["schedule_text"]
        task.updated_at = datetime.now(UTC)
        apply_task_schedule(schedule, values)
        database.commit()
        database.refresh(task)
        response = make_task_response(database, task)

    queue_task_event(task.id)
    return response


@router.patch("/api/tasks/{task_id}/toggle", response_model=TaskResponse)
def toggle_task(task_id: int, current_user: CurrentUser = Depends(get_current_user)):
    with SessionLocal() as database:
        task = database.get(ScheduledTask, task_id)

        if task is None or task.user_id != current_user.id:
            raise HTTPException(status_code=404, detail="Task not found")

        task.active = not task.active
        task.updated_at = datetime.now(UTC)
        schedule = database.get(TaskSchedule, task.id)

        if task.active and schedule:
            schedule.next_run_at = calculate_next_run_at(
                task_schedule_rule(schedule),
                schedule.timezone,
            )

        database.commit()
        database.refresh(task)
        response = make_task_response(database, task)

    if task.active:
        queue_task_event(task.id)

    return response


@router.post("/api/tasks/{task_id}/run", response_model=TaskRunResponse, status_code=202)
def run_task(
    task_id: int,
    current_user: CurrentUser = Depends(get_current_user),
):
    with SessionLocal() as database:
        task = database.get(ScheduledTask, task_id)

        if task is None or task.user_id != current_user.id:
            raise HTTPException(status_code=404, detail="Task not found")

        active_run = database.scalar(
            select(TaskRun)
            .where(
                TaskRun.task_id == task.id,
                TaskRun.status.in_(["pending", "running"]),
            )
            .limit(1)
        )

        if active_run:
            return make_task_run_response(database, active_run)

        task_run = create_task_run_record(database, task)
        response = make_task_run_response(database, task_run)

    queue_task_event(
        task_id,
        run_now=True,
        task_run_id=task_run.id,
    )
    return response


@router.get("/api/tasks/{task_id}/runs", response_model=list[TaskRunResponse])
def get_task_runs(task_id: int, current_user: CurrentUser = Depends(get_current_user)):
    with SessionLocal() as database:
        task = database.get(ScheduledTask, task_id)

        if task is None or task.user_id != current_user.id:
            raise HTTPException(status_code=404, detail="Task not found")

        runs = database.scalars(
            select(TaskRun)
            .where(TaskRun.task_id == task_id)
            .order_by(TaskRun.created_at.desc(), TaskRun.id.desc())
        ).all()
        return [make_task_run_response(database, task_run) for task_run in runs]


@router.get("/api/tasks/{task_id}/runs/{run_id}", response_model=TaskRunResponse)
def get_task_run(task_id: int, run_id: int, current_user: CurrentUser = Depends(get_current_user)):
    with SessionLocal() as database:
        task_run = database.get(TaskRun, run_id)

        if (
            task_run is None
            or task_run.task_id != task_id
            or task_run.user_id != current_user.id
        ):
            raise HTTPException(status_code=404, detail="Task run not found")

        return make_task_run_response(database, task_run)


@router.delete("/api/tasks/{task_id}")
def delete_task(task_id: int, current_user: CurrentUser = Depends(get_current_user)):
    with SessionLocal() as database:
        task = database.get(ScheduledTask, task_id)

        if task is None or task.user_id != current_user.id:
            raise HTTPException(status_code=404, detail="Task not found")

        database.execute(delete(TaskRun).where(TaskRun.task_id == task_id))
        database.execute(delete(BrowserRun).where(BrowserRun.task_id == task_id))
        metadata = database.get(TaskMetadata, task_id)
        schedule = database.get(TaskSchedule, task_id)

        if metadata:
            database.delete(metadata)

        if schedule:
            database.delete(schedule)

        database.delete(task)
        database.commit()
        return {"success": True}


def get_user_settings(database, user_id: str):
    settings = database.get(UserSettings, user_id)

    if settings is None:
        settings = UserSettings(user_id=user_id)
        database.add(settings)
        database.commit()
        database.refresh(settings)

    return settings


@router.get("/api/settings", response_model=SettingsResponse)
def read_settings(current_user: CurrentUser = Depends(get_current_user)):
    with SessionLocal() as database:
        settings = get_user_settings(database, current_user.id)
        return SettingsResponse(
            agent_name=settings.agent_name,
            accent_color=settings.accent_color,
            notifications_enabled=settings.notifications_enabled,
            avatar_id=getattr(settings, "avatar_id", None) or "orbit",
        )


@router.put("/api/settings", response_model=SettingsResponse)
def save_settings(
    payload: SettingsUpdate,
    current_user: CurrentUser = Depends(get_current_user),
):
    agent_name = payload.agent_name.strip()
    accent_color = payload.accent_color.strip().upper()
    avatar_id = (payload.avatar_id or "orbit").strip().lower()[:40] or "orbit"

    if not agent_name or len(agent_name) > 30:
        raise HTTPException(status_code=422, detail="Agent name must be 1 to 30 characters")

    if len(accent_color) != 7 or not accent_color.startswith("#"):
        raise HTTPException(status_code=422, detail="Accent color must be a hex color")

    try:
        int(accent_color[1:], 16)
    except ValueError as error:
        raise HTTPException(status_code=422, detail="Accent color must be a hex color") from error

    if not all(ch.isalnum() or ch in "_-" for ch in avatar_id):
        raise HTTPException(status_code=422, detail="Invalid avatar selection")

    with SessionLocal() as database:
        settings = get_user_settings(database, current_user.id)
        settings.agent_name = agent_name
        settings.accent_color = accent_color
        settings.avatar_id = avatar_id
        settings.notifications_enabled = payload.notifications_enabled
        settings.updated_at = datetime.now(UTC)
        database.commit()
        return SettingsResponse(
            agent_name=settings.agent_name,
            accent_color=settings.accent_color,
            notifications_enabled=settings.notifications_enabled,
            avatar_id=settings.avatar_id,
        )


@router.get("/api/user/memories", response_model=list[UserMemoryResponse])
def get_user_memories(current_user: CurrentUser = Depends(get_current_user)):
    with SessionLocal() as database:
        memories = database.scalars(
            select(UserMemory)
            .where(
                UserMemory.user_id == current_user.id,
                UserMemory.is_active.is_(True),
            )
            .order_by(UserMemory.category, UserMemory.created_at.desc())
        ).all()
        return [
            UserMemoryResponse(id=memory.id, category=memory.category, fact=memory.fact)
            for memory in memories
        ]


@router.delete("/api/user/memories/{memory_id}")
def delete_user_memory(
    memory_id: int,
    current_user: CurrentUser = Depends(get_current_user),
):
    with SessionLocal() as database:
        memory = database.get(UserMemory, memory_id)
        if memory and memory.user_id == current_user.id:
            memory.is_active = False
            database.commit()
        return {"status": "success"}


@router.get("/api/notifications", response_model=list[NotificationResponse])
def get_notifications(current_user: CurrentUser = Depends(get_current_user)):
    with SessionLocal() as database:
        return database.scalars(
            select(Notification)
            .where(Notification.user_id == current_user.id)
            .order_by(Notification.created_at.desc(), Notification.id.desc())
            .limit(100)
        ).all()


@router.patch("/api/notifications/{notification_id}/read", response_model=NotificationResponse)
def mark_notification_read(
    notification_id: int,
    current_user: CurrentUser = Depends(get_current_user),
):
    with SessionLocal() as database:
        notification = database.get(Notification, notification_id)

        if notification is None or notification.user_id != current_user.id:
            raise HTTPException(status_code=404, detail="Notification not found")

        notification.read = True
        database.commit()
        database.refresh(notification)
        return notification


@router.delete("/api/notifications/{notification_id}")
def delete_notification(
    notification_id: int,
    current_user: CurrentUser = Depends(get_current_user),
):
    with SessionLocal() as database:
        notification = database.get(Notification, notification_id)
        if notification is None or notification.user_id != current_user.id:
            raise HTTPException(status_code=404, detail="Notification not found")
        database.delete(notification)
        database.commit()
        return {"success": True}


@router.delete("/api/notifications")
def clear_notifications(current_user: CurrentUser = Depends(get_current_user)):
    with SessionLocal() as database:
        database.execute(
            delete(Notification).where(Notification.user_id == current_user.id)
        )
        database.commit()
        return {"success": True}


FALLBACK_IDEAS = [
    {
        "id": "1",
        "icon": "🏆",
        "title": "Build your AI competition entry",
        "description": "Research the rules and create your submission, demo script, and deadline checklist.",
        "prompt": "Help me research an AI competition and create my submission, demo script, and deadline checklist.",
    },
    {
        "id": "2",
        "icon": "🗂️",
        "title": "Create a money-making apps leaderboard",
        "description": "Track app names, links, categories, and reported earnings in one place.",
        "prompt": "Help me create a leaderboard of money-making apps with names, links, categories, and reported earnings.",
    },
    {
        "id": "3",
        "icon": "📹",
        "title": "Turn your app build into a Shorts series",
        "description": "Create episode ideas, video hooks, and shoot-ready scripts.",
        "prompt": "Turn my app-building journey into a Shorts series with episode ideas, hooks, and shoot-ready scripts.",
    },
    {
        "id": "4",
        "icon": "🚀",
        "title": "Build your launch post and assets",
        "description": "Generate launch copy, headlines, screenshots, and community responses.",
        "prompt": "Help me build a launch post with copy, headlines, screenshot ideas, and community responses.",
    },
]

_daily_ideas_cache: dict[str, list[dict]] = {}

DAILY_IDEAS_PROMPT = """
Generate 4 creative, high-value, actionable task ideas that a user can run today in Cooper AI (an autonomous personal assistant with live web browsing, Python data/chart sandbox, Gmail/Calendar/Notion/GitHub workspace tools, and Swiggy food ordering).

Return ONLY valid JSON in this exact format:
{
  "ideas": [
    {
      "id": "idea-1",
      "icon": "⚡",
      "title": "Short catchy title (max 45 chars)",
      "description": "One-sentence explanation of what the assistant will do.",
      "prompt": "Detailed first-person instruction to send to the assistant."
    }
  ]
}
Rules:
- Return exactly 4 ideas.
- Use a single relevant emoji for "icon".
""".strip()


@router.get("/api/ideas/daily")
async def get_daily_ideas(
    force: bool = False,
    current_user: CurrentUser = Depends(get_current_user),
):
    today_key = date.today().isoformat()
    if not force and today_key in _daily_ideas_cache:
        return _daily_ideas_cache[today_key]

    client = None
    try:
        client = _create_client_for_provider("groq")
        model_name = _get_model_name_for_provider("groq")
        response = await client.chat.completions.create(
            model=model_name,
            messages=[
                {"role": "system", "content": DAILY_IDEAS_PROMPT},
                {"role": "user", "content": f"Generate 4 fresh ideas for {today_key}."},
            ],
            response_format={"type": "json_object"},
            temperature=0.7,
            max_tokens=700,
        )
        raw_content = (response.choices[0].message.content or "{}").strip()
        if raw_content.startswith("```"):
            raw_content = raw_content.split("\n", 1)[-1].rsplit("```", 1)[0].strip()

        parsed = json.loads(raw_content)
        raw_list = parsed.get("ideas") if isinstance(parsed, dict) else parsed
        if not isinstance(raw_list, list) or len(raw_list) < 4:
            return FALLBACK_IDEAS

        cleaned_ideas = []
        for idx, item in enumerate(raw_list[:4], start=1):
            if not isinstance(item, dict):
                return FALLBACK_IDEAS
            title = str(item.get("title") or "").strip()
            description = str(item.get("description") or "").strip()
            prompt = str(item.get("prompt") or "").strip()
            icon = str(item.get("icon") or "✨").strip()
            if not (title and description and prompt):
                return FALLBACK_IDEAS
            cleaned_ideas.append(
                {
                    "id": str(item.get("id") or f"daily-{today_key}-{idx}"),
                    "icon": icon[:4],
                    "title": title[:80],
                    "description": description[:180],
                    "prompt": prompt[:400],
                }
            )

        _daily_ideas_cache.clear()
        _daily_ideas_cache[today_key] = cleaned_ideas
        return cleaned_ideas
    except Exception:
        return FALLBACK_IDEAS
    finally:
        if client is not None:
            await client.close()


@router.get("/api/standing-instructions", response_model=list[StandingInstructionResponse])
def get_standing_instructions(current_user: CurrentUser = Depends(get_current_user)):
    with SessionLocal() as database:
        ensure_user_heartbeat_setup(database, current_user.id)
        rows = database.scalars(
            select(StandingInstruction)
            .where(StandingInstruction.user_id == current_user.id)
            .order_by(StandingInstruction.is_default.desc(), StandingInstruction.created_at.desc())
        ).all()
        return [instruction_to_response(r) for r in rows]


@router.post("/api/standing-instructions", response_model=StandingInstructionResponse, status_code=201)
def add_standing_instruction(
    payload: StandingInstructionCreate,
    current_user: CurrentUser = Depends(get_current_user),
):
    with SessionLocal() as database:
        try:
            row = create_standing_instruction(
                database,
                current_user.id,
                title=payload.title,
                instruction=payload.instruction,
                sources=payload.sources,
                rule_config=payload.rule_config,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return instruction_to_response(row)


@router.patch("/api/standing-instructions/{instruction_id}", response_model=StandingInstructionResponse)
def patch_standing_instruction(
    instruction_id: int,
    payload: StandingInstructionUpdate,
    current_user: CurrentUser = Depends(get_current_user),
):
    with SessionLocal() as database:
        row = database.get(StandingInstruction, instruction_id)
        if row is None or row.user_id != current_user.id:
            raise HTTPException(status_code=404, detail="Standing instruction not found")
        if payload.title is not None:
            row.title = payload.title.strip()[:140]
        if payload.instruction is not None:
            row.instruction = payload.instruction.strip()
        if payload.sources is not None:
            row.sources_json = json.dumps(payload.sources)
        if payload.rule_config is not None:
            row.rule_config_json = json.dumps(payload.rule_config)
        if payload.is_active is not None:
            row.is_active = bool(payload.is_active)
        database.commit()
        database.refresh(row)
        return instruction_to_response(row)


@router.delete("/api/standing-instructions/{instruction_id}")
def remove_standing_instruction(
    instruction_id: int,
    current_user: CurrentUser = Depends(get_current_user),
):
    with SessionLocal() as database:
        row = database.get(StandingInstruction, instruction_id)
        if row is None or row.user_id != current_user.id:
            raise HTTPException(status_code=404, detail="Standing instruction not found")
        if row.is_default:
            raise HTTPException(status_code=400, detail="Default rules can be paused instead of deleted")
        database.delete(row)
        database.commit()
        return {"success": True}


@router.get("/api/heartbeat/settings", response_model=HeartbeatSettingsResponse)
def get_heartbeat_settings(current_user: CurrentUser = Depends(get_current_user)):
    with SessionLocal() as database:
        state = ensure_user_heartbeat_setup(database, current_user.id)
        return state_to_response(state)


@router.put("/api/heartbeat/settings", response_model=HeartbeatSettingsResponse)
def update_heartbeat_settings(
    payload: HeartbeatSettingsUpdate,
    current_user: CurrentUser = Depends(get_current_user),
):
    with SessionLocal() as database:
        state = ensure_user_heartbeat_setup(database, current_user.id)
        if payload.enabled is not None:
            state.enabled = bool(payload.enabled)
        if payload.interval_minutes is not None:
            state.interval_minutes = max(15, min(1440, int(payload.interval_minutes)))
        if payload.quiet_start_hour is not None:
            state.quiet_start_hour = max(0, min(23, int(payload.quiet_start_hour)))
        if payload.quiet_end_hour is not None:
            state.quiet_end_hour = max(0, min(23, int(payload.quiet_end_hour)))
        if payload.digest_hour is not None:
            state.digest_hour = max(0, min(23, int(payload.digest_hour)))
        if payload.timezone is not None and payload.timezone.strip():
            state.timezone = payload.timezone.strip()[:60]
        database.commit()
        database.refresh(state)
        return state_to_response(state)


@router.post("/api/heartbeat/run-now")
async def trigger_heartbeat_now(
    inngest: bool = False,
    current_user: CurrentUser = Depends(get_current_user),
):
    if inngest:
        res = await send_heartbeat_user_event(current_user.id, force_firecrawl=True)
        if res is not None:
            return {"status": "queued_inngest"}
    return await run_heartbeat_for_user(current_user.id, force_firecrawl=True)


@router.get("/api/feed/activity")
def get_feed_activity(current_user: CurrentUser = Depends(get_current_user)):
    cutoff = datetime.now(UTC) - timedelta(minutes=15)
    with SessionLocal() as database:
        agent_runs = database.scalars(
            select(AgentRun)
            .where(
                AgentRun.user_id == current_user.id,
                AgentRun.status.in_(["queued", "running"]),
                AgentRun.created_at >= cutoff,
            )
            .order_by(AgentRun.created_at.desc())
            .limit(10)
        ).all()
        task_rows = database.execute(
            select(TaskRun, ScheduledTask.title)
            .join(ScheduledTask, TaskRun.task_id == ScheduledTask.id)
            .where(
                TaskRun.user_id == current_user.id,
                TaskRun.status.in_(["pending", "running"]),
                TaskRun.created_at >= cutoff,
            )
            .order_by(TaskRun.created_at.desc())
            .limit(10)
        ).all()
        return {
            "running": [
                {
                    "id": f"agent-{r.id}",
                    "kind": "chat",
                    "title": (r.prompt or "Working on your request").strip()[:90],
                    "status": r.status,
                    "conversation_id": r.conversation_id,
                }
                for r in agent_runs
            ]
            + [
                {
                    "id": f"task-{tr.id}",
                    "kind": "task",
                    "title": title,
                    "status": tr.status,
                    "task_id": tr.task_id,
                }
                for tr, title in task_rows
            ]
        }


@router.get("/api/feed/proactive", response_model=list[ProactiveFeedItemResponse])
def get_proactive_feed(current_user: CurrentUser = Depends(get_current_user)):
    with SessionLocal() as database:
        ensure_user_heartbeat_setup(database, current_user.id)
        return database.scalars(
            select(ProactiveFeedItem)
            .where(ProactiveFeedItem.user_id == current_user.id)
            .order_by(ProactiveFeedItem.created_at.desc(), ProactiveFeedItem.id.desc())
            .limit(40)
        ).all()


@router.post("/api/feed/proactive/{item_id}/read", response_model=ProactiveFeedItemResponse)
def mark_proactive_feed_read(
    item_id: int,
    current_user: CurrentUser = Depends(get_current_user),
):
    with SessionLocal() as database:
        item = database.get(ProactiveFeedItem, item_id)
        if item is None or item.user_id != current_user.id:
            raise HTTPException(status_code=404, detail="Feed item not found")
        item.is_read = True
        database.commit()
        database.refresh(item)
        return item


@router.delete("/api/feed/proactive/{item_id}")
def delete_proactive_feed_item(
    item_id: int,
    current_user: CurrentUser = Depends(get_current_user),
):
    with SessionLocal() as database:
        item = database.get(ProactiveFeedItem, item_id)
        if item is None or item.user_id != current_user.id:
            raise HTTPException(status_code=404, detail="Feed item not found")
        database.delete(item)
        database.commit()
        return {"success": True}