import type { Metadata } from "next";
import Link from "next/link";
import type { ReactNode } from "react";
import { fetchMe } from "../lib/api";
import { logout } from "./login/actions";
import "./globals.css";

export const metadata: Metadata = {
  title: "ClaimPilot — Back-office sinistres",
  description: "File des déclarations de sinistres traitées par l'agent ClaimPilot",
};

export default async function RootLayout({ children }: { children: ReactNode }) {
  const me = await fetchMe();
  return (
    <html lang="fr">
      <body>
        <nav className="topbar">
          <Link href="/" className="brand">ClaimPilot</Link>
          {me && (
            <>
              <Link href="/">File</Link>
              <Link href="/kpi">Indicateurs</Link>
              <Link href="/sms">SMS</Link>
              {me.role === "admin" && <Link href="/admin">Administration</Link>}
              <span className="spacer" />
              <span className="muted">
                {me.name}
                {me.kind !== "user" && " (accès sans compte)"}
              </span>
              {me.kind === "user" && (
                <form action={logout}>
                  <button type="submit" className="secondary small">Se déconnecter</button>
                </form>
              )}
            </>
          )}
        </nav>
        {children}
      </body>
    </html>
  );
}
