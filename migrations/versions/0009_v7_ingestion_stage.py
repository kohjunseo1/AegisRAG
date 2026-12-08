"""V7 staging metadata, separate from document ACL and confirmed identities."""
from alembic import op
revision='0009'
down_revision='0008'
branch_labels=None
depends_on=None

def upgrade():
    op.execute("ALTER TABLE rag.document_info ADD COLUMN privacy_status text NOT NULL DEFAULT 'UNPROCESSED' CHECK (privacy_status IN ('UNPROCESSED','READY','REVIEW_REQUIRED','BLOCKED')), ADD COLUMN source_hash text, ADD COLUMN pipeline_version text, ADD COLUMN privacy_reason text")
    op.execute("ALTER TABLE rag.chunks ADD COLUMN mention_text text")
    op.execute("ALTER TABLE vault.person_mention ADD COLUMN start_offset integer, ADD COLUMN end_offset integer, ADD COLUMN mention_token text, ADD COLUMN candidate_group_id text, ADD COLUMN evidence jsonb NOT NULL DEFAULT '{}'::jsonb, ADD CONSTRAINT ck_v7_mention_offsets CHECK ((start_offset IS NULL AND end_offset IS NULL) OR (start_offset IS NOT NULL AND end_offset IS NOT NULL AND start_offset >= 0 AND end_offset > start_offset))")
    op.execute('CREATE INDEX ix_v7_candidate_group ON vault.person_mention(candidate_group_id)')
    op.execute('CREATE UNIQUE INDEX uq_v7_mention_token ON vault.person_mention(mention_token) WHERE mention_token IS NOT NULL')

def downgrade():
    raise RuntimeError('V7 provenance cannot be removed automatically')
