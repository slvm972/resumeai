# app/utils/rtf_to_docx.py
"""
Cycle N4a: адаптер RTF -> DOCX (чистый Python, без soffice и новых зависимостей).

Свой разборщик RTF: токенизатор (группы, управляющие слова и символы, \\'hh, бинарные блоки \\binN),
стек состояния форматирования по группам, таблицы шрифтов и цветов, таблица стилей (\\sN, \\csN, \\sbasedon),
списки (\\listtable, \\listoverridetable, \\ls, \\ilvl, старые \\pntext), таблицы (\\trowd, \\cellx, \\cell, \\row,
границы и объединение ячеек), RTL, табы, нижняя граница абзаца, поля страницы, кодовые страницы, Unicode (\\uN, \\ucN,
суррогатные пары). Строит DOCX с ПРЯМЫМ форматированием абзацев и фрагментов, который работает во всей цепочке DOCX.

Не переносится (игнорируется без ошибки): картинки (\\pict), объекты (\\object), закладки, сноски, колонтитулы,
вложенные таблицы, коды полей (берётся текст результата \\fldrslt), цвет фона, межсимвольный интервал.

Детерминизм: в документе нет случайных значений и времени (свойства файла фиксированы).
Безопасность: лимиты на размер входа, глубину групп, число токенов, абзацев и ячеек; бинарные блоки пропускаются без
разбора; числовые параметры ограничиваются; отказ это NormalizeRejected (WARNING в журнал, без текста резюме).

Регистрация адаптера в ADAPTERS делается отдельно (цикл N4b), этот модуль сам ничего не регистрирует.
"""
import datetime
import io
import re

from docx import Document
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls, qn

from app.utils.normalize_input import NormalizeRejected
from app.utils.odt_to_docx import _esc, _RTL_RE

MAX_INPUT = 20 * 1024 * 1024
MAX_DEPTH = 200
MAX_TOKENS = 4000000
MAX_PARAS = 30000
MAX_CELLS = 30000
MAX_BIN = 50 * 1024 * 1024

# ---------------------------------------------------------------------------
# Токенизатор
# ---------------------------------------------------------------------------

_WORD = re.compile(rb"\\([a-zA-Z]{1,32})(-?\d{1,10})? ?")
_SPECIAL = b"\\{}"


def _tokens(data):
    """Генератор токенов: ('{',) ('}',) ('w', имя, параметр|None) ('s', символ) ('h', байт) ('t', строка из байтов latin-1)."""
    n = len(data)
    i = 0
    count = 0
    while i < n:
        c = data[i:i + 1]
        count += 1
        if count > MAX_TOKENS:
            raise NormalizeRejected("too_many_tokens")
        if c == b"{":
            yield ("{",)
            i += 1
        elif c == b"}":
            yield ("}",)
            i += 1
        elif c == b"\\":
            m = _WORD.match(data, i)
            if m:
                name = m.group(1).decode("ascii")
                param = int(m.group(2)) if m.group(2) is not None else None
                i = m.end()
                if name == "bin" and param is not None and param > 0:
                    if param > MAX_BIN or i + param > n:
                        raise NormalizeRejected("bad_bin")
                    i += param
                    yield ("w", "bin", param)
                    continue
                yield ("w", name, param)
            else:
                nxt = data[i + 1:i + 2]
                if nxt == b"'":
                    hx = data[i + 2:i + 4]
                    try:
                        yield ("h", int(hx, 16))
                    except ValueError:
                        yield ("h", 0x3f)
                    i += 4
                elif nxt in (b"\r", b"\n"):
                    yield ("w", "par", None)
                    i += 2
                elif nxt == b"":
                    i += 1
                else:
                    yield ("s", nxt.decode("latin-1"))
                    i += 2
        elif c in (b"\r", b"\n"):
            i += 1
        else:
            j = i
            while j < n and data[j] not in b"\\{}\r\n":
                j += 1
            yield ("t", data[i:j].decode("latin-1"))
            i = j


# ---------------------------------------------------------------------------
# Константы
# ---------------------------------------------------------------------------

_CHARSET_CP = {0: None, 1: None, 77: 10000, 128: 932, 129: 949, 130: 1361, 134: 936, 136: 950, 161: 1253, 162: 1254,
               163: 1258, 177: 1255, 178: 1256, 186: 1257, 204: 1251, 222: 874, 238: 1250, 254: 437, 255: 850}

_SPECIAL_CHARS = {"bullet": "\u2022", "endash": "\u2013", "emdash": "\u2014", "lquote": "\u2018", "rquote": "\u2019",
                  "ldblquote": "\u201c", "rdblquote": "\u201d", "emspace": "\u2003", "enspace": "\u2002",
                  "qmspace": "\u2005"}

# назначения, которые пропускаются целиком
_SKIP_DEST = {"info", "pict", "object", "shppict", "nonshppict", "header", "headerl", "headerr", "headerf", "footer",
              "footerl", "footerr", "footerf", "footnote", "annotation", "atnid", "atnauthor", "atntime", "atnref",
              "bkmkstart", "bkmkend", "xmlnstbl", "themedata", "colorschememapping", "datastore", "latentstyles", "rsidtbl",
              "generator", "userprops", "fchars", "lchars", "pgdsctbl", "listtext", "pnseclvl", "pn", "pntxta", "pntxtb",
              "shp", "shpinst", "shprslt", "private", "defchp", "defpap", "stylesheet_skip", "revtbl", "fldinst",
              "falt", "panose", "fontemb", "fontfile", "ftnsep", "ftnsepc", "aftnsep", "aftnsepc", "ftncn", "aftncn",
              "docvar", "category", "title", "subject", "author", "operator", "keywords", "comment", "doccomm", "company",
              "manager", "template", "background", "wgrffmtfilter", "mmathPr", "mmath", "nesttableprops", "nonesttables",
              "txbxcontent", "pgp", "formfield", "field_skip", "objdata", "result", "objclass", "objname", "oleclsid",
              "deleted", "mhtmltag", "sp", "sn", "sv", "do", "falt"}
_PROCESS_DEST = {"fonttbl", "colortbl", "stylesheet", "listtable", "listoverridetable", "list", "listlevel", "leveltext",
                 "levelnumbers", "listoverride", "field", "fldrslt", "pntext", "rtf", "listname", "listid"}
# слова, которые не входят в таблицу стилей как свойства (служебные)
_STYLE_SKIP = {"snext", "sbasedon", "slink", "sautoupd", "ssemihidden", "sqformat", "spriority", "styrsid", "sunhideused",
               "slocked", "shidden", "ts", "tsrowd", "keycode"}

_NFC_FMT = {0: "decimal", 1: "upperRoman", 2: "lowerRoman", 3: "upperLetter", 4: "lowerLetter", 22: "decimalZero",
            23: "bullet", 255: "none"}

_BRD_STYLE = {"brdrs": "single", "brdrth": "thick", "brdrdb": "double", "brdrdot": "dotted", "brdrdash": "dashed",
              "brdrdashsm": "dashed", "brdrhair": "single", "brdrtriple": "triple", "brdrwavy": "wave",
              "brdrdashd": "dashed", "brdrdashdd": "dashed", "brdrinset": "single", "brdroutset": "single"}


def _clamp(v, lo, hi):
    return max(lo, min(hi, v))


def _new_char():
    return {"f": None, "fs": None, "b": False, "i": False, "ul": False, "strike": False, "caps": False, "scaps": False,
            "cf": 0, "sup": 0, "af": None, "afs": None, "ab": None, "ai": None, "mode": "loch"}


