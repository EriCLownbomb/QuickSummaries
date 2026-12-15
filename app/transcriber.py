from __future__ import annotations

import ctypes
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable

from app.downloader import probe_audio_duration


_MODEL_LOCK = threading.Lock()
_MODEL_CACHE: dict[tuple[str, str, str], Any] = {}

_TIMESTAMP_LINE_RE = re.compile(
    r"^\s*(?:\d{1,2}:)?\d{2}:\d{2}[.,]\d{3}\s*-->\s*(?:\d{1,2}:)?\d{2}:\d{2}[.,]\d{3}.*$"
)
_INLINE_TIMESTAMP_RE = re.compile(r"\[(?:\d{1,2}:)?\d{2}:\d{2}(?:[.,]\d{1,3})?\]")
_HTML_TAG_RE = re.compile(r"<[^>]+>")

# Hesitation fillers with strict Hebrew/ASCII letter boundaries so real words (אמת, אהבה, אמא, אם) are untouched.
_FILLER_RE = re.compile(
    r"(?<![\u0590-\u05FFA-Za-z0-9_])"
    r"(?:אממ+|אהה+|אהמ+|הממ+|אמ|umm+|uhh+|uh|erm+|hmm+)"
    r"(?![\u0590-\u05FFA-Za-z0-9_])",
    re.IGNORECASE,
)

# Consecutive identical word stutters (non-numeric words only, e.g. "אז אז אז" -> "אז")
_STUTTER_WORD_RE = re.compile(
    r"(?<![\u0590-\u05FFA-Za-z0-9_])"
    r"([\u0590-\u05FFA-Za-z][\u0590-\u05FFA-Za-z'\"׳״-]*)"
    r"(?:\s+\1){1,}"
    r"(?![\u0590-\u05FFA-Za-z0-9_])"
)

# Consecutive repeated phrases (2-12 words) typical of Whisper loop hallucinations
_REPEATED_PHRASE_RE = re.compile(
    r"(?<!\S)((?:\S+\s+){1,11}\S+)(?:\s+\1){1,}(?!\S)"
)


_DLL_DIR_HANDLES: list[Any] = []
_NVIDIA_DLLS_REGISTERED = False


def _register_nvidia_dll_dirs() -> None:
    """Register nvidia/*/bin DLL folders from site-packages on Windows if installed."""
    global _NVIDIA_DLLS_REGISTERED
    if _NVIDIA_DLLS_REGISTERED or sys.platform != "win32":
        return
    _NVIDIA_DLLS_REGISTERED = True

    add_dll_dir = getattr(os, "add_dll_directory", None)
    candidate_roots = [Path(p) for p in sys.path if p]
    seen: set[str] = set()
    for root in candidate_roots:
        nvidia_dir = root / "nvidia"
        if not nvidia_dir.is_dir():
            continue
        for bin_dir in nvidia_dir.glob("*/bin"):
            if bin_dir.is_dir():
                b_str = str(bin_dir.resolve())
                if b_str in seen:
                    continue
                seen.add(b_str)
                if add_dll_dir is not None:
                    try:
                        _DLL_DIR_HANDLES.append(add_dll_dir(b_str))
                    except OSError:
                        pass
                if b_str not in os.environ.get("PATH", ""):
                    os.environ["PATH"] = b_str + os.pathsep + os.environ.get("PATH", "")


def _cuda_libraries_loadable() -> bool:
    """Verify CUDA 12 cuBLAS shared library is actually loadable before choosing GPU."""
    _register_nvidia_dll_dirs()
    if sys.platform == "win32":
        for dll_name in ("cublas64_12.dll",):
            try:
                ctypes.WinDLL(dll_name)
            except OSError:
                return False
        return True
    try:
        ctypes.CDLL("libcublas.so.12")
        return True
    except OSError:
        return False


def _is_cuda_runtime_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return any(
        tok in msg
        for tok in (
            "cublas",
            "cudnn",
            "cudart",
            "cuda",
            "nvcuda",
            ".dll",
            "out of memory",
            "float16",
        )
    )


