"""Gooclaim: brings the library's stores to this version, before it starts.

Run once by each deploy, on dev and in a cluster: ``python -m airweave.gooclaim_prepare``

1. the database's tables (Alembic), its first user and that user's organization
2. the key gooclaim-datasources-mcp asks with: the deploy's own secret, good for a year from today.
   Without GOOCLAIM_MASTER_KEY the keys stay as they are: dev's has its home with that service
   (gooclaim-infra, docs/runbooks/deploy.md)
3. the search store's application (vespa/app), with the size of our embeddings in it

Run again, it changes only what is not yet so. It prints no key.
"""

import asyncio
import io
import os
import subprocess
import sys
import time
import zipfile
from datetime import timedelta
from pathlib import Path

import httpx
from sqlalchemy import select

from airweave.core import credentials
from airweave.core.config import settings
from airweave.core.datetime_utils import utc_now_naive
from airweave.db.init_db import init_db
from airweave.db.session import AsyncSessionLocal
from airweave.models.api_key import APIKey
from airweave.models.user import User
from airweave.models.user_organization import UserOrganization

BACKEND = Path(__file__).resolve().parents[1]
#: The longest a key of Airweave's may live (schemas/api_key.py); each deploy starts it again.
KEY_DAYS = 365
#: A key a person could guess would open every tenant's library.
KEY_LENGTH = 32
#: By the clock, whatever a request does: three waits of three minutes and one upload of two are
#: less than the fifteen the job has (gooclaim-infra, chart/templates/migrate.yaml).
WAIT, PAUSE, UPLOAD = 180, 5, 120


def tables() -> None:
    """The database as this version wants it."""
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], check=True, cwd=BACKEND)


async def master_key(db, key: str) -> str:
    """The row of `key`: made when it is not there, else good for another year. Says which."""
    if len(key) < KEY_LENGTH:
        raise SystemExit(f"GOOCLAIM_MASTER_KEY must have at least {KEY_LENGTH} signs")
    ends = utc_now_naive() + timedelta(days=KEY_DAYS)
    masters = (await db.execute(select(APIKey).where(APIKey.is_master.is_(True)))).scalars().all()
    for row in masters:
        if credentials.decrypt(row.encrypted_key).get("key") == key:
            row.expiration_date = ends
            await db.commit()
            return "there, good for another year"
    owner = await db.execute(
        select(UserOrganization.organization_id)
        .join(User, User.id == UserOrganization.user_id)
        .where(User.email == settings.FIRST_SUPERUSER)
        .limit(1)
    )
    db.add(
        APIKey(
            organization_id=owner.scalar_one(),
            encrypted_key=credentials.encrypt({"key": key}),
            expiration_date=ends,
            is_master=True,
        )
    )
    # The one before is no secret of this deploy any more: it opens nothing from now on.
    for row in masters:
        await db.delete(row)
    await db.commit()
    return "made"


async def database() -> None:
    """The first user, and the key."""
    async with AsyncSessionLocal() as db:
        await init_db(db)
        key = os.getenv("GOOCLAIM_MASTER_KEY")
        said = await master_key(db, key) if key else "not given to me, left as it is"
        print("the datasources tool's key:", said)


def application(folder: Path, dimensions: int, version: str) -> bytes:
    """The application as Vespa takes it: a zip, with our numbers where the files leave a gap."""
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED) as target:
        for file in sorted(p for p in folder.rglob("*") if p.is_file()):
            if any(part.startswith(".") for part in file.relative_to(folder).parts):
                continue
            text = file.read_text(encoding="utf-8")
            text = text.replace("{{EMBEDDING_DIM}}", str(dimensions)).replace(
                "{{VERSION}}", version
            )
            target.writestr(str(file.relative_to(folder)), text)
    return packed.getvalue()


def _until(what: str, ready) -> None:
    ends = time.monotonic() + WAIT
    while True:
        try:
            if ready():
                return
        except (httpx.HTTPError, ValueError, KeyError):  # while it starts it may say anything
            pass
        if time.monotonic() + PAUSE > ends:
            raise SystemExit(f"{what} after {WAIT} seconds")
        time.sleep(PAUSE)


def search_store(folder: Path) -> None:
    """Gives Vespa its application and waits until it answers with it."""
    config = os.environ["VESPA_CONFIG_URL"].rstrip("/")
    if not settings.EMBEDDING_DIMENSIONS:
        raise SystemExit("EMBEDDING_DIMENSIONS is not set")
    app = f"{config}/application/v2/tenant/default"
    version = os.getenv("BUILD_SHA", "unknown")
    with httpx.Client(timeout=PAUSE) as ask:
        _until(
            "Vespa's config server does not answer",
            lambda: ask.get(f"{config}/state/v1/health").json()["status"]["code"] == "up",
        )
        said = ask.post(
            f"{app}/prepareandactivate",
            content=application(folder, settings.EMBEDDING_DIMENSIONS, version),
            headers={"Content-Type": "application/zip"},
            timeout=UPLOAD,
        )
        if said.status_code != 200:
            raise SystemExit(
                f"Vespa refused its application ({said.status_code}): {said.text[:2000]}"
            )
        # A changed heap or field may need more than this: Vespa says so, and nobody else would.
        if any((left := said.json().get("configChangeActions") or {}).values()):
            print("Vespa asks for more after this change:", left)
        where = f"{app}/application/default/environment/prod/region/default/instance/default"
        _until(
            "Vespa has not taken its application in",
            lambda: ask.get(f"{where}/serviceconverge").json().get("converged") is True,
        )
        _until(
            "Vespa does not answer",
            lambda: ask.get(f"{settings.vespa_url}/state/v1/health").status_code == 200,
        )
    print("the search store has this version's application")


def main() -> None:
    """All three, in their order."""
    tables()
    asyncio.run(database())
    search_store(Path(os.getenv("VESPA_APP_DIR", "/vespa/app")))


if __name__ == "__main__":
    main()
