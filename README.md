# Fashion Recommendation System

> 完整文档请查看 [`docs/`](./docs/) 目录

## 快速开始

### AutoDL 部署
```bash
cd scripts/deployment
bash autodl_install.sh  # 安装环境
bash start.sh           # 启动服务
```

### 文档导航
- [项目介绍](./docs/README.md) - 完整文档
- [AutoDL 快速启动](./docs/QUICKSTART_AUTODL.md) - 3分钟部署
- [AutoDL 详细配置](./docs/AUTODL_SETUP.md) - 完整配置
- [代码上传指南](./docs/UPLOAD_GUIDE.md) - Windows 到 AutoDL

### 核心功能
1. **智能衣橱管理** - AI 自动识别分类
2. **语义搜索** - 自然语言检索
3. **场景推荐** - 天气/场合智能推荐
4. **多轮对话调整** - 连续优化穿搭方案（“换个外套”、“更暖色系”）
5. **虚拟试衣** - 实时预览上身效果

### 技术栈
- **后端**: FastAPI + Qwen3-VL (8B) + Redis
- **前端**: React 19.1 + Vite
- **AI**: CatVTON (ICLR 2025) + AutoMasker + RAG

### 目录结构
```
fashion-recommendation/
├── docs/              # 项目文档
├── scripts/           # 脚本工具
│   ├── deployment/   # 部署脚本
│   └── utils/        # 工具脚本
├── backend/          # FastAPI 后端
├── frontend/         # React 前端
└── ml/               # AI 服务
```

### FashionStylist 穿搭案例库

在服务器准备好项目依赖和向量模型后，先将 [FashionStylist](https://github.com/recsys-benchmark/FashionStylist) 数据放在项目之外。启动后端前，在项目的 `backend` 目录执行：

```bash
python -m app.services.fashion_stylist /path/to/FashionStylist
```

导入读取 `Dataset/Female` 和 `Dataset/Male` 下的中文整套搭配 CSV，使用现有文本向量模型写入独立的 ChromaDB 集合。重复导入会按案例编号更新索引。推荐时每次最多取三条参考，未导入时继续使用衣橱推荐。保留数据来源和 [CC BY-NC 4.0 许可](https://github.com/recsys-benchmark/FashionStylist/blob/main/LICENSE)，用于非商业研究和演示。

### Qwen-Image-2.1 试穿试用

试穿服务默认使用 CatVTON。试用整套生成时，在服务器准备独立的 `g2l-lora` Conda 环境，按 [Garments2Look 发布说明](https://huggingface.co/ArtmeScienceLab/Garments2Look-LoRA#installation-and-download) 安装配套 DiffSynth 运行时，并在该环境安装 `fastapi`、`uvicorn`、`python-multipart`。需要准备 Qwen-Image-2.1 底模和 2.1 的 **editing** LoRA。

```bash
export QWEN_VTON_MODEL_DIR=/path/to/Qwen-Image-2.1
export QWEN_VTON_LORA_PATH=/path/to/Qwen-Image-2.1-LoRA-2-refer-97068-editing-epoch-0.safetensors
VTON_MODEL=qwen-image-2.1 bash start.sh
```

模型加载后，`curl -fsS http://127.0.0.1:8001/health` 会返回当前模型。单件与整套试穿继续使用现有页面和接口，整套衣物会按编号合成参考图。用 `VTON_MODEL=catvton bash start.sh` 可以切回。24 GB 显卡试跑可设置 `QWEN_VTON_VRAM_LIMIT_GB` 让 DiffSynth 使用 CPU 卸载，显存占用和速度以实测为准。

### 系统要求
- GPU: RTX 4090 (24GB) / A100 (40GB+)
- 内存: 30GB+
- 存储: 80GB+

---

**更多详情请查看 [完整文档](./docs/README.md)**