def detect_whisper_runtime() -> dict[str, Any]:
    """Inspect faster-whisper and ctranslate2 CUDA/CPU availability safely."""
    fw_spec = importlib.util.find_spec("faster_whisper")
    ct2_spec = importlib.util.find_spec("ctranslate2")
    available = fw_spec is not None and ct2_spec is not None

    cuda_available = False
    cuda_count = 0
    cuda_note = ""
    if ct2_spec is not None:
        try:
            import ctranslate2  # type: ignore

            cuda_count = int(ctranslate2.get_cuda_device_count())
            if cuda_count > 0:
                if _cuda_libraries_loadable():
                    cuda_available = True
                else:
                    cuda_available = False
                    cuda_note = (
                        "זוהה כרטיס NVIDIA אך חסרות ספריות CUDA 12 (cublas64_12.dll) — "
                        "עובר אוטומטית לתמלול על CPU (int8)."
                    )
        except Exception:
            cuda_available = False
            cuda_count = 0

    device = "cuda" if cuda_available else "cpu"
    compute_type = "float16" if cuda_available else "int8"
    return {
        "available": available,
        "cuda_available": cuda_available,
        "cuda_device_count": cuda_count,
        "device": device,
        "compute_type": compute_type,
        "cuda_note": cuda_note,
    }


def _get_whisper_model(model_name: str, device: str, compute_type: str) -> Any:
    key = (model_name, device, compute_type)
    with _MODEL_LOCK:
        if key in _MODEL_CACHE:
            return _MODEL_CACHE[key]
        try:
            from faster_whisper import WhisperModel  # type: ignore
        except ImportError as exc:
            raise RuntimeError(
                "חבילת faster-whisper אינה מותקנת. הריצו: pip install faster-whisper"
            ) from exc

        model = WhisperModel(model_name, device=device, compute_type=compute_type)
        _MODEL_CACHE[key] = model
        return model


def format_mmss(seconds: float | None) -> str:
    if seconds is None or seconds < 0:
        return "00:00"
    total = int(seconds)
    hours, rem = divmod(total, 3600)
    mins, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours:02d}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


def decode_audio_16k_mono(audio_path: Path, sampling_rate: int = 16000):
    """
    Decode audio to a 16kHz mono float32 NumPy array without calling
    faster_whisper.audio.decode_audio (which passes metadata_errors='ignore'
    to av.open() and crashes on PyAV >= 16).
    Uses ffmpeg pipe when available, with a clean PyAV fallback.
    """
    import numpy as np  # type: ignore

    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        cmd = [
            ffmpeg,
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-threads",
            "0",
            "-i",
            str(audio_path),
            "-f",
            "f32le",
            "-ac",
            "1",
            "-acodec",
            "pcm_f32le",
            "-ar",
            str(sampling_rate),
            "-",
        ]
        proc = subprocess.run(cmd, capture_output=True, check=False)
        if proc.returncode == 0 and proc.stdout:
            return np.frombuffer(proc.stdout, dtype=np.float32).copy()

    # Fallback: PyAV without the removed metadata_errors kwarg
    import av  # type: ignore

    resampler = av.audio.resampler.AudioResampler(
        format="s16",
        layout="mono",
        rate=sampling_rate,
    )
    chunks: list[bytes] = []
    with av.open(str(audio_path), mode="r") as container:
        for frame in container.decode(audio=0):
            for resampled in resampler.resample(frame):
                chunks.append(resampled.to_ndarray().tobytes())
        for resampled in resampler.resample(None):
            chunks.append(resampled.to_ndarray().tobytes())

    if not chunks:
        return np.zeros(0, dtype=np.float32)
    pcm_s16 = np.frombuffer(b"".join(chunks), dtype=np.int16)
    return pcm_s16.astype(np.float32) / 32768.0


