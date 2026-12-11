// Employer organisations: company pages, team seats and verification (see api/organizations.py).

export type AccountType = "seeker" | "employer";
export type OrgRole = "owner" | "admin" | "recruiter";

export interface OrgPermissions {
  edit: boolean;
  edit_domain: boolean;
  verify: boolean;
  invite: boolean;
  invite_admins: boolean;
  manage_roles: boolean;
}

export interface Organization {
  id: number;
  name: string;
  domain: string;
  website: string | null;
  logo_url: string | null;
  size: string | null;
  industry: string | null;
  hq_country: string | null;
  verified: boolean;
  verified_at: string | null;
  verification_method: "work_email" | "dns_txt" | null;
  created_at: string | null;
  my_role: OrgRole;
  my_member_id: number;
  permissions: OrgPermissions;
}

export interface OrgMember {
  id: number;
  email: string;
  full_name: string | null;
  role: OrgRole;
  status: "invited" | "active";
  joined_at: string | null;
  invited_at: string | null;
  is_me: boolean;
}

export interface OrganizationDetail extends Organization {
  members: OrgMember[];
}

export interface OrgInvitation {
  organization_id: number;
  name: string;
  domain: string;
  verified: boolean;
  role: OrgRole;
  invited_at: string | null;
}

export interface MyOrganizations {
  account_type: AccountType;
  organizations: Organization[];
  invitations: OrgInvitation[];
}

export interface OrgMessage {
  message: string;
  sent: boolean;
  dev_link?: string;
}

export const ORG_SIZES = ["1-10", "11-50", "51-200", "201-500", "501-1000", "1001-5000", "5001+"] as const;

export const ROLE_LABELS: Record<OrgRole, string> = { owner: "Owner", admin: "Admin", recruiter: "Recruiter" };
