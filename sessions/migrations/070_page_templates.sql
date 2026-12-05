-- Page templates (docs/pages.md, "Templates"; the related change): a page a company keeps as the template for a line of work
-- (`{"line": "<line key>"}`) or a call series (`{"series": "<name>"}`). A page made from one is a fork of it
-- (`forked_from`, the link graph), with its own versions; the template stays as it is. One column, no data change.
ALTER TABLE page ADD COLUMN template_for jsonb CHECK (template_for IS NULL OR (jsonb_typeof(template_for) = 'object'
    AND ((template_for ? 'line' AND NOT template_for ? 'series') OR (template_for ? 'series' AND NOT template_for ? 'line'))));
CREATE INDEX page_templates ON page (tenant_id) WHERE template_for IS NOT NULL AND deleted_at IS NULL;
