"""Matriz de priorización: en qué nivel queda cada reporte, en qué orden y por qué. Son reglas fijas, no IA.

PROPUESTA: los niveles y los puntos los tiene que aprobar la entidad que reparte las ayudas. GeoAid solo
sugiere el orden y una persona decide. Si cambia una regla o un puntaje, hay que subir RULES_VERSION.

1. El NIVEL (1 a 5) sale de lo que le pasó al hogar o al negocio: qué ocurre si la ayuda no llega.
2. El PUNTAJE (0 a 100) ordena dentro del nivel. El Sisbén y el estrato cuentan aquí y nunca cambian el nivel
   (Ley 1523 de 2012, art. 3: misma ayuda y mismo trato en la ayuda humanitaria).
3. Un hogar que cumple 3 o más condiciones de la Resolución 897 de 2026 de MinVivienda sube un nivel.
   Las condiciones se tomaron de la prensa: falta confirmarlas con el texto oficial.
4. En "Inmediata" va primero el peligro (heridos, quien sigue dentro, intemperie) y después el puntaje.
5. Si falta una respuesta que podría subir el nivel, el caso no recibe puesto: pasa a "Por llamar". La
   excepción son los grupos prioritarios. Son datos sensibles y opcionales (Ley 1581 de 2012), así que
   saltarlos no saca a nadie de la fila: solo queda anotado que falta confirmarlos.
6. La foto solo puede subir la prioridad. Mientras no se mida la precisión del semáforo, no la baja.
"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

from app import content
from app.db.models import DamageLevel

RULES_VERSION = "1"

LEVELS = {
    1: ("Inmediata", "0 a 72 horas"),
    2: ("Mínimo vital", "hasta 15 días"),
    3: ("Corto plazo", "hasta 3 meses"),
    4: ("Mediano plazo", "de 3 a 12 meses"),
    5: ("Largo plazo", "más de 12 meses"),
}
RAISE_WITH = 3  # condiciones de la Resolución 897 que suben un nivel
RAISE_UP_TO = 2  # a "Inmediata" solo se llega por peligro o pérdida total, no por condiciones

# --------------------------------------------------------------------------- puntos de los hogares (suman 100)

CARE_POINTS = {  # personas a cargo
    "NINOS": (10, "menores de 14 años"),
    "ADULTOS_MAYORES": (10, "adultos mayores"),
    "DISCAPACIDAD": (10, "personas con discapacidad"),
    "EMBARAZO": (8, "una mujer embarazada o lactante"),
    "ENFERMEDAD_CRONICA": (6, "personas con enfermedad crónica"),
}
CARE_MAX = 30
INCOME_POINTS = {"TOTAL": (15, "perdió todos sus ingresos"), "PARCIAL": (7, "perdió parte de sus ingresos")}
SINGLE_EARNER = 10
FEMALE_HEAD = 10
SISBEN_POINTS = {"A": 15, "B": 11, "C": 5, "D": 0}
ESTRATO_POINTS = {"1": 15, "2": 10, "3": 5, "4": 0, "5": 0, "6": 0, "RURAL": 10}  # solo si no hay Sisbén
SIZE_POINTS = ((7, 10), (4, 6))  # (desde cuántas personas, puntos)
RURAL = 5
PROTECTED = 5  # víctimas del conflicto o personas migrantes, una sola vez

OFFICIAL = {  # condiciones de la Resolución 897 que pregunta el bot
    "NINOS": "menores de 14 años",
    "ADULTOS_MAYORES": "mayores de 60 años",
    "DISCAPACIDAD": "personas con discapacidad",
    "JEFATURA_FEMENINA": "mujer cabeza de hogar",
    "VICTIMA_CONFLICTO": "víctimas del conflicto armado",
}
BASIC_NEEDS = {
    "ALBERGUE": "un lugar donde dormir",
    "ALIMENTOS": "alimentos",
    "AGUA": "agua potable",
    "MEDICAMENTOS": "medicamentos",
}
NO_WATER = ("SOLO_LUZ", "NINGUNO")
ONE_INCOME = (content.EARNERS_ONE, content.EARNERS_NONE)

# --------------------------------------------------------------------------- puntos de los negocios (suman 100)
# No usan nada del bloque "Obligaciones y finanzas" (ventas, deudas, registro, impuestos): el bot promete que
# esos datos no se comparten con la alcaldía.

JOBS_POINTS = ((51, 50), (11, 42), (6, 30), (2, 20), (1, 10))  # (desde cuántas personas sin trabajar, puntos)
ONLY_INCOME = 20
INSURANCE_POINTS = {"NO": (10, "no tiene seguro"), "NO_SABE": (5, "no sabe si tiene seguro")}
PREMISES_POINTS = {
    "COLAPSO": (10, "el local colapsó"),
    "GRAVE": (7, "daño grave en el local"),
    "MENOR": (2, "daños menores en el local"),
}
CLOSED_FOREVER = "CERRADO_DEFINITIVO"
REOPENING_POINTS = {
    CLOSED_FOREVER: (5, "no podrá volver a abrir"),
    "MAS_3_MESES": (5, "tardará más de 3 meses en funcionar normal"),
    "1_3_MESES": (3, "tardará de 1 a 3 meses en funcionar normal"),
}
LEADERSHIP = 5

MANY_JOBS = 11  # desde pequeña empresa
MAX_JOBS = {"1": 1, "2_5": 5, "6_10": 10}  # tope según cuántos trabajan; en las demás, MANY_JOBS

# --------------------------------------------------------------------------- respuestas


@dataclass(frozen=True)
class Home:
    """Respuestas de un hogar, con los ids de app/content.py. None = no respondió: nunca se lee como "no"."""

    habitability: str | None = None
    injured: bool | None = None
    services: str | None = None
    urgent_need: str | None = None
    income_lost: str | None = None
    earners: str | None = None
    zone: str | None = None
    estrato: str | None = None
    sisben: str | None = None
    household_size: int | None = None
    groups: tuple[str, ...] | None = None  # () = respondió que ninguno
    insurance: str | None = None
    damage_level: str | None = None

    @property
    def displaced(self) -> bool:
        return (self.habitability or "").startswith(content.DISPLACED_PREFIX)

    @property
    def still_there(self) -> bool:
        return self.habitability in content.STILL_LIVING_THERE

    @property
    def lost_all_income(self) -> bool:
        return self.income_lost == "TOTAL"

    @property
    def cares_for_someone(self) -> bool:
        return any(group in CARE_POINTS for group in self.groups or ())

    @property
    def lacks_basics(self) -> bool:
        lost_something = self.displaced or self.services in NO_WATER or self.income_lost in INCOME_POINTS
        return self.urgent_need in BASIC_NEEDS and lost_something


@dataclass(frozen=True)
class Business:
    """Respuestas de un negocio. None = no respondió."""

    operating: str | None = None
    structural_damage: str | None = None
    injured: bool | None = None
    employees: str | None = None
    jobs_stopped: int | None = None
    only_income: bool | None = None  # único ingreso del hogar del dueño
    insurance: str | None = None
    reopening: str | None = None
    leadership: tuple[str, ...] | None = None
    damage_level: str | None = None

    @property
    def closed(self) -> bool:
        return (self.operating or "").startswith(content.BIZ_CLOSED_PREFIX)

    @property
    def working(self) -> bool:
        return self.operating in ("NORMAL", "PARCIAL")

    @property
    def severe_damage(self) -> bool:
        return self.structural_damage in content.BIZ_SEVERE_DAMAGE or self.damage_level == DamageLevel.ROJO

    @property
    def many_jobs(self) -> bool:
        return (self.jobs_stopped or 0) >= MANY_JOBS


# --------------------------------------------------------------------------- matriz de niveles
#
# Cada fila es (nivel, causa, condición). Se leen de arriba hacia abajo y decide la primera que se cumple.
# En "Inmediata", el orden de las filas también es el orden del peligro. La causa completa la frase
# "El hogar de Marta queda en el nivel 1 porque ..." y sale igual en la hoja "Reglas" del Excel.

Rule = tuple[int, str, Callable[[Any], bool]]

HOME_RULES: tuple[Rule, ...] = (
    (1, "hay personas heridas o que necesitan atención médica", lambda h: h.injured is True),
    (1, "las fotos del daño salieron en ROJO y siguen viviendo allí", lambda h: h.damage_level == DamageLevel.ROJO and h.still_there),
    (1, "está durmiendo a la intemperie", lambda h: h.habitability == "NO_INTEMPERIE"),
    (1, "perdió la vivienda y su único ingreso, y tiene personas a cargo",
        lambda h: h.displaced and h.lost_all_income and h.earners in ONE_INCOME and h.cares_for_someone),
    (2, "perdió la vivienda y todos sus ingresos", lambda h: h.displaced and h.lost_all_income),
    (2, "está en un albergue", lambda h: h.habitability == "NO_ALBERGUE"),
    (2, "perdió todos sus ingresos y tiene personas a cargo", lambda h: h.lost_all_income and h.cares_for_someone),
    (2, "le falta algo básico (dónde dormir, alimentos, agua o medicamentos) y además perdió la casa, el agua o ingresos",
        lambda h: h.lacks_basics),
    (3, "no puede vivir en su casa, pero tiene dónde quedarse", lambda h: h.displaced),
    (3, "las fotos del daño salieron en ROJO", lambda h: h.damage_level == DamageLevel.ROJO),
    (3, "perdió todos sus ingresos", lambda h: h.lost_all_income),
    (3, "no sabemos cómo quedó la vivienda", lambda h: h.habitability is None),
    (4, "la vivienda tiene daños que hay que reparar para que sea segura",
        lambda h: h.habitability == "HABITABLE_RIESGO" or h.damage_level == DamageLevel.AMARILLO),
    (4, "perdió parte de sus ingresos", lambda h: h.income_lost == "PARCIAL"),
    (5, "sigue en su vivienda y no reporta daños graves", lambda h: True),
)  # fmt: skip

BUSINESS_RULES: tuple[Rule, ...] = (
    (1, "hay personas heridas o que necesitan atención médica", lambda b: b.injured is True),
    (1, "hay gente trabajando en un local con daño grave", lambda b: b.working and b.severe_damage),
    (2, f"está cerrado y {MANY_JOBS} o más personas se quedaron sin trabajar", lambda b: b.closed and b.many_jobs),
    (2, "está cerrado y era el único ingreso del hogar de su dueño", lambda b: b.closed and b.only_income is True),
    (2, "cerró definitivamente y no tiene un seguro confirmado", lambda b: b.operating == CLOSED_FOREVER and b.insurance != "SI"),
    (3, "está cerrado", lambda b: b.closed),
    (3, f"funciona a medias y {MANY_JOBS} o más personas no pueden trabajar", lambda b: b.operating == "PARCIAL" and b.many_jobs),
    (3, "no sabemos si puede funcionar", lambda b: b.operating is None),
    (4, "funciona a medias", lambda b: b.operating == "PARCIAL"),
    (4, "funciona, pero el local tiene daños por reparar",
        lambda b: b.structural_damage == "MENOR" or b.damage_level == DamageLevel.AMARILLO),
    (5, "funciona con normalidad", lambda b: True),
)  # fmt: skip

# La respuesta más grave posible en cada pregunta que puede cambiar el nivel.
HOME_WORST = {
    "habitability": "NO_INTEMPERIE", "injured": True, "services": "NINGUNO", "urgent_need": "ALIMENTOS",
    "income_lost": "TOTAL", "earners": content.EARNERS_ONE,
}  # fmt: skip
BUSINESS_WORST = {"structural_damage": "GRAVE", "injured": True, "only_income": True}


def _first_match(rules: tuple[Rule, ...], facts: Any) -> tuple[int, int, str]:
    """(nivel, peligro, causa). El peligro ordena dentro de "Inmediata"; en los demás niveles es 0."""
    position, (level, cause, _) = next((i, rule) for i, rule in enumerate(rules, start=1) if rule[2](facts))
    return level, position if level == 1 else 0, cause


def _fill(facts: Any, answers: dict[str, Any]) -> Any:
    """Completa con `answers` solo lo que no se respondió."""
    return replace(facts, **{name: value for name, value in answers.items() if getattr(facts, name) is None})


def _raise(level: int, official: tuple[str, ...]) -> int:
    return level - 1 if len(official) >= RAISE_WITH and level > RAISE_UP_TO else level


def _worst_business_level(b: Business) -> int:
    filled = _fill(b, BUSINESS_WORST | {"jobs_stopped": MAX_JOBS.get(b.employees or "", MANY_JOBS)})
    # Sin saber si funciona, lo peor puede ser gente trabajando en un local en riesgo o un cierre definitivo.
    options = [filled] if b.operating else [replace(filled, operating=o) for o in ("NORMAL", CLOSED_FOREVER)]
    return min(_first_match(BUSINESS_RULES, option)[0] for option in options)


# --------------------------------------------------------------------------- evaluación


@dataclass(frozen=True)
class Assessment:
    level: int
    danger: int
    score: int
    cause: str  # la regla que fijó el nivel
    worst: int  # nivel al que podría subir según lo que falta por responder
    points: tuple[tuple[str, int], ...]  # (texto, puntos), de más a menos
    aid: tuple[str, ...]
    official: tuple[str, ...] = ()  # condiciones de la Resolución 897 que cumple
    raised: bool = False
    notes: tuple[str, ...] = ()
    missing: tuple[str, ...] = ()

    @property
    def must_call(self) -> bool:
        return self.worst < self.level


def assess(facts: Home | Business) -> Assessment:
    return _assess_home(facts) if isinstance(facts, Home) else _assess_business(facts)


def _assess_home(h: Home) -> Assessment:
    first_level, danger, cause = _first_match(HOME_RULES, h)
    groups = h.groups or ()
    official = tuple(text for group, text in OFFICIAL.items() if group in groups)
    level = _raise(first_level, official)
    points = _home_points(h, groups)

    aid = []
    if h.injured:
        aid.append("atención médica")
    if h.damage_level == DamageLevel.ROJO and h.still_there:
        aid.append("desalojar la vivienda mientras la revisan")
    if h.displaced or h.damage_level == DamageLevel.ROJO:
        aid.append("alojamiento temporal o subsidio de arriendo")
    if h.urgent_need in BASIC_NEEDS and h.urgent_need != "ALBERGUE":
        aid.append(BASIC_NEEDS[h.urgent_need])
    if h.income_lost in INCOME_POINTS:
        aid.append("apoyo económico mientras recupera sus ingresos")
    if level >= 3 or h.damage_level in (DamageLevel.ROJO, DamageLevel.AMARILLO):
        aid.append("visita técnica")

    notes = []
    if h.insurance == "HIPOTECA":
        notes.append("Tiene crédito hipotecario o leasing: debería haber un seguro de terremoto por reclamar con el banco")
    elif h.insurance == "HOGAR":
        notes.append("Tiene seguro de hogar: revisar si cubre terremoto y reclamarlo")
    elif h.insurance == "COPROPIEDAD":
        notes.append("El edificio debería tener un seguro de zonas comunes: preguntar a la administración")
    if h.damage_level is None:
        notes.append("Las fotos quedaron sin clasificar: hay que revisarlas a mano")
    elif h.damage_level == DamageLevel.VERDE and h.displaced:
        notes.append("Las fotos salieron en VERDE, pero dice que no puede vivir allí: verificar en la visita")

    missing = _missing({
        "la situación de la vivienda": h.habitability,
        "si hay heridos": h.injured,
        "si tiene agua": h.services,
        "qué es lo que más necesita": h.urgent_need,
        "si perdió ingresos": h.income_lost,
        "cuántas personas aportaban ingresos": h.earners,
        "si hay menores de 14 años, mayores u otras personas a cargo": h.groups,
        "cuántas personas viven en el hogar": h.household_size,
        "el grupo del Sisbén o el estrato": h.sisben if h.sisben in SISBEN_POINTS else ESTRATO_POINTS.get(h.estrato or ""),
    })  # fmt: skip
    worst = _raise(_first_match(HOME_RULES, _fill(h, HOME_WORST))[0], official)
    return Assessment(
        level, danger, sum(p for _, p in points), cause, worst, points, tuple(aid),
        official=official, raised=level < first_level, notes=tuple(notes), missing=missing,
    )  # fmt: skip


def _home_points(h: Home, groups: Iterable[str]) -> tuple[tuple[str, int], ...]:
    points: list[tuple[str, int]] = []
    left = CARE_MAX
    for group, (value, text) in CARE_POINTS.items():
        if group in groups:
            points.append((text, min(value, left)))
            left -= points[-1][1]
    if h.income_lost in INCOME_POINTS:
        value, text = INCOME_POINTS[h.income_lost]
        points.append((text, value))
    if h.earners in ONE_INCOME:
        points.append(("dependía de un solo ingreso" if h.earners == content.EARNERS_ONE else "nadie aportaba ingresos", SINGLE_EARNER))
    if "JEFATURA_FEMENINA" in groups:
        points.append(("mujer cabeza de hogar", FEMALE_HEAD))
    if h.sisben in SISBEN_POINTS:
        points.append((f"Sisbén {h.sisben}", SISBEN_POINTS[h.sisben]))
    elif h.estrato in ESTRATO_POINTS:
        text = "vivienda rural sin estrato" if h.estrato == "RURAL" else f"estrato {h.estrato}"
        points.append((text, ESTRATO_POINTS[h.estrato]))
    points.append((f"{h.household_size} personas en el hogar", _by_size(SIZE_POINTS, h.household_size)))
    if h.zone == content.ZONE_RURAL:
        points.append(("zona rural", RURAL))
    protected = [text for group, text in (("VICTIMA_CONFLICTO", "víctimas del conflicto"), ("MIGRANTE", "personas migrantes")) if group in groups]
    if protected:
        points.append((join(protected), PROTECTED))
    return _sorted_points(points)


def _assess_business(b: Business) -> Assessment:
    level, danger, cause = _first_match(BUSINESS_RULES, b)
    jobs = b.jobs_stopped or 0
    points = [("una persona sin poder trabajar" if jobs == 1 else f"{jobs} personas sin poder trabajar", _by_size(JOBS_POINTS, jobs))]
    if b.only_income:
        points.append(("es el único ingreso del hogar de su dueño", ONLY_INCOME))
    for table, answer in ((INSURANCE_POINTS, b.insurance), (PREMISES_POINTS, b.structural_damage)):
        if answer in table:
            points.append(table[answer][::-1])
    reopening = CLOSED_FOREVER if b.operating == CLOSED_FOREVER else b.reopening
    if reopening in REOPENING_POINTS:
        points.append(REOPENING_POINTS[reopening][::-1])
    if b.leadership:
        points.append(("lo lidera una persona de un grupo prioritario", LEADERSHIP))
    points = _sorted_points(points)

    size = content.BIZ_SIZE_BY_EMPLOYEES.get(b.employees or "")
    aid = []
    if b.injured:
        aid.append("atención médica")
    if b.working and b.severe_damage:
        aid.append("desalojar el local mientras lo revisan")
    if b.severe_damage or b.damage_level == DamageLevel.AMARILLO:
        aid.append("visita técnica")
    if b.closed or b.many_jobs:
        aid += ["capital semilla o subsidio"] if size in (None, "MICRO") else ["apoyo a la nómina", "crédito blando"]
    elif level >= 4:
        aid.append("crédito o asesoría")
    notes = []
    if b.insurance == "SI" and level < 5:
        notes.append("Tiene seguro: confirmar que cubra terremoto y el tiempo cerrado (lucro cesante)")
    if b.damage_level is None:
        notes.append("Las fotos quedaron sin clasificar: hay que revisarlas a mano")

    missing = _missing({
        "si puede funcionar": b.operating,
        "cómo quedó el local": b.structural_damage,
        "si hay heridos": b.injured,
        "cuántas personas no pueden trabajar": b.jobs_stopped,
        "si es el único ingreso del hogar de su dueño": b.only_income,
        "si tiene seguro": b.insurance,
    })  # fmt: skip
    return Assessment(
        level, danger, sum(p for _, p in points), cause, _worst_business_level(b), points, tuple(aid),
        notes=tuple(notes), missing=missing,
    )  # fmt: skip


def _by_size(table: tuple[tuple[int, int], ...], amount: int | None) -> int:
    return next((points for minimum, points in table if (amount or 0) >= minimum), 0)


def _sorted_points(points: list[tuple[str, int]]) -> tuple[tuple[str, int], ...]:
    return tuple(sorted((p for p in points if p[1] > 0), key=lambda p: -p[1]))


def _missing(answers: dict[str, Any]) -> tuple[str, ...]:
    return tuple(text for text, value in answers.items() if value is None)


# --------------------------------------------------------------------------- fila y párrafo


def queue_order(a: Assessment, submitted_at: datetime | None) -> tuple:
    """Orden de la fila: nivel, peligro (solo en "Inmediata"), puntaje y, si empatan, quien reportó primero."""
    return a.level, a.danger, -a.score, submitted_at or datetime.max


def call_order(a: Assessment, submitted_at: datetime | None) -> tuple:
    """Orden de las llamadas: primero los que podrían quedar en el nivel más urgente."""
    return a.worst, *queue_order(a, submitted_at)


def explain(who: str, a: Assessment, place: int | None = None) -> str:
    """El párrafo que justifica el puesto. Sale de las mismas reglas que decidieron: no inventa nada."""
    name, term = LEVELS[a.level]
    if a.must_call:
        return (
            f"{who} queda por llamar. Su nivel provisional es {a.level}, {name}, porque {a.cause}. "
            f"Según lo que responda, podría subir a {a.worst}, {LEVELS[a.worst][0]}. Falta confirmar {join(a.missing)}."
        )
    where = f", puesto {place} de la fila" if place else ""
    text = [f"{who} queda en el nivel {a.level}, {name} ({term}){where}, porque {a.cause}."]
    if a.raised:
        text.append(f"Subió un nivel porque cumple {len(a.official)} condiciones de la Resolución 897 ({join(a.official)}).")
    if a.points:
        text.append(f"Suma {a.score} de 100 puntos: {join(f'{t} ({p})' for t, p in a.points)}.")
    text += [f"{note}." for note in a.notes]
    if a.aid:
        text.append(f"Ayuda sugerida: {join(a.aid)}.")
    if a.missing:
        text.append(f"Falta confirmar {join(a.missing)}.")
    return " ".join(text)


def join(items: Iterable[str]) -> str:
    """"a", "b", "c" -> "a, b y c" ("e" antes del sonido i)."""
    *first, last = items
    if not first:
        return last
    word = "e" if last.lower().startswith(("i", "hi")) and not last.lower().startswith("hie") else "y"
    return f"{', '.join(first)} {word} {last}"


# --------------------------------------------------------------------------- criterios, para la hoja "Reglas"


def _detail(table: dict[str, tuple[int, str]]) -> str:
    """"Perdió todos sus ingresos: 15; perdió parte de sus ingresos: 7."""
    text = "; ".join(f"{text}: {points}" for points, text in table.values())
    return f"{text[0].upper()}{text[1:]}."


