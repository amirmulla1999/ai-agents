"""Download your data: everything kept about you, nothing about anyone else, and no sign-in secrets."""

from __future__ import annotations

import io
import json
import zipfile

import httpx
from sqlalchemy import select

from hirefinch.db import AuditEvent, JobPosting

from .conftest import make_user, signed_in
from .test_tracking import _applied, _jobs


def _open(response) -> zipfile.ZipFile:
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/zip"
    assert "no-store" in response.headers["cache-control"]
    return zipfile.ZipFile(io.BytesIO(response.content))


async def test_the_download_has_your_records_and_files_and_no_secrets(client, urt, settings):
    ids = await _jobs(urt, "mine")
    await _applied(urt, ids["mine"], days_ago=3)
    await client.post("/api/saved-searches", json={"name": "Pune", "filters": {"location": "Pune"}})
    masters = settings.data_dir / "masters" / str(urt.user_id)
    masters.mkdir(parents=True)
    (masters / "resume.pdf").write_bytes(b"%PDF-1.4 mine")

    archive = _open(await client.get("/api/account/export"))
    names = set(archive.namelist())
    assert {"README.txt", "data/app_user.json", "data/job_posting.json", "data/application.json",
            "data/saved_search.json", "files/masters/resume.pdf"} <= names
    assert archive.read("files/masters/resume.pdf") == b"%PDF-1.4 mine"
    [me] = json.loads(archive.read("data/app_user.json"))
    assert me["email"] == "riya.sharma@example.com"
    jobs = json.loads(archive.read("data/job_posting.json"))
    assert [j["id"] for j in jobs] == [ids["mine"]]

    everything = b"".join(archive.read(n) for n in names)
    for secret in (b"password_hash", b"totp_secret", b"token_hash", b"user_session", b"api_token"):
        assert secret not in everything
    async with urt.sessionmaker() as db:
        assert await db.scalar(select(AuditEvent.id).where(AuditEvent.action == "account.export")) is not None


async def test_someone_elses_data_is_never_in_your_download(client, app, sessionmaker, urt, settings):
    ids = await _jobs(urt, "riyas")
    other_id = await make_user(sessionmaker, "meera.iyer@example.com")
    (settings.data_dir / "masters" / str(other_id)).mkdir(parents=True)
    (settings.data_dir / "masters" / str(other_id) / "meera.pdf").write_bytes(b"%PDF meera")

    other = await signed_in(app, "meera.iyer@example.com")
    archive = _open(await other.get("/api/account/export"))
    await other.aclose()
    names = archive.namelist()
    assert "files/masters/meera.pdf" in names
    assert "data/job_posting.json" not in names  # Meera has no jobs; Riya's are not hers
    assert all(b"riya.sharma" not in archive.read(n) for n in names)
    async with sessionmaker() as db:
        assert (await db.get(JobPosting, ids["riyas"])).user_id != other_id


async def test_downloads_are_limited_and_need_sign_in(client, app):
    for _ in range(3):
        assert (await client.get("/api/account/export")).status_code == 200
    assert (await client.get("/api/account/export")).status_code == 429
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as anon:
        assert (await anon.get("/api/account/export")).status_code == 401
