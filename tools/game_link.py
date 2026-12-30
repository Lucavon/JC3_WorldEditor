"""Editor link client: talk to the mod's [editor_link] TCP channel (docs/research/L1_live_link.md §1).

The DLL writes <game>/jc3mod_link.json (port, token, pid) when the link starts; this client reads it, sends
`hello <token> <name> [quiet]` and then harness commands (docs/harness.md), one line each way.

  python tools/game_link.py info                     the link file + whether the pid is alive
  python tools/game_link.py send LINE [LINE ...]     hello, each LINE as a command (with #id), print the replies
  python tools/game_link.py watch [HZ] [SECONDS]     pose events (camera + player) for SECONDS, prints a few + the rate
  python tools/game_link.py sweep TX TY TZ [--radius R] [--height H] [--hz 30] [--seconds 6] [--fov 50] [--keep]
                                                     camera circles the target at HZ (quiet session); then the session
                                                     closes and the DLL hands the camera back to the game (--keep: hold
                                                     the session open until Enter)
  python tools/game_link.py glide X Y Z DX DY DZ [--seconds 6] [--hz 30] [--dist 60] [--yaw 0] [--pitch -25] [--fov 50] [--tau 0.12]
                                                     L1b: `cam target` follows a point moving (DX, DY, DZ) in total, smoothed by
                                                     the game, from a quiet session; counts replies
  python tools/game_link.py target X Y Z [DIST [YAW [PITCH [FOV [TAU]]]]]    one `cam target` ('-' = keep), held until Enter
  python tools/game_link.py ground X Z [X Z ...]     terrain height(s) from the game (JSON)
  python tools/game_link.py world CMD...             a world_reload command on the game thread (locreset, horizon, ...;
                                                     O6d: `world lights` re-reads the distant light dots, `world lights status`,
                                                     both need [world_reload] lights=1)
  python tools/game_link.py reload FILTER [FILTER ...] [--wait SECONDS]
                                                     `reload locations`: prints the flagged list, then (with --wait) polls
                                                     `reload status` until every location is loaded again
  python tools/game_link.py editor on|off|status [--keep]
                                                     editor mode (gravity off + invisible + god); the DLL restores the game
                                                     when the session that set it ends (--keep: hold the session until Enter)
  python tools/game_link.py ld on [hud=0 spawns=0 trains=0 time=0 weather=0 flycam=1 physics=0] [--keep] | ld off | ld set CAP 0|1 | ld status
                                                     LD-a: level design mode (docs/work-plans/level-design-mode.md §3): quiet world +
                                                     fly camera; owned by this session (the DLL ends it when the session closes;
                                                     --keep: hold the session until Enter). Needs [level_design] enabled=1
  python tools/game_link.py flycam speed M_S | cam-goto X Y Z [YAW PITCH] | marker X Y Z [R] | marker off
                                                     LD-a: fly speed, instant camera move, the cursor marker ring
  python tools/game_link.py sel set PRIMARY OID[:e|s] | sel clear | sel get | sel name OID TEXT... [--events SECONDS]
  python tools/game_link.py gizmo mode move|rotate|scale | gizmo space world|local | gizmo snap MOVE_M ROT_DEG SCALE_STEP
                                                     in-game selection (docs/work-plans/ingame-gizmos.md §2.6): the mirror of the
                                                     editor's selection (one item today), gizmo settings; --events keeps the
                                                     session open and prints the pushed events (sel_click, key, input, gizmo, xf)
  python tools/game_link.py events [SECONDS]         print the events the game pushes (not the pose stream)
  python tools/game_link.py obj hide|show OID... | obj scale OID S [SY SZ] | obj physics OID... on|off   live hide / show / scale / wake
  python tools/game_link.py obj damage OID [AMOUNT|kill|state] [bullet|explosion|...] [armor]
                                                     test helper: damage through the engine's hit path (chaos / liberation);
                                                     replies the damage chain before / after (docs/harness.md)
  python tools/game_link.py lt list | lt probe X Z [LOD]
                                                     LT-0: read-only live terrain probe (needs [live_terrain] enabled=1)
  python tools/game_link.py sync PLAN.json [--phase reload|after_finish] [--wait SECONDS] [--dry-run]
                                                     L1c: send one phase of a `build.py plan --json` plan (default reload);
                                                     `reload locations` lines wait (default 30 s) until every flagged location
                                                     is back; prints one JSON line per command and a summary
  python tools/game_link.py pick [U V [MAXDIST]] [@SEQ]
                                                     D1: what is under screen point (U, V) (0..1 from the top-left; default
                                                     the crosshair): kind object (oid, loc, cls) / static / terrain, pos;
                                                     @SEQ = from the camera of live view frame SEQ
  python tools/game_link.py obj get OID              D1: a live game object (OID = 12 hex or <loc>:<oid48>): class, matrix,
                                                     motion, how `obj move` would move it
  python tools/game_link.py obj move OID X Y Z [YAW] [--any] | obj move OID --xf 16 floats [--any]
                                                     D1: set its world matrix (YAW degrees, +90 turns +X to -Z, objects_place)
  python tools/game_link.py obj glide OID DX DY DZ [--seconds 3] [--hz 30] [--any]
                                                     D1: stream moves from its current matrix to + (DX, DY, DZ), then report
                                                     ok / coalesced / errors
  python tools/game_link.py frame [W] [--out FILE.jpg] [--hz 4 --seconds 60]
                                                     D1: one live view frame (JPEG, W px wide, default 640) or a rate test
                                                     (frames, ms per frame, bytes, gaps)
  python tools/game_link.py selftest                 offline: runs build/mod/editor_link_test.exe --serve and checks
                                                     the protocol through this client (no game)
Options: --port N --token T (instead of the link file), --name NAME.
Exit code: 0 ok, 1 a check / command failed, 2 link unreachable.
"""
import base64
import json
import re
import math
import os
import socket
import subprocess
import sys
import time

if os.path.dirname(os.path.abspath(__file__)) not in sys.path:      # python -P
    sys.path.append(os.path.dirname(os.path.abspath(__file__)))
from heavy import pid_alive  # noqa: E402

WS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GAME = os.path.dirname(WS)
LINK_FILE = os.path.join(GAME, "jc3mod_link.json")


class Unreachable(Exception):
    pass


