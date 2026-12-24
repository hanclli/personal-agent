"""从个人 Agent 导出的 JSON 生成版本化 SFT 训练数据集（JSONL + manifest）。

原则：个人记忆与模型权重解耦，训练数据集仅用于风格/对话质量优化，
严禁将私密事实记忆固化为唯一存储。
"""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path


def build_sft_jsonl(export_json_path: Path, output_dir: Path) -> Path:
    data = json.loads(export_json_path.read_text(encoding="utf-8"))
    output_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_file = output_dir / f"sft-dataset-{ts}.jsonl"
    count = 0
    with out_file.open("w", encoding="utf-8") as f:
        for ep in data.get("episodes") or []:
            sample = {
                "messages": [
                    {"role": "user", "content": f"帮我回顾一下关于「{ep.get('title', '')}」的经历"},
                    {"role": "assistant", "content": f"我记得你曾经分享过：{ep.get('description', '')}"},
                ]
            }
            f.write(json.dumps(sample, ensure_ascii=False) + "\n")
            count += 1
    manifest = {
        "dataset_file": out_file.name,
        "sample_count": count,
        "created_at": ts,
    }
    (output_dir / f"dataset-manifest-{ts}.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return out_file


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Export SFT JSONL dataset from Agent export JSON")
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args()
    out = build_sft_jsonl(args.input, args.output_dir)
    print(f"Exported dataset -> {out}")
