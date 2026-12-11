// Organisation settings for employers: company profile, verification by work email, and the team.
// What each person may do comes from the server (`permissions`); the server enforces it again.

import { useQuery } from "@tanstack/react-query";
import { BadgeCheck, Building2, MailCheck, UserPlus } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router";
import { api } from "../api/client";
import {
  ORG_SIZES,
  ROLE_LABELS,
  type MyOrganizations,
  type OrgMember,
  type OrgMessage,
  type OrgRole,
  type OrganizationDetail,
} from "../api/organizations";
import { DevLink } from "../components/AuthShell";
import { Alert, Badge, Button, Card, Empty, ErrorText, Field, Loading, PageHeader, Select, TextInput, formatDate, useAction } from "../components/ui";

type Profile = { name: string; domain: string; website: string; logo_url: string; size: string; industry: string; hq_country: string };

const EMPTY: Profile = { name: "", domain: "", website: "", logo_url: "", size: "", industry: "", hq_country: "" };

function toProfile(org: OrganizationDetail): Profile {
  return {
    name: org.name,
    domain: org.domain,
    website: org.website ?? "",
    logo_url: org.logo_url ?? "",
    size: org.size ?? "",
    industry: org.industry ?? "",
    hq_country: org.hq_country ?? "",
  };
}

/** Empty strings become null, so a cleared field is cleared on the server too. */
function toBody(p: Profile, withDomain: boolean) {
  const body: Record<string, string | null> = {
    name: p.name.trim(),
    website: p.website.trim() || null,
    logo_url: p.logo_url.trim() || null,
    size: p.size || null,
    industry: p.industry.trim() || null,
    hq_country: p.hq_country.trim().toUpperCase() || null,
  };
  if (withDomain) body.domain = p.domain.trim();
  return body;
}

function ProfileFields({ value, onChange, disabled, domainDisabled }: { value: Profile; onChange: (p: Profile) => void; disabled?: boolean; domainDisabled?: boolean }) {
  const set = (key: keyof Profile) => (e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>) => onChange({ ...value, [key]: e.target.value });
  return (
    <div className="grid gap-4 sm:grid-cols-2">
      <Field label="Company name">
        <TextInput required minLength={2} maxLength={200} value={value.name} onChange={set("name")} disabled={disabled} />
      </Field>
      <Field label="Company domain" hint="The domain of your work email, like acme.com. Free email providers are not accepted.">
        <TextInput required value={value.domain} onChange={set("domain")} disabled={disabled || domainDisabled} placeholder="acme.com" />
      </Field>
      <Field label="Website">
        <TextInput value={value.website} onChange={set("website")} disabled={disabled} placeholder="https://acme.com" />
      </Field>
      <Field label="Logo URL" hint="An https:// image address.">
        <TextInput value={value.logo_url} onChange={set("logo_url")} disabled={disabled} placeholder="https://acme.com/logo.png" />
      </Field>
      <Field label="Company size">
        <Select value={value.size} onChange={set("size")} disabled={disabled}>
          <option value="">Not set</option>
          {ORG_SIZES.map((s) => (
            <option key={s} value={s}>
              {s} people
            </option>
          ))}
        </Select>
      </Field>
      <Field label="Industry">
        <TextInput maxLength={100} value={value.industry} onChange={set("industry")} disabled={disabled} placeholder="Software" />
      </Field>
      <Field label="Headquarters country" hint="Two-letter code, like IN or US.">
        <TextInput maxLength={2} value={value.hq_country} onChange={set("hq_country")} disabled={disabled} placeholder="IN" />
      </Field>
    </div>
  );
}

function CreateOrganization() {
  const [profile, setProfile] = useState<Profile>(EMPTY);
  const create = useAction(() => api<OrganizationDetail>("/organizations", { body: toBody(profile, true) }));
  return (
    <Card title={<span className="flex items-center gap-2"><Building2 className="size-4 text-indigo-600" aria-hidden /> Create your organisation</span>}>
      <p className="mb-4 text-sm text-slate-600">
        Set up your company page. You become its owner; next you verify it with a work email at the company domain, then invite your team.
      </p>
      <form
        className="space-y-4"
        onSubmit={(e) => {
          e.preventDefault();
          create.mutate();
        }}
      >
        <ProfileFields value={profile} onChange={setProfile} />
        <ErrorText error={create.error} />
        <Button type="submit" variant="primary" busy={create.isPending} disabled={profile.name.trim().length < 2 || !profile.domain.trim()}>
          Create organisation
        </Button>
      </form>
    </Card>
  );
}

