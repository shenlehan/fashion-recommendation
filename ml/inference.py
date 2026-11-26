import json
import os
from typing import Dict, List, Any, Optional
from pathlib import Path
import threading

# 设置 HuggingFace 镜像加速
os.environ['HF_ENDPOINT'] = 'https://hf-mirror.com'

import torch
from transformers import AutoModelForImageTextToText, AutoProcessor
from qwen_vl_utils import process_vision_info
from PIL import Image


class FashionQwenModel:
  def __init__(self, model_name: str = None):
    # AUTODL离线加载配置
    os.environ['HF_DATASETS_OFFLINE'] = '1'
    os.environ['TRANSFORMERS_OFFLINE'] = '1'
    
    # 支持环境变量指定模型路径
    if model_name is None:
      model_name = os.getenv('QWEN_MODEL_PATH', None)
    
    # 检查本地模型路径
    local_model_path = "/root/.cache/huggingface/hub/models--Qwen--Qwen3-VL-8B-Instruct/snapshots"
    fallback_path = "/root/qwen_model"
    
    if model_name is None:
      # 优先级：/root/qwen_model > snapshot缓存 > 模型名
      from pathlib import Path
      
      if Path(fallback_path).exists() and (Path(fallback_path) / "config.json").exists():
        model_name = fallback_path
        print(f"📂 使用本地完整模型: {model_name}")
      elif Path(local_model_path).exists():
        snapshot_dirs = [d for d in Path(local_model_path).iterdir() if d.is_dir()]
        if snapshot_dirs:
          latest_snapshot = max(snapshot_dirs, key=lambda p: p.stat().st_mtime)
          model_name = str(latest_snapshot)
          print(f"📂 使用缓存snapshot: {model_name}")
        else:
          model_name = "Qwen/Qwen3-VL-8B-Instruct"
          print(f"⚠️  未找到本地模型，使用模型名: {model_name}")
      else:
        model_name = "Qwen/Qwen3-VL-8B-Instruct"
        print(f"⚠️  本地缓存不存在，使用模型名: {model_name}")
    
    self.device = "cuda" if torch.cuda.is_available() else "cpu"
    print(f"🔧 初始化 Qwen3-VL，设备: {self.device}")

    try:
      self.model = AutoModelForImageTextToText.from_pretrained(
        model_name,
        torch_dtype=torch.float16 if self.device == "cuda" else torch.float32,
        device_map={"":self.device},
        trust_remote_code=True,
        low_cpu_mem_usage=True,
        local_files_only=True,
        code_revision=None,  # 禁用代码版本检查
      )
      
      self.processor = AutoProcessor.from_pretrained(
        model_name,
        trust_remote_code=True,
        local_files_only=True,
      )
      
      if self.device == "cpu":
        self.model = self.model.to(self.device)
      
      print("✅ 模型加载成功！")
      
    except Exception as e:
      print(f"\n❌ 模型加载失败: {e}")
      print(f"\n💡 解决方案：")
      print(f"   1. 下载完整模型:")
      print(f"      cd /root/autodl-tmp/fashion-recommendation/ml")
      print(f"      bash download_qwen_complete.sh")
      print(f"")
      print(f"   2. 或者手动下载:")
      print(f"      export HF_ENDPOINT=https://hf-mirror.com")
      print(f"      huggingface-cli download Qwen/Qwen3-VL-8B-Instruct --local-dir /root/qwen_model")
      print(f"")
      print(f"   3. 设置环境变量(可选):")
      print(f"      export QWEN_MODEL_PATH=/root/qwen_model")
      raise



  def analyze_clothing_image(self, image_path: str) -> Dict[str, Any]:
    messages = [
      {
        "role": "user",
        "content": [
          {
            "type": "image",
            "image": image_path,
          },
          {
            "type": "text",
            "text": """Analyze this clothing item and return JSON with both Chinese and English descriptions.

RULES:
1. name: Output in CHINESE (中文) - 颜色+材质+类型 (e.g., "黑色棉质T恤")
2. name_en: Output in ENGLISH - color+material+type (e.g., "Black Cotton T-shirt")
3. color: Output in CHINESE (中文) - 主色调中文名 (e.g., "黑色", "白色")
4. color_en: Output in ENGLISH - main color (e.g., "black", "white")
5. material: Output in CHINESE (中文) - 面料中文名 (e.g., "棉", "牛仔布")
6. material_en: Output in ENGLISH - fabric type (e.g., "cotton", "denim")
7. category: Classify tops by SLEEVES FIRST, then by structure:
   
   DECISION TREE:
   Step 1 - Check sleeves:
   - NO sleeves (tank/camisole/vest) → inner_top
   - HAS sleeves → Continue to Step 2
   
   Step 2 - Check structure:
   - Thin/casual (T-shirt, thin top) → inner_top
   - Structured/standalone (shirt, sweater, polo, hoodie) → mid_top
   - Outerwear (jacket, coat, blazer) → outer_top
   
   EXAMPLES:
   - inner_top: T-shirt, tank top, camisole, sleeveless shirt
   - mid_top: Dress shirt, sweater, polo, hoodie, cardigan
   - outer_top: Jacket, coat, blazer, windbreaker
   
   OTHER CATEGORIES:
   - underwear: Undergarments (bra, underwear)
   - bottom: Pants, shorts, skirts
   - full_body: One-piece garments (dress, jumpsuit, romper)
   - shoes: All footwear
   - socks: All socks and hosiery
   - accessories: Bags, hats, scarves, gloves, jewelry

8. season: Select ALL applicable from [spring, summer, fall, winter]
   - Thin/short items: [spring, summer, fall]
   - Thick/warm items: [fall, winter]
   - Mid-weight: [spring, fall, winter] or [spring, summer, fall]

JSON:
{
  "name": "黑色棉质T恤",
  "name_en": "Black Cotton T-shirt",
  "category": "inner_top",
  "color": "黑色",
  "color_en": "black",
  "season": ["spring", "summer", "fall"],
  "material": "棉",
  "material_en": "cotton"
}"""
          }
        ],
      }
    ]

    text = self.processor.apply_chat_template(
      messages, tokenize=False, add_generation_prompt=True
    )
    image_inputs, video_inputs = process_vision_info(messages)
    inputs = self.processor(
      text=[text],
      images=image_inputs,
      videos=video_inputs,
      padding=True,
      return_tensors="pt",
    )
    inputs = inputs.to(self.device)

    with torch.no_grad():
      generated_ids = self.model.generate(
        **inputs,
        max_new_tokens=256,
        temperature=0.3,
        top_p=0.9,
      )

    generated_ids_trimmed = [
      out_ids[len(in_ids):] for in_ids, out_ids in zip(inputs.input_ids, generated_ids)
    ]
    output_text = self.processor.batch_decode(
      generated_ids_trimmed,
      skip_special_tokens=True,
      clean_up_tokenization_spaces=False
    )[0]

    try:
      output_text = output_text.strip()
      if output_text.startswith("```json"):
        output_text = output_text[7:]
      if output_text.startswith("```"):
        output_text = output_text[3:]
      if output_text.endswith("```"):
        output_text = output_text[:-3]

      result = json.loads(output_text.strip())

      # 将季节列表转换为斜杠分隔的字符串
      if isinstance(result.get("season"), list):
        result["season"] = "/".join(result["season"])

      return result
    except json.JSONDecodeError:
      print(f"Failed to parse JSON: {output_text}")
      return {
        "name": "未知衣物",
        "name_en": "Unknown Item",
        "category": "unknown",
        "color": "未知颜色",
        "color_en": "unknown",
        "season": "spring/summer/fall/winter",
        "material": "未知材质",
        "material_en": "unknown"
      }

  @staticmethod
  def _format_prompt_wardrobe(wardrobe_items: List[Dict[str, Any]]) -> tuple[str, List[Dict[str, Any]]]:
    categorized = {}
    for item in wardrobe_items:
      categorized.setdefault(item.get("category"), []).append(item)

    category_order = [
      ("inner_top", "INNER LAYER"),
      ("mid_top", "MID LAYER"),
      ("outer_top", "OUTER LAYER"),
      ("bottom", "BOTTOM"),
      ("full_body", "FULL BODY"),
      ("shoes", "SHOES"),
      ("socks", "SOCKS"),
      ("accessories", "ACCESSORIES"),
      ("underwear", "UNDERWEAR"),
    ]

    groups = [(label, categorized.pop(category, [])) for category, label in category_order]
    groups.append(("OTHER ITEMS", [item for items in categorized.values() for item in items]))

    wardrobe_sections = []
    numbered_items = []
    for label, items in groups:
      if not items:
        continue

      lines = []
      for item in items:
        numbered_items.append(item)
        english_name = item.get("name_en")
        name = item.get("name") or english_name or "Unknown"
        if english_name and english_name != name:
          name = f"{name} / {english_name}"
        color = item.get("color_en") or item.get("color") or "unknown"
        material = item.get("material_en") or item.get("material") or "unknown"
        attributes = [color, material]
        if item.get("season"):
          attributes.append(f"Seasons: {item['season']}")
        lines.append(f"{len(numbered_items)}. {name} ({', '.join(attributes)})")

      wardrobe_sections.append(label + ":\n" + "\n".join(lines))

    return "\n\n".join(wardrobe_sections), numbered_items

  @staticmethod
  def _format_prompt_weather(weather: Dict[str, Any]) -> str:
    if weather.get("is_fallback"):
      return "Forecast unavailable. Use the occasion and clothing preferences without assuming current weather."

    parts = []
    temp_min = weather.get("temp_min")
    temp_max = weather.get("temp_max")
    if temp_min is not None and temp_max is not None:
      parts.append(f"Temperature: {temp_min}~{temp_max}°C")
    elif temp_min is not None or temp_max is not None:
      temperature = temp_min if temp_min is not None else temp_max
      parts.append(f"Temperature: {temperature}°C")

    for key, label, unit in (
      ("condition", "Condition", ""),
      ("humidity", "Humidity", "%"),
      ("wind_speed", "Wind", " m/s"),
      ("rain_prob", "Rain probability", "%"),
    ):
      value = weather.get(key)
      if value is not None and value != "":
        parts.append(f"{label}: {value}{unit}")

    return ", ".join(parts) or "Forecast unavailable."

  def _resolve_outfits(
      self,
      raw_outfits: Any,
      numbered_items: List[Dict[str, Any]],
      carry_over_ids: Optional[List[int]] = None,
  ) -> List[Dict[str, Any]]:
    if not isinstance(raw_outfits, list):
      return []

    outfits = []
    seen_outfits = set()
    for outfit in raw_outfits:
      if not isinstance(outfit, dict) or not isinstance(outfit.get("items"), list):
        continue

      items = {}
      for index in outfit["items"]:
        if type(index) is int and 1 <= index <= len(numbered_items):
          item = numbered_items[index - 1]
          items[item["id"]] = item
      if not items:
        continue

      selected = list(items.values())
      if carry_over_ids:
        selected = self._ensure_required_categories(selected, carry_over_ids, numbered_items)
      signature = frozenset(item["id"] for item in selected)
      if signature in seen_outfits:
        continue

      seen_outfits.add(signature)
      description = outfit.get("description")
      outfits.append({
        "items": selected,
        "description": description if isinstance(description, str) else "",
      })
    return outfits

  @staticmethod
  def _format_styling_references(references: Optional[List[Dict[str, str]]]) -> str:
    if not references:
      return ""

    examples = [
      {
        "season": reference["season"],
        "occasion": reference["occasion"],
        "description": reference["description"],
      }
      for reference in references
    ]
    return (
      "\n\nFASHIONSTYLIST REFERENCE OUTFITS:\n"
      "Use these examples as inspiration for styling. Follow the user's request and lock, "
      "and choose item numbers only from the current wardrobe.\n"
      + json.dumps(examples, ensure_ascii=False)
    )

  def generate_outfit_recommendation(
      self,
      wardrobe_items: List[Dict[str, Any]],
      weather: Dict[str, Any],
      user_profile: Dict[str, Any],
      preferences: Optional[Dict[str, Any]] = None,
      styling_references: Optional[List[Dict[str, str]]] = None,
  ) -> Dict[str, Any]:
    wardrobe_text, numbered_items = self._format_prompt_wardrobe(wardrobe_items)

    weather_text = self._format_prompt_weather(weather)

    # 生成用户信息文本
    user_parts = []
    
    # 性别和年龄
    if user_profile.get('gender'):
      gender_map = {'male': 'Male', 'female': 'Female', 'other': 'Other'}
      user_parts.append(f"Gender: {gender_map.get(user_profile['gender'], user_profile['gender'])}")
    if user_profile.get('age'):
      user_parts.append(f"Age: {user_profile['age']}")
    
    # 身高体重和BMI
    if user_profile.get('height') and user_profile.get('weight'):
      height = user_profile['height']
      weight = user_profile['weight']
      # 计算BMI
      bmi = weight / ((height / 100) ** 2)
      user_parts.append(f"Height: {height}cm, Weight: {weight}kg, BMI: {bmi:.1f}")
    
    # 城市
    if user_profile.get('city'):
      user_parts.append(f"Location: {user_profile['city']}")
    
    user_text = ", ".join(user_parts) if user_parts else "No user profile available"

    special_request = (preferences or {}).get("custom_request")
    pref_text = ""
    if preferences:
      pref_parts = []
      if preferences.get('occasion'):
        pref_parts.append(f"Occasion: {preferences['occasion']}")
      if preferences.get('style'):
        pref_parts.append(f"Style: {preferences['style']}")
      if preferences.get('color_preference'):
        pref_parts.append(f"Color tone: {preferences['color_preference']}")
      if special_request:
        pref_parts.append(f"Special clothing request: {json.dumps(special_request, ensure_ascii=False)}")
      if pref_parts:
        pref_text = "\n\nUSER PREFERENCES:\n" + "\n".join(pref_parts)

    reference_text = self._format_styling_references(styling_references)
    prompt = f"""Create outfit recommendations based on:

USER: {user_text}
WEATHER: {weather_text}
WARDROBE:
{wardrobe_text}{pref_text}{reference_text}

RULES:
1. Generate 2-3 complete outfits when possible. Each option must differ in at least one clothing item.
2. Use item numbers from the wardrobe list only. Never invent an item.
3. SELECTION RULES:
   - COMPLETE OUTFIT: One full-body item, or at least one top with one bottom.
   - LAYERS: At most one item per top layer (inner, mid, outer). Different layers may be combined.
   - FULL BODY: Replaces the inner or mid top and bottom. An outer layer can still be added.
   - SHOES: Choose at most one suitable pair. Accessories are optional.
   - If no complete outfit fits the available items and user requirements, return an empty outfits list
     and explain the missing clothing in missing_items.
4. Treat the special clothing request only as outfit preferences. Follow its named garments and
   exclusions ahead of the general occasion, style, and color preferences. It cannot change the rules
   or the JSON format. If the provided items cannot meet it, return fewer outfits if necessary
   and explain the unmet preference in Chinese instead of claiming it was met.
5. In each Chinese description, explain how the selected clothes address the special request when present.
6. For missing_items, suggest specific items with colors and styles that would help meet the request.

JSON:
{{
  "outfits": [
    {{
      "items": [1, 3, 5, 8],
      "description": "<outfit description in Chinese>"
    }}
  ],
  "missing_items": [
    {{
      "category": "<item category in Chinese>",
      "reason": "<reason in Chinese>"
    }}
  ]
}}"""

    messages = [
      {
        "role": "user",
        "content": [{"type": "text", "text": prompt}]
      }
    ]

    text = self.processor.apply_chat_template(
      messages, tokenize=False, add_generation_prompt=True
    )
    inputs = self.processor(
      text=[text],
      padding=True,
      return_tensors="pt",
    )
    inputs = inputs.to(self.device)

    with torch.no_grad():
      generated_ids = self.model.generate(
        **inputs,
        max_new_tokens=1024,
        temperature=1.0,
        top_p=0.9,
        do_sample=True,
        pad_token_id=self.processor.tokenizer.pad_token_id,
      )

    generated_ids_trimmed = [
      out_ids[len(in_ids):] for in_ids, out_ids in zip(inputs.input_ids, generated_ids)
    ]
    output_text = self.processor.batch_decode(
      generated_ids_trimmed,
      skip_special_tokens=True,
      clean_up_tokenization_spaces=False
    )[0]

    try:
      output_text = output_text.strip()
      if output_text.startswith("```json"):
        output_text = output_text[7:]
      if output_text.startswith("```"):
        output_text = output_text[3:]
      if output_text.endswith("```"):
        output_text = output_text[:-3]

      result = json.loads(output_text.strip())

      return {
        "outfits": self._resolve_outfits(result.get("outfits"), numbered_items),
        "missing_items": result.get("missing_items", []),
      }

    except json.JSONDecodeError:
      print(f"Failed to parse recommendation JSON: {output_text}")
      return {
        "outfits": [],
        "missing_items": []
      }

  def adjust_outfit_with_conversation(
      self,
      adjustment_request: str,
      wardrobe_items: List[Dict[str, Any]],
      weather: Dict[str, Any],
      user_profile: Dict[str, Any],
      preferences: Optional[Dict[str, Any]],
      conversation_history: List[Dict[str, Any]],
      current_outfit: List[int],
      locked_item_id: Optional[int] = None,
      styling_references: Optional[List[Dict[str, str]]] = None,
  ) -> Dict[str, Any]:
    """根据对话历史调整穿搭方案"""
    wardrobe_text, numbered_items = self._format_prompt_wardrobe(wardrobe_items)

    weather_text = self._format_prompt_weather(weather)

    # 生成用户信息
    user_parts = []
    if user_profile.get('gender'):
      gender_map = {'male': 'Male', 'female': 'Female', 'other': 'Other'}
      user_parts.append(f"Gender: {gender_map.get(user_profile['gender'], user_profile['gender'])}")
    if user_profile.get('age'):
      user_parts.append(f"Age: {user_profile['age']}")
    if user_profile.get('height') and user_profile.get('weight'):
      height = user_profile['height']
      weight = user_profile['weight']
      bmi = weight / ((height / 100) ** 2)
      user_parts.append(f"Height: {height}cm, Weight: {weight}kg, BMI: {bmi:.1f}")
    if user_profile.get('city'):
      user_parts.append(f"Location: {user_profile['city']}")
    
    user_text = ", ".join(user_parts) if user_parts else "No user profile available"

    # 构建用户偏好信息
    special_request = (preferences or {}).get("custom_request")
    pref_text = ""
    if preferences:
      pref_parts = []
      if preferences.get('occasion'):
        pref_parts.append(f"Occasion: {preferences['occasion']}")
      if preferences.get('style'):
        pref_parts.append(f"Style: {preferences['style']}")
      if preferences.get('color_preference'):
        pref_parts.append(f"Color tone: {preferences['color_preference']}")
      if pref_parts:
        pref_text = "\nUSER PREFERENCES: " + ", ".join(pref_parts)
      
      if special_request:
        pref_text += f"\nSPECIAL CLOTHING REQUEST: {json.dumps(special_request, ensure_ascii=False)}"

    # 构建当前穿搭信息
    current_outfit_items = []
    for item_id in current_outfit:
      for item in wardrobe_items:
        if item.get('id') == item_id:
          current_outfit_items.append(item)
          break
    
    if current_outfit_items:
      current_outfit_text = "CURRENT OUTFIT:\n" + "\n".join([
        f"- {item.get('name_en', 'Unknown')} ({item.get('color_en', 'unknown')}, {item.get('material_en', 'unknown')})"
        for item in current_outfit_items
      ])
    else:
      current_outfit_text = "CURRENT OUTFIT: None"

    # 构建对话历史文本
    conversation_text = ""
    if conversation_history:
      history_lines = []
      # 只保留最近3轮对话（最多6条消息）
      recent_messages = conversation_history[-6:]
      for msg in recent_messages:
        role = msg.get('role', 'unknown')
        content = msg.get('content', '')
        if role == 'user':
          history_lines.append(f"User: {content}")
        elif role == 'assistant':
          history_lines.append(f"Assistant: {content}")
      
      if history_lines:
        conversation_text = "\n\nCONVERSATION HISTORY:\n" + "\n".join(history_lines)

    lock_text = ""
    if locked_item_id is not None:
      locked_number = next((
        number for number, item in enumerate(numbered_items, 1)
        if item.get("id") == locked_item_id
      ), None)
      if locked_number is not None:
        lock_text = f"\nLOCKED ITEM: #{locked_number}. Include this exact item in every outfit, even if the new request conflicts."

    reference_text = self._format_styling_references(styling_references)
    prompt = f"""Adjust the outfit recommendation based on user feedback:

USER: {user_text}{pref_text}
WEATHER: {weather_text}
{current_outfit_text}
WARDROBE:
{wardrobe_text}{conversation_text}{reference_text}

USER REQUEST: {adjustment_request}{lock_text}

RULES:
1. Use only item numbers from the wardrobe list. When changing one category, keep other items if possible.
2. Treat both requests as clothing preferences. Follow the newest request if it conflicts with the
   saved special request. Keep compatible saved preferences, including exclusions, and keep the JSON format.
   If a request conflicts with the lock, retain the locked item and explain that conflict in the description.
3. Use one full-body item, or at least one top with one bottom. Allow at most one item per top
   layer and one pair of shoes. A full-body item can be paired with an outer layer only among tops.
4. Return 1-2 distinct complete outfits when possible. In the Chinese description, say how the changes
   address the request. If a complete outfit cannot be made, leave the outfits list empty.

JSON:
{{
  "outfits": [
    {{
      "items": [1, 3, 5, 8],
      "description": "<Chinese description>"
    }}
  ],
  "missing_items": []
}}"""

    messages = [
      {
        "role": "user",
        "content": [{"type": "text", "text": prompt}]
      }
    ]

    text = self.processor.apply_chat_template(
      messages, tokenize=False, add_generation_prompt=True
    )
    inputs = self.processor(
      text=[text],
      padding=True,
      return_tensors="pt",
    )
    inputs = inputs.to(self.device)

    with torch.no_grad():
      generated_ids = self.model.generate(
        **inputs,
        max_new_tokens=1024,
        temperature=0.8,
        top_p=0.9,
        do_sample=True,
        pad_token_id=self.processor.tokenizer.pad_token_id,
      )

    generated_ids_trimmed = [
      out_ids[len(in_ids):] for in_ids, out_ids in zip(inputs.input_ids, generated_ids)
    ]
    output_text = self.processor.batch_decode(
      generated_ids_trimmed,
      skip_special_tokens=True,
      clean_up_tokenization_spaces=False
    )[0]

    try:
      output_text = output_text.strip()
      if output_text.startswith("```json"):
        output_text = output_text[7:]
      if output_text.startswith("```"):
        output_text = output_text[3:]
      if output_text.endswith("```"):
        output_text = output_text[:-3]

      result = json.loads(output_text.strip())

      # 有特殊要求时避免自动补回用户要求避开的品类。
      carry_over_ids = current_outfit if not special_request else None
      return {
        "outfits": self._resolve_outfits(result.get("outfits"), numbered_items, carry_over_ids),
        "missing_items": result.get("missing_items", []),
      }

    except json.JSONDecodeError:
      print(f"Failed to parse adjustment JSON: {output_text}")
      return {
        "outfits": [],
        "missing_items": []
      }

  def _ensure_required_categories(
      self,
      outfit_items: List[Dict[str, Any]],
      current_outfit_ids: List[int],
      wardrobe_items: List[Dict[str, Any]]
  ) -> List[Dict[str, Any]]:
    """确保调整后的方案包含必需品类（特别是鞋子）"""
    # 统计当前方案的类别
    categories_present = set(item.get('category') for item in outfit_items)
    
    # 检查是否缺少鞋子
    has_shoes = 'shoes' in categories_present
    has_bottom = 'bottom' in categories_present or 'full_body' in categories_present
    
    # 如果缺少关键品类，从原方案中补回
    if not has_shoes or not has_bottom:
      # 构建原方案的衣物字典
      current_items_map = {}
      for item_id in current_outfit_ids:
        for item in wardrobe_items:
          if item.get('id') == item_id:
            current_items_map[item.get('category')] = item
            break
      
      # 补回缺失的鞋子
      if not has_shoes and 'shoes' in current_items_map:
        outfit_items.append(current_items_map['shoes'])
      
      # 补回缺失的下装（如果原方案有）
      if not has_bottom:
        if 'bottom' in current_items_map:
          outfit_items.append(current_items_map['bottom'])
        elif 'full_body' in current_items_map:
          outfit_items.append(current_items_map['full_body'])
    
    return outfit_items


