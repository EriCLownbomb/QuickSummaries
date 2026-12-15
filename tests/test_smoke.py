from __future__ import annotations

import json
import re
import subprocess
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.ai_engine import extract_and_parse_json
from app.compiler import compile_guide, sanitize_svg, validate_math_expr, wrap_html_preserving_tags, wrap_ltr_bdi
from app.config import settings_manager
from app.downloader import parse_vtt_or_srt
from app.main import app, queue_worker
from app.transcriber import clean_transcript
from app.utils import parse_batch_lines, slugify


FIXTURE_PATH = Path(__file__).resolve().parent / "fixtures" / "mock_guide_data.json"


def _load_fixture() -> dict:
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


# ==============================================================================
# 1. Deterministic <bdi dir="ltr"> Wrapping & Edge Cases
# ==============================================================================


def test_bdi_wrapping_hebrew_english_and_prefixes():
    out = str(wrap_ltr_bdi("נשתמש ב-SPSS ונחשב Cronbach's Alpha."))
    assert 'ב-<bdi dir="ltr">SPSS</bdi>' in out
    assert '<bdi dir="ltr">Cronbach&#x27;s Alpha</bdi>.' in out or '<bdi dir="ltr">Cronbach\'s Alpha</bdi>.' in out
    assert "<bdi dir=\"ltr\">ב-" not in out


def test_bdi_negative_numbers_vs_hebrew_hyphenated_numbers():
    out = str(wrap_ltr_bdi("המדד עלה ב-5 נקודות מ-10 ל-20 לעומת ערך שלילי -2.5 או ירידה של -15%"))
    # Hebrew hyphenated numbers MUST NOT be wrapped as negative numbers
    assert '<bdi dir="ltr">-5</bdi>' not in out
    assert '<bdi dir="ltr">-10</bdi>' not in out
    assert '<bdi dir="ltr">-20</bdi>' not in out
    assert "ב-5" in out
    assert "מ-10" in out
    # Real negative numbers MUST be wrapped
    assert '<bdi dir="ltr">-2.5</bdi>' in out
    assert '<bdi dir="ltr">-15%</bdi>' in out


def test_bdi_formulas_and_menu_paths_escaped_safely():
    out = str(wrap_ltr_bdi("בדרך Analyze -> Scale -> Reliability Analysis נקבל p < .001 וגם r = -0.74 וגם 0.70 <= α <= 0.90"))
    assert '<bdi dir="ltr">Analyze -&gt; Scale -&gt; Reliability Analysis</bdi>' in out
    assert '<bdi dir="ltr">p &lt; .001</bdi>' in out
    assert '<bdi dir="ltr">r = -0.74</bdi>' in out
    assert '<bdi dir="ltr">0.70 &lt;= α &lt;= 0.90</bdi>' in out


def test_bdi_html_escaping_and_preserve_tags():
    xss_escaped = str(wrap_ltr_bdi('<script>alert("x")</script> SPSS'))
    assert "<script>" not in xss_escaped
    assert "&lt;" in xss_escaped and "&gt;" in xss_escaped
    assert "script&gt;alert" not in xss_escaped

    html_frag = '<p>ב-SPSS נריץ:</p><pre><code>RELIABILITY /VARIABLES=q1.</code></pre><svg><text>SPSS</text></svg>'
    wrapped = wrap_html_preserving_tags(html_frag)
    assert 'ב-<bdi dir="ltr">SPSS</bdi>' in wrapped
    assert '<pre><code>RELIABILITY /VARIABLES=q1.</code></pre>' in wrapped
    assert '<svg><text>SPSS</text></svg>' in wrapped


# ==============================================================================
# 2. SVG Sanitizer & Safe Math Validator
# ==============================================================================


