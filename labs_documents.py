import posixpath
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path, PurePath
from typing import BinaryIO
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile

from pypdf import PdfReader, apply_configuration
from pypdf.errors import PyPdfError

MAX_DOCUMENT_CHARS = 250_000
MAX_DOCUMENT_FRAGMENTS = 6_000
MAX_PDF_PAGES = 250
MAX_XML_BYTES = 16 * 1024 * 1024
MAX_PDF_STREAM_BYTES = 16 * 1024 * 1024
MAX_FRAGMENT_CHARS = 1_600
TEXT_EXTENSIONS = (".txt", ".md", ".py", ".cpp", ".c", ".h", ".cs", ".java", ".js", ".ts")

WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
DRAWING = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
VML = "{urn:schemas-microsoft-com:vml}"
TASK_HEADING = re.compile(r"^(?:(?:--|#+)\s*)?(?:задание|task)\s+[\w.-]+(?:\s*[:.]|\b)", re.I)


@dataclass(frozen=True)
class Fragment:
    file_id: str
    file_name: str
    text: str
    line: int | None = None
    page: int | None = None
    section: str | None = None

    def location(self) -> dict:
        return {
            key: value
            for key, value in {
                "fileId": self.file_id,
                "fileName": self.file_name,
                "line": self.line,
                "page": self.page,
                "section": self.section,
            }.items()
            if value is not None
        }


@dataclass(frozen=True)
class ExtractionIssue:
    file_id: str
    file_name: str
    code: str
    message: str
    page: int | None = None

    def as_dict(self) -> dict:
        result = {
            "fileId": self.file_id,
            "fileName": self.file_name,
            "code": self.code,
            "message": self.message,
        }
        if self.page is not None:
            result["page"] = self.page
        return result


@dataclass
class ExtractedDocument:
    file_id: str
    file_name: str
    kind: str
    fragments: list[Fragment]
    issues: list[ExtractionIssue]

    def issue(self, code: str, message: str, page: int | None = None) -> None:
        self.issues.append(ExtractionIssue(self.file_id, self.file_name, code, message, page))


@dataclass(frozen=True)
class DocumentBlock:
    text: str
    line: int | None = None
    page: int | None = None
    section: str | None = None


def split_fragment(text: str) -> Iterator[str]:
    while len(text) > MAX_FRAGMENT_CHARS:
        breakpoint = text.rfind(" ", MAX_FRAGMENT_CHARS // 2, MAX_FRAGMENT_CHARS)
        if breakpoint == -1:
            breakpoint = MAX_FRAGMENT_CHARS
        yield text[:breakpoint]
        text = text[breakpoint:].lstrip()
    if text:
        yield text


def collect_fragments(document: ExtractedDocument, blocks: Iterable[DocumentBlock]) -> None:
    characters = 0
    for block in blocks:
        # Preserve indentation in text source files, including Python blocks.
        value = block.text.rstrip() if block.line is not None else block.text.strip()
        for text in split_fragment(value):
            characters += len(text)
            if characters > MAX_DOCUMENT_CHARS or len(document.fragments) == MAX_DOCUMENT_FRAGMENTS:
                document.issue("document_limit", "Часть текста превышает предел автоматического разбора.")
                return
            document.fragments.append(
                Fragment(document.file_id, document.file_name, text, block.line, block.page, block.section)
            )


def decode_plain_text(raw: bytes) -> str:
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = raw.decode("utf-16")
    elif raw.startswith(b"\xef\xbb\xbf"):
        text = raw.decode("utf-8-sig")
    else:
        try:
            text = raw.decode("utf-8")
        except UnicodeError:
            text = raw.decode("cp1251")
            if not re.search(r"[а-яё]{2}", text, flags=re.I):
                raise ValueError("Text does not match a supported encoding.")

    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]", text):
        raise ValueError("Text contains binary control characters.")
    return text


