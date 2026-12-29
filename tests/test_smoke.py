#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Lightweight smoke tests for meeting-silence-tool (stdlib unittest only).

Run from the repo root:
    python -m unittest discover -s tests -v
All media and report outputs live inside temporary directories so real reports/
is never touched.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

import silence_tool  # noqa: E402
import st_core  # noqa: E402
import st_cut  # noqa: E402
import st_i18n  # noqa: E402
import st_report  # noqa: E402


def _has_ffmpeg() -> bool:
    try:
        st_core.find_bin("ffmpeg")
        st_core.find_bin("ffprobe")
        return True
    except RuntimeError:
        return False


def _run_ff(args: list[str]) -> None:
    r = subprocess.run([st_core.find_bin("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y", *args],
                       capture_output=True)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.decode("utf-8", "replace")[-400:])


def _read_tags(path: Path) -> dict:
    r = subprocess.run(
        [st_core.find_bin("ffprobe"), "-v", "error", "-show_entries", "format_tags", "-of", "json", str(path)],
        capture_output=True, text=True, check=True,
    )
    return (json.loads(r.stdout).get("format") or {}).get("tags") or {}


def _placeholders(s: str) -> set[str]:
    return set(re.findall(r"\{([a-zA-Z_][a-zA-Z0-9_]*)(?:[:!][^}]*)?\}", s))


class SmokeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.work = Path(tempfile.mkdtemp(prefix="ms_smoke_"))
        self._orig_dirs = (
            st_core.REPORTS_DIR, st_core.CACHE_DIR, st_core.CUT_DONE_DIR,
            st_core.LOGS_DIR, st_core.SCAN_ERRORS_FILE,
            st_cut.REPORTS_DIR, st_cut.CUT_DONE_DIR, st_cut.LOGS_DIR,
            st_report.REPORTS_DIR, st_report.CACHE_DIR, st_report.SCAN_ERRORS_FILE,
        )
        rdir = self.work / "reports"
        cdir = rdir / "cache"
        ddir = cdir / "cut_done"
        ldir = rdir / "logs"
        edir = rdir / "scan_errors.json"
        st_core.REPORTS_DIR = st_cut.REPORTS_DIR = st_report.REPORTS_DIR = rdir
        st_core.CACHE_DIR = st_report.CACHE_DIR = cdir
        st_core.CUT_DONE_DIR = st_cut.CUT_DONE_DIR = ddir
        st_core.LOGS_DIR = st_cut.LOGS_DIR = ldir
        st_core.SCAN_ERRORS_FILE = st_report.SCAN_ERRORS_FILE = edir
        st_core.ensure_dirs()

    def tearDown(self) -> None:
        (
            st_core.REPORTS_DIR, st_core.CACHE_DIR, st_core.CUT_DONE_DIR,
            st_core.LOGS_DIR, st_core.SCAN_ERRORS_FILE,
            st_cut.REPORTS_DIR, st_cut.CUT_DONE_DIR, st_cut.LOGS_DIR,
            st_report.REPORTS_DIR, st_report.CACHE_DIR, st_report.SCAN_ERRORS_FILE,
        ) = self._orig_dirs
        shutil.rmtree(self.work, ignore_errors=True)

    def test_i18n_keys_and_placeholders(self) -> None:
        en = st_i18n.STRINGS["en"]
        for lang in ("fa", "ar"):
            d = st_i18n.STRINGS[lang]
            self.assertEqual(set(en), set(d))
            for k in en:
                self.assertEqual(_placeholders(en[k]), _placeholders(d[k]), f"{lang}[{k}]")
        self.assertEqual(st_i18n.DEFAULT_LANG, "en")
        self.assertFalse(st_i18n.is_rtl("en"))
        self.assertTrue(st_i18n.is_rtl("fa"))
        self.assertTrue(st_i18n.is_rtl("ar"))

    def test_build_plan_and_cache_valid(self) -> None:
        p = self.work / "clip.mp4"
        p.write_bytes(b"0" * 64)
        st = os.stat(p)
        entry = {
            "v": st_core.CACHE_VERSION, "ok": True, "path": str(p),
            "size": st.st_size, "mtime": round(st.st_mtime, 3),
            "params": {"threshold": 0.5, "dead_db": st_core.DEAD_DB},
            "duration": 1800.0,
            "speech_intervals": [[0.0, 300.0], [1200.0, 1800.0]],
            "gaps": [[300.0, 1200.0, -60.0, -15.0]],
        }
        self.assertTrue(st_core.cache_valid(entry, str(p), st, 0.5))
        self.assertFalse(st_core.cache_valid(entry, str(p), st, 0.4))
        plan = st_core.build_plan(entry, 600.0, 0.4, max_gap_peak_db=-20.0)
        self.assertEqual(plan["status"], "no_silence")
        self.assertTrue(plan["notes"][0]["protected"])
        plan2 = st_core.build_plan(entry, 600.0, 0.4)
        self.assertEqual(plan2["status"], "ok")
        self.assertEqual(len(plan2["cuts"]), 1)

    def test_nvenc_bool_cache_shared_across_prefs(self) -> None:
        orig = st_cut._NVENC_OK
        st_cut._NVENC_OK = None
        try:
            with mock.patch.object(st_cut, "nvenc_available", return_value=True) as probe:
                self.assertEqual(st_cut.resolve_encoder("auto"), "nvenc")
                self.assertEqual(st_cut.resolve_encoder("nvenc"), "nvenc")
                self.assertEqual(probe.call_count, 1)
        finally:
            st_cut._NVENC_OK = orig

    def test_analyze_audio_raises_on_nonzero_ffmpeg(self) -> None:
        class _FakeStdout:
            def __init__(self):
                self._sent = False

            def read(self, _n):
                if not self._sent:
                    self._sent = True
                    return b"\x00\x00" * st_core.WIN
                return b""

            def close(self):
                pass

        class _FakeProc:
            def __init__(self, stderr_fh):
                self.stdout = _FakeStdout()
                stderr_fh.write(b"corrupt packet\n")
                stderr_fh.flush()

            def wait(self):
                return 1

        def _fake_popen(_cmd, stdout=None, stderr=None):
            return _FakeProc(stderr)

        with (
            mock.patch.object(st_core, "get_session", return_value=object()),
            mock.patch.object(st_core, "find_bin", return_value="ffmpeg"),
            mock.patch.object(st_core.subprocess, "Popen", side_effect=_fake_popen),
        ):
            with self.assertRaises(RuntimeError) as ctx:
                st_core.analyze_audio("dummy.mp4", 0.5, st_core.DEAD_DB, 3600.0)
            self.assertIn("corrupt packet", str(ctx.exception))

    def test_cut_one_exact_respects_existing_target_and_overwrite(self) -> None:
        if not _has_ffmpeg():
            self.skipTest("ffmpeg not available")
        src = self.work / "talk.mp3"
        _run_ff(["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=20",
                 "-c:a", "libmp3lame", "-b:a", "128k", str(src)])
        out_dir = self.work / "out"
        target = st_cut.mirrored_target(str(src), str(out_dir), ".mp3")
        target.parent.mkdir(parents=True, exist_ok=True)
        sentinel = b"EXISTING-OUTPUT"
        target.write_bytes(sentinel)

        entry = {"path": str(src), **st_core.probe_media(str(src))}
        plan = {"status": "ok", "duration": 20.0, "notes": [], "cuts": [[5.0, 15.0]],
                "cut_seconds": 10.0, "keep_seconds": 10.0, "speech_seconds": 10.0,
                "cut_pct": 50.0, "gaps_count": 1}
        args_no_ow = SimpleNamespace(
            in_place=False, out_dir=out_dir, overwrite=False, mode="exact",
            encoder="x264", quality=21, min_silence=5.0, pad=0.4,
        )
        res = st_cut.cut_one(entry, plan, args_no_ow, "x264")
        self.assertEqual(res["status"], "skip_existing")
        self.assertEqual(target.read_bytes(), sentinel)

    def test_parallel_target_collision_rejected_and_temp_names_unique(self) -> None:
        if not _has_ffmpeg():
            self.skipTest("ffmpeg not available")
        a1 = self.work / "meeting.aac"
        a2 = self.work / "meeting.m4a"
        _run_ff(["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=12",
                 "-c:a", "aac", "-b:a", "128k", str(a1)])
        _run_ff(["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=12",
                 "-c:a", "aac", "-b:a", "128k", str(a2)])
        for p in (a1, a2):
            st = os.stat(p)
            info = st_core.probe_media(str(p))
            st_core.save_cache_entry({
                "v": st_core.CACHE_VERSION, "ok": True, "key": st_core.cache_key(str(p)),
                "path": str(p), "size": st.st_size, "mtime": round(st.st_mtime, 3),
                "params": {"threshold": 0.5, "dead_db": st_core.DEAD_DB},
                **info, "speech_intervals": [[0.0, 3.0], [9.0, 12.0]],
                "gaps": [[3.0, 9.0, -70.0, -65.0]], "speech_seconds": 6.0,
            })
        rc = st_cut.run_cut_command(SimpleNamespace(
            in_place=False, out=str(self.work / "col_out"), dry_run=False, only=[], limit=0,
            mode="smart", encoder="auto", quality=21, overwrite=True,
            min_silence=5.0, pad=0.4, max_gap_peak_db=None, workers=0, lang="en",
        ))
        self.assertEqual(rc, 1)  # second colliding source cleanly fails instead of racing
        log_txt = (st_cut.LOGS_DIR / "cut_run.log").read_text(encoding="utf-8")
        self.assertIn("collides", log_txt)
        self.assertIn("OK ", log_txt)
        self.assertNotEqual(st_core.cache_key(str(a1))[:8], st_core.cache_key(str(a2))[:8])

    def test_smart_preserves_metadata_and_normalizes_start_time(self) -> None:
        if not _has_ffmpeg():
            self.skipTest("ffmpeg not available")
        src = self.work / "meta.mkv"
        _run_ff([
            "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=24:duration=24",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=24",
            "-c:v", "libx264", "-preset", "veryfast", "-g", "48", "-keyint_min", "48",
            "-sc_threshold", "0", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k",
            "-metadata", "comment=KeepThisTag", "-output_ts_offset", "2.0", str(src),
        ])
        kfs = st_cut.get_keyframe_times(str(src))
        self.assertTrue(kfs and kfs[0] < 0.2, f"expected zero-based keyframes, got {kfs[:3]}")
        entry = {"path": str(src), **st_core.probe_media(str(src))}
        plan = {"status": "ok", "duration": 24.0, "notes": [], "cuts": [[6.0, 16.0]],
                "cut_seconds": 10.0, "keep_seconds": 14.0, "speech_seconds": 14.0,
                "cut_pct": 41.7, "gaps_count": 1}
        out_dir = self.work / "meta_out"
        args = SimpleNamespace(
            in_place=False, out_dir=out_dir, overwrite=True, mode="smart",
            encoder="x264", quality=21, min_silence=5.0, pad=0.4,
        )
        res = st_cut.cut_one(entry, plan, args, None)
        self.assertEqual(res["status"], "ok")
        self.assertTrue(res.get("smart"))
        tags = _read_tags(Path(res["target"]))
        self.assertEqual(tags.get("comment") or tags.get("COMMENT"), "KeepThisTag")

    def test_report_languages_and_gui_preserves_selection_on_lang_switch(self) -> None:
        from PyQt5.QtCore import QSettings, Qt
        from PyQt5.QtWidgets import QApplication
        import gui.app as gui_app

        media_dir = self.work / "media"
        media_dir.mkdir()
        f1 = media_dir / "a.mp4"
        f2 = media_dir / "b.mp4"
        f1.write_bytes(b"1")
        f2.write_bytes(b"2")

        st_core.save_cache_entry({
            "v": st_core.CACHE_VERSION, "ok": True, "key": "k1", "path": str(f1),
            "size": 1000, "mtime": 1.0, "duration": 1800.0, "has_video": True, "has_audio": True,
            "video_codec": "h264", "audio_codec": "aac", "width": 640, "height": 360, "fps": 24.0,
            "audio_bitrate": 128000, "noise_floor_db": -60.0,
            "speech_intervals": [[0.0, 300.0], [1200.0, 1800.0]], "speech_seconds": 900.0,
            "gaps": [[300.0, 1200.0, -70.0, -60.0]],
        })
        for lang, want_dir in (("en", "ltr"), ("fa", "rtl"), ("ar", "rtl")):
            st_report.generate_report(600.0, 0.4, lang=lang)
            txt = (st_report.REPORTS_DIR / "report.html").read_text(encoding="utf-8")
            self.assertIn(f'<html lang="{lang}" dir="{want_dir}">', txt)

        app = QApplication.instance() or QApplication([])
        settings = QSettings("MeetingSilenceTool", "MeetingSilenceTool")
        had_lang = settings.contains("language")
        prev_lang = settings.value("language")
        had_min = settings.contains("min_minutes")
        prev_min = settings.value("min_minutes")
        had_theme = settings.contains("theme")
        prev_theme = settings.value("theme")
        had_keep_old = settings.contains("keep_old_backup")
        prev_keep_old = settings.value("keep_old_backup")
        had_follow_sc = settings.contains("follow_shortcuts")
        prev_follow_sc = settings.value("follow_shortcuts")
        orig_vlc = gui_app._VLC_CACHE
        orig_gui_rep = (gui_app.REPORTS_DIR, gui_app.REPORT_JSON, gui_app.REPORT_HTML)
        gui_app.REPORTS_DIR = st_report.REPORTS_DIR
        gui_app.REPORT_JSON = st_report.REPORTS_DIR / "report.json"
        gui_app.REPORT_HTML = st_report.REPORTS_DIR / "report.html"
        try:
            settings.remove("language")
            settings.remove("min_minutes")
            settings.remove("theme")
            settings.remove("keep_old_backup")
            settings.remove("follow_shortcuts")
            gui_app.REPORT_JSON.unlink(missing_ok=True)
            win = gui_app.MainWindow()
            self.assertEqual(st_core.DEFAULT_MIN_SILENCE, 300.0)
            self.assertEqual(win.spin_min.value(), 5)
            self.assertEqual(win.theme, "dark")
            self.assertTrue(win.keep_old_cb.isChecked())
            self.assertTrue(win.follow_shortcuts_cb.isChecked())
            win.keep_old_cb.setChecked(False)
            self.assertFalse(settings.value("keep_old_backup", type=bool))
            win.keep_old_cb.setChecked(True)
            self.assertTrue(settings.value("keep_old_backup", type=bool))
            win.follow_shortcuts_cb.setChecked(False)
            self.assertFalse(settings.value("follow_shortcuts", type=bool))
            win.follow_shortcuts_cb.setChecked(True)
            self.assertTrue(settings.value("follow_shortcuts", type=bool))
            self.assertIsInstance(win.lang_combo.itemDelegate(), gui_app._ComboPopupDelegate)
            st_report.generate_report(300.0, 0.4, lang="en")
            win._set_folder(str(media_dir), sync=True)
            self.assertEqual(win.input_table.rowCount(), 2)
            # Uncheck second input file before switching language
            win.input_table.item(1, 0).setCheckState(Qt.Unchecked)
            win.report = st_core.read_json(st_report.REPORTS_DIR / "report.json")
            win.folder_only_cb.setChecked(False)
            win._update_summary()
            win._populate_files()
            win.gaps_table.item(0, 0).setCheckState(Qt.Checked)

            win.lang_combo.setCurrentIndex(win.lang_combo.findData("fa"))
            self.assertEqual(win.layoutDirection(), Qt.RightToLeft)
            self.assertEqual(win.input_table.item(0, 0).checkState(), Qt.Checked)
            self.assertEqual(win.input_table.item(1, 0).checkState(), Qt.Unchecked)
            self.assertEqual(win.gaps_table.item(0, 0).checkState(), Qt.Checked)

            win.lang_combo.setCurrentIndex(win.lang_combo.findData("ar"))
            self.assertEqual(win.layoutDirection(), Qt.RightToLeft)
            self.assertEqual(win.input_table.item(1, 0).checkState(), Qt.Unchecked)
            self.assertEqual(win.gaps_table.item(0, 0).checkState(), Qt.Checked)

            win.lang_combo.setCurrentIndex(win.lang_combo.findData("en"))
            self.assertEqual(win.layoutDirection(), Qt.LeftToRight)
            self.assertEqual(win.path_edit.layoutDirection(), Qt.LeftToRight)
            self.assertEqual(win.log.layoutDirection(), Qt.LeftToRight)
            win._toggle_theme()
            self.assertEqual(win.theme, "light")
            self.assertEqual(win.input_table.item(1, 0).checkState(), Qt.Unchecked)
            self.assertEqual(win.gaps_table.item(0, 0).checkState(), Qt.Checked)
            win._toggle_theme()
            self.assertEqual(win.theme, "dark")
            win.close()

            # Verify resolve_vlc caches hit
            fake_vlc = self.work / "vlc.exe"
            fake_vlc.write_bytes(b"vlc")
            gui_app._VLC_CACHE = str(fake_vlc)
            with mock.patch.object(gui_app, "_windows_registry_vlc_candidates") as reg:
                self.assertEqual(gui_app.resolve_vlc(), str(fake_vlc))
                self.assertEqual(reg.call_count, 0)
            # VLC MP3 launches must pass item-scoped :demux=avformat so Info-header bitrate mismatches seek accurately.
            self.assertEqual(
                gui_app.build_player_command(("vlc", str(fake_vlc)), "a.mp3", 12.5),
                [str(fake_vlc), "--start-time=12.500", "a.mp3", ":demux=avformat"],
            )
            self.assertEqual(
                gui_app.build_player_command(("vlc", str(fake_vlc)), "a.mp4", 12.5),
                [str(fake_vlc), "--start-time=12.500", "a.mp4"],
            )
        finally:
            gui_app._VLC_CACHE = orig_vlc
            gui_app.REPORTS_DIR, gui_app.REPORT_JSON, gui_app.REPORT_HTML = orig_gui_rep
            if had_lang:
                settings.setValue("language", prev_lang)
            else:
                settings.remove("language")
            if had_min:
                settings.setValue("min_minutes", prev_min)
            else:
                settings.remove("min_minutes")
            if had_theme:
                settings.setValue("theme", prev_theme)
            else:
                settings.remove("theme")
            if had_keep_old:
                settings.setValue("keep_old_backup", prev_keep_old)
            else:
                settings.remove("keep_old_backup")
            if had_follow_sc:
                settings.setValue("follow_shortcuts", prev_follow_sc)
            else:
                settings.remove("follow_shortcuts")
        _ = app  # keep ref alive during test

    def test_unique_old_path_and_discover_skips_old_backups(self) -> None:
        d = self.work / "old_test"
        d.mkdir()
        mp4 = d / "Session 03.mp4"
        mp4.write_bytes(b"mp4")
        aac = d / "talk.aac"
        aac.write_bytes(b"aac")
        dotted = d / "meeting.2025.07.03.mp4"
        dotted.write_bytes(b"dot")
        fa = d / "جلسه اول.mp4"
        fa.write_bytes(b"fa")

        self.assertEqual(st_cut.unique_old_path(str(mp4)).name, "Session 03 - old.mp4")
        self.assertEqual(st_cut.unique_old_path(str(aac)).name, "talk - old.aac")
        self.assertEqual(st_cut.unique_old_path(str(dotted)).name, "meeting.2025.07.03 - old.mp4")
        self.assertEqual(st_cut.unique_old_path(str(fa)).name, "جلسه اول - old.mp4")

        b1 = d / "Session 03 - old.mp4"
        b1.write_bytes(b"b1")
        self.assertEqual(st_cut.unique_old_path(str(mp4)).name, "Session 03 - old2.mp4")
        b2 = d / "Session 03 - old2.mp4"
        b2.write_bytes(b"b2")
        self.assertEqual(st_cut.unique_old_path(str(mp4)).name, "Session 03 - old3.mp4")

        b10 = d / "Session 03 - OLD10.mp4"
        b10.write_bytes(b"b10")
        keep_names = ["My Old Meeting.mp4", "Session 03 - old version.mp4", "Session 03 - old 2.mp4"]
        for name in keep_names:
            (d / name).write_bytes(b"keep")

        discovered = {Path(p).name for p in st_core.discover([str(d)])}
        self.assertEqual(
            discovered,
            {"Session 03.mp4", "talk.aac", "meeting.2025.07.03.mp4", "جلسه اول.mp4", *keep_names},
        )
        # Explicit single-file path remains allowed even when named like a backup.
        self.assertEqual([Path(p).name for p in st_core.discover([str(b1)])], [b1.name])

    def test_match_audio_bitrate_k(self) -> None:
        self.assertEqual(st_cut._match_audio_bitrate_k(0), 160)
        self.assertEqual(st_cut._match_audio_bitrate_k(64000), 64)
        self.assertEqual(st_cut._match_audio_bitrate_k(96000), 96)
        self.assertEqual(st_cut._match_audio_bitrate_k(127900), 128)
        self.assertEqual(st_cut._match_audio_bitrate_k(128000), 128)
        self.assertEqual(st_cut._match_audio_bitrate_k(160000), 160)
        self.assertEqual(st_cut._match_audio_bitrate_k(192000), 192)
        self.assertEqual(st_cut._match_audio_bitrate_k(320000), 192)

    def test_cut_gaps_keeps_old_extension_and_original_name(self) -> None:
        if not _has_ffmpeg():
            self.skipTest("ffmpeg not available")
        src = self.work / "Session 03.mp3"
        _run_ff(["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=12",
                 "-metadata", "title=Original Title",
                 "-metadata", "artist=Speaker A",
                 "-metadata", "album=Course A",
                 "-metadata", "contributor=Guest B",
                 "-c:a", "libmp3lame", "-b:a", "128k", "-id3v2_version", "3", str(src)])
        orig_bytes = src.read_bytes()
        st = os.stat(src)
        info = st_core.probe_media(str(src))
        st_core.save_cache_entry({
            "v": st_core.CACHE_VERSION, "ok": True, "key": st_core.cache_key(str(src)),
            "path": str(src), "size": st.st_size, "mtime": round(st.st_mtime, 3),
            "params": {"threshold": 0.5, "dead_db": st_core.DEAD_DB},
            **info, "speech_intervals": [[0.0, 3.0], [9.0, 12.0]],
            "gaps": [[3.0, 9.0, -70.0, -65.0]], "speech_seconds": 6.0,
        })
        rc = st_cut.run_cut_gaps_command(SimpleNamespace(
            path=str(src), gaps="1", dry_run=False, no_rescan=True, no_report=True,
            mode="smart", encoder="auto", quality=21,
            min_silence=5.0, pad=0.4, max_gap_peak_db=None, lang="en",
        ))
        self.assertEqual(rc, 0)
        self.assertFalse((st_report.REPORTS_DIR / "report.html").exists())
        backup = self.work / "Session 03 - old.mp3"
        self.assertTrue(backup.is_file())
        self.assertEqual(backup.read_bytes(), orig_bytes)
        self.assertTrue(src.is_file())
        self.assertLess(src.stat().st_size, len(orig_bytes))
        self.assertLess(st_core.probe_media(str(src))["duration"], 8.0)
        tags = _read_tags(src)
        self.assertEqual(tags.get("title"), "Session 03")
        self.assertEqual(tags.get("artist"), "Speaker A")
        self.assertEqual(tags.get("album"), "Course A")
        self.assertEqual(tags.get("contributor"), "Guest B")
        log_row = json.loads((st_cut.LOGS_DIR / "cut_log.jsonl").read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual(log_row["encoder"], "copy")
        self.assertIn("smart_copy", log_row["mode"])

        # Also verify VBR MP3 smart copy shrinks file cleanly.
        vbr = self.work / "vbr_clip.mp3"
        _run_ff(["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=12",
                 "-c:a", "libmp3lame", "-q:a", "4", "-id3v2_version", "3", str(vbr)])
        vbr_sz = vbr.stat().st_size
        vbr_entry = {"path": str(vbr), **st_core.probe_media(str(vbr))}
        vbr_plan = {"status": "ok", "duration": vbr_entry["duration"], "notes": [],
                    "cuts": [[3.4, 8.6]], "cut_seconds": 5.2, "keep_seconds": 6.8,
                    "speech_seconds": 6.8, "cut_pct": 43.3, "gaps_count": 1}
        vbr_args = SimpleNamespace(
            in_place=False, out_dir=self.work / "vbr_out", overwrite=True, mode="smart",
            encoder="x264", quality=21, min_silence=5.0, pad=0.4,
        )
        vbr_res = st_cut.cut_one(vbr_entry, vbr_plan, vbr_args, None)
        self.assertEqual(vbr_res["status"], "ok")
        self.assertTrue(vbr_res.get("smart"))
        self.assertLess(Path(vbr_res["target"]).stat().st_size, vbr_sz)

    def test_gui_cut_queue_bounds_video_and_allows_audio_overlap(self) -> None:
        from PyQt5.QtWidgets import QApplication
        import gui.app as gui_app

        _ = QApplication.instance() or QApplication([])
        orig_gui_rep = (gui_app.REPORTS_DIR, gui_app.REPORT_JSON, gui_app.REPORT_HTML)
        gui_app.REPORTS_DIR = st_report.REPORTS_DIR
        gui_app.REPORT_JSON = st_report.REPORTS_DIR / "report.json"
        gui_app.REPORT_HTML = st_report.REPORTS_DIR / "report.html"
        win = gui_app.MainWindow()
        try:
            launched: list[str] = []

            def _fake_launch(job: dict) -> None:
                job["proc"] = object()
                win._cut_jobs[job["key"]] = job
                launched.append(job["name"])

            def _make_job(name: str, has_video: bool) -> dict:
                p = str(self.work / name)
                return {
                    "key": win._file_key(p), "path": p, "name": name,
                    "has_video": has_video, "picks": [1], "cmd_args": [],
                    "buf": "", "proc": None,
                }

            with (
                mock.patch.object(win, "_max_cut_workers", return_value=2),
                mock.patch.object(win, "_launch_cut_job", side_effect=_fake_launch),
            ):
                win.proc_mode = "cut"
                win._cut_queue = [
                    _make_job("v1.mp4", True),
                    _make_job("v2.mp4", True),
                    _make_job("a1.mp3", False),
                    _make_job("a2.mp3", False),
                ]
                win._cut_batch_total = 4
                win._pump_cut_queue()
                # Video v1 runs alongside audio a1 (v2 waits, no head-of-line blocking).
                self.assertEqual(launched, ["v1.mp4", "a1.mp3"])
                self.assertEqual(win._cut_job_state(str(self.work / "v1.mp4")), ("running", 0))
                self.assertEqual(win._cut_job_state(str(self.work / "v2.mp4")), ("queued", 1))
                self.assertEqual(win._cut_job_state(str(self.work / "a2.mp3")), ("queued", 2))

                # Finishing a1 starts a2 while v1 is still active (v2 still waits).
                win._cut_jobs.pop(win._file_key(str(self.work / "a1.mp3")))
                win._pump_cut_queue()
                self.assertEqual(launched, ["v1.mp4", "a1.mp3", "a2.mp3"])

                # Finishing v1 starts v2.
                win._cut_jobs.pop(win._file_key(str(self.work / "v1.mp4")))
                win._pump_cut_queue()
                self.assertEqual(launched, ["v1.mp4", "a1.mp3", "a2.mp3", "v2.mp4"])

                # Key awaiting report reload is still treated as running to block duplicate enqueue.
                k_wait = win._file_key(str(self.work / "a1.mp3"))
                win._just_cut_keys.add(k_wait)
                self.assertEqual(win._cut_job_state(str(self.work / "a1.mp3")), ("running", 0))
            win._cut_jobs.clear()
            win._cut_queue.clear()
            win._just_cut_keys.clear()
            win.proc_mode = None
            win.close()
        finally:
            gui_app.REPORTS_DIR, gui_app.REPORT_JSON, gui_app.REPORT_HTML = orig_gui_rep

    def test_parse_clock_and_cut_gaps_manual_ranges(self) -> None:
        self.assertAlmostEqual(st_core.parse_clock("01:02:03.5"), 3723.5)
        self.assertAlmostEqual(st_core.parse_clock("12:30"), 750.0)
        self.assertAlmostEqual(st_core.parse_clock("45.25"), 45.25)
        self.assertEqual(st_core.fmt_clock_exact(300.4), "00:05:00.4")
        self.assertEqual(st_core.fmt_clock_exact(1200.0), "00:20:00")
        with self.assertRaises(ValueError):
            st_core.parse_clock("01:70:00")

        ov = st_cut.parse_gap_ranges("1=00:00:02-00:00:10", 2, 12.0)
        self.assertEqual(ov, {1: (2.0, 10.0)})
        with self.assertRaises(ValueError):
            st_cut.parse_gap_ranges("1=00:00:09-00:00:05", 2, 12.0)
        with self.assertRaises(ValueError):
            st_cut.parse_gap_ranges("1=00:00:05-00:00:20", 2, 12.0)
        self.assertEqual(st_cut._merge_cuts([[2.0, 6.0], [5.0, 9.0], [10.0, 11.0]]), [[2.0, 9.0], [10.0, 11.0]])

        if not _has_ffmpeg():
            self.skipTest("ffmpeg not available")
        src = self.work / "manual.mp3"
        _run_ff(["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=20",
                 "-c:a", "libmp3lame", "-b:a", "128k", "-id3v2_version", "3", str(src)])
        st = os.stat(src)
        info = st_core.probe_media(str(src))
        st_core.save_cache_entry({
            "v": st_core.CACHE_VERSION, "ok": True, "key": st_core.cache_key(str(src)),
            "path": str(src), "size": st.st_size, "mtime": round(st.st_mtime, 3),
            "params": {"threshold": 0.5, "dead_db": st_core.DEAD_DB},
            **info, "speech_intervals": [[0.0, 5.0], [11.0, 20.0]],
            # Mark gap protected so we verify manual override allows cutting it too.
            "gaps": [[5.0, 11.0, -40.0, -10.0]], "speech_seconds": 14.0,
        })
        # Lengthen detected 5..11s gap to 3..15s (cut 12s -> ~8s left).
        rc = st_cut.run_cut_gaps_command(SimpleNamespace(
            path=str(src), gaps="1", ranges="1=00:00:03-00:00:15",
            dry_run=False, no_rescan=True, no_report=True,
            mode="smart", encoder="auto", quality=21,
            min_silence=5.0, pad=0.4, max_gap_peak_db=-20.0, lang="en",
        ))
        self.assertEqual(rc, 0)
        new_dur = st_core.probe_media(str(src))["duration"]
        self.assertTrue(7.5 <= new_dur <= 8.5, f"expected ~8s left after 3..15s cut, got {new_dur:.2f}s")

    def test_mcp_server_tools_and_stdio_handshake(self) -> None:
        import mcp_server

        media_dir = self.work / "mcp_media"
        media_dir.mkdir()
        clip = media_dir / "sample.mp4"
        clip.write_bytes(b"0" * 64)
        st = os.stat(clip)
        st_core.save_cache_entry({
            "v": st_core.CACHE_VERSION, "ok": True, "key": st_core.cache_key(str(clip)),
            "path": str(clip), "size": st.st_size, "mtime": round(st.st_mtime, 3),
            "params": {"threshold": 0.5, "dead_db": st_core.DEAD_DB},
            "duration": 1200.0, "has_video": True, "has_audio": True,
            "video_codec": "h264", "audio_codec": "aac", "width": 640, "height": 360,
            "fps": 24.0, "audio_bitrate": 128000, "noise_floor_db": -60.0,
            "speech_intervals": [[0.0, 200.0], [800.0, 1200.0]], "speech_seconds": 600.0,
            "gaps": [[200.0, 800.0, -70.0, -60.0]],
        })
        st_report.generate_report(300.0, 0.4, lang="en")

        status = mcp_server.get_status(check_nvenc=False)
        self.assertTrue(status["model_exists"])
        self.assertEqual(status["defaults"]["min_silence_seconds"], 300.0)
        self.assertEqual(status["cached_files"], 1)

        disc = mcp_server.discover_media([str(media_dir)])
        self.assertTrue(disc["ok"])
        self.assertEqual(disc["total_files"], 1)
        self.assertEqual(disc["cached_count"], 1)

        listed = mcp_server.list_results(status="ok", include_gaps=True)
        self.assertTrue(listed["ok"])
        self.assertEqual(listed["total_matching"], 1)
        self.assertEqual(listed["files"][0]["gaps"][0]["index"], 1)

        gaps = mcp_server.get_file_gaps(str(clip))
        self.assertTrue(gaps["ok"])
        self.assertTrue(gaps["cache_fresh"])
        self.assertEqual(len(gaps["gaps"]), 1)

        logs = mcp_server.get_logs("errors")
        self.assertEqual(logs["total"], 0)

        with self.assertRaises(ValueError):
            mcp_server._build_cut_cmd(
                in_place=True, out_dir=str(self.work / "x"), dry_run=True, mode="smart",
                encoder="auto", quality=21, only=None, limit=0, overwrite=False,
                workers=0, min_silence="5m", pad="0.4", max_gap_peak_db=None, lang="en",
            )
        with self.assertRaises(ValueError):
            mcp_server.cut_gaps(str(clip), gaps=[0], dry_run=True)
        with self.assertRaises(ValueError):
            mcp_server.cut_gaps(str(clip), gaps=[1], ranges={"2": "00:01:00-00:02:00"}, dry_run=True)
        with self.assertRaises(ValueError):
            mcp_server.cut_gaps(str(clip), gaps=[1], ranges={"1": "00:01:00"}, dry_run=True)
        with mock.patch.object(mcp_server, "_run_cli", return_value={"ok": True, "exit_code": 0}) as run_mock:
            mcp_server.cut_gaps(str(clip), gaps=[1], ranges={"1": "00:05:00-00:12:00"}, delete_old=True, dry_run=True)
            passed_cmd = run_mock.call_args[0][0]
            self.assertIn("--ranges", passed_cmd)
            self.assertIn("1=00:05:00-00:12:00", passed_cmd)
            self.assertIn("--delete-old", passed_cmd)

        # End-to-end stdio JSON-RPC handshake over real pipes.
        proc = subprocess.Popen(
            [sys.executable, "-u", str(REPO / "mcp_server.py")],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            cwd=str(REPO), text=True, encoding="utf-8",
        )
        try:
            def send(msg: dict) -> None:
                assert proc.stdin is not None
                proc.stdin.write(json.dumps(msg) + "\n")
                proc.stdin.flush()

            def recv() -> dict:
                assert proc.stdout is not None
                line = proc.stdout.readline()
                self.assertTrue(line, "unexpected EOF from mcp_server")
                return json.loads(line)

            send({
                "jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "smoke-test", "version": "1.0"},
                },
            })
            init_resp = recv()
            self.assertEqual(init_resp["id"], 1)
            self.assertEqual(init_resp["result"]["serverInfo"]["name"], "meeting-silence-tool")

            send({"jsonrpc": "2.0", "method": "notifications/initialized"})
            send({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
            list_resp = recv()
            names = {t["name"] for t in list_resp["result"]["tools"]}
            expected = {
                "get_status", "discover_media", "scan_media", "rebuild_report",
                "list_results", "get_file_gaps", "preview_cut", "cut_silence",
                "cut_gaps", "get_logs",
            }
            self.assertEqual(names, expected)

            send({
                "jsonrpc": "2.0", "id": 3, "method": "tools/call",
                "params": {"name": "get_status", "arguments": {"check_nvenc": False}},
            })
            call_resp = recv()
            self.assertFalse(call_resp["result"].get("isError", False))
            payload = json.loads(call_resp["result"]["content"][0]["text"])
            self.assertTrue(payload["model_exists"])
        finally:
            if proc.stdin:
                proc.stdin.close()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()

    def test_peak_level_info_uses_mean_db_to_downgrade_spikes(self) -> None:
        from gui import app as gui_app

        self.assertEqual(st_i18n.peak_level_info(-15.0, "en", mean=-90.0), ("low", "Low"))
        self.assertEqual(st_i18n.peak_level_info(-15.0, "en", mean=-30.0), ("loud", "Loud"))
        self.assertEqual(st_i18n.peak_level_info(-15.0, "en"), ("loud", "Loud"))
        self.assertEqual(st_i18n.peak_level_info(-60.0, "en", mean=-90.0), ("quiet", "Quiet"))
        badge = st_report._level_badge(-15.0, -90.0, "en")
        self.assertIn("avg -90 / pk -15 dB", badge)
        self.assertNotIn("⚠", badge)
        self.assertIn("⚠", st_report._level_badge(-15.0, -30.0, "en"))
        lbl = gui_app.peak_label(-15.0, "en", mean=-90.0)
        self.assertIn("avg -90 / pk -15 dB", lbl)
        self.assertNotIn("⚠", lbl)

    def test_prune_missing_cache_and_cut_skips_missing(self) -> None:
        existing = self.work / "present.mp4"
        existing.write_bytes(b"0" * 32)
        ghost = self.work / "gone.mp4"
        for p in (existing, ghost):
            st_core.save_cache_entry({
                "v": st_core.CACHE_VERSION, "ok": True, "key": st_core.cache_key(str(p)),
                "path": str(p), "size": 32, "mtime": 1.0,
                "params": {"threshold": 0.5, "dead_db": st_core.DEAD_DB},
                "duration": 1200.0, "has_video": True, "has_audio": True,
                "speech_intervals": [[0.0, 200.0], [800.0, 1200.0]], "speech_seconds": 600.0,
                "gaps": [[200.0, 800.0, -70.0, -60.0]],
            })
        rc = st_cut.run_cut_command(SimpleNamespace(
            in_place=False, out=str(self.work / "out"), dry_run=True, only=[], limit=0,
            mode="smart", encoder="auto", quality=21, overwrite=False,
            min_silence=300.0, pad=0.4, max_gap_peak_db=None, workers=0, lang="en",
            set_title=False,
        ))
        self.assertEqual(rc, 0)
        self.assertEqual(len(st_core.load_all_cache()), 2)
        self.assertEqual(st_core.prune_missing_cache(), 1)
        remaining = [e["path"] for e in st_core.load_all_cache()]
        self.assertEqual(remaining, [str(existing)])
        self.assertTrue((st_core.CUT_DONE_DIR / f"{st_core.cache_key(str(ghost))}.json").is_file())

    def test_cut_set_title_and_cut_gaps_delete_old(self) -> None:
        if not _has_ffmpeg():
            self.skipTest("ffmpeg not available")
        src1 = self.work / "Batch Title.mp3"
        src2 = self.work / "Trim Clean.mp3"
        for src in (src1, src2):
            _run_ff(["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=12",
                     "-metadata", "title=Old Title",
                     "-metadata", "artist=Speaker X",
                     "-c:a", "libmp3lame", "-b:a", "128k", "-id3v2_version", "3", str(src)])
            st = os.stat(src)
            info = st_core.probe_media(str(src))
            st_core.save_cache_entry({
                "v": st_core.CACHE_VERSION, "ok": True, "key": st_core.cache_key(str(src)),
                "path": str(src), "size": st.st_size, "mtime": round(st.st_mtime, 3),
                "params": {"threshold": 0.5, "dead_db": st_core.DEAD_DB},
                **info, "speech_intervals": [[0.0, 3.0], [9.0, 12.0]],
                "gaps": [[3.0, 9.0, -70.0, -65.0]], "speech_seconds": 6.0,
            })

        # cut --set-title sets title metadata to stem while preserving artist.
        out_dir = self.work / "title_out"
        rc1 = st_cut.run_cut_command(SimpleNamespace(
            in_place=False, out=str(out_dir), dry_run=False, only=[src1.name], limit=0,
            mode="smart", encoder="auto", quality=21, overwrite=True,
            min_silence=5.0, pad=0.4, max_gap_peak_db=None, workers=0, lang="en",
            set_title=True,
        ))
        self.assertEqual(rc1, 0)
        out_mp3 = st_cut.mirrored_target(str(src1), str(out_dir), ".mp3")
        tags1 = _read_tags(out_mp3)
        self.assertEqual(tags1.get("title"), "Batch Title")
        self.assertEqual(tags1.get("artist"), "Speaker X")

        # cut-gaps --delete-old removes backup only after verified swap.
        rc2 = st_cut.run_cut_gaps_command(SimpleNamespace(
            path=str(src2), gaps="1", dry_run=False, no_rescan=True, no_report=True,
            delete_old=True, mode="smart", encoder="auto", quality=21,
            min_silence=5.0, pad=0.4, max_gap_peak_db=None, lang="en",
        ))
        self.assertEqual(rc2, 0)
        self.assertTrue(src2.is_file())
        self.assertFalse((self.work / "Trim Clean - old.mp3").exists())
        tags2 = _read_tags(src2)
        self.assertEqual(tags2.get("title"), "Trim Clean")
        self.assertEqual(tags2.get("artist"), "Speaker X")

    def test_cross_process_file_lock_error_merge_and_media_busy(self) -> None:
        # 1) Atomic write preserves CRLF without doubling and cleans temp files.
        csv_path = self.work / "sample.csv"
        st_core.write_text_atomic(csv_path, "a,b\r\n1,2\r\n", encoding="utf-8-sig")
        self.assertEqual(csv_path.read_bytes(), b"\xef\xbb\xbfa,b\r\n1,2\r\n")
        self.assertEqual(list(self.work.glob("*.tmp")), [])

        # 2) Real cross-process lock exclusion (parent holds lock while child tries non-blocking).
        probe_code = (
            "import pathlib, sys\n"
            f"sys.path.insert(0, {str(REPO)!r})\n"
            "import st_core\n"
            f"st_core.REPORTS_DIR = pathlib.Path({str(st_core.REPORTS_DIR)!r})\n"
            "try:\n"
            "    with st_core.file_lock('probe', timeout=0.0):\n"
            "        print('ACQUIRED')\n"
            "except TimeoutError:\n"
            "    print('BUSY')\n"
        )
        with st_core.file_lock("probe", timeout=1.0):
            r_busy = subprocess.run([sys.executable, "-c", probe_code], capture_output=True, text=True, check=True)
            self.assertEqual(r_busy.stdout.strip(), "BUSY")
        r_ok = subprocess.run([sys.executable, "-c", probe_code], capture_output=True, text=True, check=True)
        self.assertEqual(r_ok.stdout.strip(), "ACQUIRED")

        # 3) scan_errors delta merge preserves unrelated session errors.
        st_core.write_json(st_core.SCAN_ERRORS_FILE, {
            "a.mp4": {"error": "old-a"},
            "b.mp4": {"error": "old-b"},
        })
        merged = st_core.update_scan_errors({"a.mp4"}, {"c.mp4": {"error": "new-c"}})
        self.assertEqual(set(merged), {"b.mp4", "c.mp4"})

        # 4) Holding the media lock blocks concurrent cut_one on the same file.
        clip = self.work / "locked.mp3"
        clip.write_bytes(b"0" * 32)
        entry = {"path": str(clip), "duration": 12.0, "size": 32, "has_video": False, "has_audio": True}
        plan = {"status": "ok", "duration": 12.0, "notes": [], "cuts": [[3.0, 9.0]],
                "cut_seconds": 6.0, "keep_seconds": 6.0, "speech_seconds": 6.0, "cut_pct": 50.0, "gaps_count": 1}
        args = SimpleNamespace(
            in_place=True, out_dir=None, overwrite=True, mode="smart",
            encoder="auto", quality=21, min_silence=5.0, pad=0.4,
        )
        with st_core.file_lock(f"media_{st_core.cache_key(str(clip))}", timeout=1.0):
            res = st_cut.cut_one(entry, plan, args, None)
        self.assertEqual(res["status"], "fail")
        self.assertIn("another instance", res["error"])

    def test_filter_complex_file_flag_fallback(self) -> None:
        st_cut._FILTER_FILE_FLAGS.pop("fake-old-ffmpeg", None)
        with mock.patch.object(st_cut.subprocess, "run", return_value=SimpleNamespace(returncode=1)):
            self.assertEqual(st_cut._filter_complex_file_flag("fake-old-ffmpeg"), "-filter_complex_script")
        st_cut._FILTER_FILE_FLAGS.pop("fake-old-ffmpeg", None)
        if _has_ffmpeg():
            ff = st_core.find_bin("ffmpeg")
            st_cut._FILTER_FILE_FLAGS.pop(ff, None)
            self.assertEqual(st_cut._filter_complex_file_flag(ff), "-/filter_complex")

    def test_discover_follows_lnk_shortcuts_with_cycle_guard(self) -> None:
        if os.name != "nt":
            self.skipTest("Windows .lnk shortcuts only")
        root = self.work / "root"
        ext_dir = self.work / "ext_dir"
        root.mkdir()
        ext_dir.mkdir()
        direct = root / "direct.mp4"
        direct.write_bytes(b"1")
        linked_file = self.work / "outside.mp3"
        linked_file.write_bytes(b"2")
        linked_old = self.work / "outside - old.mp3"
        linked_old.write_bytes(b"old")
        in_ext = ext_dir / "nested.mp4"
        in_ext.write_bytes(b"3")

        pairs = [
            (root / "file_link.lnk", linked_file),
            (root / "old_link.lnk", linked_old),
            (root / "dir_link.lnk", ext_dir),
            (ext_dir / "cycle.lnk", root),
            (root / "broken.lnk", self.work / "missing.mp4"),
        ]
        ps = (
            "[Console]::InputEncoding = [System.Text.UTF8Encoding]::new($false); "
            "$raw = [Console]::In.ReadToEnd() | ConvertFrom-Json; "
            "$items = if ($raw -is [array]) { $raw } else { @($raw) }; "
            "$sh = New-Object -ComObject WScript.Shell; "
            "foreach ($it in $items) { "
            "  $sc = $sh.CreateShortcut([string]$it.lnk); "
            "  $sc.TargetPath = [string]$it.target; "
            "  $sc.Save() "
            "}"
        )
        subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
            input=json.dumps([{"lnk": str(a), "target": str(b)} for a, b in pairs]).encode("utf-8"),
            check=True, capture_output=True,
        )

        with_sc = {Path(p).name for p in st_core.discover([str(root)], follow_shortcuts=True)}
        self.assertEqual(with_sc, {"direct.mp4", "outside.mp3", "nested.mp4"})
        no_sc = {Path(p).name for p in st_core.discover([str(root)], follow_shortcuts=False)}
        self.assertEqual(no_sc, {"direct.mp4"})

        # Companion media-archive-compressor backup/sample folders must be skipped
        for skip_dir in ("_backup_originals", "_test_comparison", "_profile_samples"):
            d = root / skip_dir
            d.mkdir()
            (d / "ignore.mp4").write_bytes(b"skip")
        after_excl = {Path(p).name for p in st_core.discover([str(root)], follow_shortcuts=False)}
        self.assertEqual(after_excl, {"direct.mp4"})

    def test_gui_auto_reloads_external_report_change(self) -> None:
        from PyQt5.QtWidgets import QApplication
        import gui.app as gui_app

        _ = QApplication.instance() or QApplication([])
        orig_gui_rep = (gui_app.REPORTS_DIR, gui_app.REPORT_JSON, gui_app.REPORT_HTML)
        gui_app.REPORTS_DIR = st_report.REPORTS_DIR
        gui_app.REPORT_JSON = st_report.REPORTS_DIR / "report.json"
        gui_app.REPORT_HTML = st_report.REPORTS_DIR / "report.html"
        win = None
        try:
            win = gui_app.MainWindow()
            win.folder_only_cb.setChecked(False)
            self.assertIsNone(win.report)
            f1 = self.work / "ext.mp4"
            f1.write_bytes(b"1")
            st_core.save_cache_entry({
                "v": st_core.CACHE_VERSION, "ok": True, "key": "ext1", "path": str(f1),
                "size": 1000, "mtime": 1.0, "duration": 900.0, "has_video": True, "has_audio": True,
                "video_codec": "h264", "audio_codec": "aac", "width": 640, "height": 360, "fps": 24.0,
                "audio_bitrate": 128000, "noise_floor_db": -60.0,
                "speech_intervals": [[0.0, 200.0], [700.0, 900.0]], "speech_seconds": 400.0,
                "gaps": [[200.0, 700.0, -70.0, -60.0]],
            })
            st_report.generate_report(300.0, 0.4, lang="en")
            win._poll_report_changes()
            self.assertIsNotNone(win.report)
            self.assertEqual(win.val_files.text(), "1")
            self.assertEqual(win.status_label.text(), st_i18n.t("status_report_reloaded", win.lang))
        finally:
            if win is not None:
                win.close()
            gui_app.REPORTS_DIR, gui_app.REPORT_JSON, gui_app.REPORT_HTML = orig_gui_rep


if __name__ == "__main__":
    unittest.main()