def test_svg_sanitizer_strips_dangerous_nodes_and_attrs():
    dirty_svg = (
        '<svg viewBox="0 0 100 50" onclick="alert(1)">'
        '<script>evil()</script>'
        '<foreignObject><div>bad</div></foreignObject>'
        '<a href="javascript:alert(2)"><rect x="0" y="0" width="20" height="20"/></a>'
        '<text x="10" y="20">OK</text>'
        '</svg>'
    )
    cleaned = sanitize_svg(dirty_svg)
    assert "<svg" in cleaned
    assert "<script" not in cleaned.lower()
    assert "foreignobject" not in cleaned.lower()
    assert "onclick" not in cleaned.lower()
    assert "javascript:" not in cleaned.lower()
    assert 'role="img"' in cleaned
    assert "OK" in cleaned


def test_validate_math_expr():
    assert validate_math_expr("(k * r_bar) / (1 + (k - 1) * r_bar)")
    assert validate_math_expr("round(sqrt(abs(a - b)), 2)")
    assert not validate_math_expr("eval('1+1')")
    assert not validate_math_expr("window.location='x'")
    assert not validate_math_expr("a + b; alert(1)")


# ==============================================================================
# 3. Transcript Cleaner, VTT Parser & Batch Line Parser
# ==============================================================================


def test_vtt_parser_and_transcript_cleaner():
    vtt = """WEBVTT
Kind: captions
Language: he

00:00:01.000 --> 00:00:03.000
<v מרצה>שלום לכולם אממ אנחנו נלמד היום על אמת ואהבה בסטטיסטיקה.</v>

00:00:03.500 --> 00:00:05.500
שלום לכולם אממ אנחנו נלמד היום על אמת ואהבה בסטטיסטיקה.

00:00:06.000 --> 00:00:09.000
אז אז אז זה זה זה מדד Cronbach's Alpha שחשוב מאוד שחשוב מאוד שחשוב מאוד במחקר.
"""
    parsed = parse_vtt_or_srt(vtt)
    assert "WEBVTT" not in parsed
    assert "-->" not in parsed
    assert "<v" not in parsed
    assert parsed.count("בסטטיסטיקה.") == 1

    cleaned = clean_transcript(parsed)
    assert "אממ" not in cleaned
    assert "אמת" in cleaned
    assert "אהבה" in cleaned
    assert "אז אז" not in cleaned
    assert "זה זה" not in cleaned
    assert cleaned.count("שחשוב מאוד") == 1


def test_parse_batch_lines():
    raw = """
    # הערה להתעלמות
    https://zoom.us/rec/share/aaa
    https://zoom.us/rec/share/bbb | Pass123
    https://zoom.us/rec/share/ccc | Pass456 | פסיכולוגיה | שיעור מבוא
    """
    entries = parse_batch_lines(raw, default_course="סטטיסטיקה")
    assert len(entries) == 3
    assert entries[0]["course_name"] == "סטטיסטיקה"
    assert entries[0]["lesson_name"] == "שיעור 1"
    assert entries[1]["passcode"] == "Pass123"
    assert entries[2]["course_name"] == "פסיכולוגיה"
    assert entries[2]["lesson_name"] == "שיעור מבוא"


def test_slugify_handles_hebrew_and_blocks_traversal():
    assert "שיטות" in slugify("שיטות מחקר 1")
    s = slugify("../../etc/passwd")
    assert ".." not in s and "/" not in s and "\\" not in s


# ==============================================================================
# 4. Guide Compilation, Offline Purity & JS Syntax Checks
# ==============================================================================


