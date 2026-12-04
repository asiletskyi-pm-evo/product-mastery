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
        self.pm("season-start", "--focus", PERSONA["focus"], "--levels", PERSONA["levels"], "--start", "2026-10-01")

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
        self.assertEqual(season["start"], "2026-10-01")
        self.assertEqual(season["end"], "2027-03-31")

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


class TestQuests(Base):
    """Stage 0.2: quests from real work, XP only through confirmed evidence, badges, map, game modes."""

    def quest(self, **over):
        data = {"template": "experiments-stop-rule", "work": "Тест кнопки в кошику, запуск наступного тижня"}
        data.update(over)
        return self.pm("quest-add", stdin=data)["quest"]

    def own(self, quest_id=None, **over):
        ev = {"skill": "experiments", "level": 4, "kind": "artifact", "situation": "Тест кнопки в кошику",
              "action": "Записала критерій зупинки до запуску", "result": "Тест зупинено за критерієм",
              "context": "кошик", "date": "2026-11-20"}
        if quest_id:
            ev["quest"] = quest_id
        ev.update(over)
        return self.add(ev)

    def test_migration_from_v1_keeps_data(self):
        self.start()
        self.add(PERSONA["evidence"][0])
        shutil.rmtree(self.home / "quests")
        (self.home / ".schema-version").write_text("1\n")
        r = self.pm("status")
        self.assertEqual(r["evidence_total"], 1)
        self.assertEqual((self.home / ".schema-version").read_text().strip(), "3")  # straight to the current format
        self.assertTrue((self.home / "quests").is_dir())
        self.assertTrue(any(p.name.endswith("before-migration-v1") for p in (self.home / "backups").iterdir()))

    def test_evidence_dates_are_checked(self):
        self.start()
        bad = self.pm("evidence-add", stdin=dict(PERSONA["evidence"][0], date="2027-01-01"), ok=False)
        self.assertIn("ще не настала", bad["message"])
        bad = self.pm("evidence-add", stdin=dict(PERSONA["evidence"][0], date="20 листопада"), ok=False)
        self.assertIn("РРРР-ММ-ДД", bad["message"])

    def test_library_filters(self):
        lib = self.pm("quest-library", "--skill", "experiments")
        self.assertTrue(all(t["skill"] in ("experiments", "*") for t in lib["templates"]))
        self.assertTrue(any(t["type"] == "practice" for t in lib["templates"]))

    def test_practice_needs_real_work_and_criteria(self):
        self.start()
        r = self.pm("quest-add", stdin={"template": "experiments-stop-rule"}, ok=False)
        self.assertIn("реальної задачі", r["message"])
        r = self.pm("quest-add", stdin={"skill": "experiments", "type": "practice", "title": "Тест", "work": "x"}, ok=False)
        self.assertIn("критеріїв приймання", r["message"])
        r = self.pm("quest-add", stdin={"template": "any-weekly-reflection"}, ok=False)
        self.assertIn("вкажи skill", r["message"])

    def test_practice_closes_only_by_confirmed_evidence(self):
        self.start()
        q = self.quest()
        self.assertEqual(q["xp"], 150)
        ev = self.own(q["id"])["evidence"]
        self.assertEqual(self.pm("quest-list", "--status", "active")["count"], 1)
        self.assertEqual(self.pm("quest-done", q["id"])["status"], "refused")
        r = self.pm("evidence-confirm", ev["id"], "--kind", "observation", "--role", "аналітик")
        self.assertEqual(r["quests_done"], [q["id"]])
        xp = self.pm("season-show")["xp"]
        self.assertEqual(xp["by_skill"]["experiments"], 150)

    def test_link_existing_evidence_and_one_quest_per_evidence(self):
        self.start()
        q1, q2 = self.quest(), self.quest(work="Тест фільтрів каталогу")
        ev = self.add(PERSONA["evidence"][0])["evidence"]  # already confirmed by an analyst
        self.assertEqual(self.pm("quest-link", q1["id"], "--evidence", ev["id"])["status"], "done")
        r = self.pm("quest-link", q2["id"], "--evidence", ev["id"], ok=False)
        self.assertIn("Один доказ", r["message"])
        other = self.add(PERSONA["evidence"][2])["evidence"]  # user-research
        r = self.pm("quest-link", q2["id"], "--evidence", other["id"], ok=False)
        self.assertIn("тієї ж навички", r["message"])

    def test_deleting_evidence_reopens_quest(self):
        self.start()
        q = self.quest()
        ev = self.own(q["id"], confirmations=[{"kind": "observation", "role": "аналітик"}])["evidence"]
        self.assertEqual(self.pm("quest-list", "--status", "done")["count"], 1)
        r = self.pm("evidence-delete", ev["id"])
        self.assertEqual(r["quests_reopened"], [q["id"]])
        self.assertEqual(self.pm("quest-list", "--status", "active")["quests"][0]["evidence"], [])

    def test_undo_evidence_with_quest_is_one_step(self):
        self.start()
        q = self.quest()
        self.own(q["id"], confirmations=[{"kind": "observation", "role": "аналітик"}])
        self.assertEqual(self.pm("journal")["entries"][-1]["op"], "evidence.add")
        self.pm("undo")
        back = self.pm("quest-list")["quests"][0]
        self.assertEqual((back["status"], back["evidence"]), ("active", []))

    def test_quest_edit_moves_deadline_but_not_xp(self):
        self.start()
        q = self.quest(due="2026-12-15")
        r = self.pm("quest-edit", q["id"], stdin={"due": "2026-12-22", "work": "Тест кнопки, старт перенесено"})
        self.assertEqual((r["quest"]["due"], r["quest"]["xp"]), ("2026-12-22", 150))
        r = self.pm("quest-edit", q["id"], stdin={"xp": 150}, ok=False)
        self.assertIn("не змінюються", r["message"])

    def test_quest_text_privacy(self):
        self.start()
        at = "@"
        r = self.pm("quest-add", stdin={"template": "experiments-stop-rule", "work": f"тест разом з колегою x{at}example.org"}, ok=False)
        self.assertIn("персональні дані", r["message"])

    def test_non_practice_closed_by_user_without_xp(self):
        self.start()
        q = self.pm("quest-add", stdin={"template": "experiments-readout"})["quest"]
        self.assertEqual(q["xp"], 0)
        self.assertEqual(self.pm("quest-done", q["id"], "--note", "Наступного разу поріг до старту")["status"], "done")
        self.assertEqual(self.pm("season-show")["xp"]["xp"], 0)

    def test_active_quest_limit(self):
        self.start()
        for i in range(5):
            self.quest(work=f"задача {i}")
        r = self.pm("quest-add", stdin={"template": "experiments-stop-rule", "work": "ще одна"}, ok=False)
        self.assertIn("активних квестів", r["message"])
        q = self.pm("quest-list")["quests"][0]
        self.assertEqual(self.pm("quest-drop", q["id"], "--reason", "проєкт закрили")["status"], "dropped")
        self.quest(work="ще одна")

    def test_badges(self):
        self.start()
        for ev in PERSONA["evidence"]:
            self.add(ev)
        badges = {b["id"]: b for b in self.pm("badges")["badges"]}
        self.assertTrue(badges["first-external"]["earned"])
        self.assertTrue(badges["level-confirmed"]["earned"])
        self.assertFalse(badges["rhythm-6"]["earned"])
        self.assertEqual(badges["rhythm-6"]["progress"], 5)

    def test_game_modes_change_only_presentation(self):
        self.start()
        self.quest()
        for ev in PERSONA["evidence"]:
            self.add(ev)
        full = self.pm("season-show")
        self.assertIn("xp", full)
        self.assertIn("badges", full)
        self.pm("profile-set", "--game-mode", "restrained")
        calm = self.pm("season-show")
        self.assertNotIn("xp", calm)
        self.assertNotIn("badges", calm)
        self.assertNotIn("xp", calm["quests"][0])
        self.assertEqual(calm["focus"], full["focus"])  # the same thresholds
        self.assertEqual(self.pm("badges")["status"], "hidden")
        self.pm("profile-set", "--game-mode", "minimal")
        self.assertEqual(self.pm("map-build")["status"], "hidden")

    def test_map_is_local_and_escaped(self):
        self.start()
        self.quest(title="<script>alert(1)</script> тест")
        for ev in PERSONA["evidence"]:
            self.add(ev)
        self.pm("assess-save", stdin={"scores": [{"id": "autonomy", "self": 3, "cases": 3}, {"id": "decisions", "self": 4}]})
        path = Path(self.pm("map-build")["path"])
        html = path.read_text(encoding="utf-8")
        self.assertIn("Карта прогресу", html)
        self.assertIn("Експерименти", html)
        self.assertIn("XP сезону", html)
        self.assertIn("Полиця значків", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertNotIn("<script>", html)
        self.assertNotIn("http", html)
        self.pm("profile-set", "--game-mode", "restrained")
        calm = Path(self.pm("map-build")["path"]).read_text(encoding="utf-8")
        self.assertNotIn("XP", calm)
        self.assertNotIn("Полиця значків", calm)


if __name__ == "__main__":
    unittest.main()


class TestLearning(Base):
    VISUAL = {"skill": "experiments", "format": "visual", "title": "Критерій зупинки",
              "visual": {"idea": "Рішення про зупинку записують до старту.",
                         "steps": [{"title": "Гіпотеза", "note": "метрика"}, {"title": "<b>Висновок</b>"}],
                         "blocks": [{"title": "Навіщо", "points": ["чесний висновок"]}]},
              "sources": [{"title": "Вигадана книга про експерименти", "author": "Автор А."}],
              "next_practice": "Запиши критерій для найближчого тесту."}

    def setUp(self):
        super().setUp()
        self.start()

    def test_learning_formats_are_known(self):
        self.assertEqual(self.pm("profile-set", "--learning-formats", "visual,bogus", ok=False)["status"], "error")
        r = self.pm("profile-set", "--learning-formats", "visual,cards")
        self.assertEqual(r["profile"]["learning_formats"], ["visual", "cards"])

    def test_visual_material_is_local_html_and_escaped(self):
        r = self.pm("learn-save", stdin=self.VISUAL)
        html = Path(r["files"]["html"]).read_text(encoding="utf-8")
        self.assertIn("&lt;b&gt;Висновок&lt;/b&gt;", html)
        self.assertNotIn("<script", html)
        self.assertNotRegex(html, r"(src|href)=\"https?:")
        self.assertIn("перевір перед використанням", html)
        md = Path(r["files"]["md"]).read_text(encoding="utf-8")
        self.assertIn("1. Гіпотеза — метрика", md)

    def test_material_needs_sources_and_no_personal_data(self):
        no_src = dict(self.VISUAL, sources=[])
        self.assertIn("джерел", self.pm("learn-save", stdin=no_src, ok=False)["message"])
        bad_url = dict(self.VISUAL, sources=[{"title": "X", "url": "ftp-link"}])
        self.assertEqual(self.pm("learn-save", stdin=bad_url, ok=False)["status"], "error")
        leak = {"skill": "experiments", "format": "audio", "title": "Аудіо", "sources": ["Книга"],
                "body": "Пишіть на " + "someone" + "@" + "example.org"}
        self.assertIn("персональні дані", self.pm("learn-save", stdin=leak, ok=False)["message"])
        cards = {"skill": "experiments", "format": "cards", "title": "К", "body": "x", "sources": ["Книга"]}
        self.assertIn("cards-add", self.pm("learn-save", stdin=cards, ok=False)["message"])

    def test_cards_spaced_repetition(self):
        r = self.pm("cards-add", stdin={"skill": "experiments", "cards": [
            {"q": "Що таке MDE?", "a": "Мінімальний ефект, який тест здатен виявити."},
            {"q": "що таке mde?", "a": "дубль"}, {"q": "Що таке SRM?", "a": "Перекіс розподілу вибірки."}]})
        self.assertEqual((r["added"], r["skipped_duplicates"]), (2, 1))
        due = self.pm("cards-due")
        self.assertEqual(due["due"], 2)
        first, second = due["cards"][0]["id"], due["cards"][1]["id"]
        good = self.pm("cards-review", first, "--result", "good")
        self.assertEqual((good["card"]["box"], good["card"]["due"]), (2, "2026-11-30"))
        again = self.pm("cards-review", second, "--result", "again")
        self.assertEqual((again["card"]["box"], again["card"]["due"]), (1, "2026-11-28"))
        self.assertEqual(self.pm("cards-due")["due"], 0)
        self.env["PM_NOW"] = "2026-11-30T09:00:00"
        self.assertEqual(self.pm("cards-due")["due"], 2)

    def test_coach_log_closes_exercise_never_practice(self):
        ex = self.pm("quest-add", stdin={"template": "data-metrics-case"})["quest"]
        pr = self.pm("quest-add", stdin={"template": "data-metrics-drop", "work": "розбір падіння конверсії"})["quest"]
        session = {"skill": "data-metrics", "kind": "case", "scenario": "Метрика впала на 12% за тиждень",
                   "went_well": ["почав із перевірки даних"], "to_improve": ["не перевірив сезонність"],
                   "next_step": "Розібрати реальну зміну метрики"}
        self.assertIn("to_improve", self.pm("coach-log", stdin=dict(session, to_improve=[]), ok=False)["message"])
        self.assertIn("Практику", self.pm("coach-log", stdin=dict(session, quest=pr["id"]), ok=False)["message"])
        r = self.pm("coach-log", stdin=dict(session, quest=ex["id"]))
        self.assertEqual(r["quest_closed"], ex["id"])
        quests = {q["id"]: q for q in self.pm("quest-list")["quests"]}
        self.assertEqual((quests[ex["id"]]["status"], quests[pr["id"]]["status"]), ("done", "active"))
        self.assertEqual(self.pm("status")["xp"]["xp"], 0)
        self.assertEqual(self.pm("coach-history")["count"], 1)
        self.pm("undo")
        quests = {q["id"]: q for q in self.pm("quest-list")["quests"]}
        self.assertEqual(quests[ex["id"]]["status"], "active")
        self.assertEqual(self.pm("coach-history")["count"], 0)

    def test_notebooklm_pack_holds_only_learning(self):
        self.assertEqual(self.pm("notebooklm-pack", "--skill", "experiments", ok=False)["status"], "error")
        self.add(PERSONA["evidence"][0])
        self.pm("learn-save", stdin=self.VISUAL)
        r = self.pm("notebooklm-pack", "--skill", "experiments")
        folder = Path(r["path"])
        names = sorted(p.name for p in folder.iterdir())
        self.assertIn("README.md", names)
        self.assertIn("sources.md", names)
        text = "".join(p.read_text(encoding="utf-8") for p in folder.iterdir())
        self.assertNotIn(PERSONA["evidence"][0]["situation"][:30], text)
        self.assertIn("Вигадана книга про експерименти", text)


GROW = FIX / "grow-pm"


class TestGrowSignals(Base):
    """Stage 0.4: Grow PM data, read only, one consent per source, facts about the user, never about other people."""

    def setUp(self):
        super().setUp()
        self.start()

    def test_each_source_needs_its_own_consent(self):
        self.assertEqual(self.pm("observe-scan", "--source", "grow-decisions", ok=False)["status"], "error")
        r = self.pm("observe-connect", "--kind", "grow-decisions", "--path", str(GROW / "Decisions"), "--me", "Олена")
        self.assertTrue(r["source"]["me_set"])
        self.assertNotIn("me", r["source"])
        self.assertEqual(self.pm("observe-scan", "--source", "grow-experiments", ok=False)["status"], "error")
        kinds = {s["kind"] for s in self.pm("observe-list")["sources"]}
        self.assertEqual(kinds, {"grow-decisions"})
        bad = self.pm("observe-connect", "--kind", "grow-team", "--path", str(GROW / "experiments" / "registry.yaml"), ok=False)
        self.assertIn("тека", bad["message"])

    def test_decisions_only_mine_and_without_names(self):
        self.pm("observe-connect", "--kind", "grow-decisions", "--path", str(GROW / "Decisions"), "--me", "олена")
        r = self.pm("observe-scan", "--source", "grow-decisions")
        self.assertEqual(r["items_total"], 1)
        facts = r["items"][0]
        self.assertEqual((facts["alternatives_considered"], facts["rejected_alternatives_with_reason"]), (3, 2))
        self.assertTrue(facts["has_base_rate"] and facts["has_confidence_line"] and facts["has_dissent_recorded"])
        self.assertEqual(facts["decided_by_count"], 2)
        self.assertNotIn("Вигадана Особа", json.dumps(r, ensure_ascii=False))
        self.assertEqual(self.pm("observe-scan", "--source", "grow-decisions")["changed"], [])

    def test_experiments_facts(self):
        self.pm("observe-connect", "--kind", "grow-experiments", "--path", str(GROW / "experiments" / "registry.yaml"))
        r = self.pm("observe-scan", "--source", "grow-experiments")
        items = {i["id"]: i for i in r["items"]}
        cart, search = items["exp-cart-button-20261001"], items["exp-search-20260901"]
        self.assertTrue(cart["prediction_before_start"])
        self.assertEqual(cart["overdue_days"], 32)
        self.assertTrue(search["readout_signed_off"] and search["has_decision_record"])
        self.assertNotIn("Вигадана Особа", json.dumps(r, ensure_ascii=False))

    def test_team_rhythm_is_a_sum_without_people(self):
        self.pm("observe-connect", "--kind", "grow-team", "--path", str(GROW / "People"))
        r = self.pm("observe-scan", "--source", "grow-team")
        team = r["items"][0]
        self.assertEqual(team["people"], 2)
        self.assertEqual((team["one_on_one"]["on_time"], team["one_on_one"]["overdue"]), (1, 1))
        self.assertEqual(team["one_on_one"]["held_last_90_days"], 2)
        self.assertEqual((team["delegation"]["zones"], team["delegation"]["below_target"]), (2, 2))
        text = json.dumps(r, ensure_ascii=False)
        for leaked in ("Вигадана", "Аналітик", "D3", "лідера", "звіти A/B"):
            self.assertNotIn(leaked, text)

    def test_mass_removal_guard_and_unavailable(self):
        folder = self.tmp / "Decisions"
        shutil.copytree(GROW / "Decisions", folder)
        for i in range(3):
            (folder / f"extra-{i}.md").write_text(f"---\ntype: decision\ntitle: Вигадане рішення {i}\ndate: 2026-11-0{i + 1}\n---\n",
                                                  encoding="utf-8")
        self.pm("observe-connect", "--kind", "grow-decisions", "--path", str(folder))
        self.assertEqual(self.pm("observe-scan", "--source", "grow-decisions")["items_total"], 5)
        for f in folder.glob("extra-*.md"):
            f.unlink()
        r = self.pm("observe-scan", "--source", "grow-decisions")
        self.assertTrue(r["mass_removal_guard"])
        shutil.rmtree(folder)
        self.assertEqual(self.pm("observe-scan", "--source", "grow-decisions")["status"], "unavailable")

    def test_extract_from_grow_goes_to_review(self):
        self.pm("observe-connect", "--kind", "grow-decisions", "--path", str(GROW / "Decisions"))
        self.pm("observe-scan", "--source", "grow-decisions")
        r = self.pm("observe-add", stdin={"extracts": [{
            "skill": "prioritization", "level": 3, "source": "grow-decisions", "as_of": "2026-11-10", "date": "2026-11-10",
            "situation": "Рішення прибрати старий крок оплати", "action": "Записав три варіанти й причини відмови, дату перегляду",
            "result": "Рішення з базовою частотою і умовою перегляду", "context": "оплата"}]})
        self.assertEqual(r["status"], "pending")
        pending = self.pm("observe-review")["extracts"][0]
        self.assertEqual((pending["source"], pending["kind"]), ("grow-decisions", "artifact"))

    def test_yaml_reader(self):
        sys.path.insert(0, str(ROOT / "scripts"))
        import pm_signals
        data = pm_signals.yaml_load("a: 1\nb: [x, 'y z']\nc:\n  - {k: v, n: 2}\n  - plain\nd: |\n  line one\n  line two\ne: ~  # comment\n")
        self.assertEqual(data, {"a": 1, "b": ["x", "y z"], "c": [{"k": "v", "n": 2}, "plain"], "d": "line one\nline two", "e": None})
        self.assertEqual(pm_signals.frontmatter("no frontmatter")[0], {})


class TestGrowthContract(Base):
    """Stage 0.5: the growth/v1 block in the user's own Grow PM profile, only with the code of the shown change."""

    def setUp(self):
        super().setUp()
        self.profile = self.tmp / "grow" / "local-context.md"
        self.profile.parent.mkdir(parents=True)
        shutil.copy(FIX / "grow-pm" / "local-context.md", self.profile)
        self.original = self.profile.read_text(encoding="utf-8")

    def prepared(self):
        self.start()
        self.add(PERSONA["evidence"][0])
        self.pm("quest-add", stdin={"template": "experiments-stop-rule", "work": "Тест кнопки в кошику", "due": "2026-11-20"})

    def test_show_writes_nothing_and_has_contract(self):
        self.prepared()
        r = self.pm("growth-show")
        self.assertEqual(r["contract"], "growth/v1")
        block = r["block"]
        self.assertTrue(block.startswith("<!-- generated:begin id=growth v=1 -->"))
        self.assertTrue(block.rstrip().endswith("<!-- generated:end id=growth -->"))
        for part in ("- **Контракт:** growth/v1", "- **Станом на:** 2026-11-27", "#### Фокус-навички",
                     "#### Для 1-1", "#### Кандидати в цілі", "Middle PM → Senior PM", "строк минув 2026-11-20", "Що підтвердити: Експерименти"):
            self.assertIn(part, block)
        self.assertNotIn("Тест кнопки в кошику", block)  # the work field stays in the store
        self.assertEqual(self.profile.read_text(encoding="utf-8"), self.original)

    def test_plan_then_write_only_with_code(self):
        self.prepared()
        plan = self.pm("growth-plan", "--target", str(self.profile))
        self.assertEqual(plan["status"], "planned")
        self.assertIn("+<!-- generated:begin id=growth v=1 -->", plan["diff"])
        self.assertEqual(self.profile.read_text(encoding="utf-8"), self.original)
        r = self.pm("growth-write", "--target", str(self.profile), "--confirm", "wrong-code")
        self.assertEqual(r["status"], "refused")
        self.assertEqual(self.profile.read_text(encoding="utf-8"), self.original)
        r = self.pm("growth-write", "--target", str(self.profile), "--confirm", plan["confirm"])
        self.assertEqual(r["status"], "written")
        text = self.profile.read_text(encoding="utf-8")
        self.assertTrue(text.startswith(self.original))  # the user's own text is untouched
        self.assertEqual(text.count("generated:begin id=growth"), 1)
        # the same data again: nothing to write; the target is remembered
        self.assertEqual(self.pm("growth-plan")["status"], "unchanged")

    def test_rewrite_replaces_block_and_keeps_notes_around(self):
        self.prepared()
        plan = self.pm("growth-plan", "--target", str(self.profile))
        self.pm("growth-write", "--target", str(self.profile), "--confirm", plan["confirm"])
        with self.profile.open("a", encoding="utf-8") as f:
            f.write("\n## Після блоку\nМоя нотатка.\n")
        self.env["PM_NOW"] = "2026-11-28T10:00:00"
        plan = self.pm("growth-plan")
        self.assertIn("-- **Станом на:** 2026-11-27", plan["diff"])
        self.pm("growth-write", "--confirm", plan["confirm"])
        text = self.profile.read_text(encoding="utf-8")
        self.assertEqual(text.count("generated:begin id=growth"), 1)
        self.assertIn("Станом на:** 2026-11-28", text)
        self.assertTrue(text.rstrip().endswith("Моя нотатка."))

    def test_data_changed_after_plan_is_refused(self):
        self.prepared()
        plan = self.pm("growth-plan", "--target", str(self.profile))
        self.add(dict(PERSONA["evidence"][0], context="інший контекст", date="2026-11-21"))
        r = self.pm("growth-write", "--target", str(self.profile), "--confirm", plan["confirm"])
        self.assertEqual(r["status"], "refused")
        self.assertEqual(self.profile.read_text(encoding="utf-8"), self.original)

    def test_undo_and_remove(self):
        self.prepared()
        plan = self.pm("growth-plan", "--target", str(self.profile))
        self.pm("growth-write", "--target", str(self.profile), "--confirm", plan["confirm"])
        self.assertEqual(self.pm("growth-undo")["status"], "restored")
        self.assertEqual(self.profile.read_text(encoding="utf-8"), self.original)
        self.assertEqual(self.pm("growth-undo", ok=False)["status"], "error")
        plan = self.pm("growth-plan")
        self.pm("growth-write", "--confirm", plan["confirm"])
        with self.profile.open("a", encoding="utf-8") as f:
            f.write("Новий рядок.\n")
        r = self.pm("growth-undo", ok=False)
        self.assertIn("growth-remove", r["message"])
        r = self.pm("growth-remove")
        self.assertEqual(r["status"], "planned")
        self.assertEqual(self.pm("growth-remove", "--confirm", r["confirm"])["status"], "removed")
        self.assertEqual(self.profile.read_text(encoding="utf-8"), self.original + "Новий рядок.\n")

    def test_target_checks(self):
        self.prepared()
        r = self.pm("growth-plan", "--target", str(self.tmp / "nope.md"), ok=False)
        self.assertIn("немає", r["message"])
        inside = self.home / "profile-copy.md"
        inside.write_text("x\n", encoding="utf-8")
        r = self.pm("growth-plan", "--target", str(inside), ok=False)
        self.assertIn("сховища", r["message"])
        broken = self.tmp / "broken.md"
        broken.write_text("<!-- generated:begin id=growth v=1 -->\nбез кінця\n", encoding="utf-8")
        r = self.pm("growth-plan", "--target", str(broken), ok=False)
        self.assertIn("пошкоджений", r["message"])

    def test_without_season(self):
        self.pm("init")
        block = self.pm("growth-show")["block"]
        self.assertIn("- **Сезон:** не почато", block)


SRC = FIX / "sources"


class TestMoreSources(Base):
    """Stage 0.6: meetings, 360, tracker export and connector sources. One consent each, only the user's own behaviour."""

    def setUp(self):
        super().setUp()
        self.start()

    def test_each_new_source_needs_its_own_consent(self):
        for kind in ("meetings", "feedback-360", "tracker-csv", "mail-connector"):
            self.assertEqual(self.pm("observe-scan", "--source", kind, ok=False)["status"], "error")
        self.pm("observe-connect", "--kind", "feedback-360", "--path", str(SRC / "feedback-360.md"))
        self.assertEqual({s["kind"] for s in self.pm("observe-list")["sources"]}, {"feedback-360"})
        self.pm("observe-revoke", "--source", "feedback-360")
        self.assertEqual(self.pm("observe-scan", "--source", "feedback-360", ok=False)["status"], "error")

    def test_meetings_and_tracker_need_me(self):
        r = self.pm("observe-connect", "--kind", "meetings", "--path", str(SRC / "meetings"), ok=False)
        self.assertIn("--me", r["message"])
        r = self.pm("observe-connect", "--kind", "tracker-csv", "--path", str(SRC / "tracker.csv"), ok=False)
        self.assertIn("--me", r["message"])
        bad = self.pm("observe-connect", "--kind", "tracker-csv", "--path", str(SRC / "feedback-360.md"), "--me", "Олена", ok=False)
        self.assertIn("CSV", bad["message"])

    def test_meetings_return_only_my_lines(self):
        self.pm("observe-connect", "--kind", "meetings", "--path", str(SRC / "meetings"), "--me", "Олена")
        r = self.pm("observe-scan", "--source", "meetings")
        items = {i["key"]: i for i in r["items"]}
        plan = items["2026-11-12-planning.md"]
        self.assertEqual((plan["format"], plan["my_turns"], plan["others_turns"], plan["participants"]), ("transcript", 3, 3, 3))
        self.assertEqual(plan["date"], "2026-11-12")
        text = json.dumps(r, ensure_ascii=False)
        for other in ("Іван", "Іване", "Марта", "Марто", "Вигадан", "Пропоную взяти всі три", "Я можу допомогти"):
            self.assertNotIn(other, text)
        self.assertIn("[учасник], підготуєш оцінку", text)
        retro = items["2026-11-20-retro.txt"]
        self.assertEqual((retro["my_questions"], retro["date"]), (1, "2026-11-20"))
        self.assertEqual(items["notes-onboarding.md"]["format"], "notes")
        self.assertEqual((plan["date_from"], items["notes-onboarding.md"]["date_from"]), ("meeting", "file-changed"))
        self.assertEqual(self.pm("observe-scan", "--source", "meetings")["changed"], [])

    def test_meeting_where_i_did_not_speak_returns_nothing_said(self):
        folder = self.tmp / "m"
        folder.mkdir()
        (folder / "sync.md").write_text("Іван: перше\nМарта: друге\nІван: третє\n", encoding="utf-8")
        self.pm("observe-connect", "--kind", "meetings", "--path", str(folder), "--me", "Олена")
        item = self.pm("observe-scan", "--source", "meetings")["items"][0]
        self.assertFalse(item["me_found"])
        self.assertEqual(item["my_lines"], [])
        self.assertNotIn("перше", json.dumps(item, ensure_ascii=False))

    def test_360_has_roles_not_authors_and_no_contacts(self):
        mail = "someone" + "@" + "example.org"
        f = self.tmp / "360.csv"
        f.write_text("Позначка часу,Email,Роль,Що продовжувати,Що змінити\n"
                     f"2026-11-20,{mail},керівник,Чіткі критерії,Пише {mail} і @vyhadanyi замість зустрічі\n", encoding="utf-8")
        self.pm("observe-connect", "--kind", "feedback-360", "--path", str(f))
        r = self.pm("observe-scan", "--source", "feedback-360")
        block = r["items"][0]["blocks"][0]
        self.assertEqual(block["role"], "керівник")
        text = json.dumps(r, ensure_ascii=False)
        self.assertNotIn(mail, text)
        self.assertNotIn("@vyhadanyi", text)
        self.assertNotIn("2026-11-20,", text)
        self.pm("observe-connect", "--kind", "feedback-360", "--path", str(SRC / "feedback-360.md"))
        r = self.pm("observe-scan", "--source", "feedback-360")
        item = r["items"][0]
        self.assertEqual(item["respondents"], 2)
        self.assertEqual([b["role"] for b in item["blocks"]], ["керівник", "розробник команди"])
        self.assertNotIn("Вигадана Особа", json.dumps(r, ensure_ascii=False))

    def test_tracker_only_my_tasks(self):
        self.pm("observe-connect", "--kind", "tracker-csv", "--path", str(SRC / "tracker.csv"), "--me", "олена")
        r = self.pm("observe-scan", "--source", "tracker-csv")
        self.assertEqual(r["my_tasks_total"], 4)
        items = {i["key"]: i for i in r["items"]}
        oct_ = items["2026-10"]
        self.assertEqual((oct_["done"], oct_["on_time"], oct_["late"], oct_["carried_over_sprints"]), (2, 1, 1, 1))
        self.assertEqual((items["open"]["open"], items["open"]["overdue"]), (1, 1))
        self.assertNotIn("Чужа задача", json.dumps(r, ensure_ascii=False))

    def test_tracker_without_needed_columns(self):
        f = self.tmp / "t.csv"
        f.write_text("Key,Summary\nX-1,щось\n", encoding="utf-8")
        self.pm("observe-connect", "--kind", "tracker-csv", "--path", str(f), "--me", "олена")
        r = self.pm("observe-scan", "--source", "tracker-csv")
        self.assertEqual(r["status"], "columns-missing")
        self.assertIn("assignee", r["missing"])

    def test_connector_source_gives_rules_and_remembers_only_hashes(self):
        r = self.pm("observe-connect", "--kind", "mail-connector", "--connector", "пошта", "--me", "Олена")
        self.assertIsNone(r["source"]["path"])
        scan = self.pm("observe-scan", "--source", "mail-connector")
        self.assertEqual(scan["status"], "agent-fetch")
        self.assertTrue(any("надіслав сам користувач" in rule for rule in scan["rules"]))
        self.pm("observe-seen", "--source", "mail-connector", "--items", "msg-a,msg-b", "--mark")
        r = self.pm("observe-seen", "--source", "mail-connector", "--items", "msg-b,msg-c")
        self.assertEqual((r["new"], r["already"]), (["msg-c"], ["msg-b"]))
        stored = (self.home / "observe" / "sources.json").read_text(encoding="utf-8")
        self.assertNotIn("msg-a", stored)
        self.assertEqual(self.pm("observe-scan", "--source", "mail-connector")["since"], "2026-11-27")

    def test_extract_kind_follows_the_source(self):
        ex = {"skill": PERSONA["focus"].split(",")[0], "level": 3, "situation": "с", "action": "д", "result": "р",
              "date": "2026-11-10", "source": "meetings", "kind": "observation"}
        r = self.pm("observe-add", stdin={"extracts": [ex]}, ok=False)
        self.assertIn("зовнішнім", r["message"])
        ok = self.pm("observe-add", stdin={"extracts": [dict(ex, source="feedback-360", kind="review360")]})
        self.assertEqual(ok["status"], "pending")
        self.assertEqual(self.pm("observe-review")["extracts"][0]["kind"], "review360")
        bad = self.pm("observe-add", stdin={"extracts": [dict(ex, source="feedback-360", kind="artifact")]}, ok=False)
        self.assertEqual(bad["status"], "error")


class TestTestMode(Base):
    """0.7: a test run works on its own store; the real store and the Grow PM profile stay as they were."""

    def snapshot(self, root):
        return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}

    def test_real_store_untouched(self):
        self.start()
        self.add(PERSONA["evidence"][0])
        before = self.snapshot(self.home)
        r = self.pm("test-start")
        self.assertEqual((r["status"], r["from"], r["run"]), ("started", "empty", 1))
        self.assertTrue(r["test_mode"])
        self.assertEqual(self.pm("status")["initialized"], False)  # a fresh store, like a new user
        self.pm("init")
        self.pm("profile-set", "--stage", "junior")
        self.add(PERSONA["evidence"][1])
        self.pm("assess-save", stdin={"scores": [{"id": "decisions", "self": 4}]})
        self.pm("undo")
        self.assertEqual(self.snapshot(self.home), before)
        self.assertTrue((self.tmp / "pm-test" / "store" / "profile.json").exists())
        stop = self.pm("test-stop")
        self.assertEqual(stop["status"], "stopped")
        self.assertNotIn("test_mode", stop)
        self.assertEqual(self.pm("status")["profile"]["stage"], "middle")
        self.assertEqual(self.snapshot(self.home), before)

    def test_from_real_is_a_copy(self):
        self.start()
        before = self.snapshot(self.home)
        r = self.pm("test-start", "--from-real")
        self.assertEqual(r["from"], "real")
        self.assertEqual(self.pm("status")["profile"]["stage"], "middle")
        self.pm("profile-set", "--stage", "lead")
        self.assertEqual(self.snapshot(self.home), before)
        again = self.pm("test-start")
        self.assertEqual(again["status"], "active")

    def test_reset_starts_next_run_and_keeps_notes(self):
        self.pm("init")
        self.pm("test-start")
        self.pm("init")
        self.pm("profile-set", "--stage", "lead")
        note = self.pm("test-note", stdin={"skill": "pm-assess", "step": "онбординг", "text": "Опитування почалось до згоди на джерела"})
        self.assertEqual((note["note"]["run"], note["total"]), (1, 1))
        bad = self.pm("test-note", stdin={"text": "пиши на someone" + "@" + "example.org"}, ok=False)
        self.assertEqual(bad["status"], "error")
        r = self.pm("test-reset")
        self.assertEqual((r["status"], r["run"], r["from"]), ("restarted", 2, "empty"))
        self.assertFalse(self.pm("status")["initialized"])
        notes = self.pm("test-notes")
        self.assertEqual(notes["count"], 1)
        self.assertEqual(self.pm("test-notes", "--run", "2")["count"], 0)
        status = self.pm("test-status")
        self.assertEqual((status["active"], status["run"], status["runs"]), (True, 2, 2))
        self.pm("test-stop", "--discard")
        self.assertFalse((self.tmp / "pm-test" / "store").exists())
        self.assertEqual(self.pm("test-notes")["count"], 1)
        self.assertEqual(self.pm("test-notes", "--clear")["removed"], 1)

    def test_note_only_in_test_mode(self):
        self.pm("init")
        r = self.pm("test-note", stdin={"text": "щось"}, ok=False)
        self.assertIn("тестовому режимі", r["message"])
        self.assertEqual(self.pm("test-stop")["status"], "inactive")

    def test_status_notices_plugin_update(self):
        self.pm("test-start")
        active = self.tmp / "pm-test" / "active.json"
        state = json.loads(active.read_text(encoding="utf-8"))
        state["version"] = "0.0.1"
        active.write_text(json.dumps(state), encoding="utf-8")
        self.assertIn("test-reset", self.pm("test-status")["notice"])

    def test_test_folder_cannot_hold_real_store(self):
        self.pm("init")
        self.env["PM_TEST_HOME"] = str(self.home / "inside")
        r = self.pm("test-start", ok=False)
        self.assertIn("PM_TEST_HOME", r["message"])

    def test_growth_goes_to_a_copy(self):
        profile = self.tmp / "grow" / "local-context.md"
        profile.parent.mkdir(parents=True)
        shutil.copy(FIX / "grow-pm" / "local-context.md", profile)
        original = profile.read_text(encoding="utf-8")
        self.pm("test-start")
        self.start()
        self.add(PERSONA["evidence"][0])
        plan = self.pm("growth-plan", "--target", str(profile))
        self.assertIn("pm-test", plan["target"])
        r = self.pm("growth-write", "--target", str(profile), "--confirm", plan["confirm"])
        self.assertEqual(r["status"], "written")
        copy = Path(r["target"])
        self.assertIn("<!-- generated:begin id=growth v=1 -->", copy.read_text(encoding="utf-8"))
        self.assertEqual(profile.read_text(encoding="utf-8"), original)
        self.assertEqual(self.pm("growth-undo")["status"], "restored")
        self.assertEqual(profile.read_text(encoding="utf-8"), original)


