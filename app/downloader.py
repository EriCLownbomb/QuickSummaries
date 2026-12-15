from __future__ import annotations

import html
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Callable

from app.utils import save_text_atomic


_VTT_TIMESTAMP_RE = re.compile(
    r"^\s*(?:\d{1,2}:)?\d{2}:\d{2}[.,]\d{3}\s*-->\s*(?:\d{1,2}:)?\d{2}:\d{2}[.,]\d{3}.*$"
)
_VTT_TAG_RE = re.compile(r"<[^>]+>")
_FFMPEG_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")


def check_ffmpeg() -> dict[str, Any]:
    """Detect ffmpeg binary availability and return Hebrew install guidance if missing."""
    path = shutil.which("ffmpeg")
    install_hint_he = (
        "ffmpeg לא נמצא במערכת. להתקנה מהירה ב-Windows הריצו: "
        "winget install Gyan.FFmpeg (ולאחר מכן פתחו מחדש את החלון). "
        "ב-Ubuntu/Debian: sudo apt install -y ffmpeg | ב-macOS: brew install ffmpeg"
    )
    if not path:
        return {
            "available": False,
            "path": "",
            "version": "",
            "install_hint_he": install_hint_he,
        }

    version = ""
    try:
        proc = subprocess.run(
            [path, "-version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
        )
        first_line = (proc.stdout or proc.stderr or "").splitlines()[0:1]
        version = first_line[0].strip() if first_line else ""
    except Exception:
        version = "installed"

    return {
        "available": True,
        "path": path,
        "version": version,
        "install_hint_he": "",
    }


def check_yt_dlp() -> dict[str, Any]:
    """Check yt-dlp Python package or CLI availability lazily."""
    try:
        import yt_dlp  # type: ignore

        ver = getattr(getattr(yt_dlp, "version", None), "__version__", "installed")
        return {"available": True, "version": str(ver), "mode": "python"}
    except ImportError:
        cli = shutil.which("yt-dlp")
        if cli:
            return {"available": True, "version": "cli", "mode": "cli"}
        return {"available": False, "version": "", "mode": "none"}


def parse_vtt_or_srt(content: str) -> str:
    """
    Parse WebVTT or SRT subtitles into clean text lines,
    stripping headers, cue timings, tags, and rolling duplicates.
    """
    if not content:
        return ""

    text = content.lstrip("\ufeff")
    lines = text.splitlines()
    extracted: list[str] = []
    skip_note_block = False

    for raw_line in lines:
        line = raw_line.strip()

        if not line:
            skip_note_block = False
            continue

        if skip_note_block:
            continue

        upper = line.upper()
        if upper.startswith("WEBVTT") or upper.startswith("KIND:") or upper.startswith("LANGUAGE:"):
            continue
        if upper.startswith("STYLE") or upper.startswith("REGION"):
            skip_note_block = True
            continue
        if upper == "NOTE" or upper.startswith("NOTE "):
            skip_note_block = True
            continue
        if line.isdigit():
            continue
        if _VTT_TIMESTAMP_RE.match(line):
            continue

        # Strip inline VTT tags like <c>, <v Speaker>, <00:00:01.000>
        cleaned = _VTT_TAG_RE.sub("", line)
        cleaned = html.unescape(cleaned)
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        if not cleaned:
            continue

        # Deduplicate exact repeats or rolling caption growth
        if extracted:
            prev = extracted[-1]
            if cleaned == prev:
                continue
            if cleaned.startswith(prev) and len(cleaned) > len(prev):
                extracted[-1] = cleaned
                continue
            if prev.startswith(cleaned):
                continue

        extracted.append(cleaned)

    return "\n".join(extracted)


def probe_audio_duration(audio_path: Path) -> float | None:
    """Return audio duration in seconds via ffprobe, ffmpeg stderr, or PyAV."""
    if not audio_path.exists():
        return None

    ffprobe = shutil.which("ffprobe")
    if ffprobe:
        try:
            proc = subprocess.run(
                [
                    ffprobe,
                    "-v",
                    "error",
                    "-show_entries",
                    "format=duration",
                    "-of",
                    "default=noprint_wrappers=1:nokey=1",
                    str(audio_path),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
                check=False,
            )
            val = (proc.stdout or "").strip()
            if val:
                return float(val)
        except Exception:
            pass

    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        try:
            proc = subprocess.run(
                [ffmpeg, "-i", str(audio_path)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
                check=False,
            )
            m = _FFMPEG_DURATION_RE.search(proc.stderr or "")
            if m:
                h, mins, secs = int(m.group(1)), int(m.group(2)), float(m.group(3))
                return h * 3600 + mins * 60 + secs
        except Exception:
            pass

    try:
        import av  # type: ignore

        with av.open(str(audio_path)) as container:
            if container.duration:
                return float(container.duration / 1_000_000)
    except Exception:
        pass

    return None


def compress_audio_ffmpeg(
    input_path: Path,
    output_mp3: Path,
    *,
    trim_silence: bool = True,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
) -> Path:
    """
    Convert any audio/video file to speech-optimized mono 16kHz 32kbps MP3.
    Optionally trims dead silence, with automatic fallback without silenceremove
    if the filter leaves an empty/tiny file.
    """
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError(
            "ffmpeg לא מותקן במערכת. התקינו ffmpeg (לדוגמה: winget install Gyan.FFmpeg) ונסו שוב."
        )

    output_mp3.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(output_mp3.parent), prefix=".audio_tmp_", suffix=".mp3")
    os.close(fd)
    tmp_out = Path(tmp_name)

    def _run_ffmpeg(use_silence_filter: bool) -> subprocess.CompletedProcess[str]:
        cmd = [
            ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(input_path),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-b:a",
            "32k",
        ]
        if use_silence_filter:
            cmd.extend(
                [
                    "-af",
                    "silenceremove=start_periods=1:start_duration=1.5:start_threshold=-45dB:"
                    "stop_periods=-1:stop_duration=2.0:stop_threshold=-45dB",
                ]
            )
        cmd.append(str(tmp_out))
        return subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )

    try:
        if progress_cb:
            progress_cb({"stage": "compressing", "message": "דוחס אודיו ל-MP3 מונו 16kHz..."})

        proc = _run_ffmpeg(trim_silence)
        if trim_silence and (proc.returncode != 0 or not tmp_out.exists() or tmp_out.stat().st_size < 2048):
            if progress_cb:
                progress_cb({"stage": "compressing", "message": "חיתוך שקט יצר קובץ קטן מדי — מריץ דחיסה רגילה..."})
            proc = _run_ffmpeg(False)

        if proc.returncode != 0 or not tmp_out.exists() or tmp_out.stat().st_size < 512:
            err = (proc.stderr or "").strip() or "ffmpeg נכשל בהמרת הקובץ"
            raise RuntimeError(f"שגיאת המרת אודיו (ffmpeg): {err}")

        os.replace(tmp_out, output_mp3)
        return output_mp3
    finally:
        try:
            tmp_out.unlink(missing_ok=True)
        except OSError:
            pass


def _build_ydl_common_opts(
    *,
    passcode: str = "",
    cookies_browser: str = "",
    cookies_file: str = "",
) -> dict[str, Any]:
    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "retries": 3,
        "fragment_retries": 3,
    }
    if passcode:
        opts["videopassword"] = passcode
    if cookies_file and Path(cookies_file).exists():
        opts["cookiefile"] = str(cookies_file)
    elif cookies_browser:
        opts["cookiesfrombrowser"] = (cookies_browser.strip().lower(),)
    return opts


