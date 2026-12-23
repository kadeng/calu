-- What a checkout still has to settle in code honesty when a session ends: the open marks and
-- the units to judge again (calu.store.open_honesty).
--
-- A session kept both in memory only. A file that differs from the trusted commit is reviewed by
-- the next session anyway, but a mark on a file that did not change was gone after a restart: a
-- caller whose documentation stopped being true because the function it calls changed. The state
-- was clean then, and the next commit was certified as trusted for good.
--
-- `checkout` is "<host name>:<root directory>". `item` holds the fields of
-- `calu.store.open_honesty.OpenItem`; its paths count from the checkout's root.

CREATE TABLE public.open_honesty (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    checkout text NOT NULL,
    item jsonb NOT NULL,
    session_id uuid REFERENCES public.sessions(id) ON DELETE SET NULL,
    stored_at timestamp with time zone NOT NULL DEFAULT now(),
    CONSTRAINT open_honesty_checkout_check CHECK (checkout <> '')
);

CREATE INDEX open_honesty_checkout ON public.open_honesty (checkout);

COMMENT ON TABLE public.open_honesty IS 'Open honesty marks and units to judge again, per checkout; a row is deleted when its item is settled';

GRANT SELECT, INSERT, DELETE ON TABLE public.open_honesty TO calu_admin;
GRANT SELECT ON TABLE public.open_honesty TO calu_operator;
