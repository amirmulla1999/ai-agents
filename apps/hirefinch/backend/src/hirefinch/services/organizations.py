"""Employer organisations: company pages, seats (owner, admin, recruiter) and verification.

Rules, all enforced here rather than in the UI:

* Only active members can see an organisation; to anyone else it does not exist (404, never 403), so
  ids cannot be probed across organisations.
* Owner: everything. Admin: company profile, verification, inviting and removing recruiters.
  Recruiter: read only (job posting comes in a later phase). An organisation always keeps an owner.
* Verification proves control of a work email at the organisation's domain, through the same
  single-use, hashed, expiring email tokens as account verification (``auth_token``, purpose
  ``verify_org``). Free-mail domains can never be an organisation's domain. Only the person who asked
  can use the link, and only while still an owner or admin.
* Invitations go only to addresses at the organisation's domain, only once it is verified, and are
  accepted only by a signed-in account whose own email is that address and has been verified. The
  answer never says whether the address already has an account.
* Every change writes an audit event for the person who made it.
"""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import BRAND, Settings
from ..db import (
    AccountType,
    AppUser,
    AuthToken,
    Organization,
    OrgMember,
    OrgMemberStatus,
    OrgRole,
    VerificationMethod,
    utcnow,
)
from ..errors import ServiceError
from ..notifications.email import EmailSender
from . import accounts
from .audit import record

VERIFY_ORG_TTL = timedelta(hours=48)
MAX_ORGS_CREATED = 5  # per person; stops a single account from squatting company pages
MAX_PENDING_INVITES = 50  # per organisation; stops invitation email being used to spam

SIZES = ("1-10", "11-50", "51-200", "201-500", "501-1000", "1001-5000", "5001+")
MANAGERS = (OrgRole.OWNER, OrgRole.ADMIN)

# Addresses anyone can sign up for prove nothing about an employer. A domain is free mail when it, or
# a domain it belongs to, is listed (so "mail.yahoo.com" is caught by "yahoo.com").
FREE_MAIL_DOMAINS = frozenset({
    "gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "hotmail.co.uk", "live.com", "msn.com",
    "outlook.in", "yahoo.com", "yahoo.co.in", "yahoo.co.uk", "yahoo.in", "ymail.com", "rocketmail.com",
    "aol.com", "icloud.com", "me.com", "mac.com", "proton.me", "protonmail.com", "protonmail.ch", "pm.me",
    "zoho.com", "zohomail.com", "zohomail.in", "yandex.com", "yandex.ru", "mail.ru", "inbox.ru", "list.ru",
    "bk.ru", "mail.com", "email.com", "gmx.com", "gmx.net", "gmx.de", "web.de", "t-online.de",
    "rediffmail.com", "rediff.com", "tutanota.com", "tutanota.de", "tuta.io", "tuta.com", "hey.com",
    "fastmail.com", "fastmail.fm", "duck.com", "hushmail.com", "qq.com", "163.com", "126.com", "sina.com",
    "naver.com", "daum.net", "libero.it", "orange.fr", "laposte.net", "free.fr", "btinternet.com",
    "comcast.net", "verizon.net", "att.net", "sbcglobal.net", "cox.net", "mailinator.com", "guerrillamail.com",
    "sharklasers.com", "yopmail.com", "10minutemail.com", "temp-mail.org", "tempmail.com", "trashmail.com",
    "getnada.com", "dispostable.com",
})

_LABEL = r"(?!-)[a-z0-9-]{1,63}(?<!-)"
_DOMAIN = re.compile(rf"^(?:{_LABEL}\.)+(?!-)(?=[a-z0-9-]*[a-z])[a-z0-9-]{{2,63}}(?<!-)$")


# ---------------------------------------------------------------- validation


def is_free_mail(domain: str) -> bool:
    parts = domain.lower().strip(".").split(".")
    return any(".".join(parts[i:]) in FREE_MAIL_DOMAINS for i in range(len(parts) - 1))


def normalize_domain(value: str) -> str:
    """``https://www.Acme.com/careers`` -> ``acme.com``. Rejects IPs, single labels and free mail."""
    raw = (value or "").strip().lower()
    host = urlsplit(raw if "://" in raw else f"//{raw}").hostname or ""
    host = host.strip(".")
    if host.startswith("www."):
        host = host[4:]
    try:
        host = host.encode("idna").decode("ascii")
    except UnicodeError:
        host = ""
    if len(host) > 253 or not _DOMAIN.match(host):
        raise ServiceError("invalid_domain", "enter your company's web domain, like acme.com", 422)
    if is_free_mail(host):
        raise ServiceError("free_mail_domain", f"{host} is a free email provider, not a company domain", 422)
    return host


