from django.contrib.auth import get_user
from django.test import Client

from apps.governance.services import get_current_family

FAMILY_FORMS = (
    "/app/contas/",
    "/app/categorias/",
    "/app/lancamentos/",
    "/app/planejamento/",
    "/app/sonhos/cofrinhos/",
)


class FamilyFormClient(Client):
    """Envia o campo oculto `family_id` e segue o redirecionamento, como o navegador."""

    def post(self, path, data=None, *args, **kwargs):
        if path.startswith(FAMILY_FORMS):
            kwargs.setdefault("follow", True)
        if path.startswith(FAMILY_FORMS) and "family_id" not in (data or {}):
            family = get_current_family(get_user(self))
            data = {**(data or {}), "family_id": str(family.id) if family else ""}
        return super().post(path, data, *args, **kwargs)
