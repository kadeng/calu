-- Whether anybody judged a step (2026-12-04, the owner's request): false for a "pass" of the
-- level without checkers (auto_escalate.unchecked), which skipped the check, so the approval
-- was Claude Code's own. The clients show "UNJUDGED" instead of "PASS" for it
-- (calu.gate.Decided.judged).
--
-- NULL for the steps recorded before this column and for a step not decided yet; readers
-- take NULL as judged.

ALTER TABLE steps ADD COLUMN judged boolean;