def domain_matches(email: str, domain: str) -> bool:
    """The address is at the domain or one of its subdomains (``jane@eng.acme.com`` for ``acme.com``)."""
    at = email.rsplit("@", 1)[-1].lower()
    return at == domain or at.endswith("." + domain)


def _url(value: str | None, field: str) -> str | None:
    value = (value or "").strip()
    if not value:
        return None
    if "://" not in value:
        value = "https://" + value
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.hostname or len(value) > 500:
        raise ServiceError("invalid_url", f"{field} must be a web address (https://...)", 422)
    return value


def _profile(data: dict[str, Any]) -> dict[str, Any]:
    """Cleans the editable company fields present in ``data``."""
    out: dict[str, Any] = {}
    if "name" in data:
        name = " ".join((data["name"] or "").split())
        if not 2 <= len(name) <= 200:
            raise ServiceError("invalid_name", "the organisation name must be 2 to 200 characters", 422)
        out["name"] = name
    if "website" in data:
        out["website"] = _url(data["website"], "website")
    if "logo_url" in data:
        logo = _url(data["logo_url"], "logo")
        if logo and not logo.startswith("https://"):
            raise ServiceError("invalid_url", "the logo must be served over https", 422)
        out["logo_url"] = logo
    if "size" in data:
        size = data["size"] or None
        if size is not None and size not in SIZES:
            raise ServiceError("invalid_size", f"size must be one of {', '.join(SIZES)}", 422)
        out["size"] = size
    if "industry" in data:
        out["industry"] = " ".join((data["industry"] or "").split())[:100] or None
    if "hq_country" in data:
        country = (data["hq_country"] or "").strip().upper() or None
        if country is not None and not re.fullmatch(r"[A-Z]{2}", country):
            raise ServiceError("invalid_country", "use a two-letter country code, like IN or US", 422)
        out["hq_country"] = country
    return out


# ---------------------------------------------------------------- access


async def membership(db: AsyncSession, org_id: int, user: AppUser, *roles: str) -> tuple[Organization, OrgMember]:
    """The organisation and the user's active seat in it. Not a member: 404. Wrong role: 403."""
    row = (await db.execute(
        select(Organization, OrgMember).join(OrgMember, OrgMember.organization_id == Organization.id)
        .where(Organization.id == org_id, OrgMember.user_id == user.id, OrgMember.status == OrgMemberStatus.ACTIVE)
    )).first()
    if row is None:
        raise ServiceError("not_found", "organisation not found", 404)
    org, member = row
    if roles and member.role not in roles:
        raise ServiceError("forbidden", "your role in this organisation does not allow that", 403)
    return org, member


async def _audit(db: AsyncSession, user: AppUser, action: str, message: str, org: Organization,
                 **details: Any) -> None:
    await record(db, user.id, f"org.{action}", message, actor="user", entity=("organization", org.id),
                 details={"organization_id": org.id, **details})


async def _active_owners(db: AsyncSession, org_id: int) -> int:
    return int(await db.scalar(select(func.count(OrgMember.id)).where(
        OrgMember.organization_id == org_id, OrgMember.role == OrgRole.OWNER,
        OrgMember.status == OrgMemberStatus.ACTIVE)) or 0)


async def _verified_elsewhere(db: AsyncSession, org: Organization) -> bool:
    return await db.scalar(select(Organization.id).where(
        Organization.domain == org.domain, Organization.verified_at.is_not(None), Organization.id != org.id)) is not None


# ---------------------------------------------------------------- organisations


async def my_organizations(db: AsyncSession, user: AppUser) -> list[tuple[Organization, OrgMember]]:
    rows = await db.execute(
        select(Organization, OrgMember).join(OrgMember, OrgMember.organization_id == Organization.id)
        .where(OrgMember.user_id == user.id, OrgMember.status == OrgMemberStatus.ACTIVE).order_by(Organization.id))
    return [(o, m) for o, m in rows.all()]


