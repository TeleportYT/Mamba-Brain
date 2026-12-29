// Typed client for the Mamba Brain backend.
// "" (the production build) = same origin through the TLS proxy; dev falls back to the local API.
export const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export type Severity = "critical" | "major" | "minor" | "warning" | "info";

export type Role = "viewer" | "engineer" | "admin";
export interface User { username: string; display_name: string; role: Role; scope?: string; groups?: string[] }
export interface AccessLevel { role: Role; label: string; summary: string; can: string[] }
export type AccessKind = "group" | "user";
export interface AccessRule { id: number | null; kind: AccessKind; group: string; label: string; role: Role; source: "config" | "page"; note: string; created_by: string; created_at: string | null }
export interface AccessToken { id: number; ref: string; username: string; role: string; issued_at: string; expires_at: string; last_used_at: string | null; revoked_at: string | null; revoked_by: string; state: "active" | "expired" | "revoked" }
export interface AccessUser { username: string; display_name: string; role: Role; groups: string[]; last_login: string | null; logins: number }
export interface AccessEvent { at: string; actor: string; action: string; target: string; detail: { role?: string; groups?: string[]; reason?: string; group?: string; kind?: AccessKind; label?: string } }
/** One group or person found in AD. */
export interface DirectoryHit {
  kind: AccessKind; name: string; account: string; dn: string; place: string; object_id: string; description: string;
  mail?: string; disabled?: boolean; unusable?: boolean;
}
export interface NewAccessRule { kind: AccessKind; group: string; role: Role; note: string; label?: string; object_id?: string }
export interface AccessOverview {
  me: User; levels: AccessLevel[]; rules: AccessRule[];
  directory: { mode: "demo" | "ad"; host: string; base_dn: string; session_hours: number; finder?: "demo" | "off" | "account" | "password" };
  my_tokens: AccessToken[]; users?: AccessUser[]; tokens?: AccessToken[]; events?: AccessEvent[];
}
export type SiteKind = "apic" | "avi";
export type TlsMode = "ca" | "pin" | "off";
export interface CertInfo { subject: string; issuer: string; self_signed: boolean; not_after: string; sha256: string; dns_names: string[]; error?: string }
export interface SiteTestStep { step: string; ok: boolean; detail: string; ms: number }
export interface SiteTest { ok: boolean; status: "pass" | "warn" | "fail"; steps: SiteTestStep[]; at: string; cert?: CertInfo | null }
export interface SiteLogin { set: boolean; path: string; username: string; from: "page" | "bao-put" | "shared" | "demo" | "" }
export interface SiteRow {
  id: number; kind: SiteKind; name: string; url: string; enabled: boolean; tls_mode: TlsMode;
  options: Record<string, string>; note: string; source: "env" | "page"; created_by: string; created_at: string | null;
  updated_by: string; updated_at: string | null; last_test: SiteTest | null; cert: CertInfo | null; credentials: SiteLogin | null;
}
export type SourceKind = "smb" | "folder" | "confluence";
export interface SourceCheck {
  ok: boolean; status: "ok" | "warn" | "fail"; files: number; truncated?: boolean; error?: string; at: string;
  by_folder: { folder: string; files: number }[]; by_type: Record<string, number>; sample?: string[]; unreadable_folders?: number;
}
export interface SourceLogin { needed: boolean; set?: boolean; kind?: "token" | "password" | ""; username?: string; from?: string }
export interface SourceRow {
  id: number; name: string; kind: SourceKind; enabled: boolean; review: boolean; server: string; share: string;
  include: string[]; exclude: string[]; options: Record<string, string>; note: string; source: "env" | "page"; where: string;
  last_check: SourceCheck | null; counts: { documents?: number; chunks?: number; failed?: number; waiting?: number; rejected?: number };
  credentials: SourceLogin | null; cert: CertInfo | null; updated_by: string; updated_at: string | null;
}
export interface SourcesOverview {
  sources: SourceRow[]; can_edit: boolean; can_review: boolean; waiting: number; kinds: SourceKind[];
  roots: { name: string; path: string; mounted: boolean }[]; pack: { present: boolean; path: string };
  sync: { last_run: string | null; last_status: string; enabled: boolean } | null; demo: boolean;
}
export interface SourceIn {
  name?: string; kind?: SourceKind; enabled?: boolean; review?: boolean; server?: string; share?: string;
  include?: string[]; exclude?: string[]; options?: Record<string, string>; tls_cert_pem?: string; note?: string;
}
export interface BrowseResult {
  path: string; folders: { name: string; path: string }[]; files: number; other_files: number;
  spaces?: { key: string; name: string; type: string }[];
}
export interface ImportFile { path: string; content: string }
export interface ImportSkillPreview {
  name: string; description: string; folder: string; files: string[]; warnings: string[]; secrets_blanked: number;
  error: string; exists: "" | "folder" | "imported"; chars: number; preview: string;
}
export interface ImportFactPreview {
  idx: number; text: string; file: string; heading: string; kind: LearnedKind; secrets_blanked: number; leak: string[]; duplicate: boolean;
}
export interface ImportPreview { skills: ImportSkillPreview[]; facts: ImportFactPreview[]; skipped: string[]; files: number }
export interface ImportedSkillRow {
  id: number; name: string; description: string; files: string[]; warnings: string[];
  status: "pending" | "approved" | "rejected" | "replaced"; uploaded_by: string; created_at: string | null;
  decided_by: string; decided_at: string | null; note: string; chars: number; body: string; file_texts?: Record<string, string>;
}
export interface ImportedFactRow { id: number; content: string; tags: string[]; submitted_by: string; created_at: string | null; reviewed_by: string | null }

