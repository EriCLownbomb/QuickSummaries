from __future__ import annotations

from typing import Any, Literal
from pydantic import BaseModel, Field, field_validator, model_validator


class SettingsUpdateRequest(BaseModel):
    ai_provider: str | None = None
    gemini_api_key: str | None = None
    gemini_model: str | None = None
    groq_api_key: str | None = None
    groq_model: str | None = None
    openrouter_api_key: str | None = None
    openrouter_model: str | None = None
    ollama_base_url: str | None = None
    ollama_model: str | None = None
    openai_compat_base_url: str | None = None
    openai_compat_api_key: str | None = None
    openai_compat_model: str | None = None
    transcription_engine: str | None = None
    whisper_model: str | None = None
    whisper_language: str | None = None
    rpm_delay_seconds: int | None = Field(default=None, ge=0, le=600)
    prefer_zoom_captions: bool | None = None
    trim_silence: bool | None = None
    zoom_cookies_browser: str | None = None
    zoom_cookies_file: str | None = None
    clear_gemini_api_key: bool | None = None
    clear_groq_api_key: bool | None = None
    clear_openrouter_api_key: bool | None = None
    clear_openai_compat_api_key: bool | None = None


class BatchAddRequest(BaseModel):
    lines: str = Field(..., min_length=1)
    default_course: str = "כללי"
    force_local_whisper: bool = False
    manual_mode: bool = False


class ManualJsonRequest(BaseModel):
    json_text: str = Field(..., min_length=2)


class TokenStats(BaseModel):
    estimated_input_tokens: int = 0
    actual_input_tokens: int = 0
    actual_output_tokens: int = 0
    total_tokens: int = 0
    provider: str = ""
    model: str = ""


class JobCheckpoints(BaseModel):
    has_audio: bool = False
    has_raw_transcript: bool = False
    has_clean_transcript: bool = False
    has_guide_data: bool = False
    has_guide_html: bool = False
    transcript_source: str = ""


class JobRecord(BaseModel):
    id: str
    url: str = ""
    passcode: str = ""
    source_type: Literal["zoom", "upload"] = "zoom"
    uploaded_filename: str = ""
    course_name: str
    lesson_name: str
    course_slug: str
    lesson_slug: str
    force_local_whisper: bool = False
    manual_mode: bool = False
    status: Literal[
        "queued",
        "downloading",
        "transcribing",
        "waiting_rpm",
        "generating_ai",
        "awaiting_manual_json",
        "compiling",
        "completed",
        "failed",
        "paused",
        "cancelled",
    ] = "queued"
    stage: str = "queued"
    progress: float = 0.0
    message: str = "ממתין בתור..."
    error: str = ""
    created_at: str
    updated_at: str
    checkpoints: JobCheckpoints = Field(default_factory=JobCheckpoints)
    tokens: TokenStats = Field(default_factory=TokenStats)


# ==============================================================================
# GuideData Compact JSON Schema (AI Output -> Compiler Input)
# ==============================================================================


class AdminBoxItem(BaseModel):
    title: str = "הודעה מנהלתית"
    text: str = ""
    type: str = "info"

    @field_validator("type", mode="before")
    @classmethod
    def normalize_type(cls, v: Any) -> str:
        val = str(v or "info").strip().lower()
        return val if val in {"exam", "assignment", "logistics", "info"} else "info"


class CalloutItem(BaseModel):
    type: str = "note"
    title: str = ""
    text: str = ""

    @field_validator("type", mode="before")
    @classmethod
    def normalize_type(cls, v: Any) -> str:
        val = str(v or "note").strip().lower()
        if val in {"tip", "warning", "rule", "example", "note", "info"}:
            return val
        return "note"


class TableData(BaseModel):
    caption: str = ""
    headers: list[str] = Field(default_factory=list)
    rows: list[list[str]] = Field(default_factory=list)
    is_demo_data: bool = False

    @field_validator("headers", mode="before")
    @classmethod
    def coerce_headers(cls, v: Any) -> list[str]:
        if not isinstance(v, list):
            return []
        return ["" if x is None else str(x) for x in v]

    @field_validator("rows", mode="before")
    @classmethod
    def coerce_rows(cls, v: Any) -> list[list[str]]:
        if not isinstance(v, list):
            return []
        out: list[list[str]] = []
        for row in v:
            if isinstance(row, list):
                out.append(["" if cell is None else str(cell) for cell in row])
            elif isinstance(row, dict):
                out.append(["" if cell is None else str(cell) for cell in row.values()])
        return out


class SoftwareExampleData(BaseModel):
    title: str = ""
    menu_path: str = ""
    syntax_code: str = ""
    simulated_output_table: TableData | None = None
    apa7_report: str = ""
    is_demo_data: bool = False

    @field_validator("simulated_output_table", mode="before")
    @classmethod
    def normalize_sim_table(cls, v: Any) -> TableData | None:
        if v is None or v == "" or v == {}:
            return None
        if isinstance(v, TableData):
            return v
        if isinstance(v, dict):
            headers = v.get("headers") or []
            rows = v.get("rows") or []
            if not headers and not rows:
                return None
            return TableData.model_validate(v)
        return None


