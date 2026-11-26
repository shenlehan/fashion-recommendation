"""Qwen-Image-2.1 outfit editing with the Garments2Look editing adapter."""

import math
import os
from pathlib import Path
from threading import Lock

from PIL import Image, ImageDraw, ImageFont, ImageOps


_GARMENT_NAMES = {
    "inner_top": "an inner top",
    "mid_top": "a top",
    "outer_top": "an outer jacket or coat",
    "bottom": "a lower-body garment",
    "full_body": "a one-piece garment",
    "upper_body": "an upper-body garment",
    "lower_body": "a lower-body garment",
}
_LAYERED_CATEGORIES = {"inner_top", "mid_top", "outer_top", "full_body"}
_DEFAULT_MODELS = Path(__file__).resolve().parents[1] / "models"
_EDITING_LORA = "Qwen-Image-2.1-LoRA-2-refer-97068-editing-epoch-0.safetensors"
_REFERENCE_LIMIT = 12
_TARGET_SIZE = (768, 1024)


def _numbered_collage(images: list[Image.Image]) -> Image.Image:
    columns = min(3, len(images))
    rows = (len(images) + columns - 1) // columns
    tile = 320
    collage = Image.new("RGB", (columns * tile, rows * tile), "white")
    draw = ImageDraw.Draw(collage)
    font = ImageFont.load_default(size=24)
    for index, garment in enumerate(images):
        row, column = divmod(index, columns)
        left, top = column * tile, row * tile
        thumbnail = ImageOps.contain(garment, (tile - 24, tile - 52), Image.Resampling.LANCZOS)
        collage.paste(thumbnail, (left + (tile - thumbnail.width) // 2, top + 40), thumbnail.getchannel("A"))
        draw.text((left + 14, top + 11), f"({index + 1})", fill="black", font=font)
    return collage


def _editing_prompt(categories: list[str]) -> str:
    items = ", ".join(
        f"({number}) {_GARMENT_NAMES.get(category, 'a garment')}"
        for number, category in enumerate(categories, start=1)
    )
    layers = [
        str(number)
        for number, category in enumerate(categories, start=1)
        if category in _LAYERED_CATEGORIES
    ]
    prompt = (
        "Preserve the identity, face, body shape, pose, and background of the person in Figure 1. "
        f"Dress the person in the numbered garments in Figure 2: {items}. "
        "Match the garment colors, patterns, and shapes, and preserve clothing outside the edited areas."
    )
    if len(layers) > 1:
        prompt += " Apply these layers from innermost to outermost: " + " -> ".join(f"({part})" for part in layers) + "."
    return prompt


class QwenOutfitTryOn:
    max_garments = _REFERENCE_LIMIT

    def __init__(self) -> None:
        base = Path(os.getenv("QWEN_VTON_MODEL_DIR", str(_DEFAULT_MODELS / "Qwen-Image-2.1"))).expanduser()
        lora = Path(os.getenv("QWEN_VTON_LORA_PATH", str(_DEFAULT_MODELS / "Garments2Look-LoRA" / _EDITING_LORA))).expanduser()
        processor = base / "processor"
        if not processor.is_dir():
            raise FileNotFoundError(f"Qwen-Image-2.1 缺少 processor 目录: {processor}")
        if not lora.is_file():
            raise FileNotFoundError(f"Garments2Look 编辑 LoRA 不存在: {lora}")

        patterns = (
            "transformer/diffusion_pytorch_model*.safetensors",
            "text_encoder/model*.safetensors",
            "vae/diffusion_pytorch_model.safetensors",
        )
        weights = [sorted(str(path) for path in base.glob(pattern) if path.is_file()) for pattern in patterns]
        for pattern, paths in zip(patterns, weights):
            if not paths:
                raise FileNotFoundError(f"Qwen-Image-2.1 缺少权重: {base / pattern}")

        import torch
        from diffsynth.pipelines.qwen_image_21 import ModelConfig, QwenImage21Pipeline

        if not torch.cuda.is_available() or not torch.cuda.is_bf16_supported():
            raise RuntimeError("Qwen-Image-2.1 试穿需要支持 BF16 的 CUDA GPU")

        load_options = {}
        placement = {}
        vram_limit = os.getenv("QWEN_VTON_VRAM_LIMIT_GB")
        if vram_limit:
            limit = float(vram_limit)
            if not math.isfinite(limit) or limit < 0:
                raise ValueError("QWEN_VTON_VRAM_LIMIT_GB 须为非负有限数值")
            load_options["vram_limit"] = limit
            placement = {
                "offload_dtype": torch.bfloat16,
                "offload_device": "cpu",
                "onload_dtype": torch.bfloat16,
                "onload_device": "cpu",
                "preparing_dtype": torch.bfloat16,
                "preparing_device": "cuda",
                "computation_dtype": torch.bfloat16,
                "computation_device": "cuda",
            }

        configs = [ModelConfig(path=paths if len(paths) > 1 else paths[0], **placement) for paths in weights]
        self.pipeline = QwenImage21Pipeline.from_pretrained(
            torch_dtype=torch.bfloat16,
            device="cuda",
            model_configs=configs,
            processor_config=ModelConfig(path=str(processor)),
            **load_options,
        )
        self.pipeline.load_lora(self.pipeline.dit, str(lora))
        self.lock = Lock()

    def __call__(self, person: Image.Image, garments: list[Image.Image], categories: list[str]) -> Image.Image:
        origin = ImageOps.pad(person.convert("RGB"), _TARGET_SIZE, Image.Resampling.LANCZOS, color=(127, 127, 127))
        collage = _numbered_collage(garments)
        prompt = _editing_prompt(categories)
        with self.lock:
            return self.pipeline(
                prompt=prompt,
                edit_image=[origin, collage],
                cfg_scale=1.0,
                seed=0,
                num_inference_steps=40,
                height=origin.height,
                width=origin.width,
            ).convert("RGB")