export interface ReviewItem {
  id: number; path: string; rel: string; source_id: number | null; source: string; source_kind: SourceKind | "";
  status: "pending" | "approved" | "rejected"; change: "new" | "changed"; title: string; doc_type: string;
  size_bytes: number | null; sections: number; pages: number; mtime: string | null; first_seen: string | null;
  decided_by: string; decided_at: string | null; note: string; preview: string;
  learned_version?: { title: string; indexed_at: string; chunks: number } | null;
}
export interface ReviewList {
  items: ReviewItem[]; total: number; totals: { pending: number; approved: number; rejected: number };
  by_source: { source_id: number | null; source: string; pending: number }[];
}
export interface LearnedFolder { name: string; path: string; documents: number }
export interface LearnedFile { id: number; rel: string; title: string; indexed_at: string; error: string }
export interface LearnedLevel {
  path: string; total: number; folders: LearnedFolder[]; more_folders: number; files: LearnedFile[]; more_files: number;
}
export interface SitesOverview { sites: SiteRow[]; can_edit: boolean; kinds: SiteKind[]; tls_modes: TlsMode[]; env_seeded: boolean; demo: boolean }
export interface SiteIn { kind?: SiteKind; name?: string; url?: string; enabled?: boolean; tls_mode?: TlsMode; tls_cert_pem?: string; options?: Record<string, string>; note?: string }
export interface SiteLoginIn { username: string; password?: string; cert_name?: string; private_key_pem?: string }
export type TopoKind = "site" | "network" | "vrf" | "subnet";
export interface TopoRow {
  id: number; kind: TopoKind; name: string; aliases: string[]; note: string; parent_id: number | null;
  state: "guess" | "confirmed" | "rejected" | "merged"; origin: "apic" | "docs" | "team"; fixed: ("kind" | "name" | "parent")[];
  seen: boolean; evidence_count: number; updated_by: string; subnets: string[]; vlan: string;
  path: { id: number; name: string; kind: TopoKind }[]; inside?: number; merged_into?: string;
}
export interface TopoEvidence { from: "apic" | "docs"; site?: string; what?: string; where?: string; how?: string; title?: string; chunk_id?: number | null; quote?: string }
export interface TopoItem extends TopoRow {
  evidence: TopoEvidence[]; guess: { kind: TopoKind; name: string; parent: string } | null; updated_at: string; below: number;
}
export interface TopoOverview {
  items: TopoRow[]; counts: Partial<Record<TopoKind, number>>; to_check: Partial<Record<TopoKind, number>>; loose_subnets: number;
  ruled_out: number; last_run: string | null; last_status: string; can_edit: boolean;
}
export interface TopoIn { kind?: TopoKind; name?: string; parent_id?: number | null; aliases?: string[]; note?: string }
export interface Alert {
  id: number; fingerprint: string; source: "aci" | "avi" | "grafana"; severity: Severity; state: string;
  title: string; detail: string; object_dn: string; first_seen: string; last_seen: string;
  consecutive_seen: number; verification: string;
  raw?: { site?: string; [k: string]: unknown };
  seen_before?: SeenBefore[];
  /** N2: the team already took it ("known, owned by Dana until 18:00"), or it falls in a maintenance window */
  ack?: { owner: string; note: string; by: string; at: string; until: string | null };
  maintenance?: { id: number; reason: string; ends_at: string; scope: string };
}
/** H4: whether the critical pollers could read each source. */
export interface SourceReadRow {
  key: string; kind: "aci" | "avi" | "grafana" | string; site: string; label: string;
  state: "ok" | "failing" | "off" | "unknown"; error: string;
  last_ok_at: string | null; last_try_at: string | null; failing_since: string | null;
}
export interface MaintenanceRow {
  id: number; source: string; site: string; match: string; reason: string; starts_at: string; ends_at: string;
  created_by: string; state: "active" | "planned" | "ended";
}
export interface SeenBefore {
  incident_id: number; score: number; why: string; times: number; title: string; object_dn: string;
  resolved_at: string; duration_min: number; fixes: string[]; changes_near: { user: string; ind: string; affected: string }[];
}
export interface Suggestion {
  id: number; key: string; category: string; severity: Severity; title: string; detail: string;
  evidence: Record<string, unknown>; status: string; assigned_to: string; updated_at: string;
}
export interface WatcherJob {
  id: string; description: string; trigger: string; enabled: boolean; last_run: string | null;
  last_status: string; last_duration_ms: number; next_run: string | null;
}
export interface TeamSchedule {
  id: number; name: string; kind: "check" | "job"; job_id: string; prompt: string;
  every_minutes: number | null; cron: string; enabled: boolean; notify: "none" | "always" | "attention";
  notify_to: string; created_by: string; last_run: string | null; last_status: string; last_attention: boolean;
  last_result: string; schedule: string; next_run: string | null;
}
export type TeamScheduleIn = Pick<TeamSchedule, "name" | "kind" | "job_id" | "prompt" | "every_minutes" | "cron" | "enabled" | "notify" | "notify_to">;
export interface JobRunRow {
  id: number; job_id: string; schedule_id: number | null; trigger: string; trigger_label: string; triggered_by: string;
  started_at: string; finished_at: string | null; duration_ms: number; status: "running" | "ok" | "attention" | "error" | string;
  summary: string; error: string; finding_count: number; steps: number; by_severity: Record<string, number>;
}
export interface JobRunStep { name: string; detail: string; count: number | null; ok: boolean; ms: number | null }
export interface JobRunFinding {
  severity: string; title: string; object: string; site: string; category: string; change: string; detail: string;
  evidence: Record<string, unknown>; link: { kind: "alert" | "suggestion" | "past_incident" | string; id: number; now?: string } | null;
}
export interface JobRunDetail extends Omit<JobRunRow, "steps" | "by_severity"> {
  steps: JobRunStep[]; findings: JobRunFinding[]; stats: Record<string, unknown>; schedule_name?: string;
}
export interface BrainStatus {
  running_jobs: string[]; jobs: WatcherJob[]; mcp_clients: { user: string; client: string }[];
  indexed_docs: number; docs_by_type: Record<string, number>; pending_memory: number; pending_review?: number;
  llm: string; embedder: string; demo_mode: boolean;
  feedback_7d?: { rated: number; up: number; down: number; satisfaction: number | null };
}
export interface DocumentRow {
  id: number; path: string; doc_type: string; title: string; language: string; size_bytes: number;
  indexed_at: string; chunk_count: number; error: string; sha256: string;
}
export interface MemoryProposal {
  id: number; submitted_by: string; source_client: string; content: string; tags: string[];
  status: string; created_at: string;
}
export interface TaskRow {
  id: number; title: string; detail: string; assignee: string; created_by: string; status: string;
  result: string; created_at: string; suggestion_id: number | null;
}
export interface IncidentTrigger {
  site: string; at: string; user: string; action: "creation" | "modification" | "deletion" | string;
  object: string; what: string; change: string; on: string[]; minutes_before: number;
}
export interface Incident {
  alerts: { id: number; severity: Severity; source: string; title: string; object: string; started: string }[];
  anchors: string[]; started: string; triggers: IncidentTrigger[]; correlated: boolean;
}
/** One indexed document on the Brain page. source/folders/xyz are missing on older backends. */
export interface BrainDoc {
  id: number; title: string; doc_type: string; language: string; chunks: number; indexed_at: string; error: string;
  source?: string; folders?: string[]; xyz?: number[] | null;
}
export interface BrainMap {
  documents: BrainDoc[];
  total_chunks: number;
  points: { doc: number; x: number; y: number; z: number }[];
  embedder: string; dims: number; retrieval_k: number; llm: string;
  tools: { name: string; description: string }[];
  connectors: { kind: string; name: string; host: string; job: string; last_run: string | null; status: string; enabled: boolean }[];
  memory_approved: number; demo_mode: boolean;
}
export interface UsageMetrics {
  days: number; questions: number; users: number; failed: number; failure_rate: number;
  latency_s: { median: number | null; p90: number | null; first_words_median: number | null };
  under_30s: number | null; retries: number; tools: Record<string, number>;
  feedback: { up: number; down: number; rated_share: number; satisfaction: number | null };
  daily: { day: string; questions: number; users: number; failed: number; median_s: number | null; up: number; down: number }[];
}
export interface Integration {
  name: string; title: string; kind: string; builtin: boolean; enabled: boolean; disabled_by_config: boolean; tools: string[];
}
export interface McpServer {
  name: string; title: string; transport: string; enabled: boolean; status: string; error: string;
  offered: number; allowed: string[]; refused: { tool: string; reason: string }[]; missing: string[];
}
export type HealthStatus = "ok" | "warn" | "fail" | "off";
export interface HealthRow { group: "platform" | "knowledge" | "sources"; name: string; status: HealthStatus; detail: string; hint: string; data: Record<string, unknown> }
export interface SelfcheckRow { name: string; status: "PASS" | "WARN" | "FAIL" | "SKIP"; detail: string; ms: number }
export interface SystemHealth {
  status: "ok" | "warn" | "fail"; checked_at: string; rows: HealthRow[]; counts: Record<HealthStatus, number>; version: string;
  selfcheck: { by: string; started_at: string; finished_at: string; results: SelfcheckRow[] } | null; selfcheck_running: boolean;
}
export interface Skill { name: string; description: string; source: string; files: string[] }
export interface IntegrationsStatus {
  integrations: Integration[]; core_tools: string[]; config_errors: (string | { file?: string; error?: string })[]; integrations_dir: string;
  mcp_servers?: McpServer[]; skills?: { skills: Skill[]; errors: string[] };
}
export type LearnedKind = "fact" | "procedure" | "preference" | "lesson";
export interface LearnedItem {
  id: number; kind: LearnedKind | string; source: "taught" | "watcher" | "feedback" | "client" | string; content: string; tags: string[];
  taught_by: string; approved_by: string; approved_at: string | null; used_in_answers: number;
  confidence?: Confidence; applies_to?: string[]; last_verified?: string | null; stale?: boolean;
}
export type Confidence = "verified" | "observed" | "hypothesis";
export interface Learned {
  items: LearnedItem[]; by_kind: Record<string, number>; pending: number; never_used: number;
  stale?: number; stale_days?: number; by_confidence?: Record<string, number>;
}
export interface Citation { ref: string; kind: "doc" | "live" | "challenge" | "file"; title: string; body: string; source: Record<string, unknown> }
export interface PassageChunk { id: number; ordinal: number; text: string; meta: Record<string, unknown> }
export interface Passage {
  document: { id: number; title: string; path: string; doc_type: string; language: string; mtime: string | null;
              indexed_at: string; chunk_count: number } | null;
  chunk: PassageChunk; before: PassageChunk[]; after: PassageChunk[];
}
export interface AttachedFile {
  id: number; conversation_id: string; turn_id: number | null; name: string; kind: "text" | "capture" | "image" | "document";
  size_bytes: number; lines: number; secrets: number; overview: string; warning: string; created_by: string; created_at: string;
}
export interface FilePage { file: AttachedFile; rows: { n: number; text: string }[]; matches: number | null }
export interface CaseRow {
  id: number; conversation_id: string; title: string; summary: string; status: "open" | "closed"; owner: string;
  created_by: string; created_at: string; updated_at: string; closed_by: string; closed_at: string | null;
  questions: number; files: number;
}
export interface Case extends Omit<CaseRow, "questions" | "files"> { conclusion: string; proposal_id: number | null; proposal_status?: string }
export interface CaseTurn { id: number; role: "user" | "assistant"; username: string; content: string; citations: Citation[]; created_at: string }
export interface CaseItem {
  id: number; kind: "note" | "evidence"; text: string; title: string; ref: string; turn_id: number | null;
  cite: { kind?: Citation["kind"]; source?: Record<string, unknown> }; seen_at: string | null; created_by: string; created_at: string;
}
export interface CaseDetail { case: Case; turns: CaseTurn[]; files: AttachedFile[]; items: CaseItem[]; people: string[] }
export interface CasePatch {
  title?: string; summary?: string; owner?: string; conclusion?: string; conclusion_was?: string; status?: "open" | "closed"; teach?: boolean;
}
export interface TraceEvent { type: "trace"; step: string; detail: string; t: number }
export interface LiveEvent { kind: string; at: string; data: Record<string, unknown> }

