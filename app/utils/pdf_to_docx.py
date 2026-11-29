# app/utils/pdf_to_docx.py
"""
Cycle N5a: вход PDF по быстрому варианту. Текст из PDF кладётся в стандартный шаблон (как для TXT),
дальше работает обычный DOCX-конвейер. Оформление исходного PDF НЕ воспроизводится.

    pdf_to_docx(file_bytes) -> bytes DOCX

* текст берётся тем же способом, что при анализе (resume_text._pdf_text, PyPDF2);
* не больше MAX_PAGES страниц (иначе отказ: обрезанное резюме хуже, чем прежний путь);
* очистка: символы частной области в начале строки (маркеры списка) -> «• », мягкие переносы и form feed убираются,
  пробелы в конце строк срезаются;
* отказ (NormalizeRejected, нормализатор вернёт None и сработает прежний путь): зашифрованный, битый или пустой файл,
  меньше 20 непробельных символов (скан), «(cid:N)»-мусор более 20 %.
Тексты исключений и текст резюме в журнал не попадают (в NormalizeRejected только короткий код причины).
"""
import io
import re

from app.utils.normalize_input import NormalizeRejected, text_to_docx

MAX_PAGES = 20
MIN_CHARS = 20
MAX_CID_SHARE = 0.20

_CID = re.compile(r"\(cid:\d+\)")
_PUA_LEAD = re.compile(r"^[ \t]*[\ue000-\uf8ff]+[ \t]*")


def _clean_text(text):
    text = text.replace("\x0c", "\n").replace("\u00ad", "")
    lines = []
    for line in text.split("\n"):
        line = line.rstrip()
        if _PUA_LEAD.match(line):
            line = _PUA_LEAD.sub("\u2022 ", line, count=1)
        lines.append(line)
    return "\n".join(lines).strip()


def pdf_to_docx(file_bytes):
    if not file_bytes:
        raise NormalizeRejected("empty")
    if not file_bytes.lstrip()[:5] == b"%PDF-":
        raise NormalizeRejected("not_pdf")
    try:
        import PyPDF2
        reader = PyPDF2.PdfReader(io.BytesIO(file_bytes))
        if reader.is_encrypted:
            raise NormalizeRejected("encrypted")
        n_pages = len(reader.pages)
    except NormalizeRejected:
        raise
    except Exception:
        raise NormalizeRejected("broken")
    if n_pages == 0:
        raise NormalizeRejected("no_pages")
    if n_pages > MAX_PAGES:
        raise NormalizeRejected("too_many_pages")
    try:
        from app.utils.resume_text import _pdf_text
        raw = _pdf_text(file_bytes)
    except Exception:
        raise NormalizeRejected("broken")
    cid_chars = sum(len(m) for m in _CID.findall(raw))
    if raw and cid_chars / float(len(raw)) > MAX_CID_SHARE:
        raise NormalizeRejected("cid_garbage")
    text = _clean_text(_CID.sub("", raw))
    if len(re.sub(r"\s", "", text)) < MIN_CHARS:
        raise NormalizeRejected("no_text")
    return text_to_docx(text)
