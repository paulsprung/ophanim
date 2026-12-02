"""Notzugang für ausgesperrte Administratoren: python -m ophanim.reset_admin <benutzername>"""

import sys

from sqlalchemy import delete, select

from .config import settings
from .db import init_db, now, session
from .i18n import _, in_lang


def main() -> None:
    if len(sys.argv) != 2:
        # Vor init_db gibt es womöglich noch keine Einstellungen, deshalb die Sprache der Installation.
        sys.exit(in_lang(settings.language, "Usage: python -m ophanim.reset_admin <username>"))
    init_db()
    from . import audit
    from .api.auth import revoke_everything
    from .models import Invite, User
    from .security import new_token, sha256

    with session() as db:
        u = db.scalar(select(User).where(User.username == sys.argv[1].lower()))
        if not u:
            sys.exit(_("This user does not exist."))
        u.enabled, u.expires_at, u.role, u.totp_secret, u.recovery_codes = True, None, "admin", None, []
        # Das alte Passwort gilt nicht mehr. Sonst käme, wer es kennt, jetzt ohne zweiten Faktor hinein.
        u.password_hash = None
        u.locked_until, u.failed_logins = 0, 0
        u.passkeys.clear()
        revoke_everything(db, u.id)
        db.execute(delete(Invite).where(Invite.user_id == u.id))
        token = new_token()
        db.add(Invite(token_hash=sha256(token), user_id=u.id, expires_at=now() + 3600))
        name = u.username
    audit.log("system", "", "2fa_reset", name, _("Emergency access from the command line"))
    print(_("Valid for one hour: {url}", url=f"{settings.public_url}/invite/{token}"))


if __name__ == "__main__":
    main()
