import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import { Card, formatDate } from "./ui";

export type AIUsageInfo = { used: number; limit: number; resets_at: string };

/** Today's AI requests against the daily limit the server sets (0: no limit). */
export function AIUsage() {
  const query = useQuery({ queryKey: ["ai-usage"], queryFn: () => api<AIUsageInfo>("/ai-usage"), refetchInterval: 60_000 });
  const usage = query.data;
  if (!usage) return null;
  const share = usage.limit ? Math.min(1, usage.used / usage.limit) : 0;
  const full = usage.limit > 0 && usage.used >= usage.limit;
  return (
    <Card title="AI use today">
      <p className="text-sm text-slate-700">
        {usage.limit
          ? <>{usage.used} of {usage.limit} AI requests used today.</>
          : <>{usage.used} AI requests today. There is no daily limit.</>}
      </p>
      {usage.limit > 0 && (
        <div
          className="mt-3 h-2 overflow-hidden rounded-full bg-slate-100"
          role="progressbar"
          aria-label="AI requests used today"
          aria-valuemin={0}
          aria-valuemax={usage.limit}
          aria-valuenow={Math.min(usage.used, usage.limit)}
        >
          <div className={full ? "h-full bg-amber-500" : "h-full bg-indigo-600"} style={{ width: `${share * 100}%` }} />
        </div>
      )}
      <p className="mt-3 text-xs text-slate-500">
        {full ? "The limit is reached: resume tailoring, emails and the assistant work without AI until it resets" : "The count starts again"}{" "}
        on {formatDate(usage.resets_at, true)}. Requests go to the AI provider you set up under Integrations.
      </p>
    </Card>
  );
}
