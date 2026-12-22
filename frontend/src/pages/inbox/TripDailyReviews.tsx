import { useState } from "react";
import { Link } from "react-router";

import { api } from "@/api/client";
import { useAdminMutation } from "@/api/queries";
import type { TripDailyReview } from "@/api/types";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent } from "@/components/ui/dialog";
import { Field, Textarea } from "@/components/ui/field";
import { hm, humanDay } from "@/lib/format";

const LABELS = { pending: "Ждёт одобрения", accepted: "Одобрено", rejected: "Отклонено" };

export function TripDailyReviewActions({ review }: { review: TripDailyReview }) {
  const [accepted, setAccepted] = useState<boolean | null>(null);
  const [note, setNote] = useState("");
  const save = useAdminMutation(
    (accepted: boolean) =>
      api.post(`/admin/trip-dailies/${review.daily_id}/${review.status_id}/decision`, { accepted, note }),
    { success: "Решение сохранено" },
  );
  const choose = (accepted: boolean) => {
    setNote("");
    setAccepted(accepted);
  };

  return (
    <div className="grid gap-2 rounded-md border border-line bg-bg p-3">
      <div className="flex flex-wrap items-center gap-2">
        <b className="text-[13px]">Дейлик за день командировки</b>
        <Badge tone={review.state === "pending" ? "deviation" : review.state === "accepted" ? "accent" : "neutral"}>
          {LABELS[review.state]}
        </Badge>
        <Link className="text-[12px] text-accent-ink hover:underline sm:ml-auto"
          to={`/admin/days?employee=${review.employee.id}&date=${review.date}`}>
          Открыть день
        </Link>
      </div>
      <p className="text-[13px] text-ink-2 tnum">
        {humanDay(review.date)} · {review.intervals.map(([start, end]) => `${hm(start)}–${hm(end)}`).join("; ")}
      </p>
      <p className="text-[13px] tnum">
        Командировка {hm(review.trip_credit_sec)} · Дейлик {hm(review.daily_worked_sec)}
        {review.daily_credit_sec === null
          ? " · укажите эффективность"
          : ` · с учётом эффективности ${hm(review.daily_credit_sec)}`}
      </p>
      {review.decision_note ? <p className="text-[12px] text-ink-3">{review.decision_note}</p> : null}
      {review.state === "pending" ? (
        <div className="grid gap-2">
          <p className="text-[12px] text-ink-3">До решения учитываются только часы командировки.</p>
          <div className="flex flex-wrap gap-2">
            <Button size="sm" variant="primary" disabled={review.daily_credit_sec === null}
              onClick={() => choose(true)}>Одобрить работу</Button>
            <Button size="sm" onClick={() => choose(false)}>Отклонить зачёт</Button>
          </div>
        </div>
      ) : null}
      <Dialog open={accepted !== null} onOpenChange={(open) => !open && setAccepted(null)}>
        {accepted !== null ? (
          <DialogContent title={accepted ? "Одобрить работу в командировке" : "Отклонить зачёт по дейлику"}>
            <form className="grid gap-4" onSubmit={(event) => {
              event.preventDefault();
              save.mutate(accepted, { onSuccess: () => setAccepted(null) });
            }}>
              <p className="text-[13px]">{review.employee.short_name} · {humanDay(review.date)}</p>
              <p className="text-[13px] text-ink-2">
                {accepted
                  ? `В зачёте будет ${hm(review.trip_credit_sec + (review.daily_credit_sec ?? 0))} за день.`
                  : `В зачёте будет ${hm(review.trip_credit_sec)} за командировку. Дейлик сохранится в истории.`}
              </p>
              <Field label="Комментарий к решению">
                <Textarea maxLength={500} value={note} onChange={(e) => setNote(e.target.value)} />
              </Field>
              <Button type="submit" variant="primary" disabled={save.isPending}>Подтвердить решение</Button>
            </form>
          </DialogContent>
        ) : null}
      </Dialog>
    </div>
  );
}
