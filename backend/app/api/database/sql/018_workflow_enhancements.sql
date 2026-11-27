ALTER TABLE documents
    ADD COLUMN IF NOT EXISTS building_id BIGINT REFERENCES buildings(id) ON DELETE SET NULL;

CREATE TABLE IF NOT EXISTS employee_vacations (
    id BIGSERIAL PRIMARY KEY,
    employee_id BIGINT NOT NULL REFERENCES employees(id) ON DELETE CASCADE,
    starts_on DATE NOT NULL,
    ends_on DATE NOT NULL,
    deputy_fio TEXT NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT NOW(),
    CONSTRAINT employee_vacations_period CHECK (ends_on >= starts_on)
);

CREATE INDEX IF NOT EXISTS idx_employee_vacations_employee_dates
    ON employee_vacations(employee_id, starts_on, ends_on);

ALTER TABLE omsu_vacations
    ADD COLUMN IF NOT EXISTS deputy TEXT,
    ADD COLUMN IF NOT EXISTS order_number TEXT;

UPDATE omsu_vacations v
SET deputy = r.deputy
FROM omsu_representatives r
WHERE v.representative_id = r.id
  AND v.deputy IS NULL
  AND r.deputy IS NOT NULL;
