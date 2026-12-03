"""Summary generation / retrieval, action items, grounded chat, exports, jobs."""
import json

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db
from app.helpers import get_owned_meeting
from app.models import (ActionItem, Export, Job, MeetingChat, Summary, Transcript,
                        TranscriptSegment, User)
from app.resilience import (IdempotencyConflict, backoff_delay,
                            check_idempotency, fingerprint_for, get_cache,
                            invalidate_meeting_cache, limiter, save_idempotency)
from app.schemas import (ActionItemOut, ChatRequest, ChatResponse, ExportOut,
                         ExportRequest, SummaryOut)
from app.security import get_current_user
from app.services import exports as export_service
from app.services import summary_provider
from app.services.jobs import _persist_summary, _segments_for, enqueue_job
from app.services.qa import answer_question
from app.utils import audio_path

router = APIRouter(tags=["ai"])


def _latest_transcript(db: Session, meeting_id: str):
    return (db.query(Transcript).filter(Transcript.meeting_id == meeting_id)
            .order_by(Transcript.version.desc()).first())


def _summary_out(db: Session, meeting, summary: Summary) -> SummaryOut:
    items = db.query(ActionItem).filter(ActionItem.meeting_id == meeting.id).all()
    return SummaryOut(
        id=summary.id, provider=summary.provider, model_name=summary.model_name,
        overview=summary.overview,
        key_points=json.loads(summary.key_points_json or "[]"),
        decisions=json.loads(summary.decisions_json or "[]"),
        action_items=[ActionItemOut(id=a.id, task=a.task, owner_text=a.owner_text,
                                    due_date=a.due_date, status=a.status,
                                    evidence_segment_ids=json.loads(a.evidence_segment_ids_json or "[]"))
                      for a in items],
        unresolved_questions=json.loads(summary.unresolved_questions_json or "[]"),
        follow_up_email=summary.follow_up_email)


def _summary_dict(summary: Summary, action_items: list[ActionItem]) -> dict:
    return {"overview": summary.overview,
            "key_points": json.loads(summary.key_points_json or "[]"),
            "decisions": json.loads(summary.decisions_json or "[]"),
            "action_items": [{"task": a.task, "owner_text": a.owner_text, "due_date": a.due_date}
                             for a in action_items],
            "unresolved_questions": json.loads(summary.unresolved_questions_json or "[]")}


@router.post("/meetings/{meeting_id}/summary/generate", response_model=SummaryOut)
def generate_summary(meeting_id: str, request: Request, db: Session = Depends(get_db),
                     user: User = Depends(get_current_user)):
    m = get_owned_meeting(meeting_id, db, user)
    tr = _latest_transcript(db, m.id)
    if not tr:
        raise HTTPException(status_code=404, detail="No transcript yet — import one or transcribe audio first")
    # TRACEN Topic 14: same transcript re-summarized with the same key
    # replays the original summary instead of regenerating (and replacing) it.
    fp = fingerprint_for(meeting_id, tr.id, tr.version)
    try:
        replay = check_idempotency(request, db, user.id, "summary:generate", fp,
                                   settings.idempotency_ttl_hours)
    except IdempotencyConflict as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if replay is not None:
        return JSONResponse(status_code=replay[0], content=replay[1])
    segments = _segments_for(db, tr)
    data = summary_provider.summarize(m.id, segments, tr.full_text)
    summary = _persist_summary(db, m, data)
    m.status = "completed"
    db.commit()
    invalidate_meeting_cache(m.id)
    out = _summary_out(db, m, summary)
    save_idempotency(request, db, user.id, "summary:generate", fp, 200,
                     out.model_dump(mode="json"), settings.idempotency_ttl_hours)
    return out


@router.get("/meetings/{meeting_id}/summary", response_model=SummaryOut)
def get_summary(meeting_id: str, db: Session = Depends(get_db),
                user: User = Depends(get_current_user)):
    m = get_owned_meeting(meeting_id, db, user)
    # TRACEN Topic 2: cached read with TTL; generate/invalidate on write.
    cache_key = f"meeting:{m.id}:summary:{user.id}"
    cached = get_cache().get(cache_key)
    if cached is not None:
        return cached
    summary = (db.query(Summary).filter(Summary.meeting_id == m.id)
               .order_by(Summary.created_at.desc()).first())
    if not summary:
        raise HTTPException(status_code=404, detail="No summary yet — generate one first")
    out = _summary_out(db, m, summary)
    get_cache().set(cache_key, out.model_dump(mode="json"), settings.cache_ttl_seconds)
    return out


@router.get("/meetings/{meeting_id}/action-items", response_model=list[ActionItemOut])
def get_action_items(meeting_id: str, db: Session = Depends(get_db),
                     user: User = Depends(get_current_user)):
    m = get_owned_meeting(meeting_id, db, user)
    # TRACEN Topic 2: cached read with TTL; generate/invalidate on write.
    cache_key = f"meeting:{m.id}:action-items:{user.id}"
    cached = get_cache().get(cache_key)
    if cached is not None:
        return cached
    items = db.query(ActionItem).filter(ActionItem.meeting_id == m.id).all()
    out = [ActionItemOut(id=a.id, task=a.task, owner_text=a.owner_text, due_date=a.due_date,
                         status=a.status,
                         evidence_segment_ids=json.loads(a.evidence_segment_ids_json or "[]"))
           for a in items]
    get_cache().set(cache_key, [a.model_dump(mode="json") for a in out],
                    settings.cache_ttl_seconds)
    return out


