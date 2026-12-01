-- The reasoning effort of a session's run, next to its model (2026-12-01).
--
-- A resume, a fork and the automatic resume after an end start a new `sessions` row. Without
-- the effort in the row, the new run took the configured effort instead of the one the
-- conversation ran with. `model` was stored already; it now also follows a change while the
-- session runs (`model.set`). Rows of earlier runs keep NULL: nothing is known about them.

ALTER TABLE public.sessions ADD COLUMN effort text;

COMMENT ON COLUMN public.sessions.effort IS 'Reasoning effort of Claude Code in this run ("low" to "max"); NULL for Claude Code''s default or not recorded';

GRANT UPDATE(effort) ON TABLE public.sessions TO calu_session;
