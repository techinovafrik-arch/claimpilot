"use client";

import Link from "next/link";
import { useState, useTransition } from "react";
import { sendDemoMessage } from "./actions";

type Line = { from: "me" | "agent" | "error"; text: string };

const DEMO_PHONES = [
  { label: "Client démo (contrat actif)", value: "+2250700000001" },
  { label: "Contrat expiré", value: "+2250500000002" },
  { label: "Numéro inconnu", value: "" },
];

const newUser = () => `demo-${Math.random().toString(36).slice(2, 8)}`;

export default function Chat() {
  const [user, setUser] = useState(newUser);
  const [phone, setPhone] = useState(DEMO_PHONES[0].value);
  const [lines, setLines] = useState<Line[]>([]);
  const [text, setText] = useState("");
  const [claimId, setClaimId] = useState<string | null>(null);
  const [state, setState] = useState<string>("—");
  const [pending, startTransition] = useTransition();

  function send(message: string) {
    if (!message.trim() || pending) return;
    setLines((l) => [...l, { from: "me", text: message }]);
    setText("");
    startTransition(async () => {
      const res = await sendDemoMessage({ user, text: message, phone });
      if (!res.ok) {
        setLines((l) => [...l, { from: "error", text: res.error }]);
        return;
      }
      setLines((l) => [...l, ...res.data.replies.map((r) => ({ from: "agent" as const, text: r }))]);
      setState(res.data.state);
      setClaimId(res.data.claim_id);
    });
  }

  function restart() {
    setUser(newUser());
    setLines([]);
    setClaimId(null);
    setState("—");
  }

  return (
    <>
      <div className="toolbar">
        <label>
          Numéro simulé{" "}
          <select value={phone} onChange={(e) => setPhone(e.target.value)} disabled={lines.length > 0}>
            {DEMO_PHONES.map((p) => (
              <option key={p.label} value={p.value}>{p.label}</option>
            ))}
          </select>
        </label>
        <span className="sub">Étape : {state}</span>
        {claimId && <Link href={`/claims/${claimId}`}>Voir le dossier</Link>}
        <button type="button" onClick={restart}>Nouvelle conversation</button>
      </div>

      <div className="thread">
        {lines.length === 0 && (
          <p className="empty">Écrivez « Bonjour » pour commencer la déclaration.</p>
        )}
        {lines.map((l, i) => (
          <div key={i} className={`bubble ${l.from === "me" ? "me" : ""} ${l.from === "error" ? "err" : ""}`}>
            {l.text}
          </div>
        ))}
        {pending && <div className="bubble typing">…</div>}
      </div>

      <form
        className="composer"
        onSubmit={(e) => {
          e.preventDefault();
          send(text);
        }}
      >
        <input
          value={text}
          onChange={(e) => setText(e.target.value)}
          placeholder="Votre message (ex. : un taxi m'a percuté hier vers 18h)"
          maxLength={4000}
          autoFocus
        />
        <button type="submit" disabled={pending || !text.trim()}>Envoyer</button>
      </form>
    </>
  );
}
