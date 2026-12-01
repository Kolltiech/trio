import json
import os
import time
import unittest
from pathlib import Path
from helpers import IsolatedCase, FakeOllama

import trio_common as tc
import trio_train as tt


class ParseTests(unittest.TestCase):
    def test_score_variants(self):
        self.assertEqual(tt.parse_grade("SCORE: 7/10\nCORRECTIONS: x")["score"], 7.0)
        self.assertEqual(tt.parse_grade("score = 6.5 / 10")["score"], 6.5)
        self.assertEqual(tt.parse_grade("Some preamble\nSCORE: 9")["score"], 9.0)

    def test_malformed_scores(self):
        for bad in ("", "no score here", "SCORE: high/10", "SCORE: 11/10", "SCORE: 99", None):
            self.assertIsNone(tt.parse_grade(bad)["score"], bad)

    def test_corrections_and_lessons(self):
        g = tt.parse_grade("SCORE: 4/10\nCORRECTIONS: forgot the edge case\nLESSONS:\n- one\n* two\n3. three\n- four")
        self.assertEqual(g["corrections"], "forgot the edge case")
        self.assertEqual(g["lessons"], ["one", "two", "three"])

    def test_consolidation_cap_dedupe_and_secrets(self):
        text = "\n".join(f"LESSON: Distinct lesson number {i} about naming" for i in range(9))
        self.assertEqual(len(tt.parse_lessons(text)), tt.MAX_LESSONS)
        got = tt.parse_lessons("LESSON: Prefer small functions here\nLESSON: prefer SMALL functions here!\n"
                               "LESSON: password = 'abcdefghijkl1234'\nLESSON: Brand new rule about tests",
                               existing=["Brand new rule about tests"])
        self.assertEqual(got, ["Prefer small functions here"])
        self.assertLessEqual(len(tt.parse_lessons("LESSON: " + "x" * 1000)[0]), tt.MAX_LESSON_CHARS)

    def test_task_parsing(self):
        self.assertEqual(tt.parse_tasks('here: ["a task", {"task": "b task"}, ""]', 5), ["a task", "b task"])
        self.assertEqual(tt.parse_tasks("nothing", 3), [])
        self.assertEqual(tt.parse_tasks('["x", "y", "z"]', 2), ["x", "y"])
        self.assertEqual(tt.parse_tasks('["use key AKIAABCDEFGHIJKLMNOP now", "ok task"]', 3), ["ok task"])


class SecretFilterTests(IsolatedCase):
    def test_every_pattern_is_filtered(self):
        names = [".env", ".env.local", ".envrc", "a/server.pem", "k.key", "AuthKey.p8", "cert.p12", "Secrets.plist",
                 "aws_credentials.txt", "credentials.json", "my.keystore", "google-services.json",
                 "GoogleService-Info.plist", "sub/dir/.env.production"]
        for n in names:
            self.assertTrue(tc.is_secret_file(n), n)
        for ok in ("main.py", "README.md", "src/environment.py", "docs/key-ideas.md"):
            self.assertFalse(tc.is_secret_file(ok), ok)

    def test_shareable_files_excludes_secret_binary_and_ignored(self):
        files = {"main.py": "print(1)\n", "README.md": "hi\n", ".env": "A=1\n", "cfg/server.pem": "x\n",
                 "Secrets.plist": "x\n", "keys/my.keystore": "x\n", "logo.png": "\x89PNG\0\0", "blob.dat": "a\0b",
                 ".gitignore": "ignored.txt\nbuild/\n", "ignored.txt": "x\n", "build/out.js": "x\n",
                 "google-services.json": "{}\n", "app/credentials.yml": "x\n"}
        repo = self.git_repo("sec", files)
        got = set(tc.shareable_files(repo))
        self.assertEqual(got, {"main.py", "README.md", ".gitignore"})

    def test_excerpts_with_secret_shapes_are_dropped(self):
        repo = self.git_repo("ex", {"a.py": "key = 'AKIAABCDEFGHIJKLMNOP'\n", "b.py": "def ok():\n    return 1\n"})
        ex = tt.pick_excerpts(repo, tc.shareable_files(repo))
        self.assertEqual([f for f, _ in ex], ["b.py"])
        self.assertTrue(tc.has_secret_shape("-----BEGIN RSA PRIVATE KEY-----"))
        self.assertTrue(tc.has_secret_shape('password = "hunter2hunter2"'))
        self.assertFalse(tc.has_secret_shape("def add(a, b): return a + b"))


