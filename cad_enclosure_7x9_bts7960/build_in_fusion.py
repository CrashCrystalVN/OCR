"""MCP client runner for executing fusion_enclosure_script.py in Fusion 360 and capturing verification views."""

import base64
import json
import os
import urllib.request

MCP_URL = "http://127.0.0.1:27182/mcp"
OUT_DIR = os.path.dirname(os.path.abspath(__file__))
SCRIPT_PATH = os.path.join(OUT_DIR, "fusion_enclosure_script.py")


class FusionMcpClient:
    def __init__(self, url: str = MCP_URL):
        self.url = url
        self.sid = None
        self._req_id = 0
        self._init_session()

    def _post(self, payload: dict, timeout: int = 60) -> tuple[dict | None, dict]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self.sid:
            headers["MCP-Session-Id"] = self.sid
        req = urllib.request.Request(
            self.url,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            resp_headers = dict(resp.headers)
            raw = resp.read().decode("utf-8", errors="replace").strip()
            if not raw:
                return None, resp_headers
            return json.loads(raw), resp_headers

    def _init_session(self):
        self._req_id += 1
        res, hdrs = self._post({
            "jsonrpc": "2.0",
            "id": self._req_id,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "agy-cad-runner", "version": "1.0"},
            },
        })
        self.sid = hdrs.get("MCP-Session-Id") or hdrs.get("Mcp-Session-Id")
        if not self.sid:
            raise RuntimeError(f"Missing MCP-Session-Id in response: {hdrs}")
        try:
            self._post({"jsonrpc": "2.0", "method": "notifications/initialized"}, timeout=5)
        except Exception:
            pass
        return res

    def call(self, tool_name: str, arguments: dict, timeout: int = 120) -> dict:
        self._req_id += 1
        res, _ = self._post(
            {
                "jsonrpc": "2.0",
                "id": self._req_id,
                "method": "tools/call",
                "params": {"name": tool_name, "arguments": arguments},
            },
            timeout=timeout,
        )
        return res


def run_script_text(client: FusionMcpClient, script_text: str):
    res = client.call(
        "fusion_mcp_execute",
        {"featureType": "script", "object": {"script": script_text}},
        timeout=120,
    )
    print(json.dumps(res, indent=2, ensure_ascii=False))
    if res.get("result", {}).get("isError"):
        raise RuntimeError("Fusion script failed!")
    for item in res.get("result", {}).get("content", []):
        if item.get("type") == "text":
            try:
                parsed = json.loads(item["text"])
                if parsed.get("success") is False:
                    raise RuntimeError(f"Fusion script error: {parsed.get('error')}")
            except json.JSONDecodeError:
                pass
    return res


def save_screenshot(client: FusionMcpClient, direction: str, out_name: str):
    res = client.call(
        "fusion_mcp_read",
        {
            "queryType": "screenshot",
            "direction": direction,
            "width": 1400,
            "height": 1000,
            "antiAliasing": True,
            "transparentBackground": False,
        },
        timeout=60,
    )
    for item in res.get("result", {}).get("content", []):
        if item.get("type") == "image":
            out_path = os.path.join(OUT_DIR, out_name)
            with open(out_path, "wb") as f:
                f.write(base64.b64decode(item["data"]))
            print(f"Saved {out_path} ({os.path.getsize(out_path)} bytes)")
            return out_path
    raise RuntimeError(f"Screenshot {direction} returned no image: {res}")


def main():
    client = FusionMcpClient()
    with open(SCRIPT_PATH, "r", encoding="utf-8") as f:
        script_text = f.read()

    print("=== Executing Fusion 360 Enclosure Generator ===")
    run_script_text(client, script_text)

    print("=== Capturing Assembled Views ===")
    for direction, fname in [
        ("iso-top-right", "preview_iso_assembled.png"),
        ("front", "preview_front_ports.png"),
        ("back", "preview_back_usbc_2020.png"),
        ("top", "preview_top_wells.png"),
    ]:
        save_screenshot(client, direction, fname)

    print("=== Capturing Internal Base View (Lids Hidden) ===")
    hide_lids = """import adsk.core, adsk.fusion
def run(_context: str):
    app = adsk.core.Application.get()
    design = adsk.fusion.Design.cast(app.activeProduct)
    for occ in design.rootComponent.occurrences:
        if occ.component.name in ("Lid_Control_7x9", "Lid_BTS7960"):
            occ.isLightBulbOn = False
    app.activeViewport.fit()
"""
    run_script_text(client, hide_lids)
    save_screenshot(client, "iso-top-right", "preview_iso_base_open.png")

    # Restore lids visible so Fusion shows full assembly to user
    show_lids = """import adsk.core, adsk.fusion
def run(_context: str):
    app = adsk.core.Application.get()
    design = adsk.fusion.Design.cast(app.activeProduct)
    for occ in design.rootComponent.occurrences:
        occ.isLightBulbOn = True
    app.activeViewport.fit()
"""
    run_script_text(client, show_lids)


if __name__ == "__main__":
    main()
