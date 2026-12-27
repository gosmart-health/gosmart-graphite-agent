"""Env-driven Genkit LLM orchestrator with multi-MCP tool calling and DisplayBlock synthesis."""

from __future__ import annotations

import inspect
import json
import os
import re
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Dict, List, Optional, Tuple, Union

from genkit import Genkit
from genkit_google_genai import GoogleAI, VertexAI
from genkit_ollama import Ollama

from gosmart_graphite_agent.core.config import Settings, get_settings
from gosmart_graphite_agent.core.logging import get_logger
from gosmart_graphite_agent.model.chat import (
    ChatMessageOut,
    ChatTurnRequest,
    ChatTurnResponse,
    DisplayBlock,
    DisplayMode,
    FrictionSignal,
)
from gosmart_graphite_agent.model.mcp_registry import (
    MCPResultFormat,
    MCPServerStatus,
    MCPToolCallTrace,
    MCPToolDescriptor,
)
from gosmart_graphite_agent.service.mcp_registry_service import MCPRegistryService, mcp_registry_service
from gosmart_graphite_agent.service.session_service import SessionService, session_service

logger = get_logger("gosmart_agent.chat_service")

GenerateReplyFn = Callable[
    [str, str, Sequence[MCPToolDescriptor], Callable[[str, str, Dict[str, Any]], Awaitable[Any]]],
    Union[str, Awaitable[str]],
]


class ChatProviderError(RuntimeError):
    """Raised when the configured Genkit inference provider fails to produce a reply."""


def resolve_inference_model_ref(settings: Settings) -> Tuple[str, str, str]:
    """Return ``(provider, raw_model, genkit_model_ref)`` strictly from environment Settings."""
    provider = (settings.INFERENCE_PROVIDER or "googleai").strip().lower()
    raw_model = (settings.INFERENCE_MODEL or "gemini-3.1-flash-lite").strip()

    if provider == "ollama":
        model_ref = raw_model if raw_model.startswith("ollama/") else f"ollama/{raw_model}"
        return provider, raw_model, model_ref
    if provider in {"googleai", "gemini"}:
        clean = raw_model.removeprefix("googleai/")
        return "googleai", clean, f"googleai/{clean}"
    if provider == "vertexai":
        clean = raw_model.removeprefix("vertexai/")
        return "vertexai", clean, f"vertexai/{clean}"
    raise ChatProviderError(
        f"Unsupported GOSMART_AGENT_INFERENCE_PROVIDER '{provider}'. Supported: googleai, vertexai, ollama."
    )


def _resolve_provider_api_key(provider: str, settings: Settings) -> Optional[str]:
    if provider == "googleai":
        if settings.GOOGLE_AI_API_KEY is not None:
            val = settings.GOOGLE_AI_API_KEY.get_secret_value().strip()
            if val:
                return val
        for env_name in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_GENAI_API_KEY"):
            env_val = os.environ.get(env_name, "").strip()
            if env_val:
                return env_val
        if settings.VERTEX_AI_API_KEY is not None:
            val = settings.VERTEX_AI_API_KEY.get_secret_value().strip()
            if val:
                return val
    elif provider == "vertexai":
        if settings.VERTEX_AI_API_KEY is not None:
            val = settings.VERTEX_AI_API_KEY.get_secret_value().strip()
            if val:
                return val
    return None


def _build_genkit_instance(settings: Settings) -> Tuple[Genkit, str, str, str]:
    provider, raw_model, model_ref = resolve_inference_model_ref(settings)
    api_key = _resolve_provider_api_key(provider, settings)
    if provider == "ollama":
        plugin: Any = Ollama(base_url=settings.INFERENCE_SERVER_URL or None)
    elif provider == "googleai":
        plugin = GoogleAI(api_key=api_key or None)
    elif provider == "vertexai":
        plugin = VertexAI(
            api_key=api_key or None,
            project=settings.VERTEX_AI_PROJECT_ID,
            location=settings.VERTEX_AI_LOCATION,
        )
    else:
        raise ChatProviderError(f"Unsupported inference provider '{provider}'.")
    return Genkit(plugins=[plugin]), provider, raw_model, model_ref


