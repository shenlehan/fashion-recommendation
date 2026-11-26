import re
from unicodedata import normalize

from fastapi import APIRouter, Depends, HTTPException, Query, Body
from sqlalchemy.orm import Session
from typing import Optional
from app.core.auth import get_current_user
from app.core.database import get_db
from app.services.weather_api import get_weather_by_city
from app.services.recommendation_service import generate_outfit_recommendations, adjust_outfit_with_conversation
from app.services.embedding_service import get_embedding_service
from app.services.conversation_manager import ConversationManager
from app.models.user import User
from app.models.wardrobe import WardrobeItem

router = APIRouter()


RECOMMENDATION_CATEGORIES = (
  "inner_top", "mid_top", "outer_top", "bottom", "full_body", "shoes", "accessories"
)

WEATHER_TERMS = {
  "晴": "sunny", "多云": "cloudy", "阴": "overcast",
  "小雨": "light rain", "中雨": "rain", "大雨": "heavy rain",
  "暴雨": "rainstorm", "雷阵雨": "thunderstorm",
  "小雪": "light snow", "中雪": "snow", "大雪": "heavy snow", "暴雪": "snowstorm",
  "雾": "foggy", "霾": "hazy", "沙尘": "dusty",
}


def _weather_query_terms(weather: dict) -> list[str]:
  if weather.get("is_fallback"):
    return []

  terms = []
  temperatures = [
    temperature for temperature in (weather.get("temp_min"), weather.get("temp_max"))
    if temperature is not None
  ]
  if temperatures:
    avg_temp = sum(temperatures) / len(temperatures)
    if avg_temp >= 28:
      terms.extend(["hot", "lightweight", "thin"])
    elif avg_temp >= 20:
      terms.extend(["warm", "comfortable", "breathable"])
    elif avg_temp >= 10:
      terms.extend(["cool", "layered", "moderate"])
    else:
      terms.extend(["cold", "insulated", "thick", "warm"])

  condition = (weather.get("condition") or "").rsplit("转", 1)[-1]
  if condition:
    terms.append(WEATHER_TERMS.get(condition, condition.lower()))
  if (weather.get("rain_prob") or 0) > 50:
    terms.append("waterproof")
  if (weather.get("humidity") or 0) > 75:
    terms.append("breathable")

  return terms


def _mentions_item_name(normalized_request: str, name: Optional[str]) -> bool:
  normalized_name = " ".join(normalize("NFKC", name or "").casefold().split())
  if len(normalized_name) < 2:
    return False

  # 中文名称可直接匹配。英文边界避免把 hat 从 that 中误识别出来。
  start = r"(?<![a-z0-9])" if normalized_name[0].isascii() and normalized_name[0].isalnum() else ""
  end = r"(?![a-z0-9])" if normalized_name[-1].isascii() and normalized_name[-1].isalnum() else ""
  return re.search(start + re.escape(normalized_name) + end, normalized_request) is not None


def _get_candidate_wardrobe(
    db: Session, user_id: int, query_text: str, named_request: str = ""
) -> list[WardrobeItem]:
  owned_items = db.query(WardrobeItem).filter(WardrobeItem.user_id == user_id)
  if not query_text:
    return owned_items.all()

  try:
    embedding_service = get_embedding_service()
    ranked_ids = []
    for category in RECOMMENDATION_CATEGORIES:
      ids = embedding_service.search_similar_items(
        query_text=query_text, user_id=user_id, top_k=3, category_filter=category
      )
      ranked_ids.extend(ids or [])
  except Exception:
    return owned_items.all()

  if not ranked_ids:
    return owned_items.all()

  indexed_items = {
    item.id: item for item in owned_items.filter(WardrobeItem.id.in_(set(ranked_ids))).all()
  }
  if not indexed_items:
    return owned_items.all()

  ranked_items = [indexed_items[item_id] for item_id in dict.fromkeys(ranked_ids) if item_id in indexed_items]
  all_items = None
  if named_request:
    all_items = owned_items.all()
    normalized_request = " ".join(normalize("NFKC", named_request).casefold().split())
    candidates = {
      item.id: item for item in all_items
      if _mentions_item_name(normalized_request, item.name) or _mentions_item_name(normalized_request, item.name_en)
    }
    candidates.update((item.id, item) for item in ranked_items)
    ranked_items = list(candidates.values())

  if _missing_base_items({_outfit_category(item.category) for item in ranked_items}):
    # 衣橱可能只建了部分索引，缺少基础类别时再查全量衣物。
    return all_items if all_items is not None else owned_items.all()
  return ranked_items


