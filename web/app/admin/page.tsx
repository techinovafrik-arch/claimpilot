import { redirect } from "next/navigation";
import { fetchMe, fetchUsers } from "../../lib/api";
import { deactivate } from "./actions";
import { CreateUserForm, ImportPoliciesForm } from "./Forms";

export const dynamic = "force-dynamic";

export default async function AdminPage() {
  const me = await fetchMe();
  if (!me) redirect("/login");
  if (me.role !== "admin") return <main><p className="alert">Réservé aux administrateurs.</p></main>;
  const users = await fetchUsers();

  return (
    <main>
      <h1>Administration</h1>

      <h2>Comptes des gestionnaires</h2>
      {!users.ok ? (
        <p className="alert">{users.error}</p>
      ) : users.data.length === 0 ? (
        <p className="empty">
          Aucun compte : l'accès sans compte depuis ce poste s'arrête dès le premier compte créé.
        </p>
      ) : (
        <table>
          <thead>
            <tr>
              <th>Nom</th>
              <th>Email</th>
              <th>Rôle</th>
              <th>Dernière connexion</th>
              <th>État</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {users.data.map((u) => (
              <tr key={u.id}>
                <td>{u.full_name}</td>
                <td>{u.email}</td>
                <td>{u.role === "admin" ? "Administrateur" : "Gestionnaire"}</td>
                <td>{u.last_login_at ? new Date(u.last_login_at).toLocaleString("fr-FR") : "—"}</td>
                <td>{u.active ? "Actif" : "Désactivé"}</td>
                <td>
                  {u.active && u.id !== me.user_id && (
                    <form action={deactivate.bind(null, u.id)}>
                      <button type="submit" className="secondary small">Désactiver</button>
                    </form>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <h3>Nouveau compte</h3>
      <CreateUserForm />

      <h2>Import des contrats</h2>
      <p className="sub">
        Une ligne par garantie : numero_police ; produit ; titulaire ; telephone ; immatriculation ;
        date_debut ; date_fin ; statut ; garantie ; capital ; franchise. Modèle :
        <code> api/samples/contrats_exemple.csv</code>. L'import est tout ou rien et peut être
        relancé sans créer de doublons.
      </p>
      <ImportPoliciesForm />
    </main>
  );
}
