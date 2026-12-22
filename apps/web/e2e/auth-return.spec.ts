import { expect, type Page, test } from "@playwright/test";

// SU-1: what an e-mail link carries in the URL fragment must survive the real router in a real
// browser. Supabase Auth and the deployment config are mocked; no API or network is needed.
const SUPABASE = "https://sb.test";
const b64 = (value: unknown) => Buffer.from(JSON.stringify(value)).toString("base64url");
const TOKEN = `${b64({ alg: "ES256" })}.${b64({ sub: "u1", email: "a@uni.example" })}.x`;

async function supabaseMode(page: Page) {
  await page.route("**/config.json", (route) =>
    route.fulfill({ json: { auth: { mode: "supabase", url: SUPABASE, anonKey: "k" } } }),
  );
  await page.route(`${SUPABASE}/**`, (route) => route.fulfill({ json: {} }));
}

const links = [
  {
    name: "password recovery",
    fragment: `access_token=${TOKEN}&refresh_token=r&type=recovery`,
    path: "/auth/reset",
    shows: "Ustaw nowe hasło",
  },
  {
    name: "sign-up confirmation",
    fragment: `access_token=${TOKEN}&refresh_token=r&type=signup`,
    path: "/auth/confirmed",
    shows: "Twój adres e-mail jest potwierdzony",
  },
  {
    name: "expired link",
    fragment: "error=access_denied&error_code=otp_expired",
    path: "/auth/callback",
    shows: "Link wygasł lub został już użyty",
  },
];

for (const link of links) {
  test(`e-mail link on the Site URL: ${link.name}`, async ({ page }) => {
    await supabaseMode(page);
    await page.goto(`/#${link.fragment}`);
    await expect(page.getByText(link.shows)).toBeVisible();
    expect(new URL(page.url()).pathname).toBe(link.path);
    expect(new URL(page.url()).hash).toBe("");
  });
}
