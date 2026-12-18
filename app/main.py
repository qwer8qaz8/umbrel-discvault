"""FastAPI server and Web UI for DiscVault."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.config import Settings, load_settings, save_settings
from app.ripper import DiscWatcher

watcher = DiscWatcher()
STATIC_DIR = Path(__file__).parent / "static"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    watcher.start()
    try:
        yield
    finally:
        watcher.stop()


app = FastAPI(title="DiscVault", version="0.1.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return (STATIC_DIR / "index.html").read_text(encoding="utf-8")


@app.get("/api/status")
def get_status() -> dict:
    return watcher.status.to_dict()


@app.post("/api/scan")
def trigger_scan() -> dict:
    watcher.trigger_scan()
    return {"ok": True}


@app.post("/api/eject")
def eject_disc() -> dict:
    ok = watcher.eject_disc()
    return {"ok": ok}


@app.get("/api/settings")
def get_settings() -> Settings:
    return load_settings()


@app.post("/api/settings")
def update_settings(new_settings: Settings) -> Settings:
    return save_settings(new_settings)


@app.post("/api/test-discord")
async def test_discord(request: Request) -> dict:
    import httpx
    settings = load_settings()
    url = (settings.discord_webhook_url or "").strip()
    try:
        body = await request.json()
        if isinstance(body, dict) and body.get("discord_webhook_url"):
            url = str(body["discord_webhook_url"]).strip()
    except Exception:
        pass
    if not url:
        return {"ok": False, "error": "No Discord webhook URL configured."}
    try:
        resp = httpx.post(
            url,
            json={"embeds": [{"title": "DiscVault Test Alert", "description": "Your Discord webhook is connected and working!", "color": 0x38BDF8}]},
            timeout=8.0,
        )
        if 200 <= resp.status_code < 300:
            watcher.status.log("Sent test Discord webhook notification.")
            return {"ok": True}
        return {"ok": False, "error": f"Discord returned HTTP {resp.status_code}"}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@app.get("/api/library")
def get_library() -> dict:
    settings = load_settings()
    media = Path(settings.media_dir)
    categories = {}
    for cat in ("Movies", "TV", "Music"):
        cat_dir = media / cat
        items = []
        if cat_dir.exists():
            for entry in sorted(cat_dir.iterdir()):
                if entry.name.startswith("."):
                    continue
                size_bytes = (
                    sum(f.stat().st_size for f in entry.rglob("*") if f.is_file())
                    if entry.is_dir()
                    else entry.stat().st_size
                )
                items.append({
                    "name": entry.name,
                    "size_mb": round(size_bytes / (1024 * 1024), 1),
                })
        categories[cat] = items
    return categories


@app.get("/api/debug-drive")
def debug_drive() -> dict:
    from app.ripper import run_cmd
    settings = load_settings()
    dev = watcher._resolve_device(settings.device) or settings.device
    devs = [str(p) for p in sorted(Path("/dev").glob("sr*"))]
    blkid = run_cmd(["blkid", "-o", "export", dev], timeout=10)
    lsdvd = run_cmd(["lsdvd", "-Op", dev], timeout=15)
    cddb = run_cmd(["cd-discid", dev], timeout=10)
    return {
        "configured_device": settings.device,
        "resolved_device": dev,
        "sr_devices": devs,
        "blkid_rc": blkid.returncode,
        "blkid_out": blkid.stdout.strip(),
        "blkid_err": blkid.stderr.strip(),
        "lsdvd_rc": lsdvd.returncode,
        "lsdvd_err": lsdvd.stderr.strip(),
        "lsdvd_out_head": lsdvd.stdout[:400],
        "cd_discid_rc": cddb.returncode,
        "cd_discid_out": cddb.stdout.strip(),
        "cd_discid_err": cddb.stderr.strip(),
    }


MCP_TOOLS = [
    {"name": "discvault_status", "description": "Get live ripper status, drive presence, and logs.", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "discvault_scan", "description": "Trigger an immediate optical drive scan and rip.", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "discvault_eject", "description": "Eject the optical disc drive.", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "discvault_library", "description": "List ripped Movies, TV, and Music.", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "discvault_debug_drive", "description": "Inspect optical drive devices, blkid, lsdvd, and cd-discid.", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "discvault_test_discord", "description": "Send a test notification to the configured Discord webhook.", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "discvault_get_settings", "description": "Read DiscVault settings.", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "discvault_update_settings", "description": "Update DiscVault settings fields.", "inputSchema": {"type": "object", "properties": {"settings": {"type": "object"}}}},
]


@app.post("/mcp")
async def mcp_endpoint(request: Request) -> JSONResponse:
    body = await request.json()
    req_id = body.get("id")
    method = body.get("method", "")
    params = body.get("params") or {}

    if method == "initialize":
        result = {
            "protocolVersion": "2024-11-05",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "DiscVault", "version": "0.2.2"},
        }
    elif method == "tools/list":
        result = {"tools": MCP_TOOLS}
    elif method == "tools/call":
        import json as _json
        name = params.get("name")
        args = params.get("arguments") or {}
        if name == "discvault_status":
            payload = get_status()
        elif name == "discvault_scan":
            payload = trigger_scan()
        elif name == "discvault_eject":
            payload = eject_disc()
        elif name == "discvault_library":
            payload = get_library()
        elif name == "discvault_debug_drive":
            payload = debug_drive()
        elif name == "discvault_test_discord":
            payload = await test_discord(request)
        elif name == "discvault_get_settings":
            payload = get_settings().model_dump()
        elif name == "discvault_update_settings":
            cur = load_settings().model_dump()
            cur.update(args.get("settings") or {})
            payload = save_settings(Settings(**cur)).model_dump()
        else:
            return JSONResponse({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Unknown tool: {name}"}})
        result = {"content": [{"type": "text", "text": _json.dumps(payload, indent=2)}]}
    else:
        result = {}

    return JSONResponse({"jsonrpc": "2.0", "id": req_id, "result": result})
