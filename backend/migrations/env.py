from alembic import context
from sqlalchemy import create_engine

from app.config import get_settings
from app.models import Base

url = get_settings().database_url
SQL_ONLY = {"tsv", "ix_chunks_tsv", "ix_chunks_embedding_hnsw"}   # created with raw SQL on PostgreSQL (generated column, HNSW, GIN)


def include_object(obj, name, type_, reflected, compare_to):
    return not (reflected and compare_to is None and name in SQL_ONLY)


def run():
    engine = create_engine(url)
    with engine.connect() as conn:
        context.configure(connection=conn, target_metadata=Base.metadata, compare_type=True, include_object=include_object, render_as_batch=url.startswith("sqlite"))
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    context.configure(url=url, target_metadata=Base.metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    run()
