# GoSmart.Health Graphite Agent (`gosmart-graphite-agent`)

`gosmart-graphite-agent` is a `uv`-managed FastAPI web application and unified developer/administrator chat workspace that aggregates Model Context Protocol (MCP) capabilities across the GoSmart.Health ecosystem (`gosmart-graphite` PACS, `gosmart-dictionary-service`, `dicom-py-mock-server`, `gosmart-dicom-compliance-kit`, and de-identification services).

## Key Capabilities

- **GoSmart Account Authentication**: Authenticates against the shared `gosmart-graphite` Neo4j database (`:User -> :Identity -> :Authenticator` and `:User -> :Authenticator`) using username or email, Argon2id password verification, CSRF-protected login form, and HttpOnly JWT session cookies (plus Bearer JWT and `X-API-Key` support). Uses the shared `gosmart.dicom.graph` deterministic UUIDv5 namespace.
- **Env-Driven Genkit LLM Orchestration**: Powered by Genkit (`googleai`, `vertexai`, `ollama`). Configure `GOSMART_AGENT_INFERENCE_PROVIDER` and `GOSMART_AGENT_INFERENCE_MODEL` via environment variables (e.g., `gemini-3.1-flash-lite` in development, `medgemma2` in production).
- **Additive Multi-MCP Client Registry (Pykka Actor-Backed)**:
  - Discovers all `*.json` files under `~/.gosmart-health/mcp/` (sorted lexicographically).
  - Additively merges local `./.gosmart-health/mcp/*.json` and `./mcp_servers.json` (or `GOSMART_AGENT_MCP_CONFIG_PATH`), with **local entries taking precedence** on duplicate server keys while preserving non-overlapping servers from both scopes.
  - Supports `streamable-http`, `sse`, and `stdio` MCP transports, `${ENV_VAR}` interpolation in headers/env, and optional user JWT pass-through.
- **Per-User Auditable Chat History**:
  - Persists per-user sessions (`(:User)-[:HAS_AGENT_SESSION]->(:AgentSession)-[:HAS_MESSAGE]->(:AgentMessage)`) in Neo4j using `AuditableNode` / `AuditableRelation` (with an in-memory fallback in `DEV_MODE` when Neo4j is offline).
  - Users can create, switch, delete individual sessions, or clear all their history. Clearing performs an **auditable soft-delete** (`Action = 'DELETE'`) to preserve legal/audit evidence while de-cluttering the UI.
- **Antigravity-Style 3-Pane Workspace UI**:
  - **Left Sidebar**: Per-user conversation history (with clear controls) and Configuration panel (active LLM badge, display mode selector, connected MCP server status & tool toggles, user profile, theme toggle, logout).
  - **Top Response Area**: Mode-aware canvas supporting safely rendered GFM Markdown (via vendored `marked.js` v15.0.12 + `DOMPurify` v3.2.6), Markdown-aware MCP tool-call traces, structured data tables, formatted JSON blocks, and interactive Cytoscape.js graph displays.
  - **Bottom Chat Composer**: Docked prompt bar with quick-action chips and live send/clear controls.

## Quick Start

```bash
# 1. Install dependencies with uv
uv sync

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

Then open `http://127.0.0.1:8087/login` and sign in using a `gosmart-graphite` account (username or email + password).

## Environment Variables (`GOSMART_AGENT_*`)

See [`.env.example`](./.env.example) for the complete reference. Key variables:

| Variable | Default | Fallback Aliases | Description |
|---|---|---|---|
| `GOSMART_AGENT_HOST` | `0.0.0.0` | — | HTTP bind address |
| `GOSMART_AGENT_PORT` | `8087` | — | HTTP port (avoids Graphite `8086`) |
| `GOSMART_AGENT_DEV_MODE` | `false` | — | Allows startup & in-memory sessions when Neo4j is offline |
| `GOSMART_AGENT_DB_CONNECTION_URI` | `bolt://localhost:7687` | `GOSMART_GS_DB_CONNECTION_URI`, `NEO4J_URI` | Shared GoSmart Account Neo4j URI |
| `GOSMART_AGENT_DB_USER` | `neo4j` | `GOSMART_GS_DB_USER`, `NEO4J_USERNAME` | Neo4j username |
| `GOSMART_AGENT_DB_PASSWORD` | `""` | `GOSMART_GS_DB_PASSWORD`, `NEO4J_PASSWORD` | Neo4j password |
| `GOSMART_AGENT_DB_DATABASE` | `neo4j` | `GOSMART_GS_DB_DATABASE`, `NEO4J_DATABASE` | Neo4j database name |
| `GOSMART_AGENT_JWT_SECRET_KEY` | dev key | `GOSMART_GS_JWT_SECRET_KEY` | JWT signing key (share with Graphite for JWT pass-through) |
| `GOSMART_AGENT_INFERENCE_PROVIDER` | `googleai` | — | Genkit provider: `googleai`, `vertexai`, or `ollama` |
| `GOSMART_AGENT_INFERENCE_MODEL` | `gemini-3.1-flash-lite` | — | Model name (e.g., `gemini-3.1-flash-lite` dev, `medgemma2` prod) |
| `GOSMART_AGENT_INFERENCE_SERVER_URL` | `http://localhost:11434` | — | Base URL for Ollama / custom model endpoints |
| `GOSMART_AGENT_SYSTEM_PROMPT` | *(MCP-first default)* | — | Optional full override for the default MCP-first SysAdmin Genkit system instruction |
| `GOSMART_AGENT_SYSTEM_PROMPT_EXTRA` | *(unset)* | — | Optional extra guidance appended to the default system prompt |
| `GOSMART_AGENT_GOOGLE_AI_API_KEY` | `None` | `GEMINI_API_KEY`, `GOOGLE_API_KEY`, `GOOGLE_GENAI_API_KEY` | Google AI Studio API key |
| `GOSMART_AGENT_VERTEX_AI_API_KEY` | `None` | `GOSMART_GS_VERTEX_AI_API_KEY` | Vertex AI API key |
| `GOSMART_AGENT_MCP_HOME_DIR` | `~/.gosmart-health/mcp` | — | Global user directory scanned for `*.json` MCP server files |
| `GOSMART_AGENT_MCP_CONFIG_PATH` | `./mcp_servers.json` | — | Local MCP config file merged additively with highest precedence |

## CLI Commands

```bash
uv run gosmart-agent serve       # Launch FastAPI server (default)
uv run gosmart-agent check-mcp   # Inspect merged MCP config & test connectivity
uv run gosmart-agent version     # Print version info
```

## Development & Verification

```bash
uv run pytest tests/unit
uv run ruff check .
uv run ruff format --check .
```

## Docker

Docker build files, Compose configuration, and multi-arch release scripts live in [`./docker/`](./docker/README.md):

```bash
# Build for your local architecture
./docker/release.sh --load

# Run with Docker Compose
docker compose -f docker/docker-compose.yaml up --build
```

## Documentation Site

Product documentation is built with [Zensical](https://zensical.org/) under [`docs/zensical/`](./docs/zensical/README.md):

```bash
uv sync --group docs
cd docs/zensical
uv run --group docs zensical serve                    # live preview at http://127.0.0.1:8000
uv run --group docs zensical build --strict --clean   # static build into docs/zensical/site/
```
