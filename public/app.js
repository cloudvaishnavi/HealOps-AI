import { ApiClient } from "./api.js";

const api = new ApiClient();

const state = {
  view: "dashboard",
  user: null,
  selectedAppId: "",
  selectedIncidentId: "",
  recTab: "jobs",
  refreshBusy: false,
  pollTimer: null,
  apps: [],
  supportedActions: [],
  dashboard: null,
  emergencyStop: null,
};

const $ = (id) => document.getElementById(id);

function esc(value) {
  if (value === null || value === undefined) return "";
  return String(value)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function fmtDate(iso) {
  if (!iso) return "Not Available";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return esc(iso);
  return d.toISOString().replace("T", " ").replace(/\.\d+Z$/, "Z");
}

function fmtNum(val, suffix = "", digits = 2) {
  if (val === null || val === undefined || typeof val !== "number" || Number.isNaN(val)) {
    return "Not Available";
  }
  return `${val.toFixed(digits)}${suffix}`;
}

function statusBadge(status) {
  const s = String(status || "UNKNOWN").toUpperCase();
  let cls = "badge-muted";
  if (["HEALTHY", "READY", "ONLINE", "CONNECTED", "RESOLVED", "VERIFIED", "SUCCEEDED", "APPROVED", "CALIBRATED", "PROCEED_TO_POLICY_CHECK", "AUTHORIZED", "HISTORY_READY"].includes(s)) {
    cls = "badge-ok";
  } else if (["DEGRADED", "WARNING", "MANUAL", "PENDING", "PENDING_APPROVAL", "QUEUED", "DISPATCHED", "ACKNOWLEDGED", "RUNNING", "APPROVAL_REQUIRED", "CALIBRATION_REQUIRED"].includes(s)) {
    cls = "badge-warn";
  } else if (["UNHEALTHY", "CRITICAL", "HIGH", "OPEN", "FAILED", "TIMED_OUT", "UNAVAILABLE", "ANOMALY", "DENIED", "REJECTED", "MANUAL_INTERVENTION_REQUIRED", "EMERGENCY_STOP"].includes(s)) {
    cls = "badge-danger";
  } else if (["AUTOMATIC", "INFO", "ACTIVE"].includes(s)) {
    cls = "badge-info";
  }
  return `<span class="badge ${cls}">${esc(s)}</span>`;
}

function showError(msg) {
  const el = $("error-banner");
  if (!msg) {
    el.classList.add("hidden");
    el.textContent = "";
    return;
  }
  showInfo("");
  el.textContent = msg;
  el.classList.remove("hidden");
}

function showInfo(msg) {
  const el = $("info-banner");
  if (!msg) {
    el.classList.add("hidden");
    el.textContent = "";
    return;
  }
  el.textContent = msg;
  el.classList.remove("hidden");
}

function canWrite() {
  return state.user && (state.user.role === "admin" || state.user.role === "operator");
}

function isAdmin() {
  return state.user && state.user.role === "admin";
}

function openConfirmModal({ title, message, requireReason = false, reasonLabel = "Reason", defaultReason = "" }) {
  return new Promise((resolve) => {
    const modal = $("confirm-modal");
    $("modal-title").textContent = title;
    $("modal-message").textContent = message;
    const reasonWrap = $("modal-reason-wrap");
    const reasonInput = $("modal-reason-input");
    if (requireReason) {
      $("modal-reason-label").textContent = reasonLabel;
      reasonInput.value = defaultReason;
      reasonWrap.classList.remove("hidden");
    } else {
      reasonWrap.classList.add("hidden");
    }
    modal.classList.remove("hidden");

    const cleanup = (result) => {
      modal.classList.add("hidden");
      $("modal-confirm-btn").onclick = null;
      $("modal-cancel-btn").onclick = null;
      resolve(result);
    };

    $("modal-cancel-btn").onclick = () => cleanup(null);
    $("modal-confirm-btn").onclick = () => {
      if (requireReason && reasonInput.value.trim().length < 3) {
        reasonInput.focus();
        return;
      }
      cleanup({ confirmed: true, reason: reasonInput.value.trim() });
    };
  });
}

async function checkBackendConnection() {
  const pill = $("backend-status-pill");
  try {
    const ready = await api.checkReady();
    pill.textContent = `Backend: ${ready.status || "READY"}`;
    pill.className = `pill ${ready.status === "READY" ? "pill-ok" : "pill-warn"}`;
    return true;
  } catch (err) {
    pill.textContent = "Backend: Offline";
    pill.className = "pill pill-danger";
    showError(err.message);
    return false;
  }
}

function applyRoleControls() {
  const writer = canWrite();
  const admin = isAdmin();
  $("manual-submit-btn").disabled = !writer;
  $("estop-activate-btn").disabled = !writer;
  $("estop-resume-btn").disabled = !admin;
  $("alerts-read-all-btn").disabled = !writer;
  $("intel-calibrate-btn").disabled = !writer || !state.selectedAppId;
  $("reg-submit-btn").disabled = !writer;
  $("apps-role-hint").textContent = admin
    ? "Role: admin (full Managed & External permissions)"
    : writer
      ? "Role: operator (External registration/probes; Managed & Delete require admin)"
      : "Role: viewer (read-only access enforced by backend RBAC)";
}

function updateUserUI() {
  if (state.user) {
    $("user-badge").textContent = `${state.user.username} (${state.user.role})`;
    $("user-badge").classList.remove("hidden");
    $("logout-btn").classList.remove("hidden");
    $("login-gate").classList.add("hidden");
    $("app-views").classList.remove("hidden");
    $("estop-top-pill").classList.remove("hidden");
    applyRoleControls();
  } else {
    $("user-badge").classList.add("hidden");
    $("logout-btn").classList.add("hidden");
    $("app-views").classList.add("hidden");
    $("estop-top-pill").classList.add("hidden");
    $("login-gate").classList.remove("hidden");
    $("intel-status-pill").textContent = "Intelligence: Not Checked";
    $("intel-status-pill").className = "pill pill-muted";
  }
}

function handleUnauthorized() {
  api.clearToken();
  state.user = null;
  stopAutoRefresh();
  updateUserUI();
  showError("Session expired or invalid token. Please sign in again.");
}

function switchView(viewName) {
  state.view = viewName;
  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.view === viewName);
  });
  document.querySelectorAll(".view").forEach((sec) => {
    sec.classList.toggle("hidden", sec.id !== `view-${viewName}`);
  });
  $("sidebar").classList.remove("open");
  if (state.user) {
    refreshCurrentView();
  }
}

function stopAutoRefresh() {
  if (state.pollTimer) {
    clearInterval(state.pollTimer);
    state.pollTimer = null;
  }
}

function resetAutoRefresh() {
  stopAutoRefresh();
  const interval = Number($("auto-refresh-select").value || 0);
  if (interval > 0 && state.user) {
    state.pollTimer = setInterval(() => {
      refreshCurrentView();
    }, interval);
  }
}

function populateAppSelectors(apps) {
  state.apps = apps || [];
  const select = $("global-app-select");
  const prev = state.selectedAppId;
  select.innerHTML = `<option value="">All Applications (${apps.length})</option>` +
    apps.map((a) => `<option value="${esc(a.application_id)}">${esc(a.name)} [${esc(a.monitoring_mode)}]</option>`).join("");
  if (apps.some((a) => a.application_id === prev)) {
    select.value = prev;
  } else {
    state.selectedAppId = "";
    select.value = "";
  }
}

function activeAppIdOrFirst() {
  if (state.selectedAppId) return state.selectedAppId;
  return state.apps.length ? state.apps[0].application_id : "";
}

