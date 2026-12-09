"""Excel in the QA team's format, and scoring a run against an official test-case sheet.

* ``export_workbook``: the run's cases as "Test Scenarios | Screen Name | Priority" (the layout of the team's
  own sheets), grouped by screen, followed by AutoTest's extra columns.
* ``read_sheet`` / ``score``: read an official sheet (.xlsx) and match each of its scenarios to AutoTest's
  cases by wording. The sheet is the answer key: it is never fed into generation, it is processed in memory,
  never stored and never sent to Gemini. Matches are by shared words, so each one is a *likely* match that a
  person confirms; the report says so.

Only the standard library is used (an .xlsx file is a zip of XML parts).
"""

from __future__ import annotations

import io
import re
import zipfile
from dataclasses import dataclass, field
from xml.etree import ElementTree
from xml.sax.saxutils import escape

MAX_SHEET_BYTES = 5 * 1024 * 1024
MAX_PART_BYTES = 30 * 1024 * 1024  # an unpacked XML part (zip-bomb guard)
MAX_ROWS = 5000
MATCH_THRESHOLD = 0.5
_NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
_REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


class SheetError(ValueError):
    pass


# ---- writing --------------------------------------------------------------------------------------------
def _col(n: int) -> str:
    name = ""
    while n:
        n, r = divmod(n - 1, 26)
        name = chr(65 + r) + name
    return name


def _cell_text(value) -> str:
    text = "" if value is None else str(value)
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text)[:32000]  # characters XML 1.0 forbids


def _sheet_xml(rows: list[list], widths: list[int]) -> str:
    out = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
           f'<worksheet xmlns="{_NS["m"]}"><sheetViews><sheetView workbookViewId="0">'
           '<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews><cols>']
    out += [f'<col min="{i}" max="{i}" width="{w}" customWidth="1"/>' for i, w in enumerate(widths, 1)]
    out.append("</cols><sheetData>")
    for r, row in enumerate(rows, 1):
        cells = []
        for c, value in enumerate(row, 1):
            text = _cell_text(value)
            if text == "":
                continue
            style = ' s="1"' if r == 1 else ' s="2"'
            cells.append(f'<c r="{_col(c)}{r}" t="inlineStr"{style}><is><t xml:space="preserve">{escape(text)}</t></is></c>')
        out.append(f'<row r="{r}">{"".join(cells)}</row>')
    out.append("</sheetData></worksheet>")
    return "".join(out)