class GameLink:
    """One session. cmd() = request/reply (events that arrive meanwhile are kept in .events)."""

    def __init__(self, port=None, token=None, name="game_link", quiet=False, timeout=5.0):
        if port is None or token is None:
            info = read_link_file()
            port = info["port"] if port is None else port
            token = info["token"] if token is None else token
        try:
            self.sock = socket.create_connection(("127.0.0.1", int(port)), timeout=timeout)
        except OSError as e:
            raise Unreachable("connect 127.0.0.1:%s: %s" % (port, e))
        self.sock.settimeout(timeout)
        self.buf = b""
        self.next_id = 1
        self.events = []
        self._send("hello %s %s%s" % (token, name, " quiet" if quiet else ""))
        self.hello = self._line()
        if self.hello is None:
            raise Unreachable("closed after hello (wrong token or link disabled)")

    def _send(self, line):
        self.sock.sendall((line + "\n").encode("utf-8"))

    def _line(self, timeout=None):
        """Next JSON line as a dict; None when the server closed; raises socket.timeout."""
        if timeout is not None:
            self.sock.settimeout(timeout)
        while b"\n" not in self.buf:
            chunk = self.sock.recv(65536)
            if not chunk:
                return None
            self.buf += chunk
        line, self.buf = self.buf.split(b"\n", 1)
        text = line.decode("utf-8")
        r = json.loads(text)
        m = re.match(r'\{"id":(\d+)', text)
        if m and isinstance(r, dict):
            r["_req"] = int(m.group(1))  # the DLL puts the request id first; a payload "id" (a picked static) would hide it
        return r

    def cmd(self, line, timeout=10.0):
        i = self.next_id
        self.next_id += 1
        self._send("#%d %s" % (i, line))
        end = time.time() + timeout
        while True:
            r = self._line(max(0.05, end - time.time()))
            if r is None:
                raise Unreachable("connection closed")
            if "ev" in r:
                self.events.append(r)
                continue
            if r.get("_req", r.get("id")) == i:
                return r

    # --- L1b helpers: they build the command lines the DLL parses (docs/harness.md "Link commands") ---
    @staticmethod
    def _opt(vals):
        """Trailing None dropped, inner None -> '-' (keep the previous value)."""
        vals = list(vals)
        while vals and vals[-1] is None:
            vals.pop()
        return " ".join("-" if v is None else ("%.3f" % v if isinstance(v, float) else str(v)) for v in vals)

    def cam_target(self, x, y, z, dist=None, yaw=None, pitch=None, fov=None, tau=None, wait=True):
        line = "cam target " + self._opt([float(x), float(y), float(z), dist, yaw, pitch, fov, tau])
        return self.cmd(line) if wait else self.send_nowait(line)

    def cam_lookat(self, pos, aim, fov=None, tau=None, wait=True):
        line = "cam lookat " + self._opt([float(v) for v in tuple(pos) + tuple(aim)] + [fov, tau])
        return self.cmd(line) if wait else self.send_nowait(line)

    def ground(self, *xz):
        """ground(x, z, x, z, ...) -> reply with "points":[{x, z, y, src, ...}]"""
        return self.cmd("ground " + " ".join("%.2f" % float(v) for v in xz), timeout=10.0)

    def world(self, command, timeout=20.0):
        return self.cmd("world " + command, timeout=timeout)

    def editor(self, arg):
        return self.cmd("editor " + arg)

    # --- LD-a: level design mode (the editor sends exactly these lines) ---
    CAPS = ("hud", "spawns", "trains", "time", "weather", "flycam", "physics")

    def ld_on(self, **caps):
        """ld on [hud=0 ...]: caps not named keep their stored value (defaults: all 0, flycam 1). Values 0/1/False/True."""
        bad = [k for k in caps if k not in self.CAPS]
        if bad:
            raise ValueError("unknown caps %s" % bad)
        return self.cmd("ld on" + "".join(" %s=%d" % (k, 1 if caps[k] else 0) for k in self.CAPS if k in caps))

    def ld_off(self):
        return self.cmd("ld off")

    def ld_set(self, cap, value):
        return self.cmd("ld set %s %d" % (cap, 1 if value else 0))

    def ld_status(self):
        return self.cmd("ld status")

    def flycam_speed(self, m_s):
        return self.cmd("flycam speed %.1f" % float(m_s))

    def cam_goto(self, x, y, z, yaw=None, pitch=None, wait=True):
        """Instant camera move; Y is the absolute world height. yaw and pitch go together."""
        vals = [float(x), float(y), float(z)] + ([float(yaw), float(pitch)] if yaw is not None and pitch is not None else [])
        line = "cam goto " + " ".join("%.3f" % v for v in vals)
        return self.cmd(line) if wait else self.send_nowait(line)

    def marker(self, x, y, z, radius=None):
        return self.cmd("marker %.3f %.3f %.3f" % (x, y, z) + ("" if radius is None else " %.2f" % radius))

    def marker_off(self):
        return self.cmd("marker off")

    def reload_locations(self, filters, wait=0.0):
        """`reload locations a,b`; with wait > 0 polls `reload status` until nothing is pending (or the time is up).
        Returns (flag reply, last status reply or None)."""
        r = self.cmd("reload locations " + (filters if isinstance(filters, str) else " ".join(filters)), timeout=10.0)
        st = None
        if r.get("ok") and wait > 0:
            end = time.time() + wait
            while time.time() < end:
                st = self.cmd("reload status")
                if st.get("ok") and st.get("pending", 1) == 0:
                    break
                time.sleep(0.25)
        return r, st

    # --- D1 (docs/research/L1_live_link.md §5e) ---
    def pick(self, u=None, v=None, max_dist=None, seq=None):
        """`pick [U V [MAXDIST]] [@SEQ]` -> {hit, kind: object|static|terrain, pos, normal, dist, oid, loc, cls, body, ray, cam};
        seq = a `frame` reply's seq: cast from the camera that picture was drawn with."""
        parts = ["pick"]
        if u is not None:
            parts += ["%.4f" % u, "%.4f" % v] + (["%.1f" % max_dist] if max_dist is not None else [])
        if seq is not None:
            parts.append("@%d" % seq)
        return self.cmd(" ".join(parts), timeout=5.0)

    def obj_get(self, oid):
        return self.cmd("obj get %s" % oid, timeout=5.0)

    def obj_move(self, oid, xf, any_class=False, wait=True):
        """xf = 16 floats (row-major, row 3 = position: the .blo `world` / base_edit `world` convention)."""
        if len(xf) != 16:
            raise ValueError("obj_move needs 16 floats")
        line = "obj move %s %s%s" % (oid, " ".join("%.6g" % float(v) for v in xf), " any" if any_class else "")
        return self.cmd(line, timeout=5.0) if wait else self.send_nowait(line)

    def obj_move_many(self, moves, any_class=False, wait=True):
        """[(oid, 16 floats), ...] (1..64) in one line: one game-thread job for all (group drags)."""
        if not 1 <= len(moves) <= 64 or any(len(xf) != 16 for _, xf in moves):
            raise ValueError("obj_move_many needs 1..64 (oid, 16 floats)")
        line = "obj move " + " ".join("%s %s" % (oid, " ".join("%.6g" % float(v) for v in xf)) for oid, xf in moves)
        line += " any" if any_class else ""
        return self.cmd(line, timeout=5.0) if wait else self.send_nowait(line)

    # --- in-game selection (docs/work-plans/ingame-gizmos.md §2.6; the editor's game_selection.gd sends exactly these lines) ---
    def sel_set(self, items, primary=0):
        """items = ["63c509f58e48:e", ...] (12 hex oid + flags: e editable, s static). Today exactly one item."""
        return self.cmd("sel set %d %s" % (primary, " ".join(items)), timeout=5.0)

    def sel_clear(self):
        return self.cmd("sel clear", timeout=5.0)

    def sel_get(self):
        """-> {"ok", "sel": {items:[{oid,loaded,editable,movable,why?}], primary, mode, space, snap, dragging, input, version}}"""
        return self.cmd("sel get", timeout=5.0)

    def sel_name(self, oid, text):
        return self.cmd("sel name %s %s" % (oid, text), timeout=5.0)

    def gizmo_mode(self, mode):
        return self.cmd("gizmo mode %s" % mode, timeout=5.0)

    def gizmo_space(self, space):
        return self.cmd("gizmo space %s" % space, timeout=5.0)

    def gizmo_snap(self, move_m=0.0, rot_deg=0.0, scale_step=0.0):
        return self.cmd("gizmo snap %g %g %g" % (move_m, rot_deg, scale_step), timeout=5.0)

    def sel_xf(self, oid, xf):
        """The editor's world matrix (16 floats) of a selected object; statics use it as the gizmo pivot."""
        return self.cmd("sel xf %s %s" % (oid, " ".join("%.9g" % float(v) for v in xf)), timeout=5.0)

    def gizmo_hit(self, x=None, y=None):
        """Which handle is under client pixel (x, y), plus every handle's pixel (game only; the stub server has no layout)."""
        return self.cmd("gizmo hit" + ("" if x is None else " %g %g" % (x, y)), timeout=5.0)

    def gizmo_drag(self, handle, dx, dy, steps=8):
        """Scripted drag through the gizmo state machine: handle = 'axis0' / 'plane2' / 'ring1' / ... (see gizmo_hit)."""
        return self.cmd("gizmo drag %s %g %g %d" % (handle, dx, dy, steps), timeout=15.0)

    def obj_physics(self, *oids, on=True):
        """`obj physics OID... on|off`: wake the bodies / stop them (a selected group's parts follow). Replies the motion bits per oid."""
        return self.cmd("obj physics %s %s" % (" ".join(oids), "on" if on else "off"), timeout=5.0)

    def obj_hide(self, *oids):
        return self.cmd("obj hide " + " ".join(oids), timeout=5.0)

    def obj_show(self, *oids):
        return self.cmd("obj show " + " ".join(oids), timeout=5.0)

    def obj_scale(self, oid, sx, sy=None, sz=None):
        """Live render scale (uniform with one value). {"ok","oid","scale","collision":"on build"} or an error (dynamic props etc.)."""
        vals = [sx] if sy is None else [sx, sy, sz]
        return self.cmd("obj scale %s %s" % (oid, " ".join("%g" % v for v in vals)), timeout=5.0)

    def wait_event_any(self, timeout=1.0):
        """The next pushed event of any kind, None on timeout."""
        if self.events:
            return self.events.pop(0)
        try:
            r = self._line(max(0.05, timeout))
        except socket.timeout:
            return None
        if r is None:
            raise Unreachable("connection closed")
        return r if "ev" in r else None

    def wait_event(self, ev, timeout=5.0):
        """The next pushed event {"ev": ev, ...} (kept in .events by cmd / drain; consumed here), None on timeout.
        Events: sel_click, xf, key, gizmo, input, pose."""
        end = time.time() + timeout
        while True:
            for i, e in enumerate(self.events):
                if e.get("ev") == ev:
                    return self.events.pop(i)
            left = end - time.time()
            if left <= 0:
                return None
            try:
                r = self._line(max(0.05, left))
            except socket.timeout:
                return None
            if r is None:
                raise Unreachable("connection closed")
            if "ev" in r:
                self.events.append(r)

    def frame(self, w=640):
        """`frame [W]` -> (reply, jpeg bytes or None)."""
        r = self.cmd("frame %d" % w, timeout=5.0)
        return r, (base64.b64decode(r["jpg_b64"]) if r.get("ok") else None)

    def send_nowait(self, line):
        """Fire a command without waiting (replies are read and dropped by drain())."""
        self._send(line)

    def drain(self, timeout=0.0):
        """Read whatever arrived; returns the replies (events go to .events)."""
        out = []
        self.sock.setblocking(False)
        try:
            while True:
                try:
                    chunk = self.sock.recv(65536)
                except BlockingIOError:
                    break
                if not chunk:
                    break
                self.buf += chunk
        finally:
            self.sock.setblocking(True)
            self.sock.settimeout(timeout or 5.0)
        while b"\n" in self.buf:
            line, self.buf = self.buf.split(b"\n", 1)
            r = json.loads(line.decode("utf-8"))
            (self.events if "ev" in r else out).append(r)
        return out

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


