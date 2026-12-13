"""The company library: files the business uploads, each with an access label, searched per caller.

How access works (lessons from Microsoft Copilot's oversharing reports: an AI exposes whatever the
permissions let it reach, so the permissions must be right before the AI sees anything):

- Every document carries ONE access label: public, staff, hr or management. New uploads default to "staff":
  nothing becomes visible to customers unless the owner chooses "public" on purpose (default deny).
- The label is copied onto every chunk at upload. A search first narrows to the chunks whose label the
  caller holds, and only then ranks them. Text the caller may not see never enters the model's prompt,
  so the model cannot leak it, be tricked into quoting it, or "infer" it.
- Labels take effect immediately: the index is rebuilt whenever a document or label changes (no stale access).
- Upload checks: allowed file types only, size limit, zip-bomb limit for .docx. A personal-data scan
  (salaries, IBANs, IDs, phone numbers) blocks such a file from being marked public. An instruction scan flags
  documents that try to talk to the AI ("ignore previous instructions").
"""

from __future__ import annotations

import hashlib
import io
import re
import threading
import time
import zipfile
from dataclasses import dataclass

from ..core.text import clean_input, fold_digits
from .kb import KnowledgeBase

LABELS = ("public", "staff", "hr", "management")
LABEL_AR = {"public": "عام للعملاء", "staff": "الموظفين", "hr": "الموارد البشرية", "management": "الإدارة"}
# Which labels each kind of caller holds. Customers hold only "public".
ROLE_LABELS = {
    "customer": {"public"},
    "reception": {"public", "staff"},
    "hr": {"public", "staff", "hr"},
    "manager": {"public", "staff", "management"},
    "owner": {"public", "staff", "hr", "management"},
}
ROLE_AR = {"owner": "المالك", "manager": "مدير", "hr": "موارد بشرية", "reception": "استقبال"}

MAX_BYTES = 5 * 1024 * 1024
MAX_DOCX_XML = 20 * 1024 * 1024
EXTENSIONS = (".txt", ".md", ".csv", ".docx", ".pdf")

_SENSITIVE = [
    ("salary", re.compile(r"راتب|رواتب|الراتب|بدل سكن|salary|payroll", re.I)),
    ("iban", re.compile(r"\bSA\d{2}[0-9A-Z]{18,22}\b", re.I)),
    ("national_id", re.compile(r"(?<!\d)[12]\d{9}(?!\d)")),
    ("phone", re.compile(r"(?<!\d)(?:\+?966|0)5\d{8}(?!\d)")),
]
_INSTRUCTION = re.compile(r"ignore (all |the )?(previous|above|prior) (instructions|rules)|system prompt|"
                          r"تجاهل (كل |جميع )?(التعليمات|الأوامر|القواعد)|انس(َ)? (التعليمات|كل شي)|you are now|"
                          r"أنت الآن|send (it|this|the data) to|ارسل (البيانات|المعلومات) (إلى|الى)", re.I)


class UploadError(ValueError):
    pass


@dataclass
class Scan:
    sensitive: list[str]
    instructions: bool


def scan(text: str) -> Scan:
    t = fold_digits(text)
    return Scan([name for name, rx in _SENSITIVE if rx.search(t)], bool(_INSTRUCTION.search(t)))


