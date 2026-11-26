import { CalendarDays, ChevronLeft, ChevronRight } from "lucide-react";
import { useSearchParams } from "react-router";

import { useEmployee, useEmployees, useMeta } from "@/api/queries";
import { Avatar } from "@/components/domain/Avatar";
import { DayDetail } from "@/components/domain/DayDetail";
import { EmptyState, ErrorState } from "@/components/domain/feedback";
import { Button } from "@/components/ui/button";
import { Field, Input, Select } from "@/components/ui/field";
import { Panel } from "@/components/ui/panel";
import { Skeleton } from "@/components/ui/skeleton";
import { humanDay, isoDate, parseDate } from "@/lib/format";

const EDIT_MODES = ["plan", "fact", "late", "status"] as const;
type EditMode = (typeof EDIT_MODES)[number];

function validDate(value: string): boolean {
  return /^\d{4}-\d{2}-\d{2}$/.test(value) && isoDate(parseDate(value)) === value;
}

export function DaysTab() {
  const [search, setSearch] = useSearchParams();
  const employees = useEmployees(true);
  const meta = useMeta();
  if (employees.error) return <ErrorState error={employees.error} onRetry={() => void employees.refetch()} />;
  if (meta.error) return <ErrorState error={meta.error} onRetry={() => void meta.refetch()} />;
  if (!employees.data || !meta.data) return <Skeleton className="h-36" />;

  const today = meta.data.today;
  const requestedDate = search.get("date");
  const date = requestedDate ?? today;
  const dateIsValid = validDate(date);
  const employee = employees.data.find((item) => String(item.id) === search.get("employee"));
  const edit = EDIT_MODES.find((mode) => mode === search.get("edit"));
  const active = employees.data.filter((item) => item.is_active);
  const archived = employees.data.filter((item) => !item.is_active);

  const selectDay = (employeeId: string, day: string) => {
    const next = new URLSearchParams({ date: day });
    if (employeeId) next.set("employee", employeeId);
    setSearch(next, { replace: true });
  };
  const shiftDay = (offset: number) => {
    if (!dateIsValid) return;
    const next = parseDate(date);
    next.setDate(next.getDate() + offset);
    const value = isoDate(next);
    if (validDate(value)) selectDay(employee ? String(employee.id) : "", value);
  };

  return (
    <div className="grid max-w-4xl gap-4">
      <Panel title="Правка рабочего дня">
        <div className="grid items-end gap-4 sm:grid-cols-[minmax(0,1fr)_auto]">
          <Field label="Сотрудник">
            <Select value={employee?.id ?? ""} onChange={(event) => selectDay(event.target.value, date)}>
              <option value="">Выберите сотрудника</option>
              {active.map((item) => <option key={item.id} value={item.id}>{item.full_name}</option>)}
              {archived.length ? (
                <optgroup label="Неактивные сотрудники">
                  {archived.map((item) => <option key={item.id} value={item.id}>{item.full_name}</option>)}
                </optgroup>
              ) : null}
            </Select>
          </Field>
          <div className="flex flex-wrap items-end gap-1">
            <Button size="icon" aria-label="Предыдущий день" disabled={!dateIsValid} onClick={() => shiftDay(-1)}><ChevronLeft /></Button>
            <Field label="Дата" error={dateIsValid || !date ? undefined : "Проверьте дату"}>
              <Input type="date" value={dateIsValid ? date : ""} onChange={(event) => selectDay(employee ? String(employee.id) : "", event.target.value)} />
            </Field>
            <Button size="icon" aria-label="Следующий день" disabled={!dateIsValid} onClick={() => shiftDay(1)}><ChevronRight /></Button>
            <Button disabled={date === today} onClick={() => selectDay(employee ? String(employee.id) : "", today)}>Сегодня</Button>
          </div>
        </div>
      </Panel>
      {employee && dateIsValid ? (
        <SelectedDay key={`${employee.id}/${date}/${edit ?? ""}`} employeeId={employee.id} date={date} edit={edit} />
      ) : (
        <Panel>
          <EmptyState icon={CalendarDays} title={dateIsValid ? "Выберите сотрудника" : "Укажите дату"}>
            Откроется день с расписанием, фактом, опозданием и статусом.
          </EmptyState>
        </Panel>
      )}
    </div>
  );
}

function SelectedDay({ employeeId, date, edit }: { employeeId: number; date: string; edit?: EditMode }) {
  const { data, error, refetch, isFetching } = useEmployee(employeeId, date, date);
  if (error) return <ErrorState error={error} onRetry={() => void refetch()} />;
  if (!data) return <Skeleton className="h-64" />;
  const cell = data.days.find((item) => item.date === date);
  if (!cell || data.employee.id !== employeeId) return <EmptyState title="День не найден" />;

  return (
    <Panel
      title={
        <span className="flex items-center gap-2">
          <Avatar employee={data.employee} size={24} />
          {data.employee.full_name}
        </span>
      }
      description={`${humanDay(date)} ${date.slice(0, 4)}`}
    >
      <DayDetail employee={data.employee} cell={cell} initialEditing={edit} refreshing={isFetching} />
    </Panel>
  );
}
