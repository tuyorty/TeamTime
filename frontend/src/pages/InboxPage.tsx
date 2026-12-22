import { Check, CheckCheck, EyeOff, Inbox, Link2, Pencil, RotateCw, X } from "lucide-react";
import { useState } from "react";
import { Link, useSearchParams } from "react-router";

import { api } from "@/api/client";
import { useAdminMutation, useEmployees, useIdentities, useInbox, useStatusRequests } from "@/api/queries";
import type { InboxItem, Issue, TripDailyReview } from "@/api/types";
import { Avatar } from "@/components/domain/Avatar";
import { ScheduleComparison } from "@/components/domain/ScheduleComparison";
import { SourceMessage } from "@/components/domain/SourceMessage";
import { Pagination } from "@/components/domain/Pagination";
import { EmptyState, ErrorState } from "@/components/domain/feedback";
import { PageHeader } from "@/components/layout/PageHeader";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { Input, Select } from "@/components/ui/field";
import { Segmented } from "@/components/ui/segmented";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useIsAdmin } from "@/hooks/useIsAdmin";
import { cn } from "@/lib/cn";
import { dayMonth, hm, humanDay, relative } from "@/lib/format";
import { StatusRequestsPanel } from "./StatusRequests";
import { AssignSchedule } from "./inbox/AssignSchedule";
import { BulkDaily } from "./inbox/BulkDaily";
import { TripDailyReviewActions } from "./inbox/TripDailyReviews";
import { useTeamSession } from "@/api/fund";
import { FundInbox } from "./fund/FundInbox";

const VIEWS = [
  { value: "pending", label: "Ждут решения" },
  { value: "resolved", label: "Решённые" },
  { value: "auto", label: "Разобраны сами" },
] as const;

const PROBLEMS = [
  { value: "", label: "Все" },
  { value: "failed", label: "Не разобрано" },
  { value: "partial", label: "С вопросами" },
  { value: "unlinked", label: "Без сотрудника" },
] as const;

const KINDS = [
  { value: "", label: "Все типы" },
  { value: "daily", label: "Дейлики" },
  { value: "schedule", label: "Расписания" },
] as const;

const FILTER_KEYS = ["employee", "problem", "kind", "start", "end", "oldest"] as const;

const RESOLUTION = {
  accepted: "принято как есть",
  fixed: "исправлено",
  ignored: "не учитывается",
  auto: "разобрано",
  pending: "ждёт",
};

