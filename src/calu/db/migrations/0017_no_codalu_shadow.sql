-- codalu's shadow mode is gone (requirement 125): `honesty.codalu.mode` has the values "off",
-- "outline" and "enforce", and "enforce" is the default.
--
-- A stored "shadow" is removed from the global settings and from each project's, so the
-- default applies there. The log of the comparisons has no reader any more; it held paths and
-- names of code and is dropped.

UPDATE config
   SET value = value #- '{honesty,codalu,mode}'
 WHERE key = 'settings'
   AND jsonb_typeof(value) = 'object'
   AND value #>> '{honesty,codalu,mode}' = 'shadow';

DROP TABLE IF EXISTS public.codalu_shadow;
