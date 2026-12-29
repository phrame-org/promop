# The patient_info compatibility view selects these columns and Postgres
# refuses to alter the type of a column a view depends on. Drop the view before
# the ALTERs and rebuild it with its exact column list, owner and grants,
# following 0151/0328.

from django.db import migrations, models


_VIEW_COLUMN_EXPR = """
        SELECT a.attname AS name,
               a.attnum  AS attnum,
               CASE WHEN EXISTS (
                        SELECT 1 FROM pg_attribute t
                         WHERE t.attrelid = to_regclass('public.patient_record')
                           AND t.attname = a.attname
                           AND t.attnum > 0
                           AND NOT t.attisdropped)
                    THEN quote_ident(a.attname)
                    ELSE format('NULL::%s AS %I',
                                format_type(a.atttypid, a.atttypmod), a.attname)
               END AS expr
          FROM pg_attribute a
         WHERE a.attrelid = to_regclass('public.patient_info')
           AND a.attnum > 0
           AND NOT a.attisdropped
"""

# Not every view column is backed by a table column, 0138 replaced `status` with
# a typed NULL literal. Reproduce those as literals, not bare identifiers.
DROP_VIEW_SQL = f"""
DO $$
DECLARE
    v_col_list text;
BEGIN
    IF to_regclass('public.patient_info') IS NULL THEN
        RAISE NOTICE 'patient_info view not found; nothing to drop';
        RETURN;
    END IF;

    CREATE TEMP TABLE _patient_info_rebuild (
        col_list   text,
        view_owner text,
        view_acl   aclitem[]
    ) ON COMMIT DROP;

    SELECT string_agg(v.expr, ', ' ORDER BY v.attnum)
      INTO v_col_list
      FROM ({_VIEW_COLUMN_EXPR}) AS v;

    INSERT INTO _patient_info_rebuild (col_list, view_owner, view_acl)
    SELECT v_col_list, pg_get_userbyid(c.relowner), c.relacl
      FROM pg_class c
     WHERE c.oid = to_regclass('public.patient_info');

    EXECUTE 'DROP VIEW public.patient_info';
END
$$;
"""

CREATE_VIEW_SQL = """
DO $$
DECLARE
    col_list   text;
    view_acl   aclitem[];
    view_owner text;
    stmt       text;
BEGIN
    IF to_regclass('pg_temp._patient_info_rebuild') IS NULL THEN
        RAISE NOTICE 'no captured patient_info definition; nothing to rebuild';
        RETURN;
    END IF;

    SELECT r.col_list, r.view_owner, r.view_acl
      INTO col_list, view_owner, view_acl
      FROM _patient_info_rebuild r
     LIMIT 1;

    IF col_list IS NULL THEN
        RAISE NOTICE 'captured patient_info column list is empty; nothing to rebuild';
        RETURN;
    END IF;

    EXECUTE format(
        'CREATE VIEW public.patient_info AS SELECT %s FROM public.patient_record',
        col_list);

    IF EXISTS (SELECT 1 FROM pg_proc WHERE proname = 'patient_info_readonly') THEN
        EXECUTE '
            CREATE TRIGGER patient_info_readonly_trigger
            INSTEAD OF INSERT OR UPDATE OR DELETE ON public.patient_info
            FOR EACH ROW EXECUTE FUNCTION patient_info_readonly()';
    ELSE
        RAISE WARNING 'patient_info: patient_info_readonly() missing; view left without its read-only trigger';
    END IF;

    BEGIN
        IF view_owner IS NOT NULL AND view_owner <> current_user THEN
            EXECUTE format('ALTER VIEW public.patient_info OWNER TO %I', view_owner);
        END IF;
    EXCEPTION WHEN OTHERS THEN
        RAISE WARNING 'patient_info: could not restore owner %: %', view_owner, SQLERRM;
    END;

    IF view_acl IS NOT NULL THEN
        FOR stmt IN
            SELECT format('GRANT %s ON public.patient_info TO %s%s',
                          a.privilege_type,
                          CASE WHEN a.grantee = 0
                               THEN 'PUBLIC'
                               ELSE quote_ident(pg_get_userbyid(a.grantee))
                          END,
                          CASE WHEN a.is_grantable
                               THEN ' WITH GRANT OPTION'
                               ELSE ''
                          END)
              FROM aclexplode(view_acl) a
        LOOP
            BEGIN
                EXECUTE stmt;
            EXCEPTION WHEN OTHERS THEN
                RAISE WARNING 'patient_info: could not restore grant (%): %', stmt, SQLERRM;
            END;
        END LOOP;
    END IF;
END
$$;
"""


