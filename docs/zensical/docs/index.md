---
title: Home
description: Gosmart.Health Graphite Agent — unified FastAPI MCP chat workspace backed by Genkit, shared GoSmart Account Neo4j authentication, and an Antigravity-inspired 3-pane developer UI.
---

# Gosmart.Health Graphite Agent

`gosmart-graphite-agent` is a `uv`-managed FastAPI web application and unified
developer/administrator chat workspace that aggregates **Model Context Protocol
(MCP)** capabilities across the Gosmart.Health ecosystem — including
`gosmart-graphite` PACS, `gosmart-dictionary-service`, `dicom-py-mock-server`,
`gosmart-dicom-compliance-kit`, and de-identification services.

## Why

- **Single administrative & developer console** — inspect, configure, and operate
  every GoSmart.Health service through one conversational workspace.
- **Shared GoSmart Account identity** — authenticates directly against
  `gosmart-graphite`'s Neo4j user graph (`User -> Identity -> Authenticator`)
  using the shared `gosmart.dicom.graph` deterministic UUIDv5 namespace.
- **Additive multi-MCP aggregation** — discovers downstream MCP servers from
  `~/.gosmart-health/mcp/*.json` and merges local overrides (`./mcp_servers.json`)
  with local precedence over `streamable-http`, `sse`, and `stdio`.
- **Auditable per-user history** — persists each user's sessions in Neo4j as
  `AuditableNode`s with soft-delete (`Action = 'DELETE'`) for legal/compliance
  traceability.
- **Mode-aware Antigravity UI** — pairs a left History & Configuration rail and
  bottom chat composer with a dynamic top response stage capable of punching in
  narrative text, filterable tables, and interactive **Cytoscape.js** graphs.

## Stack

| Concern     | Module                                                                                             |
| ----------- | -------------------------------------------------------------------------------------------------- |
| API & Web   | [FastAPI](https://fastapi.tiangolo.com/) + `uvicorn[standard]` + `jinja2`                          |
| Workspace   | Zero-build **Mithril.js** + **Cytoscape.js** + light/dark CSS                                      |
| Auth        | `argon2-cffi`, `pyjwt`, CSRF double-submit cookies, shared `gosmart-graphite` Neo4j account schema |
| Config      | [`pydantic-settings`](https://docs.pydantic.dev/latest/concepts/pydantic_settings/) (`GOSMART_AGENT_*`) |
| Logging     | [`structlog`](https://www.structlog.org/) + 7-day rotating JSON file logs                          |
| LLM Engine  | [Genkit](https://python.api.genkit.dev/) (`genkit-google-genai`, `genkit-ollama`)                  |
| MCP Client  | `mcp` Python SDK (`streamable-http`, `sse`, `stdio`) via [`pykka`](https://pykka.readthedocs.io/)  |
| Graph Store | [Neo4j Python driver](https://neo4j.com/docs/python-manual/current/)                               |
| Docs Site   | [Zensical](https://zensical.org/) (`docs` dependency group)                                        |

## Next

See [Getting Started](getting-started/index.md) to install, configure, and run
the workspace locally, or read [Architecture](architecture.md) for the full
system design.