def read_link_file(path=LINK_FILE):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except OSError:
        raise Unreachable("no %s (game not running, or [editor_link] enabled=0)" % path)


def opt(args, name, default=None, cast=str):
    if name in args:
        i = args.index(name)
        v = cast(args[i + 1])
        del args[i:i + 2]
        return v
    return default


def flag(args, name):
    if name in args:
        args.remove(name)
        return True
    return False


def look_args(x, y, z, tx, ty, tz):
    """Yaw/pitch of `cam fixed` (yaw 0 = north = -Z, 90 = east; pitch + = up) looking from (x, y, z) at (tx, ty, tz)."""
    dx, dy, dz = tx - x, ty - y, tz - z
    yaw = math.degrees(math.atan2(dx, -dz)) % 360.0
    pitch = math.degrees(math.atan2(dy, math.hypot(dx, dz)))
    return yaw, pitch


def sweep(link, t, radius, height, hz, seconds, fov):
    """Circle the camera round t at hz with fire-and-forget `cam fixed` lines; returns (sent, replies ok, errors)."""
    n = int(hz * seconds)
    ok = bad = 0
    t0 = time.time()
    for i in range(n):
        a = 2 * math.pi * i / max(1, n)
        x, z = t[0] + radius * math.sin(a), t[2] - radius * math.cos(a)
        y = t[1] + height
        yaw, pitch = look_args(x, y, z, *t)
        link.send_nowait("cam fixed %.2f %.2f %.2f %.2f %.2f %.1f" % (x, y, z, yaw, pitch, fov))
        for r in link.drain():
            ok += bool(r.get("ok"))
            bad += not r.get("ok")
        time.sleep(max(0.0, t0 + (i + 1) / hz - time.time()))
    end = time.time() + 2
    while ok + bad < n and time.time() < end:
        for r in link.drain(0.2):
            ok += bool(r.get("ok"))
            bad += not r.get("ok")
        time.sleep(0.02)
    return n, ok, bad