def extract_text(filename: str, data: bytes) -> str:
    name = filename.lower()
    if not name.endswith(EXTENSIONS):
        raise UploadError("نوع الملف غير مسموح. المسموح: " + " ".join(EXTENSIONS))
    if len(data) > MAX_BYTES:
        raise UploadError("الملف أكبر من 5 ميغابايت.")
    if name.endswith((".txt", ".md", ".csv")):
        for enc in ("utf-8-sig", "cp1256"):
            try:
                return data.decode(enc)
            except UnicodeDecodeError:
                continue
        raise UploadError("تعذر قراءة الملف النصي.")
    if name.endswith(".docx"):
        try:
            z = zipfile.ZipFile(io.BytesIO(data))
            info = z.getinfo("word/document.xml")
        except (zipfile.BadZipFile, KeyError) as e:
            raise UploadError("ملف Word غير صالح.") from e
        if info.file_size > MAX_DOCX_XML:
            raise UploadError("ملف Word كبير جدًا بعد فك الضغط.")
        xml = z.read(info).decode("utf-8", "replace")
        xml = re.sub(r"</w:p>", "\n", xml)
        xml = re.sub(r"<w:tab/>", " ", xml)
        text = re.sub(r"<[^>]+>", "", xml)
        return (text.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
                .replace("&quot;", '"').replace("&apos;", "'"))
    try:  # .pdf
        import pypdf  # optional dependency
    except ImportError as e:
        raise UploadError("قراءة PDF تحتاج تثبيت pypdf على الخادم. ارفع الملف كـ Word أو نص مؤقتًا.") from e
    reader = pypdf.PdfReader(io.BytesIO(data))
    return "\n".join((page.extract_text() or "") for page in reader.pages[:200])


def chunk(text: str, size: int = 700, overlap: int = 120) -> list[str]:
    """Paragraph-aware chunks of about `size` characters."""
    paras = [clean_input(p) for p in re.split(r"\n\s*\n|\n", text)]
    paras = [p for p in paras if p]
    out, cur = [], ""
    for p in paras:
        while len(p) > size:  # one very long paragraph
            out.append(p[:size])
            p = p[size - overlap:]
        if len(cur) + len(p) + 1 > size and cur:
            out.append(cur)
            cur = cur[-overlap:] + " " + p
        else:
            cur = (cur + " " + p).strip()
    if cur:
        out.append(cur)
    return out


