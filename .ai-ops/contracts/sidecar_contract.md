# FROZEN SIDECAR ↔ BLAZOR CONTRACT (`D:\BTL\.ai-ops\contracts\sidecar_contract.md`)

> **Version:** `1.0` (`ADR-002` — Authoritative JSON Schema between Python AI Engine Sidecar `127.0.0.1:8001` and C# .NET 8.0 Blazor Web App `http://localhost:5000`)
> **JSON Convention:** Strictly **`camelCase`** property names and **`camelCase`** string enum values. UTC/offset ISO-8601 timestamps.

---

## 1. Endpoints & Ports

- **Blazor Interactive Server Web App:** `http://localhost:5000`
- **Python AI Engine Sidecar:** `http://127.0.0.1:8001` (CORS allows `http://localhost:5000`, `http://127.0.0.1:5000`)
- **Isolated `llama-server.exe` MT Engine:** `http://127.0.0.1:8081` (internal to Python Sidecar)
- **WebSocket Event Stream:** `ws://127.0.0.1:8001/ws/events` (JSON text frames)
- **WebSocket Browser Tab Audio Ingress:** `ws://127.0.0.1:8001/ws/audio-in` (Binary `16kHz mono Int16` PCM frames, `512 samples = 1024 bytes` per `32 ms` chunk)

---

## 2. Shared Enumerations (Exact Wire Strings)

| Enum Name | Allowed Wire Strings |
|---|---|
| `LanguageCode` | `"vi"`, `"en"`, `"zh"`, `"auto"` *(source only; target must be `"vi" | "en" | "zh"`)* |
| `AudioSourceMode` | `"processLoopback"`, `"browserTab"`, `"microphone"` |
| `SpeedMode` | `"ultraFast"`, `"balanced"` |
| `SessionState` | `"idle"`, `"starting"`, `"running"`, `"stopping"`, `"error"` |
| `SidecarEventType` | `"partialAsr"`, `"finalAsr"`, `"partialMt"`, `"finalMt"`, `"ttsStatus"`, `"telemetry"`, `"duckingState"`, `"sessionState"`, `"error"` |
| `TranscriptExportFormat` | `"txt"`, `"md"`, `"srt"` |

---

## 3. REST DTOs (`camelCase`)

### 3.1 `HealthResponse` (`GET /api/health`)
```json
{
  "status": "ok",
  "sidecarVersion": "0.1.0",
  "sessionState": "idle",
  "llamaServerReady": false,
  "loadedModels": {
    "asr": null,
    "mt": null,
    "ttsVi": null,
    "ttsEnZh": null
  },
  "telemetry": {
    "timestamp": "2026-12-12T12:30:00+07:00",
    "gpuName": "NVIDIA GeForce RTX 3050 6GB Laptop GPU",
    "vramUsedMb": 143.0,
    "vramTotalMb": 6144.0,
    "vramBudgetMb": 4800.0,
    "cpuPercent": 12.5,
    "ramUsedGb": 7.4,
    "ramTotalGb": 15.71
  }
}
```

### 3.2 `AudioDeviceDto` & `AudioDevicesResponse` (`GET /api/audio/devices`)
```json
{
  "inputs": [
    {"id": 1, "name": "Microphone Array", "hostApi": "Windows WASAPI", "channels": 2, "defaultSampleRate": 48000, "isDefault": true}
  ],
  "outputs": [
    {"id": 4, "name": "Headphones (Realtek)", "hostApi": "Windows WASAPI", "channels": 2, "defaultSampleRate": 48000, "isDefault": true}
  ]
}
```

### 3.3 `AudioProcessDto` & `AudioProcessesResponse` (`GET /api/audio/processes`)
```json
{
  "processes": [
    {"pid": 12345, "name": "Zoom.exe", "displayName": "Zoom Workplace", "isAudioActive": true}
  ]
}
```

### 3.4 `SessionConfigDto` (`POST /api/session/start`, `PATCH /api/session/config`)
```json
{
  "sourceMode": "processLoopback",
  "targetProcessPid": 12345,
  "inputDeviceId": null,
  "outputDeviceId": 4,
  "sourceLang": "en",
  "targetLang": "vi",
  "speedMode": "ultraFast",
  "autoDuckingEnabled": true,
  "duckingLevel": 0.30,
  "adaptiveSpeedEnabled": true
}
```
Validation rules:
- `targetLang` MUST NOT be `"auto"` and MUST NOT equal `sourceLang` (when `sourceLang != "auto"`).
- `duckingLevel` MUST be in `[0.05, 1.0]`.

### 3.5 `SessionStatusResponse` (`POST /api/session/start`, `POST /api/session/stop`, `PATCH /api/session/config`)
```json
{
  "state": "running",
  "sessionId": "sess-20261212-123000",
  "config": { "...": "SessionConfigDto" },
  "startedAt": "2026-12-12T12:30:00+07:00",
  "errorMessage": null
}
```

### 3.6 `GlossaryEntryDto` & `GlossaryPayload` (`GET /api/glossary`, `PUT /api/glossary`)
```json
{
  "entries": [
    {"sourceTerm": "Kubernetes", "targetTerm": "Kubernetes", "sourceLang": "en", "targetLang": "vi", "notes": "Keep technical term"}
  ]
}
```

---

## 4. WebSocket Event Envelope (`WS /ws/events`)

Every message on `/ws/events` uses a single uniform envelope `SidecarEventDto`:
```json
{
  "eventType": "finalMt",
  "timestamp": "2026-12-12T12:30:01+07:00",
  "utteranceId": "utt-0001",
  "sequence": 42,
  "sourceLang": "en",
  "targetLang": "vi",
  "sourceText": "Let's review the deployment timeline.",
  "translatedText": "Hãy cùng xem lại lịch trình triển khai.",
  "isFinal": true,
  "latency": {
    "captureMs": 45.0,
    "asrMs": 220.0,
    "mtTtftMs": 195.0,
    "ttsTtfaMs": 170.0,
    "totalTtfaMs": 630.0
  },
  "ttsSpeedMultiplier": 1.0,
  "ttsQueueSeconds": 0.4,
  "duckingActive": true,
  "telemetry": null,
  "errorMessage": null
}
```
*(Fields not applicable to a given `eventType` serialize as `null`, e.g., `telemetry` events populate `telemetry` and leave `sourceText`/`translatedText` as `null`.)*


---

## 5. Contract v1.1 Additive Extension (`ADR-011`, Backward-Compatible)

All v1.0 endpoints and payloads remain 100% valid. Two additive capabilities are introduced:

### 5.1 Optional `ttsVoiceId` on `SessionConfigDto`
- `ttsVoiceId`: `string | null` (optional, defaults to `null`).
  - When `null` or omitted, the Sidecar uses the Ultra-Fast Piper default voice for `targetLang`.
  - When set to a voice ID returned by `GET /api/tts/voices` (e.g., `"vi_vieneu_xuantien"`, `"en_kokoro_heart"`), both `POST /api/session/start` and live `PATCH /api/session/config` hot-switch the CPU TTS voice without restarting the session.

### 5.2 New REST Endpoint: `GET /api/tts/voices`
Returns the catalog of selectable local CPU TTS voices (`0 MB` VRAM) across `vi`, `en`, and `zh`.

```json
{
  "voices": [
    {
      "id": "vi_piper_fast",
      "language": "vi",
      "displayName": "Vais1000 · Nữ chuẩn (Siêu nhanh)",
      "engine": "sherpa_piper",
      "style": "fast",
      "isDefault": true,
      "available": true
    },
    {
      "id": "vi_vieneu_minhquan",
      "language": "vi",
      "displayName": "Minh Quân · Nam Bắc tự nhiên (Studio 24kHz)",
      "engine": "vieneu_tts",
      "style": "studio",
      "isDefault": false,
      "available": true
    }
  ]
}
```

---

## 6. Contract v1.2 Additive Extension (Backward-Compatible)

All v1.0 and v1.1 payloads remain 100% valid. Two additive capabilities support the default steady 2–3 s listening profile:

### 6.1 `SpeedMode.STABLE_2_3S` (`"stable2_3s"`)
- Added alongside `"ultraFast"` and `"balanced"` without changing any legacy mode parameter.
- Widens VAD silence/clause accumulation, coalescer hold budget, MT sliding context, clause chunking, and playback pre-buffer/FIFO ceiling to maintain steady 2–3 s output pacing.

### 6.2 Optional `ttsSpeed` on `SessionConfigDto`
- `ttsSpeed`: `number | null` (optional, defaults to `null`, validated in `[0.80, 1.55]`).
  - When `adaptiveSpeedEnabled` is `false`, TTS playback is locked strictly to `ttsSpeed ?? 1.0` (e.g., `0.85x`, `0.90x`, `1.00x`), bypassing WSOLA catch-up, source speaking-rate floors, and prosody tempo compensation.
  - When `adaptiveSpeedEnabled` is `true`, the legacy `1.00x -> 1.55x` adaptive catch-up path runs unchanged.

---

## 7. Contract v1.3 Additive Extension (Domain Glossaries & Markdown Annotations)

All v1.0, v1.1, and v1.2 endpoints and payloads remain 100% valid. Two additive endpoints and one Markdown export enhancement are introduced:

### 7.1 `GET /api/glossary/topics`
Lists curated domain glossary packs from `<repo>/glossaries/*.json` (`GlossaryTopicsResponse` with `topics: GlossaryTopicDto[]`).

### 7.2 `POST /api/glossary/topics/load`
Accepts `LoadGlossaryTopicRequest` (`{"topic": "cybersecurity", "merge": true}`), resolves the topic by ID/name/keyword, merges (preserving manual edits & pinned proper nouns) or replaces the active glossary, and returns `LoadGlossaryTopicResponse` (`topic`, `entries`, `addedCount`).

### 7.3 Markdown Export Term Annotations (`GET /api/transcript/export?format=md`)
When glossary terms actually appear in the session's transcript, the `.md` export appends a `## Chú thích thuật ngữ` table at the end. `.txt` and `.srt` formats remain strictly unchanged.

---

## 8. Contract v1.4 Additive Extension (Active CPU Microphone Noise Suppression)

### 8.1 Optional `noiseSuppressionEnabled` on `SessionConfigDto`
- `noiseSuppressionEnabled`: `boolean | null` (optional, defaults to `null` / `false` for legacy callers).
  - When `true` and `sourceMode == "microphone"`, the Sidecar runs a pure-CPU (`0 MB` VRAM) high-pass + overlap-add Wiener denoiser before Silero VAD v5.
  - Clean digital sources (`processLoopback`, `browserTab`) always bypass the microphone denoiser.

---

## 9. Contract v1.5 Additive Extension (`ADR-012` — World Languages & Multi-Speaker Separation, Backward-Compatible)

All v1.0–v1.4 endpoints and payloads remain 100% valid. Three additive capabilities are introduced:

### 9.1 Expanded `LanguageCode` (10 World Languages + `auto`)
- Allowed wire strings: `"vi"`, `"en"`, `"zh"`, `"ja"`, `"ko"`, `"fr"`, `"de"`, `"es"`, `"it"`, `"ru"`, `"auto"`.
- Validation unchanged: `targetLang` MUST NOT be `"auto"` and MUST NOT equal `sourceLang` (when `sourceLang != "auto"`).

### 9.2 New Enum: `SpeakerSeparationMode` & Optional `SessionConfigDto` Fields
- `SpeakerSeparationMode` allowed wire strings: `"off"`, `"diarize"`, `"focusDominant"`.
- Optional fields on `SessionConfigDto`:
  - `speakerSeparationMode`: `SpeakerSeparationMode | null` (optional, defaults to `null` / treated as `"off"` for legacy callers).
  - `focusedSpeakerId`: `string | null` (optional, defaults to `null`; e.g., `"spk-1"` to prioritize one speaker during overlapped speech when `speakerSeparationMode == "focusDominant"`).

### 9.3 Optional Multi-Speaker Attribution Fields on `SidecarEventDto`
- `speakerId`: `string | null` (optional, defaults to `null`; e.g., `"spk-1"`, `"spk-2"`).
- `speakerLabel`: `string | null` (optional, defaults to `null`; e.g., `"Người nói 1"`, `"Người nói 2"`).
- `isOverlappingSpeech`: `boolean | null` (optional, defaults to `null`; `true` when simultaneous multi-speaker crosstalk was detected on this segment).