def write_xlsx(sheets: list[tuple[str, list[list], list[int]]]) -> bytes:
    """sheets: (name, rows with the header first, column widths)."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                   '<Default Extension="xml" ContentType="application/xml"/>'
                   '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
                   '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
                   + "".join(f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
                             for i in range(1, len(sheets) + 1)) + "</Types>")
        z.writestr("_rels/.rels",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
                   "</Relationships>")
        z.writestr("xl/workbook.xml",
                   f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><workbook xmlns="{_NS["m"]}" '
                   f'xmlns:r="{_REL_NS}"><sheets>'
                   + "".join(f'<sheet name="{escape(name[:31])}" sheetId="{i}" r:id="rId{i}"/>'
                             for i, (name, _, _) in enumerate(sheets, 1)) + "</sheets></workbook>")
        z.writestr("xl/_rels/workbook.xml.rels",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   + "".join(f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i}.xml"/>'
                             for i in range(1, len(sheets) + 1))
                   + f'<Relationship Id="rId{len(sheets) + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
                   "</Relationships>")
        z.writestr("xl/styles.xml",
                   f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><styleSheet xmlns="{_NS["m"]}">'
                   '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font>'
                   '<font><b/><sz val="11"/><name val="Calibri"/></font></fonts>'
                   '<fills count="3"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill>'
                   '<fill><patternFill patternType="solid"><fgColor rgb="FFDDEBF7"/></patternFill></fill></fills>'
                   '<borders count="1"><border/></borders><cellStyleXfs count="1"><xf/></cellStyleXfs>'
                   '<cellXfs count="3"><xf/><xf fontId="1" fillId="2" applyFont="1" applyFill="1"/>'
                   '<xf applyAlignment="1"><alignment wrapText="1" vertical="top"/></xf></cellXfs>'
                   '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>')
        for i, (_, rows, widths) in enumerate(sheets, 1):
            z.writestr(f"xl/worksheets/sheet{i}.xml", _sheet_xml(rows, widths))
    return buf.getvalue()


def export_workbook(cases, results=None) -> bytes:
    """The run's cases in the team's layout: scenario, screen name (on the first row of each screen's group,
    as in the team's sheets), priority (P = mandatory); then AutoTest's own columns."""
    outcome = {r.test_case_id: r for r in (results or [])}
    header = ["Test Scenarios", "Screen Name", "Priority", "Category", "Steps", "Expected result",
              "Evidence (what AutoTest saw)", "Review", "Result", "Automation", "AutoTest ID"]
    rows: list[list] = [header]
    groups: dict[str, list] = {}
    for c in cases:
        groups.setdefault(c.functionality or "General", []).append(c)
    for screen, items in groups.items():
        for i, c in enumerate(sorted(items, key=lambda x: (x.priority != "P", x.id))):
            r = outcome.get(c.id)
            rows.append([c.title, screen if i == 0 else "", c.priority or "", c.category,
                         "\n".join(_step_text(s) for s in c.steps), c.expected_result, c.evidence,
                         getattr(c.status, "value", c.status), r.outcome if r else "",
                         f"Manual: {c.manual_reason}" if c.automation == "manual" else "Automated", c.id])
    return write_xlsx([("Test cases", rows, [60, 22, 9, 16, 50, 45, 50, 11, 11, 40, 11])])


def _step_text(step) -> str:
    parts = [step.action.replace("_", " ")]
    if step.element_id:
        parts.append(step.element_id)
    if step.screen_id:
        parts.append(step.screen_id)
    if step.value:
        parts.append(repr(step.value))
    if getattr(step, "other", None):
        parts.append(f"before {step.other!r}")
    return " ".join(parts)


# ---- reading --------------------------------------------------------------------------------------------
def _part(z: zipfile.ZipFile, name: str) -> bytes:
    info = z.getinfo(name)
    if info.file_size > MAX_PART_BYTES:
        raise SheetError("The workbook is too large to read.")
    return z.read(name)


def read_sheet(data: bytes) -> list[list[str]]:
    """Rows of the first worksheet as text (empty cells as "")."""
    if len(data) > MAX_SHEET_BYTES:
        raise SheetError("The file is larger than 5 MB.")
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
        names = set(z.namelist())
        shared: list[str] = []
        if "xl/sharedStrings.xml" in names:
            root = ElementTree.fromstring(_part(z, "xl/sharedStrings.xml"))
            shared = ["".join(t.text or "" for t in si.iter(f"{{{_NS['m']}}}t")) for si in root.findall("m:si", _NS)]
        wb = ElementTree.fromstring(_part(z, "xl/workbook.xml"))
        first = wb.find("m:sheets/m:sheet", _NS)
        target = "xl/worksheets/sheet1.xml"
        if first is not None and "xl/_rels/workbook.xml.rels" in names:
            rid = first.get(f"{{{_REL_NS}}}id")
            rels = ElementTree.fromstring(_part(z, "xl/_rels/workbook.xml.rels"))
            for rel in rels:
                if rel.get("Id") == rid:
                    t = rel.get("Target", "").lstrip("/")
                    target = t if t.startswith("xl/") else "xl/" + t
        ws = ElementTree.fromstring(_part(z, target))
    except (zipfile.BadZipFile, KeyError, ElementTree.ParseError) as exc:
        raise SheetError("This is not a readable .xlsx workbook.") from exc
    rows: list[list[str]] = []
    for row in ws.iter(f"{{{_NS['m']}}}row"):
        cells: dict[int, str] = {}
        for c in row.findall("m:c", _NS):
            ref = re.match(r"([A-Z]+)", c.get("r", "A"))
            col = 0
            for ch in ref.group(1) if ref else "A":
                col = col * 26 + ord(ch) - 64
            kind = c.get("t")
            if kind == "s":
                v = c.find("m:v", _NS)
                idx = int(v.text) if v is not None and (v.text or "").isdigit() else -1
                text = shared[idx] if 0 <= idx < len(shared) else ""
            elif kind == "inlineStr":
                text = "".join(t.text or "" for t in c.iter(f"{{{_NS['m']}}}t"))
            else:
                v = c.find("m:v", _NS)
                text = v.text if v is not None and v.text else ""
            cells[col] = text.strip()
        if cells:
            rows.append([cells.get(i, "") for i in range(1, max(cells) + 1)])
        if len(rows) > MAX_ROWS:
            raise SheetError(f"The sheet has more than {MAX_ROWS} rows.")
    return rows


@dataclass
class Scenario:
    row: int
    text: str
    screen: str
    priority: str


def scenarios(rows: list[list[str]]) -> list[Scenario]:
    """Scenarios from a sheet laid out like the team's: a header row naming the scenario column (and
    optionally screen and priority); rows without a screen name belong to the screen above."""
    head_at, cols = 0, {"text": 0, "screen": None, "priority": None}
    for i, row in enumerate(rows[:10]):
        low = [c.casefold() for c in row]
        hit = next((j for j, c in enumerate(low) if "scenario" in c or "test case" in c), None)
        if hit is not None:
            head_at, cols["text"] = i, hit
            cols["screen"] = next((j for j, c in enumerate(low) if "screen" in c or "module" in c), None)
            cols["priority"] = next((j for j, c in enumerate(low) if "priority" in c), None)
            break
    out, screen = [], ""
    for n, row in enumerate(rows[head_at + 1:], head_at + 2):
        get = lambda key: row[cols[key]].strip() if cols[key] is not None and cols[key] < len(row) else ""
        text = get("text")
        if get("screen"):
            screen = get("screen")
        if text:
            out.append(Scenario(n, text, screen, get("priority")))
    return out


# ---- scoring --------------------------------------------------------------------------------------------
_STOP = set("a an the of to in on for and or with without by from is are be as at into this that it its "
            "check verify verifying testing test tests scenario case functionality should when then click "
            "clicking user page screen field button".split())
# Words every QA sheet and every AutoTest title use: shared alone, they say nothing about the feature.
_GENERIC = set("valid invalid detail details input add name show shows open opens display accept accepted reject "
               "rejected require required enter entering correct incorrect proper new option options one all each every "
               "functionality feature".split())
_ROMAN = re.compile(r"^\(?[ivxlc]+\)$")


def _stem(w: str) -> str:
    for suffix in ("ing", "ed", "es", "s"):
        if len(w) > len(suffix) + 3 and w.endswith(suffix):
            return w[: -len(suffix)]
    return w


def words(text: str) -> set[str]:
    out = set()
    for raw in re.findall(r"[a-z0-9]+|\(?[ivx]+\)", text.casefold()):
        if _ROMAN.match(raw) or raw in _STOP or len(raw) < 2 or raw.isdigit():
            continue
        out.add(_stem(raw))
    return out


def similarity(a: set[str], b: set[str]) -> float:
    """Share of the scenario's words found in the case (the scenario is the reference)."""
    return len(a & b) / len(a) if a else 0.0