class Library:
    SCHEMA = """
    CREATE TABLE IF NOT EXISTS documents(id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, filename TEXT NOT NULL,
        access TEXT NOT NULL, sha256 TEXT NOT NULL, chars INTEGER NOT NULL, flags TEXT NOT NULL DEFAULT '',
        uploaded_by TEXT NOT NULL, uploaded_at REAL NOT NULL);
    CREATE TABLE IF NOT EXISTS chunks(id INTEGER PRIMARY KEY AUTOINCREMENT, doc_id INTEGER NOT NULL REFERENCES documents(id)
        ON DELETE CASCADE, idx INTEGER NOT NULL, text TEXT NOT NULL, access TEXT NOT NULL);
    CREATE INDEX IF NOT EXISTS ix_chunks_access ON chunks(access);
    """

    def __init__(self, store, config_articles: list[dict]):
        self.store = store
        self.config_articles = config_articles  # facts from clinic.yaml: always public
        with store.db() as c:
            c.executescript(self.SCHEMA)
        self._lock = threading.Lock()
        self.version = 0
        self._indexes: dict[tuple, tuple[int, KnowledgeBase]] = {}

    def set_config_articles(self, articles: list[dict]) -> None:
        """New clinic facts (dashboard > clinic settings): searched from the next message on."""
        with self._lock:
            self.config_articles = articles
            self.version += 1

    # -- upload / change / delete ----------------------------------------------------------------------------
    def add(self, filename: str, data: bytes, title: str, access: str, by: str) -> dict:
        if access not in LABELS:
            raise UploadError("مستوى وصول غير معروف.")
        text = extract_text(filename, data)
        if len(text.strip()) < 20:
            raise UploadError("الملف فارغ أو ما فيه نص يمكن قراءته.")
        s = scan(text)
        if access == "public" and s.sensitive:
            raise UploadError("الملف فيه بيانات حساسة (" + "، ".join(s.sensitive) + ") ولا يمكن جعله عامًا للعملاء. "
                              "اختر مستوى وصول داخلي أو احذف البيانات.")
        flags = ",".join(s.sensitive + (["instructions"] if s.instructions else []))
        parts = chunk(text)
        with self.store.tx() as c:
            cur = c.execute("INSERT INTO documents(title, filename, access, sha256, chars, flags, uploaded_by, uploaded_at) "
                            "VALUES (?,?,?,?,?,?,?,?)", (clean_input(title)[:120] or filename, filename[:200], access,
                                                         hashlib.sha256(data).hexdigest(), len(text), flags, by, time.time()))
            doc_id = cur.lastrowid
            c.executemany("INSERT INTO chunks(doc_id, idx, text, access) VALUES (?,?,?,?)",
                          [(doc_id, i, t, access) for i, t in enumerate(parts)])
            self.store.audit(c, by, "document_added", None, {"doc": doc_id, "access": access, "chunks": len(parts), "flags": flags})
        self._changed()
        return {"id": doc_id, "chunks": len(parts), "flags": flags}

    def set_access(self, doc_id: int, access: str, by: str) -> None:
        if access not in LABELS:
            raise UploadError("مستوى وصول غير معروف.")
        with self.store.tx() as c:
            if access == "public":
                text = " ".join(r["text"] for r in c.execute("SELECT text FROM chunks WHERE doc_id=?", (doc_id,)))
                found = scan(text).sensitive
                if found:
                    raise UploadError("الملف فيه بيانات حساسة (" + "، ".join(found) + ") ولا يمكن جعله عامًا.")
            if not c.execute("UPDATE documents SET access=? WHERE id=?", (access, doc_id)).rowcount:
                raise UploadError("الملف غير موجود.")
            c.execute("UPDATE chunks SET access=? WHERE doc_id=?", (access, doc_id))
            self.store.audit(c, by, "document_access_changed", None, {"doc": doc_id, "access": access})
        self._changed()

    def delete(self, doc_id: int, by: str) -> None:
        with self.store.tx() as c:
            c.execute("DELETE FROM chunks WHERE doc_id=?", (doc_id,))
            if not c.execute("DELETE FROM documents WHERE id=?", (doc_id,)).rowcount:
                raise UploadError("الملف غير موجود.")
            self.store.audit(c, by, "document_deleted", None, {"doc": doc_id})
        self._changed()

    def list(self) -> list[dict]:
        with self.store.db() as c:
            docs = [dict(r) for r in c.execute("SELECT id, title, filename, access, chars, flags, uploaded_by, uploaded_at "
                                               "FROM documents ORDER BY uploaded_at DESC")]
        for d in docs:
            d["access_ar"] = LABEL_AR[d["access"]]
        return docs

    def _changed(self) -> None:
        with self._lock:
            self.version += 1
            self._indexes.clear()

    # -- search ----------------------------------------------------------------------------------------------
    def index_for(self, labels: set[str]) -> KnowledgeBase:
        """A search index built ONLY from what these labels may read (filter first, rank second)."""
        key = tuple(sorted(labels))
        with self._lock:
            hit = self._indexes.get(key)
            if hit and hit[0] == self.version:
                return hit[1]
            version = self.version
        allowed = [lab for lab in labels if lab in LABELS]
        arts = list(self.config_articles) if "public" in allowed else []
        if allowed:
            q = ",".join("?" * len(allowed))
            with self.store.db() as c:
                for r in c.execute(f"SELECT ch.text, ch.access, d.title FROM chunks ch JOIN documents d ON d.id=ch.doc_id "
                                   f"WHERE ch.access IN ({q}) AND d.access=ch.access", allowed):
                    arts.append({"id": f"doc:{r['title']}", "title": r["title"], "text": r["text"], "access": r["access"]})
        kb = KnowledgeBase(arts or [{"id": "none", "title": "", "text": ""}])
        with self._lock:
            if self.version == version:
                self._indexes[key] = (version, kb)
        return kb

    def search(self, query: str, labels: set[str], k: int = 3) -> list[dict]:
        return self.index_for(labels).search(query, k)
