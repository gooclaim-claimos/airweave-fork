"""Gooclaim: what a deploy to a cluster does first, and the image it runs in (/Dockerfile)."""

import importlib.util
import io
import zipfile
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import httpx
import pytest

from airweave import gooclaim_prepare as p
from airweave.adapters.tokenizer.registry import TOKENIZER_REGISTRY
from airweave.core import credentials
from airweave.core.datetime_utils import utc_now_naive
from airweave.domains.embedders.registry_data import SPARSE_EMBEDDERS
from airweave.platform.chunkers.semantic import SemanticChunker

BACKEND = Path(__file__).resolve().parents[2]
VESPA_APP = BACKEND.parent / "vespa/app"  # beside the code in the repo and in the image
KEY = "a-made-up-key-of-a-test-" + "k" * 20


def _db(masters, organization=None):
    first, second = MagicMock(), MagicMock()
    first.scalars.return_value.all.return_value = masters
    second.scalar_one.return_value = organization
    return SimpleNamespace(
        execute=AsyncMock(side_effect=[first, second]),
        commit=AsyncMock(),
        delete=AsyncMock(),
        add=MagicMock(),
    )


def _row(key):
    return SimpleNamespace(
        encrypted_key=credentials.encrypt({"key": key}), expiration_date=utc_now_naive()
    )


async def test_the_key_is_made_once_and_the_one_before_goes():
    old, organization = _row("another"), uuid4()
    db = _db([old], organization)
    assert await p.master_key(db, KEY) == "made"
    made = db.add.call_args.args[0]
    assert made.is_master is True and made.organization_id == organization
    assert credentials.decrypt(made.encrypted_key) == {"key": KEY} and KEY not in made.encrypted_key
    db.delete.assert_awaited_once_with(old)
    db.commit.assert_awaited_once()


async def test_a_key_that_is_there_lives_another_year():
    row = _row(KEY)
    db = _db([row])
    await p.master_key(db, KEY)
    assert row.expiration_date > utc_now_naive() + timedelta(days=364)
    db.add.assert_not_called()
    db.delete.assert_not_awaited()


async def test_a_short_key_is_refused_before_anything():
    db = _db([])
    with pytest.raises(SystemExit):
        await p.master_key(db, "short")
    db.execute.assert_not_awaited()


def test_the_application_has_our_numbers_and_no_gap():
    packed = zipfile.ZipFile(io.BytesIO(p.application(VESPA_APP, 1536, "abc")))
    assert {"services.xml", "hosts.xml", "schemas/base_entity.sd"} <= set(packed.namelist())
    said = "".join(packed.read(name).decode() for name in packed.namelist())
    assert "{{" not in said and "x[1536]" in said and "<version>abc</version>" in said


@pytest.fixture
def vespa(monkeypatch):
    """A Vespa that answers as told: `said` is changed by the test."""
    said = {"status": 200, "converged": True, "asked": [], "actions": {}}

    def answer(request):
        said["asked"].append((request.method, request.url.path))
        if request.method == "POST":
            return httpx.Response(said["status"], json={"configChangeActions": said["actions"]})
        if request.url.path.endswith("serviceconverge"):
            return httpx.Response(200, json={"converged": said["converged"]})
        return httpx.Response(200, json={"status": {"code": "up"}})

    real = httpx.Client
    monkeypatch.setattr(
        p.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(answer), **kw)
    )
    monkeypatch.setattr(p, "WAIT", 0.02)
    monkeypatch.setattr(p, "PAUSE", 0.01)
    monkeypatch.setenv("VESPA_CONFIG_URL", "http://vespa:19071")
    return said


def test_vespa_gets_it_and_is_waited_for(vespa, capsys):
    vespa["actions"] = {"restart": [{"clusterName": "airweave"}], "reindex": []}
    p.search_store(VESPA_APP)
    assert "restart" in capsys.readouterr().out
    assert ("POST", "/application/v2/tenant/default/prepareandactivate") in vespa["asked"]


@pytest.mark.parametrize("wrong", [{"status": 400}, {"converged": False}])
def test_a_vespa_that_does_not_take_it_stops_the_deploy(vespa, wrong):
    vespa.update(wrong)
    with pytest.raises(SystemExit):
        p.search_store(VESPA_APP)


def test_the_image_holds_every_model_the_code_asks_for():
    spec = importlib.util.spec_from_file_location(
        "fetch_models", BACKEND / "scripts/fetch_models.py"
    )
    fetched = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fetched)
    assert fetched.SPARSE in {one.api_model_name for one in SPARSE_EMBEDDERS}
    assert fetched.CHUNKER == SemanticChunker.EMBEDDING_MODEL
    asked = {SemanticChunker.TOKENIZER} | {
        one.encoding_name for kind in TOKENIZER_REGISTRY.values() for one in kind.values()
    }
    assert asked <= set(fetched.ENCODINGS)


def test_all_waits_fit_the_time_the_job_has():
    """A request that hangs counts too: the last try may begin just before the end."""
    assert 3 * (p.WAIT + p.PAUSE) + p.UPLOAD < 900 - 120  # two minutes for the image and the tables


async def test_without_a_key_the_keys_are_left_as_they_are(monkeypatch, capsys):
    monkeypatch.delenv("GOOCLAIM_MASTER_KEY", raising=False)
    monkeypatch.setattr(p, "init_db", AsyncMock())
    monkeypatch.setattr(p, "AsyncSessionLocal", MagicMock())
    asked = AsyncMock()
    monkeypatch.setattr(p, "master_key", asked)
    await p.database()
    asked.assert_not_awaited()
    assert "left as it is" in capsys.readouterr().out
