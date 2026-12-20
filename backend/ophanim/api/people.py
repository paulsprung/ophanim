"""Bekannte Personen für die Gesichtserkennung. Nur Administratoren.

Eine Person lässt sich nur mit bestätigter Einwilligung anlegen. Wer sie bestätigt hat und wann, steht an der Person und
im Protokoll. Gesichter kommen aus hochgeladenen Fotos oder aus dem Standbild eines Ereignisses."""

import asyncio
import base64
import io
from collections import defaultdict

import numpy as np
import qrcode
import qrcode.image.svg
from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.orm import Session, object_session

from .. import appsettings, audit
from ..config import settings
from ..db import get_db, now
from ..i18n import _
from ..models import Camera, Event, FaceSample, Person, User
from ..security import Ctx, RateLimiter, admin, client_ip, fresh_admin, net_key, new_token, sha256
from ..services.faces import MATCH, POSES, FaceError, pose
from ..services.faces import engine as faces
from ..services.media import PHONE_PIXELS, decode_image, decode_pool, decode_untrusted

router = APIRouter(prefix="/api/people")
# Einlernen mit dem Handy: ohne Anmeldung, nur mit dem Einmal-Link.
enroll_router = APIRouter(prefix="/api/enroll")
ENROLL_MINUTES = 15
# Unbekannte oder abgelaufene Links: streng je Netz, damit niemand Links durchprobiert.
enroll_bad_limiter = RateLimiter(30, 900)
# Gültige Links: je Link. Ein Handy schickt etwa zwei Bilder pro Sekunde, solange es sucht. Das bremst weder das Handy
# noch teilt es sich das Kontingent mit anderen Geräten im selben Netz.
enroll_burst_limiter = RateLimiter(30, 10)  # im Mittel drei Anfragen pro Sekunde
enroll_link_limiter = RateLimiter(2000, ENROLL_MINUTES * 60)  # insgesamt je Link
MAX_FRAME = 4 * 1024 * 1024
MAX_MISMATCHES = 3  # so viele Bilder mit einem fremden Gesicht, dann endet der Link
ENROLL_USER = "enroll-link"  # so steht das Handy im Protokoll: Wer den Link hat, ist nicht angemeldet

MAX_SAMPLES = 20  # mehr Fotos machen die Erkennung nicht besser, nur den Vergleich langsamer
MAX_UPLOAD = 12 * 1024 * 1024
# Je Person nur ein Schreibvorgang auf einmal. Sonst überholen sich gleichzeitige Bilder bei Höchstzahl und Blickrichtung.
_person_locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)


def _person(c: Ctx, pid: int) -> Person:
    p = c.db.get(Person, pid)
    if not p:
        raise HTTPException(404, _("This person does not exist."))
    return p


def ref(p: Person | int) -> str:
    """So steht eine Person im Protokoll: nur mit ihrer Nummer, nie mit dem Namen. Das Protokoll lesen auch Prüfer und
    KI-Schlüssel, und es bleibt nach dem Widerruf noch lange stehen. Administratoren zeigt die Oberfläche den Namen dazu.
    Absichtlich nicht übersetzt, damit die Oberfläche die Nummer in jeder Sprache findet."""
    return f"person #{p if isinstance(p, int) else p.id}"


def _approved(p: Person) -> list[np.ndarray]:
    return [np.frombuffer(s.embedding, np.float32) for s in p.samples if s.approved]


def _names(db: Session) -> dict[str, str]:
    """Anzeigenamen je Benutzername, damit die Oberfläche „von Paul Sprung“ statt „von admin“ schreibt."""
    return {u: d for u, d in db.execute(select(User.username, User.display_name)).all() if d}


def _dict(p: Person, names: dict[str, str] | None = None) -> dict:
    if names is None:
        db = object_session(p)
        names = _names(db) if db is not None and p.consent_by else {}
    return {
        "id": p.id, "name": p.name, "consent_at": p.consent_at, "consent_by": p.consent_by,
        "consent_by_display": names.get(p.consent_by, p.consent_by), "consent_note": p.consent_note,
        "created_at": p.created_at, "last_seen": p.last_seen, "last_camera": p.last_camera, "self_consent_at": p.self_consent_at,
        "consent_pending": p.consent_pending, "signed": p.signature is not None,
        "samples": [{"id": s.id, "source": s.source, "created_at": s.created_at, "approved": s.approved} for s in p.samples],
        "enroll": {"expires_at": p.enroll_expires, "poses": list(p.enroll_poses or [])} if p.enroll_hash and p.enroll_expires > now() else None,
    }