def _preview_payload(payload: Any, max_len: int = 2000) -> str:
    """Format an MCP tool payload for trace preview while preserving Markdown newlines."""
    if isinstance(payload, str):
        text = payload.replace("\r\n", "\n").replace("\r", "\n").strip()
    else:
        try:
            text = json.dumps(payload, indent=2, default=str)
        except Exception:
            text = str(payload)
        text = text.strip()
    return text if len(text) <= max_len else f"{text[: max_len - 1]}…"


_MD_SEP_CELL_RE = re.compile(r"^:?-{3,}:?$")
_MD_HEADING_RE = re.compile(r"^#{1,6}\s+(.+?)\s*#*$")
_MD_BOLD_LABEL_RE = re.compile(r"^\*\*(.+?)\*\*:?$")
_MD_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
_MD_LIST_ITEM_RE = re.compile(r"^\s*(?:[-*+]|\d+\.)\s+\S")
_MD_BLOCKQUOTE_RE = re.compile(r"^\s*>\s+\S")
_MD_LINK_RE = re.compile(r"\[[^\]]+\]\((?:https?:|mailto:|/|#)[^)\s]+\)")
_MD_STRONG_OR_CODE_RE = re.compile(r"(?:\*\*[^*\n]+\*\*|__[^_\n]+__|`[^`\n]+`)")
_MD_WRAPPER_META_KEYS = frozenset({"title", "format", "mime_type", "mimeType"})
_MD_EXPLICIT_KEYS = ("markdown", "md")
_MD_TEXT_KEYS = ("text", "content")


def looks_like_markdown(text: str) -> bool:
    """Return True if ``text`` appears to contain Markdown formatting beyond plain text."""
    if not text or not isinstance(text, str):
        return False
    stripped = text.strip()
    if len(stripped) < 4:
        return False
    if (stripped.startswith("{") and stripped.endswith("}")) or (stripped.startswith("[") and stripped.endswith("]")):
        try:
            json.loads(stripped)
            return False
        except json.JSONDecodeError:
            pass

    if _parse_markdown_tables(stripped):
        return True

    lines = stripped.splitlines()
    list_items = 0
    for line in lines:
        if _MD_HEADING_RE.match(line):
            return True
        if _MD_FENCE_RE.match(line):
            return True
        if _MD_BLOCKQUOTE_RE.match(line):
            return True
        if _MD_LIST_ITEM_RE.match(line):
            list_items += 1
            if list_items >= 2:
                return True

    if _MD_LINK_RE.search(stripped):
        return True

    if _MD_STRONG_OR_CODE_RE.search(stripped) and (len(lines) >= 2 or list_items >= 1):
        return True

    return False


def _extract_markdown_wrapper(payload: Dict[str, Any]) -> Optional[Tuple[Optional[str], str]]:
    """Extract ``(optional_title, markdown_text)`` from wrapper dicts holding Markdown content."""
    if not payload:
        return None
    raw_title = payload.get("title")
    wrapper_title = raw_title.strip() if isinstance(raw_title, str) and raw_title.strip() else None
    keys = set(payload.keys())

    for key in _MD_EXPLICIT_KEYS:
        val = payload.get(key)
        if isinstance(val, str) and val.strip() and keys <= ({key} | _MD_WRAPPER_META_KEYS):
            return wrapper_title, val.replace("\r\n", "\n").replace("\r", "\n").strip()

    for key in _MD_TEXT_KEYS:
        val = payload.get(key)
        if (
            isinstance(val, str)
            and val.strip()
            and keys <= ({key} | _MD_WRAPPER_META_KEYS)
            and looks_like_markdown(val)
        ):
            return wrapper_title, val.replace("\r\n", "\n").replace("\r", "\n").strip()

    return None


def _infer_result_format(payload: Any, explicit_format: Optional[str] = None) -> MCPResultFormat:
    """Resolve trace preview format ('markdown', 'json', or 'plain') for an MCP tool payload."""
    if explicit_format == "markdown":
        return "markdown"
    if isinstance(payload, dict):
        if _extract_markdown_wrapper(payload) is not None:
            return "markdown"
        return "json"
    if isinstance(payload, list):
        return "json"
    if isinstance(payload, str) and looks_like_markdown(payload):
        return "markdown"
    if explicit_format == "json":
        return "json"
    return "plain"