def _pick_best_subtitle_file(sub_files: list[Path]) -> Path | None:
    if not sub_files:
        return None
    priority_tokens = (".he.", ".iw.", ".he-il.", ".he_il.", ".en.", ".en-us.")
    scored: list[tuple[int, int, Path]] = []
    for p in sub_files:
        name_l = p.name.lower()
        score = len(priority_tokens)
        for idx, tok in enumerate(priority_tokens):
            if tok in name_l:
                score = idx
                break
        ext_rank = 0 if p.suffix.lower() == ".vtt" else 1
        scored.append((score, ext_rank, p))
    scored.sort(key=lambda item: (item[0], item[1], item[2].name))
    return scored[0][2]


def _translate_ytdlp_error(exc: Exception) -> str:
    msg = str(exc)
    low = msg.lower()
    if "passcode" in low or "password" in low or "videopassword" in low:
        return "הקלטת ה-Zoom מוגנת בסיסמה שגויה או חסרה. הזינו סיסמה בשורה (URL | סיסמה) ונסו שוב."
    if "sign in" in low or "login" in low or "cookies" in low or "403" in low or "unauthorized" in low:
        return (
            "אין הרשאת גישה להקלטת ה-Zoom. הגדירו עוגיות דפדפן (cookies) בהגדרות "
            "או העלו את קובץ ההקלטה מקומית."
        )
    return f"שגיאה בהורדת הקלטת Zoom: {msg}"


