"use server";

import { postDevChat, type DevChatReply, type Result } from "../../lib/api";

// Relais côté serveur : le navigateur ne parle jamais directement à l'API.
export async function sendDemoMessage(input: {
  user: string;
  text?: string;
  phone?: string;
}): Promise<Result<DevChatReply>> {
  const user = input.user.slice(0, 64);
  const text = input.text?.slice(0, 4000);
  const phone = input.phone?.slice(0, 32) || undefined;
  return postDevChat({ user, text, phone });
}