function Invitations({ data }: { data: MyOrganizations }) {
  const accept = useAction((id: number) => api(`/organizations/${id}/invitations/accept`, { method: "POST" }));
  const decline = useAction((id: number) => api(`/organizations/${id}/invitations/decline`, { method: "POST" }));
  if (data.invitations.length === 0) return null;
  return (
    <Card title="Invitations">
      <ul className="divide-y divide-slate-100">
        {data.invitations.map((inv) => (
          <li key={inv.organization_id} className="flex flex-wrap items-center justify-between gap-3 py-3 first:pt-0 last:pb-0">
            <div className="min-w-0">
              <p className="font-medium text-slate-900">
                {inv.name} {inv.verified && <Badge tone="green">Verified</Badge>}
              </p>
              <p className="text-sm text-slate-500">
                {inv.domain} · join as {ROLE_LABELS[inv.role].toLowerCase()}
              </p>
            </div>
            <div className="flex gap-2">
              <Button variant="primary" busy={accept.isPending && accept.variables === inv.organization_id} onClick={() => accept.mutate(inv.organization_id)}>
                Accept
              </Button>
              <Button variant="ghost" onClick={() => decline.mutate(inv.organization_id)}>
                Decline
              </Button>
            </div>
          </li>
        ))}
      </ul>
      <div className="mt-3">
        <ErrorText error={accept.error ?? decline.error} />
      </div>
    </Card>
  );
}

function ProfileCard({ org }: { org: OrganizationDetail }) {
  const [profile, setProfile] = useState<Profile>(() => toProfile(org));
  const [saved, setSaved] = useState(false);
  useEffect(() => setProfile(toProfile(org)), [org]);
  const save = useAction(
    () => api<OrganizationDetail>(`/organizations/${org.id}`, { method: "PATCH", body: toBody(profile, org.permissions.edit_domain) }),
    () => setSaved(true),
  );
  return (
    <Card title="Company profile" actions={org.verified ? <Badge tone="green">Verified</Badge> : <Badge tone="amber">Not verified</Badge>}>
      <form
        className="space-y-4"
        onSubmit={(e) => {
          e.preventDefault();
          setSaved(false);
          save.mutate();
        }}
      >
        <ProfileFields value={profile} onChange={(p) => { setSaved(false); setProfile(p); }} disabled={!org.permissions.edit} domainDisabled={!org.permissions.edit_domain} />
        {!org.permissions.edit && <p className="text-sm text-slate-500">Only owners and admins can edit the company profile.</p>}
        {org.verified && org.permissions.edit && <p className="text-sm text-slate-500">The domain of a verified organisation cannot change.</p>}
        <ErrorText error={save.error} />
        {saved && <Alert tone="success">Saved.</Alert>}
        {org.permissions.edit && (
          <Button type="submit" variant="primary" busy={save.isPending}>
            Save profile
          </Button>
        )}
      </form>
    </Card>
  );
}

