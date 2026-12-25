import Link from "next/link";
import { FLAG_LABELS, STATUS_LABELS, fetchClaims, fetchMarket } from "../lib/api";

export const dynamic = "force-dynamic";

const CATEGORY_LABELS: Record<string, string> = {
  simple: "Simple",
  complex: "Complexe",
  priority: "Prioritaire",
  potential_fraud: "Fraude potentielle",
};

export default async function QueuePage() {
  const [market, claims] = await Promise.all([fetchMarket(), fetchClaims()]);

  return (
    <main>
      <div className="head">
        <h1>File des sinistres</h1>
        <Link href="/demo" className="button">Tester le chat de déclaration</Link>
      </div>
      {market.ok ? (
        <>
          <p className="sub">
            Marché : {market.data.name} · {market.data.currency} · {market.data.timezone} ·
            Données : {market.data.data_protection.authority}
          </p>
          <div className="chips">
            {market.data.channels.map((c) => (
              <span key={c.channel} className={`chip ${c.status === "active" ? "active" : ""}`}>
                {c.channel} {c.status === "planned" ? "(prévu)" : ""}
              </span>
            ))}
          </div>
        </>
      ) : (
        <p className="alert">{market.error}</p>
      )}

      <h2>Déclarations</h2>
      {!claims.ok ? (
        <p className="alert">{claims.error}</p>
      ) : claims.data.length === 0 ? (
        <p className="empty">Aucune déclaration pour l'instant.</p>
      ) : (
        <table>
          <thead>
            <tr>
              <th>N° sinistre</th>
              <th>Contrat</th>
              <th>Canal</th>
              <th>Statut</th>
              <th>Alertes</th>
              <th>Triage</th>
              <th>Reçu le</th>
            </tr>
          </thead>
          <tbody>
            {claims.data.map((c) => (
              <tr key={c.id}>
                <td>
                  <Link href={`/claims/${c.id}`}>{c.claim_number ?? "Brouillon"}</Link>
                </td>
                <td>{c.policy_number ?? "—"}</td>
                <td>{c.channel}</td>
                <td>{STATUS_LABELS[c.status] ?? c.status}</td>
                <td>
                  {c.flags.length === 0
                    ? "—"
                    : c.flags.map((f) => (
                        <span key={f} className="chip warn">{FLAG_LABELS[f] ?? f}</span>
                      ))}
                </td>
                <td>{c.triage_category ? CATEGORY_LABELS[c.triage_category] : "—"}</td>
                <td>{new Date(c.created_at).toLocaleString("fr-FR")}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </main>
  );
}
