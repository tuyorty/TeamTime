import { Check } from "lucide-react";
import { useState } from "react";

import { api } from "@/api/client";
import { useAdminMutation, useEmployees } from "@/api/queries";
import type { InboxItem } from "@/api/types";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogTrigger } from "@/components/ui/dialog";
import { Field, Select, Textarea } from "@/components/ui/field";

export function AssignSchedule({ item }: { item: InboxItem }) {
  const [open, setOpen] = useState(false);
  const [employeeId, setEmployeeId] = useState("");
  const [reason, setReason] = useState("");
  const query = useEmployees();
  const employees = query.data ?? [];
  const suggested = item.candidates.length === 1 ? item.candidates[0]?.id : undefined;
  const selected = employees.find((employee) => employee.id === Number(employeeId || suggested));
  const submit = useAdminMutation(
    (targetId: number) => api.post<{ detail: string }>(`/admin/inbox/${item.parse.id}/assign-schedule`, {
      employee_id: targetId,
      reason: reason.trim(),
    }),
    { success: (result) => result.detail },
  );
  const person = (item.parse.data as { person?: { raw: string } } | null)?.person;
  const valid = !!selected && reason.trim().length > 0 && !submit.isPending;

  return (
    <Dialog open={open} onOpenChange={(next) => {
      if (submit.isPending) return;
      if (next) {
        setEmployeeId("");
        setReason("");
        submit.reset();
      }
      setOpen(next);
    }}>
      <DialogTrigger asChild>
        <Button size="sm" variant="primary"><Check /> Принять за сотрудника</Button>
      </DialogTrigger>
      {open ? (
        <DialogContent title="Принять расписание за сотрудника" description={`Отправитель: ${item.message.author_name}`}
          className="top-[5dvh] max-h-[90dvh] overflow-y-auto sm:top-[12vh] sm:max-h-[76vh]">
          <form className="grid gap-4" onSubmit={(event) => {
            event.preventDefault();
            if (selected && valid) submit.mutate(selected.id, { onSuccess: () => setOpen(false) });
          }}>
            {person ? <p className="text-[13px] text-ink-2">В расписании указан <b>{person.raw}</b>.</p> : null}
            <Field label="Чьё это расписание" hint="Решение относится к этой версии сообщения. Привязку Telegram менять не нужно.">
              <Select value={selected?.id ?? ""} onChange={(event) => setEmployeeId(event.target.value)} disabled={!query.data}>
                <option value="" disabled>Выберите сотрудника</option>
                {employees.map((employee) => <option key={employee.id} value={employee.id}>{employee.full_name}</option>)}
              </Select>
            </Field>
            {query.isError ? <Button className="w-fit" onClick={() => void query.refetch()}>Повторить загрузку сотрудников</Button> : null}
            <Field label="Причина" hint="Причина и сотрудник будут видны в журнале правок.">
              <Textarea value={reason} maxLength={500} onChange={(event) => setReason(event.target.value)}
                placeholder="Например, расписание отправлено по просьбе сотрудника" className="min-h-16" />
            </Field>
            <p className="text-[12px] text-ink-2">Если в расписании есть поздняя правка или другой вопрос, он останется в инбоксе для отдельного решения.</p>
            {submit.isError ? <p role="alert" className="text-[13px] text-late-ink">{submit.error.message}</p> : null}
            <div className="flex flex-wrap justify-end gap-2">
              <Button variant="ghost" onClick={() => setOpen(false)} disabled={submit.isPending}>Отмена</Button>
              <Button variant="primary" type="submit" disabled={!valid}>Подтвердить расписание</Button>
            </div>
          </form>
        </DialogContent>
      ) : null}
    </Dialog>
  );
}
