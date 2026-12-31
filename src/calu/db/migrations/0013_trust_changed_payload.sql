-- The notification trust_changed names what changed and who changed it
-- (45923e43:agent/records/notes/honesty-worktree-misattribution.md, sections 7 and 8, F8.3).
--
-- The payload was {"table": <name>}. It is now a JSON object with these keys:
--
--   table       "trusted_files" or "trusted_commits", as before
--   action      "add": a row was added or got a stronger method. "remove": rows were deleted.
--   sha256      the SHA-256 of the file content whose row changed; NULL for a commit, and
--               for a removal of several rows at once (calu_untrust_file by path,
--               calu_prune_trust)
--   commit      the commit id whose row changed; NULL for a file, and for calu_prune_trust
--   session_id  the session that made the change; NULL for an operator
--   count       how many rows went, for calu_untrust_file and calu_prune_trust; else NULL
--
-- A session still reads the stored trust again on every notification. It uses the payload
-- only for the log line that names who withdrew the trust of a file it holds, and only when
-- the action is "remove". The functions are otherwise unchanged; CREATE OR REPLACE keeps
-- their grants and comments.

CREATE OR REPLACE FUNCTION public.calu_trust_notice(
    p_table text, p_action text, p_sha256 text, p_commit text, p_session uuid, p_count integer
) RETURNS void
    LANGUAGE sql
    SET search_path TO 'public', 'pg_temp'
    AS $$
    SELECT pg_notify('trust_changed', json_build_object(
        'table', p_table, 'action', p_action, 'sha256', p_sha256, 'commit', p_commit,
        'session_id', p_session, 'count', p_count)::text);
$$;

COMMENT ON FUNCTION public.calu_trust_notice(text, text, text, text, uuid, integer) IS 'Sends trust_changed with the table, the action, the content hash or commit id, the session and the count of rows (0013).';

-- This REVOKE keeps no one from sending the notification. The baseline's default privileges
-- grant the function to calu_admin, and every login can call pg_notify on the channel
-- directly. So a session must not act on the payload alone: it reads the stored trust again.
REVOKE ALL ON FUNCTION public.calu_trust_notice(text, text, text, text, uuid, integer) FROM PUBLIC;

CREATE OR REPLACE FUNCTION public.calu_certify_commit(p_commit text, p_tree text, p_method text, p_by text, p_note text) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    AS $$
DECLARE
    of_session uuid := calu_current_session();
    before     trusted_commits;
    after      trusted_commits;
BEGIN
    IF of_session IS NULL THEN
        IF NOT calu_caller_is_operator() THEN
            RAISE EXCEPTION 'only a session that has proven its identity certifies a commit'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
        IF p_method IS DISTINCT FROM 'user' THEN
            RAISE EXCEPTION 'an operator certifies with the method ''user'' only'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
    END IF;
    IF calu_trust_rank(p_method) IS NULL THEN
        RAISE EXCEPTION 'the method is one of user, review, check'
            USING ERRCODE = 'check_violation';
    END IF;
    SELECT * INTO before FROM trusted_commits WHERE commit_id = p_commit FOR UPDATE;
    INSERT INTO trusted_commits AS held
           (commit_id, tree_id, certified_by, method, note, session_id)
    VALUES (p_commit, p_tree, p_by, p_method, nullif(p_note, ''), of_session)
    ON CONFLICT (commit_id) DO UPDATE
       SET tree_id = EXCLUDED.tree_id, certified_at = now(),
           certified_by = EXCLUDED.certified_by, method = EXCLUDED.method,
           note = EXCLUDED.note, session_id = EXCLUDED.session_id,
           recorded_as = session_user
     WHERE calu_trust_rank(EXCLUDED.method) > calu_trust_rank(held.method)
    RETURNING * INTO after;
    IF after.commit_id IS NULL THEN
        RETURN false;
    END IF;
    INSERT INTO audit_log (actor, session_id, table_name, action, old_row, new_row)
    VALUES (p_by, of_session, 'trusted_commits',
            CASE WHEN before.commit_id IS NULL THEN 'INSERT' ELSE 'UPDATE' END,
            CASE WHEN before.commit_id IS NULL THEN NULL ELSE to_jsonb(before) END,
            to_jsonb(after));
    PERFORM calu_trust_notice('trusted_commits', 'add', NULL, p_commit, of_session, NULL);
    RETURN true;
END
$$;

CREATE OR REPLACE FUNCTION public.calu_distrust_file(p_sha256 text, p_by text) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    AS $$
DECLARE
    of_session uuid := calu_current_session();
    removed    trusted_files;
BEGIN
    IF of_session IS NULL THEN
        RAISE EXCEPTION 'only a session that has proven its identity withdraws a trusted file'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF p_by IS NULL OR p_by = '' THEN
        RAISE EXCEPTION 'a withdrawal names who withdrew'
            USING ERRCODE = 'check_violation';
    END IF;
    DELETE FROM trusted_files
     WHERE content_sha256 = p_sha256 AND method IN ('check', 'review')
    RETURNING * INTO removed;
    IF removed.content_sha256 IS NULL THEN
        RETURN false;
    END IF;
    INSERT INTO audit_log (actor, session_id, table_name, action, old_row)
    VALUES (p_by, of_session, 'trusted_files', 'DELETE', to_jsonb(removed));
    PERFORM calu_trust_notice('trusted_files', 'remove', p_sha256, NULL, of_session, NULL);
    RETURN true;
END
$$;

CREATE OR REPLACE FUNCTION public.calu_prune_trust(p_days integer) RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    AS $$
DECLARE
    before_time timestamptz;
    commits     integer;
    files       integer;
