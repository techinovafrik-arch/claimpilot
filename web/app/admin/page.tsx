import { redirect } from "next/navigation";
import { fetchMarket, fetchMe, fetchPilot, fetchUsers } from "../../lib/api";
import { deactivate } from "./actions";
import {
  CreateUserForm,
  EraseForm,
  ExportForm,
  ImportPoliciesForm,
  PilotForm,
  PurgeForm,
} from "./Forms";

export const dynamic = "force-dynamic";

export default async function AdminPage() {
  const me = await fetchMe();
  if (!me) redirect("/login");
  if (me.role !== "admin") return <main><p className="alert">Réservé aux administrateurs.</p></main>;
  const [users, pilot, market] = await Promise.all([fetchUsers(), fetchPilot(), fetchMarket()]);
  const dp = market.ok ? market.data.data_protection : null;

  return (
    <main>
      <h1>Administration</h1>

      <h2>Interrupteur du pilote</h2>
      {!pilot.ok ? (
        <p className="alert">{pilot.error}</p>
      ) : (
        <>
          <p className={pilot.data.fast_track_enabled ? "ok" : "sub"}>
            Voie rapide : <strong>{pilot.data.fast_track_enabled ? "allumée" : "coupée"}</strong>
            {pilot.data.updated_at &&
              ` — modifié le ${new Date(pilot.data.updated_at).toLocaleString("fr-FR")}` +
                ` (${pilot.data.updated_by})`}
          </p>
          <p className="sub">
            Allumée, un dossier classé « simple » et couvert reçoit tout de suite les étapes
            suivantes (pièces, devis). Aucune indemnité n'est annoncée : un gestionnaire valide
            toujours la prise en charge. Coupée, tout passe par la file des gestionnaires.
          </p>
          {!pilot.data.fast_track_available && (
            <p className="alert">Ce marché n'a pas de textes de voie rapide.</p>
          )}
          <PilotForm
            enabled={pilot.data.fast_track_enabled}
            available={pilot.data.fast_track_available}
          />
        </>
      )}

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

      <h2>Données personnelles{dp ? ` (${dp.authority})` : ""}</h2>
      <p className="sub">
        Chaque action est enregistrée dans le journal d'audit, avec le numéro masqué.
        {dp &&
          ` Conservation : ${Math.round(dp.retention_days / 365)} ans pour les dossiers déclarés,` +
            ` ${dp.draft_retention_days} jours pour les déclarations jamais envoyées.`}
      </p>
      <h3>Droit d'accès : exporter les données d'une personne</h3>
      <ExportForm />
      <h3>Droit à l'effacement</h3>
      <p className="sub">
        Efface récit, lieu, messages, photos et numéros ; garde le numéro de dossier et les
        statistiques. Refusé tant qu'un dossier déclaré n'est pas clôturé. Irréversible.
      </p>
      <EraseForm />
      <h3>Durées de conservation</h3>
      <p className="sub">
        S'applique aussi chaque nuit via <code>python -m claimpilot.cli purge-expired</code> (à
        planifier sur le serveur).
      </p>
      <PurgeForm />
    </main>
  );
}