def _name(name: str) -> str:
    name = name.strip()
    if not name or not name.isprintable():
        raise HTTPException(400, _("Enter a name without line breaks."))
    return name[:120]


@router.get("")
def people(c: Ctx = Depends(admin)):
    cams = c.db.scalars(select(Camera).where(Camera.face_recognition.is_(True)).order_by(Camera.position, Camera.name))
    names = _names(c.db)
    return {
        "enabled": bool(appsettings.get("faces_enabled")),
        "engine": faces.status(),
        "cameras": [{"id": cam.id, "name": cam.name} for cam in cams],
        "people": [_dict(p, names) for p in c.db.scalars(select(Person).order_by(Person.name))],
    }


class PersonIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    consent: bool = False
    consent_note: str = Field("", max_length=300)
    # Statt der Bestätigung durch den Administrator unterschreibt die Person selbst auf ihrem Handy.
    sign_on_phone: bool = False


@router.post("")
def create_person(body: PersonIn, c: Ctx = Depends(fresh_admin)):
    # Ohne Einwilligung keine Gesichtsdaten: Das Gesetz verlangt sie für biometrische Daten (Art. 9 DSGVO).
    # Entweder bestätigt der Administrator, dass sie vorliegt, oder die Person unterschreibt selbst über den Handy-Link.
    if not body.consent and not body.sign_on_phone:
        raise HTTPException(400, _("Confirm that this person has explicitly consented."))
    if body.sign_on_phone:
        p = Person(name=_name(body.name), consent_pending=True, consent_by="", consent_note="")
    else:
        p = Person(name=_name(body.name), consent_by=c.user.username, consent_note=body.consent_note.strip())
    c.db.add(p)
    c.db.commit()
    audit.by(c, "person_created", ref(p), _("Consent pending, the person signs on their phone") if p.consent_pending
             else _("Consent: {note}", note=p.consent_note or "-"))
    return _dict(p)


class PersonUpdate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    consent_note: str = Field("", max_length=300)


@router.put("/{pid}")
def update_person(pid: int, body: PersonUpdate, c: Ctx = Depends(fresh_admin)):
    p = _person(c, pid)
    p.name, p.consent_note = _name(body.name), body.consent_note.strip()
    c.db.commit()
    audit.by(c, "person_updated", ref(p))
    return _dict(p)


@router.delete("/{pid}")
def delete_person(pid: int, c: Ctx = Depends(fresh_admin)):
    """Widerruf der Einwilligung: Gesichter und alle Zuordnungen in Ereignissen verschwinden. Das Protokoll kannte den
    Namen nie, dort bleibt nur die Nummer."""
    p = _person(c, pid)
    c.db.execute(update(Event).where(Event.person_id == pid).values(person_id=None, person_score=0))
    c.db.delete(p)
    c.db.commit()
    faces.reload()
    audit.by(c, "person_deleted", ref(pid))
    return {"ok": True}


async def _store(c: Ctx, p: Person, img, source: str) -> dict:
    """Rechnet im Hintergrund, schreibt dann im Anfrage-Thread: Die Datenbanksitzung bleibt in einem Thread.

    Hat die Person schon freigegebene Fotos, muss das neue Gesicht zu ihnen passen. Sonst landet das größte Gesicht eines
    beliebigen Bildes unter ihrem Namen, etwa ein Passant aus einem Ereignis. Beim ersten Foto bleibt es Sache des
    Administrators, das richtige zu wählen."""
    if p.consent_pending:
        raise HTTPException(409, _("This person has not signed the consent yet."))
    if len(p.samples) >= MAX_SAMPLES:
        raise HTTPException(400, _("A person can have at most {n} photos. Remove one first.", n=MAX_SAMPLES))
    try:
        vec, thumb = await asyncio.to_thread(faces.enroll, img)
    except FaceError as e:
        raise HTTPException(400, str(e)) from None
    async with _person_locks[p.id]:
        # Während gerechnet wurde, kann ein anderes Foto dazugekommen sein: erst jetzt verbindlich zählen.
        c.db.refresh(p)
        if len(p.samples) >= MAX_SAMPLES:
            raise HTTPException(400, _("A person can have at most {n} photos. Remove one first.", n=MAX_SAMPLES))
        known = _approved(p)
        if known and max(float(k @ np.frombuffer(vec, np.float32)) for k in known) < MATCH:
            raise HTTPException(400, _("This face does not match the other photos of this person."))
        s = FaceSample(person_id=p.id, embedding=vec, thumb=thumb, source=source, approved=True)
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
    img = await decode_untrusted(raw, ("jpeg", "png"))
    if img is None:
        raise HTTPException(400, _("The file is not a readable image. PNG and JPEG are allowed."))
    out = await _store(c, p, img, "upload")
    audit.by(c, "face_added", ref(p), _("Photo"))
    return out


