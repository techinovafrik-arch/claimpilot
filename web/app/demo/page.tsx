import Link from "next/link";
import Chat from "./Chat";

export default function DemoPage() {
  return (
    <main className="narrow">
      <Link href="/">← File des sinistres</Link>
      <h1>Démo : déclaration par chat</h1>
      <p className="sub">
        Simule la conversation WhatsApp (canal de démo, actif uniquement en local). Les photos et
        notes vocales passent par le vrai webhook WhatsApp.
      </p>
      <Chat />
    </main>
  );
}
