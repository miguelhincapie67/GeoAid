"""Excel de prioridades para la entidad: viviendas, negocios, casos por llamar y las reglas que se usaron.

Es confidencial: tiene cédulas, teléfonos y datos sensibles. Nunca se publica ni se sube a git. No incluye la
pertenencia étnica ni nada del bloque "Obligaciones y finanzas" (ventas, deudas, NIT, registro, impuestos),
porque el bot promete que esos datos no se comparten con la alcaldía.
"""

from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from app import content
from app.db.models import AlertCode, Report
from app.priority import rules
from app.priority.rules import Assessment
from app.priority.store import is_business, who

BOGOTA = timezone(timedelta(hours=-5))  # Colombia no cambia de hora
NO_ANSWER = "Sin respuesta"

FONT = "Arial"
INK, MUTED, HEADER, FILL_IN = "1F2933", "5F6B76", "1F3A4D", "FFF8E1"
LEVEL_COLORS = {  # (fondo, letra)
    1: ("C62828", "FFFFFF"),
    2: ("EF6C00", INK),
    3: ("FBC02D", INK),
    4: ("90CAF9", INK),
    5: ("CFD8DC", INK),
}
LINE = Border(bottom=Side(style="thin", color="D5DBE1"))
HEADER_ROW = 4
MAX_HEIGHT = 409  # el alto máximo de una fila en Excel

# Alertas que le sirven a la entidad. Las del bloque de obligaciones (RUT, deudas...) quedan por fuera a propósito.
TO_REVIEW = {
    AlertCode.TELEFONO_VARIAS_CEDULAS: "El mismo teléfono reportó con otras cédulas",
    AlertCode.FOTO_REPETIDA: "Una foto es idéntica a la de otro reporte",
    AlertCode.NIT_DUPLICADO: "El mismo negocio parece reportado desde otro teléfono",
    AlertCode.SIN_DOCUMENTO: "No tiene documento",
    AlertCode.SIN_GPS: "No compartió su ubicación GPS",
    AlertCode.GPS_FUERA_DE_VIVIENDA: "El GPS no es del inmueble: confirmar la dirección",
}
GROUPS = {
    "NINOS": "menores de 14 años",
    "ADULTOS_MAYORES": "adultos mayores",
    "DISCAPACIDAD": "discapacidad",
    "EMBARAZO": "embarazo o lactancia",
    "VICTIMA_CONFLICTO": "víctimas del conflicto",
    "MIGRANTE": "migrantes",
    "JEFATURA_FEMENINA": "mujer cabeza de hogar",
    "ENFERMEDAD_CRONICA": "enfermedad crónica",
}
SIZES = {"MICRO": "Micro", "PEQUENA": "Pequeña", "MEDIANA": "Mediana", "GRANDE": "Grande"}
YES_NO = {"SI": "Sí", "NO": "No", "NO_SABE": "No sabe"}


@dataclass(frozen=True)
class Case:
    report: Report
    result: Assessment
    place: int | None  # None = por llamar
    repeated: tuple[str, ...]  # códigos de otros reportes del mismo tipo con la misma cédula


@dataclass(frozen=True)
class Column:
    title: str
    width: int
    value: Callable[[Case], Any]
    fill_in: bool = False  # la llena la entidad


def _titles(options: tuple) -> dict[str, str]:
    return {option[0]: option[1] for option in options}


def _label(labels: dict[str, str], answer: str | None) -> str:
    return NO_ANSWER if answer is None else labels.get(answer, answer)


def _yes_no(answer: bool | None) -> str:
    return NO_ANSWER if answer is None else "Sí" if answer else "No"


def _number(answer: int | None) -> int | str:
    return NO_ANSWER if answer is None else answer


def _groups(r: Report) -> str:
    if r.vulnerable_groups is None:
        return NO_ANSWER
    names = [GROUPS[g] for g in r.vulnerable_groups.split(",") if g in GROUPS]
    return ", ".join(names).capitalize() or "Ninguno"


def _phone(number: str) -> str:
    if len(number) == 12 and number.startswith("57"):
        return f"+57 {number[2:5]} {number[5:8]} {number[8:]}"
    return f"+{number}"


