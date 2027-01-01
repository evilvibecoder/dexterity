"""Looks for a newer Dexterity on GitHub and installs it when the player says so.

Checking is one plain GET that says nothing about the player. Installing takes four steps:
  1. this app downloads the release zip into dexterity_update/ next to itself and checks its SHA-256,
  2. it unpacks it twice: "ready" (goes live) and "run" (only there to do the swap),
  3. it starts run/Dexterity.exe --finish-update <pid> and closes,
  4. that copy waits until the app is gone, renames the old program files into backup/ and the
     "ready" ones into their place, and starts the new version. If a step fails, or the new version
     crashes before its window is up, everything is renamed back and the old version starts again.
Only program files are touched: Dexterity.exe, Dexterity.pkg, _internal and the texts from the zip.

All of Updater's methods are for the window's thread; the slow work runs in threads of its own.
"""
import ctypes
import filecmp
import hashlib
import json
import os
import re
import shutil
import ssl
import stat
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from urllib.parse import urlsplit

REPO = "evilvibecoder/dexterity"
DOWNLOADS = f"https://github.com/{REPO}/releases/download/"
API = f"https://api.github.com/repos/{REPO}/releases/latest"
HOSTS = {"api.github.com", "github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com"}
AGENT = "app-update-check"
FOLDER = "dexterity_update"
FINISH = "--finish-update"
EXE, PKG, LIB = "Dexterity.exe", "Dexterity.pkg", "_internal"
NEEDED = (EXE, PKG, f"{LIB}/autofisch/updater.pyc", f"{LIB}/python3*.dll")     # no updater = it couldn't do the swap
EVERY = 6 * 3600                # seconds between checks
RETRY = 3600                    # after a check that got no answer
MAX_ZIP, MAX_UNPACKED, MAX_FILES = 200 << 20, 600 << 20, 6000
CLOSE_WAIT, HELLO_WAIT, UP_WAIT, LOCK_WAIT = 60, 45, 600, 15
POPUP_WAIT = 2                  # seconds a message box may stand there before it counts as a crash

BACKUP_NOTE = """These are the program files of the Dexterity version you had before the last update.
Dexterity doesn't start any more? Close it, then move everything in this folder except this text
back into the main Dexterity folder and let it replace the files there. Your settings are not in here,
they never left the main folder. You may delete this folder when the new version works.
"""


class UpdateError(Exception):
    """Its text is short and meant for the player."""


# ---- versions and the answer from GitHub -------------------------------------------------------
def version_key(text):
    """'1.3.10' -> comparable; a beta sorts just below its final version. None = not a version."""
    m = re.fullmatch(r"v?(\d{1,6}(?:\.\d{1,6}){1,3})(.*)", str(text).strip(), re.I | re.S)
    if not m:
        return None
    n = [int(p) for p in m[1].split(".")]
    return tuple(n + [0] * (4 - len(n))), not m[2]


def newer(latest, current):
    a, b = version_key(latest), version_key(current)
    return bool(a and b and a[1] and a > b)          # only final versions are ever offered


def short_notes(text, lines=8, chars=500):
    text = re.sub(r"<!--.*?-->|<[^>\n]*>|!\[[^\]]*\]\([^)]*\)|```.*?```", "", str(text or ""), flags=re.S)
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    out = []
    for ln in text.splitlines():
        ln = re.sub(r"^\s*(#+|>|[-*_]{3,}\s*$)\s*", "", ln)
        ln = re.sub(r"^\s*[-*+]\s+", "\u2022 ", ln)
        ln = re.sub(r"\*\*|__|`", "", ln).strip()
        if ln:
            out.append(ln)
    full = "\n".join(out)
    cut = "\n".join(out[:lines])
    if len(cut) > chars:
        cut = cut[:chars].rsplit(" ", 1)[0]
    return cut if cut == full else cut + " \u2026"


