from whitenoise.storage import CompressedManifestStaticFilesStorage


class HashedStaticFilesStorage(CompressedManifestStaticFilesStorage):
    """Põe um código do conteúdo no nome dos arquivos estáticos.

    A cada mudança o endereço muda, e o navegador não reaproveita o estilo antigo.
    """

    def stored_name(self, name):
        # Um arquivo fora do manifesto não deve derrubar a página com erro 500.
        try:
            return super().stored_name(name)
        except ValueError:
            return name
