/**
 * Bounded HTTP API client for HealOps AI Developer Testing Console.
 * Tokens remain strictly in memory (never written to localStorage/sessionStorage).
 */

const DEFAULT_BACKEND_URL = "https://healops-ai-rr05.onrender.com";
const REQUEST_TIMEOUT_MS = 12000;
const LONG_TIMEOUT_MS = 45000;

export class ApiClient {
  constructor() {
    this.backendUrl = DEFAULT_BACKEND_URL;
    this.token = null;
    this.proxyAvailable = false;
    this.onUnauthorized = null;
  }

  setBackendUrl(url) {
    this.backendUrl = String(url || DEFAULT_BACKEND_URL).trim().replace(/\/+$/, "");
  }

  setToken(token) {
    this.token = token || null;
  }

  clearToken() {
    this.token = null;
  }

  async detectProxy() {
    if (
      !window.location.protocol.startsWith("http") ||
      !["127.0.0.1", "localhost", "::1"].includes(window.location.hostname)
    ) {
      this.proxyAvailable = false;
      return false;
    }
    try {
      const res = await this._rawFetch("/_console/info", { method: "GET" }, 2000);
      const ct = res.headers.get("content-type") || "";
      if (res.ok && ct.includes("application/json")) {
        const info = await res.json();
        this.proxyAvailable = Boolean(info && info.proxy_available);
        if (info && info.default_backend) {
          this.backendUrl = info.default_backend;
        }
        return this.proxyAvailable;
      }
    } catch {
      this.proxyAvailable = false;
    }
    return false;
  }

  _buildUrl(path) {
    const cleanPath = path.startsWith("/") ? path : `/${path}`;
    if (this.proxyAvailable && this._isLocalOrigin(this.backendUrl)) {
      return { url: `/_proxy${cleanPath}`, proxied: true };
    }
    return { url: `${this.backendUrl}${cleanPath}`, proxied: false };
  }

  _isLocalOrigin(origin) {
    try {
      const parsed = new URL(origin);
      return ["127.0.0.1", "localhost", "::1"].includes(parsed.hostname);
    } catch {
      return false;
    }
  }