class Migration(migrations.Migration):

    dependencies = [
        ("omop_core", "0428_mint_other_chemotherapy_4459"),
    ]

    operations = [
        migrations.RunSQL(sql=DROP_VIEW_SQL, reverse_sql=CREATE_VIEW_SQL),
        migrations.AlterField(
            model_name="patientrecord",
            name="albumin_corrected_serum_calcium_level",
            field=models.DecimalField(
                blank=True, decimal_places=5, max_digits=13, null=True
            ),
        ),
        migrations.AlterField(
            model_name="patientrecord",
            name="albumin_level",
            field=models.DecimalField(
                blank=True, decimal_places=5, max_digits=13, null=True
            ),
        ),
        migrations.AlterField(
            model_name="patientrecord",
            name="hemoglobin_level",
            field=models.DecimalField(
                blank=True, decimal_places=5, max_digits=13, null=True
            ),
        ),
        migrations.AlterField(
            model_name="patientrecord",
            name="ionized_calcium_level",
            field=models.DecimalField(
                blank=True, decimal_places=5, max_digits=13, null=True
            ),
        ),
        migrations.AlterField(
            model_name="patientrecord",
            name="serum_bilirubin_level_total",
            field=models.DecimalField(
                blank=True, decimal_places=5, max_digits=13, null=True
            ),
        ),
        migrations.AlterField(
            model_name="patientrecord",
            name="serum_calcium_level",
            field=models.DecimalField(
                blank=True, decimal_places=5, max_digits=13, null=True
            ),
        ),
        migrations.AlterField(
            model_name="patientrecord",
            name="serum_creatinine_level",
            field=models.DecimalField(
                blank=True, decimal_places=5, max_digits=13, null=True
            ),
        ),
        migrations.AlterField(
            model_name="patientrecordprovisional",
            name="albumin_corrected_serum_calcium_level",
            field=models.DecimalField(
                blank=True, decimal_places=5, max_digits=13, null=True
            ),
        ),
        migrations.AlterField(
            model_name="patientrecordprovisional",
            name="albumin_level",
            field=models.DecimalField(
                blank=True, decimal_places=5, max_digits=13, null=True
            ),
        ),
        migrations.AlterField(
            model_name="patientrecordprovisional",
            name="hemoglobin_level",
            field=models.DecimalField(
                blank=True, decimal_places=5, max_digits=13, null=True
            ),
        ),
        migrations.AlterField(
            model_name="patientrecordprovisional",
            name="ionized_calcium_level",
            field=models.DecimalField(
                blank=True, decimal_places=5, max_digits=13, null=True
            ),
        ),
        migrations.AlterField(
            model_name="patientrecordprovisional",
            name="serum_bilirubin_level_total",
            field=models.DecimalField(
                blank=True, decimal_places=5, max_digits=13, null=True
            ),
        ),
        migrations.AlterField(
            model_name="patientrecordprovisional",
            name="serum_calcium_level",
            field=models.DecimalField(
                blank=True, decimal_places=5, max_digits=13, null=True
            ),
        ),
        migrations.AlterField(
            model_name="patientrecordprovisional",
            name="serum_creatinine_level",
            field=models.DecimalField(
                blank=True, decimal_places=5, max_digits=13, null=True
            ),
        ),
        migrations.RunSQL(sql=CREATE_VIEW_SQL, reverse_sql=DROP_VIEW_SQL),
    ]
