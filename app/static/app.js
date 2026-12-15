(function () {
  "use strict";

  var state = {
    jobs: [],
    lessons: [],
    health: null,
    settings: null,
    activeManualJobId: null,
    activeManualLesson: null,
    selectedUploadFile: null,
  };

  function $(id) {
    return document.getElementById(id);
  }

  function escapeHtml(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function showToast(msg, isError) {
    var container = $("toast-container");
    if (!container) return;
    var el = document.createElement("div");
    el.className = "toast" + (isError ? " is-error" : "");
    el.textContent = msg;
    container.appendChild(el);
    setTimeout(function () {
      if (el.parentNode) el.parentNode.removeChild(el);
    }, 3200);
  }

  async function apiFetch(url, opts) {
    var resp = await fetch(url, opts);
    var data = null;
    try {
      data = await resp.json();
    } catch (e) {
      data = null;
    }
    if (!resp.ok) {
      var detail = (data && (data.detail || data.message)) || "שגיאת שרת (" + resp.status + ")";
      throw new Error(detail);
    }
    return data;
  }

  function openModal(id) {
    var el = $(id);
    if (el) el.classList.remove("is-hidden");
  }

  function closeModal(id) {
    var el = $(id);
    if (el) el.classList.add("is-hidden");
  }

  document.addEventListener("click", function (ev) {
    var closeBtn = ev.target.closest("[data-close-modal]");
    if (closeBtn) {
      closeModal(closeBtn.getAttribute("data-close-modal"));
    }
  });

  /* =========================================================================
     Tabs
     ========================================================================= */
  document.querySelectorAll(".tab-btn").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var target = btn.getAttribute("data-tab");
      document.querySelectorAll(".tab-btn").forEach(function (b) {
        b.classList.toggle("is-active", b === btn);
      });
      document.querySelectorAll(".tab-panel").forEach(function (p) {
        p.classList.toggle("is-active", p.id === "tab-" + target);
      });
      if (target === "library") loadLessons();
    });
  });

  /* =========================================================================
     Health & Settings
     ========================================================================= */
  async function loadHealthAndSettings() {
    try {
      var health = await apiFetch("/api/health");
      var settings = await apiFetch("/api/settings");
      state.health = health;
      state.settings = settings;
      renderHeaderChips(health);
      populateSettingsForm(settings);
    } catch (err) {
      showToast("שגיאה בטעינת מצב המערכת: " + err.message, true);
    }
  }

  function renderHeaderChips(health) {
    var chipW = $("chip-whisper");
    var chipF = $("chip-ffmpeg");
    var chipA = $("chip-ai");
    var ffBanner = $("ffmpeg-warning-banner");
    var ffText = $("ffmpeg-warning-text");
    var aiBanner = $("ai-key-banner");

    if (health.faster_whisper && chipW) {
      if (health.faster_whisper.available) {
        var dev = health.faster_whisper.cuda_available ? "GPU CUDA float16" : "CPU int8";
        chipW.textContent = "Whisper: " + dev;
        chipW.className = "status-chip is-ok";
      } else {
        chipW.textContent = "Whisper: לא מותקן";
        chipW.className = "status-chip is-warn";
      }
    }

    if (health.ffmpeg && chipF) {
      if (health.ffmpeg.available) {
        chipF.textContent = "ffmpeg: זמין";
        chipF.className = "status-chip is-ok";
        if (ffBanner) ffBanner.classList.add("is-hidden");
      } else {
        chipF.textContent = "ffmpeg: חסר";
        chipF.className = "status-chip is-warn";
        if (ffBanner && ffText) {
          ffText.textContent = health.ffmpeg.install_hint_he || "";
          ffBanner.classList.remove("is-hidden");
        }
      }
    }

    if (health.ai && chipA) {
      chipA.textContent = "AI: " + health.ai.provider + " (" + health.ai.model + ")";
      chipA.className = "status-chip " + (health.ai.configured ? "is-ok" : "is-warn");
      if (aiBanner) {
        aiBanner.classList.toggle("is-hidden", Boolean(health.ai.configured));
      }
    }
  }

  function syncProviderPanels(provider) {
    document.querySelectorAll(".provider-fields").forEach(function (el) {
      el.classList.toggle("is-hidden", el.getAttribute("data-provider") !== provider);
    });
  }

  function populateSettingsForm(s) {
    $("set-ai-provider").value = s.ai_provider || "gemini";
    syncProviderPanels(s.ai_provider || "gemini");
    $("set-rpm-delay").value = String(s.rpm_delay_seconds !== undefined ? s.rpm_delay_seconds : 15);

    var gemSel = $("set-gemini-model");
    if (gemSel) {
      var found = Array.prototype.some.call(gemSel.options, function (o) {
        return o.value === s.gemini_model;
      });
      if (!found && s.gemini_model) {
        var opt = document.createElement("option");
        opt.value = s.gemini_model;
        opt.textContent = s.gemini_model;
        gemSel.appendChild(opt);
      }
      gemSel.value = s.gemini_model || "gemini-4-hydrogen";
    }

    $("badge-gemini-key").textContent = s.has_gemini_key ? "✓ שמור" : "(חסר)";
    $("set-gemini-key").value = "";
    $("set-groq-model").value = s.groq_model || "";
    $("badge-groq-key").textContent = s.has_groq_key ? "✓ שמור" : "(חסר)";
    $("set-groq-key").value = "";
    $("set-openrouter-model").value = s.openrouter_model || "";
    $("badge-openrouter-key").textContent = s.has_openrouter_key ? "✓ שמור" : "(חסר)";
    $("set-openrouter-key").value = "";
    $("set-ollama-url").value = s.ollama_base_url || "";
    $("set-ollama-model").value = s.ollama_model || "";
    $("set-compat-url").value = s.openai_compat_base_url || "";
    $("set-compat-model").value = s.openai_compat_model || "";
    $("badge-compat-key").textContent = s.has_openai_compat_key ? "✓ שמור" : "";
    $("set-compat-key").value = "";

    $("set-trans-engine").value = s.transcription_engine || "local_whisper";
    $("set-whisper-model").value = s.whisper_model || "";
    $("set-whisper-lang").value = s.whisper_language || "he";
    $("set-prefer-captions").checked = Boolean(s.prefer_zoom_captions);
    $("set-trim-silence").checked = Boolean(s.trim_silence);
    $("set-cookies-browser").value = s.zoom_cookies_browser || "";
    $("badge-cookies-file").textContent = s.has_cookies_file ? "✓ קובץ קיים" : "";
  }

  $("set-ai-provider").addEventListener("change", function (ev) {
    syncProviderPanels(ev.target.value);
  });

  $("btn-open-settings").addEventListener("click", function () {
    loadHealthAndSettings().then(function () {
      openModal("settings-modal");
    });
  });

  if ($("btn-banner-settings")) {
    $("btn-banner-settings").addEventListener("click", function () {
      openModal("settings-modal");
    });
  }

  $("cookies-file-input").addEventListener("change", async function (ev) {
    var file = ev.target.files && ev.target.files[0];
    if (!file) return;
    var fd = new FormData();
    fd.append("file", file);
    try {
      await apiFetch("/api/settings/cookies", { method: "POST", body: fd });
      showToast("קובץ cookies.txt הועלה ונשמר");
      await loadHealthAndSettings();
    } catch (err) {
      showToast(err.message, true);
    }
  });

  $("settings-form").addEventListener("submit", async function (ev) {
    ev.preventDefault();
    var payload = {
      ai_provider: $("set-ai-provider").value,
      rpm_delay_seconds: Number($("set-rpm-delay").value || 15),
      gemini_model: $("set-gemini-model").value,
      groq_model: $("set-groq-model").value,
      openrouter_model: $("set-openrouter-model").value,
      ollama_base_url: $("set-ollama-url").value,
      ollama_model: $("set-ollama-model").value,
      openai_compat_base_url: $("set-compat-url").value,
      openai_compat_model: $("set-compat-model").value,
      transcription_engine: $("set-trans-engine").value,
      whisper_model: $("set-whisper-model").value,
      whisper_language: $("set-whisper-lang").value,
      prefer_zoom_captions: $("set-prefer-captions").checked,
      trim_silence: $("set-trim-silence").checked,
      zoom_cookies_browser: $("set-cookies-browser").value,
    };
    if ($("set-gemini-key").value.trim()) payload.gemini_api_key = $("set-gemini-key").value.trim();
    if ($("set-groq-key").value.trim()) payload.groq_api_key = $("set-groq-key").value.trim();
    if ($("set-openrouter-key").value.trim()) payload.openrouter_api_key = $("set-openrouter-key").value.trim();
    if ($("set-compat-key").value.trim()) payload.openai_compat_api_key = $("set-compat-key").value.trim();

    try {
      await apiFetch("/api/settings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      closeModal("settings-modal");
      showToast("ההגדרות נשמרו");
      await loadHealthAndSettings();
    } catch (err) {
      showToast(err.message, true);
    }
  });

  /* =========================================================================
     Batch Zoom & Local File Upload
     ========================================================================= */
  $("batch-form").addEventListener("submit", async function (ev) {
    ev.preventDefault();
    var lines = $("batch-lines").value.trim();
    if (!lines) {
      showToast("יש להדביק לפחות קישור Zoom אחד.", true);
      return;
    }
    try {
      var res = await apiFetch("/api/jobs/batch", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          lines: lines,
          default_course: $("batch-course").value.trim() || "כללי",
          force_local_whisper: $("batch-force-whisper").checked,
          manual_mode: $("batch-manual-mode").checked,
        }),
      });
      $("batch-lines").value = "";
      showToast("נוספו " + res.added + " משימות לתור");
      await loadJobs();
    } catch (err) {
      showToast(err.message, true);
    }
  });

  var dropzone = $("upload-dropzone");
  var fileInput = $("upload-file");

  function setSelectedFile(file) {
    state.selectedUploadFile = file || null;
    $("dropzone-label").textContent = file
      ? "נבחר: " + file.name + " (" + Math.max(1, Math.round(file.size / 1024)) + " KB)"
      : "גררו קובץ לכאן או לחצו לבחירה";
  }

  dropzone.addEventListener("click", function () {
    fileInput.click();
  });
  dropzone.addEventListener("keydown", function (ev) {
    if (ev.key === "Enter" || ev.key === " ") {
      ev.preventDefault();
      fileInput.click();
    }
  });
  fileInput.addEventListener("change", function () {
    if (fileInput.files && fileInput.files[0]) setSelectedFile(fileInput.files[0]);
  });
  dropzone.addEventListener("dragover", function (ev) {
    ev.preventDefault();
    dropzone.classList.add("is-dragover");
  });
  dropzone.addEventListener("dragleave", function () {
    dropzone.classList.remove("is-dragover");
  });
  dropzone.addEventListener("drop", function (ev) {
    ev.preventDefault();
    dropzone.classList.remove("is-dragover");
    if (ev.dataTransfer && ev.dataTransfer.files && ev.dataTransfer.files[0]) {
      setSelectedFile(ev.dataTransfer.files[0]);
    }
  });

  $("upload-form").addEventListener("submit", async function (ev) {
    ev.preventDefault();
    var f = state.selectedUploadFile || (fileInput.files && fileInput.files[0]);
    if (!f) {
      showToast("יש לבחור קובץ להעלאה.", true);
      return;
    }
    var fd = new FormData();
    fd.append("file", f);
    fd.append("course_name", $("upload-course").value.trim() || "כללי");
    fd.append("lesson_name", $("upload-lesson").value.trim());
    fd.append("force_local_whisper", String($("upload-force-whisper").checked));
    fd.append("manual_mode", String($("upload-manual-mode").checked));

    try {
      await apiFetch("/api/jobs/upload", { method: "POST", body: fd });
      setSelectedFile(null);
      fileInput.value = "";
      $("upload-lesson").value = "";
      showToast("הקובץ הועלה ונוסף לתור");
      await loadJobs();
    } catch (err) {
      showToast(err.message, true);
    }
  });

  /* =========================================================================
     Queue Rendering & Actions
     ========================================================================= */
  var STATUS_LABELS = {
    queued: "ממתין בתור",
    downloading: "מוריד / מאתר כתוביות",
    transcribing: "מתמלל מקומית",
    waiting_rpm: "השהיית RPM",
    generating_ai: "מפיק JSON מ-AI",
    awaiting_manual_json: "ממתין להדבקת JSON (0 טוקנים)",
    compiling: "מקמפל HTML5",
    completed: "הושלם",
    failed: "נעצר בשגיאה",
    paused: "מושהה",
    cancelled: "בוטל",
  };

  function updateTokenSummary() {
    var totalIn = 0;
    var totalOut = 0;
    var totalAll = 0;
    state.jobs.forEach(function (j) {
      var t = j.tokens || {};
      totalIn += Number(t.actual_input_tokens || 0);
      totalOut += Number(t.actual_output_tokens || 0);
      totalAll += Number(t.total_tokens || 0);
    });
    $("chip-tokens").textContent = "טוקנים: " + totalAll + " (קלט " + totalIn + " / פלט " + totalOut + ")";
  }

  function renderJobs() {
    var listEl = $("jobs-list");
    var resumeAllBtn = $("btn-resume-all");
    updateTokenSummary();

    var hasResumable = state.jobs.some(function (j) {
      return j.status === "failed" || j.status === "paused";
    });
    if (resumeAllBtn) resumeAllBtn.classList.toggle("is-hidden", !hasResumable);

    if (!state.jobs.length) {
      listEl.innerHTML = '<div class="empty-state">התור ריק. הדביקו קישורי Zoom או העלו קובץ כדי להתחיל.</div>';
      return;
    }

    listEl.innerHTML = state.jobs
      .map(function (job) {
        var cp = job.checkpoints || {};
        var tok = job.tokens || {};
        var statusHe = STATUS_LABELS[job.status] || job.status;
        var pct = Math.min(100, Math.max(0, Number(job.progress || 0)));

        var p1Done = cp.has_audio || cp.has_raw_transcript || cp.has_clean_transcript;
        var p2Done = cp.has_clean_transcript;
        var p3Done = cp.has_guide_data;
        var p4Done = cp.has_guide_html;

        var actions = [];
        if (job.status === "failed" || job.status === "paused" || job.status === "cancelled") {
          actions.push(
            '<button type="button" class="btn btn-gold btn-sm" data-job-resume="' + escapeHtml(job.id) + '">המשך מהנקודה שבה נעצר</button>'
          );
        }
        if (job.status === "awaiting_manual_json" || (cp.has_clean_transcript && !cp.has_guide_html && job.status !== "generating_ai")) {
          actions.push(
            '<button type="button" class="btn btn-primary btn-sm" data-job-manual="' + escapeHtml(job.id) + '">פרומפט ו-JSON ידני</button>'
          );
        }
        if (cp.has_guide_html) {
          actions.push(
            '<button type="button" class="btn btn-primary btn-sm" data-preview-course="' +
              escapeHtml(job.course_slug) +
              '" data-preview-lesson="' +
              escapeHtml(job.lesson_slug) +
              '" data-preview-title="' +
              escapeHtml(job.lesson_name) +
              '">תצוגה מקדימה</button>'
          );
          actions.push(
            '<a class="btn btn-secondary btn-sm" href="/api/lessons/' +
              encodeURIComponent(job.course_slug) +
              "/" +
              encodeURIComponent(job.lesson_slug) +
              '/download">הורדה</a>'
          );
        }
        if (["queued", "downloading", "transcribing", "waiting_rpm", "generating_ai"].indexOf(job.status) !== -1) {
          actions.push(
            '<button type="button" class="btn btn-outline btn-sm" data-job-cancel="' + escapeHtml(job.id) + '">ביטול</button>'
          );
        }
        actions.push(
          '<button type="button" class="btn btn-danger btn-sm" data-job-delete="' + escapeHtml(job.id) + '">הסרה</button>'
        );

        var errHtml = job.error
          ? '<div class="alert-banner alert-error">' + escapeHtml(job.error) + "</div>"
          : "";

        return (
          '<article class="job-card status-' +
          escapeHtml(job.status) +
          '">' +
          '<div class="job-top">' +
          '<div><div class="job-title">' +
          escapeHtml(job.course_name) +
          " — " +
          escapeHtml(job.lesson_name) +
          '</div><div class="job-meta-sub">' +
          escapeHtml(job.url || job.uploaded_filename || "") +
          "</div></div>" +
          '<div class="job-badges">' +
          '<span class="badge-pill">' +
          escapeHtml(statusHe) +
          "</span>" +
          '<span class="badge-pill">משוער: ~' +
          Number(tok.estimated_input_tokens || 0) +
          " | בפועל: " +
          Number(tok.total_tokens || 0) +
          "</span>" +
          "</div></div>" +
          '<div class="stage-pills">' +
          '<span class="stage-pill ' + (p1Done ? "is-done" : job.stage === "acquire" ? "is-active" : "") + '">' + (p1Done ? "✓ " : "") + "הורדה / כתוביות</span>" +
          '<span class="stage-pill ' + (p2Done ? "is-done" : job.stage === "transcribe" ? "is-active" : "") + '">' + (p2Done ? "✓ " : "") + "תמלול וניקוי</span>" +
          '<span class="stage-pill ' + (p3Done ? "is-done" : job.stage === "ai_json" || job.stage === "manual_json" ? "is-active" : "") + '">' + (p3Done ? "✓ " : "") + "AI JSON</span>" +
          '<span class="stage-pill ' + (p4Done ? "is-done" : job.stage === "compiling" ? "is-active" : "") + '">' + (p4Done ? "✓ " : "") + "קומפילציה HTML5</span>" +
          "</div>" +
          '<div class="progress-track"><div class="progress-fill" style="width:' + pct + '%"></div></div>' +
          '<div class="job-bottom">' +
          '<div class="job-msg">' + escapeHtml(job.message) + " (" + Math.round(pct) + "%)</div>" +
          '<div class="job-actions">' + actions.join("") + "</div>" +
          "</div>" +
          errHtml +
          "</article>"
        );
      })
      .join("");
  }

  async function loadJobs() {
    try {
      var res = await apiFetch("/api/jobs");
      state.jobs = res.jobs || [];
      renderJobs();
    } catch (err) {
      showToast("שגיאה בטעינת התור: " + err.message, true);
    }
  }

  $("btn-refresh-jobs").addEventListener("click", loadJobs);
  $("btn-resume-all").addEventListener("click", async function () {
    try {
      var res = await apiFetch("/api/jobs/resume-all", { method: "POST" });
      showToast("חודשו " + res.resumed + " משימות");
      await loadJobs();
    } catch (err) {
      showToast(err.message, true);
    }
  });

  document.addEventListener("click", async function (ev) {
    var resumeBtn = ev.target.closest("[data-job-resume]");
    if (resumeBtn) {
      var jid = resumeBtn.getAttribute("data-job-resume");
      try {
        await apiFetch("/api/jobs/" + encodeURIComponent(jid) + "/resume", { method: "POST" });
        showToast("המשימה חודשה מהנקודה שבה נעצרה");
        await loadJobs();
      } catch (err) {
        showToast(err.message, true);
      }
      return;
    }

    var cancelBtn = ev.target.closest("[data-job-cancel]");
    if (cancelBtn) {
      var cid = cancelBtn.getAttribute("data-job-cancel");
      try {
        await apiFetch("/api/jobs/" + encodeURIComponent(cid) + "/cancel", { method: "POST" });
        await loadJobs();
      } catch (err) {
        showToast(err.message, true);
      }
      return;
    }

    var delBtn = ev.target.closest("[data-job-delete]");
    if (delBtn) {
      var did = delBtn.getAttribute("data-job-delete");
      try {
        await apiFetch("/api/jobs/" + encodeURIComponent(did), { method: "DELETE" });
        await loadJobs();
      } catch (err) {
        showToast(err.message, true);
      }
      return;
    }

    var manualBtn = ev.target.closest("[data-job-manual]");
    if (manualBtn) {
      openManualModalForJob(manualBtn.getAttribute("data-job-manual"));
      return;
    }

    var prevBtn = ev.target.closest("[data-preview-course]");
    if (prevBtn) {
      openPreviewModal(
        prevBtn.getAttribute("data-preview-course"),
        prevBtn.getAttribute("data-preview-lesson"),
        prevBtn.getAttribute("data-preview-title")
      );
    }
  });

  /* =========================================================================
     Zero-API Manual Mode Modal
     ========================================================================= */
  async function openManualModalForJob(jobId) {
    state.activeManualJobId = jobId;
    state.activeManualLesson = null;
    $("manual-error-box").classList.add("is-hidden");
    $("manual-json-input").value = "";
    validateManualJsonLive();
    try {
      var bundle = await apiFetch("/api/jobs/" + encodeURIComponent(jobId) + "/prompt");
      $("manual-modal-sub").textContent = bundle.course_name + " — " + bundle.lesson_name;
      $("manual-token-est").textContent = "קלט משוער: ~" + bundle.estimated_input_tokens + " טוקנים";
      $("manual-prompt-preview").value = bundle.full_prompt;
      openModal("manual-modal");
    } catch (err) {
      showToast(err.message, true);
    }
  }

  async function openManualModalForLesson(courseSlug, lessonSlug, title) {
    state.activeManualJobId = null;
    state.activeManualLesson = { courseSlug: courseSlug, lessonSlug: lessonSlug };
    $("manual-error-box").classList.add("is-hidden");
    $("manual-json-input").value = "";
    validateManualJsonLive();
    try {
      var bundle = await apiFetch(
        "/api/lessons/" + encodeURIComponent(courseSlug) + "/" + encodeURIComponent(lessonSlug) + "/prompt"
      );
      $("manual-modal-sub").textContent = title || lessonSlug;
      $("manual-token-est").textContent = "קלט משוער: ~" + bundle.estimated_input_tokens + " טוקנים";
      $("manual-prompt-preview").value = bundle.full_prompt;
      openModal("manual-modal");
    } catch (err) {
      showToast(err.message, true);
    }
  }

  function validateManualJsonLive() {
    var raw = $("manual-json-input").value.trim();
    var badge = $("manual-json-status");
    if (!raw) {
      badge.textContent = "ממתין ל-JSON";
      badge.className = "json-status-badge";
      return;
    }
    var cleaned = raw;
    var m = cleaned.match(/```(?:json)?\s*([\s\S]*?)```/i);
    if (m) cleaned = m[1].trim();
    var start = cleaned.indexOf("{");
    var end = cleaned.lastIndexOf("}");
    if (start !== -1 && end > start) cleaned = cleaned.slice(start, end + 1);
    try {
      JSON.parse(cleaned);
      badge.textContent = "JSON תקין ✓";
      badge.className = "json-status-badge is-ok";
    } catch (e) {
      badge.textContent = "מבנה JSON לא שלם";
      badge.className = "json-status-badge is-bad";
    }
  }

  $("manual-json-input").addEventListener("input", validateManualJsonLive);

  $("btn-copy-manual-prompt").addEventListener("click", async function () {
    var text = $("manual-prompt-preview").value;
    if (!text) return;
    try {
      await navigator.clipboard.writeText(text);
      showToast("הפרומפט המלא הועתק ללוח!");
    } catch (e) {
      $("manual-prompt-preview").select();
      document.execCommand("copy");
      showToast("הפרומפט המלא הועתק ללוח!");
    }
  });

  $("btn-compile-manual-json").addEventListener("click", async function () {
    var jsonText = $("manual-json-input").value.trim();
    var errBox = $("manual-error-box");
    errBox.classList.add("is-hidden");
    if (!jsonText) {
      errBox.textContent = "אנא הדביקו תחילה את ה-JSON שהתקבל מהצ'אט.";
      errBox.classList.remove("is-hidden");
      return;
    }
    try {
      if (state.activeManualJobId) {
        await apiFetch("/api/jobs/" + encodeURIComponent(state.activeManualJobId) + "/manual-json", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ json_text: jsonText }),
        });
      } else if (state.activeManualLesson) {
        await apiFetch(
          "/api/lessons/" +
            encodeURIComponent(state.activeManualLesson.courseSlug) +
            "/" +
            encodeURIComponent(state.activeManualLesson.lessonSlug) +
            "/manual-json",
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ json_text: jsonText }),
          }
        );
      }
      closeModal("manual-modal");
      showToast("המדריך קומפל מקומית בהצלחה (0 טוקנים)!");
      await loadJobs();
      await loadLessons();
    } catch (err) {
      errBox.textContent = err.message;
      errBox.classList.remove("is-hidden");
    }
  });

  /* =========================================================================
     Course Library
     ========================================================================= */
  function openPreviewModal(courseSlug, lessonSlug, title) {
    var guideUrl = "/api/lessons/" + encodeURIComponent(courseSlug) + "/" + encodeURIComponent(lessonSlug) + "/guide";
    var dlUrl = "/api/lessons/" + encodeURIComponent(courseSlug) + "/" + encodeURIComponent(lessonSlug) + "/download";
    $("preview-modal-title").textContent = title || lessonSlug;
    $("preview-iframe").src = guideUrl;
    $("preview-open-tab").href = guideUrl;
    $("preview-download-link").href = dlUrl;
    openModal("preview-modal");
  }

  function renderLessons() {
    var container = $("library-container");
    var q = ($("library-search").value || "").trim().toLowerCase();
    var filtered = state.lessons.filter(function (l) {
      if (!q) return true;
      return (
        (l.course_name || "").toLowerCase().indexOf(q) !== -1 ||
        (l.lesson_name || "").toLowerCase().indexOf(q) !== -1 ||
        (l.title || "").toLowerCase().indexOf(q) !== -1
      );
    });

    if (!filtered.length) {
      container.innerHTML = '<div class="empty-state">לא נמצאו שיעורים תואמים.</div>';
      return;
    }

    var grouped = {};
    filtered.forEach(function (l) {
      var cName = l.course_name || "כללי";
      if (!grouped[cName]) grouped[cName] = [];
      grouped[cName].push(l);
    });

    container.innerHTML = Object.keys(grouped)
      .map(function (cName) {
        var cards = grouped[cName]
          .map(function (l) {
            var cp = l.checkpoints || {};
            var tok = l.tokens || {};
            var cs = encodeURIComponent(l.course_slug);
            var ls = encodeURIComponent(l.lesson_slug);

            var pills = [
              cp.has_audio ? '<span class="stage-pill is-done">אודיו</span>' : "",
              cp.has_clean_transcript ? '<span class="stage-pill is-done">תמליל נקי</span>' : "",
              cp.has_guide_data ? '<span class="stage-pill is-done">JSON</span>' : "",
              cp.has_guide_html ? '<span class="stage-pill is-done">HTML5</span>' : "",
            ].join("");

            var btns = [];
            if (cp.has_guide_html) {
              btns.push(
                '<button type="button" class="btn btn-primary btn-sm" data-preview-course="' +
                  escapeHtml(l.course_slug) +
                  '" data-preview-lesson="' +
                  escapeHtml(l.lesson_slug) +
                  '" data-preview-title="' +
                  escapeHtml(l.title) +
                  '">תצוגה מקדימה</button>'
              );
              btns.push(
                '<a class="btn btn-secondary btn-sm" href="/api/lessons/' + cs + "/" + ls + '/guide" target="_blank" rel="noopener">לשונית חדשה</a>'
              );
              btns.push(
                '<a class="btn btn-gold btn-sm" href="/api/lessons/' + cs + "/" + ls + '/download">הורדת guide.html</a>'
              );
            }
            if (cp.has_clean_transcript) {
              btns.push(
                '<button type="button" class="btn btn-outline btn-sm" data-view-transcript="' +
                  escapeHtml(l.course_slug) +
                  "|" +
                  escapeHtml(l.lesson_slug) +
                  "|" +
                  escapeHtml(l.title) +
                  '">תמליל נקי</button>'
              );
              btns.push(
                '<button type="button" class="btn btn-outline btn-sm" data-lesson-manual="' +
                  escapeHtml(l.course_slug) +
                  "|" +
                  escapeHtml(l.lesson_slug) +
                  "|" +
                  escapeHtml(l.title) +
                  '">הדבקת JSON</button>'
              );
            }
            if (cp.has_guide_data) {
              btns.push(
                '<button type="button" class="btn btn-outline btn-sm" data-recompile="' +
                  escapeHtml(l.course_slug) +
                  "|" +
                  escapeHtml(l.lesson_slug) +
                  '">קומפילציה מחדש (0 טוקנים)</button>'
              );
            }

            return (
              '<article class="lesson-card">' +
              '<div class="lesson-title">' + escapeHtml(l.title || l.lesson_name) + "</div>" +
              '<div class="stage-pills">' + pills + "</div>" +
              '<div class="job-meta-sub">טוקנים בפועל: ' + Number(tok.total_tokens || 0) + " (" + escapeHtml(tok.model || "—") + ")</div>" +
              '<div class="lesson-actions">' + btns.join("") + "</div>" +
              "</article>"
            );
          })
          .join("");

        return (
          '<div class="course-group">' +
          '<h3 class="course-group-title">' + escapeHtml(cName) + "</h3>" +
          '<div class="lessons-grid">' + cards + "</div>" +
          "</div>"
        );
      })
      .join("");
  }

  async function loadLessons() {
    try {
      var res = await apiFetch("/api/lessons");
      state.lessons = res.lessons || [];
      renderLessons();
    } catch (err) {
      showToast("שגיאה בטעינת הספרייה: " + err.message, true);
    }
  }

  $("library-search").addEventListener("input", renderLessons);
  $("btn-refresh-library").addEventListener("click", loadLessons);

  document.addEventListener("click", async function (ev) {
    var transBtn = ev.target.closest("[data-view-transcript]");
    if (transBtn) {
      var parts = transBtn.getAttribute("data-view-transcript").split("|");
      try {
        var resp = await fetch(
          "/api/lessons/" + encodeURIComponent(parts[0]) + "/" + encodeURIComponent(parts[1]) + "/artifact/transcript_clean.txt"
        );
        if (!resp.ok) throw new Error("התמליל לא נמצא");
        $("transcript-modal-title").textContent = "תמליל נקי: " + (parts[2] || parts[1]);
        $("transcript-viewer-text").value = await resp.text();
        openModal("transcript-modal");
      } catch (err) {
        showToast(err.message, true);
      }
      return;
    }

    var manualLBtn = ev.target.closest("[data-lesson-manual]");
    if (manualLBtn) {
      var mp = manualLBtn.getAttribute("data-lesson-manual").split("|");
      openManualModalForLesson(mp[0], mp[1], mp[2]);
      return;
    }

    var recompileBtn = ev.target.closest("[data-recompile]");
    if (recompileBtn) {
      var rp = recompileBtn.getAttribute("data-recompile").split("|");
      try {
        await apiFetch(
          "/api/lessons/" + encodeURIComponent(rp[0]) + "/" + encodeURIComponent(rp[1]) + "/recompile",
          { method: "POST" }
        );
        showToast("המדריך קומפל מחדש בהצלחה (0 טוקנים)");
        await loadLessons();
      } catch (err) {
        showToast(err.message, true);
      }
    }
  });

  /* =========================================================================
     SSE Live Updates
     ========================================================================= */
  function connectSSE() {
    var es = new EventSource("/api/events");

    es.addEventListener("job_update", function (ev) {
      try {
        var updated = JSON.parse(ev.data);
        var found = false;
        state.jobs = state.jobs.map(function (j) {
          if (j.id === updated.id) {
            found = true;
            return updated;
          }
          return j;
        });
        if (!found) state.jobs.unshift(updated);

        var rpmBanner = $("rpm-banner");
        if (updated.status !== "waiting_rpm" && rpmBanner) {
          rpmBanner.classList.add("is-hidden");
        }
        renderJobs();
        if (updated.status === "completed") loadLessons();
      } catch (e) {
        // ignore parse errors
      }
    });

    es.addEventListener("job_deleted", function (ev) {
      try {
        var info = JSON.parse(ev.data);
        state.jobs = state.jobs.filter(function (j) {
          return j.id !== info.id;
        });
        renderJobs();
      } catch (e) {
        // ignore
      }
    });

    es.addEventListener("rpm_countdown", function (ev) {
      try {
        var d = JSON.parse(ev.data);
        var rpmBanner = $("rpm-banner");
        if (rpmBanner) {
          if (d.remaining > 0) {
            rpmBanner.textContent = "השהיית RPM: ממתין " + d.remaining + " שניות...";
            rpmBanner.classList.remove("is-hidden");
          } else {
            rpmBanner.classList.add("is-hidden");
          }
        }
      } catch (e) {
        // ignore
      }
    });

    es.onerror = function () {
      es.close();
      setTimeout(connectSSE, 3000);
    };
  }

  /* Init */
  loadHealthAndSettings();
  loadJobs();
  loadLessons();
  connectSSE();
})();
