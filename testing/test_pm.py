"""Модульні тести скрипта pm.py на вигаданій персоні. Запуск:
python3 -m unittest discover -s testing -p "test_*.py"
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PM = ROOT / "scripts" / "pm.py"
FIX = Path(__file__).resolve().parent / "fixtures"
PERSONA = json.loads((FIX / "persona-olena.json").read_text(encoding="utf-8"))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.home = self.tmp / "pm"
        self.env = dict(os.environ, PM_HOME=str(self.home), PM_NOW="2026-11-27T10:00:00")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def pm(self, *args, stdin=None, ok=True):
        r = subprocess.run([sys.executable, str(PM), *args], input=json.dumps(stdin, ensure_ascii=False) if stdin is not None else "",
                           capture_output=True, text=True, env=self.env)
        data = json.loads(r.stdout)
        if ok:
            self.assertEqual(r.returncode, 0, data)
        return data

    def start(self):
        self.pm("init")
        self.pm("profile-set", "--stage", "middle", "--target-stage", "senior")
        self.pm("season-start", "--focus", PERSONA["focus"], "--levels", PERSONA["levels"])

    def add(self, ev):
        return self.pm("evidence-add", stdin=ev)


class TestStore(Base):
    def test_init_layout(self):
        r = self.pm("init")
        self.assertEqual(r["status"], "created")
        for p in (".schema-version", "framework.json", "profile.json", "observe/sources.json", "journal.jsonl"):
            self.assertTrue((self.home / p).exists(), p)
        self.assertEqual(self.pm("init")["status"], "exists")

    def test_newer_schema_refused(self):
        self.pm("init")
        (self.home / ".schema-version").write_text("99\n")
        r = self.pm("status", ok=False)
        self.assertEqual(r["status"], "error")
        self.assertIn("Онови плагін", r["message"])

    def test_season_is_half_a_year(self):
        self.start()
        season = self.pm("season-show")["season"]
        self.assertEqual(season["start"], "2026-11-27")
        self.assertEqual(season["end"], "2027-05-26")

    def test_focus_size(self):
        self.pm("init")
        r = self.pm("season-start", "--focus", "experiments", "--levels", "experiments=3", ok=False)
        self.assertEqual(r["status"], "error")

    def test_undo_restores(self):
        self.start()
        r = self.add(PERSONA["evidence"][0])
        path = self.home / "evidence" / f"{r['evidence']['id']}.json"
        self.assertTrue(path.exists())
        self.assertEqual(self.pm("undo")["op"], "evidence.add")
        self.assertFalse(path.exists())


class TestRules(Base):
    def test_threshold_needs_two_contexts_and_external(self):
        self.start()
        r = self.add(PERSONA["evidence"][0])
        self.assertTrue(r["confirmed"])
        self.assertEqual(r["level_check"]["status"], "insufficient")
        same_context = dict(PERSONA["evidence"][0], situation="Ще один тест у кошику")
        r = self.add(same_context)
        self.assertEqual(r["level_check"]["status"], "insufficient")
        r = self.add(PERSONA["evidence"][1])
        self.assertEqual(r["level_check"]["status"], "confirmed")

    def test_own_evidence_never_confirms(self):
        self.start()
        for ctx in ("один", "два", "три"):
            r = self.add(dict(PERSONA["evidence"][2], context=ctx))
        self.assertFalse(r["confirmed"])
        self.assertEqual(r["level_check"]["status"], "insufficient")
        self.assertIn("зовнішнє", " ".join(r["level_check"]["missing"]))

    def test_self_and_exercise_are_not_cases(self):
        self.start()
        for kind in ("self", "exercise"):
            r = self.add(dict(PERSONA["evidence"][0], kind=kind, confirmations=[]))
        self.assertEqual(r["level_check"]["status"], "no-data")

    def test_privacy(self):
        self.start()
        # leaks are assembled at runtime so the repository privacy scan stays clean
        at, phone = "@", "+380 44 " + "123 45 67"
        for bad in (f"напишіть на test{at}example.org", f"дзвоніть {phone}", "як сказав @ivan"):
            r = self.pm("evidence-add", stdin=dict(PERSONA["evidence"][2], action=bad), ok=False)
            self.assertEqual(r["status"], "error", bad)

    def test_dates_and_numbers_are_not_phones(self):
        self.start()
        ev = dict(PERSONA["evidence"][2], result="Запуск 2026-11-27, конверсія +12% за 7 днів, 1 200 000 сесій")
        self.assertEqual(self.add(ev)["status"], "added")

    def test_confirmation_needs_role(self):
        self.start()
        ev = dict(PERSONA["evidence"][2], confirmations=[{"kind": "observation", "role": ""}])
        self.assertEqual(self.pm("evidence-add", stdin=ev, ok=False)["status"], "error")

    def test_verdicts_and_bias_check(self):
        self.start()
        self.add(PERSONA["evidence"][0])
        self.add(PERSONA["evidence"][1])
        self.add(PERSONA["evidence"][2])
        drafts = {d["skill"]: d["verdict"] for d in self.pm("verdict-draft")["drafts"]}
        self.assertEqual(drafts, {"experiments": "ready", "user-research": "close", "influence": "growing"})
        r = self.pm("verdict-set", "--skill", "user-research", "--verdict", "ready")
        self.assertEqual(r["status"], "refused")
        r = self.pm("verdict-set", "--skill", "experiments", "--verdict", "close")
        self.assertEqual(r["status"], "saved")

    def test_problem_signal_is_only_a_signal(self):
        self.start()
        gap = dict(PERSONA["evidence"][3], level=2, gap_current_level=True)
        self.add(gap)
        self.add(dict(gap, context="інший запуск"))
        d = self.pm("verdict-draft", "--skill", "influence")["drafts"][0]
        self.assertTrue(d["problem_signal"])
        self.assertNotEqual(d["verdict"], "problem")

    def test_xp_only_for_confirmed(self):
        self.start()
        self.add(PERSONA["evidence"][2])  # own artifact: 0
        self.add(PERSONA["evidence"][0])  # confirmed: 100
        self.add(PERSONA["evidence"][1])  # confirmed: 100, level confirmed: 300
        xp = self.pm("season-show")["xp"]
        self.assertEqual(xp["xp"], 500)
        self.assertEqual(xp["levels_confirmed"], ["experiments"])

    def test_pack_and_close(self):
        self.start()
        for ev in PERSONA["evidence"]:
            self.add(ev)
        for d in self.pm("verdict-draft")["drafts"]:
            self.pm("verdict-set", "--skill", d["skill"], "--verdict", d["verdict"])
        path = Path(self.pm("pack-build")["path"])
        text = path.read_text(encoding="utf-8")
        self.assertIn("Пакет доказів", text)
        self.assertIn("аналітик", text)
        self.assertEqual(self.pm("season-close")["status"], "closed")


class TestObserve(Base):
    def setUp(self):
        super().setUp()
        self.ctx = self.tmp / "local-context.md"
        shutil.copy(FIX / "local-context.md", self.ctx)
        self.start()

    def test_requires_consent(self):
        self.assertEqual(self.pm("observe-scan", ok=False)["status"], "error")

    def test_scan_add_review_accept(self):
        self.pm("observe-connect", "--path", str(self.ctx), "--mode", "daily")
        self.assertTrue(self.pm("observe-due")["due"])
        r = self.pm("observe-scan")
        self.assertEqual(len(r["changed"]), 4)
        self.assertFalse(self.pm("observe-due")["due"])
        self.assertEqual(self.pm("observe-scan")["changed"], [])
        ex = {"skill": "decisions", "level": 3, "situation": "Запуск фільтрів", "action": "Записала умову відкату",
              "result": "Запуск пройшов без відкату", "context": "фільтри", "as_of": "2026-11-20"}
        ids = self.pm("observe-add", stdin={"extracts": [ex, dict(ex, context="інше")]})["ids"]
        self.assertEqual(self.pm("observe-review")["count"], 2)
        acc = self.pm("observe-accept", ids[0])
        self.assertEqual(acc["evidence"]["origin"], "observe")
        self.pm("observe-delete", ids[1])
        self.assertEqual(self.pm("observe-review")["count"], 0)
        first = self.pm("evidence-delete", acc["evidence"]["id"])
        self.assertIn("notice", first)

    def test_mass_removal_guard(self):
        self.pm("observe-connect", "--path", str(self.ctx))
        self.pm("observe-scan")
        self.ctx.write_text("# Робочий контекст\n\n## Нотатки\nІдеї.\n", encoding="utf-8")
        r = self.pm("observe-scan")
        self.assertTrue(r["mass_removal_guard"])

    def test_revoke(self):
        self.pm("observe-connect", "--path", str(self.ctx))
        self.pm("observe-revoke")
        self.assertEqual(self.pm("observe-scan", ok=False)["status"], "error")

    def test_source_unavailable_does_not_stop(self):
        self.pm("observe-connect", "--path", str(self.ctx))
        self.ctx.unlink()
        self.assertEqual(self.pm("observe-scan")["status"], "unavailable")


if __name__ == "__main__":
    unittest.main()
