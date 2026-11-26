from typing import Dict, List, Any, Optional

from app.services.fashion_stylist import retrieve_styling_references


def generate_outfit_recommendations(
    user_profile: Dict[str, Any],
    wardrobe_items: List[Dict[str, Any]],
    weather: Dict[str, Any],
    preferences: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
  try:
    from recommendation.logic import get_recommendations
    references = retrieve_styling_references(preferences, weather) if wardrobe_items else []
    result = get_recommendations(
      user=user_profile,
      wardrobe=wardrobe_items,
      weather=weather,
      preferences=preferences,
      styling_references=references,
    )
    return {**result, "styling_references": references}
  except Exception as e:
    print(f"Error in recommendation service: {e}")
    import traceback
    traceback.print_exc()
    return {
      "outfits": [
        {"items": wardrobe_items[:2],
         "description": "系统降级推荐（模型错误）"},
      ] if wardrobe_items else [],
      "missing_items": []
    }


def adjust_outfit_with_conversation(
    session_id: str,
    adjustment_request: str,
    user_profile: Dict[str, Any],
    wardrobe_items: List[Dict[str, Any]],
    weather: Dict[str, Any],
    preferences: Optional[Dict[str, Any]],
    conversation_history: List[Dict[str, Any]],
    current_outfit: List[int],
    db,
    locked_item_id: Optional[int] = None,
) -> Dict[str, Any]:
  """基于对话历史调整穿搭方案"""
  try:
    from recommendation.logic import adjust_recommendations_with_conversation
    references = retrieve_styling_references(preferences, weather, adjustment_request) if wardrobe_items else []
    result = adjust_recommendations_with_conversation(
      session_id=session_id,
      adjustment_request=adjustment_request,
      user=user_profile,
      wardrobe=wardrobe_items,
      weather=weather,
      preferences=preferences,
      conversation_history=conversation_history,
      current_outfit=current_outfit,
      locked_item_id=locked_item_id,
      styling_references=references,
    )
    return {**result, "styling_references": references}
  except ImportError:
    if locked_item_id is not None:
      return {"outfits": [], "missing_items": []}
    # 降级方案：返回重新生成的推荐
    return generate_outfit_recommendations(
      user_profile, wardrobe_items, weather, preferences
    )
  except Exception as e:
    print(f"Error in adjustment service: {e}")
    import traceback
    traceback.print_exc()
    if locked_item_id is not None:
      return {"outfits": [], "missing_items": []}
    return {
      "outfits": [
        {"items": wardrobe_items[:2],
         "description": "系统降级推荐（调整失败）"},
      ] if wardrobe_items else [],
      "missing_items": []
    }
