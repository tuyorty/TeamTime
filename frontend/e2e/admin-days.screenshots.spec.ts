import path from "node:path";

import { expect, test } from "@playwright/test";

import { adminDayExample, loginAdmin } from "./admin-days-fixtures";

for (const theme of ["light", "dark"] as const) {
  test(`админка: правка рабочего дня, ${theme}`, async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 1000 });
    await page.emulateMedia({ colorScheme: theme, reducedMotion: "reduce" });
    const { url } = await adminDayExample(page.request);
    await loginAdmin(page.request);
    await page.goto(url);
    await page.getByLabel("Опоздание, мин", { exact: true }).fill("0");
    await page.getByLabel("Причина", { exact: true }).fill("Согласовано с руководителем");
    await expect(page.getByRole("button", { name: "Сохранить опоздание" })).toBeEnabled();
    await page.evaluate("document.fonts.ready");
    await page.screenshot({ path: path.resolve(import.meta.dirname, `../../docs/screenshots/admin-day-${theme}.png`), animations: "disabled" });
  });
}
