import "./styles.css";
import "./lib/i18n";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider } from "@tanstack/react-router";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { ApiError } from "./lib/api";
import { fetchBffSession } from "./lib/bff";
import { authConfig } from "./lib/oidc";
import { SessionProvider } from "./lib/session";
import { ToastProvider } from "./lib/toast";
import { router } from "./router";

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 10_000,
      retry: (count, error) =>
        !(error instanceof ApiError && error.status >= 400 && error.status < 500) && count < 2,
    },
  },
});

const element = document.getElementById("root");
if (!element) throw new Error("#root missing");

// Libraries that inject a <style> at run time (Radix scroll lock) need the nonce the server
// put into the page (bff mode: style-src without 'unsafe-inline', ADR-0027)
const nonce = document.querySelector<HTMLMetaElement>('meta[name="csp-nonce"]')?.content;
if (nonce) (globalThis as { __webpack_nonce__?: string }).__webpack_nonce__ = nonce;

const root = createRoot(element);
async function start() {
  // Only the server's bff index carries the style nonce: that is the one mode that must know
  // who is signed in before the first render (no flash of the login page). Every other mode
  // renders at once, as before; the router reads /config.json lazily.
  const cfg = nonce ? await authConfig() : undefined;
  const bff = cfg?.mode === "bff";
  const initialSession = cfg?.mode === "bff" ? await fetchBffSession(cfg) : undefined;
  root.render(
    <StrictMode>
      <QueryClientProvider client={queryClient}>
        <SessionProvider bff={bff} initialSession={initialSession}>
          <ToastProvider>
            <RouterProvider router={router} />
          </ToastProvider>
        </SessionProvider>
      </QueryClientProvider>
    </StrictMode>,
  );
}
void start();
