from django.conf import settings

from apps.governance.services import can_write, list_memberships


def discussions(request):
    """Disponibiliza o endereço de ajuda e sugestões em todas as páginas."""
    return {"discussions_url": settings.DISCUSSIONS_URL}


def family_menu(request):
    """Famílias do usuário para o menu; só consulta o banco se o template usar."""

    def build():
        user = getattr(request, "user", None)
        if user is None or not user.is_authenticated:
            return None
        memberships = list_memberships(user)
        if not memberships:
            return None
        return {
            "current": memberships[0],
            "read_only": not can_write(memberships[0]),
            "members": sorted(memberships, key=lambda m: m.family.name.lower()),
        }

    return {"family_menu": build}


def app_version(request):
    """Edição e versão técnica mostradas no rodapé."""
    return {
        "app_edition": settings.APP_EDITION,
        "app_version": settings.APP_VERSION,
    }
