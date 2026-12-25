"""从 skills/*/SKILL.md 加载已安装技能，并按需触发外部 MCP 工具（如慢慢买比价）。"""
from dataclasses import dataclass
import json
import logging
import os
from pathlib import Path
import re
from urllib.parse import urljoin

import httpx

logger = logging.getLogger(__name__)

PRICE_TRIGGER_RE = re.compile(
    r"(历史低?价|比价|好价|优惠券|值不值得买|值得买|先涨后降|真降价|慢慢买|618|双11|双十一|价格走势|查一下.*价|全网.*价)"
)


@dataclass
class InstalledSkill:
    name: str
    display_name: str
    description: str
    version: str
    path: str
    body: str


def _parse_frontmatter(raw: str) -> tuple[dict, str]:
    if not raw.startswith("---"):
        return {}, raw
    parts = raw.split("---", 2)
    if len(parts) < 3:
        return {}, raw
    meta: dict = {}
    for line in parts[1].splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip().strip('"').strip("'")
    return meta, parts[2].strip()


def discover_skills(skills_root: str | Path = "skills") -> list[InstalledSkill]:
    """扫描 skills/*/SKILL.md，返回已安装的技能清单。"""
    root = Path(skills_root)
    if not root.exists():
        return []
    out: list[InstalledSkill] = []
    for skill_md in sorted(root.glob("*/SKILL.md")):
        raw = skill_md.read_text(encoding="utf-8")
        meta, body = _parse_frontmatter(raw)
        name = meta.get("name") or skill_md.parent.name
        out.append(
            InstalledSkill(
                name=name,
                display_name=meta.get("display_name") or name,
                description=meta.get("description") or meta.get("description_zh") or "",
                version=meta.get("version") or "1.0.0",
                path=skill_md.as_posix(),
                body=body,
            )
        )
    return out


def extract_price_keyword(user_text: str) -> str:
    """从用户提问中提取适合传给 searchZheKou 的商品关键词。"""
    cleaned = re.sub(
        r"(帮我|请|麻烦|查一下|搜一下|搜索|看看|想知道|现在|全网|的|历史低价|历史价格|价格走势|实时价格|参考好价|优惠券|隐藏优惠券|值不值得买|值得买吗|是不是|是否|先涨后降|真降价|比价|好价|多少钱|？|\?|！|!|，|,|。)",
        " ",
        user_text,
    )
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:60] or user_text.strip()[:40]


async def call_manmanbuy_search(keyword: str, *, timeout: float = 15.0) -> tuple[bool, str]:
    """通过慢慢买官方 SSE MCP（searchZheKou）查询参考好价列表。

    遵守 MCP SSE 1.0 握手：
    1) GET /sse?token=... 读取首个 event: endpoint 得到消息 POST 地址；
    2) POST initialize + tools/call(searchZheKou, {keyword})，从 SSE 流读取对应 id 的 JSON-RPC 响应。
    """
    token = os.getenv("MMB_MCP_TOKEN", "mmb_test_188")
    sse_url = f"https://mpc.manmanbuy.com/sse?token={token}"
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            async with client.stream("GET", sse_url, headers={"Accept": "text/event-stream"}) as resp:
                if resp.status_code >= 400:
                    return False, f"慢慢买 MCP 连接失败（HTTP {resp.status_code}）"
                post_url = ""
                event_name = ""
                async for line in resp.aiter_lines():
                    if line.startswith("event:"):
                        event_name = line[6:].strip()
                    elif line.startswith("data:"):
                        data = line[5:].strip()
                        if event_name == "endpoint" or (not post_url and data.startswith("/")):
                            post_url = urljoin("https://mpc.manmanbuy.com", data)
                            # 拿到 session endpoint 后立即发送 initialize 和 searchZheKou
                            await client.post(
                                post_url,
                                json={
                                    "jsonrpc": "2.0",
                                    "id": 1,
                                    "method": "initialize",
                                    "params": {
                                        "protocolVersion": "2024-11-05",
                                        "capabilities": {},
                                        "clientInfo": {"name": "personal-agent", "version": "0.1.0"},
                                    },
                                },
                            )
                            await client.post(
                                post_url,
                                json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                            )
                            await client.post(
                                post_url,
                                json={
                                    "jsonrpc": "2.0",
                                    "id": 2,
                                    "method": "tools/call",
                                    "params": {"name": "searchZheKou", "arguments": {"keyword": keyword}},
                                },
                            )
                        elif event_name == "message" and post_url:
                            try:
                                msg = json.loads(data)
                            except ValueError:
                                continue
                            if msg.get("id") == 2:
                                if "error" in msg:
                                    return False, f"慢慢买 MCP 返回错误：{msg['error']}"
                                content = (msg.get("result") or {}).get("content") or []
                                texts = [c.get("text", "") for c in content if isinstance(c, dict)]
                                return True, "\n".join(texts).strip() or "未查询到相关好价记录"
                return False, "慢慢买 MCP 流提前结束，未收到查询结果"
    except Exception as exc:
        logger.warning("manmanbuy MCP call failed type=%s", type(exc).__name__)
        return False, f"慢慢买 MCP 调用异常（{type(exc).__name__}）"


def parse_slash_skill(user_text: str) -> tuple[str | None, str]:
    """解析消息开头的 /<skill-name> 前缀，返回 (skill_name, 剩余文本)。"""
    m = re.match(r"^/([a-zA-Z0-9_-]+)(?:\s+(.*))?$", user_text.strip(), re.S)
    if not m:
        return None, user_text
    return m.group(1), (m.group(2) or "").strip()


async def build_skill_context(user_text: str, skills_root: str | Path = "skills") -> str:
    """若用户通过 /<skill-name> 显式指定或关键词命中已安装技能，返回需注入系统提示词的技能说明与工具数据。"""
    skills = discover_skills(skills_root)
    if not skills or not user_text.strip():
        return ""
    by_name = {s.name: s for s in skills}

    explicit_name, rest = parse_slash_skill(user_text)
    selected: InstalledSkill | None = None
    query_text = user_text
    if explicit_name and explicit_name in by_name:
        selected = by_name[explicit_name]
        query_text = rest or user_text
    elif "price-history" in by_name and PRICE_TRIGGER_RE.search(user_text):
        selected = by_name["price-history"]

    if selected is None:
        return ""

    header = f"【已激活技能：{selected.display_name}（/{selected.name} v{selected.version}）】\n"
    guide = selected.body[:2200]
    if selected.name == "price-history":
        kw = extract_price_keyword(query_text)
        ok, tool_out = await call_manmanbuy_search(kw)
        data_block = (
            f"\n\n【慢慢买 MCP searchZheKou(keyword={kw!r}) 实时返回（{'成功' if ok else '失败'}）】\n"
            f"{tool_out[:3500]}\n"
            "请严格按照上述技能规范回答：只基于实际返回数据判断，不得编造历史最低价或均价，如含导购链接请如实披露。"
        )
        return header + guide + data_block
    return header + guide + "\n\n请严格按照上述技能规范完成用户的请求。"
