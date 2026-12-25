import tempfile
from pathlib import Path

from django.test import SimpleTestCase, override_settings

from apps.web.checks import check_env_files


class EnvFileNamesTests(SimpleTestCase):
    def warnings_for(self, *names):
        with tempfile.TemporaryDirectory() as folder:
            for name in names:
                (Path(folder) / name).write_text("SENHA=segredo\n")
            with override_settings(BASE_DIR=Path(folder)):
                return check_env_files(None)

    def test_right_names_have_no_warning(self):
        names = [f".env.{b}.casaprospera" for b in ("develop", "homolog", "main", "demo")]
        examples = [f"{name}.example" for name in names]
        self.assertEqual(self.warnings_for(*names, *examples), [])

    def test_plain_and_incomplete_names_are_warned_without_values(self):
        wrong = (".env", ".env.homolog", ".env.casaprospera", ".env.local", "env.prod.wefinanceiro")
        found = self.warnings_for(*wrong)
        self.assertEqual(len(found), len(wrong))
        for warning, name in zip(found, sorted(wrong)):
            self.assertIn(name, warning.msg)
            self.assertNotIn("segredo", str(warning))
