#!/usr/bin/env python3
r"""
AOT3 Audio Tool v4 (English)

Replaces the music of an Attack on Titan 3 cutscene (Steam, PC) with your own
audio file (mp3, wav, ogg, flac...), using the same method as the
"Opening Replacement" mod on Nexus:

  1. your audio is put inside the video clip (asset\mr\*.webm)
  2. the game's original audio (asset\fdata\...\*.file) is muted by filling
     it with zeros, so you don't hear both

NEW in v4 - mod packages:
  * "Export mod" turns what you picked into a small .zip (your audio + a
    text file saying what to change). No game files are inside it.
  * "Install mod" applies such a .zip to your own game files, after checking
    that they match (same size, same audio block). Nothing is touched if
    anything does not match.
  * "Uninstall mod" puts the backups (.bak) back.

Requirements: Python 3.8+ and ffmpeg (in PATH, next to this script, or
bundled inside the .exe - see build_exe.bat). Close the game first.
"""

import json
import mmap
import queue
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import zipfile
from pathlib import Path

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
BLOCK = 1 << 20
MOD_FORMAT = 1
TOOL_NAME = "AOT3 Audio Tool v4.1"
STEAM_GUESSES = [
    r"C:\Program Files (x86)\Steam\steamapps\common\AOT3",
    r"C:\Program Files\Steam\steamapps\common\AOT3",
    r"D:\SteamLibrary\steamapps\common\AOT3",
    r"E:\SteamLibrary\steamapps\common\AOT3",
]


# ======================================================================
# Helpers
# ======================================================================
def find_ffmpeg():
    bases = []
    if getattr(sys, "frozen", False):
        if getattr(sys, "_MEIPASS", None):
            bases.append(Path(sys._MEIPASS))       # bundled inside the .exe
        bases.append(Path(sys.executable).resolve().parent)
    else:
        bases.append(Path(__file__).resolve().parent)
    for base in bases:
        for name in ("ffmpeg.exe", "ffmpeg"):
            if (base / name).exists():
                return str(base / name)
    return shutil.which("ffmpeg")


def find_game():
    for g in STEAM_GUESSES:
        if (Path(g) / "AOT3.exe").exists():
            return g
    return ""


def bak_of(path):
    return Path(str(path) + ".bak")


# ======================================================================
# Game audio: .file containers (KTSR, KA1A blocks)
# ======================================================================
def scan_file_streams(path):
    """
    Looks for audio streams inside a game .file.
    Layout (read from the opening's file):
      "KA1A" + data size (u32) + ... + sample rate (u32, at +0x10)
      + number of samples (u32, at +0x14); the data starts at +0x28.
    Returns a list of dicts; an empty list if the file is not of this kind.
    """
    path = Path(path)
    try:
        fsize = path.stat().st_size
        if fsize < 0x100:
            return []
        with open(path, "rb") as f:
            head = f.read(512)
            if head[:4] != b"IDRK" or b"KTSR" not in head:
                return []
            out = []
            with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mm:
                pos = 0
                while True:
                    o = mm.find(b"KA1A", pos)
                    if o < 0:
                        break
                    desc = mm[o:o + 0x28]
                    if len(desc) < 0x28:
                        break
                    plen, p1, p2, rate, samples = struct.unpack_from("<5I", desc, 4)
                    start = o + 0x28
                    ok = (plen > 0 and start + plen <= fsize and
                          8000 <= rate <= 192000 and
                          0 < samples < rate * 3600)
                    if ok:
                        out.append({"file": path, "index": len(out) + 1,
                                    "start": start, "size": plen,
                                    "rate": rate, "samples": samples,
                                    "dur": samples / rate})
                        pos = start + plen
                    else:
                        pos = o + 1
            return out
    except (OSError, ValueError):
        return []


