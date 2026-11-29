-- The default token limits of the checkers were raised by half (2026-11-29, the owner's
-- request): one answer 8,000 -> 12,000 tokens, all answers of a check 24,000 -> 36,000; for
-- the changeset checker 32,000 -> 48,000 and 240,000 -> 360,000.
--
-- A row that still holds exactly the old defaults gets the new ones. A row whose limits
-- somebody set is left as it is.

ALTER TABLE checker_types ALTER COLUMN output_tokens_limit SET DEFAULT 36000;

UPDATE checker_types SET output_tokens_limit = 36000
 WHERE name <> 'changeset' AND output_tokens_limit = 24000;
UPDATE checker_types SET max_tokens = 12000
 WHERE name <> 'changeset' AND max_tokens = 8000;
UPDATE checker_types SET output_tokens_limit = 360000
 WHERE name = 'changeset' AND output_tokens_limit = 240000;
UPDATE checker_types SET max_tokens = 48000
 WHERE name = 'changeset' AND max_tokens = 32000;
