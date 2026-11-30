import { Plus, Trash2, UserPen } from "lucide-react";
import { useState } from "react";
import { useSearchParams } from "react-router";

import { api } from "@/api/client";
import { keys, useAdminMutation, useEmployees, useMeta } from "@/api/queries";
import type { Employee, EmployeeIn } from "@/api/types";
import { Avatar } from "@/components/domain/Avatar";
import { AvatarEditor } from "@/components/domain/AvatarEditor";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { Field, Input, Select, Switch, Textarea } from "@/components/ui/field";
import { Skeleton } from "@/components/ui/skeleton";
import { cn } from "@/lib/cn";
import { employeeColor } from "@/lib/colors";
import { hm, money } from "@/lib/format";
import { useTheme } from "@/lib/theme";
import { CalculationHistory } from "./CalculationHistory";
import { DEPARTMENTS, departmentOf, useDepartmentFilter, type Department } from "@/lib/departments";
import { DepartmentFilter } from "@/components/domain/DepartmentFilter";
import {
  DEFAULT_AVATAR_CROP,
  loadAvatar,
  prepareAvatar,
  readAvatar,
  type AvatarCrop,
  type AvatarSource,
} from "@/lib/avatar";

const COLORS = ["blue", "orange", "aqua", "yellow", "magenta", "green", "violet", "red"];
const COLOR_NAMES: Record<string, string> = {
  blue: "синий",
  orange: "оранжевый",
  aqua: "бирюзовый",
  yellow: "жёлтый",
  magenta: "розовый",
  green: "зелёный",
  violet: "фиолетовый",
  red: "красный",
};
const SHORT_NAME = /^[А-ЯЁ][а-яё]+(?:-[А-ЯЁ][а-яё]+)?\s+[А-ЯЁ]\.\s?(?:[А-ЯЁ]\.)?$/;

