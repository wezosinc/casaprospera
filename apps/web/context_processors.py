from django.conf import settings


def discussions(request):
    """Disponibiliza o endereço de ajuda e sugestões em todas as páginas."""
    return {"discussions_url": settings.DISCUSSIONS_URL}
