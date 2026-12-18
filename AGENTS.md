# Agent Instructions & Standard Rules

These instructions and rules apply to all AI coding agents working within the `gosmart-graphite-agent` repository.

## 1. Documentation & Usage Updates

If usage changes—including command-line options, `GOSMART_AGENT_*` environment variables, additive MCP registry files (`~/.gosmart-health/mcp/*.json` and local `./mcp_servers.json`), configuration settings, or MCP aggregation capabilities:

- Review the design and reference documents under [`./docs`](./docs) (when present) as well as [`README.md`](./README.md) and [`.env.example`](./.env.example).
- Update and add all relevant details, parameters, descriptions, and examples to keep documentation in sync with codebase behavior.

## 2. Code Quality & Linting Gate

- Do not commit or finalize code that does not pass the Ruff lint and formatting checks.
- Always run and verify:

  ```bash
  uv run ruff check .
  uv run ruff format --check .
  ```

  Ensure all issues are resolved and all checks pass prior to committing or concluding changes.

## 3. Implementations

- Always write an Implementation Plan (`implementation_plan.md` / `ImplementationPlan.md`) usable for copying in GitHub Issues before implementing and wait for approval.
- Avoid making assumptions if you are not certain, suggest alternatives and ask for inputs.
- Test driven design, always write modular tests. Do not rely on previous test states.
- Only delete data that test cases have created so that tests can be run even in production without colliding with existing data; use `test_id` in database properties and add a test session identifier or simply a `"test"` or Test Case Name. We keep the test data after a run is complete and only clear them **before** a test for post-test completion or failure manual inspections and recording.

### Architectural Policies

- **Actor Model**: The system uses the Pykka Actor Model for multi-threaded background work where blocking or long-lived I/O may occur (such as downstream MCP client sessions/discovery/tool invocation, Genkit LLM execution, and synchronous Neo4j driver calls). Always use the Actor pattern where background threads and blocking may occur.
- **Deterministic Idempotency & Shared GoSmart Account Namespace**: Strictly implement record generation idempotency using deterministic UUIDv5 `id` values derived from the shared `gosmart.dicom.graph` namespace (matching `gosmart-graphite`'s GoSmart Account Neo4j database).
- **Auditable Entities & Soft Delete**: Most database entity structures (including `:AgentSession` and `:AgentMessage`) must derive from the `Auditable` class containing essential audit fields (`Action`, `ActedAt`, `ActedBy`, `CreatedAt`, `UpdatedAt`, `ExpiresAt`, `test_id`). User-initiated clearing of chat history uses **auditable soft-delete** (`Action = 'DELETE'`) so administrative actions remain preserved as audit/legal evidence; hard deletion is reserved for explicit out-of-band Cypher support operations.
- **Per-User Data Isolation**: All chat sessions, history views, and history-clear operations must be strictly scoped to the authenticated user (`(:User {id: $user_id})`).
- **Environment Prefix**: Use `GOSMART_AGENT_` as the primary environment variable prefix for this service, with explicit fallback aliases to `GOSMART_GS_DB_*` / `NEO4J_*` and `GOSMART_GS_JWT_SECRET_KEY` for seamless shared GoSmart Account integration.

## 4. Testing

- If testing is looping more than 3 times without converging to a resolution, stop the test, explain what you were trying to resolve, and ask for user inputs.
- Remove test-generated data (i.e., where `test_id` property is defined) **before** the test, not after the test, so that the user can inspect the test post-results.