def _document(r: Report) -> str:
    return f"{r.citizen_document_type or content.DOC_CC} {r.citizen_document_id}" if r.citizen_document_id else "Sin documento"


def _gps(r: Report) -> str:
    if r.latitude is None or r.longitude is None or r.at_property is False:
        return ""
    return f"{r.latitude:.6f}, {r.longitude:.6f}"


def _submitted(r: Report) -> datetime | None:
    """Hora de Colombia, sin zona horaria: Excel no la admite. SQLite devuelve las fechas en UTC sin marcarlas."""
    if r.submitted_at is None:
        return None
    moment = r.submitted_at if r.submitted_at.tzinfo else r.submitted_at.replace(tzinfo=UTC)
    return moment.astimezone(BOGOTA).replace(tzinfo=None, microsecond=0)


def _only_income(r: Report) -> str:
    if r.business.employees_range in content.BIZ_ONLY_INCOME_NOT_ASKED:
        return "No aplica"
    return _label(YES_NO, r.business.only_income)


def _to_review(case: Case) -> str:
    found = [f"Misma cédula en {rules.join(case.repeated)}"] if case.repeated else []
    codes = {alert.code for alert in case.report.alerts}
    return ". ".join(found + [text for code, text in TO_REVIEW.items() if code in codes])


def _level(level: int) -> str:
    return f"{level} · {rules.LEVELS[level][0]}"


HEAD = [
    Column("Puesto", 8, lambda c: c.place),
    Column("Nivel", 17, lambda c: _level(c.result.level)),
    Column("Puntaje", 9, lambda c: c.result.score),
    Column("Código", 11, lambda c: c.report.confirmation_code),
]
REPORTER = Column("Quién reporta", 24, lambda c: c.report.citizen_name)
WHY = Column("Por qué quedó en este puesto", 90, lambda c: rules.explain(who(c.report), c.result, c.place))
CONTACT = [
    Column("Teléfono", 18, lambda c: _phone(c.report.user_phone)),
    Column("Documento", 18, lambda c: _document(c.report)),
    Column("Municipio", 20, lambda c: c.report.municipality),
    Column("Dirección o vereda", 30, lambda c: c.report.address_text),
    Column("GPS", 23, lambda c: _gps(c.report)),
    Column("Fecha del reporte", 17, lambda c: _submitted(c.report)),
]
DAMAGE = Column("Color de las fotos", 14, lambda c: c.report.damage_level or "Sin clasificar")
REVIEW = Column("Por revisar", 32, _to_review)
DECISION = [
    Column("Decisión de la entidad", 26, lambda c: None, fill_in=True),
    Column("Responsable y fecha", 22, lambda c: None, fill_in=True),
]
INSURANCE = _titles(content.HOME_INSURANCE_OPTIONS) | {content.HOME_INSURANCE_NOT_APPLICABLE: "No aplica"}

