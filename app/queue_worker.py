from __future__ import annotations

import asyncio
import hashlib
import json
import os
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.ai_engine import (
    AIGenerationError,
    QuotaExceededError,
    SYSTEM_PROMPT,
    build_manual_prompt_bundle,
    build_user_prompt,
    extract_and_parse_json,
    generate_guide_json,
)
from app.compiler import compile_guide
from app.config import SettingsManager
from app.downloader import acquire_zoom_lesson, ingest_local_upload
from app.models import GuideData, JobCheckpoints, JobRecord, TokenStats
from app.transcriber import clean_transcript, transcribe_groq, transcribe_local
from app.utils import (
    estimate_tokens,
    load_json,
    safe_lesson_dir,
    save_json_atomic,
    save_text_atomic,
    slugify,
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class EventBus:
    """Async fan-out event bus for Server-Sent Events (SSE)."""

    def __init__(self) -> None:
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=200)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        self._subscribers.discard(q)

    def publish(self, event_type: str, data: dict[str, Any]) -> None:
        payload = {"event": event_type, "data": data}
        for q in list(self._subscribers):
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                q.put_nowait(payload)
            except asyncio.QueueFull:
                pass


class BatchQueueWorker:
    """Sequential background worker with checkpointing, RPM cooldown, and SSE updates."""

    def __init__(self, settings_mgr: SettingsManager, event_bus: EventBus | None = None) -> None:
        self.settings_mgr = settings_mgr
        self.event_bus = event_bus or EventBus()
        self._jobs: dict[str, JobRecord] = {}
        self._job_order: list[str] = []
        self._wake_event: asyncio.Event | None = None
        self._worker_task: asyncio.Task[None] | None = None
        self._running = False
        self._last_ai_call_ts: float = 0.0
        self._current_job_id: str | None = None

    @property
    def workspace_dir(self) -> Path:
        return self.settings_mgr.workspace_dir

    @property
    def queue_file(self) -> Path:
        qdir = self.workspace_dir / "_queue"
        qdir.mkdir(parents=True, exist_ok=True)
        return qdir / "jobs.json"

    def _lesson_dir(self, job: JobRecord) -> Path:
        return safe_lesson_dir(self.workspace_dir, job.course_slug, job.lesson_slug)

    @staticmethod
    def _find_audio_file(lesson_dir: Path) -> Path | None:
        mp3 = lesson_dir / "audio.mp3"
        if mp3.exists() and mp3.stat().st_size > 0:
            return mp3
        for p in sorted(lesson_dir.glob("audio.*")):
            if p.is_file() and p.stat().st_size > 0:
                return p
        return None

    def _scan_checkpoints(self, lesson_dir: Path, source: str = "") -> JobCheckpoints:
        audio = self._find_audio_file(lesson_dir)
        raw_t = lesson_dir / "transcript_raw.txt"
        clean_t = lesson_dir / "transcript_clean.txt"
        guide_json = lesson_dir / "guide_data.json"
        guide_html = lesson_dir / "guide.html"
        return JobCheckpoints(
            has_audio=audio is not None,
            has_raw_transcript=raw_t.exists() and raw_t.stat().st_size > 10,
            has_clean_transcript=clean_t.exists() and clean_t.stat().st_size > 10,
            has_guide_data=guide_json.exists() and guide_json.stat().st_size > 10,
            has_guide_html=guide_html.exists() and guide_html.stat().st_size > 50,
            transcript_source=source,
        )

    def _persist_jobs(self) -> None:
        records = [self._jobs[jid].model_dump() for jid in self._job_order if jid in self._jobs]
        save_json_atomic(self.queue_file, {"jobs": records})

    def _persist_lesson_meta(self, job: JobRecord) -> None:
        ldir = self._lesson_dir(job)
        ldir.mkdir(parents=True, exist_ok=True)
        meta_path = ldir / "meta.json"
        meta = {
            "job_id": job.id,
            "course_name": job.course_name,
            "lesson_name": job.lesson_name,
            "course_slug": job.course_slug,
            "lesson_slug": job.lesson_slug,
            "url": job.url,
            "source_type": job.source_type,
            "uploaded_filename": job.uploaded_filename,
            "status": job.status,
            "stage": job.stage,
            "error": job.error,
            "updated_at": job.updated_at,
            "created_at": job.created_at,
            "checkpoints": job.checkpoints.model_dump(),
            "tokens": job.tokens.model_dump(),
        }
        save_json_atomic(meta_path, meta)

    def _save_job(self, job: JobRecord, emit: bool = True) -> None:
        job.updated_at = _utc_now_iso()
        self._jobs[job.id] = job
        self._persist_lesson_meta(job)
        self._persist_jobs()
        if emit:
            self.event_bus.publish("job_update", job.model_dump())

    def _load_persisted_jobs(self) -> None:
        self._jobs.clear()
        self._job_order.clear()
        raw = load_json(self.queue_file, default={})
        items = raw.get("jobs", []) if isinstance(raw, dict) else []
        for item in items:
            try:
                job = JobRecord.model_validate(item)
            except Exception:
                continue
            ldir = self._lesson_dir(job)
            job.checkpoints = self._scan_checkpoints(ldir, source=job.checkpoints.transcript_source)
            if job.status in {"downloading", "transcribing", "waiting_rpm", "generating_ai", "compiling"}:
                job.status = "paused"
                job.message = "העיבוד נעצר בהפעלה מחדש — לחצו 'המשך מהנקודה שבה נעצר'."
            self._jobs[job.id] = job
            self._job_order.append(job.id)
        self._persist_jobs()

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._wake_event = asyncio.Event()
        self._load_persisted_jobs()
        self._worker_task = asyncio.create_task(self._worker_loop(), name="z2g-batch-worker")
        if any(j.status == "queued" for j in self._jobs.values()):
            self._wake_event.set()

    async def stop(self) -> None:
        self._running = False
        if self._wake_event is not None:
            self._wake_event.set()
        if self._worker_task is not None:
            self._worker_task.cancel()
            try:
                await self._worker_task
            except asyncio.CancelledError:
                pass
            self._worker_task = None

    def reload_workspace(self) -> None:
        """Reload queue state after workspace path changes (used in tests)."""
        self._load_persisted_jobs()

    def list_jobs(self) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for jid in reversed(self._job_order):
            job = self._jobs.get(jid)
            if job:
                result.append(job.model_dump())
        return result

    def get_job(self, job_id: str) -> JobRecord | None:
        return self._jobs.get(job_id)

    def _allocate_slugs(self, course_name: str, lesson_name: str, url: str = "") -> tuple[str, str]:
        c_slug = slugify(course_name, fallback="course")
        base_l_slug = slugify(lesson_name, fallback="lesson")
        candidate = base_l_slug

        # Reuse folder if same URL or no conflicting meta.json, otherwise disambiguate
        for idx in range(1, 50):
            ldir = safe_lesson_dir(self.workspace_dir, c_slug, candidate)
            meta_file = ldir / "meta.json"
            if not meta_file.exists():
                return c_slug, candidate
            meta = load_json(meta_file, default={})
            existing_url = (meta.get("url") or "").strip() if isinstance(meta, dict) else ""
            if url and existing_url == url.strip():
                return c_slug, candidate
            if not url and not existing_url:
                return c_slug, candidate
            candidate = f"{base_l_slug}-{idx + 1}"

        digest = hashlib.sha1(f"{url}:{lesson_name}:{time.time()}".encode("utf-8")).hexdigest()[:6]
        return c_slug, f"{base_l_slug}-{digest}"

    def enqueue_batch(
        self,
        entries: list[dict[str, str]],
        *,
        force_local_whisper: bool = False,
        manual_mode: bool = False,
    ) -> list[JobRecord]:
        created: list[JobRecord] = []
        for entry in entries:
            c_name = entry["course_name"]
            l_name = entry["lesson_name"]
            url = entry["url"]
            c_slug, l_slug = self._allocate_slugs(c_name, l_name, url=url)
            ldir = safe_lesson_dir(self.workspace_dir, c_slug, l_slug)
            ldir.mkdir(parents=True, exist_ok=True)
            now = _utc_now_iso()
            job = JobRecord(
                id=uuid.uuid4().hex[:12],
                url=url,
                passcode=entry.get("passcode", ""),
                source_type="zoom",
                course_name=c_name,
                lesson_name=l_name,
                course_slug=c_slug,
                lesson_slug=l_slug,
                force_local_whisper=force_local_whisper,
                manual_mode=manual_mode,
                status="queued",
                stage="queued",
                progress=0.0,
                message="ממתין בתור...",
                created_at=now,
                updated_at=now,
                checkpoints=self._scan_checkpoints(ldir),
            )
            self._job_order.append(job.id)
            self._save_job(job)
            created.append(job)

        if self._wake_event is not None:
            self._wake_event.set()
        return created

    def enqueue_upload(
        self,
        temp_upload_path: Path,
        original_filename: str,
        *,
        course_name: str,
        lesson_name: str,
        force_local_whisper: bool = False,
        manual_mode: bool = False,
    ) -> JobRecord:
        c_name = (course_name or "כללי").strip() or "כללי"
        l_name = (lesson_name or Path(original_filename).stem or "שיעור").strip()
        c_slug, l_slug = self._allocate_slugs(c_name, l_name, url=f"upload://{original_filename}")
        ldir = safe_lesson_dir(self.workspace_dir, c_slug, l_slug)
        ldir.mkdir(parents=True, exist_ok=True)

        ext = Path(original_filename).suffix.lower() or ".bin"
        staged_path = ldir / f"_staged_upload{ext}"
        os.replace(temp_upload_path, staged_path)

        now = _utc_now_iso()
        job = JobRecord(
            id=uuid.uuid4().hex[:12],
            url="",
            source_type="upload",
            uploaded_filename=original_filename,
            course_name=c_name,
            lesson_name=l_name,
            course_slug=c_slug,
            lesson_slug=l_slug,
            force_local_whisper=force_local_whisper,
            manual_mode=manual_mode,
            status="queued",
            stage="queued",
            progress=0.0,
            message=f"הקובץ {original_filename} הועלה וממתין לעיבוד...",
            created_at=now,
            updated_at=now,
            checkpoints=self._scan_checkpoints(ldir),
        )
        self._job_order.append(job.id)
        self._save_job(job)
        if self._wake_event is not None:
            self._wake_event.set()
        return job

    def resume_job(self, job_id: str) -> JobRecord:
        job = self._jobs.get(job_id)
        if not job:
            raise KeyError("המשימה לא נמצאה")
        ldir = self._lesson_dir(job)
        job.checkpoints = self._scan_checkpoints(ldir, source=job.checkpoints.transcript_source)
        job.status = "queued"
        job.error = ""
        job.message = "ממשיך מהנקודה שבה נעצר (דילוג על שלבים שהושלמו)..."
        self._save_job(job)
        if self._wake_event is not None:
            self._wake_event.set()
        return job

    def resume_all_failed(self) -> list[JobRecord]:
        resumed: list[JobRecord] = []
        for jid in self._job_order:
            job = self._jobs.get(jid)
            if job and job.status in {"failed", "paused"}:
                resumed.append(self.resume_job(jid))
        return resumed

    def cancel_job(self, job_id: str) -> JobRecord:
        job = self._jobs.get(job_id)
        if not job:
            raise KeyError("המשימה לא נמצאה")
        job.status = "cancelled"
        job.message = "המשימה בוטלה על ידי המשתמש."
        self._save_job(job)
        return job

    def delete_job(self, job_id: str) -> bool:
        if job_id not in self._jobs:
            return False
        del self._jobs[job_id]
        self._job_order = [j for j in self._job_order if j != job_id]
        self._persist_jobs()
        self.event_bus.publish("job_deleted", {"id": job_id})
        return True

    def get_prompt_bundle(self, job_id: str) -> dict[str, Any]:
        job = self._jobs.get(job_id)
        if not job:
            raise KeyError("המשימה לא נמצאה")
        ldir = self._lesson_dir(job)
        clean_path = ldir / "transcript_clean.txt"
        if not clean_path.exists():
            raise ValueError("התמליל הנקי טרם נוצר עבור משימה זו.")
        clean_text = clean_path.read_text(encoding="utf-8")
        bundle = build_manual_prompt_bundle(clean_text, job.course_name, job.lesson_name)
        save_text_atomic(ldir / "prompt_bundle.txt", bundle["full_prompt"])
        return bundle

    def complete_manual_json(self, job_id: str, json_text: str) -> JobRecord:
        job = self._jobs.get(job_id)
        if not job:
            raise KeyError("המשימה לא נמצאה")
        ldir = self._lesson_dir(job)
        ldir.mkdir(parents=True, exist_ok=True)

        validated_data = extract_and_parse_json(json_text)
        save_json_atomic(ldir / "guide_data.json", validated_data)

        compile_guide(
            validated_data,
            output_path=ldir / "guide.html",
            lesson_slug=job.lesson_slug,
        )

        job.checkpoints = self._scan_checkpoints(ldir, source=job.checkpoints.transcript_source)
        job.tokens = TokenStats(
            estimated_input_tokens=job.tokens.estimated_input_tokens,
            actual_input_tokens=0,
            actual_output_tokens=0,
            total_tokens=0,
            provider="manual",
            model="Zero-API Manual",
        )
        job.status = "completed"
        job.stage = "completed"
        job.progress = 100.0
        job.error = ""
        job.message = "קומפל בהצלחה במצב Zero-API ידני (0 טוקנים)!"
        self._save_job(job)
        return job

    async def _worker_loop(self) -> None:
        while self._running:
            next_job = self._find_next_queued_job()
            if next_job is None:
                if self._wake_event is not None:
                    self._wake_event.clear()
                    try:
                        await self._wake_event.wait()
                    except asyncio.CancelledError:
                        break
                else:
                    await asyncio.sleep(0.25)
                continue

            self._current_job_id = next_job.id
            try:
                await self._process_job(next_job)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                next_job.status = "failed"
                next_job.error = str(exc)
                next_job.message = f"נעצר בשלב {next_job.stage}: {exc}"
                next_job.checkpoints = self._scan_checkpoints(
                    self._lesson_dir(next_job), source=next_job.checkpoints.transcript_source
                )
                self._save_job(next_job)
            finally:
                self._current_job_id = None

    def _find_next_queued_job(self) -> JobRecord | None:
        for jid in self._job_order:
            job = self._jobs.get(jid)
            if job and job.status == "queued":
                return job
        return None

    async def _process_job(self, job: JobRecord) -> None:
        settings = self.settings_mgr.get_settings()
        ldir = self._lesson_dir(job)
        ldir.mkdir(parents=True, exist_ok=True)
        loop = asyncio.get_running_loop()

        def thread_progress_cb(payload: dict[str, Any]) -> None:
            def _apply() -> None:
                if job.status == "cancelled":
                    return
                if "progress" in payload:
                    job.progress = float(payload["progress"])
                if "message" in payload:
                    job.message = str(payload["message"])
                self.event_bus.publish("job_update", job.model_dump())

            loop.call_soon_threadsafe(_apply)

        clean_path = ldir / "transcript_clean.txt"
        raw_path = ldir / "transcript_raw.txt"
        guide_json_path = ldir / "guide_data.json"
        guide_html_path = ldir / "guide.html"

        # ------------------------------------------------------------------
        # Stage 1: Acquire (Checkpoints -> Captions -> Audio + Compress)
        # ------------------------------------------------------------------
        acq_result: dict[str, Any] = {}
        if not (clean_path.exists() and clean_path.stat().st_size >= 50):
            if job.status == "cancelled":
                return
            job.status = "downloading"
            job.stage = "acquire"
            job.progress = 2.0
            job.message = "מאתר מקורות קיימים או מוריד מדיה..."
            self._save_job(job)

            if job.source_type == "upload":
                staged_candidates = sorted(ldir.glob("_staged_upload*"))
                if staged_candidates:
                    staged = staged_candidates[0]
                    acq_result = await asyncio.to_thread(
                        ingest_local_upload,
                        staged,
                        job.uploaded_filename or staged.name,
                        ldir,
                        trim_silence=settings.trim_silence,
                        progress_cb=thread_progress_cb,
                    )
                else:
                    audio_existing = self._find_audio_file(ldir)
                    if raw_path.exists() and raw_path.stat().st_size >= 50:
                        acq_result = {"source": "checkpoint_raw", "transcript_raw_path": raw_path}
                    elif audio_existing is not None:
                        acq_result = {"source": "checkpoint_audio", "audio_path": audio_existing}
                    else:
                        raise RuntimeError("קובץ ההעלאה המקורי לא נמצא. אנא העלו את הקובץ מחדש.")
            else:
                cookies_file = settings.zoom_cookies_file
                if not cookies_file and self.settings_mgr.cookies_upload_path.exists():
                    cookies_file = str(self.settings_mgr.cookies_upload_path)
                acq_result = await asyncio.to_thread(
                    acquire_zoom_lesson,
                    job.url,
                    ldir,
                    passcode=job.passcode,
                    cookies_browser=settings.zoom_cookies_browser,
                    cookies_file=cookies_file,
                    prefer_captions=settings.prefer_zoom_captions,
                    force_local_whisper=job.force_local_whisper,
                    trim_silence=settings.trim_silence,
                    progress_cb=thread_progress_cb,
                )

            if acq_result.get("source"):
                job.checkpoints.transcript_source = str(acq_result["source"])

        job.checkpoints = self._scan_checkpoints(ldir, source=job.checkpoints.transcript_source)
        self._save_job(job)

        # ------------------------------------------------------------------
        # Stage 2: Transcribe (if clean transcript doesn't exist) + Clean
        # ------------------------------------------------------------------
        if not (clean_path.exists() and clean_path.stat().st_size >= 50):
            if job.status == "cancelled":
                return

            audio_file = acq_result.get("audio_path") or self._find_audio_file(ldir)
            need_whisper = True
            if raw_path.exists() and raw_path.stat().st_size >= 50:
                if not job.force_local_whisper or audio_file is None:
                    need_whisper = False

            if need_whisper:
                if audio_file is None or not Path(audio_file).exists():
                    raise RuntimeError("לא נמצאו כתוביות ולא קובץ אודיו לתמלול.")

                job.status = "transcribing"
                job.stage = "transcribe"
                job.progress = 20.0
                job.message = "מתחיל תמלול..."
                self._save_job(job)

                if settings.transcription_engine == "groq_whisper":
                    raw_text, _dur = await asyncio.to_thread(
                        transcribe_groq,
                        Path(audio_file),
                        api_key=settings.groq_api_key,
                        language=settings.whisper_language,
                        progress_cb=thread_progress_cb,
                    )
                    job.checkpoints.transcript_source = "groq_whisper"
                else:
                    raw_text, _dur = await asyncio.to_thread(
                        transcribe_local,
                        Path(audio_file),
                        model_name=settings.whisper_model,
                        language=settings.whisper_language,
                        progress_cb=thread_progress_cb,
                    )
                    job.checkpoints.transcript_source = "local_whisper"

                save_text_atomic(raw_path, raw_text)

            raw_text = raw_path.read_text(encoding="utf-8", errors="ignore")
            cleaned = clean_transcript(raw_text)
            if not cleaned.strip():
                raise RuntimeError("התמליל שהופק ריק לאחר ניקוי.")
            save_text_atomic(clean_path, cleaned)

        clean_text = clean_path.read_text(encoding="utf-8")
        est_in = estimate_tokens(SYSTEM_PROMPT) + estimate_tokens(
            build_user_prompt(clean_text, job.course_name, job.lesson_name)
        )
        job.tokens.estimated_input_tokens = est_in
        job.checkpoints = self._scan_checkpoints(ldir, source=job.checkpoints.transcript_source)
        self._save_job(job)

        # ------------------------------------------------------------------
        # Stage 3: Single-Call AI JSON (or Zero-API Manual Pause)
        # ------------------------------------------------------------------
        if guide_json_path.exists() and guide_json_path.stat().st_size >= 10:
            try:
                existing_json = json.loads(guide_json_path.read_text(encoding="utf-8"))
                GuideData.model_validate(existing_json)
            except Exception:
                existing_json = None
        else:
            existing_json = None

        if existing_json is None:
            if job.status == "cancelled":
                return

            if settings.ai_provider == "manual" or job.manual_mode:
                bundle = build_manual_prompt_bundle(clean_text, job.course_name, job.lesson_name)
                save_text_atomic(ldir / "prompt_bundle.txt", bundle["full_prompt"])
                job.status = "awaiting_manual_json"
                job.stage = "manual_json"
                job.progress = 75.0
                job.tokens.provider = "manual"
                job.tokens.model = "Zero-API Manual"
                job.message = "מוכן להעתקת פרומפט והדבקת JSON במצב Zero-API (0 טוקנים)"
                self._save_job(job)
                return

            # Enforce RPM cooldown between real AI API calls
            delay_sec = max(0, int(settings.rpm_delay_seconds))
            if self._last_ai_call_ts > 0 and delay_sec > 0:
                elapsed = time.monotonic() - self._last_ai_call_ts
                remaining = int(round(delay_sec - elapsed))
                if remaining > 0:
                    job.status = "waiting_rpm"
                    job.stage = "waiting_rpm"
                    job.progress = 70.0
                    while remaining > 0 and self._running and job.status != "cancelled":
                        job.message = f"השהיית RPM חכמה ({remaining} שניות) לשמירה על מכסה חינמית..."
                        self.event_bus.publish("rpm_countdown", {"job_id": job.id, "remaining": remaining})
                        self._save_job(job)
                        await asyncio.sleep(1)
                        remaining -= 1

            if job.status == "cancelled":
                return

            job.status = "generating_ai"
            job.stage = "ai_json"
            job.progress = 78.0
            job.message = f"מפיק JSON קומפקטי ({settings.ai_provider}: {self.settings_mgr.get_active_model_label(settings)})..."
            self._save_job(job)

            def ai_status_cb(msg: str) -> None:
                thread_progress_cb({"progress": 80.0, "message": msg})

            try:
                guide_dict, token_usage = await asyncio.to_thread(
                    generate_guide_json,
                    clean_text,
                    job.course_name,
                    job.lesson_name,
                    settings,
                    status_cb=ai_status_cb,
                )
            except (QuotaExceededError, AIGenerationError):
                self._last_ai_call_ts = time.monotonic()
                raise

            self._last_ai_call_ts = time.monotonic()
            save_json_atomic(guide_json_path, guide_dict)
            job.tokens = TokenStats.model_validate(token_usage)
            job.checkpoints = self._scan_checkpoints(ldir, source=job.checkpoints.transcript_source)
            self._save_job(job)
            existing_json = guide_dict

        # ------------------------------------------------------------------
        # Stage 4: Deterministic HTML5 Compilation (0 Tokens)
        # ------------------------------------------------------------------
        if job.status == "cancelled":
            return

        job.status = "compiling"
        job.stage = "compiling"
        job.progress = 93.0
        job.message = "מקמפל מדריך HTML5 אינטראקטיבי בעברית..."
        self._save_job(job)

        await asyncio.to_thread(
            compile_guide,
            existing_json,
            guide_html_path,
            lesson_slug=job.lesson_slug,
        )

        job.checkpoints = self._scan_checkpoints(ldir, source=job.checkpoints.transcript_source)
        job.status = "completed"
        job.stage = "completed"
        job.progress = 100.0
        job.error = ""
        job.message = "המדריך האינטראקטיבי מוכן!"
        self._save_job(job)

    def list_lessons(self) -> list[dict[str, Any]]:
        """Scan workspace/<course_slug>/<lesson_slug>/ to list all checkpointed lessons."""
        root = self.workspace_dir
        if not root.exists():
            return []

        lessons: list[dict[str, Any]] = []
        for course_dir in sorted(root.iterdir()):
            if not course_dir.is_dir() or course_dir.name.startswith("_"):
                continue
            for lesson_dir in sorted(course_dir.iterdir()):
                if not lesson_dir.is_dir() or lesson_dir.name.startswith("_"):
                    continue
                meta = load_json(lesson_dir / "meta.json", default={})
                if not isinstance(meta, dict):
                    meta = {}

                guide_json = load_json(lesson_dir / "guide_data.json", default={})
                title = (
                    (guide_json.get("title") if isinstance(guide_json, dict) else None)
                    or meta.get("lesson_name")
                    or lesson_dir.name
                )
                course_name = (
                    (guide_json.get("course_name") if isinstance(guide_json, dict) else None)
                    or meta.get("course_name")
                    or course_dir.name
                )
                checkpoints = self._scan_checkpoints(
                    lesson_dir,
                    source=(meta.get("checkpoints") or {}).get("transcript_source", ""),
                )
                tokens = meta.get("tokens") or {}
                lessons.append(
                    {
                        "job_id": meta.get("job_id", ""),
                        "course_slug": course_dir.name,
                        "lesson_slug": lesson_dir.name,
                        "course_name": course_name,
                        "lesson_name": meta.get("lesson_name") or lesson_dir.name,
                        "title": title,
                        "status": meta.get("status") or ("completed" if checkpoints.has_guide_html else "paused"),
                        "updated_at": meta.get("updated_at", ""),
                        "checkpoints": checkpoints.model_dump(),
                        "tokens": tokens,
                    }
                )

        lessons.sort(key=lambda x: x.get("updated_at") or "", reverse=True)
        return lessons