def _new_para():
    return {"q": "l", "li": 0, "ri": 0, "fi": 0, "sb": 0, "sa": 0, "sl": 0, "slmult": 0, "tabs": [], "tab_kind": "l",
            "tab_leader": None, "brd": {}, "brd_cur": None, "rtl": False, "ls": None, "ilvl": 0, "keep_ctx": False,
            "style": 0, "page_break": False}


class _Frame:
    __slots__ = ("dest", "char", "para", "uc", "skip")

    def __init__(self, dest, char, para, uc, skip):
        self.dest, self.char, self.para, self.uc, self.skip = dest, char, para, uc, skip


class _Run:
    __slots__ = ("kind", "text", "char")

    def __init__(self, kind, text, char):
        self.kind, self.text, self.char = kind, text, char


class _Para:
    __slots__ = ("props", "runs", "label", "in_row_cell")

    def __init__(self, props):
        self.props = props
        self.runs = []
        self.label = None
        self.in_row_cell = False

    def has_content(self):
        return any(r.kind != "t" or r.text for r in self.runs)


# ---------------------------------------------------------------------------
# Разбор
# ---------------------------------------------------------------------------

class _Parser:
    def __init__(self, data):
        self.data = data
        self.fonts = {}            # id -> {'name', 'charset'}
        self.colors = []           # индекс -> 'RRGGBB' или None
        self.styles = {}           # (kind, id) -> {'tokens', 'based', 'name'}
        self.lists = {}            # listid -> [levels]
        self.overrides = {}        # ls -> listid
        self.ansicpg = 1252
        self.deff = 0
        self.paper = {"w": 12240, "h": 15840, "l": 1800, "r": 1800, "t": 1440, "b": 1440, "landscape": False}
        self._paper_locked = False
        self.blocks = []
        self.depth = 0
        self.stack = []
        self.cur_char = _new_char()
        self.cur_para = _new_para()
        self.cur = None            # текущий абзац (_Para) или None
        self.byte_buf = []
        self.uc_skip = 0
        self.hi_sur = None
        # таблицы
        self.in_row = False
        self.row_def = None
        self.pend_cell = None
        self.cell_paras = []
        self.row_cells = []
        self.rows = []
        self.n_paras = 0
        self.n_cells = 0
        # временные структуры разделов
        self.cur_font = None
        self.font_name = ""
        self.cur_color = [None, None, None]
        self.cur_style = None
        self.cur_list = None
        self.cur_level = None
        self.level_text = None
        self.cur_override = None
        self.pn_label = None
        self.nest = 0

    # --- утилиты ---
    def _cp_for_font(self, fid):
        f = self.fonts.get(fid)
        cs = f.get("charset") if f else None
        cp = _CHARSET_CP.get(cs) if cs is not None else None
        return cp or self.ansicpg

    def _decode_bytes(self, bs, cp):
        if not bs:
            return ""
        try:
            return bytes(bs).decode("cp%d" % cp, errors="replace") if cp not in (10000,) else bytes(bs).decode("mac_roman", "replace")
        except LookupError:
            return bytes(bs).decode("cp1252", errors="replace")

    def _flush_bytes(self):
        if not self.byte_buf:
            return
        bs = self.byte_buf
        self.byte_buf = []
        fid = self.cur_char["f"] if self.cur_char["f"] is not None else self.deff
        f = self.fonts.get(fid)
        if f and f.get("charset") == 2:            # Symbol: байт B7 это маркер
            txt = "".join("\u2022" if b in (0xb7, 0xa7) else chr(b) for b in bs)
        else:
            txt = self._decode_bytes(bs, self._cp_for_font(fid))
        self._emit_text(txt, raw=True)

    # --- вывод текста ---
    def _top_dest(self):
        return self.stack[-1].dest if self.stack else None

    def _in_body(self):
        d = self._top_dest()
        return d in (None, "fldrslt", "rtf", "field", "pntext_body")

    def _ensure_para(self):
        if self.cur is None:
            self.n_paras += 1
            if self.n_paras > MAX_PARAS:
                raise NormalizeRejected("too_many_paragraphs")
            self.cur = _Para(self._snap_para())
        return self.cur

    def _snap_para(self):
        p = dict(self.cur_para)
        p["tabs"] = list(self.cur_para["tabs"])
        p["brd"] = {k: dict(v) for k, v in self.cur_para["brd"].items()}
        return p

    def _emit_text(self, txt, raw=False, from_code=False):
        if self.hi_sur is not None and not from_code:
            self.hi_sur = None                                   # одинокая старшая половина суррогатной пары
            self._emit_text("\ufffd", from_code=True)
        if not txt or not self._in_body() or self.nest:
            return
        para = self._ensure_para()
        ch = dict(self.cur_char)
        if para.runs and para.runs[-1].kind == "t" and para.runs[-1].char == ch:
            para.runs[-1].text += txt
        else:
            para.runs.append(_Run("t", txt, ch))

    def _emit_special(self, kind):
        if not self._in_body() or self.nest:
            return
        para = self._ensure_para()
        para.runs.append(_Run(kind, "", dict(self.cur_char)))

    def _emit_char_code(self, code):
        if self.hi_sur is not None:
            hi = self.hi_sur
            self.hi_sur = None
            if 0xDC00 <= code <= 0xDFFF:
                code = 0x10000 + ((hi - 0xD800) << 10) + (code - 0xDC00)
            else:
                self._emit_text("\ufffd", from_code=True)
        elif 0xD800 <= code <= 0xDBFF:
            self.hi_sur = code
            return
        elif 0xDC00 <= code <= 0xDFFF:
            code = 0xFFFD
        if 0xF000 <= code <= 0xF0FF:                 # символьные шрифты (Symbol/Wingdings): маркер
            code = 0x2022 if code in (0xF0B7, 0xF0A7, 0xF0D8, 0xF076) else (code & 0xFF)
        try:
            self._emit_text(chr(code), from_code=True)
        except (ValueError, OverflowError):
            self._emit_text("\ufffd", from_code=True)

    # --- состояние абзаца и стилей ---
    def _apply_style(self, kind, num):
        seen = set()
        chain = []
        cur = (kind, num)
        while cur in self.styles and cur not in seen:
            seen.add(cur)
            chain.append(cur)
            b = self.styles[cur].get("based")
            cur = (kind, b) if b is not None else None
            if cur is None:
                break
        for key in reversed(chain):
            for name, param in self.styles[key]["tokens"]:
                self._body_word(name, param, from_style=True)

    def _word_char(self, name, p):
        c = self.cur_char
        if name == "plain":
            self.cur_char.clear()
            self.cur_char.update(_new_char())
        elif name == "f":
            c["f"] = p
        elif name == "fs":
            c["fs"] = _clamp(p if p is not None else 24, 2, 1638)
        elif name == "b":
            c["b"] = p != 0
        elif name == "i":
            c["i"] = p != 0
        elif name == "af":
            c["af"] = p
        elif name == "afs":
            c["afs"] = _clamp(p if p is not None else 24, 2, 1638)
        elif name == "ab":
            c["ab"] = p != 0
        elif name == "ai":
            c["ai"] = p != 0
        elif name == "ul" or name in ("uld", "uldb", "ulw", "ulth", "uldash", "ulwave", "ulhwave"):
            c["ul"] = p != 0
        elif name in ("ulnone", "ulc0") and name == "ulnone":
            c["ul"] = False
        elif name == "strike":
            c["strike"] = p != 0
        elif name == "caps":
            c["caps"] = p != 0
        elif name == "scaps":
            c["scaps"] = p != 0
        elif name == "cf":
            c["cf"] = p or 0
        elif name == "super":
            c["sup"] = 1
        elif name == "sub":
            c["sup"] = -1
        elif name == "nosupersub":
            c["sup"] = 0
        elif name == "rtlch":
            c["mode"] = "rtl"
        elif name in ("ltrch", "loch", "hich", "dbch"):
            c["mode"] = "loch" if name != "ltrch" else c["mode"]
            if name == "ltrch":
                c["mode"] = "loch"
        else:
            return False
        return True

    def _word_para(self, name, p):
        pa = self.cur_para
        if name == "pard":
            keep_rtl = False
            pa.update(_new_para())
            pa["tabs"] = []
            pa["brd"] = {}
            if self.in_row is False:
                pass
        elif name in ("ql", "qr", "qc", "qj", "qd"):
            pa["q"] = {"ql": "l", "qr": "r", "qc": "c", "qj": "j", "qd": "j"}[name]
        elif name in ("li", "lin"):
            pa["li"] = _clamp(p or 0, -200000, 200000)
        elif name in ("ri", "rin"):
            pa["ri"] = _clamp(p or 0, -200000, 200000)
        elif name == "fi":
            pa["fi"] = _clamp(p or 0, -200000, 200000)
        elif name == "sb":
            pa["sb"] = _clamp(p or 0, 0, 20000)
        elif name == "sa":
            pa["sa"] = _clamp(p or 0, 0, 20000)
        elif name == "sl":
            pa["sl"] = _clamp(p or 0, -20000, 20000)
        elif name == "slmult":
            pa["slmult"] = p or 0
        elif name == "tqr":
            pa["tab_kind"] = "r"
        elif name == "tqc":
            pa["tab_kind"] = "c"
        elif name == "tqdec":
            pa["tab_kind"] = "d"
        elif name in ("tldot", "tlmdot"):
            pa["tab_leader"] = "dot"
        elif name == "tlhyph":
            pa["tab_leader"] = "hyphen"
        elif name in ("tlul", "tlth"):
            pa["tab_leader"] = "underscore"
        elif name == "tx":
            if len(pa["tabs"]) < 64:
                pa["tabs"].append((_clamp(p or 0, 0, 200000), pa["tab_kind"], pa["tab_leader"]))
            pa["tab_kind"] = "l"
            pa["tab_leader"] = None
        elif name in ("brdrt", "brdrl", "brdrb", "brdrr"):
            pa["brd_cur"] = name[-1]
            pa["brd"].setdefault(name[-1], {"style": None, "w": 15, "cf": 0, "sp": 0})
        elif name in _BRD_STYLE or name == "brdrnone":
            if pa["brd_cur"] and pa["brd_cur"] in pa["brd"]:
                pa["brd"][pa["brd_cur"]]["style"] = None if name == "brdrnone" else _BRD_STYLE[name]
        elif name == "brdrw":
            if pa["brd_cur"] and pa["brd_cur"] in pa["brd"]:
                pa["brd"][pa["brd_cur"]]["w"] = _clamp(p or 15, 1, 255)
        elif name == "brdrcf":
            if pa["brd_cur"] and pa["brd_cur"] in pa["brd"]:
                pa["brd"][pa["brd_cur"]]["cf"] = p or 0
        elif name == "brsp":
            if pa["brd_cur"] and pa["brd_cur"] in pa["brd"]:
                pa["brd"][pa["brd_cur"]]["sp"] = _clamp(p or 0, 0, 620)
        elif name == "rtlpar":
            pa["rtl"] = True
        elif name == "ltrpar":
            pa["rtl"] = False
        elif name == "ls":
            pa["ls"] = p
        elif name == "ilvl":
            pa["ilvl"] = _clamp(p or 0, 0, 8)
        elif name == "contextualspace":
            pa["keep_ctx"] = True
        elif name == "intbl":
            pass
        elif name == "pagebb":
            pa["page_break"] = True
        elif name == "s":
            pa["style"] = p or 0
            self._apply_style("s", p or 0)
        else:
            return False
        return True

    def _body_word(self, name, p, from_style=False):
        if name in ("f", "fs", "b", "i", "af", "afs", "ab", "ai", "ul", "uld", "uldb", "ulw", "ulth", "uldash", "ulwave",
                    "ulhwave", "ulnone", "strike", "caps", "scaps", "cf", "super", "sub", "nosupersub", "rtlch", "ltrch",
                    "loch", "hich", "dbch"):
            self._word_char(name, p)
            return
        if name == "plain" and not from_style:
            self._word_char(name, p)
            return
        if name == "cs":
            self._apply_style("cs", p or 0)
            return
        self._word_para(name, p)

    # --- конец абзаца / ячейки / строки ---
    def _end_paragraph(self, force_empty=True):
        if self.cur is None:
            if not force_empty:
                return
            self._ensure_para()
        para = self.cur
        self.cur = None
        self._store_para(para)

    def _store_para(self, para):
        if self.in_row:
            self.cell_paras.append(para)
        else:
            self._flush_rows()
            self.blocks.append(("p", para))

    def _flush_rows(self):
        if not self.rows:
            return
        rows = self.rows
        self.rows = []
        has_vm = any(c.get("vm") for r in rows for c in r["cells"])
        groups = [rows] if has_vm else [[r] for r in rows]
        for g in groups:
            self.blocks.append(("tbl", g))

    def _start_row(self):
        if not self.in_row:
            self._end_open_paragraph_before_row()
            self.in_row = True
            self.row_def = {"cells": [], "left": 0, "gap": 0, "rtl": False, "align": "l", "padl": None, "padr": None}
            self.pend_cell = {"b": {}, "cur": None, "hm": None, "vm": None, "padl": None}
            self.cell_paras = []
            self.row_cells = []

    def _end_open_paragraph_before_row(self):
        if self.cur is not None and self.cur.has_content():
            self._end_paragraph()
        else:
            self.cur = None

    def _end_cell(self):
        if not self.in_row or self.nest:
            return
        if self.cur is not None or not self.cell_paras:
            self._ensure_para()
            para = self.cur
            self.cur = None
            self.cell_paras.append(para)
        self.n_cells += 1
        if self.n_cells > MAX_CELLS:
            raise NormalizeRejected("too_many_cells")
        self.row_cells.append(self.cell_paras)
        self.cell_paras = []

    def _end_row(self):
        if not self.in_row:
            return
        if self.nest:
            return
        if self.cur is not None and self.cur.has_content():
            self._end_cell()
        self.cur = None
        rd = self.row_def
        cells = []
        for idx, cd in enumerate(rd["cells"]):
            paras = self.row_cells[idx] if idx < len(self.row_cells) else []
            c = dict(cd)
            c["paras"] = paras
            cells.append(c)
        row = {"cells": cells, "left": rd["left"], "gap": rd["gap"], "rtl": rd["rtl"], "align": rd["align"],
               "padl": rd["padl"]}
        self.rows.append(row)
        self.in_row = False
        self.row_def = None
        self.cell_paras = []
        self.row_cells = []

    # --- слова верхнего уровня ---
    def _row_word(self, name, p):
        rd = self.row_def
        pc = self.pend_cell
        if rd is None:
            return
        if name == "trleft":
            rd["left"] = _clamp(p or 0, -200000, 200000)
        elif name == "trgaph":
            rd["gap"] = _clamp(p or 0, 0, 20000)
        elif name == "rtlrow":
            rd["rtl"] = True
        elif name == "ltrrow":
            rd["rtl"] = False
        elif name == "trqr":
            rd["align"] = "r"
        elif name == "trqc":
            rd["align"] = "c"
        elif name == "trql":
            rd["align"] = "l"
        elif name in ("trpaddl",):
            rd["padl"] = _clamp(p or 0, 0, 20000)
        elif name == "clpadl":
            pc["padl"] = _clamp(p or 0, 0, 20000)
        elif name in ("clbrdrt", "clbrdrl", "clbrdrb", "clbrdrr"):
            pc["cur"] = name[-1]
            pc["b"].setdefault(name[-1], {"style": None, "w": 15, "cf": 0})
        elif name in _BRD_STYLE or name == "brdrnone":
            if pc["cur"] and pc["cur"] in pc["b"]:
                pc["b"][pc["cur"]]["style"] = None if name == "brdrnone" else _BRD_STYLE[name]
        elif name == "brdrw":
            if pc["cur"] and pc["cur"] in pc["b"]:
                pc["b"][pc["cur"]]["w"] = _clamp(p or 15, 1, 255)
        elif name == "brdrcf":
            if pc["cur"] and pc["cur"] in pc["b"]:
                pc["b"][pc["cur"]]["cf"] = p or 0
        elif name == "clmgf":
            pc["hm"] = "first"
        elif name == "clmrg":
            pc["hm"] = "cont"
        elif name == "clvmgf":
            pc["vm"] = "first"
        elif name == "clvmrg":
            pc["vm"] = "cont"
        elif name == "clvertalc":
            pc["va"] = "center"
        elif name == "clvertalb":
            pc["va"] = "bottom"
        elif name == "clcbpat":
            pc["shd"] = p
        elif name == "cellx":
            if len(rd["cells"]) < 200:
                rd["cells"].append({"x": _clamp(p or 0, -200000, 400000), "b": pc["b"], "hm": pc["hm"], "vm": pc["vm"],
                                    "va": pc.get("va"), "shd": pc.get("shd"), "padl": pc["padl"]})
            self.pend_cell = {"b": {}, "cur": None, "hm": None, "vm": None, "padl": None}

    _ROW_WORDS = {"trleft", "trgaph", "rtlrow", "ltrrow", "trqr", "trqc", "trql", "trpaddl", "clpadl", "clbrdrt", "clbrdrl",
                  "clbrdrb", "clbrdrr", "clmgf", "clmrg", "clvmgf", "clvmrg", "clvertalc", "clvertalb", "clcbpat", "cellx"}

    def run(self):
        data = self.data
        first = True
        pending_dest_star = False
        for tok in _tokens(data):
            kind = tok[0]
            if kind == "{":
                self._open_group()
                pending_dest_star = False
                continue
            if kind == "}":
                self._close_group()
                continue
            top = self.stack[-1] if self.stack else None
            if top is not None and top.skip:
                continue
            if kind == "w":
                _, name, p = tok
                if pending_dest_star:
                    pending_dest_star = False
                    self._frame_pending = False
                    self._enter_dest(name, star=True, p=p)
                    continue
                self._word(name, p)
            elif kind == "s":
                ch = tok[1]
                if ch == "*":
                    pending_dest_star = True
                else:
                    self._symbol(ch)
            elif kind == "h":
                self._hex(tok[1])
            elif kind == "t":
                self._text(tok[1])
        self._flush_bytes()
        if self.cur is not None and self.cur.has_content():
            self._end_paragraph()
        self._flush_rows()
        if self.in_row:
            self.in_row = False

    # --- группы ---
    def _open_group(self):
        self._flush_bytes()
        self.uc_skip = 0
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise NormalizeRejected("too_deep")
        top = self.stack[-1] if self.stack else None
        skip = top.skip if top else False
        parent_dest = top.dest if top else None
        # дочерние группы наследуют назначение только в теле документа; внутри таблиц шрифтов, стилей и списков
        # назначение дочерней группы определяет её первое слово
        dest = parent_dest if parent_dest in (None, "fldrslt", "rtf", "field", "pntext_body") else "sub"
        fr = _Frame(dest, dict(self.cur_char), self._copy_para(), top.uc if top else 1, skip)
        # состояние хранится в self.cur_char/self.cur_para; кадр хранит снимок для восстановления
        self.stack.append(fr)
        self._frame_pending = True

    def _copy_para(self):
        p = dict(self.cur_para)
        p["tabs"] = list(self.cur_para["tabs"])
        p["brd"] = {k: dict(v) for k, v in self.cur_para["brd"].items()}
        return p

    def _close_group(self):
        self._flush_bytes()
        if not self.stack:
            return
        fr = self.stack.pop()
        self.depth -= 1
        if fr.dest == "font" or fr.dest == "style" or fr.dest == "list" or fr.dest == "listlevel":
            self._finish_dest(fr.dest)
        elif fr.dest in ("leveltext",):
            self._finish_dest("leveltext")
        elif fr.dest == "listoverride":
            self._finish_dest("listoverride")
        elif fr.dest == "pntext":
            if self.pn_label is not None and not self.nest:
                self._ensure_para().label = self.pn_label
            self.pn_label = None
        self.cur_char = fr.char
        self.cur_para = fr.para
        self.uc_skip = 0
        if not self.stack:
            return

    def _enter_dest(self, name, star=False, p=None):
        """Первое слово группы определяет её назначение."""
        fr = self.stack[-1]
        parent = self.stack[-2].dest if len(self.stack) >= 2 else None
        if parent == "stylesheet" and name in ("s", "cs", "ts"):
            self._start_style(fr, name, p)
            return
        if name in ("fldrslt",) or name == "pntext":
            fr.dest = "fldrslt" if name == "fldrslt" else "pntext"
            if name == "pntext":
                self.pn_label = ""
            return
        if name == "fonttbl":
            fr.dest = "fonttbl"
        elif name == "colortbl":
            fr.dest = "colortbl"
            self.colors = []
            self.cur_color = [None, None, None]
        elif name == "stylesheet":
            fr.dest = "stylesheet"
        elif name == "listtable":
            fr.dest = "listtable"
        elif name == "listoverridetable":
            fr.dest = "listoverridetable"
        elif name == "list" and parent == "listtable":
            fr.dest = "list"
            self.cur_list = {"id": None, "levels": []}
        elif name == "listlevel" and parent == "list":
            fr.dest = "listlevel"
            self.cur_level = {"nfc": 0, "start": 1, "fi": 0, "li": 0, "text": [], "font": None}
        elif name == "leveltext" and parent == "listlevel":
            fr.dest = "leveltext"
            self.level_text = []
            self.lt_first = True
        elif name == "levelnumbers":
            fr.skip = True
        elif name == "listoverride" and parent == "listoverridetable":
            fr.dest = "listoverride"
            self.cur_override = {"listid": None, "ls": None}
        elif name == "field":
            pass
        elif name in _SKIP_DEST or star:
            fr.skip = True
        elif parent == "fonttbl" or name == "f" and parent == "fonttbl":
            self._word(name, None)
        else:
            self._word(name, None)

    def _word(self, name, p):
        if name != "u":
            self.uc_skip = 0                    # управляющее слово отменяет ожидание замещающего символа после \\uN
        fr = self.stack[-1] if self.stack else None
        dest = fr.dest if fr else None
        # первое слово группы может задавать назначение
        if fr is not None and getattr(self, "_frame_pending", False):
            self._frame_pending = False
            parent = self.stack[-2].dest if len(self.stack) >= 2 else None
            if name in _SKIP_DEST or (name in _PROCESS_DEST and name != "rtf") or parent in ("fonttbl", "stylesheet", "listtable",
                                                                                              "list", "listlevel", "listoverridetable"):
                if parent == "fonttbl" and name == "f":
                    fr.dest = "font"
                    self.cur_font = {"id": p, "charset": None, "name": ""}
                    self.font_name = ""
                    return
                if parent == "stylesheet":
                    self._start_style(fr, name, p)
                    return
                if name in _SKIP_DEST and not (parent in ("fonttbl",)):
                    fr.skip = True
                    return
                self._enter_dest(name)
                return
            if name == "rtf":
                fr.dest = "rtf"
                self._body_header_word(name, p)
                return
        # слова внутри разделов
        if dest == "fonttbl" or dest == "font":
            self._font_word(name, p)
            return
        if dest == "colortbl":
            self._color_word(name, p)
            return
        if dest == "style":
            self._style_word(name, p)
            return
        if dest == "stylesheet":
            if name in ("s", "cs"):
                self._start_style(fr, name, p)
            return
        if dest in ("list", "listlevel", "leveltext"):
            self._list_word(dest, name, p)
            return
        if dest == "listoverride":
            if name == "listid":
                self.cur_override["listid"] = p
            elif name == "ls":
                self.cur_override["ls"] = p
            return
        if dest in ("listtable", "listoverridetable"):
            return
        if dest == "pntext":
            self._body_header_word(name, p)
            return
        self._body_header_word(name, p)
        if name == "uc" or not self._in_body():
            return

    def _start_style(self, fr, name, p):
        fr.dest = "style"
        kind = name if name in ("s", "cs") else None
        self.cur_style = {"kind": kind, "id": p if kind else None, "tokens": [], "based": None, "name": ""}
        if kind is None:
            self.cur_style["kind"] = "ts"
        # слово \sN / \csN уже учтено

    def _style_word(self, name, p):
        st = self.cur_style
        if st is None:
            return
        if name in ("s", "cs", "ts") and st["id"] is None:
            st["kind"] = name
            st["id"] = p
        elif name == "sbasedon":
            st["based"] = p
        elif name in _STYLE_SKIP:
            pass
        else:
            st["tokens"].append((name, p))

    def _font_word(self, name, p):
        if name == "f":
            if self.cur_font is not None and self.font_name.strip():
                self._store_font()
            self.cur_font = {"id": p, "charset": None, "name": ""}
            self.font_name = ""
        elif name == "fcharset" and self.cur_font is not None:
            self.cur_font["charset"] = p
        # прочие слова (froman, fprq...) не нужны

    def _store_font(self):
        if self.cur_font is None:
            return
        name = self.font_name.strip().rstrip(";").strip()
        if self.cur_font["id"] is not None and name:
            self.fonts[self.cur_font["id"]] = {"name": name, "charset": self.cur_font["charset"]}
        self.font_name = ""

    def _color_word(self, name, p):
        idx = {"red": 0, "green": 1, "blue": 2}.get(name)
        if idx is not None:
            self.cur_color[idx] = _clamp(p or 0, 0, 255)

    def _list_word(self, dest, name, p):
        if dest == "list":
            if name == "listid":
                self.cur_list["id"] = p
        elif dest == "leveltext":
            if name == "u" and p is not None and self.level_text is not None:
                code = p + 65536 if p < 0 else p
                if 0xF000 <= code <= 0xF0FF:
                    code = 0x2022 if code in (0xF0B7, 0xF0A7, 0xF0D8, 0xF076) else (code & 0xFF)
                try:
                    self.level_text.append(("c", chr(code)))
                except (ValueError, OverflowError):
                    pass
                self.lt_first = False
                self.uc_skip = self.stack[-1].uc if self.stack else 1
        elif dest == "listlevel":
            lv = self.cur_level
            if name == "levelnfc":
                lv["nfc"] = p
            elif name == "levelstartat":
                lv["start"] = p if p is not None else 1
            elif name == "fi":
                lv["fi"] = _clamp(p or 0, -200000, 200000)
            elif name == "li":
                lv["li"] = _clamp(p or 0, -200000, 200000)
            elif name == "f":
                lv["font"] = p

    def _finish_dest(self, dest):
        if dest == "font":
            self._store_font()
            self.cur_font = None
        elif dest == "style":
            st = self.cur_style
            self.cur_style = None
            if st and st["id"] is not None and st["kind"] in ("s", "cs"):
                self.styles[(st["kind"], st["id"])] = {"tokens": st["tokens"], "based": st["based"], "name": st["name"]}
        elif dest == "list":
            if self.cur_list and self.cur_list["id"] is not None:
                self.lists[self.cur_list["id"]] = self.cur_list["levels"]
            self.cur_list = None
        elif dest == "listlevel":
            if self.cur_list is not None and self.cur_level is not None and len(self.cur_list["levels"]) < 9:
                self.cur_list["levels"].append(self.cur_level)
            self.cur_level = None
        elif dest == "leveltext":
            if self.cur_level is not None:
                self.cur_level["text"] = self.level_text or []
            self.level_text = None
        elif dest == "listoverride":
            ov = self.cur_override
            if ov and ov["ls"] is not None and ov["listid"] is not None:
                self.overrides[ov["ls"]] = ov["listid"]
            self.cur_override = None

    # --- заголовок документа и тело ---
    def _body_header_word(self, name, p):
        if self._top_dest() == "pntext":
            # метка старого стиля списка: текст метки собираем отдельно, он не попадает в текст абзаца
            if name in _SPECIAL_CHARS:
                self.pn_label = (self.pn_label or "") + _SPECIAL_CHARS[name]
            elif name == "u" and p is not None:
                code = p + 65536 if p < 0 else p
                self.pn_label = (self.pn_label or "") + ("\u2022" if 0xF000 <= code <= 0xF0FF else chr(code % 0x110000))
                self.uc_skip = self.stack[-1].uc if self.stack else 1
            elif name == "tab":
                pass
            return
        if name == "ansicpg":
            self.ansicpg = p or 1252
            return
        if name == "deff":
            self.deff = p or 0
            return
        if name == "uc":
            if self.stack:
                self.stack[-1].uc = _clamp(p if p is not None else 1, 0, 8)
            return
        if name in ("paperw", "paperh", "margl", "margr", "margt", "margb") and not self._paper_locked:
            key = {"paperw": "w", "paperh": "h", "margl": "l", "margr": "r", "margt": "t", "margb": "b"}[name]
            self.paper[key] = _clamp(p or 0, 0, 200000)
            return
        if name == "landscape":
            self.paper["landscape"] = True
            return
        if name == "sectd":
            self._paper_locked = True
            return
        if name in ("pgwsxn", "pghsxn", "marglsxn", "margrsxn", "margtsxn", "margbsxn") and not self._paper_locked:
            return
        if name == "trowd":
            self._start_row()
            self.nest = 0
            return
        if self.in_row and self.pend_cell is not None and self.pend_cell.get("cur") and \
                (name in _BRD_STYLE or name in ("brdrnone", "brdrw", "brdrcf")):
            self._row_word(name, p)                      # стиль, толщина и цвет границы ячейки после \\clbrdrX
            return
        if name in self._ROW_WORDS and self.in_row:
            self._row_word(name, p)
            return
        if name == "row":
            self._end_row()
            return
        if not self.in_row and name in ("cell", "nestcell", "nestrow"):
            # N6b: граница ячейки вне строки таблицы (нет \\trowd) заканчивает абзац, иначе текст соседних ячеек слипается
            self._flush_bytes()
            if self.cur is not None and self.cur.has_content():
                self._end_paragraph(force_empty=False)
            return
        if name == "cell":
            self._end_cell()
            return
        if name in ("nestcell", "nestrow"):
            return
        if name == "itap":
            self.nest = 1 if (p or 0) > 1 else 0
            return
        if name == "par" or name == "sect":
            self._flush_bytes()
            if self.nest:
                return
            if self.in_row and self.cur is None and not self.cell_paras:
                self._ensure_para()
            self._end_paragraph()
            return
        if name == "page":
            return
        if name == "line":
            self._flush_bytes()
            self._emit_special("br")
            return
        if name == "tab":
            self._flush_bytes()
            self._emit_special("tab")
            return
        if name in _SPECIAL_CHARS:
            self._flush_bytes()
            self._emit_text(_SPECIAL_CHARS[name])
            return
        if name == "u" and p is not None:
            self._flush_bytes()
            code = p + 65536 if p < 0 else p
            self._emit_char_code(code)
            self.uc_skip = self.stack[-1].uc if self.stack else 1
            return
        if name in ("pard", "plain", "s") or True:
            if name == "pard":
                self._flush_bytes()
            self._body_word(name, p)

    def _symbol(self, ch):
        if not self._accept_char():
            return
        self._flush_bytes()
        if ch == "~":
            self._emit_text("\u00a0")
        elif ch == "_":
            self._emit_text("-")
        elif ch in ("-", "|", ":"):
            return
        elif ch in ("\\", "{", "}"):
            self._emit_text(ch)

    def _accept_char(self):
        """Учёт пропуска замещающих символов после \\uN (\\ucN). True, если символ нужно выводить."""
        if self.uc_skip > 0:
            self.uc_skip -= 1
            return False
        return True

    def _hex(self, b):
        dest = self._top_dest()
        if not self._accept_char():
            return
        if dest == "leveltext":
            self._leveltext_hex(b)
            return
        if dest in ("fonttbl", "font"):
            self.font_name += self._decode_bytes([b], self.ansicpg)
            return
        if dest in ("pntext", "colortbl", "style", "stylesheet") or dest in ("listtable", "list", "listlevel"):
            if dest == "pntext":
                self.pn_label = (self.pn_label or "") + self._decode_bytes([b], self.ansicpg)
            return
        if self._in_body():
            self.byte_buf.append(b)

    def _leveltext_hex(self, b):
        if self.lt_first:
            self.lt_first = False                          # первый байт: длина текста уровня
            return
        if b <= 0x0b:
            self.level_text.append(("ph", b))
        else:
            self.level_text.append(("c", self._decode_bytes([b], self.ansicpg)))

    def _text(self, s):
        dest = self._top_dest()
        if dest == "fonttbl" or dest == "font":
            for ch in s:
                if ch == ";":
                    self._store_font()
                else:
                    self.font_name += ch
            return
        if dest == "colortbl":
            for ch in s:
                if ch == ";":
                    r, g, b = self.cur_color
                    self.colors.append(None if r is None and g is None and b is None else "%02X%02X%02X" % (r or 0, g or 0, b or 0))
                    self.cur_color = [None, None, None]
            return
        if dest == "style":
            if self.cur_style is not None:
                self.cur_style["name"] += s
            return
        if dest == "leveltext":
            for ch in s:
                if self.lt_first:
                    self.lt_first = False
                if ch != ";":
                    self.level_text.append(("c", ch))
            return
        if dest in ("stylesheet", "listtable", "list", "listlevel", "listoverridetable", "listoverride", "levelnumbers"):
            return
        if dest == "pntext":
            for ch in s:
                if self.uc_skip > 0:
                    self.uc_skip -= 1
                    continue
                self.pn_label = (self.pn_label or "") + ch
            return
        if not self._in_body() or self.nest:
            return
        for ch in s:
            if self.uc_skip > 0:
                self.uc_skip -= 1
                continue
            if ord(ch) >= 0x80:
                self.byte_buf.append(ord(ch))
            else:
                self._flush_bytes()
                self._emit_text(ch)