def stream_is_muted(st):
    """True if the stream is already all zeros (checks start, middle and end)."""
    try:
        with open(st["file"], "rb") as f:
            for rel in (0, st["size"] // 2, max(st["size"] - 65536, 0)):
                f.seek(st["start"] + rel)
                chunk = f.read(min(65536, st["size"] - rel))
                if chunk.count(0) != len(chunk):
                    return False
        return True
    except OSError:
        return False


def mute_stream(st, log=print):
    """Fills the stream data with zeros (like the opening mod does)."""
    path = Path(st["file"])
    bak = bak_of(path)
    if not bak.exists():
        log(f"Backing up {path.name} (this can take a few seconds)...")
        shutil.copy2(path, bak)
    zero = bytes(BLOCK)
    with open(path, "r+b") as f:
        f.seek(st["start"])
        left = st["size"]
        while left > 0:
            n = min(left, BLOCK)
            f.write(zero[:n])
            left -= n
    log(f"Muted: {path.name} stream {st['index']} ({st['dur']:.1f} s)")


def restore_file(path, log=print):
    path = Path(path)
    bak = bak_of(path)
    if not bak.exists():
        return False
    shutil.copy2(bak, path)
    log(f"Restored: {path.name}")
    return True


# ======================================================================
# Video clips (.webm)
# ======================================================================
def clip_info(ffmpeg, clip):
    p = subprocess.run([ffmpeg, "-hide_banner", "-i", str(clip)],
                       capture_output=True, text=True, creationflags=NO_WINDOW)
    dur = None
    for line in p.stderr.splitlines():
        line = line.strip()
        if line.startswith("Duration:"):
            try:
                h, m, s = line.split(",")[0].split()[1].split(":")
                dur = int(h) * 3600 + int(m) * 60 + float(s)
            except Exception:
                pass
    return dur, ("Audio:" in p.stderr)


def swap_audio_in_clip(ffmpeg, clip, audio, start=0.0, fade=2.0, log=print):
    """Original video (copied as is) + your audio as Opus, same length."""
    clip = Path(clip)
    bak = bak_of(clip)
    if not bak.exists():
        shutil.copy2(clip, bak)
        log(f"Backup created: {bak.name}")
    dur, _ = clip_info(ffmpeg, bak)

    af = []
    if dur and fade > 0:
        fade = min(fade, dur)
        af.append(f"afade=t=out:st={max(dur - fade, 0):.3f}:d={fade:.3f}")
    af.append("apad")  # if your audio is shorter, the rest is silence

    tmpdir = Path(tempfile.mkdtemp())
    tmp = tmpdir / clip.name
    cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
           "-i", str(bak), "-ss", str(start), "-i", str(audio),
           "-map", "0:v:0", "-map", "1:a:0",
           "-c:v", "copy",
           "-c:a", "libopus", "-b:a", "160k", "-ar", "48000", "-ac", "2",
           "-af", ",".join(af), "-shortest", str(tmp)]
    log("Building the clip with your audio...")
    p = subprocess.run(cmd, capture_output=True, text=True, creationflags=NO_WINDOW)
    if p.returncode != 0 or not tmp.exists():
        shutil.rmtree(tmpdir, ignore_errors=True)
        raise RuntimeError(p.stderr or "ffmpeg failed")
    shutil.copy2(tmp, clip)
    shutil.rmtree(tmpdir, ignore_errors=True)
    log(f"Clip updated: {clip.name}")


# ======================================================================
# Mod packages (.zip with mod.json + audio, no game files inside)
# ======================================================================
def read_descriptor(path, start):
    with open(path, "rb") as f:
        f.seek(start - 0x28)
        return f.read(0x28)


def safe_target(game, rel, subdir, suffix):
    """
    Turns a path written in a (possibly untrusted) mod.json into a real path,
    and refuses anything that is not a <suffix> file inside asset/<subdir>.
    """
    if (not isinstance(rel, str) or "\\" in rel or ":" in rel or
            rel.startswith("/") or ".." in rel.split("/")):
        raise ValueError(f"unsafe path in mod: {rel!r}")
    p = (Path(game) / rel).resolve()
    base = (Path(game) / "asset" / subdir).resolve()
    try:
        p.relative_to(base)
    except ValueError:
        raise ValueError(f"path outside asset/{subdir}: {rel!r}")
    if p.suffix.lower() != suffix:
        raise ValueError(f"unexpected file type: {rel!r}")
    return p


