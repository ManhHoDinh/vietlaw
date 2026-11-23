"""Initial legal ontology, temporal versions, index versions, update jobs, audit log (M1).

Revision ID: 0001_initial
Revises:
Create Date: 2026-11-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001_initial"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# Keep updated_at correct for raw-SQL updates too, not only ORM flushes.
TIMESTAMPED_TABLES = ['citations', 'index_versions', 'legal_authorities', 'legal_chunks', 'legal_documents', 'legal_provisions', 'legal_relationships', 'legal_sources', 'legal_versions', 'legal_works', 'topics', 'update_jobs']


def _create_updated_at_triggers() -> None:
    op.execute(
        """
        CREATE FUNCTION set_updated_at() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            NEW.updated_at := now();
            RETURN NEW;
        END;
        $$
        """
    )
    for table in TIMESTAMPED_TABLES:
        op.execute(
            f"CREATE TRIGGER trg_{table}_updated_at BEFORE UPDATE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION set_updated_at()"
        )


def upgrade() -> None:
    op.create_table('index_versions',
    sa.Column('id', sa.String(length=255), nullable=False),
    sa.Column('collection_name', sa.String(length=255), nullable=False),
    sa.Column('status', sa.Enum('building', 'staged', 'validated', 'released', 'rejected', 'retired', 'rolled_back', name='indexstatus', native_enum=False, create_constraint=True, length=40), server_default='building', nullable=False),
    sa.Column('parent_index_version_id', sa.String(length=255), nullable=True),
    sa.Column('embedding_model_version', sa.String(length=255), nullable=False),
    sa.Column('chunking_version', sa.String(length=50), nullable=False),
    sa.Column('retrieval_config', postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('build_stats', postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('evaluation_report', postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=True),
    sa.Column('released_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('approved_by', sa.String(length=255), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['parent_index_version_id'], ['index_versions.id'], name=op.f('fk_index_versions_parent_index_version_id_index_versions')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_index_versions')),
    sa.UniqueConstraint('collection_name', name=op.f('uq_index_versions_collection_name'))
    )
    op.create_table('legal_authorities',
    sa.Column('id', sa.String(length=255), nullable=False),
    sa.Column('name', sa.String(length=500), nullable=False),
    sa.Column('aliases', postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_legal_authorities')),
    sa.UniqueConstraint('name', name=op.f('uq_legal_authorities_name'))
    )
    op.create_table('legal_sources',
    sa.Column('id', sa.String(length=255), nullable=False),
    sa.Column('name', sa.String(length=255), nullable=False),
    sa.Column('url', sa.Text(), nullable=True),
    sa.Column('source_type', sa.Enum('official_portal', 'official_database', 'other', 'manual_upload', name='sourcetype', native_enum=False, create_constraint=True, length=40), nullable=False),
    sa.Column('trust_level', sa.Enum('official', 'high', 'medium', 'low', name='trustlevel', native_enum=False, create_constraint=True, length=40), nullable=False),
    sa.Column('enabled', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.Column('monitoring_strategy', postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('monitoring_status', sa.Enum('active', 'paused', 'failing', name='monitoringstatus', native_enum=False, create_constraint=True, length=40), server_default='active', nullable=False),
    sa.Column('allowed_hosts', postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), nullable=False),
    sa.Column('last_checked_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('last_success_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('consecutive_failures', sa.Integer(), server_default='0', nullable=False),
    sa.Column('last_error', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_legal_sources'))
    )
    op.create_table('topics',
    sa.Column('id', sa.String(length=255), nullable=False),
    sa.Column('name', sa.String(length=255), nullable=False),
    sa.Column('parent_topic_id', sa.String(length=255), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['parent_topic_id'], ['topics.id'], name=op.f('fk_topics_parent_topic_id_topics')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_topics')),
    sa.UniqueConstraint('name', name=op.f('uq_topics_name'))
    )
    op.create_table('legal_works',
    sa.Column('id', sa.String(length=255), nullable=False),
    sa.Column('canonical_title', sa.Text(), nullable=False),
    sa.Column('document_type', sa.Enum('hien_phap', 'bo_luat', 'luat', 'nghi_quyet', 'phap_lenh', 'lenh', 'quyet_dinh', 'nghi_dinh', 'thong_tu', 'thong_tu_lien_tich', 'van_ban_hop_nhat', 'other', name='documenttype', native_enum=False, create_constraint=True, length=40), nullable=False),
    sa.Column('issuing_authority_id', sa.String(length=255), nullable=True),
    sa.Column('aliases', postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), nullable=False),
    sa.Column('legal_area', sa.String(length=255), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['issuing_authority_id'], ['legal_authorities.id'], name=op.f('fk_legal_works_issuing_authority_id_legal_authorities')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_legal_works'))
    )
    op.create_table('legal_documents',
    sa.Column('id', sa.String(length=255), nullable=False),
    sa.Column('legal_work_id', sa.String(length=255), nullable=True),
    sa.Column('document_number', sa.String(length=100), nullable=True),
    sa.Column('title', sa.Text(), nullable=False),
    sa.Column('document_type', sa.Enum('hien_phap', 'bo_luat', 'luat', 'nghi_quyet', 'phap_lenh', 'lenh', 'quyet_dinh', 'nghi_dinh', 'thong_tu', 'thong_tu_lien_tich', 'van_ban_hop_nhat', 'other', name='documenttype', native_enum=False, create_constraint=True, length=40), nullable=False),
    sa.Column('document_role', sa.Enum('original', 'amendment', 'consolidated', 'replacement', 'other', name='documentrole', native_enum=False, create_constraint=True, length=40), nullable=False),
    sa.Column('issuing_authority_id', sa.String(length=255), nullable=True),
    sa.Column('promulgation_date', sa.Date(), nullable=True),
    sa.Column('publication_date', sa.Date(), nullable=True),
    sa.Column('effective_date', sa.Date(), nullable=True),
    sa.Column('expiration_date', sa.Date(), nullable=True),
    sa.Column('status', sa.Enum('not_yet_effective', 'effective', 'partially_effective', 'expired', 'repealed', 'suspended', 'unknown', name='legalstatus', native_enum=False, create_constraint=True, length=40), server_default='unknown', nullable=False),
    sa.Column('source_id', sa.String(length=255), nullable=False),
    sa.Column('source_url', sa.Text(), nullable=True),
    sa.Column('raw_uri', sa.Text(), nullable=True),
    sa.Column('raw_media_type', sa.String(length=100), nullable=True),
    sa.Column('content_hash', sa.String(length=71), nullable=False),
    sa.Column('raw_hash', sa.String(length=71), nullable=True),
    sa.Column('observed_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('identity_confidence', sa.Double(), server_default='1.0', nullable=False),
    sa.Column('needs_review', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('extra', postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('expiration_date IS NULL OR effective_date IS NULL OR expiration_date > effective_date', name=op.f('ck_legal_documents_expiration_after_effective')),
    sa.CheckConstraint('identity_confidence >= 0 AND identity_confidence <= 1', name=op.f('ck_legal_documents_identity_confidence_range')),
    sa.ForeignKeyConstraint(['issuing_authority_id'], ['legal_authorities.id'], name=op.f('fk_legal_documents_issuing_authority_id_legal_authorities')),
    sa.ForeignKeyConstraint(['legal_work_id'], ['legal_works.id'], name=op.f('fk_legal_documents_legal_work_id_legal_works')),
    sa.ForeignKeyConstraint(['source_id'], ['legal_sources.id'], name=op.f('fk_legal_documents_source_id_legal_sources')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_legal_documents')),
    sa.UniqueConstraint('source_id', 'content_hash', name=op.f('uq_legal_documents_source_id_content_hash'))
    )
    op.create_index('ix_legal_documents_document_number', 'legal_documents', ['document_number'], unique=False)
    op.create_index(op.f('ix_legal_documents_legal_work_id'), 'legal_documents', ['legal_work_id'], unique=False)
    op.create_table('legal_versions',
    sa.Column('id', sa.String(length=255), nullable=False),
    sa.Column('legal_work_id', sa.String(length=255), nullable=False),
    sa.Column('version_label', sa.String(length=255), nullable=True),
    sa.Column('valid_from', sa.Date(), nullable=False),
    sa.Column('valid_to', sa.Date(), nullable=True),
    sa.Column('status', sa.Enum('draft', 'active', 'superseded', 'needs_review', name='versionstatus', native_enum=False, create_constraint=True, length=40), server_default='draft', nullable=False),
    sa.Column('version_evidence', postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), nullable=False),
    sa.Column('resolution_confidence', sa.Double(), server_default='1.0', nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('resolution_confidence >= 0 AND resolution_confidence <= 1', name=op.f('ck_legal_versions_resolution_confidence_range')),
    sa.CheckConstraint('valid_to IS NULL OR valid_to > valid_from', name=op.f('ck_legal_versions_valid_range')),
    sa.ForeignKeyConstraint(['legal_work_id'], ['legal_works.id'], name=op.f('fk_legal_versions_legal_work_id_legal_works')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_legal_versions'))
    )
    op.create_index('ix_legal_versions_work_validity', 'legal_versions', ['legal_work_id', 'valid_from', 'valid_to'], unique=False)
    op.create_table('legal_provisions',
    sa.Column('id', sa.String(length=255), nullable=False),
    sa.Column('legal_version_id', sa.String(length=255), nullable=False),
    sa.Column('parent_provision_id', sa.String(length=255), nullable=True),
    sa.Column('provision_type', sa.Enum('part', 'chapter', 'section', 'subsection', 'article', 'clause', 'point', 'preamble', 'appendix', name='provisiontype', native_enum=False, create_constraint=True, length=40), nullable=False),
    sa.Column('provision_number', sa.String(length=50), nullable=True),
    sa.Column('path', sa.String(length=500), nullable=False),
    sa.Column('ordinal', sa.Integer(), nullable=False),
    sa.Column('heading', sa.Text(), nullable=True),
    sa.Column('exact_text', sa.Text(), nullable=False),
    sa.Column('content_hash', sa.String(length=71), nullable=False),
    sa.Column('effective_from', sa.Date(), nullable=True),
    sa.Column('effective_to', sa.Date(), nullable=True),
    sa.Column('provenance', postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('effective_to IS NULL OR effective_from IS NULL OR effective_to > effective_from', name=op.f('ck_legal_provisions_effective_range')),
    sa.ForeignKeyConstraint(['legal_version_id'], ['legal_versions.id'], name=op.f('fk_legal_provisions_legal_version_id_legal_versions')),
    sa.ForeignKeyConstraint(['parent_provision_id'], ['legal_provisions.id'], name=op.f('fk_legal_provisions_parent_provision_id_legal_provisions')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_legal_provisions')),
    sa.UniqueConstraint('legal_version_id', 'path', name=op.f('uq_legal_provisions_legal_version_id_path'))
    )
    op.create_index('ix_legal_provisions_content_hash', 'legal_provisions', ['content_hash'], unique=False)
    op.create_index(op.f('ix_legal_provisions_legal_version_id'), 'legal_provisions', ['legal_version_id'], unique=False)
    op.create_index(op.f('ix_legal_provisions_parent_provision_id'), 'legal_provisions', ['parent_provision_id'], unique=False)
    op.create_table('legal_relationships',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('source_entity_type', sa.Enum('work', 'document', 'version', 'provision', 'topic', 'authority', name='source_entity_type', native_enum=False, create_constraint=True, length=40), nullable=False),
    sa.Column('source_entity_id', sa.String(length=255), nullable=False),
    sa.Column('relationship_type', sa.Enum('contains', 'amends', 'replaces', 'repeals', 'supplements', 'implements', 'references', 'related_to', 'has_version', 'issued_by', name='relationshiptype', native_enum=False, create_constraint=True, length=40), nullable=False),
    sa.Column('target_entity_type', sa.Enum('work', 'document', 'version', 'provision', 'topic', 'authority', name='target_entity_type', native_enum=False, create_constraint=True, length=40), nullable=False),
    sa.Column('target_entity_id', sa.String(length=255), nullable=False),
    sa.Column('effective_date', sa.Date(), nullable=True),
    sa.Column('source_document_id', sa.String(length=255), nullable=True),
    sa.Column('evidence', postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('confidence', sa.Double(), server_default='1.0', nullable=False),
    sa.Column('needs_review', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('extracted_by', sa.String(length=100), server_default='manual', nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('confidence >= 0 AND confidence <= 1', name=op.f('ck_legal_relationships_confidence_range')),
    sa.ForeignKeyConstraint(['source_document_id'], ['legal_documents.id'], name=op.f('fk_legal_relationships_source_document_id_legal_documents')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_legal_relationships')),
    sa.UniqueConstraint('source_entity_type', 'source_entity_id', 'relationship_type', 'target_entity_type', 'target_entity_id', 'effective_date', 'source_document_id', name='uq_legal_relationships_edge', postgresql_nulls_not_distinct=True)
    )
    op.create_index('ix_legal_relationships_source', 'legal_relationships', ['source_entity_type', 'source_entity_id'], unique=False)
    op.create_index('ix_legal_relationships_target', 'legal_relationships', ['target_entity_type', 'target_entity_id'], unique=False)
    op.create_table('legal_version_documents',
    sa.Column('legal_version_id', sa.String(length=255), nullable=False),
    sa.Column('legal_document_id', sa.String(length=255), nullable=False),
    sa.Column('role', sa.Enum('original', 'amendment', 'consolidated', 'replacement', 'other', name='documentrole', native_enum=False, create_constraint=True, length=40), nullable=False),
    sa.Column('ordinal', sa.Integer(), server_default='0', nullable=False),
    sa.ForeignKeyConstraint(['legal_document_id'], ['legal_documents.id'], name=op.f('fk_legal_version_documents_legal_document_id_legal_documents')),
    sa.ForeignKeyConstraint(['legal_version_id'], ['legal_versions.id'], name=op.f('fk_legal_version_documents_legal_version_id_legal_versions')),
    sa.PrimaryKeyConstraint('legal_version_id', 'legal_document_id', name=op.f('pk_legal_version_documents'))
    )
    op.create_table('update_jobs',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('source_id', sa.String(length=255), nullable=False),
    sa.Column('status', sa.Enum('discovered', 'fetched', 'parsed', 'identified', 'diffed', 'impact_analyzed', 'proposed', 'staged', 'evaluated', 'awaiting_approval', 'released', 'rejected', 'rolled_back', 'failed', 'skipped_duplicate', name='updatejobstatus', native_enum=False, create_constraint=True, length=40), nullable=False),
    sa.Column('change_kind', sa.Enum('new_document', 'duplicate_document', 'changed_document', 'metadata_only', 'missing_document', 'superseded_document', name='changekind', native_enum=False, create_constraint=True, length=40), nullable=True),
    sa.Column('discovered_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('discovered_url', sa.Text(), nullable=True),
    sa.Column('discovered_document_id', sa.String(length=255), nullable=True),
    sa.Column('previous_document_id', sa.String(length=255), nullable=True),
    sa.Column('previous_version_id', sa.String(length=255), nullable=True),
    sa.Column('proposed_version_id', sa.String(length=255), nullable=True),
    sa.Column('previous_hash', sa.String(length=71), nullable=True),
    sa.Column('new_hash', sa.String(length=71), nullable=True),
    sa.Column('diff', postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=True),
    sa.Column('impact_report', postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=True),
    sa.Column('validation_report', postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=True),
    sa.Column('staged_index_version_id', sa.String(length=255), nullable=True),
    sa.Column('approved_by', sa.String(length=255), nullable=True),
    sa.Column('approved_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('approval_note', sa.Text(), nullable=True),
    sa.Column('error', sa.Text(), nullable=True),
    sa.Column('completed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['discovered_document_id'], ['legal_documents.id'], name=op.f('fk_update_jobs_discovered_document_id_legal_documents')),
    sa.ForeignKeyConstraint(['previous_document_id'], ['legal_documents.id'], name=op.f('fk_update_jobs_previous_document_id_legal_documents')),
    sa.ForeignKeyConstraint(['previous_version_id'], ['legal_versions.id'], name=op.f('fk_update_jobs_previous_version_id_legal_versions')),
    sa.ForeignKeyConstraint(['proposed_version_id'], ['legal_versions.id'], name=op.f('fk_update_jobs_proposed_version_id_legal_versions')),
    sa.ForeignKeyConstraint(['source_id'], ['legal_sources.id'], name=op.f('fk_update_jobs_source_id_legal_sources')),
    sa.ForeignKeyConstraint(['staged_index_version_id'], ['index_versions.id'], name=op.f('fk_update_jobs_staged_index_version_id_index_versions')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_update_jobs'))
    )
    op.create_index(op.f('ix_update_jobs_source_id'), 'update_jobs', ['source_id'], unique=False)
    op.create_index('ix_update_jobs_status', 'update_jobs', ['status'], unique=False)
    op.create_table('audit_log',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
    sa.Column('occurred_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('actor', sa.String(length=255), nullable=False),
    sa.Column('action', sa.String(length=100), nullable=False),
    sa.Column('entity_type', sa.String(length=100), nullable=False),
    sa.Column('entity_id', sa.String(length=255), nullable=False),
    sa.Column('update_job_id', sa.Uuid(), nullable=True),
    sa.Column('details', postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.ForeignKeyConstraint(['update_job_id'], ['update_jobs.id'], name=op.f('fk_audit_log_update_job_id_update_jobs')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_audit_log'))
    )
    op.create_index('ix_audit_log_entity', 'audit_log', ['entity_type', 'entity_id'], unique=False)
    op.create_table('citations',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('from_provision_id', sa.String(length=255), nullable=False),
    sa.Column('raw_text', sa.Text(), nullable=False),
    sa.Column('target_document_id', sa.String(length=255), nullable=True),
    sa.Column('target_provision_path', sa.String(length=500), nullable=True),
    sa.Column('status', sa.Enum('resolved', 'ambiguous', 'unresolved', name='citationstatus', native_enum=False, create_constraint=True, length=40), nullable=False),
    sa.Column('candidates', postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), nullable=False),
    sa.Column('confidence', sa.Double(), server_default='1.0', nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('confidence >= 0 AND confidence <= 1', name=op.f('ck_citations_confidence_range')),
    sa.ForeignKeyConstraint(['from_provision_id'], ['legal_provisions.id'], name=op.f('fk_citations_from_provision_id_legal_provisions')),
    sa.ForeignKeyConstraint(['target_document_id'], ['legal_documents.id'], name=op.f('fk_citations_target_document_id_legal_documents')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_citations'))
    )
    op.create_index(op.f('ix_citations_from_provision_id'), 'citations', ['from_provision_id'], unique=False)
    op.create_table('legal_chunks',
    sa.Column('id', sa.String(length=255), nullable=False),
    sa.Column('provision_id', sa.String(length=255), nullable=False),
    sa.Column('legal_version_id', sa.String(length=255), nullable=False),
    sa.Column('chunk_index', sa.Integer(), server_default='0', nullable=False),
    sa.Column('chunk_text', sa.Text(), nullable=False),
    sa.Column('embedding_text', sa.Text(), nullable=False),
    sa.Column('content_hash', sa.String(length=71), nullable=False),
    sa.Column('chunking_version', sa.String(length=50), nullable=False),
    sa.Column('char_start', sa.Integer(), nullable=True),
    sa.Column('char_end', sa.Integer(), nullable=True),
    sa.Column('token_count', sa.Integer(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['legal_version_id'], ['legal_versions.id'], name=op.f('fk_legal_chunks_legal_version_id_legal_versions')),
    sa.ForeignKeyConstraint(['provision_id'], ['legal_provisions.id'], name=op.f('fk_legal_chunks_provision_id_legal_provisions')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_legal_chunks')),
    sa.UniqueConstraint('provision_id', 'chunking_version', 'chunk_index', name=op.f('uq_legal_chunks_provision_id_chunking_version_chunk_index'))
    )
    op.create_index(op.f('ix_legal_chunks_content_hash'), 'legal_chunks', ['content_hash'], unique=False)
    op.create_index(op.f('ix_legal_chunks_legal_version_id'), 'legal_chunks', ['legal_version_id'], unique=False)
    op.create_index(op.f('ix_legal_chunks_provision_id'), 'legal_chunks', ['provision_id'], unique=False)
    op.create_table('provision_topics',
    sa.Column('provision_id', sa.String(length=255), nullable=False),
    sa.Column('topic_id', sa.String(length=255), nullable=False),
    sa.ForeignKeyConstraint(['provision_id'], ['legal_provisions.id'], name=op.f('fk_provision_topics_provision_id_legal_provisions')),
    sa.ForeignKeyConstraint(['topic_id'], ['topics.id'], name=op.f('fk_provision_topics_topic_id_topics')),
    sa.PrimaryKeyConstraint('provision_id', 'topic_id', name=op.f('pk_provision_topics'))
    )
    op.create_table('index_version_chunks',
    sa.Column('index_version_id', sa.String(length=255), nullable=False),
    sa.Column('chunk_id', sa.String(length=255), nullable=False),
    sa.Column('vector_id', sa.Uuid(), nullable=False),
    sa.Column('embedding_reused', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.ForeignKeyConstraint(['chunk_id'], ['legal_chunks.id'], name=op.f('fk_index_version_chunks_chunk_id_legal_chunks')),
    sa.ForeignKeyConstraint(['index_version_id'], ['index_versions.id'], name=op.f('fk_index_version_chunks_index_version_id_index_versions')),
    sa.PrimaryKeyConstraint('index_version_id', 'chunk_id', name=op.f('pk_index_version_chunks'))
    )
    op.create_index(op.f('ix_index_version_chunks_chunk_id'), 'index_version_chunks', ['chunk_id'], unique=False)
    _create_updated_at_triggers()


def downgrade() -> None:
    op.drop_index(op.f('ix_index_version_chunks_chunk_id'), table_name='index_version_chunks')
    op.drop_table('index_version_chunks')
    op.drop_table('provision_topics')
    op.drop_index(op.f('ix_legal_chunks_content_hash'), table_name='legal_chunks')
    op.drop_index(op.f('ix_legal_chunks_legal_version_id'), table_name='legal_chunks')
    op.drop_index(op.f('ix_legal_chunks_provision_id'), table_name='legal_chunks')
    op.drop_table('legal_chunks')
    op.drop_index(op.f('ix_citations_from_provision_id'), table_name='citations')
    op.drop_table('citations')
    op.drop_index('ix_audit_log_entity', table_name='audit_log')
    op.drop_table('audit_log')
    op.drop_index(op.f('ix_update_jobs_source_id'), table_name='update_jobs')
    op.drop_index('ix_update_jobs_status', table_name='update_jobs')
    op.drop_table('update_jobs')
    op.drop_table('legal_version_documents')
    op.drop_index('ix_legal_relationships_source', table_name='legal_relationships')
    op.drop_index('ix_legal_relationships_target', table_name='legal_relationships')
    op.drop_table('legal_relationships')
    op.drop_index('ix_legal_provisions_content_hash', table_name='legal_provisions')
    op.drop_index(op.f('ix_legal_provisions_legal_version_id'), table_name='legal_provisions')
    op.drop_index(op.f('ix_legal_provisions_parent_provision_id'), table_name='legal_provisions')
    op.drop_table('legal_provisions')
    op.drop_index('ix_legal_versions_work_validity', table_name='legal_versions')
    op.drop_table('legal_versions')
    op.drop_index('ix_legal_documents_document_number', table_name='legal_documents')
    op.drop_index(op.f('ix_legal_documents_legal_work_id'), table_name='legal_documents')
    op.drop_table('legal_documents')
    op.drop_table('legal_works')
    op.drop_table('topics')
    op.drop_table('legal_sources')
    op.drop_table('legal_authorities')
    op.drop_table('index_versions')
    op.execute("DROP FUNCTION IF EXISTS set_updated_at()")
