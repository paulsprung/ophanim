"""Bekannte Personen für die Gesichtserkennung. Nur Administratoren.

Eine Person lässt sich nur mit bestätigter Einwilligung anlegen. Wer sie bestätigt hat und wann, steht an der Person und
im Protokoll. Gesichter kommen aus hochgeladenen Fotos oder aus dem Standbild eines Ereignisses."""

import asyncio

from fastapi import APIRouter, Depends, HTTPException, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import select, update

from .. import appsettings, audit
from ..config import settings
from ..i18n import _
from ..models import Camera, Event, FaceSample, Person
from ..security import Ctx, admin, fresh_admin
from ..services.faces import FaceError
from ..services.faces import engine as faces
from ..services.media import decode_image

router = APIRouter(prefix="/api/people")

MAX_SAMPLES = 20  # mehr Fotos machen die Erkennung nicht besser, nur den Vergleich langsamer
MAX_UPLOAD = 12 * 1024 * 1024


def _person(c: Ctx, pid: int) -> Person:
    p = c.db.get(Person, pid)
    if not p:
        raise HTTPException(404, _("This person does not exist."))
    return p


def _dict(p: Person) -> dict:
    return {
        "id": p.id, "name": p.name, "consent_at": p.consent_at, "consent_by": p.consent_by, "consent_note": p.consent_note,
        "created_at": p.created_at, "last_seen": p.last_seen, "last_camera": p.last_camera,
        "samples": [{"id": s.id, "source": s.source, "created_at": s.created_at} for s in p.samples],
    }


def _name(name: str) -> str:
    name = name.strip()
    if not name or not name.isprintable():
        raise HTTPException(400, _("Enter a name without line breaks."))
    return name[:120]


@router.get("")
def people(c: Ctx = Depends(admin)):
    cams = c.db.scalars(select(Camera).where(Camera.face_recognition.is_(True)).order_by(Camera.position, Camera.name))
    return {
        "enabled": bool(appsettings.get("faces_enabled")),
        "engine": faces.status(),
        "cameras": [{"id": cam.id, "name": cam.name} for cam in cams],
        "people": [_dict(p) for p in c.db.scalars(select(Person).order_by(Person.name))],
    }


class PersonIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    consent: bool = False
    consent_note: str = Field("", max_length=300)


@router.post("")
def create_person(body: PersonIn, c: Ctx = Depends(fresh_admin)):
    # Ohne Einwilligung kein Eintrag: Das Gesetz verlangt sie für biometrische Daten (Art. 9 DSGVO).
    if not body.consent:
        raise HTTPException(400, _("Confirm that this person has explicitly consented."))
    p = Person(name=_name(body.name), consent_by=c.user.username, consent_note=body.consent_note.strip())
    c.db.add(p)
    c.db.commit()
    audit.by(c, "person_created", p.name, _("Consent: {note}", note=p.consent_note or "-"))
    return _dict(p)


class PersonUpdate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    consent_note: str = Field("", max_length=300)


@router.put("/{pid}")
def update_person(pid: int, body: PersonUpdate, c: Ctx = Depends(fresh_admin)):
    p = _person(c, pid)
    p.name, p.consent_note = _name(body.name), body.consent_note.strip()
    c.db.commit()
    audit.by(c, "person_updated", p.name)
    return _dict(p)


@router.delete("/{pid}")
def delete_person(pid: int, c: Ctx = Depends(fresh_admin)):
    """Widerruf der Einwilligung: Gesichter und alle Zuordnungen in Ereignissen verschwinden."""
    p = _person(c, pid)
    name = p.name
    c.db.execute(update(Event).where(Event.person_id == pid).values(person_id=None, person_score=0))
    c.db.delete(p)
    c.db.commit()
    faces.reload()
    audit.by(c, "person_deleted", name)
    return {"ok": True}


async def _store(c: Ctx, p: Person, img, source: str) -> dict:
    """Rechnet im Hintergrund, schreibt dann im Anfrage-Thread: Die Datenbanksitzung bleibt in einem Thread."""
    if len(p.samples) >= MAX_SAMPLES:
        raise HTTPException(400, _("A person can have at most {n} photos. Remove one first.", n=MAX_SAMPLES))
    try:
        vec, thumb = await asyncio.to_thread(faces.enroll, img)
    except FaceError as e:
        raise HTTPException(400, str(e)) from None
    s = FaceSample(person_id=p.id, embedding=vec, thumb=thumb, source=source)
    c.db.add(s)
    c.db.commit()
    c.db.refresh(p)
    faces.reload()
    return _dict(p)


@router.post("/{pid}/samples")
async def add_photo(pid: int, file: UploadFile, c: Ctx = Depends(fresh_admin)):
    p = _person(c, pid)
    raw = await file.read(MAX_UPLOAD + 1)
    if len(raw) > MAX_UPLOAD:
        raise HTTPException(400, _("The image can be at most 12 MB."))
    img = await asyncio.to_thread(decode_image, raw, ("jpeg", "png"))
    if img is None:
        raise HTTPException(400, _("The file is not a readable image. PNG and JPEG are allowed."))
    out = await _store(c, p, img, "upload")
    audit.by(c, "face_added", p.name, _("Photo"))
    return out


@router.post("/{pid}/samples/from-event/{eid}")
async def add_from_event(pid: int, eid: int, c: Ctx = Depends(fresh_admin)):
    p = _person(c, pid)
    e = c.db.get(Event, eid)
    path = settings.snapshots_dir / e.snapshot if e and e.snapshot else None
    if not path or not path.exists():
        raise HTTPException(404, _("This event has no image."))
    img = await asyncio.to_thread(decode_image, path.read_bytes())
    if img is None:
        raise HTTPException(400, _("The event image cannot be read."))
    out = await _store(c, p, img, "event")
    audit.by(c, "face_added", p.name, _("Event {id}", id=eid))
    return out


@router.get("/{pid}/samples/{sid}.jpg")
def sample_image(pid: int, sid: int, c: Ctx = Depends(admin)):
    s = c.db.get(FaceSample, sid)
    if not s or s.person_id != pid:
        raise HTTPException(404, _("This photo does not exist."))
    return Response(s.thumb, media_type="image/jpeg", headers={"Cache-Control": "private, no-store"})


@router.delete("/{pid}/samples/{sid}")
def delete_sample(pid: int, sid: int, c: Ctx = Depends(fresh_admin)):
    p = _person(c, pid)
    s = c.db.get(FaceSample, sid)
    if not s or s.person_id != pid:
        raise HTTPException(404, _("This photo does not exist."))
    c.db.delete(s)
    c.db.commit()
    c.db.refresh(p)
    faces.reload()
    audit.by(c, "face_removed", p.name)
    return _dict(p)
