"""The Model Context Protocol over stdin/stdout, with no dependencies.

One JSON message per line. Two dialects exist and this speaks both:
  new (2026-07-28): no handshake, every request says which version it uses
  old (2025-11-25 and before): starts with an "initialize" handshake

The reading thread answers quick questions right away. Tool calls go into a queue
and run one at a time, in order, because a computer has one mouse.
"""

import base64
import json
import queue
import sys
import threading
import traceback
from dataclasses import dataclass
from typing import Callable

from . import schema as schemas
from .errors import ToolError

NEW_VERSIONS = ("2026-07-28",)
OLD_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
_VERSION = "io.modelcontextprotocol/protocolVersion"
_SERVER = "io.modelcontextprotocol/serverInfo"


def text(value: str) -> dict:
    return {"type": "text", "text": value}


def image(data: bytes, mime: str) -> dict:
    return {"type": "image", "data": base64.b64encode(data).decode("ascii"), "mimeType": mime}


class Call:
    """One running tool call. Long work registers a callback to be woken when the user cancels."""

    def __init__(self):
        self.cancelled = False
        self._callbacks = []
        self._lock = threading.Lock()

    def on_cancel(self, callback: Callable[[], None]):
        with self._lock:
            if not self.cancelled:
                self._callbacks.append(callback)
                return
        callback()

    def cancel(self):
        with self._lock:
            if self.cancelled:
                return
            self.cancelled = True
            callbacks = list(self._callbacks)
        for callback in callbacks:
            callback()


@dataclass(frozen=True)
class Tool:
    name: str
    title: str
    description: str
    schema: dict
    handler: Callable[[dict, Call], list]
    read_only: bool = False

    def listing(self) -> dict:
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "inputSchema": self.schema,
            "annotations": {"title": self.title, "readOnlyHint": self.read_only, "openWorldHint": True},
        }


class _Refused(Exception):
    """A protocol-level error (the request itself is wrong), as opposed to a tool that failed."""

    def __init__(self, code, message, data=None):
        super().__init__(message)
        self.code, self.data = code, data


class Server:
    def __init__(self, name: str, version: str, instructions: str, tools: list[Tool]):
        self.info = {"name": name, "version": version}
        self.instructions = instructions
        self.tools = {tool.name: tool for tool in tools}
        self._shook_hands = False
        self._queue = queue.Queue()
        self._open_calls: dict = {}
        self._lock = threading.Lock()
        self._out = None
        self._hung_up = False

    # ---- plumbing ----

    def serve(self, infile, outfile):
        """Read messages until the client hangs up."""
        self._out = outfile
        worker = threading.Thread(target=self._work, name="tools", daemon=True)
        worker.start()
        try:
            for line in infile:
                if line.strip():
                    self._receive(line)
        finally:
            self._hung_up = True
            with self._lock:
                calls = list(self._open_calls.values())
            for call in calls:
                call.cancel()
            self._queue.put(None)
            worker.join(0.5)

    def _send(self, message: dict):
        data = json.dumps({"jsonrpc": "2.0", **message}, ensure_ascii=False).encode("utf-8") + b"\n"
        with self._lock:
            if self._hung_up:
                return
            try:
                self._out.write(data)
                self._out.flush()
            except (BrokenPipeError, ValueError):
                self._hung_up = True

    def _receive(self, line: bytes):
        try:
            message = json.loads(line)
        except ValueError:
            return self._send({"id": None, "error": {"code": -32700, "message": "That line was not valid JSON."}})
        if not isinstance(message, dict) or not isinstance(message.get("method"), str):
            return self._send({"id": None, "error": {"code": -32600, "message": "Expected one JSON-RPC request object."}})
        params = message.get("params") or {}
        if "id" not in message:
            return self._notified(message["method"], params)
        try:
            self._answer(message["id"], message["method"], params)
        except _Refused as refusal:
            error = {"code": refusal.code, "message": str(refusal)}
            if refusal.data is not None:
                error["data"] = refusal.data
            self._send({"id": message["id"], "error": error})

    def _notified(self, method: str, params: dict):
        if method == "notifications/cancelled":
            with self._lock:
                call = self._open_calls.get(params.get("requestId"))
            if call:
                call.cancel()

    # ---- requests ----

    def _answer(self, request_id, method: str, params: dict):
        if method == "initialize":
            self._shook_hands = True
            asked = params.get("protocolVersion")
            result = {
                "protocolVersion": asked if asked in OLD_VERSIONS else OLD_VERSIONS[0],
                "capabilities": {"tools": {}},
                "serverInfo": self.info,
                "instructions": self.instructions,
            }
            return self._send({"id": request_id, "result": result})

        version = (params.get("_meta") or {}).get(_VERSION)
        if version is None and not self._shook_hands and method != "ping":
            raise _Refused(-32602, f"Missing _meta field {_VERSION}. Supported versions: {', '.join(NEW_VERSIONS + OLD_VERSIONS)}")
        if version is not None and version not in NEW_VERSIONS:
            raise _Refused(
                -32022, "Unsupported protocol version", {"supported": list(NEW_VERSIONS + OLD_VERSIONS), "requested": version}
            )
        new = version is not None

        if method == "ping":
            self._reply(request_id, {}, new)
        elif method == "server/discover":
            result = {
                "supportedVersions": list(NEW_VERSIONS + OLD_VERSIONS),
                "capabilities": {"tools": {}},
                "instructions": self.instructions,
            }
            self._reply(request_id, result, True, cache=True)
        elif method == "tools/list":
            self._reply(request_id, {"tools": [tool.listing() for tool in self.tools.values()]}, new, cache=True)
        elif method == "tools/call":
            tool = self.tools.get(params.get("name"))
            if tool is None:
                raise _Refused(-32602, f"Unknown tool: {params.get('name')}")
            call = Call()
            with self._lock:
                self._open_calls[request_id] = call
            self._queue.put((request_id, tool, params.get("arguments") or {}, call, new))
        else:
            raise _Refused(-32601, f"Method not found: {method}")

    def _reply(self, request_id, result: dict, new: bool, cache=False):
        if new:
            result = {"resultType": "complete", **result, "_meta": {_SERVER: self.info}}
            if cache:
                result.update(ttlMs=3600000, cacheScope="public")
        self._send({"id": request_id, "result": result})

    def _work(self):
        while (job := self._queue.get()) is not None:
            request_id, tool, arguments, call, new = job
            content, failed = None, False
            if not call.cancelled:
                try:
                    content = tool.handler(schemas.check(tool.schema, arguments), call)
                except ToolError as error:
                    content, failed = [text(str(error))], True
                except Exception as error:  # a bug in a tool must never kill the server
                    traceback.print_exc(file=sys.stderr)
                    content, failed = [text(f"gui_tools hit a bug: {type(error).__name__}: {error}")], True
            with self._lock:
                self._open_calls.pop(request_id, None)
            if not call.cancelled:
                self._reply(request_id, {"content": content, "isError": failed}, new)
