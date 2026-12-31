-- The chat messages a session has queued and the agent has not read (the owner, 2026-12-31).
--
-- Until now they were in the memory of the session's process only, so a restart of `calu serve`
-- lost them. A session writes the whole list whenever it changes. A resume of the conversation
-- reads it from the newest row that holds one and puts the messages back into its queue.
-- NULL: the run's queue never changed, so an earlier row may hold the list. []: all were read.

ALTER TABLE public.sessions ADD COLUMN queued_messages jsonb;

COMMENT ON COLUMN public.sessions.queued_messages IS 'Chat messages for the main agent that it has not read yet, oldest first, each {"text", "images"}; a resume of the conversation takes them over. NULL: this run never had any';

GRANT UPDATE(queued_messages) ON TABLE public.sessions TO calu_session;
