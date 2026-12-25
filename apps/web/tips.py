"""Dicas curtas, uma por vez, na página em que ajudam."""

from dataclasses import dataclass

from .models import DismissedTip


@dataclass(frozen=True)
class Tip:
    key: str
    page: str
    text: str


TIPS = (
    Tip(
        "sonhos",
        "app_dreams",
        "Comece por um sonho só. Uma primeira etapa pequena, para este ano ou o próximo, "
        "já tira o plano do papel.",
    ),
    Tip(
        "controle",
        "app_transactions",
        "Lançar no mesmo dia dá menos trabalho do que lembrar de tudo no fim do mês. "
        "Vale também para os gastos pequenos.",
    ),
    Tip(
        "preciso-ou-quero",
        "app_categories",
        "Na dúvida entre preciso e quero, pense no que aconteceria se o gasto ficasse "
        "para o mês que vem.",
    ),
    Tip(
        "orcamento",
        "app_planning",
        "O orçamento funciona melhor quando é combinado antes de o mês começar. "
        "Copiar o do mês anterior já é um bom começo.",
    ),
    Tip(
        "metas",
        "app_planning",
        "Uma meta com valor e data mostra quanto juntar por mês. Se ficar pesado, mude a "
        "data antes de desistir dela.",
    ),
    Tip(
        "reserva",
        "app_reserve",
        "A reserva cresce aos poucos: cada valor guardado já cobre alguns dias de um "
        "imprevisto.",
    ),
    Tip(
        "esperar",
        "app_wishes",
        "Escolha hoje quantos dias esperar. Se no fim do prazo a vontade continuar e couber "
        "no orçamento, a compra foi pensada.",
    ),
    Tip(
        "conferir-cpf",
        "app_debts",
        "O Registrato, do Banco Central, mostra de graça as dívidas em seu CPF. É um bom "
        "lugar para conferir se falta alguma aqui: registrato.bcb.gov.br.",
    ),
    Tip(
        "comemorar",
        "app_summary",
        "Um mês dentro do previsto merece ser comemorado, com algo que também caiba no "
        "orçamento.",
    ),
    Tip(
        "aprender",
        "app_invest",
        "Entender um assunto de dinheiro por mês, como juros ou inflação, já ajuda a fazer "
        "perguntas melhores antes de decidir.",
    ),
)
TIP_KEYS = frozenset(tip.key for tip in TIPS)


def get_tip(user, page: str) -> Tip | None:
    """A primeira dica da página que a pessoa ainda não dispensou."""
    options = [tip for tip in TIPS if tip.page == page]
    if not options:
        return None
    dismissed = set(
        DismissedTip.objects.filter(user=user, key__in=[tip.key for tip in options]).values_list(
            "key", flat=True
        )
    )
    return next((tip for tip in options if tip.key not in dismissed), None)
