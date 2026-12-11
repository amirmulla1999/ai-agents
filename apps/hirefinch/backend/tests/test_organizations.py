"""Employer organisations: creation, verification by work email, role permissions, invitations and
isolation between organisations. No email leaves the test: without a platform sender the link is
returned to the caller (development only), which is how these tests follow it."""

from __future__ import annotations

import re

import httpx
import pytest
from sqlalchemy import func, select

from hirefinch.db import AppUser, AuditEvent, AuthToken, Organization, OrgMember
from hirefinch.errors import ServiceError
from hirefinch.services.organizations import is_free_mail, normalize_domain

from .conftest import PASSWORD, make_user, signed_in

ACME = {"name": "Acme Robotics", "domain": "https://www.acme.example.com/careers", "website": "acme.example.com",
        "size": "51-200", "industry": "Robotics", "hq_country": "in"}
GLOBEX = {"name": "Globex", "domain": "globex.example.org"}


def _token(response: httpx.Response) -> str:
    assert response.status_code == 202, response.text
    return re.search(r"token=([\w-]+)", response.json()["dev_link"]).group(1)


async def _org(c: httpx.AsyncClient, body: dict = ACME) -> dict:
    r = await c.post("/api/organizations", json=body)
    assert r.status_code == 201, r.text
    return r.json()


async def _verify(c: httpx.AsyncClient, org_id: int, email: str) -> dict:
    token = _token(await c.post(f"/api/organizations/{org_id}/verification", json={"email": email}))
    r = await c.post("/api/organizations/verify", json={"token": token})
    assert r.status_code == 200, r.text
    return r.json()


async def _join(app, sessionmaker, owner: httpx.AsyncClient, org_id: int, email: str, role: str) -> httpx.AsyncClient:
    """Invite ``email`` as ``role``, create a verified account for it, accept, and return its client."""
    r = await owner.post(f"/api/organizations/{org_id}/invitations", json={"email": email, "role": role})
    assert r.status_code == 201, r.text
    await make_user(sessionmaker, email)
    c = await signed_in(app, email)
    assert (await c.post(f"/api/organizations/{org_id}/invitations/accept")).status_code == 200
    return c


def test_domain_rules():
    assert normalize_domain("https://www.Acme.example.com/jobs?x=1") == "acme.example.com"
    assert normalize_domain("acme.co.in") == "acme.co.in"
    assert is_free_mail("gmail.com") and is_free_mail("mail.yahoo.com") and is_free_mail("rediffmail.com")
    assert not is_free_mail("acme.example.com")
    for bad in ("gmail.com", "https://outlook.com", "localhost", "10.0.0.1", "acme", "-acme.com", "acme..com", ""):
        with pytest.raises(ServiceError):
            normalize_domain(bad)


async def test_register_as_employer(app, user_id):
    async with app.router.lifespan_context(app):
        c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        c.headers["x-csrf-token"] = (await c.get("/api/auth/csrf")).json()["csrf_token"]
        bad = await c.post("/api/auth/register", json={"email": "h@example.com", "password": PASSWORD, "consent": True,
                                                       "account_type": "recruiter-ish"})
        assert bad.status_code == 422
        r = await c.post("/api/auth/register", json={"email": "hiring@example.com", "password": PASSWORD, "consent": True,
                                                     "account_type": "employer"})
        token = re.search(r"token=([\w-]+)", r.json()["dev_link"]).group(1)
        assert (await c.post("/api/auth/verify-email", json={"token": token})).status_code == 200
        r = await c.post("/api/auth/login", json={"email": "hiring@example.com", "password": PASSWORD})
        assert r.json()["user"]["account_type"] == "employer"
        await c.aclose()
        seeker = await signed_in(app, "riya.sharma@example.com")
        assert (await seeker.get("/api/auth/me")).json()["user"]["account_type"] == "seeker"


