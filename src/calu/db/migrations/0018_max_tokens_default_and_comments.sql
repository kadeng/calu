-- Two leftovers of earlier migrations.
--
-- 0004 raised the limit of one answer from 8,000 to 12,000 tokens for the existing checkers,
-- but left the column's default at 8,000. A checker created since then without a limit of its
-- own got 8,000, although the settings' documentation says 12,000. Existing rows keep what
-- they have: nobody can tell a chosen 8,000 from this default.

ALTER TABLE checker_types ALTER COLUMN max_tokens SET DEFAULT 12000;

-- Three comments of the baseline named rights that are different now.

COMMENT ON TABLE public.session_keys IS 'SHA-256 of the key each session process holds. The role calu_admin reads and writes it; calu_session only reaches it through functions.';
COMMENT ON COLUMN public.session_requests.server_id IS 'The server whose relay filed the request: only that one claims it. NULL for a request filed without a relay, which any server of the host and OS user may claim, one that serves the directory first';
COMMENT ON FUNCTION public.calu_claim_session_request(hostname text, os_user text, pid integer, max_age_s double precision) IS 'Claims the oldest pending request for a host and OS user, as the caller names them. The roles that may run it (calu_admin, calu_session) may claim the requests of every host and user (intended)';
