"""Del reporte guardado a las reglas, y del resultado de vuelta a la base de datos."""

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app import content
from app.db.models import PriorityAssessment, Report, ReportStatus, ReportType
from app.priority.rules import RULES_VERSION, Assessment, Business, Home, assess, explain

UNKNOWN_SITUATION = "OTRO"  # "Otra situación": no dice si pueden vivir en la casa


def is_business(report: Report) -> bool:
    return report.report_type == ReportType.NEGOCIO and report.business is not None


def facts_of(report: Report) -> Home | Business:
    if not is_business(report):
        return Home(
            habitability=None if report.habitability == UNKNOWN_SITUATION else report.habitability,
            injured=report.injured,
            services=report.services,
            urgent_need=report.urgent_need,
            income_lost=report.income_lost,
            earners=report.earners,
            zone=report.zone,
            estrato=report.estrato,
            sisben=report.sisben,
            household_size=report.household_size,
            groups=_selected(report.vulnerable_groups),
            insurance=report.insurance,
            damage_level=report.damage_level,
        )
    b = report.business
    asked = b.employees_range not in content.BIZ_ONLY_INCOME_NOT_ASKED
    return Business(
        operating=b.operating_status,
        structural_damage=b.structural_damage,
        injured=report.injured,
        employees=b.employees_range,
        jobs_stopped=b.jobs_at_risk,
        only_income={"SI": True, "NO": False}.get(b.only_income or "") if asked else False,
        insurance=b.insurance,
        reopening=b.reopening_estimate,
        leadership=_selected(b.leadership_groups),
        damage_level=report.damage_level,
    )


def _selected(answer: str | None) -> tuple[str, ...] | None:
    """"NINOS,EMBARAZO" -> ("NINOS", "EMBARAZO"). "NINGUNO" -> (). Sin respuesta -> None."""
    if answer is None:
        return None
    return tuple(value for value in answer.split(",") if value and value != content.NONE_SELECTED)


def who(report: Report) -> str:
    """El sujeto del párrafo: "El hogar de Marta Gómez" o "El negocio Tienda La Esquina"."""
    if is_business(report):
        return f"El negocio {report.business.name}" if report.business.name else "El negocio"
    return f"El hogar de {report.citizen_name}" if report.citizen_name else "El hogar"


def save(report: Report) -> Assessment:
    """Evalúa el reporte y agrega el resultado solo si cambió: lo anterior queda como historial."""
    a = assess(facts_of(report))
    row = {
        "rules_version": RULES_VERSION,
        "level": a.level,
        "danger": a.danger,
        "score": a.score,
        "must_call": a.must_call,
        "explanation": explain(who(report), a),
    }
    last = report.priorities[-1] if report.priorities else None
    if last is None or any(getattr(last, name) != value for name, value in row.items()):
        report.priorities.append(PriorityAssessment(**row))
    return a


def reports_to_rank(db: Session) -> list[Report]:
    """Los reportes enviados, sin los que un revisor rechazó."""
    query = (
        select(Report)
        .options(selectinload(Report.business), selectinload(Report.alerts), selectinload(Report.priorities))
        .where(Report.status.not_in([ReportStatus.BORRADOR, ReportStatus.RECHAZADO]))
        .order_by(Report.id)
    )
    return list(db.scalars(query).all())