async def test_create_and_verify_with_work_email(app, client, sessionmaker, user_id):
    assert (await client.post("/api/organizations", json={"name": "Free", "domain": "gmail.com"})).status_code == 422
    org = await _org(client)
    assert org["domain"] == "acme.example.com" and org["website"] == "https://acme.example.com"
    assert org["hq_country"] == "IN" and org["my_role"] == "owner" and not org["verified"]
    assert org["permissions"] == {"edit": True, "edit_domain": True, "verify": True, "invite": False,
                                  "invite_admins": True, "manage_roles": True}
    assert [m["role"] for m in org["members"]] == ["owner"]
    me = (await client.get("/api/auth/me")).json()["user"]
    assert me["account_type"] == "employer"  # creating an organisation switches the account to employer mode
    oid = org["id"]

    start = f"/api/organizations/{oid}/verification"
    free = await client.post(start, json={"email": "jane@gmail.com"})
    assert free.status_code == 422 and free.json()["error"] == "free_mail_domain"
    other = await client.post(start, json={"email": "jane@globex.example.org"})
    assert other.status_code == 422 and other.json()["error"] == "domain_mismatch"
    lookalike = await client.post(start, json={"email": "jane@evilacme.example.com"})
    assert lookalike.status_code == 422  # a suffix that is not a subdomain does not count
    first = _token(await client.post(start, json={"email": "jane@acme.example.com"}))
    second = _token(await client.post(start, json={"email": "jane@eng.acme.example.com"}))  # subdomain is fine
    stale = await client.post("/api/organizations/verify", json={"token": first})
    assert stale.status_code == 400  # asking again withdraws the earlier link

    # Someone else (even another member) cannot use the requester's link, and that does not burn it.
    await make_user(sessionmaker, "mallory@example.com")
    mallory = await signed_in(app, "mallory@example.com")
    assert (await mallory.post("/api/organizations/verify", json={"token": second})).status_code == 400

    done = await client.post("/api/organizations/verify", json={"token": second})
    assert done.status_code == 200, done.text
    assert done.json()["verified"] and done.json()["verification_method"] == "work_email"
    assert done.json()["permissions"]["verify"] is False and done.json()["permissions"]["invite"] is True
    assert (await client.post("/api/organizations/verify", json={"token": second})).status_code == 400  # single use
    assert (await client.post(start, json={"email": "jane@acme.example.com"})).status_code == 409
    # A verified organisation keeps its domain.
    assert (await client.patch(f"/api/organizations/{oid}", json={"domain": "acme2.example.com"})).status_code == 409

    async with sessionmaker() as db:
        row = await db.get(Organization, oid)
        assert row.verified_at is not None and row.verification_method == "work_email" and row.verified_by_id == user_id
        actions = set(await db.scalars(select(AuditEvent.action).where(AuditEvent.entity_type == "organization",
                                                                         AuditEvent.entity_id == oid)))
        assert {"org.created", "org.verification_requested", "org.verified"} <= actions
        assert await db.scalar(select(AuthToken.email).where(AuthToken.organization_id == oid,
                                                             AuthToken.used_at.is_not(None))) == "jane@eng.acme.example.com"

    # A second organisation can claim the same domain, but it can never be verified: no squatting either way.
    copy = await _org(mallory, {"name": "Acme (fake)", "domain": "acme.example.com"})
    taken = await mallory.post(f"/api/organizations/{copy['id']}/verification", json={"email": "m@acme.example.com"})
    assert taken.status_code == 409 and taken.json()["error"] == "domain_taken"
    await mallory.aclose()


async def test_changing_the_domain_withdraws_open_verification_links(client):
    org = await _org(client)
    token = _token(await client.post(f"/api/organizations/{org['id']}/verification", json={"email": "j@acme.example.com"}))
    r = await client.patch(f"/api/organizations/{org['id']}", json={"domain": "acme-robotics.example.com"})
    assert r.status_code == 200 and r.json()["domain"] == "acme-robotics.example.com"
    assert (await client.post("/api/organizations/verify", json={"token": token})).status_code == 400


