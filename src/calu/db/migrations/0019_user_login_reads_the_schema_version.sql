-- `calu doctor --db` compares the applied migrations with the shipped ones. It runs with the
-- user login, which could not read the table: the doctor reported "permission denied" on every
-- database, and never a missing migration.

GRANT SELECT ON TABLE public.schema_migrations TO calu_admin;
