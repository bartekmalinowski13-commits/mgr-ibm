import {
  createRootRoute,
  createRoute,
  createRouter,
  Link,
  lazyRouteComponent,
  Navigate,
  Outlet,
} from "@tanstack/react-router";
import { useTranslation } from "react-i18next";
import { captureFragmentReturn } from "./lib/authReturn";
import { LoadError } from "./screens/common";
import { DemoBanner } from "./screens/DemoBanner";
import { LoginScreen } from "./screens/LoginScreen";
import { Shell } from "./screens/Shell";

function RootLayout() {
  return (
    <>
      <DemoBanner />
      <Outlet />
    </>
  );
}

function NotFound() {
  const { t } = useTranslation();
  return (
    <div className="flex flex-col items-start gap-3 p-8">
      <h1 className="text-[24px] font-semibold leading-tight">{t("httpErrors.notFound")}</h1>
      <Link to="/start" className="font-medium underline underline-offset-4">
        {t("httpErrors.home")}
      </Link>
    </div>
  );
}

const root = createRootRoute({
  component: RootLayout,
  notFoundComponent: NotFound,
});
const login = createRoute({ getParentRoute: () => root, path: "/login", component: LoginScreen });
const callback = createRoute({
  getParentRoute: () => root,
  path: "/auth/callback",
  component: lazyRouteComponent(() => import("./screens/AuthCallbackScreen"), "AuthCallbackScreen"),
});
const reset = createRoute({
  getParentRoute: () => root,
  path: "/auth/reset",
  component: lazyRouteComponent(() => import("./screens/AuthReturnScreens"), "ResetPasswordScreen"),
});
const confirmed = createRoute({
  getParentRoute: () => root,
  path: "/auth/confirmed",
  component: lazyRouteComponent(
    () => import("./screens/AuthReturnScreens"),
    "EmailConfirmedScreen",
  ),
});
const onboarding = createRoute({
  getParentRoute: () => root,
  path: "/onboarding",
  component: lazyRouteComponent(() => import("./screens/OnboardingScreen"), "OnboardingScreen"),
});
const privacy = createRoute({
  getParentRoute: () => root,
  path: "/privacy",
  component: lazyRouteComponent(() => import("./screens/PrivacyScreen"), "PrivacyScreen"),
});
// ADR-0019 component preview (no sign-in, no data)
const design = createRoute({
  getParentRoute: () => root,
  path: "/design",
  component: lazyRouteComponent(() => import("./screens/DesignPreview"), "DesignPreview"),
});
const app = createRoute({ getParentRoute: () => root, id: "app", component: Shell });
const index = createRoute({
  getParentRoute: () => app,
  path: "/",
  component: () => <Navigate to="/start" />,
});
const start = createRoute({
  getParentRoute: () => app,
  path: "/start",
  component: lazyRouteComponent(() => import("./screens/StartScreen"), "StartScreen"),
});
const projects = createRoute({
  getParentRoute: () => app,
  path: "/projects",
  component: lazyRouteComponent(() => import("./screens/ProjectsScreen"), "ProjectsScreen"),
});
export const projectRoute = createRoute({
  getParentRoute: () => app,
  path: "/projects/$projectId",
  component: lazyRouteComponent(() => import("./screens/ProjectScreen"), "ProjectScreen"),
});
export const compareRoute = createRoute({
  getParentRoute: () => app,
  path: "/projects/$projectId/compare",
  component: lazyRouteComponent(() => import("./screens/CompareScreen"), "CompareScreen"),
  validateSearch: (search: Record<string, unknown>): { a?: string; b?: string } => ({
    a: typeof search.a === "string" ? search.a : undefined,
    b: typeof search.b === "string" ? search.b : undefined,
  }),
});
const runs = createRoute({
  getParentRoute: () => app,
  path: "/runs",
  component: lazyRouteComponent(() => import("./screens/RunsScreen"), "RunsScreen"),
});
export const runRoute = createRoute({
  getParentRoute: () => app,
  path: "/runs/$runId",
  component: lazyRouteComponent(() => import("./screens/RunScreen"), "RunScreen"),
  // a new run (e.g. after Rerun) starts with fresh live/selection state, not the previous run's
  remountDeps: ({ params }) => params.runId,
});
export const bomRoute = createRoute({
  getParentRoute: () => app,
  path: "/runs/$runId/bom",
  component: lazyRouteComponent(() => import("./screens/BomScreen"), "BomScreen"),
  remountDeps: ({ params }) => params.runId,
});
const kb = createRoute({
  getParentRoute: () => app,
  path: "/kb",
  component: lazyRouteComponent(() => import("./screens/KbScreen"), "KbScreen"),
});
const audit = createRoute({
  getParentRoute: () => app,
  path: "/audit",
  component: lazyRouteComponent(() => import("./screens/AuditScreen"), "AuditScreen"),
});
const settings = createRoute({
  getParentRoute: () => app,
  path: "/settings",
  component: lazyRouteComponent(() => import("./screens/SettingsScreen"), "SettingsScreen"),
});

// E-mail links (recovery, confirmation) and provider errors land on the Site URL with the
// result in the URL fragment: take it out before the router exists. createRouter patches
// window.history, so rewriting the URL afterwards starts a second load that loses it.
const landing = captureFragmentReturn();
if (landing) window.history.replaceState(null, "", landing);

export const router = createRouter({
  routeTree: root.addChildren([
    login,
    callback,
    reset,
    confirmed,
    onboarding,
    privacy,
    design,
    app.addChildren([
      index,
      start,
      projects,
      projectRoute,
      compareRoute,
      runs,
      runRoute,
      bomRoute,
      kb,
      audit,
      settings,
    ]),
  ]),
  defaultPreload: "intent",
  // a render error shows the localised error state with a retry, not the router's default
  defaultErrorComponent: ({ error, reset }) => <LoadError error={error} onRetry={reset} />,
});

declare module "@tanstack/react-router" {
  interface Register {
    router: typeof router;
  }
}
