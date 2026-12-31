-- Dev containers that joined the local database's network (45923e43:agent/records/notes/dev-containers-design.md,
-- section 5.2, step 7).
--
-- One row per container and host: `calu container join NAME` on the host writes it, and
-- writes it again (a new id and time) when it is run once more; `calu container list` reads
-- it. `id` is Docker's container id, `host` the name of the machine whose Docker runs it. The
-- row holds no secret.
--
-- Every change is audited and announced as `config_changed`, like a setting.

CREATE TABLE public.containers (
    host text NOT NULL,
    name text NOT NULL,
    id text NOT NULL,
    joined_at timestamp with time zone NOT NULL DEFAULT now(),
    PRIMARY KEY (host, name),
    CONSTRAINT containers_host_check CHECK (host <> ''),
    CONSTRAINT containers_name_check CHECK (name <> ''),
    CONSTRAINT containers_id_check CHECK (id ~ '^[0-9a-f]{12,64}$')
);

CREATE TRIGGER containers_audit AFTER INSERT OR DELETE OR UPDATE
    ON public.containers FOR EACH ROW EXECUTE FUNCTION public.calu_audit();

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.containers TO calu_admin;
