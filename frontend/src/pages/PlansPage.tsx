import { ChevronDown, ChevronLeft, ChevronRight, ClipboardList, GitCompareArrows } from "lucide-react";
import { Fragment, useState } from "react";
import { DEPARTMENTS, departmentOf } from "@/lib/departments";
import { DepartmentFilter } from "@/components/domain/DepartmentFilter";
import { useDepartmentFilter } from "@/lib/departments";
import { Link, useNavigate, useParams, useSearchParams } from "react-router";

import { useMeta, usePlans } from "@/api/queries";
import type { PlanDay, PlanRow, PlanVersion } from "@/api/types";
import { Avatar } from "@/components/domain/Avatar";
import { EmptyState, ErrorState } from "@/components/domain/feedback";
import { SourceMessage } from "@/components/domain/SourceMessage";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Sheet, SheetContent } from "@/components/ui/sheet";
import { Skeleton } from "@/components/ui/skeleton";
import { useIsAdmin } from "@/hooks/useIsAdmin";
import { cn } from "@/lib/cn";
import {
  WEEKDAYS_SHORT,
  dateTime,
  dayMonthShort,
  hm,
  isoWeek,
  parseDate,
  rangeShort,
  shiftWeek,
} from "@/lib/format";

function dayText(p: PlanDay | undefined): string {
  if (!p) return "—";
  if (p.kind === "off") return "выходной";
  if (p.kind === "note") return `«${p.note ?? ""}»`;
  return p.intervals.map(([a, b]) => `${hm(a)}–${hm(b)}`).join("; ");
}

function byDate(v: PlanVersion): Map<string, PlanDay> {
  return new Map(v.days.map(([d, p]) => [d, p]));
}

const SOURCE = {
  telegram: "из сообщения",
  import: "из импорта",
  demo: "из сообщения",
  manual: "правка вручную",
} as const;