def test_compile_guide_standalone_html(tmp_path: Path):
    data = _load_fixture()
    out_file = tmp_path / "guide.html"
    compiled = compile_guide(data, output_path=out_file, lesson_slug="lesson-4")

    assert out_file.exists()
    assert '<html lang="he" dir="rtl">' in compiled
    assert "נתוני המחשה לימודיים" in compiled
    assert "מידע מנהלתי קריטי" in compiled
    assert "מפתח תשובות מנומק להדפסה" in compiled
    assert "@media print" in compiled
    assert "beforeprint" in compiled
    assert "localStorage" in compiled
    assert 'ב-<bdi dir="ltr">SPSS</bdi>' in compiled
    assert 'ב-<bdi dir="ltr">-5</bdi>' not in compiled

    # Verify zero external CDN dependencies
    assert not re.search(r'<link[^>]+href=["\']https?://', compiled, re.IGNORECASE)
    assert not re.search(r'<script[^>]+src=["\']https?://', compiled, re.IGNORECASE)
    assert "@import" not in compiled

    # Verify zero dynamic JS execution
    assert "eval(" not in compiled
    assert "new Function(" not in compiled

    # Verify inline JS and dashboard app.js pass Node syntax check if node is present
    scripts = re.findall(r"<script(?![^>]*application/json)[^>]*>([\s\S]*?)</script>", compiled)
    assert len(scripts) == 1
    js_tmp = tmp_path / "guide_inline.js"
    js_tmp.write_text(scripts[0], encoding="utf-8")

    node_check = subprocess.run(["node", "--check", str(js_tmp)], capture_output=True, text=True, check=False)
    assert node_check.returncode == 0, node_check.stderr

    app_js = Path(__file__).resolve().parent.parent / "app" / "static" / "app.js"
    node_app_check = subprocess.run(["node", "--check", str(app_js)], capture_output=True, text=True, check=False)
    assert node_app_check.returncode == 0, node_app_check.stderr


def test_extract_and_parse_json_with_fences():
    raw = "הנה התוצאה:\n```json\n" + json.dumps(_load_fixture(), ensure_ascii=False) + "\n```\nבהצלחה!"
    parsed = extract_and_parse_json(raw)
    assert parsed["course_name"] == "שיטות מחקר כמותיות"
    assert len(parsed["quiz"]) == 6


# ==============================================================================
# 5. FastAPI API & Zero-API End-to-End Flow
# ==============================================================================


def test_fastapi_health_settings_and_manual_e2e(tmp_path: Path):
    orig_ws = settings_manager.workspace_dir
    settings_manager.set_workspace_dir(tmp_path)
    queue_worker.reload_workspace()

    try:
        with TestClient(app) as client:
            # 1. Health endpoint
            r_health = client.get("/api/health")
            assert r_health.status_code == 200
            h = r_health.json()
            assert h["status"] == "ok"
            assert "ffmpeg" in h
            assert "yt_dlp" in h
            assert "faster_whisper" in h
            assert "device" in h["faster_whisper"]
            assert "compute_type" in h["faster_whisper"]
            assert "ai" in h

            # 2. Settings mask & update
            r_set = client.post(
                "/api/settings",
                json={"ai_provider": "manual", "rpm_delay_seconds": 7, "gemini_api_key": "secret-test-key"},
            )
            assert r_set.status_code == 200
            pub = r_set.json()
            assert pub["ai_provider"] == "manual"
            assert pub["rpm_delay_seconds"] == 7
            assert pub["has_gemini_key"] is True
            assert "secret-test-key" not in json.dumps(pub)

            # 3. Upload a mock .vtt transcript in Zero-API manual mode
            vtt_bytes = (
                "WEBVTT\n\n"
                "00:00:01.000 --> 00:00:05.000\n"
                "שלום לכולם אממ היום נלמד על מהימנות פנימית Cronbach's Alpha ב-SPSS וכיצד מפרשים את התוצאה.\n"
            ).encode("utf-8")

            r_up = client.post(
                "/api/jobs/upload",
                files={"file": ("lecture4.vtt", vtt_bytes, "text/vtt")},
                data={
                    "course_name": "שיטות מחקר",
                    "lesson_name": "שיעור 4",
                    "force_local_whisper": "false",
                    "manual_mode": "true",
                },
            )
            assert r_up.status_code == 200
            job_id = r_up.json()["job"]["id"]

            # Poll briefly until background worker hits awaiting_manual_json
            status = ""
            for _ in range(40):
                r_jobs = client.get("/api/jobs")
                assert r_jobs.status_code == 200
                match = [j for j in r_jobs.json()["jobs"] if j["id"] == job_id]
                if match and match[0]["status"] == "awaiting_manual_json":
                    status = match[0]["status"]
                    break
                time.sleep(0.1)

            assert status == "awaiting_manual_json"

            # 4. Retrieve Zero-API prompt bundle
            r_prompt = client.get(f"/api/jobs/{job_id}/prompt")
            assert r_prompt.status_code == 200
            prompt_data = r_prompt.json()
            assert prompt_data["estimated_input_tokens"] > 50
            assert "Cronbach's Alpha" in prompt_data["full_prompt"]

            # 5. Submit mock JSON back to complete compilation (0 AI tokens)
            r_manual = client.post(
                f"/api/jobs/{job_id}/manual-json",
                json={"json_text": FIXTURE_PATH.read_text(encoding="utf-8")},
            )
            assert r_manual.status_code == 200
            completed_job = r_manual.json()["job"]
            assert completed_job["status"] == "completed"
            assert completed_job["checkpoints"]["has_clean_transcript"] is True
            assert completed_job["checkpoints"]["has_guide_data"] is True
            assert completed_job["checkpoints"]["has_guide_html"] is True
            assert completed_job["tokens"]["total_tokens"] == 0

            # 6. Verify guide HTML served & listed in library
            cs = completed_job["course_slug"]
            ls = completed_job["lesson_slug"]
            r_guide = client.get(f"/api/lessons/{cs}/{ls}/guide")
            assert r_guide.status_code == 200
            assert '<html lang="he" dir="rtl">' in r_guide.text

            r_lib = client.get("/api/lessons")
            assert r_lib.status_code == 200
            assert len(r_lib.json()["lessons"]) >= 1

            # 7. Path traversal check blocked
            r_bad = client.get(f"/api/lessons/{cs}/{ls}/artifact/../../secret.txt")
            assert r_bad.status_code in (400, 404)
    finally:
        settings_manager.set_workspace_dir(orig_ws)
        queue_worker.reload_workspace()


