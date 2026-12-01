-- The setting `honesty.check_command_edits` is now `changes.check_command_edits`
-- (2026-12-01, the owner's choice): it also applies while `honesty.mode` is "off".
--
-- A stored value moves along, in the global settings and in each project's. A settings row
-- without the old key is left as it is.

UPDATE config
   SET value = jsonb_set(
           value #- '{honesty,check_command_edits}',
           '{changes}',
           coalesce(value -> 'changes', '{}'::jsonb)
               || jsonb_build_object(
                      'check_command_edits', value #> '{honesty,check_command_edits}'))
 WHERE key = 'settings'
   AND jsonb_typeof(value) = 'object'
   AND value #> '{honesty,check_command_edits}' IS NOT NULL;
