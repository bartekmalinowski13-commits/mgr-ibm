/**
 * Backend-for-frontend sign-in (`BOMAGENT_AUTH_SESSION=bff`, ADR-0027). The server runs the
 * OIDC flow and keeps every token; the browser holds only an HttpOnly session cookie, so no
 * access, ID or refresh token ever exists in JavaScript or Web Storage. The only secret-like
 * value the SPA sees is the session's CSRF token, kept in memory and sent as `X-CSRF-Token`.
 */
import type { Session } from "./session";

/** The `auth` block of `/config.json` in bff mode. */
export type BffConfig = {
  mode: "bff";
  loginUrl: string;
  sessionUrl: string;
  logoutUrl: string;
};

/** The signed-in user (token-less) or null when there is no session or the server is down. */
export async function fetchBffSession(cfg: BffConfig): Promise<Session | null> {
  try {
    const resp = await fetch(cfg.sessionUrl, { credentials: "same-origin" });
    if (!resp.ok) return null;
    const body = (await resp.json()) as {
      sub: string;
      email: string;
      name: string;
      csrfToken: string;
    };
    return {
      token: "",
      sub: body.sub,
      email: body.email,
      name: body.name,
      csrfToken: body.csrfToken,
    };
  } catch {
    return null;
  }
}

/** URL that starts the server-side sign-in; `returnTo` must be a local path. */
export function bffLogin(cfg: BffConfig, returnTo?: string): string {
  if (!returnTo?.startsWith("/") || returnTo.startsWith("//") || returnTo.includes("\\")) {
    return cfg.loginUrl;
  }
  return `${cfg.loginUrl}?${new URLSearchParams({ return_to: returnTo })}`;
}

/** Ends the server-side session; resolves with the provider's end-session URL, if any. */
export async function bffSignOut(cfg: BffConfig, csrfToken: string): Promise<string | undefined> {
  try {
    const resp = await fetch(cfg.logoutUrl, {
      method: "POST",
      credentials: "same-origin",
      headers: { "X-CSRF-Token": csrfToken },
    });
    if (!resp.ok) return undefined;
    const body = (await resp.json()) as { endSessionUrl?: string | null };
    return body.endSessionUrl ?? undefined;
  } catch {
    return undefined;
  }
}
