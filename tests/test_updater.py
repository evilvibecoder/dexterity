"""The updater against a fake GitHub on 127.0.0.1 and small copies of a Dexterity folder.

Dexterity.exe is never started: _start is replaced, so this file itself, run by Python, plays the
helper copy and the restarted app. "full" uses the real 1.3.1 release folder and zip (read only).
"""
import contextlib
import errno
import hashlib
import http.server
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path
ROOT = Path(os.path.abspath(__file__)).parent.parent
sys.path.insert(0, str(ROOT))
from autofisch import updater as U

HERE = ROOT / "updater_test"
REL = ROOT.parent.parent
OLD_DIR, OLD_ZIP = REL / "run131f" / "Dexterity_v1.3.1", REL / "rel131f" / "Dexterity_v1.3.1.zip"
PLAYER = {"fischmacro_settings.json": '{"a": 1}', "fischmacro_ui.json": '{"theme": "Furry"}', "theme_images/me.png": "pic",
          "fisch_debug/v6/1.png": "dbg", "my picture.png": "own", "assets/own.png": "own2"}
REAL_ALLOWED, TESTS = U.allowed, {}


# ---- stand-ins for the two programs that would be started ----
def fake_start(folder, *args):
    kind = "helper" if args else "app"
    return subprocess.Popen([sys.executable, os.path.abspath(__file__), "--standin", kind, str(folder), *args], cwd=folder)


def standin(kind, folder, *args):
    folder = Path(folder)
    if kind == "helper":
        if (folder / "_internal/blocked").exists():
            return 5
        U._start, U.LOCK_WAIT = fake_start, 1
        assert args[0] == U.FINISH
        return U.finish(list(args[1:]), run=folder)
    ver = (folder / U.PKG).read_text()
    with open(folder / "started.txt", "a") as f:
        f.write(ver + "\n")
    if (folder / "_internal/crash").exists():
        return 1
    if (folder / "_internal/popup").exists():
        import ctypes
        ctypes.WinDLL("user32").MessageBoxW(None, "A test. It closes by itself.", "Unhandled exception in script", 0x10)
        return 1
    up = U.Updater(folder, ver, frozen=True)
    up.poll()
    time.sleep(1.5)                                             # the tidying thread
    return 0


def no_start(*a):
    raise AssertionError("tests must not start programs")


# ---- fake GitHub ----
class Hub(http.server.BaseHTTPRequestHandler):
    release, blob, mode, seen, code = {}, b"", "", [], 200

    def do_GET(self):
        Hub.seen.append((self.path, dict(self.headers)))
        if self.path == "/latest":
            body = json.dumps(Hub.release).encode()
            self.send_response(Hub.code)
        elif Hub.mode == "redirect":
            self.send_response(302)
            self.send_header("Location", "https://example.com/x.zip")
            return self.end_headers()
        else:
            body = Hub.blob
            self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body[:len(body) // 2] if Hub.mode == "cut" and self.path != "/latest" else body)

    def log_message(self, *a):
        pass


def make_zip(ver, extra=None, drop=(), top=None):
    top = f"Dexterity_v{ver}/" if top is None else top
    files = {U.EXE: "same starter", U.PKG: ver, "README.txt": f"readme {ver}", "_internal/python315.dll": f"dll {ver}",
             "_internal/autofisch/updater.pyc": "u", "_internal/only_new.txt": "n", **(extra or {})}
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED) as z:
        for n, d in files.items():
            if n not in drop:
                z.writestr(top + n, d)
    return b.getvalue()


def old_app(name):
    app = HERE / name
    shutil.rmtree(app, ignore_errors=True)
    for n, d in {U.EXE: "same starter", U.PKG: "1.3.1", "README.txt": "readme 1.3.1", "_internal/python315.dll": "dll 1.3.1",
                 "_internal/only_old.txt": "o", **PLAYER}.items():
        (app / n).parent.mkdir(parents=True, exist_ok=True)
        (app / n).write_text(d)
    return app


