"""Loopback agent-card discovery and synchronous A2A SendMessage subset."""
import json
import secrets
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from urllib.request import Request, urlopen
from uuid import uuid4

from registry import Registry

SKILLS = ("search", "publish", "inspect", "acquire", "feedback", "claim", "renew", "release")


class Client:
    def __init__(self, url, token):
        self.url = url
        self.token = token

    def call(self, op, **arguments):
        message_id = str(uuid4())
        payload = {"operation":op, "arguments":arguments}
        rpc = {"jsonrpc":"2.0", "id":message_id, "method":"SendMessage",
               "params":{"message":{"messageId":message_id, "role":"ROLE_USER",
                                    "parts":[{"data":payload}]}}}
        req = Request(self.url, json.dumps(rpc).encode(), headers={
            "Content-Type":"application/json", "Authorization":"Bearer "+self.token,
            "A2A-Version":"1.0"})
        with urlopen(req, timeout=20) as res:
            reply = json.load(res)
        if "error" in reply:
            raise ValueError(reply["error"]["message"])
        return reply["result"]["message"]["parts"][0]["data"]["value"]


@contextmanager
def serve(root):
    Registry(root).db.close()
    token = secrets.token_urlsafe()
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, value):
            body = json.dumps(value).encode()
            self.send_response(200)
            self.send_header("Content-Type","application/json")
            self.send_header("Content-Length",str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path != "/.well-known/agent-card.json":
                return self.send_error(404)
            self.reply({"name":"MCas", "description":"Local versioned helper registry",
                        "version":"1.0", "capabilities":{},
                        "supportedInterfaces":[{"url":base+"/rpc","protocolBinding":"JSONRPC","protocolVersion":"1.0"}],
                        "defaultInputModes":["application/json"],"defaultOutputModes":["application/json"],
                        "skills":[{"id":s,"name":s,"description":s+" registry operation","tags":["registry"]} for s in SKILLS]})

        def do_POST(self):
            if self.path != "/rpc" or self.headers.get("Authorization") != "Bearer "+token:
                return self.send_error(403)
            reg = Registry(root)
            req_id = None
            try:
                size = int(self.headers.get("Content-Length",0))
                if not 0 < size <= 65536:
                    raise ValueError("invalid request size")
                rpc = json.loads(self.rfile.read(size))
                req_id = rpc["id"]
                if rpc["method"] != "SendMessage":
                    raise ValueError("unknown method")
                data = rpc["params"]["message"]["parts"][0]["data"]
                op, args = data["operation"], data["arguments"]
                if op not in SKILLS:
                    raise ValueError("unknown skill")
                if op == "inspect":
                    filename = "manifest.json"
                    value = reg.read(args["name"], args["revision"], filename)
                else:
                    value = getattr(reg,op)(**args)
                self.reply({"jsonrpc":"2.0","id":req_id,"result":{"message":{"messageId":str(uuid4()),
                            "role":"ROLE_AGENT","parts":[{"data":{"value":value}}]}}})
            except (KeyError,TypeError,ValueError) as exc:
                self.reply({"jsonrpc":"2.0","id":req_id,"error":{"code":-32602,"message":str(exc)}})
            finally:
                reg.db.close()

    with HTTPServer(("127.0.0.1",0),Handler) as server:
        base = "http://127.0.0.1:"+str(server.server_port)
        thread = Thread(target=server.serve_forever,kwargs={"poll_interval":0.01},daemon=True)
        thread.start()
        try:
            with urlopen(base+"/.well-known/agent-card.json") as response:
                card = json.load(response)
            yield Client(card["supportedInterfaces"][0]["url"],token)
        finally:
            server.shutdown()
            thread.join()