def _split_markdown_table_row(line: str) -> List[str]:
    """Split a GFM Markdown table row into stripped cell strings, honoring escaped pipes."""
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|") and not stripped.endswith(r"\|"):
        stripped = stripped[:-1]
    cells: List[str] = []
    current: List[str] = []
    i = 0
    while i < len(stripped):
        ch = stripped[i]
        if ch == "\\" and i + 1 < len(stripped) and stripped[i + 1] == "|":
            current.append("|")
            i += 2
            continue
        if ch == "|":
            cells.append("".join(current).strip())
            current = []
        else:
            current.append(ch)
        i += 1
    cells.append("".join(current).strip())
    return cells


def _is_markdown_separator_row(line: str, expected_cols: int) -> bool:
    """Return True if ``line`` is a valid GFM table alignment/separator row."""
    if "|" not in line:
        return False
    cells = _split_markdown_table_row(line)
    if len(cells) != expected_cols or expected_cols == 0:
        return False
    return all(bool(_MD_SEP_CELL_RE.match(cell)) for cell in cells)


def _extract_preceding_table_title(lines: Sequence[str], header_idx: int) -> Optional[str]:
    """Look up an immediately preceding Markdown heading or bold label line for a table title."""
    idx = header_idx - 1
    while idx >= 0 and not lines[idx].strip():
        if header_idx - idx > 2:
            return None
        idx -= 1
    if idx < 0:
        return None
    candidate = lines[idx].strip()
    heading_match = _MD_HEADING_RE.match(candidate)
    if heading_match:
        return heading_match.group(1).strip()
    bold_match = _MD_BOLD_LABEL_RE.match(candidate)
    if bold_match:
        return bold_match.group(1).strip()
    return None


def _parse_markdown_tables(text: str) -> List[Tuple[Optional[str], List[str], List[Dict[str, str]]]]:
    """Parse GFM Markdown tables from ``text``, ignoring fenced code blocks."""
    if not text or "|" not in text:
        return []
    lines = text.splitlines()
    tables: List[Tuple[Optional[str], List[str], List[Dict[str, str]]]] = []
    in_fence = False
    fence_marker = ""
    i = 0
    total = len(lines)
    while i < total:
        line = lines[i]
        fence_match = _MD_FENCE_RE.match(line)
        if fence_match:
            marker = fence_match.group(1)
            if not in_fence:
                in_fence = True
                fence_marker = marker[0]
            elif marker[0] == fence_marker:
                in_fence = False
                fence_marker = ""
            i += 1
            continue
        if in_fence:
            i += 1
            continue
        if "|" in line and i + 1 < total:
            columns = _split_markdown_table_row(line)
            if columns and any(columns) and _is_markdown_separator_row(lines[i + 1], len(columns)):
                # Ensure unique non-empty column names while preserving order
                normalized_cols: List[str] = []
                seen_cols: Dict[str, int] = {}
                for col_idx, raw_col in enumerate(columns):
                    base = raw_col or f"Column {col_idx + 1}"
                    count = seen_cols.get(base, 0)
                    seen_cols[base] = count + 1
                    normalized_cols.append(base if count == 0 else f"{base} ({count + 1})")

                rows: List[Dict[str, str]] = []
                j = i + 2
                while j < total:
                    row_line = lines[j]
                    if not row_line.strip() or "|" not in row_line:
                        break
                    if _MD_FENCE_RE.match(row_line):
                        break
                    values = _split_markdown_table_row(row_line)
                    if len(values) < len(normalized_cols):
                        values.extend([""] * (len(normalized_cols) - len(values)))
                    elif len(values) > len(normalized_cols):
                        values = values[: len(normalized_cols)]
                    rows.append(dict(zip(normalized_cols, values)))
                    j += 1

                if rows:
                    title = _extract_preceding_table_title(lines, i)
                    tables.append((title, normalized_cols, rows[:100]))
                i = j
                continue
        i += 1
    return tables


