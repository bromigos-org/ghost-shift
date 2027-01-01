-- NULL marks lessons created before renewal tracking.
ALTER TABLE lesson
    ADD COLUMN renew_by date,
    ADD COLUMN fire_count bigint,
    ADD CONSTRAINT lesson_renewal_metadata CHECK (
        (renew_by IS NULL AND fire_count IS NULL)
        OR (renew_by IS NOT NULL AND fire_count IS NOT NULL AND fire_count >= 0)
    );
