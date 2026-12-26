"""DOCX 安全读取与带坐标的块结构解析（V2 核心库，零模型）。

职责边界（与冻结契约对齐）：
- 只做归档安全校验、结构解析与坐标标注；不做分类、不做事实抽取、不生成成稿。
- 无法稳定确定 Word 页码时只用原文坐标（章节路径 / 段序 / 表号行列 / 字符范围），
  **不编页码**。
- 遇到宏、嵌入对象、外链：标为不可用并给出原因，不打开、不执行其中任何内容。

坐标约定（Source 最小对象）：
- 段落块：``block_index`` 全局段序；``style`` 样式名；``heading_level`` 标题层级；
  ``section_path`` 章节路径；``char_start/char_end`` 在全文拼接文本中的字符范围。
- 表格单元格：``table_index`` 表序；``row/col`` 行列（0 起）；表头行单元格标
  ``is_table_header``。
"""

from __future__ import annotations

import hashlib
import io
import re
import zipfile
from dataclasses import dataclass, field
from xml.etree import ElementTree as ET

# ---- 安全上限（契约第 2 节：校验压缩与解压上限，不打开宏/嵌入/外链） ----
MAX_ENTRIES = 512
MAX_UNCOMPRESSED_BYTES = 50 * 1024 * 1024  # 50 MB
# 单条目压缩炸弹阈值：解压 >100KB 且 解压/压缩 >100 才判炸弹
# （默认模板 styles.xml 本身压缩比偏高，不能用聚合比一刀切）
BOMB_ENTRY_MIN_SIZE = 100 * 1024
BOMB_ENTRY_RATIO = 100.0

# 命中即拒绝的归档条目（宏、OLE/嵌入对象、ActiveX）
_FORBIDDEN_NAME_PARTS = (
    "vba",                      # word/vbaProject.bin
    "embeddings/",              # word/embeddings/*.xlsx|docx|oleObject
    "oleobject",
    "activex/",
    "word/active/",
    ".bin",
)

_RELS_NS = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"

_HEADING_STYLE = re.compile(
    r"^(?:title|subtitle|caption|heading\s*(\d*)|标题\s*(\d*)|副标题|题注)$", re.I
)


class DocxSecurityError(Exception):
    """归档或内容不满足安全条件；``reason`` 给出可展示给执行人的原因。"""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass
class Block:
    """一个可定位的原文块（段落或表格单元格）。

    ``source_id`` 在管线装配时分配；reader 阶段用 ``block_index`` 定位即可。
    """

    kind: str  # "paragraph" | "table_cell"
    block_index: int
    text: str
    section_path: list[str] = field(default_factory=list)
    style: str = ""
    heading_level: int | None = None
    is_heading: bool = False
    is_table_header: bool = False
    table_index: int | None = None
    row: int | None = None
    col: int | None = None
    char_start: int = 0
    char_end: int = 0

    def to_source_dict(self, source_id: str, doc_sha256: str) -> dict:
        """按契约 Source 最小对象输出；无页码字段（不编页码）。"""
        return {
            "source_id": source_id,
            "doc_sha256": doc_sha256,
            "kind": self.kind,
            "section_path": list(self.section_path),
            "block_index": self.block_index,
            "table_index": self.table_index,
            "row": self.row,
            "col": self.col,
            "char_start": self.char_start,
            "char_end": self.char_end,
            "text": self.text,
        }


@dataclass
class ReadResult:
    doc_sha256: str
    blocks: list[Block] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    security: dict = field(default_factory=dict)


# ---------------------------------------------------------------- 归档校验

def _check_archive(data: bytes) -> zipfile.ZipFile:
    """校验条目数、解压大小、压缩比；返回打开的 ZipFile。"""
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise DocxSecurityError("文档已损坏或不是有效的 DOCX，请另存为 .docx 后重试") from None

    entries = archive.infolist()
    if len(entries) > MAX_ENTRIES:
        raise DocxSecurityError(f"归档条目过多（{len(entries)} > {MAX_ENTRIES}），已拒绝打开")

    uncompressed = sum(info.file_size for info in entries)
    if uncompressed > MAX_UNCOMPRESSED_BYTES:
        raise DocxSecurityError("解压后内容超过 50MB 上限，请拆分文档")

    for info in entries:
        name = info.filename.lower()
        if any(part in name for part in _FORBIDDEN_NAME_PARTS):
            raise DocxSecurityError(
                f"文档包含宏/嵌入对象/ActiveX（{info.filename}），一期不打开这类内容"
            )
        if (
            info.file_size > BOMB_ENTRY_MIN_SIZE
            and info.compress_size > 0
            and info.file_size / info.compress_size > BOMB_ENTRY_RATIO
        ):
            raise DocxSecurityError(f"条目 {info.filename} 压缩比异常，疑似压缩炸弹")

    _check_external_links(archive)
    return archive


