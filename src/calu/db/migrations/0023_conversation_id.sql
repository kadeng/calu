-- `claude_session_id` becomes `conversation_id`: the column holds the conversation's id of
-- every coding harness, not only Claude Code's (45923e43:agent/records/notes/conversation-id-rename.md).
--
-- A renamed column keeps its values, constraints and grants, and the index keeps its rows. The
-- body of a function is stored as text, so each function that names the column is made anew.

ALTER TABLE public.sessions RENAME COLUMN claude_session_id TO conversation_id;
ALTER TABLE public.session_requests RENAME COLUMN claude_session_id TO conversation_id;
ALTER INDEX public.sessions_claude_session RENAME TO sessions_conversation;

COMMENT ON COLUMN public.sessions.forked_from IS 'conversation_id of the conversation this session is a fork of; NULL if it is none';
COMMENT ON COLUMN public.session_requests.kind IS 'new: a new conversation; resume: continue conversation_id (with fork_before_turn: branch off before that turn); fork: continue a copy of conversation_id';

-- Replaced in place, not dropped: the policies `session_reads` of chat_summaries, sessions,
-- steps and turns call it. Its grants stay.
CREATE OR REPLACE FUNCTION public.calu_same_conversation(other uuid) RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    AS $$
    SELECT EXISTS (
        SELECT 1
          FROM sessions mine, sessions theirs
         WHERE mine.id = calu_current_session()
           AND theirs.id = calu_same_conversation.other
           AND mine.conversation_id IS NOT NULL
           AND mine.conversation_id = theirs.conversation_id
    );
$$;

-- The others have the name in a parameter or a result column, which only a new function can
-- change. Dropping a function removes its grants, so they are given again.

DROP FUNCTION public.calu_conversation_sessions(text);
CREATE FUNCTION public.calu_conversation_sessions(conversation_id text) RETURNS TABLE(id uuid, started_at timestamp with time zone, turn_count bigint)
    LANGUAGE sql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    AS $$
    SELECT s.id, s.started_at, (SELECT count(*) FROM turns t WHERE t.session_id = s.id)
      FROM sessions s
     WHERE s.conversation_id = calu_conversation_sessions.conversation_id
     ORDER BY (SELECT count(*) FROM turns t WHERE t.session_id = s.id) > 0 DESC,
              s.started_at DESC;
$$;
REVOKE ALL ON FUNCTION public.calu_conversation_sessions(text) FROM PUBLIC;
GRANT ALL ON FUNCTION public.calu_conversation_sessions(text) TO calu_session;
GRANT ALL ON FUNCTION public.calu_conversation_sessions(text) TO calu_operator;
GRANT ALL ON FUNCTION public.calu_conversation_sessions(text) TO calu_admin;

DROP FUNCTION public.calu_fork_point(text, integer);
CREATE FUNCTION public.calu_fork_point(p_conversation_id text, p_turn integer) RETURNS TABLE(last_entry_uuid text, prompt_uuid text)
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    AS $$
    WITH conversation AS (
        SELECT s.id FROM sessions s WHERE s.conversation_id = p_conversation_id
    )
    SELECT previous.last_entry_uuid, dropped.prompt_uuid
      FROM turns dropped JOIN turns previous ON previous.number = dropped.number - 1
     WHERE dropped.session_id IN (SELECT id FROM conversation)
       AND previous.session_id IN (SELECT id FROM conversation)
       AND dropped.number = p_turn
       AND previous.last_entry_uuid IS NOT NULL AND dropped.prompt_uuid IS NOT NULL
     ORDER BY dropped.started_at DESC
     LIMIT 1;
$$;
REVOKE ALL ON FUNCTION public.calu_fork_point(text, integer) FROM PUBLIC;
GRANT ALL ON FUNCTION public.calu_fork_point(text, integer) TO calu_session;
GRANT ALL ON FUNCTION public.calu_fork_point(text, integer) TO calu_operator;
GRANT ALL ON FUNCTION public.calu_fork_point(text, integer) TO calu_admin;

DROP FUNCTION public.calu_recent_sessions(text, integer);
CREATE FUNCTION public.calu_recent_sessions(for_directory text, max_rows integer) RETURNS TABLE(id text, conversation_id text, state text, directory text, started_at timestamp with time zone, ended_at timestamp with time zone, first_input text)
    LANGUAGE sql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    AS $$
    SELECT s.id::text, s.conversation_id, s.state, s.directory, s.started_at, s.ended_at,
           coalesce((SELECT t.user_inputs->>0 FROM turns t
                      WHERE t.session_id = s.id ORDER BY t.number LIMIT 1), '')
      FROM sessions s
     WHERE s.directory = for_directory
     ORDER BY s.started_at DESC
     LIMIT max_rows;
$$;
REVOKE ALL ON FUNCTION public.calu_recent_sessions(text, integer) FROM PUBLIC;
GRANT ALL ON FUNCTION public.calu_recent_sessions(text, integer) TO calu_session;
GRANT ALL ON FUNCTION public.calu_recent_sessions(text, integer) TO calu_operator;
GRANT ALL ON FUNCTION public.calu_recent_sessions(text, integer) TO calu_admin;

-- Migration 0016 added the parameter `harness` as a second function and left the first one,
-- which nothing calls since then. It goes; the one with twelve parameters is made anew.
DROP FUNCTION public.calu_relay_session_request(uuid, text, text, text, text, integer, text, text, text, text, text);
DROP FUNCTION public.calu_relay_session_request(uuid, text, text, text, text, integer, text, text, text, text, text, text);
CREATE FUNCTION public.calu_relay_session_request(
    p_server uuid,
    p_hash text,
    directory text,
    kind text,
    conversation_id text,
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
                                  conversation_id, fork_before_turn, prompt, model, effort,
                                  project, server_id, harness)
    VALUES ('relay', coalesce(calu_relay_session_request.label, ''), v_host, v_user,
            calu_relay_session_request.directory, calu_relay_session_request.kind,
            calu_relay_session_request.conversation_id,
            calu_relay_session_request.fork_before_turn, calu_relay_session_request.prompt,
            calu_relay_session_request.model, calu_relay_session_request.effort,
            calu_relay_session_request.project, p_server,
            calu_relay_session_request.harness)
    RETURNING id INTO v_id;
    RETURN v_id;
END
$$;
REVOKE ALL ON FUNCTION public.calu_relay_session_request(uuid, text, text, text, text, integer, text, text, text, text, text, text) FROM PUBLIC;
GRANT ALL ON FUNCTION public.calu_relay_session_request(uuid, text, text, text, text, integer, text, text, text, text, text, text) TO calu_admin;
GRANT ALL ON FUNCTION public.calu_relay_session_request(uuid, text, text, text, text, integer, text, text, text, text, text, text) TO calu_session;
