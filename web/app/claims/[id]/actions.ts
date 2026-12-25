"use server";

import { revalidatePath } from "next/cache";
import { CATEGORY_LABELS, postRetriage, postReview, type ReviewInput } from "../../../lib/api";

export type ActionState = { ok: boolean; message: string } | null;

const ACTIONS = new Set(["approve", "reclassify", "close"]);

// Relais côté serveur : la clé gestionnaire reste sur le serveur Next.
export async function submitReview(
  claimId: string,
  _prev: ActionState,
  form: FormData,
): Promise<ActionState> {
  const action = String(form.get("action") ?? "");
  if (!ACTIONS.has(action)) return { ok: false, message: "Action inconnue." };
  const handler = String(form.get("handler") ?? "").trim().slice(0, 100);
  if (!handler) return { ok: false, message: "Indiquez votre nom." };
  const category = String(form.get("category") ?? "");
  const note = String(form.get("note") ?? "").trim().slice(0, 2000);

  const body: ReviewInput = { handler, action: action as ReviewInput["action"] };
  if (action === "reclassify") {
    if (!CATEGORY_LABELS[category]) return { ok: false, message: "Choisissez une catégorie." };
    body.category = category;
  }
  if (note) body.note = note;

  const res = await postReview(claimId, body);
  if (!res.ok) return { ok: false, message: res.error };
  revalidatePath(`/claims/${claimId}`);
  revalidatePath("/");
  return { ok: true, message: "Décision enregistrée." };
}

export async function retriage(claimId: string, _prev: ActionState): Promise<ActionState> {
  const res = await postRetriage(claimId);
  if (!res.ok) return { ok: false, message: res.error };
  revalidatePath(`/claims/${claimId}`);
  revalidatePath("/");
  return { ok: true, message: "Triage relancé." };
}