def plain_blocks(text: str) -> Iterator[DocumentBlock]:
    section = None
    for line, value in enumerate(text.splitlines(), start=1):
        if TASK_HEADING.match(value.lstrip()):
            section = value.strip()[:160]
        yield DocumentBlock(value, line=line, section=section)


def read_docx_xml(archive: ZipFile, name: str) -> ElementTree.Element:
    info = archive.getinfo(name)
    if info.file_size > MAX_XML_BYTES:
        raise ValueError("DOCX XML exceeds the extraction limit.")
    return ElementTree.fromstring(archive.read(info))


def paragraph_text(paragraph: ElementTree.Element) -> str:
    parts: list[str] = []
    for element in paragraph.iter():
        if element.tag == WORD + "t" and element.text:
            parts.append(element.text)
        elif element.tag == WORD + "tab":
            parts.append("\t")
        elif element.tag in {WORD + "br", WORD + "cr"}:
            parts.append("\n")
    return "".join(parts)


def docx_blocks(body: ElementTree.Element) -> Iterator[DocumentBlock]:
    heading = ""
    paragraphs = 0
    tables = 0
    for item in body:
        if item.tag == WORD + "p":
            paragraphs += 1
            text = paragraph_text(item)
            style = item.find(f"{WORD}pPr/{WORD}pStyle")
            style_name = style.get(WORD + "val", "") if style is not None else ""
            if text.strip() and (style_name.lower().startswith(("heading", "заголовок")) or TASK_HEADING.match(text)):
                heading = text.strip()[:160]
            section = f"{heading} · абзац {paragraphs}" if heading else f"Абзац {paragraphs}"
            yield DocumentBlock(text, section=section)
        elif item.tag == WORD + "tbl":
            tables += 1
            prefix = f"{heading} · таблица {tables}" if heading else f"Таблица {tables}"
            for row, element in enumerate(item.findall(WORD + "tr"), start=1):
                cells = [
                    "\n".join(paragraph_text(paragraph) for paragraph in cell.iter(WORD + "p"))
                    for cell in element.findall(WORD + "tc")
                ]
                if any(cell.strip() for cell in cells):
                    yield DocumentBlock("\t".join(cells), section=f"{prefix}, строка {row}")


def inspect_docx_images(archive: ZipFile, body: ElementTree.Element, document: ExtractedDocument) -> None:
    images = [*body.iter(DRAWING + "blip"), *body.iter(VML + "imagedata")]
    if not images:
        return
    names = set(archive.namelist())
    relationships = {}
    if "word/_rels/document.xml.rels" in names:
        relationships = {
            relation.get("Id"): relation for relation in read_docx_xml(archive, "word/_rels/document.xml.rels")
        }
    for image in images:
        image_id = image.get(REL + "embed") or image.get(REL + "id")
        relation = relationships.get(image_id) if image_id else None
        target = relation.get("Target", "") if relation is not None else ""
        if target.startswith("/"):
            member = posixpath.normpath(target).lstrip("/")
        else:
            member = posixpath.normpath(posixpath.join("word", target))
        if not target or relation.get("TargetMode") == "External" or member not in names:
            document.issue("image_missing", "В DOCX есть ссылка на отсутствующее или внешнее изображение.")
            return
    document.issue("image_without_text", "Вложенные изображения DOCX требуют ручной проверки.")


def extract_docx(file: BinaryIO, document: ExtractedDocument) -> None:
    try:
        with ZipFile(file) as archive:
            root = read_docx_xml(archive, "word/document.xml")
            body = root.find(WORD + "body")
            if body is None:
                raise ValueError("Invalid Word document.")
            collect_fragments(document, docx_blocks(body))
            inspect_docx_images(archive, body, document)
    except (BadZipFile, ElementTree.ParseError, KeyError, ValueError, RuntimeError, NotImplementedError):
        document.issue("docx_unreadable", "Не удалось разобрать содержимое DOCX.")


