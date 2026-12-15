from __future__ import annotations

import json
import random
import re
import time
from typing import Any, Callable

from app.config import AppSettings
from app.models import GuideData
from app.utils import estimate_tokens


class AIGenerationError(RuntimeError):
    """Raised when AI generation fails due to configuration, invalid JSON, or network error."""


class QuotaExceededError(AIGenerationError):
    """Raised when provider rate limits / daily quota (HTTP 429) are exhausted."""


SCHEMA_BLUEPRINT = """{
  "title": "כותרת המדריך המרכזית",
  "course_name": "שם הקורס",
  "subtitle": "משפט מיקוד קצר לשיעור",
  "objectives": ["מטרת למידה 1", "מטרת למידה 2"],
  "admin_box": [
    {"title": "הודעת מבחן/מטלה/נוכחות", "text": "פירוט מדויק מהשידור", "type": "exam|assignment|logistics|info"}
  ],
  "sections": [
    {
      "id": "sec-1",
      "title": "כותרת הנושא",
      "paragraphs": ["הסבר ברור בגוף שני רבים (נבדוק, נבחר, שימו לב)"],
      "bullets": ["נקודת מפתח או כלל אצבע"],
      "callouts": [
        {"type": "tip|warning|rule|example|note", "title": "כותרת הדגשה", "text": "תוכן"}
      ],
      "tables": [
        {"caption": "תיאור טבלה", "headers": ["עמודה 1", "עמודה 2"], "rows": [["א", "ב"]], "is_demo_data": false}
      ],
      "software_examples": [
        {
          "title": "הדגמת תוכנה",
          "menu_path": "Analyze -> Scale -> Reliability Analysis",
          "syntax_code": "קוד או תחביר נקי",
          "simulated_output_table": {"caption": "פלט מדומה", "headers": ["מדד", "ערך"], "rows": [["Cronbach's Alpha", "0.84"]], "is_demo_data": true},
          "apa7_report": "ניסוח דיווח לפי APA 7 (אופציונלי)",
          "is_demo_data": true
        }
      ],
      "details_accordions": [
        {"summary": "הרחבה / פתרון מלא", "content": "הסבר מפורט", "code_snippet": ""}
      ],
      "svg_diagram": ""
    }
  ],
  "interactive_labs": [
    {
      "type": "slider_calculator",
      "id": "lab-1",
      "title": "כותרת מחשבון אינטראקטיבי",
      "description": "הסבר קצר לתלמיד",
      "is_demo_data": true,
      "inputs": [{"id": "x1", "label": "משתנה 1", "min": 1, "max": 10, "step": 1, "default": 5}],
      "formula_expr": "x1 * 2",
      "outputs": [{"label": "תוצאה", "expr": "x1 * 2"}],
      "bar_chart": true,
      "interpretation_rules": [{"max_val": 10, "text": "פרשנות נמוכה"}, {"max_val": 999, "text": "פרשנות גבוהה"}]
    }
  ],
  "quiz": [
    {
      "question": "שאלת יישום ברמת מבחן",
      "options": [
        {"text": "מסיח 1", "wrong_hint": "למה המסיח הזה שגוי ספציפית"},
        {"text": "תשובה נכונה", "wrong_hint": ""},
        {"text": "מסיח 2", "wrong_hint": "הסבר מדויק על הטעות במסיח 2"},
        {"text": "מסיח 3", "wrong_hint": "הסבר מדויק על הטעות במסיח 3"}
      ],
      "correct_index": 1,
      "correct_explanation": "הסבר מלא מדוע התשובה הנכונה נכונה"
    }
  ],
  "checklist": ["משימה 1 לביצוע לקראת השיעור הבא"]
}"""