HOME_COLUMNS = [
    *HEAD, REPORTER, WHY, REVIEW, *DECISION, *CONTACT,
    Column("¿Pueden vivir en la casa?", 23, lambda c: _label(_titles(content.HABITABILITY_OPTIONS), c.report.habitability)),
    Column("Heridos", 11, lambda c: _yes_no(c.report.injured)),
    Column("Agua y luz", 14, lambda c: _label(_titles(content.SERVICES_OPTIONS), c.report.services)),
    Column("Lo que más necesita", 18, lambda c: _label(_titles(content.URGENT_NEED_OPTIONS), c.report.urgent_need)),
    Column("Perdió ingresos", 14, lambda c: _label(_titles(content.INCOME_LOST_OPTIONS), c.report.income_lost)),
    Column("Cuántos aportaban", 14, lambda c: _label(_titles(content.EARNERS_OPTIONS), c.report.earners)),
    Column("Estrato", 14, lambda c: _label(_titles(content.ESTRATO_OPTIONS), c.report.estrato)),
    Column("Sisbén", 16, lambda c: _label(_titles(content.SISBEN_OPTIONS), c.report.sisben)),
    Column("Personas en el hogar", 12, lambda c: _number(c.report.household_size)),
    Column("Grupos prioritarios", 30, lambda c: _groups(c.report)),
    Column("Condiciones de la Res. 897", 14, lambda c: len(c.result.official)),
    Column("Tenencia", 18, lambda c: _label(_titles(content.TENURE_OPTIONS), c.report.tenure)),
    Column("Seguro", 19, lambda c: _label(INSURANCE, c.report.insurance)),
    DAMAGE,
]  # fmt: skip
BUSINESS_COLUMNS = [
    *HEAD, Column("Negocio", 24, lambda c: c.report.business.name), WHY, REVIEW, *DECISION, REPORTER,
    Column("Relación con el negocio", 20, lambda c: _label(_titles(content.BIZ_ROLE_OPTIONS), c.report.business.reporter_role)),
    *CONTACT,
    Column("Tamaño", 12, lambda c: _label(SIZES, content.BIZ_SIZE_BY_EMPLOYEES.get(c.report.business.employees_range or ""))),
    Column("¿Puede funcionar?", 23, lambda c: _label(_titles(content.BIZ_OPERATING_OPTIONS), c.report.business.operating_status)),
    Column("Personas que no pueden trabajar", 14, lambda c: _number(c.report.business.jobs_at_risk)),
    Column("Único ingreso del hogar", 14, lambda c: _only_income(c.report)),
    Column("Daño del local", 23, lambda c: _label(_titles(content.BIZ_STRUCTURAL_DAMAGE_OPTIONS), c.report.business.structural_damage)),
    Column("Tiempo para funcionar normal", 18, lambda c: _label(_titles(content.BIZ_REOPENING_OPTIONS), c.report.business.reopening_estimate)),
    Column("Heridos", 11, lambda c: _yes_no(c.report.injured)),
    Column("Seguro", 11, lambda c: _label(YES_NO, c.report.business.insurance)),
    Column("Lo más urgente", 24, lambda c: _label(_titles(content.BIZ_NEED_OPTIONS), c.report.business.urgent_need)),
    DAMAGE,
]  # fmt: skip
CALL_COLUMNS = [
    Column("Nivel provisional", 17, lambda c: _level(c.result.level)),
    Column("Podría subir a", 17, lambda c: _level(c.result.worst)),
    Column("Código", 11, lambda c: c.report.confirmation_code),
    Column("Tipo", 11, lambda c: "Negocio" if is_business(c.report) else "Vivienda"),
    REPORTER, CONTACT[0],
    Column("Qué falta preguntar", 44, lambda c: _capital(rules.join(c.result.missing))),
    Column("Qué sabemos", 44, lambda c: _capital(c.result.cause)),
    Column("Qué respondió", 34, lambda c: None, fill_in=True),
    *DECISION, REVIEW, *CONTACT[2:4],
]  # fmt: skip


def build(results: list[tuple[Report, Assessment]], now: datetime) -> Workbook:
    """`results`: cada reporte con su evaluación. `now`: hora de Colombia que queda escrita en las hojas."""
    homes = _ranked([(r, a) for r, a in results if not is_business(r)])
    businesses = _ranked([(r, a) for r, a in results if is_business(r)])
    to_call = sorted(
        (c for c in homes + businesses if c.place is None), key=lambda c: rules.call_order(c.result, _submitted(c.report))
    )
    homes, businesses = ([c for c in cases if c.place is not None] for cases in (homes, businesses))

    workbook = Workbook()
    workbook.properties.creator = "GeoAid"
    stamp = f"Generado el {now:%d/%m/%Y a las %H:%M}. Confidencial: tiene cédulas, teléfonos y datos sensibles. "
    decides = "GeoAid sugiere el orden; la entidad decide."
    sheet = workbook.active
    sheet.title = "Viviendas"
    _table(sheet, "Viviendas por orden de prioridad", stamp + decides, HOME_COLUMNS, homes, frozen=5)
    _table(
        workbook.create_sheet("Negocios"), "Negocios por orden de prioridad",
        stamp + "Conviene filtrar por tamaño: cada tamaño recibe una ayuda distinta.", BUSINESS_COLUMNS, businesses, frozen=5,
    )  # fmt: skip
    _table(
        workbook.create_sheet("Por llamar"), "Casos por llamar",
        stamp + "Falta una respuesta que podría subirlos de nivel: no tienen puesto hasta que alguien los llame.",
        CALL_COLUMNS, to_call, frozen=5,
    )  # fmt: skip
    _rules_sheet(workbook.create_sheet("Reglas"), homes, businesses, to_call)
    return workbook


