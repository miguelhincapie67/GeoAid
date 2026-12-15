"""Hallazgos del dron (app/drone/findings.py) y cómo llegan a cada recuadro (app/drone/boxes.py), sin la API real."""

import json
from types import SimpleNamespace

import pytest

from app.drone import boxes, findings
from app.drone.boxes import Box, parse_boxes
from app.drone.findings import CATALOG, CODES, MAX_FINDINGS


def _response(items) -> SimpleNamespace:
    text = json.dumps({"edificaciones": items})
    return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)], stop_reason="end_turn")


def _item(**changes):
    item = {"x1": 100, "y1": 200, "x2": 400, "y2": 600, "hallazgos": [], "nivel": "AMARILLO", "confianza": 0.8}
    return item | {"etiqueta": "techo"} | changes


def _one(**changes) -> Box:
    [box] = parse_boxes(_response([_item(**changes)]))
    return box


# --------------------------------------------------------------------------- catálogo


def test_catalogo_sin_repetidos_y_con_textos_cortos():
    assert len(set(CODES)) == len(CODES)
    assert len({f.text for f in CATALOG}) == len(CATALOG)
    assert all(len(f.text) <= 28 for f in CATALOG)  # tiene que caber al lado del recuadro
    assert all(f.min_level in (None, "ROJO", "AMARILLO") for f in CATALOG)
    assert CODES[-1] == findings.NONE


def test_trae_los_danos_que_se_pidieron():
    pedidos = {
        "caída de techo", "fisuras", "resquebrajamiento", "ventanas rotas", "grietas",
        "concreto desprendido", "fachada desprendida", "acabados desprendidos",
    }  # fmt: skip
    assert pedidos <= {f.text for f in CATALOG}


def test_los_graves_van_antes_que_los_leves():
    order = [f.min_level for f in CATALOG]
    first_amarillo, first_free = order.index("AMARILLO"), order.index(None)
    assert set(order[:first_amarillo]) == {"ROJO"}
    assert set(order[first_amarillo:first_free]) == {"AMARILLO"}
    assert set(order[first_free:]) == {None}


def test_el_prompt_y_el_esquema_traen_todo_el_catalogo():
    item = boxes._SCHEMA["properties"]["edificaciones"]["items"]
    assert item["properties"]["hallazgos"]["items"]["enum"] == list(CODES)
    keys = list(item["properties"])
    assert keys.index("hallazgos") < keys.index("nivel")  # primero mira, después juzga
    assert "hallazgos" in item["required"]
    assert all(code in boxes.BOXES_PROMPT for code in CODES)
    assert "- caida_de_techo (ROJO):" in boxes.BOXES_PROMPT
    assert "- fisuras:" in boxes.BOXES_PROMPT


# --------------------------------------------------------------------------- limpieza


def test_limpia_ordena_y_recorta():
    raw = ["grietas", "colapso_parcial", "grietas", "no_existe", 7, "ventanas_rotas", "tejas_caidas", "escombros", "fisuras"]
    assert findings.clean(raw) == ("colapso_parcial", "escombros", "tejas_caidas", "grietas", "ventanas_rotas")
    assert len(findings.clean(list(CODES))) == MAX_FINDINGS
    assert findings.clean("grietas") == ()
    assert findings.clean(None) == ()


def test_acepta_el_texto_en_vez_del_codigo():
    # Un modelo abierto puede responder "Caída de techo" en vez de caida_de_techo.
    assert findings.clean(["Caída de techo", "SIN DAÑO VISIBLE"]) == ("caida_de_techo",)


def test_sin_dano_visible_sobra_si_hay_otro():
    assert findings.clean(["sin_dano_visible", "fisuras"]) == ("fisuras",)
    assert findings.clean(["sin_dano_visible"]) == ("sin_dano_visible",)


# --------------------------------------------------------------------------- coherencia con el color


@pytest.mark.parametrize(
    ("nivel", "hallazgos", "esperado"),
    [
        ("AMARILLO", ["caida_de_techo", "grietas"], "ROJO"),  # techo caído es ROJO en el semáforo
        ("VERDE", ["grietas"], "AMARILLO"),
        ("VERDE", ["fisuras", "ventanas_rotas"], "VERDE"),  # los daños leves sí caben en VERDE
        ("ROJO", ["tejas_caidas"], "ROJO"),  # el mínimo nunca baja un nivel
        ("AMARILLO", [], "AMARILLO"),
    ],
)
def test_el_color_no_contradice_los_hallazgos(nivel, hallazgos, esperado):
    assert _one(nivel=nivel, hallazgos=hallazgos).level == esperado


def test_sin_clasificar_no_muestra_hallazgos():
    box = _one(nivel="ROJO", confianza=0.2, hallazgos=["colapso_total"])
    assert box.level == "SIN_CLASIFICAR"
    assert box.findings == ()


def test_sin_dano_visible_no_va_con_rojo_ni_amarillo():
    assert _one(nivel="ROJO", hallazgos=["sin_dano_visible"]).findings == ()
    assert _one(nivel="VERDE", hallazgos=["sin_dano_visible"]).findings == ("sin_dano_visible",)


def test_una_respuesta_sin_hallazgos_sigue_funcionando():
    item = _item()
    del item["hallazgos"]
    [box] = parse_boxes(_response([item]))
    assert box.findings == ()
    assert box.label == "techo"


# --------------------------------------------------------------------------- guardado


def test_guardar_y_leer_conserva_los_hallazgos():
    box = _one(nivel="ROJO", hallazgos=["colapso_parcial", "escombros"])
    assert box.findings == ("colapso_parcial", "escombros")
    assert boxes.boxes_from_json(json.loads(json.dumps(boxes.boxes_to_json([box])))) == [box]


def test_lee_los_cajas_json_de_antes_de_los_hallazgos():
    old = {"x1": 0.1, "y1": 0.2, "x2": 0.4, "y2": 0.6, "level": "ROJO", "confidence": 0.9, "label": "colapso total"}
    assert boxes.boxes_from_json([old]) == [Box(0.1, 0.2, 0.4, 0.6, "ROJO", 0.9, "colapso total")]
