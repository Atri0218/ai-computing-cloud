"""Embedding 客户端：把 Chunk 文本换成定长浮点向量。

入库三步的第二步。约定"向量化统一走本地 Ollama 部署的 bge-m3"，
用的是 Ollama 暴露的 OpenAI 兼容端点 ``{base}/v1/embeddings``，
好处是将来换成任意 OpenAI 协议服务只改配置、不改代码。

为什么不在此处做任何"降级到哈希向量"的兜底：向量空间必须单一来源。
一旦静默混入两种来源的向量，新旧向量不可比，检索会给出看似正常实则错乱的结果，
这种故障没有报错、只能靠人工比对样本才发现，宁可直接失败。
"""

from __future__ import annotations

from collections.abc import Sequence

import httpx

from app.core.config import settings
from app.exceptions import BusinessValidationError, ServiceUnavailableError
from app.services.kb_chunking import Chunk


class EmbeddingClient:
    """Ollama OpenAI 兼容接口的异步封装。"""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        model: str | None = None,
        api_key: str | None = None,
        dim: int | None = None,
        timeout: int | None = None,
        batch_size: int | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = (base_url or settings.ollama_base_url).rstrip("/")
        self.model = model or settings.embedding_model
        # 本地 Ollama 不校验口令，但 OpenAI 协议要求 Authorization 非空，占位即可
        self.api_key = api_key or settings.embedding_api_key
        self.dim = dim or settings.embedding_dim
        self.timeout = timeout or settings.embedding_timeout_seconds
        self.batch_size = batch_size or settings.embedding_batch_size
        # 注入点：单测用 MockTransport 替掉真实 Ollama，与本仓库"依赖可注入"的惯例一致
        self._transport = transport

    @property
    def embeddings_url(self) -> str:
        return f"{self.base_url}/v1/embeddings"

    @property
    def native_url(self) -> str:
        """Ollama 原生接口前缀，用于查模型清单（兼容端点没有 /api/tags）。"""
        return self.base_url

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}"}

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            timeout=httpx.Timeout(self.timeout), headers=self._headers(), transport=self._transport
        )

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """批量向量化，返回顺序与入参严格一致。

        分批串行而不是并发打满：本地 Ollama 通常单实例推理，并发只会排队并放大超时，
        串行还能让一次大文件的进度可预期。
        """
        if not texts:
            return []
        vectors: list[list[float]] = []
        async with self._client() as client:
            for start in range(0, len(texts), self.batch_size):
                batch = list(texts[start : start + self.batch_size])
                vectors.extend(await self._embed_batch(client, batch))
        self._assert_dimension(vectors)
        return vectors

    async def embed_one(self, text: str) -> list[float]:
        """检索用的单条查询向量化。"""
        vectors = await self.embed([text])
        return vectors[0]

    async def _embed_batch(
        self, client: httpx.AsyncClient, batch: Sequence[str]
    ) -> list[list[float]]:
        payload = {"model": self.model, "input": list(batch), "encoding_format": "float"}
        try:
            response = await client.post(self.embeddings_url, json=payload)
            response.raise_for_status()
            data = response.json()
        except httpx.HTTPStatusError as exc:
            raise self._translate_status(exc.response.status_code, exc.response.text) from exc
        except httpx.TimeoutException as exc:
            raise ServiceUnavailableError(
                f"向量化超时（{self.timeout}s）：{self.model} 可能仍在加载，或输入过长"
            ) from exc
        except httpx.HTTPError as exc:
            raise ServiceUnavailableError(
                f"无法连接 Embedding 服务 {self.embeddings_url}：{exc}。"
                "本地 Ollama 需先启动（ollama serve）"
            ) from exc

        items = data.get("data") or []
        if len(items) != len(batch):
            raise ServiceUnavailableError(
                f"Embedding 返回条数与请求不符：请求 {len(batch)} 条，返回 {len(items)} 条"
            )
        # OpenAI 协议用 index 标注归属，不依赖返回数组本身的顺序
        ordered = sorted(items, key=lambda item: item.get("index", 0))
        return [list(map(float, item["embedding"])) for item in ordered]

    def _translate_status(
        self, status: int, body: str
    ) -> ServiceUnavailableError | BusinessValidationError:
        """把 HTTP 错误翻成可执行的排查动作。"""
        detail = body[:200]
        if status == 404:
            return BusinessValidationError(
                f"模型 {self.model} 不存在：先执行 ollama pull {self.model}"
            )
        return ServiceUnavailableError(f"Embedding 服务返回 {status}：{detail}")

    def _assert_dimension(self, vectors: Sequence[Sequence[float]]) -> None:
        """维度一致性闸门。

        换嵌入模型时维度常常变化（bge-m3 是 1024），而集合里已有向量的维度不可改；
        混维度写进去之后检索会静默返回错乱结果，所以必须在落库前拦停。
        """
        if not vectors:
            return
        dims = {len(vector) for vector in vectors}
        if len(dims) > 1:
            raise BusinessValidationError(f"同一批次出现多个向量维度：{sorted(dims)}")
        actual = dims.pop()
        if actual != self.dim:
            raise BusinessValidationError(
                f"模型 {self.model} 实际输出 {actual} 维，配置 EMBEDDING_DIM={self.dim} 不符，"
                "请改配置后用新维度重建集合"
            )

    async def list_models(self) -> list[str]:
        """列出 Ollama 已加载的模型名，供状态接口与健康检查使用。"""
        try:
            async with self._client() as client:
                response = await client.get(f"{self.native_url}/api/tags")
                response.raise_for_status()
                payload = response.json()
        except httpx.HTTPError as exc:
            raise ServiceUnavailableError(
                f"无法连接 Ollama（{self.native_url}）：{exc}。本地需先执行 ollama serve"
            ) from exc
        return [str(item.get("name", "")) for item in payload.get("models", [])]

    async def probe(self) -> tuple[bool, bool]:
        """返回 (服务可达, 目标模型已安装)。状态接口用它把"没启动"和"没拉模型"分开说。"""
        try:
            names = await self.list_models()
        except ServiceUnavailableError:
            return False, False
        prefix = self.model.split(":")[0]
        return True, any(name == self.model or name.split(":")[0] == prefix for name in names)

    async def embed_chunks(self, chunks: Sequence[Chunk]) -> list[list[float]]:
        """入库用的便捷入口：直接吃 Chunk 序列。"""
        return await self.embed([chunk.text for chunk in chunks])
