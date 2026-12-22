"""Matriz de priorización (app/priority/rules.py): casos con nombre y garantías revisadas en todas las combinaciones."""

import itertools
from dataclasses import replace
from datetime import datetime

import pytest

from app import content
from app.db.models import VulnerableGroup
from app.priority import rules
from app.priority.rules import Business, Home, assess, explain, queue_order

SAFE = Home(
    habitability="HABITABLE", injured=False, services="AGUA_LUZ", urgent_need="NINGUNA", income_lost="NO", earners="DOS_MAS",
    zone="URBANA", estrato="2", sisben="C", household_size=3, groups=(), insurance="NO", damage_level="VERDE",
)  # fmt: skip
OPEN = Business(
    operating="NORMAL", structural_damage="SIN_DANO", injured=False, employees="2_5", jobs_stopped=0, only_income=False,
    insurance="NO", leadership=(), damage_level="VERDE",
)  # fmt: skip
THREE_OFFICIAL = ("NINOS", "ADULTOS_MAYORES", "JEFATURA_FEMENINA")


def order(cases: dict[str, Home | Business]) -> list[str]:
    return sorted(cases, key=lambda name: queue_order(assess(cases[name]), None))


# --------------------------------------------------------------------------- hogares


def test_madre_cabeza_de_hogar_que_perdio_casa_y_trabajo_es_inmediata():
    marta = replace(
        SAFE, habitability="NO_FAMILIARES", income_lost="TOTAL", earners="UNA", estrato="1", sisben=None, household_size=5,
        groups=THREE_OFFICIAL,
    )  # fmt: skip
    a = assess(marta)
    assert (a.level, a.must_call) == (1, False)
    text = explain("El hogar de Marta", a, 2)
    assert text.startswith("El hogar de Marta queda en el nivel 1, Inmediata (0 a 72 horas), puesto 2 de la fila, porque ")
    assert "menores de 14 años (10)" in text and "mujer cabeza de hogar (10)" in text and "estrato 1 (15)" in text


@pytest.mark.parametrize("estrato", ["1", "4", "6"])
def test_la_vida_va_primero_sin_importar_el_estrato(estrato):
    injured = replace(SAFE, injured=True, estrato=estrato, sisben=None)
    in_a_red_house = replace(SAFE, damage_level="ROJO", estrato=estrato, sisben=None)
    assert assess(injured).level == assess(in_a_red_house).level == 1


def test_en_inmediata_el_peligro_va_antes_que_el_puntaje():
    cases = {
        "pérdida total": replace(
            SAFE, habitability="NO_FAMILIARES", income_lost="TOTAL", earners="UNA", sisben="A", household_size=7,
            groups=("NINOS", "DISCAPACIDAD", "JEFATURA_FEMENINA"),
        ),
        "intemperie": replace(SAFE, habitability="NO_INTEMPERIE"),
        "casa en rojo": replace(SAFE, damage_level="ROJO"),
        "herido": replace(SAFE, injured=True, sisben="D"),
    }  # fmt: skip
    assert {assess(case).level for case in cases.values()} == {1}
    assert order(cases) == ["herido", "casa en rojo", "intemperie", "pérdida total"]


def test_en_igualdad_de_dano_el_estrato_1_va_antes_que_2_3_y_4():
    base = replace(SAFE, habitability="NO_FAMILIARES", sisben="NO_TIENE")
    assert order({e: replace(base, estrato=e) for e in ("4", "2", "1", "3")}) == ["1", "2", "3", "4"]


def test_el_sisben_reemplaza_al_estrato():
    assert assess(replace(SAFE, sisben="A", estrato="6")).score == rules.SISBEN_POINTS["A"]
    assert assess(replace(SAFE, sisben="NO_SABE", estrato="2")).score == rules.ESTRATO_POINTS["2"]


def test_en_empate_va_primero_quien_reporto_antes():
    a = assess(SAFE)
    assert queue_order(a, datetime(2026, 12, 1)) < queue_order(a, datetime(2026, 12, 2)) < queue_order(a, None)


