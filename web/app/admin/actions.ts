"use server";

import { revalidatePath } from "next/cache";
import {
  type PolicyImport,
  disableUser,
  eraseSubject,
  exportSubject,
  importPolicies,
  postPilot,
  postUser,
  purgeExpired,
} from "../../lib/api";

export type FormState = { ok: boolean; message: string } | null;
export type ExportState = { ok: boolean; message: string; json?: string } | null;

const clean = (error: string) => error.replace(/^HTTP \d+ : /, "");

export async function togglePilot(_prev: FormState, form: FormData): Promise<FormState> {
  const enable = form.get("enable") === "1";
  const reason = String(form.get("reason") ?? "").trim().slice(0, 300) || undefined;
  const res = await postPilot(enable, reason);
  if (!res.ok) return { ok: false, message: clean(res.error) };
  revalidatePath("/admin");
  return {
    ok: true,
    message: enable
      ? "Voie rapide allumée pour les dossiers simples et couverts."
      : "Voie rapide coupée : tous les dossiers passent par un gestionnaire.",
  };
}

export async function exportData(_prev: ExportState, form: FormData): Promise<ExportState> {
  const phone = String(form.get("phone") ?? "").trim().slice(0, 32);
  const res = await exportSubject(phone);
  if (!res.ok) return { ok: false, message: clean(res.error) };
  const claims = Array.isArray(res.data.claims) ? res.data.claims.length : 0;
  return {
    ok: true,
    message: `${claims} dossier(s) trouvé(s). Le fichier est prêt à être transmis à la personne.`,
    json: JSON.stringify(res.data, null, 2),
  };
}

export async function eraseData(_prev: FormState, form: FormData): Promise<FormState> {
  if (String(form.get("confirm") ?? "").trim().toUpperCase() !== "EFFACER") {
    return { ok: false, message: "Tapez EFFACER pour confirmer : l'opération est irréversible." };
  }
  const res = await eraseSubject(
    String(form.get("phone") ?? "").trim().slice(0, 32),
    String(form.get("reason") ?? "").trim().slice(0, 300),
  );
  if (!res.ok) return { ok: false, message: clean(res.error) };
  const r = res.data;
  return {
    ok: true,
    message: `Effacé : ${r.claims} dossier(s), ${r.sms} SMS, ${r.files} fichier(s).`,
  };
}

export async function runPurge(_prev: FormState): Promise<FormState> {
  const res = await purgeExpired();
  if (!res.ok) return { ok: false, message: clean(res.error) };
  const r = res.data;
  return {
    ok: true,
    message: `Conservation échue : ${r.claims} dossier(s) et ${r.sms} SMS anonymisés.`,
  };
}
export type ImportState = { ok: boolean; message: string; report?: PolicyImport } | null;

export async function createUser(_prev: FormState, form: FormData): Promise<FormState> {
  const role = form.get("role") === "admin" ? "admin" : "handler";
  const res = await postUser({
    email: String(form.get("email") ?? "").trim().slice(0, 254),
    full_name: String(form.get("full_name") ?? "").trim().slice(0, 100),
    password: String(form.get("password") ?? "").slice(0, 200),
    role,
  });
  if (!res.ok) return { ok: false, message: res.error.replace(/^HTTP \d+ : /, "") };
  revalidatePath("/admin");
  return { ok: true, message: `Compte créé pour ${res.data.email}.` };
}

export async function deactivate(userId: string): Promise<void> {
  await disableUser(userId);
  revalidatePath("/admin");
}

export async function uploadPolicies(_prev: ImportState, form: FormData): Promise<ImportState> {
  const file = form.get("file");
  if (!(file instanceof File) || file.size === 0) {
    return { ok: false, message: "Choisissez un fichier CSV." };
  }
  const dryRun = form.get("apply") === null;
  const res = await importPolicies(await file.text(), dryRun);
  if (!res.ok) return { ok: false, message: res.error };
  const r = res.data;
  if (r.errors.length) {
    return { ok: false, message: `${r.errors.length} erreur(s) : rien n'a été importé.`, report: r };
  }
  const message = r.dry_run
    ? `Fichier valide : ${r.policies} contrat(s) sur ${r.rows} ligne(s). Cliquez sur « Importer ».`
    : `Import terminé : ${r.created} créé(s), ${r.updated} mis à jour, ${r.unchanged} inchangé(s).`;
  return { ok: true, message, report: r };
}
