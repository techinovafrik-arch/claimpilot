import Link from "next/link";
import {
  CATEGORY_LABELS,
  COVERAGE_LABELS,
  type Kpis,
  fetchKpis,
  fetchMarket,
  formatMoney,
} from "../../lib/api";

export const dynamic = "force-dynamic";

const PERIODS = [7, 30, 90];
const CHANNEL_LABELS: Record<string, string> = {
  whatsapp: "WhatsApp",
  sms: "SMS / USSD",
  web: "Web (démo)",
  voice: "Voix",
};
const SMS_PURPOSE_LABELS: Record<string, string> = {
  ack: "Accusés de réception",
  reply: "Réponses de l'agent",
  reminder: "Relances",
  status_approved: "Prise en charge",
  status_closed: "Clôture",
};
const CSAT_LABELS: Record<string, string> = {
  "1": "1 — mauvais",
  "2": "2",
  "3": "3",
  "4": "4",
  "5": "5 — excellent",
};

const pct = (v: number | null) => (v === null ? "—" : `${Math.round(v * 100)} %`);
const num = (v: number | null, unit: string) =>
  v === null ? "—" : `${v.toLocaleString("fr-FR")} ${unit}`;

function Tile({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return (
    <div className="tile">
      <div className="label">{label}</div>
      <div className="value">{value}</div>
      {hint && <div className="hint">{hint}</div>}
    </div>
  );
}

function Bars({ data, labels }: { data: Record<string, number>; labels: Record<string, string> }) {
  const entries = Object.entries(data).sort((a, b) => b[1] - a[1]);
  if (entries.length === 0) return <p className="empty">Aucune donnée sur la période.</p>;
  const max = Math.max(...entries.map(([, n]) => n));
  return (
    <div className="bars">
      {entries.map(([key, n]) => (
        <div key={key} style={{ display: "contents" }}>
          <span>{labels[key] ?? key}</span>
          <div className="track">
            <div className="fill" style={{ width: `${(n / max) * 100}%` }} />
          </div>
          <span className="n">{n}</span>
        </div>
      ))}
    </div>
  );
}

export default async function KpiPage({
  searchParams,
}: {
  searchParams: Promise<{ days?: string }>;
}) {
  const { days: raw } = await searchParams;
  const days = PERIODS.includes(Number(raw)) ? Number(raw) : 30;
  const [kpis, market] = await Promise.all([fetchKpis(days), fetchMarket()]);
  const currency = market.ok ? market.data.currency : "XOF";

  return (
    <main>
      <div className="head">
        <h1>Indicateurs du pilote</h1>
        <span className="chips inline">
          {PERIODS.map((p) => (
            <Link key={p} href={`/kpi?days=${p}`} className={`chip ${p === days ? "active" : ""}`}>
              {p} jours
            </Link>
          ))}
        </span>
      </div>
      {kpis.ok ? <KpiBody k={kpis.data} currency={currency} /> : <p className="alert">{kpis.error}</p>}
    </main>
  );
}

function KpiBody({ k, currency }: { k: Kpis; currency: string }) {
  const maxDay = Math.max(1, ...k.daily.map((d) => d.submitted));
  return (
    <>
      <h2>Déclaration</h2>
      <div className="tiles">
        <Tile label="Déclarations complètes" value={String(k.submitted)} hint={`${k.started} commencées`} />
        <Tile label="Taux d'achèvement" value={pct(k.completion_rate)} />
        <Tile label="Abandons (> 24 h)" value={String(k.abandoned)} hint="relancés une fois par SMS" />
        <Tile label="Durée médiane de déclaration" value={num(k.median_minutes_to_declare, "min")} />
        <Tile
          label="Satisfaction (1 à 5)"
          value={k.csat_average === null ? "—" : k.csat_average.toLocaleString("fr-FR")}
          hint={`${k.csat_responses} réponse(s) · ${pct(k.csat_response_rate)} de réponse`}
        />
      </div>

      <h2>Triage et revue</h2>
      <div className="tiles">
        <Tile label="Candidats traitement rapide" value={pct(k.simple_rate)} hint="catégorie « simple »" />
        <Tile label="Passés en voie rapide" value={String(k.fast_tracked)} hint="interrupteur du pilote" />
        <Tile label="Escaladés" value={String(k.escalated)} hint="blessés, montants, fraude" />
        <Tile label="Revus par un gestionnaire" value={pct(k.review_rate)} hint={`${k.reviewed} dossiers`} />
        <Tile label="Délai médian de revue" value={num(k.median_hours_to_review, "h")} />
        <Tile
          label="Désaccord gestionnaire / IA"
          value={pct(k.disagreement_rate)}
          hint="revues qui changent la catégorie"
        />
      </div>

      <h2>Montants (estimations)</h2>
      <div className="tiles">
        <Tile label="Dégâts estimés" value={formatMoney(k.estimated_total_minor, currency)} />
        <Tile label="Indemnisable après franchises" value={formatMoney(k.payable_total_minor, currency)} />
      </div>

      <h2>Déclarations par jour</h2>
      <div className="spark" role="img" aria-label="Déclarations complètes par jour">
        {k.daily.map((d) => (
          <div
            key={d.day}
            className={`col ${d.submitted === 0 ? "zero" : ""}`}
            style={{ height: `${(d.submitted / maxDay) * 100}%` }}
            title={`${new Date(d.day).toLocaleDateString("fr-FR")} : ${d.submitted}`}
          />
        ))}
      </div>

      <div className="cols">
        <div>
          <h2>Par canal</h2>
          <Bars data={k.by_channel} labels={CHANNEL_LABELS} />
          <h2>Par catégorie</h2>
          <Bars data={k.by_category} labels={CATEGORY_LABELS} />
          <h2>Notes de satisfaction</h2>
          <Bars
            data={Object.fromEntries(Object.entries(k.csat_distribution).filter(([, n]) => n > 0))}
            labels={CSAT_LABELS}
          />
        </div>
        <div>
          <h2>Couverture</h2>
          <Bars data={k.by_coverage} labels={COVERAGE_LABELS} />
          <h2>SMS envoyés</h2>
          <Bars data={k.sms_by_purpose} labels={SMS_PURPOSE_LABELS} />
          {k.sms_failed > 0 && <p className="err">{k.sms_failed} SMS en échec sur la période.</p>}
        </div>
      </div>
    </>
  );
}