def extract_display_blocks(
    tool_results: Sequence[Tuple[MCPToolCallTrace, Any]],
    reply_text: Optional[str] = None,
) -> List[DisplayBlock]:
    """Convert structured MCP tool outputs (and Markdown tables) into DisplayBlocks for the top canvas."""
    blocks: List[DisplayBlock] = []
    for trace, payload in tool_results:
        if trace.status != "ok" or payload is None:
            continue
        title = f"{trace.server_name} · {trace.tool_name}"

        # 0. Unwrap MCP SDK single-key {"result": ...} envelope
        if isinstance(payload, dict) and set(payload.keys()) == {"result"}:
            payload = payload["result"]
            if payload is None:
                continue

        # 1. Explicit graph payload: {"nodes": [...], "edges": [...]}
        if isinstance(payload, dict) and isinstance(payload.get("nodes"), list):
            raw_nodes = payload.get("nodes") or []
            raw_edges = payload.get("edges") or []
            cy_nodes = [
                n if isinstance(n, dict) and "data" in n else {"data": n} for n in raw_nodes if isinstance(n, dict)
            ]
            cy_edges = [
                e if isinstance(e, dict) and "data" in e else {"data": e} for e in raw_edges if isinstance(e, dict)
            ]
            if cy_nodes:
                blocks.append(DisplayBlock(block_type="graph", title=title, nodes=cy_nodes, edges=cy_edges))
                continue

        # 2. Tabular payload: list of dicts (or dict wrapping a list under common keys)
        rows_candidate: Optional[List[Dict[str, Any]]] = None
        if isinstance(payload, list) and payload and all(isinstance(x, dict) for x in payload):
            rows_candidate = payload
        elif isinstance(payload, dict):
            for key in (
                "items",
                "rows",
                "results",
                "hits",
                "records",
                "servers",
                "studies",
                "series",
                "instances",
                "patients",
                "imaging_studies",
                "diagnostic_reports",
                "observations",
                "conditions",
            ):
                val = payload.get(key)
                if isinstance(val, list) and val and all(isinstance(x, dict) for x in val):
                    rows_candidate = val
                    break

        if rows_candidate is not None:
            columns: List[str] = []
            seen_cols: set[str] = set()
            for row in rows_candidate[:100]:
                for k in row.keys():
                    col = str(k)
                    if col not in seen_cols:
                        seen_cols.add(col)
                        columns.append(col)
            flat_rows = [
                {
                    col: (json.dumps(row[col], default=str) if isinstance(row.get(col), (dict, list)) else row.get(col))
                    for col in columns
                }
                for row in rows_candidate[:100]
            ]
            blocks.append(DisplayBlock(block_type="table", title=title, columns=columns, rows=flat_rows))
            continue

        # 2b. JSON-wrapped Markdown payload: {"markdown": "..."} or {"text": "# Report\n..."}
        if isinstance(payload, dict):
            md_wrapped = _extract_markdown_wrapper(payload)
            if md_wrapped is not None:
                wrapper_title, md_text = md_wrapped
                block_base_title = f"{title} — {wrapper_title}" if wrapper_title else title
                md_tables = _parse_markdown_tables(md_text)
                if md_tables:
                    for idx, (tbl_title, columns, rows) in enumerate(md_tables):
                        if tbl_title:
                            block_title = f"{block_base_title} — {tbl_title}"
                        elif len(md_tables) > 1:
                            block_title = f"{block_base_title} (Table {idx + 1})"
                        else:
                            block_title = block_base_title
                        blocks.append(DisplayBlock(block_type="table", title=block_title, columns=columns, rows=rows))
                else:
                    blocks.append(DisplayBlock(block_type="text", title=block_base_title, text=md_text))
                continue

        # 3. Flat key/value status dictionary -> 2-column summary table
        if isinstance(payload, dict) and payload:
            kv_rows = [
                {
                    "Property": str(k),
                    "Value": json.dumps(v, default=str) if isinstance(v, (dict, list)) else str(v),
                }
                for k, v in payload.items()
            ]
            blocks.append(
                DisplayBlock(
                    block_type="table",
                    title=title,
                    columns=["Property", "Value"],
                    rows=kv_rows,
                )
            )
            continue

        # 4. Plain-text / Markdown returned by an MCP tool
        if isinstance(payload, str):
            md_tables = _parse_markdown_tables(payload)
            if md_tables:
                for idx, (tbl_title, columns, rows) in enumerate(md_tables):
                    if tbl_title:
                        block_title = f"{title} — {tbl_title}"
                    elif len(md_tables) > 1:
                        block_title = f"{title} (Table {idx + 1})"
                    else:
                        block_title = title
                    blocks.append(DisplayBlock(block_type="table", title=block_title, columns=columns, rows=rows))
            elif looks_like_markdown(payload):
                normalized_md = payload.replace("\r\n", "\n").replace("\r", "\n").strip()
                blocks.append(DisplayBlock(block_type="text", title=title, text=normalized_md))

    # 5. Fallback: Markdown table in assistant reply_text when no table block was extracted from tool_results
    if reply_text and not any(b.block_type == "table" for b in blocks):
        md_tables = _parse_markdown_tables(reply_text)
        for idx, (tbl_title, columns, rows) in enumerate(md_tables):
            if tbl_title:
                block_title = tbl_title
            elif len(md_tables) > 1:
                block_title = f"Response Table {idx + 1}"
            else:
                block_title = "Response Table"
            blocks.append(DisplayBlock(block_type="table", title=block_title, columns=columns, rows=rows))

    return blocks


