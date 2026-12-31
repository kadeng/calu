-- ARC, agent relay chat (45923e43:agent/records/notes/arc-design.md, section 4; requirement 94).
--
-- Channels through which the main agents of Claude Code conversations and people exchange
-- short lines of text. The database stores and relays: every participant reads and writes
-- these three tables through `calu.arc.store`, and nothing talks to another process.
--
--   arc_channels   a named room, `#calu-dev`; archived by a person, reopened by the next join
--   arc_members    a conversation (Claude's session id, so a resume keeps the membership) or
--                  a person, in one channel under one nick; a row stays after the member left
--   arc_messages   a line a member posted, or an event the channel records; `id` is the order
--
-- The table enforces the forms and the upper bound of a message's length (1,000 characters;
-- the setting `arc.max_chars` is 400 by default), so a client that skips the module cannot
-- store a longer line or one with a control character.
--
-- Two notifications, both hints (`calu.db.notify`): `arc_message` with `{channel_id, id}`
-- after each new message, and `arc_changed` with `{table}` after a change of the channels
-- or of the members' nick, `wake` or membership. A member's `read_through` moves with every
-- delivery and announces nothing.
--
-- The rows are not audited (`calu_audit` announces `config_changed`, and every session
-- reads its settings again after that): `created_by`, `joined_by` and `left_by` name who
-- did it, and the events are messages of the channel.
--
-- The ids of one channel's messages must be committed in their order, because a reader
-- remembers the last id it saw. `calu.arc.store` therefore locks the channel's row before
-- it inserts a message.

CREATE TABLE public.arc_channels (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name text NOT NULL UNIQUE,
    topic text NOT NULL DEFAULT '',
    created_at timestamp with time zone NOT NULL DEFAULT now(),
    created_by text NOT NULL,
    archived_at timestamp with time zone,
    archived_by text,
    CONSTRAINT arc_channels_name_check CHECK (name ~ '^#[a-z0-9_-]{1,32}$'),
    CONSTRAINT arc_channels_topic_check
        CHECK (length(topic) <= 1000 AND topic !~ '[[:cntrl:]]'),
    CONSTRAINT arc_channels_created_by_check CHECK (created_by <> ''),
    CONSTRAINT arc_channels_archived_check
        CHECK ((archived_at IS NULL) = (archived_by IS NULL))
);

CREATE TABLE public.arc_members (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    channel_id bigint NOT NULL REFERENCES public.arc_channels(id) ON DELETE CASCADE,
    nick text NOT NULL,
    kind text NOT NULL,
    conversation text,
    user_name text,
    wake text NOT NULL DEFAULT 'mention',
    read_through bigint NOT NULL DEFAULT 0,
    joined_at timestamp with time zone NOT NULL DEFAULT now(),
    joined_by text NOT NULL,
    left_at timestamp with time zone,
    left_by text,
    CONSTRAINT arc_members_nick_check CHECK (nick ~ '^[a-z0-9_-]{1,24}$'),
    CONSTRAINT arc_members_kind_check CHECK (
        (kind = 'agent' AND conversation IS NOT NULL AND conversation <> ''
            AND user_name IS NULL)
        OR (kind = 'user' AND user_name IS NOT NULL AND user_name <> ''
            AND conversation IS NULL)),
    CONSTRAINT arc_members_wake_check CHECK (wake IN ('off', 'mention', 'all')),
    CONSTRAINT arc_members_joined_by_check CHECK (joined_by <> ''),
    CONSTRAINT arc_members_left_check CHECK ((left_at IS NULL) = (left_by IS NULL))
);

-- Among the members that have not left: one nick per channel, and a conversation or a
-- person is in a channel once.
CREATE UNIQUE INDEX arc_members_open_nick ON public.arc_members (channel_id, nick)
    WHERE left_at IS NULL;
CREATE UNIQUE INDEX arc_members_open_conversation
    ON public.arc_members (channel_id, conversation)
    WHERE left_at IS NULL AND conversation IS NOT NULL;
CREATE UNIQUE INDEX arc_members_open_user ON public.arc_members (channel_id, user_name)
    WHERE left_at IS NULL AND user_name IS NOT NULL;
CREATE INDEX arc_members_by_conversation ON public.arc_members (conversation)
    WHERE left_at IS NULL;

CREATE TABLE public.arc_messages (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    channel_id bigint NOT NULL REFERENCES public.arc_channels(id) ON DELETE CASCADE,
    member_id bigint REFERENCES public.arc_members(id) ON DELETE SET NULL,
    nick text NOT NULL,
    sender text NOT NULL,
    kind text NOT NULL,
    text text NOT NULL,
    created_at timestamp with time zone NOT NULL DEFAULT now(),
    CONSTRAINT arc_messages_nick_check CHECK (nick <> ''),
    CONSTRAINT arc_messages_sender_check CHECK (sender IN ('agent', 'user')),
    CONSTRAINT arc_messages_kind_check
        CHECK (kind IN ('say', 'me', 'join', 'part', 'topic', 'nick', 'notice')),
    CONSTRAINT arc_messages_text_check
        CHECK (length(text) <= 1000 AND text !~ '[[:cntrl:]]')
);

CREATE INDEX arc_messages_by_channel ON public.arc_messages (channel_id, id);
CREATE INDEX arc_messages_by_time ON public.arc_messages (created_at);

CREATE FUNCTION public.calu_arc_message_notify() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    PERFORM pg_notify('arc_message',
        json_build_object('channel_id', NEW.channel_id, 'id', NEW.id)::text);
    RETURN NULL;
END
$$;

CREATE FUNCTION public.calu_arc_changed_notify() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    PERFORM pg_notify('arc_changed', json_build_object('table', TG_TABLE_NAME)::text);
    RETURN NULL;
END
$$;

CREATE TRIGGER arc_messages_notify AFTER INSERT ON public.arc_messages
    FOR EACH ROW EXECUTE FUNCTION public.calu_arc_message_notify();

CREATE TRIGGER arc_channels_notify AFTER INSERT OR DELETE OR UPDATE ON public.arc_channels
    FOR EACH STATEMENT EXECUTE FUNCTION public.calu_arc_changed_notify();

CREATE TRIGGER arc_members_notify
    AFTER INSERT OR DELETE OR UPDATE OF nick, wake, left_at ON public.arc_members
    FOR EACH STATEMENT EXECUTE FUNCTION public.calu_arc_changed_notify();

GRANT ALL ON FUNCTION public.calu_arc_message_notify() TO calu_admin;
GRANT ALL ON FUNCTION public.calu_arc_changed_notify() TO calu_admin;

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.arc_channels TO calu_admin;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.arc_members TO calu_admin;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.arc_messages TO calu_admin;