async def test_role_permissions(app, client, sessionmaker):
    org = await _org(client)
    oid = org["id"]
    early = await client.post(f"/api/organizations/{oid}/invitations", json={"email": "a@acme.example.com"})
    assert early.status_code == 409 and early.json()["error"] == "not_verified"
    await _verify(client, oid, "owner@acme.example.com")
    outsider = await client.post(f"/api/organizations/{oid}/invitations", json={"email": "x@globex.example.org"})
    assert outsider.status_code == 422 and outsider.json()["error"] == "domain_mismatch"

    admin = await _join(app, sessionmaker, client, oid, "ada@acme.example.com", "admin")
    rec = await _join(app, sessionmaker, client, oid, "rex@acme.example.com", "recruiter")
    detail = (await rec.get(f"/api/organizations/{oid}")).json()
    assert detail["my_role"] == "recruiter" and not any(detail["permissions"].values())
    ids = {m["email"]: m["id"] for m in detail["members"]}
    owner_id = ids["riya.sharma@example.com"]

    # Recruiter: read only.
    assert (await rec.patch(f"/api/organizations/{oid}", json={"name": "Hacked"})).status_code == 403
    assert (await rec.post(f"/api/organizations/{oid}/invitations", json={"email": "r2@acme.example.com"})).status_code == 403
    assert (await rec.delete(f"/api/organizations/{oid}/members/{ids['ada@acme.example.com']}")).status_code == 403
    assert (await rec.patch(f"/api/organizations/{oid}/members/{ids['rex@acme.example.com']}", json={"role": "owner"})).status_code == 403

    # Admin: profile and recruiters, never owners or other admins.
    assert (await admin.patch(f"/api/organizations/{oid}", json={"industry": "Automation"})).status_code == 200
    assert (await admin.patch(f"/api/organizations/{oid}", json={"domain": "other.example.com"})).status_code == 403
    assert (await admin.post(f"/api/organizations/{oid}/invitations",
                             json={"email": "a2@acme.example.com", "role": "admin"})).status_code == 403
    assert (await admin.post(f"/api/organizations/{oid}/invitations",
                             json={"email": "r2@acme.example.com", "role": "recruiter"})).status_code == 201
    assert (await admin.patch(f"/api/organizations/{oid}/members/{ids['rex@acme.example.com']}", json={"role": "admin"})).status_code == 403
    assert (await admin.delete(f"/api/organizations/{oid}/members/{owner_id}")).status_code == 403
    assert (await admin.delete(f"/api/organizations/{oid}/members/{ids['rex@acme.example.com']}")).status_code == 204
    assert (await rec.get(f"/api/organizations/{oid}")).status_code == 404  # removed: the organisation is gone for them

    # Owner: roles, but the organisation always keeps an owner.
    assert (await client.delete(f"/api/organizations/{oid}/members/{owner_id}")).status_code == 409
    assert (await client.patch(f"/api/organizations/{oid}/members/{owner_id}", json={"role": "admin"})).status_code == 409
    r = await client.patch(f"/api/organizations/{oid}/members/{ids['ada@acme.example.com']}", json={"role": "owner"})
    assert r.status_code == 200
    assert (await client.delete(f"/api/organizations/{oid}/members/{owner_id}")).status_code == 204  # leave
    assert (await client.get(f"/api/organizations/{oid}")).status_code == 404
    assert (await admin.get(f"/api/organizations/{oid}")).json()["my_role"] == "owner"

    async with sessionmaker() as db:
        actions = list(await db.scalars(select(AuditEvent.action).where(AuditEvent.entity_id == oid,
                                                                          AuditEvent.entity_type == "organization")))
        for action in ("org.member_invited", "org.member_joined", "org.updated", "org.member_removed",
                       "org.role_changed", "org.member_left"):
            assert action in actions, action
    for c in (admin, rec):
        await c.aclose()


async def test_invitations_need_a_verified_address_and_do_not_reveal_accounts(app, client, sessionmaker):
    org = await _org(client)
    oid = org["id"]
    await _verify(client, oid, "owner@acme.example.com")
    await make_user(sessionmaker, "known@acme.example.com")
    known = await client.post(f"/api/organizations/{oid}/invitations", json={"email": "known@acme.example.com"})
    unknown = await client.post(f"/api/organizations/{oid}/invitations", json={"email": "nobody@acme.example.com"})
    assert known.status_code == unknown.status_code == 201
    assert known.json()["message"] == unknown.json()["message"]
    again = await client.post(f"/api/organizations/{oid}/invitations", json={"email": "Known@acme.example.com"})
    assert again.status_code == 409

    # An account holding the address but never proving it cannot take the seat.
    async with sessionmaker() as db:
        user = await db.scalar(select(AppUser).where(AppUser.email == "nobody@acme.example.com"))
        assert user is None
    unproven_id = await make_user(sessionmaker, "nobody@acme.example.com")
    async with sessionmaker() as db:
        (await db.get(AppUser, unproven_id)).email_verified_at = None
        await db.commit()
    unproven = await signed_in(app, "nobody@acme.example.com")
    assert (await unproven.get("/api/organizations")).json()["invitations"] == []
    assert (await unproven.post(f"/api/organizations/{oid}/invitations/accept")).status_code == 404

    # The right person sees and accepts; someone else cannot accept their invitation.
    stranger = await signed_in(app, "known@acme.example.com")
    listed = (await stranger.get("/api/organizations")).json()
    assert [i["organization_id"] for i in listed["invitations"]] == [oid]
    assert listed["account_type"] == "seeker"
    assert (await unproven.post(f"/api/organizations/{oid}/invitations/decline")).status_code == 404
    joined = await stranger.post(f"/api/organizations/{oid}/invitations/accept")
    assert joined.status_code == 200 and joined.json()["my_role"] == "recruiter"
    assert (await stranger.get("/api/auth/me")).json()["user"]["account_type"] == "employer"
    assert (await stranger.post(f"/api/organizations/{oid}/invitations/accept")).status_code == 404  # once
    for c in (unproven, stranger):
        await c.aclose()