def glide(link, start, delta, seconds, hz, dist, yaw, pitch, fov, tau):
    """Moves the `cam target` focus from start by delta over `seconds` with fire-and-forget calls at hz (the settings go
    in the first call only: later calls keep them); returns (sent, ok, errors)."""
    n = max(1, int(hz * seconds))
    ok = bad = 0
    t0 = time.time()
    for i in range(n + 1):
        f = i / n
        p = [start[k] + delta[k] * f for k in range(3)]
        first = i == 0
        link.cam_target(p[0], p[1], p[2], dist if first else None, yaw if first else None, pitch if first else None,
                        fov if first else None, tau if first else None, wait=False)
        for r in link.drain():
            ok += bool(r.get("ok"))
            bad += not r.get("ok")
        time.sleep(max(0.0, t0 + (i + 1) / hz - time.time()))
    end = time.time() + 2
    while ok + bad < n + 1 and time.time() < end:
        for r in link.drain(0.2):
            ok += bool(r.get("ok"))
            bad += not r.get("ok")
        time.sleep(0.02)
    return n + 1, ok, bad


def world_matrix(x, y, z, yaw=0.0):
    """16 floats: rotation about +Y by yaw degrees (+90 turns +X to -Z, objects_place / base_edit convention), position."""
    c, s = math.cos(math.radians(yaw)), math.sin(math.radians(yaw))
    return [c, 0.0, -s, 0.0, 0.0, 1.0, 0.0, 0.0, s, 0.0, c, 0.0, float(x), float(y), float(z), 1.0]


def obj_glide(link, oid, delta, seconds=3.0, hz=30, any_class=False):
    """Streams `obj move` from the object's current matrix to + delta (fire-and-forget at hz); returns
    {sent, ok, coalesced, errors, first_error}."""
    g = link.obj_get(oid)
    if not g.get("found"):
        return {"sent": 0, "ok": 0, "coalesced": 0, "errors": 1, "first_error": g.get("error", "not found")}
    xf = list(g["xf"])
    n = max(1, int(hz * seconds))
    stats = {"sent": n + 1, "ok": 0, "coalesced": 0, "errors": 0, "first_error": None}

    def count(rs):
        for r in rs:
            if r.get("coalesced"):
                stats["coalesced"] += 1
            elif r.get("ok"):
                stats["ok"] += 1
            else:
                stats["errors"] += 1
                stats["first_error"] = stats["first_error"] or r.get("error")
    t0 = time.time()
    for i in range(n + 1):
        f = i / n
        m = xf[:12] + [xf[12] + delta[0] * f, xf[13] + delta[1] * f, xf[14] + delta[2] * f, 1.0]
        link.obj_move(oid, m, any_class, wait=False)
        count(link.drain())
        time.sleep(max(0.0, t0 + (i + 1) / hz - time.time()))
    end = time.time() + 3
    while stats["ok"] + stats["coalesced"] + stats["errors"] < n + 1 and time.time() < end:
        count(link.drain(0.2))
        time.sleep(0.02)
    return stats


def frame_rate(link, w, hz, seconds):
    """`frame` at hz for seconds (one in flight); returns {frames, errors, ms_avg, ms_max, copy_ms_avg, bytes_avg, gaps}."""
    got, errs, ms, copy, size, gaps = 0, 0, [], [], [], 0
    t0 = time.time()
    last = None
    i = 0
    while time.time() - t0 < seconds:
        r = link.cmd("frame %d" % w, timeout=5.0)
        if r.get("ok"):
            got += 1
            ms.append(r["ms"])
            copy.append(r.get("copy_ms", 0))
            size.append(r.get("bytes", 0))
            if last is not None and r["seq"] != last + 1:
                gaps += 1
            last = r["seq"]
        else:
            errs += 1
        i += 1
        time.sleep(max(0.0, t0 + i / hz - time.time()))

    def avg(v):
        return round(sum(v) / len(v), 2) if v else None
    return {"frames": got, "errors": errs, "seconds": round(time.time() - t0, 1), "ms_avg": avg(ms),
            "ms_max": max(ms) if ms else None, "copy_ms_avg": avg(copy), "bytes_avg": avg(size), "seq_gaps": gaps}


def _file_sha1(path):
    import hashlib
    h = hashlib.sha1()
    try:
        with open(path, "rb") as f:
            for b in iter(lambda: f.read(1 << 20), b""):
                h.update(b)
    except OSError:
        return None
    return h.hexdigest()


def run_plan(link, plan, phase="reload", wait=30.0, log=print):
    """L1c: send the commands of one phase of a sync plan (tools/editor/sync_plan.py). Returns [(command, reply, status)]
    (status = the last `reload status` for waited reloads); stops at the first failed command. A command with "unless" (RL-7: the
    running game holds that file live) is not sent when every file it names has its sha1 now, after the install: its reply is
    {"ok": true, "skipped": ...}. One with "optional" (it takes away what may be gone already) may be refused: the plan goes on."""
    done = []
    for c in plan.get("commands", []):
        if c.get("phase", "reload") != phase:
            continue
        line = c["cmd"]
        if c.get("unless") and all(_file_sha1(u["file"]) == u["sha1"].lower() for u in c["unless"]):
            r = {"ok": True, "skipped": "the running game holds the installed bytes already (live)"}
            done.append((line, r, None))
            log(json.dumps({"cmd": line, "ok": True, "reply": r}))
            continue
        if line.startswith("reload locations ") and c.get("wait") and wait > 0:
            r, st = link.reload_locations(line[len("reload locations "):], wait)
        elif line.startswith("world "):
            r, st = link.world(line[len("world "):]), None
        else:
            r, st = link.cmd(line, timeout=20.0), None
        if c.get("optional") and not r.get("ok"):
            r = {"ok": True, "skipped": str(r.get("error", "refused"))}
        done.append((line, r, st))
        log(json.dumps({"cmd": line, "ok": r.get("ok"), "reply": r, **({"status": st} if st else {})}))
        if not r.get("ok") or (st is not None and st.get("pending", 0) != 0):
            break
    return done