def test_tres_condiciones_de_la_resolucion_897_suben_un_nivel():
    base = replace(SAFE, habitability="HABITABLE_RIESGO")
    assert assess(base).level == 4
    a = assess(replace(base, groups=THREE_OFFICIAL))
    assert (a.level, a.raised) == (3, True) and "3 condiciones de la Resolución 897" in explain("X", a)
    assert assess(replace(base, groups=THREE_OFFICIAL[:2])).level == 4
    shelter = replace(SAFE, habitability="NO_ALBERGUE", groups=THREE_OFFICIAL)
    assert (assess(shelter).level, assess(shelter).raised) == (2, False)  # nunca suben a "Inmediata"


def test_si_falta_algo_que_podria_subir_el_nivel_hay_que_llamar():
    luis = replace(SAFE, habitability="NO_FAMILIARES", income_lost=None)
    a = assess(luis)
    assert (a.must_call, a.level, a.worst) == (True, 3, 2)
    text = explain("El hogar de Luis", a)
    assert "queda por llamar" in text and "podría subir a 2, Mínimo vital" in text and "si perdió ingresos" in text
    assert "puntos" not in text


def test_saltar_los_grupos_prioritarios_no_saca_a_nadie_de_la_fila():
    a = assess(replace(SAFE, habitability="NO_ALBERGUE", groups=None))
    assert not a.must_call and "menores de 14 años, mayores" in " ".join(a.missing)


def test_el_seguro_de_un_hogar_no_cambia_su_prioridad_pero_avisa_que_hay_un_reclamo():
    base = replace(SAFE, habitability="NO_FAMILIARES")
    for insurance in ("HIPOTECA", "HOGAR", "COPROPIEDAD"):
        a = assess(replace(base, insurance=insurance))
        assert (a.level, a.score) == (assess(base).level, assess(base).score) and a.notes


def test_el_parrafo_solo_dice_lo_que_paso():
    text = explain("El hogar de Ana", assess(SAFE), 9)
    assert "nivel 5, Largo plazo" in text and "puesto 9" in text
    for absent in ("adultos mayores", "seguro", "Falta confirmar", "Subió", "clasificar"):
        assert absent not in text


# --------------------------------------------------------------------------- negocios


def test_mas_familias_dependen_del_negocio_mas_puntos():
    closed = replace(OPEN, operating="CERRADO_TEMPORAL")
    scores = [assess(replace(closed, jobs_stopped=n)).score for n in (0, 1, 3, 8, 30, 80)]
    assert scores == sorted(scores) and len(set(scores)) == 6


def test_negocio_cerrado_que_era_el_unico_ingreso_es_minimo_vital():
    assert assess(replace(OPEN, operating="CERRADO_TEMPORAL", jobs_stopped=1, only_income=True)).level == 2
    assert assess(replace(OPEN, operating="CERRADO_TEMPORAL", jobs_stopped=1)).level == 3


def test_gente_trabajando_en_un_local_con_dano_grave_es_inmediata():
    for risky in (replace(OPEN, structural_damage="GRAVE"), replace(OPEN, operating="PARCIAL", damage_level="ROJO")):
        a = assess(risky)
        assert a.level == 1 and "desalojar el local mientras lo revisan" in a.aid


def test_un_negocio_de_una_persona_no_puede_dejar_a_once_sin_trabajo():
    base = replace(OPEN, operating="PARCIAL", jobs_stopped=None)
    assert not assess(replace(base, employees="1")).must_call
    assert assess(replace(base, employees="11_50")).must_call


# --------------------------------------------------------------------------- la matriz


@pytest.mark.parametrize("criteria", [rules.HOME_CRITERIA, rules.BUSINESS_CRITERIA])
def test_los_criterios_suman_100(criteria):
    assert sum(maximum for _, maximum, _ in criteria) == 100


def test_los_puntajes_llegan_a_100_y_no_pasan():
    worst_home = replace(
        SAFE, zone="RURAL", groups=tuple(VulnerableGroup), income_lost="TOTAL", earners="NADIE", sisben="A", household_size=9,
    )  # fmt: skip
    worst_business = Business("CERRADO_DEFINITIVO", "COLAPSO", False, "51_200", 60, True, "NO", None, ("MUJER",), "ROJO")
    assert assess(worst_home).score == assess(worst_business).score == 100