async function refreshGlobalIndicators() {
  const [okBackend, alertSum, stop] = await Promise.all([
    checkBackendConnection(),
    api.getAlertsSummary(state.selectedAppId).catch(() => null),
    api.getEmergencyStop(state.selectedAppId).catch(() => null),
  ]);
  if (alertSum) {
    const badge = $("nav-alert-badge");
    badge.textContent = String(alertSum.unread || 0);
    badge.classList.toggle("hidden", !(alertSum.unread > 0));
  }
  if (stop) {
    state.emergencyStop = stop;
    const pill = $("estop-top-pill");
    pill.textContent = stop.active ? "Emergency Stop: ACTIVE" : "Emergency Stop: CLEAR";
    pill.className = `pill ${stop.active ? "pill-danger" : "pill-ok"}`;
  }
  return okBackend;
}

function renderDashboard(dash) {
  state.dashboard = dash;
  $("dash-updated-at").textContent = `Last snapshot: ${fmtDate(dash.generated_at)}`;

  const intel = dash.intelligence || {};
  const intelPill = $("intel-status-pill");
  const intelState = intel.status || "UNAVAILABLE";
  intelPill.textContent = `Intelligence: ${intelState}${intel.loaded_components !== null && intel.loaded_components !== undefined ? ` (${intel.loaded_components}/6)` : ""}`;
  intelPill.className = `pill ${intelState === "READY" ? "pill-ok" : intelState === "UNCONFIGURED" ? "pill-warn" : "pill-danger"}`;

  const h = dash.applications_by_health || {};
  const kpis = [
    ["Registered Apps", dash.total_applications, "Monitored inventory"],
    ["Healthy", h.healthy ?? 0, "Passing fresh checks"],
    ["Degraded", h.degraded ?? 0, "Warnings / open medium"],
    ["Unhealthy", h.unhealthy ?? 0, "Failing / critical / anomaly"],
    ["Offline", h.offline ?? 0, "No recent heartbeat/data"],
    ["Active Incidents", dash.incidents?.active ?? 0, `Resolved: ${dash.incidents?.resolved ?? 0}`],
    ["Connected Agents", dash.agents?.connected ?? 0, `Offline: ${dash.agents?.offline ?? 0}`],
    ["Active Jobs", dash.recovery_jobs?.active ?? 0, `Pending approval: ${dash.recovery_jobs?.pending_approval ?? 0}`],
    ["Recoveries", dash.recoveries?.succeeded ?? 0, `Failed: ${dash.recoveries?.failed ?? 0}`],
  ];
  $("dash-kpis").innerHTML = kpis
    .map(([label, val, sub]) => `<div class="kpi-card"><div class="kpi-label">${esc(label)}</div><div class="kpi-value">${esc(val)}</div><div class="kpi-sub">${esc(sub)}</div></div>`)
    .join("");

  const cal = dash.calibration_readiness || {};
  const calApps = (cal.applications || [])
    .map(
      (c) => `<tr><td>${esc(c.name)}</td><td>${statusBadge(c.status)}</td><td>${esc(c.healthy_samples_available)} / ${esc(c.healthy_samples_required)}</td></tr>`
    )
    .join("");
  $("dash-calibration-body").innerHTML = `
    <div class="actions-row" style="margin-bottom:10px">
      ${statusBadge(intelState)}
      <span class="muted">Calibrated: ${esc(cal.calibrated ?? 0)} | Required: ${esc(cal.required ?? 0)} | N/A: ${esc(cal.not_applicable ?? 0)}</span>
    </div>
    ${calApps ? `<div class="table-wrap"><table><thead><tr><th>Application</th><th>Calibration</th><th>Healthy Samples</th></tr></thead><tbody>${calApps}</tbody></table></div>` : `<div class="muted">No applications registered yet.</div>`}
  `;

  const preds = dash.latest_risk_predictions || [];
  $("dash-predictions-body").innerHTML = preds.length
    ? `<div class="table-wrap"><table><thead><tr><th>Application</th><th>Status</th><th>Risk Level</th><th>Probability</th><th>Expected Failures</th></tr></thead><tbody>${preds
        .map((p) => {
          const pr = p.prediction;
          return `<tr><td>${esc(p.name)}</td><td>${statusBadge(p.status)}</td><td>${pr ? statusBadge(pr.risk_level || "UNKNOWN") : "Not Available"}</td><td>${pr && pr.failure_probability != null ? fmtNum(pr.failure_probability, "", 3) : "Not Available"}</td><td>${pr && (pr.expected_failures ?? pr.predicted_failures) != null ? fmtNum(pr.expected_failures ?? pr.predicted_failures, "", 2) : "Not Available"}</td></tr>`;
        })
        .join("")}</tbody></table></div>`
    : `<div class="muted">No persisted predictions yet.</div>`;

  const apps = dash.applications || [];
  $("dash-apps-body").innerHTML = apps.length
    ? `<table><thead><tr><th>Application</th><th>Mode</th><th>Health</th><th>Agent</th><th>Calibration</th><th>Anomaly</th><th>Incident</th><th>Last Observed</th></tr></thead><tbody>${apps
        .map(
          (a) => `<tr>
            <td><button class="btn btn-sm btn-ghost app-pick-btn" data-appid="${esc(a.application_id)}">${esc(a.name)}</button></td>
            <td>${esc(a.monitoring_mode)}</td>
            <td>${statusBadge(a.health_status)}</td>
            <td>${a.agent_status ? statusBadge(a.agent_status) : `<span class="muted">None</span>`}</td>
            <td>${statusBadge(a.calibration_status)}</td>
            <td>${esc(a.anomaly_status || "Not Available")}</td>
            <td>${a.active_incident_id ? `<code>${esc(a.active_incident_id.slice(0, 8))}</code>` : `<span class="muted">None</span>`}</td>
            <td>${fmtDate(a.last_observed_at)}</td>
          </tr>`
        )
        .join("")}</tbody></table>`
    : `<div class="muted">No applications registered. Go to Applications to register one.</div>`;

  document.querySelectorAll(".app-pick-btn").forEach((btn) => {
    btn.onclick = () => {
      state.selectedAppId = btn.dataset.appid;
      $("global-app-select").value = state.selectedAppId;
      switchView("telemetry");
    };
  });
}

