// Job → the offer: pay, deadline and notes, kept with the job, and a reminder before the deadline.
import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { api } from "../api/client";
import { Alert, Button, Card, ErrorText, Field, Select, TextArea, TextInput, formatDate, useAction } from "./ui";

export interface Offer {
  pay: number | null;
  currency: string | null;
  period: "year" | "month" | "hour";
  deadline: string | null;
  notes: string | null;
}

// Statuses where recording an offer makes sense: you applied, and nobody said no.
export const OFFER_STATES = ["applied", "recruiter_contacted", "interview_scheduled", "offer", "accepted"];

const PERIODS = { year: "a year", month: "a month", hour: "an hour" } as const;

export function OfferCard({ jobId, status }: { jobId: number; status: string }) {
  const query = useQuery({ queryKey: ["offer", jobId], queryFn: () => api<{ offer: Offer | null; status: string }>(`/jobs/${jobId}/offer`) });
  const offer = query.data?.offer ?? null;
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState({ pay: "", currency: "INR", period: "year", deadline: "", notes: "" });
  useEffect(() => {
    if (offer)
      setDraft({
        pay: offer.pay === null ? "" : String(offer.pay),
        currency: offer.currency ?? "INR",
        period: offer.period,
        deadline: offer.deadline ?? "",
        notes: offer.notes ?? "",
      });
  }, [offer]);
  const save = useAction(
    () =>
      api(`/jobs/${jobId}/offer`, {
        method: "PUT",
        body: {
          pay: draft.pay ? Number(draft.pay) : null,
          currency: draft.currency.trim().toUpperCase() || null,
          period: draft.period,
          deadline: draft.deadline || null,
          notes: draft.notes.trim() || null,
        },
      }),
    () => setEditing(false),
  );
  if (!OFFER_STATES.includes(status)) return null;
  const set = (key: keyof typeof draft) => (e: { target: { value: string } }) => setDraft({ ...draft, [key]: e.target.value });

  if (!editing && !offer)
    return (
      <Card title="Offer">
        <p className="mb-3 text-sm text-slate-600">Got an offer? Keep the details here and get a reminder before you need to answer.</p>
        <Button variant="primary" onClick={() => setEditing(true)}>
          Record an offer
        </Button>
      </Card>
    );
  if (!editing && offer)
    return (
      <Card title="Offer" actions={<Button onClick={() => setEditing(true)}>Edit</Button>}>
        <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
          <dt className="text-slate-500">Pay</dt>
          <dd>{offer.pay !== null ? `${offer.pay.toLocaleString()} ${offer.currency ?? ""} ${PERIODS[offer.period]}` : "Not entered"}</dd>
          <dt className="text-slate-500">Answer by</dt>
          <dd>{offer.deadline ? formatDate(offer.deadline) : "No deadline"}</dd>
          {offer.notes && (
            <>
              <dt className="text-slate-500">Notes</dt>
              <dd className="whitespace-pre-line">{offer.notes}</dd>
            </>
          )}
        </dl>
        {status === "offer" && <p className="mt-3 text-xs text-slate-500">Accepted or declined? Update the status above.</p>}
      </Card>
    );
  return (
    <Card title="Offer">
      <form
        className="grid gap-3 sm:grid-cols-3"
        onSubmit={(e) => {
          e.preventDefault();
          save.mutate();
        }}
      >
        <Field label="Pay">
          <TextInput type="number" min={0} step="any" value={draft.pay} onChange={set("pay")} />
        </Field>
        <Field label="Currency" hint="e.g. INR, USD">
          <TextInput maxLength={3} value={draft.currency} onChange={set("currency")} />
        </Field>
        <Field label="Per">
          <Select value={draft.period} onChange={set("period")}>
            <option value="year">Year</option>
            <option value="month">Month</option>
            <option value="hour">Hour</option>
          </Select>
        </Field>
        <Field label="Answer by" hint="We remind you two days before" className="sm:col-span-1">
          <TextInput type="date" value={draft.deadline} onChange={set("deadline")} />
        </Field>
        <Field label="Notes" className="sm:col-span-2">
          <TextArea rows={2} maxLength={2000} value={draft.notes} onChange={set("notes")} />
        </Field>
        <div className="flex gap-2 sm:col-span-3">
          <Button type="submit" variant="primary" busy={save.isPending}>
            Save offer
          </Button>
          <Button type="button" onClick={() => setEditing(false)}>
            Cancel
          </Button>
        </div>
        {!offer && status !== "offer" && (
          <div className="sm:col-span-3">
            <Alert>Saving moves this job to Offer in your tracker.</Alert>
          </div>
        )}
        <div className="sm:col-span-3">
          <ErrorText error={save.error} />
        </div>
      </form>
    </Card>
  );
}