@router.post("/meetings/{meeting_id}/chat", response_model=ChatResponse)
@limiter.limit(lambda: settings.rate_limit_chat)
def chat(meeting_id: str, payload: ChatRequest, request: Request, db: Session = Depends(get_db),
         user: User = Depends(get_current_user)):
    m = get_owned_meeting(meeting_id, db, user)
    tr = _latest_transcript(db, m.id)
    if not tr:
        raise HTTPException(status_code=404, detail="No transcript yet")
    segments = _segments_for(db, tr)
    result = answer_question(payload.question, segments)
    db.add(MeetingChat(meeting_id=m.id, user_id=user.id, question=payload.question,
                       answer=result["answer"],
                       evidence_segment_ids_json=json.dumps(result["evidence_segment_ids"])))
    db.commit()
    from app.schemas import SegmentOut
    evidence = [SegmentOut(id=e["id"], start_seconds=e["start_seconds"],
                           end_seconds=e["end_seconds"], text=e["text"], segment_index=0)
                for e in result["evidence"]]
    return ChatResponse(answer=result["answer"], evidence_segment_ids=result["evidence_segment_ids"],
                        evidence=evidence)


@router.post("/meetings/{meeting_id}/exports", response_model=ExportOut, status_code=201)
def create_export(meeting_id: str, payload: ExportRequest, request: Request,
                  db: Session = Depends(get_db),
                  user: User = Depends(get_current_user)):
    m = get_owned_meeting(meeting_id, db, user)
    tr = _latest_transcript(db, m.id)
    summary = (db.query(Summary).filter(Summary.meeting_id == m.id)
               .order_by(Summary.created_at.desc()).first())
    # TRACEN Topic 14: same export re-requested with the same key replays
    # the original export instead of building (and storing) a duplicate.
    fp = fingerprint_for(meeting_id, payload.format, tr.id if tr else None,
                         tr.version if tr else None, summary.id if summary else None)
    try:
        replay = check_idempotency(request, db, user.id, "export:create", fp,
                                   settings.idempotency_ttl_hours)
    except IdempotencyConflict as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if replay is not None:
        return JSONResponse(status_code=replay[0], content=replay[1])
    segments = _segments_for(db, tr) if tr else []
    items = db.query(ActionItem).filter(ActionItem.meeting_id == m.id).all()
    summary_dict = _summary_dict(summary, items) if summary else None
    key, _ = export_service.build_export(
        m, tr.full_text if tr else "", segments, summary_dict, payload.format)
    exp = Export(meeting_id=m.id, format=payload.format, storage_key=key, status="ready")
    db.add(exp)
    db.commit()
    db.refresh(exp)
    out = ExportOut(id=exp.id, meeting_id=m.id, format=exp.format, status=exp.status,
                    download_url=f"/api/v1/exports/{exp.id}")
    save_idempotency(request, db, user.id, "export:create", fp, 201,
                     out.model_dump(mode="json"), settings.idempotency_ttl_hours)
    return out


@router.get("/exports/{export_id}")
def download_export(export_id: str, db: Session = Depends(get_db),
                    user: User = Depends(get_current_user)):
    exp = db.query(Export).filter(Export.id == export_id).first()
    if not exp:
        raise HTTPException(status_code=404, detail="Export not found")
    get_owned_meeting(exp.meeting_id, db, user)  # ownership check
    media = {"txt": "text/plain", "json": "application/json", "pdf": "application/pdf"}.get(exp.format, "application/octet-stream")
    return FileResponse(audio_path(exp.storage_key), media_type=media,
                        filename=f"meetscribe-export-{exp.id}.{exp.format}")


@router.get("/jobs/dead-letter")
def list_dead_letter_jobs(db: Session = Depends(get_db),
                          user: User = Depends(get_current_user)):
    """TRACEN Topic 15 — the dead-letter queue: jobs that exhausted all
    attempts. Inspect the error here, fix the cause, then retry one."""
    from app.models import Meeting
    jobs = (db.query(Job).join(Meeting, Meeting.id == Job.meeting_id)
            .filter(Meeting.owner_user_id == user.id,
                    Job.status == "dead_letter")
            .order_by(Job.created_at.desc()).all())
    return [{"id": j.id, "meeting_id": j.meeting_id, "kind": j.kind,
             "status": j.status, "error": j.error, "attempts": j.attempts,
             "max_attempts": j.max_attempts,
             "created_at": j.created_at.isoformat() if j.created_at else None}
            for j in jobs]


@router.get("/jobs/{job_id}")
def get_job(job_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    job = db.query(Job).filter(Job.id == job_id).first()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    get_owned_meeting(job.meeting_id, db, user)
    return {"id": job.id, "meeting_id": job.meeting_id, "kind": job.kind,
            "status": job.status, "error": job.error,
            "attempts": job.attempts, "max_attempts": job.max_attempts,
            "next_retry_at": job.next_retry_at.isoformat() if job.next_retry_at else None,
            "created_at": job.created_at.isoformat() if job.created_at else None}


@router.post("/jobs/{job_id}/retry")
def retry_dead_letter_job(job_id: str, db: Session = Depends(get_db),
                          user: User = Depends(get_current_user)):
    """Re-queue a dead-letter (or failed) job after the cause is fixed.
    The attempt count resets so the job gets a fresh set of attempts."""
    job = db.query(Job).filter(Job.id == job_id).first()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    meeting = get_owned_meeting(job.meeting_id, db, user)
    if job.status not in ("dead_letter", "failed"):
        raise HTTPException(status_code=409,
                            detail=f"Job is {job.status}; only dead_letter/failed jobs can be retried")
    job.status = "queued"
    job.attempts = 0
    job.error = None
    job.next_retry_at = None
    db.commit()
    db.refresh(job)
    enqueue_job(db, meeting, kind=job.kind)
    return {"id": job.id, "meeting_id": job.meeting_id, "kind": job.kind,
            "status": job.status, "error": job.error}
