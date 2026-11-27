"""Rechte pro Kamera. Sie ergeben sich aus den Gruppen-Freigaben des Benutzers; Administratoren haben alle."""

from dataclasses import dataclass

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from .db import now
from .i18n import _
from .models import Camera, CameraGroup, User

# Die Texte sind die englischen Vorlagen, übersetzt wird erst beim Ausliefern (labels()).
PERMISSIONS = {
    "live": "View live video",
    "audio": "Listen to audio",
    "playback": "View recordings",
    "export": "Export recordings",
    "approve": "Approve other people's exports",
    "ptz": "Pan and zoom the camera",
    "control": "Operate light, siren and alarm",
    "arm": "Arm and disarm the system",
    "talk": "Talk through the camera",
    "review": "Acknowledge and keep events",
    "configure": "Configure the camera",
}


def labels() -> dict[str, str]:
    """Die Bezeichnungen der Rechte in der Sprache der laufenden Anfrage."""
    return {k: _(v) for k, v in PERMISSIONS.items()}


@dataclass
class CamAccess:
    permissions: set[str]
    history_hours: int  # 0 = unbegrenzt

    def earliest(self) -> float:
        return now() - self.history_hours * 3600 if self.history_hours else 0.0


def access_map(db: Session, user: User) -> dict[int, CamAccess]:
    """Alle Kameras, auf die der Benutzer irgendein Recht hat."""
    if user.role == "admin":
        return {cid: CamAccess(set(PERMISSIONS), 0) for cid in db.scalars(select(Camera.id))}
    out: dict[int, CamAccess] = {}
    for grant in user.grants:
        group = db.get(CameraGroup, grant.group_id)
        if not group or not grant.permissions:
            continue
        for cam in group.cameras:
            perms = set(grant.permissions) & set(PERMISSIONS)
            prev = out.get(cam.id)
            if prev is None:
                out[cam.id] = CamAccess(perms, grant.history_hours)
                continue
            # Die Rückblick-Grenze gilt nur für Freigaben, die überhaupt Aufnahmen erlauben.
            if "playback" in perms:
                if "playback" not in prev.permissions:
                    prev.history_hours = grant.history_hours
                elif prev.history_hours and grant.history_hours:
                    prev.history_hours = max(prev.history_hours, grant.history_hours)
                else:
                    prev.history_hours = 0
            prev.permissions |= perms
    return out


def cameras_with(db: Session, user: User, perm: str) -> dict[int, CamAccess]:
    return {cid: a for cid, a in access_map(db, user).items() if perm in a.permissions}


def has(db: Session, user: User, camera_id: int, perm: str) -> bool:
    a = access_map(db, user).get(camera_id)
    return bool(a and perm in a.permissions)


def require(db: Session, user: User, camera_id: int, perm: str) -> CamAccess:
    a = access_map(db, user).get(camera_id)
    if not a:
        # Nicht verraten, dass es die Kamera gibt.
        raise HTTPException(404, _("This camera does not exist."))
    if perm not in a.permissions:
        raise HTTPException(403, _("You do not have the “{perm}” permission for this camera.", perm=_(PERMISSIONS[perm])))
    return a


def get_camera(db: Session, user: User, camera_id: int, perm: str) -> tuple[Camera, CamAccess]:
    a = require(db, user, camera_id, perm)
    return db.get(Camera, camera_id), a
