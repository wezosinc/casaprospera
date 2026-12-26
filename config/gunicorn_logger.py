"""Registro do Gunicorn que protege os endereços das páginas (scripts/iniciar.sh)."""

from gunicorn.glogging import Logger

from config.safe_logging import SafeFormatter, clean_url


class SafeLogger(Logger):
    def setup(self, cfg) -> None:
        super().setup(cfg)
        for handler in self.error_log.handlers:
            handler.setFormatter(SafeFormatter(self.error_fmt, self.datefmt))

    def atoms(self, resp, req, environ, request_time):
        atoms = super().atoms(resp, req, environ, request_time)
        # Cabeçalhos e ambiente têm os endereços completos e os cookies.
        atoms = {name: value for name, value in atoms.items() if name[0] != "{"}
        atoms["r"] = "{} {} {}".format(
            environ["REQUEST_METHOD"],
            clean_url(environ["RAW_URI"]),
            environ["SERVER_PROTOCOL"],
        )
        atoms["U"] = clean_url(atoms["U"] or "")
        atoms["q"] = ""
        # A página anterior pode ser um convite ou uma busca.
        atoms["f"] = clean_url(atoms["f"])
        return atoms
