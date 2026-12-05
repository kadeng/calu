-- The settings a conversation holds itself (the owner, 2026-12-05; calu.conversation_settings).
--
-- The chat pane and VSCode change the honesty mode, the way honesty is judged, the reporting
-- level and the effort for the attached session only, no longer in calu's stored settings.
-- The values are a JSON object in the run's row; a resume and a fork read them from the
-- conversation's newest run, as they read its model and effort. Rows of earlier runs hold {}.

ALTER TABLE public.sessions ADD COLUMN settings jsonb NOT NULL DEFAULT '{}'::jsonb;

COMMENT ON COLUMN public.sessions.settings IS 'Settings this conversation holds itself over the stored ones (calu.conversation_settings.KEYS): key -> value; a resume and a fork inherit them';

GRANT UPDATE(settings) ON TABLE public.sessions TO calu_session;
