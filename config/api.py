from functools import wraps

from django.conf import settings
from django.contrib.admin.views.decorators import staff_member_required
from django.core.exceptions import PermissionDenied, ValidationError
from ninja import NinjaAPI
from ninja.security import django_auth

from apps.accounts.api import router as accounts_router
from apps.catalog.api import router as catalog_router
from apps.governance.api import router as governance_router
from apps.governance.services import can_open_api_docs
from apps.integrations.api import router as integrations_router
from apps.ledger.api import router as ledger_router
from apps.planning.api import router as planning_router
from apps.wealth.api import router as wealth_router


def restrict_docs(view):
    """Protege a página da documentação e o openapi.json."""
    staff_view = staff_member_required(view)

    @wraps(view)
    def wrapper(request, *args, **kwargs):
        allowed = can_open_api_docs(request.user)
        return (view if allowed else staff_view)(request, *args, **kwargs)

    return wrapper


api = NinjaAPI(
    title="weFinanceiro API",
    version=settings.APP_VERSION or "desconhecida",
    description="API do Sistema de Gestão Financeira Pessoal e Familiar",
    auth=django_auth,
    docs_decorator=restrict_docs,
)


@api.exception_handler(ValidationError)
def validation_error_handler(request, exc: ValidationError):
    return api.create_response(
        request,
        {"detail": exc.messages if hasattr(exc, "messages") else str(exc)},
        status=400,
    )


@api.exception_handler(PermissionDenied)
def permission_denied_handler(request, exc: PermissionDenied):
    return api.create_response(
        request, {"detail": str(exc) or "Acesso negado."}, status=403
    )


api.add_router("/governance", governance_router)
api.add_router("/catalog", catalog_router)
api.add_router("/accounts", accounts_router)
api.add_router("/ledger", ledger_router)
api.add_router("/planning", planning_router)
api.add_router("/integrations", integrations_router)
api.add_router("/wealth", wealth_router)
