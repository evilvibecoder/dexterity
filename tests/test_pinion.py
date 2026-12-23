"""Pinion's Aria regression tests: vision (rendered frames), NoteTracker, closed loop, engine loop.
Run:  py tests/test_pinion.py          (about 1 minute, no captures needed)
SRC=<folder> runs the same tests against another copy (e.g. the unfixed one)."""
import math, os, random, sys, threading, time, traceback
sys.path.insert(0, os.environ.get("SRC") or os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import numpy as np
import autofisch.engine as E
from autofisch import pinion as P
from autofisch.config import AppConfig
from autofisch.controller import ReelController
from autofisch.detector import DetectionResult
from autofisch.pinion import NoteTracker, PinionVision

RES = ((1280, 720), (1366, 768), (1920, 1080), (2560, 1440))
LAG = getattr(P, "CLICK_LAG", 0.0)


# ---------------------------------------------------------------- synthetic frames
def render(W,H,fish,bl,br,notes=(),bg=(40,45,70),glow=None,patches=(),bird=True,ty=.835,noise=3,seed=0):
    """notes: (x 0..1, dist client heights above the track). Returns the full search-region image."""
    im=np.empty((H,W,3),np.uint8); im[:]=bg
    if glow is not None: im[:]=glow
    for (x0,y0,x1,y1,c) in patches: im[int(y0*H):int(y1*H),int(x0*W):int(x1*W)]=c
    th=int(round(.0305*H)); t0=int(ty*H); t1=t0+th-1
    a=int(W/2-.202*W); b=int(W/2+.202*W); sp=b-a
    im[t0:t1+1,a:b+1]=(176,168,205)
    e=max(4,int(.12*th)); x0,x1=a+int(bl*sp),a+int(br*sp)
    im[t0-e:t1+e+1,x0:x1+1]=(200,205,235)
    im[t0-e:t0-e+2,x0:x1+1]=im[t1+e-1:t1+e+1,x0:x1+1]=(120,235,255)
    mw=max(1,int(.004*sp)); fx=a+int(fish*sp)
    im[t0-int(.8*th):t1+int(.8*th)+1,fx-mw:fx+mw+1]=(120,170,255)
    if bird:
        s=int(.016*H); im[t0-int(.8*th)-2*s:t0-int(.8*th),fx-s:fx+s+1]=(245,245,255)
    r=max(4,int(.013*H))
    for x,d in notes:
        cy=t0-int(round(d*H))-r; cx=a+int(round(x*sp))
        for y in range(max(0,cy-r),min(H,cy+r+1)):
            h=r-abs(y-cy); im[y,cx-h:cx+h+1]=(206,184,252)
    if noise:
        im=np.clip(im+np.random.default_rng(seed).normal(0,noise,im.shape).astype(np.float32),0,255).astype(np.uint8)
    sx,sy,sw,sh=PinionVision.search_region(W,H)
    return im[sy:sy+sh,sx:sx+sw],t0-sy,t1-sy
def look(im,W,H,v=None):
    v=v or PinionVision(); sx,sy,sw,sh=PinionVision.search_region(W,H)
    r,n=v.analyze(im,W,H,sx); return v,r,n


def scan(notes, W=1920, H=1080, **kw):
    v, r, n = look(render(W, H, .5, .4, .65, notes, **kw)[0], W, H)
    assert r.present, r.reason
    return sorted((round(float(x), 3), round(float(d), 3)) for x, d in n)


def near(got, want, tx=.012, td=.012):
    want = sorted(want)
    return len(got) == len(want) and all(abs(a[0] - b[0]) < tx and abs(a[1] - b[1]) < td for a, b in zip(got, want))


# ---------------------------------------------------------------- vision
def test_geometry_all_resolutions():
    for W, H in RES:
        for fish in (.03, .2, .5, .62, .97):
            for bw in (.15, .35):
                for bl in (0., .3, 1 - bw):
                    im, t0, t1 = render(W, H, fish, bl, bl + bw)
                    v, r, n = look(im, W, H)
                    d = r.det
                    assert r.present and r.track_rows == (t0, t1) and not n, (W, H, fish, bw, bl, r.reason, n)
                    assert max(abs(d.fish_x - fish), abs(d.bar_left - bl), abs(d.bar_right - bl - bw)) < .012


def test_separate_note_grab_matches():
    for W, H in RES:
        v, r, _ = look(render(W, H, .5, .4, .65)[0], W, H)
        top, bot = v.notes_band(H)
        lo, hi = v.lock_band(H, with_notes=False)
        assert lo < r.track_rows[0] and hi > r.track_rows[1] and bot <= r.track_rows[0]
        for x in (.01, .1, .3, .9, .99):
            for d in (.58, .4, .2, .08):
                im = render(W, H, .5, .4, .65, [(x, d)])[0]
                n = v.detect_notes(im[top:bot], top, H)
                assert near(n, [(x, d)]), (W, H, x, d, n)


def test_glow_background():
    assert near(scan([(.2, .3), (.8, .15)], glow=(150, 130, 185)), [(.2, .3), (.8, .15)])


def test_track_glow_on_bright_snow():
    """Seen live: the track's glow lit up the snow around it, the track looked too tall and the marker was missed."""
    for W, H in RES:
        for k in (.004, .006, .0085):                       # how far the glow counts as track
            for fish, bl, br in ((.69, .02, .31), (.2, .5, .8), (.5, .4, .65)):
                im, t0, t1 = render(W, H, fish, bl, br, bg=(112, 110, 114), noise=0)
                g = max(1, round(k * H))
                for rows in (slice(t0 - g, t0), slice(t1 + 1, t1 + 1 + g)):
                    dim = im[rows].astype(int).sum(axis=2) < 389
                    im[rows][dim] = (130, 126, 133)
                v, r, n = look(im, W, H)
                assert r.present, (W, H, k, fish, r.reason, r.track_rows)
                assert abs(r.det.fish_x - fish) < .01 and abs(r.det.bar_left - bl) < .02 and abs(r.det.bar_right - br) < .02, (W, H, k, r.det)


def test_two_notes_partly_above_each_other():
    for pair in ([(.3, .4), (.34, .1)], [(.3, .4), (.3, .1)]):
        n = scan(pair)
        assert near(n, pair), n


def test_note_under_bright_scenery():
    n = scan([(.2, .2)], patches=[(0, 0, 1, .4, (236, 244, 250))])       # snowy hill at the top
    assert any(abs(x - .2) < .012 and abs(d - .2) < .012 for x, d in n), n


# ---------------------------------------------------------------- NoteTracker
def fall(tr, t0, land, x, bar=(.4, .6), skip=(), speed=.6, hz=50, freeze=1, top=.6):
    """Feed one falling note; returns seconds (while visible) without a note target."""
    t, k, blind = t0, 0, 0
    while t < land + .1:
        d = (land - (t if k % freeze == 0 else t - 1 / hz)) * speed
        vis = .05 < d <= top and k not in skip
        tr.update([(x, d)] if vis else [], t, bar, .5)
        on = tr.target(.5, .5, .2, t)[1]
        if d < top - .05 and d > .08 and not on:
            blind += 1
        t += 1 / hz
        k += 1
    return blind / hz


def test_counts():
    tr = NoteTracker()
    fall(tr, 0, 1, .5)
    fall(tr, 2, 3, .9)
    assert (tr.caught, tr.missed) == (1, 1), (tr.caught, tr.missed)


def test_one_missed_look_mid_air():
    tr = NoteTracker()
    b = fall(tr, 0, 1, .5, skip={20, 30})
    assert b == 0, f"target dropped back to the fish for {b:.2f} s"
    assert (tr.caught, tr.missed) == (1, 0)


def test_missed_look_near_track_not_counted_twice():
    tr = NoteTracker()
    fall(tr, 0, 1, .5, skip={42})                         # dist ~0.10: inside the old "landed" zone
    assert tr.caught + tr.missed == 1, (tr.caught, tr.missed)


def test_two_simultaneous_and_same_column():
    for x2 in (.8, .31):
        tr = NoteTracker()
        for k in range(110):
            t = k / 50
            tr.update([(x, d) for x, d in ((.3, (1 - t) * .5), (x2, (1.6 - t) * .5)) if .05 < d < .6], t, (.2, .4))
        assert tr.caught + tr.missed == 2 and tr.caught == (1 if x2 == .8 else 2), (x2, tr.caught, tr.missed)


def test_speed_learning_slow_to_fast():
    tr = NoteTracker()
    t = 0.
    for sp in (.45, .45, .6, .8, 1.0, 1.0):
        fall(tr, t, t + .6 / sp, .5, speed=sp)
        assert abs(tr.speed - sp) < .12 * sp, (sp, tr.speed)
        t += 2


def test_speed_with_repeated_frames():
    tr = NoteTracker()                                    # game at half our look rate
    fall(tr, 0, 1.2, .5, speed=.5, freeze=2)
    assert abs(tr.speed - .5) < .06, tr.speed


def test_static_world_object_ignored():
    tr = NoteTracker()
    for k in range(200):
        tr.update([(.8, .3)], k / 50, (.4, .6))
        assert tr.target(.5, .5, .2, k / 50) == (.5, False)
    assert tr.caught + tr.missed == 0


def test_target_keeps_note_in_bar():
    rng = random.Random(1)
    for _ in range(3000):
        w, nx, f, c = rng.uniform(.1, .5), rng.random(), rng.random(), rng.random()
        tr = NoteTracker()
        for k in range(4):
            tr.update([(nx, .3 - k * .01)], k * .02, (c - w / 2, c + w / 2))
        tg, on = tr.target(f, c, w, .06)
        assert on and tg - w / 2 <= nx <= tg + w / 2 and w / 2 - 1e-9 <= tg <= 1 - w / 2 + 1e-9


# ---------------------------------------------------------------- closed loop (tracker + real controller)
def sim(T,spacing,w,fps,lat,acc=1.1,seed=0,dur=30.,fall=.65,drop=0.,every=2,game=60,xr=(.04,.96),extra=0.,use_notes=True):
    rng=random.Random(seed); cfg=AppConfig(); ctrl=ReelController(cfg); tr=T()
    ctrl.latency_extra=extra
    c,v=.5,0.; f,fv,ft,fT=.5,0.,.5,0.
    notes=[];t=2.
    while t<dur:
        notes.append([t,rng.uniform(*xr)]); t+=spacing*rng.uniform(.95,1.05)
    h=1/480.; hist=[];cmds=[(0,False)];hold=False;k=0;nxt=0.;fin=n=0;res=[];ni=0;reach={}
    t=0.;look=0; gf=-1
    half=w/2; seen_r=[None]*len(notes)
    steps=int((dur+.5)/h)
    fs=[]
    ci=0
    for i in range(steps):
        t=i*h
        # game frame snapshot
        g=int(t*game)
        if g!=gf:
            gf=g; hist.append((t,c,f))
        while ci+1<len(cmds) and cmds[ci+1][0]<=t: ci+=1
        a=acc if cmds[ci][1] else -acc
        v+=a*h; c+=v*h
        if c<half: c=half; v=max(0,v)
        elif c>1-half: c=1-half; v=min(0,v)
        if t>=fT: ft=min(.96,max(.04,f+rng.gauss(0,.22))); fT=t+rng.uniform(.5,1.6)
        want=max(-.4,min(.4,(ft-f)*3)); fv+=(want-fv)*min(1,h*8); f=min(.97,max(.03,f+fv*h))
        n+=1; fin+= (c-half<=f<=c+half)
        for j in range(ni,min(ni+4,len(notes))):
            if seen_r[j] is None and (notes[j][0]-t)*fall<=.6:
                tt=notes[j][0]-t; m=c+v*tt; d=.5*acc*tt*tt
                seen_r[j]= (m-d-half<=notes[j][1]<=m+d+half)
        while ni<len(notes) and notes[ni][0]<=t:
            res.append((c-half<=notes[ni][1]<=c+half, abs(notes[ni][1]-f), seen_r[ni],notes[ni][1],c)); ni+=1
        if t>=nxt:
            nxt+=1/fps*rng.uniform(.9,1.1); k+=1
            tc,oc,of=hist[-1]
            if k%every==0 and use_notes:
                s=[]
                for tl,x in notes:
                    d=(tl-tc)*fall
                    if .05<d<=.60 and rng.random()>=drop: s.append((x+rng.gauss(0,.0015),round(d*540)/540))
                rng.shuffle(s) if False else s.sort()
                tr.update(s,t,(oc-half,oc+half),of)
            tgt,_=tr.target(of,oc,w,t)
            o=ctrl.update(DetectionResult(active=True,fish_detected=True,bar_detected=True,fish_x=tgt,bar_left=oc-half,bar_right=oc+half,bar_center=oc,bar_width=w,fish_confidence=1.),t)
            cmds.append((t+lat+.002,bool(o.hold_mouse)))
    N=len(res)
    hard=[r[0] for q,r in enumerate(res) if r[1]>.25 or (q and spacing<=1.2 and abs(r[3]-res[q-1][3])>.3)]
    rc=[r[0] for r in res if r[2]]
    return dict(n=N,caught=sum(r[0] for r in res),hard=len(hard),hardc=sum(hard),reach=len(rc),reachc=sum(rc),fish=fin/n,tc=tr.caught,tm=tr.missed,speed=tr.speed)


def grid(drop, seeds=2):
    c = n = f = k = 0
    for s in (2., 1.5, 1.):
        for w in (.15, .25, .35):
            for fps in (60, 100):
                for lat in (0., .04, .08):
                    for sd in range(seeds):
                        r = sim(NoteTracker, s, w, fps, lat, 1.1, 50 + sd, fall=.5, drop=drop, extra=LAG)
                        c += r["caught"]; n += r["n"]; f += r["fish"]; k += 1
    return 100 * c / n, 100 * f / k


def test_closed_loop_note_catch():
    clean, f1 = grid(0.)
    flicker, f2 = grid(.08)
    print(f"      closed loop: caught {clean:.1f}% (fish in bar {f1:.1f}%), with 8% missed looks {flicker:.1f}% ({f2:.1f}%)")
    assert clean > 77 and flicker > 76 and min(f1, f2) > 35


# ---------------------------------------------------------------- whole engine loop, real time
W, H = 1280, 720
class Game:
    def __init__(s,seed,w,dur,spacing,fall,acc=1.1,lag=.05):
        rng=random.Random(seed); s.w,s.acc,s.lag,s.fall,s.dur=w,acc,lag,fall,dur
        s.t0=None; s.cmd=[(-1,False)]; s.c,s.v,s.t=.5,0.,0.; s.res=[]; s.fin=[]; s.notes=[];t=2.
        while t<dur-.3: s.notes.append((t,rng.uniform(.05,.95))); t+=spacing
        s.ph=[rng.uniform(0,6) for _ in range(3)]; s.frame=None; s.fk=None; s.noteseen=0; s.lk=threading.Lock()
    def fish(s,t): return .5+.2*np.sin(.5*t+s.ph[0])+.12*np.sin(1.1*t+s.ph[1])
    def press(s,on): s.cmd.append((time.perf_counter()+s.lag,on))
    def step(s,now):
        T=min(now-s.t0,s.dur); h=1/480; half=s.w/2
        while s.t+h<=T:
            on=False
            for tt,o in reversed(s.cmd):
                if tt<=s.t0+s.t: on=o;break
            s.v+=(s.acc if on else -s.acc)*h; s.c+=s.v*h
            if s.c<half: s.c,s.v=half,0.
            if s.c>1-half: s.c,s.v=1-half,0.
            p=s.t; s.t+=h
            s.fin.append(abs(s.fish(s.t)-s.c)<=half)
            for tl,x in s.notes:
                if p<tl<=s.t: s.res.append(abs(x-s.c)<=half)
    def grab(s,sct,l,t,w,h):
        now=time.perf_counter()
        if s.t0 is None or now<s.t0 or now>s.t0+s.dur: return np.full((h,w,3),40,np.uint8)
        k=int(now*60)
        if k!=s.fk:
            s.fk=k; s.step(now)
            s.frame=render(W,H,s.fish(s.t),s.c-s.w/2,s.c+s.w/2,[(x,(tl-s.t)*s.fall) for tl,x in s.notes if 0<(tl-s.t)*s.fall<.6],noise=0)[0]
        sx,sy,sw,sh=E.PinionVision.search_region(W,H)
        return np.ascontiguousarray(s.frame[t-sy:t-sy+h,l-sx:l-sx+w])
def play(seed=0,low=False,w=.3,dur=14.,spacing=1.4,fall=.55):
    g=Game(seed,w,dur,spacing,fall)
    cfg=AppConfig(); cfg.detector_mode='pinion'; cfg.low_perf=low; cfg.auto_shake_mode='off'; cfg.cast_hold_sec=.05; cfg.max_catches=1; cfg.target_fps=100
    e=E.FischEngine(cfg)
    E.find_roblox_client_rect=lambda:(0,0,W,H); E.ensure_roblox_cast_ready=lambda r:None
    E.mouse_down=lambda:g.press(True); E.mouse_up=lambda:g.press(False)
    e._grab=g.grab
    th=threading.Thread(target=e._loop,args=(None,False),daemon=True); g.t0=time.perf_counter()+.6; th.start()
    th.join(dur+3); e._stop.set(); th.join(2); tel=e.get_telemetry()
    return dict(notes=len(g.res),caught=sum(g.res),fish=float(np.mean(g.fin)) if g.fin else 0,tc=tel.notes_caught,tm=tel.notes_missed,fps=round(tel.fps),msg=tel.message)


def test_engine_tracks_notes():
    r = play(1, low=False, dur=9)
    print("      engine normal:", r)
    assert r["tc"] + r["tm"] >= r["notes"] - 1 > 0, r


def test_engine_low_perf_tracks_notes():
    r = play(1, low=True, dur=9)
    print("      engine low_perf:", r)
    assert r["tc"] + r["tm"] >= r["notes"] - 1 > 0, r


if __name__ == "__main__":
    bad = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            t0 = time.time()
            try:
                fn()
                print(f"PASS  {name}  ({time.time() - t0:.1f}s)", flush=True)
            except Exception as e:
                bad += 1
                print(f"FAIL  {name}: {type(e).__name__} {str(e)[:200]}", flush=True)
    print("ALL PASSED" if not bad else f"{bad} FAILED")
    sys.exit(1 if bad else 0)