def _ranked(results: list[tuple[Report, Assessment]]) -> list[Case]:
    """La fila en orden, con el puesto de cada caso. Los que hay que llamar no tienen puesto."""
    by_document = defaultdict(list)
    for report, _ in results:
        if report.citizen_document_id:
            by_document[report.citizen_document_id].append(report.confirmation_code)
    cases, place = [], 0
    for report, result in sorted(results, key=lambda x: rules.queue_order(x[1], _submitted(x[0]))):
        place += not result.must_call
        same = by_document.get(report.citizen_document_id, [])
        repeated = tuple(code for code in same if code != report.confirmation_code)
        cases.append(Case(report, result, None if result.must_call else place, repeated))
    return cases


# --------------------------------------------------------------------------- formato


def _capital(text: str) -> str:
    return text[:1].upper() + text[1:]


def _put(sheet, row: int, column: int, value: Any, bold: bool = False, color: str = INK, fill: str | None = None):
    cell = sheet.cell(row, column)
    if isinstance(value, str):
        cell.value = ILLEGAL_CHARACTERS_RE.sub("", value)
        cell.data_type = "s"  # lo que escribió un ciudadano nunca se vuelve fórmula ("=HYPERLINK(...)")
    else:
        cell.value = value
    if isinstance(value, datetime):
        cell.number_format = "dd/mm/yyyy hh:mm"
    cell.font = Font(name=FONT, size=10, bold=bold, color=color)
    cell.alignment = Alignment(wrap_text=True, vertical="top", horizontal="left", indent=1)
    cell.border = LINE
    if fill:
        cell.fill = PatternFill("solid", fgColor=fill)
    return cell


def _title(sheet, row: int, text: str, size: int) -> None:
    sheet.cell(row, 1, text).font = Font(name=FONT, size=size, bold=True, color=INK)


def _header(sheet, row: int, titles: list[str], height: int = 32) -> None:
    for number, title in enumerate(titles, start=1):
        _put(sheet, row, number, title, bold=True, color="FFFFFF", fill=HEADER).alignment = Alignment(
            wrap_text=True, vertical="center", horizontal="left", indent=1
        )
    sheet.row_dimensions[row].height = height


def _start(sheet, title: str, note: str, widths: list[int]) -> None:
    _title(sheet, 1, title, 14)
    sheet.cell(2, 1, note).font = Font(name=FONT, size=10, color=MUTED)
    sheet.sheet_view.showGridLines = False
    for number, width in enumerate(widths, start=1):
        sheet.column_dimensions[get_column_letter(number)].width = width + 2
    sheet.page_setup.orientation = "landscape"
    sheet.page_setup.fitToHeight = 0
    sheet.sheet_properties.pageSetUpPr.fitToPage = True


