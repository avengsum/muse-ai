import asyncio
import json

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import select

from ..auth import CurrentUser, get_current_user
from ..database import SessionLocal
from ..models import UserSettings, WrappedReport
from ..schemas import WrappedGenerateRequest, WrappedReportResponse
from ..wrapped_renderer import render_wrapped_card_png
from ..wrapped_service import (
    generate_wrapped_for_user,
    get_gmail_connection_status,
    get_latest_wrapped_for_user,
    report_to_response,
)

router = APIRouter()


@router.get("/api/wrapped/latest", response_model=WrappedReportResponse)
def read_latest_wrapped(
    response: Response,
    current_user: CurrentUser = Depends(get_current_user),
):
    response.headers["Cache-Control"] = "no-store"
    with SessionLocal() as database:
        return get_latest_wrapped_for_user(database, current_user.id)


@router.get("/api/wrapped/reports", response_model=list[WrappedReportResponse])
def list_wrapped_reports(
    response: Response,
    current_user: CurrentUser = Depends(get_current_user),
):
    response.headers["Cache-Control"] = "no-store"
    with SessionLocal() as database:
        gmail_ok, _, _ = get_gmail_connection_status(database, current_user.id)
        rows = database.scalars(
            select(WrappedReport)
            .where(WrappedReport.user_id == current_user.id, WrappedReport.status == "ready")
            .order_by(WrappedReport.created_at.desc())
            .limit(12)
        ).all()
        return [report_to_response(row, gmail_connected=gmail_ok) for row in rows]


@router.post("/api/wrapped/generate", response_model=WrappedReportResponse)
async def generate_wrapped(
    payload: WrappedGenerateRequest | None = None,
    current_user: CurrentUser = Depends(get_current_user),
):
    req = payload or WrappedGenerateRequest()
    return await generate_wrapped_for_user(
        current_user.id,
        period=req.period,
        timezone_name=req.timezone,
        force=req.force,
    )


@router.get("/api/wrapped/reports/{report_id}/cards/{card_index}/image")
async def get_wrapped_card_image(
    report_id: str,
    card_index: int,
    format: str = "story",
    blur: bool = False,
    current_user: CurrentUser = Depends(get_current_user),
):
    fmt = format.strip().lower()
    if fmt not in {"story", "x"}:
        raise HTTPException(status_code=422, detail="Format must be 'story' or 'x'")

    with SessionLocal() as database:
        report = database.get(WrappedReport, report_id)
        if report is None or report.user_id != current_user.id:
            raise HTTPException(status_code=404, detail="Wrapped report not found")
        try:
            cards = json.loads(report.cards_json or "[]")
        except json.JSONDecodeError:
            cards = []
        if not isinstance(cards, list) or card_index < 0 or card_index >= len(cards):
            raise HTTPException(status_code=404, detail="Wrapped card not found")
        settings = database.get(UserSettings, current_user.id)
        agent_name = (settings.agent_name if settings and settings.agent_name else "Cooper").strip()
        period_label = report.period_label
        card = cards[card_index]

    png_bytes = await asyncio.to_thread(
        render_wrapped_card_png,
        card,
        period_label=period_label,
        agent_name=agent_name,
        fmt=fmt,
        blur=blur,
    )
    return Response(
        content=png_bytes,
        media_type="image/png",
        headers={"Cache-Control": "no-store"},
    )
