"use client";

import { useActionState } from "react";
import {
  type ExportState,
  type FormState,
  type ImportState,
  createUser,
  eraseData,
  exportData,
  runPurge,
  togglePilot,
  uploadPolicies,
} from "./actions";

function Status({ state }: { state: FormState | ExportState }) {
  return state ? <span className={state.ok ? "ok" : "err"}>{state.message}</span> : null;
}

export function PilotForm({ enabled, available }: { enabled: boolean; available: boolean }) {
  const [state, action, pending] = useActionState<FormState, FormData>(togglePilot, null);
  return (
    <form action={action} className="card form">
      <input type="hidden" name="enable" value={enabled ? "0" : "1"} />
      <label className="wide">
        Motif (facultatif, gardé dans le journal d'audit)
        <input name="reason" maxLength={300} placeholder="ex. lancement du pilote, incident du 12/01" />
      </label>
      <div className="wide row">
        <button
          type="submit"
          className={enabled ? "danger" : undefined}
          disabled={pending || (!enabled && !available)}
        >
          {enabled ? "Couper la voie rapide" : "Allumer la voie rapide"}
        </button>
        <Status state={state} />
      </div>
    </form>
  );
}

function download(json: string) {
  const url = URL.createObjectURL(new Blob([json], { type: "application/json" }));
  const a = document.createElement("a");
  a.href = url;
  a.download = `donnees-assure-${new Date().toISOString().slice(0, 10)}.json`;
  a.click();
  URL.revokeObjectURL(url);
}

export function ExportForm() {
  const [state, action, pending] = useActionState<ExportState, FormData>(exportData, null);
  return (
    <form action={action} className="card form">
      <label>
        Numéro de téléphone de la personne
        <input name="phone" required maxLength={32} placeholder="07 00 00 00 01" autoComplete="off" />
      </label>
      <div className="wide row">
        <button type="submit" className="secondary" disabled={pending}>Rechercher</button>
        {state?.json && (
          <button type="button" onClick={() => download(state.json ?? "")}>
            Télécharger (JSON)
          </button>
        )}
        <Status state={state} />
      </div>
    </form>
  );
}

export function EraseForm() {
  const [state, action, pending] = useActionState<FormState, FormData>(eraseData, null);
  return (
    <form action={action} className="card form">
      <label>
        Numéro de téléphone de la personne
        <input name="phone" required maxLength={32} autoComplete="off" />
      </label>
      <label>
        Motif (référence de la demande)
        <input name="reason" required minLength={5} maxLength={300} placeholder="courrier du 12/01" />
      </label>
      <label>
        Confirmation : tapez EFFACER
        <input name="confirm" required autoComplete="off" />
      </label>
      <div className="wide row">
        <button type="submit" className="danger" disabled={pending}>Effacer les données</button>
        <Status state={state} />
      </div>
    </form>
  );
}

export function PurgeForm() {
  const [state, action, pending] = useActionState<FormState>(runPurge, null);
  return (
    <form action={action} className="row">
      <button type="submit" className="secondary" disabled={pending}>
        Appliquer maintenant les durées de conservation
      </button>
      <Status state={state} />
    </form>
  );
}

export function CreateUserForm() {
  const [state, action, pending] = useActionState<FormState, FormData>(createUser, null);
  return (
    <form action={action} className="card form">
      <label>
        Nom affiché
        <input name="full_name" required maxLength={100} placeholder="Awa K." />
      </label>
      <label>
        Email
        <input name="email" type="email" required maxLength={254} autoComplete="off" />
      </label>
      <label>
        Mot de passe initial (12 caractères min.)
        <input
          name="password"
          type="password"
          required
          minLength={12}
          maxLength={200}
          autoComplete="new-password"
        />
      </label>
      <label>
        Rôle
        <select name="role" defaultValue="handler">
          <option value="handler">Gestionnaire</option>
          <option value="admin">Administrateur</option>
        </select>
      </label>
      <div className="wide row">
        <button type="submit" disabled={pending}>{pending ? "Création…" : "Créer le compte"}</button>
        {state && <span className={state.ok ? "ok" : "err"}>{state.message}</span>}
      </div>
    </form>
  );
}

export function ImportPoliciesForm() {
  const [state, action, pending] = useActionState<ImportState, FormData>(uploadPolicies, null);
  return (
    <form action={action} className="card form">
      <label className="wide">
        Fichier CSV (UTF-8, séparateur « ; » ou « , », 1 Mo max depuis cet écran)
        <input name="file" type="file" accept=".csv,text/csv" required />
      </label>
      <div className="wide row">
        <button type="submit" className="secondary" disabled={pending}>Vérifier</button>
        <button type="submit" name="apply" value="1" disabled={pending}>Importer</button>
        {state && <span className={state.ok ? "ok" : "err"}>{state.message}</span>}
      </div>
      {state?.report && state.report.errors.length > 0 && (
        <ul className="wide reasons">
          {state.report.errors.slice(0, 20).map((e) => (
            <li key={`${e.line}-${e.message}`}>
              Ligne {e.line} : {e.message}
            </li>
          ))}
        </ul>
      )}
    </form>
  );
}
