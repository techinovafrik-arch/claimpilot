import Link from "next/link";
import { FLAG_LABELS, STATUS_LABELS, fetchClaim } from "../../../lib/api";

export const dynamic = "force-dynamic";

const yesNo = (v: boolean | null) => (v === null ? "—" : v ? "Oui" : "Non");
const when = (v: string | null) => (v ? new Date(v).toLocaleString("fr-FR") : "—");

const ROLE_LABELS: Record<string, string> = {
  user: "Assuré",
  agent: "Agent",
  human_handler: "Conseiller",
  system: "Système",
};

export default async function ClaimPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  const claim = await fetchClaim(id);

  if (!claim.ok) {
    return (
      <main>
        <Link href="/">← File des sinistres</Link>
        <p className="alert">{claim.error}</p>
      </main>
    );
  }
  const c = claim.data;
  const facts: [string, string][] = [
    ["Contrat", c.policy_number ?? "—"],
    ["Date / heure", when(c.occurred_at)],
    ["Lieu", c.location_text ?? "—"],
    ["Blessés", yesNo(c.has_injuries)],
    ["Tiers impliqué", yesNo(c.third_party_involved)],
    ["Plaque du tiers", c.third_party_plate ?? "—"],
    ["Constat / PV", yesNo(c.police_report_available)],
    ["Véhicule roulant", yesNo(c.vehicle_drivable)],
    ["Canal", c.channel],
    ["Déclaré le", when(c.submitted_at)],
  ];

  return (
    <main>
      <Link href="/">← File des sinistres</Link>
      <h1>Sinistre {c.claim_number ?? "(brouillon)"}</h1>
      <p className="sub">
        {STATUS_LABELS[c.status] ?? c.status} · étape de conversation : {c.conversation_state ?? "—"}
      </p>
      {c.flags.length > 0 && (
        <div className="chips">
          {c.flags.map((f) => (
            <span key={f} className="chip warn">{FLAG_LABELS[f] ?? f}</span>
          ))}
        </div>
      )}

      <h2>Faits déclarés</h2>
      <dl className="facts">
        {facts.map(([k, v]) => (
          <div key={k}>
            <dt>{k}</dt>
            <dd>{v}</dd>
          </div>
        ))}
      </dl>
      <h2>Récit</h2>
      <p className="card">{c.description ?? "—"}</p>

      <h2>Pièces jointes ({c.attachments.length})</h2>
      {c.attachments.length === 0 ? (
        <p className="empty">Aucune pièce jointe.</p>
      ) : (
        <ul>
          {c.attachments.map((a) => (
            <li key={a.id}>{a.kind} · {a.mime_type}</li>
          ))}
        </ul>
      )}

      <h2>Conversation</h2>
      <div className="thread">
        {c.transcript.map((m, i) => (
          <div key={i} className={`bubble ${m.role === "user" ? "me" : ""}`}>
            <small>{ROLE_LABELS[m.role] ?? m.role}</small>
            {m.content}
          </div>
        ))}
      </div>
    </main>
  );
}
