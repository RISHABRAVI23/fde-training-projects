# Chat UI

A streaming chat page for the Notes API's assistant.

    browser -> Vite (5173) -> Notes API (8000) -> stub model server (9100)

## Run

Start Docker Desktop, then `docker compose up -d` in `week-1/day-5`. Use three Git Bash terminals, each
starting from the repo root.

**1. The stub model**

    source .venv/Scripts/activate
    cd week-3/day-2
    python -m uvicorn stub_model_server:app --port 9100

**2. The Notes API**

    source .venv/Scripts/activate
    cd week-1/day-5/notes-api
    export DATABASE_URL=postgresql+psycopg://app:app_dev_password@127.0.0.1:15432/notes
    export REDIS_URL=redis://127.0.0.1:6379/0
    export EXPORT_DIR="$PWD/exports"
    export JWT_SECRET=$(python -c "import secrets; print(secrets.token_urlsafe(48))")
    export MODEL_URL=http://127.0.0.1:9100
    alembic upgrade head
    uvicorn notes_api.main:app

**3. The page**

    cd week-3/day-2/chat-ui
    npm run dev

Open http://localhost:5173 and sign in with a Notes account. To make one, use `POST /auth/register` at
http://127.0.0.1:8000/docs.

## Try the faults

Start a message with one of these: `!slow_start` `!slow_tokens` `!rate_limit` `!rate_limit_once`
`!error_500` `!error_midway` `!cut_off` `!bad_tool` `!stall` `!hostile`

## Check

    npm test
    npm run lint
    npx tsc -b
