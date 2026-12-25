"""Troca da senha do banco (scripts/proteger_banco.sh) com um Docker de mentira."""

import os
import shutil
import signal
import subprocess
import tempfile
from pathlib import Path
from unittest import skipUnless

from django.conf import settings
from django.test import SimpleTestCase

SCRIPT = Path(settings.BASE_DIR) / "scripts" / "proteger_banco.sh"
BEFORE = "SECRET_KEY=x\nPOSTGRES_PASSWORD=antiga\nALLOWED_HOSTS=localhost\n"
FAKE_DOCKER = r"""#!/usr/bin/env bash
case "$*" in
  *State.Running*) echo true ;;
  *working_dir*) echo "$FAKE" ;;
  *config_files*) echo "$FAKE/docker-compose.yml" ;;
  *printenv*) echo localhost ;;
  *"manage.py shell"*) echo "casaprospera_app False" ;;
  compose*)
    echo x >> "$FAKE/compose"
    sleep "${SLOW:-0}"
    [[ "$(wc -l < "$FAKE/compose")" -gt "${FAILURES:-0}" ]] || exit 1
    echo x >> "$FAKE/compose-terminou" ;;
  *psql*)
    sql="$(cat)"
    case "$sql" in
      *rolpassword*current_user*) echo 'SCRAM-SHA-256$antiga' ;;
      *"PASSWORD 'SCRAM-SHA-256"*)
        # O banco ainda está desligando nas primeiras tentativas.
        echo x >> "$FAKE/voltas"
        [[ "$(wc -l < "$FAKE/voltas")" -gt "${BUSY:-0}" ]] || exit 1 ;;
    esac ;;
esac
exit 0
"""


@skipUnless(shutil.which("setsid") and shutil.which("bash"), "Precisa de bash e setsid.")
class ProtectDatabaseTests(SimpleTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        (self.dir / "scripts").mkdir()
        (self.dir / "bin").mkdir()
        (self.dir / "scripts" / "preparar_deploy.sh").write_text("exit 0\n")
        (self.dir / "docker-compose.yml").write_text("APP_DB_USER\n")
        self.env_file = self.dir / ".env.homolog.casaprospera"
        self.env_file.write_text(BEFORE)
        for name, body in (
            ("docker", FAKE_DOCKER),
            ("curl", "#!/bin/sh\nexit 0\n"),
        ):
            (self.dir / "bin" / name).write_text(body)
            (self.dir / "bin" / name).chmod(0o700)

    def start(self, **extra):
        env = {
            "PATH": f"{self.dir / 'bin'}:{os.environ['PATH']}",
            "HOME": str(self.dir),
            "FAKE": str(self.dir),
            "ENV_FILE": str(self.env_file),
            **extra,
        }
        process = subprocess.Popen(
            ["bash", str(SCRIPT)],
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            start_new_session=True,
        )
        process.stdin.write("sim\n")
        process.stdin.close()
        self.addCleanup(process.stdout.close)
        return process

    def leftovers(self):
        return sorted(path.name for path in self.dir.glob(".env*"))

    def test_changes_the_passwords_without_showing_them(self):
        process = self.start()
        output = process.stdout.read()
        self.assertEqual(process.wait(), 0, output)
        self.assertIn("PRONTO", output)
        settings_now = dict(line.split("=", 1) for line in self.env_file.read_text().splitlines())
        self.assertEqual(settings_now["SECRET_KEY"], "x")
        self.assertEqual(settings_now["APP_DB_USER"], "casaprospera_app")
        for name in ("POSTGRES_PASSWORD", "APP_DB_PASSWORD"):
            self.assertEqual(len(settings_now[name]), 64)
            self.assertNotIn(settings_now[name], output)
        self.assertEqual(self.env_file.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.leftovers(), [self.env_file.name])

    def test_interruption_does_not_cut_the_change_in_half(self):
        for number in (signal.SIGINT, signal.SIGHUP):
            with self.subTest(number=number):
                process = self.start(SLOW="1")
                output = ""
                for line in process.stdout:
                    output += line
                    if "Reiniciando" in line:
                        os.killpg(process.pid, number)
                self.assertEqual(process.wait(), 0, output)
                self.assertIn("PRONTO", output)
                self.assertTrue((self.dir / "compose-terminou").exists())

    def test_going_back_insists_until_the_database_answers(self):
        process = self.start(FAILURES="1", BUSY="2")
        output = process.stdout.read()
        self.assertEqual(process.wait(), 1)
        self.assertIn("VOLTOU ao estado anterior", output)
        self.assertNotIn("ATENÇÃO", output)
        self.assertEqual(self.env_file.read_text(), BEFORE)
        self.assertEqual(len((self.dir / "voltas").read_text().split()), 3)
        self.assertEqual(self.leftovers(), [self.env_file.name])
