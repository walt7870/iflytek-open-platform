---
name: maintaining-iflytek-speech-service
description: Use when adding, debugging, reviewing, testing, packaging, or documenting online or private speech capabilities in this Flask, Flask-SocketIO, iframe, WebSocket, and iFlytek integration repository.
---

# Maintaining iFlytek Speech Service

## Overview

Preserve the `/kfpt` application contract while keeping credentials server-side, selecting the correct upstream protocol, and verifying the narrow capability boundary before broader regression checks. Read the repository-root `AGENTS.md` first; it is the source of truth for project memory.

## Locate the Active Surface

| Concern | Active location |
|---|---|
| App assembly | `server/app.py` |
| Online/private adapters | `server/online/`, `server/private/` |
| Deployed UI | `templates/`, `kfptss/` |
| Navigation/hash/iframe shell | `templates/index.html` |
| Configuration | `server/config.py`, local `.env` |
| Tests | `server/tests/` |

Do not implement deployed features only in `front/`; it is an ignored transition workspace. Do not make a Flask-SocketIO feature depend on the standalone `:8765` server without verifying the production entrypoint.

## Implement or Change a Capability

1. Inspect the closest existing adapter and its tests. Confirm the upstream endpoint, signature algorithm, frame lifecycle, audio encoding, final-result semantics, and error schema from the capability's own protocol.
2. Add a focused failing contract test before behavior code. Cover signing, credential absence, first/middle/final frames, upstream errors, per-`sid` isolation, and stop/disconnect cleanup as applicable.
3. Put service URLs and credentials behind environment variables. Extend `get_service_url()` or `get_api_credentials()` only when shared configuration is appropriate.
4. Keep browser events capability-prefixed. Store sessions by `request.sid`, emit to `room=sid`, close an old same-client session before starting a new one, and bound frames/queues below the global Socket.IO limit.
5. Register the Blueprint and Socket.IO initializer in `server/app.py`; add the deployed template, static script, navigation item, iframe route, and hash mapping.
6. Update `.env.example` with names or non-secret public defaults only, then update README paths and requirements.

## Protect Secrets and Networks

- Never commit `.env`, certificates, signed URLs, local settings, recordings, logs, private addresses, deployment host aliases, or build artifacts.
- Never return or log API secrets, access-key secrets, signatures, raw authorization URLs, or credential-bearing upstream errors. Configuration endpoints return readiness booleans only.
- Do not copy an authentication algorithm between iFlytek products merely because both use WebSocket.
- Prefer server-owned `wss://` endpoints. Treat client-supplied endpoints as SSRF input and restrict or reject them.
- Do not use legacy configuration tests as a secret scan; some print credential values or URLs. Use focused tests with sanitized fixtures.

## Verify

Run the smallest relevant suite first, then proportional regression checks:

```bash
PYTHONDONTWRITEBYTECODE=1 conda run -n arm_env \
  python -m unittest server.tests.test_<capability> -v
node --test server/tests/test_<capability>.js
PYTHONDONTWRITEBYTECODE=1 conda run -n arm_env python -m compileall -q server
git diff --check
```

Exercise the route/API or browser state that changed. For microphone paths, use HTTPS or localhost. Confirm browser traffic, server logs, API responses, and the publish tree contain no credentials or private addresses.

## Common Mistakes

- Treat current code plus tests as authoritative when an old note disagrees; document the corrected behavior.
- Do not globally force a Socket.IO transport while changing one capability. The current app permits polling and WebSocket fallback.
- Do not broadcast results without a room or leave upstream sockets alive after stop/disconnect.
- Do not claim Docker, device, real microphone, or upstream behavior from unit tests alone.
