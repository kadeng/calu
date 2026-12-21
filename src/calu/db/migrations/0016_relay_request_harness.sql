-- Forward the optional per-session coding harness through `calu_relay_session_request`
-- so a single `calu serve` can start sessions of any supported harness via `relay.start`
-- as well as `calu start`, `calu ide`, and `calu web` (requirement 119, PLAN D353).

CREATE FUNCTION public.calu_relay_session_request(
    p_server uuid,
    p_hash text,
    directory text,
    kind text,
    claude_session_id text,
    fork_before_turn integer,
    prompt text,
    model text,
    effort text,
    project text,
    label text,
    harness text
) RETURNS bigint
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    AS $$
DECLARE
    v_host text;
    v_user text;
    v_id bigint;
BEGIN
    SELECT s.hostname, s.os_user INTO v_host, v_user
      FROM servers s JOIN server_tokens t ON t.server_id = s.id
     WHERE s.id = p_server AND calu_server_live(s)
       AND t.token_sha256 = p_hash AND NOT t.revoked;
    IF v_host IS NULL THEN
        RAISE EXCEPTION 'not a valid token of this server' USING ERRCODE = 'insufficient_privilege';
    END IF;
    INSERT INTO session_requests (requested_by, label, hostname, os_user, directory, kind,
                                  claude_session_id, fork_before_turn, prompt, model, effort,
                                  project, server_id, harness)
    VALUES ('relay', coalesce(calu_relay_session_request.label, ''), v_host, v_user,
            calu_relay_session_request.directory, calu_relay_session_request.kind,
            calu_relay_session_request.claude_session_id,
            calu_relay_session_request.fork_before_turn, calu_relay_session_request.prompt,
            calu_relay_session_request.model, calu_relay_session_request.effort,
            calu_relay_session_request.project, p_server,
            calu_relay_session_request.harness)
    RETURNING id INTO v_id;
    RETURN v_id;
END
$$;

REVOKE ALL ON FUNCTION public.calu_relay_session_request(
    p_server uuid, p_hash text, directory text, kind text, claude_session_id text,
    fork_before_turn integer, prompt text, model text, effort text, project text,
    label text, harness text
) FROM PUBLIC;
GRANT ALL ON FUNCTION public.calu_relay_session_request(
    p_server uuid, p_hash text, directory text, kind text, claude_session_id text,
    fork_before_turn integer, prompt text, model text, effort text, project text,
    label text, harness text
) TO calu_admin;
GRANT ALL ON FUNCTION public.calu_relay_session_request(
    p_server uuid, p_hash text, directory text, kind text, claude_session_id text,
    fork_before_turn integer, prompt text, model text, effort text, project text,
    label text, harness text
) TO calu_session;
