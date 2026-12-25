"use server";

import { cookies } from "next/headers";
import { redirect } from "next/navigation";
import { SESSION_COOKIE, postLogin, postLogout } from "../../lib/api";

export type LoginState = { error: string } | null;

export async function login(_prev: LoginState, form: FormData): Promise<LoginState> {
  const email = String(form.get("email") ?? "").trim().slice(0, 254);
  const password = String(form.get("password") ?? "").slice(0, 200);
  if (!email || !password) return { error: "Email et mot de passe requis." };

  const res = await postLogin(email, password);
  if (!res.ok) {
    return { error: res.error.replace(/^HTTP \d+ : /, "") || "Connexion impossible." };
  }
  (await cookies()).set(SESSION_COOKIE, res.data.token, {
    httpOnly: true,
    sameSite: "lax",
    secure: process.env.NODE_ENV === "production" && process.env.CLAIMPILOT_INSECURE_COOKIE !== "1",
    path: "/",
    expires: new Date(res.data.expires_at),
  });
  redirect("/");
}

export async function logout(): Promise<void> {
  const jar = await cookies();
  if (jar.get(SESSION_COOKIE)) await postLogout().catch(() => undefined);
  jar.delete(SESSION_COOKIE);
  redirect("/login");
}