@dataclass
class Score:
    total: int
    matched: list[tuple[Scenario, object, float]] = field(default_factory=list)
    missed: list[Scenario] = field(default_factory=list)
    extra: list[object] = field(default_factory=list)

    def summary(self) -> dict:
        p_total = sum(1 for s in self.matched + [(m, None, 0) for m in self.missed] if s[0].priority == "P")
        p_matched = sum(1 for s, _, _ in self.matched if s.priority == "P")
        manual = sum(1 for _, c, _ in self.matched if getattr(c, "automation", "automated") == "manual")
        return {"scenarios": self.total, "likely_matched": len(self.matched), "missed": len(self.missed),
                "likely_matched_automated": len(self.matched) - manual, "likely_matched_manual": manual,
                "autotest_extra": len(self.extra),
                "coverage_pct": round(100 * len(self.matched) / self.total, 1) if self.total else 0.0,
                "mandatory_scenarios": p_total, "mandatory_likely_matched": p_matched,
                "threshold": MATCH_THRESHOLD,
                "note": "Matched by shared words: each match is likely, not certain. Confirm by hand."}


def score(cases, sheet: list[Scenario]) -> Score:
    """Match scenarios to cases one-to-one where possible: the strongest pairs first, each case used once;
    a scenario left without an unused case may share the best case that clears the threshold."""
    case_words = [(c, words(f"{c.title} {c.functionality} {c.expected_result}")) for c in cases]
    title_words = {c.id: words(c.title) for c in cases}
    result = Score(total=len(sheet))
    pairs = []
    wants = [words(f"{sc.text} {sc.screen}") for sc in sheet]
    generic = _GENERIC | {_stem(w) for w in _GENERIC}
    for i, want in enumerate(wants):
        feature = want - generic  # what the scenario is about (login, license, filter...)
        need = min(2, len(feature))
        if not need:
            continue  # only generic words: nothing to match on
        for c, cw in case_words:
            sim = similarity(want, cw)
            if sim >= MATCH_THRESHOLD and len(feature & cw) >= need:
                exact = similarity(title_words[c.id], words(sheet[i].text))  # tie-break: same wording
                pairs.append((sim, exact, i, c))
    pairs.sort(key=lambda p: (-p[0], -p[1], p[2], p[3].id))
    chosen: dict[int, tuple[object, float]] = {}
    used: set[str] = set()
    for sim, _, i, c in pairs:  # one-to-one first
        if i not in chosen and c.id not in used:
            chosen[i] = (c, sim)
            used.add(c.id)
    for sim, _, i, c in pairs:  # then let leftovers share their best case
        if i not in chosen:
            chosen[i] = (c, sim)
    for i, sc in enumerate(sheet):
        if i in chosen:
            c, sim = chosen[i]
            result.matched.append((sc, c, round(sim, 2)))
        else:
            result.missed.append(sc)
    matched_ids = {c.id for c, _ in chosen.values()}
    result.extra = [c for c, _ in case_words if c.id not in matched_ids]
    return result


