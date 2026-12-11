// Jobs → saved searches: keep the filters on screen under a name, apply them later, and get new matches by email.
import { useQuery } from "@tanstack/react-query";
import { Bell, BellOff, Bookmark, X } from "lucide-react";
import { useState } from "react";
import { api } from "../api/client";
import { Button, ErrorText, TextInput, cx, useAction } from "./ui";

export interface SavedSearch {
  id: number;
  name: string;
  filters: Record<string, string | number | boolean>;
  notify: boolean;
  notified_on: string | null;
}

// Filters only: the sort order and page are how you look at the list, not what you are looking for.
const NOT_FILTERS = new Set(["sort", "page"]);

export function currentFilters(values: Record<string, string>): Record<string, string> {
  return Object.fromEntries(Object.entries(values).filter(([k, v]) => v && !NOT_FILTERS.has(k)));
}

export function SavedSearches({ values, onApply }: { values: Record<string, string>; onApply: (filters: Record<string, string>) => void }) {
  const list = useQuery({ queryKey: ["saved-searches"], queryFn: () => api<SavedSearch[]>("/saved-searches") });
  const [naming, setNaming] = useState(false);
  const [name, setName] = useState("");
  const filters = currentFilters(values);
  const save = useAction(
    () => api<SavedSearch>("/saved-searches", { body: { name: name.trim(), filters, notify: true } }),
    () => {
      setNaming(false);
      setName("");
    },
  );
  const toggle = useAction((s: SavedSearch) => api(`/saved-searches/${s.id}`, { method: "PATCH", body: { notify: !s.notify } }));
  const remove = useAction((s: SavedSearch) => api(`/saved-searches/${s.id}`, { method: "DELETE" }));
  const searches = list.data ?? [];
  const same = (s: SavedSearch) => JSON.stringify(sorted(stringify(s.filters))) === JSON.stringify(sorted(filters));

  if (searches.length === 0 && Object.keys(filters).length === 0) return null; // nothing to save yet
  return (
    <div className="mb-4 flex flex-wrap items-center gap-2 text-sm" aria-label="Saved searches">
      {searches.map((s) => (
        <span
          key={s.id}
          className={cx(
            "inline-flex items-center gap-1 rounded-full border py-0.5 pl-3 pr-1",
            same(s) ? "border-indigo-300 bg-indigo-50 text-indigo-800" : "border-slate-200 bg-surface text-slate-700",
          )}
        >
          <button type="button" className="font-medium hover:underline" onClick={() => onApply(stringify(s.filters))}>
            {s.name}
          </button>
          <button
            type="button"
            className="rounded-full p-1 text-slate-500 hover:bg-slate-100"
            aria-label={s.notify ? `Stop emailing new jobs for ${s.name}` : `Email me new jobs for ${s.name}`}
            title={s.notify ? "Emails new jobs once a day" : "No emails"}
            onClick={() => toggle.mutate(s)}
          >
            {s.notify ? <Bell className="size-3.5" aria-hidden /> : <BellOff className="size-3.5" aria-hidden />}
          </button>
          <button
            type="button"
            className="rounded-full p-1 text-slate-500 hover:bg-slate-100"
            aria-label={`Delete saved search ${s.name}`}
            onClick={() => remove.mutate(s)}
          >
            <X className="size-3.5" aria-hidden />
          </button>
        </span>
      ))}
      {Object.keys(filters).length > 0 && !searches.some(same) && (naming ? (
        <form
          className="inline-flex items-center gap-1"
          onSubmit={(e) => {
            e.preventDefault();
            if (name.trim()) save.mutate();
          }}
        >
          <TextInput aria-label="Name for this search" placeholder="e.g. Pune backend" maxLength={80} value={name} onChange={(e) => setName(e.target.value)} className="w-48 py-1" autoFocus />
          <Button type="submit" variant="primary" busy={save.isPending} disabled={!name.trim()}>
            Save
          </Button>
          <Button type="button" onClick={() => setNaming(false)}>
            Cancel
          </Button>
        </form>
      ) : (
        <Button onClick={() => setNaming(true)}>
          <Bookmark className="size-4" aria-hidden /> Save this search
        </Button>
      ))}
      <ErrorText error={save.error ?? toggle.error ?? remove.error} />
    </div>
  );
}

function stringify(filters: SavedSearch["filters"]): Record<string, string> {
  return Object.fromEntries(Object.entries(filters).map(([k, v]) => [k, String(v)]));
}

function sorted(filters: Record<string, string>): [string, string][] {
  return Object.entries(filters).sort(([a], [b]) => a.localeCompare(b));
}
