---
title: Getting Started
description: Install, configure, and run the Gosmart.Health Graphite Agent (gosmart-graphite-agent) locally.
---

# Getting Started

`gosmart-graphite-agent` is a `uv`-managed FastAPI web application and unified
developer/administrator chat workspace that aggregates Model Context Protocol
(MCP) capabilities across the GoSmart.Health ecosystem (`gosmart-graphite` PACS,
`gosmart-dictionary-service`, `dicom-py-mock-server`,
`gosmart-dicom-compliance-kit`, and de-identification services).

## Requirements

- Python 3.14 (pinned in `.python-version`)
- [uv](https://docs.astral.sh/uv/)
- Access to a `gosmart-graphite` Neo4j database for GoSmart Account authentication
  (or `GOSMART_AGENT_DEV_MODE=true` for offline UI/unit development)

## Key Capabilities

- **GoSmart Account Authentication**: Authenticates against the shared
  `gosmart-graphite` Neo4j database (`:User -> :Identity -> :Authenticator` and
  `:User -> :Authenticator`) using username or email, Argon2id password
  verification, CSRF-protected login form, and HttpOnly JWT session cookies
  (plus Bearer JWT and `X-API-Key` support). Uses the shared
  `gosmart.dicom.graph` deterministic UUIDv5 namespace.
- **Env-Driven Genkit LLM Orchestration**: Powered by Genkit (`googleai`,
  `vertexai`, `ollama`). Configure `GOSMART_AGENT_INFERENCE_PROVIDER` and
  `GOSMART_AGENT_INFERENCE_MODEL` via environment variables (e.g.,
  `gemini-3.1-flash-lite` in development, `medgemma2` in production).
- **Additive Multi-MCP Client Registry (Pykka Actor-Backed)**:
  - Discovers all `*.json` files under `~/.gosmart-health/mcp/` (sorted
    lexicographically).
  - Additively merges local `./.gosmart-health/mcp/*.json` and
    `./mcp_servers.json` (or `GOSMART_AGENT_MCP_CONFIG_PATH`), with **local
    entries taking precedence** on duplicate server keys while preserving
    non-overlapping servers from both scopes.
  - Supports `streamable-http`, `sse`, and `stdio` MCP transports,
    `${ENV_VAR}` interpolation in headers/env, and optional user JWT
    pass-through.
- **Per-User Auditable Chat History**:
  - Persists per-user sessions
    (`(:User)-[:HAS_AGENT_SESSION]->(:AgentSession)-[:HAS_MESSAGE]->(:AgentMessage)`)
    in Neo4j using `AuditableNode` / `AuditableRelation` (with an in-memory
    fallback in `DEV_MODE` when Neo4j is offline).
  - Users can create, switch, delete individual sessions, or clear all their
    history. Clearing performs an **auditable soft-delete** (`Action = 'DELETE'`)
    to preserve legal/audit evidence while de-cluttering the UI.
- **Antigravity-Style 3-Pane Workspace UI**:
  - **Left Sidebar**: Per-user conversation history (with clear controls) and
    Configuration panel (active LLM badge, display mode selector, connected MCP
    server status & tool toggles, user profile, theme toggle, logout).
  - **Top Response Area**: Mode-aware canvas supporting narrative text/markdown,
    MCP tool-call traces, structured data tables, and interactive Cytoscape.js
    graph displays.
  - **Bottom Chat Composer**: Docked prompt bar with quick-action chips and live
    send/clear controls.

## Installation & Quick Start

```bash
# 1. Install runtime + dev + docs dependencies with uv
uv sync --all-groups

# 2. Copy example configuration files (optional; existing GOSMART_GS_DB_* vars in .env are also detected)
cp .env.example .env
cp mcp_servers.example.json mcp_servers.json

# 3. Start the FastAPI web server (default: http://0.0.0.0:8087)
uv run gosmart-graphite-agent
# or:
uv run gosmart-agent serve
# or via the convenience scripts:
./start.sh        # Linux / macOS
./start.ps1       # Windows (PowerShell)
```

Then open <http://127.0.0.1:8087/login> and sign in using a `gosmart-graphite`
GoSmart Account (username or email + password).

## Configuration (`GOSMART_AGENT_*`)

Configuration is loaded from `.env` and environment variables prefixed with
`GOSMART_AGENT_*`. Shared GoSmart Account Neo4j and JWT variables also fall back
to `GOSMART_GS_*` / `NEO4J_*` aliases so existing `gosmart-graphite` `.env`
files work without colliding on port `8086`. See `.env.example` for the full
template:

| Variable | Default | Fallback Aliases | Description |
| :--- | :--- | :--- | :--- |
| `GOSMART_AGENT_HOST` | `0.0.0.0` | — | FastAPI HTTP bind address |
| `GOSMART_AGENT_PORT` | `8087` | — | FastAPI HTTP port (avoids Graphite `8086`) |
| `GOSMART_AGENT_RELOAD` | `true` | — | Uvicorn auto-reload |
| `GOSMART_AGENT_DEV_MODE` | `false` | — | Allows startup & in-memory sessions when Neo4j is offline |
| `GOSMART_AGENT_DB_CONNECTION_URI` | `bolt://localhost:7687` | `GOSMART_GS_DB_CONNECTION_URI`, `NEO4J_URI` | Shared GoSmart Account Neo4j URI |
| `GOSMART_AGENT_DB_USER` | `neo4j` | `GOSMART_GS_DB_USER`, `NEO4J_USERNAME` | Neo4j username |
| `GOSMART_AGENT_DB_PASSWORD` | `""` | `GOSMART_GS_DB_PASSWORD`, `NEO4J_PASSWORD` | Neo4j password |
| `GOSMART_AGENT_DB_DATABASE` | `neo4j` | `GOSMART_GS_DB_DATABASE`, `NEO4J_DATABASE` | Neo4j database name |
| `GOSMART_AGENT_JWT_SECRET_KEY` | *(dev default)* | `GOSMART_GS_JWT_SECRET_KEY` | JWT signing secret (share with Graphite for JWT pass-through) |
| `GOSMART_AGENT_SESSION_COOKIE_NAME` | `gosmart_agent_session` | — | HttpOnly browser session cookie name |
| `GOSMART_AGENT_SESSION_COOKIE_SECURE` | `false` | — | Mark session cookies `Secure` under HTTPS |
| `GOSMART_AGENT_API_KEY_PREFIX` | `gs_live_` | — | Recognized Bearer API key prefix (matches `gosmart-graphite`) |
| `GOSMART_AGENT_BOOTSTRAP_ADMIN` | `false` | — | Opt-in startup admin creation (disabled by default) |
| `GOSMART_AGENT_INFERENCE_PROVIDER` | `googleai` | — | Genkit provider: `googleai`, `vertexai`, or `ollama` |
| `GOSMART_AGENT_INFERENCE_MODEL` | `gemini-3.1-flash-lite` | — | Model name (`gemini-3.1-flash-lite` in dev, `medgemma2` in prod) |
| `GOSMART_AGENT_INFERENCE_SERVER_URL` | `http://localhost:11434` | — | Base URL for Ollama or custom local model endpoints |
| `GOSMART_AGENT_SYSTEM_PROMPT` | *(MCP-first default)* | — | Optional full override for the default MCP-first SysAdmin system instruction |
| `GOSMART_AGENT_SYSTEM_PROMPT_EXTRA` | *(unset)* | — | Optional additional instructions appended to the default system prompt |
| `GOSMART_AGENT_GOOGLE_AI_API_KEY` | *(unset)* | `GEMINI_API_KEY`, `GOOGLE_API_KEY`, `GOOGLE_GENAI_API_KEY` | Google AI Studio API key |
| `GOSMART_AGENT_VERTEX_AI_API_KEY` | *(unset)* | `GOSMART_GS_VERTEX_AI_API_KEY` | Vertex AI API key (also Google AI fallback) |
| `GOSMART_AGENT_MCP_HOME_DIR` | `~/.gosmart-health/mcp` | — | Global user directory scanned for `*.json` MCP registry files |
| `GOSMART_AGENT_MCP_LOCAL_DIR` | `./.gosmart-health/mcp` | — | Project-local directory scanned for `*.json` MCP registry files |
| `GOSMART_AGENT_MCP_CONFIG_PATH` | `./mcp_servers.json` | — | Local MCP config JSON merged additively with highest precedence |
| `GOSMART_AGENT_MCP_REQUEST_TIMEOUT_SEC` | `30.0` | — | Timeout (seconds) for MCP discovery and tool execution |
| `GOSMART_AGENT_MCP_MAX_TOOL_ROUNDS` | `6` | — | Maximum Genkit tool-calling rounds per chat turn |
| `GOSMART_AGENT_LOG_LEVEL` | `INFO` | — | `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL` |
| `GOSMART_AGENT_LOG_FORMAT` | `json` | — | Console renderer: `json` or `console` |
| `GOSMART_AGENT_LOG_DIR` | `./logs` | — | Rotating log file output directory |
| `GOSMART_AGENT_LOG_FILE` | `gosmart_agent.log` | — | Base filename for rotating JSON logs |

## Web Workspace & REST Endpoints

- **Web Portal**:
  - Root: <http://127.0.0.1:8087/> (redirects browsers to `/workspace` or `/login`; returns JSON metadata for API clients)
  - GoSmart Account Sign In: <http://127.0.0.1:8087/login>
  - Antigravity Workspace: <http://127.0.0.1:8087/workspace> (alias: `/chat`)
- **REST API & Docs**:
  - OpenAPI / Swagger UI: <http://127.0.0.1:8087/docs>
  - Health: `GET /api/v1/health`
  - Auth: `POST /api/v1/auth/login`, `GET /api/v1/auth/me`
  - MCP Registry: `GET /api/v1/mcp/servers`, `POST /api/v1/mcp/refresh`
  - Chat & Per-User History: `POST /api/v1/chat`, `GET /api/v1/sessions`, `POST /api/v1/sessions`, `GET /api/v1/sessions/{session_id}`, `DELETE /api/v1/sessions/{session_id}`, `DELETE /api/v1/sessions`, `POST /api/v1/messages/{message_id}/feedback`

## CLI Commands

```bash
uv run gosmart-agent serve       # Launch FastAPI server (default)
uv run gosmart-agent check-mcp   # Inspect merged MCP config & probe live servers
uv run gosmart-agent version     # Print package version
```

## Project Layout

```text
gosmart-graphite-agent/
├── pyproject.toml                       # Project metadata, dependencies, Ruff & Pytest config
├── .env.example                         # Sample GOSMART_AGENT_* configuration
├── mcp_servers.example.json             # Example multi-MCP registry
├── start.sh                             # Convenience launcher (Bash)
├── start.ps1                            # Convenience launcher (PowerShell)
├── src/
│   └── gosmart_graphite_agent/          # Importable package (src layout)
│       ├── __init__.py                  # Package metadata & __version__
│       ├── __main__.py                  # CLI (`gosmart-agent serve | check-mcp | version`)
│       ├── main.py                      # FastAPI app factory, lifespan, middleware, mounts
│       ├── core/                        # Settings, structlog, security, auth dependencies
│       ├── db/                          # Neo4j async/sync driver & additive AgentSession DDL
│       ├── actor/                       # Pykka MCPClientActor for background MCP I/O
│       ├── model/                       # Auditable, Auth, Health, MCP Registry, and Chat models
│       ├── service/                     # UserService, MCPRegistryService, SessionService, AgentChatService
│       ├── api/v1/                      # Versioned REST endpoints (/health, /auth, /mcp, /chat, /sessions)
│       └── web/                         # Jinja2 templates, light/dark CSS, Mithril.js + Cytoscape.js UI
├── tests/
│   ├── conftest.py
│   ├── unit/                            # Modular unit tests
│   └── integration/                     # Live Graphite Neo4j integration tests (`test_id` isolated)
└── docs/
    └── zensical/                        # Documentation site source
```

!!! note "Package naming"
    The distribution name is `gosmart-graphite-agent`; the importable Python
    package name is `gosmart_graphite_agent` because Python module names cannot
    contain hyphens.

## Development & Verification

```bash
uv run pytest tests/unit         # run modular unit tests
uv run ruff check .              # lint
uv run ruff format --check .     # format check
```

## Documentation Site

Docs tooling lives in the `docs` dependency group (kept out of runtime deps).
Run from `docs/zensical/`:

```bash
uv run --group docs zensical serve                    # live preview
uv run --group docs zensical build --strict --clean   # production build into ./site/
```

See `docs/zensical/README.md` for site build and deployment details.