def read_release(data):
    """The parts we use of GitHub's answer; None if it is not a normal release with one zip."""
    if not isinstance(data, dict) or data.get("draft") is not False or data.get("prerelease") is not False:
        return None
    tag = str(data.get("tag_name") or "")
    key = version_key(tag)
    assets = data.get("assets")
    zips = [a for a in assets if isinstance(a, dict) and str(a.get("name", "")).lower().endswith(".zip")
            and a.get("state", "uploaded") == "uploaded"] if isinstance(assets, list) else []
    if not key or not key[1] or len(zips) != 1 or re.search(r"beta|alpha|test", str(zips[0]["name"]), re.I):
        return None
    a = zips[0]
    return {"version": tag.lstrip("vV"), "notes": short_notes(data.get("body")), "url": str(a.get("browser_download_url") or ""),
            "size": a.get("size"), "digest": str(a.get("digest") or "")}


# ---- network -----------------------------------------------------------------------------------
def allowed(url):
    try:
        u = urlsplit(url)
        return u.scheme == "https" and u.hostname in HOSTS and u.port in (None, 443) and not u.username
    except ValueError:
        return False


class _Redirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not allowed(newurl):
            raise UpdateError("The download was sent to an unknown address, so it was stopped.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(url, timeout, accept):
    if not allowed(url):
        raise UpdateError("The download address isn't GitHub's, so it was stopped.")
    op = urllib.request.build_opener(_Redirects, urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    op.addheaders = []
    return op.open(urllib.request.Request(url, headers={"User-Agent": AGENT, "Accept": accept}), timeout=timeout)


def fetch_release():
    with _open(API, 8, "application/vnd.github+json") as r:
        raw = r.read((2 << 20) + 1)
    if len(raw) > 2 << 20:
        raise ValueError("answer too long")
    return read_release(json.loads(raw))


def download(rel, dest, progress=lambda n: None):
    size = rel["size"]
    m = re.fullmatch(r"sha256:([0-9a-f]{64})", rel["digest"].lower())
    if not m:
        raise UpdateError("GitHub gave no checksum for this version, so it wasn't installed.")
    if type(size) is not int or not 0 < size <= MAX_ZIP:
        raise UpdateError("The download has an unexpected size, so it was stopped.")
    if not rel["url"].startswith(DOWNLOADS):
        raise UpdateError("The download address isn't Dexterity's, so it was stopped.")
    sha, got = hashlib.sha256(), 0
    try:
        with _open(rel["url"], 20, "application/octet-stream") as r:
            with open(dest, "wb") as f:
                while part := r.read(1 << 16):
                    got += len(part)
                    if got > size:
                        raise UpdateError("The download is larger than it should be, so it was stopped.")
                    f.write(part)
                    sha.update(part)
                    progress(got * 100 // size)
    except (UpdateError, PermissionError):
        raise
    except Exception as e:
        if _disk_full(e):
            raise
        raise UpdateError("The download didn't work. Check your internet and try again.") from e
    if got != size:
        raise UpdateError("The download was cut off. Try again.")
    if sha.hexdigest() != m[1]:
        raise UpdateError("The download doesn't match GitHub's checksum, so it wasn't installed.")


# ---- the zip -----------------------------------------------------------------------------------
_DEVICE = re.compile(r"(con|prn|aux|nul|conin\$|conout\$|com[0-9\u00b9\u00b2\u00b3]|lpt[0-9\u00b9\u00b2\u00b3])(\..*)?", re.I)


def check_zip(z):
    """[(ZipInfo, path inside the app folder)] of a sound release zip, otherwise UpdateError."""
    bad = UpdateError("The new version's zip isn't as expected, so it wasn't installed.")
    infos = z.infolist()
    if not infos or len(infos) > MAX_FILES or sum(i.file_size for i in infos) > MAX_UNPACKED:
        raise bad
    paths = []
    for i in infos:
        name, kind = i.orig_filename, stat.S_IFMT(i.external_attr >> 16)
        parts = name.removesuffix("/").split("/")
        if (re.search(r'[\\:*?"<>|\x00-\x1f]', name) or i.flag_bits & 1
                or i.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                or kind not in (0, stat.S_IFDIR if i.is_dir() else stat.S_IFREG)
                or i.external_attr & 0x400                                       # a Windows link
                or any(not p or p[-1] in ". " or _DEVICE.fullmatch(p) for p in parts)):
            raise bad
        paths.append(parts)
    if len({p[0] for p in paths}) == 1 and paths[0][0] != LIB:                    # all in Dexterity_vX/
        paths = [p[1:] for p in paths]
    files, seen = [], set()
    for i, p in zip(infos, paths):
        if i.is_dir():
            continue
        # next to _internal only the starter, its pkg and texts: never a file of the player's
        if not p or (p[0] != LIB if len(p) > 1 else p[0] not in (EXE, PKG) and not p[0].lower().endswith((".txt", ".md"))):
            raise bad
        rel = "/".join(p)
        if rel.lower() in seen:
            raise bad
        seen.add(rel.lower())
        files.append((i, rel))
    if not all(any(Path(r).match(n) and r.count("/") == n.count("/") for _, r in files) for n in NEEDED):
        raise bad
    return files


def unpack(z, files, dest):
    dest.mkdir()
    for i, rel in files:
        p = dest / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        left = i.file_size
        with z.open(i) as src, open(p, "xb") as out:                              # the zip's CRC is checked too
            while part := src.read(1 << 20):
                left -= len(part)
                if left < 0:
                    break
                out.write(part)
        if left:
            raise zipfile.BadZipFile("wrong size")


# ---- files -------------------------------------------------------------------------------------
def _disk_full(e):
    return isinstance(e, OSError) and (e.errno == 28 or getattr(e, "winerror", None) in (39, 112))


def _why(e):
    """A short text for the player about any error."""
    if isinstance(e, UpdateError):
        return str(e)
    if _disk_full(e):
        return "Your disk is full. Free some space and try again."
    if isinstance(e, PermissionError):
        return "A Dexterity file is in use or its folder is read-only. Close other Dexterity windows and try again."
    if isinstance(e, zipfile.BadZipFile):
        return "The new version's zip is damaged, so it wasn't installed."
    return f"The update didn't work ({type(e).__name__})."


def _read(path):
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, path)


def _remove(path):
    if path.is_dir():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def _lock(path):
    """An open file: Windows won't delete it before we close it or end. Raises if another has it."""
    path.unlink(missing_ok=True)
    return open(path, "x")


def _move(a, b, wait):
    """Rename; a virus scanner may hold new files for a moment, so keep trying a little."""
    end = time.monotonic() + wait
    while True:
        try:
            return os.rename(a, b)
        except PermissionError:
            if time.monotonic() > end:
                raise
            time.sleep(.25)


# ---- the swap (runs in the copy in dexterity_update/run, after the app has closed) ----------------
class Swap:
    def __init__(self, app, ready, backup):
        self.app, self.ready, self.backup = app, ready, backup
        self.done = []                                          # (from, to) of every rename

    def _step(self, a, b):
        _move(a, b, LOCK_WAIT)
        self.done.append((a, b))

    def go(self):
        _remove(self.backup)
        self.backup.mkdir()
        (self.backup / "READ ME.txt").write_text(BACKUP_NOTE, encoding="utf-8")
        first = {LIB: 0, PKG: 1, EXE: 3}                        # _internal is the one that can be in use
        for n in sorted(os.listdir(self.ready), key=lambda n: (first.get(n, 2), n)):
            old, new = self.app / n, self.ready / n
            if old.is_file() and new.is_file() and filecmp.cmp(old, new, shallow=False):
                continue                                        # as a rule the starter: leave it alone
            if old.exists():
                self._step(old, self.backup / n)
            self._step(new, old)

    def undo(self):
        while self.done:
            a, b = self.done[-1]
            _move(b, a, LOCK_WAIT)
            self.done.pop()


def _whole(folder, files):
    return all((folder / r).is_file() and (folder / r).stat().st_size == n for r, n in files.items())


def _start(folder, *args):
    """Start folder/Dexterity.exe as a program of its own, not as a part of this one."""
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("_PYI", "_MEI", "TCL_LIB", "TK_LIB"))}
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    if getattr(sys, "frozen", False):
        ctypes.WinDLL("kernel32").SetDllDirectoryW(None)        # or it would look for DLLs in our folder
    return subprocess.Popen([str(folder / EXE), *args], cwd=folder, env=env)


