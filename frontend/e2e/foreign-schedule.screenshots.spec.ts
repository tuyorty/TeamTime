import path from "node:path";

import { expect, test } from "@playwright/test";

import { mockForeignSchedule } from "./foreign-schedule-fixture";

for (const theme of ["light", "dark"] as const) {
  test(`инбокс: принять расписание за сотрудника, ${theme}`, async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.emulateMedia({ colorScheme: theme, reducedMotion: "reduce" });
    await mockForeignSchedule(page);
    await page.goto("/inbox");
    await page.getByRole("button", { name: "Принять за сотрудника" }).click();
    const dialog = page.getByRole("dialog", { name: "Принять расписание за сотрудника" });
    await dialog.getByLabel("Причина", { exact: true }).fill("Расписание отправлено по просьбе сотрудника.");
    await expect(dialog.getByRole("button", { name: "Подтвердить расписание" })).toBeEnabled();
    await page.evaluate("document.fonts.ready");
    await page.screenshot({ path: path.resolve(import.meta.dirname, `../../docs/screenshots/assign-schedule-${theme}.png`), animations: "disabled" });
  });
}
