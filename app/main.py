from __future__ import annotations

import asyncio
import json
import os
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from app.ai_engine import AIGenerationError, build_manual_prompt_bundle, extract_and_parse_json
from app.compiler import compile_guide
from app.config import settings_manager
from app.downloader import check_ffmpeg, check_yt_dlp
from app.models import BatchAddRequest, ManualJsonRequest, SettingsUpdateRequest
from app.queue_worker import BatchQueueWorker, EventBus
from app.transcriber import detect_whisper_runtime
from app.utils import load_json, parse_batch_lines, safe_lesson_dir, safe_subpath, save_json_atomic


APP_DIR = Path(__file__).resolve().parent
STATIC_DIR = APP_DIR / "static"

ALLOWED_ARTIFACTS = {
    "meta.json",
    "audio.mp3",
    "transcript_raw.txt",
    "transcript_clean.txt",
    "guide_data.json",
    "guide.html",
    "prompt_bundle.txt",
}

event_bus = EventBus()
queue_worker = BatchQueueWorker(settings_mgr=settings_manager, event_bus=event_bus)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await queue_worker.start()
    try:
        yield
    finally:
        await queue_worker.stop()


app = FastAPI(title="Zoom2Guide Lite", version="1.0.0", lifespan=lifespan)

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/", response_class=HTMLResponse)
async def serve_dashboard():
    index_path = STATIC_DIR / "index.html"
    if not index_path.exists():
        return HTMLResponse("<h1>Zoom2Guide Lite</h1><p>Frontend assets missing.</p>", status_code=200)
    return FileResponse(index_path)


@app.get("/api/health")
async def api_health():
    s = settings_manager.get_settings()
    pub = settings_manager.get_public_settings()
    ff = check_ffmpeg()
    ydl = check_yt_dlp()
    whisper = detect_whisper_runtime()

    provider = s.ai_provider
    ai_configured = True
    if provider == "gemini":
        ai_configured = bool(s.gemini_api_key)
    elif provider == "groq":
        ai_configured = bool(s.groq_api_key)
    elif provider == "openrouter":
        ai_configured = bool(s.openrouter_api_key)
    elif provider == "openai_compat":
        ai_configured = bool(s.openai_compat_base_url and s.openai_compat_model)

    return {
        "status": "ok",
        "ffmpeg": ff,
        "yt_dlp": ydl,
        "faster_whisper": whisper,
        "ai": {
            "provider": provider,
            "model": pub["active_model"],
            "configured": ai_configured,
            "rpm_delay_seconds": s.rpm_delay_seconds,
        },
        "workspace_dir": str(settings_manager.workspace_dir),
    }


@app.get("/api/settings")
async def api_get_settings():
    return settings_manager.get_public_settings()


@app.post("/api/settings")
async def api_update_settings(payload: SettingsUpdateRequest):
    patch = payload.model_dump(exclude_none=True)
    return settings_manager.update_settings(patch)


@app.post("/api/settings/cookies")
async def api_upload_cookies(file: UploadFile = File(...)):
    content = await file.read()
    if len(content) > 5 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="קובץ העוגיות גדול מדי (מקסימום 5MB).")
    target = settings_manager.cookies_upload_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)
    settings_manager.update_settings({"zoom_cookies_file": str(target)})
    return {"ok": True, "path": str(target)}


@app.get("/api/jobs")
async def api_list_jobs():
    jobs = queue_worker.list_jobs()
    totals = {
        "estimated_input_tokens": sum(j["tokens"]["estimated_input_tokens"] for j in jobs),
        "actual_input_tokens": sum(j["tokens"]["actual_input_tokens"] for j in jobs),
        "actual_output_tokens": sum(j["tokens"]["actual_output_tokens"] for j in jobs),
        "total_tokens": sum(j["tokens"]["total_tokens"] for j in jobs),
    }
    return {"jobs": jobs, "totals": totals}