def _stop(proc):
    try:
        proc.kill()
        proc.wait(5)
    except (OSError, subprocess.TimeoutExpired):
        pass


def _process(pid):
    k = ctypes.WinDLL("kernel32")
    k.OpenProcess.restype = ctypes.c_void_p
    k.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
    h = k.OpenProcess(0x100000, False, pid)                     # only the right to wait for it
    return lambda secs: not h or k.WaitForSingleObject(h, int(secs * 1000)) == 0


def finish(args, run=None):
    """What Dexterity.exe --finish-update <pid> does. No window; the next start shows how it went."""
    run = Path(run or os.path.dirname(sys.executable))
    upd, app = run.parent, run.parent.parent
    if run.name != "run" or upd.name != FOLDER or len(args) != 1 or not args[0].isdecimal():
        return 2
    gone = _process(int(args[0]))
    lock = _lock(upd / "helper.lock")
    job = _read(upd / "job.json")
    (upd / "hello").write_text("")                              # the app may close now
    if not gone(CLOSE_WAIT):
        return 1                                                # still open: leave everything as it is
    swap, ok, text = Swap(app, upd / "ready", upd / "backup"), False, ""
    try:
        if not job.get("files") or not _whole(upd / "ready", job["files"]):
            raise UpdateError("Files of the new version are missing. An antivirus may have removed them.")
        (upd / "up").unlink(missing_ok=True)
        swap.go()
        if not _whole(app, job["files"]):
            raise UpdateError("Files of the new version are missing. An antivirus may have removed them.")
        _write(upd / "result.json", {"ok": True, "version": job.get("version", ""), "text": f"Updated to {job.get('version', '')}."})
        ok = _comes_up(_start(app), upd / "up")
        text = "The new version didn't start."
    except Exception as e:
        text = _why(e)
    if not ok:
        try:
            swap.undo()
            text += " You still have the old version."
        except Exception:
            text += f" Some old files are still in {upd / 'backup'}: move them back into the Dexterity folder."
        try:
            _write(upd / "result.json", {"ok": False, "version": job.get("version", ""), "text": text})
        except OSError:
            pass
        try:
            _start(app)
        except OSError:
            pass
    lock.close()
    return 0 if ok else 1