@router.post("/{pid}/samples/from-event/{eid}")
async def add_from_event(pid: int, eid: int, c: Ctx = Depends(fresh_admin)):
    p = _person(c, pid)
    e = c.db.get(Event, eid)
    path = settings.snapshots_dir / e.snapshot if e and e.snapshot else None
    if not path or not path.exists():
        raise HTTPException(404, _("This event has no image."))
    img = await decode_untrusted(await asyncio.to_thread(path.read_bytes))
    if img is None:
        raise HTTPException(400, _("The event image cannot be read."))
    out = await _store(c, p, img, "event")
    audit.by(c, "face_added", ref(p), _("Event {id}", id=eid))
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
    pending = not s.approved
    c.db.delete(s)
    c.db.commit()
    c.db.refresh(p)
    faces.reload()
    audit.by(c, "face_removed", ref(p), _("Not approved") if pending else "")
    return _dict(p)


class ApproveIn(BaseModel):
    ids: list[int] | None = Field(None, max_length=MAX_SAMPLES * 2)  # leer: alle wartenden Fotos


@router.post("/{pid}/samples/approve")
def approve_samples(pid: int, body: ApproveIn, c: Ctx = Depends(fresh_admin)):
    """Fotos vom Handy freigeben. Erst danach erkennt das System die Person damit. Ablehnen heißt löschen (DELETE)."""
    p = _person(c, pid)
    waiting = [s for s in p.samples if not s.approved]
    if body.ids is not None:
        want = set(body.ids)
        if not want <= {s.id for s in waiting}:
            raise HTTPException(404, _("This photo does not exist or is already approved."))
        waiting = [s for s in waiting if s.id in want]
    if not waiting:
        raise HTTPException(400, _("No photos are waiting for approval."))
    for s in waiting:
        s.approved = True
    c.db.commit()
    c.db.refresh(p)
    faces.reload()
    audit.by(c, "faces_approved", ref(p), _("{n} photos from the phone", n=len(waiting)))
    return _dict(p)


# ---------------------------------------------------------------- Einlernen mit dem Handy


@router.post("/{pid}/enroll-link")
def create_enroll_link(pid: int, c: Ctx = Depends(fresh_admin)):
    """Einmal-Link für das Handy der Person, als Adresse und QR-Code. Ein neuer Link ersetzt den alten."""
    p = _person(c, pid)
    if not faces.available:
        raise HTTPException(409, faces.error or _("Face recognition is not available on this server."))
    token = new_token()
    p.enroll_hash, p.enroll_expires, p.enroll_poses = sha256(token), now() + ENROLL_MINUTES * 60, []
    p.enroll_anchor, p.enroll_mismatches = None, 0
    c.db.commit()
    url = f"{settings.public_url}/enroll/{token}"
    buf = io.BytesIO()
    qrcode.make(url, image_factory=qrcode.image.svg.SvgPathImage, box_size=12, border=2).save(buf)
    audit.by(c, "enroll_link_created", ref(p), _("Valid for {n} minutes", n=ENROLL_MINUTES))
    return {"url": url, "qr": "data:image/svg+xml;base64," + base64.b64encode(buf.getvalue()).decode(), "expires_at": p.enroll_expires}


@router.delete("/{pid}/enroll-link")
def revoke_enroll_link(pid: int, c: Ctx = Depends(fresh_admin)):
    p = _person(c, pid)
    active = bool(p.enroll_hash and p.enroll_expires > now())
    p.enroll_hash, p.enroll_expires, p.enroll_anchor = "", 0, None
    c.db.commit()
    if active:
        audit.by(c, "enroll_link_revoked", ref(p))
    return _dict(p)


def _enrolling(db: Session, token: str, request: Request) -> Person:
    digest = sha256(token) if token else ""
    p = db.scalar(select(Person).where(Person.enroll_hash == digest)) if digest else None
    if not p or p.enroll_expires < now():
        enroll_bad_limiter.check(net_key(client_ip(request)))
        raise HTTPException(404, _("The link has expired or has already been used. Ask an administrator for a new one."))
    enroll_burst_limiter.check(digest)
    enroll_link_limiter.check(digest)
    return p