def score_workbook(result: Score) -> bytes:
    s = result.summary()
    summary_rows = [["Measure", "Value"],
                    ["Scenarios in the official sheet", s["scenarios"]],
                    ["Likely found by AutoTest", f'{s["likely_matched"]} ({s["coverage_pct"]}%)'],
                    ["  of which automated (AutoTest can run them)", s["likely_matched_automated"]],
                    ["  of which manual only (listed, never run by AutoTest)", s["likely_matched_manual"]],
                    ["Not found", s["missed"]],
                    ["Mandatory (P) scenarios likely found", f'{s["mandatory_likely_matched"]} of {s["mandatory_scenarios"]}'],
                    ["AutoTest cases not in the sheet", s["autotest_extra"]],
                    ["How matching works", "A scenario counts as found when at least half of its words, including two of its "
                                           "feature words (all of them if it has fewer; 'valid', 'add', 'name' and the "
                                           "like do not count), appear in one AutoTest case. Each match is likely, not "
                                           "certain: confirm by hand."]]
    matched = [["Row", "Official scenario", "Screen Name", "Priority", "AutoTest case", "AutoTest ID", "Word overlap",
                "Automation"]]
    matched += [[sc.row, sc.text, sc.screen, sc.priority, c.title, c.id, sim,
                 "Manual" if getattr(c, "automation", "automated") == "manual" else "Automated"]
                for sc, c, sim in result.matched]
    missed = [["Row", "Official scenario", "Screen Name", "Priority"]]
    missed += [[sc.row, sc.text, sc.screen, sc.priority] for sc in result.missed]
    extra = [["AutoTest ID", "AutoTest case", "Screen Name", "Category"]]
    extra += [[c.id, c.title, c.functionality, c.category] for c in result.extra]
    return write_xlsx([("Summary", summary_rows, [40, 90]), ("Likely found", matched, [7, 60, 20, 9, 60, 11, 12, 11]),
                       ("Not found", missed, [7, 80, 20, 9]), ("Extra in AutoTest", extra, [11, 70, 22, 16])])
