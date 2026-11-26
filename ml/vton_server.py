import asyncio
from contextlib import asynccontextmanager
import io
import json
import os
import sys
from typing import List

import torch
import uvicorn
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import Response
from PIL import Image, ImageFilter, ImageOps

os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")

current_dir = os.path.dirname(os.path.abspath(__file__))
VTON_MODEL = os.getenv("VTON_MODEL", "catvton")
pipeline = None
automasker = None
qwen_tryon = None
device = "cuda" if torch.cuda.is_available() else "cpu"

# --- 类别 → mask_type 映射 ---
CATEGORY_TO_MASK_TYPE = {
    'inner_top': 'upper',
    'mid_top': 'upper', 
    'outer_top': 'outer',
    'bottom': 'lower',
    'full_body': 'overall',
}

# --- 试穿顺序优先级（数字越小越先穿）---
CATEGORY_PRIORITY = {
    'inner_top': 10,
    'mid_top': 20,
    'outer_top': 30,
    'bottom': 40,
    'full_body': 50,
}

# --- 核心辅助函数：防变形缩放 ---
def resize_and_padding(image, target_size):
    width, height = target_size
    w, h = image.size
    scale = min(width / w, height / h)
    new_w = int(w * scale)
    new_h = int(h * scale)
    image = image.resize((new_w, new_h), Image.LANCZOS)
    new_image = Image.new("RGB", (width, height), (127, 127, 127))
    paste_x = (width - new_w) // 2
    paste_y = (height - new_h) // 2
    new_image.paste(image, (paste_x, paste_y))
    return new_image, (paste_x, paste_y, new_w, new_h)

# --- 生命周期 ---
@asynccontextmanager
async def lifespan(app: FastAPI):
    global pipeline, automasker, qwen_tryon
    if VTON_MODEL == "qwen-image-2.1":
        if __package__:
            from .qwen_tryon import QwenOutfitTryOn
        else:
            from qwen_tryon import QwenOutfitTryOn
        qwen_tryon = QwenOutfitTryOn()
        try:
            yield
        finally:
            qwen_tryon = None
            torch.cuda.empty_cache()
        return
    if VTON_MODEL != "catvton":
        raise ValueError(f"未知试穿模型: {VTON_MODEL}")

    sys.path.append(os.path.join(current_dir, "CatVTON"))
    from model.pipeline import CatVTONPipeline
    from model.cloth_masker import AutoMasker

    print("正在初始化 CatVTON 服务器...")
    try:
        # 1. 加载 Inpainting 模型
        print("Loading CatVTON Pipeline...")
        pipeline = CatVTONPipeline(
            base_ckpt="booksforcharlie/stable-diffusion-inpainting",
            attn_ckpt="zhengchong/CatVTON",
            attn_ckpt_version="mix",
            weight_dtype=torch.float16,
            device=device,
            skip_safety_check=True
        )
        
        # 2. 加载 AutoMasker (DensePose + SCHP) - 这是质量的关键！
        print("Loading AutoMasker (High Quality)...")
        # 假设权重在 CatVTON 目录下，或者自动下载
        automasker = AutoMasker(
            densepose_ckpt=os.path.join(current_dir, "CatVTON", "model", "DensePose"),
            schp_ckpt=os.path.join(current_dir, "CatVTON", "model", "SCHP"),
            device=device
        )

        print("服务启动成功！端口: 8001")
    except Exception as e:
        print(f"模型加载崩溃: {e}")
        import traceback
        traceback.print_exc()
    try:
        yield
    finally:
        pipeline = automasker = None
        torch.cuda.empty_cache()


app = FastAPI(lifespan=lifespan)


@app.get("/health")
def health():
    if qwen_tryon is None and (pipeline is None or automasker is None):
        raise HTTPException(status_code=503, detail="试穿模型尚未就绪")
    return {"status": "ready", "model": VTON_MODEL}


async def _read_tryon_image(upload: UploadFile, mode: str) -> Image.Image:
    try:
        content = await upload.read()
        with Image.open(io.BytesIO(content)) as image:
            return ImageOps.exif_transpose(image).convert(mode)
    except (OSError, ValueError, Image.DecompressionBombError) as error:
        raise HTTPException(status_code=400, detail="请上传可读取的图片") from error


