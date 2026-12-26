# 06 — Deployment

## Where it runs

Dev only: one AWS EC2 instance runs the Data Sources stack with `docker compose`
(`docker/docker-compose.yml`), next to the LiteLLM gateway it calls. There is no CI
deploy; changes are deployed by hand from the `release/dev` branch.

The Helm charts in `helm/datasources-*` (and their ExternalSecret / ingress templates)
describe an earlier Kubernetes setup. Nothing runs on them today.

The compose file is the same on the instance and here. What differs between the two is in the
instance's `.env` (`TEMPORAL_NAMESPACE`, the images, the keys). Never edit the live compose file:
change it here and copy it with the code. Before a new one is used, compare what it means for that
`.env`, and look at every line that changed (the output holds keys: keep it off the screen and off disk):

```bash
diff <(docker compose --env-file ../.env -f docker-compose.yml config | sha256sum) \
     <(docker compose --env-file ../.env -f docker-compose.new.yml config | sha256sum)
```

## The env file rule

Every compose command must pass the env file:

```bash
cd docker
docker compose --env-file ../.env -f docker-compose.yml <command>
```

Why: compose interpolates `${BACKEND_IMAGE:-ghcr.io/airweave-ai/airweave-backend:latest}`,
`${SVIX_JWT_SECRET}` and the other `${...}` values from the env file it is given, or from
`docker/.env` if there is one. `env_file: ../.env` only feeds the containers. Without
`--env-file ../.env`:

- `backend` and `temporal-worker` start on the **upstream** image;
- `SVIX_JWT_SECRET` in the `environment:` block becomes empty and overrides the value from
  `env_file`; `Settings` rejects it and the backend crash-loops.

Check before recreating:

```bash
docker compose --env-file ../.env -f docker-compose.yml config | grep -E 'image:|TEMPORAL_NAMESPACE'
```

## Deploying a backend change

`backend` and `temporal-worker` bind-mount `../backend:/app`, so the image only provides
dependencies; the code is whatever is on disk.

1. Commit and push to `release/dev`.
2. Move the current `backend` directory and a copy of `.env` and the compose file into
   `~/airweave-before-<time>/` on the instance: that is the way back.
3. Put the whole `backend` directory of the commit in its place — `git archive <sha> backend
   docker/docker-compose.yml`, never a working tree (it would carry ignored files), never on
   top of the old one (what was deleted would stay). Write the commit into `DEPLOYED_COMMIT`.
4. Recreate both services:

   ```bash
   cd docker
   docker compose --env-file ../.env -f docker-compose.yml \
     up -d --no-deps --force-recreate backend temporal-worker
   ```

5. The backend runs Alembic on start. Check `/health/ready` and the `alembic_version`
   table (head today: `0004`).

A change to `backend/pyproject.toml` / `poetry.lock` needs a new backend image, not just
a file copy; set it in `BACKEND_IMAGE` in `.env`.

## Deploying a frontend change

The frontend is a built image (`frontend/Dockerfile`, which runs `vite build`, so
`frontend/.env.production` — `VITE_GOOCLAIM_MODE=true` — is baked in).

1. Build the image on the instance from a `git archive` of the commit, tagged with the
   commit.
2. Point `FRONTEND_IMAGE` in `.env` at it (keep a backup of `.env`).
3. Recreate: `docker compose --env-file ../.env -f docker-compose.yml --profile frontend
   up -d --no-deps --force-recreate frontend`.
4. Keep the previous image for rollback.

## Deploying a Vespa schema change

`vespa-init` deploys `vespa/app` when it runs. Adding fields deploys without reindexing;
renaming or retyping fields needs a reindex (a re-sync of every collection). Run
`vespa-init` again after copying the new `vespa/app`.

🔴 The schema goes BEFORE the backend that writes its new fields: Vespa refuses a document with a field it does not know, and every
sync fails. Going back, the backend first. `search_text` and `document_opening` (T560) are empty until a library is read again
([07](07-operations.md)); until then its pieces are ranked by their own text. Read ALL
libraries again in one go: while some pieces have `search_text` and most have not, a common word counts as a rare one in it, and
the documents read again come before the others.

## Rollback

- Backend: restore the backed-up directory and recreate `backend temporal-worker`.
  A migration that already ran stays applied. All four Gooclaim revisions have a
  downgrade; `0004`'s moves buckets back to the shared folder, which re-opens the
  cross-tenant problem it fixed — do not downgrade past it.
- Frontend: set `FRONTEND_IMAGE` back to the previous tag and recreate.

## After the instance starts

If the backend reports unhealthy at first, Vespa and migrations may still be starting;
wait for `/health/ready`. Check that `temporal-worker` is running: a stopped worker
means no sync runs, and nothing in the backend says so. Long-running services restart
`unless-stopped`.