def _make_mod_with_audio(ffmpeg, game, clip, streams, audio, start, fade, out_zip,
                         name="", author="", log=print):
    """Builds a mod package for one clip + the streams to mute."""
    game = Path(game)
    clip = Path(clip)
    src = bak_of(clip) if bak_of(clip).exists() else clip
    dur, _ = clip_info(ffmpeg, src)
    if not dur:
        raise RuntimeError("Could not read the clip length.")

    tmpdir = Path(tempfile.mkdtemp())
    try:
        ogg = tmpdir / "audio.ogg"
        cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
               "-ss", str(start), "-i", str(audio), "-t", f"{dur:.3f}", "-vn",
               "-c:a", "libopus", "-b:a", "160k", "-ar", "48000", "-ac", "2"]
        if fade > 0:
            f = min(fade, dur)
            cmd += ["-af", f"afade=t=out:st={max(dur - f, 0):.3f}:d={f:.3f}"]
        cmd.append(str(ogg))
        log("Preparing your audio...")
        p = subprocess.run(cmd, capture_output=True, text=True, creationflags=NO_WINDOW)
        if p.returncode != 0 or not ogg.exists():
            raise RuntimeError(p.stderr or "ffmpeg failed")

        mutes = []
        for s in streams:
            fp = Path(s["file"])
            mutes.append({
                "file": fp.relative_to(game).as_posix(),
                "index": s["index"], "start": s["start"], "size": s["size"],
                "rate": s["rate"], "samples": s["samples"],
                "file_size": fp.stat().st_size,
                "descriptor": read_descriptor(fp, s["start"]).hex(),
            })
        meta = {
            "format": MOD_FORMAT, "tool": TOOL_NAME, "name": name, "author": author,
            "entries": [{
                "clip": clip.relative_to(game).as_posix(),
                "clip_duration": round(dur, 3),
                "audio": "audio/1.ogg",
                "mutes": mutes,
            }],
        }
        readme = (
            f"{name or 'AOT3 audio mod'}\n"
            f"{'by ' + author if author else ''}\n\n"
            "How to install:\n"
            "1. Close the game.\n"
            f"2. Open {TOOL_NAME} (aot3_audio_tool_v4.py or the .exe).\n"
            "3. Pick your AOT3 game folder, then press 'Install mod' and choose this zip.\n"
            "4. To undo: 'Uninstall mod' with the same zip (or Steam > Verify integrity).\n\n"
            "This zip contains NO game files, only the new audio and a list of changes.\n"
            "The tool makes .bak backups of everything it changes.\n"
        )
        out_zip = Path(out_zip)
        with zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("mod.json", json.dumps(meta, indent=2))
            z.writestr("README.txt", readme)
            z.write(ogg, "audio/1.ogg")
        log(f"Mod package created: {out_zip} ({out_zip.stat().st_size / 1024 / 1024:.1f} MB)")
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def make_mod(ffmpeg, game, clip, streams, audio, start, fade, out_zip,
             name="", author="", log=print):
    """
    With an audio file: package = your audio + what to mute.
    With audio=None: "mute only" package (clip is not needed, no audio inside).
    """
    if audio:
        return _make_mod_with_audio(ffmpeg, game, clip, streams, audio, start, fade,
                                    out_zip, name, author, log)
    game = Path(game)
    mutes = []
    for s in streams:
        fp = Path(s["file"])
        mutes.append({
            "file": fp.relative_to(game).as_posix(),
            "index": s["index"], "start": s["start"], "size": s["size"],
            "rate": s["rate"], "samples": s["samples"],
            "file_size": fp.stat().st_size,
            "descriptor": read_descriptor(fp, s["start"]).hex(),
        })
    meta = {"format": MOD_FORMAT, "tool": TOOL_NAME, "name": name, "author": author,
            "entries": [{"mutes": mutes}]}
    readme = (
        f"{name or 'AOT3 mute mod'}\n"
        f"{'by ' + author if author else ''}\n\n"
        "This mod ONLY silences some of the game's original audio. It adds no music.\n\n"
        "How to install:\n"
        "1. Close the game.\n"
        f"2. Open {TOOL_NAME} (aot3_audio_tool_v4.py or the .exe).\n"
        "3. Pick your AOT3 game folder, then press 'Install mod' and choose this zip.\n"
        "4. To add your own music afterwards: pick the cutscene clip in the tool, choose\n"
        "   your audio, and press 'Only put audio in clip'.\n"
        "5. To undo: 'Uninstall mod' with the same zip (or Steam > Verify integrity).\n\n"
        "This zip contains NO game files. The tool makes .bak backups of everything it changes.\n"
    )
    out_zip = Path(out_zip)
    with zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("mod.json", json.dumps(meta, indent=2))
        z.writestr("README.txt", readme)
    log(f"Mute-only mod package created: {out_zip} ({out_zip.stat().st_size / 1024:.1f} KB)")


