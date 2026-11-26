import { expect, test, type Page } from "@playwright/test";

import { adminDayDemo, adminDayExample, loginAdmin } from "./admin-days-fixtures";

test("правка дня: вход админа, выбор сотрудника и даты, формы плана и факта", async ({ page }) => {
  const { today, people } = await adminDayDemo(page.request);
  const first = people[0]!;
  const second = people[1]!;
  await page.goto(`/admin/days?employee=${first.id}&date=${today}&edit=plan`);
  await expect(page.getByText("Нужен режим админа", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Сохранить план", exact: true })).toHaveCount(0);

  await loginAdmin(page.request);
  await page.goto("/admin/days");
  const date = page.getByLabel("Дата", { exact: true });
  const person = page.getByLabel("Сотрудник", { exact: true });
  await expect(date).toHaveValue(today);
  await expect(person).toHaveValue("");
  await person.selectOption(String(first.id));
  await expect(page.getByRole("heading", { name: first.full_name, exact: true })).toBeVisible();
  await page.getByRole("button", { name: "План", exact: true }).click();
  await expect(page.getByRole("button", { name: "Сохранить план", exact: true })).toBeVisible();

  await page.getByRole("button", { name: "Предыдущий день", exact: true }).click();
  const yesterday = new Date(`${today}T00:00:00Z`);
  yesterday.setUTCDate(yesterday.getUTCDate() - 1);
  await expect(date).toHaveValue(yesterday.toISOString().slice(0, 10));
  await expect(page.getByRole("button", { name: "Сохранить план", exact: true })).toHaveCount(0);
  await person.selectOption(String(second.id));
  await expect(page.getByRole("heading", { name: first.full_name, exact: true })).toHaveCount(0);
  await expect(page.getByRole("heading", { name: second.full_name, exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Сегодня", exact: true }).click();
  await expect(date).toHaveValue(today);
  await page.getByRole("button", { name: "Факт", exact: true }).click();
  await expect(page.getByLabel("Эффективность, %", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Сохранить факт", exact: true })).toBeVisible();
});

async function mockLateness(page: Page, { profile, cell }: Awaited<ReturnType<typeof adminDayExample>>) {
  const path = `/api/v1/admin/days/${profile.employee.id}/${cell.date}/lateness`;
  const endpoint = `/api/v1/employees/${profile.employee.id}`;
  let override: { id: number; minutes: number } | null = null;
  const writes: unknown[] = [];
  await page.route(`**${path}`, async (route) => {
    const update = route.request().postDataJSON() as { minutes: number | null };
    expect(route.request().method()).toBe("PUT");
    writes.push(update);
    override = update.minutes === null ? null : { id: 101, minutes: update.minutes };
    await route.fulfill({ json: { ok: true } });
  });
  await page.route((url) => url.pathname === endpoint && url.searchParams.get("start") === cell.date && url.searchParams.get("end") === cell.date, async (route) => {
    const selected = override ? {
      ...cell,
      lateness_override: override,
      late_sec: override.minutes * 60,
      flags: [...cell.flags.filter((flag) => flag !== "late"), "late_overridden"],
    } : cell;
    await route.fulfill({ json: { ...profile, start: cell.date, end: cell.date, days: [selected] } });
  });
  return writes;
}

test("правка дня: исключение опоздания с причиной и возврат авторасчёта", async ({ page }) => {
  const example = await adminDayExample(page.request);
  await loginAdmin(page.request);
  const writes = await mockLateness(page, example);
  const { url } = example;
  await page.goto(url);
  const minutes = page.getByLabel("Опоздание, мин", { exact: true });
  const reason = page.getByLabel("Причина", { exact: true });
  const save = page.getByRole("button", { name: "Сохранить опоздание", exact: true });
  await minutes.fill("0");
  await expect(save).toBeDisabled();
  await reason.fill("Согласовано с руководителем");
  await save.click();
  await expect(page.getByText("0 мин · исправлено администратором", { exact: true })).toBeVisible();
  expect(writes).toEqual([{ minutes: 0, reason: "Согласовано с руководителем", expected_id: null }]);

  await page.getByRole("button", { name: "Опоздание", exact: true }).click();
  await expect(minutes).toHaveValue("0");
  const reset = page.getByRole("button", { name: "Вернуть авторасчёт", exact: true });
  await expect(reset).toBeDisabled();
  await reason.fill("Уточнили обстоятельства");
  await reset.click();
  await expect(page.getByText("0 мин · исправлено администратором", { exact: true })).toHaveCount(0);
  expect(writes[1]).toEqual({ minutes: null, reason: "Уточнили обстоятельства", expected_id: 101 });
});

test("итоги дня: открытая карточка обновляется после правки опоздания", async ({ page }) => {
  const example = await adminDayExample(page.request);
  await loginAdmin(page.request);
  const writes = await mockLateness(page, example);
  await page.goto(`/?view=summary&date=${example.cell.date}`);
  await page.getByRole("button", { name: `Подробнее: ${example.profile.employee.short_name}`, exact: true }).click();
  const detail = page.getByRole("dialog");
  const edit = detail.getByRole("button", { name: "Опоздание", exact: true });
  await edit.click();
  await detail.getByLabel("Опоздание, мин", { exact: true }).fill("0");
  await detail.getByLabel("Причина", { exact: true }).fill("Согласовано с руководителем");
  await detail.getByRole("button", { name: "Сохранить опоздание", exact: true }).click();
  await expect(detail.getByText("0 мин · исправлено администратором", { exact: true })).toBeVisible();

  await edit.click();
  await detail.getByLabel("Причина", { exact: true }).fill("Уточнили обстоятельства");
  await detail.getByRole("button", { name: "Вернуть авторасчёт", exact: true }).click();
  await expect(detail.getByRole("img", { name: /опоздание/ })).toBeVisible();
  expect(writes[1]).toEqual({ minutes: null, reason: "Уточнили обстоятельства", expected_id: 101 });
});