def transcribe_local(
    audio_path: Path,
    *,
    model_name: str = "ivrit-ai/whisper-large-v3-turbo-ct2",
    language: str = "he",
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
) -> tuple[str, float]:
    """
    Transcribe audio locally 100% free via faster-whisper + Silero VAD.
    Auto-detects CUDA float16 and falls back seamlessly to CPU int8 if CUDA DLLs are missing.
    """
    runtime = detect_whisper_runtime()
    if not runtime["available"]:
        raise RuntimeError(
            "faster-whisper לא מותקן. הריצו: pip install faster-whisper (או בחרו במנוע Groq Whisper בהגדרות)."
        )

    audio_array = decode_audio_16k_mono(audio_path, sampling_rate=16000)
    total_duration = (len(audio_array) / 16000.0) if len(audio_array) > 0 else (probe_audio_duration(audio_path) or 0.0)

    def _run_on(device: str, compute_type: str) -> tuple[str, float]:
        if progress_cb:
            dev_label = "GPU (CUDA float16)" if device == "cuda" else "CPU (int8)"
            progress_cb(
                {
                    "stage": "transcribing",
                    "progress": 5.0,
                    "message": f"טוען מודל תמלול מקומי ({model_name}) על {dev_label}...",
                }
            )

        model = _get_whisper_model(model_name, device, compute_type)
        segments, info = model.transcribe(
            audio_array,
            language=language or "he",
            beam_size=5,
            vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 600},
            condition_on_previous_text=False,
        )

        detected_duration = float(getattr(info, "duration", 0.0) or total_duration or 0.0)
        lines: list[str] = []
        last_emit = 0.0

        for seg in segments:
            txt = (getattr(seg, "text", "") or "").strip()
            start = float(getattr(seg, "start", 0.0) or 0.0)
            end = float(getattr(seg, "end", start) or start)
            if txt:
                lines.append(f"[{format_mmss(start)}] {txt}")

            now = time.monotonic()
            if progress_cb and (now - last_emit >= 0.5):
                last_emit = now
                pct = min(98.0, (end / detected_duration * 100.0)) if detected_duration > 0 else 50.0
                progress_cb(
                    {
                        "stage": "transcribing",
                        "progress": round(pct, 1),
                        "current_sec": end,
                        "total_sec": detected_duration,
                        "message": (
                            f"מתמלל מקומית ({dev_label}): {format_mmss(end)} / {format_mmss(detected_duration)}"
                            if detected_duration > 0
                            else f"מתמלל מקומית ({dev_label}): {format_mmss(end)}"
                        ),
                    }
                )

        raw_transcript = "\n".join(lines)
        if progress_cb:
            progress_cb(
                {
                    "stage": "transcribing",
                    "progress": 100.0,
                    "current_sec": detected_duration,
                    "total_sec": detected_duration,
                    "message": "התמלול המקומי הושלם — מנקה ומאחד טקסט...",
                }
            )
        return raw_transcript, detected_duration

    device = runtime["device"]
    compute_type = runtime["compute_type"]
    try:
        return _run_on(device, compute_type)
    except Exception as exc:
        if device == "cuda" and _is_cuda_runtime_error(exc):
            if progress_cb:
                progress_cb(
                    {
                        "stage": "transcribing",
                        "progress": 5.0,
                        "message": "ספריות CUDA 12 (cublas64_12.dll) לא זמינות — עובר אוטומטית לתמלול על CPU (int8)...",
                    }
                )
            return _run_on("cpu", "int8")
        raise


