# 可选独立训练镜像（建议在 GPU CVM 上使用，不作为核心 Agent 运行时依赖）
FROM python:3.11-slim
WORKDIR /trainer
RUN pip install --no-cache-dir httpx PyYAML
COPY . /trainer/
CMD ["python", "export_dataset.py", "--help"]
