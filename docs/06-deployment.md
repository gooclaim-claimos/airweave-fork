# 06 — Deployment

## Where it runs

| Environment | How |
|---|---|
| dev | one AWS EC2 instance (box 2), `docker compose` (`docker/docker-compose.yml`), next to the LiteLLM gateway it calls |
| test | Azure's cluster; described and deployed by gooclaim-infra (`platform/k8s/services/sources.yaml`, `docs/runbooks/deploy-test.md`) |

**One image everywhere** (`/Dockerfile`, since 2026-12-27): the API, the worker and `airweave.gooclaim_prepare`, which brings the
database's tables and the search store's application (`vespa/app`, inside the image) to this version before the others start. It runs
as user 1000 and fetches nothing when it runs: the splitter's model, the word lists and BM25's are in it. Nothing is mounted over its code.
Before that, dev ran an older image with a folder of code over it, and each new container downloaded the models.

The Helm charts in `helm/datasources-*` describe an earlier Kubernetes setup. Nothing runs on them.

The compose file is the same on the instance and here. What differs between the two is in the
instance's `.env` (`TEMPORAL_NAMESPACE`, the images, the keys). Never edit the live compose file:
change it here and copy it with a deploy. Before a new one is used, compare what it means for that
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

Why: compose interpolates `${BACKEND_IMAGE}`, `${SVIX_JWT_SECRET}` and the other `${...}` values from the env
file it is given, or from `docker/.env` if there is one. `env_file: ../.env` only feeds the containers. Without
`--env-file ../.env` compose refuses: `BACKEND_IMAGE` has no default. (Until 2026-12-27 it was the upstream
company's image, with an empty Svix secret.)

Check before recreating:

```bash
docker compose --env-file ../.env -f docker-compose.yml config | grep -E 'image:|TEMPORAL_NAMESPACE'
```

## Deploying a backend change

A new image, and its name in `.env`. The search schema goes with it.

1. Merge to `release/dev`.
2. Build on the instance from a `git archive` of the commit, never a working tree. The build script is gooclaim-infra's; it refuses
   code that calls an AI company directly, and an image that does not hold the code it was built from:

   ```bash
   ~/build_svc.sh src-airweave-fork-<sha> airweave-fork:dev-<sha>-amd64
   ```

3. Look that no sync is running. Keep a copy of `.env` and the compose file; put the commit's `docker/` in place if it changed.
4. Write `BACKEND_IMAGE=airweave-fork:dev-<sha>-amd64` into `.env` and start:

   ```bash
   cd docker
   docker compose --env-file ../.env -f docker-compose.yml up -d prepare backend temporal-worker
   ```

   `prepare` runs first. When it fails nothing after it is started: `docker logs airweave-prepare`. Vespa may still have been busy
   with a changed schema (it is given three minutes): the same command again goes on from there.
5. Look: `docker ps` says `healthy` for both, `/health/ready` is 200, one search answers.
6. Keep this image and the one before, no more.

The first time on an instance that ran the old way: keep `backend/` and `vespa/` with the copy of step 3 (the way back needs them), and
`sudo chown -R 1000:1000 local_storage`, for the image is not root.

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

`prepare` puts `vespa/app` in place at each deploy, before the backend that writes its new fields starts. Adding fields
deploys without reindexing; renaming or retyping fields needs a reindex (a re-sync of every collection).

🔴 The schema goes BEFORE the backend that writes its new fields: Vespa refuses a document with a field it does not know, and every
sync fails. Going back, the backend first. `search_text` and `document_opening` (T560) are empty until a library is read again
([07](07-operations.md)); until then its pieces are ranked by their own text. Read ALL
libraries again in one go: while some pieces have `search_text` and most have not, a common word counts as a rare one in it, and
the documents read again come before the others.

## Rollback

- 🔴 Back over 2026-12-27, to the image before `/Dockerfile`'s: it does not run under this compose file (it starts the API whatever it
  is told). Put back what was saved with that deploy, all of it: the compose file, `.env`, `backend/` and `vespa/`; then
  `up -d --no-deps --force-recreate backend temporal-worker`. The files under `local_storage` can stay user 1000's: it was root.
- Backend: the name of the image before, in `.env`, and the same command. `prepare` then puts THAT version's search schema back
  too. 🔴 Vespa refuses a document with a field its schema does not have: no sync may run while it goes back.
  A migration that already ran stays applied. All four Gooclaim revisions have a
  downgrade; `0004`'s moves buckets back to the shared folder, which re-opens the
  cross-tenant problem it fixed — do not downgrade past it.
- Frontend: set `FRONTEND_IMAGE` back to the previous tag and recreate.

## After the instance starts

If the backend reports unhealthy at first, Vespa and migrations may still be starting;
wait for `/health/ready`. Check that `temporal-worker` is running: a stopped worker
means no sync runs, and nothing in the backend says so. Long-running services restart
`unless-stopped`.
