// Libellés et formats d'affichage (importables côté client comme côté serveur).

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
  fast_track: "Voie rapide",
  anonymized: "Données effacées",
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
