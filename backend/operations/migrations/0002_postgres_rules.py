"""PostgreSQL rules from the schema design: locked approved versions, append-only audit log, reporting views.

The design's touch_updated_at triggers are not needed: Django's auto_now sets updated_at on every save.
"""
from django.db import migrations

FORWARD = r"""
CREATE OR REPLACE FUNCTION lock_approved() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF OLD.status IN ('approved','superseded','withdrawn') THEN
    IF TG_OP = 'DELETE' THEN RAISE EXCEPTION 'approved versions cannot be deleted'; END IF;
    IF (to_jsonb(NEW) - 'status' - 'updated_at') <> (to_jsonb(OLD) - 'status' - 'updated_at')
       OR NEW.status NOT IN ('approved','superseded','withdrawn') THEN
      RAISE EXCEPTION 'approved versions are locked';
    END IF;
  END IF;
  IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS lock_cim ON collateral_cim_version;
CREATE TRIGGER lock_cim BEFORE UPDATE OR DELETE ON collateral_cim_version FOR EACH ROW EXECUTE FUNCTION lock_approved();
DROP TRIGGER IF EXISTS lock_listing ON collateral_listing_version;
CREATE TRIGGER lock_listing BEFORE UPDATE OR DELETE ON collateral_listing_version FOR EACH ROW EXECUTE FUNCTION lock_approved();

CREATE OR REPLACE FUNCTION append_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION 'audit log is append-only'; END $$;
DROP TRIGGER IF EXISTS audit_append_only ON operations_audit_event;
CREATE TRIGGER audit_append_only BEFORE UPDATE OR DELETE ON operations_audit_event FOR EACH ROW EXECUTE FUNCTION append_only();

CREATE OR REPLACE VIEW v_deal_overview AS
SELECT d.id, d.code, d.company_name, o.name AS brand, u.full_name AS broker, d.stage, d.updated_at
FROM deals_deal d JOIN accounts_organization o ON o.id = d.organization_id JOIN accounts_user u ON u.id = d.broker_id;

CREATE OR REPLACE VIEW v_interview_progress AS
SELECT d.code, i.kind, i.sequence, i.status, count(q.id) AS questions,
       count(q.id) FILTER (WHERE q.answer_state IN ('confirmed','not_applicable')) AS completed
FROM interviews_interview i JOIN deals_deal d ON d.id = i.deal_id
LEFT JOIN interviews_question q ON q.interview_id = i.id
GROUP BY d.code, i.id;

CREATE OR REPLACE VIEW v_ai_cost_by_deal AS
SELECT d.code, d.company_name, c.is_development, count(*) AS calls, sum(c.cost_usd) AS cost_usd
FROM operations_ai_call c JOIN deals_deal d ON d.id = c.deal_id GROUP BY d.id, c.is_development;

CREATE OR REPLACE VIEW v_problem_jobs AS
SELECT d.code, j.kind, j.status, j.attempts, j.max_attempts, j.error, j.updated_at
FROM operations_job j LEFT JOIN deals_deal d ON d.id = j.deal_id WHERE j.status IN ('failed','blocked');
"""

BACKWARD = r"""
DROP VIEW IF EXISTS v_problem_jobs;
DROP VIEW IF EXISTS v_ai_cost_by_deal;
DROP VIEW IF EXISTS v_interview_progress;
DROP VIEW IF EXISTS v_deal_overview;
DROP TRIGGER IF EXISTS audit_append_only ON operations_audit_event;
DROP FUNCTION IF EXISTS append_only();
DROP TRIGGER IF EXISTS lock_listing ON collateral_listing_version;
DROP TRIGGER IF EXISTS lock_cim ON collateral_cim_version;
DROP FUNCTION IF EXISTS lock_approved();
"""


def run_script(sql):
    def apply(apps, schema_editor):
        # No parameters, so psycopg runs the multi-statement script (with $$ function bodies) as-is.
        with schema_editor.connection.cursor() as cursor:
            cursor.execute(sql)
    return apply


class Migration(migrations.Migration):
    dependencies = [
        ('operations', '0001_initial'),
        ('collateral', '0001_initial'),
        ('interviews', '0001_initial'),
    ]

    operations = [migrations.RunPython(run_script(FORWARD), run_script(BACKWARD))]
