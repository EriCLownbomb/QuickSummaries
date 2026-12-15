from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any


_INVALID_SLUG_CHARS_RE = re.compile(r"[^\u0590-\u05FFA-Za-z0-9_-]+")
_MULTI_HYPHEN_RE = re.compile(r"-{2,}")


def slugify(text: str, fallback: str = "item", max_len: int = 64) -> str:
    """Create a filesystem-safe slug supporting Hebrew and ASCII letters."""
    raw = (text or "").strip()
    # Strip path traversal patterns explicitly
    cleaned = raw.replace("..", " ").replace("/", " ").replace("\\", " ")
    cleaned = _INVALID_SLUG_CHARS_RE.sub("-", cleaned)
    cleaned = _MULTI_HYPHEN_RE.sub("-", cleaned).strip("-_.")

    if not cleaned:
        digest = hashlib.sha1((raw or fallback).encode("utf-8")).hexdigest()[:8]
        return f"{fallback}-{digest}"

    if len(cleaned) > max_len:
        digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:6]
        trimmed = cleaned[: max(1, max_len - 7)].rstrip("-_.")
        return f"{trimmed}-{digest}" if trimmed else f"{fallback}-{digest}"

    return cleaned


def safe_lesson_dir(workspace_dir: Path, course_slug: str, lesson_slug: str) -> Path:
    """Resolve <workspace>/<course_slug>/<lesson_slug> safely inside workspace_dir."""
    root = workspace_dir.resolve()
    c_slug = slugify(course_slug, fallback="course")
    l_slug = slugify(lesson_slug, fallback="lesson")

    if not c_slug or c_slug in {".", ".."} or not l_slug or l_slug in {".", ".."}:
        raise ValueError("Invalid course or lesson slug.")

    target = (root / c_slug / l_slug).resolve()
    if not target.is_relative_to(root) or target == root:
        raise ValueError("Resolved lesson path escapes workspace directory.")
    return target


def safe_subpath(base_dir: Path, filename: str) -> Path:
    """Resolve a single filename strictly inside base_dir (no directory traversal)."""
    root = base_dir.resolve()
    clean_name = Path(filename).name
    if not clean_name or clean_name in {".", ".."} or clean_name != filename:
        raise ValueError(f"Invalid artifact filename: {filename!r}")
    target = (root / clean_name).resolve()
    if not target.is_relative_to(root) or target.parent != root:
        raise ValueError(f"Path traversal blocked for {filename!r}")
    return target


def estimate_tokens(text: str) -> int:
    """Hebrew-calibrated token estimator (~3.2 chars per token on mixed HE/EN)."""
    if not text or not text.strip():
        return 0
    return max(1, round(len(text) / 3.2))


def save_text_atomic(path: Path, content: str, encoding: str = "utf-8") -> None:
    """Atomically write text content to disk via temporary file + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding=encoding) as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def save_json_atomic(path: Path, data: Any) -> None:
    """Atomically write JSON data with readable UTF-8 formatting."""
    serialized = json.dumps(data, ensure_ascii=False, indent=2)
    save_text_atomic(path, serialized + "\n", encoding="utf-8")


def load_json(path: Path, default: Any = None) -> Any:
    """Load JSON safely, returning default if file is missing or corrupt."""
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def parse_batch_lines(raw_text: str, default_course: str = "כללי") -> list[dict[str, str]]:
    """
    Parse batch Zoom input lines:
      URL
      URL | Passcode
      URL | Passcode | Course
      URL | Passcode | Course | Lesson
    Ignores blank lines and '#' comment lines.
    """
    entries: list[dict[str, str]] = []
    fallback_course = (default_course or "כללי").strip() or "כללי"

    for line in (raw_text or "").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue

        parts = [p.strip() for p in stripped.split("|")]
        url = parts[0] if len(parts) >= 1 else ""
        if not url:
            continue

        passcode = parts[1] if len(parts) >= 2 else ""
        course = parts[2] if len(parts) >= 3 and parts[2] else fallback_course
        lesson_num = len(entries) + 1
        lesson = parts[3] if len(parts) >= 4 and parts[3] else f"שיעור {lesson_num}"

        entries.append(
            {
                "url": url,
                "passcode": passcode,
                "course_name": course,
                "lesson_name": lesson,
            }
        )

    return entries