def check_mod(ffmpeg, game, meta, names):
    """
    Checks a mod against the game files. Returns (errors, plan).
    Nothing is modified here. If errors is not empty, do NOT install.
    """
    errors, plan = [], []
    try:
        if meta.get("format") != MOD_FORMAT:
            return ["This mod was made by a different version of the tool."], []
        entries = meta["entries"]
        if not isinstance(entries, list) or not entries:
            return ["The mod has no entries."], []
    except (AttributeError, KeyError):
        return ["mod.json is not valid."], []

    for n, e in enumerate(entries, 1):
        tag = f"[entry {n}]"
        try:
            clip, audio = None, None
            if "clip" in e or "audio" in e:
                clip = safe_target(game, e["clip"], "mr", ".webm")
                audio = e["audio"]
                if audio not in names:
                    errors.append(f"{tag} audio file missing inside the zip: {audio}")
                    continue
                if not clip.is_file():
                    errors.append(f"{tag} clip not found in your game: {e['clip']}")
                    continue
                src = bak_of(clip) if bak_of(clip).exists() else clip
                dur, _ = clip_info(ffmpeg, src)
                if not dur or abs(dur - float(e["clip_duration"])) > 0.3:
                    errors.append(f"{tag} your clip {clip.name} has a different length "
                                  f"({dur}) than the one the mod was made for "
                                  f"({e['clip_duration']}). Different game version?")
                    continue
            if clip is None and not e.get("mutes"):
                errors.append(f"{tag} this entry does nothing.")
                continue
            streams = []
            for m in e.get("mutes", []):
                fp = safe_target(game, m["file"], "fdata", ".file")
                if not fp.is_file():
                    errors.append(f"{tag} audio file not found: {m['file']}")
                    continue
                start, size = int(m["start"]), int(m["size"])
                fsize = fp.stat().st_size
                if fsize != int(m["file_size"]):
                    errors.append(f"{tag} {fp.name} has a different size than the mod expects "
                                  "(different game version, or the file was already changed).")
                    continue
                if start < 0x28 or size <= 0 or start + size > fsize:
                    errors.append(f"{tag} invalid audio range for {fp.name}.")
                    continue
                desc = read_descriptor(fp, start)
                if desc[:4] != b"KA1A" or desc.hex() != str(m["descriptor"]).lower():
                    errors.append(f"{tag} the audio block in {fp.name} does not match the mod.")
                    continue
                streams.append({"file": fp, "index": int(m["index"]), "start": start,
                                "size": size, "rate": int(m["rate"]),
                                "samples": int(m["samples"]),
                                "dur": int(m["samples"]) / int(m["rate"])})
            plan.append({"clip": clip, "audio": audio, "streams": streams})
        except (KeyError, TypeError, ValueError) as ex:
            errors.append(f"{tag} {ex}")
    return errors, plan


