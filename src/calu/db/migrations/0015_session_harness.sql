-- Coding harness adapter name per session and per session request (requirement 119, PLAN D353).
--
-- A conversation is bound to the harness it started on. Earlier sessions and requests with no
-- explicit harness default to 'claude'.

ALTER TABLE public.sessions ADD COLUMN harness text NOT NULL DEFAULT 'claude';

COMMENT ON COLUMN public.sessions.harness IS 'Coding harness adapter name for this session (for example "claude")';

GRANT UPDATE(harness) ON TABLE public.sessions TO calu_session;

ALTER TABLE public.session_requests ADD COLUMN harness text;

COMMENT ON COLUMN public.session_requests.harness IS 'Requested coding harness adapter name; NULL uses the configured default';
