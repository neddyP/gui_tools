"""The server must speak MCP correctly, in both the new (2026) and the old (handshake) dialect."""

import contextlib
import io
import json
import os
import threading
import time
import unittest

from gui_tools import mcp

NEW = "2026-07-28"


def meta(version=NEW):
    return {
        "io.modelcontextprotocol/protocolVersion": version,
        "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "1"},
        "io.modelcontextprotocol/clientCapabilities": {},
    }


class Client:
    """Talks to a server running in a thread, over real pipes, exactly like Claude Code does."""

    def __init__(self, tools):
        c2s_r, c2s_w = os.pipe()
        s2c_r, s2c_w = os.pipe()
        self.to_server = os.fdopen(c2s_w, "wb", buffering=0)
        self.from_server = os.fdopen(s2c_r, "rb")
        server = mcp.Server("gui_tools", "9.9", "use me well", tools)
        infile, outfile = os.fdopen(c2s_r, "rb"), os.fdopen(s2c_w, "wb", buffering=0)

        def run():
            with infile, outfile:
                server.serve(infile, outfile)

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()
        self.next_id = 0

    def send_raw(self, data: bytes):
        self.to_server.write(data)

    def send(self, **message):
        self.send_raw(json.dumps({"jsonrpc": "2.0", **message}).encode() + b"\n")

    def read(self):
        line = self.from_server.readline()
        return json.loads(line) if line else None

    def ask(self, method, params=None, version=NEW):
        self.next_id += 1
        params = dict(params or {})
        if version:
            params["_meta"] = meta(version)
        self.send(id=self.next_id, method=method, params=params)
        reply = self.read()
        assert reply["id"] == self.next_id, reply
        return reply

    def close(self):
        self.to_server.close()


def tool(name, handler, schema=None, **kw):
    return mcp.Tool(
        name=name,
        title=name.title(),
        description=f"does {name}",
        schema=schema or {"type": "object", "properties": {}, "additionalProperties": False},
        handler=handler,
        **kw,
    )


def echo(args, call):
    return [mcp.text(f"hello {args['who']}")]


ECHO = tool(
    "echo",
    echo,
    {
        "type": "object",
        "properties": {"who": {"type": "string", "description": "a name"}},
        "required": ["who"],
        "additionalProperties": False,
    },
    read_only=True,
)


class McpTest(unittest.TestCase):
    def client(self, *tools):
        client = Client(list(tools) or [ECHO])
        self.addCleanup(client.from_server.close)
        self.addCleanup(client.thread.join, 3)
        self.addCleanup(client.close)
        return client


class NewDialect(McpTest):
    def test_discover_lists_versions_identity_and_instructions(self):
        result = self.client().ask("server/discover")["result"]
        self.assertEqual(result["resultType"], "complete")
        self.assertIn(NEW, result["supportedVersions"])
        self.assertIn("2025-11-25", result["supportedVersions"])
        self.assertEqual(result["capabilities"], {"tools": {}})
        self.assertEqual(result["instructions"], "use me well")
        self.assertEqual(
            result["_meta"]["io.modelcontextprotocol/serverInfo"],
            {"name": "gui_tools", "version": "9.9"},
        )

    def test_unknown_version_is_refused_with_the_supported_list(self):
        error = self.client().ask("tools/list", version="2031-01-01")["error"]
        self.assertEqual(error["code"], -32022)
        self.assertEqual(error["data"]["requested"], "2031-01-01")
        self.assertIn(NEW, error["data"]["supported"])

    def test_request_without_metadata_before_any_handshake_is_malformed(self):
        self.assertEqual(self.client().ask("tools/list", version=None)["error"]["code"], -32602)

    def test_tool_list_carries_schema_hints_and_caching(self):
        result = self.client().ask("tools/list")["result"]
        self.assertEqual(result["resultType"], "complete")
        self.assertIsInstance(result["ttlMs"], int)
        entry = result["tools"][0]
        self.assertEqual(entry["name"], "echo")
        self.assertEqual(entry["inputSchema"]["required"], ["who"])
        self.assertIs(entry["annotations"]["readOnlyHint"], True)

    def test_tool_list_keeps_the_given_order(self):
        names = ["zeta", "alpha", "mid"]
        client = self.client(*[tool(n, echo) for n in names])
        for _ in range(2):
            listed = client.ask("tools/list")["result"]["tools"]
            self.assertEqual([t["name"] for t in listed], names)

    def test_calling_a_tool_returns_its_content(self):
        result = self.client().ask("tools/call", {"name": "echo", "arguments": {"who": "Ada"}})["result"]
        self.assertEqual(result["content"], [{"type": "text", "text": "hello Ada"}])
        self.assertIs(result["isError"], False)
        self.assertEqual(result["resultType"], "complete")


