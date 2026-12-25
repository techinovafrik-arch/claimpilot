"use server";

import { revalidatePath } from "next/cache";
import { postDevSms, postDevUssd, postReminders } from "../../lib/api";

export type SimState = {
  ok: boolean;
  message: string;
  ussd?: string; // dernier écran affiché (CON … / END …)
  session?: string;
  path?: string; // choix cumulés, séparés par « * »
} | null;

export async function sendSms(_prev: SimState, form: FormData): Promise<SimState> {
  const from = String(form.get("phone") ?? "").trim().slice(0, 32);
  const text = String(form.get("text") ?? "").slice(0, 2000);
  if (!from || !text.trim()) return { ok: false, message: "Numéro et message requis." };
  const res = await postDevSms(from, text);
  if (!res.ok) return { ok: false, message: res.error };
  revalidatePath("/sms");
  return { ok: true, message: `${res.data.replies.length} réponse(s) envoyée(s) par SMS.` };
}

// Une session USSD = un identifiant ; le texte cumule les choix séparés par « * ».
export async function dialUssd(prev: SimState, form: FormData): Promise<SimState> {
  const phone = String(form.get("phone") ?? "").trim().slice(0, 32);
  if (!phone) return { ok: false, message: "Numéro requis." };
  const choice = String(form.get("choice") ?? "").trim().slice(0, 10);
  const fresh = form.get("dial") !== null || !prev?.session || prev.ussd?.startsWith("END");
  const session = fresh ? crypto.randomUUID() : prev!.session!;
  const text = fresh ? "" : [prev?.path, choice].filter(Boolean).join("*");
  const res = await postDevUssd(session, phone, text);
  if (!res.ok) return { ok: false, message: res.error };
  revalidatePath("/sms");
  return { ok: true, message: "", ussd: res.data.reply, session, path: text };
}

export async function runReminders(_prev: SimState): Promise<SimState> {
  const res = await postReminders();
  if (!res.ok) return { ok: false, message: res.error };
  revalidatePath("/sms");
  return { ok: true, message: `${res.data.sent} relance(s) envoyée(s).` };
}
