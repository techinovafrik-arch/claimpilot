"use client";

import { useActionState } from "react";
import { type SimState, dialUssd, runReminders, sendSms } from "./actions";

const DEFAULT_PHONE = "0700000001"; // titulaire fictif de CI-AUTO-0001

export function Simulator({ isAdmin }: { isAdmin: boolean }) {
  const [sms, smsAction, smsPending] = useActionState<SimState, FormData>(sendSms, null);
  const [ussd, ussdAction, ussdPending] = useActionState<SimState, FormData>(dialUssd, null);
  const [rem, remAction, remPending] = useActionState<SimState, FormData>(runReminders, null);
  const ussdOpen = ussd?.ussd?.startsWith("CON");

  return (
    <div className="cols">
      <div>
        <h2>SMS entrant (simulé)</h2>
        <form action={smsAction} className="card form">
          <label className="wide">
            Numéro de l'assuré
            <input name="phone" defaultValue={DEFAULT_PHONE} maxLength={32} required />
          </label>
          <label className="wide">
            Message
            <textarea name="text" rows={2} maxLength={2000} required placeholder="Bonjour" />
          </label>
          <div className="wide row">
            <button type="submit" disabled={smsPending}>
              {smsPending ? "Envoi…" : "Envoyer le SMS"}
            </button>
            {sms && <span className={sms.ok ? "ok" : "err"}>{sms.message}</span>}
          </div>
        </form>
        {isAdmin && (
          <form action={remAction} className="row">
            <button type="submit" className="secondary" disabled={remPending}>
              Relancer les déclarations inachevées
            </button>
            {rem && <span className={rem.ok ? "ok" : "err"}>{rem.message}</span>}
          </form>
        )}
      </div>
      <div>
        <h2>USSD (simulé)</h2>
        <form action={ussdAction} className="card form">
          <label className="wide">
            Numéro de l'assuré
            <input name="phone" defaultValue={DEFAULT_PHONE} maxLength={32} required />
          </label>
          <div className="wide ussd" aria-live="polite">
            {ussd?.ussd ?? "Composez le code pour ouvrir le menu."}
          </div>
          {ussdOpen && (
            <label className="wide">
              Votre choix
              <input name="choice" inputMode="numeric" maxLength={10} autoFocus required />
            </label>
          )}
          <div className="wide row">
            {ussdOpen ? (
              <button type="submit" disabled={ussdPending}>Répondre</button>
            ) : (
              <button type="submit" name="dial" value="1" disabled={ussdPending}>
                Composer le code
              </button>
            )}
            {ussd && !ussd.ok && <span className="err">{ussd.message}</span>}
          </div>
        </form>
      </div>
    </div>
  );
}
