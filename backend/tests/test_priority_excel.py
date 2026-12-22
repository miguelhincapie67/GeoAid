"""De la conversación a la base de datos y de ahí al Excel de la entidad (app/priority)."""

import re
from datetime import UTC, datetime
from pathlib import Path

import pytest
from openpyxl import load_workbook

from app.bot import state_manager as sm
from app.db.models import AlertCode, Business, PriorityAssessment, Report, ReportAlert, ReportStatus, User
from app.priority import __main__ as command
from app.priority import excel, rules, store
from tests.conftest import Chat, bodies
from tests.test_business_flow import complete_business_report
from tests.test_flow import complete_report, reports_of

NOW = datetime(2026, 12, 22, 15, 30)
SHEETS = ["Viviendas", "Negocios", "Por llamar", "Reglas"]


def add(db, code: str, business: dict | None = None, alerts: tuple = (), **fields) -> Report:
    """Un reporte enviado. Sin más datos es una vivienda segura con todo respondido (nivel 5)."""
    phone = fields.pop("user_phone", "573001112233")
    if db.get(User, phone) is None:
        db.add(User(phone=phone))
    answers = {
        "habitability": "HABITABLE", "injured": False, "services": "AGUA_LUZ", "urgent_need": "NINGUNA", "income_lost": "NO",
        "earners": "DOS_MAS", "zone": "URBANA", "estrato": "3", "sisben": "NO_TIENE", "household_size": 3,
        "vulnerable_groups": "NINGUNO", "tenure": "PROPIETARIO", "insurance": "NO", "damage_level": "VERDE",
        "status": ReportStatus.PENDIENTE_REVISION, "submitted_at": datetime(2026, 12, 20, 14, 0, tzinfo=UTC),
        "citizen_name": f"PERSONA {code}", "citizen_document_type": "CC", "citizen_document_id": f"10{code}",
        "municipality": "Pereira, Risaralda", "address_text": "Calle 1 # 2-3",
    }  # fmt: skip
    if business is not None:
        fields = {"report_type": "NEGOCIO", "business": Business(**business)} | fields
    report = Report(user_phone=phone, confirmation_code=code, **(answers | fields))
    report.alerts = [ReportAlert(code=alert, detail=detail) for alert, detail in alerts]
    db.add(report)
    db.flush()
    return report


def export(db, path: Path):
    """Evalúa todo, arma el Excel, lo guarda y lo vuelve a abrir, como lo haría la entidad."""
    db.flush()
    excel.build([(r, store.save(r)) for r in store.reports_to_rank(db)], NOW).save(path)
    return load_workbook(path)


def rows(sheet) -> list[dict]:
    """Las filas como diccionarios {título de la columna: valor}."""
    titles = [cell.value for cell in sheet[excel.HEADER_ROW]]
    return [dict(zip(titles, values)) for values in sheet.iter_rows(min_row=excel.HEADER_ROW + 1, values_only=True)]


def every_cell(workbook):
    return (cell for sheet in workbook for row in sheet.iter_rows() for cell in row if cell.value is not None)


# --------------------------------------------------------------------------- el bot


async def test_al_enviar_se_guarda_la_prioridad_y_no_se_le_dice_al_ciudadano(chat, session_factory):
    await complete_report(chat)
    sent = bodies([message for _, message in chat.client.sent])
    for private in ("Inmediata", "Mínimo vital", "Corto plazo", "puntaje", "puesto"):
        assert private not in sent
    with session_factory() as db:
        [saved] = db.query(PriorityAssessment).all()
        # HABITABLE_RIESGO, necesita alimentos y perdió parte de los ingresos
        assert (saved.level, saved.must_call, saved.rules_version) == (2, False, rules.RULES_VERSION)
        assert "El hogar de ANA MARÍA PÉREZ queda en el nivel 2, Mínimo vital" in saved.explanation
        assert "puesto" not in saved.explanation  # el puesto cambia con cada reporte nuevo


async def test_si_la_priorizacion_falla_el_reporte_se_envia_igual(chat, session_factory, monkeypatch, caplog):
    def broken(_report):
        raise RuntimeError("regla rota")

    monkeypatch.setattr(sm.priority, "save", broken)
    await complete_report(chat)
    [report] = reports_of(session_factory, chat.phone)
    assert report.status == ReportStatus.PENDIENTE_REVISION
    assert report.confirmation_code in bodies([message for _, message in chat.client.sent])
    assert "No se pudo calcular la prioridad" in caplog.text