def resolve_display_mode(requested_mode: DisplayMode, blocks: Sequence[DisplayBlock]) -> DisplayMode:
    """Resolve effective display mode when the UI requests 'auto'."""
    if requested_mode != "auto":
        return requested_mode
    block_types = {b.block_type for b in blocks}
    if "graph" in block_types:
        return "split"
    if "table" in block_types:
        return "split"
    return "text"


_CASUAL_GREETINGS = frozenset(
    {
        "hi",
        "hello",
        "hey",
        "thanks",
        "thank you",
        "ok",
        "okay",
        "help",
        "bye",
    }
)


def detect_mcp_friction(
    *,
    message: str,
    available_tools: Sequence[MCPToolDescriptor],
    tool_traces: Sequence[MCPToolCallTrace],
    server_statuses: Sequence[MCPServerStatus],
    max_tool_rounds: int,
    enabled_servers: Optional[Sequence[str]] = None,
) -> List[FrictionSignal]:
    """Identify implicit PHI-safe MCP friction signals to guide MCP interface improvements."""
    signals: List[FrictionSignal] = []

    allow = {s.strip() for s in enabled_servers if s and s.strip()} if enabled_servers is not None else None
    for srv in server_statuses:
        if not srv.enabled:
            continue
        if allow is not None and srv.name not in allow:
            continue
        if srv.status == "UNREACHABLE":
            signals.append(
                FrictionSignal(
                    signal_type="server_unreachable",
                    server_name=srv.name,
                    detail=f"MCP server '{srv.name}' is unreachable ({srv.transport}).",
                )
            )

    call_counts: Dict[Tuple[str, str], int] = {}
    error_counts: Dict[Tuple[str, str], int] = {}
    for trace in tool_traces:
        key = (trace.server_name, trace.tool_name)
        call_counts[key] = call_counts.get(key, 0) + 1
        if trace.status == "error":
            error_counts[key] = error_counts.get(key, 0) + 1
            arg_keys = sorted(trace.arguments.keys()) if isinstance(trace.arguments, dict) else []
            signals.append(
                FrictionSignal(
                    signal_type="tool_error",
                    server_name=trace.server_name,
                    tool_name=trace.tool_name,
                    detail=(
                        f"Tool '{trace.server_name}__{trace.tool_name}' returned an error "
                        f"(arg_keys={arg_keys}, duration_ms={trace.duration_ms})."
                    ),
                )
            )

    for (srv_name, t_name), count in call_counts.items():
        if (count >= 2 and error_counts.get((srv_name, t_name), 0) >= 1) or count >= 3:
            signals.append(
                FrictionSignal(
                    signal_type="repeated_tool_retry",
                    server_name=srv_name,
                    tool_name=t_name,
                    detail=f"Tool '{srv_name}__{t_name}' was retried {count} times in a single turn.",
                )
            )

    if max_tool_rounds > 0 and len(tool_traces) >= max_tool_rounds:
        signals.append(
            FrictionSignal(
                signal_type="max_rounds_reached",
                detail=f"Turn reached or exceeded MCP_MAX_TOOL_ROUNDS ({max_tool_rounds}).",
            )
        )

    norm_msg = " ".join(message.strip().lower().split()).rstrip("!.?")
    if available_tools and not tool_traces and len(norm_msg) > 8 and norm_msg not in _CASUAL_GREETINGS:
        signals.append(
            FrictionSignal(
                signal_type="zero_tool_fallback",
                detail=(
                    f"Answered without invoking any of the {len(available_tools)} connected MCP tools; "
                    "review tool descriptions or missing MCP capabilities."
                ),
            )
        )

    return signals


