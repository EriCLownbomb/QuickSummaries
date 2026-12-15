from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape
from markupsafe import Markup

from app.models import GuideData
from app.utils import save_text_atomic


TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"

# ==============================================================================
# Deterministic <bdi dir="ltr"> Auto-Wrapper (Zero AI Tokens)
# ==============================================================================

_GREEK_MATH = r"αβγδλμρσχΣΔ"

# Combined pattern ordered from most specific (formulas, menu paths, URLs) to general LTR spans.
# Important guards:
#   - Hebrew prefixes like ב-SPSS keep "ב-" outside <bdi dir="ltr"> because Latin words start at [A-Za-z].
#   - Hebrew hyphenated numbers like ב-5 or מ-10 are NOT matched as negative numbers thanks to lookbehind.
_LTR_CANDIDATE_RE = re.compile(
    rf"""
    # 1. URLs
    https?://[^\s<>"'()]+
    |
    # 2. Software menu paths (e.g., Analyze -> Scale -> Reliability Analysis, File > Open)
    [A-Za-z][A-Za-z0-9_'.]*(?:-[A-Za-z0-9_'.]+)*(?:[ \t]+[A-Za-z0-9][A-Za-z0-9_'.]*(?:-[A-Za-z0-9_'.]+)*)*
    (?:(?:[ \t]*(?:->|→)[ \t]*|[ \t]+>[ \t]+)[A-Za-z][A-Za-z0-9_'.]*(?:-[A-Za-z0-9_'.]+)*(?:[ \t]+[A-Za-z0-9][A-Za-z0-9_'.]*(?:-[A-Za-z0-9_'.]+)*)*)+
    |
    # 3. Statistical / math comparisons and equations (e.g., p < .001, r = -0.74, 0.70 <= α <= 0.90, t(48) = -2.31)
    (?<![</])
    (?:
        [A-Za-z{_GREEK_MATH}][A-Za-z0-9_'.]*(?:\([^()\n]*\))?
        |
        (?<![\u0590-\u05FFA-Za-z0-9_.])-?\d+(?:\.\d+)?%?
    )
    (?:
        (?:[ \t]*(?:<=|>=|!=|==|=>|=|±|≈)[ \t]*|[ \t]+(?:<|>)[ \t]+|(?:<|>)(?=-?\.?\d))
        (?:
            [A-Za-z{_GREEK_MATH}][A-Za-z0-9_'.]*(?:\([^()\n]*\))?
            |
            -?\.?\d+(?:\.\d+)?%?
        )
    )+
    (?:[ \t]*[+\-*/][ \t]*[A-Za-z0-9_'.]+)*
    |
    # 4. English words, phrases, filenames, code identifiers, function calls
    [A-Za-z][A-Za-z0-9_'.+#/-]*(?:\([^()\n]*\))?
    (?:[ \t]+(?:[A-Za-z][A-Za-z0-9_'.+#/-]*|\d+(?:\.\d+)?%?|&)(?:\([^()\n]*\))?)*
    |
    # 5. Standalone negative numbers (guarded against Hebrew prefixes like ב-5 or מ-10)
    (?<![\u0590-\u05FFA-Za-z0-9_.])-\d+(?:\.\d+)?%?
    |
    # 6. Standalone Greek statistical symbols (e.g., α, β, χ)
    (?<![\u0590-\u05FFA-Za-z0-9_])[{_GREEK_MATH}](?:'|\d+)?(?![\u0590-\u05FFA-Za-z0-9_])
    """,
    re.VERBOSE,
)

_TRAILING_TRIM_CHARS = " \t.,:;!?/-\"'"