export default function InboxPage() {
  const teamSession = useTeamSession();
  const [search, setSearch] = useSearchParams();
  const requestedView = search.get("view") ?? "pending";
  const admin = useIsAdmin();
  const unavailable = requestedView === "fund" && !teamSession.data?.module_enabled
    || requestedView === "requests" && !admin
    || !["requests", "fund", ...VIEWS.map((v) => v.value)].includes(requestedView);
  const view = unavailable ? "pending" : requestedView;
  const offset = Math.max(0, Number(search.get("offset")) || 0);
  const filter = new URLSearchParams(
    FILTER_KEYS.flatMap((k) => (search.get(k) ? [[k, search.get(k)!]] : [])),
  ).toString();
  const { data, error, refetch } = useInbox(
    view === "requests" || view === "fund" ? "pending" : view,
    `${filter}&limit=25&offset=${offset}`,
  );
  const counts = useInbox("pending", "limit=1").data?.counts;
  const pendingRequests = useStatusRequests("pending", 0, admin).data?.pending ?? 0;
  const employees = useEmployees(true).data ?? [];
  const reparseAll = useAdminMutation(() => api.post<{ detail: string }>("/admin/inbox/reparse"), {
    success: (r) => `Переразобрано, ушло из инбокса: ${r.detail}`,
  });

  function setParam(key: (typeof FILTER_KEYS)[number] | "view", value: string) {
    const next = new URLSearchParams(search);
    next.delete("offset");
    if (value) next.set(key, value);
    else next.delete(key);
    setSearch(next, { replace: true });
  }

  return (
    <div className="grid gap-5">
      <PageHeader
        title="Инбокс"
        subtitle="Сообщения, в которых бот сомневается: непонятные строки, не найден сотрудник, нет эффективности"
      />
      <Tabs value={view} onValueChange={(v) => setParam("view", v)}>
        {admin && view === "pending" ? <div className="mb-3"><BulkDaily /></div> : null}
        <TabsList className="h-auto flex-wrap justify-start">
          {teamSession.data?.module_enabled && teamSession.data.actor?.leader && <TabsTrigger value="fund">Фонд и исключения</TabsTrigger>}
          {VIEWS.map((v) => (
            <TabsTrigger key={v.value} value={v.value}>
              {v.label}
              {counts ? <span className="ml-1.5 text-ink-3 tnum">{counts[v.value] ?? 0}</span> : null}
            </TabsTrigger>
          ))}
          {admin ? (
            <TabsTrigger value="requests">
              Заявки на статусы <span className="ml-1.5 tnum text-ink-3">{pendingRequests}</span>
            </TabsTrigger>
          ) : null}
        </TabsList>
      </Tabs>
      {view === "fund" ? <FundInbox /> : view === "requests" && admin ? (
        <StatusRequestsPanel />
      ) : (
        <>
          <div className="flex flex-wrap items-center gap-2">
            <Select
              aria-label="Сотрудник"
              className="w-full sm:w-52"
              value={search.get("employee") ?? ""}
              onChange={(e) => setParam("employee", e.target.value)}
            >
              <option value="">Все сотрудники</option>
              <option value="none">Сотрудник не определён</option>
              {employees.map((e) => (
                <option key={e.id} value={e.id}>
                  {e.short_name}
                </option>
              ))}
            </Select>
            <Input
              type="date"
              aria-label="Сообщения с даты"
              className="w-36"
              value={search.get("start") ?? ""}
              onChange={(e) => setParam("start", e.target.value)}
            />
            <Input
              type="date"
              aria-label="Сообщения до даты"
              className="w-36"
              value={search.get("end") ?? ""}
              onChange={(e) => setParam("end", e.target.value)}
            />
            <Select
              aria-label="Порядок сообщений"
              className="w-40"
              value={search.get("oldest") ?? "false"}
              onChange={(e) => setParam("oldest", e.target.value)}
            >
              <option value="false">Сначала новые</option>
              <option value="true">Сначала старые</option>
            </Select>
            <Segmented
              label="Проблема"
              value={search.get("problem") ?? ""}
              onChange={(v) => setParam("problem", v)}
              options={PROBLEMS.map((p) => ({ value: p.value, label: p.label }))}
            />
            <Select
              aria-label="Тип сообщения"
              className="w-full sm:w-36"
              value={search.get("kind") ?? ""}
              onChange={(e) => setParam("kind", e.target.value)}
            >
              {KINDS.map((k) => (
                <option key={k.value} value={k.value}>
                  {k.label}
                </option>
              ))}
            </Select>
            {filter ? (
              <Button
                size="sm"
                variant="ghost"
                onClick={() => {
                  const next = new URLSearchParams(search);
                  FILTER_KEYS.forEach((k) => next.delete(k));
                  next.delete("offset");
                  setSearch(next, { replace: true });
                }}
              >
                <X /> Сбросить
              </Button>
            ) : null}
            <span className="text-[12px] text-ink-3 tnum">
              {data
                ? data.total > data.items.length
                  ? `Показано ${data.items.length} из ${data.total}`
                  : `Найдено: ${data.total}`
                : null}
            </span>
            {admin && view === "pending" ? (
              <Button
                size="sm"
                variant="ghost"
                className="sm:ml-auto"
                title="Прочитать заново все сообщения, которые ждут решения: после обновления бота, добавления сотрудников или привязки аккаунтов."
                onClick={() => reparseAll.mutate(undefined)}
                disabled={reparseAll.isPending}
              >
                <RotateCw className={cn(reparseAll.isPending && "animate-spin")} />{" "}
                {reparseAll.isPending ? "Переразбираем…" : "Переразобрать всё"}
              </Button>
            ) : null}
          </div>
          {error ? (
            <ErrorState error={error} onRetry={() => refetch()} />
          ) : !data ? (
            <div className="grid gap-3">
              {Array.from({ length: 3 }, (_, i) => (
                <Skeleton key={i} className="h-40" />
              ))}
            </div>
          ) : !data.items.length ? (
            <EmptyState
              icon={view === "pending" && !filter ? CheckCheck : Inbox}
              title={
                data.total > 0
                  ? "На этой странице записей нет"
                  : filter
                    ? "Ничего не найдено"
                    : view === "pending"
                      ? "Всё разобрано"
                      : "Пусто"
              }
            >
              {data.total > 0
                ? "Вернитесь к предыдущей странице с помощью кнопки ниже."
                : filter
                  ? "Под эти фильтры ничего не подходит."
                  : view === "pending"
                    ? "Бот понял все сообщения. Новые вопросы появятся здесь сами."
                    : "Здесь будут записи, когда они появятся."}
            </EmptyState>
          ) : (
            <ul className="grid gap-3">
              {data.items.map((item) => {
                if (!("trip_daily" in item)) return <InboxCard key={item.parse.id} item={item} />;
                const review = item.trip_daily;
                const key = `trip-${review.daily_id}-${review.status_id}`;
                return item.source
                  ? <InboxCard key={key} item={item.source} tripDaily={review} />
                  : <ManualTripDailyCard key={key} review={review} />;
              })}
            </ul>
          )}
          {data ? (
            <Pagination
              offset={offset}
              total={data.total}
              onChange={(nextOffset) => {
                const next = new URLSearchParams(search);
                if (nextOffset) next.set("offset", String(nextOffset));
                else next.delete("offset");
                setSearch(next, { replace: true });
              }}
            />
          ) : null}
        </>
      )}
    </div>
  );
}

