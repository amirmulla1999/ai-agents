// Account → download a copy of everything HireFinch keeps about you (DPDP Act / GDPR right of access).
import { Download } from "lucide-react";
import { Card } from "./ui";

export function DataExport() {
  return (
    <Card title="Your data">
      <p className="mb-3 text-sm text-slate-600">
        Download everything kept about you: profile, settings, jobs, matches, applications, emails, the activity log and your resume files, in one zip.
        Passwords and sign-in tokens are left out for your safety.
      </p>
      <a
        href="/api/account/export"
        download
        className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-surface px-3.5 py-2 text-sm font-medium text-slate-700 shadow-xs transition hover:bg-slate-50"
      >
        <Download className="size-4" aria-hidden /> Download my data
      </a>
    </Card>
  );
}