async def members(db: AsyncSession, org: Organization) -> list[tuple[OrgMember, AppUser | None]]:
    rows = await db.execute(
        select(OrgMember, AppUser).outerjoin(AppUser, AppUser.id == OrgMember.user_id)
        .where(OrgMember.organization_id == org.id).order_by(OrgMember.status, OrgMember.id))
    return [(m, u) for m, u in rows.all()]


async def create(db: AsyncSession, user: AppUser, data: dict[str, Any]) -> tuple[Organization, OrgMember]:
    created = await db.scalar(select(func.count(Organization.id)).where(Organization.created_by_id == user.id))
    if (created or 0) >= MAX_ORGS_CREATED:
        raise ServiceError("too_many_organizations", f"one account can create at most {MAX_ORGS_CREATED} organisations", 409)
    fields = _profile({"name": data.get("name"), **{k: v for k, v in data.items() if k != "name"}})
    org = Organization(domain=normalize_domain(data.get("domain") or ""), created_by_id=user.id, **fields)
    db.add(org)
    await db.flush()
    member = OrgMember(organization_id=org.id, user_id=user.id, email=user.email, role=OrgRole.OWNER,
                       status=OrgMemberStatus.ACTIVE, joined_at=utcnow())
    db.add(member)
    user.account_type = AccountType.EMPLOYER
    await db.flush()
    await _audit(db, user, "created", f"organisation {org.name} ({org.domain}) created", org, domain=org.domain)
    return org, member


async def update(db: AsyncSession, user: AppUser, org: Organization, member: OrgMember, data: dict[str, Any]) -> Organization:
    if member.role not in MANAGERS:
        raise ServiceError("forbidden", "only owners and admins can edit the company profile", 403)
    changes = _profile(data)
    if "domain" in data and data["domain"] is not None:
        domain = normalize_domain(data["domain"])
        if domain != org.domain:
            if member.role != OrgRole.OWNER:
                raise ServiceError("forbidden", "only an owner can change the domain", 403)
            if org.verified_at is not None:
                raise ServiceError("verified", "a verified organisation's domain cannot change", 409)
            changes["domain"] = domain
            # A verification link sent to the old domain must not verify the new one.
            await db.execute(delete(AuthToken).where(AuthToken.organization_id == org.id, AuthToken.used_at.is_(None)))
    changed = {k: v for k, v in changes.items() if getattr(org, k) != v}
    for key, value in changed.items():
        setattr(org, key, value)
    if changed:
        await _audit(db, user, "updated", f"organisation {org.name} updated: {', '.join(sorted(changed))}", org,
                     fields=sorted(changed))
    return org


# ---------------------------------------------------------------- verification


async def start_verification(db: AsyncSession, settings: Settings, sender: EmailSender, user: AppUser,
                             org: Organization, member: OrgMember, email: str) -> accounts.Delivery:
    if member.role not in MANAGERS:
        raise ServiceError("forbidden", "only owners and admins can verify the organisation", 403)
    if org.verified_at is not None:
        raise ServiceError("already_verified", "this organisation is already verified", 409)
    email = accounts.normalize_email(email)
    domain = email.rsplit("@", 1)[1]
    if is_free_mail(domain):
        raise ServiceError("free_mail_domain", "use your work email, not a free email address", 422)
    if not domain_matches(email, org.domain):
        raise ServiceError("domain_mismatch", f"use an email address at {org.domain}", 422)
    if await _verified_elsewhere(db, org):
        raise ServiceError("domain_taken", f"another verified organisation already uses {org.domain}", 409)
    token = await accounts._issue(db, user, "verify_org", VERIFY_ORG_TTL, organization_id=org.id, email=email)
    link = f"{settings.public_url.rstrip('/')}/organization/verify?token={token}"
    who = user.full_name or user.email
    body = (f"Hello,\n\n{who} asked {BRAND} to confirm that {org.name} owns {org.domain}, using this address.\n\n"
            f"If that was you, open this link while signed in to {BRAND}:\n{link}\n\n"
            "The link works for 48 hours. If you did not ask for this, ignore this email; nothing changes.")
    await _audit(db, user, "verification_requested", f"verification email requested for {org.name}", org,
                 method=VerificationMethod.WORK_EMAIL.value, email_domain=domain)
    return await accounts._send_system(sender, settings, email, f"Confirm {org.name} on {BRAND}", body, link,
                                       f"verify-org-{org.id}-{token[:8]}")