TOP_LAYERS = {"inner_top", "mid_top", "outer_top"}
SINGLE_ITEM_CATEGORIES = TOP_LAYERS | {"bottom", "full_body", "shoes"}
FULL_BODY_CONFLICTS = {"inner_top", "mid_top", "bottom"}
CATEGORY_ALIASES = {
  "top": "mid_top", "outerwear": "outer_top",
  "shoe": "shoes", "footwear": "shoes", "鞋子": "shoes",
}


def _outfit_category(category: Optional[str]) -> str:
  category = (category or "").strip().casefold()
  return CATEGORY_ALIASES.get(category, category)


def _missing_base_items(categories: set[str]) -> list[str]:
  if "full_body" in categories:
    return []
  missing = []
  if not categories & TOP_LAYERS:
    missing.append("上衣")
  if "bottom" not in categories:
    missing.append("下装")
  return missing


def _outfit_gap_notice(db: Session, user_id: int) -> str:
  wardrobe = db.query(WardrobeItem).filter(WardrobeItem.user_id == user_id).all()
  missing = _missing_base_items({_outfit_category(item.category) for item in wardrobe})
  if missing:
    return f"衣橱缺少{'和'.join(missing)}。可以补上缺少的单品，或添加一件连体装。"
  return "本轮未形成完整搭配。可以调整穿搭要求或重新生成。"


def _validate_outfits(outfits: list[dict], locked_item_id: Optional[int] = None) -> list[dict]:
  valid_outfits = []
  seen_combinations = set()
  for outfit in outfits:
    items_by_id = {item["id"]: item for item in outfit["items"]}
    if locked_item_id is not None and locked_item_id not in items_by_id:
      continue

    categories = {item_id: _outfit_category(item.get("category")) for item_id, item in items_by_id.items()}
    chosen_by_category = {}
    for item_id, category in categories.items():
      if category in SINGLE_ITEM_CATEGORIES and (category not in chosen_by_category or item_id == locked_item_id):
        chosen_by_category[category] = item_id

    if "full_body" in chosen_by_category:
      if categories.get(locked_item_id) in FULL_BODY_CONFLICTS:
        chosen_by_category.pop("full_body")
      else:
        for category in FULL_BODY_CONFLICTS:
          chosen_by_category.pop(category, None)

    items = [
      item for item_id, item in items_by_id.items()
      if categories[item_id] not in SINGLE_ITEM_CATEGORIES or chosen_by_category.get(categories[item_id]) == item_id
    ]
    kept_categories = {categories[item["id"]] for item in items}
    if _missing_base_items(kept_categories):
      continue

    combination = frozenset(item["id"] for item in items)
    if combination in seen_combinations:
      continue
    seen_combinations.add(combination)

    description = outfit.get("description") or ""
    if len(items) < len(items_by_id):
      names = [item.get("name") or item.get("name_en") for item in items]
      names = [name for name in names if name]
      description = f"这套搭配保留{'、'.join(names)}。" if names else "已整理为一套完整搭配。"
    valid_outfits.append({**outfit, "items": items, "description": description})

  return valid_outfits


