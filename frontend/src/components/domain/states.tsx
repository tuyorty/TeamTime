import {
  AlarmClock, CircleDashed, Coffee, Hourglass, House, LogOut, MoonStar, Palmtree, Sparkles,
  BriefcaseBusiness, Thermometer, UserX, type LucideIcon,
} from "lucide-react";

import type { DayCell, StatusKind } from "@/api/types";
import { dayHours, isCreditedTrip } from "@/lib/day-hours";
import { clock } from "@/lib/format";

export const STATUS: Record<StatusKind, { label: string; icon: LucideIcon; tone: "absence" | "neutral" }> = {
  vacation: { label: "Отпуск", icon: Palmtree, tone: "absence" },
  business_trip: { label: "Командировка", icon: BriefcaseBusiness, tone: "absence" },
  sick: { label: "Больничный", icon: Thermometer, tone: "absence" },
  dayoff: { label: "Отгул", icon: Coffee, tone: "absence" },
  absent: { label: "Не придёт", icon: UserX, tone: "absence" },
  off: { label: "Выходной", icon: MoonStar, tone: "neutral" },
  remote: { label: "Удалёнка", icon: House, tone: "neutral" },
};

export const DEVIATION = {
  no_show: { label: "Невыход", icon: UserX, tone: "late" as const },
  late: { label: "Опоздание", icon: AlarmClock, tone: "late" as const },
  early_leave: { label: "Ранний уход", icon: LogOut, tone: "deviation" as const },
  undertime: { label: "Недоработка", icon: Hourglass, tone: "deviation" as const },
  missing: { label: "Нет дейлика", icon: CircleDashed, tone: "neutral" as const },
  no_plan: { label: "Без плана", icon: Sparkles, tone: "neutral" as const },
};

/** Короткое описание дня для aria-label и подсказок. */
export function describeCell(c: DayCell): string {
  const parts: string[] = [];
  const noShow = c.flags.includes("no_show_confirmed");
  const trip = isCreditedTrip(c);
  const hours = dayHours(c);
  if (c.status) parts.push(STATUS[c.status].label);
  if (trip) parts.push(`за командировку ${clock(hours.trip)} при 100%`);
  if (c.plan?.kind === "work") parts.push(`план ${clock(c.plan.start)}–${clock(c.plan.end)}`);
  else if (c.plan?.kind === "off") parts.push("выходной по плану");
  else if (c.plan?.kind === "note") parts.push(`план: «${c.plan.note ?? ""}»`);
  if (c.fact) {
    const intervals = c.fact.intervals.map(([a, b]) => `${clock(a)}–${clock(b)}`).join(", ");
    parts.push(`${trip ? "по дейлику" : "факт"} ${intervals}`);
    if (c.trip_daily_review === "pending") {
      parts.push("зачёт по дейлику ждёт одобрения");
    } else if (c.trip_daily_review === "rejected") {
      parts.push("зачёт по дейлику отклонён");
    } else if (trip && c.trip_credit_sec) {
      parts.push(`по дейлику в зачёт ${clock(c.fact.result_sec)}`, `всего ${clock(hours.result)}`);
    } else if (!trip) {
      parts.push(`часов ${clock(hours.worked)}`);
      if (hours.efficiency !== null) parts.push(`эффективность ${hours.efficiency}%`);
    }
  } else if (noShow) parts.push(`подтверждён невыход, в опозданиях ${clock(c.late_sec)}`);
  else if (c.state === "missing") parts.push("нет дейлика");
  else if (c.state === "pending") parts.push("дейлик ещё не пришёл");
  if (c.flags.includes("no_show_conflict")) parts.push("подтверждение невыхода требует пересмотра; время невыхода не добавляется к опозданию");
  if (c.late_sec && !noShow) parts.push(`опоздание ${clock(c.late_sec)}`);
  if (c.early_leave_sec) parts.push(`ранний уход ${clock(c.early_leave_sec)}`);
  if (c.undertime_sec) parts.push(`недоработка ${clock(c.undertime_sec)}`);
  return parts.join(", ");
}

