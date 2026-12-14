#!/usr/bin/env python3
r"""
AOT Audio Mod Installer

Installs and uninstalls the cutscene-audio mods made with AOT3 Audio Tool
(the mod .zip files). It is NOT a general mod manager and it cannot create
or edit mods.

Before installing it checks that your game files are the ones the mod was
made for (same size, same audio block, same clip length). If anything does
not match, NOTHING is changed. Backups (.bak) are made before every change,
and "Uninstall" puts them back.
"""

import json
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

APP_NAME = "AOT 3 Audio Mod Installer By gb10pro"
MOD_FORMAT = 1
BLOCK = 1 << 20
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
STEAM_GUESSES = [
    r"C:\Program Files (x86)\Steam\steamapps\common\AOT3",
    r"C:\Program Files\Steam\steamapps\common\AOT3",
    r"D:\SteamLibrary\steamapps\common\AOT3",
    r"E:\SteamLibrary\steamapps\common\AOT3",
]


class ModError(Exception):
    pass


# ======================================================================
# Helpers
# ======================================================================
def _bases():
    bases = []
    if getattr(sys, "frozen", False):
        if getattr(sys, "_MEIPASS", None):
            bases.append(Path(sys._MEIPASS))
        bases.append(Path(sys.executable).resolve().parent)
    else:
        bases.append(Path(__file__).resolve().parent)
    return bases


def find_ffmpeg():
    for base in _bases():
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


def check_game_folder(game):
    game = Path(game)
    return (game / "AOT3.exe").is_file() and (game / "asset").is_dir()


# ======================================================================
# Mod loading
# ======================================================================
def load_mod(zip_path):
    """Reads a mod .zip. Raises ModError if it is not one of our mods."""
    try:
        z = zipfile.ZipFile(zip_path)
    except (zipfile.BadZipFile, OSError):
        raise ModError("This is not a valid mod file.")
    with z:
        names = set(z.namelist())
        if "mod.json" not in names:
            raise ModError(f"This is not a mod for the {APP_NAME}. It was not installed.")
        if z.getinfo("mod.json").file_size > 10 * 1024 * 1024:
            raise ModError("This is not a valid mod file.")
        try:
            meta = json.loads(z.read("mod.json").decode("utf-8"))
        except ValueError:
            raise ModError("This is not a valid mod file.")
    if (not isinstance(meta, dict) or not isinstance(meta.get("entries"), list) or
            not all(isinstance(e, dict) for e in meta["entries"])):
        raise ModError("This is not a valid mod file.")
    return meta, names


# ======================================================================
# Checks and file operations
# ======================================================================
def read_descriptor(path, start):
    with open(path, "rb") as f:
        f.seek(start - 0x28)
        return f.read(0x28)


def safe_target(game, rel, subdir, suffix):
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


def check_mod(ffmpeg, game, meta, names):
    """Checks a mod against the game files. Nothing is modified here."""
    errors, plan = [], []
    if meta.get("format") != MOD_FORMAT:
        return ["This mod needs a different version of the installer."], []
    entries = meta["entries"]
    if not entries:
        return ["The mod has no entries."], []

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
            lines.append(f"Clip {item['clip'].name}: the mod's music will be added")
        for s in item["streams"]:
            lines.append(f"  mute {s['file'].name} stream {s['index']} ({s['dur']:.1f} s)")
    return "\n".join(lines)


def mute_stream(st, log=print):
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


def put_audio_in_clip(ffmpeg, clip, audio, log=print):
    """Original video (copied as is) + the mod's audio as Opus, same length."""
    clip = Path(clip)
    bak = bak_of(clip)
    if not bak.exists():
        shutil.copy2(clip, bak)
        log(f"Backup created: {bak.name}")
    tmpdir = Path(tempfile.mkdtemp())
    tmp = tmpdir / clip.name
    cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
           "-i", str(bak), "-i", str(audio),
           "-map", "0:v:0", "-map", "1:a:0",
           "-c:v", "copy", "-c:a", "libopus", "-b:a", "160k", "-ar", "48000", "-ac", "2",
           "-af", "apad", "-shortest", str(tmp)]
    log("Building the clip with the mod's music...")
    p = subprocess.run(cmd, capture_output=True, text=True, creationflags=NO_WINDOW)
    if p.returncode != 0 or not tmp.exists():
        shutil.rmtree(tmpdir, ignore_errors=True)
        raise RuntimeError(p.stderr or "ffmpeg failed")
    shutil.copy2(tmp, clip)
    shutil.rmtree(tmpdir, ignore_errors=True)
    log(f"Clip updated: {clip.name}")