def _check_external_links(archive: zipfile.ZipFile) -> None:
    """扫描关系文件：外链（TargetMode=External 或 http 指向）一律拒绝。"""
    for info in archive.infolist():
        if not info.filename.endswith(".rels"):
            continue
        try:
            root = ET.fromstring(archive.read(info.filename))
        except ET.ParseError:
            raise DocxSecurityError(f"关系文件解析失败（{info.filename}），已拒绝打开") from None
        for rel in root.findall(f"{_RELS_NS}Relationship"):
            mode = rel.get("TargetMode", "")
            target = (rel.get("Target") or "").strip()
            if mode.lower() == "external" or target.startswith(("http://", "https://", "ftp://")):
                raise DocxSecurityError(
                    f"文档包含外部链接（{target[:60]}），一期不跟随外链"
                )


# ---------------------------------------------------------------- 结构解析

def _heading_level(style_name: str, paragraph) -> tuple[bool, int | None]:
    m = _HEADING_STYLE.match(style_name or "")
    if m:
        level_str = m.group(1) or m.group(2)
        level = int(level_str) if level_str else 1
        return True, level
    outline = getattr(paragraph.paragraph_format, "outline_level", None)
    if outline is not None:
        try:
            return True, int(outline) + 1
        except (TypeError, ValueError):
            return False, None
    return False, None


def read_docx(data: bytes) -> ReadResult:
    """读取 DOCX 字节，返回带坐标的块列表与文档哈希。

    Raises:
        DocxSecurityError: 归档超限 / 宏 / 嵌入对象 / 外链 / 损坏文件。
    """
    archive = _check_archive(data)
    archive.close()

    # 延迟导入：仅在通过安全校验后才把内容交给 python-docx
    from docx import Document
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    try:
        doc = Document(io.BytesIO(data))
    except Exception as exc:  # python-docx 抛出的异常种类较多，统一转为不可用
        raise DocxSecurityError(f"文档结构异常，无法解析：{exc}") from None

    doc_sha256 = hashlib.sha256(data).hexdigest()
    blocks: list[Block] = []
    section_stack: list[str] = []
    full_text_len = 0
    block_index = 0
    table_index = 0

    def add_paragraph(paragraph: Paragraph, section_path: list[str]) -> None:
        nonlocal block_index, full_text_len
        text = paragraph.text.strip()
        style_name = paragraph.style.name if paragraph.style is not None else ""
        is_heading, level = _heading_level(style_name, paragraph)
        if is_heading and text:
            # 维护章节路径：回退到当前层级再压入标题
            if level is not None:
                del section_stack[level - 1:]
                section_stack.append(text)
        char_start = full_text_len
        if text:
            full_text_len += len(text)
        blocks.append(
            Block(
                kind="paragraph",
                block_index=block_index,
                text=text,
                section_path=list(section_path),
                style=style_name,
                heading_level=level if is_heading else None,
                is_heading=is_heading and bool(text),
                char_start=char_start,
                char_end=full_text_len,
            )
        )
        block_index += 1

    def add_table(table: Table, section_path: list[str]) -> None:
        nonlocal block_index, full_text_len, table_index
        for row_idx, row in enumerate(table.rows):
            is_header = row_idx == 0
            for col_idx, cell in enumerate(row.cells):
                text = cell.text.strip()
                char_start = full_text_len
                if text:
                    full_text_len += len(text)
                blocks.append(
                    Block(
                        kind="table_cell",
                        block_index=block_index,
                        text=text,
                        section_path=list(section_path),
                        is_table_header=is_header,
                        table_index=table_index,
                        row=row_idx,
                        col=col_idx,
                        char_start=char_start,
                        char_end=full_text_len,
                    )
                )
                block_index += 1
        table_index += 1

    body = doc.element.body
    for child in body.iterchildren():
        if child.tag == f"{_W_NS}p":
            add_paragraph(Paragraph(child, doc), section_stack)
        elif child.tag == f"{_W_NS}tbl":
            add_table(Table(child, doc), section_stack)

    return ReadResult(
        doc_sha256=doc_sha256,
        blocks=blocks,
        warnings=[],
        security={"entries": len(blocks), "sha256": doc_sha256},
    )
