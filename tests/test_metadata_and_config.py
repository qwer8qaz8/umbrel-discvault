"""Unit tests for DiscVault metadata parsing, classification, and config."""

from pathlib import Path
from app.config import Settings, load_settings, save_settings
from app.metadata import clean_dvd_label, classify_dvd_titles, identify_dvd
from app.ripper import DiscWatcher


def test_clean_dvd_label_movie():
    query, year, season = clean_dvd_label("THE_MATRIX_1999_WS_R1")
    assert query == "The Matrix"
    assert year == "1999"
    assert season is None


def test_clean_dvd_label_tv_series():
    query, year, season = clean_dvd_label("BREAKING_BAD_S02_DISC1")
    assert query == "Breaking Bad"
    assert season == 2


def test_clean_dvd_label_hp_shorthand():
    query, year, season = clean_dvd_label("HP7_DEATHLY_HALLOWS_PART_1")
    assert query == "Deathly Hallows Part 1"
    assert year is None
    assert season is None


def test_classify_dvd_titles():
    # Single 2-hour movie + short trailers
    assert classify_dvd_titles([7200, 120, 90]) == "movie"
    # Four 22-minute TV episodes
    assert classify_dvd_titles([1320, 1340, 1310, 1350, 60]) == "tv"


def test_identify_dvd_fallback():
    meta = identify_dvd("INCEPTION_2010_DVD", [8880, 180], tmdb_api_key="")
    assert meta.kind == "movie"
    assert meta.title == "Inception"
    assert meta.year == "2010"
    assert meta.folder_name == "Inception (2010)"


def test_settings_roundtrip(tmp_path: Path):
    cfg_dir = str(tmp_path)
    s = Settings(config_dir=cfg_dir, dvd_format="mkv", handbrake_quality_rf=18, cloud_sync_enabled=True, rclone_remote="gdrive:Media")
    save_settings(s)
    loaded = load_settings(cfg_dir)
    assert loaded.dvd_format == "mkv"
    assert loaded.handbrake_quality_rf == 18
    assert loaded.cloud_sync_enabled is True
    assert loaded.rclone_remote == "gdrive:Media"


def test_choose_handbrake_preset():
    assert DiscWatcher.choose_handbrake_preset(360) == "HQ 480p30 Surround"
    assert DiscWatcher.choose_handbrake_preset(480) == "HQ 480p30 Surround"
    assert DiscWatcher.choose_handbrake_preset(576) == "HQ 480p30 Surround"
    assert DiscWatcher.choose_handbrake_preset(720) == "HQ 720p30 Surround"
    assert DiscWatcher.choose_handbrake_preset(1080) == "HQ 1080p30 Surround"


def test_parse_lsdvd_durations():
    sample = """our %lsdvd = (
  device => '/dev/sr0',
  title => 'HARRY_POTTER_SORCERERS_STONE',
  track => [
    {
      ix => 1,
      length => 9132.300,
    },
    {
      ix => 2,
      length => 19.033,
    },
  ],
);"""
    assert DiscWatcher._parse_lsdvd_durations(sample) == [(1, 9132), (2, 19)]


def test_parse_handbrake_line():
    line = "Encoding: task 2 of 2, 14.32 % (42.15 fps, avg 39.80 fps, ETA 00h48m12s)"
    parsed = DiscWatcher.parse_handbrake_line(line)
    assert parsed is not None
    assert parsed["pct"] == 14.32
    assert parsed["pass_str"] == "Pass 2/2"
    assert parsed["fps"] == "42.15 fps"
    assert parsed["eta"] == "00h48m12s"


def test_persistent_rip_history_skips_moved_discs(tmp_path: Path, monkeypatch):
    cfg_dir = str(tmp_path / "config")
    s = Settings(config_dir=cfg_dir, eject_after_rip=False)
    watcher = DiscWatcher()
    watcher._active_signature = "dvd:HARRY_POTTER_5"
    watcher.status.disc_type = "movie"
    watcher._finish_job(s, "Harry Potter and the Order of the Phoenix (2007)")

    # New watcher instance simulates container restart / files moved to Jellyfin
    watcher2 = DiscWatcher()
    monkeypatch.setattr(
        watcher2,
        "_probe_disc",
        lambda _dev: ("dvd", "dvd:HARRY_POTTER_5", {"label": "HARRY_POTTER_5", "durations": [(1, 8280)]}),
    )
    called = []
    monkeypatch.setattr(watcher2, "_process_dvd", lambda _s, _i: called.append(True))

    watcher2._check_and_process(s)
    assert called == []
    assert "Already ripped:" in watcher2.status.current_task

    # Force rescan overrides history skip
    watcher2.trigger_scan(force=True)
    watcher2._check_and_process(s)
    assert called == [True]

    # Clear single entry
    assert watcher2.clear_history("dvd:HARRY_POTTER_5", settings=s) == 1
    assert watcher2.get_history(settings=s) == {}


def test_parse_handbrake_scan_durations():
    sample = """+ title 1:
  + Main Feature
  + duration: 02:18:12
+ title 2:
  + duration: 00:05:30
"""
    assert DiscWatcher._parse_handbrake_scan_durations(sample) == [(1, 8292), (2, 330)]


def test_persistent_logs_and_adaptive_duration_tracking(tmp_path: Path):
    from app.ripper import RipStatus, _format_compact_eta, _format_duration, _parse_eta_seconds

    assert _format_duration(3665) == "1h 01m 05s"
    assert _format_duration(125) == "2m 05s"
    assert _parse_eta_seconds("01h02m03s") == 3723.0
    assert _format_compact_eta(125) == "02m05s"

    log_file = tmp_path / "config" / "discvault.log"
    st = RipStatus(log_path=log_file)
    st.log("First persistent log entry")
    assert log_file.exists()
    content = log_file.read_text(encoding="utf-8")
    assert "First persistent log entry" in content

    st2 = RipStatus(log_path=log_file)
    st2.load_recent_logs()
    assert any("First persistent log entry" in line for line in st2.logs)

    s = Settings(config_dir=str(tmp_path / "config"), eject_after_rip=False)
    watcher = DiscWatcher()
    watcher.status.disc_type = "movie"
    watcher._record_history(s, "dvd:M1", "Movie 1", duration_seconds=600.0, source_units=3000.0)
    watcher._record_history(s, "dvd:M2", "Movie 2", duration_seconds=900.0, source_units=3000.0)
    rate = watcher._estimate_rate(s, "movie")
    assert rate is not None
    assert abs(rate - 0.25) < 1e-4