function VerificationCard({ org }: { org: OrganizationDetail }) {
  const [email, setEmail] = useState("");
  const [sent, setSent] = useState<OrgMessage | null>(null);
  const start = useAction(() => api<OrgMessage>(`/organizations/${org.id}/verification`, { body: { email: email.trim() } }), setSent);
  return (
    <Card title={<span className="flex items-center gap-2"><BadgeCheck className="size-4 text-indigo-600" aria-hidden /> Verification</span>}>
      {org.verified ? (
        <Alert tone="success">
          Verified on {formatDate(org.verified_at)} with a work email at {org.domain}. Your team can now be invited.
        </Alert>
      ) : org.permissions.verify ? (
        <form
          className="space-y-4"
          onSubmit={(e) => {
            e.preventDefault();
            setSent(null);
            start.mutate();
          }}
        >
          <p className="text-sm text-slate-600">
            Prove the organisation is yours: we email a link to an address at <strong>{org.domain}</strong>. Open it while signed in to finish. Only verified
            organisations can invite a team and, later, post jobs.
          </p>
          <Field label="Your work email" hint={`An address at ${org.domain}. Free email providers like Gmail or Outlook do not count.`}>
            <TextInput type="email" required value={email} onChange={(e) => setEmail(e.target.value)} placeholder={`you@${org.domain}`} autoComplete="email" />
          </Field>
          <ErrorText error={start.error} />
          {sent && (
            <>
              <Alert tone="success">{sent.message}</Alert>
              <DevLink link={sent.dev_link} />
            </>
          )}
          <Button type="submit" variant="primary" busy={start.isPending} disabled={!email.includes("@")}>
            <MailCheck className="size-4" aria-hidden /> Send verification email
          </Button>
        </form>
      ) : (
        <Alert tone="info">This organisation is not verified yet. An owner or admin can verify it.</Alert>
      )}
    </Card>
  );
}

function canRemove(org: OrganizationDetail, m: OrgMember): boolean {
  if (m.is_me) return true;
  if (org.my_role === "owner") return true;
  return org.my_role === "admin" && m.role === "recruiter";
}