export function EmployeesTab() {
  const { data } = useEmployees(true);
  const department = useDepartmentFilter();
  const [search, setSearch] = useSearchParams();
  const prefill = search.get("new");
  const editId = search.get("edit");
  const [editing, setEditing] = useState<Employee | "new" | null>(prefill !== null ? "new" : null);
  const currentEditing = editing ?? data?.find((employee) => String(employee.id) === editId) ?? null;
  const close = () => {
    setEditing(null);
    if (prefill !== null || editId !== null) setSearch({}, { replace: true });
  };
  if (!data) return <Skeleton className="h-80" />;
  return (
    <div className="grid gap-3">
      <div className="flex items-center justify-between gap-3">
        <p className="text-[13px] text-ink-2">
          Краткое имя должно совпадать со строкой в расписании: по ней бот находит сотрудника.
        </p>
        <Button variant="primary" onClick={() => setEditing("new")}>
          <Plus /> Добавить
        </Button>
      </div>
      <DepartmentFilter value={department.department} onChange={department.setDepartment} />
      <div className="overflow-x-auto rounded-lg border border-line bg-surface">
        <table className="w-full min-w-[860px] border-collapse text-[13px]">
          <thead className="border-b border-line bg-surface-2/60 text-left text-[12px] text-ink-3">
            <tr>
              <th scope="col" className="px-3 py-2 font-medium">
                Сотрудник
              </th>
              <th scope="col" className="px-3 py-2 font-medium">
                В расписании
              </th>
              <th scope="col" className="px-3 py-2 font-medium">
                Должность
              </th>
              <th scope="col" className="px-3 py-2 text-right font-medium">
                График для нормы
              </th>
              <th scope="col" className="px-3 py-2 text-right font-medium">
                Оклад, ₽/мес
              </th>
              <th scope="col" className="px-3 py-2 text-right font-medium">
                Переработка, ₽/ч
              </th>
              <th scope="col" className="px-3 py-2" />
            </tr>
          </thead>
          <tbody>
            {data.filter(department.matches).map((e) => (
              <tr
                key={e.id}
                className={cn("border-b border-line last:border-b-0", !e.is_active && "text-ink-3")}
              >
                <td className="px-3 py-2">
                  <span className="flex items-center gap-2">
                    <Avatar employee={e} size={24} />
                    <span className="font-medium">{e.full_name}</span>
                    <Badge>{DEPARTMENTS[departmentOf(e)]}</Badge>
                    {!e.is_active ? <Badge>не активен</Badge> : null}
                  </span>
                </td>
                <td className="px-3 py-2">{e.short_name}</td>
                <td className="px-3 py-2 text-ink-2">{e.position}</td>
                <td className="px-3 py-2 text-right tnum">{e.monthly_norm_minutes === 9600 ? "8 ч/день" : e.monthly_norm_minutes === 4800 ? "4 ч/день" : `${hm(e.monthly_norm_minutes * 60)} в месяц`}</td>
                <td className="px-3 py-2 text-right tnum">{e.fixed_salary != null ? money(e.fixed_salary) : "—"}</td>
                <td className="px-3 py-2 text-right tnum">{Number(e.hourly_rate).toLocaleString("ru-RU")}</td>
                <td className="px-3 py-2 text-right">
                  <Button size="sm" variant="ghost" onClick={() => setEditing(e)}>
                    <UserPen /> Изменить
                  </Button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <Dialog open={!!currentEditing} onOpenChange={(o) => !o && close()}>
        {currentEditing ? (
          <DialogContent
            className="max-h-[80dvh] overflow-y-auto"
            title={currentEditing === "new" ? "Новый сотрудник" : currentEditing.full_name}
            description="Изменения попадут в журнал правок."
          >
            <EmployeeForm
              employee={currentEditing === "new" ? null : currentEditing}
              prefillShortName={prefill ?? ""}
              onDone={close}
            />
          </DialogContent>
        ) : null}
      </Dialog>
    </div>
  );
}

function EmployeeForm({
  employee,
  prefillShortName = "",
  onDone,
}: {
  employee: Employee | null;
  prefillShortName?: string;
  onDone: () => void;
}) {
  const { isDark } = useTheme();
  const today = useMeta().data?.today ?? new Date().toISOString().slice(0, 10);
  const [form, setForm] = useState({
    full_name: employee?.full_name ?? "",
    short_name: employee?.short_name ?? prefillShortName,
    position: employee?.position ?? "",
    department: employee?.department ?? "software",
    phone: employee?.phone ?? "",
    about: employee?.about ?? "",
    expertise: employee?.expertise ?? "",
    help_with: employee?.help_with ?? "",
    effectiveMonth: today.slice(0, 7),
    avatar_url: employee?.avatar_url ?? "",
    normMode: !employee || employee.monthly_norm_minutes === 9600 ? "full" : employee.monthly_norm_minutes === 4800 ? "half" : "custom",
    norm: employee && ![9600, 4800].includes(employee.monthly_norm_minutes) ? String(employee.monthly_norm_minutes / 60) : "",
    salary: employee?.fixed_salary != null ? String(employee.fixed_salary) : "",
    rate: employee ? String(Number(employee.hourly_rate)) : "0",
    color: employee?.color || COLORS[0]!,
    is_active: employee?.is_active ?? true,
  });
  const set = (k: keyof typeof form) => (v: string | boolean) => setForm((f) => ({ ...f, [k]: v }));
  const shortError =
    form.short_name && !SHORT_NAME.test(form.short_name.trim()) ? "Как в расписании: «Иванов И.И.»" : null;
  const normHours = form.normMode === "full" ? 160 : form.normMode === "half" ? 80 : Number(form.norm.replace(",", "."));
  const normMinutes = Math.round(normHours * 60);
  const normError = form.normMode === "custom" && (!form.norm.trim() || !(normHours >= 0 && normHours <= 400))
    ? "Укажите от 0 до 400 часов"
    : form.normMode === "custom" && [9600, 4800].includes(normMinutes)
      ? "Для 160 или 80 часов выберите график на 8 или 4 часа"
      : null;
  const rate = form.rate.trim().replace(",", ".");
  const salary = form.salary.trim().replace(",", ".");
  const [editedTerms, setEditedTerms] = useState({ norm: false, rate: false, salary: false });
  const editTerm = (term: keyof typeof editedTerms) => setEditedTerms((current) => ({ ...current, [term]: true }));
  const rateError = !rate || !Number.isFinite(Number(rate)) || Number(rate) < 0 ? "Укажите ставку от нуля" : null;
  const salaryError = salary && !/^\d+(?:\.\d{1,2})?$/.test(salary) ? "Укажите сумму от нуля с точностью до копеек" : null;
  const [photoError, setPhotoError] = useState<string | null>(null);
  const [photoLoading, setPhotoLoading] = useState(false);
  const [photoSource, setPhotoSource] = useState<AvatarSource | null>(null);
  const [photoCrop, setPhotoCrop] = useState<AvatarCrop>({ ...DEFAULT_AVATAR_CROP });

  const save = useAdminMutation(
    async () => {
      const body: Omit<EmployeeIn, "monthly_norm_minutes" | "hourly_rate"> & Partial<Pick<EmployeeIn, "monthly_norm_minutes" | "hourly_rate">> = {
        full_name: form.full_name.trim(),
        short_name: form.short_name.trim(),
        position: form.position.trim(),
        department: form.department as Department,
        phone: form.phone.trim(),
        about: form.about.trim(),
        expertise: form.expertise.trim(),
        help_with: form.help_with.trim(),
        terms_effective_from: `${form.effectiveMonth}-01`,
        avatar_url: photoSource ? await prepareAvatar(photoSource, photoCrop) : form.avatar_url,
        ...(!employee || editedTerms.norm ? { monthly_norm_minutes: normMinutes } : {}),
        ...(!employee || editedTerms.rate ? { hourly_rate: rate } : {}),
        ...(editedTerms.salary && salary ? { fixed_salary: salary } : {}),
        color: form.color,
        is_active: form.is_active,
      };
      return employee ? api.put(`/admin/employees/${employee.id}`, body) : api.post("/admin/employees", body);
    },
    {
      success: employee ? "Сотрудник сохранён" : "Сотрудник добавлен",
      invalidate: [
        ["employees"],
        ["employee"],
        ["today"],
        ["day-summary"],
        ["week"],
        ["month"],
        ["finances"],
        ["calculator-finance"],
        ["plans"],
        ["calculation-history"],
      ],
    },
  );

  const [confirmDelete, setConfirmDelete] = useState(false);
  const remove = useAdminMutation(() => api.delete<{ detail: string }>(`/admin/employees/${employee!.id}`), {
    success: (r) => `Сотрудник удалён. ${r.detail}`,
    invalidate: [
      [...keys.employees(true)],
      ["employees"],
      ["week"],
      ["month"],
      ["today"],
      ["plans"],
      ["inbox"],
      [...keys.identities],
    ],
  });

  return (
    <form
      className="grid gap-3"
      onSubmit={(e) => {
        e.preventDefault();
        if (!form.full_name.trim() || !form.short_name.trim() || shortError || normError || rateError || salaryError || photoLoading || save.isPending) return;
        save.mutate(undefined, { onSuccess: onDone });
      }}
    >
      <Field label="ФИО полностью">
        <Input
          value={form.full_name}
          onChange={(e) => set("full_name")(e.target.value)}
          placeholder="Иванов Иван Иванович"
        />
      </Field>
      <Field label="Как в расписании" error={shortError} hint="По этой строке бот узнаёт сотрудника">
        <Input
          value={form.short_name}
          onChange={(e) => set("short_name")(e.target.value)}
          placeholder="Иванов И.И."
        />
      </Field>
      <Field label="Должность" hint="Видна в карточке и отчётах">
        <Input value={form.position} onChange={(e) => set("position")(e.target.value)} />
      </Field>
      <Field label="Отдел" hint="Программисты сверху, лаборатория снизу; внутри отдела — по алфавиту">
        <Select value={form.department} onChange={(event) => set("department")(event.target.value)}>
          {Object.entries(DEPARTMENTS).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
        </Select>
      </Field>
      <Field
        label="Фотография"
        error={photoError}
        hint="JPEG, PNG или WebP, до 10 МБ. После выбора настройте положение и масштаб."
      >
        <Input
          type="file"
          accept="image/jpeg,image/png,image/webp"
          disabled={photoLoading}
          className="h-auto py-1.5"
          onChange={async (event) => {
            const file = event.target.files?.[0];
            event.target.value = "";
            if (!file) return;
            setPhotoError(null);
            setPhotoLoading(true);
            try {
              setPhotoSource(await loadAvatar(file));
              setPhotoCrop({ ...DEFAULT_AVATAR_CROP });
            } catch (error) {
              setPhotoError(error instanceof Error ? error.message : "Не удалось прочитать фотографию.");
            } finally {
              setPhotoLoading(false);
            }
          }}
        />
      </Field>
      {photoSource ? <AvatarEditor source={photoSource} crop={photoCrop} onChange={setPhotoCrop} /> : null}
      {form.avatar_url || photoSource ? (
        <div className="flex items-center gap-3">
          {!photoSource ? (
            <img
              src={form.avatar_url}
              alt="Фотография сотрудника"
              className="size-14 rounded-full object-cover"
            />
          ) : null}
          {!photoSource ? (
            <Button
              size="sm"
              disabled={photoLoading}
              onClick={async () => {
                setPhotoError(null);
                setPhotoLoading(true);
                try {
                  setPhotoSource(await readAvatar(form.avatar_url));
                  setPhotoCrop({ ...DEFAULT_AVATAR_CROP });
                } catch (error) {
                  setPhotoError(error instanceof Error ? error.message : "Не удалось прочитать фотографию.");
                } finally {
                  setPhotoLoading(false);
                }
              }}
            >
              Настроить фото
            </Button>
          ) : null}
          <Button
            size="sm"
            variant="ghost"
            onClick={() => {
              setPhotoSource(null);
              setPhotoError(null);
              set("avatar_url")("");
            }}
          >
            Убрать фото
          </Button>
        </div>
      ) : null}
      <Field label="Телефон" hint="Для связи с сотрудником, необязательно">
        <Input type="tel" maxLength={40} value={form.phone} onChange={(e) => set("phone")(e.target.value)} />
      </Field>
      <Field label="Направления работы">
        <Textarea maxLength={500} value={form.expertise} onChange={(e) => set("expertise")(e.target.value)} />
      </Field>
      <Field label="С чем может помочь">
        <Textarea maxLength={500} value={form.help_with} onChange={(e) => set("help_with")(e.target.value)} />
      </Field>
      <Field
        label="Условия оплаты применять с месяца"
        hint="Предыдущие месяцы сохраняют действовавшие условия. Изменение задним числом пересчитает соответствующий период."
      >
        <Input
          type="month"
          required
          min="2000-01"
          max="2100-12"
          value={form.effectiveMonth}
          onChange={(e) => set("effectiveMonth")(e.target.value)}
        />
      </Field>
      {employee ? <CalculationHistory employeeId={employee.id} /> : null}
      <Field label="О сотруднике" hint="Специализация, интересы, с какими вопросами обращаться">
        <Textarea maxLength={500} value={form.about} onChange={(e) => set("about")(e.target.value)} />
      </Field>
      <Field label="График для нормы" hint="При 8 или 4 часах в день норма зависит от производственного календаря.">
        <Select value={form.normMode} onChange={(event) => {
          editTerm("norm");
          set("normMode")(event.target.value);
        }}>
          <option value="full">Пятидневка, 8 ч в день</option>
          <option value="half">Пятидневка, 4 ч в день</option>
          <option value="custom">Своя месячная норма</option>
        </Select>
      </Field>
      {form.normMode === "custom" ? (
        <Field label="Своя норма, ч/мес" error={normError}>
          <Input inputMode="decimal" value={form.norm} onChange={(event) => {
            editTerm("norm");
            set("norm")(event.target.value);
          }} />
        </Field>
      ) : null}
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Оклад, ₽/мес" error={salaryError} hint={employee ? "Сумма за месяц. Измените её, чтобы задать новый оклад с выбранного месяца." : "Если оставить пустым, начальный оклад составит договорную норму × ставку."}>
          <Input inputMode="decimal" value={form.salary} onChange={(event) => {
            editTerm("salary");
            set("salary")(event.target.value);
          }} />
        </Field>
        <Field label="Ставка переработки, ₽/ч" error={rateError}>
          <Input inputMode="decimal" value={form.rate} onChange={(event) => {
            editTerm("rate");
            set("rate")(event.target.value);
          }} />
        </Field>
      </div>
      <Field label="Цвет на графиках">
        <Select value={form.color} onChange={(e) => set("color")(e.target.value)}>
          {COLORS.map((c) => (
            <option key={c} value={c}>
              {COLOR_NAMES[c]}
            </option>
          ))}
        </Select>
      </Field>
      <div className="flex items-center gap-2">
        <span
          className="size-4 rounded-full"
          style={{ background: employeeColor(form.color, employee?.id ?? 1, isDark) }}
        />
        <Switch
          checked={form.is_active}
          onChange={set("is_active")}
          label="Активен (показывается в таблице)"
        />
      </div>
      {employee && confirmDelete ? (
        <div
          role="alert"
          className="grid gap-2 rounded-md border border-late/40 bg-late-soft/60 p-3 text-[13px]"
        >
          <p className="font-medium text-late-ink">Удалить {employee.short_name}?</p>
          <p className="text-ink-2">
            Вместе с сотрудником удалятся его планы, дейлики и статусы дней. Исходные сообщения останутся, а
            привязанный аккаунт Telegram отвяжется. Отменить удаление нельзя. Если человек просто ушёл из
            команды, лучше выключить «Активен»: история сохранится.
          </p>
          <div className="flex justify-end gap-2">
            <Button size="sm" variant="ghost" onClick={() => setConfirmDelete(false)}>
              Не удалять
            </Button>
            <Button
              size="sm"
              variant="danger"
              disabled={remove.isPending}
              onClick={() => remove.mutate(undefined, { onSuccess: onDone })}
            >
              <Trash2 /> Удалить навсегда
            </Button>
          </div>
        </div>
      ) : null}
      <div className="mt-2 flex justify-end gap-2">
        {employee && !confirmDelete ? (
          <Button variant="danger" className="mr-auto" onClick={() => setConfirmDelete(true)}>
            <Trash2 /> Удалить
          </Button>
        ) : null}
        <Button variant="ghost" onClick={onDone}>
          Отмена
        </Button>
        <Button
          type="submit"
          variant="primary"
          disabled={
            !form.full_name.trim() ||
            !form.short_name.trim() ||
            !!shortError ||
            !!normError ||
            !!rateError ||
            !!salaryError ||
            photoLoading ||
            save.isPending
          }
        >
          {employee ? "Сохранить" : "Добавить сотрудника"}
        </Button>
      </div>
    </form>
  );
}