def _enroll_state(p: Person) -> dict:
    # Die Einwilligung gilt für diesen Link: Ein neuer Link fragt erneut.
    consented = bool(p.self_consent_at and p.self_consent_at >= p.enroll_expires - ENROLL_MINUTES * 60)
    return {"name": p.name, "org": appsettings.get("org_name"), "consented": consented,
            "poses": list(p.enroll_poses or []), "needed": list(POSES), "expires_at": p.enroll_expires}


@enroll_router.get("/{token}")
def enroll_info(token: str, request: Request, db: Session = Depends(get_db, scope="function")):
    return _enroll_state(_enrolling(db, token, request))


class ConsentIn(BaseModel):
    consent: bool
    signature: str = Field("", max_length=400_000)  # data:image/png;base64,…, mit dem Finger gezeichnet


def _signature(data_url: str) -> bytes:
    """Prüft die Unterschrift: ein echtes PNG mit genug Strich. Gespeichert wird es neu kodiert, nie die Datei des Handys."""
    import cv2
    import numpy as np

    prefix = "data:image/png;base64,"
    try:
        raw = base64.b64decode(data_url[len(prefix):], validate=True) if data_url.startswith(prefix) else b""
    except ValueError:
        raw = b""
    # Im eigenen kleinen Thread-Vorrat für fremde Bilder und mit der kleineren Grenze für Handybilder.
    img = decode_pool.submit(decode_image, raw, ("png",), PHONE_PIXELS).result() if raw else None
    if img is None:
        raise HTTPException(400, _("Sign in the field with your finger."))
    # Ein Antippen ist keine Unterschrift: genug Strich und eine gewisse Breite, unabhängig von der Pixeldichte des Handys.
    dark = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) < 128
    ink = int(dark.sum())
    cols = np.flatnonzero(dark.any(axis=0))
    width = int(cols[-1] - cols[0] + 1) if len(cols) else 0
    if ink < 120 or width < 60 or width < img.shape[1] * 0.25:
        raise HTTPException(400, _("The signature is too short. Sign in the field with your finger."))
    if img.shape[1] > 900:
        img = cv2.resize(img, (900, int(img.shape[0] * 900 / img.shape[1])), interpolation=cv2.INTER_AREA)
    return cv2.imencode(".png", img)[1].tobytes()


@enroll_router.post("/{token}/consent")
def enroll_consent(token: str, body: ConsentIn, request: Request, db: Session = Depends(get_db, scope="function")):
    """Die Person willigt selbst ein, auf ihrem eigenen Gerät, mit Unterschrift. Das ist der Nachweis der Einwilligung."""
    p = _enrolling(db, token, request)
    if not body.consent:
        raise HTTPException(400, _("Without your consent nothing is stored."))
    p.signature = _signature(body.signature)
    p.self_consent_at = now()
    if p.consent_pending:
        p.consent_pending, p.consent_at, p.consent_note = False, p.self_consent_at, _("Signed on their own phone")
    db.commit()
    audit.log(ENROLL_USER, client_ip(request), "face_consent", ref(p), _("Signed on their own device"))
    return _enroll_state(p)


@router.get("/{pid}/signature.png")
def signature_image(pid: int, c: Ctx = Depends(admin)):
    p = _person(c, pid)
    if not p.signature:
        raise HTTPException(404, _("This person has not signed on a phone."))
    return Response(p.signature, media_type="image/png", headers={"Cache-Control": "private, no-store"})


