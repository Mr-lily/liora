"""Offline, local owner bootstrap and account management. Run from the server folder."""
from __future__ import annotations

import argparse
import getpass
import re


def main():
    cli = argparse.ArgumentParser(description="Manage accounts on your own Liora instance (never connects remotely).")
    cli.add_argument("command", choices=("init", "add-user"))
    args = cli.parse_args()
    from app.core.config import get_settings
    from app.db.session import engine, init_db
    from app.models import User
    from sqlmodel import Session, select
    from sqlalchemy import inspect

    settings = get_settings()
    settings.data_dir
    with Session(engine) as db:
        old = db.get(User, 1) if inspect(engine).has_table("users") else None
        if args.command == "init" and old:
            print("此数据库已有初始管理员；未修改账号。")
            return
        if args.command == "add-user" and not old:
            raise SystemExit("请先运行 python manage.py init。")
    # No command-line password (shell history and process list may be visible).
    phone = settings.bootstrap_admin_phone if args.command == "init" else ""
    phone = (phone or input("登录用的 11 位数字账号：")).strip()
    if not re.fullmatch(r"[0-9]{11}", phone):
        raise SystemExit("账号须为 11 位数字。")
    password = (settings.bootstrap_admin_password or "") if args.command == "init" else ""
    if not password:
        password = getpass.getpass("自设口令（至少 12 位，不回显）：")
        if password != getpass.getpass("再次输入口令："):
            raise SystemExit("两次口令不一致。")
    if not 12 <= len(password) <= 128 or password.strip().lower() in {"password12345", "changeme123456", "123456789012"}:
        raise SystemExit("请使用 12–128 位不易猜的口令。")
    if args.command == "init":
        settings.bootstrap_admin_phone = phone
        settings.bootstrap_admin_password = password
        init_db()
        print("管理员已建立。请从配置或终端环境移除一次性初始口令；不要删除数据目录。")
        return
    from app.core.security import new_password_record
    with Session(engine) as db:
        if db.exec(select(User).where(User.phone == phone)).first():
            raise SystemExit("账号已存在，未修改。")
        salt, digest = new_password_record(password)
        db.add(User(phone=phone, password_salt=salt, password_hash=digest, nickname="成员", is_active=True))
        db.commit()
    print("普通账号已建立，没有实例管理权限。")


if __name__ == "__main__":
    main()
