-- The shadow log of codalu (lib/codalu/CALU_INTEGRATION_DESIGN.md, section 6.8).
--
-- With honesty.codalu.mode "shadow", calu's own search still decides which units are judged
-- again after a contract changed. codalu is asked the same question, and a session writes one
-- row per changed unit with both answers (calu.codalu.shadow.ShadowRow). `calu codalu shadow`
-- reads the rows. Whoever owns a project decides from them whether to switch to "enforce".
--
--   outcome     "compared": codalu answered. "no answer": codalu has none for this unit (a
--               file or a language it does not read). "failed": the request failed, and
--               `problem` says why.
--   target      codalu's id of the unit; "" unless the outcome is "compared"
--   details     the lists and counts of the row as JSON (ShadowRow.details): the units each
--               side sends to review, the units to explain, the answers and the unknown
--               sites by cause, the coverage gaps
--   to_explain  how many units the search found that codalu would not have sent to review;
--               kept as a column so that the rows with any are found without reading `details`
--
-- A row holds paths and names of code, no file content. Rows go with their session.

CREATE TABLE public.codalu_shadow (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    session_id uuid NOT NULL REFERENCES public.sessions(id) ON DELETE CASCADE,
    created_at timestamp with time zone NOT NULL DEFAULT now(),
    checkout text NOT NULL,
    path text NOT NULL,
    qualname text NOT NULL,
    outcome text NOT NULL,
    problem text NOT NULL DEFAULT '',
    target text NOT NULL DEFAULT '',
    search_ms double precision NOT NULL DEFAULT 0,
    codalu_ms double precision NOT NULL DEFAULT 0,
    to_explain integer NOT NULL DEFAULT 0,
    details jsonb NOT NULL DEFAULT '{}'::jsonb,
    CONSTRAINT codalu_shadow_outcome_check CHECK (outcome IN ('compared', 'no answer', 'failed'))
);

CREATE INDEX codalu_shadow_session ON public.codalu_shadow (session_id);

COMMENT ON TABLE public.codalu_shadow IS 'One row per changed unit of a session in codalu''s shadow mode: what calu''s search found and what codalu would have found (0014).';

GRANT SELECT, INSERT, DELETE ON TABLE public.codalu_shadow TO calu_admin;
