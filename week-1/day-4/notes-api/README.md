# Notes API

A FastAPI service built to [CONTRACT.md](CONTRACT.md). In-memory storage: all data is lost on restart.

## Run
From this folder, with the repo's `.venv` active:
```
uvicorn notes_api.main:app --reload
```
- `--reload` restarts the server when the code changes (development only).
- Port 8000 by default. If it's busy: `--port 8001`.
- Interactive docs: http://127.0.0.1:8000/docs

## Try it
```
curl.exe -s -X POST http://127.0.0.1:8000/users -H "Content-Type: application/json" -d "{\"username\": \"rishab\"}"
curl.exe -s -X POST http://127.0.0.1:8000/notes -H "Content-Type: application/json" -H "X-User-Id: <id from above>" -d "{\"title\": \"Buy milk\", \"tags\": [\"home\"]}"
curl.exe -s "http://127.0.0.1:8000/notes?tag=home"
```

## Test
```
python -m pytest -q
```

## Layout
| File | Role |
|---|---|
| `notes_api/store.py` | in-memory users and notes; filtering, tag ranking, sorting, pagination (no FastAPI) |
| `notes_api/schemas.py` | Pydantic models: every field rule from the contract |
| `notes_api/errors.py` | the one error shape, and the exception handlers |
| `notes_api/deps.py` | dependencies: stores, `current_user` (401), validated body (after auth) |
| `notes_api/main.py` | the app, the 413/415 middleware, the routes |
