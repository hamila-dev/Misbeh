# Deploy Misbeh

## 1. Choose the model

Run the evals with the model you want to use, and deploy only if they pass:

```bash
uv run pytest evals -m eval --no-cov
```

Conversations are personal data and go to whoever runs the model. If that is a company or a server in another country, check what the law asks of you first. Hosting the model yourself avoids the question.

## 2. Sign-in

Misbeh accepts tokens from any OpenID Connect provider (Auth0, Keycloak, WorkOS and others). From the provider, you need the issuer, the address of its public keys (JWKS), and an audience that means "this API". Tokens for any other audience are refused.

## 3. Settings

```bash
cp .env.example .env
python -c "import secrets; print(secrets.token_urlsafe(32))"   # for POSTGRES_PASSWORD
```

In `.env`, set:

| Variable | Value |
|---|---|
| `MISBEH_DOMAIN` | `api.example.com` |
| `POSTGRES_PASSWORD` | the generated password |
| `MISBEH_LOG_JSON` | `true` |
| `MISBEH_AUTH_MODE` | `jwt` |
| `MISBEH_JWT_ISSUER`, `MISBEH_JWT_AUDIENCE`, `MISBEH_JWKS_URL` | from your provider |
| `MISBEH_LLM_BASE_URL`, `MISBEH_LLM_API_KEY`, `MISBEH_LLM_MODEL` | your model |
| `MISBEH_ALLOWED_ORIGINS` | your website, as `["https://app.example.com"]` |

## 4. Start

Point the domain's DNS at the machine and open ports 80 and 443.

```bash
docker compose --env-file .env -f deploy/compose.prod.yaml up -d --build
curl https://<your-domain>/health
```

The `migrate` service updates the database before the app starts. If a setting is unsafe, the container stops and its logs say which one.

On a hosting platform, run the same image with the same variables and a managed PostgreSQL, set `MISBEH_ENVIRONMENT=prod`, run `alembic upgrade head` before each release, and use `/health` as the health check.

## Running it

- **Back up the database.** It holds everything. Test a restore once.
- **More traffic:** add app containers. They keep nothing in memory.
- **Model down:** users get a `503` and lose nothing. Their message is not saved, so the website should keep it and offer to send it again.
- **Cost:** each message makes 2 model calls, or up to 4 if answers need correcting. Set `MISBEH_MESSAGES_PER_DAY` with that in mind. Log lines with `"event": "llm_call"` give the tokens used.
- **Watch** `llm_answer_refused` and `facts_without_proof` in the logs. If they rise, the model or a prompt got worse.
- **Per-IP limits** are not part of Misbeh. Add them in front, for example with Cloudflare.
- **Old conversations** are kept until the user deletes their data. Decide how long you need them and tell your users.
