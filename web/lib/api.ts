// Client minimal de l'API ClaimPilot (appelé côté serveur uniquement).
import { cookies } from "next/headers";
import { redirect } from "next/navigation";

const API_URL = process.env.CLAIMPILOT_API_URL ?? "http://localhost:8000";

export type Market = {
  code: string;
  name: string;
  currency: string;
  timezone: string;
  default_locale: string;
  channels: { channel: string; status: "active" | "planned" }[];
  data_protection: {
    law: string;
    authority: string;
    retention_days: number;
    draft_retention_days: number;
  };
  regulation: { framework: string; regulator: string };
};

export type ClaimSummary = {
  id: string;
  claim_number: string | null;
  status: string;
  channel: string;
  policy_number: string | null;
  flags: string[];
  created_at: string;
  triage_category: string | null;
  severity: string | null;
  fraud_score: number | null;
  coverage_status: string | null;
  estimated_amount_minor: number | null;
  loss_type: string | null;
  reviewed_by: string | null;
  reviewed_at: string | null;
};

export type Signal = { code: string; weight: number; detail: string };

export type Coverage = {
  status?: string;
  own_damage?: { code: string; label: string; deductible_minor: number; sum_insured_minor: number | null }[];
  liability?: string[];
  missing_documents?: string[];
  reasons?: { code: string; label: string }[];
  payable_minor?: number | null;
};

export type Decision = {
  id: number;
  category: string;
  severity: string;
  fraud_score: number;
  reasons: string[];
  decided_by: string;
  model_version: string | null;
  coverage: Coverage;
  signals: Signal[];
  estimated_amount_minor: number | null;
  payable_minor: number | null;
  note: string | null;
  created_at: string;
};

export type ClaimDetail = ClaimSummary & {
  occurred_at: string | null;
  location_text: string | null;
  latitude: number | null;
  longitude: number | null;
  description: string | null;
  has_injuries: boolean | null;
  third_party_involved: boolean | null;
  third_party_plate: string | null;
  police_report_available: boolean | null;
  vehicle_drivable: boolean | null;
  submitted_at: string | null;
  csat_score: number | null;
  anonymized_at: string | null;
  attachments: {
    id: string;
    kind: string;
    mime_type: string;
    reading: Record<string, unknown> | null;
  }[];
  conversation_state: string | null;
  transcript: { role: string; content: string; created_at: string }[];
  decisions: Decision[];
  currency: string;
};

export type DevChatReply = { replies: string[]; state: string; claim_id: string | null };

export type Result<T> = { ok: true; data: T } | { ok: false; error: string };

// Cookie httpOnly posé à la connexion : le jeton de session ne passe jamais par le JS du
// navigateur ; seul le serveur Next le lit et le relaie à l'API.
export const SESSION_COOKIE = "cp_session";

async function sessionHeaders(): Promise<Record<string, string>> {
  const token = (await cookies()).get(SESSION_COOKIE)?.value;
  return token ? { Authorization: `Bearer ${token}` } : {};
}

type CallInit = RequestInit & { anonymous?: boolean };

async function call<T>(path: string, init: CallInit = {}): Promise<Result<T>> {
  const { anonymous, ...rest } = init;
  let res: Response;
  try {
    res = await fetch(`${API_URL}${path}`, {
      cache: "no-store",
      ...rest,
      headers: {
        ...(anonymous ? {} : await sessionHeaders()),
        ...(rest.headers as Record<string, string> | undefined),
      },
    });
  } catch {
    return { ok: false, error: `API injoignable (${API_URL})` };
  }
  // Session absente ou expirée : retour à l'écran de connexion.
  if (res.status === 401 && !anonymous) redirect("/login");
  if (!res.ok) {
    let detail = "";
    try {
      const body = (await res.json()) as { detail?: unknown };
      if (typeof body.detail === "string") detail = ` : ${body.detail}`;
    } catch {
      // corps non JSON : on garde le code HTTP seul
    }
    return { ok: false, error: `HTTP ${res.status}${detail}` };
  }
  if (res.status === 204) return { ok: true, data: undefined as T };
  return { ok: true, data: (await res.json()) as T };
}

export type Me = { kind: string; name: string; role: "handler" | "admin"; user_id: string | null };
export type LoginReply = { token: string; expires_at: string; user: { full_name: string } };

export const postLogin = (email: string, password: string) =>
  call<LoginReply>("/auth/login", {
    method: "POST",
    anonymous: true,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email, password }),
  });

export const postLogout = () => call<void>("/auth/logout", { method: "POST" });

// Pour l'en-tête : ne redirige pas (la page de connexion utilise aussi le layout).
export async function fetchMe(): Promise<Me | null> {
  const headers = await sessionHeaders();
  try {
    const res = await fetch(`${API_URL}/auth/me`, { cache: "no-store", headers });
    return res.ok ? ((await res.json()) as Me) : null;
  } catch {
    return null;
  }
}

export const fetchMarket = () => call<Market>("/market", { anonymous: true });

export type QueueFilters = { view?: "recent" | "queue"; category?: string; status?: string };

