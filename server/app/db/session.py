from __future__ import annotations

import os
import re
from collections.abc import Generator

from sqlmodel import Session, create_engine, SQLModel

from ..core.config import get_settings

_settings = get_settings()

# SQLite 需要开启 check_same_thread=False 以兼容 FastAPI 多线程访问；
# timeout 给并发写（开播 / 提交竞态测试、后台工作者轮询）留出 busy 等待，
# 避免瞬时 "database is locked" 被误判成业务冲突。
_connect_args = {"check_same_thread": False, "timeout": 30} if _settings.database_url.startswith("sqlite") else {}
engine = create_engine(_settings.database_url, echo=_settings.db_echo, connect_args=_connect_args)


def _migrate_sqlite(target_engine=None) -> None:
    """SQLite 轻量迁移：给老库补新列，避免删除重建。

    ``target_engine`` 可注入测试用临时引擎；默认走全局 ``engine``。
    Word V2 四张表的新增列同样在这里补齐：``create_all`` 只建新库，不会给已存在的
    老表加列，已经建过早期表结构的库必须靠这里的 ALTER 升级。
    """
    if not _settings.database_url.startswith("sqlite"):
        return
    from sqlalchemy import text

    target = target_engine or engine

    migrations = {
        "live_tasks": {"industry": "VARCHAR DEFAULT '通用' NOT NULL"},
        "broadcast_logs": {"played": "BOOLEAN DEFAULT 0 NOT NULL", "played_at": "DATETIME",
                           "answer_to": "VARCHAR DEFAULT '' NOT NULL"},
        "audio_items": {"synth_sig": "VARCHAR DEFAULT '' NOT NULL"},
        # Word V2 任务表：占位 / 租约 / 擦除 / 回执 / 费用 / 修订号等新增列
        "word_import_jobs": {
            "template_version": "VARCHAR DEFAULT '' NOT NULL",
            "doc_sha256": "VARCHAR DEFAULT '' NOT NULL",
            "idempotency_key": "VARCHAR DEFAULT '' NOT NULL",
            "claimed_by": "VARCHAR",
            "claimed_at": "DATETIME",
            "scrubbed": "BOOLEAN DEFAULT 0 NOT NULL",
            "receipt": "JSON",
            "cost": "JSON",
            "payload": "JSON",
            "revision": "INTEGER DEFAULT 1 NOT NULL",
        },
        # Word V2 条目表：用途列默认 pending_review（不是 script），升级前生成的
        # 旧条目不得被默认当作普通脚本信任。
        "word_import_items": {
            "usage": "VARCHAR DEFAULT 'pending_review' NOT NULL",
            "keywords": "JSON",
            "source_text": "TEXT",
            "facts_text": "TEXT",
            "draft_text": "TEXT",
            "source_ids": "JSON",
            "fact_ids": "JSON",
            "status": "VARCHAR DEFAULT 'pending' NOT NULL",
            "blocking_reason": "JSON",
            "revision": "INTEGER DEFAULT 1 NOT NULL",
        },
        "word_import_facts": {
            "product": "VARCHAR DEFAULT '' NOT NULL",
            "attribute": "VARCHAR DEFAULT '' NOT NULL",
            "raw_value": "TEXT",
            "normalized_value": "TEXT",
            "unit": "VARCHAR DEFAULT '' NOT NULL",
            "time_cond": "VARCHAR DEFAULT '' NOT NULL",
            "conditions": "JSON",
            "source_ids": "JSON",
            "status": "VARCHAR DEFAULT 'extracted' NOT NULL",
            "origin": "VARCHAR DEFAULT 'word' NOT NULL",
            "note": "TEXT",
        },
        "word_import_sources": {
            "kind": "VARCHAR DEFAULT 'paragraph' NOT NULL",
            "section_path": "JSON",
            "block_index": "INTEGER",
            "table_index": "INTEGER",
            "row": "INTEGER",
            "col": "INTEGER",
            "char_start": "INTEGER",
            "char_end": "INTEGER",
            "text": "TEXT",
        },
    }
    # 一次性旧候选降级标记键：只有标记不存在时才执行旧 script/committable 降级；
    # 执行后写标记。后续 init / 迁移不再重复降级当前版本生成的有效条目。
    demote_marker = "word_v2_usage_reset_v1"
    with target.begin() as conn:
        for table, cols in migrations.items():
            rows = conn.execute(text(f"PRAGMA table_info({table})")).fetchall()
            if not rows:
                continue
            existing = {r[1] for r in rows}
            for col, decl in cols.items():
                if col not in existing:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {col} {decl}"))
        conn.execute(
            text(
                "CREATE TABLE IF NOT EXISTS schema_migrations "
                "(key TEXT PRIMARY KEY, applied_at DATETIME)"
            )
        )
        has_items = conn.execute(text("PRAGMA table_info(word_import_items)")).fetchall()
        if has_items:
            marker = conn.execute(
                text("SELECT 1 FROM schema_migrations WHERE key=:k"),
                {"k": demote_marker},
            ).fetchone()
            if marker is None:
                # 旧库升级：两代库（无 usage 列的 051874f 一代 / 已有 usage 列的
                # 2d1d581 一代）里迁移前生成的旧候选一律转待核 / 待复核。不以「列是否
                # 存在」判断分类是否可信；旧 script / committable 不得默认按普通脚本信任。
                conn.execute(
                    text(
                        "UPDATE word_import_items SET "
                        "usage='pending_review', status='pending', "
                        "blocking_reason="
                        "'[\"旧库升级前生成，需重新核对，不得默认按脚本信任\"]' "
                        "WHERE usage IS NULL OR usage='script' OR status='committable'"
                    )
                )
                conn.execute(
                    text(
                        "INSERT OR IGNORE INTO schema_migrations (key, applied_at) "
                        "VALUES (:k, CURRENT_TIMESTAMP)"
                    ),
                    {"k": demote_marker},
                )


def init_db() -> None:
    """建表并写入初始管理员账号。"""
    import logging

    from ..models import User  # noqa: F401  确保模型注册到 SQLModel 元数据
    from ..core.security import new_password_record

    _settings.data_dir  # ensure private data directory exists before opening SQLite
    SQLModel.metadata.create_all(engine)
    _migrate_sqlite()
    log = logging.getLogger("ailive")
    with Session(engine) as session:
        if session.get(User, 1) is None:
            if not re.fullmatch(r"[0-9]{11}", _settings.bootstrap_admin_phone or ""):
                raise RuntimeError("首次启动前请运行 python manage.py init，或设置属于你的 BOOTSTRAP_ADMIN_PHONE 和口令。")
            password = _settings.validated_admin_password()
            salt, hashed = new_password_record(password)
            session.add(
                User(
                    id=1,
                    phone=_settings.bootstrap_admin_phone,
                    password_salt=salt,
                    password_hash=hashed,
                    nickname="管理员",
                    is_active=True,
                )
            )
            session.commit()
            log.info("初始管理员已建立；不会记录密码或登录标识。")



def get_session() -> Generator[Session, None, None]:
    with Session(engine) as session:
        yield session
