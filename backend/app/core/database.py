from sqlalchemy import create_engine
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker
from app.core.config import settings

engine = create_engine(settings.DATABASE_URL, connect_args={"check_same_thread": False})
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


def get_db():
  db = SessionLocal()
  try:
    yield db
  finally:
    db.close()


def init_db():
  """初始化数据库：创建所有表"""
  from app.models import user, wardrobe, conversation
  from app.core.passwords import HASH_PATTERN, hash_password

  Base.metadata.create_all(bind=engine)
  with SessionLocal.begin() as db:
    for user_id, stored_password in db.query(user.User.id, user.User.hashed_password).all():
      if not HASH_PATTERN.fullmatch(stored_password):
        db.query(user.User).filter(
          user.User.id == user_id,
          user.User.hashed_password == stored_password,
        ).update({user.User.hashed_password: hash_password(stored_password)})
  print("数据库表初始化完成")