export const fetchClaims = (filters: QueueFilters = {}) => {
  const qs = new URLSearchParams();
  for (const [k, v] of Object.entries(filters)) if (v) qs.set(k, v);
  const suffix = qs.size ? `?${qs.toString()}` : "";
  return call<ClaimSummary[]>(`/claims${suffix}`);
};
export const fetchClaim = (id: string) => call<ClaimDetail>(`/claims/${encodeURIComponent(id)}`);

export type ReviewInput = {
  action: "approve" | "reclassify" | "close";
  category?: string;
  note?: string;
};

export const postReview = (id: string, body: ReviewInput) =>
  call<Decision>(`/claims/${encodeURIComponent(id)}/review`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });

export const postRetriage = (id: string) =>
  call<Decision>(`/claims/${encodeURIComponent(id)}/triage`, { method: "POST" });

export const postDevChat = (body: {
  user: string;
  text?: string;
  phone?: string;
  latitude?: number;
  longitude?: number;
}) =>
  call<DevChatReply>("/dev/chat", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });

// --- indicateurs -------------------------------------------------------------------------

export type Kpis = {
  period_days: number;
  since: string;
  started: number;
  submitted: number;
  completion_rate: number | null;
  abandoned: number;
  median_minutes_to_declare: number | null;
  by_channel: Record<string, number>;
  by_category: Record<string, number>;
  by_coverage: Record<string, number>;
  escalated: number;
  reviewed: number;
  review_rate: number | null;
  median_hours_to_review: number | null;
  disagreement_rate: number | null;
  simple_rate: number | null;
  fast_tracked: number;
  csat_responses: number;
  csat_average: number | null;
  csat_response_rate: number | null;
  csat_distribution: Record<string, number>;
  estimated_total_minor: number;
  payable_total_minor: number;
  sms_sent: number;
  sms_failed: number;
  sms_by_purpose: Record<string, number>;
  daily: { day: string; submitted: number }[];
};

export const fetchKpis = (days: number) => call<Kpis>(`/kpi?days=${days}`);

// --- SMS / USSD -----------------------------------------------------------------------------

export type SmsRow = {
  id: number;
  direction: "inbound" | "outbound";
  phone: string;
  text: string;
  purpose: string;
  status: string;
  provider: string;
  error: string | null;
  claim_id: string | null;
  created_at: string;
};

export const fetchSms = (phone?: string) =>
  call<SmsRow[]>(phone ? `/sms?phone=${encodeURIComponent(phone)}` : "/sms");

export const postDevSms = (from: string, text: string) =>
  call<{ replies: string[]; claim_id: string | null; state: string | null }>("/dev/sms", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ from, text }),
  });

export const postDevUssd = (sessionId: string, phone: string, text: string) =>
  call<{ reply: string }>("/dev/ussd", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ session_id: sessionId, phone, text }),
  });

export const postReminders = () =>
  call<{ sent: number }>("/admin/sms/reminders", { method: "POST" });

// --- administration -------------------------------------------------------------------------

export type UserRow = {
  id: string;
  email: string;
  full_name: string;
  role: "handler" | "admin";
  active: boolean;
  last_login_at: string | null;
};

export const fetchUsers = () => call<UserRow[]>("/admin/users");

export const postUser = (body: {
  email: string;
  full_name: string;
  password: string;
  role: "handler" | "admin";
}) =>
  call<UserRow>("/admin/users", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });

export const disableUser = (id: string) =>
  call<UserRow>(`/admin/users/${encodeURIComponent(id)}/disable`, { method: "POST" });

export type PolicyImport = {
  rows: number;
  policies: number;
  dry_run: boolean;
  created: number;
  updated: number;
  unchanged: number;
  errors: { line: number; message: string }[];
};

export const importPolicies = (csv: string, dryRun: boolean) =>
  call<PolicyImport>(`/admin/policies/import?dry_run=${dryRun}`, {
    method: "POST",
    headers: { "Content-Type": "text/csv; charset=utf-8" },
    body: csv,
  });

// --- pilote et données personnelles ---------------------------------------------------------

export type PilotState = {
  fast_track_enabled: boolean;
  fast_track_available: boolean;
  updated_by: string | null;
  updated_at: string | null;
};

export const fetchPilot = () => call<PilotState>("/admin/pilot");

export const postPilot = (enabled: boolean, reason?: string) =>
  call<PilotState>("/admin/pilot", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ fast_track_enabled: enabled, reason }),
  });

export type Erasure = { claims: number; sms: number; files: number; claim_numbers: string[] };

// Le numéro voyage dans le corps (POST), jamais dans l'URL.
export const exportSubject = (phone: string) =>
  call<Record<string, unknown>>("/admin/privacy/export", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ phone }),
  });

export const eraseSubject = (phone: string, reason: string) =>
  call<Erasure>("/admin/privacy/erase", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ phone, reason }),
  });

export const purgeExpired = () => call<Erasure>("/admin/privacy/purge", { method: "POST" });

export * from "./labels";
