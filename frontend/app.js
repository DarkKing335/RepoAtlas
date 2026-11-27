(() => {
  const STORAGE_KEY = "repoatlas_api_base_url";

  function sanitizeApiBaseUrl(raw) {
    const val = String(raw ?? "").trim().replace(/\/+$/, "");
    if (!val) return "";
    try {
      const parsed = new URL(val);
      if (parsed.protocol === "http:" || parsed.protocol === "https:") {
        return `${parsed.origin}${parsed.pathname.replace(/\/+$/, "")}`;
      }
    } catch {
      // Invalid URL
    }
    return "";
  }

  function detectDefaultApiUrl() {
    const saved = localStorage.getItem(STORAGE_KEY);
    if (saved !== null) return sanitizeApiBaseUrl(saved);
    if (window.REPOATLAS_CONFIG?.apiBaseUrl) return sanitizeApiBaseUrl(window.REPOATLAS_CONFIG.apiBaseUrl);
    const host = window.location.hostname;
    if ((host === "localhost" || host === "127.0.0.1") && window.location.port !== "8080") {
      return "http://127.0.0.1:8080";
    }
    return "";
  }

  const state = {
    apiBaseUrl: detectDefaultApiUrl(),
    analysis: null,
    activeTab: "overview",
    explorerMode: "symbols", // "symbols" | "files"
    selectedSymbolFqn: null,
    selectedFilePath: null,
    symbolFilter: "",
    symbolKindFilter: "all",
    graphEdgeKindFilter: "all",
    searchActiveIdx: -1,
    searchFlatResults: [],
    systemDesignFocus: "full",
    systemDesignCustomPrompt: "",
    systemDesignUseLlm: true,
    systemDesignLang: "vi",
    systemDesignLoading: false,
    systemDesignResult: null,
    tokenStats: null,
    presets: [],
    workspaces: [],
    discoverLoadedOnce: false,
    showAllApiEndpoints: false
  };

  const OFFLINE_FALLBACK_PRESETS = [
    {
      label: "Built-in Java + C# Demo",
      target: "demo",
      category: "Offline Fallback",
      description: "Local multi-module Java + C# sample repository"
    }
  ];

  const els = {
    targetInput: document.getElementById("targetInput"),
    useLlmCheckbox: document.getElementById("useLlmCheckbox"),
    useLlmLabel: document.getElementById("useLlmLabel"),
    chatSubtitle: document.getElementById("chatSubtitle"),
    analyzeForm: document.getElementById("analyzeForm"),
    analyzeBtn: document.getElementById("analyzeBtn"),
    presetList: document.getElementById("presetList"),
    toggleDiscoverBtn: document.getElementById("toggleDiscoverBtn"),
    discoverPanel: document.getElementById("discoverPanel"),
    discoverForm: document.getElementById("discoverForm"),
    discoverQueryInput: document.getElementById("discoverQueryInput"),
    discoverLangSelect: document.getElementById("discoverLangSelect"),
    discoverSearchBtn: document.getElementById("discoverSearchBtn"),
    discoverResults: document.getElementById("discoverResults"),
    statusBanner: document.getElementById("statusBanner"),
    backendStatusBadge: document.getElementById("backendStatusBadge"),
    toggleBackendConfig: document.getElementById("toggleBackendConfig"),
    apiConfigBox: document.getElementById("apiConfigBox"),
    apiUrlInput: document.getElementById("apiUrlInput"),
    saveApiUrlBtn: document.getElementById("saveApiUrlBtn"),
    activeRepoMeta: document.getElementById("activeRepoMeta"),
    metaRepoName: document.getElementById("metaRepoName"),
    metaRepoStats: document.getElementById("metaRepoStats"),
    openStaticWikiLink: document.getElementById("openStaticWikiLink"),
    analyzedWorkspacesBox: document.getElementById("analyzedWorkspacesBox"),
    analyzedWorkspacesCount: document.getElementById("analyzedWorkspacesCount"),
    analyzedWorkspacesList: document.getElementById("analyzedWorkspacesList"),
    mobileTabSelect: document.getElementById("mobileTabSelect"),
    sidebarSearchInput: document.getElementById("sidebarSearchInput"),
    sidebarSearchClear: document.getElementById("sidebarSearchClear"),
    sidebarSearchHint: document.getElementById("sidebarSearchHint"),
    sidebarSearchResults: document.getElementById("sidebarSearchResults"),
    mobileSearchInput: document.getElementById("mobileSearchInput"),
    mobileSearchResults: document.getElementById("mobileSearchResults"),
    chatToggleBtn: document.getElementById("chatToggleBtn"),
    chatCloseBtn: document.getElementById("chatCloseBtn"),
    chatPanel: document.getElementById("chatPanel"),
    chatMessages: document.getElementById("chatMessages"),
    chatForm: document.getElementById("chatForm"),
    chatInput: document.getElementById("chatInput")
  };

  function apiUrl(path) {
    const base = sanitizeApiBaseUrl(state.apiBaseUrl);
    const cleanPath = String(path ?? "");
    if (/^(javascript|data|vbscript):/i.test(cleanPath)) return "#";
    return `${base}${cleanPath}`;
  }

  async function parseJsonSafely(res) {
    const raw = await res.text();
    const trimmed = raw.trim();
    if (!trimmed) return {};
    try {
      return JSON.parse(trimmed);
    } catch {
      if (trimmed.startsWith("<")) {
        throw new Error(
          "Backend API is not connected here (received HTML 404 instead of JSON). Click 'Configure API Endpoint' below to connect http://127.0.0.1:8080 or your cloud backend URL, or open local http://127.0.0.1:5173."
        );
      }
      throw new Error(`Invalid JSON response (HTTP ${res.status})`);
    }
  }

  function escapeHtml(value) {
    return String(value ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function getSymbolLineBounds(sym) {
    const start = sym?.range?.start_line ?? sym?.line_range?.start ?? null;
    const end = sym?.range?.end_line ?? sym?.line_range?.end ?? start;
    return { start, end };
  }

  function formatLineBadge(sym) {
    const { start, end } = getSymbolLineBounds(sym);
    if (start == null) return "L?";
    return start === end ? `L${start}` : `L${start}–L${end}`;
  }

  function formatLineText(sym) {
    const { start, end } = getSymbolLineBounds(sym);
    if (start == null) return "Unknown lines";
    return `Line ${start} - ${end}`;
  }

  async function loadSourceSnippet(containerId, filePath, startLine = null, endLine = null, highlightStart = null, highlightEnd = null) {
    const box = document.getElementById(containerId);
    if (!box || !state.analysis || !filePath) return;
    try {
      const params = new URLSearchParams({ file_path: filePath });
      if (startLine != null) params.set("start_line", String(startLine));
      if (endLine != null) params.set("end_line", String(endLine));
      const res = await fetch(apiUrl(`/api/analyses/${state.analysis.analysis_id}/source?${params.toString()}`));
      if (!res.ok) {
        box.innerHTML = `<div class="p-3 text-xs text-outline">Source preview unavailable for this file.</div>`;
        return;
      }
      const data = await res.json();
      const lines = data.lines || [];
      if (!lines.length) {
        box.innerHTML = `<div class="p-3 text-xs text-outline">Empty file.</div>`;
        return;
      }
      box.innerHTML = `
        <div class="bg-slate-950 text-slate-100 rounded-xl overflow-hidden border border-slate-800">
          <div class="px-3.5 py-2 bg-slate-900 border-b border-slate-800 flex items-center justify-between text-[11px] font-mono text-slate-300">
            <span class="truncate">${escapeHtml(filePath)}</span>
            <span class="shrink-0">Lines ${data.start_line}–${data.end_line} of ${data.total_lines}</span>
          </div>
          <div class="max-h-72 overflow-auto font-mono text-[12px] leading-5 py-2">
            ${lines.map((entry) => {
              const isHighlighted = highlightStart != null && entry.line >= highlightStart && entry.line <= (highlightEnd ?? highlightStart);
              return `
                <div class="flex px-3 ${isHighlighted ? "bg-blue-500/20 border-l-2 border-blue-400" : "hover:bg-slate-900/70"}">
                  <span class="w-11 shrink-0 select-none text-right pr-3 text-slate-500">${entry.line}</span>
                  <pre class="whitespace-pre text-slate-100 flex-1">${escapeHtml(entry.text)}</pre>
                </div>
              `;
            }).join("")}
          </div>
        </div>
      `;
    } catch {
      box.innerHTML = `<div class="p-3 text-xs text-outline">Could not load source code.</div>`;
    }
  }

  function highlightMatch(text, query) {
    const raw = String(text ?? "");
    if (!query) return escapeHtml(raw);
    const idx = raw.toLowerCase().indexOf(query.toLowerCase());
    if (idx === -1) return escapeHtml(raw);
    const before = escapeHtml(raw.slice(0, idx));
    const match = escapeHtml(raw.slice(idx, idx + query.length));
    const after = escapeHtml(raw.slice(idx + query.length));
    return `${before}<mark class="bg-primary-fixed text-primary font-semibold rounded px-0.5">${match}</mark>${after}`;
  }

  function showBanner(type, message) {
    const styles = {
      info: "bg-blue-50 border-blue-200 text-blue-900",
      success: "bg-emerald-50 border-emerald-200 text-emerald-900",
      error: "bg-red-50 border-red-200 text-red-900"
    };
    const icons = { info: "hourglass_top", success: "check_circle", error: "error" };
    els.statusBanner.className = `mb-6 p-4 rounded-xl border text-sm flex items-center gap-3 ${styles[type] || styles.info}`;
    els.statusBanner.innerHTML = `<span class="material-symbols-outlined">${icons[type] || "info"}</span><div>${escapeHtml(message)}</div>`;
    els.statusBanner.classList.remove("hidden");
  }

  function hideBanner() {
    els.statusBanner.classList.add("hidden");
  }

  function renderPresetList(targets) {
    if (!els.presetList) return;
    const list = Array.isArray(targets) ? targets : [];
    state.presets = list;
    if (!list.length) {
      els.presetList.innerHTML = `<span class="text-outline">No presets available</span>`;
      return;
    }

    els.presetList.innerHTML = list.map((t) => {
      const targetVal = String(t.target ?? "");
      const labelVal = String(t.label || targetVal);
      const badgeVal = String(t.language || t.category || (targetVal === "demo" ? "Built-in" : "GitHub"));
      const isDemo = targetVal === "demo";
      return `
        <button
          type="button"
          data-preset="${escapeHtml(targetVal)}"
          title="${escapeHtml(t.description || targetVal)}"
          class="preset-btn inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full border transition ${isDemo ? "bg-primary-fixed border-primary/20 text-on-primary-fixed font-medium hover:opacity-90" : "bg-surface-low border-outline-variant/50 text-on-surface-variant hover:bg-outline-variant/30"}"
        >
          <span>${escapeHtml(labelVal)}</span>
          <span class="font-mono text-[10px] opacity-75">${escapeHtml(targetVal)}</span>
          <span class="px-1.5 py-0.5 rounded-full bg-white/80 text-primary font-mono text-[10px] font-semibold">${escapeHtml(badgeVal)}</span>
        </button>
      `;
    }).join("");

    els.presetList.querySelectorAll(".preset-btn").forEach((btn) => {
      btn.addEventListener("click", () => runAnalyze(btn.dataset.preset));
    });
  }

  async function fetchDemoTargets() {
    try {
      const res = await fetch(apiUrl("/api/demo-targets"));
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      const targets = Array.isArray(data) ? data : (data.targets || []);
      renderPresetList(targets);
    } catch {
      renderPresetList(OFFLINE_FALLBACK_PRESETS);
    }
    if (!state.analysis) {
      renderActiveTab();
    }
  }

  function renderDiscoverResults(repos) {
    if (!els.discoverResults) return;
    if (!repos.length) {
      els.discoverResults.innerHTML = `
        <div class="col-span-full p-4 rounded-xl bg-white border border-outline-variant/50 text-xs text-outline text-center">
          No matching GitHub repositories found. Try a different keyword or language filter.
        </div>
      `;
      return;
    }

    els.discoverResults.innerHTML = repos.map((repo) => {
      const fullName = String(repo.full_name || repo.name || "");
      const language = String(repo.language || "Unknown");
      const starsNum = repo.stars != null ? Number(repo.stars) : 0;
      const starsText = Number.isFinite(starsNum) ? starsNum.toLocaleString() : String(repo.stars ?? "0");
      const sizeNum = repo.size_kb != null ? Number(repo.size_kb) : null;
      const sizeText = sizeNum != null && Number.isFinite(sizeNum)
        ? `${sizeNum.toLocaleString()} KB`
        : (repo.size_kb != null ? `${String(repo.size_kb)} KB` : "N/A");
      const desc = String(repo.description || "No description provided.");

      return `
        <div class="p-3.5 rounded-xl bg-white border border-outline-variant/60 flex flex-col justify-between gap-2.5 shadow-sm">
          <div class="space-y-1.5 min-w-0">
            <div class="flex items-start justify-between gap-2">
              <div class="font-mono text-xs font-semibold text-primary break-all">${escapeHtml(fullName)}</div>
              <span class="shrink-0 px-2 py-0.5 rounded-full bg-primary-fixed text-on-primary-fixed font-mono text-[10px] font-semibold">${escapeHtml(language)}</span>
            </div>
            <p class="text-[11px] text-on-surface-variant line-clamp-2">${escapeHtml(desc)}</p>
          </div>
          <div class="flex items-center justify-between gap-2 pt-2 border-t border-outline-variant/30">
            <div class="flex items-center gap-2.5 text-[11px] text-outline font-mono">
              <span class="inline-flex items-center gap-0.5" title="Stars">
                <span class="material-symbols-outlined text-[14px] text-amber-500">star</span>
                <span>${escapeHtml(starsText)}</span>
              </span>
              <span title="Repository Size">${escapeHtml(sizeText)}</span>
            </div>
            <button
              type="button"
              data-repo-fullname="${escapeHtml(fullName)}"
              class="discover-analyze-btn inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-primary hover:bg-primary-container text-white text-[11px] font-semibold transition"
            >
              <span class="material-symbols-outlined text-[14px]">play_arrow</span>
              <span>Analyze</span>
            </button>
          </div>
        </div>
      `;
    }).join("");

    els.discoverResults.querySelectorAll(".discover-analyze-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const targetRepo = btn.dataset.repoFullname;
        if (!targetRepo) return;
        els.discoverPanel?.classList.add("hidden");
        els.toggleDiscoverBtn?.setAttribute("aria-expanded", "false");
        runAnalyze(targetRepo);
      });
    });
  }

  let discoverAbortController = null;
  let discoverRequestSeq = 0;

  async function runDiscoverRepos(isAutoInit = false) {
    if (!els.discoverResults) return;
    const q = (els.discoverQueryInput?.value || "").trim();
    const language = els.discoverLangSelect?.value || "all";

    if (discoverAbortController) {
      discoverAbortController.abort();
    }
    discoverAbortController = new AbortController();
    const reqId = ++discoverRequestSeq;

    if (els.discoverSearchBtn) els.discoverSearchBtn.disabled = true;
    els.discoverResults.innerHTML = `
      <div class="col-span-full p-4 rounded-xl bg-white border border-outline-variant/50 text-xs text-on-surface-variant flex items-center justify-center gap-2">
        <span class="material-symbols-outlined text-[16px] text-primary">hourglass_top</span>
        <span>Searching GitHub repositories...</span>
      </div>
    `;

    try {
      const params = new URLSearchParams({ q, language });
      const res = await fetch(apiUrl(`/api/repos/discover?${params.toString()}`), {
        signal: discoverAbortController.signal,
      });
      const data = await parseJsonSafely(res).catch((e) => {
        if (!res.ok) return {};
        throw e;
      });
      if (reqId !== discoverRequestSeq) return;
      if (!res.ok) {
        if (isAutoInit && !q && (res.status === 400 || res.status === 422)) {
          els.discoverResults.innerHTML = `
            <div class="col-span-full p-4 rounded-xl bg-white border border-outline-variant/50 text-xs text-outline text-center">
              Enter keywords (e.g. <code>spring boot</code>, <code>clean architecture</code>) and click Search to browse real GitHub repositories.
            </div>
          `;
          return;
        }
        throw new Error(data.detail || `HTTP ${res.status}`);
      }
      state.discoverLoadedOnce = true;
      const repos = Array.isArray(data) ? data : (data.repos || data.items || data.results || []);
      renderDiscoverResults(repos);
    } catch (err) {
      if (err?.name === "AbortError" || reqId !== discoverRequestSeq) return;
      els.discoverResults.innerHTML = `
        <div class="col-span-full p-4 rounded-xl bg-red-50 border border-red-200 text-xs text-red-800">
          GitHub repository discovery failed: ${escapeHtml(err.message)}
        </div>
      `;
    } finally {
      if (reqId === discoverRequestSeq && els.discoverSearchBtn) {
        els.discoverSearchBtn.disabled = false;
      }
    }
  }

  function applyAnalysisState(data) {
    state.analysis = data;
    state.selectedSymbolFqn = null;
    state.selectedFilePath = null;
    state.systemDesignResult = null;
    state.tokenStats = null;
    state.showAllApiEndpoints = false;
    els.activeRepoMeta.classList.remove("hidden");
    els.metaRepoName.textContent = data.repository.name;
    els.metaRepoStats.textContent = `${data.repository.total_files} files · ${data.repository.total_symbols} symbols · ${data.graph.stats.edge_count} edges`;
    els.openStaticWikiLink.href = apiUrl(data.wiki_url);
  }

  function renderAnalyzedWorkspaces(items) {
    if (!els.analyzedWorkspacesBox || !els.analyzedWorkspacesList) return;
    const list = Array.isArray(items) ? items : [];
    state.workspaces = list;
    if (els.analyzedWorkspacesCount) {
      els.analyzedWorkspacesCount.textContent = String(list.length);
    }

    if (!list.length) {
      els.analyzedWorkspacesBox.classList.add("hidden");
      els.analyzedWorkspacesList.innerHTML = "";
      return;
    }

    els.analyzedWorkspacesBox.classList.remove("hidden");
    const activeId = state.analysis?.analysis_id || "";

    els.analyzedWorkspacesList.innerHTML = list.map((item) => {
      const id = String(item.analysis_id || "");
      const rawRepoName = String(item.name || item.repository?.name || "");
      const name = String(
        item.target && item.target !== "demo" && (!rawRepoName || rawRepoName.startsWith("repoatlas_repo_"))
          ? item.target
          : (rawRepoName || item.target || id)
      );
      const totalFiles = item.total_files ?? item.repository?.total_files ?? 0;
      const totalSymbols = item.total_symbols ?? item.repository?.total_symbols ?? 0;
      const llmEnabled = Boolean(item.llm_enabled ?? item.repository?.llm_enabled);
      const isActive = Boolean(activeId && id === activeId);

      return `
        <button
          type="button"
          data-analysis-id="${escapeHtml(id)}"
          class="workspace-switch-btn w-full text-left p-2 rounded-lg border transition ${isActive ? "bg-primary-fixed/80 border-primary/40 text-on-primary-fixed" : "bg-white border-outline-variant/50 text-on-surface hover:bg-surface"}"
        >
          <div class="flex items-center justify-between gap-1.5">
            <span class="font-mono text-[11px] font-semibold truncate">${escapeHtml(name)}</span>
            <span class="shrink-0 px-1.5 py-0.5 rounded text-[9px] font-mono font-semibold ${llmEnabled ? "bg-primary text-white" : "bg-surface-low text-outline"}">
              ${llmEnabled ? "LLM" : "AST"}
            </span>
          </div>
          <div class="text-[10px] text-on-surface-variant font-mono mt-0.5">
            ${escapeHtml(String(totalFiles))} files · ${escapeHtml(String(totalSymbols))} symbols
          </div>
        </button>
      `;
    }).join("");

    els.analyzedWorkspacesList.querySelectorAll(".workspace-switch-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const analysisId = btn.dataset.analysisId;
        if (analysisId) switchWorkspace(analysisId);
      });
    });
  }

  async function refreshAnalyzedWorkspaces() {
    try {
      const res = await fetch(apiUrl("/api/analyses"));
      if (!res.ok) return;
      const data = await res.json();
      const items = Array.isArray(data) ? data : (data.analyses || data.items || []);
      renderAnalyzedWorkspaces(items);
    } catch {
      // Non-fatal if endpoint is unavailable
    }
  }

  async function switchWorkspace(analysisId) {
    if (!analysisId) return;
    if (state.analysis?.analysis_id === analysisId) return;
    showBanner("info", "Switching repository workspace...");
    try {
      const res = await fetch(apiUrl(`/api/analyses/${encodeURIComponent(analysisId)}`));
      const data = await parseJsonSafely(res);
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);

      applyAnalysisState(data);
      if (els.targetInput) {
        els.targetInput.value = data.target || data.repository?.name || "";
      }
      renderAnalyzedWorkspaces(state.workspaces);
      renderActiveTab();
      showBanner("success", `Switched workspace to '${data.repository.name}' (${data.repository.total_files} files, ${data.repository.total_symbols} symbols).`);
    } catch (err) {
      showBanner("error", `Failed to switch workspace: ${err.message}`);
    }
  }

  async function probeHealthEndpoint(base) {
    const prefix = sanitizeApiBaseUrl(base);
    const res = await fetch(`${prefix}/api/health`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await parseJsonSafely(res);
    if (!data || data.status !== "ok") throw new Error("Unexpected /api/health payload");
    return data;
  }

  async function checkBackendHealth() {
    els.backendStatusBadge.innerHTML = `<span class="w-2 h-2 rounded-full bg-amber-400"></span> Checking...`;
    try {
      let data = null;
      try {
        data = await probeHealthEndpoint(state.apiBaseUrl);
      } catch (primaryErr) {
        const savedVal = sanitizeApiBaseUrl(localStorage.getItem(STORAGE_KEY));
        if (!state.apiBaseUrl && !savedVal) {
          data = await probeHealthEndpoint("http://127.0.0.1:8080");
          state.apiBaseUrl = "http://127.0.0.1:8080";
          if (els.apiUrlInput) els.apiUrlInput.value = state.apiBaseUrl;
        } else {
          throw primaryErr;
        }
      }
      els.backendStatusBadge.className = "inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full bg-emerald-50 text-emerald-700 font-medium";
      els.backendStatusBadge.innerHTML = `<span class="w-2 h-2 rounded-full bg-emerald-500"></span> Online v${escapeHtml(data.version || "0.1")}`;
      if (data.llm_configured && data.llm_model) {
        const shortName = data.llm_model.split("/").pop();
        if (els.useLlmLabel) els.useLlmLabel.textContent = `Use LLM (${shortName})`;
        if (els.chatSubtitle) els.chatSubtitle.textContent = `Powered by ${data.llm_model}`;
        els.useLlmCheckbox.checked = true;
      }
      await Promise.allSettled([fetchDemoTargets(), refreshAnalyzedWorkspaces()]);
      return true;
    } catch {
      els.backendStatusBadge.className = "inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full bg-red-50 text-red-700 font-medium";
      els.backendStatusBadge.innerHTML = `<span class="w-2 h-2 rounded-full bg-red-500"></span> Offline`;
      renderPresetList(OFFLINE_FALLBACK_PRESETS);
      if (!state.analysis) {
        renderActiveTab();
      }
      return false;
    }
  }

  function switchTab(tab) {
    state.activeTab = tab;
    document.querySelectorAll(".nav-item").forEach((btn) => {
      const active = btn.dataset.tab === tab;
      btn.classList.toggle("active", active);
      btn.classList.toggle("text-on-surface-variant", !active);
    });
    if (els.mobileTabSelect.value !== tab) els.mobileTabSelect.value = tab;

    document.querySelectorAll(".tab-panel").forEach((panel) => {
      panel.classList.toggle("hidden", panel.id !== `tab-${tab}`);
    });
    renderActiveTab();
  }

  // --- Global Sidebar Search ("Search files, symbols...") ---
  const DOC_PAGES = [
    { type: "section", label: "Project Overview", subtitle: "Dashboard & Metrics", target: "overview", icon: "analytics" },
    { type: "section", label: "Tech Stack", subtitle: "Languages, frameworks & build tools", target: "tech", icon: "layers" },
    { type: "section", label: "Architecture", subtitle: "System layers & components", target: "architecture", icon: "account_tree" },
    { type: "section", label: "Modules", subtitle: "6-tier structural taxonomy", target: "modules", icon: "view_module" },
    { type: "section", label: "Tests", subtitle: "Test suites & frameworks", target: "tests", icon: "terminal" },
    { type: "section", label: "Knowledge Graph", subtitle: "Nodes, edges & dependencies", target: "graph", icon: "schema" },
    { type: "section", label: "System Design AI", subtitle: "C4 diagrams, ADRs, bottlenecks & token saver", target: "system-design", icon: "design_services" }
  ];

  function computeSearchResults(query) {
    const q = query.trim().toLowerCase();
    if (!q) return [];

    const sections = DOC_PAGES.filter((p) => p.label.toLowerCase().includes(q) || p.subtitle.toLowerCase().includes(q));
    if (!state.analysis) return sections;

    const files = (state.analysis.files || [])
      .filter((f) => (f.file_path || "").toLowerCase().includes(q))
      .slice(0, 8)
      .map((f) => {
        const parts = (f.file_path || "").split(/[\\/]/);
        return {
          type: "file",
          label: parts[parts.length - 1] || f.file_path,
          subtitle: f.file_path,
          language: f.language,
          target: f.file_path,
          icon: "description"
        };
      });

    const symbols = (state.analysis.symbols || [])
      .filter((s) => (s.name || "").toLowerCase().includes(q) || (s.fully_qualified_name || "").toLowerCase().includes(q))
      .sort((a, b) => {
        const aStarts = (a.name || "").toLowerCase().startsWith(q) ? 0 : 1;
        const bStarts = (b.name || "").toLowerCase().startsWith(q) ? 0 : 1;
        return aStarts - bStarts || (a.name || "").localeCompare(b.name || "");
      })
      .slice(0, 12)
      .map((s) => ({
        type: "symbol",
        label: s.name,
        subtitle: `${s.fully_qualified_name} · ${formatLineBadge(s)}`,
        kind: s.kind,
        target: s.fully_qualified_name,
        icon: s.kind === "class" || s.kind === "interface" ? "data_object" : "code"
      }));

    return [...files, ...symbols, ...sections].slice(0, 18);
  }

  function openSearchResult(item) {
    if (!item) return;
    hideSearchDropdowns();
    if (item.type === "section") {
      switchTab(item.target);
    } else if (item.type === "file") {
      state.explorerMode = "files";
      state.selectedFilePath = item.target;
      switchTab("symbols");
    } else if (item.type === "symbol") {
      state.explorerMode = "symbols";
      state.selectedSymbolFqn = item.target;
      switchTab("symbols");
    }
  }

  function renderSearchDropdown(container, query, items) {
    if (!query.trim()) {
      container.classList.add("hidden");
      container.innerHTML = "";
      return;
    }

    if (!items.length) {
      const hint = state.analysis
        ? `No files or symbols matching "${escapeHtml(query)}"`
        : `Analyze a repository (or click Demo) to search files & symbols`;
      container.innerHTML = `<div class="px-4 py-3 text-xs text-outline">${hint}</div>`;
      container.classList.remove("hidden");
      return;
    }

    const groups = [
      { type: "file", title: "Files" },
      { type: "symbol", title: "Symbols" },
      { type: "section", title: "Documentation" }
    ];

    let html = "";
    let flatIdx = 0;
    const flatOrder = [];

    groups.forEach((group) => {
      const groupItems = items.filter((i) => i.type === group.type);
      if (!groupItems.length) return;
      html += `<div class="px-3.5 py-1.5 text-[10px] font-semibold uppercase tracking-wider text-outline bg-surface-low/80">${group.title}</div>`;
      groupItems.forEach((item) => {
        const idx = flatIdx++;
        flatOrder.push(item);
        const isActive = idx === state.searchActiveIdx;
        const badge = item.kind || item.language || "";
        html += `
          <button
            type="button"
            data-search-idx="${idx}"
            class="search-result-btn w-full text-left px-3.5 py-2 flex items-start gap-2.5 transition ${isActive ? "bg-secondary-container/70" : "hover:bg-surface-low"}"
          >
            <span class="material-symbols-outlined text-[17px] text-primary mt-0.5 shrink-0">${item.icon}</span>
            <div class="min-w-0 flex-1">
              <div class="flex items-center justify-between gap-2">
                <span class="text-xs font-medium text-on-surface truncate">${highlightMatch(item.label, query)}</span>
                ${badge ? `<span class="text-[10px] px-1.5 py-0.5 rounded bg-surface-low text-primary font-mono shrink-0">${escapeHtml(badge)}</span>` : ""}
              </div>
              <div class="text-[11px] text-outline font-mono truncate">${highlightMatch(item.subtitle, query)}</div>
            </div>
          </button>
        `;
      });
    });

    state.searchFlatResults = flatOrder;
    container.innerHTML = html;
    container.classList.remove("hidden");

    container.querySelectorAll(".search-result-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const idx = Number(btn.dataset.searchIdx);
        openSearchResult(state.searchFlatResults[idx]);
      });
    });
  }

  function hideSearchDropdowns() {
    els.sidebarSearchResults.classList.add("hidden");
    els.mobileSearchResults.classList.add("hidden");
    state.searchActiveIdx = -1;
  }

  function setupSearchInput(inputEl, resultsEl, isDesktop) {
    inputEl.addEventListener("input", () => {
      const q = inputEl.value;
      state.searchActiveIdx = -1;
      if (isDesktop) {
        els.sidebarSearchClear.classList.toggle("hidden", !q);
        els.sidebarSearchHint.classList.toggle("hidden", Boolean(q));
      }
      renderSearchDropdown(resultsEl, q, computeSearchResults(q));
    });

    inputEl.addEventListener("focus", () => {
      if (inputEl.value.trim()) {
        renderSearchDropdown(resultsEl, inputEl.value, computeSearchResults(inputEl.value));
      }
    });

    inputEl.addEventListener("keydown", (e) => {
      const count = state.searchFlatResults.length;
      if (e.key === "Escape") {
        hideSearchDropdowns();
        inputEl.blur();
      } else if (e.key === "ArrowDown" && count) {
        e.preventDefault();
        state.searchActiveIdx = (state.searchActiveIdx + 1) % count;
        renderSearchDropdown(resultsEl, inputEl.value, computeSearchResults(inputEl.value));
      } else if (e.key === "ArrowUp" && count) {
        e.preventDefault();
        state.searchActiveIdx = (state.searchActiveIdx - 1 + count) % count;
        renderSearchDropdown(resultsEl, inputEl.value, computeSearchResults(inputEl.value));
      } else if (e.key === "Enter" && count) {
        e.preventDefault();
        const targetItem = state.searchFlatResults[state.searchActiveIdx >= 0 ? state.searchActiveIdx : 0];
        openSearchResult(targetItem);
      }
    });
  }

  // --- Page Renderers ---
  function emptyStateHtml() {
    const realRepos = (state.presets || [])
      .filter((t) => String(t?.target ?? "").trim() !== "" && String(t?.target ?? "") !== "demo")
      .slice(0, 6);

    const realRepoCardsHtml = realRepos.length
      ? `
        <div class="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4 text-left">
          ${realRepos.map((t) => {
            const targetVal = String(t.target ?? "");
            const labelVal = String(t.label || targetVal);
            const langVal = String(t.language || "").trim();
            const kindVal = String(t.kind || t.category || "").trim();
            const isRealProduct = kindVal.toLowerCase() === "real-product";
            const descVal = String(t.description || "Analyze this repository live via tree-sitter AST & Knowledge Graph.");
            const kindBadgeClass = isRealProduct
              ? "bg-emerald-50 text-emerald-700 border border-emerald-200"
              : "bg-surface-low text-on-surface-variant border border-outline-variant/60";
            return `
              <div class="p-4 rounded-xl bg-surface border border-outline-variant/60 flex flex-col justify-between gap-3 shadow-sm hover:border-primary/40 transition">
                <div class="space-y-2 min-w-0">
                  <div class="min-w-0">
                    <h4 class="text-sm font-bold text-on-surface truncate" title="${escapeHtml(labelVal)}">${escapeHtml(labelVal)}</h4>
                    <div class="font-mono text-[11px] text-primary break-all">${escapeHtml(targetVal)}</div>
                  </div>
                  <div class="flex flex-wrap items-center gap-1.5">
                    ${langVal ? `<span class="px-2 py-0.5 rounded-full bg-primary-fixed text-on-primary-fixed font-mono text-[10px] font-semibold">${escapeHtml(langVal)}</span>` : ""}
                    ${kindVal ? `<span class="px-2 py-0.5 rounded-full font-mono text-[10px] font-semibold ${kindBadgeClass}">${escapeHtml(kindVal)}</span>` : ""}
                  </div>
                  <p class="text-xs text-on-surface-variant line-clamp-2">${escapeHtml(descVal)}</p>
                </div>
                <div class="pt-2 border-t border-outline-variant/30 flex items-center justify-end">
                  <button
                    type="button"
                    class="quick-real-repo-btn inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-primary hover:bg-primary-container text-white text-xs font-semibold transition"
                    data-quick-target="${escapeHtml(targetVal)}"
                  >
                    <span class="material-symbols-outlined text-[15px]">play_arrow</span>
                    <span>Analyze Live</span>
                  </button>
                </div>
              </div>
            `;
          }).join("")}
        </div>
      `
      : `
        <div class="p-4 rounded-xl bg-surface-low border border-outline-variant/50 text-xs text-on-surface-variant">
          Waiting for live presets from backend — or enter any GitHub <code class="font-mono">owner/repo</code> in the bar above.
        </div>
      `;

    return `
      <div class="space-y-6">
        <div class="bg-surface-lowest rounded-2xl border border-outline-variant/60 p-8 sm:p-10 text-center space-y-4 shadow-sm">
          <div class="w-14 h-14 mx-auto rounded-2xl bg-primary-fixed text-primary flex items-center justify-center">
            <span class="material-symbols-outlined text-3xl">hub</span>
          </div>
          <h2 class="text-2xl font-bold">Analyze a Java or C# Repository</h2>
          <p class="text-sm text-on-surface-variant max-w-xl mx-auto">
            RepoAtlas parses source code via tree-sitter AST, builds a 6-tier architectural taxonomy and Knowledge Graph, and powers instant file & symbol search.
          </p>
          <div class="pt-2">
            <button type="button" class="quick-demo-btn px-5 py-2.5 rounded-xl bg-primary text-white text-sm font-semibold hover:bg-primary-container transition">
              Run Built-in Demo (Java + C#)
            </button>
          </div>
        </div>

        <div class="bg-surface-lowest rounded-2xl border border-outline-variant/60 p-6 shadow-sm space-y-4">
          <div class="flex flex-col sm:flex-row sm:items-center justify-between gap-2">
            <div class="flex items-center gap-2">
              <span class="material-symbols-outlined text-primary text-[20px]">deployed_code</span>
              <h3 class="text-base font-bold text-on-surface">Featured Real Production Products (Live Analysis — Zero Hardcoding)</h3>
            </div>
            <span class="text-xs text-outline font-mono">${realRepos.length ? `${realRepos.length} live targets` : "Dynamic presets"}</span>
          </div>
          ${realRepoCardsHtml}
        </div>
      </div>
    `;
  }

  function bindEmptyStateActions(container) {
    if (!container) return;
    const quickBtn = container.querySelector(".quick-demo-btn");
    if (quickBtn) {
      quickBtn.addEventListener("click", () => runAnalyze("demo"));
    }
    container.querySelectorAll(".quick-real-repo-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const target = btn.dataset.quickTarget;
        if (target) runAnalyze(target);
      });
    });
  }

  function renderSectionPage(containerId, sectionKey, icon) {
    const el = document.getElementById(containerId);
    if (!state.analysis) {
      el.innerHTML = emptyStateHtml();
      bindEmptyStateActions(el);
      return;
    }
    const sec = state.analysis.sections?.[sectionKey];
    if (!sec) {
      el.innerHTML = `<div class="p-6 bg-surface-lowest rounded-2xl border border-outline-variant/60 text-sm text-on-surface-variant">No data for section <code>${escapeHtml(sectionKey)}</code>.</div>`;
      return;
    }

    const facts = sec.facts || {};
    const factEntries = Object.entries(facts);
    const bodyParagraphs = String(sec.body || "")
      .split(/\n{2,}/)
      .filter(Boolean)
      .map((p) => `<p class="text-sm leading-relaxed text-on-surface-variant whitespace-pre-line">${escapeHtml(p)}</p>`)
      .join("");

    el.innerHTML = `
      <div class="bg-surface-lowest rounded-2xl border border-outline-variant/60 p-6 shadow-sm space-y-5">
        <div class="flex items-center gap-3">
          <div class="w-10 h-10 rounded-xl bg-primary-fixed text-on-primary-fixed flex items-center justify-center">
            <span class="material-symbols-outlined">${icon}</span>
          </div>
          <div>
            <h2 class="text-xl font-bold text-on-surface">${escapeHtml(sec.title)}</h2>
            <p class="text-xs text-outline">Generated from AST index & 6-tier taxonomy</p>
          </div>
        </div>
        <div class="space-y-3">${bodyParagraphs}</div>
        ${factEntries.length ? `
          <div class="pt-4 border-t border-outline-variant/40">
            <h3 class="text-xs font-semibold uppercase tracking-wider text-outline mb-3">Extracted Structural Facts</h3>
            <div class="grid grid-cols-1 md:grid-cols-2 gap-3">
              ${factEntries.map(([k, v]) => `
                <div class="p-3.5 rounded-xl bg-surface-low space-y-1.5">
                  <div class="text-xs font-semibold text-primary font-mono">${escapeHtml(k)}</div>
                  <div class="text-xs text-on-surface-variant">${formatFactValue(v)}</div>
                </div>
              `).join("")}
            </div>
          </div>` : ""}
      </div>
    `;
  }

  function formatFactValue(v) {
    if (Array.isArray(v)) {
      if (!v.length) return `<span class="text-outline">None</span>`;
      return `<div class="flex flex-wrap gap-1.5">${v.map((item) => {
        const text = typeof item === "object" ? JSON.stringify(item) : String(item);
        return `<span class="px-2 py-0.5 rounded bg-white border border-outline-variant/50 font-mono text-[11px]">${escapeHtml(text)}</span>`;
      }).join("")}</div>`;
    }
    if (v && typeof v === "object") {
      return `<div class="space-y-1 font-mono text-[11px]">${Object.entries(v).map(([subK, subV]) => `
        <div><span class="font-semibold text-on-surface">${escapeHtml(subK)}:</span> ${escapeHtml(Array.isArray(subV) ? subV.join(", ") : typeof subV === "object" ? JSON.stringify(subV) : String(subV))}</div>
      `).join("")}</div>`;
    }
    return `<span class="font-mono break-words">${escapeHtml(String(v))}</span>`;
  }

  function renderOverview() {
    const el = document.getElementById("tab-overview");
    if (!state.analysis) {
      el.innerHTML = emptyStateHtml();
      bindEmptyStateActions(el);
      return;
    }

    const a = state.analysis;
    const r = a.repository;
    const tierCounts = a.taxonomy?.tier_counts || {};

    const rootSummary = (a.summaries || []).find((s) => s.tier === 1 || String(s.tier).toLowerCase() === "repository");
    const readmeSummary = typeof r?.readme_summary === "string" ? r.readme_summary.trim() : "";
    const archFacts = a.sections?.architecture?.facts || {};
    const apiEndpoints = Array.isArray(archFacts.api_endpoints)
      ? archFacts.api_endpoints.filter((item) => item != null && String(item).trim() !== "")
      : [];
    const entrypoints = Array.isArray(archFacts.entrypoints)
      ? archFacts.entrypoints.filter((item) => item != null && String(item).trim() !== "")
      : [];
    const formatFactItem = (item) => (typeof item === "object" ? JSON.stringify(item) : String(item));
    const visibleEndpoints = state.showAllApiEndpoints ? apiEndpoints : apiEndpoints.slice(0, 12);

    el.innerHTML = `
      <div class="grid grid-cols-2 lg:grid-cols-4 gap-4">
        ${metricCard("Repository", r.name, `${(r.languages || []).join(", ") || "N/A"}`, "folder_special")}
        ${metricCard("Source Files", r.total_files, "Indexed AST files", "description")}
        ${metricCard("AST Symbols", r.total_symbols, `${r.total_relationships} structural edges`, "code_blocks")}
        ${metricCard("Knowledge Graph", a.graph.stats.node_count, `${a.graph.stats.edge_count} graph edges`, "schema")}
      </div>

      ${readmeSummary ? `
        <div class="bg-surface-lowest rounded-2xl border border-outline-variant/60 p-6 shadow-sm space-y-2">
          <div class="flex items-center justify-between gap-2">
            <h3 class="text-base font-bold flex items-center gap-2">
              <span class="material-symbols-outlined text-primary">menu_book</span>
              Repository README Purpose
            </h3>
            <span class="text-xs px-2.5 py-1 rounded-full bg-primary-fixed text-on-primary-fixed font-medium">
              README.md
            </span>
          </div>
          <p class="text-sm text-on-surface-variant leading-relaxed whitespace-pre-line">${escapeHtml(readmeSummary)}</p>
        </div>
      ` : ""}

      ${rootSummary ? `
        <div class="bg-surface-lowest rounded-2xl border border-outline-variant/60 p-6 shadow-sm space-y-2">
          <div class="flex items-center justify-between">
            <h3 class="text-base font-bold flex items-center gap-2">
              <span class="material-symbols-outlined text-primary">auto_awesome</span>
              Project Overview Summary
            </h3>
            <span class="text-xs px-2.5 py-1 rounded-full bg-surface-low text-on-surface-variant font-medium">
              ${r.llm_enabled ? `LLM: ${escapeHtml(r.model)}` : "Structural Mode (--no-llm)"}
            </span>
          </div>
          <p class="text-sm text-on-surface-variant leading-relaxed">${escapeHtml(rootSummary.summary)}</p>
        </div>
      ` : ""}

      ${(entrypoints.length || apiEndpoints.length) ? `
        <div class="bg-surface-lowest rounded-2xl border border-outline-variant/60 p-6 shadow-sm space-y-4">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <h3 class="text-base font-bold flex items-center gap-2">
              <span class="material-symbols-outlined text-primary">api</span>
              Detected API Endpoints &amp; Entrypoints
            </h3>
            <div class="flex items-center gap-2 text-xs text-outline font-mono">
              ${entrypoints.length ? `<span>${entrypoints.length} entrypoints</span>` : ""}
              ${apiEndpoints.length ? `<span>${apiEndpoints.length} API endpoints</span>` : ""}
            </div>
          </div>

          ${entrypoints.length ? `
            <div class="space-y-2">
              <div class="text-xs font-semibold uppercase tracking-wider text-outline">Entrypoints</div>
              <div class="flex flex-wrap gap-1.5 max-h-40 overflow-y-auto">
                ${entrypoints.map((ep) => `
                  <span class="px-2.5 py-1 rounded-lg bg-surface-low border border-outline-variant/50 font-mono text-xs text-on-surface break-all">${escapeHtml(formatFactItem(ep))}</span>
                `).join("")}
              </div>
            </div>
          ` : ""}

          ${apiEndpoints.length ? `
            <div class="space-y-2">
              <div class="flex items-center justify-between gap-2">
                <div class="text-xs font-semibold uppercase tracking-wider text-outline">API Endpoints</div>
                ${apiEndpoints.length > 12 ? `
                  <button type="button" id="toggleAllEndpointsBtn" class="text-xs font-semibold text-primary hover:underline">
                    ${state.showAllApiEndpoints ? "Show top 12" : `Show all ${apiEndpoints.length}`}
                  </button>
                ` : ""}
              </div>
              <div class="grid grid-cols-1 md:grid-cols-2 gap-2 max-h-72 overflow-y-auto pr-1">
                ${visibleEndpoints.map((ep) => `
                  <div class="px-3 py-2 rounded-lg bg-surface-low border border-outline-variant/40 font-mono text-xs text-on-surface break-all">
                    ${escapeHtml(formatFactItem(ep))}
                  </div>
                `).join("")}
              </div>
            </div>
          ` : ""}
        </div>
      ` : ""}

      <div class="grid grid-cols-1 lg:grid-cols-2 gap-6">
        <div class="bg-surface-lowest rounded-2xl border border-outline-variant/60 p-6 shadow-sm space-y-4">
          <h3 class="text-base font-bold flex items-center gap-2">
            <span class="material-symbols-outlined text-primary">account_tree</span>
            6-Tier AST Taxonomy Breakdown
          </h3>
          <div class="grid grid-cols-3 gap-3 text-center">
            ${["repository", "module", "container", "component", "class", "method"].map((tier) => `
              <div class="p-3 rounded-xl bg-surface-low">
                <div class="text-xl font-bold text-primary">${tierCounts[tier] || 0}</div>
                <div class="text-xs text-on-surface-variant capitalize">${tier}</div>
              </div>
            `).join("")}
          </div>
        </div>

        <div class="bg-surface-lowest rounded-2xl border border-outline-variant/60 p-6 shadow-sm space-y-4">
          <h3 class="text-base font-bold flex items-center gap-2">
            <span class="material-symbols-outlined text-primary">summarize</span>
            Quick Actions
          </h3>
          <p class="text-sm text-on-surface-variant">
            Use the sidebar search (<code>/</code>) to jump directly to any source file or AST symbol, or open the classic generated HTML wiki.
          </p>
          <div class="flex flex-wrap gap-2">
            <a href="${escapeHtml(apiUrl(a.wiki_url))}" target="_blank" rel="noopener noreferrer" class="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-primary text-white text-xs font-semibold hover:bg-primary-container transition">
              <span class="material-symbols-outlined text-[16px]">open_in_new</span> Open Static HTML Wiki
            </a>
            <button type="button" id="goFilesBtn" class="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-surface-low text-on-surface text-xs font-semibold hover:bg-outline-variant/30 transition">
              <span class="material-symbols-outlined text-[16px]">description</span> Browse Files
            </button>
            <button type="button" id="goGraphBtn" class="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-surface-low text-on-surface text-xs font-semibold hover:bg-outline-variant/30 transition">
              <span class="material-symbols-outlined text-[16px]">schema</span> Knowledge Graph
            </button>
          </div>
        </div>
      </div>
    `;

    document.getElementById("toggleAllEndpointsBtn")?.addEventListener("click", () => {
      state.showAllApiEndpoints = !state.showAllApiEndpoints;
      renderOverview();
    });
    document.getElementById("goFilesBtn")?.addEventListener("click", () => {
      state.explorerMode = "files";
      switchTab("symbols");
    });
    document.getElementById("goGraphBtn")?.addEventListener("click", () => switchTab("graph"));
  }

  function metricCard(label, value, sub, icon) {
    return `
      <div class="bg-surface-lowest rounded-2xl border border-outline-variant/60 p-5 shadow-sm">
        <div class="flex items-center justify-between mb-2">
          <span class="text-xs font-medium text-on-surface-variant">${escapeHtml(label)}</span>
          <span class="material-symbols-outlined text-primary text-[20px]">${icon}</span>
        </div>
        <div class="text-2xl font-bold text-on-surface truncate">${escapeHtml(value)}</div>
        <div class="text-xs text-outline mt-1 truncate">${escapeHtml(sub)}</div>
      </div>
    `;
  }

  function renderSymbols() {
    const el = document.getElementById("tab-symbols");
    if (!state.analysis) {
      el.innerHTML = emptyStateHtml();
      bindEmptyStateActions(el);
      return;
    }

    const files = state.analysis.files || [];
    const symbols = state.analysis.symbols || [];
    const q = state.symbolFilter.toLowerCase();

    if (state.explorerMode === "files") {
      const filteredFiles = files.filter((f) => !q || (f.file_path || "").toLowerCase().includes(q));
      const selectedFile = files.find((f) => f.file_path === state.selectedFilePath) || filteredFiles[0] || null;
      if (selectedFile) state.selectedFilePath = selectedFile.file_path;
      const fileSymbols = selectedFile ? symbols.filter((s) => s.file_path === selectedFile.file_path) : [];

      el.innerHTML = `
        <div class="grid grid-cols-1 lg:grid-cols-12 gap-6">
          <div class="lg:col-span-5 bg-surface-lowest rounded-2xl border border-outline-variant/60 p-4 shadow-sm flex flex-col max-h-[680px]">
            ${explorerModeHeader()}
            <input id="symbolSearchInput" type="text" value="${escapeHtml(state.symbolFilter)}" placeholder="Filter files by path..." class="w-full rounded-xl border-outline-variant text-sm py-2 px-3 bg-surface-low focus:bg-white mb-3" />
            ${filteredFiles.length > 150 ? `
              <div class="mb-2 px-3 py-1.5 rounded-full bg-amber-50 border border-amber-200 text-amber-800 text-[11px] font-medium text-center">
                Showing 150 of ${filteredFiles.length} matching items — narrow filter to inspect more
              </div>
            ` : ""}
            <div class="flex-1 overflow-y-auto divide-y divide-outline-variant/30">
              ${filteredFiles.slice(0, 150).map((f) => {
                const fname = (f.file_path || "").split(/[\\/]/).pop() || f.file_path;
                const active = selectedFile && selectedFile.file_path === f.file_path;
                return `
                  <button data-filepath="${escapeHtml(f.file_path)}" class="file-row w-full text-left py-2.5 px-2.5 rounded-lg hover:bg-surface-low transition ${active ? "bg-primary-fixed/60" : ""}">
                    <div class="flex items-center justify-between gap-2">
                      <span class="font-mono text-xs font-semibold text-on-surface truncate">${escapeHtml(fname)}</span>
                      <span class="text-[10px] px-2 py-0.5 rounded-full bg-surface-low text-primary font-mono">${escapeHtml(f.language)}</span>
                    </div>
                    <div class="text-[11px] text-outline font-mono truncate">${escapeHtml(f.file_path)}</div>
                  </button>
                `;
              }).join("") || `<p class="p-4 text-xs text-outline">No matching files.</p>`}
            </div>
          </div>

          <div class="lg:col-span-7 bg-surface-lowest rounded-2xl border border-outline-variant/60 p-6 shadow-sm space-y-5">
            ${selectedFile ? `
              <div class="space-y-1">
                <div class="flex items-center gap-2">
                  <span class="px-2.5 py-0.5 rounded-full text-xs font-mono bg-primary-fixed text-on-primary-fixed font-semibold">file</span>
                  <span class="px-2.5 py-0.5 rounded-full text-xs font-mono bg-surface-low text-on-surface-variant">${escapeHtml(selectedFile.language)}</span>
                  <span class="text-xs text-outline">${fileSymbols.length} AST symbols</span>
                </div>
                <h3 class="text-lg font-bold font-mono text-on-surface break-all pt-1">${escapeHtml(selectedFile.file_path)}</h3>
                ${selectedFile.package_or_namespace ? `<p class="text-xs text-outline font-mono">Package / Namespace: ${escapeHtml(selectedFile.package_or_namespace)}</p>` : ""}
              </div>

              ${(selectedFile.imports || []).length ? `
                <div class="space-y-1.5">
                  <div class="text-xs font-semibold uppercase tracking-wider text-outline">Imports (${selectedFile.imports.length})</div>
                  <div class="flex flex-wrap gap-1.5">
                    ${selectedFile.imports.slice(0, 20).map((imp) => {
                      const label = typeof imp === "string"
                        ? imp
                        : `${imp.is_static ? "static " : ""}${imp.name || ""}${imp.is_wildcard ? ".*" : ""}${imp.alias ? " as " + imp.alias : ""}`;
                      return `<span class="px-2 py-0.5 rounded bg-surface-low font-mono text-[11px] text-on-surface-variant">${escapeHtml(label)}</span>`;
                    }).join("")}
                  </div>
                </div>
              ` : ""}

              <div class="space-y-2 pt-2 border-t border-outline-variant/40">
                <div class="text-xs font-semibold uppercase tracking-wider text-outline">Declared AST Symbols (${fileSymbols.length})</div>
                <div class="divide-y divide-outline-variant/30 max-h-64 overflow-y-auto border border-outline-variant/40 rounded-xl">
                  ${fileSymbols.map((s) => `
                    <button data-fqn="${escapeHtml(s.fully_qualified_name)}" class="jump-symbol-btn w-full text-left px-3 py-2.5 hover:bg-surface-low flex items-center justify-between gap-2 transition">
                      <div class="min-w-0">
                        <div class="font-mono text-xs font-semibold text-primary truncate">${escapeHtml(s.name)}</div>
                        <div class="font-mono text-[11px] text-outline truncate">${escapeHtml(s.fully_qualified_name)}</div>
                      </div>
                      <div class="flex items-center gap-1.5 shrink-0">
                        <span class="text-[10px] px-2 py-0.5 rounded bg-surface-low text-on-surface-variant font-mono">${escapeHtml(formatLineBadge(s))}</span>
                        <span class="text-[10px] px-2 py-0.5 rounded-full bg-primary-fixed text-on-primary-fixed font-mono">${escapeHtml(s.kind)}</span>
                      </div>
                    </button>
                  `).join("") || `<p class="p-4 text-xs text-outline">No symbols extracted in this file.</p>`}
                </div>
              </div>

              <div class="space-y-2 pt-2 border-t border-outline-variant/40">
                <div class="text-xs font-semibold uppercase tracking-wider text-outline">Source Code</div>
                <div id="fileSourceBox" class="text-xs text-outline">Loading source code...</div>
              </div>
            ` : `<p class="text-sm text-outline">Select a file to inspect its AST declarations.</p>`}
          </div>
        </div>
      `;

      bindExplorerModeButtons();
      bindFilterInput();
      if (selectedFile) {
        loadSourceSnippet("fileSourceBox", selectedFile.file_path);
      }
      el.querySelectorAll(".file-row").forEach((btn) => {
        btn.addEventListener("click", () => {
          state.selectedFilePath = btn.dataset.filepath;
          renderSymbols();
        });
      });
      el.querySelectorAll(".jump-symbol-btn").forEach((btn) => {
        btn.addEventListener("click", () => {
          state.explorerMode = "symbols";
          state.selectedSymbolFqn = btn.dataset.fqn;
          renderSymbols();
        });
      });
      return;
    }

    const kinds = ["all", ...new Set(symbols.map((s) => s.kind).filter(Boolean))];
    const filtered = symbols.filter((s) => {
      const matchesKind = state.symbolKindFilter === "all" || s.kind === state.symbolKindFilter;
      const matchesQuery = !q ||
        (s.fully_qualified_name || "").toLowerCase().includes(q) ||
        (s.name || "").toLowerCase().includes(q) ||
        (s.file_path || "").toLowerCase().includes(q);
      return matchesKind && matchesQuery;
    });

    const selected = symbols.find((s) => s.fully_qualified_name === state.selectedSymbolFqn) || filtered[0] || null;
    if (selected) state.selectedSymbolFqn = selected.fully_qualified_name;

    el.innerHTML = `
      <div class="grid grid-cols-1 lg:grid-cols-12 gap-6">
        <div class="lg:col-span-5 bg-surface-lowest rounded-2xl border border-outline-variant/60 p-4 shadow-sm flex flex-col max-h-[680px]">
          ${explorerModeHeader()}
          <div class="space-y-2.5 pb-3 border-b border-outline-variant/40">
            <input id="symbolSearchInput" type="text" value="${escapeHtml(state.symbolFilter)}" placeholder="Filter symbols by name, FQN, or file..." class="w-full rounded-xl border-outline-variant text-sm py-2 px-3 bg-surface-low focus:bg-white" />
            <div class="flex flex-wrap gap-1.5">
              ${kinds.map((k) => `
                <button data-kind="${escapeHtml(k)}" class="kind-chip px-2.5 py-1 rounded-full text-xs font-medium ${state.symbolKindFilter === k ? "bg-primary text-white" : "bg-surface-low text-on-surface-variant"}">
                  ${escapeHtml(k)}
                </button>
              `).join("")}
            </div>
            ${filtered.length > 150 ? `
              <div class="px-3 py-1.5 rounded-full bg-amber-50 border border-amber-200 text-amber-800 text-[11px] font-medium text-center">
                Showing 150 of ${filtered.length} matching items — narrow filter to inspect more
              </div>
            ` : ""}
          </div>
          <div class="flex-1 overflow-y-auto divide-y divide-outline-variant/30 mt-2">
            ${filtered.slice(0, 150).map((s) => `
              <button data-fqn="${escapeHtml(s.fully_qualified_name)}" class="symbol-row w-full text-left py-2.5 px-2.5 rounded-lg hover:bg-surface-low transition ${selected && selected.fully_qualified_name === s.fully_qualified_name ? "bg-primary-fixed/60" : ""}">
                <div class="flex items-center justify-between gap-2">
                  <span class="font-mono text-xs font-semibold text-on-surface truncate">${escapeHtml(s.name)}</span>
                  <div class="flex items-center gap-1.5 shrink-0">
                    <span class="text-[10px] px-1.5 py-0.5 rounded bg-surface-low text-on-surface-variant font-mono">${escapeHtml(formatLineBadge(s))}</span>
                    <span class="text-[10px] px-2 py-0.5 rounded-full bg-surface-low text-primary font-mono">${escapeHtml(s.kind)}</span>
                  </div>
                </div>
                <div class="text-[11px] text-outline font-mono truncate">${escapeHtml(s.fully_qualified_name)}</div>
              </button>
            `).join("") || `<p class="p-4 text-xs text-outline">No matching symbols.</p>`}
          </div>
        </div>

        <div id="symbolDetailPane" class="lg:col-span-7 bg-surface-lowest rounded-2xl border border-outline-variant/60 p-6 shadow-sm space-y-5">
          ${selected ? renderSymbolDetailHtml(selected) : `<p class="text-sm text-outline">Select a symbol to inspect AST details and dependencies.</p>`}
        </div>
      </div>
    `;

    bindExplorerModeButtons();
    bindFilterInput();

    el.querySelectorAll(".kind-chip").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.symbolKindFilter = btn.dataset.kind;
        renderSymbols();
      });
    });

    el.querySelectorAll(".symbol-row").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.selectedSymbolFqn = btn.dataset.fqn;
        renderSymbols();
      });
    });

    if (selected) {
      const bounds = getSymbolLineBounds(selected);
      const ctxStart = bounds.start != null ? Math.max(1, bounds.start - 3) : null;
      const ctxEnd = bounds.end != null ? bounds.end + 3 : null;
      loadSourceSnippet("symbolSourceBox", selected.file_path, ctxStart, ctxEnd, bounds.start, bounds.end);
      loadSymbolGraphRelations(selected.symbol_id);
      document.getElementById("openSelectedFileBtn")?.addEventListener("click", () => {
        state.explorerMode = "files";
        state.selectedFilePath = selected.file_path;
        renderSymbols();
      });
    }
  }

  function explorerModeHeader() {
    return `
      <div class="flex gap-1.5 p-1 rounded-xl bg-surface-low mb-3">
        <button type="button" data-mode="symbols" class="explorer-mode-btn flex-1 py-1.5 rounded-lg text-xs font-semibold transition ${state.explorerMode === "symbols" ? "bg-white text-primary shadow-sm" : "text-on-surface-variant"}">
          Symbols (${(state.analysis?.symbols || []).length})
        </button>
        <button type="button" data-mode="files" class="explorer-mode-btn flex-1 py-1.5 rounded-lg text-xs font-semibold transition ${state.explorerMode === "files" ? "bg-white text-primary shadow-sm" : "text-on-surface-variant"}">
          Files (${(state.analysis?.files || []).length})
        </button>
      </div>
    `;
  }

  function bindExplorerModeButtons() {
    document.querySelectorAll(".explorer-mode-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.explorerMode = btn.dataset.mode;
        state.symbolFilter = "";
        renderSymbols();
      });
    });
  }

  function bindFilterInput() {
    const input = document.getElementById("symbolSearchInput");
    if (!input) return;
    input.addEventListener("input", (e) => {
      state.symbolFilter = e.target.value;
      renderSymbols();
      const refocused = document.getElementById("symbolSearchInput");
      if (refocused) {
        refocused.focus();
        refocused.setSelectionRange(refocused.value.length, refocused.value.length);
      }
    });
  }

  function renderSymbolDetailHtml(sym) {
    const params = (sym.signature?.parameters || []).map((p) => `${p.type || "?"} ${p.name || "?"}`).join(", ");
    const sigText = sym.signature
      ? `${sym.signature.return_type ? sym.signature.return_type + " " : ""}${sym.name}(${params})`
      : sym.name;
    const summaryObj = (state.analysis?.summaries || []).find((s) => s.node_id === sym.symbol_id || s.name === sym.fully_qualified_name);

    const bounds = getSymbolLineBounds(sym);
    const annos = (sym.annotations || []).map((a) => `@${a.name}`).join(" ");

    return `
      <div class="space-y-1.5">
        <div class="flex items-center gap-2 flex-wrap">
          <span class="px-2.5 py-0.5 rounded-full text-xs font-mono bg-primary-fixed text-on-primary-fixed font-semibold uppercase">${escapeHtml(sym.kind)}</span>
          <span class="px-2.5 py-0.5 rounded-full text-xs font-mono bg-surface-low text-on-surface-variant">${escapeHtml(sym.language)}</span>
          ${(sym.modifiers || []).map((m) => `<span class="px-2 py-0.5 rounded-full text-xs font-mono bg-surface-low text-outline">${escapeHtml(m)}</span>`).join("")}
          ${annos ? `<span class="px-2 py-0.5 rounded-full text-xs font-mono bg-tertiary-fixed text-tertiary">${escapeHtml(annos)}</span>` : ""}
        </div>
        <h3 class="text-lg font-bold font-mono text-primary break-all pt-1">${escapeHtml(sym.fully_qualified_name)}</h3>
      </div>

      <div class="p-3.5 rounded-xl bg-slate-900 text-slate-100 font-mono text-xs overflow-x-auto">
        ${escapeHtml((sym.modifiers || []).length ? `${sym.modifiers.join(" ")} ${sigText}` : sigText)}
      </div>

      <!-- Source Location Card (File Path + Exact Line Numbers) -->
      <div class="rounded-xl border border-outline-variant/50 overflow-hidden bg-surface-lowest">
        <div class="px-4 py-2.5 bg-surface-low border-b border-outline-variant/40 flex items-center gap-2">
          <span class="material-symbols-outlined text-primary text-[17px]">location_on</span>
          <span class="text-xs font-semibold text-primary">Source Location</span>
        </div>
        <table class="w-full text-left text-xs">
          <tbody>
            <tr class="border-b border-outline-variant/30">
              <th class="px-4 py-2.5 font-semibold text-on-surface w-28 bg-surface-lowest">File Path</th>
              <td class="px-4 py-2.5 font-mono">
                <button type="button" id="openSelectedFileBtn" class="bg-surface-low px-2 py-1 rounded border border-outline-variant/40 text-primary hover:underline text-left break-all">${escapeHtml(sym.file_path)}</button>
              </td>
            </tr>
            <tr>
              <th class="px-4 py-2.5 font-semibold text-on-surface bg-surface-lowest">Lines</th>
              <td class="px-4 py-2.5 font-mono text-on-surface">
                ${escapeHtml(formatLineText(sym))}
                ${bounds.start != null ? `<span class="ml-2 px-2 py-0.5 rounded-full bg-primary-fixed text-on-primary-fixed text-[11px] font-semibold">${escapeHtml(formatLineBadge(sym))}</span>` : ""}
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <!-- Live Source Code Snippet -->
      <div id="symbolSourceBox" class="text-xs text-outline">Loading source snippet...</div>

      ${summaryObj ? `
        <div class="p-4 rounded-xl bg-surface-low space-y-1">
          <div class="text-xs font-semibold text-primary">AI / Structural Summary</div>
          <p class="text-sm text-on-surface-variant">${escapeHtml(summaryObj.summary)}</p>
        </div>
      ` : ""}

      ${sym.docstring ? `
        <div class="space-y-1">
          <div class="text-xs font-semibold uppercase tracking-wider text-outline">Docstring / Comments</div>
          <pre class="p-3 rounded-xl bg-surface-low text-xs text-on-surface-variant whitespace-pre-wrap">${escapeHtml(sym.docstring)}</pre>
        </div>
      ` : ""}

      <div class="space-y-2 pt-2 border-t border-outline-variant/40">
        <div class="text-xs font-semibold uppercase tracking-wider text-outline">Live Knowledge Graph Relationships</div>
        <div id="symbolGraphBox" class="text-xs text-on-surface-variant">Querying graph...</div>
      </div>
    `;
  }

  async function loadSymbolGraphRelations(symbolId) {
    const box = document.getElementById("symbolGraphBox");
    if (!box || !state.analysis || !symbolId) return;
    try {
      const res = await fetch(apiUrl(`/api/analyses/${state.analysis.analysis_id}/graph/query?node_id=${encodeURIComponent(symbolId)}&direction=both`));
      if (!res.ok) {
        box.textContent = "No graph relations found for this symbol.";
        return;
      }
      const data = await res.json();
      const edges = data.edges || [];
      if (!edges.length) {
        box.textContent = "No incoming or outgoing edges.";
        return;
      }
      box.innerHTML = `
        <div class="space-y-1.5 max-h-52 overflow-y-auto">
          ${edges.map((e) => `
            <div class="flex items-center gap-2 p-2 rounded-lg bg-surface-low font-mono text-[11px]">
              <span class="truncate">${escapeHtml(e.source)}</span>
              <span class="px-2 py-0.5 rounded bg-primary-fixed text-on-primary-fixed shrink-0">${escapeHtml(e.kind)}</span>
              <span class="truncate">${escapeHtml(e.target)}</span>
            </div>
          `).join("")}
        </div>
      `;
    } catch {
      box.textContent = "Could not load graph relationships.";
    }
  }

  function renderGraph() {
    const el = document.getElementById("tab-graph");
    if (!state.analysis) {
      el.innerHTML = emptyStateHtml();
      bindEmptyStateActions(el);
      return;
    }

    const graph = state.analysis.graph;
    const nodes = graph.nodes || [];
    const edges = graph.edges || [];
    const edgeKinds = ["all", ...new Set(edges.map((e) => e.kind))];
    const filteredEdges = edges.filter((e) => state.graphEdgeKindFilter === "all" || e.kind === state.graphEdgeKindFilter);

    el.innerHTML = `
      <div class="bg-surface-lowest rounded-2xl border border-outline-variant/60 p-6 shadow-sm space-y-5">
        <div class="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
          <div>
            <h2 class="text-xl font-bold">Knowledge Graph Explorer</h2>
            <p class="text-xs text-on-surface-variant">${graph.stats.node_count} nodes · ${graph.stats.edge_count} edges (schema v${escapeHtml(graph.schema_version)})</p>
          </div>
          <div class="flex flex-wrap gap-1.5">
            ${edgeKinds.map((k) => `
              <button data-edge-kind="${escapeHtml(k)}" class="edge-kind-btn px-3 py-1 rounded-full text-xs font-medium ${state.graphEdgeKindFilter === k ? "bg-primary text-white" : "bg-surface-low text-on-surface-variant"}">
                ${escapeHtml(k)}
              </button>
            `).join("")}
          </div>
        </div>

        <!-- Interactive Shortest Path Finder -->
        <div class="p-4 rounded-xl bg-surface-low border border-outline-variant/40 space-y-3">
          <div class="text-xs font-semibold text-on-surface flex items-center gap-1.5">
            <span class="material-symbols-outlined text-primary text-[16px]">route</span>
            Shortest Path Query (BFS across Knowledge Graph)
          </div>
          <form id="graphPathForm" class="grid grid-cols-1 md:grid-cols-12 gap-2.5 items-center">
            <select id="pathSourceSelect" class="md:col-span-5 rounded-lg border-outline-variant text-xs py-2 bg-white font-mono">
              ${nodes.map((n) => `<option value="${escapeHtml(n.id)}">${escapeHtml(n.id)}</option>`).join("")}
            </select>
            <select id="pathTargetSelect" class="md:col-span-5 rounded-lg border-outline-variant text-xs py-2 bg-white font-mono">
              ${nodes.map((n, idx) => `<option value="${escapeHtml(n.id)}" ${idx === Math.min(3, nodes.length - 1) ? "selected" : ""}>${escapeHtml(n.id)}</option>`).join("")}
            </select>
            <button type="submit" class="md:col-span-2 px-3 py-2 rounded-lg bg-primary text-white text-xs font-semibold hover:bg-primary-container">Find Path</button>
          </form>
          <div id="graphPathResult" class="text-xs text-on-surface-variant"></div>
        </div>

        <div class="overflow-x-auto max-h-[480px] border border-outline-variant/40 rounded-xl">
          <table class="w-full text-left text-xs">
            <thead class="bg-surface-low sticky top-0">
              <tr>
                <th class="p-3 font-semibold">Source</th>
                <th class="p-3 font-semibold">Relation</th>
                <th class="p-3 font-semibold">Target</th>
                <th class="p-3 font-semibold">Origin</th>
              </tr>
            </thead>
            <tbody class="divide-y divide-outline-variant/30 font-mono">
              ${filteredEdges.slice(0, 200).map((e) => `
                <tr class="hover:bg-surface-low/60">
                  <td class="p-2.5 max-w-[260px] truncate" title="${escapeHtml(e.source)}">${escapeHtml(e.source)}</td>
                  <td class="p-2.5"><span class="px-2 py-0.5 rounded bg-primary-fixed text-on-primary-fixed">${escapeHtml(e.kind)}</span></td>
                  <td class="p-2.5 max-w-[260px] truncate" title="${escapeHtml(e.target)}">${escapeHtml(e.target)}</td>
                  <td class="p-2.5 text-outline">${escapeHtml(e.origin)}</td>
                </tr>
              `).join("")}
            </tbody>
          </table>
        </div>
      </div>
    `;

    el.querySelectorAll(".edge-kind-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.graphEdgeKindFilter = btn.dataset.edgeKind;
        renderGraph();
      });
    });

    document.getElementById("graphPathForm")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      const src = document.getElementById("pathSourceSelect").value;
      const dst = document.getElementById("pathTargetSelect").value;
      const out = document.getElementById("graphPathResult");
      out.textContent = "Querying shortest path...";
      try {
        const res = await fetch(apiUrl(`/api/analyses/${state.analysis.analysis_id}/graph/path?source=${encodeURIComponent(src)}&target=${encodeURIComponent(dst)}`));
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
        if (!data.edges?.length && data.source !== data.target) {
          out.innerHTML = `<span class="text-outline">No directed path found from <code>${escapeHtml(src)}</code> to <code>${escapeHtml(dst)}</code>.</span>`;
          return;
        }
        const hops = (data.nodes || []).map((n) => `<span class="px-2 py-0.5 rounded bg-white border border-outline-variant/50 font-mono">${escapeHtml(n.id)}</span>`).join(` <span class="text-primary font-bold">→</span> `);
        out.innerHTML = `<div class="flex flex-wrap items-center gap-1.5">${hops}</div>`;
      } catch (err) {
        out.textContent = `Path query failed: ${err.message}`;
      }
    });
  }

  async function renderMermaidDiagrams(diagrams) {
    if (!diagrams?.length) return;
    if (window.mermaid) {
      try {
        window.mermaid.initialize({
          startOnLoad: false,
          securityLevel: "strict",
          flowchart: { htmlLabels: false },
          theme: "base",
          themeVariables: {
            primaryColor: "#dbe1ff",
            primaryTextColor: "#00174b",
            primaryBorderColor: "#004ac6",
            lineColor: "#434655",
            secondaryColor: "#f3f3f4",
            tertiaryColor: "#ffffff",
            fontFamily: "Inter, sans-serif"
          }
        });
      } catch {
        // Ignore duplicate init warnings
      }
    }

    for (let i = 0; i < diagrams.length; i++) {
      const diag = diagrams[i];
      const target = document.getElementById(`mermaid-render-${i}`);
      if (!target) continue;
      if (!window.mermaid) {
        target.innerHTML = `<pre class="p-3 rounded-xl bg-slate-900 text-slate-100 font-mono text-xs overflow-x-auto">${escapeHtml(diag.mermaid)}</pre>`;
        continue;
      }
      try {
        const renderId = `mmd_${Date.now()}_${i}`;
        const { svg } = await window.mermaid.render(renderId, diag.mermaid);
        const safeSvg = window.DOMPurify
          ? window.DOMPurify.sanitize(svg, {
              USE_PROFILES: { svg: true, svgFilters: true, html: true },
              ADD_TAGS: ["foreignObject", "style"],
              FORBID_TAGS: ["script", "iframe", "object", "embed"]
            })
          : svg;
        target.innerHTML = safeSvg;
        const svgEl = target.querySelector("svg");
        if (svgEl) {
          svgEl.classList.add("max-w-full", "h-auto", "mx-auto");
        }
      } catch (err) {
        target.innerHTML = `
          <div class="p-3 rounded-xl bg-amber-50 border border-amber-200 text-xs text-amber-900 space-y-2">
            <div>Mermaid preview fallback (${escapeHtml(err.message || "syntax")})</div>
            <pre class="p-2.5 rounded-lg bg-slate-900 text-slate-100 font-mono text-[11px] overflow-x-auto">${escapeHtml(diag.mermaid)}</pre>
          </div>
        `;
      }
    }
  }

  async function runSystemDesign(overrideFocus = null) {
    if (!state.analysis) return;
    if (overrideFocus) state.systemDesignFocus = overrideFocus;
    state.systemDesignLoading = true;
    renderSystemDesign();

    try {
      const res = await fetch(apiUrl("/api/system-design"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          analysis_id: state.analysis.analysis_id,
          focus: state.systemDesignFocus,
          custom_prompt: state.systemDesignCustomPrompt,
          use_llm: state.systemDesignUseLlm,
          language: state.systemDesignLang
        })
      });
      const data = await parseJsonSafely(res);
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
      state.systemDesignResult = data;
      if (data.ledger_summary) state.tokenStats = data.ledger_summary;
    } catch (err) {
      showBanner("error", `System Design generation failed: ${err.message}`);
    } finally {
      state.systemDesignLoading = false;
      if (state.activeTab === "system-design") {
        renderSystemDesign();
      }
    }
  }

  function renderSystemDesign() {
    const el = document.getElementById("tab-system-design");
    if (!state.analysis) {
      el.innerHTML = emptyStateHtml();
      bindEmptyStateActions(el);
      return;
    }

    const focuses = [
      { id: "full", label: "Full System Design", icon: "architecture" },
      { id: "c4", label: "C4 Container & Components", icon: "hub" },
      { id: "scalability", label: "Scalability & Bottlenecks", icon: "trending_up" },
      { id: "data_flow", label: "Data & Request Flow", icon: "sync_alt" },
      { id: "adr", label: "ADRs & Trade-offs", icon: "fact_check" },
      { id: "security", label: "Security & Resilience", icon: "shield" }
    ];

    const resData = state.systemDesignResult;
    const tm = resData?.token_metrics || null;
    const ledger = state.tokenStats || resData?.ledger_summary || null;

    const sevStyle = (sev) => {
      const s = String(sev || "MEDIUM").toUpperCase();
      if (s === "HIGH") return "bg-red-50 text-red-700 border-red-200";
      if (s === "LOW") return "bg-emerald-50 text-emerald-700 border-emerald-200";
      return "bg-amber-50 text-amber-800 border-amber-200";
    };

    el.innerHTML = `
      <!-- Control Studio -->
      <div class="bg-surface-lowest rounded-2xl border border-outline-variant/60 p-6 shadow-sm space-y-5">
        <div class="flex flex-col md:flex-row md:items-center justify-between gap-3">
          <div class="flex items-center gap-3">
            <div class="w-11 h-11 rounded-xl bg-primary-fixed text-on-primary-fixed flex items-center justify-center">
              <span class="material-symbols-outlined">design_services</span>
            </div>
            <div>
              <h2 class="text-xl font-bold text-on-surface">System Design AI Architect</h2>
              <p class="text-xs text-on-surface-variant">AST-grounded C4 diagrams, ADRs & scalability review · Token-compressed prefix caching</p>
            </div>
          </div>
          <div class="flex flex-wrap items-center gap-2 text-xs">
            <label class="inline-flex items-center gap-2 px-3 py-1.5 rounded-xl bg-surface-low border border-outline-variant/50 cursor-pointer select-none">
              <input id="sdUseLlmToggle" type="checkbox" class="rounded text-primary focus:ring-primary" ${state.systemDesignUseLlm ? "checked" : ""} />
              <span class="font-medium text-on-surface">LLM Enriched (Qwen3-30B)</span>
            </label>
            <select id="sdLangSelect" class="rounded-xl border-outline-variant/60 bg-surface-low text-xs py-1.5 px-3 font-medium">
              <option value="vi" ${state.systemDesignLang === "vi" ? "selected" : ""}>Tiếng Việt</option>
              <option value="en" ${state.systemDesignLang === "en" ? "selected" : ""}>English</option>
            </select>
          </div>
        </div>

        <div class="flex flex-wrap gap-2">
          ${focuses.map((f) => `
            <button
              type="button"
              data-sd-focus="${f.id}"
              class="sd-focus-btn inline-flex items-center gap-1.5 px-3 py-1.5 rounded-full text-xs font-medium transition ${state.systemDesignFocus === f.id ? "bg-primary text-white shadow-sm" : "bg-surface-low text-on-surface-variant hover:bg-outline-variant/30"}"
            >
              <span class="material-symbols-outlined text-[15px]">${f.icon}</span>
              <span>${f.label}</span>
            </button>
          `).join("")}
        </div>

        <form id="sdForm" class="flex flex-col sm:flex-row gap-2.5">
          <input
            id="sdCustomInput"
            type="text"
            value="${escapeHtml(state.systemDesignCustomPrompt)}"
            placeholder="Optional design goal (e.g., Thiết kế mở rộng chịu tải 10k RPS, tách microservice, tối ưu DB)..."
            class="flex-1 rounded-xl border-outline-variant/60 bg-surface-low focus:bg-white text-sm py-2.5 px-3.5"
          />
          <button
            id="sdGenerateBtn"
            type="submit"
            ${state.systemDesignLoading ? "disabled" : ""}
            class="inline-flex items-center justify-center gap-2 px-5 py-2.5 rounded-xl bg-primary hover:bg-primary-container text-white text-sm font-semibold shadow-sm transition disabled:opacity-60"
          >
            <span class="material-symbols-outlined text-[18px]">${state.systemDesignLoading ? "hourglass_top" : "auto_awesome"}</span>
            <span>${state.systemDesignLoading ? "Designing..." : "Generate System Design"}</span>
          </button>
        </form>
      </div>

      <!-- Token Efficiency & Savings HUD -->
      ${(tm || ledger) ? `
        <div class="grid grid-cols-2 lg:grid-cols-4 gap-4">
          <div class="bg-surface-lowest rounded-2xl border border-outline-variant/60 p-4 shadow-sm">
            <div class="text-[11px] font-semibold uppercase tracking-wider text-outline">This Call Tokens</div>
            <div class="text-2xl font-bold text-primary mt-1">${tm ? tm.total_tokens : (ledger?.total_tokens_used ?? 0)}</div>
            <div class="text-[11px] text-on-surface-variant mt-0.5">${tm ? `Prompt ${tm.prompt_tokens} + Out ${tm.completion_tokens}` : `Cumulative across ${ledger.total_requests} calls`}</div>
          </div>
          <div class="bg-surface-lowest rounded-2xl border border-outline-variant/60 p-4 shadow-sm">
            <div class="text-[11px] font-semibold uppercase tracking-wider text-outline">Naive Uncompressed</div>
            <div class="text-2xl font-bold text-on-surface mt-1">${tm ? tm.baseline_tokens : (ledger?.baseline_tokens ?? 0)}</div>
            <div class="text-[11px] text-on-surface-variant mt-0.5">${tm?.compression_ratio ? `AST Digest ${tm.compression_ratio}x smaller` : "Full AST + Graph baseline"}</div>
          </div>
          <div class="bg-emerald-50/70 rounded-2xl border border-emerald-200 p-4 shadow-sm">
            <div class="text-[11px] font-semibold uppercase tracking-wider text-emerald-700">Tokens Saved</div>
            <div class="text-2xl font-bold text-emerald-700 mt-1">${tm ? `${tm.savings_percent}%` : `${ledger?.savings_percent ?? 0}%`}</div>
            <div class="text-[11px] text-emerald-800 mt-0.5">${tm ? `${tm.saved_tokens} tokens saved this call` : `${ledger?.tokens_saved ?? 0} total saved`}</div>
          </div>
          <div class="bg-surface-lowest rounded-2xl border border-outline-variant/60 p-4 shadow-sm">
            <div class="text-[11px] font-semibold uppercase tracking-wider text-outline">Optimization Strategy</div>
            <div class="text-sm font-bold text-primary mt-1.5 font-mono truncate">${escapeHtml(tm?.strategy || "ready")}</div>
            <div class="text-[11px] text-on-surface-variant mt-1">
              ${resData?.cached ? "Response Cache Hit (0 LLM tokens)" : `Session Cache Hits: ${ledger?.cache_hits ?? 0} · Zero-Token: ${ledger?.structural_zero_token_hits ?? 0}`}
            </div>
          </div>
        </div>
      ` : ""}

      ${resData ? `
        <!-- Executive Summary & Grounded Citations -->
        <div class="bg-surface-lowest rounded-2xl border border-outline-variant/60 p-6 shadow-sm space-y-4">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div class="flex flex-wrap items-center gap-2">
              <span class="px-3 py-1 rounded-full bg-primary-fixed text-on-primary-fixed text-xs font-semibold">${escapeHtml(resData.architecture_style)}</span>
              <span class="px-2.5 py-1 rounded-full bg-surface-low text-on-surface-variant text-xs font-mono">${escapeHtml(resData.mode)}</span>
              ${resData.cached ? `<span class="px-2.5 py-1 rounded-full bg-emerald-100 text-emerald-800 text-xs font-semibold">Cached · 0 tokens</span>` : ""}
              ${resData.latency_ms != null ? `<span class="px-2.5 py-1 rounded-full bg-blue-50 text-primary text-xs font-mono">${Math.round(resData.latency_ms)} ms</span>` : ""}
              ${resData.grounding ? `<span class="px-2.5 py-1 rounded-full bg-emerald-50 text-emerald-700 text-xs font-mono">${Math.round((resData.grounding.grounding_confidence ?? 1) * 100)}% AST-grounded</span>` : ""}
            </div>
            <div class="flex flex-wrap gap-3 text-xs text-outline font-mono">
              <span>Containers: <strong class="text-on-surface">${resData.metrics?.containers ?? 0}</strong></span>
              <span>Layers: <strong class="text-on-surface">${resData.metrics?.layers ?? 0}</strong></span>
              <span>Types: <strong class="text-on-surface">${resData.metrics?.types ?? 0}</strong></span>
              <span>Interfaces: <strong class="text-on-surface">${resData.metrics?.interfaces ?? 0}</strong></span>
              <span>Dep Edges: <strong class="text-on-surface">${resData.metrics?.dependency_edges ?? 0}</strong></span>
            </div>
          </div>

          <p class="text-sm leading-relaxed text-on-surface whitespace-pre-line">${escapeHtml(resData.summary)}</p>

          ${(resData.citations || []).length ? `
            <div class="pt-3 border-t border-outline-variant/40 flex flex-wrap items-center gap-1.5">
              <span class="text-[11px] font-semibold uppercase tracking-wider text-outline mr-1">Grounded Symbols:</span>
              ${resData.citations.map((fqn) => `
                <button type="button" data-jump-fqn="${escapeHtml(fqn)}" class="sd-jump-sym px-2.5 py-1 rounded-lg bg-surface-low hover:bg-primary-fixed text-primary font-mono text-[11px] transition" title="${escapeHtml(fqn)}">
                  ${escapeHtml(fqn.split(".").slice(-2).join("."))}
                </button>
              `).join("")}
            </div>
          ` : ""}
        </div>

        <!-- Mermaid Architecture Diagrams -->
        <div class="grid grid-cols-1 gap-6">
          ${(resData.diagrams || []).map((diag, idx) => `
            <div class="bg-surface-lowest rounded-2xl border border-outline-variant/60 p-5 shadow-sm space-y-3">
              <div class="flex items-center justify-between gap-2">
                <div class="flex items-center gap-2">
                  <span class="material-symbols-outlined text-primary text-[19px]">account_tree</span>
                  <h3 class="text-sm font-bold text-on-surface">${escapeHtml(diag.title)}</h3>
                  <span class="px-2 py-0.5 rounded-full bg-surface-low text-outline text-[10px] font-mono">${escapeHtml(diag.source)}</span>
                </div>
                <div class="flex items-center gap-2">
                  <button type="button" data-toggle-mmd="${idx}" class="sd-toggle-mmd px-2.5 py-1 rounded-lg bg-surface-low text-xs text-on-surface-variant hover:bg-outline-variant/30">Mermaid Code</button>
                </div>
              </div>
              <div id="mermaid-render-${idx}" class="p-4 rounded-xl bg-surface border border-outline-variant/40 overflow-x-auto min-h-[140px] flex items-center justify-center text-xs text-outline">
                Rendering diagram...
              </div>
              <pre id="mermaid-code-${idx}" class="hidden p-3.5 rounded-xl bg-slate-900 text-slate-100 font-mono text-xs overflow-x-auto">${escapeHtml(diag.mermaid)}</pre>
            </div>
          `).join("")}
        </div>

        <!-- Risks & Recommendations + ADRs -->
        <div class="grid grid-cols-1 lg:grid-cols-2 gap-6">
          <div class="bg-surface-lowest rounded-2xl border border-outline-variant/60 p-6 shadow-sm space-y-4">
            <div class="flex items-center gap-2">
              <span class="material-symbols-outlined text-primary">warning_amber</span>
              <h3 class="text-base font-bold">Architectural Risks & Recommendations</h3>
            </div>
            <div class="space-y-3">
              ${(resData.risks_and_recommendations || []).map((r) => `
                <div class="p-4 rounded-xl bg-surface-low border border-outline-variant/40 space-y-1.5">
                  <div class="flex items-center justify-between gap-2">
                    <span class="text-xs font-bold text-on-surface">${escapeHtml(r.area)}</span>
                    <span class="px-2 py-0.5 rounded-full text-[10px] font-semibold border ${sevStyle(r.severity)}">${escapeHtml(r.severity)}</span>
                  </div>
                  <p class="text-xs text-on-surface-variant">${escapeHtml(r.finding)}</p>
                  <p class="text-xs text-primary font-medium">→ ${escapeHtml(r.recommendation)}</p>
                  ${r.impact ? `<div class="text-[11px] text-outline">Impact: ${escapeHtml(r.impact)}</div>` : ""}
                </div>
              `).join("")}
            </div>
          </div>

          <div class="bg-surface-lowest rounded-2xl border border-outline-variant/60 p-6 shadow-sm space-y-4">
            <div class="flex items-center gap-2">
              <span class="material-symbols-outlined text-primary">fact_check</span>
              <h3 class="text-base font-bold">Architecture Decision Records (ADRs)</h3>
            </div>
            <div class="space-y-3">
              ${(resData.adrs || []).map((adr) => `
                <div class="p-4 rounded-xl bg-surface-low border border-outline-variant/40 space-y-1.5">
                  <div class="flex items-center justify-between gap-2">
                    <span class="text-xs font-bold text-primary font-mono">${escapeHtml(adr.id)} · ${escapeHtml(adr.title)}</span>
                    <span class="px-2 py-0.5 rounded-full text-[10px] font-semibold bg-primary-fixed text-on-primary-fixed">${escapeHtml(adr.status)}</span>
                  </div>
                  <div class="text-xs text-on-surface-variant"><strong>Context:</strong> ${escapeHtml(adr.context)}</div>
                  <div class="text-xs text-on-surface"><strong>Decision:</strong> ${escapeHtml(adr.decision)}</div>
                  <div class="text-[11px] text-outline"><strong>Consequences:</strong> ${escapeHtml(adr.consequences)}</div>
                </div>
              `).join("")}
            </div>
          </div>
        </div>

        <!-- Deployment & Scaling Blueprint -->
        ${resData.deployment_blueprint ? `
          <div class="bg-surface-lowest rounded-2xl border border-outline-variant/60 p-6 shadow-sm space-y-4">
            <div class="flex items-center gap-2">
              <span class="material-symbols-outlined text-primary">cloud_done</span>
              <h3 class="text-base font-bold">Deployment & Scaling Blueprint</h3>
            </div>
            <div class="grid grid-cols-1 md:grid-cols-2 gap-3 text-xs">
              <div class="p-3.5 rounded-xl bg-surface-low space-y-1">
                <div class="font-semibold text-primary">Topology</div>
                <p class="text-on-surface-variant">${escapeHtml(resData.deployment_blueprint.topology)}</p>
              </div>
              <div class="p-3.5 rounded-xl bg-surface-low space-y-1">
                <div class="font-semibold text-primary">Scaling Strategy</div>
                <p class="text-on-surface-variant">${escapeHtml(resData.deployment_blueprint.scaling_strategy)}</p>
              </div>
              <div class="p-3.5 rounded-xl bg-surface-low space-y-1">
                <div class="font-semibold text-primary">Caching & Data</div>
                <p class="text-on-surface-variant">${escapeHtml(resData.deployment_blueprint.caching_and_data)}</p>
              </div>
              <div class="p-3.5 rounded-xl bg-surface-low space-y-1">
                <div class="font-semibold text-primary">Observability</div>
                <p class="text-on-surface-variant">${escapeHtml(resData.deployment_blueprint.observability)}</p>
              </div>
            </div>
          </div>
        ` : ""}
      ` : `
        <div class="bg-surface-lowest rounded-2xl border border-dashed border-outline-variant p-8 text-center space-y-3">
          <span class="material-symbols-outlined text-4xl text-primary">design_services</span>
          <h3 class="text-base font-semibold">Ready to Architect <code>${escapeHtml(state.analysis.repository.name)}</code></h3>
          <p class="text-xs text-on-surface-variant max-w-lg mx-auto">
            Click <strong>Generate System Design</strong> to synthesize C4 Container & Dependency diagrams, ADRs, bottleneck audits, and deployment topology while tracking real token compression & cache savings.
          </p>
        </div>
      `}
    `;

    el.querySelectorAll(".sd-focus-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.systemDesignFocus = btn.dataset.sdFocus;
        runSystemDesign();
      });
    });

    document.getElementById("sdUseLlmToggle")?.addEventListener("change", (e) => {
      state.systemDesignUseLlm = e.target.checked;
    });
    document.getElementById("sdLangSelect")?.addEventListener("change", (e) => {
      state.systemDesignLang = e.target.value;
    });
    document.getElementById("sdCustomInput")?.addEventListener("input", (e) => {
      state.systemDesignCustomPrompt = e.target.value;
    });
    document.getElementById("sdForm")?.addEventListener("submit", (e) => {
      e.preventDefault();
      state.systemDesignCustomPrompt = document.getElementById("sdCustomInput")?.value || "";
      if (state.systemDesignCustomPrompt.trim() && state.systemDesignFocus === "full") {
        state.systemDesignFocus = "custom";
      }
      runSystemDesign();
    });

    el.querySelectorAll(".sd-toggle-mmd").forEach((btn) => {
      btn.addEventListener("click", () => {
        const idx = btn.dataset.toggleMmd;
        document.getElementById(`mermaid-code-${idx}`)?.classList.toggle("hidden");
      });
    });

    el.querySelectorAll(".sd-jump-sym").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.explorerMode = "symbols";
        state.selectedSymbolFqn = btn.dataset.jumpFqn;
        switchTab("symbols");
      });
    });

    if (resData?.diagrams?.length) {
      renderMermaidDiagrams(resData.diagrams);
    }
  }

  function renderActiveTab() {
    switch (state.activeTab) {
      case "overview": renderOverview(); break;
      case "tech": renderSectionPage("tab-tech", "tech", "layers"); break;
      case "architecture": renderSectionPage("tab-architecture", "architecture", "account_tree"); break;
      case "modules": renderSectionPage("tab-modules", "modules", "view_module"); break;
      case "tests": renderSectionPage("tab-tests", "tests", "terminal"); break;
      case "symbols": renderSymbols(); break;
      case "graph": renderGraph(); break;
      case "system-design": renderSystemDesign(); break;
    }
  }

  async function runAnalyze(targetOverride, useLlmOverride = null) {
    const target = (targetOverride ?? els.targetInput.value).trim();
    if (!target) return;
    const useLlm = useLlmOverride !== null ? useLlmOverride : els.useLlmCheckbox.checked;
    els.targetInput.value = target;
    els.analyzeBtn.disabled = true;
    showBanner("info", `Analyzing '${target}' (${useLlm ? "LLM: Qwen3-30B" : "Structural mode"})...`);

    try {
      const res = await fetch(apiUrl("/api/analyze"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ target, use_llm: useLlm })
      });
      const data = await parseJsonSafely(res);
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);

      applyAnalysisState(data);
      await refreshAnalyzedWorkspaces();

      showBanner("success", `Loaded '${data.repository.name}' (${data.repository.total_files} files, ${data.repository.total_symbols} symbols). Try "Search files, symbols..." in the sidebar!`);
      renderActiveTab();
    } catch (err) {
      showBanner("error", `Analysis failed: ${err.message}`);
    } finally {
      els.analyzeBtn.disabled = false;
    }
  }

  let activeChatAbort = null;

  function createStreamingAssistantBubble() {
    const wrapper = document.createElement("div");
    wrapper.className = "flex justify-start";
    const bubble = document.createElement("div");
    bubble.className = "max-w-[90%] p-3 rounded-2xl rounded-bl-sm bg-surface-lowest border border-outline-variant/60 text-on-surface text-xs whitespace-pre-wrap space-y-2";

    const textEl = document.createElement("div");
    textEl.textContent = "Retrieving AST + Knowledge Graph context...";
    const metaEl = document.createElement("div");
    metaEl.className = "hidden flex flex-wrap items-center gap-1.5 pt-1 text-[10px] font-mono text-emerald-700";
    const citeWrap = document.createElement("div");
    citeWrap.className = "hidden flex flex-wrap gap-1 pt-2 border-t border-outline-variant/30";

    bubble.appendChild(textEl);
    bubble.appendChild(metaEl);
    bubble.appendChild(citeWrap);
    wrapper.appendChild(bubble);
    els.chatMessages.appendChild(wrapper);
    els.chatMessages.scrollTop = els.chatMessages.scrollHeight;

    return {
      setText(val) {
        textEl.textContent = val;
        els.chatMessages.scrollTop = els.chatMessages.scrollHeight;
      },
      setMeta(tokenMetrics, timing, grounding) {
        if (!tokenMetrics && !timing) return;
        const parts = [];
        if (timing?.ttftMs != null) parts.push(`TTFT ${Math.round(timing.ttftMs)}ms`);
        if (timing?.totalMs != null) parts.push(`Total ${Math.round(timing.totalMs)}ms`);
        if (tokenMetrics) {
          parts.push(
            tokenMetrics.cache_hit
              ? `Cache Hit · 0 tok · saved ${tokenMetrics.savings_percent}%`
              : `${tokenMetrics.total_tokens} tok · saved ${tokenMetrics.savings_percent}%`
          );
        }
        if (grounding && grounding.grounding_confidence != null) {
          parts.push(`${Math.round(grounding.grounding_confidence * 100)}% grounded`);
        }
        metaEl.textContent = parts.join(" · ");
        metaEl.classList.remove("hidden");
      },
      setCitations(citations) {
        citeWrap.innerHTML = "";
        if (!citations || !citations.length) {
          citeWrap.classList.add("hidden");
          return;
        }
        citations.forEach((fqn) => {
          const chip = document.createElement("button");
          chip.type = "button";
          chip.className = "px-2 py-0.5 rounded bg-primary-fixed text-on-primary-fixed font-mono text-[10px] hover:opacity-80";
          chip.textContent = fqn.split(".").slice(-2).join(".");
          chip.title = fqn;
          chip.addEventListener("click", () => {
            state.explorerMode = "symbols";
            state.selectedSymbolFqn = fqn;
            switchTab("symbols");
          });
          citeWrap.appendChild(chip);
        });
        citeWrap.classList.remove("hidden");
        els.chatMessages.scrollTop = els.chatMessages.scrollHeight;
      }
    };
  }

  function appendChatBubble(role, text, citations = [], tokenMetrics = null, timing = null, grounding = null) {
    const isUser = role === "user";
    if (isUser) {
      const wrapper = document.createElement("div");
      wrapper.className = "flex justify-end";
      const bubble = document.createElement("div");
      bubble.className = "max-w-[85%] p-3 rounded-2xl rounded-br-sm bg-primary text-white text-xs whitespace-pre-wrap";
      bubble.textContent = text;
      wrapper.appendChild(bubble);
      els.chatMessages.appendChild(wrapper);
      els.chatMessages.scrollTop = els.chatMessages.scrollHeight;
      return;
    }
    const handle = createStreamingAssistantBubble();
    handle.setText(text);
    handle.setMeta(tokenMetrics, timing, grounding);
    handle.setCitations(citations);
  }

  // Bindings
  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });
  els.mobileTabSelect.addEventListener("change", (e) => switchTab(e.target.value));
  document.getElementById("brandHomeLink")?.addEventListener("click", (e) => {
    e.preventDefault();
    switchTab("overview");
  });

  els.toggleDiscoverBtn?.addEventListener("click", () => {
    if (!els.discoverPanel) return;
    const willShow = els.discoverPanel.classList.contains("hidden");
    els.discoverPanel.classList.toggle("hidden", !willShow);
    els.toggleDiscoverBtn.setAttribute("aria-expanded", String(willShow));
    if (willShow) {
      els.discoverQueryInput?.focus();
      if (!state.discoverLoadedOnce) {
        runDiscoverRepos(true);
      }
    }
  });

  els.discoverForm?.addEventListener("submit", (e) => {
    e.preventDefault();
    runDiscoverRepos(false);
  });

  els.discoverLangSelect?.addEventListener("change", () => {
    if (els.discoverPanel && !els.discoverPanel.classList.contains("hidden")) {
      runDiscoverRepos(false);
    }
  });

  els.analyzeForm.addEventListener("submit", (e) => {
    e.preventDefault();
    runAnalyze();
  });

  els.toggleBackendConfig.addEventListener("click", () => {
    els.apiUrlInput.value = state.apiBaseUrl;
    els.apiConfigBox.classList.toggle("hidden");
  });

  els.saveApiUrlBtn.addEventListener("click", async () => {
    const raw = els.apiUrlInput.value.trim();
    const cleaned = sanitizeApiBaseUrl(raw);
    if (raw && !cleaned) {
      showBanner("error", "Invalid Backend API URL: only http:// or https:// endpoints are allowed.");
      return;
    }
    state.apiBaseUrl = cleaned;
    localStorage.setItem(STORAGE_KEY, state.apiBaseUrl);
    els.apiConfigBox.classList.add("hidden");
    const online = await checkBackendHealth();
    if (online && !state.analysis) runAnalyze("demo");
  });

  setupSearchInput(els.sidebarSearchInput, els.sidebarSearchResults, true);
  setupSearchInput(els.mobileSearchInput, els.mobileSearchResults, false);

  els.sidebarSearchClear.addEventListener("click", () => {
    els.sidebarSearchInput.value = "";
    els.sidebarSearchClear.classList.add("hidden");
    els.sidebarSearchHint.classList.remove("hidden");
    hideSearchDropdowns();
    els.sidebarSearchInput.focus();
  });

  document.addEventListener("click", (e) => {
    if (!els.sidebarSearchInput.contains(e.target) && !els.sidebarSearchResults.contains(e.target)) {
      els.sidebarSearchResults.classList.add("hidden");
    }
    if (!els.mobileSearchInput.contains(e.target) && !els.mobileSearchResults.contains(e.target)) {
      els.mobileSearchResults.classList.add("hidden");
    }
  });

  document.addEventListener("keydown", (e) => {
    if (e.key === "/" && !["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName)) {
      e.preventDefault();
      els.sidebarSearchInput.focus();
    }
  });

  els.chatToggleBtn.addEventListener("click", () => els.chatPanel.classList.toggle("hidden"));
  els.chatCloseBtn.addEventListener("click", () => els.chatPanel.classList.add("hidden"));

  document.getElementById("chatStopBtn")?.addEventListener("click", () => {
    if (activeChatAbort) activeChatAbort.abort();
  });

  els.chatForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const q = els.chatInput.value.trim();
    if (!q) return;
    els.chatInput.value = "";
    appendChatBubble("user", q);

    if (!state.analysis) {
      appendChatBubble("assistant", "Please analyze a repository first so I have its AST & Knowledge Graph context.");
      return;
    }

    const stopBtn = document.getElementById("chatStopBtn");
    const sendBtn = document.getElementById("chatSendBtn");
    if (activeChatAbort) activeChatAbort.abort();
    activeChatAbort = new AbortController();
    stopBtn?.classList.remove("hidden");
    sendBtn?.classList.add("hidden");

    const bubbleHandle = createStreamingAssistantBubble();
    let streamedText = "";

    try {
      const res = await fetch(apiUrl("/api/chat/stream"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ analysis_id: state.analysis.analysis_id, question: q }),
        signal: activeChatAbort.signal
      });
      if (!res.ok) {
        const errData = await res.json().catch(() => ({}));
        throw new Error(errData.detail || `HTTP ${res.status}`);
      }
      if (!res.body) throw new Error("ReadableStream not supported");

      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      let currentEvent = "message";

      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const frames = buffer.split("\n\n");
        buffer = frames.pop() || "";

        for (const frame of frames) {
          let eventType = currentEvent;
          const dataLines = [];
          for (const line of frame.split("\n")) {
            if (line.startsWith("event:")) {
              eventType = line.slice(6).trim();
            } else if (line.startsWith("data:")) {
              dataLines.push(line.slice(5).trim());
            }
          }
          if (!dataLines.length) continue;
          let payload;
          try {
            payload = JSON.parse(dataLines.join("\n"));
          } catch {
            continue;
          }
          if (eventType === "meta") {
            if (payload.citations?.length) bubbleHandle.setCitations(payload.citations);
          } else if (eventType === "delta") {
            streamedText += payload.text || "";
            bubbleHandle.setText(streamedText);
          } else if (eventType === "done") {
            if (payload.answer) bubbleHandle.setText(payload.answer);
            if (payload.ledger_summary) state.tokenStats = payload.ledger_summary;
            bubbleHandle.setMeta(
              payload.token_metrics || null,
              { ttftMs: payload.ttft_ms, totalMs: payload.latency_ms },
              payload.grounding || null
            );
            bubbleHandle.setCitations(payload.citations || []);
          }
        }
      }
    } catch (err) {
      if (err.name === "AbortError") {
        bubbleHandle.setText(streamedText ? `${streamedText}\n\n[Stopped by user]` : "[Stopped by user]");
      } else {
        bubbleHandle.setText(`Error querying backend: ${err.message}`);
      }
    } finally {
      activeChatAbort = null;
      stopBtn?.classList.add("hidden");
      sendBtn?.classList.remove("hidden");
    }
  });

  // Init: check backend and auto-load demo locally (fast structural pass first so UI & search load immediately;
  // Qwen3-30B powers Ask RepoAtlas AI immediately and runs full summarization when Analyze is clicked)
  (async () => {
    hideBanner();
    renderActiveTab();
    const online = await checkBackendHealth();
    if (online && !state.analysis) {
      await runAnalyze("demo", false);
    }
  })();
})();