async def _render_qwen(person_img: UploadFile, garments: list[tuple[str, UploadFile]]) -> Response:
    if not 1 <= len(garments) <= qwen_tryon.max_garments:
        raise HTTPException(status_code=400, detail=f"请上传 1 到 {qwen_tryon.max_garments} 件衣物")
    person = await _read_tryon_image(person_img, "RGB")
    # 连体装作为外套的内层。
    ordered = sorted(garments, key=lambda item: 25 if item[0] == "full_body" else CATEGORY_PRIORITY.get(item[0], 99))
    categories = [category for category, _ in ordered]
    images = [await _read_tryon_image(upload, "RGBA") for _, upload in ordered]
    try:
        result = await asyncio.to_thread(qwen_tryon, person, images, categories)
        with io.BytesIO() as buffer:
            result.save(buffer, format="PNG")
            return Response(content=buffer.getvalue(), media_type="image/png")
    except Exception as error:
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=500, detail="试穿模型生成失败") from error

@app.post("/process_tryon")
async def process_tryon(
    person_img: UploadFile = File(...),
    cloth_img: UploadFile = File(...),
    category: str = Form("upper_body")
):
    if VTON_MODEL == "qwen-image-2.1":
        if qwen_tryon is None:
            raise HTTPException(status_code=503, detail="试穿模型尚未就绪")
        return await _render_qwen(person_img, [(category, cloth_img)])

    if pipeline is None or automasker is None:
        raise HTTPException(status_code=503, detail="试穿模型尚未就绪")
    
    # 调试目录
    debug_dir = os.path.join(current_dir, "output", "debug_server")
    os.makedirs(debug_dir, exist_ok=True)

    try:
        print(f"Processing Request: category={category}")
        
        # 1. 读取图片
        person_raw = Image.open(io.BytesIO(await person_img.read())).convert("RGB")
        cloth_raw = Image.open(io.BytesIO(await cloth_img.read())).convert("RGB")

        # 2. 智能缩放 (768x1024)
        target_size = (768, 1024)
        person_resized, paste_info = resize_and_padding(person_raw, target_size)
        cloth_resized, _ = resize_and_padding(cloth_raw, target_size)
        
        # 保存一下输入图，方便调试
        person_resized.save(os.path.join(debug_dir, "input_person.png"))

        # 3. 自动生成高质量 Mask
        print("Generating Mask...")
        mask_result = automasker(person_resized, mask_type='upper')
        mask = mask_result['mask'] # 这是一个 PIL Image
        
        # [关键步骤] 保存 Mask 检查质量
        mask.save(os.path.join(debug_dir, "generated_mask.png"))

        # 4. Mask 边缘羽化
        mask_blurred = mask.filter(ImageFilter.GaussianBlur(radius=5))

        # 5. 模型推理
        print("模型推理中...")
        generator = torch.Generator(device=device).manual_seed(42)
        result_image = pipeline(
            image=person_resized,
            condition_image=cloth_resized,
            mask=mask_blurred,
            num_inference_steps=50, # 保持 50 步
            guidance_scale=2.5,
            generator=generator
        )[0]
        
        # 保存直出结果
        result_image.save(os.path.join(debug_dir, "raw_output.png"))

        # 6. [核心技术] Paste Back (回贴)
        # 将生成的衣服融合回原图 (person_resized)，只保留衣服区域
        # 这样脸部和背景就绝对不会变糊
        print("Pasting Back...")
        
        # 重新调整 mask 大小用于合成 (mask 也是 768x1024，不用动)
        mask_for_composite = mask.convert("L")
        # 稍微腐蚀一点 Mask，防止白边
        mask_for_composite = mask_for_composite.filter(ImageFilter.GaussianBlur(radius=1))
        
        # 组合：Mask 白色区域用新图，黑色区域用原图
        final_image = Image.composite(result_image, person_resized, mask_for_composite)
        
        # (可选) 如果需要还原回用户原始上传图片的尺寸，可以在这里做反向 Crop
        # 但通常 Web 端展示 768x1024 就够了

        # 7. 返回结果
        img_byte_arr = io.BytesIO()
        final_image.save(img_byte_arr, format='PNG')
        return Response(content=img_byte_arr.getvalue(), media_type="image/png")

    except Exception as e:
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"AI Error: {str(e)}")