# ==============================================================================
# 6. Headless Browser Interactive Verification (Playwright)
# ==============================================================================


def test_compiled_guide_interactive_playwright(tmp_path: Path):
    playwright = pytest.importorskip("playwright.sync_api")
    data = _load_fixture()
    out_file = tmp_path / "guide_pw.html"
    compile_guide(data, output_path=out_file, lesson_slug="pw-test")

    errors: list[str] = []
    with playwright.sync_playwright() as p:
        try:
            browser = p.chromium.launch(headless=True)
        except Exception as exc:
            pytest.skip(f"Chromium unavailable in environment: {exc}")
        page = browser.new_page()
        page.on("pageerror", lambda err: errors.append(f"pageerror: {err}"))
        page.on("console", lambda msg: errors.append(f"console.{msg.type}: {msg.text}") if msg.type == "error" else None)

        page.goto(out_file.as_uri(), wait_until="load")

        # 1. Slider Calculator updates outputs, SVG bars & interpretation
        k_slider = page.locator("#lab-sec-1_k")
        assert k_slider.count() == 1
        before_val = page.locator("#lab-sec-1 .lab-metric-val").first.inner_text()
        k_slider.fill("12")
        k_slider.dispatch_event("input")
        after_val = page.locator("#lab-sec-1 .lab-metric-val").first.inner_text()
        assert before_val != after_val
        assert page.locator("#lab-sec-1 .lab-svg-wrap svg rect").count() >= 3

        # 2. Classifier Scenario option shows feedback
        page.locator("#lab-sec-2 .classifier-opt-btn").first.click()
        fb_class = page.locator("#lab-sec-2 .classifier-feedback").first.inner_text()
        assert "נכון" in fb_class

        # 3. Table Coder Simulator toggles cell & updates syntax
        syntax_before = page.locator("#lab-sec-3 code").inner_text()
        page.locator('#lab-sec-3 input[type="checkbox"]').first.click()
        syntax_after = page.locator("#lab-sec-3 code").inner_text()
        assert syntax_before != syntax_after
        assert "RECODE q2" in syntax_after
        assert page.locator("#lab-sec-3 td.cell-transformed").count() >= 1

        # 4. Quiz wrong answer shows BOTH wrong_hint and correct_explanation
        q0 = page.locator('.quiz-question-card[data-quiz-idx="0"]')
        q0.locator('input[type="radio"][value="1"]').check()
        q0.locator('[data-quiz-check="0"]').click()
        q0_fb = q0.locator(".quiz-feedback").inner_text()
        assert "מדוע המסיח שגוי" in q0_fb
        assert "גודל המדגם N" in q0_fb
        assert "התשובה הנכונה" in q0_fb

        # Quiz right answer
        q1 = page.locator('.quiz-question-card[data-quiz-idx="1"]')
        q1.locator('input[type="radio"][value="1"]').check()
        q1.locator('[data-quiz-check="1"]').click()
        assert "תשובה נכונה" in q1.locator(".quiz-feedback").inner_text()

        # 5. Checklist localStorage persistence across reload
        cb0 = page.locator('[data-check-input="0"]')
        cb0.check()
        assert "1 מתוך 6" in page.locator("#checklist-counter").inner_text()
        page.reload(wait_until="load")
        assert page.locator('[data-check-input="0"]').is_checked()
        assert "1 מתוך 6" in page.locator("#checklist-counter").inner_text()

        browser.close()

    assert errors == [], f"Console/Page errors detected: {errors}"


