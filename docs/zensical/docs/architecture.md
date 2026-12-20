---
title: Architecture
description: Architecture of the Gosmart.Health Graphite Agent — shared GoSmart Account Neo4j auth, Pykka-backed additive MCP aggregation, env-driven Genkit LLM orchestration, auditable soft-delete history, and Antigravity 3-pane workspace UI.
---

# Architecture

`gosmart-graphite-agent` serves as the unified administrative and developer
control plane for the **Gosmart.Health** ecosystem, aggregating MCP servers
behind a single authenticated chat and visual inspection workspace.

## 1. System Overview

```mermaid
flowchart TD
    subgraph UI["Browser Workspace (Zero-Build Jinja2 + Mithril.js + Cytoscape.js)"]
        LOGIN["GoSmart Account Login (/login)"]
        SIDEBAR["Left Rail: Per-User History + MCP & Mode Config"]
        STAGE["Top Response Area: Text / Table / Cytoscape Graph Stage"]
        COMPOSER["Bottom Chat Composer"]
    end

    subgraph Server["gosmart-graphite-agent (FastAPI + uvicorn)"]
        AUTH["Auth Dependency (HttpOnly JWT Cookie / Bearer / X-API-Key)"]
        CHAT["AgentChatService (Env-Driven Genkit LLM + DisplayBlock Synthesis)"]
        SESS["SessionService (Per-User Auditable Soft-Delete)"]
        REG["MCPRegistryService (Additive ~/.gosmart-health/mcp + Local Override)"]
        ACTOR["Pykka MCPClientActor (Background Async I/O Loop)"]
    end

    subgraph Data["Shared GoSmart Account Database (gosmart-graphite Neo4j)"]
        USERS["(:User)-[:HAS_IDENTITY]->(:Identity)-[:USES_AUTHENTICATOR]->(:Authenticator)"]
        HIST["(:User)-[:HAS_AGENT_SESSION]->(:AgentSession)-[:HAS_MESSAGE]->(:AgentMessage)"]
    end

    subgraph Downstream["Aggregated GoSmart.Health MCP Ecosystem"]
        GRAPHITE["gosmart-graphite PACS (/mcp)"]
        DS["gosmart-dictionary-service (/mcp)"]
        MOCK["dicom-py-mock-server (/sse)"]
        DEID["Compliance Kit & De-ID Services (HTTP / STDIO)"]
    end

    LOGIN --> AUTH
    SIDEBAR & STAGE & COMPOSER <--> AUTH
    AUTH --> CHAT & SESS & REG
    AUTH <--> USERS
    SESS <--> HIST
    CHAT --> SESS & REG
    REG --> ACTOR
    ACTOR <--> GRAPHITE & DS & MOCK & DEID
```

## 2. Core Architectural Policies

### 2.1 Shared GoSmart Account Identity (`gosmart.dicom.graph`)

- Connects directly to `gosmart-graphite`'s Neo4j user graph using the exact
  same deterministic UUIDv5 namespace (`gosmart.dicom.graph`) and schema
  (`:User`, `:Identity`, `:Authenticator`, `:Group`, `MEMBER_OF`).
- Supports signing in by **username or email** with Argon2id verification and
  optional JWT pass-through (`forward_user_jwt: true`) to downstream Graphite
  MCP endpoints when `JWT_SECRET_KEY` is shared.
- Startup admin bootstrapping is strictly opt-in
  (`GOSMART_AGENT_BOOTSTRAP_ADMIN=false` by default) so the agent never
  unexpectedly mutates production GoSmart Account records.

### 2.2 Additive Multi-MCP Discovery & Pykka Actor Isolation

Downstream MCP server configurations are loaded additively in order of
increasing precedence:

1. `~/.gosmart-health/mcp/*.json` (`home` scope, sorted lexicographically)
2. `./.gosmart-health/mcp/*.json` (`local` scope, sorted lexicographically)
3. `./mcp_servers.json` (`local` scope, explicit `GOSMART_AGENT_MCP_CONFIG_PATH`)

Non-overlapping server definitions from all files are retained, while local
definitions override home-directory definitions on matching server keys. All
network (`streamable-http`, `sse`) and subprocess (`stdio`) MCP handshakes and
tool calls execute inside a dedicated Pykka `ThreadingActor`
(`MCPClientActor`) so FastAPI request handlers remain non-blocking.

### 2.3 Env-Driven Genkit Model Switching & MCP-First Instructions

Inference provider and model selection are controlled purely by environment
variables (`GOSMART_AGENT_INFERENCE_PROVIDER`,
`GOSMART_AGENT_INFERENCE_MODEL`, `GOSMART_AGENT_INFERENCE_SERVER_URL`), allowing
instant transitions between development models (e.g.,
`googleai/gemini-3.1-flash-lite`) and production clinical models (e.g.,
`medgemma2` via `ollama` or `vertexai`) without code changes.

The default Genkit system instruction is explicitly **MCP-first** — directing
the assistant to act as the System Administrator assistant for gosmart.health
clinical imaging and information tools and to prefer invoking connected MCP
servers over answering from general LLM knowledge (customizable via
`GOSMART_AGENT_SYSTEM_PROMPT` / `GOSMART_AGENT_SYSTEM_PROMPT_EXTRA`).

### 2.4 MCP Friction Detection & Auditable Feedback (`:AgentFeedback`)

To continuously improve downstream MCP tool schemas and coverage without leaking
patient PHI:

- **Automatic Friction Signals**: Each turn automatically detects `tool_error`,
  `zero_tool_fallback`, `repeated_tool_retry`, `max_rounds_reached`, and
  `server_unreachable`, persisting them on `:AgentMessage` and logging a
  PHI-safe `mcp_friction_detected` `structlog` event (recording server/tool
  names and argument keys only).
- **Explicit Operator Feedback**: Assistant messages expose **Helpful / Flag MCP
  Issue** controls (`POST /api/v1/messages/{message_id}/feedback`) persisted as
  auditable `(:AgentMessage)-[:HAS_FEEDBACK]->(:AgentFeedback)` nodes in Neo4j.

### 2.4 Per-User Auditable Soft-Delete Chat History

- Every `:AgentSession` and `:AgentMessage` derives from `AuditableNode` and is
  strictly scoped to `(:User {id: $user_id})`.
- User-initiated single-session removal and **Clear All History** perform an
  **auditable soft-delete** (`Action = 'DELETE'`, `ActedAt`, `ActedBy`,
  `UpdatedAt`). Cleared conversations disappear immediately from the UI while
  preserving administrative actions as audit/legal evidence; permanent purging
  is reserved for out-of-band Cypher support operations.
- In `GOSMART_AGENT_DEV_MODE=true`, an equivalent in-memory store provides a
  seamless fallback when Neo4j is offline.

### 2.5 Mode-Aware Top Response Stage & Safe Markdown Rendering

Tool outputs returned by downstream MCP servers are automatically inspected by
`extract_display_blocks()` to synthesize structured `DisplayBlock` payloads
(`graph` for node/edge topologies rendered via Cytoscape.js, `table` for lists
of records, status dictionaries, or GFM Markdown tables, `text` for non-table
and JSON-wrapped Markdown reports exposed as clickable chips without forcing
split view, and `json` for formatted JSON payloads).

Assistant messages, expanded Markdown tool-call traces (`result_format:
"markdown"` with newline-preserving previews up to 2,000 characters), and
`text` stage blocks are rendered client-side with vendored `marked.js`
(`v15.0.12`) and strictly sanitized with vendored `DOMPurify` (`v3.2.6`)
before DOM insertion, keeping user prompts as escaped plain text.
