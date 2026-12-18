"""FastAPI server and Web UI for DiscVault."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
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
