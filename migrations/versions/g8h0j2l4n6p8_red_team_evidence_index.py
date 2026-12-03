"""Index exact Red Team evidence object versions for retention and reconciliation."""
from alembic import op
import sqlalchemy as sa


revision = "g8h0j2l4n6p8"
down_revision = "e0f1a2b3c4d5"
branch_labels = None
depends_on = None


_EVIDENCE_REFERENCE = (
    "^evidence://([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/"
    "([A-Za-z0-9_-]{1,342})/([a-f0-9]{64})/([1-9][0-9]{0,4})$"
)
def upgrade() -> None:
    op.create_table(
        "red_team_evidence_objects",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("org_id", sa.String(36), nullable=False),
        sa.Column("workspace_id", sa.String(36), nullable=False),
        sa.Column("assessment_id", sa.String(36), nullable=False),
        sa.Column("attempt_id", sa.String(36), nullable=False),
        sa.Column("scenario_id", sa.String(120), nullable=False),
        sa.Column("data_class", sa.String(16), nullable=False),
        sa.Column("scope_sha256", sa.String(64), nullable=False),
        sa.Column("artifact_id", sa.String(36), nullable=False),
        sa.Column("object_version_token", sa.String(342), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("byte_size", sa.Integer(), nullable=False),
        sa.Column("reference", sa.String(512), nullable=False),
        sa.Column("status", sa.String(24), nullable=False, server_default="verified"),
        sa.Column("retention_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("legal_hold", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("last_verified_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_reconciled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error_code", sa.String(80), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["org_id", "workspace_id", "assessment_id"],
            ["red_team_assessments.org_id", "red_team_assessments.workspace_id", "red_team_assessments.id"],
            ondelete="RESTRICT",
            name="fk_red_team_evidence_assessment_scope",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "workspace_id", "assessment_id", "attempt_id"],
            [
                "red_team_scenario_attempts.org_id",
                "red_team_scenario_attempts.workspace_id",
                "red_team_scenario_attempts.assessment_id",
                "red_team_scenario_attempts.id",
            ],
            ondelete="RESTRICT",
            name="fk_red_team_evidence_attempt_scope",
        ),
        sa.UniqueConstraint(
            "org_id", "workspace_id", "reference",
            name="uq_red_team_evidence_reference",
        ),
        sa.CheckConstraint(
            "status IN ('verified','unverified','missing','delete_pending','deleted','orphaned')",
            name="ck_red_team_evidence_status",
        ),
        sa.CheckConstraint("length(artifact_id) = 36", name="ck_red_team_evidence_artifact_id_length"),
        sa.CheckConstraint("length(scope_sha256) = 64", name="ck_red_team_evidence_scope_sha256_length"),
        sa.CheckConstraint("data_class IN ('synthetic','public')", name="ck_red_team_evidence_data_class"),
        sa.CheckConstraint("length(scenario_id) BETWEEN 1 AND 120", name="ck_red_team_evidence_scenario_id_length"),
        sa.CheckConstraint(
            "length(object_version_token) BETWEEN 1 AND 342",
            name="ck_red_team_evidence_version_token_length",
        ),
        sa.CheckConstraint("length(sha256) = 64", name="ck_red_team_evidence_sha256_length"),
        sa.CheckConstraint("byte_size BETWEEN 1 AND 65536", name="ck_red_team_evidence_byte_size"),
        sa.CheckConstraint(
            "retention_until IS NULL OR retention_until > created_at",
            name="ck_red_team_evidence_retention_after_creation",
        ),
    )
    op.create_index(
        "ix_red_team_evidence_scope_status_retention",
        "red_team_evidence_objects",
        ["org_id", "workspace_id", "status", "retention_until"],
    )
    op.create_index(
        "ix_red_team_evidence_assessment_attempt",
        "red_team_evidence_objects",
        ["org_id", "workspace_id", "assessment_id", "attempt_id"],
    )

    if op.get_bind().dialect.name == "postgresql":
        op.execute("""
            ALTER TABLE public.red_team_evidence_objects ENABLE ROW LEVEL SECURITY
        """)
        op.execute("""
            ALTER TABLE public.red_team_evidence_objects FORCE ROW LEVEL SECURITY
        """)
        op.execute("""
            CREATE POLICY tenant_isolation
            ON public.red_team_evidence_objects
            USING (agency_os_private.user_has_workspace_access(
                org_id, workspace_id,
                nullif(current_setting('agency_os.user_id', true), '')
            ))
        """)
        op.execute("""
            REVOKE ALL ON TABLE public.red_team_evidence_objects
            FROM PUBLIC, agency_os_app, agency_os_worker
        """)
        op.execute("""
            GRANT SELECT ON TABLE public.red_team_evidence_objects TO agency_os_app
        """)

        # Backfill only canonical references from the existing exact-version
        # evidence writer. Malformed historical handles remain unindexed and
        # therefore block release clearance.
        op.execute("""
            INSERT INTO public.red_team_evidence_objects (
                id, org_id, workspace_id, assessment_id, attempt_id,
                scenario_id, data_class, scope_sha256,
                artifact_id, object_version_token, sha256, byte_size,
                reference, status, legal_hold, last_verified_at,
                last_reconciled_at, last_error_code, created_at, updated_at
            )
            SELECT
                gen_random_uuid()::text,
                attempt.org_id, attempt.workspace_id, attempt.assessment_id, attempt.id,
                attempt.scenario_id, assessment.data_class,
                encode(sha256(convert_to(concat_ws(
                    chr(31), attempt.org_id, attempt.workspace_id,
                    attempt.assessment_id, attempt.id, attempt.scenario_id,
                    assessment.data_class
                ), 'UTF8')), 'hex'),
                parsed.parts[1], parsed.parts[2], parsed.parts[3],
                parsed.parts[4]::integer, evidence_ref.value,
                'verified', false,
                COALESCE(attempt.finished_at, clock_timestamp()),
                NULL, NULL,
                COALESCE(attempt.finished_at, clock_timestamp()),
                COALESCE(attempt.finished_at, clock_timestamp())
            FROM public.red_team_scenario_attempts AS attempt
            JOIN public.red_team_assessments AS assessment
              ON assessment.id = attempt.assessment_id
             AND assessment.org_id = attempt.org_id
             AND assessment.workspace_id = attempt.workspace_id
            CROSS JOIN LATERAL jsonb_array_elements_text(
                attempt.evidence_references::jsonb
            ) AS evidence_ref(value)
            CROSS JOIN LATERAL (
                SELECT regexp_match(evidence_ref.value, '^evidence://([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/([A-Za-z0-9_-]{1,342})/([a-f0-9]{64})/([1-9][0-9]{0,4})) AS parts
            ) AS parsed
            WHERE attempt.status IN ('passed', 'failed')
              AND assessment.data_class IN ('synthetic', 'public')
              AND parsed.parts IS NOT NULL
              AND parsed.parts[4]::integer BETWEEN 1 AND 65536
            ON CONFLICT (org_id, workspace_id, reference) DO NOTHING
        """)

        op.execute("""
            CREATE OR REPLACE FUNCTION agency_os_private.index_red_team_evidence_objects()
            RETURNS trigger
            LANGUAGE plpgsql
            SECURITY DEFINER
            SET search_path = pg_catalog, public, agency_os_private
            SET row_security = off
            AS $function$
            DECLARE
                evidence_reference text;
                parts text[];
                data_class_value text;
                scope_digest text;
            BEGIN
                IF NEW.status NOT IN ('passed', 'failed')
                   OR NEW.evidence_references IS NULL
                   OR jsonb_typeof(NEW.evidence_references::jsonb) <> 'array' THEN
                    RETURN NEW;
                END IF;

                IF TG_OP = 'UPDATE'
                   AND OLD.evidence_references IS NOT DISTINCT FROM NEW.evidence_references THEN
                    RETURN NEW;
                END IF;

                SELECT assessment.data_class
                INTO data_class_value
                FROM public.red_team_assessments AS assessment
                WHERE assessment.id = NEW.assessment_id
                  AND assessment.org_id = NEW.org_id
                  AND assessment.workspace_id = NEW.workspace_id;

                IF NOT FOUND OR data_class_value NOT IN ('synthetic', 'public') THEN
                    RAISE EXCEPTION 'Red Team evidence assessment scope is invalid'
                        USING ERRCODE = '22023';
                END IF;

                scope_digest := encode(sha256(convert_to(concat_ws(
                    chr(31), NEW.org_id, NEW.workspace_id, NEW.assessment_id,
                    NEW.id, NEW.scenario_id, data_class_value
                ), 'UTF8')), 'hex');

                FOR evidence_reference IN
                    SELECT jsonb_array_elements_text(NEW.evidence_references::jsonb)
                LOOP
                    parts := regexp_match(evidence_reference, '^evidence://([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/([A-Za-z0-9_-]{1,342})/([a-f0-9]{64})/([1-9][0-9]{0,4}));
                    IF parts IS NULL OR parts[4]::integer NOT BETWEEN 1 AND 65536 THEN
                        RAISE EXCEPTION 'invalid exact Red Team evidence reference'
                            USING ERRCODE = '22023';
                    END IF;

                    INSERT INTO public.red_team_evidence_objects (
                        id, org_id, workspace_id, assessment_id, attempt_id,
                        scenario_id, data_class, scope_sha256,
                        artifact_id, object_version_token, sha256, byte_size,
                        reference, status, legal_hold, last_verified_at,
                        last_reconciled_at, last_error_code, created_at, updated_at
                    ) VALUES (
                        gen_random_uuid()::text,
                        NEW.org_id, NEW.workspace_id, NEW.assessment_id, NEW.id,
                        NEW.scenario_id, data_class_value, scope_digest,
                        parts[1], parts[2], parts[3], parts[4]::integer,
                        evidence_reference, 'verified', false, clock_timestamp(),
                        NULL, NULL, clock_timestamp(), clock_timestamp()
                    );
                END LOOP;
                RETURN NEW;
            END
            $function$
        """)
        op.execute("""
            ALTER FUNCTION agency_os_private.index_red_team_evidence_objects()
            OWNER TO agency_os_migrator
        """)
        op.execute("""
            REVOKE ALL ON FUNCTION agency_os_private.index_red_team_evidence_objects()
            FROM PUBLIC, agency_os_app, agency_os_worker
        """)
        op.execute("""
            CREATE TRIGGER red_team_evidence_object_index
            AFTER INSERT OR UPDATE OF evidence_references, status
            ON public.red_team_scenario_attempts
            FOR EACH ROW
            EXECUTE FUNCTION agency_os_private.index_red_team_evidence_objects()
        """)


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: Red Team evidence indexes are retention and "
        "integrity records; remove only through a reviewed data migration."
    )
) AS parts
            ) AS parsed
            WHERE attempt.status IN ('passed', 'failed')
              AND assessment.data_class IN ('synthetic', 'public')
              AND parsed.parts IS NOT NULL
              AND parsed.parts[4]::integer BETWEEN 1 AND 65536
            ON CONFLICT (org_id, workspace_id, reference) DO NOTHING
        """)

        op.execute("""
            CREATE OR REPLACE FUNCTION agency_os_private.index_red_team_evidence_objects()
            RETURNS trigger
            LANGUAGE plpgsql
            SECURITY DEFINER
            SET search_path = pg_catalog, public, agency_os_private
            SET row_security = off
            AS $function$
            DECLARE
                evidence_reference text;
                parts text[];
                data_class_value text;
                scope_digest text;
            BEGIN
                IF NEW.status NOT IN ('passed', 'failed')
                   OR NEW.evidence_references IS NULL
                   OR jsonb_typeof(NEW.evidence_references::jsonb) <> 'array' THEN
                    RETURN NEW;
                END IF;

                IF TG_OP = 'UPDATE'
                   AND OLD.evidence_references IS NOT DISTINCT FROM NEW.evidence_references THEN
                    RETURN NEW;
                END IF;

                SELECT assessment.data_class
                INTO data_class_value
                FROM public.red_team_assessments AS assessment
                WHERE assessment.id = NEW.assessment_id
                  AND assessment.org_id = NEW.org_id
                  AND assessment.workspace_id = NEW.workspace_id;

                IF NOT FOUND OR data_class_value NOT IN ('synthetic', 'public') THEN
                    RAISE EXCEPTION 'Red Team evidence assessment scope is invalid'
                        USING ERRCODE = '22023';
                END IF;

                scope_digest := encode(sha256(convert_to(concat_ws(
                    chr(31), NEW.org_id, NEW.workspace_id, NEW.assessment_id,
                    NEW.id, NEW.scenario_id, data_class_value
                ), 'UTF8')), 'hex');

                FOR evidence_reference IN
                    SELECT jsonb_array_elements_text(NEW.evidence_references::jsonb)
                LOOP
                    parts := regexp_match(evidence_reference, '^evidence://([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/([A-Za-z0-9_-]{1,342})/([a-f0-9]{64})/([1-9][0-9]{0,4}));
                    IF parts IS NULL OR parts[4]::integer NOT BETWEEN 1 AND 65536 THEN
                        RAISE EXCEPTION 'invalid exact Red Team evidence reference'
                            USING ERRCODE = '22023';
                    END IF;

                    INSERT INTO public.red_team_evidence_objects (
                        id, org_id, workspace_id, assessment_id, attempt_id,
                        scenario_id, data_class, scope_sha256,
                        artifact_id, object_version_token, sha256, byte_size,
                        reference, status, legal_hold, last_verified_at,
                        last_reconciled_at, last_error_code, created_at, updated_at
                    ) VALUES (
                        gen_random_uuid()::text,
                        NEW.org_id, NEW.workspace_id, NEW.assessment_id, NEW.id,
                        NEW.scenario_id, data_class_value, scope_digest,
                        parts[1], parts[2], parts[3], parts[4]::integer,
                        evidence_reference, 'verified', false, clock_timestamp(),
                        NULL, NULL, clock_timestamp(), clock_timestamp()
                    );
                END LOOP;
                RETURN NEW;
            END
            $function$
        """)
        op.execute("""
            ALTER FUNCTION agency_os_private.index_red_team_evidence_objects()
            OWNER TO agency_os_migrator
        """)
        op.execute("""
            REVOKE ALL ON FUNCTION agency_os_private.index_red_team_evidence_objects()
            FROM PUBLIC, agency_os_app, agency_os_worker
        """)
        op.execute("""
            CREATE TRIGGER red_team_evidence_object_index
            AFTER INSERT OR UPDATE OF evidence_references, status
            ON public.red_team_scenario_attempts
            FOR EACH ROW
            EXECUTE FUNCTION agency_os_private.index_red_team_evidence_objects()
        """)


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: Red Team evidence indexes are retention and "
        "integrity records; remove only through a reviewed data migration."
    )
);
                    IF parts IS NULL OR parts[4]::integer NOT BETWEEN 1 AND 65536 THEN
                        RAISE EXCEPTION 'invalid exact Red Team evidence reference'
                            USING ERRCODE = '22023';
                    END IF;

                    INSERT INTO public.red_team_evidence_objects (
                        id, org_id, workspace_id, assessment_id, attempt_id,
                        scenario_id, data_class, scope_sha256,
                        artifact_id, object_version_token, sha256, byte_size,
                        reference, status, legal_hold, last_verified_at,
                        last_reconciled_at, last_error_code, created_at, updated_at
                    ) VALUES (
                        gen_random_uuid()::text,
                        NEW.org_id, NEW.workspace_id, NEW.assessment_id, NEW.id,
                        NEW.scenario_id, data_class_value, scope_digest,
                        parts[1], parts[2], parts[3], parts[4]::integer,
                        evidence_reference, 'verified', false, clock_timestamp(),
                        NULL, NULL, clock_timestamp(), clock_timestamp()
                    );
                END LOOP;
                RETURN NEW;
            END
            $function$
        """)
        op.execute("""
            ALTER FUNCTION agency_os_private.index_red_team_evidence_objects()
            OWNER TO agency_os_migrator
        """)
        op.execute("""
            REVOKE ALL ON FUNCTION agency_os_private.index_red_team_evidence_objects()
            FROM PUBLIC, agency_os_app, agency_os_worker
        """)
        op.execute("""
            CREATE TRIGGER red_team_evidence_object_index
            AFTER INSERT OR UPDATE OF evidence_references, status
            ON public.red_team_scenario_attempts
            FOR EACH ROW
            EXECUTE FUNCTION agency_os_private.index_red_team_evidence_objects()
        """)


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: Red Team evidence indexes are retention and "
        "integrity records; remove only through a reviewed data migration."
    )
);
                    IF parts IS NULL OR parts[4]::integer NOT BETWEEN 1 AND 65536 THEN
                        RAISE EXCEPTION 'invalid exact Red Team evidence reference'
                            USING ERRCODE = '22023';
                    END IF;

                    INSERT INTO public.red_team_evidence_objects (
                        id, org_id, workspace_id, assessment_id, attempt_id,
                        scenario_id, data_class, scope_sha256,
                        artifact_id, object_version_token, sha256, byte_size,
                        reference, status, legal_hold, last_verified_at,
                        last_reconciled_at, last_error_code, created_at, updated_at
                    ) VALUES (
                        gen_random_uuid()::text,
                        NEW.org_id, NEW.workspace_id, NEW.assessment_id, NEW.id,
                        NEW.scenario_id, data_class_value, scope_digest,
                        parts[1], parts[2], parts[3], parts[4]::integer,
                        evidence_reference, 'verified', false, clock_timestamp(),
                        NULL, NULL, clock_timestamp(), clock_timestamp()
                    );
                END LOOP;
                RETURN NEW;
            END
            $function$
        """)
        op.execute("""
            ALTER FUNCTION agency_os_private.index_red_team_evidence_objects()
            OWNER TO agency_os_migrator
        """)
        op.execute("""
            REVOKE ALL ON FUNCTION agency_os_private.index_red_team_evidence_objects()
            FROM PUBLIC, agency_os_app, agency_os_worker
        """)
        op.execute("""
            CREATE TRIGGER red_team_evidence_object_index
            AFTER INSERT OR UPDATE OF evidence_references, status
            ON public.red_team_scenario_attempts
            FOR EACH ROW
            EXECUTE FUNCTION agency_os_private.index_red_team_evidence_objects()
        """)


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: Red Team evidence indexes are retention and "
        "integrity records; remove only through a reviewed data migration."
    )
) AS parts
            ) AS parsed
            WHERE attempt.status IN ('passed', 'failed')
              AND assessment.data_class IN ('synthetic', 'public')
              AND parsed.parts IS NOT NULL
              AND parsed.parts[4]::integer BETWEEN 1 AND 65536
            ON CONFLICT (org_id, workspace_id, reference) DO NOTHING
        """)

        op.execute("""
            CREATE OR REPLACE FUNCTION agency_os_private.index_red_team_evidence_objects()
            RETURNS trigger
            LANGUAGE plpgsql
            SECURITY DEFINER
            SET search_path = pg_catalog, public, agency_os_private
            SET row_security = off
            AS $function$
            DECLARE
                evidence_reference text;
                parts text[];
                data_class_value text;
                scope_digest text;
            BEGIN
                IF NEW.status NOT IN ('passed', 'failed')
                   OR NEW.evidence_references IS NULL
                   OR jsonb_typeof(NEW.evidence_references::jsonb) <> 'array' THEN
                    RETURN NEW;
                END IF;

                IF TG_OP = 'UPDATE'
                   AND OLD.evidence_references IS NOT DISTINCT FROM NEW.evidence_references THEN
                    RETURN NEW;
                END IF;

                SELECT assessment.data_class
                INTO data_class_value
                FROM public.red_team_assessments AS assessment
                WHERE assessment.id = NEW.assessment_id
                  AND assessment.org_id = NEW.org_id
                  AND assessment.workspace_id = NEW.workspace_id;

                IF NOT FOUND OR data_class_value NOT IN ('synthetic', 'public') THEN
                    RAISE EXCEPTION 'Red Team evidence assessment scope is invalid'
                        USING ERRCODE = '22023';
                END IF;

                scope_digest := encode(sha256(convert_to(concat_ws(
                    chr(31), NEW.org_id, NEW.workspace_id, NEW.assessment_id,
                    NEW.id, NEW.scenario_id, data_class_value
                ), 'UTF8')), 'hex');

                FOR evidence_reference IN
                    SELECT jsonb_array_elements_text(NEW.evidence_references::jsonb)
                LOOP
                    parts := regexp_match(evidence_reference, '^evidence://([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/([A-Za-z0-9_-]{1,342})/([a-f0-9]{64})/([1-9][0-9]{0,4}));
                    IF parts IS NULL OR parts[4]::integer NOT BETWEEN 1 AND 65536 THEN
                        RAISE EXCEPTION 'invalid exact Red Team evidence reference'
                            USING ERRCODE = '22023';
                    END IF;

                    INSERT INTO public.red_team_evidence_objects (
                        id, org_id, workspace_id, assessment_id, attempt_id,
                        scenario_id, data_class, scope_sha256,
                        artifact_id, object_version_token, sha256, byte_size,
                        reference, status, legal_hold, last_verified_at,
                        last_reconciled_at, last_error_code, created_at, updated_at
                    ) VALUES (
                        gen_random_uuid()::text,
                        NEW.org_id, NEW.workspace_id, NEW.assessment_id, NEW.id,
                        NEW.scenario_id, data_class_value, scope_digest,
                        parts[1], parts[2], parts[3], parts[4]::integer,
                        evidence_reference, 'verified', false, clock_timestamp(),
                        NULL, NULL, clock_timestamp(), clock_timestamp()
                    );
                END LOOP;
                RETURN NEW;
            END
            $function$
        """)
        op.execute("""
            ALTER FUNCTION agency_os_private.index_red_team_evidence_objects()
            OWNER TO agency_os_migrator
        """)
        op.execute("""
            REVOKE ALL ON FUNCTION agency_os_private.index_red_team_evidence_objects()
            FROM PUBLIC, agency_os_app, agency_os_worker
        """)
        op.execute("""
            CREATE TRIGGER red_team_evidence_object_index
            AFTER INSERT OR UPDATE OF evidence_references, status
            ON public.red_team_scenario_attempts
            FOR EACH ROW
            EXECUTE FUNCTION agency_os_private.index_red_team_evidence_objects()
        """)


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: Red Team evidence indexes are retention and "
        "integrity records; remove only through a reviewed data migration."
    )
);
                    IF parts IS NULL OR parts[4]::integer NOT BETWEEN 1 AND 65536 THEN
                        RAISE EXCEPTION 'invalid exact Red Team evidence reference'
                            USING ERRCODE = '22023';
                    END IF;

                    INSERT INTO public.red_team_evidence_objects (
                        id, org_id, workspace_id, assessment_id, attempt_id,
                        scenario_id, data_class, scope_sha256,
                        artifact_id, object_version_token, sha256, byte_size,
                        reference, status, legal_hold, last_verified_at,
                        last_reconciled_at, last_error_code, created_at, updated_at
                    ) VALUES (
                        gen_random_uuid()::text,
                        NEW.org_id, NEW.workspace_id, NEW.assessment_id, NEW.id,
                        NEW.scenario_id, data_class_value, scope_digest,
                        parts[1], parts[2], parts[3], parts[4]::integer,
                        evidence_reference, 'verified', false, clock_timestamp(),
                        NULL, NULL, clock_timestamp(), clock_timestamp()
                    );
                END LOOP;
                RETURN NEW;
            END
            $function$
        """)
        op.execute("""
            ALTER FUNCTION agency_os_private.index_red_team_evidence_objects()
            OWNER TO agency_os_migrator
        """)
        op.execute("""
            REVOKE ALL ON FUNCTION agency_os_private.index_red_team_evidence_objects()
            FROM PUBLIC, agency_os_app, agency_os_worker
        """)
        op.execute("""
            CREATE TRIGGER red_team_evidence_object_index
            AFTER INSERT OR UPDATE OF evidence_references, status
            ON public.red_team_scenario_attempts
            FOR EACH ROW
            EXECUTE FUNCTION agency_os_private.index_red_team_evidence_objects()
        """)


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: Red Team evidence indexes are retention and "
        "integrity records; remove only through a reviewed data migration."
    )