def install_mod(ffmpeg, zip_path, plan, log=print):
    tmp = Path(tempfile.mkdtemp())
    try:
        with zipfile.ZipFile(zip_path) as z:
            for i, item in enumerate(plan, 1):
                if item["clip"] is not None:
                    a = tmp / f"audio_{i}.ogg"
                    a.write_bytes(z.read(item["audio"]))
                    put_audio_in_clip(ffmpeg, item["clip"], a, log)
                for st in item["streams"]:
                    mute_stream(st, log)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def uninstall_mod(game, meta, log=print):
    done = False
    for e in meta.get("entries", []):
        if "clip" in e:
            done |= restore_file(safe_target(game, e["clip"], "mr", ".webm"), log)
        for m in e.get("mutes", []):
            done |= restore_file(safe_target(game, m["file"], "fdata", ".file"), log)
    return done


# ======================================================================
# Install / uninstall entry points (used by the window)
# ======================================================================
def needs_ffmpeg(meta):
    return any("clip" in e or "audio" in e for e in meta.get("entries", []))


def do_install(game, zip_path, log, confirm):
    """Returns (ok, message). Nothing changes unless every check passes and the user confirms."""
    if not check_game_folder(game):
        return False, "Pick the game folder that contains AOT3.exe."
    try:
        meta, names = load_mod(zip_path)
    except ModError as e:
        return False, str(e)
    ffmpeg = find_ffmpeg()
    if needs_ffmpeg(meta) and not ffmpeg:
        return False, "ffmpeg was not found, and this mod needs it."
    errors, plan = check_mod(ffmpeg, game, meta, names)
    if errors:
        return False, "Cannot install. Nothing was changed.\n\n" + "\n".join(errors)
    title = meta.get("name") or Path(zip_path).stem
    by = f" by {meta['author']}" if meta.get("author") else ""
    if not confirm(f"{title}{by}\n\n{describe_plan(plan)}\n\n"
                   "Backups (.bak) are made first.\nIs the game closed?"):
        return False, "Cancelled."
    install_mod(ffmpeg, zip_path, plan, log)
    return True, f"Installed: {title}. Start the game and check the cutscene."


def do_uninstall(game, zip_path, log):
    if not check_game_folder(game):
        return False, "Pick the game folder that contains AOT3.exe."
    try:
        meta, _ = load_mod(zip_path)
    except ModError as e:
        return False, str(e)
    if not uninstall_mod(game, meta, log):
        return False, "No backups found for this mod: nothing to uninstall."
    return True, "Uninstalled. The original files were put back."


def plan_lines(plan):
    """Short, readable list of what a mod will change (for the window)."""
    lines = []
    for item in plan:
        if item["clip"] is not None:
            lines.append(f"Adds the mod's music to {item['clip'].name}")
        for s in item["streams"]:
            lines.append(f"Silences the original audio in {s['file'].name} "
                         f"(stream {s['index']}, {s['dur']:.0f} s)")
    return lines


def inspect_mod(game, zip_path):
    """
    Looks at a mod and at the game, without changing anything.
    Returns {"title", "author", "meta", "errors": [...], "changes": [...]}.
    The mod is compatible when meta is not None and errors is empty.
    """
    res = {"title": Path(zip_path).stem, "author": "", "meta": None,
           "errors": [], "changes": []}
    try:
        meta, names = load_mod(zip_path)
    except ModError as e:
        res["errors"] = [str(e)]
        return res
    res["meta"] = meta
    if meta.get("name"):
        res["title"] = str(meta["name"])
    if meta.get("author"):
        res["author"] = str(meta["author"])
    if not check_game_folder(game):
        res["errors"] = ["Pick the game folder that contains AOT3.exe."]
        return res
    ffmpeg = find_ffmpeg()
    if needs_ffmpeg(meta) and not ffmpeg:
        res["errors"] = ["ffmpeg was not found, and this mod needs it."]
        return res
    try:
        errors, plan = check_mod(ffmpeg, game, meta, names)
    except Exception as e:
        res["errors"] = [f"Could not check the mod: {e}"]
        return res
    res["errors"] = errors
    if not errors:
        res["changes"] = plan_lines(plan)
    return res


