"""示例数据：首次启动/新房间时写入一批可直接播报的话术，保证开箱能用。"""

from __future__ import annotations

from sqlmodel import Session, select

from ..models import Role, Script, TriggerType

# (role, trigger, keywords, text, priority)
DEFAULT_SCRIPTS: list[tuple[str, str, list[str], str, int]] = [
    (Role.ANCHOR.value, TriggerType.ALWAYS.value, [], "欢迎来到直播间。这是示例话术，开播前请换成您核对过的介绍。", 10),
    (Role.ASSISTANT.value, TriggerType.ALWAYS.value, [], "有想了解的内容，可以写在评论里。", 6),
    (Role.ANCHOR.value, TriggerType.WELCOME.value, [], "欢迎 {nickname} 来到直播间。", 20),
    (Role.ASSISTANT.value, TriggerType.FOLLOW.value, [], "感谢 {nickname} 的关注。", 20),
    (Role.ASSISTANT.value, TriggerType.GIFT.value, [], "谢谢 {nickname} 的支持。", 20),
    (Role.ASSISTANT.value, TriggerType.LIKE.value, [], "谢谢大家的点赞。", 15),
    (Role.ANCHOR.value, TriggerType.REPORT_TIME.value, [], "现在是 {time}。", 10),
    (Role.ASSISTANT.value, TriggerType.KEYWORD.value, ["示例流程"], "这个示例展示如何用已确认的话术回答观众。", 25),
]


def seed_default_scripts(session: Session, user_id: int, room_id: int | None = None) -> int:
    """给用户种一批默认话术；已存在同房间的脚本则跳过，返回新增条数。"""
    exists = session.exec(
        select(Script).where(Script.user_id == user_id, Script.room_id == room_id)
    ).first()
    if exists:
        return 0
    n = 0
    for role, trigger, keywords, text, priority in DEFAULT_SCRIPTS:
        session.add(
            Script(
                user_id=user_id,
                room_id=room_id,
                role=role,
                trigger=trigger,
                keywords=keywords,
                text=text,
                variables=[],
                priority=priority,
                enabled=True,
            )
        )
        n += 1
    session.commit()
    return n
