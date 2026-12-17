"""The loadNumber this organization sends to Truckstop (mapping.truckstop_load_number with its settings and series)."""
from sqlalchemy import select
from ...models import Organization, TruckstopIntegration
from .mapping import truckstop_load_number


def series_of(db, org_id) -> int | None:
    return db.scalar(select(Organization.load_series).where(Organization.id == org_id))


def load_number(db, org_id, internal_load_id: str, mapping_cfg: dict | None = None) -> str:
    if mapping_cfg is None:
        integ = db.scalar(select(TruckstopIntegration).where(TruckstopIntegration.org_id == org_id))
        mapping_cfg = integ.mapping_config if integ else None
    return truckstop_load_number(org_id, internal_load_id, mapping_cfg, series_of(db, org_id))
