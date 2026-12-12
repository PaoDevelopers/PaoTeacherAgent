# Hosting the API for Pao AI

A checklist for running PaoTeacherAgent as the API behind the school's Pao AI platform. It adds to [Deploy with Docker Compose](README.md#deploy-with-docker-compose); do those steps too. The API itself is described in [API for Pao AI](README.md#api-for-pao-ai).

## 1. Before the server

- [ ] **Pick the retrieval mode.** The default, full context, is what the numbers favour so far ([tools/eval/README.md](tools/eval/README.md)). Score the saved answers against the school's guidelines first, and agree the mode with Henry and IT. Use `compose.rag.yaml` only if RAG is chosen.
- [ ] **Merge `pao-api` into `main`.** The **Build images** workflow runs only on pushes to `main`, and the server pulls those images. If the admin panel (PR 46) is also needed, decide the merge order; the two branches both start from `main`.
- [ ] **Confirm with IT where Pao AI runs** and how it reaches the server: the address, whether the call comes from inside the school network, and what firewall rules are needed. This was still open on 2026-12-10.
- [ ] **Get a stable name**, such as `agent.<school domain>`, with a TLS certificate. Pao AI should call `https://<name>/api/v1`.

## 2. The server

- [ ] A Linux machine with Docker, always on, with a fixed address. As a rough estimate (not measured), the normal stack needs about 2 CPUs, 4 GB of RAM and 10 GB of disk for the images and data. (The RAG stack adds about 8 GB of RAM and 5 GB of disk.)
- [ ] Outbound HTTPS to the LLM relay (`code.ykpao.com`), and to `ghcr.io` for image pulls.
- [ ] Inbound HTTPS from Pao AI only, if the school firewall allows it. Nothing else needs to be open.

## 3. Configure `.env`

- [ ] `POSTGRES_URL` for the database (or the bundled Postgres, see the README).
- [ ] Generate fresh `USER_AUTH_SECRET` and `ENCRYPTION_KEY_SECRET`. Back up `.env` somewhere safe; without `ENCRYPTION_KEY_SECRET` the stored LLM key cannot be decrypted.
- [ ] `DEEPSEEK_API_KEY`, `DEEPSEEK_ENDPOINT` and `DEEPSEEK_MODEL` for the relay the school will pay for. Use a key made for this server, not a personal one.
- [ ] `WEB_DOMAIN=https://<name>`.
- [ ] Set `CORS_ALLOWED_ORIGIN` only if a browser (not a server) will call the API. Calls from Pao AI's backend don't need it.
- [ ] Put the documents in `data/knowledge/policies/` and `data/knowledge/behaviour/`, as flat folders. Skipped file types are listed in the README.

## 4. Reverse proxy

- [ ] Forward HTTPS to the stack's port 80.
- [ ] **Allow long requests**: set the read timeout to at least 5 minutes. Answers can take over a minute on a slow relay.
- [ ] **Turn off response buffering** for `/api/v1/` (for nginx: `proxy_buffering off;`), or streamed answers arrive all at once.
- [ ] Restrict the path if you can: only `/api/v1/*` needs to be reachable by Pao AI.

## 5. Start and create the key

- [ ] `docker compose pull && docker compose up -d`, then `docker compose logs api_server | grep PaoTeacherAgent` to see both agents created with their files.
- [ ] Open the site, sign up with a school address (the first account becomes admin), then **Admin Panel → API Keys → create a key**.
- [ ] Hand the key to IT through a private channel, not chat or email. It is shown once. Keys can be revoked and replaced in the same page.

## 6. Protect the budget

Every answer costs relay tokens, and the Behaviour Assistant sends about 290k tokens per question in full-context mode (mostly cached, which costs less).
- [ ] Check the relay's price for cached and uncached input tokens, then estimate the monthly cost from the number of teachers.
- [ ] Set a **token rate limit** in the Admin Panel, so one runaway client cannot spend the budget. The API enforces it.
- [ ] Ask IT to limit how often Pao AI can call the API.

## 7. Test it from where Pao AI will call

- [ ] `curl https://<name>/api/v1/models -H "Authorization: Bearer <key>"` lists both agents.
- [ ] A streamed answer arrives piece by piece, not all at the end.
- [ ] Run the question set against the live address: `python3 tools/eval/run_eval.py run --label live --base-url https://<name> --repeat 1 --save-answers`.
- [ ] Check the citations: they give the file name, but uploaded files probably have no link Pao AI can open. Confirm what IT needs here; this is the "how PDF and doc references are handled" question.

## 8. Run it

- [ ] Backups (README, **Backups**) on a schedule, including `.env`.
- [ ] Watch `docker compose ps` and the logs (`docker compose logs -f api_server`). The API server answers `/health` on port 8080.
- [ ] Decide who updates the policy documents. Until the admin panel exists, that means copying files into `data/knowledge/` and restarting `api_server`.
- [ ] Write down who keeps this running after Kenny and Henry graduate; this is a goal of the CAS project.

## 9. For IT's review

- [ ] The Onyx licence note: this fork uses Onyx Community Edition (MIT), and only free features.
- [ ] What is stored: no chats (each request's chat is deleted after the answer), and the documents. Check with a test request that no chat remains.
- [ ] The credit line for the creators at the bottom of Pao AI's pages.
