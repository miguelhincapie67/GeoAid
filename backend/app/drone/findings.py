"""Hallazgos: lo que el modelo alcanza a ver en cada edificación desde el dron.

Es una lista fija, y no texto libre, por tres razones:
- el recuadro junto a cada edificación dice siempre lo mismo para el mismo daño, en español claro;
- el color no puede contradecir lo que se ve: un hallazgo grave obliga a un nivel mínimo (por ejemplo,
  "caída de techo" nunca queda en AMARILLO). Los mínimos siguen los criterios del semáforo de WhatsApp
  (app/services/vision_service.py);
- funciona igual con cualquier modelo, también con uno abierto que corra en local.

Para cambiar un texto o agregar un hallazgo, basta con editar CATALOG: el prompt, el esquema JSON y el
dibujo lo toman de aquí.
"""

import re
import unicodedata
from dataclasses import dataclass


@dataclass(frozen=True)
class Finding:
    code: str  # lo que devuelve el modelo
    text: str  # lo que se dibuja junto al recuadro (corto: el recuadro tiene poco espacio)
    min_level: str | None  # "ROJO" o "AMARILLO": el nivel más leve que admite este hallazgo; None, cualquiera
    description: str  # lo que se le explica al modelo


# De lo más grave a lo más leve: ese es el orden en que se dibujan y el que se conserva si hay que recortar.
# fmt: off
CATALOG: tuple[Finding, ...] = (
    Finding("colapso_total", "colapso total", "ROJO",
            "la edificación se cayó entera o quedó convertida en un montón de escombros"),
    Finding("colapso_parcial", "colapso parcial", "ROJO",
            "se cayó una parte: un piso, un ala, una esquina o un muro de carga"),
    Finding("piso_aplastado", "piso aplastado", "ROJO",
            "un piso, casi siempre el primero, se aplastó y la edificación quedó más baja"),
    Finding("caida_de_techo", "caída de techo", "ROJO",
            "el techo o un entrepiso se cayó, se hundió o quedó perforado o desplazado"),
    Finding("inclinacion", "edificación inclinada", "ROJO",
            "la edificación o uno de sus pisos se ve torcido o desplomado"),
    Finding("hundimiento", "hundimiento del terreno", "ROJO",
            "el suelo junto a la edificación se hundió o se abrió, o la base quedó a la vista"),
    Finding("columnas_rotas", "columnas o vigas rotas", "ROJO",
            "columnas o vigas partidas, dobladas o con el concreto reventado"),
    Finding("varillas_expuestas", "varillas expuestas", "ROJO",
            "se ven las varillas de acero del concreto, al aire o dobladas"),
    Finding("muro_caido", "muro caído", "AMARILLO",
            "un muro o una culata se cayó, se abombó o se salió de su sitio"),
    Finding("grietas_diagonales", "grietas diagonales", "AMARILLO",
            "grietas inclinadas o en forma de X en los muros"),
    Finding("deslizamiento", "deslizamiento de tierra", "AMARILLO",
            "tierra o rocas cayeron sobre la edificación, o el terreno de al lado se vino abajo"),
    Finding("concreto_desprendido", "concreto desprendido", "AMARILLO",
            "se cayeron pedazos de concreto de losas, balcones, columnas o vigas"),
    Finding("escombros", "escombros alrededor", "AMARILLO",
            "pedazos de la edificación en el suelo, la calle, el patio o un techo vecino"),
    Finding("fachada_desprendida", "fachada desprendida", "AMARILLO",
            "se cayó o quedó suelta parte de la fachada: ladrillo, enchape o revestimiento"),
    Finding("parapetos_caidos", "parapetos o cornisas caídos", "AMARILLO",
            "antepechos, parapetos, cornisas o balcones caídos o a punto de caer"),
    Finding("tanque_caido", "tanque de agua caído", "AMARILLO",
            "el tanque de agua u otro equipo de la azotea se cayó o se corrió"),
    Finding("tejas_caidas", "tejas caídas", "AMARILLO",
            "faltan tejas o láminas, o hay huecos pequeños, sin que el techo se hunda"),
    Finding("grietas", "grietas", "AMARILLO",
            "grietas visibles en muros o fachadas, sin desplome"),
    Finding("resquebrajamiento", "resquebrajamiento", "AMARILLO",
            "muchas grietas juntas, como una red, en un muro o en el pañete"),
    Finding("huellas_de_incendio", "huellas de incendio", "AMARILLO",
            "partes quemadas o ennegrecidas por el fuego"),
    Finding("acabados_desprendidos", "acabados desprendidos", "AMARILLO",
            "se cayó pañete, enchape, pintura o cielo raso"),
    Finding("lona_en_techo", "lona en el techo", None,
            "una lona o un plástico tapa el techo; casi siempre cubre un daño"),
    Finding("ventanas_rotas", "ventanas rotas", None,
            "vidrios rotos o ventanas caídas"),
    Finding("fisuras", "fisuras", None,
            "grietas muy finas, como un pelo, en el pañete o la pintura"),
    Finding("sin_dano_visible", "sin daño visible", None,
            "no se ve ningún daño desde el aire; va sola, nunca con otros hallazgos"),
)
# fmt: on

CODES: tuple[str, ...] = tuple(f.code for f in CATALOG)
NONE = "sin_dano_visible"
MAX_FINDINGS = 5
_BY_CODE = {f.code: f for f in CATALOG}


def _key(value: str) -> str:
    """'Caída de techo' → 'caida_de_techo': sin tildes, en minúscula y con guion bajo."""
    plain = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", "_", plain.lower()).strip("_")


# Un modelo abierto puede responder con el texto en vez del código: se aceptan los dos.
_ALIASES = {_key(f.code): f.code for f in CATALOG} | {_key(f.text): f.code for f in CATALOG}


def clean(values) -> tuple[str, ...]:
    """Solo hallazgos conocidos, sin repetir, de lo más grave a lo más leve y máximo MAX_FINDINGS.

    "sin daño visible" sobra cuando hay cualquier otro hallazgo.
    """
    if not isinstance(values, list | tuple):
        return ()
    found = {_ALIASES.get(_key(v)) for v in values if isinstance(v, str)} - {None}
    if len(found) > 1:
        found.discard(NONE)
    return tuple(code for code in CODES if code in found)[:MAX_FINDINGS]


def min_level(codes) -> str | None:
    """El nivel más leve que admiten estos hallazgos: "ROJO", "AMARILLO" o None (cualquiera)."""
    levels = {_BY_CODE[c].min_level for c in codes if c in _BY_CODE}
    for level in ("ROJO", "AMARILLO"):
        if level in levels:
            return level
    return None


def texts(codes) -> list[str]:
    return [_BY_CODE[c].text for c in codes if c in _BY_CODE]


def for_prompt() -> str:
    """Una línea por hallazgo, con su nivel mínimo entre paréntesis."""
    return "\n".join(f"- {f.code}{f' ({f.min_level})' if f.min_level else ''}: {f.description}." for f in CATALOG)
