import { AtSign, BriefcaseBusiness, CalendarDays, Clock3, Copy, Pencil, Phone } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router";
import { toast } from "sonner";

import { useMeta, useToday } from "@/api/queries";
import type { EmployeeDetail } from "@/api/types";
import { Avatar } from "@/components/domain/Avatar";
import { TaskList } from "@/components/domain/TaskList";
import { STATUS } from "@/components/domain/states";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { copyText, formatPhone, phoneHref } from "@/lib/phone";
import { clock, dayMonth, hm } from "@/lib/format";
import { dayHours, isCreditedTrip } from "@/lib/day-hours";
import { EmployeeCalculator } from "./Calculator";

export function EmployeeProfile({ data }: { data: EmployeeDetail }) {
  const [photoOpen, setPhotoOpen] = useState(false);
  const { data: meta } = useMeta();
  const today = useToday().data;
  const employee = data.employee;
  const row = today?.rows.find((value) => value.employee.id === employee.id);
  const plan = row?.cell.plan;
  const status = row?.cell.status;
  const dayLabel = status
    ? STATUS[status].label
    : row?.presence === "off"
      ? "Выходной"
      : row?.presence === "no_plan"
        ? "Расписание не указано"
        : row?.presence === "expected_later"
          ? "Начнёт позже"
          : row?.presence === "left"
            ? "Рабочий день завершён"
            : row?.presence === "on_site"
              ? "В офисе по расписанию"
              : "";

  return (
    <section
      aria-label="Профиль сотрудника"
      className="overflow-hidden rounded-lg border border-line bg-surface"
    >
      <div className="h-1.5 bg-accent/60" />
      <header className="flex flex-wrap items-center gap-4 p-5 sm:p-6">
        {employee.avatar_url ? (
          <button
            type="button"
            aria-label="Открыть фотографию сотрудника"
            onClick={() => setPhotoOpen(true)}
            className="shrink-0 rounded-full ring-offset-4 transition-shadow hover:ring-2 hover:ring-accent/40 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent"
          >
            <Avatar employee={employee} size={80} />
          </button>
        ) : (
          <Avatar employee={employee} size={80} />
        )}
        <div className="min-w-0 flex-1">
          <h1 className="font-display text-[26px] font-semibold leading-tight tracking-tight sm:text-[30px]">
            {employee.full_name}
          </h1>
          <p className="mt-2 flex items-center gap-1.5 text-[13px] text-ink-2">
            <BriefcaseBusiness className="size-3.5" />
            {employee.position || "Должность не указана"}
          </p>
          {!employee.is_active ? <Badge className="mt-2">Неактивный сотрудник</Badge> : null}
        </div>
        <div className="flex w-full flex-wrap items-center gap-2 sm:w-auto">
          {meta?.today ? <EmployeeCalculator key={employee.id} data={data} today={meta.today} day={row?.cell} /> : null}
          {meta?.is_admin ? (
            <Button asChild size="sm">
              <Link to={`/admin/days?employee=${employee.id}`}>
                <CalendarDays /> Правка дня
              </Link>
            </Button>
          ) : null}
          {meta?.is_admin ? (
            <Button asChild size="sm">
              <Link to={`/admin/employees?edit=${employee.id}`}>
                <Pencil /> Редактировать профиль
              </Link>
            </Button>
          ) : null}
        </div>
      </header>
      <div className="grid border-t border-line md:grid-cols-3">
        <div className="grid content-start gap-3 p-5 md:border-r md:border-line">
          <h2 className="text-[12px] font-medium text-ink-3">Контакты</h2>
          {data.identities.length ? (
            data.identities.map((identity) => (
              <a
                key={identity.id}
                href={
                  identity.username
                    ? `https://t.me/${encodeURIComponent(identity.username)}`
                    : `tg://user?id=${identity.telegram_user_id}`
                }
                target="_blank"
                rel="noreferrer"
                className="flex w-fit items-center gap-2 break-all text-[13px] text-accent-ink hover:underline"
              >
                <AtSign className="size-4 shrink-0" />
                {identity.username ? `@${identity.username}` : identity.display_name || "Написать в Telegram"}
              </a>
            ))
          ) : (
            <span className="flex items-center gap-2 text-[13px] text-ink-3">
              <AtSign className="size-4" /> Telegram не привязан
            </span>
          )}
          {employee.phone ? (
            <div className="flex items-center gap-1">
              <a
                href={phoneHref(employee.phone)}
                className="flex w-fit items-center gap-2 whitespace-nowrap text-[13px] tnum hover:text-accent-ink"
              >
                <Phone className="size-4 text-ink-3" />
                {formatPhone(employee.phone)}
              </a>
              <Button
                size="icon-sm"
                variant="ghost"
                aria-label="Скопировать номер телефона"
                title="Скопировать номер"
                onClick={async () => {
                  try {
                    await copyText(formatPhone(employee.phone));
                    toast.success("Номер скопирован");
                  } catch {
                    toast.error("Не удалось скопировать. Выделите номер и скопируйте вручную.");
                  }
                }}
              >
                <Copy />
              </Button>
            </div>
          ) : (
            <span className="flex items-center gap-2 text-[13px] text-ink-3">
              <Phone className="size-4" /> Телефон не указан
            </span>
          )}
        </div>
        <div className="grid content-start gap-3 border-t border-line p-5 md:border-t-0 md:border-r">
          <h2 className="flex items-center gap-1.5 text-[12px] font-medium text-ink-3">
            <CalendarDays className="size-3.5" /> Сегодня{today ? `, ${dayMonth(today.date)}` : ""}
          </h2>
          <p className="text-[14px] font-medium">
            {!employee.is_active
              ? "Не участвует в текущем расписании"
              : dayLabel || (today ? "Нет расписания на сегодня" : "Загружаем расписание…")}
          </p>
          {plan?.kind === "work" && !["absent", "off"].includes(row!.presence) ? (
            <p className="flex items-center gap-1.5 text-[13px] tnum">
              <Clock3 className="size-3.5 text-ink-3" />
              {plan.intervals.map(([start, end]) => `${clock(start)}–${clock(end)}`).join(" · ")}
            </p>
          ) : null}
          {row && isCreditedTrip(row.cell) ? (
            <p className="flex items-center gap-1.5 text-[13px] tnum">
              <Clock3 className="size-3.5 text-ink-3" /> В зачёт {hm(dayHours(row.cell).result)} · 100%
            </p>
          ) : null}
          {row?.cell.status_note || plan?.note ? (
            <p className="text-[12px] text-ink-2">{row?.cell.status_note || plan?.note}</p>
          ) : null}
        </div>
        <div className="grid content-start gap-3 border-t border-line p-5 md:border-t-0">
          <h2 className="text-[12px] font-medium text-ink-3">О сотруднике</h2>
          <p className="whitespace-pre-wrap break-words text-[13px] text-ink-2">
            {employee.about || "Описание не добавлено."}
          </p>
          {employee.expertise ? (
            <p className="text-[12px] text-ink-2">
              <b>Направления работы:</b> {employee.expertise}
            </p>
          ) : null}
          {employee.help_with ? (
            <p className="text-[12px] text-ink-2">
              <b>С чем поможет:</b> {employee.help_with}
            </p>
          ) : null}
          {data.upcoming_absence ? (
            <p className="rounded-md bg-absence-soft p-2 text-[12px] text-absence-ink">
              <b>{data.upcoming_absence.label}</b> · {dayMonth(data.upcoming_absence.start)}–
              {dayMonth(data.upcoming_absence.end)}
              {data.upcoming_absence.note ? ` · ${data.upcoming_absence.note}` : ""}
            </p>
          ) : null}
          <p className="text-[12px] text-ink-3">
            Норма месяца в отчёте:{" "}
            <span className="font-medium text-ink-2 tnum">
              {data.month.calculation_ready === false ? "—" : hm(data.month.norm_sec)}
            </span>
          </p>
        </div>
      </div>
      {row?.tasks?.length ? (
        <div className="border-t border-line p-5">
          <h2 className="mb-3 text-[13px] font-semibold">Задачи из расписания на эту неделю</h2>
          <TaskList key={employee.id} tasks={row.tasks} columns={2} label="Задачи сотрудника на неделю" />
        </div>
      ) : null}
      <Dialog open={photoOpen} onOpenChange={setPhotoOpen}>
        <DialogContent
          title={`Фотография · ${employee.full_name}`}
          className="max-h-[90dvh] w-[min(92vw,34rem)] overflow-y-auto"
        >
          <img
            src={employee.avatar_url}
            alt={`Фотография ${employee.full_name}`}
            className="mx-auto max-h-[70dvh] w-full rounded-lg object-contain"
          />
        </DialogContent>
      </Dialog>
    </section>
  );
}
