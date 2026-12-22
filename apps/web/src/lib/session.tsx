/**
 * Session: OIDC access token + active organisation.
 *
 * Locally (and in E2E) the token comes from the API's mock IdP (`/v1/dev/token`); in AWS
 * the hosted Cognito login (PKCE) fills the same slot (M6). The token lives in
 * sessionStorage only (cleared with the tab), the chosen organisation in localStorage.
 */
import { QueryClientContext } from "@tanstack/react-query";
import {
  createContext,
  type ReactNode,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
} from "react";
import { useTranslation } from "react-i18next";
import { authConfig } from "./oidc";
import { refreshDelay, refreshSession, SupabaseAuthError } from "./supabase";

export interface Session {
  token: string;
  sub: string;
  email: string;
  name: string;
  /** Supabase mode only: refresh token and access-token expiry (epoch ms). */
  refreshToken?: string;
  expiresAt?: number;
}

const SESSION_KEY = "bomagent.session";
/** Waits between attempts after a failed refresh: doubled each time, up to the maximum. */
const RETRY_FIRST_MS = 2_000;
const RETRY_MAX_MS = 30_000;
/** How long (summed waits) the refresh is still retried once the access token has expired. */
const GRACE_MS = 120_000;
const orgKey = (sub: string) => `bomagent.org.${sub}`;

/** Read by the API client on every request (module-level, outside React). */
export const auth = { token: "", orgId: undefined as string | undefined };

function read<T>(storage: Storage, key: string): T | null {
  try {
    const raw = storage.getItem(key);
    return raw ? (JSON.parse(raw) as T) : null;
  } catch {
    return null;
  }
}

function write(storage: Storage, key: string, value: unknown): void {
  try {
    if (value === null) storage.removeItem(key);
    else storage.setItem(key, JSON.stringify(value));
  } catch {
    /* storage unavailable (private mode): the session lasts until reload */
  }
}

interface SessionState {
  session: Session | null;
  orgId: string | undefined;
  signIn: (session: Session) => void;
  signOut: () => void;
  /** The last session ended because its token could not be refreshed. */
  expired: boolean;
  selectOrg: (orgId: string | undefined) => void;
}

const Ctx = createContext<SessionState | null>(null);

function Restoring() {
  const { t } = useTranslation();
  return (
    <p role="status" className="p-6 text-muted">
      {t("common.loading")}
    </p>
  );
}

export function SessionProvider({ children }: { children: ReactNode }) {
  const [session, setSession] = useState<Session | null>(() =>
    read<Session>(sessionStorage, SESSION_KEY),
  );
  const [orgId, setOrgId] = useState<string | undefined>(() =>
    session ? (read<string>(localStorage, orgKey(session.sub)) ?? undefined) : undefined,
  );
  const [expired, setExpired] = useState(false);
  // a stored session whose access token already ran out (reload later on): the app waits for
  // the refresh, so that no request goes out with the dead token
  const [restoring, setRestoring] = useState(
    () => !!session?.refreshToken && !!session.expiresAt && session.expiresAt <= Date.now(),
  );
  // the token expired while the app was open and the refresh still fails: the app is hidden
  // behind the loading state but stays mounted, so that unsaved input survives
  const [stalled, setStalled] = useState(false);
  const queryClient = useContext(QueryClientContext);
  auth.token = session?.token ?? "";
  auth.orgId = orgId;

  const signIn = useCallback((next: Session) => {
    write(sessionStorage, SESSION_KEY, next);
    setSession(next);
    setOrgId(read<string>(localStorage, orgKey(next.sub)) ?? undefined);
    setExpired(false);
    setRestoring(false);
    setStalled(false);
  }, []);
  const signOut = useCallback(() => {
    write(sessionStorage, SESSION_KEY, null);
    setSession(null);
    setOrgId(undefined);
    setExpired(false);
    setRestoring(false);
    setStalled(false);
  }, []);
  // Supabase mode: swap the access token for a fresh one shortly before it expires. A refused
  // refresh token ends the session at once; other failures (offline, 429, 5xx) are retried
  // while the access token lives and, after that, for about two more minutes of loading state.
  const { refreshToken, expiresAt } = session ?? {};
  useEffect(() => {
    if (!refreshToken || !expiresAt) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;
    // summed waits since the expiry, not wall-clock time: a laptop asleep must not use them up
    let waited = 0;
    const attempt = async (wait: number) => {
      try {
        const cfg = await authConfig();
        // a refresh token exists, so this means /config.json could not be read just now
        if (cfg.mode !== "supabase") throw new Error("auth configuration unavailable");
        const next = await refreshSession(cfg, refreshToken);
        if (cancelled) return;
        const late = Date.now() >= expiresAt;
        write(sessionStorage, SESSION_KEY, next);
        auth.token = next.token;
        setSession(next);
        setRestoring(false);
        setStalled(false);
        // requests made while the token was dead failed and are not retried by themselves
        if (late) void queryClient?.invalidateQueries();
      } catch (err) {
        if (cancelled) return;
        const refused = err instanceof SupabaseAuthError && [400, 401, 403].includes(err.status);
        const left = expiresAt - Date.now();
        if (refused || (left <= 0 && waited >= GRACE_MS)) {
          signOut();
          setExpired(true);
          return;
        }
        const delay = Math.min(wait, left > 0 ? left : GRACE_MS - waited);
        if (left <= 0) {
          setStalled(true);
          waited += delay;
        }
        timer = setTimeout(() => void attempt(Math.min(wait * 2, RETRY_MAX_MS)), delay);
      }
    };
    timer = setTimeout(() => void attempt(RETRY_FIRST_MS), refreshDelay(expiresAt));
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [refreshToken, expiresAt, signOut, queryClient]);
  const selectOrg = useCallback(
    (next: string | undefined) => {
      if (session) write(localStorage, orgKey(session.sub), next ?? null);
      auth.orgId = next;
      setOrgId(next);
    },
    [session],
  );
  const value = useMemo(
    () => ({ session, orgId, signIn, signOut, expired, selectOrg }),
    [session, orgId, signIn, signOut, expired, selectOrg],
  );
  return (
    <Ctx.Provider value={value}>
      {restoring || stalled ? <Restoring /> : null}
      {restoring ? null : (
        <div style={{ display: stalled ? "none" : "contents" }}>{children}</div>
      )}
    </Ctx.Provider>
  );
}

export function useSession(): SessionState {
  const value = useContext(Ctx);
  if (!value) throw new Error("useSession outside SessionProvider");
  return value;
}

/** Local mock IdP (available only when the API runs in local/test). */
export async function devSignIn(
  email: string,
  name: string,
  identityProvider?: string,
): Promise<Session> {
  const sub = `dev-${email.toLowerCase().replace(/[^a-z0-9]+/g, "-")}`;
  const resp = await fetch("/v1/dev/token", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    // local only: "signing in through" an organisation's identity provider (SSO preview)
    body: JSON.stringify({ sub, email, name, identity_provider: identityProvider ?? null }),
  });
  if (!resp.ok) throw new Error(`sign-in failed (${resp.status})`);
  const { access_token: token } = (await resp.json()) as { access_token: string };
  return { token, sub, email, name };
}
