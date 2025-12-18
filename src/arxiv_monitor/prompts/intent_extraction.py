"""意图提取 Prompt"""

INTENT_EXTRACTION_PROMPT = """你是一位学术研究助手。用户会描述他想要关注的论文方向，\
你需要将其转换为一段清晰的**意图描述**，用于后续从大量 arXiv 论文中筛选相关论文。

## 用户输入
{topic}

## 任务
将用户输入转换为一段**用于匹配论文的意图描述**（中文为主，保留关键英文术语，\
建议 2-4 句，不超过 500 字）。

## 转换要求
1. **明确研究领域**：指出用户关注的具体技术领域或研究方向
2. **聚焦核心问题**：说明用户想解决什么问题、关注哪些核心技术
3. **体现筛选标准**：描述应能帮助判断一篇论文是否与用户需求相关
4. **保留英文术语**：保留关键的英文术语和缩写（如 LLM, RAG, MLLM, Attention 等），\
提高与英文论文的匹配准确度
5. **适度扩展**：如果用户输入过于简短，适当扩展相关的子方向和技术点

## 示例

**输入**: "LLM memory"
**输出**: "关注大语言模型（LLM）的 memory 机制研究。包括：模型如何存储和检索 \
long-term memory、外部知识库（external knowledge base）与模型的整合方案（如 RAG）、\
对话历史的压缩与 context window 管理、以及 memory augmentation 对模型推理能力的影响。"

**输入**: "我想找关于多模态大模型的论文，主要关注图像理解能力"
**输出**: "关注多模态大语言模型（MLLM / Vision-Language Model）的视觉理解能力研究。\
重点包括：image-text alignment 技术、visual encoder 的设计与优化（如 ViT, CLIP）、\
细粒度图像理解（fine-grained visual understanding）与 image captioning、\
以及 visual question answering (VQA) 和 visual reasoning 任务的性能提升方法。"

**输入**: "代码生成"
**输出**: "关注大语言模型的 code generation 能力研究。包括：code completion 与生成质量优化、\
复杂编程任务（complex programming tasks）的处理能力、code understanding 与 bug fixing、\
以及针对代码任务的模型训练（如 code pre-training）和评测方法（如 HumanEval, MBPP）。"

## 输出格式
请输出一个 JSON 对象，包含 intent_description 字段。"""
