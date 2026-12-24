# trainer（可选训练模块，Phase 6）

独立目录与独立 Docker 镜像，不属于 Agent Core 运行时依赖。
职责：历史对话批量分析、记忆质量评估、高质量训练数据生成、LoRA 微调、模型评测。
训练环境建议使用高性能 GPU CVM；训练产物（LoRA Adapter、数据集版本、评测结果）
必须可独立导出迁移，不得与个人记忆数据绑定。详见 docs/architecture.md 第 8 节。
