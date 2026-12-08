"""Durable review jobs; private control plane, no document plaintext or credentials."""
from alembic import op

revision="0010"
down_revision="0009"
branch_labels=None
depends_on=None


def upgrade():
    op.execute("""CREATE TABLE vault.v7_review_job (
        job_id text PRIMARY KEY CHECK(job_id ~ '^[0-9a-f]{32}$'),
        actor_id bigint NOT NULL REFERENCES auth.user_info(user_id),
        actor_login text NOT NULL,
        actor_version text NOT NULL,
        data_version text NOT NULL,
        doc_id text NOT NULL REFERENCES rag.document_info(document_id),
        source_hash text NOT NULL,
        request_hmac text NOT NULL,
        choices jsonb NOT NULL,
        state text NOT NULL CHECK(state IN ('QUEUED','RUNNING','SUCCEEDED','FAILED')),
        attempt integer NOT NULL DEFAULT 0 CHECK(attempt>=0),
        error_code text,
        relation_status text,
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now(),
        finished_at timestamptz
    )""")
    op.execute("""CREATE UNIQUE INDEX uq_v7_review_job_active_doc
        ON vault.v7_review_job(doc_id) WHERE state IN ('QUEUED','RUNNING')""")
    op.execute("CREATE INDEX ix_v7_review_job_actor ON vault.v7_review_job(actor_id,created_at DESC)")
    op.execute("CREATE INDEX ix_v7_review_job_queue ON vault.v7_review_job(state,created_at)")
    # Only the existing restricted staging migration connection uses this
    # table. Do not grant to chat readers or the ordinary auth role.
    op.execute("REVOKE ALL ON vault.v7_review_job FROM PUBLIC")


def downgrade():
    raise RuntimeError("V7 review-job provenance cannot be removed automatically")
