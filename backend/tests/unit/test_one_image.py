"""Gooclaim: dev runs the image that was tested, and nothing else (docker/docker-compose.yml)."""

from pathlib import Path

import pytest
import yaml

from airweave.api.v1.api import api_router

COMPOSE = Path(__file__).resolve().parents[3] / "docker/docker-compose.yml"
OURS = ("prepare", "backend", "temporal-worker")


@pytest.fixture(scope="module")
def services() -> dict:
    return yaml.safe_load(COMPOSE.read_text())["services"]


def test_all_three_are_one_image_and_it_has_no_default(services: dict) -> None:
    """🔴 Without the env file the box started the upstream company's image on our data."""
    images = {services[name]["image"] for name in OURS}
    assert len(images) == 1
    assert images.pop().startswith("${BACKEND_IMAGE:?")


def test_no_code_is_put_over_the_images_own(services: dict) -> None:
    for name in OURS:
        mounts = services[name].get("volumes", [])
        assert mounts in ([], ["../local_storage:/app/local_storage"])


def test_nothing_starts_before_the_stores_are_ready(services: dict) -> None:
    for name in ("backend", "temporal-worker"):
        assert services[name]["depends_on"]["prepare"] == {
            "condition": "service_completed_successfully"
        }
        assert "RUN_ALEMBIC_MIGRATIONS=false" in services[name]["environment"]
        assert services[name]["healthcheck"]["test"][1] == "python", "the image has no curl"


def test_the_worker_may_end_its_work_before_it_is_stopped(services: dict) -> None:
    worker = services["temporal-worker"]
    given = dict(line.split("=", 1) for line in worker["environment"])
    left = int(worker["stop_grace_period"].removesuffix("s"))
    assert int(given["TEMPORAL_GRACEFUL_SHUTDOWN_TIMEOUT"]) < left


def test_a_library_is_searched_in_the_new_ways_only() -> None:
    """The old search asked OpenAI, Groq, Cerebras and Cohere by themselves, not by the gateway."""
    ways = {
        route.path.split("/{readable_id}/search")[1]
        for route in api_router.routes
        if "/{readable_id}/search" in route.path
    }
    assert ways == {
        way + end
        for way in ("/instant", "/classic", "/agentic")
        for end in ("", "/", "/as-user", "/as-user/")
    } | {"/browse", "/browse/", "/agentic/stream", "/agentic/stream/"}