async function renderApplicationsView(apps) {
  const pickedId = activeAppIdOrFirst();
  $("apps-table-body").innerHTML = apps.length
    ? `<table><thead><tr><th>Name</th><th>Mode</th><th>URL</th><th>Interval</th><th>Actions</th></tr></thead><tbody>${apps
        .map(
          (a) => `<tr class="${a.application_id === pickedId ? "selected-row" : ""}">
            <td><strong>${esc(a.name)}</strong><br/><code>${esc(a.application_id.slice(0, 12))}</code></td>
            <td>${esc(a.monitoring_mode)}</td>
            <td><code>${esc(a.base_url)}${esc(a.health_check_path)}</code></td>
            <td>${esc(a.monitoring_interval_seconds)}s</td>
            <td class="actions-row">
              <button class="btn btn-sm app-inspect-btn" data-appid="${esc(a.application_id)}">Inspect</button>
              ${a.monitoring_mode === "EXTERNAL" && canWrite() ? `<button class="btn btn-sm app-probe-btn" data-appid="${esc(a.application_id)}">Probe</button>` : ""}
              ${isAdmin() ? `<button class="btn btn-sm btn-danger app-delete-btn" data-appid="${esc(a.application_id)}" data-name="${esc(a.name)}">Delete</button>` : ""}
            </td>
          </tr>`
        )
        .join("")}</tbody></table>`
    : `<div class="muted">No registered applications.</div>`;

  document.querySelectorAll(".app-inspect-btn").forEach((b) => {
    b.onclick = () => {
      state.selectedAppId = b.dataset.appid;
      $("global-app-select").value = b.dataset.appid;
      renderApplicationsView(state.apps);
    };
  });

  document.querySelectorAll(".app-probe-btn").forEach((b) => {
    b.onclick = async () => {
      try {
        const probe = await api.probeExternal(b.dataset.appid);
        showInfo(`External probe result: ${probe.status} (HTTP ${probe.http_status ?? "N/A"}) at ${fmtDate(probe.checked_at)}`);
      } catch (err) {
        showError(err.message);
      }
    };
  });

  document.querySelectorAll(".app-delete-btn").forEach((b) => {
    b.onclick = async () => {
      const conf = await openConfirmModal({
        title: "Confirm Application Deletion",
        message: `Remove application "${b.dataset.name}" (${b.dataset.appid}) from HealOps?`,
      });
      if (!conf) return;
      try {
        await api.deleteApplication(b.dataset.appid);
        if (state.selectedAppId === b.dataset.appid) state.selectedAppId = "";
        showInfo(`Deleted application ${b.dataset.name}.`);
        await refreshCurrentView();
      } catch (err) {
        showError(err.message);
      }
    };
  });

  const detailEl = $("app-detail-body");
  if (!pickedId) {
    detailEl.innerHTML = `<div class="muted">No application selected.</div>`;
    return;
  }
  const app = apps.find((a) => a.application_id === pickedId);
  if (!app) return;

  const [agent, intelStatus, policy] = await Promise.all([
    app.agent_id ? api.getAgentStatus(app.agent_id).catch(() => null) : Promise.resolve(null),
    api.getIntelligenceStatus(app.application_id).catch(() => null),
    api.getPolicy(app.application_id).catch(() => null),
  ]);

  const pol = policy ? (policy.policy || policy) : null;
  detailEl.innerHTML = `
    <div class="two-col">
      <div>
        <h4>Configuration &amp; Assigned Agent</h4>
        <p><strong>ID:</strong> <code>${esc(app.application_id)}</code> | <strong>Mode:</strong> ${esc(app.monitoring_mode)} | <strong>Tech:</strong> ${esc(app.technology)}</p>
        <p><strong>Agent:</strong> ${agent ? `${esc(agent.name)} (<code>${esc(agent.agent_id)}</code>) ${statusBadge(agent.status)} | Heartbeat: ${fmtDate(agent.last_heartbeat_at)}` : app.agent_id ? `<code>${esc(app.agent_id)}</code> (Status unavailable)` : "None (External)"}</p>
        <p><strong>Calibration:</strong> ${intelStatus ? `${statusBadge(intelStatus.calibration?.status || "CALIBRATION_REQUIRED")} (${esc(intelStatus.healthy_samples_available ?? 0)} / ${esc(intelStatus.healthy_samples_required ?? 100)} samples)` : "Not Available"}</p>
        <p><strong>Allowed Actions (Registration):</strong> ${(app.recovery_permissions?.actions || []).length ? esc(app.recovery_permissions.actions.join(", ")) : "None"}</p>
      </div>
      <div>
        <h4>Recovery Policy Summary ${policy && policy.configured === false ? "(Default Denied)" : ""}</h4>
        ${pol ? `
          <p><strong>Enabled:</strong> ${pol.enabled ? "Yes" : "No"} | <strong>Auto Recovery:</strong> ${pol.auto_recovery_enabled ? "Yes" : "No"}</p>
          <p><strong>Policy Actions:</strong> ${(pol.allowed_actions || []).length ? esc(pol.allowed_actions.join(", ")) : "None"}</p>
          <p><strong>Limits:</strong> ${esc(pol.max_attempts_per_incident)}/incident, ${esc(pol.max_attempts_per_hour)}/hour, cooldown ${esc(pol.cooldown_seconds)}s, verification ${esc(pol.verification_consecutive_healthy)} healthy</p>
        ` : `<div class="muted">Policy details unavailable.</div>`}
      </div>
    </div>
    ${canWrite() ? `
    <hr style="border:0;border-top:1px solid var(--border);margin:14px 0" />
    <h4>Update Application Configuration</h4>
    <form id="app-edit-form" class="grid-2">
      <label class="field"><span>Name</span><input name="name" value="${esc(app.name)}" required /></label>
      <label class="field"><span>Health Check Path</span><input name="health_check_path" value="${esc(app.health_check_path)}" required /></label>
      <label class="field"><span>Interval (seconds)</span><input name="monitoring_interval_seconds" type="number" min="5" max="3600" value="${esc(app.monitoring_interval_seconds)}" required /></label>
      <label class="field"><span>Technology</span><input name="technology" value="${esc(app.technology)}" required /></label>
      <div class="actions-row" style="grid-column:1 / -1">
        <button class="btn btn-primary btn-sm" type="submit" ${!isAdmin() && app.monitoring_mode === "MANAGED" ? "disabled" : ""}>Save Configuration</button>
        ${!isAdmin() && app.monitoring_mode === "MANAGED" ? `<span class="muted">Updating MANAGED applications requires admin role.</span>` : ""}
      </div>
    </form>` : ""}
  `;

  const editForm = $("app-edit-form");
  if (editForm) {
    editForm.onsubmit = async (ev) => {
      ev.preventDefault();
      try {
        const updated = await api.updateApplication(app.application_id, {
          name: editForm.name.value.trim(),
          base_url: app.base_url,
          health_check_path: editForm.health_check_path.value.trim(),
          monitoring_mode: app.monitoring_mode,
          agent_id: app.agent_id,
          monitoring_interval_seconds: Number(editForm.monitoring_interval_seconds.value),
          technology: editForm.technology.value.trim(),
          sandbox: Boolean(app.sandbox),
          recovery_permissions: app.recovery_permissions || { actions: [] },
        });
        showInfo(`Updated configuration for ${updated.name}.`);
        await refreshCurrentView();
      } catch (err) {
        showError(err.message);
      }
    };
  }
}

function buildLineChartSvg(samples, seriesDefs) {
  if (!samples || samples.length === 0) {
    return `<div class="muted">No measured telemetry points available yet. Charts never synthesize empty history.</div>`;
  }
  const w = 520;
  const h = 155;
  const pad = { l: 38, r: 12, t: 12, b: 22 };
  const iw = w - pad.l - pad.r;
  const ih = h - pad.t - pad.b;

  const validValues = [];
  for (const s of seriesDefs) {
    for (const pt of samples) {
      const v = s.get(pt);
      if (typeof v === "number" && Number.isFinite(v)) validValues.push(v);
    }
  }
  if (!validValues.length) {
    return `<div class="muted">No numeric measurements present in returned telemetry frames.</div>`;
  }

  let maxY = seriesDefs[0].fixedMax ?? Math.max(...validValues, 1);
  if (maxY <= 0) maxY = 1;
  const minY = 0;
  const xFor = (idx) => (samples.length === 1 ? pad.l + iw / 2 : pad.l + (idx / (samples.length - 1)) * iw);
  const yFor = (val) => pad.t + ih - ((val - minY) / (maxY - minY)) * ih;

  let grid = "";
  for (const frac of [0, 0.5, 1]) {
    const gy = pad.t + ih * (1 - frac);
    const gv = (minY + (maxY - minY) * frac).toFixed(maxY <= 10 ? 1 : 0);
    grid += `<line x1="${pad.l}" y1="${gy}" x2="${w - pad.r}" y2="${gy}" stroke="#223556" stroke-dasharray="3,3" />`;
    grid += `<text x="4" y="${gy + 4}" fill="#8ea3c4" font-size="10">${esc(gv)}</text>`;
  }

  let paths = "";
  for (const s of seriesDefs) {
    const coords = [];
    samples.forEach((pt, idx) => {
      const v = s.get(pt);
      if (typeof v === "number" && Number.isFinite(v)) {
        coords.push(`${xFor(idx).toFixed(1)},${yFor(Math.min(v, maxY)).toFixed(1)}`);
      }
    });
    if (coords.length >= 2) {
      paths += `<polyline fill="none" stroke="${s.color}" stroke-width="2" points="${coords.join(" ")}" />`;
    } else if (coords.length === 1) {
      const [cx, cy] = coords[0].split(",");
      paths += `<circle cx="${cx}" cy="${cy}" r="3.5" fill="${s.color}" />`;
    }
  }

  const firstTs = samples[0].observed_at ? samples[0].observed_at.slice(11, 19) : "";
  const lastTs = samples[samples.length - 1].observed_at ? samples[samples.length - 1].observed_at.slice(11, 19) : "";
  const legend = seriesDefs.map((s) => `<span><strong style="color:${s.color}">&#9632;</strong> ${esc(s.label)}</span>`).join("");

  return `
    <svg viewBox="0 0 ${w} ${h}" class="chart-svg" role="img" aria-label="Telemetry chart">
      ${grid}
      ${paths}
      <text x="${pad.l}" y="${h - 4}" fill="#8ea3c4" font-size="10">${esc(firstTs)}</text>
      <text x="${w - pad.r - 48}" y="${h - 4}" fill="#8ea3c4" font-size="10">${esc(lastTs)}</text>
    </svg>
    <div class="chart-legend">${legend}</div>
  `;
}

