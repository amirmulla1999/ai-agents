"""Employer organisations API: company pages, team seats and verification by work email.

Every route needs a signed-in user, and every route about one organisation first checks that the user
holds an active seat in it (``organizations.membership``): to anyone else the organisation does not
exist. Role rules live in ``services/organizations.py``; every change writes an audit event there.
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from ..config import Settings
from ..db import AppUser, Organization, OrgMember, OrgRole
from ..services import organizations as orgs
from ..services.accounts import Delivery
from ..services.integrations import system_sender
from .auth import _rate_limit
from .deps import DB, RT, CurrentUser, iso

router = APIRouter(prefix="/api/organizations", tags=["organizations"])

OWNER, ADMIN = OrgRole.OWNER.value, OrgRole.ADMIN.value


def _settings(request: Request) -> Settings:
    return request.app.state.settings


def _permissions(org: Organization, member: OrgMember) -> dict[str, bool]:
    manager = member.role in (OWNER, ADMIN)
    return {"edit": manager, "edit_domain": member.role == OWNER and org.verified_at is None,
            "verify": manager and org.verified_at is None, "invite": manager and org.verified_at is not None,
            "invite_admins": member.role == OWNER, "manage_roles": member.role == OWNER}


def org_out(org: Organization, member: OrgMember) -> dict[str, Any]:
    return {"id": org.id, "name": org.name, "domain": org.domain, "website": org.website, "logo_url": org.logo_url,
            "size": org.size, "industry": org.industry, "hq_country": org.hq_country,
            "verified": org.verified_at is not None, "verified_at": iso(org.verified_at),
            "verification_method": org.verification_method, "created_at": iso(org.created_at),
            "my_role": member.role, "my_member_id": member.id, "permissions": _permissions(org, member)}


def member_out(m: OrgMember, user: AppUser | None, me: OrgMember) -> dict[str, Any]:
    # Colleagues in the same organisation only; no seeker data is ever joined in here.
    return {"id": m.id, "email": m.email, "full_name": user.full_name if user else None, "role": m.role,
            "status": m.status, "joined_at": iso(m.joined_at), "invited_at": iso(m.created_at), "is_me": m.id == me.id}


def _delivery(d: Delivery, message: str) -> dict[str, Any]:
    out: dict[str, Any] = {"message": message, "sent": d.sent}
    if d.dev_link:
        out["dev_link"] = d.dev_link  # development only: no platform email configured
    return out


async def _detail(db: DB, org: Organization, member: OrgMember) -> dict[str, Any]:
    out = org_out(org, member)
    out["members"] = [member_out(m, u, member) for m, u in await orgs.members(db, org)]
    return out


class OrgCreate(BaseModel):
    name: str = Field(min_length=2, max_length=200)
    domain: str = Field(min_length=3, max_length=300)
    website: str | None = Field(default=None, max_length=500)
    logo_url: str | None = Field(default=None, max_length=500)
    size: str | None = Field(default=None, max_length=16)
    industry: str | None = Field(default=None, max_length=100)
    hq_country: str | None = Field(default=None, max_length=2)


class OrgUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=200)
    domain: str | None = Field(default=None, min_length=3, max_length=300)
    website: str | None = Field(default=None, max_length=500)
    logo_url: str | None = Field(default=None, max_length=500)
    size: str | None = Field(default=None, max_length=16)
    industry: str | None = Field(default=None, max_length=100)
    hq_country: str | None = Field(default=None, max_length=2)


class VerifyStart(BaseModel):
    email: str = Field(max_length=320)


class VerifyConfirm(BaseModel):
    token: str = Field(min_length=10, max_length=200)


class InviteBody(BaseModel):
    email: str = Field(max_length=320)
    role: Literal["admin", "recruiter"] = "recruiter"


class RoleBody(BaseModel):
    role: Literal["owner", "admin", "recruiter"]


@router.get("")
async def list_mine(user: CurrentUser, db: DB) -> dict[str, Any]:
    return {"account_type": user.account_type,
            "organizations": [org_out(o, m) for o, m in await orgs.my_organizations(db, user)],
            "invitations": [{"organization_id": o.id, "name": o.name, "domain": o.domain, "verified": o.verified_at is not None,
                             "role": m.role, "invited_at": iso(m.created_at)} for m, o in await orgs.pending_invitations(db, user)]}


@router.post("", status_code=201)
async def create(body: OrgCreate, request: Request, user: CurrentUser, db: DB) -> dict[str, Any]:
    await _rate_limit(request, f"org-create:{user.id}", 10, 3600)
    org, member = await orgs.create(db, user, body.model_dump())
    await db.commit()
    return await _detail(db, org, member)


@router.post("/verify")
async def confirm_verification(body: VerifyConfirm, request: Request, user: CurrentUser, db: DB) -> dict[str, Any]:
    await _rate_limit(request, f"org-verify:{user.id}", 30)
    org = await orgs.confirm_verification(db, user, body.token)
    await db.commit()
    _, member = await orgs.membership(db, org.id, user)
    return await _detail(db, org, member)


@router.get("/{org_id}")
async def get_one(org_id: int, user: CurrentUser, db: DB) -> dict[str, Any]:
    org, member = await orgs.membership(db, org_id, user)
    return await _detail(db, org, member)


@router.patch("/{org_id}")
async def update(org_id: int, body: OrgUpdate, user: CurrentUser, db: DB) -> dict[str, Any]:
    org, member = await orgs.membership(db, org_id, user)
    await orgs.update(db, user, org, member, body.model_dump(exclude_unset=True))
    await db.commit()
    return await _detail(db, org, member)


@router.post("/{org_id}/verification", status_code=202)
async def start_verification(org_id: int, body: VerifyStart, request: Request, user: CurrentUser, db: DB,
                             rt: RT) -> dict[str, Any]:
    org, member = await orgs.membership(db, org_id, user)
    await _rate_limit(request, f"org-verify-mail:{user.id}", 10)
    settings = _settings(request)
    delivery = await orgs.start_verification(db, settings, await system_sender(db, settings, rt.http, rt.box), user, org,
                                             member, body.email)
    await db.commit()
    return _delivery(delivery, f"Check {body.email.strip()} for a link to verify {org.name}. It works for 48 hours.")


@router.post("/{org_id}/invitations", status_code=201)
async def invite(org_id: int, body: InviteBody, request: Request, user: CurrentUser, db: DB, rt: RT) -> dict[str, Any]:
    org, member = await orgs.membership(db, org_id, user)
    await _rate_limit(request, f"org-invite:{user.id}", 30, 3600)
    settings = _settings(request)
    sent = await orgs.invite(db, settings, await system_sender(db, settings, rt.http, rt.box), user, org, member,
                             body.email, body.role)
    await db.commit()
    out = _delivery(sent.delivery, "Invitation sent. They join when they sign in with that address and accept.")
    out["member"] = member_out(sent.member, None, member)
    return out


@router.post("/{org_id}/invitations/accept")
async def accept(org_id: int, user: CurrentUser, db: DB) -> dict[str, Any]:
    org, member = await orgs.accept_invitation(db, user, org_id)
    await db.commit()
    return await _detail(db, org, member)


@router.post("/{org_id}/invitations/decline", status_code=204)
async def decline(org_id: int, user: CurrentUser, db: DB) -> None:
    await orgs.decline_invitation(db, user, org_id)
    await db.commit()


@router.patch("/{org_id}/members/{member_id}")
async def change_role(org_id: int, member_id: int, body: RoleBody, user: CurrentUser, db: DB) -> dict[str, Any]:
    org, member = await orgs.membership(db, org_id, user)
    await orgs.change_role(db, user, org, member, member_id, body.role)
    await db.commit()
    return await _detail(db, org, member)


@router.delete("/{org_id}/members/{member_id}", status_code=204)
async def remove_member(org_id: int, member_id: int, user: CurrentUser, db: DB) -> None:
    org, member = await orgs.membership(db, org_id, user)
    await orgs.remove_member(db, user, org, member, member_id)
    await db.commit()