class AgentChatService:
    """Orchestrates Genkit inference, dynamic MCP tool calling, and per-user session history."""

    SYSTEM_PROMPT = (
        "You are the System Administrator assistant for gosmart.health clinical imaging and information tools "
        "(gosmart-graphite PACS & FHIR graph server, gosmart-dictionary-service, dicom-py-mock-server, "
        "gosmart-dicom-compliance-kit, and de-identification services).\n\n"
        "Operating Rules:\n"
        "1. MCP-First Execution: Most service, diagnostic, configuration, DICOM/FHIR, terminology, compliance, "
        "and de-identification questions are solved by the connected MCP servers. Always attempt to invoke the "
        "relevant connected MCP tool(s) instead of answering from general LLM knowledge.\n"
        "2. Authoritative Attribution: Clearly cite the MCP server and tool name that produced any live data.\n"
        "3. Explicit Gap Reporting: Never fabricate system states, DICOM UIDs, clinical codes, or configuration "
        "settings. If no connected MCP tool covers the request or the required MCP server is unreachable, "
        "explicitly state which MCP server or capability is missing.\n"
        "4. Safe Administration: Before executing destructive or state-changing administrative operations, "
        "summarize the target MCP server, tool, and parameters and ask for confirmation unless the user "
        "explicitly instructed immediate execution.\n"
        "5. Concise Output: Keep responses clear, structured, and actionable for system administrators "
        "and developers.\n"
        "6. Tabular Completeness: When presenting entity listings (e.g., Patients, Studies, Series, Instances, "
        "ImagingStudies, DiagnosticReports, Observations, Conditions, Configurations), prefer dedicated MCP "
        "listing tools (including accession-number lookups via list_imaging_studies / list_imaging_study_*) "
        "over custom Cypher queries. Preserve every column and field returned by the MCP tool—do not silently "
        "omit columns to make a table shorter."
    )

    def __init__(
        self,
        *,
        settings: Optional[Settings] = None,
        mcp_registry: Optional[MCPRegistryService] = None,
        sessions: Optional[SessionService] = None,
        generate_fn: Optional[GenerateReplyFn] = None,
    ) -> None:
        self._settings = settings
        self.mcp_registry = mcp_registry or mcp_registry_service
        self.sessions = sessions or session_service
        self._generate_fn = generate_fn

    @property
    def settings(self) -> Settings:
        return self._settings or get_settings()

    def resolve_system_prompt(self) -> str:
        """Return effective Genkit system prompt honoring GOSMART_AGENT_SYSTEM_PROMPT[_EXTRA]."""
        cfg = self.settings
        base = (cfg.SYSTEM_PROMPT or "").strip() or self.SYSTEM_PROMPT
        extra = (cfg.SYSTEM_PROMPT_EXTRA or "").strip()
        return f"{base}\n\n{extra}" if extra else base

    @staticmethod
    def _build_prompt(
        message: str,
        history: Sequence[ChatMessageOut],
        tools: Sequence[MCPToolDescriptor],
        server_statuses: Sequence[MCPServerStatus] = (),
    ) -> str:
        sections: List[str] = []
        offline_servers = [s.name for s in server_statuses if s.enabled and s.status == "UNREACHABLE"]
        if tools:
            tool_lines = [
                f"- {t.qualified_name} ({t.server_name}/{t.tool_name}): {t.description or 'MCP tool'}" for t in tools
            ]
            sections.append(
                "### Connected MCP Tools (Prefer calling these over general LLM knowledge)\n" + "\n".join(tool_lines)
            )
        else:
            sections.append(
                "### Connected MCP Tools\nNo live MCP servers are currently connected. "
                "Report the missing MCP connectivity clearly instead of guessing live system state."
            )
        if offline_servers:
            sections.append("### Unreachable MCP Servers\n- " + "\n- ".join(offline_servers))

        if history:
            recent = history[-10:]
            transcript = "\n".join(f"{'User' if m.role == 'user' else 'Assistant'}: {m.content}" for m in recent)
            sections.append("### Recent Conversation\n" + transcript)

        sections.append(f"### Current User Request\n{message}")
        return "\n\n".join(sections)

    async def chat(
        self,
        request: ChatTurnRequest,
        *,
        user: Dict[str, Any],
        user_jwt: Optional[str] = None,
        test_id: Optional[str] = None,
    ) -> ChatTurnResponse:
        """Execute a chat turn for ``user``, persisting history and synthesizing DisplayBlocks."""
        user_id = str(user["id"])
        acted_by = f"user:{user.get('primary_email') or user_id}"

        # 1. Resolve or create strictly per-user session
        session_detail = None
        if request.session_id:
            session_detail = await self.sessions.get_session(user_id=user_id, session_id=request.session_id)
        if session_detail is None:
            created = await self.sessions.create_session(
                user_id=user_id,
                title=None,
                mode=request.mode,
                acted_by=acted_by,
                test_id=test_id,
            )
            session_id = created.id
            history: List[ChatMessageOut] = []
        else:
            session_id = session_detail.id
            history = list(session_detail.messages)

        # 2. Persist incoming user turn
        user_msg = await self.sessions.append_message(
            user_id=user_id,
            session_id=session_id,
            role="user",
            content=request.message,
            mode=request.mode,
            acted_by=acted_by,
            test_id=test_id,
        )

        # 3. Collect enabled MCP tools & build traced executor
        snapshot = self.mcp_registry.get_snapshot()
        available_tools = self.mcp_registry.get_available_tools(enabled_servers=request.enabled_servers)
        tool_traces: List[MCPToolCallTrace] = []
        tool_results: List[Tuple[MCPToolCallTrace, Any]] = []
        warnings: List[str] = []

        async def _execute_mcp_tool(server_name: str, tool_name: str, arguments: Dict[str, Any]) -> Any:
            outcome = await self.mcp_registry.call_tool(
                server_name=server_name,
                tool_name=tool_name,
                arguments=arguments,
                user_jwt=user_jwt,
            )
            ok = bool(outcome.get("ok"))
            payload = outcome.get("payload")
            result_format = _infer_result_format(payload, outcome.get("result_format")) if ok else None
            preview_source = payload
            if ok and isinstance(payload, dict):
                wrapped_md = _extract_markdown_wrapper(payload)
                if wrapped_md is not None:
                    preview_source = wrapped_md[1]
            trace = MCPToolCallTrace(
                server_name=server_name,
                tool_name=tool_name,
                qualified_name=f"{server_name}__{tool_name}",
                arguments=arguments,
                status="ok" if ok else "error",
                duration_ms=float(outcome.get("duration_ms") or 0.0),
                result_preview=_preview_payload(preview_source) if ok else None,
                result_format=result_format,
                error=str(outcome.get("error")) if not ok else None,
            )
            tool_traces.append(trace)
            tool_results.append((trace, payload))
            if not ok:
                err_text = trace.error or "MCP tool execution failed"
                warnings.append(f"MCP tool '{server_name} · {tool_name}' failed: {err_text}")
                return {"error": err_text}
            return payload

        # 4. Invoke Genkit LLM (or injectable test generator)
        system_prompt = self.resolve_system_prompt()
        prompt = self._build_prompt(request.message, history, available_tools, snapshot.servers)
        provider, raw_model, model_ref = resolve_inference_model_ref(self.settings)

        if self._generate_fn is not None:
            raw_reply = self._generate_fn(system_prompt, prompt, available_tools, _execute_mcp_tool)
            reply_text = (await raw_reply if inspect.isawaitable(raw_reply) else str(raw_reply)).strip()
        else:
            try:
                ai, provider, raw_model, model_ref = _build_genkit_instance(self.settings)
                registered_tool_names: List[str] = []

                def _make_tool_handler(bound_server: str, bound_tool: str) -> Callable[..., Awaitable[Any]]:
                    async def _tool_handler(args: Optional[Dict[str, Any]] = None) -> Any:
                        clean_args = dict(args) if isinstance(args, dict) else {}
                        return await _execute_mcp_tool(bound_server, bound_tool, clean_args)

                    return _tool_handler

                for tool_desc in available_tools:
                    qname = tool_desc.qualified_name
                    ai.tool(
                        name=qname,
                        description=f"[{tool_desc.server_name}] {tool_desc.description or tool_desc.tool_name}",
                        input_schema=tool_desc.input_schema or {"type": "object", "properties": {}},
                    )(_make_tool_handler(tool_desc.server_name, tool_desc.tool_name))
                    registered_tool_names.append(qname)

                response = await ai.generate(
                    model=model_ref,
                    system=system_prompt,
                    prompt=prompt,
                    tools=registered_tool_names or None,
                    max_turns=self.settings.MCP_MAX_TOOL_ROUNDS if registered_tool_names else None,
                )
                finish_reason = str(getattr(response, "finish_reason", "") or "").lower()
                finish_message = (getattr(response, "finish_message", None) or "").strip()
                if "fail" in finish_reason or "error" in finish_reason:
                    detail = finish_message or f"finish_reason={finish_reason}"
                    raise ChatProviderError(f"LLM inference failed for {provider}/{raw_model}: {detail}")
                reply_text = (getattr(response, "text", None) or "").strip()
                if not reply_text:
                    detail = f" ({finish_message})" if finish_message else ""
                    raise ChatProviderError(f"Inference provider returned an empty response{detail}.")
            except ChatProviderError:
                raise
            except Exception as exc:
                logger.error("agent_chat_inference_failed", provider=provider, model=raw_model, error=str(exc))
                raise ChatProviderError(f"LLM inference failed for {provider}/{raw_model}: {exc}") from exc

        # 5. Synthesize structured visual blocks, detect MCP friction, and persist assistant turn
        blocks = extract_display_blocks(tool_results, reply_text=reply_text)
        effective_mode = resolve_display_mode(request.mode, blocks)
        friction_signals = detect_mcp_friction(
            message=request.message,
            available_tools=available_tools,
            tool_traces=tool_traces,
            server_statuses=snapshot.servers,
            max_tool_rounds=self.settings.MCP_MAX_TOOL_ROUNDS,
            enabled_servers=request.enabled_servers,
        )
        if friction_signals:
            logger.warning(
                "mcp_friction_detected",
                user_id=user_id,
                session_id=session_id,
                provider=provider,
                model=raw_model,
                signal_types=[s.signal_type for s in friction_signals],
                servers=sorted({s.server_name for s in friction_signals if s.server_name}),
                tools=sorted({f"{s.server_name}__{s.tool_name}" for s in friction_signals if s.tool_name}),
                tool_call_count=len(tool_traces),
            )

        assistant_msg = await self.sessions.append_message(
            user_id=user_id,
            session_id=session_id,
            role="assistant",
            content=reply_text,
            mode=effective_mode,
            model=raw_model,
            provider=provider,
            blocks=blocks,
            tool_calls=tool_traces,
            friction_signals=friction_signals,
            acted_by=f"agent:{provider}/{raw_model}",
            test_id=test_id,
        )

        refreshed = await self.sessions.get_session(user_id=user_id, session_id=session_id)
        session_title = refreshed.title if refreshed else "New Session"

        return ChatTurnResponse(
            session_id=session_id,
            session_title=session_title,
            user_message=user_msg,
            assistant_message=assistant_msg,
            reply=reply_text,
            model=raw_model,
            provider=provider,
            mode=effective_mode,
            blocks=blocks,
            tool_calls=tool_traces,
            friction_signals=friction_signals,
            warnings=warnings,
        )


chat_service = AgentChatService()
