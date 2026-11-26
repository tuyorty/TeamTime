import { expect, test } from "@playwright/test";

import { mockForeignSchedule } from "./foreign-schedule-fixture";
import { reviewEmployee } from "./schedule-review-fixtures";

test("инбокс: админ принимает конкретную версию расписания за сотрудника", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 360 });
  const fixture = await mockForeignSchedule(page);
  await page.goto("/inbox");
  await expect(page.getByRole("button", { name: "Привязать аккаунт" })).toHaveCount(0);
  await page.getByRole("button", { name: "Принять за сотрудника" }).click();
  const dialog = page.getByRole("dialog", { name: "Принять расписание за сотрудника" });
  await expect.poll(async () => {
    const rect = await dialog.boundingBox();
    return !!rect && rect.y >= 0 && rect.y + rect.height <= 360;
  }).toBe(true);
  await expect(dialog.getByLabel("Чьё это расписание")).toHaveValue(String(reviewEmployee.id));
  const submit = dialog.getByRole("button", { name: "Подтвердить расписание" });
  await expect(submit).toBeDisabled();
  await dialog.getByLabel("Причина", { exact: true }).fill("  По просьбе сотрудника  ");
  await submit.click();
  await expect(dialog).toBeHidden();
  await expect(page.getByRole("button", { name: "Принять за сотрудника" })).toHaveCount(0);
  expect(fixture.assignments).toEqual([{ employee_id: reviewEmployee.id, reason: "По просьбе сотрудника" }]);
  expect(fixture.unexpected).toEqual([]);
});

test("инбокс: без режима админа подтверждение за сотрудника недоступно", async ({ page }) => {
  const fixture = await mockForeignSchedule(page, false);
  await page.goto("/inbox");
  await expect(page.getByText("Отправитель расписания привязан к другому сотруднику.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Принять за сотрудника" })).toHaveCount(0);
  expect(fixture.assignments).toEqual([]);
});
