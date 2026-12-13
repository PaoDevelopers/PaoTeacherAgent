# Hosting the API for Pao AI

A checklist for running PaoTeacherAgent as the API behind the school's Pao AI platform. There is no website: teachers use Pao AI on the school intranet, and Pao AI calls this server. It adds to [Deploy with Docker Compose](README.md#deploy-with-docker-compose) (`.env` and the database). The API itself is described in [API for Pao AI](README.md#api-for-pao-ai).

**Who can use it.** Microsoft sign-in happens in Pao AI, which must admit teachers only. This server never sees who is asking: it accepts Pao AI's API key, from Pao AI's address.

## 1. Before the server

- [ ] **Pick the retrieval mode.** The default, full context, is what the numbers favour so far ([tools/eval/README.md](tools/eval/README.md)). Score the saved answers against the school's guidelines first, and agree the mode with Henry and IT. Use `compose.rag.yaml` only if RAG is chosen.
- [ ] **Merge `pao-api` into `main`.** The **Build images** workflow runs only on pushes to `main`, and the server pulls those images. The dean's page (PR 46) is not part of this deployment.
- [ ] **Confirm with IT** the address Pao AI calls from (the proxy lets in only that), and that Pao AI's sign-in admits teachers only.
- [ ] **Get an intranet name** for the server, such as `agent.<school domain>`, and a TLS certificate for it that Pao AI trusts. Pao AI calls `https://<name>/v1`.

## 2. The server

- [ ] A Linux machine with Docker, always on, with a fixed address. As a rough estimate (not measured), the normal stack needs about 2 CPUs, 4 GB of RAM and 10 GB of disk for the images and data. (The RAG stack adds about 8 GB of RAM and 5 GB of disk.)
- [ ] Outbound HTTPS to the LLM relay (`code.ykpao.com`), and to `ghcr.io` for image pulls.
- [ ] Inbound HTTPS (port 443) from Pao AI only. Nothing else needs to be open. Block it in the school or server firewall too: the proxy's own check is the second line.

## 3. Configure `.env`

- [ ] `POSTGRES_URL` for the database (or the bundled Postgres, see the README).
- [ ] Generate fresh `USER_AUTH_SECRET` and `ENCRYPTION_KEY_SECRET`. Back up `.env` somewhere safe; without `ENCRYPTION_KEY_SECRET` the stored LLM key cannot be decrypted.
- [ ] `DEEPSEEK_API_KEY`, `DEEPSEEK_ENDPOINT` and `DEEPSEEK_MODEL` for the relay the school will pay for. Use a key made for this server, not a personal one.
- [ ] `COMPOSE_FILE=compose.yaml:compose.api.yaml`, so every `docker compose` command leaves the website out and adds the HTTPS proxy.
- [ ] `PAO_AI_ALLOW=<address>`: the one address or network the proxy accepts, such as `10.1.2.3` or `10.1.0.0/16`.
- [ ] Put the certificate and key in `data/tls/fullchain.pem` and `data/tls/privkey.pem`.
- [ ] Put the documents in `data/knowledge/policies/` and `data/knowledge/behaviour/`, as flat folders. Skipped file types are listed in the README.

## 4. Start and create the key

- [ ] `docker compose pull && docker compose up -d`. The first start sets up the database and reads the documents, so allow several minutes. If it stops with `api_server is unhealthy`, wait and run `docker compose up -d` again.
- [ ] `docker compose logs api_server | grep PaoTeacherAgent` shows both agents created with their files.
- [ ] Create the key, and hand it to IT through a private channel, not chat or email. It is shown once.

```bash
docker compose exec api_server python -m onyx.server.pao_openai.manage create-key pao-ai
```

`list-keys` and `revoke-key <id>` are the other two commands for keys.

## 5. Proxy rules

The bundled proxy (`deploy/nginx.conf.template`) passes only `/v1/models` and `/v1/chat/completions`, with no response buffering and a 10 minute timeout. **Do not publish port 8080 of `api_server`**: it also has Onyx's sign-up page, so anyone on the intranet could make an account. If IT puts its own proxy in front, set `PAO_AI_ALLOW` to that proxy's address, and turn off buffering and allow long requests there too.

## 6. Protect the budget

Every answer costs relay tokens, and the Behaviour Assistant sends about 290k tokens per question in full-context mode (on average about two thirds cached, which costs less).
- [ ] Check the relay's price for cached and uncached input tokens, then estimate the monthly cost from the number of teachers.
- [ ] Set a **token budget**, so one runaway client cannot spend the money. For example, 5 million tokens a day (`5000` is in thousands; `--days 7` makes it weekly, and `show-limit` prints it):

```bash
docker compose exec api_server python -m onyx.server.pao_openai.manage set-limit 5000 --days 1
```

- [ ] Ask IT to limit how often Pao AI can call the API.

## 7. Test it from where Pao AI will call

- [ ] `curl https://<name>/v1/models -H "Authorization: Bearer <key>"` lists both agents.
- [ ] A streamed answer arrives piece by piece, not all at the end.
- [ ] Run the question set from a machine the proxy allows. Use `python3 tools/eval/run_eval.py run --label live --base-url https://<name> --api-prefix "" --repeat 1 --save-answers`, with the key in `PAO_API_KEY`.
- [ ] From any other machine, the same `curl` gets `403`. `/auth/register` gets `403` or `404`.
- [ ] Check the citations: they give the file name, but uploaded files probably have no link Pao AI can open. Confirm what IT needs here; this is the "how PDF and doc references are handled" question.

## 8. Run it

- [ ] Backups (README, **Backups**) on a schedule, including `.env`.
- [ ] Watch `docker compose ps` and the logs (`docker compose logs -f api_server`). `docker compose ps` shows the API server's own health check.
- [ ] Decide who updates the policy documents. There is no upload page: copy files into `data/knowledge/` and run `docker compose restart api_server`.
- [ ] Write down who keeps this running after Kenny and Henry graduate; this is a goal of the CAS project.

## 9. For IT's review

- [ ] The Onyx licence note: this fork uses Onyx Community Edition (MIT), and only free features.
- [ ] What is stored: no chats (each request's chat is deleted after the answer), and the documents. Check with a test request that no chat remains.
- [ ] The credit line for the creators at the bottom of Pao AI's pages.