def _comes_up(proc, sign):
    """False only if the new version ended with an error before its window was up."""
    end, popup = time.monotonic() + UP_WAIT, None
    while time.monotonic() < end:
        if sign.exists():
            return True
        if proc.poll() is not None:
            return proc.returncode == 0 or sign.exists()
        if not _popup(proc.pid):
            popup = None
        elif popup is None:
            popup = time.monotonic()
        elif time.monotonic() - popup > POPUP_WAIT:             # "Unhandled exception": it waits for a click
            _stop(proc)
            return False
        time.sleep(.2)
    return True


def _popup(pid):
    """That program shows a Windows message box. Dexterity has none before its window is up."""
    try:
        u, seen = ctypes.WinDLL("user32"), []
        kind = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)
        u.EnumWindows.argtypes = (kind, ctypes.c_void_p)
        u.IsWindowVisible.argtypes = (ctypes.c_void_p,)
        u.GetWindowThreadProcessId.argtypes = (ctypes.c_void_p, ctypes.c_void_p)
        u.GetClassNameW.argtypes = (ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int)

        def look(h, _):
            owner, name = ctypes.c_uint32(), ctypes.create_unicode_buffer(32)
            u.GetWindowThreadProcessId(h, ctypes.byref(owner))
            if owner.value == pid and u.IsWindowVisible(h) and u.GetClassNameW(h, name, 32) and name.value == "#32770":
                seen.append(h)
            return 1
        u.EnumWindows(kind(look), None)
        return bool(seen)
    except Exception:
        return False