async def test_de_la_conversacion_al_excel(bot, client, session_factory, tmp_path):
    await complete_report(Chat(bot, client, phone="573004440000"))
    await complete_business_report(Chat(bot, client, phone="573005550000"))
    with session_factory() as db:
        book = export(db, tmp_path / "prioridades.xlsx")
    assert book.sheetnames == SHEETS
    [home] = rows(book["Viviendas"])
    assert (home["Puesto"], home["Nivel"], home["Quién reporta"]) == (1, "2 · Mínimo vital", "ANA MARÍA PÉREZ")
    assert (home["Teléfono"], home["Documento"]) == ("+57 300 444 0000", "CC 1015234890")
    assert (home["Perdió ingresos"], home["Cuántos aportaban"], home["Sisbén"]) == ("Sí, una parte", "Dos o más", "Grupo B")
    assert (home["Seguro"], home["Tenencia"]) == ("No aplica", "Arrendatario(a)")
    [shop] = rows(book["Negocios"])
    assert (shop["Negocio"], shop["Nivel"], shop["Único ingreso del hogar"]) == ("Tienda Doña Rosa", "2 · Mínimo vital", "Sí")
    assert "era el único ingreso del hogar de su dueño" in shop["Por qué quedó en este puesto"]


# --------------------------------------------------------------------------- la base de datos


def test_solo_se_agrega_una_evaluacion_si_algo_cambio(session_factory):
    with session_factory() as db:
        report = add(db, "A1")
        store.save(report)
        store.save(report)
        assert [p.level for p in report.priorities] == [5]
        report.injured = True
        store.save(report)
        db.commit()
        db.refresh(report)
        assert [p.level for p in report.priorities] == [5, 1]  # la anterior queda como historial


def test_las_respuestas_que_no_aclaran_nada_cuentan_como_faltantes(session_factory):
    with session_factory() as db:
        unsure = add(db, "B1", habitability="OTRO", vulnerable_groups=None)
        assert store.facts_of(unsure).habitability is None and store.facts_of(unsure).groups is None
        assert store.save(unsure).must_call
        owner_unknown = add(db, "B2", business={"only_income": "NO_SABE", "employees_range": "1"})
        big = add(db, "B3", business={"only_income": None, "employees_range": "MAS_200"})
        assert store.facts_of(owner_unknown).only_income is None
        assert store.facts_of(big).only_income is False  # no se le pregunta


# --------------------------------------------------------------------------- el Excel


def test_la_fila_sale_ordenada_y_los_incompletos_van_a_por_llamar(session_factory, tmp_path):
    with session_factory() as db:
        add(db, "SEGURA")
        add(db, "HERIDO", injured=True)
        add(db, "TARDE", habitability="NO_ALBERGUE", submitted_at=datetime(2026, 12, 21, tzinfo=UTC))
        add(db, "ANTES", habitability="NO_ALBERGUE", submitted_at=datetime(2026, 12, 19, tzinfo=UTC))
        add(db, "FALTA", habitability=None)
        add(db, "BORRADOR", status=ReportStatus.BORRADOR)
        add(db, "FALSO", status=ReportStatus.RECHAZADO, injured=True)
        book = export(db, tmp_path / "prioridades.xlsx")
    queue = rows(book["Viviendas"])
    assert [(r["Puesto"], r["Código"]) for r in queue] == [(1, "HERIDO"), (2, "ANTES"), (3, "TARDE"), (4, "SEGURA")]
    assert "puesto 1 de la fila" in queue[0]["Por qué quedó en este puesto"]
    assert queue[1]["Fecha del reporte"] == datetime(2026, 12, 18, 19, 0)  # hora de Colombia
    [call] = rows(book["Por llamar"])
    assert (call["Código"], call["Tipo"], call["Podría subir a"]) == ("FALTA", "Vivienda", "1 · Inmediata")
    assert call["Qué falta preguntar"] == "La situación de la vivienda" and call["Teléfono"] == "+57 300 111 2233"


def test_la_hoja_de_reglas_muestra_la_matriz_y_cuenta_los_casos(session_factory, tmp_path):
    with session_factory() as db:
        add(db, "UNO", injured=True)
        add(db, "DOS")
        add(db, "TRES", injured=None)
        sheet = export(db, tmp_path / "prioridades.xlsx")["Reglas"]
    text = "\n".join(str(cell.value) for row in sheet.iter_rows() for cell in row if cell.value is not None)
    for matrix in (rules.HOME_RULES, rules.BUSINESS_RULES):
        for _, cause, _ in matrix:
            assert cause[1:] in text
    counts = {row[0].value: row[4].value for row in sheet.iter_rows(min_row=5, max_row=11)}
    assert counts == {
        "1 · Inmediata": 1, "2 · Mínimo vital": 0, "3 · Corto plazo": 0, "4 · Mediano plazo": 0, "5 · Largo plazo": 1,
        "Por llamar": 1, "Total": 3,
    }  # fmt: skip


