/* GoSmart Graphite Agent — Antigravity-Style 3-Pane Workspace (Mithril.js + Cytoscape.js) */
(function () {
  "use strict";

  var m = window.m;
  var cytoscape = window.cytoscape;

  var MODES = [
    { id: "auto", label: "Auto" },
    { id: "text", label: "Text" },
    { id: "table", label: "Table" },
    { id: "graph", label: "Graph" },
    { id: "split", label: "Split" }
  ];

  var FEEDBACK_CATEGORIES = [
    { id: "missing_mcp_tool", label: "Missing MCP tool" },
    { id: "wrong_tool_selected", label: "Wrong tool chosen" },
    { id: "tool_error_bad_args", label: "Tool error / bad args" },
    { id: "ignored_mcp", label: "Ignored MCP (LLM guessed)" },
    { id: "slow_or_timeout", label: "Slow / timed out" },
    { id: "other", label: "Other issue" }
  ];

  var STARTER_PROMPTS = [
    "Check health across connected GoSmart MCP servers",
    "List available tools on gosmart-graphite and gosmart-dictionary",
    "Inspect current DICOM configuration and storage status",
    "Summarize connected MCP servers and endpoints"
  ];

  function loadBootstrap() {
    var el = document.getElementById("ag-bootstrap-data");
    if (!el) return {};
    try {
      return JSON.parse(el.textContent || "{}");
    } catch (_e) {
      return {};
    }
  }

  var boot = loadBootstrap();

  var state = {
    apiBase: boot.apiBase || "/api/v1",
    user: boot.user || { displayName: "User", email: "", roles: ["USER"] },
    inference: boot.inference || { provider: "googleai", model: "gemini-3.1-flash-lite" },
    sidebarCollapsed: false,
    sidebarTab: "history", // "history" | "config"
    displayMode: "auto",   // "auto" | "text" | "table" | "graph" | "split"
    sessions: Array.isArray(boot.sessions) ? boot.sessions : [],
    activeSession: boot.activeSession || null,
    mcp: boot.mcp || { servers: [], loaded_files: [], total_tools: 0 },
    selectedServers: {},
    activeBlock: null,
    graphLayout: "cose",
    selectedGraphItem: null,
    tableFilter: "",
    draft: "",
    sending: false,
    refreshingMcp: false,
    feedbackOpenFor: null,
    feedbackCategory: "missing_mcp_tool",
    feedbackNote: "",
    feedbackSaved: {},
    error: null,
    warnings: [],
    statusText: "",
    scrollToBottomPending: false
  };

  function flushScrollToBottom(vnode) {
    if (!state.scrollToBottomPending || !vnode || !vnode.dom) return;
    state.scrollToBottomPending = false;
    var el = vnode.dom;
    window.requestAnimationFrame(function () {
      el.scrollTop = el.scrollHeight;
    });
  }

  function syncServerSelection() {
    var next = {};
    (state.mcp.servers || []).forEach(function (srv) {
      if (Object.prototype.hasOwnProperty.call(state.selectedServers, srv.name)) {
        next[srv.name] = state.selectedServers[srv.name];
      } else {
        next[srv.name] = Boolean(srv.enabled);
      }
    });
    state.selectedServers = next;
  }

  function pickPreferredVisualBlock(blocks) {
    if (!Array.isArray(blocks)) return null;
    for (var i = 0; i < blocks.length; i++) {
      if (blocks[i].block_type === "graph" || blocks[i].block_type === "table") {
        return blocks[i];
      }
    }
    return null;
  }

  function pickLatestVisualBlock(session) {
    if (!session || !Array.isArray(session.messages)) return null;
    for (var i = session.messages.length - 1; i >= 0; i--) {
      var found = pickPreferredVisualBlock(session.messages[i].blocks);
      if (found) return found;
    }
    return null;
  }

  var ALLOWED_MD_TAGS = [
    "h1", "h2", "h3", "h4", "h5", "h6",
    "p", "br", "hr",
    "ul", "ol", "li",
    "blockquote", "pre", "code",
    "strong", "b", "em", "i", "del", "s", "sub", "sup",
    "a",
    "table", "thead", "tbody", "tfoot", "tr", "th", "td",
    "div", "span"
  ];
  var ALLOWED_MD_ATTR = ["href", "title", "class", "start", "align", "target", "rel"];
  var SAFE_URI_RE = /^(?:(?:https?|mailto):|\/|#)/i;
  var purifierHookInstalled = false;

  function ensurePurifierHook() {
    var dp = window.DOMPurify;
    if (purifierHookInstalled || !dp || typeof dp.addHook !== "function") return;
    dp.addHook("afterSanitizeAttributes", function (node) {
      if (node.tagName === "A") {
        var href = node.getAttribute("href") || "";
        if (!SAFE_URI_RE.test(href.trim())) {
          node.removeAttribute("href");
        } else if (/^https?:/i.test(href.trim())) {
          node.setAttribute("target", "_blank");
          node.setAttribute("rel", "noopener noreferrer");
        }
      }
    });
    purifierHookInstalled = true;
  }

  function looksLikeMarkdown(text) {
    if (!text || typeof text !== "string") return false;
    var trimmed = text.trim();
    if (trimmed.length < 4) return false;
    if ((trimmed[0] === "{" && trimmed[trimmed.length - 1] === "}") ||
        (trimmed[0] === "[" && trimmed[trimmed.length - 1] === "]")) {
      try {
        JSON.parse(trimmed);
        return false;
      } catch (_e) {}
    }
    if (/^#{1,6}\s+\S/m.test(trimmed)) return true;
    if (/^\s*(?:`{3,}|~{3,})/m.test(trimmed)) return true;
    if (/^\s*>\s+\S/m.test(trimmed)) return true;
    if (/\|[^\n]+\|\s*\n\s*\|?\s*:?-{3,}:?\s*\|/m.test(trimmed)) return true;
    if (/\[[^\]]+\]\((?:https?:|mailto:|\/|#)/i.test(trimmed)) return true;
    var listMatches = trimmed.match(/^\s*(?:[-*+]|\d+\.)\s+\S/gm);
    if (listMatches && listMatches.length >= 2) return true;
    if (/(?:\*\*[^*\n]+\*\*|__[^_\n]+__|`[^`\n]+`)/.test(trimmed) && (trimmed.indexOf("\n") !== -1 || (listMatches && listMatches.length >= 1))) {
      return true;
    }
    return false;
  }

  function renderMarkdown(rawText) {
    var source = rawText != null ? String(rawText) : "";
    var markedLib = window.marked;
    var dp = window.DOMPurify;
    if (!markedLib || !dp || typeof dp.sanitize !== "function") {
      return m("div.ag-markdown.ag-markdown-fallback", source);
    }
    ensurePurifierHook();
    var parseFn = typeof markedLib.parse === "function" ? markedLib.parse : markedLib;
    var rawHtml = parseFn(source, { gfm: true, breaks: true });
    var safeHtml = dp.sanitize(rawHtml, {
      ALLOWED_TAGS: ALLOWED_MD_TAGS,
      ALLOWED_ATTR: ALLOWED_MD_ATTR,
      ALLOWED_URI_REGEXP: SAFE_URI_RE
    });
    return m("div.ag-markdown", m.trust(safeHtml));
  }

  function formatJsonPayload(payload) {
    if (typeof payload === "string") return payload;
    try {
      return JSON.stringify(payload != null ? payload : {}, null, 2);
    } catch (_e) {
      return String(payload);
    }
  }

  function pickLatestBlockOfType(session, blockType) {
    if (!session || !Array.isArray(session.messages)) return null;
    for (var i = session.messages.length - 1; i >= 0; i--) {
      var blocks = session.messages[i].blocks || [];
      for (var j = 0; j < blocks.length; j++) {
        if (blocks[j].block_type === blockType) {
          return blocks[j];
        }
      }
    }
    return null;
  }

  syncServerSelection();
  state.activeBlock = pickLatestVisualBlock(state.activeSession);

  function apiFetch(path, options) {
    var opts = Object.assign({ credentials: "same-origin", headers: {} }, options || {});
    if (opts.body && typeof opts.body === "string") {
      opts.headers["Content-Type"] = "application/json";
    }
    return window.fetch(state.apiBase + path, opts).then(function (resp) {
      if (resp.status === 401) {
        window.location.href = "/login?next=/workspace";
        return Promise.reject(new Error("Session expired"));
      }
      return resp.text().then(function (rawText) {
        var data = {};
        if (rawText) {
          try {
            data = JSON.parse(rawText);
          } catch (_e) {
            data = {};
          }
        }
        if (!resp.ok) {
          var detail = data && data.detail;
          var message = "";
          if (typeof detail === "string" && detail.trim()) {
            message = detail.trim();
          } else if (Array.isArray(detail) && detail.length > 0) {
            message = detail.map(function (item) {
              if (typeof item === "string") return item;
              if (item && item.msg) return item.msg;
              try { return JSON.stringify(item); } catch (_e) { return String(item); }
            }).join("; ");
          } else if (detail && typeof detail === "object") {
            try { message = JSON.stringify(detail); } catch (_e) { message = String(detail); }
          } else if (rawText && rawText.trim()) {
            message = rawText.trim().slice(0, 400);
          }
          throw new Error(message || ("Request failed (" + resp.status + ")"));
        }
        return data;
      });
    });
  }

  function refreshSessions() {
    return apiFetch("/sessions").then(function (list) {
      state.sessions = Array.isArray(list) ? list : [];
      m.redraw();
    });
  }

  function selectSession(sessionId) {
    state.error = null;
    state.warnings = [];
    return apiFetch("/sessions/" + encodeURIComponent(sessionId)).then(function (detail) {
      state.activeSession = detail;
      state.activeBlock = pickLatestVisualBlock(detail);
      state.selectedGraphItem = null;
      m.redraw();
    }).catch(function (err) {
      state.error = err.message;
      m.redraw();
    });
  }

  function createNewSession() {
    state.error = null;
    return apiFetch("/sessions", {
      method: "POST",
      body: JSON.stringify({ mode: state.displayMode })
    }).then(function (created) {
      state.activeSession = Object.assign({ messages: [] }, created);
      state.activeBlock = null;
      state.selectedGraphItem = null;
      return refreshSessions();
    }).catch(function (err) {
      state.error = err.message;
      m.redraw();
    });
  }

  function softDeleteSession(sessionId, ev) {
    if (ev) ev.stopPropagation();
    state.error = null;
    return apiFetch("/sessions/" + encodeURIComponent(sessionId), {
      method: "DELETE"
    }).then(function () {
      if (state.activeSession && state.activeSession.id === sessionId) {
        state.activeSession = null;
        state.activeBlock = null;
      }
      return refreshSessions();
    }).catch(function (err) {
      state.error = err.message;
      m.redraw();
    });
  }

  function openClearHistoryDialog() {
    var dlg = document.getElementById("ag-clear-dialog");
    if (!dlg || typeof dlg.showModal !== "function") {
      if (window.confirm("Clear all of your active conversation history? (Auditable soft-delete)")) {
        clearAllHistory();
      }
      return;
    }
    dlg.returnValue = "cancel";
    dlg.onclose = function () {
      if (dlg.returnValue === "confirm") {
        clearAllHistory();
      }
    };
    dlg.showModal();
  }

  function clearAllHistory() {
    state.error = null;
    return apiFetch("/sessions", { method: "DELETE" }).then(function (res) {
      state.activeSession = null;
      state.activeBlock = null;
      state.sessions = [];
      state.statusText = "Cleared " + (res.cleared_sessions || 0) + " session(s) (auditable soft-delete).";
      m.redraw();
    }).catch(function (err) {
      state.error = err.message;
      m.redraw();
    });
  }

  function refreshMcpServers() {
    state.refreshingMcp = true;
    state.error = null;
    m.redraw();
    return apiFetch("/mcp/refresh", { method: "POST" }).then(function (snapshot) {
      state.mcp = snapshot;
      syncServerSelection();
      state.statusText = "MCP refreshed (" + (snapshot.total_tools || 0) + " tools discovered).";
    }).catch(function (err) {
      state.error = err.message;
    }).finally(function () {
      state.refreshingMcp = false;
      m.redraw();
    });
  }

  function getEnabledServerList() {
    var names = [];
    Object.keys(state.selectedServers).forEach(function (name) {
      if (state.selectedServers[name]) names.push(name);
    });
    return names;
  }

  function sendMessage(explicitPrompt) {
    var text = (typeof explicitPrompt === "string" ? explicitPrompt : state.draft || "").trim();
    if (!text || state.sending) return;

    state.sending = true;
    state.error = null;
    state.warnings = [];
    state.statusText = "Running Genkit (" + state.inference.provider + "/" + state.inference.model + ")...";
    state.draft = "";
    m.redraw();

    var payload = {
      message: text,
      session_id: state.activeSession ? state.activeSession.id : null,
      mode: state.displayMode,
      enabled_servers: getEnabledServerList()
    };

    return apiFetch("/chat", {
      method: "POST",
      body: JSON.stringify(payload)
    }).then(function (resp) {
      if (!state.activeSession || state.activeSession.id !== resp.session_id) {
        state.activeSession = {
          id: resp.session_id,
          title: resp.session_title,
          mode: resp.mode,
          messages: []
        };
      }
      state.activeSession.title = resp.session_title;
      state.activeSession.messages.push(resp.user_message);
      state.activeSession.messages.push(resp.assistant_message);

      var preferredVisual = pickPreferredVisualBlock(resp.blocks);
      if (preferredVisual) {
        state.activeBlock = preferredVisual;
      }
      state.warnings = Array.isArray(resp.warnings) ? resp.warnings.filter(Boolean) : [];
      state.statusText = "Responded via " + resp.provider + "/" + resp.model;
      state.scrollToBottomPending = true;
      return refreshSessions();
    }).catch(function (err) {
      state.error = err.message;
      state.statusText = "";
    }).finally(function () {
      state.sending = false;
      m.redraw();
    });
  }

  function submitFeedback(messageId, rating, category, note) {
    state.error = null;
    return apiFetch("/messages/" + encodeURIComponent(messageId) + "/feedback", {
      method: "POST",
      body: JSON.stringify({
        rating: rating,
        category: category || (rating === "up" ? "helpful" : "other"),
        note: note || null
      })
    }).then(function (saved) {
      state.feedbackSaved[messageId] = saved;
      if (state.feedbackOpenFor === messageId) {
        state.feedbackOpenFor = null;
        state.feedbackNote = "";
      }
      state.statusText = rating === "up" ? "Marked response as helpful." : "MCP feedback logged (" + saved.category + ").";
      m.redraw();
    }).catch(function (err) {
      state.error = err.message;
      m.redraw();
    });
  }

  function toggleTheme() {
    var root = document.documentElement;
    var current = root.getAttribute("data-theme");
    var isDark = current === "dark" || (!current && window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches);
    var next = isDark ? "light" : "dark";
    root.setAttribute("data-theme", next);
    try { window.localStorage.setItem("gosmart_agent_theme", next); } catch (_e) {}
  }

  function buildDemoEcosystemGraph() {
    var nodes = [
      { data: { id: "agent", label: "GoSmart Agent", type: "Agent" } }
    ];
    var edges = [];
    (state.mcp.servers || []).forEach(function (srv) {
      nodes.push({
        data: {
          id: "srv_" + srv.name,
          label: srv.name + " (" + srv.tool_count + ")",
          type: srv.status === "CONNECTED" ? "ConnectedMCP" : "OfflineMCP",
          endpoint: srv.endpoint,
          status: srv.status
        }
      });
      edges.push({
        data: {
          id: "e_" + srv.name,
          source: "agent",
          target: "srv_" + srv.name,
          label: srv.transport
        }
      });
    });
    return { block_type: "graph", title: "MCP Ecosystem Topology", nodes: nodes, edges: edges };
  }

  var GraphCanvas = {
    cy: null,
    lastSig: "",
    renderGraph: function (vnode) {
      if (!cytoscape) return;
      var block = vnode.attrs.block;
      var layoutName = vnode.attrs.layout || "cose";
      var sig = JSON.stringify({ n: block.nodes, e: block.edges, l: layoutName });
      if (this.cy && this.lastSig === sig) return;
      this.lastSig = sig;
      if (this.cy) {
        this.cy.destroy();
        this.cy = null;
      }
      var elements = (block.nodes || []).concat(block.edges || []);
      this.cy = cytoscape({
        container: vnode.dom,
        elements: elements,
        style: [
          {
            selector: "node",
            style: {
              "label": "data(label)",
              "background-color": "#0f62fe",
              "color": "#ffffff",
              "text-valign": "center",
              "text-halign": "center",
              "font-size": "11px",
              "width": "label",
              "padding": "10px",
              "shape": "round-rectangle"
            }
          },
          {
            selector: "node[type = 'ConnectedMCP']",
            style: { "background-color": "#16a34a" }
          },
          {
            selector: "node[type = 'OfflineMCP']",
            style: { "background-color": "#64748b" }
          },
          {
            selector: "edge",
            style: {
              "width": 2,
              "line-color": "#94a3b8",
              "target-arrow-color": "#94a3b8",
              "target-arrow-shape": "triangle",
              "curve-style": "bezier",
              "label": "data(label)",
              "font-size": "10px",
              "color": "#64748b",
              "text-background-color": "#ffffff",
              "text-background-opacity": 0.8,
              "text-background-padding": "2px"
            }
          }
        ],
        layout: { name: layoutName, animate: false, padding: 24 }
      });
      this.cy.on("tap", "node, edge", function (evt) {
        state.selectedGraphItem = evt.target.data();
        m.redraw();
      });
    },
    oncreate: function (vnode) { this.renderGraph(vnode); },
    onupdate: function (vnode) { this.renderGraph(vnode); },
    onremove: function () {
      if (this.cy) {
        this.cy.destroy();
        this.cy = null;
      }
      this.lastSig = "";
    },
    view: function () {
      return m("div.ag-graph-canvas");
    }
  };

  function renderTableView(block) {
    var cols = block.columns || [];
    var rows = block.rows || [];
    var filter = (state.tableFilter || "").trim().toLowerCase();
    var filtered = filter
      ? rows.filter(function (row) {
          return cols.some(function (c) {
            return String(row[c] != null ? row[c] : "").toLowerCase().indexOf(filter) !== -1;
          });
        })
      : rows;

    return m("div.ag-table-wrap", [
      m("div.btn-row", { style: "margin-bottom:0.55rem;justify-content:space-between;" }, [
        m("input", {
          type: "text",
          placeholder: "Filter table rows...",
          value: state.tableFilter,
          style: "max-width:260px;padding:0.35rem 0.6rem;font-size:0.82rem;",
          oninput: function (e) { state.tableFilter = e.target.value; }
        }),
        m("span.muted", { style: "font-size:0.78rem;" }, filtered.length + " / " + rows.length + " rows")
      ]),
      m("table.ag-table", [
        m("thead", m("tr", cols.map(function (c) { return m("th", c); }))),
        m("tbody", filtered.map(function (r) {
          return m("tr", cols.map(function (c) {
            return m("td", r[c] != null ? String(r[c]) : "");
          }));
        }))
      ])
    ]);
  }

  function renderVisualStage(effectiveMode) {
    var block = state.activeBlock;
    if (effectiveMode === "graph" && (!block || block.block_type !== "graph")) {
      block = pickLatestBlockOfType(state.activeSession, "graph") || buildDemoEcosystemGraph();
    }
    if (effectiveMode === "table" && (!block || block.block_type !== "table")) {
      block = pickLatestBlockOfType(state.activeSession, "table") || {
        block_type: "table",
        title: "Configured MCP Servers",
        columns: ["Server", "Transport", "Status", "Scope", "Tools", "Endpoint"],
        rows: (state.mcp.servers || []).map(function (s) {
          return {
            Server: s.name,
            Transport: s.transport,
            Status: s.status,
            Scope: s.source_scope,
            Tools: s.tool_count,
            Endpoint: s.endpoint
          };
        })
      };
    }
    if (!block) return null;

    var blockType = block.block_type || "table";
    var isGraph = blockType === "graph";
    var stageBody;
    if (blockType === "graph") {
      stageBody = [
        m(GraphCanvas, { block: block, layout: state.graphLayout }),
        state.selectedGraphItem
          ? m("div.ag-graph-inspector", [
              m("div.btn-row", { style: "justify-content:space-between;margin-bottom:0.25rem;" }, [
                m("strong", state.selectedGraphItem.label || state.selectedGraphItem.id),
                m("button", {
                  type: "button",
                  class: "btn btn-ghost btn-xs",
                  onclick: function () { state.selectedGraphItem = null; }
                }, "×")
              ]),
              m("pre.mono", { style: "margin:0;white-space:pre-wrap;font-size:0.74rem;" }, JSON.stringify(state.selectedGraphItem, null, 2))
            ])
          : null
      ];
    } else if (blockType === "text") {
      stageBody = m("div.ag-stage-markdown", renderMarkdown(block.text || ""));
    } else if (blockType === "json") {
      stageBody = m("pre.mono.ag-stage-json", formatJsonPayload(block.payload));
    } else {
      stageBody = renderTableView(block);
    }

    return m("section.ag-visual-stage", [
      m("div.ag-stage-toolbar", [
        m("div.btn-row", [
          m("span.pill.pill-info", blockType.toUpperCase()),
          m("strong", { style: "font-size:0.86rem;" }, block.title || "Structured Output")
        ]),
        m("div.btn-row", [
          isGraph
            ? ["cose", "breadthfirst", "circle"].map(function (ly) {
                return m("button", {
                  type: "button",
                  class: "btn btn-xs " + (state.graphLayout === ly ? "btn-primary" : "btn-secondary"),
                  onclick: function () { state.graphLayout = ly; }
                }, ly);
              })
            : null,
          m("button", {
            type: "button",
            class: "btn btn-secondary btn-xs",
            onclick: function () {
              state.activeBlock = null;
              if (state.displayMode === "split") state.displayMode = "text";
            }
          }, "Hide Stage")
        ])
      ]),
      m("div.ag-stage-body", stageBody)
    ]);
  }

  function renderSidebar() {
    var servers = state.mcp.servers || [];
    var connectedCount = servers.filter(function (s) { return s.status === "CONNECTED"; }).length;

    if (state.sidebarCollapsed) {
      return m("aside.ag-sidebar", [
        m("div.ag-sidebar-header", { style: "justify-content:center;" }, [
          m("button", {
            type: "button",
            class: "btn btn-ghost btn-sm",
            title: "Expand sidebar",
            onclick: function () { state.sidebarCollapsed = false; }
          }, "»")
        ])
      ]);
    }

    return m("aside.ag-sidebar", [
      m("div.ag-sidebar-header", [
        m("div.brand", [
          m("span.brand-badge", "GA"),
          m("span", { style: "font-size:0.92rem;" }, "Graphite Agent")
        ]),
        m("div.btn-row", [
          m("button", {
            type: "button",
            class: "btn btn-primary btn-xs",
            onclick: createNewSession
          }, "+ New"),
          m("button", {
            type: "button",
            class: "btn btn-ghost btn-xs",
            title: "Collapse sidebar",
            onclick: function () { state.sidebarCollapsed = true; }
          }, "«")
        ])
      ]),

      m("div.ag-sidebar-tabs", [
        m("button", {
          type: "button",
          class: "ag-tab-btn" + (state.sidebarTab === "history" ? " active" : ""),
          onclick: function () { state.sidebarTab = "history"; }
        }, "History (" + state.sessions.length + ")"),
        m("button", {
          type: "button",
          class: "ag-tab-btn" + (state.sidebarTab === "config" ? " active" : ""),
          onclick: function () { state.sidebarTab = "config"; }
        }, "Config (" + connectedCount + "/" + servers.length + ")")
      ]),

      m("div.ag-sidebar-scroll", state.sidebarTab === "history"
        ? [
            m("div.ag-section-head", [
              m("span", "Your Sessions"),
              state.sessions.length > 0
                ? m("button", {
                    type: "button",
                    class: "btn btn-ghost btn-xs",
                    onclick: openClearHistoryDialog
                  }, "Clear All")
                : null
            ]),
            state.sessions.length === 0
              ? m("p.muted", { style: "font-size:0.82rem;margin:0.25rem 0;" }, "No sessions yet. Start chatting below.")
              : m("div.ag-history-list", state.sessions.map(function (sess) {
                  var isActive = state.activeSession && state.activeSession.id === sess.id;
                  return m("div", {
                    class: "ag-history-item" + (isActive ? " active" : ""),
                    onclick: function () { selectSession(sess.id); }
                  }, [
                    m("div", { style: "min-width:0;flex:1;" }, [
                      m("div.ag-history-title", sess.title || "Untitled Session"),
                      m("div.ag-history-meta", (sess.message_count || 0) + " msgs · " + (sess.mode || "auto"))
                    ]),
                    m("button", {
                      type: "button",
                      class: "btn btn-ghost btn-xs",
                      title: "Soft-delete session",
                      onclick: function (ev) { softDeleteSession(sess.id, ev); }
                    }, "×")
                  ]);
                }))
          ]
        : [
            m("div.ag-config-card", [
              m("div.ag-section-head", m("span", "Inference Model (Env)")),
              m("div.mono", { style: "font-size:0.8rem;word-break:break-all;" }, state.inference.provider + " / " + state.inference.model)
            ]),
            m("div.ag-config-card", [
              m("div.ag-section-head", m("span", "Top Response Mode")),
              m("div.ag-mode-grid", MODES.map(function (mode) {
                return m("button", {
                  type: "button",
                  class: "ag-mode-btn" + (state.displayMode === mode.id ? " active" : ""),
                  onclick: function () { state.displayMode = mode.id; }
                }, mode.label);
              }))
            ]),
            m("div.ag-config-card", [
              m("div.ag-section-head", [
                m("span", "MCP Servers"),
                m("button", {
                  type: "button",
                  class: "btn btn-secondary btn-xs",
                  disabled: state.refreshingMcp,
                  onclick: refreshMcpServers
                }, state.refreshingMcp ? "..." : "Refresh")
              ]),
              servers.length === 0
                ? m("p.muted", { style: "font-size:0.78rem;margin:0;" }, "No MCP JSON configs found in ~/.gosmart-health/mcp or ./mcp_servers.json.")
                : m("div.ag-mcp-list", servers.map(function (srv) {
                    var dotCls = srv.status === "CONNECTED" ? "connected" : (srv.status === "UNREACHABLE" ? "unreachable" : "");
                    return m("div.ag-mcp-item", [
                      m("div.ag-mcp-row", [
                        m("label.ag-mcp-label", [
                          m("input", {
                            type: "checkbox",
                            checked: Boolean(state.selectedServers[srv.name]),
                            disabled: !srv.enabled,
                            onchange: function (e) { state.selectedServers[srv.name] = e.target.checked; }
                          }),
                          m("span", { class: "ag-status-dot " + dotCls }),
                          m("span", srv.name)
                        ]),
                        m("span.pill", srv.source_scope)
                      ]),
                      m("div.muted", { style: "font-size:0.73rem;" }, srv.transport + " · " + srv.status + " · " + srv.tool_count + " tools")
                    ]);
                  }))
            ])
          ]
      ),

      m("div.ag-sidebar-footer", [
        m("div.ag-user-row", [
          m("div", { style: "min-width:0;" }, [
            m("div.ag-user-name", state.user.displayName),
            m("div.muted", { style: "font-size:0.73rem;" }, (state.user.roles || []).join(", "))
          ]),
          m("div.btn-row", [
            m("button", {
              type: "button",
              class: "btn btn-secondary btn-xs",
              onclick: toggleTheme
            }, "Theme"),
            m("button", {
              type: "button",
              class: "btn btn-secondary btn-xs",
              onclick: function () {
                var form = document.getElementById("ag-logout-form");
                if (form) form.submit();
              }
            }, "Sign Out")
          ])
        ])
      ])
    ]);
  }

  function renderChatStream() {
    var msgs = state.activeSession && Array.isArray(state.activeSession.messages) ? state.activeSession.messages : [];
    return m("div#ag-chat-stream.ag-chat-stream", {
      oncreate: flushScrollToBottom,
      onupdate: flushScrollToBottom
    }, [
      msgs.length === 0
        ? m("div.ag-empty-state", [
            m("h2", { style: "margin-bottom:0.35rem;" }, "GoSmart.Health Graphite Agent"),
            m("p.muted", { style: "margin:0;" }, "Manage Graphite PACS, Dictionary Service, Compliance Kit, Mock Server, and De-Identification via connected MCP servers."),
            m("div.ag-starter-chips", STARTER_PROMPTS.map(function (prompt) {
              return m("button", {
                type: "button",
                class: "ag-chip",
                onclick: function () { sendMessage(prompt); }
              }, prompt);
            }))
          ])
        : msgs.map(function (msg) {
            var isUser = msg.role === "user";
            var blocks = msg.blocks || [];
            var traces = msg.tool_calls || [];
            var frictions = msg.friction_signals || [];
            var savedFb = state.feedbackSaved[msg.id];
            var fbOpen = state.feedbackOpenFor === msg.id;
            return m("article", { class: "ag-msg" + (isUser ? " ag-msg-user" : "") }, [
              m("div.ag-msg-header", [
                m("strong", isUser ? state.user.displayName : "GoSmart Agent"),
                m("span.mono", !isUser && msg.model ? ((msg.provider || "") + "/" + msg.model) : "")
              ]),
              isUser
                ? m("div.ag-msg-content", msg.content)
                : m("div.ag-msg-content.ag-msg-markdown", renderMarkdown(msg.content)),
              frictions.length > 0
                ? m("div.ag-friction-bar", frictions.map(function (sig) {
                    return m("span.pill.pill-warn", { title: sig.detail }, "MCP friction: " + sig.signal_type.replace(/_/g, " "));
                  }))
                : null,
              traces.length > 0
                ? m("div.ag-tool-traces", traces.map(function (t) {
                    return m("details.ag-tool-trace", { open: t.status === "error" }, [
                      m("summary", [
                        m("span", { class: "pill " + (t.status === "ok" ? "pill-ok" : "pill-err"), style: "margin-right:0.4rem;" }, t.status.toUpperCase()),
                        m("span.mono", t.server_name + " · " + t.tool_name),
                        m("span.muted", " (" + t.duration_ms + " ms)")
                      ]),
                      t.status === "ok" && (t.result_format === "markdown" || (!t.result_format && looksLikeMarkdown(t.result_preview)))
                        ? m("div.ag-trace-markdown", renderMarkdown(t.result_preview || ""))
                        : m("pre.mono.ag-trace-pre", t.error || t.result_preview || "")
                    ]);
                  }))
                : null,
              blocks.length > 0
                ? m("div.btn-row", { style: "margin-top:0.55rem;" }, blocks.map(function (blk) {
                    return m("button", {
                      type: "button",
                      class: "btn btn-secondary btn-xs",
                      onclick: function () {
                        state.activeBlock = blk;
                        if (state.displayMode === "text") state.displayMode = "split";
                      }
                    }, "Open " + blk.block_type.toUpperCase() + ": " + (blk.title || "Output"));
                  }))
                : null,
              !isUser
                ? m("div.ag-feedback-row", [
                    m("button", {
                      type: "button",
                      class: "btn btn-ghost btn-xs" + (savedFb && savedFb.rating === "up" ? " is-active" : ""),
                      onclick: function () { submitFeedback(msg.id, "up", "helpful", null); }
                    }, "Helpful"),
                    m("button", {
                      type: "button",
                      class: "btn btn-ghost btn-xs" + (savedFb && savedFb.rating === "down" ? " is-active" : ""),
                      onclick: function () {
                        state.feedbackOpenFor = fbOpen ? null : msg.id;
                        state.feedbackCategory = "missing_mcp_tool";
                        state.feedbackNote = "";
                      }
                    }, savedFb && savedFb.rating === "down" ? ("Flagged: " + savedFb.category.replace(/_/g, " ")) : "Flag MCP Issue")
                  ])
                : null,
              !isUser && fbOpen
                ? m("div.ag-feedback-box", [
                    m("div.btn-row", { style: "margin-bottom:0.45rem;" }, FEEDBACK_CATEGORIES.map(function (cat) {
                      return m("button", {
                        type: "button",
                        class: "btn btn-xs " + (state.feedbackCategory === cat.id ? "btn-primary" : "btn-secondary"),
                        onclick: function () { state.feedbackCategory = cat.id; }
                      }, cat.label);
                    })),
                    m("div.btn-row", [
                      m("input", {
                        type: "text",
                        placeholder: "Optional note (avoid patient PHI)...",
                        value: state.feedbackNote,
                        style: "flex:1;min-width:180px;padding:0.35rem 0.6rem;font-size:0.8rem;",
                        oninput: function (e) { state.feedbackNote = e.target.value; }
                      }),
                      m("button", {
                        type: "button",
                        class: "btn btn-primary btn-xs",
                        onclick: function () { submitFeedback(msg.id, "down", state.feedbackCategory, state.feedbackNote); }
                      }, "Submit"),
                      m("button", {
                        type: "button",
                        class: "btn btn-ghost btn-xs",
                        onclick: function () { state.feedbackOpenFor = null; }
                      }, "Cancel")
                    ])
                  ])
                : null
            ]);
          })
    ]);
  }

  var WorkspaceApp = {
    view: function () {
      var effectiveMode = state.displayMode;
      if (effectiveMode === "auto") {
        effectiveMode = state.activeBlock ? "split" : "text";
      }
      var showStage = effectiveMode === "graph" || effectiveMode === "table" || (effectiveMode === "split" && Boolean(state.activeBlock));
      var showChat = effectiveMode !== "graph" && effectiveMode !== "table";
      var responseClass = "ag-response-area mode-" + (showStage && showChat ? "split" : effectiveMode);

      return m("div", { class: "ag-shell" + (state.sidebarCollapsed ? " sidebar-collapsed" : "") }, [
        renderSidebar(),
        m("section.ag-main", [
          m("header.ag-main-topbar", [
            m("div.btn-row", { style: "min-width:0;flex:1;" }, [
              m("h1.ag-session-heading", state.activeSession ? state.activeSession.title : "New Workspace Session"),
              m("span.pill.pill-info.mono", state.inference.provider + "/" + state.inference.model)
            ]),
            m("div.btn-row", [
              MODES.map(function (mode) {
                return m("button", {
                  type: "button",
                  class: "btn btn-xs " + (state.displayMode === mode.id ? "btn-primary" : "btn-secondary"),
                  onclick: function () { state.displayMode = mode.id; }
                }, mode.label);
              }),
              m("a", { href: "/docs", class: "btn btn-ghost btn-xs" }, "API Docs")
            ])
          ]),

          state.error
            ? m("div.alert.alert-error", { role: "alert", style: "margin:0.5rem 1rem 0;display:flex;align-items:flex-start;justify-content:space-between;gap:0.75rem;" }, [
                m("span", { style: "word-break:break-word;" }, state.error),
                m("button", {
                  type: "button",
                  class: "btn btn-ghost btn-xs",
                  "aria-label": "Dismiss error",
                  onclick: function () { state.error = null; }
                }, "×")
              ])
            : null,
          Array.isArray(state.warnings) && state.warnings.length > 0
            ? m("div.alert", { role: "status", style: "margin:0.5rem 1rem 0;display:flex;align-items:flex-start;justify-content:space-between;gap:0.75rem;border:1px solid #d97706;background:rgba(217,119,6,0.08);" }, [
                m("div", { style: "display:flex;flex-direction:column;gap:0.2rem;word-break:break-word;font-size:0.84rem;" },
                  state.warnings.map(function (w) { return m("span", w); })
                ),
                m("button", {
                  type: "button",
                  class: "btn btn-ghost btn-xs",
                  "aria-label": "Dismiss warnings",
                  onclick: function () { state.warnings = []; }
                }, "×")
              ])
            : null,

          m("div", { class: responseClass }, [
            showStage ? renderVisualStage(effectiveMode) : null,
            showChat ? renderChatStream() : null
          ]),

          m("footer.ag-composer", [
            m("div.ag-composer-inner", [
              m("textarea.ag-composer-textarea", {
                id: "ag-chat-input",
                placeholder: "Ask GoSmart Agent to inspect PACS, run MCP tools, query DICOM/FHIR configs... (Enter to send, Shift+Enter for newline)",
                value: state.draft,
                disabled: state.sending,
                oninput: function (e) { state.draft = e.target.value; },
                onkeydown: function (e) {
                  if (e.key === "Enter" && !e.shiftKey) {
                    e.preventDefault();
                    sendMessage();
                  }
                }
              }),
              m("div.ag-composer-bar", [
                m("span.muted", { style: "font-size:0.78rem;" }, state.statusText || ("Active MCP tools: " + (state.mcp.total_tools || 0))),
                m("div.btn-row", [
                  m("button", {
                    type: "button",
                    class: "btn btn-secondary btn-sm",
                    disabled: state.sending || !state.draft,
                    onclick: function () { state.draft = ""; }
                  }, "Clear"),
                  m("button", {
                    type: "button",
                    class: "btn btn-primary btn-sm",
                    disabled: state.sending || !state.draft.trim(),
                    onclick: function () { sendMessage(); }
                  }, state.sending ? "Working..." : "Send")
                ])
              ])
            ])
          ])
        ])
      ]);
    }
  };

  var root = document.getElementById("ag-workspace-root");
  if (root && m) {
    m.mount(root, WorkspaceApp);
  }
})();
