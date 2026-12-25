import Link from "next/link";
import { fetchMe, fetchSms } from "../../lib/api";
import { Simulator } from "./Simulator";

export const dynamic = "force-dynamic";

const PURPOSE_LABELS: Record<string, string> = {
  ack: "Accusé de réception",
  reply: "Réponse de l'agent",
  reminder: "Relance",
  inbound: "Reçu",
};

export default async function SmsPage() {
  const [rows, me] = await Promise.all([fetchSms(), fetchMe()]);
  return (
    <main>
      <h1>SMS et USSD</h1>
      <p className="sub">
        Passerelle actuelle : simulateur (aucun SMS ne part réellement). Le vrai fournisseur se
        branche côté API sans changer cet écran.
      </p>
      <Simulator isAdmin={me?.role === "admin"} />

      <h2>Journal des SMS</h2>
      {!rows.ok ? (
        <p className="alert">{rows.error}</p>
      ) : rows.data.length === 0 ? (
        <p className="empty">Aucun SMS pour l'instant.</p>
      ) : (
        <table>
          <thead>
            <tr>
              <th>Date</th>
              <th>Sens</th>
              <th>Numéro</th>
              <th>Type</th>
              <th>Message</th>
              <th>Statut</th>
              <th>Dossier</th>
            </tr>
          </thead>
          <tbody>
            {rows.data.map((m) => (
              <tr key={m.id}>
                <td>{new Date(m.created_at).toLocaleString("fr-FR")}</td>
                <td>{m.direction === "inbound" ? "← reçu" : "→ envoyé"}</td>
                <td>{m.phone}</td>
                <td>{PURPOSE_LABELS[m.purpose] ?? m.purpose}</td>
                <td style={{ whiteSpace: "pre-wrap", maxWidth: 420 }}>{m.text}</td>
                <td className={m.status === "failed" ? "status-failed" : ""}>
                  {m.status}
                  {m.error && <div className="muted">{m.error}</div>}
                </td>
                <td>{m.claim_id ? <Link href={`/claims/${m.claim_id}`}>voir</Link> : "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </main>
  );
}