async function renderTelemetryView() {
  const appId = activeAppIdOrFirst();
  if (!appId) {
    $("tel-freshness-pill").textContent = "No Application Available";
    $("tel-freshness-pill").className = "pill pill-muted";
    $("tel-kpis").innerHTML = `<div class="muted">Register a managed application first.</div>`;
    $("tel-chart-resources").innerHTML = "";
    $("tel-chart-http").innerHTML = "";
    $("tel-logs-body").innerHTML = "";
    return;
  }

  const tel = await api.getApplicationTelemetry(appId, 40);
  const pill = $("tel-freshness-pill");
  if (!tel.latest) {
    pill.textContent = `${tel.name}: No Telemetry Observed`;
    pill.className = "pill pill-muted";
  } else if (tel.fresh) {
    pill.textContent = `${tel.name}: FRESH (<= ${tel.fresh_window_seconds}s)`;
    pill.className = "pill pill-ok";
  } else {
    pill.textContent = `${tel.name}: STALE DATA (> ${tel.fresh_window_seconds}s)`;
    pill.className = "pill pill-danger";
  }

  const lat = tel.latest || {};
  const ag = tel.agent || {};
  const cards = [
    ["Host CPU %", lat.cpu_percent != null ? fmtNum(lat.cpu_percent, "%", 1) : "Not Available", `Process CPU: ${lat.process_cpu_percent != null ? fmtNum(lat.process_cpu_percent, "%", 1) : "N/A"}`],
    ["Host Memory %", lat.memory_percent != null ? fmtNum(lat.memory_percent, "%", 1) : "Not Available", `Process RSS: ${lat.process_memory_mb != null ? fmtNum(lat.process_memory_mb, " MiB", 1) : "N/A"}`],
    ["Process Status", lat.process_status || "Not Available", tel.monitoring_mode],
    ["HTTP Health", lat.health_result ? `${lat.health_result} (${lat.http_status ?? "N/A"})` : "Not Available", "Primary /health probe"],
    ["Latency", lat.latency_ms != null ? fmtNum(lat.latency_ms, " ms", 1) : "Not Available", "Health probe round-trip"],
    ["Error Rate", lat.error_rate != null ? fmtNum(lat.error_rate * 100, "%", 2) : "Not Available", `Req/s: ${lat.requests_per_second != null ? fmtNum(lat.requests_per_second, "/s", 2) : "N/A"}`],
    ["Agent Heartbeat", ag.status || "NONE", fmtDate(ag.last_heartbeat_at)],
    ["Latest Telemetry", fmtDate(tel.latest_observed_at), tel.fresh ? "Fresh observation" : tel.stale ? "Stale observation" : "Awaiting data"],
  ];
  $("tel-kpis").innerHTML = cards
    .map(([l, v, s]) => `<div class="kpi-card"><div class="kpi-label">${esc(l)}</div><div class="kpi-value" style="font-size:16px">${esc(v)}</div><div class="kpi-sub">${esc(s)}</div></div>`)
    .join("");

  $("tel-chart-resources").innerHTML = buildLineChartSvg(tel.samples, [
    { label: "Host CPU %", color: "#38bdf8", fixedMax: 100, get: (p) => p.cpu_percent },
    { label: "Host Memory %", color: "#f59e0b", fixedMax: 100, get: (p) => p.memory_percent },
    { label: "Proc CPU %", color: "#22c55e", fixedMax: 100, get: (p) => p.process_cpu_percent },
  ]);
  $("tel-chart-http").innerHTML = buildLineChartSvg(tel.samples, [
    { label: "Latency ms", color: "#38bdf8", get: (p) => p.latency_ms },
    { label: "Error Rate %", color: "#ef4444", get: (p) => (typeof p.error_rate === "number" ? p.error_rate * 100 : null) },
  ]);

  const logs = tel.logs || [];
  $("tel-logs-body").innerHTML = logs.length
    ? `<table><thead><tr><th>Observed At</th><th>Severity</th><th>Service</th><th>Message (Redacted)</th></tr></thead><tbody>${logs
        .map((l) => `<tr><td>${fmtDate(l.observed_at)}</td><td>${statusBadge(l.severity)}</td><td>${esc(l.service)}</td><td><code>${esc(l.message)}</code></td></tr>`)
        .join("")}</tbody></table>`
    : `<div class="muted">No redacted application logs persisted for this window.</div>`;
}