def _split_audio_chunks(audio_path: Path, chunk_seconds: int = 2400) -> list[Path]:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return [audio_path]
    tmp_dir = Path(tempfile.mkdtemp(prefix="z2g_groq_chunks_"))
    pattern = tmp_dir / "chunk_%03d.mp3"
    proc = subprocess.run(
        [
            ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(audio_path),
            "-f",
            "segment",
            "-segment_time",
            str(chunk_seconds),
            "-c",
            "copy",
            str(pattern),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    chunks = sorted(tmp_dir.glob("chunk_*.mp3"))
    if proc.returncode != 0 or not chunks:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        return [audio_path]
    return chunks


def transcribe_groq(
    audio_path: Path,
    *,
    api_key: str,
    language: str = "he",
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
) -> tuple[str, float]:
    """Optional cloud Whisper engine using Groq's free whisper-large-v3-turbo endpoint."""
    if not api_key:
        raise RuntimeError("חסר מפתח GROQ_API_KEY לביצוע תמלול ב-Groq Whisper.")
    try:
        from openai import OpenAI  # type: ignore
    except ImportError as exc:
        raise RuntimeError("חבילת openai אינה מותקנת. הריצו: pip install openai") from exc

    client = OpenAI(api_key=api_key, base_url="https://api.groq.com/openai/v1")
    total_duration = probe_audio_duration(audio_path) or 0.0
    max_bytes = 24 * 1024 * 1024

    chunks = [audio_path]
    cleanup_dir: Path | None = None
    if audio_path.stat().st_size > max_bytes:
        chunks = _split_audio_chunks(audio_path)
        if chunks and chunks[0] != audio_path:
            cleanup_dir = chunks[0].parent

    all_lines: list[str] = []
    offset_sec = 0.0
    try:
        for idx, chunk in enumerate(chunks, start=1):
            if progress_cb:
                pct = round((idx - 1) / max(1, len(chunks)) * 100.0, 1)
                progress_cb(
                    {
                        "stage": "transcribing",
                        "progress": pct,
                        "message": f"מתמלל באמצעות Groq Whisper (חלק {idx}/{len(chunks)})...",
                    }
                )
            with chunk.open("rb") as f:
                resp = client.audio.transcriptions.create(
                    model="whisper-large-v3-turbo",
                    file=f,
                    language=language or "he",
                    response_format="verbose_json",
                )
            segs = getattr(resp, "segments", None) or []
            if segs:
                for s in segs:
                    start = float(s.get("start", 0.0) if isinstance(s, dict) else getattr(s, "start", 0.0))
                    txt = (s.get("text", "") if isinstance(s, dict) else getattr(s, "text", "")) or ""
                    txt = txt.strip()
                    if txt:
                        all_lines.append(f"[{format_mmss(offset_sec + start)}] {txt}")
            else:
                txt = (getattr(resp, "text", "") or "").strip()
                if txt:
                    all_lines.append(txt)
            chunk_dur = probe_audio_duration(chunk) or 0.0
            offset_sec += chunk_dur
    finally:
        if cleanup_dir is not None:
            shutil.rmtree(cleanup_dir, ignore_errors=True)

    return "\n".join(all_lines), (total_duration or offset_sec)


def clean_transcript(raw_text: str) -> str:
    """
    Deterministic 0-token local transcript cleaner & compactor:
    - Strips VTT/SRT metadata, inline tags, and timestamps
    - Removes standalone Hebrew/English hesitation fillers without touching real words
    - Collapses word stutters and repeated phrase hallucinations
    - Merges broken lines into readable paragraphs (~4-6 sentences / ~550 chars)
    """
    if not raw_text or not raw_text.strip():
        return ""

    text = raw_text.lstrip("\ufeff")
    raw_lines = text.splitlines()
    cleaned_lines: list[str] = []
    prev_norm_line = ""

    for raw_line in raw_lines:
        line = raw_line.strip()
        if not line:
            continue
        upper = line.upper()
        if upper.startswith("WEBVTT") or upper.startswith("KIND:") or upper.startswith("LANGUAGE:") or upper == "NOTE":
            continue
        if line.isdigit() or _TIMESTAMP_LINE_RE.match(line):
            continue

        line = _INLINE_TIMESTAMP_RE.sub("", line)
        line = _HTML_TAG_RE.sub("", line)
        line = _FILLER_RE.sub(" ", line)

        # Clean orphan punctuation created by filler stripping
        line = re.sub(r"\s+([,.;:!?])", r"\1", line)
        line = re.sub(r"([,.;:!?])\s*,\s*", r"\1 ", line)
        line = re.sub(r"^[,.;:]+\s*", "", line)
        line = re.sub(r"\s+", " ", line).strip()

        if not line:
            continue

        # Collapse stutters & phrase loops
        line = _STUTTER_WORD_RE.sub(r"\1", line)
        line = _REPEATED_PHRASE_RE.sub(r"\1", line)
        line = re.sub(r"\s+", " ", line).strip()

        if not line:
            continue
        if line == prev_norm_line:
            continue

        prev_norm_line = line
        cleaned_lines.append(line)

    if not cleaned_lines:
        return ""

    # Merge short broken lines into coherent paragraphs
    paragraphs: list[str] = []
    buf: list[str] = []
    buf_len = 0
    sentence_count = 0

    for line in cleaned_lines:
        buf.append(line)
        buf_len += len(line) + 1
        if line.endswith((".", "!", "?", ":")):
            sentence_count += 1

        if (sentence_count >= 5 and buf_len >= 280) or buf_len >= 550:
            para = " ".join(buf)
            para = _STUTTER_WORD_RE.sub(r"\1", para)
            para = _REPEATED_PHRASE_RE.sub(r"\1", para)
            paragraphs.append(re.sub(r"\s+", " ", para).strip())
            buf = []
            buf_len = 0
            sentence_count = 0

    if buf:
        para = " ".join(buf)
        para = _STUTTER_WORD_RE.sub(r"\1", para)
        para = _REPEATED_PHRASE_RE.sub(r"\1", para)
        paragraphs.append(re.sub(r"\s+", " ", para).strip())

    return "\n\n".join(paragraphs)
