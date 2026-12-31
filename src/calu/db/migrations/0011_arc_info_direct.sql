-- ARC: information about members and direct messages (45923e43:agent/records/notes/arc-design.md,
-- section 15; the owner, 2026-12-04).
--
--   arc_members.extra          a JSON object a member or a person attached to the membership,
--                              shown by `/info` as text and never interpreted; at most 2,048
--                              characters as JSON text
--   arc_messages.to_member_id  the recipient of a direct message (kind 'msg'), a member of the
--                              same channel; NULL for every other message
--
-- A direct message is delivered only to its recipient's session. It is not private from
-- people: whoever holds calu's login reads the database.

ALTER TABLE public.arc_members ADD COLUMN extra jsonb NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE public.arc_members ADD CONSTRAINT arc_members_extra_check
    CHECK (jsonb_typeof(extra) = 'object' AND length(extra::text) <= 2048);

ALTER TABLE public.arc_messages
    ADD COLUMN to_member_id bigint REFERENCES public.arc_members(id) ON DELETE CASCADE;
ALTER TABLE public.arc_messages DROP CONSTRAINT arc_messages_kind_check;
ALTER TABLE public.arc_messages ADD CONSTRAINT arc_messages_kind_check
    CHECK (kind IN ('say', 'me', 'msg', 'join', 'part', 'topic', 'nick', 'notice'));
ALTER TABLE public.arc_messages ADD CONSTRAINT arc_messages_direct_check
    CHECK ((kind = 'msg') = (to_member_id IS NOT NULL));
CREATE INDEX arc_messages_to_member ON public.arc_messages (to_member_id)
    WHERE to_member_id IS NOT NULL;

-- A change of a member's information is announced like a change of its nick or wake.
DROP TRIGGER arc_members_notify ON public.arc_members;
CREATE TRIGGER arc_members_notify
    AFTER INSERT OR DELETE OR UPDATE OF nick, wake, left_at, extra ON public.arc_members
    FOR EACH STATEMENT EXECUTE FUNCTION public.calu_arc_changed_notify();
