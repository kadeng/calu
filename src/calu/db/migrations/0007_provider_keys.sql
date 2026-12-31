-- Checker keys through the database (45923e43:agent/records/notes/dev-containers-design.md, section 14).
--
-- One row per provider key (`ANTHROPIC_API_KEY` and the names of `calu.config.PROVIDER_KEYS`;
-- `calu.keys` checks the name). `entry` is what an entry of the credential store holds: the
-- key encrypted with a key that Argon2id derives from the calu user password, AES-GCM with the
-- name as associated data (`calu.credentials.encrypt_entry`). Nothing but the name is stored in
-- plain text, so the table, a dump of it and the audit log never hold a key. A row that does
-- not decrypt with the user password is refused by the process that reads it.
--
-- Every change is audited and announced as `config_changed`, like a setting.

CREATE TABLE public.secrets (
    name text PRIMARY KEY,
    entry jsonb NOT NULL,
    set_at timestamp with time zone NOT NULL DEFAULT now(),
    set_by text NOT NULL,
    CONSTRAINT secrets_name_check CHECK (name ~ '^[A-Z][A-Z0-9_]*$'),
    CONSTRAINT secrets_entry_check CHECK (
        jsonb_typeof(entry) = 'object' AND entry ->> 'kdf' = 'argon2id'
        AND entry ? 'ciphertext' AND NOT entry ? 'secret'),
    CONSTRAINT secrets_set_by_check CHECK (set_by <> '')
);

CREATE TRIGGER secrets_audit AFTER INSERT OR DELETE OR UPDATE
    ON public.secrets FOR EACH ROW EXECUTE FUNCTION public.calu_audit();

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.secrets TO calu_admin;
