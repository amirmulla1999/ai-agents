// Dashboard → applications nobody has answered yet, with a nudge to follow up.
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router";
import { api } from "../api/client";
import { Button, Card, ErrorText, formatDate, useAction } from "./ui";

export interface FollowUp {
  id: number;
  job_id: number;
  title: string;
  company: string;
  due_at: string;
}

export function FollowUps() {
  const list = useQuery({ queryKey: ["follow-ups"], queryFn: () => api<FollowUp[]>("/follow-ups") });
  const snooze = useAction((id: number) => api(`/follow-ups/${id}/snooze`, { body: { days: 3 } }));
  const dismiss = useAction((id: number) => api(`/follow-ups/${id}/dismiss`, { method: "POST" }));
  const items = list.data ?? [];
  if (items.length === 0) return null;
  return (
    <Card title={`Follow up (${items.length})`}>
      <p className="mb-3 text-sm text-slate-600">
        No answer yet on these. A short note saying you are still interested often helps. Change how long to wait under Automation.
      </p>
      <ul className="divide-y divide-slate-100">
        {items.map((f) => (
          <li key={f.id} className="flex flex-wrap items-center justify-between gap-2 py-2">
            <div className="min-w-0">
              <Link to={`/jobs/${f.job_id}`} className="font-medium text-indigo-700 hover:underline">
                {f.title}
              </Link>
              <span className="text-slate-600"> at {f.company}</span>
              <div className="text-xs text-slate-500">Due {formatDate(f.due_at)}</div>
            </div>
            <div className="flex gap-1">
              <Button busy={snooze.isPending && snooze.variables === f.id} onClick={() => snooze.mutate(f.id)}>
                Remind me in 3 days
              </Button>
              <Button busy={dismiss.isPending && dismiss.variables === f.id} onClick={() => dismiss.mutate(f.id)}>
                Done
              </Button>
            </div>
          </li>
        ))}
      </ul>
      <ErrorText error={snooze.error ?? dismiss.error} />
    </Card>
  );
}