def tree(app):
    return {p.relative_to(app).as_posix(): p.read_bytes() for p in app.rglob("*")
            if p.is_file() and U.FOLDER not in p.parts and p.name != "started.txt"}


def publish(ver="1.3.2", blob=None, **kw):
    Hub.blob, Hub.mode, Hub.code, Hub.seen = make_zip(ver) if blob is None else blob, "", 200, []
    a = {"name": f"Dexterity_v{ver}.zip", "state": "uploaded", "size": len(Hub.blob), "browser_download_url": BASE + "/dl/x.zip",
         "digest": "sha256:" + hashlib.sha256(Hub.blob).hexdigest()}
    a.update(kw.pop("asset", {}))
    Hub.release = {"tag_name": f"v{ver}", "draft": False, "prerelease": False, "body": "## New\n- **Auto** [totem](http://x)",
                   "assets": [a], **kw}


def until(up, *states, secs=40, tick=False):
    end = time.time() + secs
    while up.state not in states:
        assert time.time() < end, (up.state, up.text)
        if tick:
            up.poll()
        time.sleep(.02)
    return up


def ready(app, **kw):
    up = U.Updater(app, "1.3.1", frozen=True, **kw)
    up.check()
    until(up, "new", "latest", "error")
    up.install()
    return until(up, "ready", "error")


@contextlib.contextmanager
def patched(**kw):
    old = {k: getattr(U, k) for k in kw}
    for k, v in kw.items():
        setattr(U, k, v)
    try:
        yield
    finally:
        for k, v in old.items():
            setattr(U, k, v)


def test(f):
    TESTS[f.__name__] = f
    return f


def eq(a, b, why=""):
    assert a == b, f"{why} {str(a)[:300]!r} != {str(b)[:300]!r}"


# ---- checking ----
@test
def versions():
    for a, b, want in (("1.3.10", "1.3.9", 1), ("v1.3.2", "1.3.1", 1), ("1.3.1", "1.3.1", 0), ("1.3.0", "1.3.1", 0), ("1.4", "1.3.9", 1),
                       ("1.3", "1.3.0", 0), ("1.3.2-beta", "1.3.1", 0), ("1.3.2b1", "1.3.1", 0), ("1.3.2", "1.3.2-beta", 1),
                       ("1.3.1", "1.3.2-beta", 0), ("hello", "1.3.1", 0), (None, "1.3.1", 0), ("1.3.1.1", "1.3.1", 1)):
        eq(U.newer(a, b), bool(want), (a, b))


@test
def betas_and_odd_answers():
    publish()
    good = Hub.release
    assert U.read_release(good)
    for change in ({"prerelease": True}, {"draft": True}, {"tag_name": "v1.3.2-beta"}, {"tag_name": "nightly"}, {"assets": []}, {"assets": None},
                   {"assets": good["assets"] * 2}, {"assets": [{**good["assets"][0], "name": "Dexterity_v1.3.2_beta.zip"}]}, {"prerelease": None}):
        eq(U.read_release({**good, **change}), None, change)
    eq(U.read_release([]), None)
    app = old_app("beta")
    publish("1.3.2-beta")
    up = U.Updater(app, "1.3.1", frozen=True)
    up.check()
    eq(until(up, "latest", "new", "error").state, "latest")


@test
def notes():
    eq(U.short_notes("# Hi\n<!-- x -->\n- **a** [b](http://c)\n![p](q)\n"), "Hi\n\u2022 a b")
    assert len(U.short_notes("word " * 500)) < 510 and U.short_notes("a\n" * 30).count("\n") == 7


@test
def addresses():
    for u, ok in (("https://github.com/a", 1), ("https://release-assets.githubusercontent.com/a", 1), ("http://github.com/a", 0),
                  ("https://github.com.evil.com/a", 0), ("https://github.com@evil.com/", 0), ("https://x@github.com/", 0),
                  ("https://github.com:444/", 0), ("file:///c:/x", 0), ("https://127.0.0.1/", 0)):
        eq(REAL_ALLOWED(u), bool(ok), u)


