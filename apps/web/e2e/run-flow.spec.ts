import path from "node:path";
import { fileURLToPath } from "node:url";
import { expect, test } from "@playwright/test";
import { createOrganisation, expectAccessible, signIn, unique } from "./helpers";

const FIXTURE = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  "../../../evals/fixtures/kicad/ecg-frontend",
);
const FILES = [
  "ecg-frontend.kicad_pro",
  "ecg-frontend.kicad_sch",
  "afe.kicad_sch",
  "power.kicad_sch",
];

test("new run from a sample tile -> live progress -> BOM -> provenance -> correction -> export", async ({
  page,
}) => {
  const id = unique();
  await signIn(page, `anna-${id}@medtech.example`, "Anna");
  await expectAccessible(page);
  await createOrganisation(page, `MedTech ${id}`);
  await expect(page.getByRole("heading", { name: "Cześć, Anna" })).toBeVisible();
  await expectAccessible(page);

  await page.getByRole("link", { name: "Projekty" }).first().click();
  await page.getByLabel("Nazwa projektu").fill("EKG front-end");
  await page.getByRole("button", { name: "Utwórz projekt" }).click();
  await page.waitForURL("**/projects/*");
  await page.getByTestId("file-input").setInputFiles(FILES.map((f) => path.join(FIXTURE, f)));
  await expect(page.getByText("Gotowy")).toHaveCount(FILES.length, { timeout: 120_000 });
  // every parsed file carries a collapsible parse report (format, components, limitations)
  const report = page.getByTestId("parse-report").first();
  await report.getByText("Raport z analizy").click();
  await expect(report.getByText("Komponenty")).toBeVisible();
  await expect(report.getByText("Ograniczenia")).toBeVisible();
  await expectAccessible(page);

  await page.getByRole("link", { name: "Start" }).click();
  // a sample tile brings its project and its device requirements; switching to the user's own
  // project keeps the requirements
  await page.getByRole("button", { name: /EKG, 3 odprowadzenia/ }).click();
  const dialog = page.getByRole("dialog", { name: "Nowy przebieg" });
  await expect(dialog.getByLabel("Projekt")).toHaveValue(/.+/);
  await expect(dialog.getByLabel("Część aplikacyjna")).toHaveValue("BF");
  await dialog.getByLabel("Projekt").selectOption({ label: "EKG front-end" });
  await expect(dialog.getByLabel("Część aplikacyjna")).toHaveValue("BF");
  await dialog.getByText("B – hybryda").click();
  await expectAccessible(page);
  await dialog.getByRole("button", { name: "Uruchom przebieg" }).click();

  // ADR-0019: the live run sheet opens first; the BOM is its own sheet, opened on its own once
  // the run the user is watching finishes (a fast run may skip straight past the run sheet)
  await page.waitForURL("**/runs/*/bom", { timeout: 90_000 });
  await expect(page.getByRole("heading", { name: /BOM, wersja 1/ })).toBeVisible();
  await page.getByTestId("reference-input").setInputFiles(path.join(FIXTURE, "reference_bom.csv"));
  await expect(page.getByText("F1 pozycji")).toBeVisible();
  await expect(page.getByText(/rozbieżnoś/)).toBeVisible();
  await expectAccessible(page);

  // the review queue narrows the table to the lines that need a person; "all" brings it back
  const queue = page.getByRole("button", { name: /^Do przeglądu/ });
  await queue.click();
  await expect(queue).toHaveAttribute("aria-pressed", "true");
  await page.getByRole("button", { name: /^Wszystkie/ }).click();

  const row = page.locator("tbody tr").filter({ hasText: "C4" });
  await row.click();
  const panel = page.getByRole("complementary", { name: /Pozycja/ });
  await expect(panel.getByText("Wynik reguł")).toBeVisible();
  await panel.getByRole("button", { name: "Zmień MPN" }).click();
  await panel.getByLabel("Producent").fill("Murata Manufacturing");
  await panel.getByLabel("Powód zmiany").fill("Zamiennik z magazynu");
  await panel.getByRole("button", { name: "Zapisz poprawkę" }).click();
  await expect(page.getByText("Zapisano poprawkę jako wersję 2")).toBeVisible();
  // "Wersja 2" is now shown in the sheet header, in the version history and in its pickers
  await expect(page.getByText(/Wersja 2/).first()).toBeVisible();
  await expect(
    page
      .getByRole("region", { name: "Historia wersji" })
      .getByRole("listitem")
      .filter({ hasText: /Wersja 2/ }),
  ).toBeVisible();
  await expectAccessible(page);

  await page.keyboard.press("Escape");
  await expect(panel).toBeHidden();
  const download = page.waitForEvent("download");
  await page.getByRole("button", { name: "Eksportuj CSV" }).click();
  expect((await download).suggestedFilename()).toMatch(/^bom-.*\.csv$/);
  await expect(page.getByText("Wyeksportowano CSV")).toBeVisible();

  await page.getByRole("link", { name: "Log audytu" }).click();
  await expect(page.getByText("bom.item_updated")).toBeVisible();
  await page.getByRole("button", { name: "Sprawdź integralność" }).click();
  await expect(page.getByText(/Łańcuch audytu jest nienaruszony/)).toBeVisible();
  await expectAccessible(page);
});