def _parse(file_bytes):
    if not file_bytes:
        raise NormalizeRejected("empty")
    if len(file_bytes) > MAX_INPUT:
        raise NormalizeRejected("too_large")
    head = file_bytes[:64].lstrip(b"\xef\xbb\xbf \t\r\n")
    if not head.startswith(b"{\\rtf"):
        raise NormalizeRejected("not_rtf")
    p = _Parser(file_bytes)
    try:
        p.run()
    except RecursionError:
        raise NormalizeRejected("too_deep")
    return p


# ---------------------------------------------------------------------------
# Построение DOCX
# ---------------------------------------------------------------------------

def _hex_color(parser, idx):
    if not idx:
        return None
    if 0 <= idx < len(parser.colors):
        return parser.colors[idx]
    return None


def _font_name(parser, fid):
    fid = parser.deff if fid is None else fid
    f = parser.fonts.get(fid)
    if f and f["name"]:
        return f["name"]
    return "Times New Roman"


def _rpr_xml(parser, ch, text=""):
    rtl_mode = ch["mode"] == "rtl"
    if rtl_mode:
        fid = ch["af"] if ch["af"] is not None else ch["f"]
        fs = ch["afs"] if ch["afs"] is not None else ch["fs"]
        bold = ch["ab"] if ch["ab"] is not None else ch["b"]
        ital = ch["ai"] if ch["ai"] is not None else ch["i"]
    else:
        fid, fs, bold, ital = ch["f"], ch["fs"], ch["b"], ch["i"]
    name = _esc(_font_name(parser, fid))
    x = '<w:rFonts w:ascii="%s" w:hAnsi="%s" w:eastAsia="%s" w:cs="%s"/>' % (name, name, name, name)
    if bold:
        x += "<w:b/><w:bCs/>"
    if ital:
        x += "<w:i/><w:iCs/>"
    if ch["caps"]:
        x += "<w:caps/>"
    if ch["scaps"]:
        x += "<w:smallCaps/>"
    if ch["strike"]:
        x += "<w:strike/>"
    col = _hex_color(parser, ch["cf"])
    if col:
        x += '<w:color w:val="%s"/>' % col
    hp = fs if fs else 24
    x += '<w:sz w:val="%d"/><w:szCs w:val="%d"/>' % (hp, hp)
    if ch["ul"]:
        x += '<w:u w:val="single"/>'
    if ch["sup"] == 1:
        x += '<w:vertAlign w:val="superscript"/>'
    elif ch["sup"] == -1:
        x += '<w:vertAlign w:val="subscript"/>'
    if rtl_mode or _RTL_RE.search(text or ""):
        x += "<w:rtl/>"
    return "<w:rPr>%s</w:rPr>" % x


