def init_db(portal=None):
    """
    Import all models and create any missing tables.

    Base models first - portal models subclass Base and declare FKs to
    oads_metadata_id. Same ordering rule as init_extensions().

    Scripts that only touch shared tables can omit `portal`.
    """
    import portal_core.models.metadata # register base tables
    from sqlalchemy import text
    from portal_core.models import Base
    from portal_core.constants import postgres_engine, submissions_table
    
    if portal is not None:
        portal.load_models()
    Base.metadata.create_all(bind=postgres_engine)

    with postgres_engine.begin() as conn:
        conn.execute(text(f"ALTER TABLE {submissions_table} ADD COLUMN IF NOT EXISTS error_count INTEGER"))
        conn.execute(text(f"ALTER TABLE {submissions_table} ADD COLUMN IF NOT EXISTS warning_count INTEGER"))
        conn.execute(text(f"ALTER TABLE {submissions_table} ADD COLUMN IF NOT EXISTS status VARCHAR(20) NOT NULL DEFAULT 'draft'"))
        conn.execute(text("UPDATE submission SET status = 'submitted' WHERE submitted_to_ncei IS TRUE AND status = 'draft'"))
        conn.execute(text("ALTER TABLE dashboard_user ADD COLUMN IF NOT EXISTS is_admin BOOLEAN NOT NULL DEFAULT FALSE"))
        conn.execute(text("ALTER TABLE dashboard_user ADD COLUMN IF NOT EXISTS display_name VARCHAR(255)"))
        conn.execute(text("ALTER TABLE dashboard_user ADD COLUMN IF NOT EXISTS auth_provider VARCHAR(32) NOT NULL DEFAULT 'local'"))
        conn.execute(text("ALTER TABLE dashboard_user ADD COLUMN IF NOT EXISTS provider_sub VARCHAR(255)"))
        conn.execute(text("ALTER TABLE dashboard_user ADD COLUMN IF NOT EXISTS password_hash VARCHAR(255)"))