  async _rawFetch(url, options, timeoutMs) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
      return await fetch(url, { ...options, signal: controller.signal, cache: "no-store" });
    } finally {
      clearTimeout(timer);
    }
  }

  async request(path, { method = "GET", body = null, query = null, auth = true, timeoutMs = REQUEST_TIMEOUT_MS, raw = false } = {}) {
    let fullPath = path;
    if (query) {
      const params = new URLSearchParams();
      for (const [k, v] of Object.entries(query)) {
        if (v !== undefined && v !== null && v !== "") {
          params.set(k, String(v));
        }
      }
      const qs = params.toString();
      if (qs) fullPath += (fullPath.includes("?") ? "&" : "?") + qs;
    }

    const { url, proxied } = this._buildUrl(fullPath);
    const headers = { Accept: "application/json" };
    if (proxied) {
      headers["X-HealOps-Target"] = this.backendUrl;
    }
    if (auth && this.token) {
      headers["Authorization"] = `Bearer ${this.token}`;
    }
    let payload = undefined;
    if (body !== null) {
      headers["Content-Type"] = "application/json";
      payload = JSON.stringify(body);
    }

    let response;
    try {
      response = await this._rawFetch(url, { method, headers, body: payload }, timeoutMs);
    } catch (err) {
      if (err && err.name === "AbortError") {
        throw new Error(`Request timed out after ${timeoutMs}ms (${path})`);
      }
      throw new Error(`Backend unreachable at ${this.backendUrl}`);
    }

    if (response.status === 401 && auth && typeof this.onUnauthorized === "function") {
      this.onUnauthorized();
    }

    if (raw) {
      if (!response.ok) {
        let msg = `HTTP ${response.status}`;
        try {
          const parsed = await response.json();
          msg = (parsed.error && parsed.error.message) || msg;
        } catch {
          // ignore parse failure
        }
        throw new Error(msg);
      }
      return response;
    }

    if (response.status === 204) {
      return null;
    }

    let data = null;
    try {
      data = await response.json();
    } catch {
      if (!response.ok) {
        throw new Error(`Backend returned HTTP ${response.status}`);
      }
      throw new Error("Invalid JSON response from backend");
    }

    if (!response.ok) {
      const errCode = data && data.error && data.error.code ? `${data.error.code}: ` : "";
      const errMsg = data && data.error && data.error.message ? data.error.message : `HTTP ${response.status}`;
      const error = new Error(`${errCode}${errMsg}`);
      error.status = response.status;
      error.code = data && data.error ? data.error.code : null;
      throw error;
    }

    return data && "data" in data ? data.data : data;
  }

  checkReady() {
    return this.request("/health/ready", { auth: false, timeoutMs: LONG_TIMEOUT_MS });
  }

  login(username, password) {
    return this.request("/api/v1/auth/token", {
      method: "POST",
      auth: false,
      timeoutMs: LONG_TIMEOUT_MS,
      body: { username, password },
    });
  }

  getMe() {
    return this.request("/api/v1/auth/me");
  }

  getDashboard(applicationId = "") {
    return this.request("/api/v1/dashboard", { query: { application_id: applicationId } });
  }

  listApplications() {
    return this.request("/api/v1/applications", { query: { limit: 100 } });
  }

  registerApplication(payload) {
    return this.request("/api/v1/applications", { method: "POST", body: payload });
  }

  updateApplication(appId, payload) {
    return this.request(`/api/v1/applications/${appId}`, { method: "PUT", body: payload });
  }

  deleteApplication(appId) {
    return this.request(`/api/v1/applications/${appId}`, { method: "DELETE" });
  }

  probeExternal(appId) {
    return this.request(`/api/v1/applications/${appId}/probe`, { method: "POST", timeoutMs: LONG_TIMEOUT_MS });
  }

  getApplicationTelemetry(appId, limit = 40) {
    return this.request(`/api/v1/applications/${appId}/telemetry`, { query: { limit } });
  }

  getAgentStatus(agentId) {
    return this.request(`/api/v1/agents/${agentId}`);
  }

  getIntelligenceReady() {
    return this.request("/api/v1/intelligence/ready");
  }

  getIntelligenceStatus(appId) {
    return this.request(`/api/v1/intelligence/${appId}/status`);
  }

  calibrateApplication(appId) {
    return this.request(`/api/v1/intelligence/${appId}/calibrate`, {
      method: "POST",
      timeoutMs: LONG_TIMEOUT_MS,
    });
  }

  listIncidents({ applicationId = "", status = "", limit = 50 } = {}) {
    return this.request("/api/v1/incidents", {
      query: { application_id: applicationId, status, limit },
    });
  }

  getIncident(incidentId) {
    return this.request(`/api/v1/incidents/${incidentId}`);
  }

  getIncidentTimeline(incidentId) {
    return this.request(`/api/v1/incidents/${incidentId}/timeline`);
  }

  getIncidentRecovery(incidentId) {
    return this.request(`/api/v1/incidents/${incidentId}/recovery`);
  }

  getSupportedActions() {
    return this.request("/api/v1/recovery/actions");
  }

  getPolicy(appId) {
    return this.request(`/api/v1/recovery/policies/${appId}`);
  }

  updatePolicy(appId, body) {
    return this.request(`/api/v1/recovery/policies/${appId}`, { method: "PUT", body });
  }

  listJobs(appId = "") {
    return this.request("/api/v1/recovery/jobs", { query: { application_id: appId, limit: 50 } });
  }

  cancelJob(jobId, reason) {
    return this.request(`/api/v1/recovery/jobs/${jobId}/cancel`, { method: "POST", body: { reason } });
  }

  listAttempts(appId = "") {
    return this.request("/api/v1/recovery/attempts", { query: { application_id: appId, limit: 50 } });
  }

  listApprovals(appId = "") {
    return this.request("/api/v1/recovery/approvals", { query: { application_id: appId, limit: 50 } });
  }

  approveRecovery(approvalId, reason) {
    return this.request(`/api/v1/recovery/approvals/${approvalId}/approve`, { method: "POST", body: { reason } });
  }

  rejectRecovery(approvalId, reason) {
    return this.request(`/api/v1/recovery/approvals/${approvalId}/reject`, { method: "POST", body: { reason } });
  }

  requestManualRecovery(body) {
    return this.request("/api/v1/recovery/manual", { method: "POST", body });
  }

  listVerifications(appId = "") {
    return this.request("/api/v1/recovery/verifications", { query: { application_id: appId, limit: 50 } });
  }

  getEmergencyStop(appId = "") {
    return this.request("/api/v1/recovery/emergency-stop", { query: { application_id: appId || undefined } });
  }

  activateEmergencyStop(reason, applicationId = null) {
    return this.request("/api/v1/recovery/emergency-stop", {
      method: "POST",
      body: { reason, application_id: applicationId || null },
    });
  }

  resumeEmergencyStop(reason, applicationId = null) {
    return this.request("/api/v1/recovery/emergency-stop/resume", {
      method: "POST",
      body: { reason, application_id: applicationId || null },
    });
  }

  listAudit(appId = "") {
    return this.request("/api/v1/recovery/audit", { query: { application_id: appId, limit: 50 } });
  }

  getAnalytics({ applicationId = "", days = "" } = {}) {
    return this.request("/api/v1/analytics/recovery", { query: { application_id: applicationId, days } });
  }

  listAlerts({ applicationId = "", alertType = "", unreadOnly = false } = {}) {
    return this.request("/api/v1/alerts", {
      query: { application_id: applicationId, alert_type: alertType, unread_only: unreadOnly ? "true" : undefined },
    });
  }

  getAlertsSummary(applicationId = "") {
    return this.request("/api/v1/alerts/summary", { query: { application_id: applicationId } });
  }

  markAlertRead(alertId) {
    return this.request(`/api/v1/alerts/${alertId}/read`, { method: "POST" });
  }

  markAllAlertsRead(applicationId = "") {
    return this.request("/api/v1/alerts/read-all", {
      method: "POST",
      query: { application_id: applicationId || undefined },
    });
  }

  async downloadExport({ reportType, format, applicationId = "", days = "" }) {
    const res = await this.request("/api/v1/reports/export", {
      query: { report_type: reportType, format, application_id: applicationId, days },
      timeoutMs: LONG_TIMEOUT_MS,
      raw: true,
    });
    const text = await res.text();
    const filename = `healops-${reportType}.${format}`;
    return { text, filename };
  }
}
