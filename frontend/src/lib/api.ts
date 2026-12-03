// Typed API client for the MeetScribe backend (/api/v1).
//
// TRACEN rules applied here:
// - Topic 11 (timeouts): every request has an AbortController timeout —
//   15s by default, 120s for audio uploads — so a hung backend can never
//   freeze the UI forever.
// - Topic 12/13 (retries + exponential backoff + jitter): GETs and
//   idempotent POSTs are retried up to 3 times, only on network errors,
//   5xx responses and 429s (honouring Retry-After). 4xx responses are
//   never retried.
// - Topic 14 (idempotency): every create/upload POST sends a fresh
//   Idempotency-Key that is reused across its own retries, so a retried
//   request can never create a duplicate meeting or recording.
const API_BASE = process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000";

const DEFAULT_TIMEOUT_MS = 15000;
const UPLOAD_TIMEOUT_MS = 120000;
const MAX_ATTEMPTS = 3;

function backoffMs(attempt: number): number {
  // Exponential backoff with full jitter: ~1s, ~2s, ~4s.
  return Math.random() * Math.min(30000, 1000 * 2 ** (attempt - 1));
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function newIdempotencyKey(): string {
  if (typeof crypto !== "undefined" && "randomUUID" in crypto) return crypto.randomUUID();
  return `key-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
}

export function getToken(): string | null {
  if (typeof window === "undefined") return null;
  return localStorage.getItem("meetscribe_token");
}
export function setToken(t: string | null) {
  if (t) localStorage.setItem("meetscribe_token", t);
  else localStorage.removeItem("meetscribe_token");
}

async function req<T>(path: string, opts: RequestInit = {}, timeoutMs = DEFAULT_TIMEOUT_MS): Promise<T> {
  const token = getToken();
  const method = (opts.method || "GET").toUpperCase();
  const isWrite = method !== "GET" && method !== "HEAD";
  // Idempotency-Key on creates/uploads, generated once per logical call so
  // retries of the same call replay instead of duplicating (Topic 14).
  const idempotencyKey = isWrite ? newIdempotencyKey() : undefined;

  let lastError: Error | null = null;
  for (let attempt = 1; attempt <= MAX_ATTEMPTS; attempt++) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
      const res = await fetch(`${API_BASE}${path}`, {
        ...opts,
        signal: controller.signal,
        headers: {
          ...(opts.headers || {}),
          ...(token ? { Authorization: `Bearer ${token}` } : {}),
          ...(idempotencyKey ? { "Idempotency-Key": idempotencyKey } : {}),
          ...(opts.body && !(opts.body instanceof FormData)
            ? { "Content-Type": "application/json" }
            : {}),
        },
      });
      if (res.ok) {
        if (res.status === 204) return undefined as T;
        return (await res.json()) as T;
      }
      const retryableStatus = res.status === 429 || res.status >= 500;
      // Only retry safe/idempotent calls: GETs, or writes carrying the
      // Idempotency-Key above. Other writes fail immediately.
      const canRetry = retryableStatus && (method === "GET" || !!idempotencyKey);
      if (!canRetry || attempt === MAX_ATTEMPTS) {
        const text = await res.text();
        throw new Error(`${res.status}: ${text.slice(0, 300)}`);
      }
      const retryAfter = res.headers.get("Retry-After");
      const waitMs = retryAfter ? Number(retryAfter) * 1000 : backoffMs(attempt);
      lastError = new Error(`${res.status}: retrying`);
      await sleep(Number.isFinite(waitMs) ? waitMs : backoffMs(attempt));
    } catch (e) {
      if (e instanceof Error && /^\d{3}:/.test(e.message)) throw e; // HTTP error, already decided
      // Network error / abort (timeout): retry GETs and idempotent writes.
      const canRetry = method === "GET" || !!idempotencyKey;
      lastError = e instanceof Error ? e : new Error(String(e));
      if (!canRetry || attempt === MAX_ATTEMPTS) throw lastError;
      await sleep(backoffMs(attempt));
    } finally {
      clearTimeout(timer);
    }
  }
  throw lastError ?? new Error("Request failed");
}

export interface Meeting { id: string; title: string; source_type: string; language?: string | null; status: string; duration_seconds?: number | null; created_at?: string | null; }
export interface Segment { id: string; speaker_id?: string | null; speaker_label?: string | null; start_seconds: number; end_seconds: number; text: string; confidence?: number | null; segment_index: number; }
export interface Transcript { transcript_id: string; provider: string; model_name?: string | null; full_text: string; segments: Segment[]; }
export interface ActionItem { id: string; task: string; owner_text?: string | null; due_date?: string | null; status: string; evidence_segment_ids: string[]; }
export interface Summary { id: string; provider: string; model_name?: string | null; overview: string; key_points: { text: string; evidence_segment_ids: string[] }[]; decisions: { text: string; evidence_segment_ids: string[] }[]; action_items: ActionItem[]; unresolved_questions: string[]; follow_up_email?: string | null; }
export interface Providers { transcription_provider: string; summary_provider: string; cloud_ai_enabled: boolean; ollama_configured: boolean; ollama_model: string; faster_whisper_available: boolean; }

export const api = {
  register: (email: string, password: string, display_name?: string) =>
    req<{ access_token: string }>("/api/v1/auth/register", { method: "POST", body: JSON.stringify({ email, password, display_name }) }),
  login: (email: string, password: string) =>
    req<{ access_token: string }>("/api/v1/auth/login", { method: "POST", body: JSON.stringify({ email, password }) }),
  me: () => req<{ id: string; email: string; display_name?: string | null }>("/api/v1/auth/me"),
  providers: () => req<Providers>("/api/v1/providers"),
  listMeetings: (params: { q?: string; status?: string; language?: string } = {}) => {
    const qs = new URLSearchParams(Object.entries(params).filter(([, v]) => !!v) as [string, string][]).toString();
    return req<Meeting[]>(`/api/v1/meetings${qs ? `?${qs}` : ""}`);
  },
  createMeeting: (title: string, language?: string, source_type = "upload") =>
    req<Meeting>("/api/v1/meetings", { method: "POST", body: JSON.stringify({ title, language, source_type }) }),
  getMeeting: (id: string) => req<Meeting>(`/api/v1/meetings/${id}`),
  deleteMeeting: (id: string) => req(`/api/v1/meetings/${id}`, { method: "DELETE" }),
  uploadRecording: async (meetingId: string, file: File | Blob, filename: string) => {
    const fd = new FormData();
    fd.append("file", file, filename);
    return req<{ recording_id: string; job_id: string; status: string }>(`/api/v1/meetings/${meetingId}/recordings`, { method: "POST", body: fd }, UPLOAD_TIMEOUT_MS);
  },
  listRecordings: (id: string) => req<{ id: string; original_filename?: string | null; size_bytes?: number | null; duration_seconds?: number | null }[]>(`/api/v1/meetings/${id}/recordings`),
  audioUrl: (meetingId: string, recordingId: string) => `${API_BASE}/api/v1/meetings/${meetingId}/recordings/${recordingId}/audio`,
  processMeeting: (id: string) => req<{ job_id: string; status: string; error?: string | null }>(`/api/v1/meetings/${id}/process`, { method: "POST" }),
  getJob: (jobId: string) => req<{ id: string; status: string; error?: string | null }>(`/api/v1/jobs/${jobId}`),
  importTranscript: (id: string, text: string) =>
    req<{ transcript_id: string; segments: number }>(`/api/v1/meetings/${id}/transcript/import`, { method: "POST", body: JSON.stringify({ text }) }),
  getTranscript: (id: string) => req<Transcript>(`/api/v1/meetings/${id}/transcript`),
  patchSegment: (meetingId: string, segmentId: string, patch: Partial<Segment>) =>
    req<Segment>(`/api/v1/meetings/${meetingId}/transcript/segments/${segmentId}`, { method: "PATCH", body: JSON.stringify(patch) }),
  renameSpeaker: (meetingId: string, speakerId: string, display_name: string) =>
    req(`/api/v1/meetings/${meetingId}/speakers/${speakerId}`, { method: "PATCH", body: JSON.stringify({ display_name }) }),
  generateSummary: (id: string) => req<Summary>(`/api/v1/meetings/${id}/summary/generate`, { method: "POST" }),
  getSummary: (id: string) => req<Summary>(`/api/v1/meetings/${id}/summary`),
  getActionItems: (id: string) => req<ActionItem[]>(`/api/v1/meetings/${id}/action-items`),
  chat: (id: string, question: string) =>
    req<{ answer: string; evidence_segment_ids: string[]; evidence: Segment[] }>(`/api/v1/meetings/${id}/chat`, { method: "POST", body: JSON.stringify({ question }) }),
  createExport: (id: string, format: "txt" | "json" | "pdf") =>
    req<{ id: string; download_url: string }>(`/api/v1/meetings/${id}/exports`, { method: "POST", body: JSON.stringify({ format }) }),
  exportDownloadUrl: (exportId: string) => `${API_BASE}/api/v1/exports/${exportId}`,
};