async function renderIntelligenceView() {
  const appId = activeAppIdOrFirst();
  $("intel-calibrate-btn").disabled = !canWrite() || !appId;

  const [ready, status, tel, incidents] = await Promise.all([
    api.getIntelligenceReady().catch(() => ({ status: "UNAVAILABLE", loaded_components: null })),
    appId ? api.getIntelligenceStatus(appId).catch(() => null) : Promise.resolve(null),
    appId ? api.getApplicationTelemetry(appId, 10).catch(() => null) : Promise.resolve(null),
    appId ? api.listIncidents({ applicationId: appId, limit: 10 }).catch(() => []) : Promise.resolve([]),
  ]);

  const latestAnalyzed = (incidents || []).find((i) => i.analysis) || null;
  const analysis = latestAnalyzed ? latestAnalyzed.analysis || {} : {};
  const svcId = status ? status.service_id : (latestAnalyzed ? latestAnalyzed.service_id : null);
  const svcIntel = svcId && analysis.service_intelligence ? (analysis.service_intelligence[svcId] || {}) : {};
  const m1 = tel && tel.intelligence ? tel.intelligence.anomaly_evaluation : null;
  const m1Trig = svcIntel["1"] || (latestAnalyzed ? latestAnalyzed.anomaly_trigger_result : null);
  const m2 = svcIntel["2"] || null;
  const m3 = svcIntel["3"] || null;
  const m4 = analysis.root_cause_analysis || svcIntel["4"] || null;
  const m5 = analysis.recovery_recommendation || svcIntel["5"] || null;
  const m6 = analysis.uncertainty_assessment || svcIntel["6"] || null;

  const availableFlag = ready.status === "READY";
  const cards = [
    {
      title: "1. Adaptive Hybrid Anomaly Detection V4",
      nature: "Trained ML + Statistical/Health Gate",
      status: (m1 && m1.status) || (status && status.latest_anomaly_status) || "Not Available",
      rows: [
        ["Calibration", status ? `${status.calibration?.status || "CALIBRATION_REQUIRED"} (${status.healthy_samples_available ?? 0}/${status.healthy_samples_required ?? 100})` : "Not Available"],
        ["Is Anomaly / Warning", m1 ? `${String(m1.is_anomaly)} / ${String(m1.is_warning)}` : "Not Available"],
        ["Model Score (ml_score)", m1Trig && m1Trig.ml_score != null ? fmtNum(m1Trig.ml_score, "", 4) : "Not Available (available on incident trigger)"],
        ["Observed At", fmtDate(m1?.observed_at)],
      ],
    },
    {
      title: "2. Intelligent Log Classification V4",
      nature: "Trained TF-IDF + Logistic Classifier",
      status: (m2 && m2.status) || (analysis.failure_category ? "CLASSIFIED" : "Not Available"),
      rows: [
        ["Category", (m2 && m2.category) || analysis.failure_category || "Not Available"],
        ["Probability", m2 && m2.category_probability != null ? fmtNum(m2.category_probability, "", 3) : "Not Available"],
        ["Incident Analyzed", latestAnalyzed ? fmtDate(latestAnalyzed.analyzed_at) : "None yet"],
      ],
    },
    {
      title: "3. Predictive Failure Forecasting V1",
      nature: "Trained Linear Forecaster (24-step history)",
      status: (m3 && m3.status) || (status ? status.forecast : "Not Available"),
      rows: [
        ["History Readiness", status ? status.forecast : "Not Available"],
        ["Predicted Risk Level", (m3 && m3.risk_level) || "Not Available"],
        ["Failure Probability", m3 && m3.failure_probability != null ? fmtNum(m3.failure_probability, "", 3) : "Not Available"],
        ["Expected Failures", m3 && (m3.expected_failures ?? m3.predicted_failures) != null ? fmtNum(m3.expected_failures ?? m3.predicted_failures, "", 2) : "Not Available"],
      ],
    },
    {
      title: "4. Graph-Based Root Cause Analysis V1",
      nature: "Heuristic Graph Reasoning (Not Calibrated Probability)",
      status: (m4 && m4.status) || "Not Available",
      rows: [
        ["Model ID", (m4 && m4.model_id) || "healops_model_4"],
        ["Probable Root Cause", m4 && Array.isArray(m4.root_causes) && m4.root_causes.length ? `${m4.root_causes[0].service_id} (score ${fmtNum(m4.root_causes[0].root_cause_score, "", 2)})` : latestAnalyzed?.service_label || "Not Available"],
        ["Analysis Timestamp", latestAnalyzed ? fmtDate(latestAnalyzed.analyzed_at) : "None yet"],
      ],
    },
    {
      title: "5. Adaptive Recovery Recommendation V1",
      nature: "Heuristic Advisory Only (Zero Execution Authority)",
      status: (m5 && m5.status) || "Not Available",
      rows: [
        ["Recommended Action", analysis.recommended_action || (m5 && m5.recommended_action) || "None"],
        ["Authorized by Model?", "False (Always gated by independent Policy Engine)"],
        ["Version", (m5 && m5.version) || "Not Available"],
      ],
    },
    {
      title: "6. Uncertainty & Abstention Engine V1",
      nature: "Safety Abstention Gate",
      status: (latestAnalyzed && latestAnalyzed.analysis_status) || (m6 && m6.status) || "Not Available",
      rows: [
        ["Should Abstain", m6 && m6.should_abstain !== undefined ? String(m6.should_abstain) : "Not Available"],
        ["Reason", (m6 && (m6.reason || (m6.abstain_reasons || []).join("; "))) || (latestAnalyzed?.analysis_status === "ABSTAIN" ? "Insufficient classified failure evidence" : "Not Available")],
        ["Model Availability", availableFlag ? "READY (6/6 loaded)" : ready.status || "UNAVAILABLE"],
      ],
    },
  ];

  $("intel-six-grid").innerHTML = cards
    .map(
      (c) => `<div class="card">
        <div class="card-head"><h3>${esc(c.title)}</h3>${statusBadge(c.status)}</div>
        <div class="muted" style="font-size:11.5px;margin-bottom:8px">${esc(c.nature)}</div>
        <table><tbody>${c.rows.map(([k, v]) => `<tr><td class="muted">${esc(k)}</td><td>${esc(v)}</td></tr>`).join("")}</tbody></table>
      </div>`
    )
    .join("");
}

async function renderIncidentsView() {
  const statusFilter = $("inc-status-filter").value;
  const rows = await api.listIncidents({ applicationId: state.selectedAppId, status: statusFilter, limit: 50 });
  if (!state.selectedIncidentId && rows.length) {
    state.selectedIncidentId = rows[0].incident_id;
  } else if (state.selectedIncidentId && !rows.some((r) => r.incident_id === state.selectedIncidentId)) {
    state.selectedIncidentId = rows.length ? rows[0].incident_id : "";
  }

  $("inc-table-body").innerHTML = rows.length
    ? `<table><thead><tr><th>Incident</th><th>Status</th><th>Severity</th><th>Analysis</th><th>Recommendation</th><th>Detected</th></tr></thead><tbody>${rows
        .map(
          (i) => `<tr class="${i.incident_id === state.selectedIncidentId ? "selected-row" : ""}">
            <td><button class="btn btn-sm btn-ghost inc-pick-btn" data-inc="${esc(i.incident_id)}"><code>${esc(i.incident_id.slice(0, 10))}</code></button><br/><span class="muted">${esc(i.service_label || i.application_id.slice(0, 8))}</span></td>
            <td>${statusBadge(i.status)}</td>
            <td>${statusBadge(i.severity)}</td>
            <td>${statusBadge(i.analysis_status || "PENDING")}</td>
            <td>${esc(i.analysis?.recommended_action || "None")}</td>
            <td>${fmtDate(i.created_at)}</td>
          </tr>`
        )
        .join("")}</tbody></table>`
    : `<div class="muted">No incidents match the current filters.</div>`;

  document.querySelectorAll(".inc-pick-btn").forEach((b) => {
    b.onclick = () => {
      state.selectedIncidentId = b.dataset.inc;
      renderIncidentsView();
    };
  });

  if (!state.selectedIncidentId) {
    $("inc-detail-body").innerHTML = `<div class="muted">No incident selected.</div>`;
    $("inc-timeline-body").innerHTML = `<div class="muted">No incident selected.</div>`;
    return;
  }

  const [detail, timeline] = await Promise.all([
    api.getIncident(state.selectedIncidentId),
    api.getIncidentTimeline(state.selectedIncidentId),
  ]);

  const abstained = ["ABSTAIN", "ABSTAINED"].includes(detail.analysis_status);
  $("inc-detail-body").innerHTML = `
    <div class="stack">
      <div><strong>Incident ID:</strong> <code>${esc(detail.incident_id)}</code> | <strong>Status:</strong> ${statusBadge(detail.status)} | <strong>Severity:</strong> ${statusBadge(detail.severity)}</div>
      <div><strong>Application:</strong> <code>${esc(detail.application_id)}</code> | <strong>Triggers:</strong> ${esc((detail.triggers || []).join(", ") || "None")}</div>
      <div><strong>Detected:</strong> ${fmtDate(detail.created_at)} | <strong>Resolved:</strong> ${fmtDate(detail.resolved_at)}</div>
      <div><strong>Intelligence:</strong> ${statusBadge(detail.analysis_status || "PENDING")} | <strong>Abstention Enforced:</strong> ${abstained ? statusBadge("ABSTAINED") : "No"} | <strong>Policy Status:</strong> ${detail.policy_status ? statusBadge(detail.policy_status) : "Not Evaluated"}</div>
      <div><strong>Recommendation:</strong> ${esc(detail.analysis?.recommended_action || "None")} | <strong>Category:</strong> ${esc(detail.analysis?.failure_category || "Not Available")}</div>
      <details><summary class="muted" style="cursor:pointer">Inspect Evidence &amp; Verified Checks</summary><pre class="code-box">${esc(JSON.stringify(detail.analysis_inputs || {}, null, 2))}</pre></details>
    </div>
  `;

  const events = timeline.events || [];
  $("inc-timeline-body").innerHTML = events.length
    ? `<div class="timeline-list">${events
        .map(
          (ev) => `<div class="timeline-item">
            <div class="timeline-head">
              <div>${statusBadge(ev.stage)} <strong>${esc(ev.actor_type)}</strong> <code>${esc(ev.actor_id)}</code></div>
              <div class="muted">${fmtDate(ev.timestamp)}</div>
            </div>
            <div>${esc(ev.summary)} ${ev.outcome ? statusBadge(ev.outcome) : ""}</div>
          </div>`
        )
        .join("")}</div>`
    : `<div class="muted">No timeline events recorded yet.</div>`;
}