class DetailsAccordionData(BaseModel):
    summary: str = "הרחבה"
    content: str = ""
    code_snippet: str = ""


class SectionItem(BaseModel):
    id: str = ""
    title: str = "נושא"
    paragraphs: list[str] = Field(default_factory=list)
    bullets: list[str] = Field(default_factory=list)
    callouts: list[CalloutItem] = Field(default_factory=list)
    tables: list[TableData] = Field(default_factory=list)
    software_examples: list[SoftwareExampleData] = Field(default_factory=list)
    details_accordions: list[DetailsAccordionData] = Field(default_factory=list)
    svg_diagram: str = ""

    @field_validator("paragraphs", "bullets", mode="before")
    @classmethod
    def coerce_str_list(cls, v: Any) -> list[str]:
        if not isinstance(v, list):
            return []
        return [str(x).strip() for x in v if x is not None and str(x).strip()]

    @field_validator("callouts", mode="before")
    @classmethod
    def coerce_callouts(cls, v: Any) -> list[Any]:
        if not isinstance(v, list):
            return []
        out = []
        for item in v:
            if isinstance(item, str):
                out.append({"type": "note", "title": "", "text": item})
            elif isinstance(item, dict):
                out.append(item)
        return out

    @field_validator("svg_diagram", mode="before")
    @classmethod
    def coerce_svg(cls, v: Any) -> str:
        return "" if v is None else str(v)


class QuizOption(BaseModel):
    text: str = ""
    wrong_hint: str = ""


class QuizQuestion(BaseModel):
    question: str = ""
    options: list[QuizOption] = Field(default_factory=list)
    correct_index: int = 0
    correct_explanation: str = ""

    @field_validator("options", mode="before")
    @classmethod
    def normalize_options(cls, v: Any) -> list[Any]:
        if not isinstance(v, list):
            return []
        out = []
        for item in v:
            if isinstance(item, str):
                out.append({"text": item, "wrong_hint": ""})
            elif isinstance(item, dict):
                out.append(
                    {
                        "text": str(item.get("text", "")),
                        "wrong_hint": str(item.get("wrong_hint", "")),
                    }
                )
        return out

    @model_validator(mode="after")
    def clamp_correct_index(self) -> "QuizQuestion":
        if not self.options:
            self.correct_index = 0
        else:
            if self.correct_index < 0 or self.correct_index >= len(self.options):
                self.correct_index = 0
        return self


class GuideData(BaseModel):
    title: str = "מדריך לימוד"
    course_name: str = "כללי"
    subtitle: str = ""
    objectives: list[str] = Field(default_factory=list)
    admin_box: list[AdminBoxItem] = Field(default_factory=list)
    sections: list[SectionItem] = Field(default_factory=list)
    interactive_labs: list[dict[str, Any]] = Field(default_factory=list)
    quiz: list[QuizQuestion] = Field(default_factory=list)
    checklist: list[str] = Field(default_factory=list)

    @field_validator("objectives", "checklist", mode="before")
    @classmethod
    def coerce_string_arrays(cls, v: Any) -> list[str]:
        if not isinstance(v, list):
            return []
        return [str(x).strip() for x in v if x is not None and str(x).strip()]

    @field_validator("admin_box", mode="before")
    @classmethod
    def coerce_admin_box(cls, v: Any) -> list[Any]:
        if not isinstance(v, list):
            return []
        out = []
        for item in v:
            if isinstance(item, str):
                out.append({"title": "הודעה מנהלתית", "text": item, "type": "info"})
            elif isinstance(item, dict):
                out.append(item)
        return out

    @field_validator("interactive_labs", mode="before")
    @classmethod
    def normalize_labs(cls, v: Any) -> list[dict[str, Any]]:
        if not isinstance(v, list):
            return []
        normalized: list[dict[str, Any]] = []
        for idx, lab in enumerate(v, start=1):
            if not isinstance(lab, dict):
                continue
            lab_copy = dict(lab)
            lab_type = str(lab_copy.get("type", "")).strip()
            if lab_type not in {"slider_calculator", "classifier_scenarios", "table_coder_sim"}:
                if "inputs" in lab_copy and "formula_expr" in lab_copy:
                    lab_type = "slider_calculator"
                elif "scenarios" in lab_copy:
                    lab_type = "classifier_scenarios"
                elif "sample_rows" in lab_copy or "controls" in lab_copy:
                    lab_type = "table_coder_sim"
                else:
                    continue
            lab_copy["type"] = lab_type
            lab_copy.setdefault("id", f"lab-{idx}")
            lab_copy.setdefault("title", f"מעבדה אינטראקטיבית {idx}")
            lab_copy.setdefault("description", "")
            lab_copy["is_demo_data"] = bool(lab_copy.get("is_demo_data", False))
            normalized.append(lab_copy)
        return normalized

    @model_validator(mode="after")
    def ensure_section_ids(self) -> "GuideData":
        seen: set[str] = set()
        for idx, sec in enumerate(self.sections, start=1):
            raw_id = (sec.id or "").strip()
            candidate = raw_id if raw_id else f"sec-{idx}"
            if candidate in seen:
                candidate = f"{candidate}-{idx}"
            sec.id = candidate
            seen.add(candidate)
        return self
