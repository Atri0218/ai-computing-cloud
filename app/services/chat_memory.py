"""历史会话的记忆窗口：按 token 预算决定这一轮把多少历史回喂给模型。

为什么不引 tiktoken：它自带的是 OpenAI 的 cl100k/o200k 词表，而这里既不是 GPT
也不是 bge——qwen 与 bge-m3 各有自己的分词器，用一个错词表算出来的"精确值"
比"粗略但方向对"的估计更危险：它会让人以为预算是被严格遵守的。
估算只用来决定丢哪几轮，真正的硬上限由 max_tokens（输出侧）守。

口径：预算只约束【历史对话】，不含 system 提示词与本轮检索资料。
理由是这两块大小固定且已由配置约束（top_k ≤ kb_max_top_k、每块 ≤ chunk_max_size），
把它们算进历史预算会让"资料多的那几轮"莫名其妙丢历史，反而更难解释。
"""

from __future__ import annotations

from collections.abc import Sequence

from app.core.config import settings

# 中日韩一个字基本就是一个 token；西文与数字约 4 个字符一个 token。
# 区间取宽一点：宁可高估历史（多留一轮少留一轮的差别很小），不要低估到撑爆上下文。
_WIDE_RANGES = (
    (0x2E80, 0x2FFF),  # CJK 部首、康熙部首
    (0x3000, 0x303F),  # CJK 标点
    (0x3040, 0x30FF),  # 平假名、片假名
    (0x3100, 0x312F),  # 注音
    (0x3400, 0x4DBF),  # 扩展 A
    (0x4E00, 0x9FFF),  # 基本汉字
    (0xF900, 0xFAFF),  # 兼容汉字
    (0xFE30, 0xFE4F),  # CJK 兼容形式
    (0xFF00, 0xFF60),  # 全角字符
    (0x20000, 0x2FA1F),  # 扩展 B 及以后（含代理对，按 1 个宽字符估）
)


def _is_wide(char: str) -> bool:
    code = ord(char)
    return any(lo <= code <= hi for lo, hi in _WIDE_RANGES)


def estimate_tokens(text: str) -> int:
    """粗估一段文本的 token 数：宽字符 1 个、其余每 4 个字符算 1 个。"""
    wide = sum(1 for ch in text if _is_wide(ch))
    return wide + (len(text) - wide + 3) // 4


def estimate_messages_tokens(items: Sequence[str]) -> int:
    """若干条文本的合计估算，额外给每条 4 token 的角色/分隔开销。

    消息条数多时这部分不可忽略：50 轮历史就是 200 token 的结构开销。
    """
    return sum(estimate_tokens(text) + 4 for text in items)


def trim_history(
    history: Sequence[tuple[str, str]],
    *,
    budget: int | None = None,
) -> list[tuple[str, str]]:
    """把历史裁进 token 预算，整轮丢弃，不拆轮。

    一轮 = 一条 user + 其后紧跟的 assistant。丢弃时按"最近的先留"从后往前累加，
    所以被裁掉的总是最早的那些轮——追问依赖的正是近处的上下文。

    为什么必须整轮：留下没有提问的半句回答，模型会把它当成既定结论去解释；
    拆成"问不答"也一样，等于告诉模型上一轮没答完。

    留不下预算时仍保留最近一轮：完全没有历史时"它""上面那条"这类指代必然失效，
    而这恰恰是历史会话功能存在的理由。
    """
    limit = settings.chat_memory_token_limit if budget is None else budget
    turns = _group_turns(history)
    if limit <= 0:
        return []

    kept: list[list[tuple[str, str]]] = []
    used = 0
    for turn in reversed(turns):
        cost = estimate_messages_tokens([content for _, content in turn])
        if kept and used + cost > limit:
            break
        kept.append(turn)
        used += cost
    flat = [message for turn in reversed(kept) for message in turn]
    return flat


def _group_turns(history: Sequence[tuple[str, str]]) -> list[list[tuple[str, str]]]:
    """按 user 开头分组；开头若残留孤儿消息，一并归进第一轮，不做静默丢弃。"""
    turns: list[list[tuple[str, str]]] = []
    for role, content in history:
        if role == "user" or not turns:
            turns.append([(role, content)])
        else:
            turns[-1].append((role, content))
    return turns


__all__ = ["estimate_messages_tokens", "estimate_tokens", "trim_history"]