def _top(table: dict[str, tuple[int, str]]) -> int:
    return max(points for points, _ in table.values())


HOME_CRITERIA = (  # (criterio, máximo, detalle)
    ("Personas a cargo", CARE_MAX, f"{_detail(CARE_POINTS)} Máximo {CARE_MAX} en total."),
    ("Pérdida de ingresos", _top(INCOME_POINTS), _detail(INCOME_POINTS)),
    ("Un solo ingreso", SINGLE_EARNER, "Antes del terremoto aportaba una sola persona, o ninguna."),
    ("Mujer cabeza de hogar", FEMALE_HEAD, "Una mujer responde sola por el hogar."),
    ("Economía del hogar", max(SISBEN_POINTS.values()),
        "Sisbén " + "; ".join(f"{group}: {points}" for group, points in SISBEN_POINTS.items())
        + ". Sin Sisbén se usa el estrato (" + "; ".join(f"{estrato}: {ESTRATO_POINTS[estrato]}" for estrato in "123")
        + f"; de 4 a 6: 0; rural sin estrato: {ESTRATO_POINTS['RURAL']})."),
    ("Tamaño del hogar", SIZE_POINTS[0][1], f"De 4 a 6 personas: {SIZE_POINTS[1][1]}; 7 o más: {SIZE_POINTS[0][1]}."),
    ("Zona rural", RURAL, "Por la dificultad de acceso."),
    ("Víctimas del conflicto o migrantes", PROTECTED, "Una sola vez, aunque se cumplan las dos."),
)  # fmt: skip
BUSINESS_CRITERIA = (
    ("Familias sin ese ingreso", JOBS_POINTS[0][1],
        "Personas que no pueden trabajar: " + "; ".join(f"desde {minimum}, {points}" for minimum, points in reversed(JOBS_POINTS)) + "."),
    ("Único ingreso del hogar", ONLY_INCOME, "El hogar de su dueño no tiene otra fuente de ingresos."),
    ("Seguro", _top(INSURANCE_POINTS), _detail(INSURANCE_POINTS)),
    ("Daño del local", _top(PREMISES_POINTS), _detail(PREMISES_POINTS)),
    ("Tiempo para funcionar normal", _top(REOPENING_POINTS), _detail(REOPENING_POINTS)),
    ("Liderazgo", LEADERSHIP, "Lo lidera una mujer, un joven, una víctima del conflicto, o una persona con discapacidad, étnica o migrante."),
)  # fmt: skip
