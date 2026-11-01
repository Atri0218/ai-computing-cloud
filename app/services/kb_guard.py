"""生成后校验：把答案里无法逐字核对的"出处指针"就地降级。

提示词早就禁止写过资料里没有的页面名与接口名，但实测仍会漏：问"漏检罚款多少"（资料未覆盖）时，
结论部分老实说了未收录，末尾却补了一句 `运维管理 > 日常巡检 > 巡检台账`；问"知识库共几篇文档"时，
把本轮召回的 3 条片段答成了"共收录 3 篇文档"。规则只能提高概率，删不掉就仍然越不过去，
所以这一层判定标准只有一条：**是否逐字出现在喂给模型的那份 <knowledge> 里**。

就地替换而不是整段丢弃：删掉一句假路径的同时把旁边的真结论一起删掉，等于用一个错误换另一个错误。
替换下来的原文进日志，答辩时能拿日志核对"这一处是校验拦的，不是模型说的"。
"""

from __future__ import annotations

import re

from app.core.logging import get_logger

logger = get_logger("kb_guard")

MENU_MARKER = "（该页面路径知识库未收录）"
API_MARKER = "（该接口路径知识库未收录）"
SIZE_MARKER = "（收录规模无文档依据）"

# 菜单段：允许中文、字母、数字与括号顿号，最长 20 字符，避免把整句抓成一个"路径"
_SEGMENT = r"\w[\w（）()、·\-]{0,19}"
# 只认 ">" 系分隔符：语料与提示词用的都是 "X > Y"。"→" 留给状态流转叙述，不做出处判定
MENU_PATH_RE = re.compile(
    rf"[`\"“”「『]?({_SEGMENT}(?:\s*(?:>|＞)\s*{_SEGMENT}){{1,3}})[`\"“”」』]?"
)
API_PATH_RE = re.compile(r"/api/v\d+/[\w{}\-/]*")
DOC_COUNT_RE = re.compile(
    r"[*＊]{0,2}(?:\d{1,3}|[一二两三四五六七八九十]{1,3})[*＊]{0,2}\s*[篇份][*＊]{0,2}\s*"
    r"(?:文档|资料|文件|材料|知识点|条目)"
)
_SIZE_TRIGGER = re.compile(r"知识库|语料|资料库|收录|库中")
_CJK = re.compile(r"[\u4e00-\u9fff]")
# 路径里当作占位符替换的一段：纯数字，或长十六进制（job_no、uuid 都可能出现在实值位置）
_LITERAL_ID = re.compile(r"[0-9a-fA-F]{6,}")


def _compact(text: str) -> str:
    """去空白 + 全角分隔符折半角：出处比对只该看字符序列本身，不该看排版。"""
    return re.sub(r"\s+", "", text).replace("＞", ">").replace("»", ">")


def _looks_like_menu(path: str) -> bool:
    """判定这段 ">" 是不是在说页面路径。

    每段都得有字母或汉字（排除 "PUE > 1.4" 这类比较式），且至少一段含汉字
    （排除代码里的 `a > b`、版本号之类），否则宁可不判——误删真结论比放过一个假路径更糟。
    """
    segments = [segment.strip() for segment in re.split(r"[>＞]", path) if segment.strip()]
    if len(segments) < 2 or not any(_CJK.search(segment) for segment in segments):
        return False
    return all(any(char.isalpha() for char in segment) for segment in segments)


def _path_key(path: str) -> tuple[str, ...]:
    """把接口路径折成可比较的段元组：实参（`/123`）与占位符（`/{id}`）算同一段。

    不折叠的话，模型写 `GET /api/v1/alert-reports/12/reject`（把资料里的 `{id}` 换成了
    真实 id）会被判成编造，那是校验制造的新错误。
    """
    return tuple(
        # 资料里的占位段（`{id}`）与答案里的实参段（`12`、job_no、uuid）都折成同一段
        "*"
        if (seg.startswith("{") or seg.endswith("}") or seg.isdigit() or _LITERAL_ID.fullmatch(seg))
        else seg
        for seg in path.split("/")
        if seg
    )


def sanitize_answer(answer: str, context: str) -> tuple[str, list[str]]:
    """按"是否逐字见于本轮资料"清洗答案，返回 (清洗后的答案, 被替换的原文列表)。

    无命中时原样返回，一次正则扫描就退出；资料为空时任何路径类指针都会被判为无依据，
    这与"无资料则不给页面名"的提示词口径一致。
    """
    if not answer.strip():
        return answer, []
    corpus = _compact(context)
    api_keys = {_path_key(found) for found in API_PATH_RE.findall(context)}
    replaced: list[str] = []

    def _drop(match: re.Match[str], marker: str, kind: str) -> str:
        original = match.group(0).strip()
        replaced.append(f"{kind}:{original}")
        logger.warning("生成端出处校验拦截未见于资料的%s：%s", kind, original)
        return marker

    def _menu(match: re.Match[str]) -> str:
        path = match.group(1)
        if not _looks_like_menu(path):
            return match.group(0)
        parts = [
            _compact(part.strip()) for part in re.split(r"[>＞]", path.strip()) if part.strip()
        ]
        first, *middle, last = parts
        # 菜单名与汉字散文之间常常没有空格（"在计费中心 > 订单管理页面点余额支付"）：
        # 首段被前置词黏住、末段被后续散文黏住，说的还是资料里那个菜单。
        # 于是两端各自试裁剪，裁出来的一段能逐字对上资料就放行；裁到最短仍对不上才算编造。
        for head in range(len(first) - 1):
            for tail in range(len(last), 1, -1):
                if ">".join([first[head:], *middle, last[:tail]]) in corpus:
                    return match.group(0)
        return _drop(match, MENU_MARKER, "页面路径")

    def _api(match: re.Match[str]) -> str:
        if _path_key(match.group(0)) in api_keys:
            return match.group(0)
        return _drop(match, API_MARKER, "接口路径")

    def _size(match: re.Match[str]) -> str:
        window = answer[max(0, match.start() - 30) : match.end() + 30]
        if not _SIZE_TRIGGER.search(window):
            return match.group(0)
        return _drop(match, SIZE_MARKER, "收录规模")

    # 顺序有意义：规模类的判定要看命中处上下文，窗口是按 answer 原文取的，只能第一个跑
    text = DOC_COUNT_RE.sub(_size, answer)
    text = MENU_PATH_RE.sub(_menu, text)
    text = API_PATH_RE.sub(_api, text)
    return text, replaced