class TestAssessContext(Base):
    """0.7: a diagnostic weighs the facts of the user's own work first."""

    def test_context_score_drives_the_gap(self):
        self.start()
        r = self.pm("assess-save", stdin={"sources": ["meetings", "grow-decisions"], "scores": [
            {"id": "decisions", "self": 4, "context": 2, "context_facts": 3, "cases": 4},
            {"id": "autonomy", "self": 3, "cases": 2},
            {"id": "experiments", "self": 3}]})
        self.assertEqual(r["from_context"], ["decisions"])
        self.assertEqual(r["words_only"], ["experiments"])
        self.assertEqual([(g["id"], g["gap"], g["basis"]) for g in r["largest_gaps"]],
                         [("decisions", 2, "context"), ("autonomy", 1, "cases")])
        saved = json.loads(Path(r["path"]).read_text(encoding="utf-8"))
        self.assertEqual(saved["sources"], ["meetings", "grow-decisions"])

    def test_context_needs_facts_and_known_sources(self):
        self.start()
        r = self.pm("assess-save", stdin={"scores": [{"id": "decisions", "self": 4, "context": 2}]}, ok=False)
        self.assertIn("context_facts", r["message"])
        r = self.pm("assess-save", stdin={"sources": ["diary"], "scores": [{"id": "decisions", "self": 4}]}, ok=False)
        self.assertIn("diary", r["message"])

    def test_status_counts_assessments(self):
        self.start()
        self.assertEqual(self.pm("status")["assessments_total"], 0)
        self.pm("assess-save", stdin={"scores": [{"id": "decisions", "self": 4}]})
        self.assertEqual(self.pm("status")["assessments_total"], 1)

    def test_migration_v2_fills_old_assessments(self):
        self.start()
        old = self.home / "seasons" / "2026-H2" / "assessment-2026-10-01.json"
        old.write_text(json.dumps({"date": "2026-10-01", "scores": [
            {"id": "decisions", "self": 4, "cases": 3}, {"id": "autonomy", "self": 3, "cases": None}]}), encoding="utf-8")
        (self.home / ".schema-version").write_text("2\n")
        self.pm("status")
        self.assertEqual((self.home / ".schema-version").read_text().strip(), "3")
        rows = json.loads(old.read_text(encoding="utf-8"))["scores"]
        self.assertEqual([(r["context"], r["basis"]) for r in rows], [(None, "cases"), (None, "words")])
        self.assertTrue(any("before-migration-v2" in p.name for p in (self.home / "backups").iterdir()))