@app.post("/api/jobs/batch")
async def api_add_batch_jobs(payload: BatchAddRequest):
    entries = parse_batch_lines(payload.lines, default_course=payload.default_course)
    if not entries:
        raise HTTPException(status_code=400, detail="לא נמצאו קישורים תקינים להוספה לתור.")
    created = queue_worker.enqueue_batch(
        entries,
        force_local_whisper=payload.force_local_whisper,
        manual_mode=payload.manual_mode,
    )
    return {"added": len(created), "jobs": [j.model_dump() for j in created]}


@app.post("/api/jobs/upload")
async def api_upload_job(
    file: UploadFile = File(...),
    course_name: str = Form("כללי"),
    lesson_name: str = Form(""),
    force_local_whisper: bool = Form(False),
    manual_mode: bool = Form(False),
):
    filename = file.filename or "recording.mp3"
    ext = Path(filename).suffix.lower()
    allowed_exts = {".mp3", ".mp4", ".m4a", ".wav", ".webm", ".ogg", ".aac", ".vtt", ".srt", ".txt"}
    if ext not in allowed_exts:
        raise HTTPException(
            status_code=400,
            detail=f"סוג קובץ לא נתמך ({ext}). נתמכים: {', '.join(sorted(allowed_exts))}",
        )

    tmp_dir = settings_manager.workspace_dir / "_tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(tmp_dir), suffix=ext)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as out:
            while chunk := await file.read(1024 * 1024):
                out.write(chunk)
    except Exception as exc:
        tmp_path.unlink(missing_ok=True)
        raise HTTPException(status_code=500, detail=f"שגיאה בשמירת הקובץ: {exc}") from exc

    job = queue_worker.enqueue_upload(
        tmp_path,
        filename,
        course_name=course_name,
        lesson_name=lesson_name or Path(filename).stem,
        force_local_whisper=force_local_whisper,
        manual_mode=manual_mode,
    )
    return {"job": job.model_dump()}


@app.post("/api/jobs/{job_id}/resume")
async def api_resume_job(job_id: str):
    try:
        job = queue_worker.resume_job(job_id)
        return {"job": job.model_dump()}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/jobs/resume-all")
async def api_resume_all():
    resumed = queue_worker.resume_all_failed()
    return {"resumed": len(resumed), "jobs": [j.model_dump() for j in resumed]}


@app.post("/api/jobs/{job_id}/cancel")
async def api_cancel_job(job_id: str):
    try:
        job = queue_worker.cancel_job(job_id)
        return {"job": job.model_dump()}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.delete("/api/jobs/{job_id}")
async def api_delete_job(job_id: str):
    ok = queue_worker.delete_job(job_id)
    if not ok:
        raise HTTPException(status_code=404, detail="המשימה לא נמצאה")
    return {"deleted": True}


@app.get("/api/jobs/{job_id}/prompt")
async def api_get_job_prompt(job_id: str):
    try:
        return queue_worker.get_prompt_bundle(job_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/jobs/{job_id}/manual-json")
async def api_submit_manual_json(job_id: str, payload: ManualJsonRequest):
    try:
        job = queue_worker.complete_manual_json(job_id, payload.json_text)
        return {"job": job.model_dump()}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except AIGenerationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"שגיאה בתיקוף או קומפילציה: {exc}") from exc


@app.get("/api/lessons")
async def api_list_lessons():
    return {"lessons": queue_worker.list_lessons()}


def _resolve_lesson_dir(course_slug: str, lesson_slug: str) -> Path:
    try:
        ldir = safe_lesson_dir(settings_manager.workspace_dir, course_slug, lesson_slug)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not ldir.exists():
        raise HTTPException(status_code=404, detail="תיקיית השיעור לא נמצאה.")
    return ldir


@app.get("/api/lessons/{course_slug}/{lesson_slug}/guide", response_class=HTMLResponse)
async def api_preview_guide(course_slug: str, lesson_slug: str):
    ldir = _resolve_lesson_dir(course_slug, lesson_slug)
    guide_path = ldir / "guide.html"
    if not guide_path.exists():
        raise HTTPException(status_code=404, detail="קובץ המדריך (guide.html) עדיין לא נוצר.")
    return HTMLResponse(guide_path.read_text(encoding="utf-8"))


