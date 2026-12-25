import Link from "next/link";
import {
  CATEGORY_LABELS,
  COVERAGE_LABELS,
  DECIDED_BY_LABELS,
  DOCUMENT_LABELS,
  FLAG_LABELS,
  LOSS_TYPE_LABELS,
  SEVERITY_LABELS,
  STATUS_LABELS,
  fetchClaim,
  formatMoney,
} from "../../../lib/api";
import { ReviewForm } from "./ReviewForm";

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
  const decisions = [...c.decisions].reverse(); // la plus récente d'abord
  const latest = decisions[0];
  const latestAuto = decisions.find((d) => d.decided_by !== "human");
  const money = (v: number | null | undefined) => formatMoney(v, c.currency);
  const facts: [string, string][] = [
    ["Type", c.loss_type ? LOSS_TYPE_LABELS[c.loss_type] ?? c.loss_type : "—"],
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
    ["Satisfaction de l'assuré", c.csat_score === null ? "—" : `${c.csat_score} / 5`],
  ];

  return (
    <main>
      <Link href="/">← File des sinistres</Link>
      <h1>Sinistre {c.claim_number ?? "(brouillon)"}</h1>
      <p className="sub">
        {STATUS_LABELS[c.status] ?? c.status} · étape de conversation : {c.conversation_state ?? "—"}
      </p>
      {c.anonymized_at && (
        <p className="alert">
          Données personnelles effacées le {when(c.anonymized_at)} (droit à l'effacement ou fin de
          conservation). Seules les informations statistiques restent.
        </p>
      )}
      {c.flags.length > 0 && (
        <div className="chips">
          {c.flags.map((f) => (
            <span key={f} className="chip warn">{FLAG_LABELS[f] ?? f}</span>
          ))}
        </div>
      )}

      <h2>Triage</h2>
      {!latest ? (
        <p className="empty">Pas encore trié (déclaration en cours ou non envoyée).</p>
      ) : (
        <div className="panel">
          <div className="chips">
            <span className={`chip cat-${latest.category}`}>
              {CATEGORY_LABELS[latest.category] ?? latest.category}
            </span>
            <span className="chip">Gravité : {SEVERITY_LABELS[latest.severity] ?? latest.severity}</span>
            <span className="chip">Score de signaux : {latest.fraud_score.toFixed(2)}</span>
            <span className="chip">
              {DECIDED_BY_LABELS[latest.decided_by] ?? latest.decided_by}
              {latest.model_version ? ` · ${latest.model_version}` : ""}
            </span>
            {c.reviewed_by ? (
              <span className="chip active">Validé par {c.reviewed_by}</span>
            ) : (
              <span className="chip warn">En attente de validation</span>
            )}
          </div>
          <ul className="reasons">
            {(latestAuto ?? latest).reasons.map((r, i) => (
              <li key={i}>{r}</li>
            ))}
          </ul>
          {latest.note && <p className="card">Commentaire : {latest.note}</p>}

          <h3>Couverture</h3>
          <dl className="facts">
            <div>
              <dt>Statut</dt>
              <dd>{COVERAGE_LABELS[latest.coverage.status ?? ""] ?? "—"}</dd>
            </div>
            <div>
              <dt>Estimation des dégâts</dt>
              <dd>{money(latest.estimated_amount_minor)}</dd>
            </div>
            <div>
              <dt>Indemnité indicative</dt>
              <dd>{money(latest.payable_minor)}</dd>
            </div>
            <div>
              <dt>Garanties mobilisables</dt>
              <dd>
                {[
                  ...(latest.coverage.own_damage ?? []).map(
                    (g) => `${g.label} (franchise ${money(g.deductible_minor)})`,
                  ),
                  ...(latest.coverage.liability ?? []),
                ].join(", ") || "—"}
              </dd>
            </div>
            <div>
              <dt>Pièces à obtenir</dt>
              <dd>
                {(latest.coverage.missing_documents ?? [])
                  .map((d) => DOCUMENT_LABELS[d] ?? d)
                  .join(", ") || "—"}
              </dd>
            </div>
          </dl>
          <ul className="reasons">
            {(latest.coverage.reasons ?? []).map((r) => (
              <li key={r.code}>{r.label}</li>
            ))}
          </ul>

          <h3>Signaux ({latest.signals.length})</h3>
          {latest.signals.length === 0 ? (
            <p className="muted">Aucun signal.</p>
          ) : (
            <table>
              <tbody>
                {latest.signals.map((s) => (
                  <tr key={s.code}>
                    <td>{s.detail}</td>
                    <td className="num">{s.weight.toFixed(2)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          <p className="muted">
            Signaux et score servent à orienter la vérification ; ils ne valent pas preuve et ne
            sont jamais communiqués à l'assuré.
          </p>

          <h3>Décision du gestionnaire</h3>
          <ReviewForm claimId={c.id} closed={c.status === "closed"} />

          <h3>Historique des décisions</h3>
          <table>
            <thead>
              <tr>
                <th>Date</th>
                <th>Par</th>
                <th>Catégorie</th>
                <th>Motif / commentaire</th>
              </tr>
            </thead>
            <tbody>
              {decisions.map((d) => (
                <tr key={d.id}>
                  <td>{when(d.created_at)}</td>
                  <td>{DECIDED_BY_LABELS[d.decided_by] ?? d.decided_by}</td>
                  <td>{CATEGORY_LABELS[d.category] ?? d.category}</td>
                  <td>{d.note ?? d.reasons[0] ?? "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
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
            <li key={a.id}>
              {a.kind} · {a.mime_type}
              {a.reading && (
                <span className="muted">
                  {" "}· lu :{" "}
                  {Object.entries(a.reading)
                    .filter(([, v]) => v !== null && v !== false && !(Array.isArray(v) && !v.length))
                    .map(([k, v]) => `${k} = ${Array.isArray(v) ? v.join(", ") : String(v)}`)
                    .join(" ; ")}
                </span>
              )}
            </li>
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