# ---- what the window uses ------------------------------------------------------------------------
class Updater:
    """state: idle | checking | latest | new | downloading | unpacking | ready | restarting | error
    text is a line to show, version / notes describe the new version, percent is the download."""

    def __init__(self, app_dir, version, auto=lambda: False, busy=lambda: False, frozen=None):
        self.app, self.current, self.auto, self.busy = Path(app_dir), version, auto, busy
        self.frozen = bool(getattr(sys, "frozen", False)) if frozen is None else frozen
        self.upd = self.app / FOLDER
        self.state, self.text, self.version, self.notes, self.percent = "idle", "", "", "", 0
        self._rel = self._proc = self._lock = None
        self._auto_done = self._confirmed = self._go = False
        self._mem = _read(self.upd / "state.json")
        self._next = time.time() + 4
        self.result = _read(self.upd / "result.json")           # how the last update went
        if self.result.get("ok") is True and self.result.get("version"):
            self._mem["installed"] = self.result["version"]
        elif self.result.get("version"):
            self._mem["failed"] = self.result["version"]
        if self.result:
            self.text = str(self.result.get("text", ""))
        last = self._mem.get("checked", 0)
        if isinstance(last, (int, float)) and 0 <= time.time() - last < EVERY:
            self._next = last + EVERY
            self._offer(self._mem.get("version"), self._mem.get("notes"))

    def _set(self, state, text="", percent=0):
        self.text, self.percent, self.state = text, percent, state

    def _offer(self, version, notes):
        # "installed": a release whose own VERSION wasn't raised must not be offered for ever
        if not newer(version, self.current) or version == self._mem.get("installed"):
            return False
        self.version, self.notes = version, str(notes or "")
        self._set("new", f"Version {version} is out.")
        return True

    def _save(self):
        try:
            self.upd.mkdir(exist_ok=True)
            _write(self.upd / "state.json", self._mem)
        except OSError:
            pass                                                # a read-only folder: ask again next time

    def up_to_date(self):
        """GitHub answered in the last day and had nothing newer."""
        at, v = self._mem.get("checked", 0), self._mem.get("version")
        return bool(isinstance(at, (int, float)) and 0 <= time.time() - at < 24 * 3600 and version_key(v) and not newer(v, self.current))

    # -- called from the window's tick
    def poll(self):
        """Call it a few times a second. True = close Dexterity now, the new version takes over."""
        if not self._confirmed:
            self._confirmed = True
            if self.frozen and self.upd.is_dir():
                self._begin()
        if self.state == "restarting" and self._proc is not None:
            if self._proc.poll() is not None:
                self._drop("The new version couldn't get ready. Try again.")
            elif self.busy():
                self._drop("")
            else:
                return True
        elif self.state in ("idle", "latest") and time.time() >= self._next:
            self.check(manual=False)
        elif self.state == "ready" and self._go:
            self._go = False                                    # the click on Update covers the restart, unless
            if not self.busy():                                 # the macro was started since: then restart() is a button
                self.restart()
        elif self.auto() and self.frozen and not self.busy() and self.version != self._mem.get("failed"):
            if self.state == "ready":
                self.restart()
            elif self.state == "new" and not self._auto_done:
                self._auto_done = True
                self.install()
        return False

    def _begin(self):
        """First tick, so the window is up: tell the waiting helper, then tidy up behind it."""
        try:
            (self.upd / "up").write_text("")
        except OSError:
            return
        if self.result:
            self._save()
        threading.Thread(target=self._tidy, daemon=True).start()

    def _tidy(self):
        for _ in range(20):
            if self._lock is not None:
                return
            try:
                for n in ("helper.lock", "app.lock", "result.json", "up", "hello", "job.json", "download.zip", "ready", "run"):
                    _remove(self.upd / n)                       # a lock in use stops it here; backup stays
                return
            except OSError:
                time.sleep(3)

    def _drop(self, why):
        _stop(self._proc)                                       # our own waiting copy; it has changed nothing yet
        self._proc = None
        self._set("error" if why else "ready", why or f"Version {self.version} is ready.")

    # -- buttons
    def check(self, manual=True):
        if self.state in ("checking", "downloading", "unpacking", "ready", "restarting"):
            return
        self._next = time.time() + RETRY
        if manual:
            self._set("checking", "Looking for a new version...")
        threading.Thread(target=self._check, args=(manual,), daemon=True).start()

    def _check(self, manual):
        try:
            rel = fetch_release()
        except Exception as e:
            if isinstance(e, urllib.error.HTTPError):           # too many questions, or no release yet
                self._mem["checked"] = time.time()
                self._next = time.time() + EVERY
                self._save()
            if manual:
                self._set("error", "GitHub didn't answer. Try again later.")
            return
        self._asked(rel)
        if not (rel and self._offer(rel["version"], rel["notes"])) and manual:
            self._set("latest", "You have the newest version.")

    def _asked(self, rel):
        self._rel = rel
        now = time.time()
        self._mem.update(checked=now, version=rel["version"] if rel else "", notes=rel["notes"] if rel else "")
        self._next = now + EVERY
        self._save()

    def install(self):
        """The Update button: download, unpack, then poll() restarts. If the macro was started
        meanwhile it stays "ready" and the button should call restart()."""
        if self.state not in ("new", "error") or not self.version:
            return
        if not self.frozen:
            return self._set("error", "This copy runs from its source code. Get the new version from GitHub.")
        if self.busy():
            return self._set("new", "Stop the macro first, then update.")
        self._go = True
        self._set("downloading", "Downloading 0%")
        threading.Thread(target=self._install, daemon=True).start()

    def _install(self):
        try:
            self._get()
        except Exception as e:
            for n in ("download.zip", "ready", "run"):
                try:
                    _remove(self.upd / n)
                except OSError:
                    pass
            if self._lock:
                self._lock.close()
                self._lock = None
            self._set("error", _why(e))

    def _get(self):
        try:
            self.upd.mkdir(exist_ok=True)
            probe = self.app / "dexterity_write_test.tmp"
            probe.write_text("")
            probe.unlink()
        except OSError as e:
            if _disk_full(e):
                raise
            raise UpdateError("Dexterity can't write to its folder. Move it to your Desktop or Documents and try again.") from e
        try:
            if self._lock is None:
                (self.upd / "helper.lock").unlink(missing_ok=True)
                self._lock = _lock(self.upd / "app.lock")
        except OSError as e:
            raise UpdateError("Another Dexterity window is updating right now.") from e
        for n in ("job.json", "hello", "up", "download.zip", "ready", "run"):
            _remove(self.upd / n)
        rel = self._rel
        if rel is None:                                         # the offer came from the last check's notes
            try:
                rel = fetch_release()
            except Exception as e:
                raise UpdateError("GitHub didn't answer. Try again later.") from e
        self._rel = None                                        # a retry asks again
        if not rel or not newer(rel["version"], self.current):
            raise UpdateError("This version isn't on GitHub any more.")
        self.version, self.notes = rel["version"], rel["notes"]
        size = rel["size"] if type(rel["size"]) is int else 0
        self._room(size * 7)                                    # the zip and two unpacked copies
        path = self.upd / "download.zip"
        download(rel, path, lambda n: self._set("downloading", f"Downloading {n}%", n))
        self._set("unpacking", "Unpacking...", 100)
        with zipfile.ZipFile(path) as z:
            files = check_zip(z)
            if os.name == "nt" and len(str(self.upd / "backup")) + 1 + max(len(r) for _, r in files) > 255:
                raise UpdateError("Dexterity's folder path is too long. Move it to a shorter place and try again.")
            self._room(2 * sum(i.file_size for i, _ in files))
            unpack(z, files, self.upd / "ready")
            unpack(z, files, self.upd / "run")
        path.unlink()
        _write(self.upd / "job.json", {"version": self.version, "files": {r: i.file_size for i, r in files}})
        self._set("ready", f"Version {self.version} is ready.", 100)

    def _room(self, need):
        if shutil.disk_usage(self.app).free < need + (50 << 20):
            raise UpdateError(f"Not enough free disk space. The update needs about {(need >> 20) + 50} MB.")

    def restart(self):
        """From "ready": start the copy that swaps the files. poll() says when to close."""
        if self.state != "ready":
            return
        if self.busy():
            return self._set("ready", "Stop the macro first, then update.")
        self._proc = None
        self._set("restarting", "Restarting...")
        threading.Thread(target=self._restart, daemon=True).start()

    def _restart(self):
        proc = None
        try:
            (self.upd / "hello").unlink(missing_ok=True)
            proc = _start(self.upd / "run", FINISH, str(os.getpid()))
            end = time.monotonic() + HELLO_WAIT
            while not (self.upd / "hello").exists():
                if proc.poll() is not None or time.monotonic() > end:
                    raise OSError("no sign of life")
                time.sleep(.1)
            self._proc = proc
        except Exception:
            if proc is not None:
                _stop(proc)
            self._set("error", "Windows or an antivirus stopped the update. You still have the old version.")