def _trim_ltr_boundaries(segment: str) -> tuple[str, str, str]:
    """
    Trim trailing punctuation and unbalanced outer brackets/parens from an LTR match
    so e.g. 'ב-SPSS.' -> prefix '', core 'SPSS', suffix '.'
    and '(Cronbach's Alpha)' -> prefix '(', core \"Cronbach's Alpha\", suffix ')'
    while preserving balanced calls like 'cronbach_alpha()'.
    """
    lead = ""
    trail = ""
    core = segment

    while core and core[0] in " \t":
        lead += core[0]
        core = core[1:]

    while core and core[-1] in _TRAILING_TRIM_CHARS:
        trail = core[-1] + trail
        core = core[:-1]

    # Balance unmatched leading '(' or '['
    while core.startswith("(") and core.count("(") > core.count(")"):
        lead += "("
        core = core[1:]
    while core.startswith("[") and core.count("[") > core.count("]"):
        lead += "["
        core = core[1:]

    # Balance unmatched trailing ')' or ']'
    changed = True
    while changed and core:
        changed = False
        while core.endswith(")") and core.count(")") > core.count("("):
            trail = ")" + trail
            core = core[:-1]
            changed = True
        while core.endswith("]") and core.count("]") > core.count("["):
            trail = "]" + trail
            core = core[:-1]
            changed = True
        while core and core[-1] in _TRAILING_TRIM_CHARS:
            trail = core[-1] + trail
            core = core[:-1]
            changed = True

    return lead, core, trail


def wrap_ltr_bdi(text: str | None) -> Markup:
    """
    Deterministically wrap LTR spans (English terms, variable names, software paths,
    formulas, and negative numbers) inside <bdi dir="ltr">...</bdi>.
    HTML-escapes all output safely and returns Markupsafe Markup.
    """
    if not text:
        return Markup("")

    raw = str(text)
    out: list[str] = []
    pos = 0

    for match in _LTR_CANDIDATE_RE.finditer(raw):
        start, end = match.span()
        if start > pos:
            out.append(html.escape(raw[pos:start], quote=True))

        lead, core, trail = _trim_ltr_boundaries(match.group(0))
        if lead:
            out.append(html.escape(lead, quote=True))
        if core:
            out.append(f'<bdi dir="ltr">{html.escape(core, quote=True)}</bdi>')
        if trail:
            out.append(html.escape(trail, quote=True))
        pos = end

    if pos < len(raw):
        out.append(html.escape(raw[pos:], quote=True))

    return Markup("".join(out))


_PROTECTED_HTML_TOKEN_RE = re.compile(
    r"(<pre\b[^>]*>[\s\S]*?</pre>"
    r"|<code\b[^>]*>[\s\S]*?</code>"
    r"|<svg\b[^>]*>[\s\S]*?</svg>"
    r"|<bdi\b[^>]*>[\s\S]*?</bdi>"
    r"|<script\b[^>]*>[\s\S]*?</script>"
    r"|<style\b[^>]*>[\s\S]*?</style>"
    r"|<[^>]+>)",
    re.IGNORECASE,
)


def wrap_html_preserving_tags(html_fragment: str) -> str:
    """
    Apply <bdi dir="ltr"> wrapping ONLY to unprotected text nodes inside an HTML string,
    skipping <pre>, <code>, <svg>, <bdi>, <script>, <style>, and tag attributes.
    """
    if not html_fragment:
        return ""
    parts = _PROTECTED_HTML_TOKEN_RE.split(html_fragment)
    out: list[str] = []
    for idx, part in enumerate(parts):
        if not part:
            continue
        if idx % 2 == 1:
            out.append(part)
        else:
            out.append(str(wrap_ltr_bdi(html.unescape(part))))
    return "".join(out)


# ==============================================================================
# SVG Sanitizer & Safe Math Expression Validator
# ==============================================================================

_SVG_NS = "http://www.w3.org/2000/svg"
ET.register_namespace("", _SVG_NS)
ET.register_namespace("xlink", "http://www.w3.org/1999/xlink")

_UNSAFE_SVG_TAGS = {
    "script",
    "foreignobject",
    "iframe",
    "object",
    "embed",
    "link",
    "meta",
    "audio",
    "video",
}


def _local_tag_name(tag: str) -> str:
    return tag.split("}", 1)[-1].lower() if "}" in tag else tag.lower()


def _is_unsafe_href(val: str) -> bool:
    v = (val or "").strip().lower()
    if not v:
        return False
    if v.startswith("#"):
        return False
    return True


