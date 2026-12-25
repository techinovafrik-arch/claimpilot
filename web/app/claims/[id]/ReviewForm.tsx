"use client";

import { useActionState, useState } from "react";
import { CATEGORY_LABELS } from "../../../lib/api";
import { type ActionState, retriage, submitReview } from "./actions";

export function ReviewForm({ claimId, closed }: { claimId: string; closed: boolean }) {
  const [action, setAction] = useState("approve");
  const [state, formAction, pending] = useActionState<ActionState, FormData>(
    submitReview.bind(null, claimId),
    null,
  );
  const [triageState, triageAction, triagePending] = useActionState<ActionState, FormData>(
    retriage.bind(null, claimId),
    null,
  );

  if (closed) return <p className="empty">Dossier clôturé.</p>;
  const noteRequired = action !== "approve";

  return (
    <div className="review">
      <form action={formAction} className="card form">
        <label>
          Gestionnaire
          <input name="handler" required maxLength={100} placeholder="Votre nom" />
        </label>
        <label>
          Décision
          <select name="action" value={action} onChange={(e) => setAction(e.target.value)}>
            <option value="approve">Valider la proposition</option>
            <option value="reclassify">Reclasser</option>
            <option value="close">Clôturer le dossier</option>
          </select>
        </label>
        {action === "reclassify" && (
          <label>
            Nouvelle catégorie
            <select name="category" required defaultValue="">
              <option value="" disabled>Choisir…</option>
              {Object.entries(CATEGORY_LABELS).map(([k, v]) => (
                <option key={k} value={k}>{v}</option>
              ))}
            </select>
          </label>
        )}
        <label className="wide">
          Commentaire {noteRequired ? "(obligatoire)" : "(facultatif)"}
          <textarea name="note" rows={3} maxLength={2000} required={noteRequired} />
        </label>
        <div className="wide row">
          <button type="submit" disabled={pending}>
            {pending ? "Enregistrement…" : "Enregistrer la décision"}
          </button>
          {state && <span className={state.ok ? "ok" : "err"}>{state.message}</span>}
        </div>
      </form>
      <form action={triageAction} className="row">
        <button type="submit" className="secondary" disabled={triagePending}>
          {triagePending ? "Triage en cours…" : "Relancer le triage automatique"}
        </button>
        {triageState && (
          <span className={triageState.ok ? "ok" : "err"}>{triageState.message}</span>
        )}
      </form>
    </div>
  );
}