@enroll_router.post("/{token}/frame")
async def enroll_frame(token: str, file: UploadFile, request: Request, db: Session = Depends(get_db, scope="function")):
    """Ein Bild aus der Frontkamera. Gelernt wird es nur, wenn das Gesicht groß genug ist und aus einer neuen Richtung kommt."""
    p = _enrolling(db, token, request)
    state = _enroll_state(p)
    if not state["consented"]:
        raise HTTPException(403, _("Confirm your consent first."))
    raw = await file.read(MAX_FRAME + 1)
    if len(raw) > MAX_FRAME:
        raise HTTPException(400, _("The image can be at most 4 MB."))
    img = await decode_untrusted(raw, ("jpeg", "png"), PHONE_PIXELS)
    if img is None:
        raise HTTPException(400, _("The file is not a readable image. PNG and JPEG are allowed."))
    link = p.enroll_hash
    try:
        vec, thumb, face = await asyncio.to_thread(faces.enroll_face, img, 80)
    except FaceError as e:
        return {**state, "accepted": False, "pose": None, "hint": str(e)}
    seen = pose(face)
    if seen is None:
        return {**state, "accepted": False, "pose": None, "hint": _("Hold still for a moment.")}
    async with _person_locks[p.id]:
        # Alles ab hier gilt für den Stand nach dem Rechnen: Ein gleichzeitiges Bild, ein neuer oder widerrufener Link
        # und die Höchstzahl werden erst jetzt verbindlich geprüft.
        db.refresh(p)
        if p.enroll_hash != link or p.enroll_expires < now():
            raise HTTPException(404, _("The link has expired or has already been used. Ask an administrator for a new one."))
        state = _enroll_state(p)
        if seen in state["poses"]:
            return {**state, "accepted": False, "pose": seen, "hint": ""}
        if p.enroll_anchor is None and seen != "center":
            # Das erste Bild geradeaus legt fest, wessen Gesicht dieser Link einlernt.
            return {**state, "accepted": False, "pose": None, "hint": _("Look straight at the camera first.")}
        if len(p.samples) >= MAX_SAMPLES:
            raise HTTPException(400, _("A person can have at most {n} photos. Remove one first.", n=MAX_SAMPLES))
        if not _same_face(p, vec):
            return _mismatch(db, p, state, request)
        if p.enroll_anchor is None:
            p.enroll_anchor = vec
        # Wartet auf die Freigabe durch einen Administrator, erst dann erkennt das System die Person damit.
        db.add(FaceSample(person_id=p.id, embedding=vec, thumb=thumb, source="phone", approved=False))
        p.enroll_poses = [*state["poses"], seen]
        done = set(p.enroll_poses) >= set(POSES)
        if done:
            p.enroll_hash, p.enroll_expires, p.enroll_anchor = "", 0, None
        db.commit()
    if done:
        audit.log(ENROLL_USER, client_ip(request), "face_added", ref(p),
                  _("Phone, {n} directions, waiting for approval", n=len(POSES)))
    return {**_enroll_state(p), "accepted": True, "pose": seen, "hint": "", "done": done}


def _same_face(p: Person, vec: bytes) -> bool:
    """Zeigt das Bild dasselbe Gesicht? Maßstab ist das erste Bild geradeaus dieses Links. Fürs erste Bild selbst sind es
    die freigegebenen Fotos, die die Person schon hat. So lernt ein Link genau ein Gesicht ein. Hat die Person noch keine,
    schützt die Freigabe: Fotos vom Handy erkennen erst, wenn ein Administrator sie angesehen und freigegeben hat."""
    v = np.frombuffer(vec, np.float32)
    if p.enroll_anchor is not None:
        return float(np.frombuffer(p.enroll_anchor, np.float32) @ v) >= MATCH
    known = _approved(p)
    return not known or max(float(k @ v) for k in known) >= MATCH


def _mismatch(db: Session, p: Person, state: dict, request: Request) -> dict:
    p.enroll_mismatches = (p.enroll_mismatches or 0) + 1
    if p.enroll_mismatches < MAX_MISMATCHES:
        db.commit()
        return {**state, "accepted": False, "pose": None,
                "hint": _("This is not the same face as before. Only the person named here may use this link.")}
    p.enroll_hash, p.enroll_expires, p.enroll_anchor = "", 0, None
    db.commit()
    audit.log(ENROLL_USER, client_ip(request), "enroll_link_revoked", ref(p),
              _("Closed automatically: {n} photos showed a different face", n=MAX_MISMATCHES))
    raise HTTPException(404, _("This link was closed because the photos showed a different face. Ask an administrator for a new one."))


@enroll_router.post("/{token}/finish")
def enroll_finish(token: str, request: Request, db: Session = Depends(get_db, scope="function")):
    """Vorzeitig fertig, sobald geradeaus und beide Seiten erfasst sind. Der Link gilt danach nicht mehr."""
    p = _enrolling(db, token, request)
    have = set(p.enroll_poses or [])
    if not {"center", "left", "right"} <= have:
        raise HTTPException(400, _("Look straight ahead and turn your head to both sides first."))
    p.enroll_hash, p.enroll_expires, p.enroll_anchor = "", 0, None
    db.commit()
    audit.log(ENROLL_USER, client_ip(request), "face_added", ref(p), _("Phone, {n} directions, waiting for approval", n=len(have)))
    return {"done": True}