def sanitize_svg(svg_raw: str | None) -> str:
    """Sanitize inline academic SVG markup: remove scripts, event handlers, foreignObject, and external links."""
    if not svg_raw or "<svg" not in svg_raw.lower():
        return ""

    raw = svg_raw.strip()
    start = raw.lower().find("<svg")
    end = raw.lower().rfind("</svg>")
    if start == -1 or end == -1:
        return ""
    raw = raw[start : end + 6]

    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return ""

    if _local_tag_name(root.tag) != "svg":
        return ""

    def _clean_elem(elem: ET.Element) -> None:
        # Remove unsafe child elements
        for child in list(elem):
            lname = _local_tag_name(child.tag)
            if lname in _UNSAFE_SVG_TAGS:
                elem.remove(child)
                continue
            if lname == "style":
                style_txt = (child.text or "").lower()
                if "@import" in style_txt or "url(http" in style_txt or "javascript:" in style_txt:
                    elem.remove(child)
                    continue
            _clean_elem(child)

        # Clean unsafe attributes
        for attr in list(elem.attrib.keys()):
            attr_local = attr.split("}", 1)[-1].lower()
            val = elem.attrib[attr]
            if attr_local.startswith("on"):
                del elem.attrib[attr]
                continue
            if attr_local in {"href", "src", "action", "formaction"} and _is_unsafe_href(val):
                del elem.attrib[attr]
                continue
            if "javascript:" in val.lower() or "vbscript:" in val.lower():
                del elem.attrib[attr]

    _clean_elem(root)

    if "role" not in root.attrib:
        root.set("role", "img")
    if "aria-label" not in root.attrib and "aria-labelledby" not in root.attrib:
        root.set("aria-label", "תרשים לימודי מתוך ההרצאה")

    # Strip brittle inline dimensions if viewBox exists so CSS controls responsive scaling
    if "viewBox" in root.attrib or "viewbox" in root.attrib:
        root.attrib.pop("width", None)
        root.attrib.pop("height", None)

    return ET.tostring(root, encoding="unicode")


_MATH_ALLOWED_FUNCS = {
    "abs",
    "min",
    "max",
    "round",
    "sqrt",
    "pow",
    "log",
    "ln",
    "exp",
    "floor",
    "ceil",
    "pi",
    "e",
}

_MATH_TOKEN_RE = re.compile(
    r"\s*(\d+(?:\.\d+)?|[A-Za-z_][A-Za-z0-9_]*|[+\-*/^%(),])\s*"
)


def validate_math_expr(expr: str) -> bool:
    """Validate declarative calculator formula expressions (no eval/JS injection allowed)."""
    if not expr or not isinstance(expr, str):
        return False
    s = expr.strip()
    if not s or len(s) > 300:
        return False

    forbidden = ("eval", "function", "window", "document", "alert", "import", "return", ";", "=", "[", "]", "{", "}", "\"", "'", "`")
    low = s.lower()
    if any(tok in low for tok in forbidden):
        return False

    pos = 0
    paren_depth = 0
    for m in _MATH_TOKEN_RE.finditer(s):
        if m.start() != pos:
            return False
        tok = m.group(1)
        if tok == "(":
            paren_depth += 1
        elif tok == ")":
            paren_depth -= 1
            if paren_depth < 0:
                return False
        pos = m.end()

    return pos == len(s) and paren_depth == 0


# ==============================================================================
# Guide Compiler (JSON -> Standalone RTL HTML5 via Jinja2)
# ==============================================================================


def _render_table_dict(tbl: dict[str, Any]) -> dict[str, Any]:
    return {
        "caption": wrap_ltr_bdi(tbl.get("caption", "")),
        "headers": [wrap_ltr_bdi(h) for h in (tbl.get("headers") or [])],
        "rows": [[wrap_ltr_bdi(cell) for cell in row] for row in (tbl.get("rows") or [])],
        "is_demo_data": bool(tbl.get("is_demo_data", False)),
    }


