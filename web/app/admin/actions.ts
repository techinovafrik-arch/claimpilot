"use server";

import { revalidatePath } from "next/cache";
import { type PolicyImport, disableUser, importPolicies, postUser } from "../../lib/api";

export type FormState = { ok: boolean; message: string } | null;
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
