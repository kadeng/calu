-- A step's checker runs and escalations are looked up by the step: by the settings page and
-- `calu checker stats` for every step, by a session's page for the steps it shows, and by the
-- foreign keys when a session is deleted. Without an index each lookup reads the whole table.

CREATE INDEX checker_runs_step ON public.checker_runs USING btree (step_id);
CREATE INDEX escalations_step ON public.escalations USING btree (step_id);