from secret_corpus import POSITIVES, NEGATIVES, SECOND_BATCH

TYPED_DECLARATIONS = [
    'let secret: String = "0123456789abcdef"', 'val password: String = "Passw0rd!2024"',
    'API_KEY: str = "Tr0ub4dor&3xx"', 'const token: string = "abcDEF0123456789"',
    'secret: password = "abc1234567"', 'TASKSECRET: DB_PASSWORD = "PLANTEDtaskfile0123"',
]
ORDINARY_NEGATIVES = [
    "password_field = get_input()", "token_count = 5", "if key in cache:", "def check_password(user, password):",
    'password = request.form["password"]', 'api_key = os.environ["API_KEY"]', "secret = None", "max_tokens = 4096",
    "auth_token = get_token(user)", "PASSWORD_MIN_LENGTH = 12", "token = tokens[i]",
    "token_count_total = 1234567890", "tokenizer = Tokenizer(vocab)", "for token in tokens:",
    "secret_manager = SecretManager()", "api_key = None  # set later", "password: ${DB_PASSWORD}",
    "git clone https://github.com/org/repo", "url = 'http://localhost:8080/path'", "def add(a, b): return a + b",
]


class SecretDetectorTests(unittest.TestCase):
    def test_reviewer_corpus_positives_are_all_caught(self):
        missed = [p for p in POSITIVES + SECOND_BATCH + TYPED_DECLARATIONS if not tc.has_secret_shape(p)]
        self.assertEqual(missed, [])
        self.assertGreaterEqual(len(POSITIVES + SECOND_BATCH), 180)

    def test_authorization_header_in_a_dict_is_removed(self):
        for line in ('"Authorization": "Bearer Xk29fj3nQabcdef"',
                     'headers = {"Authorization": "Basic dXNlcjpYazI5ZmozblE="}',
                     "'Authorization': 'Bearer Xk29fj3nQabcdef'",
                     'Authorization: Bearer Xk29fj3nQabcdef'):
            clean, removed, _ = tc.sanitize("x = 1\n" + line + "\ny = 2")
            self.assertEqual(removed, 1, line)
            self.assertNotIn("Xk29", clean, line)
            self.assertNotIn("dXNlcjpY", clean, line)
        for line in ('headers = {"Authorization": "Bearer " + token}',
                     'headers["Authorization"] = f"Bearer ${TOKEN}"'):
            self.assertEqual(tc.sanitize(line)[1], 0, line)

    def test_every_positive_is_removed_by_sanitize(self):
        for p in POSITIVES + SECOND_BATCH + TYPED_DECLARATIONS:
            clean, removed, _ = tc.sanitize("def f():\n    pass\n" + p + "\nreturn 1")
            self.assertGreaterEqual(removed, 1, p)
            for secret in ("hunter2", "Summer2024", "Passw0rd", "PLANTED", "0123456789abcdef"):
                if secret in p:
                    self.assertNotIn(secret, clean, p)

    def test_ordinary_code_is_mostly_untouched_and_never_drops_a_task(self):
        fp = [n for n in NEGATIVES + ORDINARY_NEGATIVES if tc.has_secret_shape(n)]
        rate = len(fp) / len(NEGATIVES + ORDINARY_NEGATIVES)
        self.assertLessEqual(rate, 0.05, fp)                        # redacting a harmless line is acceptable, but rare
        for batch in (NEGATIVES, ORDINARY_NEGATIVES):
            clean, removed, total = tc.sanitize("\n".join(batch))
            self.assertFalse(tc.too_redacted(removed, total))
        self.assertIsNone(tc.guard_outbound("\n".join(NEGATIVES + ORDINARY_NEGATIVES)))

    def test_sanitize_replaces_the_whole_line_and_is_idempotent(self):
        text = "a = 1\nDB_PASSWORD = 'hunter2hunter2'\nb = 2\nc = 3"
        clean, removed, total = tc.sanitize(text)
        self.assertEqual(clean, "a = 1\n" + tc.REDACTION_MARK + "\nb = 2\nc = 3")
        self.assertEqual((removed, total), (1, 4))
        self.assertEqual(tc.sanitize(clean)[0], clean)

    def test_pem_block_and_yaml_block_scalar_are_removed_whole(self):
        pem = "x = 1\n-----BEGIN RSA PRIVATE KEY-----\nMIIEabc\nDEFghi\n-----END RSA PRIVATE KEY-----\ny = 2"
        clean, removed, _ = tc.sanitize(pem)
        self.assertNotIn("MIIE", clean)
        self.assertEqual(removed, 4)
        clean, removed, _ = tc.sanitize("password: |\n  hunter2hunter2\nother: 1")
        self.assertNotIn("hunter2", clean)
        self.assertIn("other: 1", clean)

    def test_task_is_dropped_only_when_more_than_a_third_is_removed(self):
        keep = "\n".join(["x = 1", "y = 2", 'PASSWORD = "hunter2hunter2"', "z = 3", "w = 4", "v = 5"])
        self.assertIsNotNone(tt.clean_task(keep)[0])
        self.assertEqual(tt.clean_task(keep)[1], 1)
        drop = "\n".join(['PASSWORD = "hunter2hunter2"', 'API_KEY = "abcd1234efgh"', "x = 1"])
        self.assertIsNone(tt.clean_task(drop)[0])

    def test_notice_text_is_honest(self):
        n = tc.TRAIN_NOTICE.format(teachers="grok, gemini")
        for needle in ("grok, gemini", "best-effort", "live secrets", "excerpts"):
            self.assertIn(needle, n)