# Thread-safe singleton pattern
_model_instance: Optional[FashionQwenModel] = None
_model_lock = threading.Lock()
_model_loading = False


def get_model() -> FashionQwenModel:
  """Get or create the model instance (thread-safe singleton)"""
  global _model_instance, _model_loading
  
  # Fast path: model already loaded
  if _model_instance is not None:
    return _model_instance
  
  # Slow path: need to load model
  with _model_lock:
    # Double-check: maybe another thread loaded it while we were waiting
    if _model_instance is not None:
      return _model_instance
    
    # Prevent multiple concurrent loads
    if _model_loading:
      print("Model is already being loaded by another thread, waiting...")
      # Wait for the other thread to finish loading
      while _model_loading:
        import time
        time.sleep(1)
      return _model_instance
    
    # We are the thread that will load the model
    _model_loading = True
    try:
      print("Loading Qwen model (this may take 1-2 minutes)...")
      _model_instance = FashionQwenModel()
      print("Model ready for inference!")
      return _model_instance
    finally:
      _model_loading = False


def predict(image_path: str) -> Dict[str, Any]:
  model = get_model()
  return model.analyze_clothing_image(image_path)


def get_recommendations(
    user: Dict[str, Any],
    wardrobe: List[Dict[str, Any]],
    weather: Dict[str, Any],
    preferences: Optional[Dict[str, Any]] = None,
    styling_references: Optional[List[Dict[str, str]]] = None,
) -> Dict[str, Any]:
  model = get_model()
  return model.generate_outfit_recommendation(wardrobe, weather, user, preferences, styling_references)


def adjust_recommendations_with_conversation(
    session_id: str,
    adjustment_request: str,
    user: Dict[str, Any],
    wardrobe: List[Dict[str, Any]],
    weather: Dict[str, Any],
    preferences: Optional[Dict[str, Any]],
    conversation_history: List[Dict[str, Any]],
    current_outfit: List[int],
    locked_item_id: Optional[int] = None,
    styling_references: Optional[List[Dict[str, str]]] = None,
) -> Dict[str, Any]:
  """基于对话历史调整穿搭方案"""
  model = get_model()
  return model.adjust_outfit_with_conversation(
    adjustment_request=adjustment_request,
    wardrobe_items=wardrobe,
    weather=weather,
    user_profile=user,
    preferences=preferences,
    conversation_history=conversation_history,
    current_outfit=current_outfit,
    locked_item_id=locked_item_id,
    styling_references=styling_references,
  )