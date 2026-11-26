import type { Page } from "@playwright/test";

import { mockScheduleReview, reviewEmployee } from "./schedule-review-fixtures";

export async function mockForeignSchedule(page: Page, admin = true) {
  const { inbox, unexpected } = await mockScheduleReview(page, { admin });
  const item = inbox.items[0]!;
  item.message.author_name = "Отправитель из демо-чата";
  item.candidates = [reviewEmployee];
  item.plan_change = null;
  Object.assign(item.parse, {
    employee: null,
    employee_unresolved: true,
    status: "failed",
    issues: [{ code: "posted_for_other", severity: "error", message: "Отправитель расписания привязан к другому сотруднику." }],
  });
  const assignments: unknown[] = [];
  await page.route(`**/api/v1/admin/inbox/${item.parse.id}/assign-schedule`, async (route) => {
    assignments.push(route.request().postDataJSON());
    inbox.items = [];
    inbox.counts.pending = 0;
    inbox.total = 0;
    await route.fulfill({ json: { ok: true, detail: "Расписание принято" } });
  });
  return { assignments, unexpected };
}