def _fit(sheet, row: int, texts: list[tuple[Any, int]]) -> None:
    """Alto de la fila según el texto que más renglones ocupa: (texto, ancho de su columna)."""
    lines = max(sum(len(part) // width + 1 for part in str(text or "").split("\n")) for text, width in texts)
    sheet.row_dimensions[row].height = min(13 * lines + 8, MAX_HEIGHT)


def _table(sheet, title: str, note: str, columns: list[Column], cases: list[Case], frozen: int) -> None:
    _start(sheet, title, note, [column.width for column in columns])
    _header(sheet, HEADER_ROW, [column.title for column in columns])
    for row, case in enumerate(cases, start=HEADER_ROW + 1):
        values = [column.value(case) for column in columns]
        for number, (column, value) in enumerate(zip(columns, values), start=1):
            if column.title in ("Nivel", "Nivel provisional"):
                fill, color = LEVEL_COLORS[case.result.level]
                _put(sheet, row, number, value, bold=True, color=color, fill=fill)
            else:
                _put(sheet, row, number, value, fill=FILL_IN if column.fill_in else None)
        _fit(sheet, row, [(value, column.width) for column, value in zip(columns, values)])
    if not cases:
        _put(sheet, HEADER_ROW + 1, 1, "No hay casos").alignment = Alignment(horizontal="left", indent=1)
    sheet.freeze_panes = sheet.cell(HEADER_ROW + 1, frozen + 1)
    sheet.auto_filter.ref = f"A{HEADER_ROW}:{get_column_letter(len(columns))}{HEADER_ROW + max(len(cases), 1)}"


PRINCIPLES = (
    "El Sisbén y el estrato nunca cambian el nivel; solo ordenan dentro de él (Ley 1523 de 2012, art. 3).",
    (
        f"Un hogar que cumple {rules.RAISE_WITH} o más condiciones de la Resolución 897 de 2026 de MinVivienda sube un nivel, "
        f"como máximo hasta {rules.LEVELS[rules.RAISE_UP_TO][0]}. Falta confirmar las condiciones con el texto oficial."
    ),
    "En Inmediata va primero el peligro, en el orden en que aparecen las reglas de ese nivel. Después cuenta el puntaje.",
    "Las fotos pueden subir la prioridad, nunca bajarla, mientras no se mida la precisión del semáforo.",
    "Si falta una respuesta que podría subir el nivel, el caso pasa a la hoja Por llamar.",
    "Los grupos prioritarios son datos sensibles y opcionales: saltar esa pregunta no saca a nadie de la fila.",
    "En los hogares, el seguro no cambia la prioridad: avisa que primero hay un reclamo por hacer. En los negocios, no tenerlo suma.",
    "Si dos casos empatan, va primero quien reportó antes.",
)


def _rules_sheet(sheet, homes: list[Case], businesses: list[Case], to_call: list[Case]) -> None:
    widths = [24, 18, 70, 70, 11, 11]
    note = (
        f"Reglas, versión {rules.RULES_VERSION}. Es una propuesta: la entidad debe aprobar los niveles y los puntos. "
        "Se leen de arriba hacia abajo y decide la primera que se cumple."
    )
    _start(sheet, "Cómo se decide el orden", note, widths)
    _header(sheet, HEADER_ROW, ["Nivel", "Plazo", "Un hogar cae aquí si…", "Un negocio cae aquí si…", "Viviendas", "Negocios"], 24)
    row = HEADER_ROW
    for level, (name, term) in rules.LEVELS.items():
        row += 1
        fill, color = LEVEL_COLORS[level]
        causes = ["\n".join(f"• {_capital(cause)}" for n, cause, _ in table if n == level) for table in (rules.HOME_RULES, rules.BUSINESS_RULES)]
        _put(sheet, row, 1, _level(level), bold=True, color=color, fill=fill)
        _put(sheet, row, 2, _capital(term))
        for column, text in enumerate(causes, start=3):
            _put(sheet, row, column, text)
        for column, cases in enumerate((homes, businesses), start=5):
            _put(sheet, row, column, sum(case.result.level == level for case in cases))
        _fit(sheet, row, [(text, 70) for text in causes])
    calls = [sum(is_business(case.report) is wanted for case in to_call) for wanted in (False, True)]
    for name, counts in (("Por llamar", calls), ("Total", [len(homes) + calls[0], len(businesses) + calls[1]])):
        row += 1
        for column, value in enumerate([name, "", "", "", *counts], start=1):
            _put(sheet, row, column, value, bold=name == "Total")

    for title, criteria in (
        ("Puntaje de los hogares (ordena dentro del nivel)", rules.HOME_CRITERIA),
        ("Puntaje de los negocios (ordena dentro del nivel)", rules.BUSINESS_CRITERIA),
    ):
        row += 2
        _title(sheet, row, title, 12)
        row += 1
        _header(sheet, row, ["Qué suma", "Puntos máximos", "Detalle"], 24)
        for name, maximum, detail in (*criteria, ("Total", sum(c[1] for c in criteria), "")):
            row += 1
            for column, value in enumerate((name, maximum, detail), start=1):
                _put(sheet, row, column, value, bold=name == "Total")
            _fit(sheet, row, [(name, 24), (detail, 70)])

    row += 2
    _title(sheet, row, "Reglas que no se rompen", 12)
    for text in PRINCIPLES:
        row += 1
        sheet.merge_cells(start_row=row, start_column=1, end_row=row, end_column=4)
        _put(sheet, row, 1, f"• {text}").border = Border()
        _fit(sheet, row, [(text, 180)])
