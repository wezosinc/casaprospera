from django.conf import settings
from django.db import models


class DismissedTip(models.Model):
    """Dica que a pessoa não quer mais ver."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="dismissed_tips"
    )
    key = models.CharField(max_length=32)

    class Meta:
        verbose_name = "Dica dispensada"
        verbose_name_plural = "Dicas dispensadas"
        constraints = [
            models.UniqueConstraint(fields=["user", "key"], name="tip_dismissed_once")
        ]