def describe_plan(plan):
    lines = []
    for item in plan:
        if item["clip"] is not None:
            lines.append(f"Clip {item['clip'].name}: the mod's audio will be added")
        for s in item["streams"]:
            lines.append(f"  mute {s['file'].name} stream {s['index']} ({s['dur']:.1f} s)")
    return "\n".join(lines)


def load_mod(zip_path):
    with zipfile.ZipFile(zip_path) as z:
        meta = json.loads(z.read("mod.json").decode("utf-8"))
        return meta, set(z.namelist())


def install_mod(ffmpeg, game, zip_path, plan, log=print):
    """Applies a checked plan (from check_mod)."""
    tmp = Path(tempfile.mkdtemp())
    try:
        with zipfile.ZipFile(zip_path) as z:
            for i, item in enumerate(plan, 1):
                if item["clip"] is not None:
                    a = tmp / f"audio_{i}.ogg"
                    a.write_bytes(z.read(item["audio"]))
                    swap_audio_in_clip(ffmpeg, item["clip"], a, 0.0, 0.0, log)
                for st in item["streams"]:
                    mute_stream(st, log)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def uninstall_mod(game, meta, log=print):
    """Puts back the .bak files for everything the mod touches."""
    done = False
    for e in meta.get("entries", []):
        if "clip" in e:
            done |= restore_file(safe_target(game, e["clip"], "mr", ".webm"), log)
        for m in e.get("mutes", []):
            done |= restore_file(safe_target(game, m["file"], "fdata", ".file"), log)
    return done