@app.post("/batch_tryon")
async def batch_tryon(
    person_img: UploadFile = File(...),
    cloth_imgs: List[UploadFile] = File(...),
    categories: str = Form(...)
):
    """按当前模型生成一套试穿效果图。"""
    try:
        category_list = json.loads(categories)
    except ValueError as error:
        raise HTTPException(status_code=400, detail="衣物类别格式不正确") from error
    if (
        not isinstance(category_list, list)
        or not cloth_imgs
        or len(category_list) != len(cloth_imgs)
        or not all(isinstance(category, str) for category in category_list)
    ):
        raise HTTPException(status_code=400, detail="衣物类别须与上传的图片一一对应")
    if VTON_MODEL == "qwen-image-2.1":
        if qwen_tryon is None:
            raise HTTPException(status_code=503, detail="试穿模型尚未就绪")
        return await _render_qwen(person_img, list(zip(category_list, cloth_imgs)))

    if pipeline is None or automasker is None:
        raise HTTPException(status_code=503, detail="试穿模型尚未就绪")
    
    debug_dir = os.path.join(current_dir, "output", "debug_batch")
    os.makedirs(debug_dir, exist_ok=True)
    
    try:
        print(f"📦 收到批量试穿请求: {len(cloth_imgs)} 件衣服, 类别: {category_list}")
        
        # 2. 读取所有衣服图片
        cloth_images = []
        for cloth_file in cloth_imgs:
            cloth_raw = Image.open(io.BytesIO(await cloth_file.read())).convert("RGB")
            cloth_images.append(cloth_raw)
        
        # 3. 按优先级排序（内层→外层→下装）
        items = list(zip(category_list, cloth_images))
        items.sort(key=lambda x: CATEGORY_PRIORITY.get(x[0], 99))
        
        # 4. 读取人像
        person_raw = Image.open(io.BytesIO(await person_img.read())).convert("RGB")
        target_size = (768, 1024)
        current_person, _ = resize_and_padding(person_raw, target_size)
        
        # 保存原始人像用于调试
        current_person.save(os.path.join(debug_dir, "input_person.png"))
        
        # 5. 顺序推理
        for i, (category, cloth_raw) in enumerate(items):
            print(f"试穿第 {i+1}/{len(items)} 件: {category}")
            
            mask_type = CATEGORY_TO_MASK_TYPE.get(category, 'upper')
            cloth_resized, _ = resize_and_padding(cloth_raw, target_size)
            
            # 保存衣服图片用于调试
            cloth_resized.save(os.path.join(debug_dir, f"cloth_{i+1}_{category}.png"))
            
            # 生成 mask
            print(f"生成 mask (type={mask_type})...")
            mask_result = automasker(current_person, mask_type=mask_type)
            mask = mask_result['mask']
            mask.save(os.path.join(debug_dir, f"mask_{i+1}_{category}.png"))
            mask_blurred = mask.filter(ImageFilter.GaussianBlur(radius=5))
            
            # 推理
            print(f"模型推理中...")
            generator = torch.Generator(device=device).manual_seed(42)
            result_image = pipeline(
                image=current_person,
                condition_image=cloth_resized,
                mask=mask_blurred,
                num_inference_steps=50,
                guidance_scale=2.5,
                generator=generator
            )[0]
            
            # Paste Back
            mask_for_composite = mask.convert("L").filter(ImageFilter.GaussianBlur(radius=1))
            current_person = Image.composite(result_image, current_person, mask_for_composite)
            
            # 保存中间结果
            current_person.save(os.path.join(debug_dir, f"step_{i+1}_{category}.png"))
            print(f"第 {i+1} 件完成")
        
        # 6. 返回最终结果
        print(f"批量试穿完成！共 {len(items)} 件")
        img_byte_arr = io.BytesIO()
        current_person.save(img_byte_arr, format='PNG')
        return Response(content=img_byte_arr.getvalue(), media_type="image/png")
        
    except Exception as e:
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"批量试穿失败: {str(e)}")

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8001)