@pytest.mark.parametrize("matrix", [rules.HOME_RULES, rules.BUSINESS_RULES])
def test_la_matriz_va_del_nivel_mas_urgente_al_menos(matrix):
    levels = [level for level, _, _ in matrix]
    assert levels == sorted(levels) and set(levels) == set(rules.LEVELS)


def test_las_reglas_usan_respuestas_que_existen_en_el_bot():
    def ids(options):
        return {option[0] for option in options}

    assert set(rules.CARE_POINTS) | set(rules.OFFICIAL) <= set(VulnerableGroup)
    assert set(rules.INCOME_POINTS) | {rules.HOME_WORST["income_lost"]} <= ids(content.INCOME_LOST_OPTIONS)
    assert {*rules.ONE_INCOME, rules.HOME_WORST["earners"]} <= ids(content.EARNERS_OPTIONS)
    assert set(rules.SISBEN_POINTS) <= ids(content.SISBEN_OPTIONS)
    assert set(rules.ESTRATO_POINTS) <= ids(content.ESTRATO_OPTIONS)
    assert set(rules.BASIC_NEEDS) | {rules.HOME_WORST["urgent_need"]} <= ids(content.URGENT_NEED_OPTIONS)
    assert set(rules.NO_WATER) | {rules.HOME_WORST["services"]} <= ids(content.SERVICES_OPTIONS)
    assert {"NO_INTEMPERIE", "NO_ALBERGUE", "HABITABLE_RIESGO", *content.STILL_LIVING_THERE} <= ids(content.HABITABILITY_OPTIONS)
    assert set(rules.PREMISES_POINTS) | {rules.BUSINESS_WORST["structural_damage"]} <= ids(content.BIZ_STRUCTURAL_DAMAGE_OPTIONS)
    assert {"NORMAL", "PARCIAL", rules.CLOSED_FOREVER} <= ids(content.BIZ_OPERATING_OPTIONS)
    assert set(rules.REOPENING_POINTS) - {rules.CLOSED_FOREVER} <= ids(content.BIZ_REOPENING_OPTIONS)
    assert set(rules.MAX_JOBS) <= ids(content.BIZ_EMPLOYEES_OPTIONS)
    assert "HIPOTECA" in ids(content.HOME_INSURANCE_OPTIONS) and "COPROPIEDAD" in ids(content.HOME_INSURANCE_OPTIONS)


# --------------------------------------------------------------------------- todas las combinaciones

ANSWERS = {  # lo que puede cambiar el nivel de un hogar
    "habitability": ("HABITABLE", "HABITABLE_RIESGO", "NO_ALBERGUE", "NO_FAMILIARES", "NO_INTEMPERIE"),
    "injured": (False, True),
    "services": ("AGUA_LUZ", "NINGUNO"),
    "urgent_need": ("NINGUNA", "ALIMENTOS"),
    "income_lost": ("NO", "PARCIAL", "TOTAL"),
    "earners": ("DOS_MAS", "UNA"),
}
BUSINESS_ANSWERS = {
    "operating": ("NORMAL", "PARCIAL", "CERRADO_TEMPORAL", "CERRADO_DEFINITIVO"),
    "structural_damage": ("SIN_DANO", "MENOR", "GRAVE", "COLAPSO"),
    "injured": (False, True),
    "jobs_stopped": (0, 1, 10, 11, 60),
    "only_income": (False, True),
}
PHOTOS = (None, "VERDE", "AMARILLO", "ROJO")
GROUPS = (None, (), ("NINOS",), THREE_OFFICIAL)


def combinations(base, answers: dict[str, tuple], skipping: bool = False):
    """Todas las combinaciones de respuestas y, si `skipping`, también saltando cualquier pregunta."""
    values = [((None,) if skipping else ()) + options for options in answers.values()]
    for chosen in itertools.product(*values):
        yield replace(base, **dict(zip(answers, chosen)))


