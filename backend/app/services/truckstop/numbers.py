"""The loadNumber sent to Truckstop: the load owner's agent code + their counter, (Chris, code 22: 22001, 22002 ...), or, for a
load without an owner, the organization's settings (mapping.truckstop_load_number)."""
from sqlalchemy import select
from ...models import Organization, OrganizationMember, TruckstopIntegration, TruckstopPostedLoad
from .mapping import series_number, truckstop_load_number


def series_of(db, org_id) -> int | None:
    return db.scalar(select(Organization.load_series).where(Organization.id == org_id))


def member_series(db, org_id) -> dict:
    """user_id -> series, for every person in the organization who has one."""
    return {uid: s for uid, s in db.execute(select(OrganizationMember.user_id, OrganizationMember.load_series)
                                             .where(OrganizationMember.org_id == org_id)) if s}


def number_for(load, mapping_cfg: dict | None, org_series: int | None, people: dict) -> str:
    style = (mapping_cfg or {}).get("load_number_style") or "auto"
    series = people.get(load.owner_user_id) if load.owner_user_id else None
    if style != "prefixed" and series and load.owner_seq:
        return series_number(series, load.owner_seq)
    return truckstop_load_number(load.org_id, load.internal_load_id, mapping_cfg, org_series)


def load_number(db, load, mapping_cfg: dict | None = None) -> str:
    """A load live on Truckstop keeps the number it was posted with (updates never renumber it); otherwise its number."""
    posted = db.scalar(select(TruckstopPostedLoad.payload).where(TruckstopPostedLoad.load_id == load.id,
                                                                 TruckstopPostedLoad.deleted_at.is_(None)))
    if posted and posted.get("loadNumber"):
        return str(posted["loadNumber"])
    if mapping_cfg is None:
        integ = db.scalar(select(TruckstopIntegration).where(TruckstopIntegration.org_id == load.org_id))
        mapping_cfg = integ.mapping_config if integ else None
    return number_for(load, mapping_cfg, series_of(db, load.org_id), member_series(db, load.org_id))
