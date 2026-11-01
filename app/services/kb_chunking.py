"""文档预处理分块（Chunk）：原始文档 → 干净、语义完整、长度受控的片段序列。

入库三步里的第一步。为什么不能把整篇文档直接送 Embedding：
1. 一段长文里混了多个主题，向量会被平均成"哪个都不像"，余弦相似度失去区分度；
2. 多数嵌入模型有输入上限，超长文本会被静默截断，尾部知识直接丢失；
3. 检索命中后要把原文交给大模型，块太大等于把整本手册塞进上下文，RAG 反而更贵。

所以这里保证的是两件事：每块是一个语义单元（不切断句子），以及每块落在
配置的字数区间内（默认 200–500 字）。
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from app.exceptions import BusinessValidationError

# PDF 内嵌 CID 字体经常把"力/心/一/面"映射到康熙部首区（U+2F00–U+2FDF），
# 看起来一模一样，码位却不同：用户搜"算力"就永远匹配不到语料里的"算⼒"。
# 整体 NFKC 能还原这些字，但会顺带把"，：（）"压成半角，对中文语料太粗暴；
# 因此只对该区间逐字符归一化，区间外的文本原样保留。
_GLYPH_RANGES = ((0x2F00, 0x2FDF), (0xF900, 0xFAFF))

# 零宽字符与 BOM：PDF 抽取残留，对语义无贡献且会污染字符串比较
_ZERO_WIDTH = re.compile(r"[\u200b-\u200f\u2028\u2029\ufeff]")

# 控制字符（保留 \t\n\r 供后续换行处理）
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

# 纯页码行：PDF 每页页脚抽出来会变成一行孤立数字，是典型冗余噪声
_PAGE_NUMBER_LINE = re.compile(r"^[\s\-—–]*\d{1,4}[\s\-—–]*$")

# 纯符号行（分隔线之类）：整行没有任何汉字/字母/数字
_SYMBOL_ONLY_LINE = re.compile(r"^[^\w\u4e00-\u9fff]+$")

# 句末标点：中英混排都覆盖，用于把长段切成不可再分的原子句
_SENTENCE_ENDS = "。！？；!?;\n"

_MARKDOWN_HEADING = re.compile(r"^(#{1,6})\s+(.+)$")


def normalize_glyphs(text: str) -> str:
    """把康熙部首区/CJK 兼容区的字形还原成对应汉字，不动其它字符。"""
    chars: list[str] = []
    for ch in text:
        code = ord(ch)
        if any(start <= code <= end for start, end in _GLYPH_RANGES):
            mapped = unicodedata.normalize("NFKC", ch)
            chars.append(mapped if mapped != ch else ch)
        else:
            chars.append(ch)
    return "".join(chars)


def clean_text(raw: str) -> str:
    """清洗抽取出的原始文本：去噪声字符、折叠空白、剔除页码/符号等冗余行。

    只做"去噪"，不做"改写"：合并空格与换行属于表征清理，不删句子、不改词序，
    保证清洗后的文本仍是原文的保序子序列。
    """
    if not raw:
        return ""
    text = normalize_glyphs(raw.replace("\r\n", "\n").replace("\r", "\n"))
    text = _CONTROL.sub("", text)
    text = _ZERO_WIDTH.sub("", text)

    lines: list[str] = []
    for line in text.split("\n"):
        stripped = re.sub(r"[ \t\u3000]+", " ", line).strip()
        if not stripped:
            lines.append("")
            continue
        if _PAGE_NUMBER_LINE.match(stripped) or _SYMBOL_ONLY_LINE.match(stripped):
            continue
        lines.append(stripped)

    # 连续空行压成一个：段落边界用单个换行表达即可
    merged: list[str] = []
    for line in lines:
        if line == "" and merged and merged[-1] == "":
            continue
        merged.append(line)
    return "\n".join(merged).strip()


@dataclass(frozen=True)
class Section:
    """一个带来源位置的原文小节，是分块的输入单位。

    保留页码/章节名是为了让检索命中后能取出"第几页、哪一节"，
    否则大模型拿到片段也无从标注出处。
    """

    text: str
    page_no: int | None = None
    title: str | None = None


@dataclass(frozen=True)
class Chunk:
    """待向量化的最小语义单元。"""

    index: int
    text: str
    char_count: int
    page_no: int | None = None
    section_title: str | None = None


def _split_sentences(text: str) -> list[str]:
    """按句末标点切原子句，标点跟随句子保留。

    超长单句（整段无标点）后面由 _hard_split 兜底，不在这里制造破碎语义。
    """
    parts = re.split(f"(?<=[{_SENTENCE_ENDS}])", text)
    return [p.strip() for p in parts if p and p.strip()]


def _hard_split(sentence: str, max_size: int) -> list[str]:
    """无标点超长句按字数硬切。优先在逗号/空格处断开，减少读感上的突兀。"""
    if len(sentence) <= max_size:
        return [sentence]
    pieces: list[str] = []
    rest = sentence
    while len(rest) > max_size:
        window = rest[:max_size]
        cut = max(
            (window.rfind(sep) + 1 for sep in ("，", ", ", " ", "、")),
            default=-1,
        )
        # 断点太靠前（<40% 窗口）就等于没断，退回整窗口，保证前进而不是原地踏步
        pos = cut if cut > max_size * 0.4 else max_size
        pieces.append(rest[:pos].strip())
        rest = rest[pos:]
    if rest.strip():
        pieces.append(rest.strip())
    return [p for p in pieces if p]


def _pack_units(units: Sequence[str], size: int, overlap: int) -> list[str]:
    """把原子句贪心装成目标字数的块，块间回退若干句形成重叠。

    重叠按"整句"回退而不是按字符切片，是为了让重叠区本身也是完整句子，
    避免半截短语既污染向量又让原文看起来割裂。
    """
    if not units:
        return []
    chunks: list[str] = []
    i = 0
    while i < len(units):
        current: list[str] = []
        length = 0
        while i < len(units) and (not current or length + len(units[i]) <= size):
            current.append(units[i])
            length += len(units[i])
            i += 1
        chunks.append("".join(current))
        if i >= len(units):
            break
        # 从本块尾部回退出不超过 overlap 字数的句子，作为下一块的开头
        back = 0
        j = len(current) - 1
        while j > 0 and back + len(current[j]) <= overlap:
            back += len(current[j])
            j -= 1
        i = i - (len(current) - 1 - j)
        # 上面 j>0 的约束保证至少消费了 1 句，i 必然单调递增，不会死循环
    return chunks


def _merge_small(chunks: Sequence[str], min_size: int, max_size: int) -> list[str]:
    """把过短的碎块并入相邻块。

    合并只允许"不超出 max_size"，宁可留一个短块也不截断内容——
    丢弃或截断都是静默的知识损失，比检索精度下降更糟。
    """
    result: list[str] = []
    for chunk in chunks:
        if result and len(chunk) < min_size and len(result[-1]) + len(chunk) + 1 <= max_size:
            result[-1] = f"{result[-1]}{chunk}"
        else:
            result.append(chunk)
    # 首块过短且没并进去（只有一块的情况）保持原样，交给调用方决定
    return result


def split_sections(
    sections: Sequence[Section],
    *,
    size: int = 400,
    min_size: int = 200,
    max_size: int = 500,
    overlap: int = 80,
) -> list[Chunk]:
    """按小节分块并编上全局递增的 index。

    跨小节不合并：不同章节/页码的内容拼在一起会让元数据（页码、标题）自相矛盾。
    """
    if size >= max_size:
        raise BusinessValidationError("chunk_size 必须小于 chunk_max_size，否则上限永远兜不住")
    if overlap >= size:
        raise BusinessValidationError("chunk_overlap 必须小于 chunk_size，否则窗口无法前进")

    chunks: list[Chunk] = []
    for section in sections:
        if not section.text:
            continue
        units: list[str] = []
        for sentence in _split_sentences(section.text):
            units.extend(_hard_split(sentence, max_size))
        packed = _merge_small(_pack_units(units, size, overlap), min_size, max_size)
        for text in packed:
            if len(text) > max_size:  # 合并后仍可能因单句超长越界，最后兜一道
                for piece in _hard_split(text, max_size):
                    chunks.append(
                        Chunk(
                            index=len(chunks),
                            text=piece,
                            char_count=len(piece),
                            page_no=section.page_no,
                            section_title=section.title,
                        )
                    )
                continue
            chunks.append(
                Chunk(
                    index=len(chunks),
                    text=text,
                    char_count=len(text),
                    page_no=section.page_no,
                    section_title=section.title,
                )
            )
    return chunks


@dataclass(frozen=True)
class ChunkQuality:
    """一批分块的长度分布与越界计数，回答"这篇切得健不健康"。"""

    total: int
    band_start: int
    band_end: int
    min_chars: int
    max_chars: int
    avg_chars: int
    median_chars: int
    healthy: int
    too_small: int
    too_large: int
    small_indexes: tuple[int, ...]
    large_indexes: tuple[int, ...]


def chunk_quality(char_counts: Sequence[int], *, min_size: int, max_size: int) -> ChunkQuality:
    """按当前配置区间统计长度分布。``char_counts`` 需按分块序号顺序传入，
    返回的 ``small_indexes``/``large_indexes`` 就是这批顺序里的下标。

    阈值直接取 ``chunk_min_size``/``chunk_max_size``，不在这里另写一套数：分块用的
    就是这两个值，QC 换一套标准，报出来的"越界"就永远和实际执行过的规则对不上。

    两类越界的处置方式不同，所以分开计数：
    - 过碎通常**不是**缺陷。"知识点：X 是什么？"这种一句话小节清洗后本就不足 200 字，
      而跨小节合并是 ``split_sections`` 刻意禁止的（会让页码/小节元数据自相矛盾）。
    - 过大只可能是旧口径灌进来的存量：当前 ``_hard_split`` 保证新切的块不会超过
      ``max_size``。所以这个计数不为零，等于在提示"这篇得重新入库"。
    """
    lengths = sorted(char_counts)
    total = len(lengths)
    if not total:
        return ChunkQuality(0, min_size, max_size, 0, 0, 0, 0, 0, 0, 0, (), ())
    # 偶数取中间两个的均值：中位数要能反映"整批的腰在哪"，向下取整会把腰往上挪一块
    mid = total // 2
    median = lengths[mid] if total % 2 else (lengths[mid - 1] + lengths[mid]) // 2
    # 越界下标必须数原始顺序：数排序后的副本得到的是"排第几"，前端拿去定位块会指错
    too_small = [index for index, length in enumerate(char_counts) if length < min_size]
    too_large = [index for index, length in enumerate(char_counts) if length > max_size]
    return ChunkQuality(
        total=total,
        band_start=min_size,
        band_end=max_size,
        min_chars=lengths[0],
        max_chars=lengths[-1],
        avg_chars=round(sum(lengths) / total),
        median_chars=median,
        healthy=total - len(too_small) - len(too_large),
        too_small=len(too_small),
        too_large=len(too_large),
        small_indexes=tuple(too_small),
        large_indexes=tuple(too_large),
    )


def _heading_from(page_text: str) -> str | None:
    """从页首几行里挑一个"看起来像标题"的行。

    直接取首行会撞上代码块与表格（实测抽到过 ``text code=0`` 当标题），
    所以要求：够短、不以句读结尾、不是纯符号或数字。挑不出就返回 None，
    宁缺毋滥——错误的出处标题会误导大模型引用。
    """
    for line in page_text.split("\n", 5)[:5]:
        candidate = line.strip()
        if not (2 <= len(candidate) <= 40):
            continue
        if candidate[-1] in "。，、；：！？.,;:!?":
            continue
        if _SYMBOL_ONLY_LINE.match(candidate):
            continue
        return candidate
    return None


def _pdf_sections(path: Path) -> list[Section]:
    """PDF 逐页抽取。

    必须按页走：页码是设计材料点名的元数据，整篇一次性抽取就拿不到位置了。
    pypdf 在这份文档上能出中文（poppler 不能），代价是部首区需要归一化，
    已由 normalize_glyphs 处理。
    """
    from pypdf import PdfReader

    reader = PdfReader(path)
    sections: list[Section] = []
    for page_no, page in enumerate(reader.pages, start=1):
        text = clean_text(page.extract_text() or "")
        if not text:
            continue
        sections.append(Section(text=text, page_no=page_no, title=_heading_from(text)))
    return sections


def _text_sections(path: Path) -> list[Section]:
    """Markdown / 纯文本：Markdown 按标题切节，纯文本按空行切段。

    没有页码概念，page_no 用 None 表达"位置未知"，而不是硬塞 0 让前端显示"第 0 页"。
    """
    raw = path.read_text(encoding="utf-8", errors="replace")
    text = clean_text(raw)
    if not text:
        return []
    if path.suffix.lower() in (".md", ".markdown"):
        sections: list[Section] = []
        title: str | None = None
        buffer: list[str] = []

        def flush() -> None:
            body = "\n".join(buffer).strip()
            if body:
                sections.append(Section(text=body, title=title))

        for line in text.split("\n"):
            heading = _MARKDOWN_HEADING.match(line.strip())
            if heading:
                flush()
                title = heading.group(2).strip()
                buffer = []
                continue
            if line == "" and not buffer:
                continue
            buffer.append(line)
        flush()
        return sections or [Section(text=text)]
    paragraphs = [p.strip() for p in re.split(r"\n{2,}", text) if p.strip()]
    return [Section(text=p) for p in paragraphs] or [Section(text=text)]


SUPPORTED_SUFFIXES = (".pdf", ".md", ".markdown", ".txt")


def extract_sections(path: str | Path) -> list[Section]:
    """读取文档并转成清洗后的小节列表。"""
    file = Path(path)
    if not file.exists():
        raise BusinessValidationError(f"文档不存在：{file}")
    if file.is_dir():
        raise BusinessValidationError(f"需要具体文件而不是目录：{file}")
    suffix = file.suffix.lower()
    if suffix not in SUPPORTED_SUFFIXES:
        raise BusinessValidationError(
            f"暂不支持 {suffix or '无扩展名'} 格式，可用格式：{', '.join(SUPPORTED_SUFFIXES)}"
        )
    try:
        sections = _pdf_sections(file) if suffix == ".pdf" else _text_sections(file)
    except BusinessValidationError:
        raise
    except Exception as exc:  # 解析器内部异常统一转成业务语义，避免裸 500
        raise BusinessValidationError(f"文档解析失败：{exc}") from exc
    if not any(section.text for section in sections):
        raise BusinessValidationError("文档没有可抽取的文本（可能是扫描图片版 PDF），无法入库")
    return sections


def chunk_document(path: str | Path, **kwargs: int) -> list[Chunk]:
    """一步到位：读文档 → 清洗 → 分块。入库流程用的就是这个。"""
    return split_sections(extract_sections(path), **kwargs)