@pytest.mark.parametrize(
    ("base", "answers", "contexts"),
    [
        (SAFE, ANSWERS, [{"damage_level": d, "groups": g} for d in PHOTOS for g in GROUPS]),
        (OPEN, BUSINESS_ANSWERS, [{"damage_level": d, "insurance": i, "employees": "51_200"} for d in PHOTOS for i in (None, "SI", "NO")]),
    ],
    ids=["hogares", "negocios"],
)  # fmt: skip
def test_nadie_en_la_fila_podria_estar_en_un_nivel_mas_urgente(base, answers, contexts):
    """Para cada caso incompleto se prueban todas las respuestas que faltan: `worst` es el nivel más urgente posible."""
    names, checked = list(answers), 0
    for context in contexts:
        full = {tuple(getattr(c, n) for n in names): assess(c).level for c in combinations(replace(base, **context), answers)}
        for case in combinations(replace(base, **context), answers, skipping=True):
            given = [getattr(case, n) for n in names]
            completions = itertools.product(*(answers[n] if value is None else (value,) for n, value in zip(names, given)))
            a = assess(case)
            most_urgent = min(full[completion] for completion in completions)
            assert a.worst == min(most_urgent, a.level), case
            assert a.must_call == (most_urgent < a.level), case
            checked += 1
    assert checked > 10_000


def test_cada_regla_de_la_matriz_decide_algun_caso():
    homes = {assess(replace(c, damage_level=d, groups=g)).cause for c in combinations(SAFE, ANSWERS, True) for d in PHOTOS for g in GROUPS[1:3]}
    businesses = {assess(replace(c, insurance=i)).cause for c in combinations(OPEN, BUSINESS_ANSWERS, True) for i in ("SI", "NO")}
    assert homes == {cause for _, cause, _ in rules.HOME_RULES}
    assert businesses == {cause for _, cause, _ in rules.BUSINESS_RULES}


def test_el_estrato_y_el_sisben_nunca_cambian_el_nivel_y_la_foto_nunca_lo_baja():
    for case in combinations(SAFE, ANSWERS, skipping=True):
        for groups in GROUPS:
            without_photo = assess(replace(case, groups=groups, damage_level=None))
            for photo in PHOTOS:
                a = assess(replace(case, groups=groups, damage_level=photo))
                rich = assess(replace(case, groups=groups, damage_level=photo, estrato="6", sisben="D"))
                poor = assess(replace(case, groups=groups, damage_level=photo, estrato="1", sisben="A"))
                assert (rich.level, rich.worst) == (a.level, a.worst) == (poor.level, poor.worst)
                assert rich.score <= a.score <= poor.score <= 100
                assert a.level <= without_photo.level


def test_una_vulnerabilidad_mas_nunca_baja_a_nadie():
    everyone = tuple(VulnerableGroup)
    subsets = [groups for size in range(4) for groups in itertools.combinations(everyone, size)]
    answers = {name: ANSWERS[name] for name in ("habitability", "income_lost", "earners")}
    for case in combinations(SAFE, answers):
        results = {frozenset(groups): assess(replace(case, groups=groups)) for groups in subsets}
        for groups in subsets:
            for extra in set(everyone) - set(groups):
                more = results.get(frozenset({*groups, extra}))
                if more:
                    less = results[frozenset(groups)]
                    assert more.level <= less.level and more.score >= less.score


def test_perder_mas_ingresos_o_mas_empleos_nunca_baja_a_nadie():
    for case in combinations(SAFE, {name: options for name, options in ANSWERS.items() if name != "income_lost"}, True):
        levels = [assess(replace(case, income_lost=lost, groups=("NINOS",))).level for lost in ("NO", "PARCIAL", "TOTAL")]
        assert levels == sorted(levels, reverse=True)
    for case in combinations(OPEN, {name: options for name, options in BUSINESS_ANSWERS.items() if name != "jobs_stopped"}, True):
        results = [assess(replace(case, jobs_stopped=n)) for n in (0, 1, 5, 11, 60)]
        assert [r.level for r in results] == sorted((r.level for r in results), reverse=True)
        assert [r.score for r in results] == sorted(r.score for r in results)
