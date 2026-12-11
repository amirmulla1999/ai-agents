// Consent per purpose (backend services/consent.py holds the wording): Account → Privacy choices to give
// or withdraw each one, and a one-time prompt for purposes the person has not answered yet.
import { useQuery } from "@tanstack/react-query";
import { ShieldCheck } from "lucide-react";
import { api } from "../api/client";
import { Badge, Button, Card, ErrorText, formatDate, useAction } from "./ui";

export interface ConsentPurpose {
  purpose: string;
  title: string;
  text: string;
  without: string;
  required: boolean;
  granted: boolean | null; // null: not asked yet
  decided_at: string | null;
  notice_version: string | null;
}
export interface Consents {
  notice_version: string;
  purposes: ConsentPurpose[];
}

const KEY = ["consents"];

function useConsents() {
  return useQuery({ queryKey: KEY, queryFn: () => api<Consents>("/account/consents") });
}

function useDecide(source: "prompt" | "settings") {
  return useAction(({ purpose, granted }: { purpose: string; granted: boolean }) =>
    api<Consents>(`/account/consents/${purpose}`, { method: "PUT", body: { granted, source } }),
  );
}

export function PrivacyChoices() {
  const consents = useConsents();
  const decide = useDecide("settings");
  return (
    <Card title="Privacy choices">
      <p className="mb-3 text-sm text-slate-600">
        What you allow HireFinch to do with your data, besides running your account. Change any of these at any time; turning one off is as easy as
        turning it on.
      </p>
      {consents.error && <ErrorText error={consents.error} />}
      <ul className="space-y-3">
        {consents.data?.purposes.map((p) => (
          <li key={p.purpose} className="rounded-xl border border-slate-200 p-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="text-sm font-semibold text-slate-900">{p.title}</h3>
              {p.required ? (
                <Badge tone="slate">Needed for the service</Badge>
              ) : (
                <Badge tone={p.granted ? "green" : p.granted === false ? "slate" : "amber"}>
                  {p.granted ? "Allowed" : p.granted === false ? "Not allowed" : "Not answered"}
                </Badge>
              )}
            </div>
            <p className="mt-1 text-sm text-slate-600">{p.text}</p>
            <p className="mt-1 text-xs text-slate-500">
              {p.required ? p.without : `If not allowed: ${p.without}`}
              {p.decided_at && ` Last changed ${formatDate(p.decided_at)}.`}
            </p>
            {!p.required && (
              <Button
                className="mt-2"
                variant={p.granted ? "secondary" : "primary"}
                busy={decide.isPending && decide.variables?.purpose === p.purpose}
                onClick={() => decide.mutate({ purpose: p.purpose, granted: !p.granted })}
              >
                {p.granted ? "Turn off" : "Allow"}
              </Button>
            )}
          </li>
        ))}
      </ul>
      {decide.error && <ErrorText error={decide.error} />}
    </Card>
  );
}

/** Shown once, above every page, until each optional purpose has an answer. */
export function ConsentPrompt() {
  const consents = useConsents();
  const decide = useDecide("prompt");
  const open = consents.data?.purposes.filter((p) => !p.required && p.granted === null) ?? [];
  if (open.length === 0) return null;
  return (
    <section aria-labelledby="consent-prompt" className="mb-6 rounded-2xl border border-indigo-200 bg-indigo-50/60 p-4">
      <h2 id="consent-prompt" className="flex items-center gap-2 text-sm font-semibold text-slate-900">
        <ShieldCheck className="size-4 text-indigo-600" aria-hidden /> Your privacy choices
      </h2>
      <p className="mt-1 text-sm text-slate-600">Both are optional. Until you answer, neither is used. You can change them later in Account → Privacy choices.</p>
      <ul className="mt-3 space-y-3">
        {open.map((p) => (
          <li key={p.purpose} className="rounded-xl bg-surface p-3">
            <h3 className="text-sm font-semibold text-slate-900">{p.title}</h3>
            <p className="mt-1 text-sm text-slate-600">{p.text}</p>
            <p className="mt-1 text-xs text-slate-500">If not allowed: {p.without}</p>
            <div className="mt-2 flex gap-2">
              <Button variant="primary" onClick={() => decide.mutate({ purpose: p.purpose, granted: true })} disabled={decide.isPending}>
                Allow
              </Button>
              <Button onClick={() => decide.mutate({ purpose: p.purpose, granted: false })} disabled={decide.isPending}>
                Don't allow
              </Button>
            </div>
          </li>
        ))}
      </ul>
      {decide.error && <ErrorText error={decide.error} />}
    </section>
  );
}