const TOKEN_KEY = "mamba_token";
export const getToken = () => (typeof window === "undefined" ? null : window.localStorage.getItem(TOKEN_KEY));
export const setToken = (t: string | null) =>
  t ? window.localStorage.setItem(TOKEN_KEY, t) : window.localStorage.removeItem(TOKEN_KEY);

/** Size of a list on the server (the panel may hold only the first page) and its count per severity. */
export type Totals = { total: number; bySev?: Record<string, number> };

export class ApiError extends Error {
  constructor(public status: number, message: string) { super(message); }
}

async function req<T>(path: string, init: RequestInit = {}): Promise<T> {
  const token = getToken();
  const res = await fetch(`${API_URL}${path}`, {
    ...init,
    credentials: "include",
    headers: {
      "Content-Type": "application/json",
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...(init.headers ?? {}),
    },
  });
  if (res.status === 401 && typeof window !== "undefined" && !path.startsWith("/api/auth/login")) {
    setToken(null);
    window.location.href = "/login";
  }
  if (!res.ok) throw new ApiError(res.status, (await res.text()) || res.statusText);
  return res.json() as Promise<T>;
}

export const api = {
  login: (username: string, password: string) =>
    req<{ token: string; user: User }>("/api/auth/login", { method: "POST", body: JSON.stringify({ username, password }) }),
  logout: () => req("/api/auth/logout", { method: "POST" }),
  health: () => req<{ ok: boolean; version?: string; demo_mode: boolean }>("/api/health"),
  me: () => req<User>("/api/auth/me"),
  access: () => req<AccessOverview>("/api/access"),
  addAccessRule: (rule: NewAccessRule) =>
    req<{ id: number }>("/api/access/rules", { method: "POST", body: JSON.stringify(rule) }),
  findInDirectory: (q: string, kind: "all" | AccessKind, password = "") =>
    req<{ results: DirectoryHit[]; more: boolean }>("/api/access/directory/search", { method: "POST", body: JSON.stringify({ q, kind, password }) }),
  removeAccessRule: (id: number) => req<unknown>(`/api/access/rules/${id}`, { method: "DELETE" }),
  revokeToken: (id: number) => req<unknown>(`/api/access/tokens/${id}/revoke`, { method: "POST" }),
  topology: () => req<TopoOverview>("/api/topology"),
  topoItems: (p: { parent?: number; loose?: boolean; state?: "live" | "rejected"; q?: string; offset?: number }) =>
    req<{ items: TopoRow[]; total: number }>(`/api/topology/items?${new URLSearchParams(
      Object.entries(p).filter(([, v]) => v !== undefined && v !== "").map(([k, v]) => [k, String(v)]))}`),
  topoItem: (id: number) => req<TopoItem>(`/api/topology/${id}`),
  addTopo: (body: TopoIn) => req<TopoItem>("/api/topology", { method: "POST", body: JSON.stringify(body) }),
  editTopo: (id: number, body: TopoIn) => req<TopoItem>(`/api/topology/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
  bulkTopo: (ids: number[], action: "confirm" | "reject" | "restore" | "move", opts: { parent_id?: number | null; inside?: boolean } = {}) =>
    req<{ changed: number }>("/api/topology/bulk", { method: "POST", body: JSON.stringify({ ids, action, ...opts }) }),
  mergeTopo: (id: number, into: number) => req<TopoItem>(`/api/topology/${id}/merge`, { method: "POST", body: JSON.stringify({ into }) }),
  resetTopo: (id: number) => req<TopoItem>(`/api/topology/${id}/reset`, { method: "POST" }),
  removeTopo: (id: number) => req<unknown>(`/api/topology/${id}`, { method: "DELETE" }),
  sites: () => req<SitesOverview>("/api/sites"),
  addSite: (body: SiteIn) => req<SiteRow>("/api/sites", { method: "POST", body: JSON.stringify(body) }),
  updateSite: (id: number, body: SiteIn) => req<SiteRow>(`/api/sites/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
  removeSite: (id: number) => req<unknown>(`/api/sites/${id}`, { method: "DELETE" }),
  setSiteLogin: (id: number, body: SiteLoginIn) => req<SiteLogin>(`/api/sites/${id}/credentials`, { method: "PUT", body: JSON.stringify(body) }),
  testSite: (id: number) => req<SiteTest>(`/api/sites/${id}/test`, { method: "POST" }),
  fetchCertificate: (url: string) => req<{ pem: string; info: CertInfo }>("/api/sites/certificate", { method: "POST", body: JSON.stringify({ url }) }),
  sources: () => req<SourcesOverview>("/api/sources"),
  addSource: (body: SourceIn) => req<SourceRow>("/api/sources", { method: "POST", body: JSON.stringify(body) }),
  updateSource: (id: number, body: SourceIn) => req<SourceRow>(`/api/sources/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
  removeSource: (id: number) => req<unknown>(`/api/sources/${id}`, { method: "DELETE" }),
  setSourceLogin: (id: number, body: { username?: string; password?: string; token?: string }) =>
    req<SourceLogin>(`/api/sources/${id}/credentials`, { method: "PUT", body: JSON.stringify(body) }),
  browseSource: (id: number, path = "") => req<BrowseResult>(`/api/sources/${id}/browse`, { method: "POST", body: JSON.stringify({ path }) }),
  checkSource: (id: number) => req<SourceCheck>(`/api/sources/${id}/check`, { method: "POST" }),
  syncSources: () => req<{ runs_in: string }>("/api/sources/sync", { method: "POST" }),
  learnedFolder: (id: number, path = "", q = "") =>
    req<LearnedLevel>(`/api/sources/${id}/learned?path=${encodeURIComponent(path)}&q=${encodeURIComponent(q)}`),
  forget: (id: number, items: string[], note = "") =>
    req<{ forgotten: number; dropped_from_queue: number }>(`/api/sources/${id}/forget`, { method: "POST", body: JSON.stringify({ items, note }) }),
  reviewList: (status = "pending", sourceId?: number | null, q = "") =>
    req<ReviewList>(`/api/review?status=${status}${sourceId != null ? `&source_id=${sourceId}` : ""}${q ? `&q=${encodeURIComponent(q)}` : ""}&limit=500`),
  reviewItem: (id: number) => req<ReviewItem>(`/api/review/${id}`),
  decide: (body: { ids?: number[]; source_id?: number; folder?: string; decision: "approve" | "reject"; note?: string }) =>
    req<{ decided: number; learning: string }>("/api/review/decide", { method: "POST", body: JSON.stringify(body) }),
  importPreview: (files: ImportFile[]) =>
    req<ImportPreview>("/api/claude-import/preview", { method: "POST", body: JSON.stringify({ files }) }),
  importStage: (body: { files: ImportFile[]; skills: string[]; facts: number[]; confidence: Confidence; applies_to: string[] }) =>
    req<{ batch: string; skills: string[]; facts: number; skipped: string[] }>("/api/claude-import/stage", { method: "POST", body: JSON.stringify(body) }),
  importedSkills: (status = "pending") => req<{ skills: ImportedSkillRow[] }>(`/api/claude-import/skills?status=${status}`),
  importedSkill: (id: number) => req<ImportedSkillRow>(`/api/claude-import/skills/${id}`),
  decideImportedSkills: (ids: number[], decision: "approve" | "reject", note = "") =>
    req<{ decided: number }>("/api/claude-import/skills/decide", { method: "POST", body: JSON.stringify({ ids, decision, note }) }),
  importedFacts: (status = "pending") => req<{ facts: ImportedFactRow[] }>(`/api/claude-import/facts?status=${status}`),
  decideImportedFacts: (ids: number[], decision: "approve" | "reject", note = "") =>
    req<{ decided: number }>("/api/claude-import/facts/decide", { method: "POST", body: JSON.stringify({ ids, decision, note }) }),
  learned: (kind = "") => req<Learned>(`/api/knowledge/learned${kind ? `?kind=${encodeURIComponent(kind)}` : ""}`),
  teach: (content: string, kind: LearnedKind, tags: string[] = [], confidence: Confidence = "observed", applies_to: string[] = []) =>
    req<MemoryProposal>("/api/knowledge/teach", { method: "POST", body: JSON.stringify({ content, kind, tags, confidence, applies_to }) }),
  verifyKnowledge: (id: number, confidence?: Confidence, note = "") =>
    req<unknown>(`/api/knowledge/${id}/verify`, { method: "POST", body: JSON.stringify({ confidence, note }) }),
  retireKnowledge: (id: number, note = "") => req<unknown>(`/api/knowledge/${id}/retire`, { method: "POST", body: JSON.stringify({ note }) }),
  mcpToken: () => req<{ token: string; expires_in_days: number }>("/api/auth/mcp-token", { method: "POST" }),
  alerts: () => req<{ alerts: Alert[]; counts: Record<string, number>; total?: number; by_severity?: Record<string, number>;
                     sources?: SourceReadRow[]; maintenance?: MaintenanceRow[]; quiet?: number }>("/api/alerts"),
  ackAlert: (id: number, body: { owner?: string; note?: string; minutes?: number | null; until?: string | null }) =>
    req<{ ok: boolean; owner: string; until: string | null }>(`/api/alerts/${id}/ack`, { method: "POST", body: JSON.stringify(body) }),
  unackAlert: (id: number) => req<{ ok: boolean }>(`/api/alerts/${id}/ack`, { method: "DELETE" }),
  maintenance: () => req<{ windows: MaintenanceRow[] }>("/api/maintenance"),
  addMaintenance: (body: { reason: string; source?: string; site?: string; match?: string; starts_at?: string | null; ends_at?: string | null; minutes?: number | null }) =>
    req<MaintenanceRow>("/api/maintenance", { method: "POST", body: JSON.stringify(body) }),
  cancelMaintenance: (id: number) => req<{ ok: boolean }>(`/api/maintenance/${id}`, { method: "DELETE" }),
  incidents: () => req<Incident[]>("/api/incidents"),
  brainMap: () => req<BrainMap>("/api/brain/map"),
  integrations: () => req<IntegrationsStatus>("/api/integrations"),
  usage: (days = 30) => req<UsageMetrics>(`/api/metrics/usage?days=${days}`),
  suggestions: (category = "") => req<{ suggestions: Suggestion[]; total?: number; by_severity?: Record<string, number>; by_category?: Record<string, number>; last_run: { finished_at: string | null; status: string } | null }>(
    category ? `/api/suggestions?limit=1000&category=${encodeURIComponent(category)}` : "/api/suggestions"),
  suggestionAction: (id: number, action: "investigate" | "dismiss" | "assign", assignee?: string) =>
    req<{ suggestion: Suggestion; prompt?: string }>(`/api/suggestions/${id}/${action}`, {
      method: "POST", body: JSON.stringify({ assignee }),
    }),
  brain: () => req<BrainStatus>("/api/brain/status"),
  systemHealth: () => req<SystemHealth>("/api/system/health"),
  runSelfcheck: () => req<{ running: boolean }>("/api/system/selfcheck", { method: "POST" }),
  documents: () => req<{ documents: DocumentRow[]; sync: WatcherJob | null; share: string; paths: string[] }>("/api/kb/documents"),
  proposals: () => req<MemoryProposal[]>("/api/memory/proposals"),
  review: (id: number, decision: "approve" | "reject", content?: string, note?: string) =>
    req<MemoryProposal>(`/api/memory/proposals/${id}/${decision}`, { method: "POST", body: JSON.stringify({ content, note }) }),
  watchers: () => req<WatcherJob[]>("/api/watchers"),
  toggleWatcher: (id: string, enabled: boolean) =>
    req<WatcherJob>(`/api/watchers/${id}`, { method: "PATCH", body: JSON.stringify({ enabled }) }),
  runWatcher: (id: string) => req<{ queued: string; runs_in: "worker" | "api" }>(`/api/watchers/${id}/run`, { method: "POST" }),
  jobRuns: (job: string, limit = 30) => req<{ job: string; runs: JobRunRow[] }>(`/api/job-runs?job=${encodeURIComponent(job)}&limit=${limit}`),
  jobRun: (id: number) => req<JobRunDetail>(`/api/job-runs/${id}`),
  schedules: () => req<{ schedules: TeamSchedule[]; jobs: { id: string; description: string }[] }>("/api/schedules"),
  previewSchedule: (b: TeamScheduleIn) => req<{ next_runs: string[] }>("/api/schedules/preview", { method: "POST", body: JSON.stringify(b) }),
  createSchedule: (b: TeamScheduleIn) => req<TeamSchedule>("/api/schedules", { method: "POST", body: JSON.stringify(b) }),
  updateSchedule: (id: number, b: Partial<TeamScheduleIn>) =>
    req<TeamSchedule>(`/api/schedules/${id}`, { method: "PATCH", body: JSON.stringify(b) }),
  deleteSchedule: (id: number) => req(`/api/schedules/${id}`, { method: "DELETE" }),
  runSchedule: (id: number) => req<{ runs_in: "worker" | "api" }>(`/api/schedules/${id}/run`, { method: "POST" }),
  history: (q = "") => req<{ incidents: (SeenBefore & { resolution: string; resolved_by: string; source: string })[] }>(`/api/history${q ? `?q=${encodeURIComponent(q)}` : ""}`),
  setResolution: (id: number, text: string) =>
    req(`/api/history/${id}/resolution`, { method: "POST", body: JSON.stringify({ text }) }),
  draftPostmortem: (id: number) => req<{ proposal: MemoryProposal; how: string }>(`/api/history/${id}/postmortem`, { method: "POST" }),
  incidentRelated: (id: number) => req<Record<string, unknown>>(`/api/history/${id}/related`),
  changeReviews: () => req<{ reviews: ChangeReviewRow[] }>("/api/change-reviews"),
  changeReview: (id: number) => req<ChangeReviewRow>(`/api/change-reviews/${id}`),
  submitChange: (text: string, title = "", ticket = "", planned_at: string | null = null) =>
    req<ChangeReviewRow>("/api/change-reviews", { method: "POST", body: JSON.stringify({ text, title, ticket, planned_at }) }),
  knowledgeGaps: (status = "open") => req<{ gaps: KnowledgeGapRow[]; counts: Record<string, number> }>(`/api/knowledge/gaps?status=${status}`),
  teachGap: (id: number, content: string, kind = "fact") =>
    req<{ proposal_id: number }>(`/api/knowledge/gaps/${id}/teach`, { method: "POST", body: JSON.stringify({ content, kind }) }),
  dismissGap: (id: number) => req(`/api/knowledge/gaps/${id}/dismiss`, { method: "POST" }),
  workerStatus: () => req<{ worker: "up" | "down" | "unknown"; detail?: string; last_seen?: string }>("/api/watchers/status"),
  tacReports: () => req<{ reports: TacReport[]; four_eyes: boolean }>("/api/tac-reports"),
  tacReport: (id: number) => req<TacReport>(`/api/tac-reports/${id}`),
  makeTacReport: (body: TacReportIn) => req<TacReport>("/api/tac-reports", { method: "POST", body: JSON.stringify(body) }),
  updateTacReport: (id: number, body: { sanitized?: string; title?: string; case_number?: string; vendor?: TacVendor; note?: string }) =>
    req<TacReport>(`/api/tac-reports/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
  tacWord: (id: number, body: { text: string; action: "mask" | "keep"; kind?: string; scope?: "report" | "always" }) =>
    req<TacReport>(`/api/tac-reports/${id}/word`, { method: "POST", body: JSON.stringify(body) }),
  resanitizeTacReport: (id: number) => req<TacReport>(`/api/tac-reports/${id}/resanitize`, { method: "POST" }),
  approveTacReport: (id: number) => req<TacReport>(`/api/tac-reports/${id}/approve`, { method: "POST" }),
  revealTacReply: (id: number, text: string) =>
    req<{ text: string; replaced: number }>(`/api/tac-reports/${id}/reveal`, { method: "POST", body: JSON.stringify({ text }) }),
  tacRules: () => req<TacRules>("/api/tac-reports/rules"),
  addTacTerm: (body: { text: string; action: "mask" | "keep"; kind?: string }) =>
    req<TacTerm>("/api/tac-reports/rules/terms", { method: "POST", body: JSON.stringify(body) }),
  removeTacTerm: (id: number) => req<{ ok: boolean }>(`/api/tac-reports/rules/terms/${id}/remove`, { method: "POST" }),
  /** The approved, sanitized copy as a file (fetched with the session token, then saved by the browser). */
  exportTacReport: async (id: number, fmt: "md" | "txt") => {
    const token = getToken();
    const res = await fetch(`${API_URL}/api/tac-reports/${id}/export?fmt=${fmt}`, {
      credentials: "include", headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!res.ok) throw new ApiError(res.status, (await res.text()) || res.statusText);
    const name = /filename="([^"]+)"/.exec(res.headers.get("content-disposition") ?? "")?.[1] ?? `tac-report-${id}.${fmt}`;
    return { name, blob: await res.blob() };
  },
  rateAnswer: (turnId: number, rating: "up" | "down", reason = "", correction = "", comment = "") =>
    req<{ correction_staged: boolean }>(`/api/chat/turns/${turnId}/feedback`, {
      method: "POST", body: JSON.stringify({ rating, reason, correction, comment }),
    }),
  cases: (p: { status?: "open" | "closed" | "all"; mine?: boolean; q?: string } = {}) =>
    req<{ cases: CaseRow[]; counts: { open: number; closed: number } }>(`/api/cases?${new URLSearchParams(
      { status: p.status ?? "open", mine: String(!!p.mine), q: p.q ?? "" })}`),
  case: (id: number) => req<CaseDetail>(`/api/cases/${id}`),
  createCase: (body: { conversation_id?: string; title?: string; summary?: string }) =>
    req<Case>("/api/cases", { method: "POST", body: JSON.stringify(body) }),
  updateCase: (id: number, body: CasePatch) => req<Case>(`/api/cases/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
  removeCase: (id: number) => req<{ ok: boolean }>(`/api/cases/${id}`, { method: "DELETE" }),
  draftConclusion: (id: number) => req<{ text: string }>(`/api/cases/${id}/draft-conclusion`, { method: "POST" }),
  addCaseItem: (id: number, body: { text?: string; turn_id?: number; ref?: string }) =>
    req<CaseItem>(`/api/cases/${id}/items`, { method: "POST", body: JSON.stringify(body) }),
  removeCaseItem: (id: number, item: number) => req<{ ok: boolean }>(`/api/cases/${id}/items/${item}`, { method: "DELETE" }),
  attachment: (id: number, p: { find?: string; from_line?: number } = {}) =>
    req<FilePage>(`/api/attachments/${id}?find=${encodeURIComponent(p.find ?? "")}&from_line=${p.from_line ?? 1}`),
  removeAttachment: (id: number) => req<{ ok: boolean }>(`/api/attachments/${id}`, { method: "DELETE" }),
  passage: (chunkId: number, around = 1) => req<Passage>(`/api/kb/chunks/${chunkId}?around=${around}`),
  tasks: () => req<TaskRow[]>("/api/tasks"),
  createTask: (title: string, detail = "", assignee = "mamba") =>
    req(`/api/tasks`, { method: "POST", body: JSON.stringify({ title, detail, assignee }) }),
};

async function send(path: string, init: RequestInit = {}): Promise<Response> {
  const token = getToken();
  const res = await fetch(`${API_URL}${path}`, { ...init, credentials: "include", headers: token ? { Authorization: `Bearer ${token}` } : {} });
  if (!res.ok) throw new ApiError(res.status, (await res.text()) || res.statusText);
  return res;
}

/** The file goes as the raw body; the answer comes once it has been read, so a problem shows straight away. */
export async function uploadAttachment(file: File, conversationId: string | null): Promise<AttachedFile> {
  const p = new URLSearchParams({ name: file.name || "file", conversation_id: conversationId ?? "" });
  return (await send(`/api/attachments?${p}`, { method: "POST", body: file })).json();
}
export async function attachmentBlob(id: number): Promise<Blob> { return (await send(`/api/attachments/${id}/raw`)).blob(); }

/** Live feed (Redis pub/sub -> SSE). EventSource can't send headers, so the token rides in the query. */
export function subscribeLive(onEvent: (e: LiveEvent) => void): () => void {
  const es = new EventSource(`${API_URL}/api/stream?token=${encodeURIComponent(getToken() ?? "")}`, { withCredentials: true });
  es.addEventListener("update", (m) => {
    try { onEvent(JSON.parse((m as MessageEvent).data)); } catch { /* ignore */ }
  });
  return () => es.close();
}

export type ChatEvent =
  | { type: "meta"; conversation_id: string }
  | TraceEvent
  | { type: "citations"; citations: Citation[] }
  | { type: "token"; text: string }
  | { type: "error"; message: string }
  | { type: "done" }
  | { type: "saved"; turn_id: number };

export type FeedbackReason = "wrong_fact" | "incomplete" | "outdated" | "not_useful" | "slow" | "other";

/** POST /api/chat and parse the SSE stream incrementally. */
export async function streamChat(message: string, conversationId: string | null, attachments: number[], onEvent: (e: ChatEvent) => void,
                                 signal?: AbortSignal) {
  const token = getToken();
  const res = await fetch(`${API_URL}/api/chat`, {
    method: "POST", credentials: "include", signal,
    headers: { "Content-Type": "application/json", ...(token ? { Authorization: `Bearer ${token}` } : {}) },
    body: JSON.stringify({ message, conversation_id: conversationId, attachments }),
  });
  if (!res.ok || !res.body) throw new ApiError(res.status, await res.text());
  const reader = res.body.getReader();
  const dec = new TextDecoder();
  let buf = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += dec.decode(value, { stream: true });
    let idx: number;
    while ((idx = buf.search(/\r?\n\r?\n/)) >= 0) {
      const raw = buf.slice(0, idx);
      buf = buf.slice(idx).replace(/^\r?\n\r?\n/, "");
      let ev = "message";
      const data: string[] = [];
      for (const line of raw.split(/\r?\n/)) {
        if (line.startsWith("event:")) ev = line.slice(6).trim();
        else if (line.startsWith("data:")) data.push(line.slice(5).replace(/^ /, ""));
      }
      if (!data.length) continue;
      // one malformed event (a proxy cutting a line, a non-JSON keep-alive) must not end the whole answer (M9)
      let parsed: Record<string, unknown>;
      try { parsed = JSON.parse(data.join("\n")); } catch {
        console.warn("chat stream: skipped an event that is not JSON", ev, data.join("\n").slice(0, 200));
        continue;
      }
      if (!parsed || typeof parsed !== "object") continue;
      onEvent((ev === "meta" ? { type: "meta", ...parsed } : parsed) as ChatEvent);
    }
  }
}

export type ChangeFinding = { level: "high" | "medium" | "low" | "info"; what: string; target: string };
export type ChangeReviewRow = {
  id: number; title: string; ticket: string; planned_at: string | null; created_by: string; created_at: string;
  status: "analyzing" | "reviewing" | "done" | "error"; risk: "" | "low" | "medium" | "high"; duration_ms: number;
  text?: string; review?: string; findings?: number;
  impact?: { targets: Record<string, string[]>; findings: ChangeFinding[]; destructive: boolean; has_rollback: boolean; in_window: boolean | null };
};

export type KnowledgeGapRow = {
  id: number; question: string; reason: "unverifiable" | "said_missing" | "thumbs_down"; missing: string;
  asked_by: string[]; askers: number; times: number; first_seen: string; last_seen: string;
  status: "open" | "pending" | "closed" | "dismissed"; proposal_id: number | null; closed_by: string;
};

export type TacSource = "paste" | "chat" | "alert" | "incident" | "environment";
export type TacVendor = "cisco" | "vmware" | "other" | "";
export interface TacMapping { kind: string; real: string; token: string; count: number }
export interface TacLeak { line: number; rule: string; excerpt: string }
export interface TacReport {
  id: number; title: string; safe_title: string; source: TacSource; source_ref: string; style: "as_is" | "tac_case";
  vendor: TacVendor; case_number: string; original?: string; sanitized?: string; edited: boolean;
  mapping?: TacMapping[]; leaks?: TacLeak[]; extra_mask?: { text: string; kind: string }[]; extra_keep?: string[];
  secrets: number; leak_count: number; masked: number; status: "draft" | "approved" | "exported"; note: string;
  created_by: string; created_at: string; updated_at: string; approved_by: string; approved_at: string | null;
  exported_by: string; exported_at: string | null; exports: number;
}
export interface TacReportIn {
  source: TacSource; ref?: string; text?: string; title?: string; style?: "as_is" | "tac_case"; vendor?: TacVendor; case_number?: string;
}
export interface TacTerm { id: number; text: string; kind: string; action: "mask" | "keep"; created_by: string; created_at: string }
export interface TacRules {
  mask: Record<string, boolean>; ip_mode: "subnet" | "token"; file: string; error: string; sources: Record<string, number>;
  internal_domains: string[]; keep_domains: string[]; terms: TacTerm[]; kinds: string[]; four_eyes: boolean;
}