function issueTone(i: Issue) {
  return i.severity === "error" ? "late" : i.severity === "warning" ? "deviation" : "neutral";
}

function Summary({ item }: { item: InboxItem }) {
  const d = item.parse.data as Record<string, unknown> | null;
  if (!d) return <p className="text-[13px] text-ink-2">Ничего не удалось извлечь.</p>;
  if (item.parse.kind === "daily") {
    const intervals = d.intervals as [number, number][];
    return (
      <dl className="grid grid-cols-[8.5rem_1fr] gap-x-3 gap-y-1 text-[13px] tnum">
        <dt className="text-ink-3">Дата</dt>
        <dd>{dayMonth(d.work_date as string)}</dd>
        <dt className="text-ink-3">Время</dt>
        <dd>
          {intervals.map(([a, b]) => `${hm(a)}–${hm(b)}`).join("; ")} ({hm(d.worked_sec as number)})
        </dd>
        <dt className="text-ink-3">Эффективность</dt>
        <dd>
          {d.efficiency !== null ? (
            `${d.efficiency as number}%`
          ) : (
            <span className="text-deviation-ink">не указана</span>
          )}
        </dd>
      </dl>
    );
  }
  const person = d.person as { raw: string } | null;
  return (
    <dl className="grid grid-cols-[8.5rem_1fr] gap-x-3 gap-y-1 text-[13px] tnum">
      <dt className="text-ink-3">Неделя</dt>
      <dd>
        {d.iso_week as number}-я, {dayMonth(d.sprint_start as string)} – {dayMonth(d.sprint_end as string)}
      </dd>
      <dt className="text-ink-3">Сотрудник</dt>
      <dd>{person?.raw ?? <span className="text-deviation-ink">не указан</span>}</dd>
      <dt className="text-ink-3">Дней в плане</dt>
      <dd>{(d.days as unknown[]).length}</dd>
    </dl>
  );
}

function ManualTripDailyCard({ review }: { review: TripDailyReview }) {
  return (
    <li className="grid gap-3 rounded-lg border border-line bg-surface p-4">
      <div className="flex flex-wrap items-center gap-2">
        <Avatar employee={review.employee} size={22} />
        <span className="text-[14px] font-semibold">{review.employee.short_name}</span>
        <Badge tone="outline">дейлик</Badge>
        <span className="ml-auto text-[12px] text-ink-3">{humanDay(review.date)}</span>
      </div>
      <TripDailyReviewActions review={review} />
    </li>
  );
}