async def test_organisations_are_isolated_from_each_other(app, client, sessionmaker):
    acme = await _org(client)
    await _verify(client, acme["id"], "owner@acme.example.com")
    await make_user(sessionmaker, "boss@example.com")
    globex_owner = await signed_in(app, "boss@example.com")
    globex = await _org(globex_owner, GLOBEX)
    gid, aid = globex["id"], acme["id"]
    acme_owner_member = acme["my_member_id"]
    globex_member = globex["my_member_id"]

    # Another organisation's owner gets "not found" for everything about Acme, never "forbidden".
    for method, path, body in [
        ("GET", f"/api/organizations/{aid}", None),
        ("PATCH", f"/api/organizations/{aid}", {"name": "Taken over"}),
        ("POST", f"/api/organizations/{aid}/verification", {"email": "boss@acme.example.com"}),
        ("POST", f"/api/organizations/{aid}/invitations", {"email": "spy@acme.example.com"}),
        ("PATCH", f"/api/organizations/{aid}/members/{acme_owner_member}", {"role": "recruiter"}),
        ("DELETE", f"/api/organizations/{aid}/members/{acme_owner_member}", None),
        ("POST", f"/api/organizations/{aid}/invitations/accept", None),
        ("GET", "/api/organizations/999999", None),
    ]:
        r = await globex_owner.request(method, path, json=body)
        assert r.status_code == 404, f"{method} {path} -> {r.status_code}"

    # A member id from one organisation does not exist under another, even for an owner of both paths.
    r = await client.patch(f"/api/organizations/{aid}/members/{globex_member}", json={"role": "recruiter"})
    assert r.status_code == 404
    assert (await client.delete(f"/api/organizations/{aid}/members/{globex_member}")).status_code == 404
    assert (await client.get(f"/api/organizations/{gid}")).status_code == 404

    # Verification links are bound to the organisation they were sent for.
    token = _token(await globex_owner.post(f"/api/organizations/{gid}/verification", json={"email": "b@globex.example.org"}))
    assert (await client.post("/api/organizations/verify", json={"token": token})).status_code == 400

    # Listing shows only one's own organisations.
    assert [o["id"] for o in (await globex_owner.get("/api/organizations")).json()["organizations"]] == [gid]
    assert [o["id"] for o in (await client.get("/api/organizations")).json()["organizations"]] == [aid]
    async with sessionmaker() as db:
        acme_row = await db.get(Organization, aid)
        assert acme_row.name == "Acme Robotics"
        assert await db.scalar(select(func.count(OrgMember.id)).where(OrgMember.organization_id == aid)) == 1
    await globex_owner.aclose()


async def test_deleting_the_last_owner(app, client, sessionmaker):  # client: the app is running
    await make_user(sessionmaker, "solo@example.com")
    solo = await signed_in(app, "solo@example.com")
    alone = await _org(solo, GLOBEX)
    r = await solo.post("/api/auth/delete-account", json={"password": PASSWORD, "confirm": "DELETE MY ACCOUNT"})
    assert r.status_code == 200, r.text
    async with sessionmaker() as db:
        assert await db.get(Organization, alone["id"]) is None  # nobody else had joined: removed with the account

    # An owner with a colleague who has joined must hand ownership on first.
    await make_user(sessionmaker, "keeper@example.com")
    keeper = await signed_in(app, "keeper@example.com")
    initech = await _org(keeper, {"name": "Initech", "domain": "initech.example.net"})
    await _verify(keeper, initech["id"], "k@initech.example.net")
    colleague = await _join(app, sessionmaker, keeper, initech["id"], "peter@initech.example.net", "recruiter")
    refused = await keeper.post("/api/auth/delete-account", json={"password": PASSWORD, "confirm": "DELETE MY ACCOUNT"})
    assert refused.status_code == 409 and refused.json()["error"] == "last_owner"
    for c in (solo, keeper, colleague):
        await c.aclose()
