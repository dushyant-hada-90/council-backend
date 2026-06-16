# Council of Agents — Python Backend

FastAPI service: REST API, WebSocket conference engine, STT/Gemini/TTS pipeline.

**Frontend contract:** see [docs/API_CONTRACT.md](docs/API_CONTRACT.md) — hand this to the production frontend team.

## Cross-service contracts

| Caller | Endpoint | Auth |
|--------|----------|------|
| Frontend REST | `https://api.example.com/api/v1/*` | `Authorization: Bearer <supabase_jwt>` or `X-Guest-Session-Id` |
| Frontend WS | `wss://api.example.com/ws?meetingId=&token=` | Supabase JWT or guestToken |
| This service → tts-model | `POST /v1/synthesize` | `{ "text", "voice_name" }` → PCM16 24kHz |

## Prerequisites

- **Python 3.11+** — [python.org/downloads](https://www.python.org/downloads/)
  - On Windows, check **“Add python.exe to PATH”** during install.
- **Git**
- Access to shared secrets (Supabase, Google Cloud, Sarvam, AWS) — ask the team lead if you do not have a `.env` yet.

## Run locally (after cloning from GitHub)

### 1. Clone and open the repo

```bash
git clone <your-github-repo-url>
cd py-backend
```

### 2. Create and activate a virtual environment

**Windows (PowerShell):**

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

**macOS / Linux:**

```bash
python3 -m venv .venv
source .venv/bin/activate
```

You should see `(.venv)` in your shell prompt. Run all following commands with the venv activated.

### 3. Install dependencies

```bash
python -m pip install --upgrade pip
pip install -r requirements-dev.txt
pip install -e .
```

- `requirements-dev.txt` installs runtime + test/lint tools.
- `pip install -e .` installs this package in editable mode and adds the `council-backend` CLI.

### 4. Configure environment variables

```bash
cp .env.example .env
```

Edit `.env` and fill in values from the team (Supabase, `AUTH_SECRET`, Google/GCP, Sarvam, AWS, etc.).  
**Never commit `.env`** — it is listed in `.gitignore`.

### 5. Start the server

```bash
council-backend
```

If `council-backend` is not found on Windows, run:

```powershell
python -m council_backend
```

The API listens on **http://localhost:8000** (or the `PORT` in `.env`).

- OpenAPI / Swagger UI: http://localhost:8000/docs
- Health check: http://localhost:8000/api/v1/health

### 6. (Optional) Manual meeting harness

With `APP_ENV=development` in `.env`, open:

```
http://localhost:8000/dev/meeting.html
```

Flow: plan advisors → create guest meeting → WebSocket PTT (mic + agent audio playback).  
Requires a filled `.env` and Supabase migration `004` applied.

---

### Quick reference (everyday use)

After the one-time setup above, each new terminal session:

```bash
cd py-backend
# activate venv (see step 2)
council-backend
```

## Backend dev kit (for backend engineers)

### Automated tests (pytest)

With the venv activated:

```bash
pytest
```

| File | Covers |
|------|--------|
| `tests/test_planner.py` | Planner prompt shape + `POST /guest/plan-agents` (mocked Gemini) |
| `tests/test_guest_rest.py` | Guest meeting create, personalities list |
| `tests/test_guest_identity.py` | Guest session resolution rules |
| `tests/test_guest_usage.py` | 10-minute cumulative audio cap |
| `tests/test_auth.py` | Guest JWT sign/verify |
| `tests/test_ws_protocol.py` | Binary audio frame encoding |
| `tests/test_health.py` | Health probe |

Live integration tests (real Gemini/Supabase) are not included by default — mark future tests with `@pytest.mark.integration`.

### Daily workflow

1. Change backend code  
2. `pytest`  
3. If WS/pipeline changed → smoke-test `meeting.html`  
4. If contract changed → update `docs/API_CONTRACT.md` and notify frontend  

## Package layout

See `src/council_backend/` — `api/`, `ws/`, `conference/`, `pipeline/`, `guest/`, `integrations/`.