async def confirm_verification(db: AsyncSession, user: AppUser, token: str) -> Organization:
    row = await accounts._consume_row(db, token, "verify_org")
    if row.user_id != user.id or row.organization_id is None or not row.email:
        # Someone else's link: same answer as a wrong one. Errors roll the transaction back, so the
        # link stays usable for the person who asked for it.
        raise ServiceError("invalid_token", "this link is invalid or has expired; request a new one", 400)
    org, member = await membership(db, row.organization_id, user)
    if member.role not in MANAGERS:
        raise ServiceError("forbidden", "only owners and admins can verify the organisation", 403)
    if org.verified_at is not None:
        return org
    if not domain_matches(row.email, org.domain) or is_free_mail(row.email.rsplit("@", 1)[1]):
        raise ServiceError("invalid_token", "this link is invalid or has expired; request a new one", 400)
    if await _verified_elsewhere(db, org):
        raise ServiceError("domain_taken", f"another verified organisation already uses {org.domain}", 409)
    org.verified_at, org.verification_method, org.verified_by_id = utcnow(), VerificationMethod.WORK_EMAIL, user.id
    try:
        await db.flush()
    except IntegrityError as exc:  # two organisations verified the same domain at the same moment
        raise ServiceError("domain_taken", f"another verified organisation already uses {org.domain}", 409) from exc
    await _audit(db, user, "verified", f"organisation {org.name} verified by work email", org,
                 method=VerificationMethod.WORK_EMAIL.value, email_domain=row.email.rsplit("@", 1)[1])
    return org


# ---------------------------------------------------------------- members and invitations


@dataclass
class Invitation:
    member: OrgMember
    delivery: accounts.Delivery


async def invite(db: AsyncSession, settings: Settings, sender: EmailSender, user: AppUser, org: Organization,
                 member: OrgMember, email: str, role: str) -> Invitation:
    if member.role not in MANAGERS:
        raise ServiceError("forbidden", "only owners and admins can invite people", 403)
    if role not in (OrgRole.ADMIN, OrgRole.RECRUITER):
        raise ServiceError("invalid_role", "invite people as admin or recruiter", 422)
    if member.role == OrgRole.ADMIN and role != OrgRole.RECRUITER:
        raise ServiceError("forbidden", "admins can invite recruiters only", 403)
    if org.verified_at is None:
        raise ServiceError("not_verified", "verify the organisation before inviting your team", 409)
    email = accounts.normalize_email(email)
    if not domain_matches(email, org.domain):
        raise ServiceError("domain_mismatch", f"invite people with an email address at {org.domain}", 422)
    if await db.scalar(select(OrgMember.id).where(OrgMember.organization_id == org.id, OrgMember.email == email)):
        raise ServiceError("already_member", "that address is already invited or a member", 409)
    pending = await db.scalar(select(func.count(OrgMember.id)).where(
        OrgMember.organization_id == org.id, OrgMember.status == OrgMemberStatus.INVITED))
    if (pending or 0) >= MAX_PENDING_INVITES:
        raise ServiceError("too_many_invites", "too many open invitations; withdraw some first", 409)
    row = OrgMember(organization_id=org.id, email=email, role=role, status=OrgMemberStatus.INVITED, invited_by_id=user.id)
    db.add(row)
    await db.flush()
    link = f"{settings.public_url.rstrip('/')}/organization"
    who = user.full_name or user.email
    body = (f"Hello,\n\n{who} invited you to join {org.name} on {BRAND} as {role}.\n\n"
            f"Sign in, or create an account, with this email address ({email}), then accept the invitation:\n"
            f"{link}\n\nIf you do not know {org.name}, ignore this email.")
    await _audit(db, user, "member_invited", f"invited a {role} to {org.name}", org, member_id=row.id, role=role)
    delivery = await accounts._send_system(sender, settings, email, f"Join {org.name} on {BRAND}", body, link,
                                           f"org-invite-{row.id}-{secrets.token_hex(4)}")
    return Invitation(row, delivery)


async def pending_invitations(db: AsyncSession, user: AppUser) -> list[tuple[OrgMember, Organization]]:
    if user.email_verified_at is None:  # an unproven address cannot claim a seat
        return []
    rows = await db.execute(
        select(OrgMember, Organization).join(Organization, Organization.id == OrgMember.organization_id)
        .where(OrgMember.email == user.email, OrgMember.status == OrgMemberStatus.INVITED).order_by(OrgMember.id))
    return [(m, o) for m, o in rows.all()]