def _prepare_render_context(guide_data: dict[str, Any], lesson_slug: str) -> dict[str, Any]:
    validated = GuideData.model_validate(guide_data)
    raw = validated.model_dump()

    # Pre-render prose/labels with deterministic <bdi dir="ltr"> while preserving raw JSON for labs/quiz
    rendered_admin = [
        {
            "title": wrap_ltr_bdi(item["title"]),
            "text": wrap_ltr_bdi(item["text"]),
            "type": item["type"],
        }
        for item in raw.get("admin_box", [])
    ]

    rendered_sections: list[dict[str, Any]] = []
    for sec in raw.get("sections", []):
        r_callouts = [
            {
                "type": c["type"],
                "title": wrap_ltr_bdi(c.get("title", "")),
                "text": wrap_ltr_bdi(c.get("text", "")),
            }
            for c in sec.get("callouts", [])
        ]
        r_tables = [_render_table_dict(t) for t in sec.get("tables", [])]
        r_examples = []
        for ex in sec.get("software_examples", []):
            sim_tbl = ex.get("simulated_output_table")
            r_examples.append(
                {
                    "title": wrap_ltr_bdi(ex.get("title", "")),
                    "menu_path": wrap_ltr_bdi(ex.get("menu_path", "")),
                    "syntax_code": ex.get("syntax_code", ""),
                    "simulated_output_table": _render_table_dict(sim_tbl) if sim_tbl else None,
                    "apa7_report": wrap_ltr_bdi(ex.get("apa7_report", "")),
                    "is_demo_data": bool(ex.get("is_demo_data", False)),
                }
            )
        r_details = [
            {
                "summary": wrap_ltr_bdi(d.get("summary", "")),
                "content": wrap_ltr_bdi(d.get("content", "")),
                "code_snippet": d.get("code_snippet", ""),
            }
            for d in sec.get("details_accordions", [])
        ]
        safe_svg = Markup(sanitize_svg(sec.get("svg_diagram", "")))
        rendered_sections.append(
            {
                "id": sec["id"],
                "title_raw": sec["title"],
                "title": wrap_ltr_bdi(sec["title"]),
                "paragraphs": [wrap_ltr_bdi(p) for p in sec.get("paragraphs", [])],
                "bullets": [wrap_ltr_bdi(b) for b in sec.get("bullets", [])],
                "callouts": r_callouts,
                "tables": r_tables,
                "software_examples": r_examples,
                "details_accordions": r_details,
                "svg_diagram": safe_svg,
            }
        )

    # Validate lab formulas & sanitize lab metadata
    clean_labs: list[dict[str, Any]] = []
    for idx, lab in enumerate(raw.get("interactive_labs", []), start=1):
        lab_copy = dict(lab)
        if lab_copy.get("type") == "slider_calculator":
            f_expr = str(lab_copy.get("formula_expr", "0"))
            if not validate_math_expr(f_expr):
                lab_copy["formula_expr"] = "0"
            valid_outputs = []
            for out_item in lab_copy.get("outputs", []) or []:
                if isinstance(out_item, dict):
                    expr = str(out_item.get("expr", "0"))
                    valid_outputs.append(
                        {
                            "label": str(out_item.get("label", "תוצאה")),
                            "expr": expr if validate_math_expr(expr) else "0",
                        }
                    )
            lab_copy["outputs"] = valid_outputs
        lab_copy["dom_id"] = f"lab-sec-{idx}"
        clean_labs.append(lab_copy)

    # Pre-render quiz text with <bdi dir="ltr"> for initial HTML + pass structured quiz for JS & Print Key
    rendered_quiz: list[dict[str, Any]] = []
    js_quiz: list[dict[str, Any]] = []
    for q_idx, q in enumerate(raw.get("quiz", [])):
        opts_rendered = [
            {
                "text": str(wrap_ltr_bdi(opt["text"])),
                "wrong_hint": str(wrap_ltr_bdi(opt.get("wrong_hint", ""))),
            }
            for opt in q.get("options", [])
        ]
        q_item = {
            "index": q_idx,
            "question_html": str(wrap_ltr_bdi(q.get("question", ""))),
            "options": opts_rendered,
            "correct_index": int(q.get("correct_index", 0)),
            "correct_explanation_html": str(wrap_ltr_bdi(q.get("correct_explanation", ""))),
        }
        rendered_quiz.append(
            {
                "index": q_idx,
                "question": Markup(q_item["question_html"]),
                "options": [
                    {
                        "text": Markup(o["text"]),
                        "wrong_hint": Markup(o["wrong_hint"]),
                    }
                    for o in opts_rendered
                ],
                "correct_index": q_item["correct_index"],
                "correct_explanation": Markup(q_item["correct_explanation_html"]),
            }
        )
        js_quiz.append(q_item)

    # Pre-render lab display strings while keeping raw declarative logic intact
    js_labs: list[dict[str, Any]] = []
    for lab in clean_labs:
        l_copy = dict(lab)
        l_copy["title_html"] = str(wrap_ltr_bdi(l_copy.get("title", "")))
        l_copy["description_html"] = str(wrap_ltr_bdi(l_copy.get("description", "")))
        if l_copy.get("type") == "slider_calculator":
            l_copy["inputs"] = [
                {**inp, "label_html": str(wrap_ltr_bdi(inp.get("label", "")))}
                for inp in (l_copy.get("inputs") or [])
                if isinstance(inp, dict)
            ]
            l_copy["outputs"] = [
                {**out, "label_html": str(wrap_ltr_bdi(out.get("label", "")))}
                for out in (l_copy.get("outputs") or [])
                if isinstance(out, dict)
            ]
            l_copy["interpretation_rules"] = [
                {**r, "text_html": str(wrap_ltr_bdi(r.get("text", "")))}
                for r in (l_copy.get("interpretation_rules") or [])
                if isinstance(r, dict)
            ]
        elif l_copy.get("type") == "classifier_scenarios":
            new_scenarios = []
            for sc in l_copy.get("scenarios") or []:
                if not isinstance(sc, dict):
                    continue
                new_items = []
                for it in sc.get("items") or []:
                    if not isinstance(it, dict):
                        continue
                    opts = list(it.get("options") or [])
                    new_items.append(
                        {
                            **it,
                            "label_html": str(wrap_ltr_bdi(it.get("label", ""))),
                            "options_html": [str(wrap_ltr_bdi(o)) for o in opts],
                            "explanation_html": str(wrap_ltr_bdi(it.get("explanation", ""))),
                        }
                    )
                new_scenarios.append(
                    {
                        **sc,
                        "name_html": str(wrap_ltr_bdi(sc.get("name", ""))),
                        "context_html": str(wrap_ltr_bdi(sc.get("context", ""))),
                        "items": new_items,
                    }
                )
            l_copy["scenarios"] = new_scenarios
        elif l_copy.get("type") == "table_coder_sim":
            l_copy["controls"] = [
                {**c, "label_html": str(wrap_ltr_bdi(c.get("label", "")))}
                for c in (l_copy.get("controls") or [])
                if isinstance(c, dict)
            ]
        js_labs.append(l_copy)

    rendered_checklist = [wrap_ltr_bdi(item) for item in raw.get("checklist", [])]

    return {
        "lesson_slug": lesson_slug,
        "title_raw": raw["title"],
        "title": wrap_ltr_bdi(raw["title"]),
        "course_name_raw": raw["course_name"],
        "course_name": wrap_ltr_bdi(raw["course_name"]),
        "subtitle": wrap_ltr_bdi(raw.get("subtitle", "")),
        "objectives": [wrap_ltr_bdi(o) for o in raw.get("objectives", [])],
        "admin_box": rendered_admin,
        "sections": rendered_sections,
        "labs_meta": [
            {
                "dom_id": l["dom_id"],
                "title": wrap_ltr_bdi(l.get("title", "")),
                "is_demo_data": bool(l.get("is_demo_data", False)),
            }
            for l in js_labs
        ],
        "quiz_rendered": rendered_quiz,
        "checklist": rendered_checklist,
        "embedded_payload": {
            "lesson_slug": lesson_slug,
            "interactive_labs": js_labs,
            "quiz": js_quiz,
        },
    }


_JINJA_ENV = Environment(
    loader=FileSystemLoader(str(TEMPLATES_DIR)),
    autoescape=select_autoescape(["html", "xml"]),
)


def compile_guide(
    guide_data: dict[str, Any],
    output_path: Path | None = None,
    *,
    lesson_slug: str = "guide",
) -> str:
    """
    Deterministically compile GuideData JSON into a standalone, 100% offline HTML5 study guide.
    """
    context = _prepare_render_context(guide_data, lesson_slug=lesson_slug)
    template = _JINJA_ENV.get_template("guide_master.html")
    compiled_html = template.render(**context)

    if output_path is not None:
        save_text_atomic(output_path, compiled_html, encoding="utf-8")

    return compiled_html