@test
def quiet_check():
    app = old_app("quiet")
    publish()
    up = U.Updater(app, "1.3.1", frozen=True)
    up.poll()
    eq((up.state, Hub.seen), ("idle", []), "not right at the start")
    up._next = 0
    until(up, "new", tick=True)
    eq((up.version, up.notes, len(Hub.seen)), ("1.3.2", "New\n\u2022 Auto totem", 1))
    h = {k.lower(): v for k, v in Hub.seen[0][1].items()}
    eq(set(h) - {"host", "connection", "accept", "accept-encoding", "user-agent"}, set())
    eq(h["user-agent"], U.AGENT)
    up = U.Updater(app, "1.3.1", frozen=True)                    # next start within the hours: no question, still offered
    up.poll()
    eq((up.state, up.version, len(Hub.seen)), ("new", "1.3.2", 1))
    assert up._next - time.time() > U.EVERY - 60


@test
def nothing_newer():
    for v in ("1.3.1", "1.3.0"):
        app = old_app("same")
        publish(v)
        up = U.Updater(app, "1.3.1", frozen=True)
        up.check()
        eq(until(up, "latest", "new", "error").text, "You have the newest version.")


@test
def offline_and_limited():
    app = old_app("offline")
    publish()
    for api, code in (("http://127.0.0.1:9/latest", 200), (U.API, 403), (U.API, 429), (U.API, 404)):
        Hub.code = code
        with patched(API=api):
            up = U.Updater(app, "1.3.1", frozen=True)
            up._next = 0
            up.poll()
            time.sleep(3 if code == 200 else .5)
            eq((up.state, up.text), ("idle", ""), "silent")
            up.check()
            eq(until(up, "error", secs=12).text, "GitHub didn't answer. Try again later.")
        shutil.rmtree(app / U.FOLDER, ignore_errors=True)


# ---- installing: everything that must be refused ----
def refused(name, text, app=None, **kw):
    app = app or old_app(name)
    before = tree(app)
    up = ready(app, **kw)
    eq(up.state, "error", up.text)
    assert text in up.text, up.text
    eq(tree(app), before)
    left = {p.name for p in (app / U.FOLDER).iterdir()} if (app / U.FOLDER).exists() else set()
    assert not left & {"ready", "run", "download.zip"}, left


@test
def bad_downloads():
    publish(asset={"digest": "sha256:" + "0" * 64}); refused("hash", "doesn't match")
    for d in (None, "", "md5:abc"):
        publish(asset={"digest": d}); refused("nohash", "no checksum")
    publish(); Hub.mode = "cut"; refused("cut", "cut off")
    publish(); Hub.release["assets"][0]["size"] -= 9; refused("longer", "larger")
    publish(asset={"size": U.MAX_ZIP + 1})
    refused("big", "unexpected size")
    publish(); Hub.mode = "redirect"; refused("redirect", "unknown address")
    publish(asset={"browser_download_url": "https://github.com/other/repo/releases/download/x.zip"}); refused("repo", "isn't Dexterity's")


@test
def bad_zips():
    T = "Dexterity_v1.3.2/"
    names = ["../evil.txt", T + "../../evil.txt", "/evil.txt", "C:/evil.txt", T + "_internal/..\\..\\evil.txt", T + "_internal/a:b", T + "_internal/NUL.txt",
             T + "_internal/dot./x", T + "_internal//x", T + "evil.exe", T + "fischmacro_ui.json", T + "theme_images/a.png", T + "_INTERNAL/PYTHON315.DLL"]
    for n in names:
        b = io.BytesIO(make_zip("1.3.2"))
        with zipfile.ZipFile(b, "a") as z:
            i = zipfile.ZipInfo("x")
            i.filename = i.orig_filename = n
            z.writestr(i, "evil")
        publish(blob=b.getvalue()); refused("zip", "isn't as expected")
    b = io.BytesIO(make_zip("1.3.2"))
    with zipfile.ZipFile(b, "a") as z:
        i = zipfile.ZipInfo(T + "_internal/link")
        i.create_system, i.external_attr = 3, (stat.S_IFLNK | 0o777) << 16
        z.writestr(i, "C:/Windows")
    publish(blob=b.getvalue()); refused("zip", "isn't as expected")
    for d in (U.EXE, U.PKG, "_internal/python315.dll", "_internal/autofisch/updater.pyc"):
        publish(blob=make_zip("1.3.2", drop=(d,))); refused("zip", "isn't as expected")
    with patched(MAX_UNPACKED=20):
        publish(); refused("zip", "isn't as expected")
    publish(blob=b"not a zip at all"); refused("zip", "damaged")
    raw = make_zip("1.3.2", {"_internal/big.txt": os.urandom(5000)})
    at = raw.index(b"_internal/big.txt") + 2000
    publish(blob=raw[:at] + bytes([raw[at] ^ 255]) + raw[at + 1:]); refused("zip", "damaged")
    assert not list(HERE.rglob("evil*"))