function TeamCard({ org }: { org: OrganizationDetail }) {
  const [email, setEmail] = useState("");
  const [role, setRole] = useState<OrgRole>("recruiter");
  const [invited, setInvited] = useState<OrgMessage | null>(null);
  const invite = useAction(() => api<OrgMessage>(`/organizations/${org.id}/invitations`, { body: { email: email.trim(), role } }), (r) => {
    setInvited(r);
    setEmail("");
  });
  const changeRole = useAction(({ id, role }: { id: number; role: OrgRole }) =>
    api(`/organizations/${org.id}/members/${id}`, { method: "PATCH", body: { role } }),
  );
  const remove = useAction((id: number) => api(`/organizations/${org.id}/members/${id}`, { method: "DELETE" }));
  return (
    <Card title={<span className="flex items-center gap-2"><UserPlus className="size-4 text-indigo-600" aria-hidden /> Team</span>}>
      <div className="overflow-x-auto">
        <table className="w-full text-left text-sm">
          <thead className="border-b border-slate-200 text-xs uppercase text-slate-500">
            <tr>
              <th className="py-2 pr-3">Person</th>
              <th className="py-2 pr-3">Role</th>
              <th className="py-2 pr-3">Status</th>
              <th className="py-2" aria-label="Actions" />
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-100">
            {org.members.map((m) => (
              <tr key={m.id}>
                <td className="py-2.5 pr-3">
                  <span className="block font-medium text-slate-900">
                    {m.full_name || m.email} {m.is_me && <span className="text-xs font-normal text-slate-500">(you)</span>}
                  </span>
                  {m.full_name && <span className="block text-xs text-slate-500">{m.email}</span>}
                </td>
                <td className="py-2.5 pr-3">
                  {org.permissions.manage_roles && !m.is_me ? (
                    <Select
                      aria-label={`Role of ${m.email}`}
                      className="w-auto py-1"
                      value={m.role}
                      onChange={(e) => changeRole.mutate({ id: m.id, role: e.target.value as OrgRole })}
                    >
                      {(m.status === "active" ? (["owner", "admin", "recruiter"] as const) : (["admin", "recruiter"] as const)).map((r) => (
                        <option key={r} value={r}>
                          {ROLE_LABELS[r]}
                        </option>
                      ))}
                    </Select>
                  ) : (
                    ROLE_LABELS[m.role]
                  )}
                </td>
                <td className="py-2.5 pr-3">
                  {m.status === "active" ? <Badge tone="green">Joined {formatDate(m.joined_at)}</Badge> : <Badge tone="amber">Invited</Badge>}
                </td>
                <td className="py-2.5 text-right">
                  {canRemove(org, m) && (
                    <Button variant="ghost" className="py-1" onClick={() => remove.mutate(m.id)}>
                      {m.is_me ? "Leave" : m.status === "invited" ? "Withdraw" : "Remove"}
                    </Button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="mt-3 space-y-3">
        <ErrorText error={changeRole.error ?? remove.error} />
        {org.permissions.invite ? (
          <form
            className="flex flex-wrap items-end gap-3 border-t border-slate-100 pt-4"
            onSubmit={(e) => {
              e.preventDefault();
              setInvited(null);
              invite.mutate();
            }}
          >
            <Field label="Invite by work email" className="min-w-56 flex-1">
              <TextInput type="email" required value={email} onChange={(e) => setEmail(e.target.value)} placeholder={`colleague@${org.domain}`} />
            </Field>
            <Field label="Role">
              <Select value={role} onChange={(e) => setRole(e.target.value as OrgRole)}>
                <option value="recruiter">Recruiter</option>
                {org.permissions.invite_admins && <option value="admin">Admin</option>}
              </Select>
            </Field>
            <Button type="submit" variant="primary" busy={invite.isPending} disabled={!email.includes("@")}>
              Send invitation
            </Button>
          </form>
        ) : !org.verified ? (
          <Empty>Verify the organisation to invite your team.</Empty>
        ) : null}
        <ErrorText error={invite.error} />
        {invited && (
          <>
            <Alert tone="success">{invited.message}</Alert>
            <DevLink link={invited.dev_link} />
          </>
        )}
      </div>
    </Card>
  );
}

function OrganizationDetailView({ id }: { id: number }) {
  const detail = useQuery({ queryKey: ["organization", id], queryFn: () => api<OrganizationDetail>(`/organizations/${id}`) });
  if (detail.isLoading) return <Loading />;
  if (detail.error) return <ErrorText error={detail.error} />;
  const org = detail.data!;
  return (
    <div className="space-y-6">
      <p className="text-sm text-slate-500">
        Your role: <strong className="text-slate-700">{ROLE_LABELS[org.my_role]}</strong>
      </p>
      <ProfileCard org={org} />
      <VerificationCard org={org} />
      <TeamCard org={org} />
    </div>
  );
}

export function OrganizationPage() {
  const mine = useQuery({ queryKey: ["organizations"], queryFn: () => api<MyOrganizations>("/organizations") });
  const [selected, setSelected] = useState<number | null>(null);
  if (mine.isLoading) return <Loading />;
  if (mine.error) return <ErrorText error={mine.error} />;
  const data = mine.data!;
  const orgs = data.organizations;
  const current = orgs.find((o) => o.id === selected) ?? orgs[0];
  return (
    <div className="space-y-6">
      <PageHeader
        title="Organisation"
        subtitle="Your company page, its verification and your hiring team."
        actions={
          orgs.length > 1 ? (
            <Select aria-label="Organisation" value={current.id} onChange={(e) => setSelected(Number(e.target.value))}>
              {orgs.map((o) => (
                <option key={o.id} value={o.id}>
                  {o.name}
                </option>
              ))}
            </Select>
          ) : undefined
        }
      />
      <Invitations data={data} />
      {current ? <OrganizationDetailView key={current.id} id={current.id} /> : <CreateOrganization />}
    </div>
  );
}

/** The page the verification email links to. Single-use token, so it is sent once even under StrictMode. */
export function OrganizationVerifyPage() {
  const [params] = useSearchParams();
  const token = params.get("token") ?? "";
  const started = useRef(false);
  const verify = useAction((t: string) => api<OrganizationDetail>("/organizations/verify", { body: { token: t } }));
  useEffect(() => {
    if (started.current || !token) return;
    started.current = true;
    verify.mutate(token);
  }, [token, verify]);
  return (
    <div className="mx-auto max-w-xl space-y-6">
      <PageHeader title="Verify organisation" />
      <Card>
        {!token ? (
          <Alert tone="error">This link is missing its token.</Alert>
        ) : verify.isSuccess ? (
          <Alert tone="success">{verify.data.name} is verified. You can now invite your team.</Alert>
        ) : verify.isError ? (
          <ErrorText error={verify.error} />
        ) : (
          <Loading label="Verifying…" />
        )}
        <p className="mt-4 text-sm">
          <Link className="font-medium text-indigo-700 hover:underline" to="/organization">
            Go to your organisation
          </Link>
        </p>
      </Card>
    </div>
  );
}