class OutboundGuardTests(IsolatedCase):
    def test_teacher_call_refuses_secret_prompts_without_running_the_cli(self):
        t = tt.Teachers(["grok"])
        out, err = t.call("grok", 'config = {"DB_PASSWORD": "hunter2hunter2"}')
        self.assertEqual(out, "")
        self.assertTrue(err.startswith("blocked:"))
        self.assertEqual(t.calls, 0)
        self.assertFalse((self.tmp / "stub.log").exists())

    def test_task_sources_are_filtered(self):
        tasks = self.tmp / "t.txt"
        tasks.write_text('Fix this: DB_PASSWORD = "hunter2hunter2"\nWrite add(a, b).\n')
        fake = FakeOllama(reply="attempt")
        self.addCleanup(fake.close)
        os.environ.update(TEAM_LOCAL_URL=fake.url, TEAM_LOCAL_MODEL="m")
        r = self.run_script("trio-train", "--task-file", str(tasks), "--dry-run", "--teachers", "grok", cwd=self.git_repo(), timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("hunter2", (self.tmp / "stub.log").read_text() if (self.tmp / "stub.log").exists() else "")
        log = next((tc.data_home() / "train" / "runs").glob("*.jsonl")).read_text()
        self.assertEqual(log.count('"type": "task"'), 1)

    def test_secret_in_local_attempt_is_not_sent_to_teachers(self):
        fake = FakeOllama(reply='Here you go: DB_PASSWORD = "hunter2hunter2"')
        self.addCleanup(fake.close)
        os.environ.update(TEAM_LOCAL_URL=fake.url, TEAM_LOCAL_MODEL="m")
        tasks = self.tmp / "t.txt"
        tasks.write_text("Write add(a, b).\n")
        r = self.run_script("trio-train", "--task-file", str(tasks), "--dry-run", "--teachers", "grok", cwd=self.git_repo(), timeout=60)
        self.assertEqual(r.returncode, 1)                           # nothing could be graded
        self.assertIn("not sent to teachers", r.stderr)
        self.assertFalse((self.tmp / "stub.log").exists())          # grok was never run

    def test_config_like_and_secret_named_files_are_never_excerpted(self):
        files = {"app.py": "def f():\n    return 1\n", "settings.py": "X = 1\n", "deploy.yaml": "a: 1\n",
                 "data.json": "{}\n", "secrets.py": "A = 1\n", ".npmrc": "x\n", "id_rsa": "x\n", "config.ini": "[a]\n"}
        repo = self.git_repo("cfgrepo", files)
        listed = tc.shareable_files(repo)
        self.assertNotIn("secrets.py", listed)
        self.assertNotIn(".npmrc", listed)
        self.assertNotIn("id_rsa", listed)
        names = [f for f, _ in tt.pick_excerpts(repo, listed)]
        self.assertEqual(names, ["app.py"])

    def test_new_secret_file_patterns(self):
        for n in ("id_rsa", "id_ed25519.pub", "a/b/.npmrc", ".netrc", ".pypirc", "x.pfx", "x.jks", "api.token", "my_secret_notes.md"):
            self.assertTrue(tc.is_secret_file(n), n)

    def test_consolidation_input_is_redacted_before_sending(self):
        os.environ["STUB_PROMPT_LOG"] = str(self.tmp / "prompts.log")
        t = tt.Teachers(["gemini"])
        props = [("grok", "Prefer small functions"), ("grok", "Handle empty input"), ("gemini", "Name things well"),
                 ("gemini", 'use password = "Abcd1234efgh" here')]
        out, err = t.call("gemini", tt.consolidate_prompt(props, "- an old lesson\n- another old lesson"))
        self.assertEqual(err, "")
        sent = (self.tmp / "prompts.log").read_text()
        self.assertNotIn("Abcd1234efgh", sent)
        self.assertIn(tc.REDACTION_MARK, sent)
        self.assertEqual(t.redacted, 1)

    def test_task_with_a_secret_line_is_sent_redacted_and_logged_by_count_only(self):
        os.environ["STUB_PROMPT_LOG"] = str(self.tmp / "prompts.log")
        fake = FakeOllama(reply="my attempt")
        self.addCleanup(fake.close)
        os.environ.update(TEAM_LOCAL_URL=fake.url, TEAM_LOCAL_MODEL="m")
        tasks = self.tmp / "t.txt"
        tasks.write_text("[\"Review this config loader:\\nimport os\\nDB_PASSWORD = 'hunter2hunter2'\\n"
                         "def load():\\n    return os.environ\\n\\n# done\\nx = 1\\ny = 2\\nz = 3\"]")
        r = self.run_script("trio-train", "--task-file", str(tasks), "--dry-run", "--teachers", "grok",
                            cwd=self.git_repo(), timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        sent = (self.tmp / "prompts.log").read_text()
        self.assertNotIn("hunter2", sent)
        self.assertIn(tc.REDACTION_MARK, sent)
        log = next((tc.data_home() / "train" / "runs").glob("*.jsonl")).read_text()
        self.assertNotIn("hunter2", log)
        recs = [json.loads(x) for x in log.splitlines()]
        self.assertEqual([x["redacted_lines"] for x in recs if x["type"] == "task"], [1])

    def test_consent_notice_is_printed_before_the_first_cloud_call(self):
        fake = FakeOllama(reply="a")
        self.addCleanup(fake.close)
        os.environ.update(TEAM_LOCAL_URL=fake.url, TEAM_LOCAL_MODEL="m")
        errfile = self.tmp / "err.txt"
        os.environ["STUB_ERRFILE"] = str(errfile)
        repo = self.git_repo()
        import subprocess, sys
        from helpers import BIN
        with open(errfile, "w") as ef:
            r = subprocess.run([sys.executable, str(BIN / "trio-train"), "--tasks", "1", "--dry-run", "--teachers", "grok"],
                               cwd=repo, stderr=ef, stdout=subprocess.PIPE, text=True, env=dict(os.environ), timeout=60)
        self.assertEqual(r.returncode, 0)
        marks = [l for l in (self.tmp / "stub.log").read_text().splitlines() if l.startswith("NOTICE_BEFORE_CALL")]
        self.assertTrue(marks)
        self.assertEqual(set(marks), {"NOTICE_BEFORE_CALL=1"})        # every cloud call came after the notice


@unittest.skipIf(os.name == "nt", "POSIX file modes (0600/0700) do not exist on Windows; modes are best effort there and must not raise (test_windows.py)")
class PermissionTests(IsolatedCase):
    def test_log_and_lessons_are_private(self):
        repo = self.git_repo()
        p = tc.append_lessons(repo, ["a lesson that is long enough"], date="2026-11-01")
        self.assertEqual(p.stat().st_mode & 0o777, 0o600)
        log = tt.Log(tt.runs_dir() / "x.jsonl", "x")
        log.write("start")
        log.close()
        self.assertEqual((tt.runs_dir() / "x.jsonl").stat().st_mode & 0o777, 0o600)


class TrainBase(IsolatedCase):
    def setUp(self):
        super().setUp()
        self.fake = FakeOllama(reply="my attempt")
        self.addCleanup(self.fake.close)
        os.environ["TEAM_LOCAL_URL"] = self.fake.url
        os.environ["TEAM_LOCAL_MODEL"] = "fake-model:latest"
        os.environ["STUB_COUNT"] = str(self.tmp / "count")
        self.repo = self.git_repo()

    def train(self, *args, stdin=""):
        return self.run_script("trio-train", *args, cwd=self.repo, stdin=stdin, timeout=120)

    def logs(self):
        d = tc.data_home() / "train" / "runs"
        return sorted(d.glob("*.jsonl")) if d.exists() else []

    def lessons_file(self):
        return tc.lessons_path(tc.project_root(self.repo))


class TrainRunTests(TrainBase):
    def test_dry_run_saves_no_lessons_but_writes_valid_log(self):
        r = self.train("--tasks", "2", "--dry-run")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("NOT saved", r.stdout)
        self.assertIn("overall 7.00", r.stdout)          # (8 + 6 + 7) / 3 teachers, same on every task
        self.assertFalse(self.lessons_file().exists())
        (log,) = self.logs()
        recs = [json.loads(x) for x in log.read_text().splitlines()]
        kinds = [x["type"] for x in recs]
        self.assertEqual(kinds.count("task"), 2)
        self.assertEqual(kinds.count("attempt"), 2)
        self.assertEqual(kinds.count("grade"), 6)
        self.assertEqual(kinds[-1], "summary")
        self.assertTrue(all("run" in x and "t" in x for x in recs))

    def test_real_run_saves_at_most_five_lessons_then_lask_shows_them(self):
        os.environ["STUB_CLAUDE"] = os.environ["STUB_GROK"] = os.environ["STUB_GEMINI"] = "ok"
        r = self.train("--tasks", "2")
        self.assertEqual(r.returncode, 0, r.stderr)
        text = self.lessons_file().read_text()
        lines = [l for l in text.splitlines() if l.startswith("- [")]
        self.assertTrue(1 <= len(lines) <= 5, text)
        self.assertIn(time.strftime("%Y-%m-%d"), lines[0])
        out = self.run_script("lask", "--lessons", cwd=self.repo)
        self.assertIn("Prefer small pure functions", out.stdout)
        # the next attempt carries the lessons
        n = len(self.fake.requests)
        self.train("--tasks", "2", "--dry-run")
        attempts = [q for q in self.fake.requests[n:]]
        self.assertTrue(any("Prefer small pure functions" in q["messages"][0]["content"] for q in attempts))

    def test_consolidation_never_exceeds_five(self):
        os.environ["STUB_CLAUDE"] = "many"          # grades normally, then proposes 9 lessons when merging
        tasks = self.tmp / "t.txt"
        tasks.write_text("# comment\nWrite add(a, b).\nWrite sub(a, b).\n")
        r = self.train("--teachers", "claude", "--task-file", str(tasks))
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = [l for l in self.lessons_file().read_text().splitlines() if l.startswith("- [")]
        self.assertEqual(len(lines), 5)
        # a second run does not re-add what exists, and never goes over 5 new lessons per run
        self.train("--teachers", "claude", "--task-file", str(tasks))
        lines = [l for l in self.lessons_file().read_text().splitlines() if l.startswith("- [")]
        self.assertEqual(len(lines), 5 + 4)         # the stub's 9 lessons: 5 already known, 4 new

    def test_teacher_failing_mid_run_is_dropped_and_run_completes(self):
        tasks = self.tmp / "t.txt"
        tasks.write_text("Task one.\nTask two.\nTask three.\n")
        os.environ["STUB_GEMINI"] = "flaky"
        r = self.train("--task-file", str(tasks), "--dry-run")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("dropped     gemini", r.stdout)
        recs = [json.loads(x) for x in self.logs()[0].read_text().splitlines()]
        g = [x for x in recs if x["type"] == "grade" and x["teacher"] == "gemini"]
        self.assertEqual([x["score"] for x in g], [6.0, None])      # one good grade, then dropped (not called again)

    def test_missing_and_garbage_teachers_are_dropped_fails_only_if_none(self):
        self.remove_stub("claude")
        os.environ["STUB_GROK"] = "garbage"
        tasks = self.tmp / "t.txt"
        tasks.write_text("Task one.\n")
        r = self.train("--task-file", str(tasks), "--dry-run")
        self.assertEqual(r.returncode, 0, r.stderr)                 # gemini still graded
        self.assertIn("dropped     grok", r.stdout)
        os.environ["STUB_GEMINI"] = "fail"
        r = self.train("--task-file", str(tasks), "--dry-run")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no teacher", r.stderr + r.stdout)

    def test_no_local_model_is_a_clear_failure(self):
        os.environ["TEAM_LOCAL_URL"] = "http://127.0.0.1:9"
        r = self.train("--dry-run")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no local model", r.stderr)

    def test_not_a_git_repo_needs_a_task_file(self):
        d = self.tmp / "plain"
        d.mkdir()
        r = self.run_script("trio-train", "--dry-run", cwd=d)
        self.assertEqual(r.returncode, 1)
        self.assertIn("git repo", r.stderr)

    def test_teachers_never_get_secret_files_and_run_in_empty_dir(self):
        repo = self.git_repo("leaky", {"main.py": "def f():\n    return 1\n", ".env": "TOKEN=supersecretvalue1234\n",
                                       "Secrets.plist": "supersecretvalue1234\n"})
        r = self.run_script("trio-train", "--tasks", "1", "--dry-run", cwd=repo, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        prompt_log = (self.tmp / "stub.log").read_text()
        self.assertNotIn("supersecret", prompt_log)

    def test_replay_prints_score_change(self):
        r = self.train("--tasks", "2", "--dry-run")
        self.assertEqual(r.returncode, 0, r.stderr)
        os.environ["STUB_GROK"] = "ok"
        r2 = self.train("--replay", "last", "--dry-run")
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertIn("replay of", r2.stdout)
        self.assertIn("overall 7.00 -> 7.00  (+0.00)", r2.stdout)
        self.assertIn("grok: 8.00 -> 8.00", r2.stdout)
        self.assertEqual(len(self.logs()), 2)
        self.assertFalse(self.lessons_file().exists())
        r3 = self.train("--replay", "nonexistent")
        self.assertEqual(r3.returncode, 1)

    def test_help_documents_cost_and_nature(self):
        r = self.train("--help")
        for needle in ("LESSON MEMORY, not weight training", "N + N x (teachers) + 1", "--dry-run", "--replay"):
            self.assertIn(needle, r.stdout)


class AutoTrainTests(TrainBase):
    def setUp(self):
        super().setUp()
        self.consent()

    def consent(self, value="1"):
        (self.cfg / "trio").mkdir(exist_ok=True)
        (self.cfg / "trio" / "config").write_text(f"TRIO_TRAIN={value}\n")

    def test_due_logic_with_stamp(self):
        root = tc.project_root(self.repo)
        self.assertTrue(tt.auto_due(root))
        tt.stamp_path(root).parent.mkdir(parents=True)
        tt.stamp_path(root).write_text(str(1000.0))
        os.environ["TRIO_TRAIN_EVERY_HOURS"] = "20"
        self.assertFalse(tt.auto_due(root, now=1000.0 + 19 * 3600))
        self.assertTrue(tt.auto_due(root, now=1000.0 + 21 * 3600))
        tt.stamp_path(root).write_text("garbage")
        self.assertTrue(tt.auto_due(root))

    def test_lock_excludes_second_runner_and_recovers_when_stale(self):
        self.assertTrue(tt.acquire_lock())
        self.assertFalse(tt.acquire_lock())
        tt.release_lock()
        self.assertTrue(tt.acquire_lock())
        (tt.lock_dir() / "pid").write_text("999999999")           # owner is gone
        self.assertTrue(tt.acquire_lock())
        tt.release_lock()
        self.assertTrue(tt.acquire_lock())
        old = time.time() - tt.LOCK_STALE_SECONDS - 10
        os.utime(tt.lock_dir(), (old, old))
        self.assertTrue(tt.acquire_lock())                        # same pid but ancient -> treated as stale
        tt.release_lock()

    def test_auto_check_reasons(self):
        r = self.train("--auto-check")
        self.assertEqual(r.returncode, 0, r.stderr)
        os.environ["TRIO_TRAIN"] = "0"                            # the environment can switch it off
        r = self.train("--auto-check")
        self.assertEqual(r.returncode, 1)
        self.assertIn("background training is off", r.stderr)
        del os.environ["TRIO_TRAIN"]
        os.environ["TRIO_ON_START"] = "echo mine"
        r = self.train("--auto-check")
        self.assertEqual(r.returncode, 1)
        self.assertIn("TRIO_ON_START", r.stderr)
        del os.environ["TRIO_ON_START"]
        for n in ("claude", "grok", "gemini"):
            self.remove_stub(n)
        self.assertEqual(self.train("--auto-check").returncode, 1)

    def test_no_consent_no_auto_train(self):
        (self.cfg / "trio" / "config").unlink()                   # no config at all
        self.assertEqual(self.train("--auto-check").returncode, 1)
        self.assertEqual(self.train("--auto").returncode, 0)
        self.assertEqual(self.logs(), [])
        self.consent("0")
        self.assertEqual(self.train("--auto-check").returncode, 1)
        (self.cfg / "trio" / "config").write_text("TEAM_OWNER=x\n")   # key absent
        self.assertEqual(self.train("--auto-check").returncode, 1)
        (self.cfg / "trio" / "config").unlink()
        os.environ["TRIO_TRAIN"] = "1"                            # env alone cannot give consent
        self.assertEqual(self.train("--auto-check").returncode, 1)

    def test_manual_run_prints_the_notice(self):
        r = self.train("--tasks", "1", "--dry-run")
        self.assertIn("excerpts of this repo's tracked text files", r.stderr)

    def test_auto_run_stamps_then_skips_until_due(self):
        os.environ["TRIO_TRAIN_EVERY_HOURS"] = "20"
        r = self.train("--auto")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(tt.stamp_path(tc.project_root(self.repo)).exists())
        self.assertTrue(self.lessons_file().exists())
        self.assertFalse(tt.lock_dir().exists())                  # lock released
        n = len(self.logs())
        r = self.train("--auto")
        self.assertIn("ran recently", r.stderr)
        self.assertEqual(len(self.logs()), n)

    def test_auto_skips_when_lock_held(self):
        self.assertTrue(tt.acquire_lock())
        r = self.train("--auto")
        self.assertEqual(r.returncode, 0)
        self.assertIn("another run is in progress", r.stderr)
        self.assertEqual(self.logs(), [])


if __name__ == "__main__":
    unittest.main()