@test
def bad_places():
    publish()
    app = old_app("source")
    up = U.Updater(app, "1.3.1", frozen=False)
    up.check(); until(up, "new"); up.install()
    eq(up.state, "error"); assert "source code" in up.text
    real = Path.write_text

    def ro(self, *a, **k):
        if self.name == "dexterity_write_test.tmp":
            raise PermissionError(13, "no")
        return real(self, *a, **k)
    Path.write_text = ro
    try:
        refused("readonly", "can't write")
    finally:
        Path.write_text = real
    with patched(shutil=type("S", (), {"disk_usage": staticmethod(lambda p: type("D", (), {"free": 1000})), "rmtree": shutil.rmtree})):
        refused("full", "free disk space")

    def full(*a):
        raise OSError(errno.ENOSPC, "full")
    with patched(unpack=full):
        refused("full2", "disk is full")
    app = old_app("twice")
    (app / U.FOLDER).mkdir()
    with open(app / U.FOLDER / "app.lock", "x"):
        refused("twice", "Another Dexterity", app=app)
    refused("long" + "g" * (200 - len(str(HERE))), "too long")


# ---- the swap ----
def restart(up, app, pid=None, want=1):
    """Press restart, 'close' the app (a sleeping stand-in process) and wait for the helper."""
    body = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        with patched(_start=fake_start, os=_Pid(body.pid)):
            up.restart()
            end = time.time() + 30
            while not up.poll():
                assert up.state == "restarting" and time.time() < end, (up.state, up.text)
                time.sleep(.05)
        time.sleep(.5)
        eq((app / U.PKG).read_text(), "1.3.1", "nothing may change while the app is open")
        if up._lock:
            up._lock.close()                                    # Windows does this when the real app ends
    finally:
        body.kill()
        body.wait()
    return up._proc.wait(50)


class _Pid:
    def __init__(self, pid):
        self.getpid = lambda: pid

    def __getattr__(self, n):
        return getattr(os, n)


def player_kept(app):
    for n, d in PLAYER.items():
        eq((app / n).read_text(), d, n)


@test
def update_works():
    app = old_app("good \u00e4 folder")
    publish()
    exe = (app / U.EXE).stat().st_mtime_ns
    up = ready(app)
    eq((up.state, up.text), ("ready", "Version 1.3.2 is ready."))
    eq(restart(up, app), 0)
    time.sleep(6)                                               # the new app tidies up behind the helper
    player_kept(app)
    eq((app / "started.txt").read_text(), "1.3.2\n")
    eq((app / "README.txt").read_text(), "readme 1.3.2")
    assert (app / "_internal/only_new.txt").exists() and not (app / "_internal/only_old.txt").exists()
    eq((app / U.EXE).stat().st_mtime_ns, exe, "an identical starter is left alone")
    b = app / U.FOLDER / "backup"
    eq((b / U.PKG).read_text(), "1.3.1"); assert (b / "_internal/only_old.txt").exists() and (b / "READ ME.txt").exists()
    up = U.Updater(app, "1.3.2", frozen=True)
    up.poll(); time.sleep(1)
    eq({p.name for p in (app / U.FOLDER).iterdir()}, {"backup", "state.json"})
    U._write(app / U.FOLDER / "state.json", {"installed": "1.3.2", "checked": time.time(), "version": "1.3.2"})
    eq(U.Updater(app, "1.3.1", frozen=True).state, "idle", "a release that forgot to raise VERSION is not offered for ever")


