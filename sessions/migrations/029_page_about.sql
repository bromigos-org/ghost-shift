-- Pages found by what they are about, and edited widget by widget (docs/pages.md, "Recall and edit"):
-- a page's one line about it and a few topic words, from its latest
-- version, so "the signups dashboard from Tuesday's call" is a search over
-- the title, the line and the words, by the call's date. Additive.

ALTER TABLE page ADD COLUMN about text CHECK (length(about) <= 200);
ALTER TABLE page ADD COLUMN topics text[] NOT NULL DEFAULT '{}' CHECK (cardinality(topics) <= 8);
CREATE INDEX page_topics ON page USING gin (topics);

-- Which run or edit made each version (one agent run, or one person's save,
-- is one checkpoint that can be undone as a unit): `run:<run>.<attempt>`
-- for VECTOR's desk, `edit:<key>` for a person's save.
ALTER TABLE page_version ADD COLUMN checkpoint text CHECK (length(checkpoint) <= 80);
CREATE INDEX page_version_checkpoint ON page_version (tenant_id, page_id, checkpoint);

-- What VECTOR changed and gave way on (a person had changed the same widget):
-- widget id -> {widget: VECTOR's version, by, at}, shown beside that widget
-- as "VECTOR also changed this" until the widget changes again.
ALTER TABLE page ADD COLUMN set_aside jsonb NOT NULL DEFAULT '{}';
