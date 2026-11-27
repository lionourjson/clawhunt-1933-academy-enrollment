"""数据库引擎与会话。连接串全部从环境变量读（app/config.py）。"""
from collections.abc import Generator

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app import config

engine = create_engine(config.DATABASE_URL, pool_pre_ping=True, future=True)

SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)


def get_db() -> Generator[Session, None, None]:
    """FastAPI 依赖：每个请求一个会话。

    事务语义：业务服务层只 flush 不 commit（一个报名流程 = 一个事务）；
    请求成功（未抛异常）由这里 commit 落库，抛异常（业务 4xx/5xx 或下游
    失败）由这里 rollback——失败尝试不留报名行、不留幂等 key（smoke 实测）。
    测试里 conftest 用外层事务的会话覆盖本依赖，teardown 统一回滚。
    """
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
