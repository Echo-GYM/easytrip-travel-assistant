"""本地 RAG：攻略知识库切片 + 免 API 的哈希向量检索。

关键取舍（也是省钱的核心）：
- Embedding 不调用远程 API，用字符 n-gram 哈希向量在本地算，0 成本、0 依赖；
- 检索只取 top-k（默认 3 条），每条再截断到 100 字，塞进提示词的上下文很短；
- 只有用户主动问"注意什么/攻略/贴士"时才检索，生成行程时默认不带 RAG。
如果以后要换 BGE 向量模型，只需要替换 embed() 和 _similarity() 两个函数。
"""
from __future__ import annotations

import hashlib
import math
import re
from pathlib import Path

from .config import settings

KB_DIR = Path(__file__).resolve().parents[1] / "data" / "kb"
DIM = 512


def _normalize(text: str) -> str:
    return re.sub(r"\s+", "", text.lower())


def embed(text: str) -> list[float]:
    """字符 1~3 gram 哈希到固定维度，L2 归一化。纯本地计算，不花钱。"""
    text = _normalize(text)
    vec = [0.0] * DIM
    for n in (1, 2, 3):
        for i in range(len(text) - n + 1):
            gram = text[i : i + n]
            idx = int(hashlib.md5(gram.encode("utf-8")).hexdigest()[:8], 16) % DIM
            vec[idx] += 1.0 / n
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


def _bigrams(text: str) -> set[str]:
    t = _normalize(text)
    if len(t) < 2:
        return {t} if t else set()
    return {t[i : i + 2] for i in range(len(t) - 1)}


def _cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


def _load_chunks() -> list[dict]:
    chunks: list[dict] = []
    if not KB_DIR.exists():
        return chunks
    for path in sorted(KB_DIR.glob("*.md")):
        for raw in path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            line = line.lstrip("-*0123456789. ").strip()
            if len(line) < 8:
                continue
            # 过长条目按句号再切一次，保证单条不超过约 120 字
            pieces = [p for p in re.split(r"(?<=。)", line) if p.strip()]
            buf = ""
            for piece in pieces:
                if len(buf) + len(piece) > 120 and buf:
                    chunks.append({"text": buf, "source": path.stem})
                    buf = piece
                else:
                    buf += piece
            if buf:
                chunks.append({"text": buf, "source": path.stem})
    for c in chunks:
        c["vector"] = embed(c["text"])
        c["grams"] = _bigrams(c["text"])
    return chunks


_CHUNKS: list[dict] | None = None


def index() -> list[dict]:
    global _CHUNKS
    if _CHUNKS is None:
        _CHUNKS = _load_chunks()
    return _CHUNKS


def stats() -> dict:
    chunks = index()
    return {"chunks": len(chunks), "dim": DIM, "sources": sorted({c["source"] for c in chunks})}


def retrieve(query: str, k: int | None = None, max_chars: int | None = None) -> list[dict]:
    k = k or settings.rag_top_k
    max_chars = max_chars or settings.rag_snippet_chars
    if not query.strip():
        return []
    q_vec = embed(query)
    q_grams = _bigrams(query)
    scored = []
    for chunk in index():
        cos = _cosine(q_vec, chunk["vector"])
        overlap = len(q_grams & chunk["grams"]) / (len(q_grams) or 1)
        score = 0.55 * cos + 0.45 * overlap
        if score > 0.05:
            scored.append((score, chunk))
    scored.sort(key=lambda x: -x[0])
    results = []
    for score, chunk in scored[:k]:
        text = chunk["text"]
        results.append(
            {
                "text": text if len(text) <= max_chars else text[:max_chars] + "…",
                "source": chunk["source"],
                "score": round(score, 3),
            }
        )
    return results


def context_block(query: str) -> str:
    """检索结果拼成一小段上下文，控制在 200 字以内。"""
    hits = retrieve(query)
    if not hits:
        return ""
    return "\n".join(f"- {h['text']}" for h in hits)