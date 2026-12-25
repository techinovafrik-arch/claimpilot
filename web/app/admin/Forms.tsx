"use client";

import { useActionState } from "react";
import { type FormState, type ImportState, createUser, uploadPolicies } from "./actions";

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