def dll_answers(command, port=None, token=None, timeout=3.0):
    """O6d: does the running game's DLL do the `world` sub-command `command` (e.g. "lights")? Asks `world <command> status`,
    which is ok only when the DLL has the command and its ini gate is on. False without a game, link or such a DLL (an older
    DLL replies "unknown command"). sync_plan asks this before it plans `world lights` instead of a restart."""
    try:
        link = GameLink(port, token, "sync_plan", quiet=True, timeout=timeout)
    except (Unreachable, OSError, ValueError, KeyError):
        return False
    try:
        r = link.world(command + " status", timeout=timeout + 5.0)
        return bool(r.get("ok")) and r.get("cmd") == command + " status"
    except (Unreachable, OSError, ValueError):
        return False
    finally:
        link.close()


def restream_answers(port=None, token=None, timeout=3.0):
    """LT-5: does the running game's DLL do `lt restream` with its write gate on? Asks `lt restream` without patches: a DLL that has
    it answers its usage error (or the gate's), an older one the probe's "usage: lt list | lt probe ..." error."""
    try:
        link = GameLink(port, token, "sync_plan", quiet=True, timeout=timeout)
    except (Unreachable, OSError, ValueError, KeyError):
        return False
    try:
        r = link.cmd("lt restream", timeout=timeout + 5.0)
        return "lt restream" in str(r.get("error", "")) and "apply=1" not in str(r.get("error", ""))
    except (Unreachable, OSError, ValueError):
        return False
    finally:
        link.close()


def navreload_answers(port=None, token=None, timeout=3.0):
    """LT-6R: does the running game's DLL do `navreload` ONE TILE AT A TIME? Asks `navreload status`: only a DLL with the sequential
    reload answers it ({"ok", "pending"}). An older DLL (answers `navreload` with its usage error) retagged all tiles at once, which
    could load a tile twice and crash the cutter code (crash research 2026-10-28), so the plan treats it as having no navreload."""
    try:
        link = GameLink(port, token, "sync_plan", quiet=True, timeout=timeout)
    except (Unreachable, OSError, ValueError, KeyError):
        return False
    try:
        r = link.cmd("navreload status", timeout=timeout + 5.0)
        return bool(r.get("ok")) and "pending" in r
    except (Unreachable, OSError, ValueError):
        return False
    finally:
        link.close()


def settle_answers(port=None, token=None, timeout=3.0):
    """SL: does the running game's DLL do `settle` with [settle_live] enabled=1? Asks `settle reg` (ok only then; an older DLL
    replies "unknown command", a gated one its "settle_live disabled" error)."""
    try:
        link = GameLink(port, token, "sync_plan", quiet=True, timeout=timeout)
    except (Unreachable, OSError, ValueError, KeyError):
        return False
    try:
        r = link.cmd("settle reg", timeout=timeout + 5.0)
        return bool(r.get("ok")) and "edits" in r
    except (Unreachable, OSError, ValueError):
        return False
    finally:
        link.close()


