"""Leitura do pauteiro (slides de legenda) e casamento com as artes por data.

Formato esperado — um slide por post, como o pauteiro da 1818:

    Legenda
    Data de publicação: 01/12          (aceita 01/12/2026)
    Horário: 11h                       (opcional; sem ele vale o horário padrão do cliente)
    Formato: Feed Estático
    Rede: Instagram                    (Instagram, Facebook, LinkedIn — uma ou mais)
    <legenda até o fim do slide>

Artes com o nome da data: 01.12.png, 01-12.jpg… Mais de uma no mesmo dia
(31.12.png, 31.12-1.png, 31.12 (2).png) vira carrossel, na ordem.

Lê três fontes: texto exportado do Google Slides/Docs (slides separados por
linha em branco tripla), .txt baixado do Slides e PDF (uma página por slide).
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Callable
from zoneinfo import ZoneInfo

DATE_RE = re.compile(
    r"Data\s+de\s+publica[çc][ãa]o\s*:?\s*(\d{1,2})\s*/\s*(\d{1,2})(?:\s*/\s*(\d{2,4}))?", re.I
)
TIME_RE = re.compile(r"(?:Hor[áa]rio|Hora)\s*:?\s*(\d{1,2})\s*(?:[:h]\s*(\d{2})?)?", re.I)
REDE_RE = re.compile(r"(?:Redes?|Canal)\s*:\s*([^\n]*)", re.I)
FORMAT_RE = re.compile(r"Formato\s*:\s*([^\n]*)", re.I)
# Linhas de cabeçalho do slide (quando não há "Rede:" para marcar onde a legenda começa).
LABEL_RE = re.compile(r"^\s*(Legenda|Data\s+de\s+publica|Hor[áa]rio|Hora\s*:|Formato|Aprova[çc][ãa]o|Postagem|Redes?\s*:|Canal\s*:)", re.I)
# Caixa de cabeçalho no PowerPoint: começa com um rótulo seguido de ":" (ou é só "Legenda").
HEADER_BOX_RE = re.compile(
    r"^\s*(Legenda\s*$|Data\s+de\s+publica|Hor[áa]rio\s*:|Hora\s*:|Formato\s*:|Aprova[çc][ãa]o\s*:|Postagem\s*:|Redes?\s*:|Canal\s*:)",
    re.I,
)
IMAGE_RE = re.compile(
    r"^(\d{1,2})[.\-_](\d{1,2})(?:[.\-_](20\d{2}))?(?:\s*[-_ ]\s*(\d+)|\s*\((\d+)\))?\.(png|jpe?g)$", re.I
)
NETWORKS = {"instagram": "instagram", "insta": "instagram", "ig": "instagram",
            "facebook": "facebook", "face": "facebook", "fb": "facebook",
            "linkedin": "linkedin", "linked in": "linkedin"}
UNSUPPORTED_FORMATS = ("story", "stories", "reels", "reel", "vídeo", "video")


@dataclass
class PautaPost:
    day: int
    month: int
    year: int | None
    hour: int | None
    minute: int
    platforms: list[str]
    caption: str
    formato: str
    problems: list[str] = field(default_factory=list)

    def key(self) -> str:
        return f"{self.day:02d}.{self.month:02d}"


# --------------------------------------------------------------- slides


def slides_from_text(text: str) -> list[str]:
    """Texto exportado do Google Slides: slides separados por 2+ linhas em branco."""
    text = text.replace("\x0b", "\n").replace("\r\n", "\n")
    return [s for s in re.split(r"\n\s*\n\s*\n", text) if s.strip()]


def _unwrap_pdf_lines(text: str) -> str:
    """O PDF quebra a linha onde o texto encostou na borda (linha termina com
    espaço). Junta essas quebras e mantém as de verdade."""
    out: list[str] = []
    for raw in text.split("\n"):
        line = raw.rstrip("\n")
        # Linha quebrada pela borda: a anterior termina com espaço, ou esta começa
        # com espaço (acontece logo depois de um emoji).
        if out and out[-1].strip() and line.strip() and (out[-1].endswith(" ") or line.startswith(" ")):
            prev = out[-1]
            starts_list = re.match(r"\s*(●|•|-|\d+\.)\s", line)
            hashtags_after_text = line.lstrip().startswith("#") and "#" not in prev
            if not starts_list and not hashtags_after_text:
                # Mantém o espaço do fim se esta linha também foi quebrada pela borda.
                out[-1] = prev.rstrip() + " " + line.strip() + (" " if line.endswith(" ") else "")
                continue
        out.append(line)
    return "\n".join(l.rstrip() for l in out)


def slides_from_pdf(path: str) -> list[str]:
    import logging

    from pypdf import PdfReader

    logging.getLogger("pypdf").setLevel(logging.ERROR)  # avisos de fonte, inofensivos
    slides = []
    for page in PdfReader(path).pages:
        text = (page.extract_text() or "").replace("\x0b", "\n")
        # "VIDEOS REAISRede:" — o PDF às vezes cola rótulos vizinhos na mesma linha.
        text = re.sub(r"(?<=\S)(Rede\s*:)", r"\n\1", text)
        slides.append(_unwrap_pdf_lines(text))
    return slides


_AUTONUM = {
    "arabicPeriod": "{n}.", "arabicParenR": "{n})", "arabicParenBoth": "({n})", "arabicPlain": "{n}",
    "alphaLcPeriod": "{a}.", "alphaUcPeriod": "{A}.", "alphaLcParenR": "{a})", "alphaUcParenR": "{A})",
    "romanLcPeriod": "{r}.", "romanUcPeriod": "{R}.",
}
_ROMAN = ["", "i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x", "xi", "xii", "xiii", "xiv", "xv"]


def _frame_text(text_frame) -> str:
    """Texto de uma caixa do PowerPoint com marcadores (●) e numeração (1., 2.…)."""
    from pptx.oxml.ns import qn

    lines: list[str] = []
    counter = 0
    for para in text_frame.paragraphs:
        text = para.text.replace("\x0b", "\n")
        ppr = para._p.pPr
        prefix = ""
        numbered = False
        if ppr is not None and ppr.find(qn("a:buNone")) is None:
            char = ppr.find(qn("a:buChar"))
            auto = ppr.find(qn("a:buAutoNum"))
            if auto is not None:
                numbered = True
                counter = counter + 1 if counter else int(auto.get("startAt", "1"))
                n = counter
                fmt = _AUTONUM.get(auto.get("type", ""), "{n}.")
                prefix = fmt.format(n=n, a=chr(96 + (n - 1) % 26 + 1), A=chr(64 + (n - 1) % 26 + 1),
                                    r=_ROMAN[n] if n < len(_ROMAN) else str(n),
                                    R=(_ROMAN[n] if n < len(_ROMAN) else str(n)).upper()) + " "
            elif char is not None:
                prefix = (char.get("char") or "●") + " "
        if not numbered and text.strip():
            counter = 0
        lines.append(prefix + text if text.strip() else "")
    return "\n".join(lines)


def _shape_texts(shapes, dx: int = 0, dy: int = 0) -> list[tuple[int, int, str]]:
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    out: list[tuple[int, int, str]] = []
    for sh in shapes:
        top, left = (sh.top or 0) + dy, (sh.left or 0) + dx
        if sh.shape_type == MSO_SHAPE_TYPE.GROUP:
            out.extend(_shape_texts(sh.shapes, dx, dy))
        elif getattr(sh, "has_table", False) and sh.has_table:
            for row in sh.table.rows:
                for cell in row.cells:
                    out.append((top, left, _frame_text(cell.text_frame)))
        elif getattr(sh, "has_text_frame", False) and sh.has_text_frame:
            out.append((top, left, _frame_text(sh.text_frame)))
    return [t for t in out if t[2].strip()]


def slides_from_pptx(path: str) -> list[str]:
    """PowerPoint (é como o Drive entrega o Google Slides dentro do ZIP da pasta).

    Monta cada slide como "cabeçalho + legenda": as caixas com os rótulos
    (Data de publicação, Rede…) e, como legenda, a maior caixa de texto que
    não é rótulo — assim a posição das caixas no slide não importa."""
    from pptx import Presentation

    slides = []
    for slide in Presentation(path).slides:
        boxes = sorted(_shape_texts(slide.shapes))
        header = [t for _, _, t in boxes if DATE_RE.search(t) or HEADER_BOX_RE.search(t)]
        others = [t for _, _, t in boxes if t not in header]
        if not any(DATE_RE.search(t) for t in header):
            slides.append("\n".join(t for _, _, t in boxes))
            continue
        head = "\n".join(header)
        if not REDE_RE.search(head):
            head += "\nRede: Instagram"
        caption = max(others, key=len) if others else ""
        slides.append(head + "\n" + caption)
    return slides


def slides_from_file(path: str) -> list[str]:
    ext = os.path.splitext(path)[1].lower()
    if ext == ".pdf":
        return slides_from_pdf(path)
    if ext == ".pptx":
        return slides_from_pptx(path)
    with open(path, encoding="utf-8-sig", errors="replace") as fh:
        return slides_from_text(fh.read())


PAUTA_EXTS = (".pptx", ".pdf", ".txt")
IMAGE_EXTS = (".png", ".jpg", ".jpeg")
MAX_ZIP_BYTES = 1024 * 1024 * 1024  # 1 GB descompactado


@dataclass
class PautaFiles:
    pptx: str | None = None
    pdf: str | None = None
    txt: str | None = None
    images: dict[str, str] = field(default_factory=dict)  # nome -> caminho local
    ignored: list[str] = field(default_factory=list)

    def posts(self) -> list["PautaPost"]:
        if self.pptx:
            return parse_slides(slides_from_pptx(self.pptx))
        return parse_sources(slides_from_pdf(self.pdf) if self.pdf else None,
                             slides_from_file(self.txt) if self.txt else None)

    @property
    def has_pauta(self) -> bool:
        return bool(self.pptx or self.pdf or self.txt)


def collect_files(paths: list[tuple[str, str]], workdir: str) -> PautaFiles:
    """Organiza o que foi enviado: ZIPs da pasta do Drive (abertos aqui),
    pauteiro (.pptx/.pdf/.txt) e artes. `paths` = [(nome original, caminho)]."""
    import zipfile

    found = PautaFiles()
    pautas: list[tuple[str, str]] = []

    def take(name: str, path: str) -> None:
        base = os.path.basename(name.replace("\\", "/"))
        ext = os.path.splitext(base)[1].lower()
        if not base or base.startswith((".", "~$")) or "__MACOSX" in name:
            return
        if ext in IMAGE_EXTS:
            found.images[base] = path
        elif ext in PAUTA_EXTS:
            pautas.append((base, path))
        else:
            found.ignored.append(base)

    total = 0
    for i, (name, path) in enumerate(paths):
        if name.lower().endswith(".zip"):
            try:
                zf = zipfile.ZipFile(path)
            except zipfile.BadZipFile:
                raise ValueError(f"“{name}” não é um ZIP válido.") from None
            with zf:
                for j, info in enumerate(zf.infolist()):
                    if info.is_dir():
                        continue
                    total += info.file_size
                    if total > MAX_ZIP_BYTES:
                        raise ValueError("O ZIP é grande demais (mais de 1 GB descompactado).")
                    base = os.path.basename(info.filename)
                    ext = os.path.splitext(base)[1].lower()
                    if ext not in IMAGE_EXTS + PAUTA_EXTS:
                        if base and not base.startswith("."):
                            found.ignored.append(base)
                        continue
                    # Nome gerado por nós: nada do ZIP escolhe o caminho no disco.
                    dest = os.path.join(workdir, f"z{i}-{j}{ext}")
                    with zf.open(info) as src, open(dest, "wb") as out:
                        out.write(src.read())
                    take(info.filename, dest)
        else:
            take(name, path)

    # Pauteiro: prefere o que tem "pauta/pauteiro/legenda" no nome.
    def score(item):
        return 1 if re.search(r"pauta|pauteiro|legenda", item[0], re.I) else 0
    for ext in (".pptx", ".pdf", ".txt"):
        of_type = sorted((p for p in pautas if p[0].lower().endswith(ext)), key=score, reverse=True)
        if of_type:
            setattr(found, ext[1:], of_type[0][1])
            found.ignored.extend(p[0] for p in of_type[1:])
    return found


# --------------------------------------------------------------- parsing


def _platforms(value: str) -> list[str]:
    found: list[str] = []
    low = value.lower()
    for word, net in NETWORKS.items():
        if re.search(rf"(?<![a-z]){re.escape(word)}(?![a-z])", low) and net not in found:
            found.append(net)
    return found


def _clean_caption(text: str) -> str:
    lines = [l.rstrip() for l in text.replace("\x0b", "\n").split("\n")]
    while lines and not lines[0].strip():
        lines.pop(0)
    text = "\n".join(lines).strip()
    return re.sub(r"\n{3,}", "\n\n", text)


def parse_slide(slide: str) -> PautaPost | None:
    m = DATE_RE.search(slide)
    if not m:
        return None
    day, month = int(m.group(1)), int(m.group(2))
    year = int(m.group(3)) if m.group(3) else None
    if year is not None and year < 100:
        year += 2000

    rede = REDE_RE.search(slide)
    if rede:
        platforms = _platforms(rede.group(1))
        caption = slide[rede.end():]
    else:
        platforms = []
        body = [l for l in slide.split("\n") if not LABEL_RE.match(l)]
        caption = "\n".join(body)
    # O que sobrar do cabeçalho antes da data não é legenda.
    caption = _clean_caption(caption)

    hour = minute = None
    t = TIME_RE.search(slide[: rede.start()] if rede else slide)
    if t:
        hour, minute = int(t.group(1)), int(t.group(2) or 0)
    fmt = FORMAT_RE.search(slide)
    formato = fmt.group(1).strip() if fmt else ""

    post = PautaPost(day, month, year, hour, minute or 0, platforms or ["instagram"], caption, formato)
    if not (1 <= month <= 12 and 1 <= day <= 31):
        post.problems.append(f"data inválida: {day:02d}/{month:02d}")
    if hour is not None and not (0 <= hour <= 23 and 0 <= post.minute <= 59):
        post.problems.append("horário inválido")
    if not caption:
        post.problems.append("legenda vazia")
    if any(word in formato.lower() for word in UNSUPPORTED_FORMATS):
        post.problems.append(f"formato “{formato}” ainda não é publicado automaticamente (só imagens no feed)")
    return post


def _line_key(line: str) -> str:
    line = re.sub(r"^\s*(●|•|-|\d+\.)\s*", "", line.strip())
    return re.sub(r"\s+", " ", line)[:30].lower()


def merge_spacing(caption: str, spaced: str) -> str:
    """Põe na legenda as linhas em branco que existem na versão `spaced` (TXT do
    Slides, que guarda os parágrafos mas perde marcadores e números)."""
    starts = set()
    lines = spaced.split("\n")
    for prev, line in zip(lines, lines[1:]):
        if not prev.strip() and line.strip():
            starts.add(_line_key(line))
    out: list[str] = []
    for line in caption.split("\n"):
        if out and out[-1].strip() and line.strip() and _line_key(line) in starts:
            out.append("")
        out.append(line)
    return "\n".join(out)


def parse_sources(pdf_slides: list[str] | None = None, text_slides: list[str] | None = None) -> list[PautaPost]:
    """PDF (marcadores e numeração) + TXT (parágrafos) quando houver os dois."""
    if pdf_slides and text_slides:
        posts = parse_slides(pdf_slides)
        by_key = {p.key(): p for p in parse_slides(text_slides)}
        for p in posts:
            if p.key() in by_key:
                p.caption = merge_spacing(p.caption, by_key[p.key()].caption)
        return posts
    return parse_slides(pdf_slides or text_slides or [])


def parse_slides(slides: list[str]) -> list[PautaPost]:
    posts = [p for p in (parse_slide(s) for s in slides) if p]
    seen: dict[str, int] = {}
    for p in posts:
        seen[p.key()] = seen.get(p.key(), 0) + 1
    for p in posts:
        if seen[p.key()] > 1:
            p.problems.append(f"há {seen[p.key()]} legendas para {p.key()}; deixe uma por dia ou informe o horário")
    return posts


def infer_date(post: PautaPost, today: date) -> date | None:
    """Pauteiro costuma vir sem ano: usa o ano que deixa a data mais perto de hoje
    (dezembro lido em janeiro é o dezembro que passou; janeiro lido em dezembro é o próximo)."""
    years = [post.year] if post.year else [today.year - 1, today.year, today.year + 1]
    best = None
    for y in years:
        try:
            d = date(y, post.month, post.day)
        except ValueError:
            continue
        if best is None or abs((d - today).days) < abs((best - today).days):
            best = d
    return best


def match_images(names: list[str]) -> tuple[dict[str, list[str]], list[str]]:
    """{'01.12': ['01.12.png', '01.12-1.png'], ...} e a lista de nomes que não seguem o padrão."""
    groups: dict[str, list[tuple[int, str]]] = {}
    unknown = []
    for name in names:
        m = IMAGE_RE.match(name.strip())
        if not m:
            unknown.append(name)
            continue
        key = f"{int(m.group(1)):02d}.{int(m.group(2)):02d}"
        seq = int(m.group(4) or m.group(5) or 0)
        groups.setdefault(key, []).append((seq, name))
    return {k: [n for _, n in sorted(v)] for k, v in groups.items()}, unknown


# --------------------------------------------------------------- importação


@dataclass
class PautaReport:
    created: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def summary(self) -> str:
        parts = []
        if self.created:
            parts.append(f"{len(self.created)} post(s) novo(s)")
        if self.updated:
            parts.append(f"{len(self.updated)} legenda(s) atualizada(s)")
        if self.problems:
            parts.append(f"{len(self.problems)} com problema")
        if not parts:
            parts.append("nada novo")
        return ", ".join(parts)


def import_pauta(database, client, posts: list[PautaPost], image_names: list[str],
                 fetch_image: Callable[[str], str], *, media_dir: str, tz: str,
                 user_id: int | None, schedule: bool, allowed_platforms: list[str],
                 unschedule: Callable, today: date | None = None) -> PautaReport:
    """Cria (ou atualiza a legenda de) um post por slide do pauteiro.

    `fetch_image(nome)` devolve o caminho local da arte — no Drive, baixa só
    as que vão ser usadas."""
    from plataforma import db as dbm
    from plataforma.posts import TEXT_FIELDS, add_media, copy_file_in, get_targets, is_locked, unschedule_native

    report = PautaReport()
    zone = ZoneInfo(tz)
    today = today or datetime.now(zone).date()
    if not posts:
        report.problems.append("Não encontrei nenhum slide com “Data de publicação: DD/MM” no pauteiro.")
        return report
    images, unknown = match_images(image_names)
    if unknown:
        report.notes.append("Arquivos ignorados (o nome não é uma data como 15.12.png): " + ", ".join(sorted(unknown)))
    used_keys = {p.key() for p in posts}
    orphans = sorted(k for k in images if k not in used_keys)
    if orphans:
        report.notes.append("Artes sem legenda no pauteiro: " + ", ".join(orphans))

    default_time = (client["default_time"] or "11:00").strip()
    dh, dm = (int(x) for x in (default_time.split(":") + ["0"])[:2])
    now_iso = dbm.iso(dbm.utcnow())

    for p in posts:
        label = f"{p.key()}"
        d = infer_date(p, today)
        if d is None or p.problems:
            report.problems.append(f"{label}: {'; '.join(p.problems) or 'data inválida'}")
            continue
        when = datetime(d.year, d.month, d.day, p.hour if p.hour is not None else dh,
                        p.minute if p.hour is not None else dm, tzinfo=zone)
        label = f"{when.strftime('%d/%m %H:%M')}"
        external_id = f"pauta-{d.isoformat()}"
        platforms = [x for x in p.platforms if x in allowed_platforms]
        missing_nets = [x for x in p.platforms if x not in allowed_platforms]

        with database.connect() as conn:
            existing = conn.execute(
                "SELECT * FROM posts WHERE client_id=? AND external_id=?", (client["id"], external_id)
            ).fetchone()
            if existing:
                # Já importado: só acompanha ajuste de legenda feito no pauteiro,
                # e só se ninguém editou o texto na plataforma.
                if (existing["text"] != p.caption and existing["imported_text"] is not None
                        and existing["text"] == existing["imported_text"]
                        and not is_locked(get_targets(conn, existing["id"]))):
                    try:
                        unschedule_native(conn, existing["id"], client, unschedule)
                    except Exception as exc:  # noqa: BLE001
                        report.problems.append(f"{label}: legenda mudou no pauteiro, mas {exc}")
                        continue
                    conn.execute(
                        "UPDATE posts SET text=?, imported_text=?, updated_at=? WHERE id=?",
                        (p.caption, p.caption, now_iso, existing["id"]),
                    )
                    conn.execute("UPDATE post_targets SET native_tried=0 WHERE post_id=? AND status='pending'",
                                 (existing["id"],))
                    report.updated.append(label)
                else:
                    report.skipped.append(label)
                continue

        if when < dbm.utcnow().astimezone(zone) - timedelta(minutes=5):
            report.skipped.append(f"{label} (data já passou)")
            continue
        if missing_nets:
            report.problems.append(f"{label}: o cliente não tem {', '.join(missing_nets)} conectado")
            if not platforms:
                continue
        files = images.get(p.key(), [])
        if not files and "instagram" in platforms:
            report.problems.append(f"{label}: falta a arte {p.key()}.png na pasta (Instagram precisa de imagem)")
            continue
        try:
            local_files = [fetch_image(name) for name in files]
        except Exception as exc:  # noqa: BLE001
            report.problems.append(f"{label}: não consegui baixar a arte ({exc})")
            continue

        with database.connect() as conn:
            values = {k: "" for k in TEXT_FIELDS}
            values["text"] = p.caption
            cur = conn.execute(
                f"""INSERT INTO posts (client_id, status, publish_at, {", ".join(TEXT_FIELDS)},
                    external_id, imported_text, created_by, created_at, updated_at)
                    VALUES (?, ?, ?, {", ".join("?" for _ in TEXT_FIELDS)}, ?, ?, ?, ?, ?)""",
                (client["id"], "scheduled" if schedule else "draft", dbm.iso(when),
                 *values.values(), external_id, p.caption, user_id, now_iso, now_iso),
            )
            post_id = cur.lastrowid
            for platform in platforms:
                conn.execute("INSERT INTO post_targets (post_id, platform, updated_at) VALUES (?,?,?)",
                             (post_id, platform, now_iso))
            add_media(conn, post_id, [copy_file_in(media_dir, post_id, f) for f in local_files])
        report.created.append(label + (f" · carrossel de {len(files)}" if len(files) > 1 else ""))
    return report

