import { LoginForm } from "./LoginForm";

export const dynamic = "force-dynamic";

export default function LoginPage() {
  return (
    <main className="narrow">
      <h1>Connexion gestionnaire</h1>
      <p className="sub">Chaque décision est enregistrée à votre nom dans le journal d'audit.</p>
      <LoginForm />
      <p className="muted">
        Premier démarrage : créez le compte administrateur sur le serveur avec
        <code> uv run python -m claimpilot.cli create-user --email … --name … --admin</code>
      </p>
    </main>
  );
}