# ======================================================================
# Graphical interface
# ======================================================================
def run_gui():
    import tkinter as tk
    from tkinter import filedialog, messagebox, simpledialog, ttk

    class App(tk.Tk):
        def __init__(self):
            super().__init__()
            self.title(TOOL_NAME)
            self.geometry("1020x720")
            self.ffmpeg = find_ffmpeg()
            self.game = tk.StringVar(value=find_game())
            self.audio = tk.StringVar()
            self.start = tk.StringVar(value="0")
            self.fade = tk.StringVar(value="2")
            self.show_all = tk.BooleanVar(value=False)
            self.clips = []
            self.streams = []
            self.clip_rows = {}
            self.stream_rows = {}
            self.q = queue.Queue()
            pad = {"padx": 6, "pady": 3}

            top = ttk.Frame(self); top.pack(fill="x")
            ttk.Label(top, text="Game folder (the one with AOT3.exe):").pack(side="left", **pad)
            ttk.Entry(top, textvariable=self.game).pack(side="left", fill="x", expand=True, **pad)
            ttk.Button(top, text="Browse", command=self.pick_game).pack(side="left", **pad)
            self.scan_btn = ttk.Button(top, text="Scan", command=self.scan)
            self.scan_btn.pack(side="left", **pad)

            mid = ttk.Frame(self); mid.pack(fill="both", expand=True)
            left = ttk.Frame(mid); left.pack(side="left", fill="both", expand=True)
            right = ttk.Frame(mid); right.pack(side="left", fill="both", expand=True)

            ttk.Label(left, text="1) Pick the clip (cutscene):").pack(anchor="w", **pad)
            self.clip_tree = ttk.Treeview(left, columns=("clip", "dur", "state"),
                                          show="headings", selectmode="browse")
            for c, t, w in (("clip", "Clip", 150), ("dur", "Length", 70), ("state", "State", 110)):
                self.clip_tree.heading(c, text=t)
                self.clip_tree.column(c, width=w, anchor="w")
            self.clip_tree.pack(fill="both", expand=True, **pad)
            self.clip_tree.bind("<<TreeviewSelect>>", lambda e: self.fill_streams())

            hdr = ttk.Frame(right); hdr.pack(fill="x")
            ttk.Label(hdr, text="2) Game audio to mute (closest length first):").pack(side="left", **pad)
            ttk.Checkbutton(hdr, text="show all", variable=self.show_all,
                            command=self.fill_streams).pack(side="left", **pad)
            self.stream_tree = ttk.Treeview(right, columns=("file", "n", "dur", "diff", "state"),
                                            show="headings", selectmode="extended")
            for c, t, w in (("file", "File", 150), ("n", "No.", 35), ("dur", "Length", 70),
                            ("diff", "Difference", 80), ("state", "State", 80)):
                self.stream_tree.heading(c, text=t)
                self.stream_tree.column(c, width=w, anchor="w")
            self.stream_tree.pack(fill="both", expand=True, **pad)

            row = ttk.Frame(self); row.pack(fill="x")
            ttk.Label(row, text="3) Your audio:").pack(side="left", **pad)
            ttk.Entry(row, textvariable=self.audio).pack(side="left", fill="x", expand=True, **pad)
            ttk.Button(row, text="Browse", command=self.pick_audio).pack(side="left", **pad)
            ttk.Label(row, text="Start at second:").pack(side="left", **pad)
            ttk.Entry(row, textvariable=self.start, width=5).pack(side="left")
            ttk.Label(row, text="Fade out (s):").pack(side="left", **pad)
            ttk.Entry(row, textvariable=self.fade, width=5).pack(side="left")

            row = ttk.Frame(self); row.pack(fill="x", pady=4)
            ttk.Button(row, text="APPLY (your audio in the clip + mute the original)",
                       command=lambda: self.apply(True, True)).pack(side="left", **pad)
            ttk.Button(row, text="Only put audio in clip",
                       command=lambda: self.apply(True, False)).pack(side="left", **pad)
            ttk.Button(row, text="Only mute",
                       command=lambda: self.apply(False, True)).pack(side="left", **pad)
            ttk.Button(row, text="Restore originals",
                       command=self.restore).pack(side="left", **pad)

            row = ttk.LabelFrame(self, text="Mod packages (share your work as a small .zip)")
            row.pack(fill="x", padx=6, pady=4)
            ttk.Button(row, text="Export mod (uses the selections above)",
                       command=self.export_mod).pack(side="left", **pad)
            ttk.Button(row, text="Install mod...",
                       command=self.install).pack(side="left", **pad)
            ttk.Button(row, text="Uninstall mod...",
                       command=self.uninstall).pack(side="left", **pad)

            self.out = tk.Text(self, height=7, state="disabled")
            self.out.pack(fill="x", **pad)

            if not self.ffmpeg:
                self.log("WARNING: ffmpeg not found. Put it in PATH or next to this program.")
            self.log("Close the game before changing any files.")
            if self.game.get():
                self.scan()

        # ---------- helpers ----------
        def log(self, msg):
            self.out.config(state="normal")
            self.out.insert("end", msg + "\n")
            self.out.see("end")
            self.out.config(state="disabled")
            self.update_idletasks()

        def pick_game(self):
            d = filedialog.askdirectory(title="AOT3 folder")
            if d:
                self.game.set(d)
                self.scan()

        def pick_audio(self):
            p = filedialog.askopenfilename(
                filetypes=[("Audio", "*.mp3 *.wav *.ogg *.flac *.m4a *.opus"), ("All files", "*.*")])
            if p:
                self.audio.set(p)

        # ---------- scan (in a thread, the window stays responsive) ----------
        def scan(self):
            base = Path(self.game.get()) / "asset"
            if not (base / "fdata").exists():
                messagebox.showerror("Folder", r"Cannot find asset\fdata in the game folder.")
                return
            if not self.ffmpeg:
                messagebox.showerror("ffmpeg", "ffmpeg not found.")
                return
            self.scan_btn.config(state="disabled")
            self.log("Scanning...")
            threading.Thread(target=self._worker, args=(base,), daemon=True).start()
            self.after(150, self._poll)

        def _worker(self, base):
            clips = []
            for p in sorted((base / "mr").glob("*.webm")):
                dur, has = clip_info(self.ffmpeg, p)
                clips.append({"path": p, "dur": dur, "has_audio": has})
            self.q.put(("msg", f"Found {len(clips)} clips."))
            files = list((base / "fdata").rglob("*.file"))
            streams = []
            for i, p in enumerate(files, 1):
                streams += scan_file_streams(p)
                if i % 50 == 0:
                    self.q.put(("msg", f"Checked {i}/{len(files)} audio files..."))
            self.q.put(("done", clips, streams, len(files)))

        def _poll(self):
            try:
                while True:
                    item = self.q.get_nowait()
                    if item[0] == "msg":
                        self.log(item[1])
                    else:
                        _, self.clips, self.streams, nfiles = item
                        self.log(f"Done: {len(self.clips)} clips, {len(self.streams)} audio streams "
                                 f"in {nfiles} files.")
                        self.scan_btn.config(state="normal")
                        self.fill_clips()
                        return
            except queue.Empty:
                pass
            self.after(150, self._poll)

        # ---------- lists ----------
        def fill_clips(self):
            self.clip_tree.delete(*self.clip_tree.get_children())
            self.clip_rows = {}
            for c in self.clips:
                st = "modified" if bak_of(c["path"]).exists() else (
                    "has audio" if c["has_audio"] else "no audio")
                d = f"{c['dur']:.1f} s" if c["dur"] else "?"
                iid = self.clip_tree.insert("", "end", values=(c["path"].name, d, st))
                self.clip_rows[iid] = c
            self.fill_streams()

        def current_clip(self):
            sel = self.clip_tree.selection()
            return self.clip_rows[sel[0]] if sel else None

        def selected_streams(self):
            return [self.stream_rows[i] for i in self.stream_tree.selection()]

        def fill_streams(self):
            self.stream_tree.delete(*self.stream_tree.get_children())
            self.stream_rows = {}
            clip = self.current_clip()
            items = list(self.streams)
            if clip and clip["dur"]:
                items.sort(key=lambda s: abs(s["dur"] - clip["dur"]))
            else:
                items.sort(key=lambda s: -s["dur"])
            limit = 3000 if self.show_all.get() else 25
            for s in items[:limit]:
                diff = f"{s['dur'] - clip['dur']:+.1f} s" if clip and clip["dur"] else ""
                state = "muted" if stream_is_muted(s) else ""
                iid = self.stream_tree.insert("", "end", values=(
                    s["file"].name, s["index"], f"{s['dur']:.1f} s", diff, state))
                self.stream_rows[iid] = s
            # preselect the closest one by length (if the difference is small)
            if clip and clip["dur"] and items and not self.show_all.get():
                best = items[0]
                if abs(best["dur"] - clip["dur"]) <= 1.5:
                    first = self.stream_tree.get_children()[0]
                    self.stream_tree.selection_set(first)

        # ---------- actions ----------
        def apply(self, do_clip, do_mute):
            clip = self.current_clip()
            if not clip:
                messagebox.showwarning("Clip", "Pick a clip from the list on the left.")
                return
            sel = self.selected_streams()
            if do_mute and not sel:
                messagebox.showwarning("Game audio",
                                       "Pick at least one game audio to mute (list on the right).")
                return
            if do_clip and not Path(self.audio.get()).is_file():
                messagebox.showwarning("Audio", "Pick your audio file.")
                return
            if do_mute:
                names = ", ".join(sorted({s["file"].name for s in sel}))
                if not messagebox.askyesno(
                        "Confirm",
                        f"{len(sel)} audio stream(s) will be muted in: {names}\n"
                        "(a .bak backup is made first).\n\nIs the game closed?"):
                    return
            try:
                if do_clip:
                    swap_audio_in_clip(self.ffmpeg, clip["path"], self.audio.get(),
                                       float(self.start.get() or 0), float(self.fade.get() or 0), self.log)
                if do_mute:
                    for s in sel:
                        mute_stream(s, self.log)
                self.log("Done. Start the game and check the cutscene.")
            except Exception as e:
                self.log(f"Error: {e}")
                messagebox.showerror("Error", str(e))
            self.fill_clips()

        def restore(self):
            clip = self.current_clip()
            sel = self.selected_streams()
            done = False
            if clip:
                done |= restore_file(clip["path"], self.log)
            for path in {s["file"] for s in sel}:
                done |= restore_file(path, self.log)
            if not done:
                self.log("No backup found for the selection.")
            self.fill_clips()

        # ---------- mod packages ----------
        def export_mod(self):
            clip = self.current_clip()
            sel = self.selected_streams()
            if not sel:
                messagebox.showwarning(
                    "Export mod", "Pick the game audio to mute (list on the right) first.")
                return
            has_audio = Path(self.audio.get()).is_file()
            if has_audio and not clip:
                messagebox.showwarning("Export mod", "Pick a clip (list on the left) first.")
                return
            if not has_audio:
                if not messagebox.askyesno(
                        "Export mod",
                        "No audio file picked.\n\nExport a MUTE-ONLY mod? It only silences the "
                        "selected game audio and adds no music."):
                    return
            default = clip["path"].stem if clip else "mute"
            name = simpledialog.askstring("Export mod", "Mod name:", initialvalue=default)
            if name is None:
                return
            author = simpledialog.askstring("Export mod", "Your name (optional):") or ""
            out = filedialog.asksaveasfilename(
                defaultextension=".zip",
                initialfile=f"{default}_{'audio' if has_audio else 'mute'}_mod.zip",
                filetypes=[("Zip", "*.zip")])
            if not out:
                return
            try:
                make_mod(self.ffmpeg, self.game.get(), clip["path"] if clip else None, sel,
                         self.audio.get() if has_audio else None,
                         float(self.start.get() or 0), float(self.fade.get() or 0),
                         out, name, author, self.log)
            except Exception as e:
                self.log(f"Error: {e}")
                messagebox.showerror("Error", str(e))

        def install(self):
            zp = filedialog.askopenfilename(title="Choose a mod .zip",
                                            filetypes=[("Zip", "*.zip")])
            if not zp:
                return
            try:
                meta, names = load_mod(zp)
                errors, plan = check_mod(self.ffmpeg, self.game.get(), meta, names)
                if errors:
                    self.log("The mod was NOT installed. Nothing was changed.")
                    for e in errors:
                        self.log("  - " + e)
                    messagebox.showerror("Cannot install", "\n".join(errors))
                    return
                if not messagebox.askyesno(
                        "Install mod",
                        f"{meta.get('name') or 'This mod'} {('by ' + meta['author']) if meta.get('author') else ''}\n\n"
                        + describe_plan(plan) +
                        "\n\nBackups (.bak) are made first. Is the game closed?"):
                    return
                install_mod(self.ffmpeg, self.game.get(), zp, plan, self.log)
                self.log("Mod installed. Start the game and check the cutscene.")
            except Exception as e:
                self.log(f"Error: {e}")
                messagebox.showerror("Error", str(e))
            self.fill_clips()

        def uninstall(self):
            zp = filedialog.askopenfilename(title="Choose the mod .zip to uninstall",
                                            filetypes=[("Zip", "*.zip")])
            if not zp:
                return
            try:
                meta, _ = load_mod(zp)
                if not uninstall_mod(self.game.get(), meta, self.log):
                    self.log("No backups found for this mod.")
            except Exception as e:
                self.log(f"Error: {e}")
                messagebox.showerror("Error", str(e))
            self.fill_clips()

    App().mainloop()


if __name__ == "__main__":
    run_gui()
