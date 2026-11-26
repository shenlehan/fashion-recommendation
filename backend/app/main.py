import sys
from mimetypes import guess_type
from pathlib import Path
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

# --- 1. 路径设置 ---
backend_dir = Path(__file__).resolve().parent.parent
project_root = backend_dir.parent
sys.path.insert(0, str(project_root))

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy.orm import Session
from app.core.auth import get_current_user
from app.core.config import settings
from app.core.database import get_db, init_db, SessionLocal
from app.models.user import User
from app.models.wardrobe import WardrobeItem
from app.services.conversation_manager import ConversationManager

# --- 2. 数据库初始化 ---
init_db()

# --- 3. 定时任务：清理过期会话 ---
def cleanup_sessions_job():
  db = SessionLocal()
  try:
    count = ConversationManager.cleanup_old_sessions(db, days=3)
    if count > 0:
      print(f"清理了 {count} 个过期会话（3天前）")
  except Exception as e:
    print(f"会话清理失败: {e}")
  finally:
    db.close()

scheduler = BackgroundScheduler()
scheduler.add_job(
  cleanup_sessions_job,
  CronTrigger(hour=3, minute=0),
  id='cleanup_sessions',
  name='清理过期会话',
  replace_existing=True
)
scheduler.start()

# 启动时执行会话清理
cleanup_sessions_job()

app = FastAPI(
  title="时尚推荐 API",
  description="智能穿搭推荐系统后端服务",
  version="0.1.0",
)

# --- 3. CORS 设置 ---
app.add_middleware(
  CORSMiddleware,
  allow_origins=settings.BACKEND_CORS_ORIGINS,
  allow_credentials=True,
  allow_methods=["*"],
  allow_headers=["*"],
)

@app.middleware("http")
async def check_request_origin(request: Request, call_next):
  # Cookie 请求的状态修改应来自同源页面或明确允许的开发地址。
  if request.method not in {"GET", "HEAD", "OPTIONS"}:
    origin = request.headers.get("origin")
    fetch_site = request.headers.get("sec-fetch-site")
    trusted_origin = origin == str(request.base_url).rstrip("/") or origin in settings.BACKEND_CORS_ORIGINS
    foreign_origin = origin is not None and not trusted_origin
    foreign_site_without_origin = origin is None and fetch_site in {"same-site", "cross-site"}
    if fetch_site != "same-origin" and (foreign_origin or foreign_site_without_origin):
      return JSONResponse({"detail": "禁止跨站请求"}, status_code=403)
  return await call_next(request)


from app.routes import users, clothes, recommendation, vton

# 注册路由
app.include_router(users.router, prefix="/api/v1/users", tags=["users"])
app.include_router(clothes.router, prefix="/api/v1/clothes", tags=["clothes"])
app.include_router(recommendation.router, prefix="/api/v1/recommend", tags=["recommendation"])
app.include_router(vton.router, prefix="/api/v1/vton", tags=["Virtual Try-On"])
upload_dir = Path("uploads").resolve()
upload_dir.mkdir(exist_ok=True)


@app.get("/uploads/{filename}")
def get_upload(filename: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
  image_path = (upload_dir / filename).resolve()
  # Some systems do not register WebP in the OS MIME table.
  media_type = "image/webp" if filename.lower().endswith(".webp") else guess_type(filename)[0]
  if (
    image_path.parent != upload_dir
    or not media_type
    or not media_type.startswith("image/")
    or media_type == "image/svg+xml"
    or not image_path.is_file()
  ):
    raise HTTPException(status_code=404, detail="图片不存在")

  if user.profile_photo != filename:
    wardrobe_paths = (f"uploads/{filename}", f"uploads\\{filename}")
    item = db.query(WardrobeItem.id).filter(
      WardrobeItem.user_id == user.id,
      WardrobeItem.image_path.in_(wardrobe_paths),
    ).first()
    if not item:
      raise HTTPException(status_code=404, detail="图片不存在")

  return FileResponse(image_path, media_type=media_type, headers={
    "Cache-Control": "private, no-store",
    "X-Content-Type-Options": "nosniff",
  })


@app.get("/")
async def root():
  return {"message": "时尚推荐系统后端正在运行！"}


@app.get("/health")
async def health():
  return {"status": "healthy"}


# --- 关闭时停止定时任务 ---
@app.on_event("shutdown")
def shutdown_event():
  scheduler.shutdown()