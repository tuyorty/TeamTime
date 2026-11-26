import { expect, type APIRequestContext } from "@playwright/test";

import type { Employee, EmployeeDetail, Meta } from "../src/api/types";

export async function adminDayDemo(request: APIRequestContext) {
  const meta: Meta = await (await request.get("/api/v1/meta")).json();
  expect(meta.demo).toBe(true);
  const people: Employee[] = await (await request.get("/api/v1/employees")).json();
  expect(people.length).toBeGreaterThan(1);
  return { today: meta.today, people };
}

/** Пример для проверки опоздания. В демо-базу ничего не записываем. */
export async function adminDayExample(request: APIRequestContext) {
  const { today, people } = await adminDayDemo(request);
  const before = new Date(`${today}T00:00:00Z`);
  before.setUTCDate(before.getUTCDate() - 31);
  const start = before.toISOString().slice(0, 10);
  for (const person of people) {
    const response = await request.get(`/api/v1/employees/${person.id}?start=${start}&end=${today}`);
    expect(response.ok()).toBe(true);
    const profile: EmployeeDetail = await response.json();
    const cell = profile.days.find((item) =>
      (item.automatic_late_sec ?? 0) > 0 && !item.no_show && !item.lateness_override,
    );
    if (cell) {
      return { profile, cell, url: `/admin/days?employee=${profile.employee.id}&date=${cell.date}&edit=late` };
    }
  }
  throw new Error("В демо нужен рабочий день с рассчитанным опозданием");
}

export async function loginAdmin(request: APIRequestContext) {
  expect((await request.post("/api/v1/auth/login", { data: { password: "demo" } })).ok()).toBe(true);
}