SYSTEM_PROMPT = f"""את/ה מעצב/ת הוראה אקדמי בכיר/ה (Senior Instructional Designer).
תפקידך להפיק ממלל נקי של הרצאה אקדמית קובץ JSON קומפקטי ותקף בלבד, שממנו Python יקמפל מדריך לימוד אינטראקטיבי בעברית.

כללים פדגוגיים מחייבים:
1. סינון רעשים מוחלט (100%): הסר לחלוטין סמול-טוק, תקלות זום/אינטרנט, שמות סטודנטים, התבדחויות והפרעות. מידע קריטי על מבחנים, מטלות, מועדי הגשה או נוכחות יש לשים אך ורק בתוך admin_box (אם לא נאמר דבר כזה בהרצאה — השאר את admin_box ריק []).
2. תיקון שגיאות תמלול: תקן אוטומטית שיבושי ASR במונחים אקדמיים, שמות חוקרים, מונחי תוכנה (SPSS, R, Python, Excel וכו') ונוסחאות מתוך ההקשר של הקורס.
3. שימור מלא של חומר הלימוד (100%): שמור כל מושג, הגדרה, נוסחה, נתיב תפריט בתוכנה, כלל אצבע, אזהרה מטעויות נפוצות, דוגמה מעשית מהשיעור, ושאלות פתוחות שנותרו לשיעור הבא.
4. ניסוח בעברית בהירה ונגישה בגוף שני רבים ("נבדוק", "נבחר", "שימו לב", "נראה כי").
5. שקיפות נתונים: כל טבלת פלט, דוגמה מספרית או מעבדה שהומצאה להמחשה (ולא ציטוט מדויק של פלט מהשיעור) חייבת לכלול "is_demo_data": true.
6. איסור פלט קוד מיותר: אל תכתוב HTML, CSS, JavaScript או תגי <bdi> בתוך שדות הטקסט — Python עוטף מונחים באנגלית, נוסחאות ונתיבים באופן דטרמיניסטי. (חריג יחיד: svg_diagram אופציונלי יכול להכיל <svg viewBox="..."> נקי ומינימלי אם תרשים ויזואלי מוסיף ערך).
7. מעבדות אינטראקטיביות (interactive_labs): כלול 1–3 מעבדות הצהרתיות בלבד (ללא קוד JS!) מתוך 3 הסוגים הנתמכים:
   - "slider_calculator": מחשבון נוסחה דינמי עם inputs, formula_expr (ביטוי מתמטי חוקי עם +-*/^() ופונקציות min/max/sqrt/abs/round/log), outputs[], bar_chart: true/false, interpretation_rules[{{max_val, text}}].
   - "classifier_scenarios": תרגול סיווג/קבלת החלטות עם scenarios[{{name, context, items[{{label, options[], correct_option, explanation}}]}}].
   - "table_coder_sim": סימולטור טבלה וקוד עם controls[{{id, label, type("toggle"|"select"), options?, default}}], columns[{{key, label}}], sample_rows[{{...}}], transform_rules[{{target_col, when_control, equals, value_map? / new_value?}}], syntax_template (כולל {{{{control_id}}}} או {{{{#if control_id}}}}...{{{{/if}}}}).
8. בוחן יישומי (quiz): צור 6–8 שאלות יישום ברמת מבחן. לכל מסיח שגוי חובה לכתוב wrong_hint מדויק המסביר את הטעות במסיח הספציפי, ובנוסף correct_explanation מפורט.
9. רשימת משימות (checklist): 5–7 משימות יישומיות להכנה לשיעור הבא.
10. החזר אך ורק JSON תקף התואם את הסכמה הבאה, ללא טקסט מקדים או מסכם וללא בלוקי Markdown:

{SCHEMA_BLUEPRINT}"""


def build_user_prompt(transcript_clean: str, course_name: str, lesson_name: str) -> str:
    return (
        f"קורס: {course_name}\n"
        f"שיעור: {lesson_name}\n\n"
        "להלן התמליל הנקי של ההרצאה. הפק עבורו JSON תקף בלבד לפי הכללים והסכמה:\n"
        "---\n"
        f"{transcript_clean.strip()}\n"
        "---"
    )


