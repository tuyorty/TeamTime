import type { DayCell } from "@/api/types";
import { hm } from "@/lib/format";

export function isCreditedTrip(cell: DayCell): boolean {
  return cell.flags.includes("business_trip_credited");
}

/** Данные расчёта отдельно от интервалов исходного дейлика. */
export function dayHours(cell: DayCell) {
  return {
    worked: cell.worked_sec === undefined ? cell.fact?.worked_sec ?? null : cell.worked_sec,
    result: cell.result_sec === undefined ? cell.fact?.result_sec ?? null : cell.result_sec,
    efficiency: cell.fact ? cell.fact.efficiency ?? null : isCreditedTrip(cell) ? 100 : null,
    trip: isCreditedTrip(cell) ? cell.trip_credit_sec ?? cell.result_sec ?? null : null,
  };
}

export function tripCreditLabel(cell: DayCell): string {
  const { result, trip } = dayHours(cell);
  if (cell.trip_daily_review === "pending") return `${hm(trip)} · ждёт одобрения`;
  if (cell.trip_daily_review === "rejected") return `${hm(trip)} · поездка`;
  return cell.fact && cell.trip_credit_sec
    ? `${hm(result)} в зачёт`
    : `${hm(trip)} · 100%`;
}
