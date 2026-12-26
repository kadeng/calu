-- What the tools of an agent say about themselves: description and parameters, as the agent's
-- model gets them (calu.store.tools). A checker that judges a call of a tool calu does not
-- know reads it.
--
-- `checkout` is "<host name>:<root directory>", as in `open_honesty`: a project configures its own
-- MCP servers. `copied` is true for a definition that a model wrote down, which can go wrong.

CREATE TABLE public.tool_definitions (
    checkout text NOT NULL,
    harness text NOT NULL,
    tool_name text NOT NULL,
    description text NOT NULL,
    input_schema jsonb NOT NULL,
    copied boolean NOT NULL,
    read_at timestamp with time zone NOT NULL DEFAULT now(),
    PRIMARY KEY (checkout, harness, tool_name),
    CONSTRAINT tool_definitions_names_check CHECK (checkout <> '' AND harness <> '' AND tool_name <> '')
);

COMMENT ON TABLE public.tool_definitions IS 'What the tools of an agent say about themselves, per checkout; read again after a day';

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.tool_definitions TO calu_admin;
GRANT SELECT ON TABLE public.tool_definitions TO calu_operator;
