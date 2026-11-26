"""把 FashionStylist 的非商业穿搭案例用于推荐时的检索参考。"""
import argparse
import csv
from datetime import datetime, timedelta, timezone
import logging
from pathlib import Path
import re


COLLECTION_NAME = "fashionstylist_adult_v1"
SOURCE_URL = "https://github.com/recsys-benchmark/FashionStylist"
LICENSE_URL = SOURCE_URL + "/blob/main/LICENSE"
MAX_REFERENCES = 3
MAX_REFERENCE_CHARS = 320

OCCASIONS = {
  "校园": ("学校", "上课", "校园"),
  "商务": ("面试", "上班", "通勤", "商务"),
  "社交": ("赴宴", "聚会", "约会", "婚礼", "正式活动"),
  "运动": ("运动", "健身", "跑步"),
  "出行": ("出游", "旅行", "爬山", "徒步", "户外"),
  "居家": ("居家", "在家"),
  "日常": ("日常",),
}

OCCASION_VALUES = {
  "Daily": "日常", "Work": "商务", "Business": "商务", "Formal": "商务",
  "Party": "社交", "Date": "社交", "Travel": "出行", "Outdoor": "出行", "Home": "居家",
}
SEASON_BY_MONTH = "冬冬春春春夏夏夏秋秋秋冬"
logger = logging.getLogger(__name__)


def _services():
  from app.services.embedding_service import get_embedding_service

  service = get_embedding_service()
  return service.text_encoder, service.chroma_client


def _read_fashionstylist(dataset_dir: Path) -> dict:
  dataset_dir = dataset_dir.resolve()
  if (dataset_dir / "Dataset").is_dir():
    dataset_dir = dataset_dir / "Dataset"

  records = {}
  for subset in ("Female", "Male"):
    csv_files = list((dataset_dir / subset).glob("look(b*.csv"))
    if len(csv_files) != 1:
      raise ValueError(f"{dataset_dir / subset} 中应有一份中文版 look(b*.csv")

    csv_path = csv_files[0]
    try:
      content = csv_path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
      content = csv_path.read_text(encoding="gb18030")

    reader = csv.DictReader(content.splitlines(keepends=True))
    if not {"outfitID", "look", "season", "occasion"} <= set(reader.fieldnames or []):
      raise ValueError(f"{csv_path.name} 缺少 FashionStylist 的案例字段")

    subset_count = 0
    for row in reader:
      outfit_id = (row["outfitID"] or "").strip()
      description = " ".join((row["look"] or "").split())
      if not outfit_id or not description:
        continue
      season = (row["season"] or "").strip()
      occasion = (row["occasion"] or "").strip()
      metadata = {"season": season, "occasion": occasion}
      metadata.update({f"season_{value}": 1 for value in "春夏秋冬" if value in season})
      metadata.update({f"occasion_{value}": 1 for value in OCCASIONS if value in occasion})
      records[f"{subset.lower()}:{outfit_id}"] = (description, metadata)
      subset_count += 1
    if not subset_count:
      raise ValueError(f"{csv_path.name} 没有可导入的案例")

  return records


def index_fashionstylist(dataset_dir: Path) -> int:
  records = _read_fashionstylist(dataset_dir)
  encoder, client = _services()
  if encoder is None or client is None:
    raise RuntimeError("请先准备项目的文本向量模型和 ChromaDB，再导入案例")

  case_ids = list(records)
  documents = [description for description, _ in records.values()]
  metadatas = [metadata for _, metadata in records.values()]
  texts = [
    f"{metadata['season']} {metadata['occasion']} {document}"
    for document, metadata in zip(documents, metadatas)
  ]
  embeddings = encoder.encode(texts, batch_size=32, convert_to_numpy=True, normalize_embeddings=True).tolist()
  collection = client.get_or_create_collection(name=COLLECTION_NAME, embedding_function=None)
  collection.upsert(ids=case_ids, embeddings=embeddings, documents=documents, metadatas=metadatas)
  return len(case_ids)


def retrieve_styling_references(
    preferences: dict | None,
    weather: dict,
    adjustment_request: str = "",
) -> list[dict]:
  preferences = preferences or {}
  saved_request = preferences.get("custom_request") or ""
  user_text = " ".join([adjustment_request, saved_request]).strip()
  occasion = next((
    value for request in (adjustment_request, saved_request)
    for value, terms in OCCASIONS.items() if any(term in request for term in terms)
  ), None)
  if occasion is None:
    occasion = OCCASION_VALUES.get(preferences.get("occasion"))
    if occasion == "日常" and preferences.get("style") == "Preppy":
      occasion = "校园"

  explicit_season = re.search(r"([春夏秋冬])(?:天|季|日)", user_text)
  local_month = datetime.now(timezone(timedelta(hours=8))).month
  season = explicit_season.group(1) if explicit_season else SEASON_BY_MONTH[local_month - 1]

  query_parts = [user_text[:500], season, occasion or "日常", preferences.get("style") or "",
                 preferences.get("color_preference") or ""]
  if not weather.get("is_fallback"):
    query_parts.extend(str(weather[key]) for key in ("condition", "temp_min", "temp_max") if weather.get(key) is not None)

  try:
    encoder, client = _services()
    if encoder is None or client is None:
      return []
    try:
      collection = client.get_collection(name=COLLECTION_NAME, embedding_function=None)
    except Exception:
      # 案例库是可选的。未导入时推荐仍可正常使用。
      return []

    count = min(MAX_REFERENCES, collection.count())
    if not count:
      return []
    query_vector = encoder.encode(
      [" ".join(part for part in query_parts if part)], convert_to_numpy=True, normalize_embeddings=True
    ).tolist()
    season_filter = {f"season_{season}": 1}
    if occasion:
      occasion_filter = {f"occasion_{occasion}": 1}
      filters = [{"$and": [occasion_filter, season_filter]}, occasion_filter, season_filter, None]
    else:
      filters = [season_filter, None]

    for where in filters:
      result = collection.query(
        query_embeddings=query_vector, n_results=count, where=where, include=["documents", "metadatas"]
      )
      references = [
        {
          "id": case_id,
          "season": metadata["season"],
          "occasion": metadata["occasion"],
          "source_url": SOURCE_URL,
          "license_url": LICENSE_URL,
          "description": document if len(document) <= MAX_REFERENCE_CHARS else document[:MAX_REFERENCE_CHARS - 1] + "…",
        }
        for case_id, document, metadata in zip(
          (result["ids"] or [[]])[0],
          (result["documents"] or [[]])[0],
          (result["metadatas"] or [[]])[0],
        )
      ]
      if references:
        return references
  except Exception:
    logger.warning("FashionStylist 案例检索失败，继续生成推荐", exc_info=True)
  return []


def main():
  parser = argparse.ArgumentParser(description="导入 FashionStylist 中文成人穿搭案例")
  parser.add_argument("dataset_dir", type=Path, help="FashionStylist 仓库路径或其中的 Dataset 目录")
  args = parser.parse_args()
  try:
    count = index_fashionstylist(args.dataset_dir)
  except (OSError, RuntimeError, ValueError) as error:
    parser.exit(1, f"导入失败：{error}\n")
  print(f"已导入或更新 {count} 条 FashionStylist 案例。")


if __name__ == "__main__":
  main()