# ======================================================================
# Window
# ======================================================================
PAL = dict(bg="#101218", card="#181b23", border="#262a36", field="#0e1015",
           text="#e9ebf1", muted="#8a90a2", accent="#e5484d", accent_hi="#f2646a",
           accent_dn="#c93b40", ghost="#232734", ghost_hi="#2e3345", ghost_dn="#1b1e29",
           ok="#3fb97f", bad="#ef5b5b", dis="#222532", dis_text="#626879")


def build_app(root, first_zip=None):
    import queue
    import threading
    import tkinter as tk
    from tkinter import filedialog, font as tkfont, messagebox, ttk

    P = PAL
    fams = set(tkfont.families(root))
    ui = next((f for f in ("Segoe UI", "SF Pro Text", "Helvetica Neue", "Helvetica") if f in fams),
              "TkDefaultFont")
    mono = "Consolas" if "Consolas" in fams else "Courier"
    F_TITLE, F_H, F_BODY = (ui, 22, "bold"), (ui, 13, "bold"), (ui, 10)
    F_SMALL, F_CAP, F_BTN, F_MONO = (ui, 9), (ui, 8, "bold"), (ui, 10, "bold"), (mono, 9)

    root.title(APP_NAME)
    root.configure(bg=P["bg"])
    root.geometry("740x780")
    root.minsize(640, 600)

    # ------------------------------------------------------------ widgets
    class RoundButton(tk.Canvas):
        def __init__(self, parent, text, command, kind="ghost", width=150, height=40):
            super().__init__(parent, width=width, height=height, bg=parent["bg"],
                             highlightthickness=0, bd=0)
            self.text, self.command, self.kind = text, command, kind
            self.w, self.h = width, height
            self.enabled, self.hover, self.down = True, False, False
            self.bind("<Enter>", lambda e: self._set(hover=True))
            self.bind("<Leave>", lambda e: self._set(hover=False, down=False))
            self.bind("<ButtonPress-1>", lambda e: self._set(down=True))
            self.bind("<ButtonRelease-1>", self._release)
            self.draw()

        def _set(self, **kw):
            for k, v in kw.items():
                setattr(self, k, v)
            self.draw()

        def _release(self, e):
            was_down = self.down
            self._set(down=False)
            if was_down and self.enabled and 0 <= e.x <= self.w and 0 <= e.y <= self.h:
                self.command()

        def configure_state(self, enabled=None, text=None):
            if enabled is not None:
                self.enabled = enabled
            if text is not None:
                self.text = text
            self.draw()

        def draw(self):
            self.delete("all")
            if not self.enabled:
                fill, fg = P["dis"], P["dis_text"]
            elif self.kind == "primary":
                fill = P["accent_dn"] if self.down else P["accent_hi"] if self.hover else P["accent"]
                fg = "#ffffff"
            else:
                fill = P["ghost_dn"] if self.down else P["ghost_hi"] if self.hover else P["ghost"]
                fg = P["text"]
            self.config(cursor="hand2" if self.enabled else "arrow")
            r, x2, y2 = 10, self.w - 1, self.h - 1
            pts = [r, 0, x2 - r, 0, x2, 0, x2, r, x2, y2 - r, x2, y2, x2 - r, y2,
                   r, y2, 0, y2, 0, y2 - r, 0, r, 0, 0]
            self.create_polygon(pts, smooth=True, fill=fill, outline=fill)
            self.create_text(self.w / 2, self.h / 2, text=self.text, fill=fg, font=F_BTN)

    def make_card(parent):
        outer = tk.Frame(parent, bg=P["card"], highlightthickness=1,
                         highlightbackground=P["border"], highlightcolor=P["border"])
        inner = tk.Frame(outer, bg=P["card"])
        inner.pack(fill="x", padx=20, pady=16)
        return outer, inner

    def caption(parent, text):
        return tk.Label(parent, text=text, bg=P["card"], fg=P["muted"], font=F_CAP, anchor="w")

    wrapped = []

    def wrapping(label, inset=0):
        label.config(wraplength=620 - inset)
        wrapped.append((label, inset))

    # ------------------------------------------------------------ state
    state = {"zip": None, "res": None, "busy": False, "token": 0, "debounce": None}
    q = queue.Queue()
    game = tk.StringVar(value=find_game())

    # ------------------------------------------------------------ layout
    page = tk.Frame(root, bg=P["bg"])
    page.pack(fill="both", expand=True, padx=30, pady=26)
    page.bind("<Configure>", lambda e: [l.config(wraplength=max(e.width - i - 8, 120))
                                        for l, i in wrapped])
    # footer first, so it always keeps its place at the bottom
    tk.Label(page, text="Backups of every changed file are kept next to it with a .bak ending.",
             bg=P["bg"], fg=P["dis_text"], font=F_SMALL, anchor="w").pack(
        side="bottom", anchor="w", pady=(10, 0))

    head = tk.Frame(page, bg=P["bg"])
    head.pack(fill="x")
    bar = tk.Canvas(head, width=38, height=5, bg=P["bg"], highlightthickness=0)
    bar.create_rectangle(0, 0, 38, 5, fill=P["accent"], outline=P["accent"])
    bar.pack(anchor="w")
    tk.Label(head, text=APP_NAME, bg=P["bg"], fg=P["text"],
             font=F_TITLE, anchor="w").pack(anchor="w", pady=(10, 0))
    sub = tk.Label(head, text="Installs and uninstalls the cutscene audio mods for Attack on Titan 3. "
                              "This is not a general mod manager.",
                   bg=P["bg"], fg=P["muted"], font=F_BODY, anchor="w", justify="left")
    sub.pack(anchor="w", fill="x", pady=(4, 0))
    wrapping(sub)

    # --- game card
    gcard, ginner = make_card(page)
    gcard.pack(fill="x", pady=(22, 0))
    caption(ginner, "1   GAME FOLDER").pack(anchor="w")
    grow = tk.Frame(ginner, bg=P["card"])
    grow.pack(fill="x", pady=(8, 0))
    gwrap = tk.Frame(grow, bg=P["field"], highlightthickness=1,
                     highlightbackground=P["border"], highlightcolor=P["accent"])
    gwrap.pack(side="left", fill="x", expand=True, padx=(0, 10))
    gentry = tk.Entry(gwrap, textvariable=game, bg=P["field"], fg=P["text"], relief="flat",
                      insertbackground=P["text"], font=F_BODY, highlightthickness=0, bd=0)
    gentry.pack(fill="x", padx=12, pady=10)
    gentry.bind("<FocusIn>", lambda e: gwrap.config(highlightbackground=P["accent"]))
    gentry.bind("<FocusOut>", lambda e: gwrap.config(highlightbackground=P["border"]))
    btn_browse = RoundButton(grow, "Browse", lambda: pick_game(), "ghost", 100, 38)
    btn_browse.pack(side="left")
    gstatus = tk.Label(ginner, text="", bg=P["card"], font=F_SMALL, anchor="w")
    gstatus.pack(anchor="w", pady=(8, 0))

    # --- mod card
    mcard, minner = make_card(page)
    mcard.pack(fill="x", pady=(14, 0))
    caption(minner, "2   MOD FILE").pack(anchor="w")
    mrow = tk.Frame(minner, bg=P["card"])
    mrow.pack(fill="x", pady=(8, 0))
    btn_choose = RoundButton(mrow, "Choose mod .zip…", lambda: pick_zip(), "ghost", 170, 38)
    btn_choose.pack(side="left")
    zname = tk.Label(mrow, text="No file chosen", bg=P["card"], fg=P["muted"], font=F_SMALL,
                     anchor="w")
    zname.pack(side="left", padx=14)

    mdetails = tk.Frame(minner, bg=P["card"])
    mtitle = tk.Label(mdetails, text="", bg=P["card"], fg=P["text"], font=F_H, anchor="w")
    mauthor = tk.Label(mdetails, text="", bg=P["card"], fg=P["muted"], font=F_SMALL, anchor="w")
    mstatus = tk.Label(mdetails, text="", bg=P["card"], font=(ui, 10, "bold"), anchor="w",
                       justify="left")
    mlist = tk.Label(mdetails, text="", bg=P["card"], fg=P["muted"], font=F_SMALL, anchor="w",
                     justify="left")
    for w in (mtitle, mauthor, mstatus, mlist):
        w.pack(anchor="w", fill="x")
    mauthor.pack_configure(pady=(0, 8))
    mlist.pack_configure(pady=(6, 0))
    wrapping(mstatus, 44)
    wrapping(mlist, 44)

    # --- actions
    arow = tk.Frame(page, bg=P["bg"])
    arow.pack(fill="x", pady=(18, 0))
    btn_install = RoundButton(arow, "Install", lambda: on_install(), "primary", 190, 48)
    btn_install.pack(side="left")
    btn_uninstall = RoundButton(arow, "Uninstall", lambda: on_uninstall(), "ghost", 140, 48)
    btn_uninstall.pack(side="left", padx=(12, 0))

    progress_host = tk.Frame(page, bg=P["bg"], height=4)
    progress_host.pack(fill="x", pady=(16, 0))
    progress_host.pack_propagate(False)
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure("Aot.Horizontal.TProgressbar", troughcolor=P["card"], background=P["accent"],
                    bordercolor=P["card"], lightcolor=P["accent"], darkcolor=P["accent"],
                    thickness=4)
    pbar = ttk.Progressbar(progress_host, mode="indeterminate",
                           style="Aot.Horizontal.TProgressbar")

    result = tk.Label(page, text="", bg=P["bg"], font=(ui, 10, "bold"), anchor="w",
                      justify="left")
    result.pack(anchor="w", fill="x", pady=(10, 0))
    wrapping(result)

    # --- details (log)
    show_log = {"on": False}
    toggle = tk.Label(page, text="▸  Details", bg=P["bg"], fg=P["muted"], font=F_SMALL,
                      cursor="hand2", anchor="w")
    toggle.pack(anchor="w", pady=(10, 0))
    logbox = tk.Text(page, height=6, bg=P["field"], fg="#aab0c0", relief="flat", font=F_MONO,
                     highlightthickness=1, highlightbackground=P["border"], wrap="word",
                     state="disabled", padx=10, pady=8)

    def set_log_visible(on):
        show_log["on"] = on
        toggle.config(text=("▾  Details" if on else "▸  Details"))
        if on:
            logbox.pack(fill="x", pady=(6, 0))
        else:
            logbox.pack_forget()
        fit()
    toggle.bind("<Button-1>", lambda e: set_log_visible(not show_log["on"]))

    def fit():
        """Grow the window when the content needs more room (never shrink it)."""
        root.update_idletasks()
        need = root.winfo_reqheight()
        if need > root.winfo_height():
            root.geometry(f"{root.winfo_width()}x{need}")

    # ------------------------------------------------------------ behaviour
    def log(msg):
        logbox.config(state="normal")
        logbox.insert("end", msg + "\n")
        logbox.see("end")
        logbox.config(state="disabled")

    def set_result(text, color):
        result.config(text=text, fg=color)

    def refresh_game_status():
        g = game.get().strip()
        if not g:
            gstatus.config(text="Select your Attack on Titan 3 folder", fg=P["muted"])
        elif check_game_folder(g):
            gstatus.config(text="✓  Game found", fg=P["ok"])
        else:
            gstatus.config(text="✗  AOT3.exe was not found in this folder", fg=P["bad"])

    def refresh_buttons():
        res = state["res"]
        ready = bool(res and res["meta"] is not None and not res["errors"])
        can_uninstall = bool(res and res["meta"] is not None and check_game_folder(game.get()))
        free = not state["busy"]
        btn_install.configure_state(enabled=ready and free)
        btn_uninstall.configure_state(enabled=can_uninstall and free)
        btn_browse.configure_state(enabled=free)
        btn_choose.configure_state(enabled=free)

    def show_result():
        res = state["res"]
        if res is None:
            mdetails.pack_forget()
            return
        mdetails.pack(fill="x", pady=(14, 0))
        mtitle.config(text=(res["title"] if res["meta"] is not None else ""))
        mauthor.config(text=(f"by {res['author']}" if res["author"] else ""))
        if res["meta"] is None:
            mstatus.config(text="✗  " + res["errors"][0], fg=P["bad"])
            mlist.config(text="")
        elif res["errors"]:
            mstatus.config(text="✗  This mod cannot be installed on your game files:\n"
                                + "\n".join("•  " + e for e in res["errors"]), fg=P["bad"])
            mlist.config(text="")
        else:
            mstatus.config(text="✓  Compatible with your game files", fg=P["ok"])
            mlist.config(text="What it changes:\n" + "\n".join("•  " + c for c in res["changes"]))
        refresh_buttons()
        fit()

    def start_inspect():
        if not state["zip"]:
            return
        state["token"] += 1
        token = state["token"]
        zp, g = state["zip"], game.get()
        mstatus.config(text="Checking your game files…", fg=P["muted"])
        mlist.config(text="")
        mdetails.pack(fill="x", pady=(14, 0))

        def work():
            q.put(("inspect", token, inspect_mod(g, zp)))
        threading.Thread(target=work, daemon=True).start()

    def load_zip(path):
        state["zip"] = path
        state["res"] = None
        zname.config(text=Path(path).name, fg=P["text"])
        set_result("", P["muted"])
        refresh_buttons()
        start_inspect()

    def pick_zip():
        p = filedialog.askopenfilename(title="Choose the audio mod .zip",
                                       filetypes=[("Mod zip", "*.zip")])
        if p:
            load_zip(p)

    def pick_game():
        d = filedialog.askdirectory(title="AOT3 folder")
        if d:
            game.set(d)

    def on_game_changed(*_):
        refresh_game_status()
        if state["zip"]:
            if state["debounce"]:
                root.after_cancel(state["debounce"])
            state["debounce"] = root.after(350, start_inspect)
        refresh_buttons()
    game.trace_add("write", on_game_changed)

    def set_busy(on):
        state["busy"] = on
        if on:
            pbar.place(relx=0, rely=0, relwidth=1, relheight=1)
            pbar.start(12)
        else:
            pbar.stop()
            pbar.place_forget()
        refresh_buttons()

    def run_task(fn):
        set_busy(True)
        set_result("Working… this can take a little while with big files.", P["muted"])
        set_log_visible(True)

        def work():
            try:
                ok, msg = fn()
            except Exception as e:
                ok, msg = False, f"Error: {e}"
            q.put(("done", ok, msg))
        threading.Thread(target=work, daemon=True).start()

    def on_install():
        res = state["res"]
        if not res or res["errors"]:
            return
        if not messagebox.askyesno(
                "Install", f"Install “{res['title']}”?\n\nMake sure Attack on Titan 3 is closed. "
                           "Backups (.bak) are made first."):
            return
        zp, g = state["zip"], game.get()
        run_task(lambda: do_install(g, zp, lambda m: q.put(("log", m)), lambda t: True))

    def on_uninstall():
        res = state["res"]
        if not res or res["meta"] is None:
            return
        if not messagebox.askyesno(
                "Uninstall", f"Uninstall “{res['title']}” and put the original files back?\n\n"
                             "Make sure Attack on Titan 3 is closed."):
            return
        zp, g = state["zip"], game.get()
        run_task(lambda: do_uninstall(g, zp, lambda m: q.put(("log", m))))

    def poll():
        try:
            while True:
                item = q.get_nowait()
                if item[0] == "log":
                    log(item[1])
                elif item[0] == "inspect":
                    if item[1] == state["token"]:
                        state["res"] = item[2]
                        show_result()
                elif item[0] == "done":
                    _, ok, msg = item
                    set_busy(False)
                    first = msg.splitlines()[0] if msg else ""
                    set_result(("✓  " if ok else "✗  ") + (first if ok else msg),
                               P["ok"] if ok else P["bad"])
                    log(msg)
                    if state["zip"]:
                        start_inspect()
        except queue.Empty:
            pass
        root.after(80, poll)

    refresh_game_status()
    refresh_buttons()
    log("Ready.")
    root.after(80, poll)
    if first_zip:
        load_zip(first_zip)

    return {"load_zip": load_zip, "game": game, "state": state, "set_log_visible": set_log_visible,
            "q": q, "set_busy": set_busy, "do_install": on_install}


def run_gui(first_zip=None):
    try:  # crisp text on high-DPI Windows screens
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    import tkinter as tk
    root = tk.Tk()
    build_app(root, first_zip)
    root.mainloop()


if __name__ == "__main__":
    arg = sys.argv[1] if len(sys.argv) > 1 and Path(sys.argv[1]).is_file() else None
    run_gui(arg)