def rolled_back(app, before, text, starts):
    eq(tree(app), before)
    r = U._read(app / U.FOLDER / "result.json")
    eq(r.get("ok"), False, r); assert text in r["text"] and "still have the old version" in r["text"], r
    f, end = app / "started.txt", time.time() + 8              # the old version is only just starting again
    while time.time() < end and (not f.exists() or len(f.read_text().split()) < len(starts)):
        time.sleep(.1)
    eq(f.read_text().split(), starts)


@test
def crash_of_new_version():
    app = old_app("crash")
    before = tree(app)
    publish(blob=make_zip("1.3.2", {"_internal/crash": "1"}))
    eq(restart(ready(app), app), 1)
    rolled_back(app, before, "didn't start", ["1.3.2", "1.3.1"])
    up = U.Updater(app, "1.3.1", auto=lambda: True, frozen=True)
    eq(up._mem["failed"], "1.3.2"); assert "didn't start" in up.text or up.state == "new"
    for _ in range(3):
        up.poll()
    eq(up.state, "new", "not tried again by itself")


@test
def crash_with_a_popup():
    """The real program shows a message box when it crashes and waits behind it: nobody has to click it away."""
    app = old_app("popup")
    before, t = tree(app), time.time()
    publish(blob=make_zip("1.3.2", {"_internal/popup": "1"}))
    eq(restart(ready(app), app), 1)
    rolled_back(app, before, "didn't start", ["1.3.2", "1.3.1"])
    assert time.time() - t < 45


@test
def locked_file():
    for n in ("_internal/python315.dll", "README.txt"):          # the second one fails after _internal has moved
        app = old_app("locked")
        before = tree(app)
        publish()
        up = ready(app)
        with open(app / n, "rb"):
            eq(restart(up, app), 1)
        rolled_back(app, before, "in use", ["1.3.1"])


@test
def missing_after_unpack():
    app = old_app("eaten")
    before = tree(app)
    publish()
    up = ready(app)
    (app / U.FOLDER / "ready/_internal/python315.dll").unlink()
    eq(restart(up, app), 1)
    rolled_back(app, before, "antivirus", ["1.3.1"])


@test
def every_step_fails_once():
    """Stop the swap at each of its renames in turn; all must be put back."""
    for k in range(20):
        app = old_app("steps")
        before = tree(app)
        upd = app / U.FOLDER
        upd.mkdir()
        (app / U.EXE).write_text("older starter"); before = tree(app)
        with zipfile.ZipFile(io.BytesIO(make_zip("1.3.2"))) as z:
            U.unpack(z, U.check_zip(z), upd / "ready")
        s, count, real = U.Swap(app, upd / "ready", upd / "backup"), [0], U._move

        def move(a, b, w):
            count[0] += 1
            if count[0] == k + 1:
                raise OSError(errno.EIO, "x")
            real(a, b, w)
        try:
            with patched(_move=move):
                s.go()
        except OSError:
            s.undo()
            eq(tree(app), before, k)
        else:
            eq((app / U.EXE).read_text(), "same starter")
            return f"{k} steps"
    assert 0


@test
def helper_blocked():
    app = old_app("blocked")
    before = tree(app)
    publish(blob=make_zip("1.3.2", {"_internal/blocked": "1"}))
    up = ready(app)
    with patched(_start=fake_start):
        up.restart()
        eq(until(up, "error", tick=True).text, "Windows or an antivirus stopped the update. You still have the old version.")
    eq(tree(app), before)


