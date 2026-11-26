from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form, Request, Response
from sqlalchemy.orm import Session
from typing import Optional
from io import BytesIO
from pathlib import Path
from uuid import uuid4

from PIL import Image, UnidentifiedImageError

from app.core.auth import COOKIE_NAME, create_login_session, get_current_user, revoke_login_session
from app.core.passwords import hash_password, verify_password
from app.core.database import get_db
from app.models.user import User
from app.schemas.user import UserCreate, UserLogin, UserResponse

router = APIRouter()


@router.post("/register", response_model=UserResponse)
def register_user(user: UserCreate, db: Session = Depends(get_db)):
  existing_user = db.query(User).filter(User.username == user.username).first()
  if existing_user:
    raise HTTPException(status_code=400, detail="用户名已存在")

  existing_email = db.query(User).filter(User.email == user.email).first()
  if existing_email:
    raise HTTPException(status_code=400, detail="邮箱已存在")

  # 注册时不需要填写个人资料，使用默认值
  db_user = User(
    username=user.username,
    email=user.email,
    hashed_password=hash_password(user.password),
    gender=user.gender if user.gender else None,
    age=user.age if user.age is not None else None,
    height=0,  # 默认值，后续在个人资料页填写
    weight=0,  # 默认值，后续在个人资料页填写
    city=user.city if user.city else None
  )
  db.add(db_user)
  db.commit()
  db.refresh(db_user)
  return db_user


@router.post("/login", response_model=UserResponse)
def login_user(credentials: UserLogin, request: Request, response: Response, db: Session = Depends(get_db)):
  user = db.query(User).filter(User.username == credentials.username).first()
  if not user or not verify_password(credentials.password, user.hashed_password):
    raise HTTPException(status_code=401, detail="用户名或密码错误")

  create_login_session(db, user, request, response)
  db.commit()
  return user


@router.post("/logout", status_code=204)
def logout_user(request: Request, response: Response, db: Session = Depends(get_db)):
  revoke_login_session(db, request)
  db.commit()
  response.delete_cookie(COOKIE_NAME, httponly=True, samesite="strict")


@router.get("/profile", response_model=UserResponse)
def get_user_profile(response: Response, user: User = Depends(get_current_user)):
  response.headers["Cache-Control"] = "no-store"
  return user


@router.put("/profile", response_model=UserResponse)
async def update_user_profile(
  request: Request,
  response: Response,
  gender: Optional[str] = Form(None),
  age: Optional[str] = Form(None),
  height: Optional[str] = Form(None),
  weight: Optional[str] = Form(None),
  city: Optional[str] = Form(None),
  new_password: Optional[str] = Form(None),
  profile_photo: Optional[UploadFile] = File(None),
  user: User = Depends(get_current_user),
  db: Session = Depends(get_db),
):
  
  # 更新普通字段
  if gender is not None and gender != '':
    user.gender = gender
  if age is not None and age != '':
    user.age = int(age)
  if height is not None and height != '':
    user.height = int(height)
  if weight is not None and weight != '':
    user.weight = int(weight)
  if city is not None and city != '':
    user.city = city
  
  # 更新密码
  password_changed = bool(new_password and new_password.strip())
  if password_changed:
    if len(new_password) < 6:
      raise HTTPException(status_code=400, detail="密码长度至少为6位")
    user.hashed_password = hash_password(new_password)
  
  new_photo = None
  old_photo = None
  if profile_photo:
    max_photo_size = 10 * 1024 * 1024
    contents = await profile_photo.read(max_photo_size + 1)
    if len(contents) > max_photo_size:
      raise HTTPException(status_code=413, detail="照片大小不能超过 10 MB")
    try:
      with Image.open(BytesIO(contents), formats=["JPEG", "PNG", "WEBP", "GIF", "BMP"]) as image:
        extension = image.format.lower()
        image.verify()
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError, Image.DecompressionBombError):
      raise HTTPException(status_code=400, detail="请上传有效的图片") from None

    upload_dir = Path("uploads")
    upload_dir.mkdir(exist_ok=True)
    if user.profile_photo and Path(user.profile_photo).name == user.profile_photo:
      old_photo = upload_dir / user.profile_photo
    new_photo = upload_dir / f"profile_{user.id}_{uuid4().hex}.{extension}"
    new_photo.write_bytes(contents)
    user.profile_photo = new_photo.name

  try:
    if password_changed:
      create_login_session(db, user, request, response)
    db.commit()
  except Exception:
    if new_photo:
      new_photo.unlink(missing_ok=True)
    raise

  if old_photo:
    try:
      old_photo.unlink(missing_ok=True)
    except OSError as error:
      print(f"删除旧照片失败：{error}")

  db.refresh(user)
  return user