@router.get("/outfits")
def get_outfit_recommendations(
    occasion: Optional[str] = Query(None),
    style: Optional[str] = Query(None),
    color_preference: Optional[str] = Query(None),
    custom_request: Optional[str] = Query(None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
  user_id = user.id
  custom_request = (custom_request or "").strip()
  if len(custom_request) > 200:
    raise HTTPException(status_code=400, detail="特殊要求最多 200 个字符")

  # 检查必填字段
  if not user.gender or not user.age:
    raise HTTPException(status_code=400, detail="请先完善个人资料")
  
  # 检查身高体重必填项
  if not user.height or not user.weight:
    raise HTTPException(status_code=400, detail="请先完善个人资料")

  # 获取天气信息（根据用户城市）
  city = user.city or "北京"  # 默认北京
  weather = get_weather_by_city(city)

  query_parts = _weather_query_terms(weather)

  # 用户偏好（只保留通用属性，避免类别交叉污染）
  if occasion:
    query_parts.append(occasion)
    # 只添加与场合相关的通用形容词，不添加具体类别
    occasion_lower = occasion.lower()
    if occasion_lower in ['business', 'formal', 'office']:
      query_parts.extend(['formal', 'professional', 'elegant'])
    elif occasion_lower in ['work', 'commute']:
      query_parts.extend(['practical', 'professional', 'comfortable'])
    elif occasion_lower in ['casual', 'daily', 'everyday']:
      query_parts.extend(['comfortable', 'relaxed', 'simple'])
    elif occasion_lower in ['home', 'indoor', 'leisure']:
      query_parts.extend(['cozy', 'comfortable', 'relaxed', 'soft'])
    elif occasion_lower in ['sport', 'gym', 'fitness', 'exercise']:
      query_parts.extend(['athletic', 'functional', 'flexible'])
    elif occasion_lower in ['party', 'celebration', 'nightclub']:
      query_parts.extend(['stylish', 'fashionable', 'eye-catching'])
    elif occasion_lower in ['date', 'romantic', 'dinner']:
      query_parts.extend(['elegant', 'charming', 'refined'])
    elif occasion_lower in ['travel', 'vacation', 'trip']:
      query_parts.extend(['versatile', 'practical', 'easy-care'])
    elif occasion_lower in ['outdoor', 'hiking', 'camping']:
      query_parts.extend(['durable', 'functional', 'protective'])
  
  if style:
    query_parts.append(style)
  
  # 色调偏好（保留抽象概念，避免过度限制）
  if color_preference:
    color_lower = color_preference.lower()
    if color_lower in ['neutral', 'neutrals']:
      query_parts.append('neutral-tone')
    elif color_lower in ['warm', 'warm-tone', 'warm-tones']:
      query_parts.append('warm-tone')
    elif color_lower in ['cool', 'cool-tone', 'cool-tones']:
      query_parts.append('cool-tone')
  
  if custom_request:
    query_parts.append(custom_request)
  wardrobe = _get_candidate_wardrobe(db, user_id, " ".join(query_parts), custom_request)

  # ===== 构建衣物列表 =====
  wardrobe_list = [
    {
      "id": item.id,
      "name": item.name,
      "name_en": item.name_en,
      "category": item.category,
      "color": item.color,
      "color_en": item.color_en,
      "season": item.season,
      "material": item.material,
      "material_en": item.material_en,
      "image_path": item.image_path
    }
    for item in wardrobe
  ]

  preferences = {}
  if occasion:
    preferences["occasion"] = occasion
  if style:
    preferences["style"] = style
  if color_preference:
    preferences["color_preference"] = color_preference
  if custom_request:
    preferences["custom_request"] = custom_request

  # 创建新的对话会话
  session_id = ConversationManager.create_session(db, user_id, preferences)
  
  result = generate_outfit_recommendations(
    user_profile={
      "id": user.id,
      "gender": user.gender,
      "age": user.age,
      "height": user.height,
      "weight": user.weight,
      "city": user.city
    },
    wardrobe_items=wardrobe_list,
    weather=weather,
    preferences=preferences if preferences else None
  )
  
  # 不自动保存推荐到会话历史，等用户选择后再保存
  # 用户需要调用 /select-outfit 接口来选择某组推荐

  outfits = _validate_outfits(result.get("outfits", []))
  return {
    "session_id": session_id,
    "weather": weather,
    "preferences": preferences,
    "outfits": outfits,
    "outfit_notice": _outfit_gap_notice(db, user_id) if not outfits else None,
    "missing_items": result.get("missing_items", []),
    "styling_references": result.get("styling_references", []),
  }


@router.post("/select-outfit")
def select_outfit(
    payload: dict = Body(...),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
  """用户选择某组推荐作为会话基础"""
  session_id = payload.get("session_id")
  outfit_index = payload.get("outfit_index")  # 推荐组索引（0-based）
  outfit_data = payload.get("outfit_data")  # 推荐组数据（items + description）
  user_id = user.id
  if payload.get("user_id", user_id) != user_id:
    raise HTTPException(status_code=403, detail="无权访问此账户")
  
  if not session_id or outfit_index is None or not outfit_data:
    raise HTTPException(status_code=400, detail="缺少必要参数")
  
  # 验证会话存在
  session = ConversationManager.get_session(db, session_id)
  if not session:
    raise HTTPException(status_code=404, detail="会话不存在")
  
  # 验证用户权限
  if session.user_id != user.id:
    raise HTTPException(status_code=403, detail="无权操作此会话")
  
  # 旧缓存里的方案也需用数据库中的类别校验，避免保存过时的组合。
  if not isinstance(outfit_data, dict) or not isinstance(outfit_data.get("items"), list):
    raise HTTPException(status_code=400, detail="搭配数据格式不正确")
  if any(not isinstance(item, dict) or type(item.get("id")) is not int for item in outfit_data["items"]):
    raise HTTPException(status_code=400, detail="搭配衣物编号无效")

  requested_ids = [item["id"] for item in outfit_data["items"]]
  owned_items = {
    item.id: item for item in db.query(WardrobeItem).filter(
      WardrobeItem.id.in_(set(requested_ids)), WardrobeItem.user_id == user_id
    ).all()
  }
  if set(owned_items) != set(requested_ids):
    raise HTTPException(status_code=403, detail="方案包含当前衣橱中不存在的衣物")

  outfits = _validate_outfits([{
    "items": [
      {"id": item_id, "category": owned_items[item_id].category, "name": owned_items[item_id].name}
      for item_id in requested_ids
    ],
    "description": outfit_data.get("description") or "已选择推荐方案",
  }])
  if not outfits:
    raise HTTPException(status_code=400, detail="该方案缺少完整搭配所需的衣物，请重新生成推荐")

  outfit_ids = [item["id"] for item in outfits[0]["items"]]
  description = outfits[0]["description"]

  # 保存到会话历史
  ConversationManager.add_message(
    db, session_id, "assistant",
    description,
    outfit_ids
  )
  
  # 更新当前穿搭
  ConversationManager.update_current_outfit(db, session_id, outfit_ids)
  
  # 获取更新后的会话历史和衣物映射
  updated_session = ConversationManager.get_session(db, session_id)
  all_item_ids = set()
  for msg in updated_session.conversation_history or []:
    if "outfit_ids" in msg:
      all_item_ids.update(msg["outfit_ids"])
  
  # 查询衣物详情
  items_map = {}
  if all_item_ids:
    items = db.query(WardrobeItem).filter(WardrobeItem.id.in_(all_item_ids), WardrobeItem.user_id == user.id).all()
    for item in items:
      items_map[item.id] = {
        "id": item.id,
        "name": item.name,
        "category": item.category,
        "color": item.color,
        "image_path": item.image_path
      }
  
  return {
    "success": True,
    "message": "已选择推荐方案作为会话基础",
    "conversation_history": updated_session.conversation_history,
    "items_map": items_map
  }


def _last_visible_outfit(history: Optional[list[dict]]) -> list[int]:
  return next((
    message["outfit_ids"]
    for message in reversed(history or [])
    if message.get("role") == "assistant" and message.get("outfit_ids")
  ), [])


@router.post("/adjust")
def adjust_outfit(
    payload: dict = Body(...),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
  """根据用户反馈调整穿搭方案（多轮对话）"""
  session_id = payload.get("session_id")
  adjustment_request = payload.get("adjustment_request")
  locked_item_id = payload.get("locked_item_id")
  if locked_item_id is not None and (type(locked_item_id) is not int or locked_item_id < 1):
    raise HTTPException(status_code=400, detail="锁定衣物编号无效")

  user_id = user.id
  if payload.get("user_id", user_id) != user_id:
    raise HTTPException(status_code=403, detail="无权访问此账户")
  
  if not session_id or not isinstance(adjustment_request, str) or not adjustment_request.strip():
    raise HTTPException(status_code=400, detail="缺少session_id或adjustment_request")
  
  # 验证会话存在
  session = ConversationManager.get_session(db, session_id)
  if not session:
    raise HTTPException(status_code=404, detail="会话不存在")
  
  # 验证用户权限
  if session.user_id != user.id:
    raise HTTPException(status_code=403, detail="无权操作此会话")
  
  # 检查会话是否过期（3天）
  from datetime import datetime, timedelta
  if datetime.now() - session.updated_at > timedelta(days=3):
    # 删除过期会话
    ConversationManager.delete_session(db, session_id)
    raise HTTPException(status_code=410, detail="会话已过期（3天未活跃），请重新生成推荐")
  
  # 以上一套仍在对话里可见的搭配为准，用户可以只更换其中一件。
  current_outfit = _last_visible_outfit(session.conversation_history)
  if locked_item_id is not None and locked_item_id not in current_outfit:
    raise HTTPException(status_code=409, detail="当前搭配已变更，请重新选择要锁定的衣物")

  current_items = []
  if current_outfit:
    current_by_id = {
      item.id: item for item in db.query(WardrobeItem).filter(
        WardrobeItem.user_id == user_id,
        WardrobeItem.id.in_(current_outfit),
      ).all()
    }
    if locked_item_id is not None and locked_item_id not in current_by_id:
      raise HTTPException(status_code=409, detail="锁定衣物已从衣橱移除")

    current_items = [current_by_id[item_id] for item_id in current_outfit if item_id in current_by_id]
    current_outfit = [item.id for item in current_items]

  # 记录用户调整请求
  ConversationManager.add_message(db, session_id, "user", adjustment_request)
  
  
  # 获取天气信息
  city = user.city or "北京"
  weather = get_weather_by_city(city)
  
  saved_request = (session.preferences or {}).get("custom_request") or ""
  query_text = " ".join([adjustment_request, *_weather_query_terms(weather)])
  wardrobe = _get_candidate_wardrobe(db, user_id, query_text, f"{adjustment_request} {saved_request}")

  if current_items:
    candidate_ids = {item.id for item in wardrobe}
    wardrobe.extend(item for item in current_items if item.id not in candidate_ids)
  
  # 构建衣物列表
  wardrobe_list = [
    {
      "id": item.id,
      "name": item.name,
      "name_en": item.name_en,
      "category": item.category,
      "color": item.color,
      "color_en": item.color_en,
      "season": item.season,
      "material": item.material,
      "material_en": item.material_en,
      "image_path": item.image_path
    }
    for item in wardrobe
  ]
  
  # 调用AI调整服务
  result = adjust_outfit_with_conversation(
    session_id=session_id,
    adjustment_request=adjustment_request,
    user_profile={
      "id": user.id,
      "gender": user.gender,
      "age": user.age,
      "height": user.height,
      "weight": user.weight,
      "city": user.city
    },
    wardrobe_items=wardrobe_list,
    weather=weather,
    preferences=session.preferences,
    conversation_history=session.conversation_history,
    current_outfit=current_outfit,
    db=db,
    locked_item_id=locked_item_id,
  )

  outfits = _validate_outfits(result.get("outfits", []), locked_item_id)
  if locked_item_id is not None and not outfits:
    candidates_by_id = {item["id"]: item for item in wardrobe_list}
    previous_outfit = {"items": [candidates_by_id[item_id] for item_id in current_outfit]}
    outfits = _validate_outfits([previous_outfit], locked_item_id)
    if outfits:
      outfits[0]["description"] = ("本轮未生成满足锁定要求的新搭配，已沿用原方案。"
                                   + outfits[0]["description"])

  # 保存调整结果
  if outfits:
    first_outfit = outfits[0]
    outfit_ids = [item["id"] for item in first_outfit.get("items", [])]
    
    ConversationManager.add_message(
      db, session_id, "assistant",
      first_outfit.get("description", "调整了推荐方案"),
      outfit_ids
    )
    ConversationManager.update_current_outfit(db, session_id, outfit_ids)
  else:
    notice = _outfit_gap_notice(db, user_id)
    if locked_item_id is not None:
      notice += "已保留锁定设置。若要更换锁定的衣物，可以先解除锁定。"
    ConversationManager.add_message(db, session_id, "assistant", notice)
  
  # 获取更新后的会话历史和衣物映射
  updated_session = ConversationManager.get_session(db, session_id)
  
  all_item_ids = set()
  for msg in updated_session.conversation_history or []:
    if "outfit_ids" in msg:
      all_item_ids.update(msg["outfit_ids"])
  
  # 批量查询衣物信息
  items_map = {}
  if all_item_ids:
    items = db.query(WardrobeItem).filter(WardrobeItem.id.in_(all_item_ids), WardrobeItem.user_id == user.id).all()
    items_map = {
      item.id: {
        "id": item.id,
        "name": item.name,
        "category": item.category,
        "color": item.color,
        "image_path": item.image_path
      }
      for item in items
    }
  
  return {
    "session_id": session_id,
    "outfits": outfits,
    "styling_references": result.get("styling_references", []),
    "conversation_history": updated_session.conversation_history,
    "items_map": items_map
  }


@router.get("/sessions")
def get_user_sessions(
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
  """获取用户的会话列表（自动过滤过期会话）"""
  from datetime import datetime, timedelta
  
  sessions = ConversationManager.get_user_sessions(db, user.id, limit, offset)
  
  # 过滤3天前的会话不显示（处理updated_at为None的情况）
  cutoff_date = datetime.now() - timedelta(days=3)
  active_sessions = [s for s in sessions if s.updated_at and s.updated_at >= cutoff_date]
  
  return {
    "sessions": [
      {
        "session_id": session.session_id,
        "created_at": session.created_at.isoformat(),
        "updated_at": session.updated_at.isoformat(),
        "preferences": session.preferences,
        "message_count": len(session.conversation_history or []),
        "preview": (session.conversation_history[0].get("content", "") 
                   if session.conversation_history and len(session.conversation_history) > 0 
                   else "新会话")
      }
      for session in active_sessions
    ],
    "has_more": len(sessions) == limit  # 如果返回数量等于limit，说明可能还有更多
  }


@router.get("/sessions/{session_id}")
def get_session_detail(
    session_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
  """获取会话详情和完整历史"""
  session = ConversationManager.get_session(db, session_id)
  if not session:
    raise HTTPException(status_code=404, detail="会话不存在")
  
  if session.user_id != user.id:
    raise HTTPException(status_code=403, detail="无权访问此会话")
  
  # 获取对话中涉及的所有衣物ID
  all_item_ids = set()
  for msg in session.conversation_history or []:
    if "outfit_ids" in msg:
      all_item_ids.update(msg["outfit_ids"])
  
  # 批量查询衣物信息
  items_map = {}
  if all_item_ids:
    items = db.query(WardrobeItem).filter(WardrobeItem.id.in_(all_item_ids), WardrobeItem.user_id == user.id).all()
    items_map = {
      item.id: {
        "id": item.id,
        "name": item.name,
        "category": item.category,
        "color": item.color,
        "image_path": item.image_path
      }
      for item in items
    }
  
  return {
    "session_id": session.session_id,
    "created_at": session.created_at.isoformat(),
    "updated_at": session.updated_at.isoformat(),
    "preferences": session.preferences,
    "conversation_history": session.conversation_history,
    "current_outfit": _last_visible_outfit(session.conversation_history),
    "items_map": items_map
  }


@router.delete("/sessions/{session_id}/messages/{message_index}")
def delete_conversation_message(
    session_id: str,
    message_index: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
  """删除对话中的特定消息"""
  # 验证会话存在且属于该用户
  session = ConversationManager.get_session(db, session_id)
  if not session:
    raise HTTPException(status_code=404, detail="会话不存在")
  
  if session.user_id != user.id:
    raise HTTPException(status_code=403, detail="无权操作此会话")
  
  try:
    ConversationManager.delete_message(db, session_id, message_index)
    return {
      "success": True,
      "message": "消息已删除",
      "remaining_count": len(session.conversation_history or []) - 1
    }
  except ValueError as e:
    raise HTTPException(status_code=400, detail=str(e))


@router.delete("/sessions/{session_id}")
def delete_session(
    session_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
  """删除整个会话"""
  # 验证会话存在且属于该用户
  session = ConversationManager.get_session(db, session_id)
  if not session:
    raise HTTPException(status_code=404, detail="会话不存在")
  
  if session.user_id != user.id:
    raise HTTPException(status_code=403, detail="无权删除此会话")
  
  # 删除会话
  ConversationManager.delete_session(db, session_id)
  
  return {
    "success": True,
    "message": "会话已删除"
  }


@router.delete("/sessions")
def delete_all_sessions(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
  """清空用户的所有会话"""
  count = ConversationManager.delete_all_user_sessions(db, user.id)
  
  return {
    "success": True,
    "message": f"已清空 {count} 个会话",
    "deleted_count": count
  }
