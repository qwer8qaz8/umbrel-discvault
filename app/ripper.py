"""Background disc watcher, ripper, transcoder, and cloud-sync worker."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import httpx
from mutagen.easyid3 import EasyID3
from mutagen.flac import FLAC

from app.config import Settings, load_settings
from app.metadata import DiscMetadata, identify_audio_cd, identify_dvd


def _format_duration(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    hours, rem = divmod(total, 3600)
    mins, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}h {mins:02d}m {secs:02d}s"
    if mins > 0:
        return f"{mins}m {secs:02d}s"
    return f"{secs}s"


def _parse_eta_seconds(eta_str: Optional[str]) -> Optional[float]:
    if not eta_str:
        return None
    m = re.match(r"^(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?$", eta_str.strip(), re.IGNORECASE)
    if not m or not any(m.groups()):
        return None
    h = int(m.group(1) or 0)
    mins = int(m.group(2) or 0)
    s = int(m.group(3) or 0)
    return float(h * 3600 + mins * 60 + s)


def _format_compact_eta(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    hours, rem = divmod(total, 3600)
    mins, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours:02d}h{mins:02d}m{secs:02d}s"
    return f"{mins:02d}m{secs:02d}s"


@dataclass
class RipStatus:
    state: str = "idle"  # idle | detecting | ripping | encoding | syncing | completed | error
    disc_type: Optional[str] = None  # audio_cd | movie | tv
    disc_title: Optional[str] = None
    progress_percent: float = 0.0
    current_task: str = "Waiting for disc..."
    last_completed: Optional[str] = None
    last_error: Optional[str] = None
    device_present: bool = False
    makemkv_available: bool = False
    metadata_source: Optional[str] = None
    source_resolution: Optional[str] = None
    source_audio: Optional[str] = None
    active_preset: Optional[str] = None
    eta: Optional[str] = None
    encode_fps: Optional[str] = None
    encode_pass: Optional[str] = None
    logs: deque[str] = field(default_factory=lambda: deque(maxlen=250))
    log_path: Optional[Path] = field(default=None, repr=False)

    def load_recent_logs(self, tail_lines: int = 250) -> None:
        if not self.log_path or not self.log_path.exists():
            return
        try:
            lines = self.log_path.read_text(encoding="utf-8", errors="replace").splitlines()
            self.logs.clear()
            for line in lines[-tail_lines:]:
                if line.strip():
                    self.logs.append(line)
        except Exception:
            pass

    def log(self, msg: str) -> None:
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        line = f"[{ts}] {msg}"
        self.logs.append(line)
        print(line, flush=True)
        if self.log_path is not None:
            try:
                self.log_path.parent.mkdir(parents=True, exist_ok=True)
                if self.log_path.exists() and self.log_path.stat().st_size > 5 * 1024 * 1024:
                    backup = self.log_path.with_suffix(".log.1")
                    if backup.exists():
                        backup.unlink()
                    self.log_path.rename(backup)
                with self.log_path.open("a", encoding="utf-8") as f:
                    f.write(line + "\n")
            except Exception:
                pass

    def to_dict(self) -> dict:
        free_gb = 0.0
        total_gb = 0.0
        try:
            usage = shutil.disk_usage(load_settings().media_dir)
            free_gb = round(usage.free / (1024 ** 3), 1)
            total_gb = round(usage.total / (1024 ** 3), 1)
        except Exception:
            pass
        return {
            "state": self.state,
            "disc_type": self.disc_type,
            "disc_title": self.disc_title,
            "progress_percent": round(self.progress_percent, 1),
            "current_task": self.current_task,
            "last_completed": self.last_completed,
            "last_error": self.last_error,
            "device_present": self.device_present,
            "makemkv_available": self.makemkv_available,
            "metadata_source": self.metadata_source,
            "source_resolution": self.source_resolution,
            "source_audio": self.source_audio,
            "active_preset": self.active_preset,
            "eta": self.eta,
            "encode_fps": self.encode_fps,
            "encode_pass": self.encode_pass,
            "free_gb": free_gb,
            "total_gb": total_gb,
            "logs": list(self.logs),
        }


def run_cmd(cmd: list[str], cwd: Optional[Path] = None, timeout: Optional[int] = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


class DiscWatcher:
    def __init__(self) -> None:
        self.status = RipStatus()
        self.status.log_path = Path(load_settings().config_dir) / "discvault.log"
        self.status.load_recent_logs()
        self.status.makemkv_available = shutil.which("makemkvcon") is not None
        self._stop_event = threading.Event()
        self._trigger_event = threading.Event()
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._last_signature: Optional[str] = None
        self._active_signature: Optional[str] = None
        self._force_rescan: bool = False
        self._override_meta: Optional[DiscMetadata] = None
        self._job_started_at: Optional[float] = None
        self._active_source_units: float = 0.0

    @staticmethod
    def _history_path(settings: Settings) -> Path:
        return Path(settings.config_dir) / "ripped_history.json"

    def _load_history(self, settings: Settings) -> dict[str, dict]:
        path = self._history_path(settings)
        if not path.exists():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _estimate_rate(self, settings: Settings, disc_type: str) -> Optional[float]:
        """Return historical wall-clock seconds per source unit (source-second or track) for disc_type."""
        history = self._load_history(settings)
        rates: list[float] = []
        # Prefer exact disc_type match; fall back to any video disc (movie/tv/dvd) if needed.
        entries = list(history.values())
        for entry in reversed(entries):
            if not isinstance(entry, dict):
                continue
            rate = entry.get("rate")
            if isinstance(rate, (int, float)) and rate > 0 and entry.get("disc_type") == disc_type:
                rates.append(float(rate))
                if len(rates) >= 10:
                    break
        if not rates and disc_type in ("movie", "tv", "dvd"):
            for entry in reversed(entries):
                if not isinstance(entry, dict):
                    continue
                rate = entry.get("rate")
                if isinstance(rate, (int, float)) and rate > 0 and entry.get("disc_type") in ("movie", "tv", "dvd"):
                    rates.append(float(rate))
                    if len(rates) >= 10:
                        break
        if not rates:
            return None
        return sum(rates) / len(rates)

    def _record_history(
        self,
        settings: Settings,
        signature: str,
        label: str,
        duration_seconds: Optional[float] = None,
        source_units: Optional[float] = None,
    ) -> None:
        if not signature:
            return
        path = self._history_path(settings)
        path.parent.mkdir(parents=True, exist_ok=True)
        history = self._load_history(settings)
        entry: dict = {
            "label": label,
            "disc_type": self.status.disc_type or "unknown",
            "completed_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        if duration_seconds is not None and duration_seconds >= 0:
            entry["duration_seconds"] = round(duration_seconds, 1)
        if source_units is not None and source_units > 0:
            entry["source_units"] = round(source_units, 1)
            if duration_seconds is not None and duration_seconds > 0:
                entry["rate"] = round(duration_seconds / source_units, 4)
        history[signature] = entry
        path.write_text(json.dumps(history, indent=2), encoding="utf-8")

    def get_history(self, settings: Optional[Settings] = None) -> dict[str, dict]:
        return self._load_history(settings or load_settings())

    def clear_history(self, signature: Optional[str] = None, settings: Optional[Settings] = None) -> int:
        cfg = settings or load_settings()
        path = self._history_path(cfg)
        history = self._load_history(cfg)
        if signature is None:
            removed = len(history)
            if path.exists():
                path.unlink()
            return removed
        if signature in history:
            del history[signature]
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(history, indent=2), encoding="utf-8")
            return 1
        return 0

    def override_active_title(self, query: str) -> dict:
        """Override the title of the currently ripping/encoding disc."""
        query = query.strip()
        if not query:
            return {"ok": False, "error": "Title cannot be empty."}
        settings = load_settings()
        is_tv = self.status.disc_type == "tv"
        meta = identify_dvd(
            query,
            [1800, 1800, 1800] if is_tv else [7200],
            tmdb_api_key=settings.tmdb_api_key,
        )
        with self._lock:
            self._override_meta = meta
        self.status.disc_title = meta.folder_name
        self.status.metadata_source = meta.source
        self.status.log(f"Live title override set -> '{meta.folder_name}' ({meta.source})")
        return {"ok": True, "title": meta.folder_name, "source": meta.source}

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="DiscWatcher")
        self._thread.start()
        self.status.log("DiscVault watcher started.")

    def stop(self) -> None:
        self._stop_event.set()
        self._trigger_event.set()
        if self._thread:
            self._thread.join(timeout=5)

    def trigger_scan(self, force: bool = False) -> None:
        self._last_signature = None
        self._force_rescan = force
        self._trigger_event.set()

    def eject_disc(self) -> bool:
        settings = load_settings()
        res = run_cmd(["eject", settings.device])
        self._last_signature = None
        self.status.log(f"Eject requested on {settings.device} (exit={res.returncode}).")
        return res.returncode == 0

    def _resolve_device(self, configured: str) -> Optional[str]:
        """Return configured device if present, otherwise auto-detect /dev/sr* or /dev/cdrom."""
        if Path(configured).exists():
            return configured
        for candidate in sorted(Path("/dev").glob("sr*")) + [Path("/dev/cdrom")]:
            if candidate.exists():
                return str(candidate)
        return None

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            settings = load_settings()
            resolved = self._resolve_device(settings.device)
            self.status.device_present = resolved is not None
            if resolved and resolved != settings.device:
                settings.device = resolved

            if settings.auto_rip and self.status.device_present and self.status.state in ("idle", "completed", "error"):
                try:
                    self._check_and_process(settings)
                except Exception as exc:
                    self.status.state = "error"
                    self.status.last_error = str(exc)
                    self.status.current_task = f"Error: {exc}"
                    self.status.log(f"ERROR: {exc}")
                    self._notify_discord(settings, "DiscVault Error", str(exc), 0xF87171)

            self._trigger_event.wait(timeout=5.0)
            self._trigger_event.clear()

    def _probe_disc(self, device: str) -> tuple[Optional[str], Optional[str], dict]:
        """Return (disc_kind, signature, info) or (None, None, {}) if no disc."""
        # 1. Check DVD / filesystem FIRST (Audio CDs have no UDF/ISO9660 filesystem,
        #    whereas cd-discid can return 0 on a DVD TOC and misclassify it as an Audio CD).
        for attempt in range(2):
            blkid_res = run_cmd(["blkid", "-o", "export", device], timeout=10)
            label = ""
            uuid = ""
            fs_type = ""
            if blkid_res.returncode == 0:
                for line in blkid_res.stdout.splitlines():
                    if line.startswith("LABEL="):
                        label = line.split("=", 1)[1].strip()
                    elif line.startswith("UUID="):
                        uuid = line.split("=", 1)[1].strip()
                    elif line.startswith("TYPE="):
                        fs_type = line.split("=", 1)[1].strip().lower()

            lsdvd_res = run_cmd(["lsdvd", "-Op", device], timeout=25)
            if lsdvd_res.returncode == 0 and lsdvd_res.stdout.strip():
                durations = self._parse_lsdvd_durations(lsdvd_res.stdout)
                if not label:
                    m_title = re.search(r"['\"]?title['\"]?\s*=>\s*'([^']+)'", lsdvd_res.stdout)
                    if m_title and m_title.group(1).strip() and m_title.group(1).strip().lower() != "unknown":
                        label = m_title.group(1).strip()
                if durations:
                    sig = f"dvd:{label}:{uuid}:{len(durations)}"
                    return ("dvd", sig, {"label": label, "durations": durations})

            # If drive is still spinning up, wait briefly and retry once before checking CD/Blu-ray
            if attempt == 0 and not fs_type:
                time.sleep(2.5)
            else:
                break

        # 2. Check Blu-ray / UDF disc via HandBrakeCLI --scan if lsdvd didn't match
        if fs_type == "udf":
            self.status.log(f"Scanning UDF/Blu-ray disc ({label or 'no label'})...")
            hb_scan = run_cmd(["HandBrakeCLI", "-i", device, "--scan"], timeout=120)
            scan_out = (hb_scan.stdout or "") + "\n" + (hb_scan.stderr or "")
            bd_durations = self._parse_handbrake_scan_durations(scan_out)
            if bd_durations:
                sig = f"bd:{label}:{uuid}:{len(bd_durations)}"
                return ("dvd", sig, {"label": label, "durations": bd_durations, "is_bluray": True})
            self.status.log(f"Detected {fs_type} disc ({label or 'no label'}), no readable titles found (check KEYDB.cfg if AACS-encrypted).")
            return (None, None, {})

        # If blkid found an ISO9660 filesystem, don't treat it as an Audio CD
        if fs_type == "iso9660":
            self.status.log(f"Detected {fs_type} disc ({label or 'no label'}), waiting for lsdvd...")
            return (None, None, {})

        # 2. Check Audio CD: verify TOC with cdparanoia -Q so a DVD data track is never treated as audio
        toc_res = run_cmd(["cdparanoia", "-Q", "-d", device], timeout=15)
        toc_text = (toc_res.stdout or "") + "\n" + (toc_res.stderr or "")
        if toc_res.returncode != 0 or "Table of contents" not in toc_text:
            return (None, None, {})

        cd_res = run_cmd(["cd-discid", device], timeout=10)
        if cd_res.returncode == 0 and cd_res.stdout.strip():
            parts = cd_res.stdout.strip().split()
            disc_id = parts[0]
            track_count = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 1
            return ("audio_cd", f"cd:{disc_id}", {"disc_id": disc_id, "track_count": track_count})

        return (None, None, {})

    @staticmethod
    def _parse_lsdvd_durations(output: str) -> list[tuple[int, int]]:
        """Parse lsdvd -Op output into list of (track_num, duration_seconds)."""
        durations: list[tuple[int, int]] = []
        # lsdvd -Op uses unquoted Perl hash keys (ix => 1, length => 9132.300)
        tracks = re.findall(r"['\"]?ix['\"]?\s*=>\s*(\d+).*?['\"]?length['\"]?\s*=>\s*([\d.]+)", output, re.DOTALL)
        for ix, length in tracks:
            durations.append((int(ix), int(float(length))))
        return durations

    @staticmethod
    def _parse_handbrake_scan_durations(output: str) -> list[tuple[int, int]]:
        """Parse HandBrakeCLI --scan output into list of (title_num, duration_seconds)."""
        durations: list[tuple[int, int]] = []
        current_title: Optional[int] = None
        for line in output.splitlines():
            m_title = re.match(r"^\s*\+\s*title\s+(\d+):", line)
            if m_title:
                current_title = int(m_title.group(1))
                continue
            if current_title is not None:
                m_dur = re.match(r"^\s*\+\s*duration:\s*(\d+):(\d+):(\d+)", line)
                if m_dur:
                    h, m, s = int(m_dur.group(1)), int(m_dur.group(2)), int(m_dur.group(3))
                    durations.append((current_title, h * 3600 + m * 60 + s))
                    current_title = None
        return durations

    def _check_and_process(self, settings: Settings) -> None:
        kind, signature, info = self._probe_disc(settings.device)
        if not kind or not signature:
            self._last_signature = None
            return

        if signature == self._last_signature:
            return

        force = self._force_rescan
        self._force_rescan = False
        history = self._load_history(settings)
        if not force and signature in history:
            self._last_signature = signature
            prev_label = history[signature].get("label", signature)
            self.status.state = "idle"
            self.status.current_task = f"Already ripped: {prev_label} (skipped)"
            self.status.log(f"Skipping already-ripped disc ({signature}): {prev_label}")
            return

        self._last_signature = signature
        self._active_signature = signature
        self._job_started_at = time.monotonic()
        self._active_source_units = 0.0
        with self._lock:
            self._override_meta = None
        self.status.last_error = None
        self.status.eta = None
        self.status.state = "detecting"
        self.status.progress_percent = 0.0
        self.status.current_task = "Identifying inserted disc..."
        self.status.log(f"Detected {kind} ({signature})")

        if kind == "audio_cd":
            self._process_audio_cd(settings, info)
        elif kind == "dvd":
            self._process_dvd(settings, info)

    def _process_audio_cd(self, settings: Settings, info: dict) -> None:
        meta = identify_audio_cd(info["disc_id"], info["track_count"])
        self.status.disc_type = "audio_cd"
        self.status.disc_title = f"{meta.artist} - {meta.title}"
        self.status.log(f"Identified Audio CD ({meta.source}): {self.status.disc_title}")

        track_count = float(info.get("track_count") or 1)
        self._active_source_units = track_count
        hist_rate = self._estimate_rate(settings, "audio_cd")
        if hist_rate is not None:
            est_sec = track_count * hist_rate
            self.status.eta = _format_compact_eta(est_sec)
            self.status.log(f"Adaptive ETA from past CDs: ~{_format_duration(est_sec)}")

        staging = Path(settings.staging_dir) / f"cd_{info['disc_id']}"
        staging.mkdir(parents=True, exist_ok=True)
        out_dir = Path(settings.media_dir) / "Music" / meta.folder_name
        out_dir.mkdir(parents=True, exist_ok=True)

        self.status.state = "ripping"
        self.status.current_task = f"Ripping Audio CD: {self.status.disc_title}"
        rip_t0 = time.monotonic()
        rip = run_cmd(["cdparanoia", "-B", "-d", settings.device], cwd=staging)
        if rip.returncode != 0:
            raise RuntimeError(f"cdparanoia failed: {rip.stderr.strip()}")
        self.status.log(f"Audio CD rip finished in {_format_duration(time.monotonic() - rip_t0)}")

        wav_files = sorted(staging.glob("track*.wav"))
        total = max(len(wav_files), 1)
        self.status.state = "encoding"
        enc_t0 = time.monotonic()

        for idx, wav in enumerate(wav_files, start=1):
            track_meta = meta.tracks[idx - 1] if idx - 1 < len(meta.tracks) else None
            track_title = track_meta.title if track_meta else f"Track {idx:02d}"
            safe_track = re.sub(r'[\\/:*?"<>|]', "", track_title).strip()
            ext = "flac" if settings.cd_format == "flac" else "mp3"
            dest = out_dir / f"{idx:02d} - {safe_track}.{ext}"

            self.status.current_task = f"Encoding track {idx}/{total}: {track_title}"
            self.status.progress_percent = ((idx - 1) / total) * 100.0
            if idx > 1:
                avg_track = (time.monotonic() - enc_t0) / (idx - 1)
                self.status.eta = _format_compact_eta(avg_track * (total - idx + 1))

            ff_cmd = ["ffmpeg", "-y", "-i", str(wav)]
            if ext == "flac":
                ff_cmd += ["-c:a", "flac", str(dest)]
            else:
                ff_cmd += ["-c:a", "libmp3lame", "-q:a", "0", str(dest)]

            enc = run_cmd(ff_cmd)
            if enc.returncode != 0:
                raise RuntimeError(f"ffmpeg failed on {wav.name}: {enc.stderr.strip()}")

            self._tag_audio(dest, meta, idx, track_title)

        self.status.log(f"Audio CD encoding finished in {_format_duration(time.monotonic() - enc_t0)}")

        if settings.delete_staging_after_encode:
            shutil.rmtree(staging, ignore_errors=True)

        self._maybe_cloud_sync(settings, out_dir, f"Music/{meta.folder_name}")
        self._finish_job(settings, self.status.disc_title)

    @staticmethod
    def _tag_audio(path: Path, meta: DiscMetadata, track_num: int, track_title: str) -> None:
        try:
            if path.suffix == ".flac":
                audio = FLAC(str(path))
                audio["title"] = track_title
                audio["artist"] = meta.artist or "Unknown Artist"
                audio["album"] = meta.title
                audio["tracknumber"] = str(track_num)
                if meta.year:
                    audio["date"] = meta.year
                audio.save()
            elif path.suffix == ".mp3":
                audio = EasyID3(str(path))
                audio["title"] = track_title
                audio["artist"] = meta.artist or "Unknown Artist"
                audio["album"] = meta.title
                audio["tracknumber"] = str(track_num)
                if meta.year:
                    audio["date"] = meta.year
                audio.save()
        except Exception:
            pass

    def _process_dvd(self, settings: Settings, info: dict) -> None:
        durations_list: list[tuple[int, int]] = info.get("durations", [])
        meta = identify_dvd(
            info.get("label", ""),
            [d for _, d in durations_list],
            tmdb_api_key=settings.tmdb_api_key,
            min_title_seconds=settings.dvd_min_title_seconds,
        )
        self.status.disc_type = meta.kind
        self.status.disc_title = meta.folder_name
        self.status.log(f"Identified DVD ({meta.kind}, {meta.source}): {meta.folder_name}")

        # Select titles to rip
        if meta.kind == "tv":
            selected = [t for t, dur in durations_list if dur >= settings.dvd_min_title_seconds]
        else:
            # Pick longest title for movie
            longest = max(durations_list, key=lambda x: x[1], default=(1, 0))
            selected = [longest[0]]

        if not selected:
            selected = [1]

        if meta.kind == "tv":
            season_num = meta.season or 1
            out_dir = Path(settings.media_dir) / "TV" / meta.safe_title / f"Season {season_num:02d}"
            rel_sync = f"TV/{meta.safe_title}/Season {season_num:02d}"
        else:
            out_dir = Path(settings.media_dir) / "Movies" / meta.folder_name
            rel_sync = f"Movies/{meta.folder_name}"
        out_dir.mkdir(parents=True, exist_ok=True)
        self.status.metadata_source = meta.source

        ext = "mp4" if settings.dvd_format == "mp4" else "mkv"
        total = len(selected)
        dur_map = dict(durations_list)
        total_source_sec = float(sum(dur_map.get(t, 0) for t in selected))
        self._active_source_units = total_source_sec
        hist_rate = self._estimate_rate(settings, meta.kind)
        if hist_rate is not None and total_source_sec > 0:
            est_sec = total_source_sec * hist_rate
            self.status.eta = _format_compact_eta(est_sec)
            self.status.log(
                f"Adaptive ETA from past {meta.kind} rips: ~{_format_duration(est_sec)} "
                f"(rate {hist_rate:.2f}x for {_format_duration(total_source_sec)} source)"
            )

        # If MakeMKV is installed, rip raw MKV to staging first then compress with HandBrake & delete raw MKV.
        # Otherwise, HandBrakeCLI + libdvdcss2 decrypts and compresses directly in one pass.
        if self.status.makemkv_available:
            staging = Path(settings.staging_dir) / f"dvd_{int(time.time())}"
            staging.mkdir(parents=True, exist_ok=True)
            self.status.state = "ripping"
            self.status.current_task = f"Decrypting DVD with MakeMKV: {meta.safe_title}"
            mk_t0 = time.monotonic()
            mk_res = run_cmd(["makemkvcon", "mkv", f"dev:{settings.device}", "all", str(staging)])
            if mk_res.returncode != 0:
                raise RuntimeError(f"makemkvcon failed: {mk_res.stderr.strip()}")
            self.status.log(f"MakeMKV decrypt finished in {_format_duration(time.monotonic() - mk_t0)}")

            mkv_files = sorted(staging.glob("*.mkv"))
            self.status.state = "encoding"
            for idx, mkv in enumerate(mkv_files, start=1):
                name = (
                    f"{meta.safe_title} - S{meta.season or 1:02d}E{idx:02d}.{ext}"
                    if meta.kind == "tv"
                    else f"{meta.folder_name}.{ext}" if idx == 1 else f"{meta.folder_name} - Part {idx}.{ext}"
                )
                dest = out_dir / name
                self.status.current_task = f"Compressing {idx}/{len(mkv_files)} with HandBrake..."
                self._run_handbrake(
                    mkv,
                    dest,
                    settings,
                    base_pct=(idx - 1) / max(len(mkv_files), 1) * 100.0,
                    span=100.0 / max(len(mkv_files), 1),
                    source_duration_sec=total_source_sec / max(len(mkv_files), 1),
                    hist_rate=hist_rate,
                )
                if settings.delete_staging_after_encode:
                    mkv.unlink(missing_ok=True)
            if settings.delete_staging_after_encode:
                shutil.rmtree(staging, ignore_errors=True)
        else:
            self.status.state = "encoding"
            for idx, title_num in enumerate(selected, start=1):
                name = (
                    f"{meta.safe_title} - S{meta.season or 1:02d}E{idx:02d}.{ext}"
                    if meta.kind == "tv"
                    else f"{meta.folder_name}.{ext}"
                )
                dest = out_dir / name
                self.status.current_task = f"Ripping & compressing title {title_num} ({idx}/{total})..."
                self._run_handbrake(
                    Path(settings.device),
                    dest,
                    settings,
                    title_num=title_num,
                    base_pct=(idx - 1) / total * 100.0,
                    span=100.0 / total,
                    source_duration_sec=float(dur_map.get(title_num, 0)),
                    hist_rate=hist_rate,
                )

        with self._lock:
            override = self._override_meta
            self._override_meta = None

        final_label = meta.folder_name
        if override is not None:
            new_out_dir = (
                Path(settings.media_dir) / "TV" / override.safe_title / f"Season {override.season or 1:02d}"
                if override.kind == "tv"
                else Path(settings.media_dir) / "Movies" / override.folder_name
            )
            rel_sync = (
                f"TV/{override.safe_title}/Season {override.season or 1:02d}"
                if override.kind == "tv"
                else f"Movies/{override.folder_name}"
            )
            if new_out_dir != out_dir and out_dir.exists():
                new_out_dir.parent.mkdir(parents=True, exist_ok=True)
                if override.kind == "movie":
                    for f in out_dir.iterdir():
                        if f.is_file() and f.suffix.lower() in (".mp4", ".mkv", ".m4v"):
                            f.rename(out_dir / f"{override.folder_name}{f.suffix}")
                            break
                out_dir.rename(new_out_dir)
                out_dir = new_out_dir
            final_label = override.folder_name
            self.status.disc_title = final_label
            self.status.log(f"Applied live title override -> '{final_label}'")

        self._maybe_cloud_sync(settings, out_dir, rel_sync)
        self._finish_job(settings, final_label)

    @staticmethod
    def choose_handbrake_preset(height: int) -> str:
        """Select optimal HandBrake preset based on detected source height without upscaling."""
        if height <= 576:
            return "HQ 480p30 Surround"
        if height <= 720:
            return "HQ 720p30 Surround"
        return "HQ 1080p30 Surround"

    @staticmethod
    def probe_video_properties(source: Path, title_num: Optional[int] = None) -> tuple[int, int, bool]:
        """Scan source video with HandBrakeCLI to detect (width, height, has_surround)."""
        cmd = ["HandBrakeCLI", "-i", str(source), "--scan"]
        if title_num is not None:
            cmd += ["-t", str(title_num)]
        try:
            res = run_cmd(cmd, timeout=120)
            output = (res.stdout or "") + "\n" + (res.stderr or "")
        except subprocess.TimeoutExpired:
            return (720, 480, True)
        size_match = re.search(r"size:\s*(\d+)x(\d+)", output)
        width = int(size_match.group(1)) if size_match else 720
        height = int(size_match.group(2)) if size_match else 480
        has_surround = bool(re.search(r"(5\.1|6\.1|7\.1)\s*(ch|channel)", output, re.IGNORECASE))
        return (width, height, has_surround)

    @staticmethod
    def parse_handbrake_line(line: str) -> Optional[dict]:
        """Extract percentage, pass (task X of Y), fps, and ETA from HandBrakeCLI output."""
        m_pct = re.search(r"(\d+\.\d+)\s*%", line)
        if not m_pct:
            return None
        pct = float(m_pct.group(1))
        m_task = re.search(r"task\s+(\d+)\s+of\s+(\d+)", line, re.IGNORECASE)
        m_fps = re.search(r"\(([\d.]+)\s*fps", line, re.IGNORECASE)
        m_eta = re.search(r"ETA\s+([0-9hms]+)", line, re.IGNORECASE)
        return {
            "pct": pct,
            "pass_str": f"Pass {m_task.group(1)}/{m_task.group(2)}" if m_task else None,
            "fps": f"{m_fps.group(1)} fps" if m_fps else None,
            "eta": m_eta.group(1) if m_eta else None,
        }

    def _run_handbrake(
        self,
        source: Path,
        dest: Path,
        settings: Settings,
        title_num: Optional[int] = None,
        base_pct: float = 0.0,
        span: float = 100.0,
        source_duration_sec: float = 0.0,
        hist_rate: Optional[float] = None,
    ) -> None:
        preset = settings.handbrake_preset.strip()
        if not preset or preset.lower() == "auto":
            width, height, has_surround = self.probe_video_properties(source, title_num)
            preset = self.choose_handbrake_preset(height)
            audio_note = "5.1 Surround" if has_surround else "Stereo"
            self.status.source_resolution = f"{width}x{height}"
            self.status.source_audio = audio_note
            self.status.active_preset = preset
            self.status.log(f"Auto-detected {width}x{height} ({audio_note}) -> preset '{preset}'")
        else:
            self.status.active_preset = preset

        free_gb = shutil.disk_usage(settings.media_dir).free / (1024 ** 3)
        self.status.log(f"Free storage in media dir: {free_gb:.1f} GB | Output: {dest.name}")

        cmd = [
            "HandBrakeCLI",
            "-i", str(source),
            "-o", str(dest),
            "-Z", preset,
            "-q", str(settings.handbrake_quality_rf),
            "--aencoder", "copy:ac3,copy:eac3,copy:dts,av_aac",
            "--all-subtitles",
            "--subtitle-burned=none",
        ]
        if title_num is not None:
            cmd += ["-t", str(title_num)]

        self.status.log(f"Starting HandBrakeCLI (title={title_num or 'file'}, preset='{preset}', RF={settings.handbrake_quality_rf})")
        hb_t0 = time.monotonic()
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        assert proc.stdout is not None
        last_logged_decile = -1
        for line in proc.stdout:
            parsed = self.parse_handbrake_line(line)
            if parsed:
                pct = parsed["pct"]
                self.status.progress_percent = min(99.9, base_pct + (pct / 100.0) * span)
                self.status.encode_pass = parsed["pass_str"]
                self.status.encode_fps = parsed["fps"]
                eta_display = parsed["eta"]
                if hist_rate is not None and source_duration_sec > 0:
                    adaptive_rem = max(0.0, source_duration_sec * hist_rate * (1.0 - pct / 100.0))
                    hb_sec = _parse_eta_seconds(parsed["eta"])
                    if hb_sec is not None:
                        weight = min(1.0, max(0.0, pct / 100.0))
                        eta_display = _format_compact_eta((1.0 - weight) * adaptive_rem + weight * hb_sec)
                    else:
                        eta_display = _format_compact_eta(adaptive_rem)
                self.status.eta = eta_display
                parts = [p for p in (parsed["pass_str"], parsed["fps"], f"ETA {eta_display}" if eta_display else None) if p]
                if parts:
                    self.status.current_task = f"Encoding ({' · '.join(parts)})"
                decile = int(pct // 10)
                if decile > last_logged_decile and decile > 0:
                    last_logged_decile = decile
                    self.status.log(f"Progress {pct:.1f}% ({' | '.join(parts) if parts else 'encoding'})")
        rc = proc.wait()
        if rc != 0:
            raise RuntimeError(f"HandBrakeCLI failed with exit code {rc}")
        hb_elapsed = time.monotonic() - hb_t0
        if dest.exists():
            size_mb = dest.stat().st_size / (1024 * 1024)
            self.status.log(f"Encoded {dest.name} ({size_mb:.1f} MB in {_format_duration(hb_elapsed)})")

    def _maybe_cloud_sync(self, settings: Settings, local_dir: Path, remote_subpath: str) -> None:
        if not settings.cloud_sync_enabled or not settings.rclone_remote.strip():
            return
        self.status.state = "syncing"
        self.status.current_task = f"Syncing to cloud: {settings.rclone_remote}/{remote_subpath}"
        self.status.log(self.status.current_task)
        sync_t0 = time.monotonic()
        res = run_cmd(["rclone", "copy", str(local_dir), f"{settings.rclone_remote.rstrip('/')}/{remote_subpath}"])
        if res.returncode != 0:
            self.status.log(f"Cloud sync warning: {res.stderr.strip()}")
        else:
            self.status.log(f"Cloud sync completed in {_format_duration(time.monotonic() - sync_t0)}.")

    def _notify_discord(self, settings: Settings, title: str, description: str, color: int = 0x38BDF8) -> None:
        url = (settings.discord_webhook_url or "").strip()
        if not url:
            return
        try:
            httpx.post(
                url,
                json={"embeds": [{"title": title, "description": description, "color": color}]},
                timeout=6.0,
            )
        except Exception as exc:
            self.status.log(f"Discord webhook warning: {exc}")

    def _finish_job(self, settings: Settings, label: str) -> None:
        elapsed = max(0.0, time.monotonic() - self._job_started_at) if self._job_started_at is not None else 0.0
        dur_str = _format_duration(elapsed)
        if self._active_signature:
            self._record_history(
                settings,
                self._active_signature,
                label,
                duration_seconds=elapsed,
                source_units=self._active_source_units,
            )
            self.status.log(f"Logged to rip history ({self._active_signature}, {dur_str})")
            self._active_signature = None
        self._job_started_at = None
        self._active_source_units = 0.0
        self.status.progress_percent = 100.0
        self.status.eta = None
        self.status.state = "completed"
        self.status.last_completed = label
        self.status.current_task = f"Completed: {label} ({dur_str})"
        self.status.log(f"Completed: {label} (took {dur_str})")
        self._notify_discord(
            settings,
            f"DiscVault Completed: {label}",
            f"Type: `{self.status.disc_type}` | Duration: `{dur_str}` | Source: `{self.status.metadata_source or 'auto'}` | Preset: `{self.status.active_preset or 'auto'}`",
            0x34D399,
        )
        if settings.eject_after_rip:
            run_cmd(["eject", settings.device])
            self.status.log("Disc ejected.")