@app.get("/api/lessons/{course_slug}/{lesson_slug}/download")
async def api_download_guide(course_slug: str, lesson_slug: str):
    ldir = _resolve_lesson_dir(course_slug, lesson_slug)
    guide_path = ldir / "guide.html"
    if not guide_path.exists():
        raise HTTPException(status_code=404, detail="קובץ המדריך (guide.html) עדיין לא נוצר.")
    dl_name = f"{lesson_slug}-guide.html"
    return FileResponse(
        guide_path,
        media_type="text/html; charset=utf-8",
        filename=dl_name,
    )


@app.get("/api/lessons/{course_slug}/{lesson_slug}/prompt")
async def api_lesson_prompt(course_slug: str, lesson_slug: str):
    ldir = _resolve_lesson_dir(course_slug, lesson_slug)
    clean_path = ldir / "transcript_clean.txt"
    if not clean_path.exists():
        raise HTTPException(status_code=404, detail="התמליל הנקי לא נמצא.")
    meta = load_json(ldir / "meta.json", default={}) or {}
    c_name = meta.get("course_name") or course_slug
    l_name = meta.get("lesson_name") or lesson_slug
    return build_manual_prompt_bundle(clean_path.read_text(encoding="utf-8"), c_name, l_name)


@app.post("/api/lessons/{course_slug}/{lesson_slug}/manual-json")
async def api_lesson_manual_json(course_slug: str, lesson_slug: str, payload: ManualJsonRequest):
    ldir = _resolve_lesson_dir(course_slug, lesson_slug)
    try:
        validated = extract_and_parse_json(payload.json_text)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"JSON לא תקין: {exc}") from exc

    save_json_atomic(ldir / "guide_data.json", validated)
    compile_guide(validated, output_path=ldir / "guide.html", lesson_slug=lesson_slug)
    return {"ok": True, "course_slug": course_slug, "lesson_slug": lesson_slug}


@app.get("/api/lessons/{course_slug}/{lesson_slug}/artifact/{artifact_name}")
async def api_get_artifact(course_slug: str, lesson_slug: str, artifact_name: str):
    if artifact_name not in ALLOWED_ARTIFACTS:
        raise HTTPException(status_code=400, detail="שם קובץ אינו מורשה.")
    ldir = _resolve_lesson_dir(course_slug, lesson_slug)
    try:
        target = safe_subpath(ldir, artifact_name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not target.exists():
        raise HTTPException(status_code=404, detail="הקובץ המבוקש לא נמצא.")
    if target.suffix == ".txt":
        return PlainTextResponse(target.read_text(encoding="utf-8"))
    return FileResponse(target)


@app.post("/api/lessons/{course_slug}/{lesson_slug}/recompile")
async def api_recompile_lesson(course_slug: str, lesson_slug: str):
    ldir = _resolve_lesson_dir(course_slug, lesson_slug)
    json_path = ldir / "guide_data.json"
    if not json_path.exists():
        raise HTTPException(status_code=404, detail="לא נמצא guide_data.json לקומפילציה מחדש.")
    data = json.loads(json_path.read_text(encoding="utf-8"))
    compile_guide(data, output_path=ldir / "guide.html", lesson_slug=lesson_slug)
    return {"ok": True, "message": "המדריך קומפל מחדש (0 טוקנים)"}


@app.get("/api/events")
async def api_sse_events():
    sub_q = event_bus.subscribe()

    async def event_stream():
        try:
            yield f"event: connected\ndata: {json.dumps({'ok': True})}\n\n"
            while True:
                try:
                    msg = await asyncio.wait_for(sub_q.get(), timeout=15.0)
                    yield f"event: {msg['event']}\ndata: {json.dumps(msg['data'], ensure_ascii=False)}\n\n"
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
        except asyncio.CancelledError:
            pass
        finally:
            event_bus.unsubscribe(sub_q)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