function InboxCard({ item, tripDaily }: { item: InboxItem; tripDaily?: TripDailyReview }) {
  const admin = useIsAdmin();
  const p = item.parse;
  const m = item.message;
  const [decision, setDecision] = useState<"approve" | "ignore" | null>(null);
  const [rawHistory, setRawHistory] = useState(false);
  const lateSchedule = p.kind === "schedule" && p.issues.some((issue) => issue.code === "late_change");
  const foreignSchedule = p.kind === "schedule" && p.issues.some((issue) =>
    issue.code === "posted_for_other" || issue.code === "schedule_person_mismatch",
  );
  const text = m.versions.find((v) => v.id === p.message_version_id)?.text ?? m.versions.at(-1)!.text;
  const lineIssues = new Map<number, Issue[]>();
  for (const i of p.issues)
    if (i.line_no) lineIssues.set(i.line_no, [...(lineIssues.get(i.line_no) ?? []), i]);
  const general = p.issues.filter((i) => !i.line_no);

  const resolve = useAdminMutation(
    (resolution: string) => api.post(`/admin/inbox/${p.id}/resolve`, { resolution }),
    {
      success: "Готово",
    },
  );
  const reparse = useAdminMutation(() => api.post<{ detail: string }>(`/admin/inbox/${p.id}/reparse`), {
    success: "Переразобрано текущим парсером",
  });

  const d = p.data as Record<string, unknown> | null;
  const fixHref = p.kind === "daily" && typeof d?.work_date === "string" && p.employee
    ? `/admin/days?employee=${p.employee.id}&date=${d.work_date}&edit=fact`
    : null;

  return (
    <li className="grid gap-4 rounded-lg border border-line bg-surface p-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
      <div className="grid content-start gap-3">
        <div className="flex flex-wrap items-center gap-2">
          {p.employee ? <Avatar employee={p.employee} size={22} /> : null}
          <span className="text-[14px] font-semibold">{p.employee?.short_name ?? m.author_name}</span>
          <Badge tone="outline">{p.kind === "daily" ? "дейлик" : "расписание"}</Badge>
          <Badge tone={p.status === "failed" ? "late" : p.status === "partial" ? "deviation" : "accent"}>
            {p.status === "failed" ? "не разобрано" : p.status === "partial" ? "с вопросами" : "разобрано"}
          </Badge>
          {p.version > 1 ? <Badge>правка {p.version - 1}</Badge> : null}
          <span className="ml-auto text-[12px] text-ink-3">
            {relative(m.versions.at(-1)!.edited_at ?? m.sent_at)}
          </span>
        </div>
        <pre className="max-h-[28rem] overflow-auto rounded-md border border-line bg-bg p-3 font-sans text-[13px] leading-[1.55] whitespace-pre-wrap [overflow-wrap:anywhere]">
          {text.split("\n").map((line, n) => {
            const issues = lineIssues.get(n + 1);
            const bad = issues?.some((i) => i.severity !== "info");
            return (
              <span
                key={n}
                className={cn(
                  "-mx-1 block rounded-sm px-1",
                  issues && (bad ? "bg-late-soft" : "bg-deviation-soft"),
                )}
              >
                {line || " "}
                {issues ? (
                  <span className="ml-2 text-[11px] text-ink-2">
                    ← {issues.map((i) => i.message).join("; ")}
                  </span>
                ) : null}
              </span>
            );
          })}
        </pre>
        {m.versions.length > 1 ? (
          <details onToggle={(event) => setRawHistory(event.currentTarget.open)} className="text-[12px]">
            <summary className="cursor-pointer text-accent-ink">Все версии сообщения · {m.versions.length}</summary>
            {rawHistory ? <div className="mt-3"><SourceMessage rawId={m.id} title="История текста сообщения" /></div> : null}
          </details>
        ) : null}
        {p.resolution !== "pending" && !tripDaily ? (
          <span className="text-[12px] text-ink-3">Решение: {RESOLUTION[p.resolution]}</span>
        ) : null}
      </div>
      <div className="grid content-start gap-3">
        {tripDaily ? <TripDailyReviewActions review={tripDaily} /> : null}
        {general.length ? (
          <ul className="grid gap-1.5">
            {general.map((i, n) => (
              <li key={n} className="flex items-start gap-2 text-[13px]">
                <Badge tone={issueTone(i)}>
                  {i.severity === "error" ? "ошибка" : i.severity === "warning" ? "вопрос" : "заметка"}
                </Badge>
                <span className="text-ink-2">{i.message}</span>
              </li>
            ))}
          </ul>
        ) : null}
        {!tripDaily ? <Summary item={item} /> : null}
        {p.kind === "schedule" && d && p.employee ? (
          <Link className="w-fit text-[12px] text-accent-ink hover:underline" to={`/plans/${d.iso_year}/${d.iso_week}?employee=${p.employee.id}`}>
            История расписания и исходные сообщения
          </Link>
        ) : null}
        {item.plan_change ? (
          <ScheduleComparison preview={item.plan_change} pending={p.resolution === "pending"} employeeId={p.employee?.id} />
        ) : null}
        {lateSchedule && p.resolution === "pending" ? (
          <p className="rounded-md border border-deviation/30 bg-deviation-soft/40 p-3 text-[12px] leading-relaxed text-ink-2">
            Это предупреждение о позднем изменении расписания. Результат одобрения для каждого дня показан
            в сравнении выше. Более поздняя ручная правка имеет приоритет. Подтверждённый невыход сохраняется
            до отдельной отмены администратором.
          </p>
        ) : null}
        {p.employee_unresolved && !foreignSchedule ? <LinkIdentity item={item} /> : null}
        {!tripDaily || p.is_latest && p.resolution === "pending" ? admin ? (
          <div className="mt-1 flex flex-wrap gap-2">
            {foreignSchedule && p.resolution === "pending" && d ? <AssignSchedule item={item} /> : null}
            {fixHref ? (
              <Button asChild size="sm" variant="primary">
                <Link
                  to={fixHref}
                  title="Открыть форму времени и эффективности. После сохранения запись закроется как исправленная."
                >
                  <Pencil /> Исправить факт дня
                </Link>
              </Button>
            ) : null}
            {p.resolution === "pending" && d && !p.employee_unresolved && !foreignSchedule ? (
              <Button
                size="sm"
                title={
                  lateSchedule
                    ? "Одобрить новый план после проверки изменений и пересчёта опозданий."
                    : "Подтвердить разбор сообщения и убрать запись из инбокса."
                }
                onClick={() => (lateSchedule ? setDecision("approve") : resolve.mutate("accepted"))}
                disabled={resolve.isPending}
              >
                <Check /> {lateSchedule ? "Одобрить новый план" : tripDaily ? "Подтвердить разбор" : "Принять как есть"}
              </Button>
            ) : null}
            {p.resolution === "pending" ? (
              <Button
                size="sm"
                variant="ghost"
                title="Это не дейлик и не расписание. Убрать из инбокса; данные из сообщения не учитываются."
                onClick={() => setDecision("ignore")}
                disabled={resolve.isPending}
              >
                <EyeOff /> Игнорировать
              </Button>
            ) : (
              <Button
                size="sm"
                variant="ghost"
                onClick={() => resolve.mutate("pending")}
                disabled={resolve.isPending}
              >
                Вернуть в инбокс
              </Button>
            )}
            <Button
              size="sm"
              variant="ghost"
              title="Разобрать исходное сообщение заново текущей версией бота: после обновления парсера, добавления сотрудника или привязки аккаунта."
              onClick={() => reparse.mutate()}
              disabled={reparse.isPending}
            >
              <RotateCw /> Переразобрать
            </Button>
            <p className="basis-full text-[12px] leading-snug text-ink-3">
              {foreignSchedule
                ? "«Принять за сотрудника» — подтвердить, кому принадлежит расписание из этого сообщения."
                : lateSchedule
                ? "«Одобрить новый план» — подтвердить эту версию с учётом показанного расчёта. «Игнорировать» — отклонить эту версию; прежний пригодный план сохранится."
                : tripDaily
                ? "«Подтвердить разбор» — закрыть вопрос по тексту дейлика."
                : "«Принять как есть» — подтвердить разбор и закрыть вопрос."}{" "}
              «Переразобрать» — прочитать сообщение заново, если бот обновился или в справочнике появился
              сотрудник.
            </p>
          </div>
        ) : (
          <p className="text-[12px] text-ink-3">Исправить, принять или игнорировать можно в режиме админа.</p>
        ) : null}
      </div>
      <Dialog open={decision !== null} onOpenChange={(open) => !open && setDecision(null)}>
        <DialogContent
          title={decision === "approve" ? "Одобрить новое расписание?" : "Исключить сообщение из расчётов?"}
          className="top-[5vh] max-h-[90dvh] w-[min(94vw,42rem)] overflow-y-auto"
        >
          {decision === "approve" ? (
            <>
              <p className="mb-4 text-[13px] leading-relaxed text-ink-2">
                Новый план будет применён к этой версии расписания. Опоздания и итоги пересчитаются — при
                переносе начала позже опоздание может уменьшиться или исчезнуть. Фактические интервалы берутся
                из дейлика.
              </p>
              {item.plan_change ? (
                <ScheduleComparison preview={item.plan_change} />
              ) : (
                <p className="text-[13px] text-deviation-ink">
                  Сравнение недоступно. Проверьте исходное сообщение и версии в разделе «Планы».
                </p>
              )}
            </>
          ) : (
            <p className="text-[13px] leading-relaxed text-ink-2">
              {p.kind === "schedule"
                ? "Эта версия расписания не будет учитываться. Предыдущая пригодная версия сохранится. Подтверждённый невыход не отменяется."
                : "Дейлики из этого сообщения будут отозваны. Для точечного изменения откройте день в таблице."}
            </p>
          )}
          <div className="mt-5 flex flex-wrap justify-end gap-2">
            <Button variant="ghost" onClick={() => setDecision(null)}>
              Отмена
            </Button>
            <Button
              variant={decision === "approve" ? "primary" : "danger"}
              disabled={resolve.isPending || (decision === "approve" && !item.plan_change)}
              onClick={() =>
                resolve.mutate(decision === "approve" ? "accepted" : "ignored", {
                  onSuccess: () => setDecision(null),
                })
              }
            >
              {decision === "approve" ? "Одобрить и пересчитать" : "Исключить сообщение"}
            </Button>
          </div>
        </DialogContent>
      </Dialog>
    </li>
  );
}