def test_checkpoint_resume_skips_finished_stages(tmp_path: Path, monkeypatch):
    from app import queue_worker as qw_mod
    from app.utils import safe_lesson_dir, save_json_atomic, save_text_atomic

    orig_ws = settings_manager.workspace_dir
    settings_manager.set_workspace_dir(tmp_path)
    queue_worker.reload_workspace()

    # Ensure neither downloader nor AI engine is ever called when checkpoints exist
    def fail_if_called(*_args, **_kwargs):
        raise AssertionError("Completed checkpoint stage should have been skipped!")

    monkeypatch.setattr(qw_mod, "acquire_zoom_lesson", fail_if_called)
    monkeypatch.setattr(qw_mod, "transcribe_local", fail_if_called)
    monkeypatch.setattr(qw_mod, "generate_guide_json", fail_if_called)

    try:
        ldir = safe_lesson_dir(tmp_path, "קורס בדיקה", "שיעור 1")
        save_text_atomic(
            ldir / "transcript_clean.txt",
            "זהו תמליל נקי מספיק ארוך כדי לדלג על הורדה ועל תמלול מקומי באופן מלא.",
        )
        save_json_atomic(ldir / "guide_data.json", _load_fixture())

        with TestClient(app) as client:
            client.post("/api/settings", json={"ai_provider": "gemini", "gemini_api_key": "dummy"})
            r_batch = client.post(
                "/api/jobs/batch",
                json={
                    "lines": "https://zoom.us/rec/share/checkpoint-demo | | קורס בדיקה | שיעור 1",
                    "default_course": "קורס בדיקה",
                },
            )
            assert r_batch.status_code == 200
            job_id = r_batch.json()["jobs"][0]["id"]

            final_job = None
            for _ in range(40):
                jobs = client.get("/api/jobs").json()["jobs"]
                match = [j for j in jobs if j["id"] == job_id]
                if match and match[0]["status"] in {"completed", "failed"}:
                    final_job = match[0]
                    break
                time.sleep(0.05)

            assert final_job is not None
            assert final_job["status"] == "completed"
            assert final_job["tokens"]["actual_input_tokens"] == 0
            assert final_job["tokens"]["actual_output_tokens"] == 0
            assert (ldir / "guide.html").exists()
    finally:
        settings_manager.set_workspace_dir(orig_ws)
        queue_worker.reload_workspace()


