import Link from "next/link";
import {
  CATEGORY_LABELS,
  COVERAGE_LABELS,
  FLAG_LABELS,
  LOSS_TYPE_LABELS,
  SEVERITY_LABELS,
  STATUS_LABELS,
  fetchClaims,
  fetchMarket,
  formatMoney,
} from "../lib/api";

export const dynamic = "force-dynamic";

type Search = { category?: string; status?: string; view?: string };

const CATEGORY_FILTERS = ["", ...Object.keys(CATEGORY_LABELS)];

function filterHref(current: Search, patch: Search): string {
  const merged = { ...current, ...patch };
  const qs = new URLSearchParams();
  for (const [k, v] of Object.entries(merged)) if (v) qs.set(k, v);
  return qs.size ? `/?${qs.toString()}` : "/";
}

export default async function QueuePage({ searchParams }: { searchParams: Promise<Search> }) {
  const search = await searchParams;
  const view = search.view === "recent" ? "recent" : "queue";
  const category = CATEGORY_LABELS[search.category ?? ""] ? search.category : undefined;
  const [market, claims] = await Promise.all([
    fetchMarket(),
    fetchClaims({ view, category, status: search.status }),
  ]);
  const currency = market.ok ? market.data.currency : "XOF";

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

      <div className="toolbar">
        <span>
          <Link href={filterHref(search, { view: "queue" })} className={view === "queue" ? "on" : ""}>
            À traiter
          </Link>
          {" · "}
          <Link href={filterHref(search, { view: "recent" })} className={view === "recent" ? "on" : ""}>
            Toutes (dont conversations en cours)
          </Link>
        </span>
        <span className="chips inline">
          {CATEGORY_FILTERS.map((c) => (
            <Link
              key={c || "all"}
              href={filterHref(search, { category: c || undefined })}
              className={`chip ${(category ?? "") === c ? "active" : ""} cat-${c}`}
            >
              {c ? CATEGORY_LABELS[c] : "Toutes catégories"}
            </Link>
          ))}
        </span>
      </div>

      {!claims.ok ? (
        <p className="alert">{claims.error}</p>
      ) : claims.data.length === 0 ? (
        <p className="empty">Aucune déclaration pour ces filtres.</p>
      ) : (
        <table>
          <thead>
            <tr>
              <th>N° sinistre</th>
              <th>Triage</th>
              <th>Gravité</th>
              <th>Type</th>
              <th>Couverture</th>
              <th>Estimation</th>
              <th>Signaux</th>
              <th>Alertes</th>
              <th>Statut</th>
              <th>Reçu le</th>
            </tr>
          </thead>
          <tbody>
            {claims.data.map((c) => (
              <tr key={c.id}>
                <td>
                  <Link href={`/claims/${c.id}`}>{c.claim_number ?? "Brouillon"}</Link>
                  <div className="muted">{c.policy_number ?? "contrat ?"}</div>
                </td>
                <td>
                  {c.triage_category ? (
                    <span className={`chip cat-${c.triage_category}`}>
                      {CATEGORY_LABELS[c.triage_category] ?? c.triage_category}
                    </span>
                  ) : (
                    "—"
                  )}
                  {c.reviewed_by && <div className="muted">validé · {c.reviewed_by}</div>}
                </td>
                <td>{c.severity ? SEVERITY_LABELS[c.severity] ?? c.severity : "—"}</td>
                <td>{c.loss_type ? LOSS_TYPE_LABELS[c.loss_type] ?? c.loss_type : "—"}</td>
                <td>{c.coverage_status ? COVERAGE_LABELS[c.coverage_status] ?? c.coverage_status : "—"}</td>
                <td>{formatMoney(c.estimated_amount_minor, currency)}</td>
                <td>{c.fraud_score === null ? "—" : c.fraud_score.toFixed(2)}</td>
                <td>
                  {c.flags.length === 0
                    ? "—"
                    : c.flags.map((f) => (
                        <span key={f} className="chip warn">{FLAG_LABELS[f] ?? f}</span>
                      ))}
                </td>
                <td>{STATUS_LABELS[c.status] ?? c.status}</td>
                <td>{new Date(c.created_at).toLocaleString("fr-FR")}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </main>
  );
}