def acquire_zoom_lesson(
    url: str,
    lesson_dir: Path,
    *,
    passcode: str = "",
    cookies_browser: str = "",
    cookies_file: str = "",
    prefer_captions: bool = True,
    force_local_whisper: bool = False,
    trim_silence: bool = True,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """
    Acquire transcript captions or compressed audio from a Zoom recording URL.
    Honors existing checkpoints in lesson_dir to avoid redundant downloads.
    """
    lesson_dir.mkdir(parents=True, exist_ok=True)
    clean_path = lesson_dir / "transcript_clean.txt"
    raw_path = lesson_dir / "transcript_raw.txt"
    mp3_path = lesson_dir / "audio.mp3"

    # Checkpoint 1: clean transcript already exists
    if clean_path.exists() and len(clean_path.read_text(encoding="utf-8", errors="ignore").strip()) >= 50:
        return {
            "source": "checkpoint_clean",
            "transcript_clean_path": clean_path,
            "transcript_raw_path": raw_path if raw_path.exists() else None,
            "audio_path": mp3_path if mp3_path.exists() else None,
            "duration_sec": probe_audio_duration(mp3_path) if mp3_path.exists() else None,
            "title": "",
        }

    # Checkpoint 2: raw transcript exists (unless user explicitly forces local whisper and audio exists)
    if raw_path.exists() and len(raw_path.read_text(encoding="utf-8", errors="ignore").strip()) >= 50:
        if not force_local_whisper or not mp3_path.exists():
            return {
                "source": "checkpoint_raw",
                "transcript_raw_path": raw_path,
                "audio_path": mp3_path if mp3_path.exists() else None,
                "duration_sec": probe_audio_duration(mp3_path) if mp3_path.exists() else None,
                "title": "",
            }

    # Checkpoint 3: audio.mp3 already downloaded & compressed
    if mp3_path.exists() and mp3_path.stat().st_size >= 8192 and (force_local_whisper or not prefer_captions):
        return {
            "source": "checkpoint_audio",
            "audio_path": mp3_path,
            "duration_sec": probe_audio_duration(mp3_path),
            "title": "",
        }

    try:
        import yt_dlp  # type: ignore
    except ImportError as exc:
        raise RuntimeError("חבילת yt-dlp אינה מותקנת. הריצו: pip install yt-dlp") from exc

    common_opts = _build_ydl_common_opts(
        passcode=passcode,
        cookies_browser=cookies_browser,
        cookies_file=cookies_file,
    )

    video_title = ""

    # Step 1: Check built-in Zoom captions first (0 compute, 0 tokens)
    if prefer_captions and not force_local_whisper:
        if progress_cb:
            progress_cb({"stage": "captions_check", "progress": 5.0, "message": "בודק אם קיימות כתוביות מובנות ב-Zoom..."})

        subs_tmp_dir = lesson_dir / "_subs_tmp"
        subs_tmp_dir.mkdir(parents=True, exist_ok=True)
        sub_opts = {
            **common_opts,
            "skip_download": True,
            "writesubtitles": True,
            "writeautomaticsub": True,
            "subtitleslangs": ["he", "iw", "he-IL", "en", "en-US"],
            "subtitlesformat": "vtt/srt/best",
            "outtmpl": str(subs_tmp_dir / "captions.%(ext)s"),
        }
        try:
            with yt_dlp.YoutubeDL(sub_opts) as ydl:
                info = ydl.extract_info(url, download=True)
                if isinstance(info, dict):
                    video_title = str(info.get("title") or "").strip()

            sub_files = [
                p for p in subs_tmp_dir.iterdir() if p.is_file() and p.suffix.lower() in {".vtt", ".srt"}
            ]
            chosen = _pick_best_subtitle_file(sub_files)
            if chosen is not None:
                parsed = parse_vtt_or_srt(chosen.read_text(encoding="utf-8", errors="ignore"))
                if len(parsed.strip()) >= 150:
                    save_text_atomic(raw_path, parsed)
                    shutil.rmtree(subs_tmp_dir, ignore_errors=True)
                    return {
                        "source": "zoom_captions",
                        "transcript_raw_path": raw_path,
                        "audio_path": None,
                        "duration_sec": None,
                        "title": video_title,
                    }
        except Exception as exc:
            err_l = str(exc).lower()
            if any(tok in err_l for tok in ("passcode", "password", "sign in", "login", "403", "unauthorized")):
                shutil.rmtree(subs_tmp_dir, ignore_errors=True)
                raise RuntimeError(_translate_ytdlp_error(exc)) from exc
            # Otherwise fall through to audio download
        finally:
            shutil.rmtree(subs_tmp_dir, ignore_errors=True)

    # Check if audio.mp3 checkpoint already exists before downloading audio
    if mp3_path.exists() and mp3_path.stat().st_size >= 8192:
        return {
            "source": "checkpoint_audio",
            "audio_path": mp3_path,
            "duration_sec": probe_audio_duration(mp3_path),
            "title": video_title,
        }

    # Step 2: Download audio stream & compress via ffmpeg
    if progress_cb:
        progress_cb({"stage": "downloading", "progress": 10.0, "message": "מוריד אודיו מהקלטת Zoom..."})

    def _progress_hook(d: dict[str, Any]) -> None:
        if not progress_cb:
            return
        if d.get("status") == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            downloaded = d.get("downloaded_bytes") or 0
            pct = (downloaded / total * 80.0) if total else 35.0
            progress_cb(
                {
                    "stage": "downloading",
                    "progress": min(85.0, max(5.0, round(pct, 1))),
                    "message": f"מוריד אודיו... {min(100, round((downloaded / total * 100) if total else 0))}%",
                }
            )
        elif d.get("status") == "finished":
            progress_cb({"stage": "downloading", "progress": 88.0, "message": "ההורדה הושלמה — ממיר ודוחס אודיו..."})

    dl_opts = {
        **common_opts,
        "format": "bestaudio[ext=m4a]/bestaudio/worst[acodec!=none]/best",
        "outtmpl": str(lesson_dir / "raw_media.%(ext)s"),
        "progress_hooks": [_progress_hook],
    }

    try:
        with yt_dlp.YoutubeDL(dl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
            if isinstance(info, dict) and not video_title:
                video_title = str(info.get("title") or "").strip()
    except Exception as exc:
        raise RuntimeError(_translate_ytdlp_error(exc)) from exc

    raw_candidates = sorted(lesson_dir.glob("raw_media.*"))
    raw_media = next((p for p in raw_candidates if p.is_file()), None)
    if raw_media is None:
        raise RuntimeError("ההורדה הסתיימה אך לא נמצא קובץ מדיה בתיקיית השיעור.")

    ffmpeg_info = check_ffmpeg()
    if ffmpeg_info["available"]:
        compress_audio_ffmpeg(raw_media, mp3_path, trim_silence=trim_silence, progress_cb=progress_cb)
        for p in raw_candidates:
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass
        final_audio = mp3_path
        warning = ""
    else:
        ext = raw_media.suffix.lower()
        target = mp3_path if ext == ".mp3" else (lesson_dir / f"audio{ext}")
        os.replace(raw_media, target)
        final_audio = target
        warning = ffmpeg_info["install_hint_he"]

    duration_sec = probe_audio_duration(final_audio)
    return {
        "source": "zoom_audio",
        "audio_path": final_audio,
        "duration_sec": duration_sec,
        "title": video_title,
        "warning": warning,
    }


def ingest_local_upload(
    upload_path: Path,
    original_filename: str,
    lesson_dir: Path,
    *,
    trim_silence: bool = True,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Ingest a locally uploaded transcript (.vtt/.srt/.txt) or media file (.mp3/.mp4/.m4a/.wav)."""
    lesson_dir.mkdir(parents=True, exist_ok=True)
    ext = Path(original_filename).suffix.lower()

    if ext in {".vtt", ".srt", ".txt"}:
        raw_content = upload_path.read_text(encoding="utf-8", errors="ignore")
        parsed = parse_vtt_or_srt(raw_content) if ext in {".vtt", ".srt"} else raw_content.strip()
        raw_path = lesson_dir / "transcript_raw.txt"
        save_text_atomic(raw_path, parsed)
        try:
            upload_path.unlink(missing_ok=True)
        except OSError:
            pass
        return {
            "source": "uploaded_transcript",
            "transcript_raw_path": raw_path,
            "audio_path": None,
            "duration_sec": None,
        }

    mp3_path = lesson_dir / "audio.mp3"
    ffmpeg_info = check_ffmpeg()
    if ffmpeg_info["available"]:
        compress_audio_ffmpeg(upload_path, mp3_path, trim_silence=trim_silence, progress_cb=progress_cb)
        try:
            upload_path.unlink(missing_ok=True)
        except OSError:
            pass
        final_audio = mp3_path
        warning = ""
    else:
        target = mp3_path if ext == ".mp3" else (lesson_dir / f"audio{ext or '.bin'}")
        os.replace(upload_path, target)
        final_audio = target
        warning = ffmpeg_info["install_hint_he"]

    return {
        "source": "uploaded_audio",
        "audio_path": final_audio,
        "duration_sec": probe_audio_duration(final_audio),
        "warning": warning,
    }
