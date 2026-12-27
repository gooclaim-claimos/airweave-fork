# Gooclaim: the one image of Data Sources, on dev (docker/docker-compose.yml) and in a cluster: its API, its worker and what
# brings its stores up to date (`python -m airweave.gooclaim_prepare`).
#
#   docker build -t sources .
#   docker build --target tests .     its own unit tests, in that image: the release (gooclaim-infra) keeps no image without them
#
# It runs as nobody (1000), writes only to /tmp and its shared disk, and fetches nothing when it runs: the three small models
# it needs are put in here. 🔴 Without them a start on a machine that reaches no model store fails, and every start waits for one.
FROM python:3.13.12-slim@sha256:8bc60ca09afaa8ea0d6d1220bde073bacfedd66a4bf8129cbdc8ef0e16c8a952 AS libraries
WORKDIR /app
RUN apt-get update \
    && apt-get install -y --no-install-recommends gcc g++ unixodbc-dev \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir "poetry==2.3.2"
COPY backend/pyproject.toml backend/poetry.lock ./
# The lock file decides every version. A place of its own, so that Poetry itself is not in the image that runs.
RUN python -m venv /libraries \
    && . /libraries/bin/activate \
    && poetry install --only=main --no-interaction --no-ansi --no-root --compile

FROM libraries AS test-libraries
RUN . /libraries/bin/activate && poetry install --only=main,dev --no-interaction --no-ansi --no-root

FROM python:3.13.12-slim@sha256:8bc60ca09afaa8ea0d6d1220bde073bacfedd66a4bf8129cbdc8ef0e16c8a952 AS image
RUN apt-get update \
    && apt-get install -y --no-install-recommends unixodbc exiftool \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 1000 --create-home sources
COPY --from=libraries /libraries /libraries
ENV PATH=/libraries/bin:$PATH \
    PYTHONPATH=/app \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HF_HOME=/models/huggingface \
    FASTEMBED_CACHE_PATH=/models/fastembed \
    TIKTOKEN_CACHE_DIR=/models/tiktoken
WORKDIR /app
COPY backend/scripts/fetch_models.py /tmp/fetch_models.py
RUN python /tmp/fetch_models.py && rm /tmp/fetch_models.py && chmod -R a+rX /models
# From here on a model that is missing is an error, never a download.
ENV HF_HUB_OFFLINE=1
COPY backend/ /app/
COPY vespa/app/ /vespa/app/
RUN python -m compileall -q /app/airweave
ARG BUILD_SHA=unknown
ENV BUILD_SHA=$BUILD_SHA
USER 1000
EXPOSE 8001 8888
CMD ["uvicorn", "airweave.main:app", "--host", "0.0.0.0", "--port", "8001"]

FROM image AS tests
COPY --from=test-libraries /libraries /libraries
# One test holds the two copies of the search store's application together.
COPY helm/datasources-vespa/files/app/ /helm/datasources-vespa/files/app/
# And one holds dev to this image.
COPY docker/docker-compose.yml /docker/docker-compose.yml
RUN python -m pytest -q -n 4 -p no:cacheprovider tests/unit airweave

# The last one is what `docker build` makes when no other is asked for.
FROM image