class _Numbering:
    def __init__(self, parser):
        self.p = parser
        self.abs_xml = []
        self.nums = []
        self.abs_ids = {}
        self.num_ids = {}
        self.next_abs = 100
        self.next_num = 100
        self.pn = {}

    def _lvl(self, i, lv):
        nfc = lv.get("nfc", 0)
        fmt = _NFC_FMT.get(nfc, "decimal")
        left, fi = lv.get("li", 0), lv.get("fi", 0)
        hang = -fi if fi < 0 else 0
        first = fi if fi > 0 else 0
        ind = '<w:pPr><w:ind w:left="%d" w:hanging="%d"/></w:pPr>' % (max(0, left), hang) if not first else \
            '<w:pPr><w:ind w:left="%d" w:firstLine="%d"/></w:pPr>' % (max(0, left), first)
        if fmt == "bullet":
            txt = "".join(c if k == "c" else "" for k, c in lv.get("text", []))
            ch = txt[:1] or "\u2022"
            if ord(ch) >= 0xF000 or ch in ("\u25cf", "\u2022", "\u25aa", "\u25a0", "\u2023", "\u00b7", "\uf0b7", "o"):
                ch = "\u2022" if ch != "o" else "o"
            rpr = '<w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial" w:hint="default"/></w:rPr>'
            return ('<w:lvl w:ilvl="%d"><w:start w:val="1"/><w:numFmt w:val="bullet"/><w:lvlText w:val="%s"/>'
                    '<w:lvlJc w:val="left"/>%s%s</w:lvl>' % (i, _esc(ch), ind, rpr))
        text = ""
        for k, c in lv.get("text", []):
            text += ("%%%d" % (c + 1)) if k == "ph" else c
        if not text:
            text = "%" + str(i + 1)
            fmt = fmt if fmt != "none" else "decimal"
        return ('<w:lvl w:ilvl="%d"><w:start w:val="%d"/><w:numFmt w:val="%s"/><w:lvlText w:val="%s"/>'
                '<w:lvlJc w:val="left"/>%s</w:lvl>' % (i, lv.get("start", 1), fmt, _esc(text), ind))

    def num_for_ls(self, ls):
        if ls in self.num_ids:
            return self.num_ids[ls]
        listid = self.p.overrides.get(ls, ls)
        levels = self.p.lists.get(listid)
        if not levels:
            return None
        aid = self.abs_ids.get(listid)
        if aid is None:
            aid = self.next_abs
            self.next_abs += 1
            self.abs_ids[listid] = aid
            self.abs_xml.append('<w:abstractNum %s w:abstractNumId="%d"><w:multiLevelType w:val="multilevel"/>%s</w:abstractNum>'
                                % (nsdecls("w"), aid, "".join(self._lvl(i, lv) for i, lv in enumerate(levels))))
        nid = self.next_num
        self.next_num += 1
        self.nums.append((nid, aid))
        self.num_ids[ls] = nid
        return nid

    def num_for_label(self, label):
        """Старый стиль \\pntext: по тексту метки определяем маркер или нумерацию."""
        bullet = not re.search(r"\w", label or "") or (label or "").strip()[:1] in ("\u2022", "-", "*", "\u00b7", "o")
        key = "b" if bullet else "d"
        if key in self.pn:
            return self.pn[key]
        aid = self.next_abs
        self.next_abs += 1
        lv = {"nfc": 23 if bullet else 0, "li": 720, "fi": -360, "text": [("c", "\u2022")] if bullet else [("ph", 0), ("c", ".")]}
        self.abs_xml.append('<w:abstractNum %s w:abstractNumId="%d"><w:multiLevelType w:val="multilevel"/>%s</w:abstractNum>'
                            % (nsdecls("w"), aid, self._lvl(0, lv)))
        nid = self.next_num
        self.next_num += 1
        self.nums.append((nid, aid))
        self.pn[key] = nid
        return nid

    def install(self, doc):
        if not self.nums:
            return
        numbering = doc.part.numbering_part.element
        first_num = numbering.find(qn("w:num"))
        for ax in self.abs_xml:
            el = parse_xml(ax)
            if first_num is not None:
                first_num.addprevious(el)
            else:
                numbering.append(el)
        for nid, aid in self.nums:
            numbering.append(parse_xml('<w:num %s w:numId="%d"><w:abstractNumId w:val="%d"/></w:num>' % (nsdecls("w"), nid, aid)))