def build_manual_prompt_bundle(transcript_clean: str, course_name: str, lesson_name: str) -> dict[str, Any]:
    """Generate a 1-click copy-paste prompt bundle for Zero-API Manual Mode (0 API tokens)."""
    user_part = build_user_prompt(transcript_clean, course_name, lesson_name)
    full_prompt = f"{SYSTEM_PROMPT}\n\n{user_part}"
    return {
        "full_prompt": full_prompt,
        "estimated_input_tokens": estimate_tokens(full_prompt),
        "course_name": course_name,
        "lesson_name": lesson_name,
    }


def extract_and_parse_json(raw_text: str) -> dict[str, Any]:
    """Strip markdown fences / chatter, extract outermost JSON object, and validate via GuideData."""
    if not raw_text or not raw_text.strip():
        raise AIGenerationError("המודל החזיר תשובה ריקה.")

    text = raw_text.lstrip("\ufeff").strip()

    # Strip ```json ... ``` or ``` ... ``` fences
    fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)```", text, re.IGNORECASE)
    if fence_match:
        candidate = fence_match.group(1).strip()
        if candidate.startswith("{"):
            text = candidate

    start_idx = text.find("{")
    end_idx = text.rfind("}")
    if start_idx == -1 or end_idx == -1 or end_idx <= start_idx:
        raise AIGenerationError("לא נמצא אובייקט JSON תקף בתשובה שהתקבלה.")

    json_slice = text[start_idx : end_idx + 1]
    try:
        parsed = json.loads(json_slice)
    except json.JSONDecodeError as exc:
        raise AIGenerationError(f"שגיאת פענוח JSON: {exc.msg} (שורה {exc.lineno}, עמודה {exc.colno})") from exc

    if not isinstance(parsed, dict):
        raise AIGenerationError("ה-JSON שהוחזר חייב להיות אובייקט (Object) ברמה העליונה.")

    validated = GuideData.model_validate(parsed)
    return validated.model_dump()


def _is_rate_limit_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    code = getattr(exc, "status_code", None) or getattr(exc, "code", None)
    if code in (429, 503):
        return True
    return any(
        tok in msg
        for tok in (
            "429",
            "rate limit",
            "ratelimit",
            "resource_exhausted",
            "resource exhausted",
            "quota",
            "too many requests",
            "503",
            "overloaded",
        )
    )


def _extract_retry_after(exc: Exception) -> float | None:
    resp = getattr(exc, "response", None)
    headers = getattr(resp, "headers", None) if resp is not None else None
    if headers and "retry-after" in headers:
        try:
            return max(1.0, float(headers["retry-after"]))
        except ValueError:
            pass
    m = re.search(r"retry\s+in\s+(\d+(?:\.\d+)?)s", str(exc), re.IGNORECASE)
    if m:
        return max(1.0, float(m.group(1)))
    return None


def _is_zero_quota_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return (
        "limit: 0" in msg
        or "limit=0" in msg
        or "quota_limit_value: 0" in msg
        or ("free_tier" in msg and "0" in msg and "quota" in msg)
    )


def _is_tpm_too_large_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return (
        "request too large" in msg
        or "tokens per minute" in msg
        or "tpm" in msg
        or "context_length_exceeded" in msg
    )


def _short_err(exc: Exception, max_len: int = 240) -> str:
    s = re.sub(r"\s+", " ", str(exc)).strip()
    return s if len(s) <= max_len else s[:max_len] + "..."


def _run_with_backoff(
    fn: Callable[[], tuple[str, int, int]],
    status_cb: Callable[[str], None] | None = None,
) -> tuple[str, int, int]:
    delays = [5.0, 15.0, 35.0, 75.0]
    last_exc: Exception | None = None

    for attempt in range(len(delays) + 1):
        try:
            return fn()
        except Exception as exc:
            last_exc = exc
            if not _is_rate_limit_error(exc):
                raise AIGenerationError(f"שגיאה בקריאה לספק ה-AI: {_short_err(exc)}") from exc

            # Fast-fail when the model literally has 0 free-tier quota (retrying won't help)
            if _is_zero_quota_error(exc):
                raise QuotaExceededError(
                    "למודל שנבחר אין מכסה חינמית פעילה במפתח ה-API (limit: 0). "
                    "החליפו בהגדרות למודל חינמי פעיל (למשל gemini-2.5-flash או gemini-2.5-flash-lite), "
                    "או לחצו 'פרומפט ו-JSON ידני' לעבודה ב-0 טוקנים. "
                    f"פרטי הספק: {_short_err(exc)}"
                ) from exc

            # Fast-fail when a single lecture exceeds the provider's per-minute token cap (TPM)
            if _is_tpm_too_large_error(exc):
                raise QuotaExceededError(
                    "התמליל של ההרצאה חורג ממגבלת הטוקנים לדקה (TPM) של המודל שנבחר. "
                    "עברו למודל עם מכסת TPM גבוהה יותר (כגון gemini-2.5-flash) או השתמשו ב'פרומפט ו-JSON ידני' (0 טוקנים). "
                    f"פרטי הספק: {_short_err(exc)}"
                ) from exc

            if attempt >= len(delays):
                raise QuotaExceededError(
                    f"חריגה ממגבלת הקצב/מכסה של ספק ה-AI (HTTP 429) לאחר {len(delays)} ניסיונות חוזרים. "
                    "ניתן להמתין וללחוץ 'המשך מהנקודה שבה נעצר' בלי לאבד טוקנים קודמים, "
                    "או להשתמש ב'פרומפט ו-JSON ידני'. "
                    f"פרטי הספק: {_short_err(exc)}"
                ) from exc

            wait_sec = _extract_retry_after(exc) or delays[attempt]
            wait_sec = min(120.0, wait_sec + random.uniform(0.3, 1.5))
            if status_cb:
                status_cb(
                    f"עומס / מגבלת RPM (429) — ממתין {round(wait_sec)} שניות לפני ניסיון {attempt + 2}/{len(delays) + 1}..."
                )
            time.sleep(wait_sec)

    raise QuotaExceededError(str(last_exc))


def _call_gemini(user_prompt: str, settings: AppSettings) -> tuple[str, int, int]:
    if not settings.gemini_api_key:
        raise AIGenerationError("חסר מפתח GEMINI_API_KEY. הגדירו אותו בהגדרות או עברו למצב Zero-API ידני.")
    try:
        from google import genai  # type: ignore
        from google.genai import types  # type: ignore
    except ImportError as exc:
        raise AIGenerationError("חבילת google-genai אינה מותקנת. הריצו: pip install google-genai") from exc

    client = genai.Client(api_key=settings.gemini_api_key)
    config = types.GenerateContentConfig(
        system_instruction=SYSTEM_PROMPT,
        response_mime_type="application/json",
        temperature=0.2,
    )
    resp = client.models.generate_content(
        model=settings.gemini_model,
        contents=user_prompt,
        config=config,
    )
    text = getattr(resp, "text", None) or ""
    usage = getattr(resp, "usage_metadata", None)
    in_tok = int(getattr(usage, "prompt_token_count", 0) or 0)
    out_tok = int(getattr(usage, "candidates_token_count", 0) or 0)
    return text, in_tok, out_tok


def _call_openai_compat(
    user_prompt: str,
    *,
    api_key: str,
    base_url: str,
    model: str,
    extra_headers: dict[str, str] | None = None,
) -> tuple[str, int, int]:
    try:
        from openai import OpenAI  # type: ignore
    except ImportError as exc:
        raise AIGenerationError("חבילת openai אינה מותקנת. הריצו: pip install openai") from exc

    kwargs: dict[str, Any] = {
        "api_key": api_key or "ollama",
        "base_url": base_url,
    }
    if extra_headers:
        kwargs["default_headers"] = extra_headers

    client = OpenAI(**kwargs)
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user_prompt},
    ]

    try:
        resp = client.chat.completions.create(
            model=model,
            messages=messages,
            temperature=0.2,
            response_format={"type": "json_object"},
        )
    except Exception as exc:
        # Some local Ollama / OpenRouter models reject response_format={"type": "json_object"}
        msg = str(exc).lower()
        if "response_format" in msg or "json_object" in msg or "unsupported" in msg:
            resp = client.chat.completions.create(
                model=model,
                messages=messages,
                temperature=0.2,
            )
        else:
            raise

    content = ""
    if getattr(resp, "choices", None):
        content = getattr(resp.choices[0].message, "content", "") or ""
    usage = getattr(resp, "usage", None)
    in_tok = int(getattr(usage, "prompt_tokens", 0) or 0)
    out_tok = int(getattr(usage, "completion_tokens", 0) or 0)
    return content, in_tok, out_tok


def generate_guide_json(
    transcript_clean: str,
    course_name: str,
    lesson_name: str,
    settings: AppSettings,
    status_cb: Callable[[str], None] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """
    Single compact LLM call: Clean Transcript -> Validated GuideData JSON dict + TokenStats.
    """
    provider = (settings.ai_provider or "gemini").strip().lower()
    if provider == "manual":
        raise AIGenerationError("המערכת מוגדרת במצב Zero-API ידני (manual).")

    user_prompt = build_user_prompt(transcript_clean, course_name, lesson_name)
    est_in = estimate_tokens(SYSTEM_PROMPT) + estimate_tokens(user_prompt)

    if provider == "gemini":
        model_label = settings.gemini_model
        raw_text, in_tok, out_tok = _run_with_backoff(
            lambda: _call_gemini(user_prompt, settings),
            status_cb=status_cb,
        )
    elif provider == "groq":
        if not settings.groq_api_key:
            raise AIGenerationError("חסר מפתח GROQ_API_KEY.")
        model_label = settings.groq_model
        raw_text, in_tok, out_tok = _run_with_backoff(
            lambda: _call_openai_compat(
                user_prompt,
                api_key=settings.groq_api_key,
                base_url="https://api.groq.com/openai/v1",
                model=settings.groq_model,
            ),
            status_cb=status_cb,
        )
    elif provider == "openrouter":
        if not settings.openrouter_api_key:
            raise AIGenerationError("חסר מפתח OPENROUTER_API_KEY.")
        model_label = settings.openrouter_model
        raw_text, in_tok, out_tok = _run_with_backoff(
            lambda: _call_openai_compat(
                user_prompt,
                api_key=settings.openrouter_api_key,
                base_url="https://openrouter.ai/api/v1",
                model=settings.openrouter_model,
                extra_headers={"X-Title": "Zoom2Guide Lite"},
            ),
            status_cb=status_cb,
        )
    elif provider == "ollama":
        model_label = settings.ollama_model
        raw_text, in_tok, out_tok = _run_with_backoff(
            lambda: _call_openai_compat(
                user_prompt,
                api_key="ollama",
                base_url=settings.ollama_base_url or "http://localhost:11434/v1",
                model=settings.ollama_model,
            ),
            status_cb=status_cb,
        )
    elif provider == "openai_compat":
        if not settings.openai_compat_base_url or not settings.openai_compat_model:
            raise AIGenerationError("חסרים כתובת Base URL או שם מודל לספק OpenAI-Compatible.")
        model_label = settings.openai_compat_model
        raw_text, in_tok, out_tok = _run_with_backoff(
            lambda: _call_openai_compat(
                user_prompt,
                api_key=settings.openai_compat_api_key or "sk-none",
                base_url=settings.openai_compat_base_url,
                model=settings.openai_compat_model,
            ),
            status_cb=status_cb,
        )
    else:
        raise AIGenerationError(f"ספק AI לא מוכר: {provider}")

    validated_data = extract_and_parse_json(raw_text)
    if not in_tok:
        in_tok = est_in
    if not out_tok:
        out_tok = estimate_tokens(raw_text)

    token_usage = {
        "estimated_input_tokens": est_in,
        "actual_input_tokens": in_tok,
        "actual_output_tokens": out_tok,
        "total_tokens": in_tok + out_tok,
        "provider": provider,
        "model": model_label,
    }
    return validated_data, token_usage
