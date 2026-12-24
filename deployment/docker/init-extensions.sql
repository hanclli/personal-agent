-- PostgreSQL 首次初始化时启用 pgvector 与 pg_trgm 扩展。
-- 幂等语句：重复执行无副作用。Alembic 初始迁移中也会再次声明，保证可移植性。
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
