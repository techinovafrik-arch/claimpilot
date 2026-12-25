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

async function call<T>(path: string, init?: RequestInit): Promise<Result<T>> {
  try {
    const res = await fetch(`${API_URL}${path}`, {
      cache: "no-store",
      ...init,
      headers: { ...handlerHeaders(), ...(init?.headers as Record<string, string> | undefined) },
    });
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
    return { ok: true, data: (await res.json()) as T };
  } catch {
    return { ok: false, error: `API injoignable (${API_URL})` };
  }
}

// Clé des gestionnaires : lue côté serveur (CLAIMPILOT_HANDLER_KEY dans web/.env.local),
// jamais envoyée au navigateur. Ajoutée à chaque appel de l'API.
function handlerHeaders(): Record<string, string> {
  const key = process.env.CLAIMPILOT_HANDLER_KEY;
  return key ? { "X-Handler-Key": key } : {};
}

export const fetchMarket = () => call<Market>("/market");

export type QueueFilters = { view?: "recent" | "queue"; category?: string; status?: string };

export const fetchClaims = (filters: QueueFilters = {}) => {
  const qs = new URLSearchParams();
  for (const [k, v] of Object.entries(filters)) if (v) qs.set(k, v);
  const suffix = qs.size ? `?${qs.toString()}` : "";
  return call<ClaimSummary[]>(`/claims${suffix}`);
};
export const fetchClaim = (id: string) => call<ClaimDetail>(`/claims/${encodeURIComponent(id)}`);

export type ReviewInput = {
  handler: string;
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

export const CATEGORY_LABELS: Record<string, string> = {
  priority: "Prioritaire",
  potential_fraud: "Fraude potentielle",
  complex: "Complexe",
  simple: "Simple",
};

export const SEVERITY_LABELS: Record<string, string> = {
  low: "Faible",
  medium: "Moyenne",
  high: "Élevée",
};

export const COVERAGE_LABELS: Record<string, string> = {
  covered: "Couvert",
  partial: "Partiel",
  not_covered: "Non couvert",
  to_review: "À vérifier",
};

export const LOSS_TYPE_LABELS: Record<string, string> = {
  collision: "Accident / collision",
  theft: "Vol",
  fire: "Incendie",
  glass: "Bris de glace",
  vandalism: "Vandalisme",
  natural: "Événement naturel",
  other: "Autre",
};

export const DOCUMENT_LABELS: Record<string, string> = {
  police_report: "PV de police / gendarmerie",
  accident_report: "Constat amiable",
  theft_complaint: "Récépissé de plainte",
};

export const DECIDED_BY_LABELS: Record<string, string> = {
  ai: "IA + règles",
  rules: "Règles",
  human: "Gestionnaire",
};

export function formatMoney(minor: number | null | undefined, currency: string): string {
  if (minor === null || minor === undefined) return "—";
  const digits = new Intl.NumberFormat("fr-FR", { style: "currency", currency })
    .resolvedOptions().maximumFractionDigits ?? 0;
  return new Intl.NumberFormat("fr-FR", { style: "currency", currency }).format(
    minor / 10 ** digits,
  );
}