@test
def macro_running():
    app = old_app("busy")
    before, on, auto = tree(app), [True], [False]
    publish()
    up = U.Updater(app, "1.3.1", auto=lambda: auto[0], busy=lambda: on[0], frozen=True)
    up.check(); until(up, "new"); up.install()
    eq((up.state, up.text), ("new", "Stop the macro first, then update."))
    auto[0] = True
    for _ in range(5):
        up.poll()
    eq(up.state, "new", "auto waits while the macro runs")
    on[0], auto[0] = False, False
    for _ in range(5):
        up.poll()
    eq(up.state, "new", "off by default means off")
    auto[0] = True
    up.poll(); on[0] = True                                      # started while it downloads
    until(up, "ready")
    for _ in range(5):
        eq(up.poll(), False)
    eq(up.state, "ready", "ready, but no restart")
    on[0] = False
    with patched(_start=fake_start):
        up.poll(); eq(up.state, "restarting")
        while up._proc is None:
            time.sleep(.05)
        p = up._proc
        on[0] = True                                             # F6 in the last moment
        eq(up.poll(), False); eq(up.state, "ready"); assert p.poll() is not None
    eq(tree(app), before)


@test
def one_click():
    app = old_app("click")
    publish()
    up = ready(app)
    with patched(_start=fake_start):
        up.poll()
        eq(up.state, "restarting")
        while up._proc is None:
            time.sleep(.05)
        eq(up.poll(), True, "tells the window to close")
        U._stop(up._proc)
        eq(up.poll(), False); eq(up.state, "error", "a helper that dies is noticed")


@test
def full():
    """The real 1.3.1 folder and zip, the zip turned into a "1.3.2" with an updater in it."""
    app = HERE / "real"
    shutil.rmtree(app, ignore_errors=True)
    shutil.copytree(OLD_DIR, app)
    os.chmod(app / U.PKG, stat.S_IWRITE | stat.S_IREAD)
    (app / U.PKG).write_text("1.3.1")                             # the stand-in reads its version here
    for n, d in PLAYER.items():
        (app / n).parent.mkdir(parents=True, exist_ok=True); (app / n).write_text(d)
    b = io.BytesIO(OLD_ZIP.read_bytes())
    try:
        with zipfile.ZipFile(b) as z:
            U.check_zip(z)
        assert 0, "the real 1.3.1 has no updater and must be refused"
    except U.UpdateError:
        pass
    out = io.BytesIO()
    with zipfile.ZipFile(b) as z, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as o:
        for i in z.infolist():
            o.writestr(i.filename, "1.3.2" if i.filename.endswith(U.PKG) else z.read(i))
        o.writestr("Dexterity_v1.3.1/_internal/autofisch/updater.pyc", "u")
    publish(blob=out.getvalue())
    t = time.time()
    up = ready(app)
    eq(up.state, "ready", up.text)
    t1 = time.time()
    eq(restart(up, app), 0)
    t2 = time.time()
    player_kept(app)
    with zipfile.ZipFile(io.BytesIO(Hub.blob)) as z:
        for i in z.infolist():
            eq(hashlib.sha256((app / i.filename.split("/", 1)[1]).read_bytes()).digest(), hashlib.sha256(z.read(i)).digest(), i.filename)
        n = len(z.infolist())
    eq((app / "started.txt").read_text(), "1.3.2\n")
    return f"{n} files, download+unpack {t1 - t:.1f} s, swap {t2 - t1:.1f} s"


if __name__ == "__main__":
    if sys.argv[1:2] == ["--standin"]:
        sys.exit(standin(*sys.argv[2:]))
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Hub)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    BASE = f"http://127.0.0.1:{srv.server_port}"
    U.API, U.DOWNLOADS, U._start = BASE + "/latest", BASE + "/dl/", no_start
    U.allowed = lambda u: u.startswith("http://127.0.0.1:") or REAL_ALLOWED(u)
    HERE.mkdir(exist_ok=True)
    pick, bad = sys.argv[1:], 0
    for name, f in TESTS.items():
        if pick and name not in pick:
            continue
        t = time.time()
        try:
            print(f"ok    {name}  {f() or ''}  ({time.time() - t:.0f} s)", flush=True)
        except Exception as e:
            bad += 1
            print(f"FAIL  {name}  {type(e).__name__}: {str(e)[:500]} line {e.__traceback__.tb_next.tb_lineno}", flush=True)
    print(f"{bad} failed", flush=True)
    os._exit(1 if bad else 0)