class _PX(str):
    style_key = None
    ctx = False


def _apply_contextual(out):
    res = list(out)
    for i, item in enumerate(res):
        if not isinstance(item, _PX) or not item.ctx:
            continue
        txt = str(item)
        if i > 0 and isinstance(res[i - 1], _PX) and res[i - 1].style_key == item.style_key:
            txt = re.sub(r'w:before="\d+"', 'w:before="0"', txt, count=1)
        if i + 1 < len(res) and isinstance(res[i + 1], _PX) and res[i + 1].style_key == item.style_key:
            txt = re.sub(r'w:after="\d+"', 'w:after="0"', txt, count=1)
        if txt != str(item):
            new = _PX(txt)
            new.style_key, new.ctx = item.style_key, item.ctx
            res[i] = new
    return res


_BRD_MAP = {"t": "top", "l": "left", "b": "bottom", "r": "right"}


class _Builder:
    def __init__(self, parser):
        self.p = parser
        self.num = _Numbering(parser)
        pp = parser.paper
        w, h = pp["w"] or 12240, pp["h"] or 15840
        if pp["landscape"] and w < h:
            w, h = h, w
        self.page_w, self.page_h = w, h
        self.margins = (pp["t"], pp["r"], pp["b"], pp["l"])
        self.text_w = max(1000, w - pp["l"] - pp["r"])

    def _runs_xml(self, para):
        out = []
        runs = para.runs
        chars = [r.char for r in runs]
        if para.props.get("rtl"):
            # в RTL-абзаце пробелы, знаки и цифры между словами получают оформление соседнего RTL-фрагмента
            # (предыдущего, а если его нет, следующего), чтобы строка не дробилась на разные начертания
            neutral = [r.kind == "t" and not re.search(r"[^\W\d_]", r.text) for r in runs]
            for i, r in enumerate(runs):
                if not neutral[i]:
                    continue
                if i > 0 and chars[i - 1]["mode"] == "rtl":
                    chars[i] = chars[i - 1]
                elif i + 1 < len(runs) and not neutral[i + 1] and runs[i + 1].char["mode"] == "rtl":
                    chars[i] = runs[i + 1].char
        for r, ch in zip(runs, chars):
            if r.kind == "t":
                rpr = _rpr_xml(self.p, ch, r.text)
                part = '<w:t xml:space="preserve">%s</w:t>' % _esc(r.text)
            elif r.kind == "tab":
                rpr, part = _rpr_xml(self.p, ch), "<w:tab/>"
            else:
                rpr, part = _rpr_xml(self.p, ch), "<w:br/>"
            if out and out[-1][0] == rpr:
                if r.kind == "t" and out[-1][1] and out[-1][1][-1].startswith("<w:t "):
                    prev = out[-1][1][-1]
                    out[-1][1][-1] = prev[:-len("</w:t>")] + _esc(r.text) + "</w:t>"
                else:
                    out[-1][1].append(part)
            else:
                out.append([rpr, [part]])
        return "".join("<w:r>%s%s</w:r>" % (rp, "".join(ps)) for rp, ps in out)

    def _borders_xml(self, brd, tag_prefix=""):
        x = ""
        for side in ("t", "l", "b", "r"):
            b = brd.get(side)
            if not b or not b.get("style"):
                continue
            sz = _clamp(int(round(b["w"] * 0.4)), 2, 96)
            col = _hex_color(self.p, b.get("cf")) or "auto"
            sp = _clamp(int(round((b.get("sp", 0)) / 20.0)), 0, 31)
            x += '<w:%s w:val="%s" w:sz="%d" w:space="%d" w:color="%s"/>' % (_BRD_MAP[side], b["style"], sz, sp, col)
        return x

    def _para_xml(self, para):
        pr = para.props
        x = ""
        num = None
        if pr.get("ls") is not None:
            nid = self.num.num_for_ls(pr["ls"])
            if nid is not None:
                num = (pr.get("ilvl", 0), nid)
        elif para.label:
            num = (0, self.num.num_for_label(para.label))
        if num:
            x += '<w:numPr><w:ilvl w:val="%d"/><w:numId w:val="%d"/></w:numPr>' % num
        if pr.get("page_break"):
            x = "<w:pageBreakBefore/>" + x
        bd = self._borders_xml(pr["brd"])
        if bd:
            x += "<w:pBdr>%s</w:pBdr>" % bd
        tx = ""
        for pos, kind, leader in pr["tabs"]:
            val = {"r": "right", "c": "center", "d": "decimal"}.get(kind, "left")
            ld = ' w:leader="%s"' % leader if leader else ""
            tx += '<w:tab w:val="%s"%s w:pos="%d"/>' % (val, ld, pos)
        if tx:
            x += "<w:tabs>%s</w:tabs>" % tx
        rtl = pr["rtl"]
        if rtl:
            x += "<w:bidi/>"
        sl = pr["sl"]
        line, rule = 240, "auto"
        if sl:
            if pr["slmult"]:
                line, rule = _clamp(abs(sl), 20, 2000), "auto"
            else:
                line, rule = _clamp(abs(sl), 20, 20000), ("exact" if sl < 0 else "atLeast")
        x += '<w:spacing w:before="%d" w:after="%d" w:line="%d" w:lineRule="%s"/>' % (pr["sb"], pr["sa"], line, rule)
        if not num:
            ind = ""
            if pr["li"]:
                ind += ' w:left="%d"' % pr["li"]
            if pr["ri"]:
                ind += ' w:right="%d"' % pr["ri"]
            if pr["fi"]:
                ind += (' w:firstLine="%d"' % pr["fi"]) if pr["fi"] > 0 else (' w:hanging="%d"' % -pr["fi"])
            if ind:
                x += "<w:ind%s/>" % ind
        q = pr["q"]
        jc = None
        if q == "c":
            jc = "center"
        elif q == "j":
            jc = "both"
        elif rtl:
            # у bidi-абзаца DOCX без jc прижат к правому краю, jc=right означает левый край (как в корпусе иврита);
            # в RTF выравнивание физическое: \qr это справа, \ql слева
            if q == "l":
                jc = "right"
        elif q == "r":
            jc = "right"
        if jc:
            x += '<w:jc w:val="%s"/>' % jc
        runs = self._runs_xml(para)
        if not runs:
            ch = para.runs[0].char if para.runs else _new_char()
            hp = ch["fs"] or 24
            x += '<w:rPr><w:sz w:val="%d"/><w:szCs w:val="%d"/></w:rPr>' % (hp, hp)
        ppr = "<w:pPr>%s</w:pPr>" % x if x else ""
        px = _PX("<w:p %s>%s%s</w:p>" % (nsdecls("w"), ppr, runs))
        px.ctx = bool(pr.get("keep_ctx"))
        px.style_key = pr.get("style", 0)
        return px

    # --- таблицы ---
    def _table_xml(self, rows):
        edges = set()
        for r in rows:
            e = r["left"]
            for c in r["cells"]:
                edges.add(c["x"])
            edges.add(r["left"])
        edges = sorted(edges)
        if len(edges) < 2:
            return None
        cols = [edges[i + 1] - edges[i] for i in range(len(edges) - 1)]
        cols = [max(1, c) for c in cols]
        total = sum(cols)
        r0 = rows[0]
        rtl = r0["rtl"]
        # левое поле ячейки: \clpadl ячейки, иначе \trpaddl строки (если не 0), иначе \trgaph, иначе 108 (как делает LibreOffice
        # и поле Word по умолчанию)
        pad = 108
        if r0["gap"]:
            pad = r0["gap"]
        if r0["padl"]:
            pad = r0["padl"]
        for c in r0["cells"][:1]:
            if c.get("padl"):
                pad = c["padl"]
        shift = r0["left"] + (pad or 0)
        jc = ""
        if r0["align"] == "c":
            jc = '<w:jc w:val="center"/>'
        elif rtl:
            if r0["align"] == "l" and total < self.text_w - 20:
                jc = '<w:jc w:val="right"/>'
        elif r0["align"] == "r":
            jc = '<w:jc w:val="right"/>'
        ind = ""
        if rtl:
            if abs(shift) > 5:
                ind = '<w:tblInd w:w="%d" w:type="dxa"/>' % (-shift)
        elif shift:
            ind = '<w:tblInd w:w="%d" w:type="dxa"/>' % shift
        tpr = ("<w:bidiVisual/>" if rtl else "") + '<w:tblW w:w="%d" w:type="dxa"/>' % total + jc + ind + '<w:tblLayout w:type="fixed"/>'
        grid = "".join('<w:gridCol w:w="%d"/>' % c for c in cols)
        rx = ""
        for r in rows:
            cx = ""
            left_edge = r["left"]
            cells = r["cells"]
            i = 0
            while i < len(cells):
                c = cells[i]
                right = c["x"]
                j = i
                if c.get("hm") == "first":
                    while j + 1 < len(cells) and cells[j + 1].get("hm") == "cont":
                        j += 1
                    right = cells[j]["x"]
                lo, hi = edges.index(left_edge), edges.index(right)
                span = max(1, hi - lo)
                width = sum(cols[lo:hi]) if hi > lo else cols[0]
                pr = '<w:tcW w:w="%d" w:type="dxa"/>' % width
                if span > 1:
                    pr += '<w:gridSpan w:val="%d"/>' % span
                if c.get("vm") == "first":
                    pr += '<w:vMerge w:val="restart"/>'
                elif c.get("vm") == "cont":
                    pr += "<w:vMerge/>"
                bd = ""
                for side in ("t", "l", "b", "r"):
                    b = c["b"].get(side)
                    if b and b.get("style"):
                        sz = _clamp(int(round(b["w"] * 0.4)), 2, 96)
                        col = _hex_color(self.p, b.get("cf")) or "auto"
                        bd += '<w:%s w:val="%s" w:sz="%d" w:space="0" w:color="%s"/>' % (_BRD_MAP[side], b["style"], sz, col)
                if bd:
                    pr += "<w:tcBorders>%s</w:tcBorders>" % bd
                if c.get("va") in ("center", "bottom"):
                    pr += '<w:vAlign w:val="%s"/>' % c["va"]
                if c.get("vm") == "cont":
                    body = "<w:p/>"
                else:
                    inner = _apply_contextual([self._para_xml(p) for p in c["paras"]])
                    body = "".join(inner) or "<w:p/>"
                cx += "<w:tc><w:tcPr>%s</w:tcPr>%s</w:tc>" % (pr, body)
                left_edge = right
                i = j + 1
            rx += "<w:tr>%s</w:tr>" % cx
        return '<w:tbl %s><w:tblPr>%s</w:tblPr><w:tblGrid>%s</w:tblGrid>%s</w:tbl>' % (nsdecls("w"), tpr, grid, rx)

    def build(self):
        out = []
        has_text = False
        for kind, item in self.p.blocks:
            if kind == "p":
                px = self._para_xml(item)
                out.append(px)
                has_text = has_text or item.has_content() and any(r.kind != "t" or r.text.strip() for r in item.runs)
            else:
                # таблица: одна строка = одна таблица (если нет вертикальных объединений), как в адаптере ODT
                if len(item) == 1 or any(c.get("vm") for r in item for c in r["cells"]):
                    xs = [self._table_xml(item)]
                else:
                    xs = [self._table_xml([r]) for r in item]
                for x in xs:
                    if x:
                        out.append(x)
                        has_text = True
        if not has_text:
            raise NormalizeRejected("no_text")
        out = _apply_contextual(out)
        doc = Document()
        cp = doc.core_properties
        fixed = datetime.datetime(2020, 1, 1, 0, 0, 0)
        cp.author, cp.last_modified_by, cp.title = "ResumeAI", "ResumeAI", ""
        cp.created = cp.modified = fixed
        body = doc.element.body
        for child in list(body):
            body.remove(child)
        for xml in out:
            body.append(parse_xml(str(xml)))
        t, r, b, l = self.margins
        orient = ' w:orient="landscape"' if self.page_w > self.page_h else ""
        body.append(parse_xml('<w:sectPr %s><w:pgSz w:w="%d" w:h="%d"%s/><w:pgMar w:top="%d" w:right="%d" w:bottom="%d" '
                              'w:left="%d" w:header="720" w:footer="720" w:gutter="0"/></w:sectPr>'
                              % (nsdecls("w"), self.page_w, self.page_h, orient, t, r, b, l)))
        self.num.install(doc)
        buf = io.BytesIO()
        doc.save(buf)
        return buf.getvalue()


def rtf_to_docx(file_bytes):
    """RTF (bytes) -> DOCX (bytes). NormalizeRejected при неподдерживаемом или повреждённом входе."""
    parser = _parse(file_bytes)
    return _Builder(parser).build()