def test_launcher_port_fallback_and_startup():
    import os
    import socket
    import sys
    import urllib.request
    from app.launcher import _choose_port

    # Occupy a port and verify _choose_port falls back to a free port
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        busy_port = s.getsockname()[1]
        s.listen(1)
        chosen_port, already_running = _choose_port("127.0.0.1", busy_port)
        assert already_running is False
        assert chosen_port != busy_port

    # Launch app.launcher on a free port and verify /api/health and / respond 200
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        test_port = s.getsockname()[1]

    env = os.environ.copy()
    env["PORT"] = str(test_port)
    env["Z2G_NO_BROWSER"] = "1"
    proc = subprocess.Popen(
        [sys.executable, "-m", "app.launcher"],
        cwd=str(Path(__file__).resolve().parent.parent),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        ready = False
        for _ in range(40):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{test_port}/api/health", timeout=1) as resp:
                    if resp.status == 200:
                        ready = True
                        break
            except Exception:
                time.sleep(0.2)
        assert ready, "app.launcher did not become ready in time"
        with urllib.request.urlopen(f"http://127.0.0.1:{test_port}/", timeout=2) as resp:
            assert resp.status == 200
            html = resp.read().decode("utf-8")
            assert "Zoom2Guide Lite" in html
    finally:
        proc.terminate()
        proc.wait(timeout=5)


def test_decode_audio_16k_mono_ffmpeg_and_pyav_fallback(tmp_path: Path, monkeypatch):
    import shutil
    import numpy as np
    from app import transcriber

    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")

    mp3 = tmp_path / "tone.mp3"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=16000:duration=1",
            "-ac",
            "1",
            "-b:a",
            "32k",
            str(mp3),
        ],
        check=True,
        capture_output=True,
    )

    # Path 1: ffmpeg pipe decode
    arr_ff = transcriber.decode_audio_16k_mono(mp3)
    assert arr_ff.dtype == np.float32
    assert 14000 <= len(arr_ff) <= 18000

    # Path 2: PyAV fallback (must not pass metadata_errors='ignore' on PyAV >= 16)
    monkeypatch.setattr(transcriber.shutil, "which", lambda _cmd: None)
    arr_av = transcriber.decode_audio_16k_mono(mp3)
    assert arr_av.dtype == np.float32
    assert 14000 <= len(arr_av) <= 18000


def test_transcribe_local_cuda_dll_fallback_to_cpu(tmp_path: Path, monkeypatch):
    import types
    import numpy as np
    from app import transcriber

    dummy_audio = tmp_path / "dummy.mp3"
    dummy_audio.write_bytes(b"fake")

    monkeypatch.setattr(
        transcriber,
        "detect_whisper_runtime",
        lambda: {
            "available": True,
            "cuda_available": True,
            "cuda_device_count": 1,
            "device": "cuda",
            "compute_type": "float16",
            "cuda_note": "",
        },
    )
    monkeypatch.setattr(transcriber, "decode_audio_16k_mono", lambda _p, sampling_rate=16000: np.zeros(16000, dtype=np.float32))

    calls: list[tuple[str, str]] = []

    class FakeCudaModel:
        def transcribe(self, *_args, **_kwargs):
            raise RuntimeError("Library cublas64_12.dll is not found or cannot be loaded")

    class FakeCpuModel:
        def transcribe(self, *_args, **_kwargs):
            seg = types.SimpleNamespace(start=0.0, end=1.0, text="שלום מהרצאה")
            info = types.SimpleNamespace(duration=1.0)
            return [seg], info

    def fake_get_model(_name: str, device: str, compute_type: str):
        calls.append((device, compute_type))
        return FakeCudaModel() if device == "cuda" else FakeCpuModel()

    monkeypatch.setattr(transcriber, "_get_whisper_model", fake_get_model)

    text, dur = transcriber.transcribe_local(dummy_audio)
    assert calls == [("cuda", "float16"), ("cpu", "int8")]
    assert "שלום מהרצאה" in text
    assert dur == 1.0




