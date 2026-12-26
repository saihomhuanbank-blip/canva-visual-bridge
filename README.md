# Canva Visual Bridge v1.0 — Starter

A private backend for Canva OAuth 2.0 (Authorization Code + PKCE), asynchronous design export, secure download, and a future Vision QA adapter.

## Current scope
- `/healthz` health check.
- `/auth/login` starts Canva OAuth with PKCE and state validation.
- `/auth/callback` exchanges the authorization code and stores encrypted tokens.
- `POST /api/exports` starts PNG/JPG/PDF export for a Canva design ID.
- `GET /api/exports/{export_id}` polls the export job.
- `GET /api/exports/{export_id}/download/{index}` downloads a completed export to private storage.
- `/api/vision/inspect` is intentionally disabled (501) until a vision provider and its credentials are configured.

## Local run

```bash
python -m venv .venv
pip install -r requirements.txt
```

Copy `.env.example` to `.env`, fill values, then run `uvicorn app:app --reload`.

## Canva Developer Portal
Create an integration, enable `design:content:read`, and register the exact redirect URL: `https://YOUR-RENDER-SERVICE.onrender.com/auth/callback`.

## Render deployment
Review the Blueprint plan before approving it. It provisions a Starter web service and 1 GB persistent disk in Singapore. Add Canva credentials in Render Environment settings, never in Git or chat.

## Required environment values
- `CANVA_CLIENT_ID`
- `CANVA_CLIENT_SECRET`
- `CANVA_REDIRECT_URI`
- `TOKEN_ENCRYPTION_KEY` (Fernet key)
- `SESSION_SECRET` (generated securely)

## Not yet implemented
- Actual visual inspection by a selected Vision model.
- Before/after comparison and design-specific QA rules.
- Canva write-back/editing and approval/commit workflow.

These are deliberately not marked complete.
