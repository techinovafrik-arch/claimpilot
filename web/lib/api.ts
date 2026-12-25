// Client minimal de l'API ClaimPilot (appelé côté serveur uniquement).

const API_URL = process.env.CLAIMPILOT_API_URL ?? "http://localhost:8000";

export type Market = {
  code: string;
  name: string;
  currency: string;
  timezone: string;
  default_locale: string;
  channels: { channel: string; status: "active" | "planned" }[];
  data_protection: { law: string; authority: string };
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
  attachments: { id: string; kind: string; mime_type: string }[];
  conversation_state: string | null;
  transcript: { role: string; content: string; created_at: string }[];
};

export type DevChatReply = { replies: string[]; state: string; claim_id: string | null };

export type Result<T> = { ok: true; data: T } | { ok: false; error: string };

async function call<T>(path: string, init?: RequestInit): Promise<Result<T>> {
  try {
    const res = await fetch(`${API_URL}${path}`, { cache: "no-store", ...init });
    if (!res.ok) return { ok: false, error: `HTTP ${res.status} sur ${path}` };
    return { ok: true, data: (await res.json()) as T };
  } catch {
    return { ok: false, error: `API injoignable (${API_URL})` };
  }
}

export const fetchMarket = () => call<Market>("/market");
export const fetchClaims = () => call<ClaimSummary[]>("/claims");
export const fetchClaim = (id: string) => call<ClaimDetail>(`/claims/${encodeURIComponent(id)}`);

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

export const STATUS_LABELS: Record<string, string> = {
  draft: "Brouillon",
  collecting: "En cours de déclaration",
  submitted: "Déclaré",
  triaged: "Trié",
  escalated: "Escaladé (humain)",
  closed: "Clôturé",
};

export const FLAG_LABELS: Record<string, string> = {
  injury: "Blessé(s)",
  handoff_requested: "Demande de conseiller",
  policy_not_identified: "Contrat non identifié",
  policy_not_in_force_on_loss_date: "Contrat non en vigueur",
  possibly_late_declaration: "Déclaration tardive ?",
  time_unknown: "Heure inconnue",
};
