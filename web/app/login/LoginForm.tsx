"use client";

import { useActionState } from "react";
import { type LoginState, login } from "./actions";

export function LoginForm() {
  const [state, formAction, pending] = useActionState<LoginState, FormData>(login, null);
  return (
    <form action={formAction} className="card form login">
      <label className="wide">
        Email
        <input name="email" type="email" autoComplete="username" required maxLength={254} />
      </label>
      <label className="wide">
        Mot de passe
        <input
          name="password"
          type="password"
          autoComplete="current-password"
          required
          maxLength={200}
        />
      </label>
      <div className="wide row">
        <button type="submit" disabled={pending}>
          {pending ? "Connexion…" : "Se connecter"}
        </button>
        {state && <span className="err">{state.error}</span>}
      </div>
    </form>
  );
}