async function renderRecoveryView() {
  const [actionsInfo, incidents, jobs, attempts, approvals, verifs, audit] = await Promise.all([
    api.getSupportedActions(),
    api.listIncidents({ applicationId: state.selectedAppId, limit: 50 }),
    api.listJobs(state.selectedAppId),
    api.listAttempts(state.selectedAppId),
    api.listApprovals(state.selectedAppId),
    api.listVerifications(state.selectedAppId),
    api.listAudit(state.selectedAppId),
  ]);

  const actions = Array.isArray(actionsInfo.supported_actions)
    ? actionsInfo.supported_actions.map((item) => item.action).filter(Boolean)
    : Object.keys(actionsInfo.actions || {});
  state.supportedActions = actions;
  $("manual-action-select").innerHTML = actions.map((a) => `<option value="${esc(a)}">${esc(a)}</option>`).join("");
  const openOrRecent = incidents.slice().sort((a, b) => (a.status === "OPEN" ? -1 : 1));
  $("manual-incident-select").innerHTML = openOrRecent.length
    ? openOrRecent.map((i) => `<option value="${esc(i.incident_id)}">${esc(i.status)} | ${esc(i.service_label || i.application_id.slice(0, 8))} | ${esc(i.incident_id.slice(0, 10))}</option>`).join("")
    : `<option value="">No incidents available</option>`;

  $("rec-approvals-body").innerHTML = approvals.length
    ? `<table><thead><tr><th>Action</th><th>Status</th><th>Incident</th><th>Expires</th><th>Actions</th></tr></thead><tbody>${approvals
        .map(
          (ap) => `<tr>
            <td><strong>${esc(ap.action)}</strong><br/><span class="muted">Mode: ${esc(ap.trigger_mode)}</span></td>
            <td>${statusBadge(ap.status)}</td>
            <td><code>${esc(ap.incident_id.slice(0, 10))}</code></td>
            <td>${fmtDate(ap.expires_at)}</td>
            <td class="actions-row">${
              ap.status === "PENDING" && canWrite()
                ? `<button class="btn btn-sm btn-success ap-approve-btn" data-apid="${esc(ap.approval_id)}" data-act="${esc(ap.action)}">Approve</button>
                   <button class="btn btn-sm btn-danger ap-reject-btn" data-apid="${esc(ap.approval_id)}" data-act="${esc(ap.action)}">Reject</button>`
                : `<span class="muted">${esc(ap.decided_by_username || ap.status)}</span>`
            }</td>
          </tr>`
        )
        .join("")}</tbody></table>`
    : `<div class="muted">No recovery approvals recorded.</div>`;

  document.querySelectorAll(".ap-approve-btn").forEach((b) => {
    b.onclick = async () => {
      const res = await openConfirmModal({
        title: "Confirm Human Approval",
        message: `Authorize pending action ${b.dataset.act} (approval ${b.dataset.apid})? Backend will recheck safety preconditions before dispatch.`,
        requireReason: true,
        defaultReason: "Approved via developer operations console",
      });
      if (!res) return;
      try {
        await api.approveRecovery(b.dataset.apid, res.reason);
        showInfo(`Approval ${b.dataset.apid} granted.`);
        await refreshCurrentView();
      } catch (err) {
        showError(err.message);
      }
    };
  });

  document.querySelectorAll(".ap-reject-btn").forEach((b) => {
    b.onclick = async () => {
      const res = await openConfirmModal({
        title: "Reject Recovery Request",
        message: `Reject pending action ${b.dataset.act} (approval ${b.dataset.apid})?`,
        requireReason: true,
        defaultReason: "Rejected via developer operations console",
      });
      if (!res) return;
      try {
        await api.rejectRecovery(b.dataset.apid, res.reason);
        showInfo(`Approval ${b.dataset.apid} rejected.`);
        await refreshCurrentView();
      } catch (err) {
        showError(err.message);
      }
    };
  });

  const bodyEl = $("rec-tab-body");
  if (state.recTab === "jobs") {
    bodyEl.innerHTML = jobs.length
      ? `<table><thead><tr><th>Job</th><th>Trigger</th><th>Action</th><th>Executor</th><th>Status</th><th>Created</th><th>Control</th></tr></thead><tbody>${jobs
          .map(
            (j) => `<tr>
              <td><code>${esc(j.job_id.slice(0, 10))}</code></td>
              <td>${statusBadge(j.trigger_mode)}</td>
              <td><strong>${esc(j.action)}</strong></td>
              <td>${esc(j.executor)}</td>
              <td>${statusBadge(j.status)}</td>
              <td>${fmtDate(j.created_at)}</td>
              <td>${
                ["PENDING_APPROVAL", "QUEUED", "DISPATCHED"].includes(j.status) && canWrite()
                  ? `<button class="btn btn-sm btn-danger job-cancel-btn" data-job="${esc(j.job_id)}">Cancel</button>`
                  : `<span class="muted">${esc(j.cancellation_reason || "-")}</span>`
              }</td>
            </tr>`
          )
          .join("")}</tbody></table>`
      : `<div class="muted">No recovery jobs recorded.</div>`;

    document.querySelectorAll(".job-cancel-btn").forEach((b) => {
      b.onclick = async () => {
        const res = await openConfirmModal({
          title: "Cancel Recovery Job",
          message: `Cancel queued/pending job ${b.dataset.job}?`,
          requireReason: true,
          defaultReason: "Cancelled by operator",
        });
        if (!res) return;
        try {
          await api.cancelJob(b.dataset.job, res.reason);
          showInfo(`Job ${b.dataset.job} cancelled.`);
          await refreshCurrentView();
        } catch (err) {
          showError(err.message);
        }
      };
    });
  } else if (state.recTab === "attempts") {
    bodyEl.innerHTML = attempts.length
      ? `<table><thead><tr><th>Attempt</th><th>Trigger</th><th>Action</th><th>Execution</th><th>Verification</th><th>Outcome</th><th>Failure / Error</th><th>Duration</th></tr></thead><tbody>${attempts
          .map(
            (a) => `<tr>
              <td><code>${esc(a.attempt_id.slice(0, 10))}</code> (#${esc(a.attempt_number)})</td>
              <td>${statusBadge(a.trigger_mode)}</td>
              <td>${esc(a.action)}</td>
              <td>${statusBadge(a.execution_status)}</td>
              <td>${statusBadge(a.verification_status)}</td>
              <td>${statusBadge(a.outcome)}</td>
              <td>${esc(a.error_message || a.error_code || (a.policy_decision?.reasons?.[0]?.code) || "-")}</td>
              <td>${a.duration_seconds != null ? fmtNum(a.duration_seconds, "s", 2) : "N/A"}</td>
            </tr>`
          )
          .join("")}</tbody></table>`
      : `<div class="muted">No recovery attempts recorded.</div>`;
  } else if (state.recTab === "verifications") {
    bodyEl.innerHTML = verifs.length
      ? `<table><thead><tr><th>Verification</th><th>Attempt</th><th>Status</th><th>Healthy Probes</th><th>Reason</th><th>Started</th></tr></thead><tbody>${verifs
          .map(
            (v) => `<tr>
              <td><code>${esc(v.verification_id.slice(0, 10))}</code></td>
              <td><code>${esc(v.attempt_id.slice(0, 10))}</code></td>
              <td>${statusBadge(v.status)}</td>
              <td>${esc(v.observed_consecutive_healthy)} / ${esc(v.required_consecutive_healthy)}</td>
              <td>${esc(v.reason)}</td>
              <td>${fmtDate(v.started_at)}</td>
            </tr>`
          )
          .join("")}</tbody></table>`
      : `<div class="muted">No recovery verifications recorded.</div>`;
  } else {
    bodyEl.innerHTML = audit.length
      ? `<table><thead><tr><th>Time</th><th>Event</th><th>Actor</th><th>Action</th><th>Outcome</th><th>Reason</th></tr></thead><tbody>${audit
          .map(
            (e) => `<tr>
              <td>${fmtDate(e.occurred_at)}</td>
              <td>${statusBadge(e.event_type)}</td>
              <td>${esc(e.actor_type)}: <code>${esc(e.actor_id.slice(0, 10))}</code></td>
              <td>${esc(e.action || "-")}</td>
              <td>${statusBadge(e.outcome)}</td>
              <td>${esc(e.reason)}</td>
            </tr>`
          )
          .join("")}</tbody></table>`
      : `<div class="muted">No audit events recorded.</div>`;
  }
}

async function renderAnalyticsView() {
  const days = $("analytics-days-select").value;
  const a = await api.getAnalytics({ applicationId: state.selectedAppId, days });
  const ratePct = a.recovery_success_rate != null ? `${(a.recovery_success_rate * 100).toFixed(1)}%` : "Not Available";
  const kpis = [
    ["Detected Incidents", a.total_detected_incidents, `Open: ${a.open_incidents} | Resolved: ${a.resolved_incidents}`],
    ["Automatic Recoveries", a.automatic_recovery_count, `Rollback: ${a.rollback_recovery_count}`],
    ["Manual Recoveries", a.manual_recovery_count, `Total attempts: ${a.total_recovery_attempts}`],
    ["Success Rate", ratePct, `Completed: ${a.completed_recovery_attempts}`],
    ["Succeeded / Failed", `${a.recovery_success_count} / ${a.recovery_failure_count}`, `Pending: ${a.recovery_pending_count}`],
    ["MTTD", a.mttd_seconds != null ? fmtNum(a.mttd_seconds, " s", 1) : "Not Available", `Samples: ${a.mttd_sample_count}`],
    ["MTTR", a.mttr_seconds != null ? fmtNum(a.mttr_seconds, " s", 1) : "Not Available", `Samples: ${a.mttr_sample_count}`],
    ["Avg Recovery Duration", a.average_recovery_duration_seconds != null ? fmtNum(a.average_recovery_duration_seconds, " s", 2) : "Not Available", `Samples: ${a.duration_sample_count}`],
    ["ML Abstentions", a.abstention_count, "Preserved safety stops"],
  ];
  $("analytics-kpis").innerHTML = kpis
    .map(([l, v, s]) => `<div class="kpi-card"><div class="kpi-label">${esc(l)}</div><div class="kpi-value" style="font-size:18px">${esc(v)}</div><div class="kpi-sub">${esc(s)}</div></div>`)
    .join("");

  $("analytics-trends-body").innerHTML = (a.incident_trends || []).length
    ? `<table><thead><tr><th>Date (UTC)</th><th>Detected</th><th>Resolved</th><th>Abstained</th><th>Open</th></tr></thead><tbody>${a.incident_trends
        .map((t) => `<tr><td>${esc(t.date)}</td><td>${esc(t.detected)}</td><td>${esc(t.resolved)}</td><td>${esc(t.abstained)}</td><td>${esc(t.open)}</td></tr>`)
        .join("")}</tbody></table>`
    : `<div class="muted">No incident history in selected window.</div>`;

  $("analytics-actions-body").innerHTML = (a.recovery_action_distribution || []).length
    ? `<table><thead><tr><th>Action</th><th>Total</th><th>Auto</th><th>Manual</th><th>Succeeded</th><th>Failed</th></tr></thead><tbody>${a.recovery_action_distribution
        .map((d) => `<tr><td><strong>${esc(d.action)}</strong></td><td>${esc(d.total)}</td><td>${esc(d.automatic)}</td><td>${esc(d.manual)}</td><td>${esc(d.succeeded)}</td><td>${esc(d.failed)}</td></tr>`)
        .join("")}</tbody></table>`
    : `<div class="muted">No recovery attempts recorded yet.</div>`;

  const defs = a.definitions || {};
  $("analytics-defs-body").innerHTML = `<table><tbody>${Object.entries(defs)
    .map(([k, v]) => `<tr><td><code>${esc(k)}</code></td><td class="muted">${esc(v)}</td></tr>`)
    .join("")}</tbody></table>`;
}

async function renderAlertsView() {
  const alertType = $("alert-type-filter").value;
  const unreadOnly = $("alert-unread-only").checked;
  const [summary, alerts] = await Promise.all([
    api.getAlertsSummary(state.selectedAppId),
    api.listAlerts({ applicationId: state.selectedAppId, alertType, unreadOnly }),
  ]);

  $("alerts-summary-kpis").innerHTML = [
    ["Total Alerts", summary.total, "Persistent deduplicated alerts"],
    ["Unread", summary.unread, "Awaiting operator review"],
    ["Critical / High", `${(summary.by_severity?.CRITICAL || 0)} / ${(summary.by_severity?.HIGH || 0)}`, "High-urgency signals"],
    ["Warning / Info", `${(summary.by_severity?.WARNING || 0)} / ${(summary.by_severity?.INFO || 0)}`, "Operational updates"],
  ]
    .map(([l, v, s]) => `<div class="kpi-card"><div class="kpi-label">${esc(l)}</div><div class="kpi-value">${esc(v)}</div><div class="kpi-sub">${esc(s)}</div></div>`)
    .join("");

  $("alerts-table-body").innerHTML = alerts.length
    ? `<table><thead><tr><th>Time</th><th>Severity</th><th>Type</th><th>Message</th><th>Status</th><th>Action</th></tr></thead><tbody>${alerts
        .map(
          (al) => `<tr>
            <td>${fmtDate(al.created_at)}</td>
            <td>${statusBadge(al.severity)}</td>
            <td><code>${esc(al.alert_type)}</code></td>
            <td><strong>${esc(al.title)}</strong><br/><span class="muted">${esc(al.message)}</span></td>
            <td>${al.read ? `<span class="muted">Read by ${esc(al.read_by_username || "user")}</span>` : statusBadge("ACTIVE")}</td>
            <td>${
              !al.read && canWrite()
                ? `<button class="btn btn-sm alert-read-btn" data-aid="${esc(al.alert_id)}">Mark Read</button>`
                : "-"
            }</td>
          </tr>`
        )
        .join("")}</tbody></table>`
    : `<div class="muted">No alerts match the current filter.</div>`;

  document.querySelectorAll(".alert-read-btn").forEach((b) => {
    b.onclick = async () => {
      try {
        await api.markAlertRead(b.dataset.aid);
        await refreshCurrentView();
      } catch (err) {
        showError(err.message);
      }
    };
  });
}

function renderReportsView() {
  const reports = [
    ["application_health", "Application Health Report", "Health status, agent connectivity, calibration readiness, and active incident mapping."],
    ["incidents", "Incident History Report", "Detected incidents, triggers, intelligence outcomes, recommendations, and resolution timestamps."],
    ["recovery_history", "Recovery History Report", "Job actions, trigger modes (Auto/Manual), execution outcomes, verification states, and errors."],
    ["recovery_analytics", "Recovery Analytics Report", "Calculated incident counts, success rate, MTTD, MTTR, and abstention metrics."],
  ];
  $("reports-grid").innerHTML = reports
    .map(
      ([type, title, desc]) => `<div class="card">
        <div class="card-head"><h3>${esc(title)}</h3></div>
        <p class="muted">${esc(desc)}</p>
        <div class="actions-row">
          <button class="btn btn-primary btn-sm export-btn" data-type="${esc(type)}" data-fmt="json">Download JSON</button>
          <button class="btn btn-sm export-btn" data-type="${esc(type)}" data-fmt="csv">Download CSV</button>
        </div>
      </div>`
    )
    .join("");

  document.querySelectorAll(".export-btn").forEach((b) => {
    b.onclick = async () => {
      try {
        const { text, filename } = await api.downloadExport({
          reportType: b.dataset.type,
          format: b.dataset.fmt,
          applicationId: state.selectedAppId,
        });
        if (b.dataset.fmt === "json") {
          try {
            $("report-preview-box").textContent = JSON.stringify(JSON.parse(text), null, 2);
          } catch {
            $("report-preview-box").textContent = text;
          }
        }
        const blob = new Blob([text], { type: b.dataset.fmt === "csv" ? "text/csv;charset=utf-8" : "application/json" });
        const link = document.createElement("a");
        link.href = URL.createObjectURL(blob);
        link.download = filename;
        document.body.appendChild(link);
        link.click();
        link.remove();
        setTimeout(() => URL.revokeObjectURL(link.href), 1000);
        showInfo(`Exported ${filename}`);
      } catch (err) {
        showError(err.message);
      }
    };
  });
}

async function refreshCurrentView() {
  if (!state.user || state.refreshBusy) return;
  state.refreshBusy = true;
  try {
    const ok = await refreshGlobalIndicators();
    if (!ok) return;
    showError("");

    const apps = await api.listApplications();
    populateAppSelectors(apps);
    applyRoleControls();

    if (state.view === "dashboard") {
      renderDashboard(await api.getDashboard(state.selectedAppId));
    } else if (state.view === "applications") {
      await renderApplicationsView(apps);
    } else if (state.view === "telemetry") {
      await renderTelemetryView();
    } else if (state.view === "intelligence") {
      await renderIntelligenceView();
    } else if (state.view === "incidents") {
      await renderIncidentsView();
    } else if (state.view === "recovery") {
      await renderRecoveryView();
    } else if (state.view === "analytics") {
      await renderAnalyticsView();
    } else if (state.view === "alerts") {
      await renderAlertsView();
    } else if (state.view === "reports") {
      renderReportsView();
    }
  } catch (err) {
    showError(err.message);
  } finally {
    state.refreshBusy = false;
  }
}

function wireEvents() {
  api.onUnauthorized = handleUnauthorized;

  $("menu-toggle").onclick = () => $("sidebar").classList.toggle("open");

  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.onclick = () => switchView(btn.dataset.view);
  });

  $("backend-apply-btn").onclick = async () => {
    api.setBackendUrl($("backend-url-input").value);
    showInfo(`Backend target set to ${api.backendUrl}`);
    if (state.user) {
      await refreshCurrentView();
    } else {
      const ok = await checkBackendConnection();
      if (ok) showError("");
    }
  };

  $("global-app-select").onchange = (e) => {
    state.selectedAppId = e.target.value;
    refreshCurrentView();
  };

  $("auto-refresh-select").onchange = resetAutoRefresh;
  $("refresh-now-btn").onclick = () => {
    if (state.user) refreshCurrentView();
    else checkBackendConnection();
  };

  $("logout-btn").onclick = () => {
    api.clearToken();
    state.user = null;
    stopAutoRefresh();
    updateUserUI();
    showInfo("Signed out cleanly. In-memory token cleared.");
  };

  $("login-form").onsubmit = async (e) => {
    e.preventDefault();
    showError("");
    const btn = $("login-submit-btn");
    btn.disabled = true;
    $("login-status-text").textContent = "Authenticating...";
    try {
      api.setBackendUrl($("backend-url-input").value);
      const tokenResp = await api.login($("login-username").value.trim(), $("login-password").value);
      api.setToken(tokenResp.access_token);
      state.user = await api.getMe();
      $("login-password").value = "";
      $("login-status-text").textContent = "";
      updateUserUI();
      resetAutoRefresh();
      await refreshCurrentView();
    } catch (err) {
      api.clearToken();
      $("login-status-text").textContent = "";
      showError(err.message);
    } finally {
      btn.disabled = false;
    }
  };

  $("app-register-form").onsubmit = async (e) => {
    e.preventDefault();
    const form = e.target;
    const mode = form.monitoring_mode.value;
    const body = {
      name: form.name.value.trim(),
      base_url: form.base_url.value.trim(),
      health_check_path: form.health_check_path.value.trim(),
      monitoring_mode: mode,
      agent_id: mode === "MANAGED" ? form.agent_id.value.trim() || null : null,
      monitoring_interval_seconds: Number(form.monitoring_interval_seconds.value || 10),
      technology: form.technology.value.trim(),
      sandbox: Boolean(form.sandbox.checked),
      recovery_permissions: { actions: [] },
    };
    try {
      const created = await api.registerApplication(body);
      state.selectedAppId = created.application_id;
      showInfo(`Registered application "${created.name}" (${created.application_id}).`);
      form.reset();
      await refreshCurrentView();
    } catch (err) {
      showError(err.message);
    }
  };

  $("intel-calibrate-btn").onclick = async () => {
    const appId = activeAppIdOrFirst();
    if (!appId) return;
    try {
      const res = await api.calibrateApplication(appId);
      showInfo(`Calibration response: ${res.status} (${res.healthy_samples ?? 0} healthy samples)`);
      await refreshCurrentView();
    } catch (err) {
      showError(err.message);
    }
  };

  $("inc-status-filter").onchange = () => renderIncidentsView();

  document.querySelectorAll("#rec-tabs .tab").forEach((tab) => {
    tab.onclick = () => {
      state.recTab = tab.dataset.rectab;
      document.querySelectorAll("#rec-tabs .tab").forEach((t) => t.classList.toggle("active", t === tab));
      renderRecoveryView();
    };
  });

  $("manual-recovery-form").onsubmit = async (e) => {
    e.preventDefault();
    const incId = $("manual-incident-select").value;
    const action = $("manual-action-select").value;
    const reason = e.target.reason.value.trim();
    if (!incId) {
      showError("Select a target incident before requesting manual recovery.");
      return;
    }
    const conf = await openConfirmModal({
      title: "Confirm Manual Recovery Dispatch",
      message: `Submit explicit MANUAL ${action} request for incident ${incId}? Reason: "${reason}"`,
    });
    if (!conf) return;
    try {
      const out = await api.requestManualRecovery({ incident_id: incId, action, reason, parameters: {} });
      const status = out.job ? out.job.status : out.decision || "RECORDED";
      showInfo(`Manual recovery processed (${status}).`);
      e.target.reason.value = "";
      await refreshCurrentView();
    } catch (err) {
      showError(err.message);
    }
  };

  $("estop-activate-btn").onclick = async () => {
    const scopeLabel = state.selectedAppId ? `application ${state.selectedAppId}` : "ALL applications (GLOBAL)";
    const res = await openConfirmModal({
      title: "Activate Emergency Stop",
      message: `Halt automatic/queued recovery dispatches for ${scopeLabel}? Monitoring & incident detection continue.`,
      requireReason: true,
      defaultReason: "Operator emergency stop test",
    });
    if (!res) return;
    try {
      await api.activateEmergencyStop(res.reason, state.selectedAppId || null);
      showInfo(`Emergency stop activated (${scopeLabel}).`);
      await refreshCurrentView();
    } catch (err) {
      showError(err.message);
    }
  };

  $("estop-resume-btn").onclick = async () => {
    const scopeLabel = state.selectedAppId ? `application ${state.selectedAppId}` : "ALL applications (GLOBAL)";
    const res = await openConfirmModal({
      title: "Resume Recovery Operations (Admin)",
      message: `Clear emergency stop for ${scopeLabel}?`,
      requireReason: true,
      defaultReason: "Operator resumed normal recovery operations",
    });
    if (!res) return;
    try {
      await api.resumeEmergencyStop(res.reason, state.selectedAppId || null);
      showInfo(`Emergency stop resumed (${scopeLabel}).`);
      await refreshCurrentView();
    } catch (err) {
      showError(err.message);
    }
  };

  $("analytics-days-select").onchange = () => renderAnalyticsView();
  $("alert-type-filter").onchange = () => renderAlertsView();
  $("alert-unread-only").onchange = () => renderAlertsView();

  $("alerts-read-all-btn").onclick = async () => {
    try {
      const out = await api.markAllAlertsRead(state.selectedAppId);
      showInfo(`Marked ${out.marked_read} alert(s) as read.`);
      await refreshCurrentView();
    } catch (err) {
      showError(err.message);
    }
  };
}

async function init() {
  wireEvents();
  await api.detectProxy();
  $("backend-url-input").value = api.backendUrl;
  updateUserUI();
  await checkBackendConnection();
}

init();