function LinkIdentity({ item }: { item: InboxItem }) {
  const admin = useIsAdmin();
  const person =
    item.parse.kind === "schedule"
      ? ((item.parse.data as { person?: { raw: string } | null } | null)?.person ?? null)
      : null;
  const identities = useIdentities().data ?? [];
  const employees = useEmployees().data ?? [];
  const identity = identities.find((i) => i.telegram_user_id === item.message.author_tg_id);
  const suggested = item.candidates[0]?.id ?? identity?.suggested_employee?.id;
  const [employeeId, setEmployeeId] = useState<string>(suggested ? String(suggested) : "");
  const link = useAdminMutation(
    () =>
      api.put<{ detail: string }>(`/admin/identities/${identity!.id}`, { employee_id: Number(employeeId) }),
    { success: (r) => `Аккаунт привязан. ${r.detail}` },
  );
  return (
    <div className="grid gap-2 rounded-md bg-deviation-soft/60 p-3 text-[13px]">
      <p className="flex items-center gap-1.5 font-medium text-deviation-ink">
        <Link2 className="size-4" /> Сотрудник не определён
      </p>
      {item.candidates.length ? (
        <p className="text-ink-2">
          Похожие по фамилии: {item.candidates.map((c) => c.short_name).join(", ")}
        </p>
      ) : identity?.suggested_employee ? (
        <p className="text-ink-2">Бот предлагает: {identity.suggested_employee.short_name}</p>
      ) : null}
      {person && !item.candidates.length ? (
        <div className="grid gap-2">
          <p className="text-ink-2">
            «{person.raw}» нет в справочнике. Добавьте сотрудника, затем нажмите «Переразобрать».
          </p>
          {admin ? (
            <Button asChild size="sm" variant="primary" className="w-fit">
              <Link to={`/admin/employees?new=${encodeURIComponent(person.raw)}`}>Добавить в справочник</Link>
            </Button>
          ) : null}
        </div>
      ) : admin && identity ? (
        <div className="flex flex-wrap items-center gap-2">
          <Select
            className="w-56"
            value={employeeId}
            onChange={(e) => setEmployeeId(e.target.value)}
            aria-label="Сотрудник для привязки"
          >
            <option value="">Выберите сотрудника</option>
            {employees.map((e) => (
              <option key={e.id} value={e.id}>
                {e.short_name}
              </option>
            ))}
          </Select>
          <Button
            size="sm"
            variant="primary"
            disabled={!employeeId || link.isPending}
            onClick={() => link.mutate(undefined)}
          >
            Привязать аккаунт
          </Button>
        </div>
      ) : (
        <p className="text-ink-3">После привязки аккаунта бот переразберёт все его сообщения.</p>
      )}
    </div>
  );
}
