import json
import os
import subprocess
import sys
import unittest
from helpers import IsolatedCase, FakeOllama, BIN, make_custom_stub

import trio_mcp


class Client:
    def __init__(self, env):
        self.p = subprocess.Popen([sys.executable, str(BIN / "trio-mcp")], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
        self.n = 0

    def send_raw(self, line):
        self.p.stdin.write(line + "\n")
        self.p.stdin.flush()

    def rpc(self, method, params=None):
        self.n += 1
        self.send_raw(json.dumps({"jsonrpc": "2.0", "id": self.n, "method": method, "params": params or {}}))
        return json.loads(self.p.stdout.readline())

    def close(self):
        self.p.stdin.close()
        self.p.wait(timeout=10)
        self.p.stdout.close()
        self.p.stderr.close()


class McpTests(IsolatedCase):
    def setUp(self):
        super().setUp()
        self.fake = FakeOllama(reply="from local")
        self.addCleanup(self.fake.close)
        os.environ["TEAM_LOCAL_URL"] = self.fake.url

    def client(self):
        c = Client(dict(os.environ))
        self.addCleanup(c.close)
        return c

    def test_initialize_echoes_supported_version_else_latest(self):
        c = self.client()
        r = c.rpc("initialize", {"protocolVersion": "2025-03-26"})
        self.assertEqual(r["result"]["protocolVersion"], "2025-03-26")
        self.assertEqual(r["result"]["serverInfo"]["name"], "trio")
        r = c.rpc("initialize", {"protocolVersion": "1999-01-01"})
        self.assertEqual(r["result"]["protocolVersion"], trio_mcp.SUPPORTED[0])

    def test_full_session_list_and_calls(self):
        c = self.client()
        c.rpc("initialize", {"protocolVersion": "2025-06-18"})
        c.send_raw(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}))
        self.assertEqual(c.rpc("ping")["result"], {})
        tools = c.rpc("tools/list")["result"]["tools"]
        names = {t["name"] for t in tools}
        self.assertEqual(names, {"ask_gemini", "ask_grok", "ask_claude", "ask_local", "team_plan", "team_run"})
        for t in tools:
            self.assertEqual(t["inputSchema"]["type"], "object")
            self.assertIn("secrets", t["description"])
        r = c.rpc("tools/call", {"name": "ask_gemini", "arguments": {"question": "hi", "context": "CTX"}})
        self.assertFalse(r["result"]["isError"])
        self.assertEqual(r["result"]["content"][0]["text"], "stub answer from gemini")
        r = c.rpc("tools/call", {"name": "ask_local", "arguments": {"question": "hi"}})
        self.assertEqual(r["result"]["content"][0]["text"], "from local")

    def test_unknown_method_malformed_line_and_unknown_tool(self):
        c = self.client()
        self.assertEqual(c.rpc("does/not/exist")["error"]["code"], -32601)
        c.send_raw("this is not json {")
        bad = json.loads(c.p.stdout.readline())
        self.assertEqual(bad["error"]["code"], -32700)
        self.assertEqual(c.rpc("ping")["result"], {})          # server survived
        self.assertEqual(c.rpc("tools/call", {"name": "nope", "arguments": {}})["error"]["code"], -32602)

    def test_stdout_is_only_json_rpc(self):
        c = self.client()
        c.rpc("initialize", {"protocolVersion": "2025-06-18"})
        c.rpc("tools/call", {"name": "ask_grok", "arguments": {"question": "q"}})
        c.send_raw("garbage")
        c.p.stdin.close()
        rest = c.p.stdout.read()
        for line in rest.splitlines():
            self.assertEqual(json.loads(line)["jsonrpc"], "2.0")

    def test_missing_cli_is_not_listed_and_reports_clearly(self):
        self.remove_stub("grok")
        c = self.client()
        names = {t["name"] for t in c.rpc("tools/list")["result"]["tools"]}
        self.assertNotIn("ask_grok", names)
        r = c.rpc("tools/call", {"name": "ask_grok", "arguments": {"question": "q"}})
        self.assertTrue(r["result"]["isError"])
        self.assertIn("not installed", r["result"]["content"][0]["text"])

    def test_timeout_kills_child_and_returns_is_error(self):
        os.environ["STUB_GEMINI"] = "sleep"
        os.environ["TRIO_MCP_TIMEOUT"] = "1"
        c = self.client()
        r = c.rpc("tools/call", {"name": "ask_gemini", "arguments": {"question": "q"}})
        self.assertTrue(r["result"]["isError"])
        self.assertIn("timed out", r["result"]["content"][0]["text"])
        self.assertEqual(c.rpc("ping")["result"], {})

    def test_bad_arguments(self):
        os.environ["STUB_X"] = "1"
        text, err = trio_mcp.call_tool("ask_gemini", {})
        self.assertTrue(err)
        self.assertIn("question", text)
        text, err = trio_mcp.call_tool("ask_gemini", {"question": "q", "cwd": "/no/such/dir"})
        self.assertTrue(err)
        text, err = trio_mcp.call_tool("team_run", {"task": "t", "lead": "bogus"})
        self.assertTrue(err)

    def test_cwd_is_used_and_output_capped(self):
        repo = self.git_repo()
        text = trio_mcp.tc.cap_output("a" * 500, 100)
        self.assertIn("truncated", text)
        self.assertLess(len(text), 200)
        text, err = trio_mcp.call_tool("ask_claude", {"question": "q", "cwd": str(repo)})
        self.assertFalse(err, text)

    def test_cwd_must_be_inside_allowed_roots(self):
        del os.environ["TRIO_MCP_ROOTS"]
        trio_mcp.START_DIR = str(self.tmp)
        self.addCleanup(setattr, trio_mcp, "START_DIR", None)
        inside = self.git_repo()
        outside = self.tmp.parent                                   # the folder above the start dir
        text, err = trio_mcp.call_tool("ask_claude", {"question": "q", "cwd": str(inside)})
        self.assertFalse(err, text)
        for bad in (str(outside), os.path.abspath(os.sep), str(inside) + os.sep + os.pardir + os.sep + os.pardir, os.path.expanduser("~")):
            text, err = trio_mcp.call_tool("ask_claude", {"question": "q", "cwd": bad})
            self.assertTrue(err, bad)
            self.assertIn("outside the folders", text)
        if os.name != "nt":                                          # (creating a symlink needs a privilege on Windows)
            link = self.tmp / "escape"
            link.symlink_to("/")                                     # symlink pointing out
            text, err = trio_mcp.call_tool("ask_claude", {"question": "q", "cwd": str(link)})
            self.assertTrue(err)
            self.assertIn("outside the folders", text)
        extra_root, extra_dir = ("/usr", "/usr/bin") if os.name != "nt" else (
            os.environ["SystemRoot"], os.path.join(os.environ["SystemRoot"], "System32"))
        os.environ["TRIO_MCP_ROOTS"] = extra_root                    # explicitly allowed extra root
        text, err = trio_mcp.call_tool("ask_claude", {"question": "q", "cwd": extra_dir})
        self.assertFalse(err, text)
        os.environ["TRIO_REPOS"] = str(outside)
        text, err = trio_mcp.call_tool("ask_claude", {"question": "q", "cwd": str(outside)})
        self.assertFalse(err, text)

    def test_start_folder_of_home_or_root_is_too_broad_unless_listed(self):
        del os.environ["TRIO_MCP_ROOTS"]
        for broad in (os.path.abspath(os.sep), os.path.expanduser("~")):
            trio_mcp.START_DIR = broad
            text, err = trio_mcp.call_tool("ask_claude", {"question": "q"})
            self.assertTrue(err, broad)
            self.assertIn("outside the folders", text)
        trio_mcp.START_DIR = os.path.expanduser("~")
        os.environ["TRIO_MCP_ROOTS"] = os.path.expanduser("~")
        self.assertFalse(trio_mcp.call_tool("ask_claude", {"question": "q"})[1])
        self.addCleanup(setattr, trio_mcp, "START_DIR", None)

    def test_omitted_cwd_is_the_start_dir(self):
        trio_mcp.START_DIR = str(self.tmp)
        self.addCleanup(setattr, trio_mcp, "START_DIR", None)
        self.assertEqual(trio_mcp._cwd({})[0], os.path.realpath(str(self.tmp)))

    def test_unhashable_tool_name_is_invalid_params(self):
        c = self.client()
        self.assertEqual(c.rpc("tools/call", {"name": ["x"], "arguments": {}})["error"]["code"], -32602)

    def test_output_cap_applies_through_tools_call(self):
        make_custom_stub(self.stubdir, "gemini", "import sys; sys.stdin.read(); sys.stdout.write('a' * 300000)")
        text, err = trio_mcp.call_tool("ask_gemini", {"question": "q"})
        self.assertFalse(err)
        self.assertLess(len(text), 100_500)
        self.assertIn("truncated", text)

    def test_team_plan_runs_team_without_executing_anything(self):
        os.environ["STUB_LOG"] = str(self.tmp / "log")
        repo = self.git_repo()
        text, err = trio_mcp.call_tool("team_plan", {"task": "explain this repo", "cwd": str(repo)})
        self.assertFalse(err, text)
        self.assertIn("lead", text)


if __name__ == "__main__":
    unittest.main()