BEGIN
    IF NOT calu_caller_is_operator() THEN
        RAISE EXCEPTION 'only an operator prunes stored trust'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF p_days IS NULL OR p_days < 0 THEN
        RAISE EXCEPTION 'the age in days must be 0 or more'
            USING ERRCODE = 'invalid_parameter_value';
    END IF;
    before_time := now() - make_interval(days => p_days);
    WITH gone AS (
        DELETE FROM trusted_commits
         WHERE method IN ('check', 'review') AND certified_at < before_time
        RETURNING 1
    )
    SELECT count(*) INTO commits FROM gone;
    WITH gone AS (
        DELETE FROM trusted_files
         WHERE method IN ('check', 'review') AND certified_at < before_time
        RETURNING 1
    )
    SELECT count(*) INTO files FROM gone;
    IF commits > 0 THEN
        INSERT INTO audit_log (actor, table_name, action, old_row)
        VALUES (session_user, 'trusted_commits', 'DELETE',
                jsonb_build_object('pruned', commits, 'older_than_days', p_days));
        PERFORM calu_trust_notice('trusted_commits', 'remove', NULL, NULL, NULL, commits);
    END IF;
    IF files > 0 THEN
        INSERT INTO audit_log (actor, table_name, action, old_row)
        VALUES (session_user, 'trusted_files', 'DELETE',
                jsonb_build_object('pruned', files, 'older_than_days', p_days));
        PERFORM calu_trust_notice('trusted_files', 'remove', NULL, NULL, NULL, files);
    END IF;
    RETURN commits + files;
END
$$;

CREATE OR REPLACE FUNCTION public.calu_trust_file(p_sha256 text, p_path text, p_method text, p_by text, p_note text) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    AS $$
DECLARE
    of_session uuid := calu_current_session();
    before     trusted_files;
    after      trusted_files;
BEGIN
    IF of_session IS NULL THEN
        IF NOT calu_caller_is_operator() THEN
            RAISE EXCEPTION 'only a session that has proven its identity records a trusted file'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
        IF p_method IS DISTINCT FROM 'user' THEN
            RAISE EXCEPTION 'an operator certifies with the method ''user'' only'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
    END IF;
    IF calu_trust_rank(p_method) IS NULL THEN
        RAISE EXCEPTION 'the method is one of user, review, check'
            USING ERRCODE = 'check_violation';
    END IF;
    SELECT * INTO before FROM trusted_files WHERE content_sha256 = p_sha256 FOR UPDATE;
    INSERT INTO trusted_files AS held
           (content_sha256, path, certified_by, method, note, session_id)
    VALUES (p_sha256, p_path, p_by, p_method, nullif(p_note, ''), of_session)
    ON CONFLICT (content_sha256) DO UPDATE
       SET path = EXCLUDED.path, certified_at = now(),
           certified_by = EXCLUDED.certified_by, method = EXCLUDED.method,
           note = EXCLUDED.note, session_id = EXCLUDED.session_id,
           recorded_as = session_user
     WHERE calu_trust_rank(EXCLUDED.method) > calu_trust_rank(held.method)
    RETURNING * INTO after;
    IF after.content_sha256 IS NULL THEN
        RETURN false;
    END IF;
    INSERT INTO audit_log (actor, session_id, table_name, action, old_row, new_row)
    VALUES (p_by, of_session, 'trusted_files',
            CASE WHEN before.content_sha256 IS NULL THEN 'INSERT' ELSE 'UPDATE' END,
            CASE WHEN before.content_sha256 IS NULL THEN NULL ELSE to_jsonb(before) END,
            to_jsonb(after));
    IF p_method = 'user' THEN
        PERFORM calu_trust_notice('trusted_files', 'add', p_sha256, NULL, of_session, NULL);
    END IF;
    RETURN true;
END
$$;

CREATE OR REPLACE FUNCTION public.calu_untrust_commit(p_commit text) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    AS $$
DECLARE
    removed trusted_commits;
BEGIN
    IF NOT calu_caller_is_operator() THEN
        RAISE EXCEPTION 'only an operator removes a trusted commit'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    DELETE FROM trusted_commits WHERE commit_id = p_commit RETURNING * INTO removed;
    IF removed.commit_id IS NULL THEN
        RETURN false;
    END IF;
    INSERT INTO audit_log (actor, table_name, action, old_row)
    VALUES (session_user, 'trusted_commits', 'DELETE', to_jsonb(removed));
    PERFORM calu_trust_notice('trusted_commits', 'remove', NULL, p_commit, NULL, NULL);
    RETURN true;
END
$$;

CREATE OR REPLACE FUNCTION public.calu_untrust_file(p_hash_or_path text) RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    AS $$
DECLARE
    removed integer;
    hashes  text[];
BEGIN
    IF NOT calu_caller_is_operator() THEN
        RAISE EXCEPTION 'only an operator removes a trusted file'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    WITH gone AS (
        DELETE FROM trusted_files
         WHERE content_sha256 = p_hash_or_path OR path = p_hash_or_path
        RETURNING *
    ), logged AS (
        INSERT INTO audit_log (actor, table_name, action, old_row)
        SELECT session_user, 'trusted_files', 'DELETE', to_jsonb(gone) FROM gone
        RETURNING 1
    )
    SELECT (SELECT count(*) FROM logged), (SELECT array_agg(content_sha256) FROM gone)
      INTO removed, hashes;
    IF removed > 0 THEN
        PERFORM calu_trust_notice(
            'trusted_files', 'remove', CASE WHEN removed = 1 THEN hashes[1] END, NULL, NULL,
            removed);
    END IF;
    RETURN removed;
END
$$;
