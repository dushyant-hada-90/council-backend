# API Contract (Frontend Integration)

Single source of truth for the production frontend team. Interactive docs: `GET /docs` when the server is running.

## Base URLs

| Env | REST | WebSocket |
|-----|------|-----------|
| Local | `http://localhost:8000/api/v1` | `ws://localhost:8000/ws` |
| Production | `https://api.example.com/api/v1` | `wss://api.example.com/ws` |

## Authentication

### Registered users

```
Authorization: Bearer <supabase_access_jwt>
```

Obtain the JWT from Supabase Auth on the frontend (`supabase.auth.getSession()`). The backend verifies via `supabase.auth.get_user(jwt)`. There are **no** `/auth/login` or `/auth/signup` routes on this service.

### Guest users

```
X-Guest-Session-Id: <uuid>          # required for guest REST
X-Guest-Fingerprint: <string>       # optional, improves identity matching
```

Store `guest_session_id` in `localStorage`. The backend returns `guestSessionId` from `POST /guest/meetings` — persist it.

### WebSocket

```
GET /ws?meetingId=<uuid>&token=<jwt_or_guestToken>
```

- Registered: `token` = Supabase access JWT
- Guest: `token` = `guestToken` from `POST /guest/meetings` (HS256, 24h, signed with `AUTH_SECRET`)

---

## REST endpoints

| Method | Path | Auth | Notes |
|--------|------|------|-------|
| GET | `/health` | none | `{ status, timestamp }` |
| GET | `/personalities` | none | 10 static personality catalog entries |
| GET/POST | `/agents` | Bearer | CRUD for saved agents |
| GET/PUT/DELETE | `/agents/{id}` | Bearer | |
| POST | `/agents/{id}/duplicate` | Bearer | |
| GET/POST | `/meetings` | Bearer | |
| POST | `/meetings/{id}/end` | Bearer | |
| GET | `/transcripts/{meeting_id}` | Bearer | |
| GET | `/dashboard/stats` | Bearer | |
| POST | `/guest/plan-agents` | guest headers optional | Body: `{ prompt }` |
| GET | `/guest/meetings/active` | guest headers | `{ active: false }` or resume payload with fresh `guestToken` |
| POST | `/guest/meetings` | guest headers | Returns `meetingId`, `guestToken`, `guestSessionId`; resumes if an active meeting exists |
| GET | `/guest/transcripts/{meeting_id}?token=` | guest token query | |

### Guest plan-agents response

```json
{
  "refinedPrompt": "string",
  "topic": "string",
  "goal": "string",
  "context": "string",
  "instructions": "string",
  "agents": [
    {
      "id": "uuid",
      "name": "string",
      "systemPrompt": "string",
      "roleSummary": "string",
      "description": "string",
      "personality_slug": "personality-01 | null",
      "voice": "en-IN-Wavenet-A",
      "color": "#3b82f6"
    }
  ]
}
```

### Guest meeting create body

```json
{
  "originalPrompt": "string",
  "refinedPrompt": "string",
  "participantName": "string",
  "topic": "string",
  "goal": "string",
  "context": "string",
  "instructions": "string",
  "agents": [
    {
      "name": "string",
      "systemPrompt": "string",
      "roleSummary": "string",
      "description": "string",
      "personality_slug": "string | null"
    }
  ]
}
```

### Error codes

| HTTP | Code | When |
|------|------|------|
| 401 | — | Missing/invalid Bearer or guest token |
| 403 | `GUEST_AUDIO_LIMIT` | Guest cumulative audio ≥ 600s |
| 429 | — | Rate limit on guest endpoints |
| 502 | — | Planner/Gemini failure |

---

## WebSocket protocol

### Client → server (JSON)

| type | payload |
|------|---------|
| `START_SPEECH` | optional `playbackReport` after interrupt |
| `END_SPEECH` | `captureSampleRate` (number) |
| `END_MEETING` | — |
| `PING` | optional `ts` |

### Client → server (binary)

Raw **PCM16 mono 24 kHz** little-endian frames sent while push-to-talk is active (between `START_SPEECH` and `END_SPEECH`).

### Server → client (binary)

```
[agent_index: u8][playout_epoch: u16 LE][pcm16...]
```

- `agent_index` indexes the `ROOM_READY.agents` array
- `playout_epoch` increments on interrupt; discard frames with stale epoch

### Server → client (JSON)

| type | purpose |
|------|---------|
| `ROOM_READY` | `{ agents: [{ id, name, voice, color }], playoutEpoch?: number }` |
| `STATE_CHANGE` | orchestrator FSM state |
| `TRANSCRIPT_DELTA` | streaming agent text |
| `TRANSCRIPT` | final human/agent line |
| `HUMAN_TURN_READY` | human may speak again |
| `HUMAN_INVITED` | agent asked human a question |
| `STOP_CLIENT_AUDIO` | `{ epoch }` — flush local playback |
| `AGENT_SPEAKING_START` / `AGENT_SPEAKING_END` | optional UI hints |
| `AUDIO_LIMIT_WARNING` | `{ remainingSeconds }` |
| `MEETING_ENDED` | `{ reason? }` |
| `PONG` | heartbeat reply |

Reference client: `council_of_agents/components/MeetingRoom.tsx` (production) or `py-backend/manual/meeting.html` (dev harness).

---

## CORS

Configure `CORS_ORIGINS` (comma-separated). Exposed headers: `Authorization`, `X-Guest-Session-Id`, `X-Guest-Fingerprint`.

---

## tts-model (internal)

```
POST {TTS_MODEL_URL}/v1/synthesize
{ "text": "...", "voice_name": "personality-01" }
→ raw PCM16 mono 24 kHz
```

On failure, backend falls back to Google Cloud TTS via `google_voice_fallback` on the personality.