export default function PlansPage() {
  const admin = useIsAdmin();
  const department = useDepartmentFilter();
  const params = useParams();
  const navigate = useNavigate();
  const today = useMeta().data?.today;
  const fallback = isoWeek(today ? parseDate(today) : new Date());
  const year = Number(params.year ?? fallback.year);
  const week = Number(params.week ?? fallback.week);
  const { data, error, refetch } = usePlans(year, week);
  const [search, setSearch] = useSearchParams();
  const diff = data?.rows.find((row) => row.employee.id === Number(search.get("employee"))) ?? null;
  const showHistory = (employeeId: number | null) => setSearch((current) => {
    if (employeeId === null) current.delete("employee");
    else current.set("employee", String(employeeId));
    return current;
  });
  const rows = (data?.rows ?? []).filter((row) => department.matches(row.employee));

  const go = (delta: number) => {
    const t = shiftWeek(year, week, delta);
    navigate(`/plans/${t.year}/${t.week}`);
  };

  return (
    <div className="grid gap-5">
      <header className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="font-display text-[28px] font-semibold tracking-tight">Планы: {week} неделя</h1>
          <p className="mt-1 text-[13px] text-ink-2">
            {data ? rangeShort(data.days[0]!, data.days[6]!) : " "}. Расписания из темы, их версии и задачи
            спринта.
          </p>
        </div>
        <div className="flex items-center">
          <Button variant="ghost" size="icon" aria-label="Предыдущая неделя" onClick={() => go(-1)}>
            <ChevronLeft />
          </Button>
          <Button size="sm" onClick={() => navigate("/plans")}>
            Текущая
          </Button>
          <Button variant="ghost" size="icon" aria-label="Следующая неделя" onClick={() => go(1)}>
            <ChevronRight />
          </Button>
        </div>
      </header>

      <DepartmentFilter value={department.department} onChange={department.setDepartment} />
      {data ? <ScheduleCompleteness rows={rows} days={data.required_days ?? data.days} /> : null}

      {error ? (
        <ErrorState error={error} onRetry={() => refetch()} />
      ) : !data ? (
        <Skeleton className="h-96" />
      ) : !rows.some((r) => r.current || r.versions.length) ? (
        <EmptyState icon={ClipboardList} title="Расписаний на эту неделю нет">
          Они появятся, когда сотрудники пришлют «Спринт ДД.ММ - ДД.ММ» в тему с расписанием.
        </EmptyState>
      ) : (
        <div className="overflow-x-auto rounded-lg border border-line bg-surface">
          <table className="w-full min-w-[960px] table-fixed border-collapse text-[13px]">
            <colgroup>
              <col className="w-[11.5rem]" />
              {data.days.map((d) => (
                <col key={d} />
              ))}
              <col className="w-[18rem]" />
            </colgroup>
            <thead className="border-b border-line bg-surface-2/60 text-left text-[12px] text-ink-3">
              <tr>
                <th scope="col" className="px-3 py-1.5 font-medium">
                  Сотрудник
                </th>
                {data.days.map((d, i) => (
                  <th key={d} scope="col" className="border-l border-line px-2 py-1.5 font-medium">
                    {WEEKDAYS_SHORT[i]} <span className="font-normal tnum">{dayMonthShort(d)}</span>
                  </th>
                ))}
                <th scope="col" className="border-l border-line px-3 py-1.5 font-medium">
                  Задачи спринта
                </th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r, index) => {
                const days = r.current ? byDate(r.current) : new Map<string, PlanDay>();
                return (
                  <Fragment key={r.employee.id}>
                  {index === 0 || departmentOf(rows[index - 1]!.employee) !== departmentOf(r.employee) ? <tr data-department={departmentOf(r.employee)}><th colSpan={9} className="bg-surface-2 px-3 py-2 text-left text-[12px] font-semibold text-ink-2">{DEPARTMENTS[departmentOf(r.employee)]}</th></tr> : null}
                  <tr className="border-b border-line align-top last:border-b-0">
                    <th scope="row" className="px-3 py-1.5 text-left font-normal">
                      <div className="flex min-w-0 items-center gap-2">
                        <Avatar employee={r.employee} size={20} />
                        <span
                          className="truncate font-medium"
                          title={
                            r.current
                              ? `Версия ${r.current.version}, ${SOURCE[r.current.source]}`
                              : "Расписания нет"
                          }
                        >
                          {r.employee.short_name}
                        </span>
                        {!r.current ? (
                          <span className="shrink-0 text-[11px] text-ink-3">{r.versions.length ? "не применён" : "нет плана"}</span>
                        ) : null}
                        {r.versions.length > 0 ? (
                          <Button
                            size="icon"
                            variant="ghost"
                            className="ml-auto size-6 shrink-0 text-ink-3"
                            aria-label={`Что менялось: ${r.employee.short_name}`}
                            title={`Что менялось: версий ${r.versions.length}`}
                            onClick={() => showHistory(r.employee.id)}
                          >
                            <GitCompareArrows className="!size-3.5" />
                          </Button>
                        ) : null}
                      </div>
                    </th>
                    {data.days.map((d) => {
                      const p = days.get(d);
                      return (
                        <td
                          key={d}
                          className={cn(
                            "border-l border-line px-2 py-1.5 text-[12px] leading-5 tnum",
                            !p && "text-ink-3",
                            p?.kind === "off" && "hatch text-ink-2",
                            p?.kind === "note" && "truncate italic text-ink-2",
                            p?.note_has_time && "text-deviation-ink",
                          )}
                          title={p?.kind === "note" ? dayText(p) : undefined}
                        >
                          {admin ? (
                            <Link
                              to={`/admin/days?employee=${r.employee.id}&date=${d}&edit=plan`}
                              aria-label={`Править план ${r.employee.short_name} за ${dayMonthShort(d)}`}
                              className="block truncate rounded px-1 -mx-1 hover:bg-accent-soft hover:text-accent-ink"
                            >
                              {dayText(p)}
                            </Link>
                          ) : dayText(p)}
                        </td>
                      );
                    })}
                    <td
                      className="border-l border-line px-3 py-1.5"
                      title={
                        r.current
                          ? `Дней с планом: ${r.days_planned}, с дейликом: ${r.days_with_daily}` +
                            (r.done_tasks.length ? `, сделано пунктов: ${r.done_tasks.length}` : "")
                          : undefined
                      }
                    >
                      {r.current?.tasks.length ? (
                        <TaskList tasks={r.current.tasks} />
                      ) : (
                        <span className="text-ink-3">—</span>
                      )}
                    </td>
                  </tr>
                  </Fragment>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      <Sheet open={!!diff} onOpenChange={(o) => !o && showHistory(null)}>
        {diff ? (
          <SheetContent title={`${diff.employee.short_name}: версии плана`} subtitle={`${week} неделя`}>
            <VersionsDiff row={diff} days={data?.days ?? []} />
          </SheetContent>
        ) : null}
      </Sheet>
    </div>
  );
}

function ScheduleCompleteness({ rows, days }: { rows: PlanRow[]; days: string[] }) {
  const missing = rows.filter((row) => !row.current && !row.versions.length);
  const awaiting = rows.filter((row) => !row.current && row.versions.length);
  const noTasks = rows.filter((row) => row.current && !row.current.tasks.length);
  const incomplete = rows.filter((row) => row.current && days.some((day) => !byDate(row.current!).has(day)));
  const unclear = rows.filter((row) =>
    row.current?.days.some(([, plan]) => plan.kind === "note" || plan.note_has_time),
  );
  return (
    <section aria-label="Полнота расписаний" className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
      {[
        { label: "Не прислали расписание", people: missing },
        { label: "Не указали задачи", people: noTasks },
        { label: "Не указаны рабочие дни", people: incomplete },
        { label: "Нужно уточнить интервалы", people: unclear },
      ].map((item) => (
        <div key={item.label} className="rounded-lg border border-line bg-surface p-4">
          <p className="text-[12px] text-ink-3">{item.label}</p>
          <p className="my-2 font-display text-[28px] font-semibold tnum">{item.people.length}</p>
          <p className="max-h-20 overflow-y-auto text-[12px] leading-5 text-ink-2">
            {item.people.map((row) => row.employee.short_name).join(", ") || "У всех заполнено"}
          </p>
        </div>
      ))}
      {awaiting.length ? <p className="rounded-lg border border-deviation-ink/25 bg-deviation-soft px-4 py-3 text-[13px] text-deviation-ink sm:col-span-2 xl:col-span-4">
        Расписания получены, но не применены: {awaiting.map((row) => row.employee.short_name).join(", ")}.
        Откройте «Что менялось» рядом с сотрудником, чтобы проверить версии и решения.
      </p> : null}
    </section>
  );
}

/** Задачи спринта: свёрнуто — первый пункт в одну строку и счётчик остальных, чтобы вся
 * команда помещалась на экран. Развёрнуто — весь список. */
function TaskList({ tasks }: { tasks: string[] }) {
  const [open, setOpen] = useState(false);
  const rest = tasks.length - 1;
  const toggle = (
    <button
      type="button"
      aria-expanded={open}
      onClick={() => setOpen((v) => !v)}
      className="inline-flex h-5 shrink-0 items-center gap-0.5 rounded px-1 text-[11px] text-accent-ink hover:bg-surface-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/25"
      title={open ? "Свернуть" : "Показать все задачи"}
    >
      {open ? "свернуть" : `+${rest}`}
      <ChevronDown
        className={cn("size-3 transition-transform motion-reduce:transition-none", open && "rotate-180")}
      />
    </button>
  );
  if (!open) {
    return (
      <div className="flex min-w-0 items-center gap-1 text-[12px] leading-5">
        <span className="min-w-0 truncate" title={tasks.join("\n")}>
          {tasks[0]}
        </span>
        {rest > 0 || tasks[0]!.length > 40 ? toggle : null}
      </div>
    );
  }
  return (
    <div className="grid justify-items-start gap-0.5 text-[12px] leading-5">
      <ul className="grid max-h-72 w-full gap-0.5 overflow-y-auto pr-1">
        {tasks.map((t, i) => (
          <li key={i} className="flex min-w-0 gap-1.5">
            <span className="mt-[7px] size-1 shrink-0 rounded-full bg-ink-3" />
            <span className="min-w-0 [overflow-wrap:anywhere]">{t}</span>
          </li>
        ))}
      </ul>
      {toggle}
    </div>
  );
}

/** Различия версий: какие дни поменялись между соседними версиями. */
function VersionsDiff({ row, days }: { row: PlanRow; days: string[] }) {
  const versions = [...row.versions].reverse();
  return (
    <div className="grid gap-4">
      <p className="text-[12px] leading-relaxed text-ink-3">
        Здесь версии, которые получил xTime. При поздней правке часов отдельные дни продолжают
        рассчитываться по прежнему плану до решения администратора; задачи обновляются сразу.
      </p>
      <ol className="grid gap-5">
      {versions.map((v, idx) => {
        const prev = versions[idx + 1];
        const cur = byDate(v);
        const old = prev ? byDate(prev) : null;
        const changed = days.filter((d) => old && dayText(cur.get(d)) !== dayText(old.get(d)));
        const addedTasks = prev ? v.tasks.filter((task) => !prev.tasks.includes(task)) : v.tasks;
        const removedTasks = prev?.tasks.filter((task) => !v.tasks.includes(task)) ?? [];
        const manual = v.source === "manual";
        return (
          <li key={v.id} className="grid gap-2">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-display text-[15px] font-semibold">Версия {v.version}</span>
              {v.retracted ? (
                <Badge>архивная версия</Badge>
              ) : row.current?.id === v.id ? (
                <Badge tone="accent">текущая версия недели</Badge>
              ) : null}
              {!manual && v.source_message_version != null ? <Badge tone="outline">
                {v.source_message_version === 1 ? "первый полученный текст" : `правка сообщения ${v.source_message_version - 1}`}
              </Badge> : null}
              <span className="text-[12px] text-ink-3">
                {SOURCE[v.source]}
              </span>
            </div>
            <p className="text-[12px] text-ink-3">
              {manual ? `Правка администратора: ${dateTime(v.created_at)}` : <>
                {v.stated_at ? `${v.edited ? "Изменено" : "Отправлено"}: ${dateTime(v.stated_at)} · ` : ""}
                Обработано: {dateTime(v.created_at)}
              </>}
            </p>
            {old ? (
              changed.length ? (
                <table className="w-full text-[13px] tnum">
                  <tbody>
                    {changed.map((d) => (
                      <tr key={d} className="border-b border-line last:border-b-0">
                        <th scope="row" className="w-16 py-1 text-left font-normal text-ink-3">
                          {WEEKDAYS_SHORT[days.indexOf(d)]} {dayMonthShort(d)}
                        </th>
                        <td className="py-1 text-ink-3 line-through">{dayText(old.get(d))}</td>
                        <td className="py-1 font-medium">{dayText(cur.get(d))}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              ) : (
                <p className="text-[13px] text-ink-2">Рабочие интервалы не менялись.</p>
              )
            ) : (
              <p className="text-[13px] text-ink-2">Первая версия.</p>
            )}
            {addedTasks.length ? <TaskChanges title={prev ? "Добавлены задачи" : "Задачи"} tasks={addedTasks} /> : null}
            {removedTasks.length ? <TaskChanges title="Убраны задачи" tasks={removedTasks} removed /> : null}
            {v.raw_message_id ? <SourceMessage
              rawId={v.raw_message_id}
              messageVersionId={v.message_version_id}
              title={manual ? "Исходное сообщение до ручной правки" : "Сообщение этой версии"}
            /> : null}
          </li>
        );
      })}
      </ol>
    </div>
  );
}

function TaskChanges({ title, tasks, removed = false }: { title: string; tasks: string[]; removed?: boolean }) {
  return <div className="rounded-md border border-line p-3 text-[12px]">
    <p className={cn("mb-1 font-medium", removed ? "text-late-ink" : "text-accent-ink")}>{title} · {tasks.length}</p>
    <TaskList tasks={tasks} />
  </div>;
}