class OldDialect(McpTest):
    def handshake(self, client, version):
        return client.ask(
            "initialize",
            {"protocolVersion": version, "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}},
            version=None,
        )["result"]

    def test_handshake_accepts_a_version_it_knows(self):
        result = self.handshake(self.client(), "2025-06-18")
        self.assertEqual(result["protocolVersion"], "2025-06-18")
        self.assertEqual(result["serverInfo"]["name"], "gui_tools")
        self.assertEqual(result["instructions"], "use me well")

    def test_handshake_offers_its_newest_old_version_for_an_unknown_one(self):
        self.assertEqual(self.handshake(self.client(), "1999-01-01")["protocolVersion"], "2025-11-25")

    def test_plain_requests_work_after_the_handshake(self):
        client = self.client()
        self.handshake(client, "2025-06-18")
        client.send(method="notifications/initialized")
        self.assertEqual(client.ask("ping", version=None)["result"], {})
        self.assertEqual(client.ask("tools/list", version=None)["result"]["tools"][0]["name"], "echo")
        reply = client.ask("tools/call", {"name": "echo", "arguments": {"who": "Bob"}}, version=None)
        self.assertEqual(reply["result"]["content"][0]["text"], "hello Bob")


class Mistakes(McpTest):
    def test_unknown_method(self):
        self.assertEqual(self.client().ask("resources/list")["error"]["code"], -32601)

    def test_unknown_tool(self):
        reply = self.client().ask("tools/call", {"name": "nope", "arguments": {}})
        self.assertEqual(reply["error"]["code"], -32602)
        self.assertIn("nope", reply["error"]["message"])

    def test_bad_argument_comes_back_as_a_readable_tool_error(self):
        result = self.client().ask("tools/call", {"name": "echo", "arguments": {}})["result"]
        self.assertIs(result["isError"], True)
        self.assertIn("who", result["content"][0]["text"])

    def test_tool_error_text_reaches_the_model(self):
        def refuse(args, call):
            raise mcp.ToolError("the window is gone, call list_windows")

        result = self.client(tool("refuse", refuse)).ask("tools/call", {"name": "refuse", "arguments": {}})["result"]
        self.assertIs(result["isError"], True)
        self.assertEqual(result["content"][0]["text"], "the window is gone, call list_windows")

    def test_a_crashing_tool_does_not_take_the_server_down(self):
        def crash(args, call):
            return 1 / 0

        client = self.client(tool("crash", crash), ECHO)
        with contextlib.redirect_stderr(io.StringIO()) as noise:
            result = client.ask("tools/call", {"name": "crash", "arguments": {}})["result"]
        self.assertIn("1 / 0", noise.getvalue())
        self.assertIs(result["isError"], True)
        self.assertIn("ZeroDivisionError", result["content"][0]["text"])
        again = client.ask("tools/call", {"name": "echo", "arguments": {"who": "you"}})["result"]
        self.assertEqual(again["content"][0]["text"], "hello you")

    def test_garbage_line_is_reported_and_the_next_line_still_works(self):
        client = self.client()
        client.send_raw(b"{not json\n")
        self.assertEqual(client.read()["error"]["code"], -32700)
        self.assertIn("result", client.ask("server/discover"))

    def test_a_non_object_message_is_refused(self):
        client = self.client()
        client.send_raw(b"[1,2]\n")
        self.assertEqual(client.read()["error"]["code"], -32600)

    def test_blank_lines_and_unknown_notifications_are_ignored(self):
        client = self.client()
        client.send_raw(b"\n")
        client.send(method="notifications/whatever")
        self.assertIn("result", client.ask("server/discover"))


class OrderAndCancel(McpTest):
    def test_calls_run_one_at_a_time_in_order(self):
        seen = []

        def slow(args, call):
            seen.append(("start", args["n"]))
            time.sleep(0.05)
            seen.append(("end", args["n"]))
            return [mcp.text(str(args["n"]))]

        schema = {"type": "object", "properties": {"n": {"type": "integer"}}, "required": ["n"]}
        client = self.client(tool("slow", slow, schema))
        for n in (1, 2, 3):
            client.send(id=n, method="tools/call", params={"name": "slow", "arguments": {"n": n}, "_meta": meta()})
        self.assertEqual([client.read()["id"] for _ in range(3)], [1, 2, 3])
        self.assertEqual(seen, [(w, n) for n in (1, 2, 3) for w in ("start", "end")])

    def test_server_still_answers_while_a_tool_is_busy(self):
        release = threading.Event()
        client = self.client(tool("busy", lambda a, c: (release.wait(5), [mcp.text("done")])[1]))
        client.send(id=1, method="tools/call", params={"name": "busy", "arguments": {}, "_meta": meta()})
        client.send(id=2, method="server/discover", params={"_meta": meta()})
        self.assertEqual(client.read()["id"], 2)
        release.set()
        self.assertEqual(client.read()["id"], 1)

    def test_cancelling_a_running_call_wakes_it_and_sends_no_reply(self):
        woken = threading.Event()

        def wait(args, call):
            call.on_cancel(woken.set)
            woken.wait(5)
            return [mcp.text("too late")]

        client = self.client(tool("wait", wait), ECHO)
        client.send(id=1, method="tools/call", params={"name": "wait", "arguments": {}, "_meta": meta()})
        time.sleep(0.1)
        client.send(method="notifications/cancelled", params={"requestId": 1, "_meta": meta()})
        client.send(id=2, method="tools/call", params={"name": "echo", "arguments": {"who": "x"}, "_meta": meta()})
        self.assertEqual(client.read()["id"], 2)
        self.assertTrue(woken.is_set())

    def test_cancelling_a_queued_call_means_it_never_starts(self):
        gate, ran = threading.Event(), []
        client = self.client(
            tool("gate", lambda a, c: (gate.wait(5), [mcp.text("g")])[1]),
            tool("later", lambda a, c: (ran.append(1), [mcp.text("l")])[1]),
        )
        client.send(id=1, method="tools/call", params={"name": "gate", "arguments": {}, "_meta": meta()})
        client.send(id=2, method="tools/call", params={"name": "later", "arguments": {}, "_meta": meta()})
        client.send(method="notifications/cancelled", params={"requestId": 2, "_meta": meta()})
        time.sleep(0.1)
        gate.set()
        self.assertEqual(client.read()["id"], 1)
        self.assertIn("result", client.ask("server/discover"))
        self.assertEqual(ran, [])

    def test_hanging_up_stops_the_server_even_mid_tool(self):
        woken = threading.Event()

        def wait(args, call):
            call.on_cancel(woken.set)
            woken.wait(5)
            return [mcp.text("x")]

        client = self.client(tool("wait", wait))
        client.send(id=1, method="tools/call", params={"name": "wait", "arguments": {}, "_meta": meta()})
        time.sleep(0.1)
        started = time.monotonic()
        client.close()
        client.thread.join(3)
        self.assertFalse(client.thread.is_alive())
        self.assertLess(time.monotonic() - started, 1.0)
        self.assertTrue(woken.is_set())


if __name__ == "__main__":
    unittest.main()
