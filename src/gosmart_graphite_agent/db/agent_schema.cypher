// =============================================================================
// GoSmart Graphite Agent — Additive Chat Session & Message Schema
// Non-destructive: coexists alongside gosmart-graphite's User/Identity/Group schema.
// =============================================================================

CREATE CONSTRAINT agent_session_sys_id_unique IF NOT EXISTS FOR (s:AgentSession) REQUIRE s.id IS UNIQUE;
CREATE CONSTRAINT agent_message_sys_id_unique IF NOT EXISTS FOR (m:AgentMessage) REQUIRE m.id IS UNIQUE;
CREATE CONSTRAINT agent_feedback_sys_id_unique IF NOT EXISTS FOR (f:AgentFeedback) REQUIRE f.id IS UNIQUE;

CREATE INDEX agent_session_user_id_idx IF NOT EXISTS FOR (s:AgentSession) ON (s.user_id);
CREATE INDEX agent_session_action_idx IF NOT EXISTS FOR (s:AgentSession) ON (s.Action);
CREATE INDEX agent_session_test_id_idx IF NOT EXISTS FOR (s:AgentSession) ON (s.test_id);

CREATE INDEX agent_message_session_id_idx IF NOT EXISTS FOR (m:AgentMessage) ON (m.session_id);
CREATE INDEX agent_message_action_idx IF NOT EXISTS FOR (m:AgentMessage) ON (m.Action);
CREATE INDEX agent_message_test_id_idx IF NOT EXISTS FOR (m:AgentMessage) ON (m.test_id);

CREATE INDEX agent_feedback_message_id_idx IF NOT EXISTS FOR (f:AgentFeedback) ON (f.message_id);
CREATE INDEX agent_feedback_user_id_idx IF NOT EXISTS FOR (f:AgentFeedback) ON (f.user_id);
CREATE INDEX agent_feedback_category_idx IF NOT EXISTS FOR (f:AgentFeedback) ON (f.category);
CREATE INDEX agent_feedback_test_id_idx IF NOT EXISTS FOR (f:AgentFeedback) ON (f.test_id);

CREATE INDEX has_agent_session_id_idx IF NOT EXISTS FOR ()-[r:HAS_AGENT_SESSION]-() ON (r.id);
CREATE INDEX has_message_id_idx IF NOT EXISTS FOR ()-[r:HAS_MESSAGE]-() ON (r.id);
CREATE INDEX has_feedback_id_idx IF NOT EXISTS FOR ()-[r:HAS_FEEDBACK]-() ON (r.id);