def selftest():
    exe = os.path.join(WS, "build", "mod", "editor_link_test.exe")
    if not os.path.exists(exe):
        print("no %s: run tools\\build-mod.cmd" % exe)
        return 1
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    srv = subprocess.Popen([exe, "--serve", str(port), "tok"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    failed = []

    def check(ok, what):
        print(("pass  " if ok else "FAIL  ") + what)
        if not ok:
            failed.append(what)

    try:
        print(srv.stdout.readline().strip())
        try:
            GameLink(port, "wrong")
            check(False, "wrong token refused")
        except Unreachable:
            check(True, "wrong token refused")
        a = GameLink(port, "tok", "selftest", quiet=True)
        check(a.hello.get("ok") and a.hello.get("proto") == 1, "hello reply %s" % a.hello)
        r = a.cmd("status")
        check(r.get("ok") and r.get("pos") == [1, 2, 3] and r.get("id") == 1, "status via #id")
        check(a.cmd("watch pose 10").get("ok"), "watch pose 10")
        time.sleep(1.0)
        a.drain()
        check(5 <= len(a.events) <= 14 and all(e.get("ev") == "pose" for e in a.events), "pose events in 1 s: %d" % len(a.events))
        check(a.cmd("watch off").get("ok"), "watch off")
        n, ok, bad = sweep(a, (0.0, 0.0, 0.0), 20.0, 5.0, 30, 1.0, 50)
        check(n == 30 and ok == 30 and bad == 0, "30 Hz cam stream: %d sent, %d ok, %d errors" % (n, ok, bad))
        # L1b client helpers: the stub echoes the command line, so this checks the grammar the DLL parses
        def echo(r):
            return r.get("echo")
        check(echo(a.cam_target(1, 2, 3)) == "cam target 1.000 2.000 3.000", "cam_target: position only")
        check(echo(a.cam_target(1, 2, 3, 60.0, None, -20.0, 50.0)) == "cam target 1.000 2.000 3.000 60.000 - -20.000 50.000",
              "cam_target: skipped values become '-'")
        check(echo(a.cam_lookat((0, 0, 0), (10, 0, 0), 50.0)) == "cam lookat 0.000 0.000 0.000 10.000 0.000 0.000 50.000",
              "cam_lookat")
        check(echo(a.ground(10, 20, 30.5, 40)) == "ground 10.00 20.00 30.50 40.00", "ground")
        check(echo(a.world("ghf -10116 1892")) == "world ghf -10116 1892", "world")
        check(not dll_answers("lights", port, "tok"), "dll_answers: the stub has no world_reload, so no `world lights`")
        check(not dll_answers("lights", port, "wrong"), "dll_answers: a refused hello is no")
        check(a.editor("on").get("editor") is True, "editor on")
        # LD-a: the stub echoes the command line, so this checks the grammar the DLL parses (mod/tests/ld_test.cpp parses the same lines)
        check(echo(a.ld_on(hud=0, spawns=0, trains=0, time=0, weather=0, flycam=1, physics=0)) ==
              "ld on hud=0 spawns=0 trains=0 time=0 weather=0 flycam=1 physics=0", "ld on with all seven caps (the editor's line)")
        check(echo(a.ld_on()) == "ld on" and echo(a.ld_on(flycam=False, hud=True)) == "ld on hud=1 flycam=0", "ld on: caps in fixed order")
        check(echo(a.flycam_speed(40)) == "flycam speed 40.0", "flycam speed")
        check(echo(a.ld_set("spawns", True)) == "ld set spawns 1" and echo(a.ld_status()) == "ld status" and echo(a.ld_off()) == "ld off",
              "ld set / status / off")
        check(echo(a.cam_goto(1, 2.5, -3)) == "cam goto 1.000 2.500 -3.000", "cam goto X Y Z")
        check(echo(a.cam_goto(1, 2, 3, 90, -20)) == "cam goto 1.000 2.000 3.000 90.000 -20.000", "cam goto X Y Z YAW PITCH")
        check(echo(a.marker(10, 20, 30)) == "marker 10.000 20.000 30.000" and echo(a.marker(1, 2, 3, 5)) == "marker 1.000 2.000 3.000 5.00" and
              echo(a.marker_off()) == "marker off", "marker X Y Z [R] / off")
        check(echo(a.ld_on(hud=0)) == "ld on hud=0", "ld on (owner for the disconnect check)")
        r, st = a.reload_locations(["island_props", "island_lights"], wait=1.0)
        check(echo(r) == "reload locations island_props island_lights" and echo(st) == "reload status",
              "reload locations + status poll")
        n, ok, bad = glide(a, (0, 0, 0), (200, 0, 0), 1.0, 30, 60.0, 90.0, -25.0, 50.0, 0.12)
        check(n == 31 and ok == 31 and bad == 0, "30 Hz target glide: %d sent, %d ok, %d errors" % (n, ok, bad))
        # D1: canned stub replies (mod/tests/d1_stub.h)
        p = a.pick()
        check(p.get("hit") and p.get("kind") == "object" and p.get("oid") == "63c509f58e48" and len(p.get("pos", [])) == 3,
              "pick at the crosshair: our container")
        check(a.pick(0.1, 0.5).get("kind") == "terrain" and a.pick(0.5, 0.95).get("hit") is False, "pick: terrain, miss")
        check(a.pick(0.9, 0.5).get("loc") == "locations/world_locations/51x49/51x49_house", "pick: vanilla object with its location")
        g = a.obj_get("63c509f58e48")
        check(g.get("found") and len(g.get("xf", [])) == 16 and g.get("route") == "rigid_static", "obj get")
        m = world_matrix(-9815.0, 1177.0, 5292.0, 90.0)
        check(abs(m[2] + 1.0) < 1e-9 and abs(m[8] - 1.0) < 1e-9, "world_matrix: yaw +90 turns +X to -Z")
        mv = a.obj_move("locations/world_locations/jc3mod_island/island_props:63c509f58e48", m)
        check(mv.get("ok") and mv.get("route") == "rigid_static", "obj move (<loc>:<oid> form)")
        g2 = a.obj_get("63c509f58e48")
        check(bool(g2.get("xf")) and abs(g2["xf"][14] - 5292.0) < 1e-3, "obj get returns the moved matrix")
        check(not a.obj_move("000000000bad", m).get("ok") and a.obj_move("000000000bad", m, True).get("route") == "generic",
              "refused class; `any` takes the generic route")
        check(not a.cmd("obj move 63c509f58e48 1 2 3").get("ok"), "obj move needs 16 floats")
        grp = a.obj_move_many([("63c509f58e48", m), ("22c44c0a93ed", world_matrix(9900, 1127, 9140)), ("000000000bad", m)])
        res = grp.get("results", [])
        check(grp.get("n") == 3 and grp.get("moved") == 2 and [r.get("oid") for r in res] == ["63c509f58e48", "22c44c0a93ed",
              "000000000bad"] and not res[2].get("ok"), "batch obj move: 3 objects in one line, per-oid results")
        big = a.obj_move_many([("%012x" % (0x100 + i), m) for i in range(64)])
        check(big.get("n") == 64 and big.get("moved") == 64, "batch of 64 (line %d bytes)" % len(
            "obj move " + " ".join("%012x %s" % (0x100 + i, " ".join("%.6g" % v for v in m)) for i in range(64))))
        check(not a.cmd("obj move " + " ".join("%012x %s" % (i, " ".join("1" for _ in range(16))) for i in range(65))).get("ok"),
              "batch over 64 refused")
        st = obj_glide(a, "63c509f58e48", (30.0, 0.0, 0.0), 1.0, 30)
        check(st["sent"] == 31 and st["ok"] + st["coalesced"] == 31 and st["errors"] == 0, "30 Hz obj glide: %s" % st)
        fr, jpg = a.frame(320)
        check(fr.get("ok") and fr.get("w") == 320 and fr.get("h") == 180 and jpg[:2] == b"\xff\xd8" and len(jpg) == fr["bytes"],
              "frame 320: JPEG %s bytes" % (len(jpg) if jpg else None))
        check(not a.cmd("frame 5000").get("ok"), "frame width out of range refused")
        cam = fr.get("cam") or {}
        check(len(cam.get("xf", [])) == 16 and cam.get("fov_deg") and cam.get("aspect"), "frame reply carries its camera")
        ps = a.pick(0.5, 0.5, None, fr["seq"])
        check(ps.get("kind") == "object" and ps.get("cam", {}).get("seq") == fr["seq"], "pick @SEQ of the frame")
        for _ in range(9):
            a.frame(64)
        check(not a.pick(0.5, 0.5, None, fr["seq"]).get("ok"), "pick @SEQ of a frame 9 frames old refused")
        rate = frame_rate(a, 640, 4, 2.0)
        check(7 <= rate["frames"] <= 9 and rate["errors"] == 0 and rate["seq_gaps"] == 0, "frame at 4 Hz for 2 s: %s" % rate)
        # in-game selection: the stub runs the real sel_state grammar (mod/tests/editor_link_test.cpp StubSel)
        s0 = a.sel_get()["sel"]
        check(s0["items"] == [] and s0["primary"] == -1 and s0["input"] == "fly" and s0["mode"] == "move", "sel get (empty)")
        s1 = a.sel_set(["63c509f58e48:e"])
        check(s1.get("ok") and s1["sel"]["items"][0]["oid"] == "63c509f58e48" and s1["sel"]["items"][0]["editable"] is True, "sel set")
        check(not a.sel_set(["63c509f58e48:e", "22c44c0a93ed:e"]).get("ok"), "sel set with 2 items refused (multi later)")
        check(a.sel_name("63c509f58e48", "Garden chair")["sel"]["items"][0].get("name") == "Garden chair", "sel name")
        check(a.gizmo_mode("scale")["gizmo"]["mode"] == "scale" and a.gizmo_space("local")["gizmo"]["space"] == "local" and
              a.gizmo_snap(0.5, 15, 0.1)["gizmo"]["snap"] == [0.5, 15, 0.1], "gizmo mode / space / snap")
        check(a.sel_get()["sel"]["space"] == "local", "gizmo settings in sel get")
        check(a.obj_hide("63c509f58e48", "22c44c0a93ed").get("n") == 2 and a.obj_show("63c509f58e48").get("ok") and
              not a.cmd("obj hide zzz").get("ok"), "obj hide / show")
        sc = a.obj_scale("63c509f58e48", 2.0)
        check(sc.get("ok") and sc["scale"] == [2, 2, 2] and a.obj_scale("63c509f58e48", 1, 2, 3)["scale"] == [1, 2, 3], "obj scale: uniform + per axis")
        check(not a.obj_scale("63c509f58e48", -1).get("ok"), "obj scale S > 0")
        check(a.sel_clear()["sel"]["items"] == [], "sel clear")
        b = GameLink(port, "tok", "second")
        check(b.cmd("ping").get("ok") and a.cmd("ping").get("ok"), "two sessions")
        a.events.clear()
        check(a.cmd("stub click 0.5 0.5").get("ok"), "stub click")
        ev = b.wait_event("sel_click", 2.0)
        check(ev is not None and ev["items"][0]["oid"] == "63c509f58e48" and ev["items"][0]["kind"] == "object" and ev["add"] is False,
              "sel_click event pushed to the other session: %s" % ev)
        a.cmd("stub key redo")
        a.cmd("stub input mouse")
        k = b.wait_event("key", 2.0)
        i = b.wait_event("input", 2.0)
        check(k and k["action"] == "redo" and i and i["mode"] == "mouse", "key + input events")
        a.cmd("stub click 0.1 0.5")
        check(b.wait_event("sel_click", 2.0)["items"] == [], "terrain click = sel_click with no items")
        a.close()
        b.close()
        time.sleep(0.3)
    finally:
        srv.stdin.close()
        try:
            out = srv.communicate(timeout=5)[0]
        except subprocess.TimeoutExpired:
            srv.kill()
            out = ""
    check("camera owner lost" in out, "server handed the camera back when the streaming session closed")
    check("editor owner lost" in out, "server restored editor mode when its owner session closed")
    check("ld owner lost" in out, "server ended level design mode when its owner session closed")
    print("ALL PASS" if not failed else "FAILED: %d" % len(failed))
    return 1 if failed else 0


def main(argv):
    args = list(argv)
    port = opt(args, "--port", None, int)
    token = opt(args, "--token")
    name = opt(args, "--name", "game_link")
    if not args:
        print(__doc__)
        return 1
    c = args.pop(0)
    if c == "selftest":
        return selftest()
    try:
        if c == "info":
            info = read_link_file()
            info["pid_alive"] = pid_alive(int(info.get("pid", 0)))
            print(json.dumps(info))
            return 0 if info["pid_alive"] else 2
        if c == "send":
            link = GameLink(port, token, name)
            print(json.dumps(link.hello))
            rc = 0
            for line in args:
                r = link.cmd(line)
                print(json.dumps(r))
                rc |= 0 if r.get("ok") else 1
            link.close()
            return rc
        if c == "watch":
            hz = int(args[0]) if args else 10
            seconds = float(args[1]) if len(args) > 1 else 3.0
            link = GameLink(port, token, name, quiet=True)
            if not link.cmd("watch pose %d" % hz).get("ok"):
                return 1
            t0 = time.time()
            while time.time() - t0 < seconds:
                link.drain(0.1)
                time.sleep(0.05)
            n = len(link.events)
            for e in link.events[:2] + link.events[-1:]:
                print(json.dumps({k: e.get(k) for k in ("ev", "frames", "pos", "camera")}))
            print(json.dumps({"events": n, "rate_hz": round(n / seconds, 1)}))
            link.close()
            return 0 if n else 1
        if c == "glide":
            seconds = opt(args, "--seconds", 6.0, float)
            hz = opt(args, "--hz", 30, int)
            dist = opt(args, "--dist", 60.0, float)
            yaw = opt(args, "--yaw", 0.0, float)
            pitch = opt(args, "--pitch", -25.0, float)
            fov = opt(args, "--fov", 50.0, float)
            tau = opt(args, "--tau", 0.12, float)
            v = [float(x) for x in args[:6]]
            link = GameLink(port, token, name, quiet=True)
            n, ok, bad = glide(link, v[:3], v[3:], seconds, hz, dist, yaw, pitch, fov, tau)
            print(json.dumps({"sent": n, "ok": ok, "errors": bad, "seconds": seconds, "hz": hz}))
            link.close()
            return 0 if ok == n else 1
        if c == "target":
            v = [None if x == "-" else float(x) for x in args]
            link = GameLink(port, token, name, quiet=True)
            print(json.dumps(link.cam_target(*v)))
            print("camera stays ours until Enter / session end")
            input()
            link.close()
            return 0
        if c == "ground":
            link = GameLink(port, token, name)
            r = link.ground(*[float(x) for x in args])
            print(json.dumps(r))
            link.close()
            return 0 if r.get("ok") else 1
        if c == "world":
            link = GameLink(port, token, name)
            r = link.world(" ".join(args))
            print(json.dumps(r))
            link.close()
            return 0 if r.get("ok") else 1
        if c == "reload":
            wait = opt(args, "--wait", 0.0, float)
            link = GameLink(port, token, name)
            r, st = link.reload_locations(args, wait)
            print(json.dumps(r))
            if st:
                print(json.dumps(st))
            link.close()
            return 0 if r.get("ok") and (not st or st.get("pending") == 0) else 1
        if c == "sync":
            phase = opt(args, "--phase", "reload")
            wait = opt(args, "--wait", 30.0, float)
            dry = flag(args, "--dry-run")
            plan = json.load(open(args[0], encoding="utf-8"))
            if dry:
                for cm in plan.get("commands", []):
                    if cm.get("phase", "reload") == phase:
                        print(json.dumps({"cmd": cm["cmd"], "wait": bool(cm.get("wait"))}))
                return 0
            link = GameLink(port, token, name)
            done = run_plan(link, plan, phase, wait)
            link.close()
            ok = all(r.get("ok") and (st is None or st.get("pending", 0) == 0) for _, r, st in done)
            n = sum(1 for cm in plan.get("commands", []) if cm.get("phase", "reload") == phase)
            print(json.dumps({"phase": phase, "sent": len(done), "of": n, "ok": ok and len(done) == n,
                              "skipped": sum(1 for _, r, _ in done if r.get("skipped")),
                              "restart": [r["path"] for r in plan.get("restart", [])],
                              "deferred": len(plan.get("deferred", []))}))
            return 0 if ok and len(done) == n else 1
        if c == "editor":
            keep = flag(args, "--keep")
            link = GameLink(port, token, name)
            r = link.editor(args[0] if args else "status")
            print(json.dumps(r))
            if keep and r.get("ok"):
                print("--keep: editor mode lasts until Enter (then this session ends and the game is restored)")
                input()
            link.close()
            return 0 if r.get("ok") else 1
        if c == "ld":
            keep = flag(args, "--keep")
            link = GameLink(port, token, name)
            r = link.cmd("ld " + " ".join(args if args else ["status"]))
            print(json.dumps(r))
            if keep and r.get("ok"):
                print("--keep: level design lasts until Enter (then this session ends and the DLL ends the mode)")
                input()
            link.close()
            return 0 if r.get("ok") else 1
        if c in ("flycam", "marker", "cam-goto"):
            link = GameLink(port, token, name)
            r = link.cmd(("cam goto" if c == "cam-goto" else c) + " " + " ".join(args))
            print(json.dumps(r))
            link.close()
            return 0 if r.get("ok") else 1
        if c == "pick":
            link = GameLink(port, token, name, quiet=True)
            seq = int(args.pop()[1:]) if args and args[-1].startswith("@") else None
            v = [float(x) for x in args]
            r = link.pick(*(v + [None] * (3 - len(v))), seq=seq) if v else link.pick(seq=seq)
            print(json.dumps(r))
            link.close()
            return 0 if r.get("ok") else 1
        if c in ("sel", "gizmo"):
            events = opt(args, "--events", 0.0, float)  # keep the session open this long and print pushed events
            link = GameLink(port, token, name, quiet=True)
            r = link.cmd(c + " " + " ".join(args if args else ["get"]))
            print(json.dumps(r))
            end = time.time() + events
            while time.time() < end:
                e = link.wait_event_any(end - time.time())
                if e:
                    print(json.dumps(e))
            link.close()
            return 0 if r.get("ok") else 1
        if c == "events":
            seconds = float(args[0]) if args else 10.0
            link = GameLink(port, token, name, quiet=True)
            end = time.time() + seconds
            n = 0
            while time.time() < end:
                e = link.wait_event_any(end - time.time())
                if e and e.get("ev") != "pose":
                    print(json.dumps(e))
                    n += 1
            link.close()
            print(json.dumps({"events": n, "seconds": seconds}))
            return 0
        if (c == "obj" and args and args[0] in ("hide", "show", "scale", "damage")) or c == "lt":
            link = GameLink(port, token, name, quiet=True)
            r = link.cmd(c + " " + " ".join(args if args else ["list"]))
            print(json.dumps(r))
            link.close()
            return 0 if r.get("ok") else 1
        if c == "obj":
            any_class = flag(args, "--any")
            seconds = opt(args, "--seconds", 3.0, float)
            hz = opt(args, "--hz", 30, int)
            sub = args.pop(0) if args else ""
            link = GameLink(port, token, name, quiet=True)
            if sub == "get" and len(args) == 1:
                r = link.obj_get(args[0])
            elif sub == "move" and len(args) == 18 and args[1] == "--xf":
                r = link.obj_move(args[0], [float(x) for x in args[2:18]], any_class)
            elif sub == "move" and len(args) in (4, 5):
                r = link.obj_move(args[0], world_matrix(*[float(x) for x in args[1:]]), any_class)
            elif sub == "glide" and len(args) == 4:
                r = obj_glide(link, args[0], [float(x) for x in args[1:4]], seconds, hz, any_class)
                r["ok"] = r["errors"] == 0
            else:
                print("usage: obj get OID | obj move OID X Y Z [YAW] [--any] | obj move OID --xf 16 floats | "
                      "obj glide OID DX DY DZ [--seconds S] [--hz N]")
                link.close()
                return 1
            print(json.dumps(r))
            link.close()
            return 0 if r.get("ok") else 1
        if c == "frame":
            out = opt(args, "--out")
            hz = opt(args, "--hz", 0.0, float)
            seconds = opt(args, "--seconds", 60.0, float)
            w = int(args[0]) if args else 640
            link = GameLink(port, token, name, quiet=True)
            if hz > 0:
                r = frame_rate(link, w, hz, seconds)
                r["ok"] = r["errors"] == 0
            else:
                r, jpg = link.frame(w)
                if jpg is not None and out:
                    with open(out, "wb") as f:
                        f.write(jpg)
                    r["out"] = out
                r = {k: v for k, v in r.items() if k != "jpg_b64"}
            print(json.dumps(r))
            link.close()
            return 0 if r.get("ok") else 1
        if c == "sweep":
            radius = opt(args, "--radius", 40.0, float)
            height = opt(args, "--height", 15.0, float)
            hz = opt(args, "--hz", 30, int)
            seconds = opt(args, "--seconds", 6.0, float)
            fov = opt(args, "--fov", 50.0, float)
            keep = flag(args, "--keep")
            t = tuple(float(v) for v in args[:3])
            link = GameLink(port, token, name, quiet=True)
            n, ok, bad = sweep(link, t, radius, height, hz, seconds, fov)
            print(json.dumps({"sent": n, "ok": ok, "errors": bad, "seconds": seconds, "hz": hz}))
            if keep:
                print("--keep: holding the session (camera stays ours) until Enter")
                input()
            link.close()
            return 0 if ok == n else 1
    except Unreachable as e:
        print(json.dumps({"ok": False, "error": str(e)}))
        return 2
    print("unknown command %r" % c)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
