import type { DayCell } from "@/api/types";

export function isCreditedTrip(cell: DayCell): boolean {
  return cell.flags.includes("business_trip_credited");
}

/** Данные расчёта отдельно от интервалов исходного дейлика. */
export function dayHours(cell: DayCell) {
  return {
    worked: cell.worked_sec === undefined ? cell.fact?.worked_sec ?? null : cell.worked_sec,
    result: cell.result_sec === undefined ? cell.fact?.result_sec ?? null : cell.result_sec,
    efficiency: isCreditedTrip(cell) ? 100 : cell.fact?.efficiency ?? null,
  };
}