def test_no_lleva_lo_que_el_bot_promete_no_compartir(session_factory, tmp_path):
    reserved = {
        "registry_status": "NO", "legal_form": "SOCIEDAD", "nit": "900123456", "rut_status": "PENDIENTE", "ica_status": "PENDIENTE",
        "monthly_sales": "5_20M", "debts": "GOTA_A_GOTA", "payment_account": "BILLETERA", "loss_value": "20_50M",
    }  # fmt: skip
    alerts = (
        (AlertCode.OBLIGACIONES_PENDIENTES, "No está al día con: RUT, ICA."),
        (AlertCode.PRESTAMO_INFORMAL, "El negocio tiene deudas con un prestamista informal (gota a gota)."),
        (AlertCode.NEGOCIO_INFORMAL, "El negocio no está registrado en la Cámara de Comercio."),
        (AlertCode.PERDIDA_ALTA, "Pérdidas estimadas: $20 a $50 millones."),
        (AlertCode.NIT_DUPLICADO, "Mismo NIT reportado desde otro teléfono: XYZ"),
    )
    with session_factory() as db:
        add(db, "NEG", ethnicity="AFRO", alerts=alerts, business={"name": "Tienda", "operating_status": "CERRADO_TEMPORAL"} | reserved)
        add(db, "CASA", ethnicity="INDIGENA")
        book = export(db, tmp_path / "prioridades.xlsx")
    everything = "\n".join(str(cell.value) for cell in every_cell(book)).lower()
    secrets = {
        "900123456", "nit", "rut", "ica", "gota", "prestamista", "cámara", "registrado", "mercantil", "ventas", "millones",
        "billetera", "sociedad", "obligaciones", "deudas", "afro", "indígena", "indigena",
    }  # fmt: skip
    assert not secrets & set(re.findall(r"\w+", everything))
    assert "parece reportado desde otro teléfono" in everything


def test_lo_que_escribe_un_ciudadano_no_rompe_el_archivo_ni_se_vuelve_formula(session_factory, tmp_path):
    attack = '=HYPERLINK("http://malo.example","Clic aquí")'
    with session_factory() as db:
        add(db, "ATAQUE", citizen_name=attack, address_text="=1+1", municipality="Cali\x0b", injured=True)
        add(db, "LARGA", address_text="Vereda El Retiro\n" * 200)
        add(db, "NEGOCIO", business={"name": attack, "operating_status": "NORMAL"})
        book = export(db, tmp_path / "prioridades.xlsx")
    assert not [cell.coordinate for cell in every_cell(book) if cell.data_type == "f"]
    home, long_address = rows(book["Viviendas"])
    assert (home["Quién reporta"], home["Dirección o vereda"], home["Municipio"]) == (attack, "=1+1", "Cali")
    assert long_address["Código"] == "LARGA"
    assert max(row.height for row in book["Viviendas"].row_dimensions.values() if row.height) <= excel.MAX_HEIGHT


def test_avisa_si_la_misma_cedula_tiene_varios_reportes_del_mismo_tipo(session_factory, tmp_path):
    with session_factory() as db:
        add(db, "UNO", citizen_document_id="1088")
        add(db, "DOS", citizen_document_id="1088", alerts=((AlertCode.FOTO_REPETIDA, "Foto idéntica en reporte(s) id: 1"),))
        add(db, "TIENDA", citizen_document_id="1088", business={"operating_status": "NORMAL"})
        add(db, "SINDOC", citizen_document_id=None, alerts=((AlertCode.SIN_DOCUMENTO, None),))
        add(db, "SINDOC2", citizen_document_id=None)
        book = export(db, tmp_path / "prioridades.xlsx")
    review = {r["Código"]: r["Por revisar"] for sheet in SHEETS[:3] for r in rows(book[sheet])}
    assert review["UNO"] == "Misma cédula en DOS"
    assert review["DOS"] == "Misma cédula en UNO. Una foto es idéntica a la de otro reporte"
    assert not review["TIENDA"]  # tener casa y negocio no es un duplicado
    assert review["SINDOC"] == "No tiene documento" and not review["SINDOC2"]


def test_sin_reportes_tambien_abre(session_factory, tmp_path):
    with session_factory() as db:
        book = export(db, tmp_path / "prioridades.xlsx")
    assert [book[name]["A5"].value for name in SHEETS[:3]] == ["No hay casos"] * 3


# --------------------------------------------------------------------------- el comando


@pytest.fixture
def run(settings, monkeypatch):
    monkeypatch.setattr(command, "get_settings", lambda: settings)
    return command.main


def test_comando_arma_el_excel_y_guarda_las_evaluaciones(run, settings, session_factory, capsys):
    with session_factory() as db:
        add(db, "UNO", injured=True)
        add(db, "DOS", injured=None)
        db.commit()
    assert run([]) == 0
    printed = capsys.readouterr().out
    assert "Viviendas: 2 (1 en Inmediata). Por llamar: 1" in printed and "Negocios: 0 (sin casos en la fila)" in printed
    assert "PERSONA" not in printed  # la consola no muestra datos personales
    [file] = (settings.MEDIA_DIR.parent / "priorizacion").iterdir()
    assert file.name.startswith("GeoAid_prioridades_2") and load_workbook(file).sheetnames == SHEETS

    assert run(["--salida", str(file)]) == 1  # ahí pueden estar las decisiones de la entidad: no se pisa
    assert run(["--salida", str(file.with_name("otro.xlsx"))]) == 0
    with session_factory() as db:
        assert db.query(PriorityAssessment).count() == 2  # la segunda corrida no repitió nada


def test_comando_sin_base_de_datos_lo_explica(run, capsys):
    assert run([]) == 1
    assert "alembic upgrade head" in capsys.readouterr().err