def pdf_has_images(resources, seen: set[int] | None = None) -> bool:
    resources = resources.get_object()
    if seen is None:
        seen = set()
    if id(resources) in seen or len(seen) >= 128:
        return False
    seen.add(id(resources))
    xobjects = resources.get("/XObject")
    if xobjects is None:
        return False
    for reference in xobjects.get_object().values():
        obj = reference.get_object()
        subtype = obj.get("/Subtype")
        if subtype == "/Image":
            return True
        if subtype == "/Form" and obj.get("/Resources") and pdf_has_images(obj["/Resources"], seen):
            return True
    return False


PDF_READ_ERRORS = (PyPdfError, ValueError, TypeError, LookupError, RecursionError, NotImplementedError)


def pdf_blocks(file: BinaryIO, document: ExtractedDocument) -> Iterator[DocumentBlock]:
    reader = PdfReader(file)
    if reader.is_encrypted:
        document.issue("pdf_encrypted", "Для чтения PDF снимите защиту паролем.")
        return
    for page_number, page in enumerate(reader.pages, start=1):
        if page_number > MAX_PDF_PAGES:
            document.issue("document_limit", "Число страниц PDF превышает предел автоматического разбора.")
            return
        try:
            content = page.get_contents()
            if content and len(content.get_data()) > MAX_PDF_STREAM_BYTES:
                document.issue("page_limit", "Содержимое страницы PDF превышает предел разбора.", page_number)
                continue
            text = page.extract_text().strip()
        except PDF_READ_ERRORS:
            document.issue("page_unreadable", "Не удалось прочитать страницу PDF.", page_number)
            continue
        if text:
            yield DocumentBlock(text, page=page_number)
            try:
                if page.get("/Resources") and pdf_has_images(page["/Resources"]):
                    document.issue("image_without_text", "Изображения на странице PDF требуют ручной проверки.", page_number)
            except PDF_READ_ERRORS:
                document.issue("image_unreadable", "Не удалось прочитать сведения об изображениях PDF.", page_number)
        else:
            document.issue("no_text_layer", "На странице PDF отсутствует извлекаемый текстовый слой.", page_number)


def extract_document(path: Path, file_id: str, file_name: str) -> ExtractedDocument:
    extension = PurePath(file_name).suffix.lower()
    document = ExtractedDocument(file_id, file_name, "sql" if extension == ".sql" else "report", [], [])
    with path.open("rb") as file:
        if extension in TEXT_EXTENSIONS or extension == ".sql":
            try:
                text = decode_plain_text(file.read())
            except (UnicodeError, ValueError):
                document.issue(
                    "encoding_unreadable", "Не удалось прочитать файл. Сохраните его в текстовом формате UTF-8."
                )
            else:
                collect_fragments(document, plain_blocks(text))
        elif extension == ".docx":
            extract_docx(file, document)
        elif extension == ".pdf":
            try:
                with apply_configuration(
                    array_based_stream_maximum_output_length=MAX_PDF_STREAM_BYTES,
                    brotli_maximum_output_length=MAX_PDF_STREAM_BYTES,
                    lzw_maximum_output_length=MAX_PDF_STREAM_BYTES,
                    run_length_maximum_output_length=MAX_PDF_STREAM_BYTES,
                    zlib_maximum_output_length=MAX_PDF_STREAM_BYTES,
                    stream_decoding_work_maximum_length=2 * MAX_PDF_STREAM_BYTES,
                    jbig2dec_binary=None,
                ):
                    collect_fragments(document, pdf_blocks(file, document))
            except PDF_READ_ERRORS:
                document.issue("pdf_unreadable", "Не удалось разобрать содержимое PDF.")
        else:
            document.issue("unsupported_format", "Формат файла не поддерживается.")
    if not document.fragments and not document.issues:
        document.issue("empty_text", "Файл не содержит текста для проверки.")
    return document