async def _my_invitation(db: AsyncSession, user: AppUser, org_id: int) -> tuple[OrgMember, Organization]:
    for member, org in await pending_invitations(db, user):
        if org.id == org_id:
            return member, org
    raise ServiceError("not_found", "invitation not found", 404)


async def accept_invitation(db: AsyncSession, user: AppUser, org_id: int) -> tuple[Organization, OrgMember]:
    member, org = await _my_invitation(db, user, org_id)
    member.user_id, member.status, member.joined_at = user.id, OrgMemberStatus.ACTIVE, utcnow()
    user.account_type = AccountType.EMPLOYER
    await db.flush()
    await _audit(db, user, "member_joined", f"joined {org.name} as {member.role}", org, member_id=member.id, role=member.role)
    return org, member


async def decline_invitation(db: AsyncSession, user: AppUser, org_id: int) -> None:
    member, org = await _my_invitation(db, user, org_id)
    await _audit(db, user, "invitation_declined", f"declined the invitation to {org.name}", org, member_id=member.id)
    await db.delete(member)


async def _target(db: AsyncSession, org: Organization, member_id: int) -> OrgMember:
    target = await db.get(OrgMember, member_id)
    if target is None or target.organization_id != org.id:  # a seat in another organisation does not exist here
        raise ServiceError("not_found", "member not found", 404)
    return target


async def change_role(db: AsyncSession, user: AppUser, org: Organization, member: OrgMember, member_id: int,
                      role: str) -> OrgMember:
    if member.role != OrgRole.OWNER:
        raise ServiceError("forbidden", "only owners can change roles", 403)
    if role not in {r.value for r in OrgRole}:
        raise ServiceError("invalid_role", "role must be owner, admin or recruiter", 422)
    target = await _target(db, org, member_id)
    if role == OrgRole.OWNER and target.status != OrgMemberStatus.ACTIVE:
        raise ServiceError("not_active", "only people who have joined can become owners", 409)
    if (target.role == OrgRole.OWNER and role != OrgRole.OWNER and target.status == OrgMemberStatus.ACTIVE
            and await _active_owners(db, org.id) <= 1):
        raise ServiceError("last_owner", "an organisation needs at least one owner; make someone else owner first", 409)
    if target.role != role:
        before, target.role = target.role, role
        await _audit(db, user, "role_changed", f"member role changed from {before} to {role} in {org.name}", org,
                     member_id=target.id, before=before, after=role)
    return target


async def remove_member(db: AsyncSession, user: AppUser, org: Organization, member: OrgMember, member_id: int) -> None:
    target = await _target(db, org, member_id)
    leaving = target.id == member.id
    if not leaving:
        if member.role == OrgRole.RECRUITER:
            raise ServiceError("forbidden", "recruiters cannot remove other members", 403)
        if member.role == OrgRole.ADMIN and target.role != OrgRole.RECRUITER:
            raise ServiceError("forbidden", "admins can remove recruiters only", 403)
    if (target.role == OrgRole.OWNER and target.status == OrgMemberStatus.ACTIVE
            and await _active_owners(db, org.id) <= 1):
        raise ServiceError("last_owner", "an organisation needs at least one owner; make someone else owner first", 409)
    what = ("left" if leaving else
            "withdrew an invitation" if target.status == OrgMemberStatus.INVITED else "removed a member")
    await _audit(db, user, "member_left" if leaving else "member_removed", f"{what} ({target.role}) in {org.name}", org,
                 member_id=target.id, role=target.role)
    await db.delete(target)


async def release_memberships(db: AsyncSession, user: AppUser) -> None:
    """Before an account is deleted: an organisation it is the last owner of is deleted with it when
    nobody else has joined; when others have joined, deletion is refused until ownership is handed on."""
    for org, member in await my_organizations(db, user):
        if member.role != OrgRole.OWNER or await _active_owners(db, org.id) > 1:
            continue
        others = await db.scalar(select(func.count(OrgMember.id)).where(
            OrgMember.organization_id == org.id, OrgMember.status == OrgMemberStatus.ACTIVE, OrgMember.id != member.id))
        if others:
            raise ServiceError("last_owner", f"you are the only owner of {org.name}; make someone else owner first", 409)
        await record(db, None, "org.deleted", f"organisation {org.id} deleted with its last member's account",
                     actor="user", entity=("organization", org.id))
        await db.execute(delete(OrgMember).where(OrgMember.organization_id == org.id))
        await db.delete(org)
    await db.flush()
