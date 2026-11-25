"""Game harness client: start/stop Just Cause 3 and drive it through the mod's [harness] pipe (docs/harness.md).

Usage (from anywhere): python workspace/tools/game.py <command> [...]
  start [--timeout S] [--autoclose MIN] [--SWITCH on|off ...] [--weather W]
                                 launch through Steam (uses the Steam launch options), wait until the player is in the world
                                 and the PDA's map movie has loaded (at most 120 s; a timeout is only reported);
                                 records the pid (build/harness_game.json) and arms the DLL's idle auto-close: the game
                                 closes itself after MIN (default 10, 0 = off) minutes without harness commands, unless
                                 someone is playing it (focused + input). Protects OLED screens from forgotten sessions.
                                 Switches (see below) are sent as soon as the pipe answers. A game this command launches
                                 gets --background on (sound stays on: the editor starts the game this way) unless given otherwise; a running one only what is given.
  start ... [--saves-backup NAME]  also: copy the Saves folder to build/rev_backup/saves_<date>_NAME/ right before the launch
  stop [--force] [--timeout S] [--if-started] [--saves-restore]
                                 close the game window (WM_CLOSE), kill it if it is still running after the timeout;
                                 --if-started: only if this harness started the running game (the SessionEnd hook);
                                 --saves-restore: once it has exited, put back the copy `start --saves-backup` took for THIS game
                                 (the test's saves are kept in saves_after_NAME/; refuses an old / foreign / already restored copy)
  slot status | acquire WP [--wait S] [--priority N] [--allow-running] | release WP [--note T] [--force]
  slot grant WP [--ttl S] | ungrant | freeze REASON | unfreeze | enforce on|off | force-release [REASON]
                                 the single game slot as a lease (docs/harness.md "Game slot lease"): FIFO queue, the owner is the
                                 calling Claude session (nearest claude.exe ancestor), so it lapses with the session; acquire checks
                                 freeze + game closed and reports whether dropzone / jc3mod.ini changed since the last release;
                                 --wait S blocks up to S seconds (run it with run_in_background); `enforce on` makes start / stop /
                                 restart / run (not `stop --if-started`) require the lease. Exit 0 granted, 1 busy / refused / timeout
  saves status | backup NAME | restore [--force] [--include-profile]   the Saves copy by itself (restore = the recorded backup, now; the profile files the game rewrites at every launch stay as they are unless --include-profile)
  waitfor FILE REGEX [--fail REGEX] [--timeout S] [--interval S] [--from-end]
                                 block until REGEX matches a line of FILE (a log): replaces `until grep -q ..; do sleep N; done`;
                                 {"ok": true, "line"} / {"ok": false, "why": "fail pattern" | "timeout"}
  hold [MIN]                    keep `stop --if-started` (the SessionEnd hook) away for MIN (30) minutes; `start` sets it;
                                 0 ends it. The DLL's idle auto-close still closes a forgotten game
  restart [--timeout S]          stop, then start
  status                         pid, frames presented, player position, teleport state, focus
  tp X Y Z [HEADING] [--mode load|fast|instant] [--heading DEG] [--no-wait] [--timeout S] [--float | --land [--land-timeout S]]
  tp f5 | tp 1..4                a [teleport] slot from the game's jc3mod.ini, by key name or number
                                 load (default): streamed in, placed exactly on foot facing HEADING (0 = north, 90 = east)
                                 fast: the game's fast travel (heli drop 335 m south, 500 m up); instant: same-frame hop
                                 within 300 m, no fade/load screen (farther: runs as load)
                                 waits until the player is within 30 m (horizontal) of the arrival point and frames advance
                                 --float: gravity off first, so a Y in the air keeps the player there
                                 --land: Y is only an estimate of the ground. Gravity off, held 40 m above it until the `ground` ray
                                 reports the real terrain collision (src ray, twice in a row; a freshly streamed area has none for
                                 10+ s), then placed 1 m above the ray hit and gravity back on; checks he stands (docs/harness.md)
  cam fixed X Y Z YAW PITCH [FOV]      free camera (degrees; yaw 0 = north = -Z, 90 = east; pitch + = up)
  cam orbit YAW PITCH DIST [HEIGHT [FOV]]  camera follows the player: looks along YAW/PITCH at HEIGHT (1.6) m above him
  cam look X Y Z TX TY TZ [FOV]  cam fixed at X Y Z aimed at TX TY TZ (yaw/pitch computed here; keep FOV >= 8)
  cam off                        the game's camera again
  cam goto X Y Z [YAW PITCH]     LD-a: instant camera move (no smoothing, Y = absolute world height); in level design with the
                                 fly camera the camera jumps and Rico follows; without it Rico jumps (tp instant / load)
  ld on [CAP=0|1 ...] | ld off | ld set CAP 0|1 | ld status
                                 LD-a: level design mode, CAP = hud spawns trains time weather flycam (1 = the game's own,
                                 defaults all 0 and flycam 1); needs [level_design] enabled=1. Pipe commands are not owned:
                                 `ld off` ends it (over the editor link the owning session's disconnect ends it)
  flycam speed M_S | flycam on|off   LD-a: fly speed (Shift = x [level_design] boost, Alt x0.25); flycam on|off = ld set flycam 1|0
  marker X Y Z [R] | marker off  LD-a: red ring (radius R, default 3 m) drawn at that world point
  sel set PRIMARY OID[:e|s] | sel clear | sel get | sel name OID TEXT...
  gizmo mode move|rotate|scale | gizmo space world|local | gizmo snap MOVE_M ROT_DEG SCALE_STEP
                                 in-game selection (docs/harness.md "In-game selection"): the mirror of the editor's selection
                                 (one item today) and the gizmo settings; `status` / `sel get` show items, mode, space, input
  obj hide|show OID... | obj scale OID S   live hide / show / scale (render + collision off / on; scale: render only)
  obj damage OID [AMOUNT|kill|state] [TYPE] [armor]   test helper: damage a placed object through the engine's hit path
                                 (CRigidObject / CDamageController OnDamage; kill = until its damage chain is destroyed): chaos
                                 rewards and liberation fire; prints the damage chain before / after
  fpv status | fpv probe [TARGET]   FPV drones ([fpv] enabled=1; docs/harness.md "FPV drones"): TARGET = npcs id | npc:N | OID,
                                 none = the newest drone spawned with spawn at ... v2900_drone_eden_gruntdrone; probe = read-only dump
  fpv cam|fly|hold|kamikaze [TARGET] [fwd=M up=M tilt=DEG fov=DEG roll=0|1 stab=0|1|-1] | fpv set OPTS | fpv off
                                 look through / fly the drone (Rico parked); keys WASD QE Space Ctrl, mouse, LMB fire, F boom,
                                 H fly/hold, End exit
  fpv gun on|off | fpv fire [on|off|ms N] | fpv boom   drone gun (aim = camera centre) / scripted trigger / detonate now
  fpv launch [grunt|elite|transport|bh]   spawn a drone in front of Rico and fly it (W/S/A/D tilt, mouse X turn, mouse Y camera)
  fpv input [pitch V] [roll V] [yaw V] [coll V] [ms N] | fpv input clear   scripted sticks (-1..1) for tests
  lt list | lt probe X Z [LOD]   LT-0 read-only live terrain probe ([live_terrain] enabled=1); check: tools/re/lt_probe_check.py
  gravity off|on|game|SCALE      player gravity held at SCALE x default every frame (off = 0); game = the game's own
  time HOURS [run] | time run    time of day (14.5 or 14:30); held there (clock stopped) unless "run"; waits until the
                                 game reports it. "time run" lets the clock go again. status shows "time"
  shot [--scale N] [--out PATH]  screenshot (PNG) of the next presented frame; prints the path
  reload terrain|locations       same as F9 / F10 (prints the log lines of the next few seconds)
  probe                          location probe (Numpad 0) for [location_reload] probe; prints its log lines
  dump                           terrain patch status dump (F11); prints its log lines
  spawn 1..4                     [npc_spawn] slot
  navprobe                       loaded navmesh tiles: uid, boundary edges, streaming-set connection counts
  navcut                         navmesh cutter state per loaded tile (cut faces vs the instance's owned faces)
  aiprobe [--pretty]             AI traffic state: traffic zones, road obstacle occupants (pending / on a road), air splines, the ambient
                                 spawner's water roads / points and active land / sea / air vehicles with positions (docs/research/R4c.md)
  npcs [clear]                   NPCs spawned so far: class, alive, position (clear: forget them)
  map open|close|status         PDA map (comm link, map tab); open/close wait until it is shown/gone
  map goto X Z [ZOOM]            center the open map on world X Z; ZOOM = snap point 0 (far) .. 6 (close); waits for the move
  map zoom ZOOM                  zoom the open map round its center (status: visible, center X/Z, scale, zoom, selected province index)
  map select X Z                 hover world X Z once, as the mouse does (CCommMapUI::SelectProvinceRegion); waits for it; reply: province index
  map waypoint [clear]           set the user waypoint under the map centre, as a click does (map goto first), or clear it
  overlay on|off                 coords overlay (with the command history in the top-right corner)
  Switches, each on|off (also as start options, e.g. start --sound on --fog off):
  history on|off                 last 10 harness commands, top right (hidden with the overlay too)
  background on|off              keep running (simulation + rendering) when the window loses focus; keys typed elsewhere
                                 still don't reach the game
  sound on|off                   game audio (mutes the game's Windows audio sessions)
  fog on|off                     the game's distance + height fog (zero anyway in clear weather)
  haze on|off                    blue distance haze (atmospheric scattering); off also blacks out the sky
  foliage on|off                 tree/bush/grass leaves and trunks (render only; collision stays)
  invisible on|off               hide the player model (camera shots)
  god on|off                     player invulnerable (health kept full), no heat, hostile AI stops targeting him
  heat 0..5                      test helper: set the heat level (CHeatManager::SetHeat_ThreadSafe, as AISetHeatLevel)
  weather clear|rain|snow|game   force the weather (instant); game = the weather system's own again
  mark TEXT                      writes "harness: mark TEXT" into jc3mod.log
  log [--tail N]                 last N lines of jc3mod.log (default 40)
  wait [--frames N] [--timeout S]  wait until N more frames are presented (default 30)
  send LINE                      raw pipe command; prints the JSON reply
  run FILE [--keep-going]        one game.py command per line (without "game.py"; # comments, "sleep S" pauses);
                                 echoes each line, stops at the first failing one unless --keep-going; exit code of the
                                 last failure (0 if all passed)
Options for commands that print log lines: --log S (seconds to collect, default 3).
Exit code: 0 ok, 1 command failed, 2 game/pipe not reachable.
Environment: JC3MOD_LINK=tcp sends every command over the [editor_link] TCP channel (tools/game_link.py: link file, token
hello, one session per process) instead of the harness pipe; same commands and replies (one dispatcher in the DLL). Needs
[editor_link] enabled=1; `shot` still needs [harness] enabled=1 (its Present hook). JC3MOD_LINK_FILE=PATH: another link file
(offline tests against the stub server).
"""
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time

GAME = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
INI = os.path.join(GAME, "jc3mod.ini")
LOG = os.path.join(GAME, "jc3mod.log")
EXE = "JustCause3.exe"
APP_ID = 225540
LOG_ARCHIVE = os.path.join(GAME, "workspace", "build", "logs")  # earlier runs' logs (archive_logs)
MARKER = os.path.join(GAME, "workspace", "build", "harness_game.json")  # pid of the game `start` launched


class Unreachable(Exception):
    pass


def ini_value(section, key, default=""):
    sec = None
    try:
        lines = open(INI, encoding="utf-8", errors="replace").read().splitlines()
    except OSError:
        return default
    for line in lines:
        s = line.strip()
        if s.startswith("["):
            sec = s[1:s.find("]")].strip().lower()
        elif sec == section and "=" in s and not s.startswith(";"):
            k, v = s.split("=", 1)
            if k.strip().lower() == key:
                return v.strip()
    return default


class Pipe:
    def __init__(self, timeout=5.0):
        name = os.environ.get("JC3MOD_PIPE") or ini_value("harness", "pipe", "jc3mod")  # env: offline tests
        path = r"\\.\pipe" + "\\" + name
        end = time.time() + timeout
        while True:
            try:
                self.f = open(path, "r+b", buffering=0)
                return
            except OSError as e:
                if time.time() > end:
                    raise Unreachable(f"cannot open {path} ({e}); game not running or [harness] enabled=0")
                time.sleep(0.2)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.f.close()

    def cmd(self, line):
        self.f.write((line + "\n").encode("utf-8"))
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = self.f.read(65536)
            if not chunk:
                raise Unreachable("pipe closed")
            buf += chunk
        return json.loads(buf.decode("utf-8"))


def send(line, timeout=5.0):
    if link_mode() == "tcp":
        return link_send(line, timeout)
    with Pipe(timeout) as p:
        return p.cmd(line)


def link_mode():
    return os.environ.get("JC3MOD_LINK", "pipe").strip().lower()


_link = [None]
LINK_REPLY_TIMEOUT = {"shot": 60.0, "world": 30.0, "reload": 15.0, "tp": 15.0}


def link_send(line, timeout=5.0):
    """JC3MOD_LINK=tcp: one command over the editor link. Connecting is retried until `timeout` (like the pipe's open); a
    command already sent is never re-sent (a lost reply raises Unreachable, as a closed pipe does)."""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import game_link
    end = time.time() + timeout
    while _link[0] is None:
        try:
            lf = os.environ.get("JC3MOD_LINK_FILE")           # offline tests: a stub server's link file
            info = game_link.read_link_file(lf) if lf else {}
            _link[0] = game_link.GameLink(info.get("port"), info.get("token"), name="game.py", timeout=5.0)
        except (game_link.Unreachable, OSError, ValueError, KeyError) as e:
            if time.time() > end:
                raise Unreachable(f"editor link: {e}; game not running or [editor_link] enabled=0")
            time.sleep(0.2)
    try:
        return _link[0].cmd(line, timeout=LINK_REPLY_TIMEOUT.get(line.split(" ", 1)[0], 10.0))
    except (game_link.Unreachable, OSError, ValueError) as e:
        _link[0].close()
        _link[0] = None
        raise Unreachable(f"editor link: {e or type(e).__name__}")


def game_pid():
    out = subprocess.run(["tasklist", "/fi", f"imagename eq {EXE}", "/fo", "csv", "/nh"], capture_output=True, text=True).stdout
    m = re.search(r'"%s","(\d+)"' % re.escape(EXE), out, re.I)
    return int(m.group(1)) if m else None


def log_size():
    try:
        return os.path.getsize(LOG)
    except OSError:
        return 0


def log_since(offset):
    try:
        with open(LOG, "rb") as f:
            f.seek(offset)
            return f.read().decode("utf-8", errors="replace")
    except OSError:
        return ""


def wait_status(pred, timeout, what, interval=0.5):
    end = time.time() + timeout
    last = None
    while time.time() < end:
        try:
            last = send("status", timeout=1.0)
            if last.get("ok") and pred(last):
                return last
        except (Unreachable, OSError, ValueError):
            pass
        time.sleep(interval)
    raise TimeoutError(f"timed out after {timeout:.0f} s waiting for {what}; last status: {json.dumps(last)}")


def wait_frames(n, timeout):
    start = send("status")["frames"]
    return wait_status(lambda s: s["frames"] >= start + n, timeout, f"{n} frames")


def opt(args, name, default=None, cast=str):
    if name in args:
        i = args.index(name)
        v = args[i + 1]
        del args[i:i + 2]
        return cast(v)
    return default


def flag(args, name):
    if name in args:
        args.remove(name)
        return True
    return False


def out(reply):
    print(json.dumps(reply))
    return 0 if reply.get("ok") else 1


HOLD_S = 30 * 60  # `stop --if-started` (the SessionEnd hook) leaves a game alone this long after `start` / `hold`


def hold_left():
    """seconds until the hold of the harness-started game ends (0 = none)."""
    try:
        return max(0.0, json.load(open(MARKER)).get("hold_until", 0) - time.time())
    except (OSError, ValueError):
        return 0.0


def hold(minutes):
    """extend (or with 0 end) the hold against `stop --if-started`."""
    try:
        m = json.load(open(MARKER))
    except (OSError, ValueError):
        print("no harness-started game")
        return 1
    m["hold_until"] = time.time() + minutes * 60
    json.dump(m, open(MARKER, "w"))
    print(f"held for {minutes:g} min")
    return 0


def started_pid():
    try:
        return json.load(open(MARKER))["pid"]
    except (OSError, ValueError, KeyError):
        return None


def archive_logs(keep=20):
    """Copy jc3mod.log / jc3mod.prev.log to build/logs before a launch rotates them away (the DLL keeps only one previous
    run), named by their last write time, so an earlier session's exit (quit, auto-close, crash) can still be read."""
    os.makedirs(LOG_ARCHIVE, exist_ok=True)
    for src in (LOG, LOG.replace(".log", ".prev.log")):
        if os.path.exists(src):
            dst = os.path.join(LOG_ARCHIVE, time.strftime("jc3mod_%Y%m%d_%H%M%S.log", time.localtime(os.path.getmtime(src))))
            if not os.path.exists(dst):
                shutil.copy2(src, dst)
    for old in sorted(os.listdir(LOG_ARCHIVE))[:-keep]:
        os.remove(os.path.join(LOG_ARCHIVE, old))


SWITCHES = ("history", "background", "sound", "fog", "haze", "foliage", "invisible", "god")
LAUNCH_DEFAULTS = {"sound": "on", "background": "on"}  # for a game `start` launches itself


def switch_options(args):
    """--SWITCH on|off and --weather W options of start/restart -> {name: value} (removed from args)."""
    got = {}
    for name in SWITCHES + ("weather",):
        v = opt(args, "--" + name)
        if v is not None:
            got[name] = v
    return got


def apply_switches(switches):
    for name, v in switches.items():
        r = send(f"{name} {v}")
        print(f"{name} {v}: {'ok' if r.get('ok') else json.dumps(r)}")


def steam_wait_reason(since=None):
    """Why Steam has not launched the game although it runs: the newest line of its console log about this app, if it says Steam is
    waiting for the user (a Cloud conflict dialog: `LaunchApp waiting for user response to SynchronizingCloud "cloudconflict"`). Else None."""
    path = os.environ.get("JC3_STEAM_LOG") or os.path.join(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"), "Steam", "logs", "console_log.txt")
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 200_000))
            lines = f.read().decode("utf-8", errors="replace").splitlines()
    except OSError:
        return None
    mine = [l for l in lines if f"AppID {APP_ID}" in l and "LaunchApp" in l]
    if mine and "waiting for user response" in mine[-1]:
        if since:                                   # a line from before this launch is somebody else's old dialog
            try:
                if time.mktime(time.strptime(mine[-1][1:20], "%Y-%m-%d %H:%M:%S")) < since - 5:
                    return None
            except ValueError:
                pass
        m = re.search(r'waiting for user response to (\S+) "([^"]*)"', mine[-1])
        return f"Steam is waiting for the user ({m.group(1)} {m.group(2)})" if m else "Steam is waiting for the user"
    return None


MAP_READY_WAIT_S = 120.0     # a game `start` launched
MAP_READY_ATTACH_S = 5.0     # a game that already ran: its map movie has loaded by now, or this session has lost it


def wait_map_ready(limit):
    """The PDA's map movie (ui/comm_map.gfx) loads 0.5-2 s after hud.gfx, and a load-mode teleport in that window loses it for the whole
    session (docs/harness.md "PDA map"). So `start` returns once `map status` says `ready`, and the caller's first tp cannot lose it.
    Returns (state, seconds): "ready", "timeout" (the start goes on all the same) or "no-report" (a DLL older than 801e9108 has no `ready`:
    no wait at all). The game going away meanwhile raises TimeoutError, like the waits before this one."""
    t0 = time.time()
    while True:
        try:
            r = send("map status", timeout=1.0)
        except (Unreachable, OSError, ValueError) as e:
            if not game_pid():
                raise TimeoutError(f"the game went away while waiting for the map movie: {e}")
        else:
            m = r.get("map")
            if not r.get("ok") or not isinstance(m, dict) or "ready" not in m:
                return "no-report", time.time() - t0
            if m["ready"]:
                return "ready", time.time() - t0
        if time.time() - t0 >= limit:
            return "timeout", time.time() - t0
        time.sleep(0.25)


def start(timeout, autoclose, switches=None, saves=None):
    t0 = time.time()
    switches = dict(switches or {})
    pid = game_pid()
    launched = False
    if pid:
        print(f"already running (pid {pid}){' (started by the harness)' if pid == started_pid() else ''}")
        if saves:
            print("saves: the game is already running, no backup taken (stop it, then start --saves-backup NAME)")
    else:
        launched = True
        switches = {**LAUNCH_DEFAULTS, **switches}
        if saves and not saves_backup(saves):
            return 1
        archive_logs()
        os.startfile(f"steam://rungameid/{APP_ID}")
        end = time.time() + 120
        while not (pid := game_pid()):
            why = steam_wait_reason(t0) if time.time() > end - 105 else None      # after 15 s: is a Steam dialog waiting for the user?
            if why:
                raise TimeoutError(f"JustCause3.exe was not launched: {why}. Answer the dialog on the screen (nothing was changed by the harness), then start again")
            if time.time() > end:
                raise TimeoutError("JustCause3.exe did not start within 120 s (Steam not running?)")
            time.sleep(1)
        print(f"started pid {pid} after {time.time() - t0:.0f} s; waiting for the harness and the player")
        os.makedirs(os.path.dirname(MARKER), exist_ok=True)
        json.dump({"pid": pid, "started": time.time(), "hold_until": time.time() + HOLD_S}, open(MARKER, "w"))
        if saves:
            saves_note_pid(pid)
    try:
        send("ping", timeout=max(5.0, timeout - (time.time() - t0)))
    except Unreachable as e:
        raise TimeoutError(str(e))
    apply_switches(switches)
    if pid == started_pid():
        r = send(f"autoclose {autoclose}")
        print(f"auto-close after {autoclose:g} idle minutes" if r.get("ok") and autoclose > 0 else f"auto-close: {json.dumps(r)}")
    s = wait_status(lambda s: s["player"] and not s["teleporting"] and not s["fast_travel_pending"],
                    timeout - (time.time() - t0), "the player")
    f0 = s["frames"]
    s = wait_status(lambda s: s["frames"] > f0 + 30, 60, "frames")
    state, waited = wait_map_ready(MAP_READY_WAIT_S if launched else MAP_READY_ATTACH_S)
    if state == "ready":
        print(f"map: ready after {waited:.1f} s")
    elif state == "timeout":
        print(f"map: the PDA's map movie did not load within {waited:.0f} s: `map open` will not work in this session (the game itself is fine)")
    else:
        print("map: this DLL does not report `ready` (older than 801e9108): not waited for")
    print(f"in game after {time.time() - t0:.0f} s: pos {s.get('pos')}")
    return 0


def stop(force, timeout, if_started=False, saves_restore=False):
    t_stop = time.time()
    pid = game_pid()
    if not pid:
        print("not running")
        return saves_restore_after(None) if saves_restore else 0
    if if_started and pid != started_pid():
        print(f"pid {pid} was not started by the harness; leaving it running")
        return 0
    if if_started and hold_left() > 0:
        # The SessionEnd hook fires when ANY session (or subagent) ends; a test in progress must survive it (user, 2026-10-22).
        # A forgotten game is still closed by the DLL's idle auto-close that `start` arms.
        print(f"held for {hold_left():.0f} more s; leaving it to the DLL's idle auto-close")
        return 0
    if not force:
        try:
            r = send("quit", timeout=2.0)
            print("quit:", json.dumps(r))
        except Unreachable as e:
            print(f"harness unreachable ({e}); killing")
            force = True
    end = time.time() + (0 if force else timeout)
    while time.time() < end and game_pid():
        time.sleep(1)
    if game_pid():
        if not force:
            print(f"still running after {timeout:.0f} s; killing")
        subprocess.run(["taskkill", "/pid", str(pid), "/f"], capture_output=True)
        end = time.time() + 30
        while game_pid() and time.time() < end:
            time.sleep(0.5)
    if not game_pid() and started_pid() == pid:
        os.remove(MARKER)
    print("stopped" if not game_pid() else "STILL RUNNING")
    if game_pid():
        return 1
    return saves_restore_after(pid, t_stop) if saves_restore else 0


def _steam_log(name):
    return os.path.join(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"), "Steam", "logs", name)


def steam_cloud_settle(since, timeout=90.0, appear_s=20.0):
    """Wait for Steam's exit sync of this app to finish uploading before Saves are rewritten. When the game exits Steam runs
    `Starting sync (up,AC Exit,)`, lists `Need to upload file ..` and uploads them (`Upload OK for file ..`) over a few seconds. A
    restore that rewrites those files meanwhile makes Steam upload a mix and lose track of what it synced; the next launch then
    shows a `cloudconflict` dialog (2026-10-30: it did, and every unattended start hung on it). -> {"exit_sync", "complete", "waited_s"}."""
    path = os.environ.get("JC3_STEAM_CLOUD_LOG") or _steam_log("cloud_log.txt")
    t0 = time.time()

    def stamp(line):
        try:
            return time.mktime(time.strptime(line[1:20], "%Y-%m-%d %H:%M:%S"))
        except ValueError:
            return 0.0
    while True:
        try:
            with open(path, "rb") as f:
                f.seek(0, 2)
                f.seek(max(0, f.tell() - 400_000))
                lines = [l for l in f.read().decode("utf-8", errors="replace").splitlines() if f"AppID {APP_ID}" in l]
        except OSError:
            return {"exit_sync": False, "complete": True, "waited_s": 0.0}
        starts = [i for i, l in enumerate(lines) if "Starting sync (up,AC Exit" in l and stamp(l) >= since - 3]
        if starts:
            after = lines[starts[-1]:]
            need = sum(1 for l in after if "Need to upload file" in l)
            done = sum(1 for l in after if "Upload OK for file" in l or "Upload Failure for file" in l)
            finished = any("Upload complete" in l and "build list" not in l for l in after) or (need == 0 and any("Upload complete" in l for l in after)) or (need and done >= need)
            if finished:
                time.sleep(2.0)                                  # Steam writes its cache after the last file
                return {"exit_sync": True, "complete": True, "waited_s": round(time.time() - t0, 1)}
        elif time.time() - t0 > appear_s:                        # no exit sync appeared: Cloud off, or Steam offline
            return {"exit_sync": False, "complete": True, "waited_s": round(time.time() - t0, 1)}
        if time.time() - t0 > timeout:
            return {"exit_sync": bool(starts), "complete": False, "waited_s": round(time.time() - t0, 1)}
        time.sleep(1.0)


def saves_restore_after(pid, since=None):
    """`stop --saves-restore`: after the game has exited. pid=None (it was not running): the recorded backup is restored only
    if its game process is gone, which saves_restore checks. With a real exit the restore first waits for Steam's exit upload."""
    if pid is not None and _rec_load():
        s = steam_cloud_settle(since if since is not None else time.time() - 120)
        print("steam cloud: " + ("exit upload finished" if s["exit_sync"] and s["complete"] else "no exit sync seen" if not s["exit_sync"] else
                                 "exit upload NOT finished after %.0f s, restoring anyway (expect a Cloud dialog at the next start)" % s["waited_s"]) +
              f" ({s['waited_s']} s)")
    return saves_restore(pid, False)


def teleport_target(args):
    """[x, y, z, heading]: X Y Z [HEADING], or an ini slot (posN = X Y Z [HEADING])."""
    if len(args) >= 3:
        v = [float(a) for a in args[:4]]
        return v + [0.0] * (4 - len(v))
    name = args[0].lower() if args else ""
    for i in range(1, 5):
        key = ini_value("teleport", f"key{i}").lower()
        if name in (str(i), key) and key:
            v = [float(a) for a in re.split(r"[\s,;]+", ini_value("teleport", f"pos{i}").strip())[:4]]
            return v + [0.0] * (4 - len(v))
    raise SystemExit(f"tp: need X Y Z [HEADING], a slot number 1..4 or a slot key (e.g. f5); got {args}")


# Fast travel places the player at (x + 15, y + 500, z + 335) for the heli drop (FUN_140a87ce0, docs/teleport.md).
FAST_TRAVEL_OFFSET = (15.0, 335.0)


# --land (first-arrival fall-through, progress-log 2026-10-22 evening): a load tp returns before the freshly streamed area's terrain
# collision exists, so a player placed at "ground + 1 m" drops through it (the atoll needed > 10 s). The Y of the tp is then only an
# estimate: he is held LAND_HOLD_UP_M above it with gravity off, the `ground` ray is polled until it reports src "ray" (the real
# collision; "ghf" = the coarse global heightfield, collision not there yet) twice in a row, and only then is he placed on it.
LAND_HOLD_UP_M = 40.0   # held this far above the estimate while the area streams in (collision popping in never buries him)
LAND_UP_M = 1.0         # placed this far above the ray hit
LAND_POLL_S = 0.5
LAND_TIMEOUT_S = 90.0   # how long the ray may take to hit (first arrival at a far or fresh area: 10-20 s seen)
LAND_AGREE_M = 0.5      # two consecutive ray hits this close = collision settled
LAND_VERIFY_S = 2.5     # after the release he must stand at the ray height; below it he is placed once more (twice at most)
SEA_Y = 1024.0


def ground_ray(x, z):
    """World height of the terrain collision at X/Z from the game's `ground` ray, None while it is only the coarse heightfield."""
    r = send(f"ground {x:g} {z:g}")
    pts = r.get("points") if r.get("ok") else None
    if pts and pts[0].get("src") == "ray" and "y" in pts[0]:
        return float(pts[0]["y"])
    return None


def land(x, z, heading, hint_y=None, timeout=LAND_TIMEOUT_S, mode="instant", say=print):
    """Holds the player (gravity must be off already) until the `ground` ray at X/Z hits, then places him on it
    (max of the ray, sea level and `hint_y`, e.g. a road's height) + LAND_UP_M and gives gravity back.
    Returns {"ok": True, "ground", "y", "waited", "tries"} or {"ok": False, "error", "held": True}: on a timeout he is left held."""
    t0 = time.time()
    end = t0 + timeout
    prev = None
    hit = None
    while time.time() < end:
        try:
            y = ground_ray(x, z)
        except (Unreachable, OSError, ValueError):
            y = None
        if y is not None and prev is not None and abs(y - prev) <= LAND_AGREE_M:
            hit = y
            break
        prev = y
        time.sleep(LAND_POLL_S)
    if hit is None:
        return {"ok": False, "held": True, "waited": round(time.time() - t0, 1),
                "error": f"landing: the terrain collision at {x:g} {z:g} did not load within {timeout:.0f} s; "
                         f"the player is held with gravity off (gravity game releases him)"}
    surface = max(hit, SEA_Y, hint_y if hint_y is not None else SEA_Y)
    for tries in (1, 2, 3):
        r = send(f"tp {x:g} {surface + LAND_UP_M:.2f} {z:g} {mode} {heading:g}")
        if not r.get("ok"):
            return {"ok": False, "error": "landing: placing failed: " + str(r.get("error"))}
        r = send("gravity game")
        if not r.get("ok"):
            return {"ok": False, "error": "landing: gravity game failed: " + str(r.get("error"))}
        time.sleep(LAND_VERIFY_S)
        s = send("status")
        pos = s.get("pos") if s.get("ok") else None
        if pos and pos[1] >= surface - 2.0:
            return {"ok": True, "ground": round(hit, 2), "y": round(float(pos[1]), 2), "waited": round(time.time() - t0, 1), "tries": tries}
        say(f"landing: the player is at y {pos[1] if pos else '?'} below the ground ({surface:.1f}); placing him again")
        send("gravity off")
    return {"ok": False, "error": f"landing: the player kept falling through the ground at {x:g} {z:g}"}


def tp(args):
    mode = opt(args, "--mode", "load")
    heading = opt(args, "--heading", None, float)
    no_wait = flag(args, "--no-wait")
    landing = flag(args, "--land")
    land_timeout = opt(args, "--land-timeout", LAND_TIMEOUT_S, float)
    if landing and (flag(args, "--float") or no_wait):
        raise SystemExit("tp: --land cannot be combined with --float or --no-wait")
    if flag(args, "--float") or landing:
        r = send("gravity off")
        if not r.get("ok"):
            return out(r)
    timeout = opt(args, "--timeout", 180.0, float)
    x, y, z, h = teleport_target(args)
    if heading is not None:
        h = heading
    if landing:
        y += LAND_HOLD_UP_M
    r = send(f"tp {x} {y} {z} {mode} {h}")
    if r.get("fallback"):
        print("tp: " + r["fallback"], file=sys.stderr)
    if r.get("mode") == "flycam":  # LD fly camera on: the camera jumped there, nothing to wait for (--land: ld set flycam 0)
        return out(r)
    if not r.get("ok") or no_wait:
        return out(r)
    t0 = time.time()
    ax, az = (x + FAST_TRAVEL_OFFSET[0], z + FAST_TRAVEL_OFFSET[1]) if mode == "fast" else (x, z)
    near = lambda s: s["player"] and (s["pos"][0] - ax) ** 2 + (s["pos"][2] - az) ** 2 < 30 ** 2
    s = wait_status(lambda s: near(s) and not s["teleporting"], timeout, f"arrival at {ax} {az}")
    f0 = s["frames"]
    s = wait_status(lambda s: s["frames"] > f0 + 30 and not s["teleporting"], 60, "frames after arrival")
    if landing:
        res = land(ax, az, h, timeout=land_timeout, say=lambda m: print(m, file=sys.stderr))
        res["seconds"] = round(time.time() - t0, 1)
        res["pos"] = send("status").get("pos")
        print(json.dumps(res))
        return 0 if res["ok"] else 1
    print(json.dumps({"ok": True, "pos": s["pos"], "seconds": round(time.time() - t0, 1)}))
    return 0


def map_cmd(args):
    r = send("map " + " ".join(args))
    if not r.get("ok") or args[0] == "status":
        return out(r)
    want = {"open": lambda m: m["visible"], "close": lambda m: not m["visible"],
            "select": lambda m: not m.get("selecting"), "waypoint": lambda m: not m.get("selecting")}.get(args[0], lambda m: not m["moving"])
    deadline = time.time() + 15
    while time.time() < deadline:
        wait_frames(10, 10.0)
        r = send("map status")
        if r.get("ok") and want(r["map"]):
            return out(r)
    return out({"ok": False, "error": "map did not reach the requested state", "map": r.get("map")})


def set_time(args):
    """time HOURS [run] | time run: send, then wait until status reports the new time and a few frames passed."""
    if args == ["run"]:
        return out(send("time run"))
    if not args or len(args) > 2 or args[1:] not in ([], ["run"]):
        raise SystemExit("time: need HOURS [run] or run")
    h = args[0]
    if ":" in h:
        hh, mm = h.split(":", 1)
        h = int(hh) + int(mm) / 60
    h = float(h)
    r = send(f"time {h:.4f}" + (" run" if args[1:] else ""))
    if not r.get("ok"):
        return out(r)
    # 24:00 wraps to 0:00 in the game
    close = lambda s: "time" in s and min(abs(s["time"]["hours"] - h), 24 - abs(s["time"]["hours"] - h)) < 0.05
    s = wait_status(close, 10, f"time of day {h:.3f}")
    f0 = s["frames"]
    s = wait_status(lambda s: s["frames"] > f0 + 10, 30, "frames after the time change")
    return out({"ok": True, "time": s["time"]})


def with_log(line, args):
    secs = opt(args, "--log", 3.0, float)
    off = log_size()
    r = send(line)
    if r.get("ok"):
        time.sleep(secs)
        sys.stdout.write(log_since(off))
    return out(r)


def look_at(x, y, z, tx, ty, tz, fov=None):
    """cam fixed arguments for a camera at X Y Z looking at TX TY TZ (yaw 0 = north = -Z, 90 = east = +X; pitch + = up)."""
    dx, dy, dz = tx - x, ty - y, tz - z
    yaw = math.degrees(math.atan2(dx, -dz)) % 360
    pitch = math.degrees(math.atan2(dy, math.hypot(dx, dz)))
    return [x, y, z, round(yaw, 2), round(pitch, 2)] + ([fov] if fov is not None else [])


def run(path, keep_going):
    lines = [(n, l.split("#", 1)[0].strip()) for n, l in enumerate(open(path, encoding="utf-8"), 1)]
    lines = [(n, l) for n, l in lines if l]
    rc = 0
    for i, (n, line) in enumerate(lines):
        print(f"> {line}", flush=True)
        words = line.split()
        if words[0] == "sleep" and len(words) == 2:
            time.sleep(float(words[1]))
            continue
        if words[0] == "run":
            print(f"error: {path}:{n}: run cannot nest", file=sys.stderr)
            return 1
        r = main(words)
        sys.stdout.flush()
        if r:
            rc = r
            print(f"error: {path}:{n} failed (exit {r})", file=sys.stderr)
            if not keep_going:
                stops = [l for _, l in lines[i + 1:] if l.split()[0] == "stop"]
                if stops:  # still close the game (OLED): a failed step must not leave it running
                    print(f"> {stops[-1]}  (after the failure)", flush=True)
                    main(stops[-1].split())
                return r
    return rc


# ---------------------------------------------------------------------------------------------------------------------------
# Game slot lease (docs/harness.md "Game slot lease", docs/research/MCP_tooling.md section 8). The orchestrator's hand-run
# arbitration as code: one lease on build/game_slot.json (atomic mkdir mutex), FIFO queue (priority first), the owner is the
# *session*: the nearest ancestor `claude.exe` of the calling process, so the lease lapses by itself when that session ends or
# crashes. Opt-in: nothing in the existing commands changes unless `slot enforce on` was run.
# ---------------------------------------------------------------------------------------------------------------------------
SLOT_FILE = os.environ.get("JC3_SLOT_FILE") or os.path.join(GAME, "workspace", "build", "game_slot.json")
SLOT_NO_SESSION_TTL_S = 2 * 3600    # an owner whose session process cannot be found lapses this long after its last slot command
SLOT_RESERVE_S = 600                # `slot grant WP` keeps the slot for WP this long
SLOT_OVERDUE_S = 30 * 60            # status flags a lease older than this
SLOT_GATED = ("start", "stop", "restart", "run")


def _proc_table():
    """{pid: (parent pid, exe name)} from a toolhelp snapshot (Windows); {} elsewhere."""
    if os.name != "nt":
        return {}
    import ctypes
    from ctypes import wintypes

    class PE(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD),
                    ("szExeFile", ctypes.c_wchar * 260)]
    k = ctypes.windll.kernel32
    k.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    snap = k.CreateToolhelp32Snapshot(2, 0)
    pe = PE()
    pe.dwSize = ctypes.sizeof(PE)
    table = {}
    ok = k.Process32FirstW(ctypes.c_void_p(snap), ctypes.byref(pe))
    while ok:
        table[pe.th32ProcessID] = (pe.th32ParentProcessID, pe.szExeFile)
        ok = k.Process32NextW(ctypes.c_void_p(snap), ctypes.byref(pe))
    k.CloseHandle(ctypes.c_void_p(snap))
    return table


def _open_process(pid):
    import ctypes
    k = ctypes.windll.kernel32
    k.OpenProcess.restype = ctypes.c_void_p
    return k, k.OpenProcess(0x1000, False, int(pid))          # PROCESS_QUERY_LIMITED_INFORMATION


def pid_alive(pid):
    if not pid:
        return False
    if os.name != "nt":
        try:
            os.kill(int(pid), 0)                              # signal 0 = existence check on POSIX only (on Windows it would kill)
            return True
        except OSError:
            return False
    import ctypes
    k, h = _open_process(pid)
    if not h:
        return False
    code = ctypes.c_ulong()
    ok = k.GetExitCodeProcess(ctypes.c_void_p(h), ctypes.byref(code))
    k.CloseHandle(ctypes.c_void_p(h))
    return bool(ok) and code.value == 259                     # STILL_ACTIVE


def proc_started(pid):
    """creation time of a process (FILETIME as int), 0 when unknown; tells a reused pid from the original process."""
    if os.name != "nt" or not pid:
        return 0
    import ctypes
    k, h = _open_process(pid)
    if not h:
        return 0
    c, e, kt, ut = (ctypes.c_ulonglong() for _ in range(4))
    ok = k.GetProcessTimes(ctypes.c_void_p(h), ctypes.byref(c), ctypes.byref(e), ctypes.byref(kt), ctypes.byref(ut))
    k.CloseHandle(ctypes.c_void_p(h))
    return int(c.value) if ok else 0


def session_pid():
    """The Claude Code session this process belongs to: the nearest ancestor claude.exe. JC3_SLOT_SESSION_PID overrides it
    (tests; 'none' = no session)."""
    v = os.environ.get("JC3_SLOT_SESSION_PID")
    if v is not None:
        return int(v) if v.isdigit() else None
    table, pid, seen = _proc_table(), os.getpid(), set()
    while pid in table and pid not in seen:
        seen.add(pid)
        ppid, name = table[pid]
        if name.lower() == "claude.exe":
            return pid
        pid = ppid
    return None


def _slot_mutex():
    import contextlib

    @contextlib.contextmanager
    def locked():
        d = SLOT_FILE + ".lock"
        os.makedirs(os.path.dirname(SLOT_FILE), exist_ok=True)
        t0 = time.time()
        while True:
            try:
                os.mkdir(d)
                break
            except FileExistsError:
                try:
                    if time.time() - os.path.getmtime(d) > 10:    # a holder died inside the critical section
                        os.rmdir(d)
                except OSError:
                    pass
                if time.time() - t0 > 20:
                    raise TimeoutError("game slot mutex busy (" + d + ")")
                time.sleep(0.02)
        try:
            yield
        finally:
            try:
                os.rmdir(d)
            except OSError:
                pass
    return locked()


def slot_load():
    try:
        with open(SLOT_FILE, encoding="utf-8") as f:
            st = json.load(f)
    except (OSError, ValueError):
        st = {}
    for k, v in (("lease", None), ("queue", []), ("history", []), ("seq", 0), ("frozen", None), ("reserved", None),
                 ("enforce", False), ("last_release", None)):
        st.setdefault(k, v)
    return st


def slot_save(st):
    st["history"] = st["history"][-80:]
    tmp = SLOT_FILE + ".tmp%d" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, indent=1)
    os.replace(tmp, SLOT_FILE)


def _ev(st, what, wp="", note=""):
    st["history"].append({"t": round(time.time(), 1), "ev": what, "wp": wp, "pid": os.getpid(), "note": str(note)[:160]})


def _session_dead(e, now):
    sp = e.get("session_pid")
    if sp:
        if not pid_alive(sp):
            return True
        return bool(e.get("session_t")) and proc_started(sp) != e["session_t"]      # pid reused by another process
    return now - e.get("beat", 0) > SLOT_NO_SESSION_TTL_S


def _slot_clean(st, now):
    ls = st["lease"]
    if ls and _session_dead(ls, now):
        _ev(st, "lease_reclaimed", ls["wp"], "session process %s gone" % ls.get("session_pid"))
        st["lease"] = None
    st["queue"] = [q for q in st["queue"] if pid_alive(q["cli_pid"]) and not _session_dead(q, now)]
    rs = st["reserved"]
    if rs and now - rs["t"] > rs.get("ttl", SLOT_RESERVE_S):
        _ev(st, "reservation_expired", rs["wp"])
        st["reserved"] = None


def _tree_stat(root):
    n = size = newest = 0
    for dp, _dn, fn in os.walk(root):
        for f in fn:
            try:
                s = os.stat(os.path.join(dp, f))
            except OSError:
                continue
            n += 1
            size += s.st_size
            newest = max(newest, s.st_mtime_ns)
    return {"files": n, "bytes": size, "newest": newest}


def slot_fingerprint():
    """What the previous owner left behind: dropzone file count / bytes / newest mtime and the sha1 of jc3mod.ini."""
    import hashlib
    try:
        ini = hashlib.sha1(open(INI, "rb").read()).hexdigest()
    except OSError:
        ini = None
    return {"dropzone": _tree_stat(os.path.join(GAME, "dropzone")), "ini_sha1": ini}


def slot_preconditions(st, allow_running):
    if st["frozen"]:
        return False, {"reason": "slot frozen: " + st["frozen"].get("reason", "")}
    pid = game_pid()
    if pid and not allow_running:
        return False, {"reason": f"the game is running (pid {pid}); stop it first (game.py stop) or pass --allow-running", "game_pid": pid}
    cmd = os.environ.get("JC3_SLOT_PRECHECK")        # optional extra gate: JSON argv, exit 0 = pass
    if cmd:
        try:
            r = subprocess.run(json.loads(cmd), capture_output=True, timeout=60, stdin=subprocess.DEVNULL)
            if r.returncode != 0:
                return False, {"reason": "precheck failed: " + r.stdout.decode("utf-8", "replace")[-160:].strip()}
        except Exception as e:
            return False, {"reason": "precheck error: %r" % (e,)}
    return True, {"game_pid": pid}


def _same_owner(entry, wp, sp):
    return entry["wp"] == wp and entry.get("session_pid") == sp


def slot_try(st, me, enqueue, allow_running):
    """Under the mutex. -> (state, info) with state granted | busy | refused | blocked."""
    now = time.time()
    _slot_clean(st, now)
    wp, sp = me["wp"], me["session_pid"]
    ls = st["lease"]
    if ls and _same_owner(ls, wp, sp):
        ls["beat"] = now
        return "granted", {"note": "already the owner", "since": ls["since"]}
    mine = next((q for q in st["queue"] if _same_owner(q, wp, sp)), None)
    rs = st["reserved"]
    reserved_other = bool(rs and rs["wp"] != wp)
    if not mine and (enqueue or (not ls and not reserved_other)):
        st["seq"] += 1
        mine = dict(me, seq=st["seq"], since=now, beat=now)
        st["queue"].append(mine)
        _ev(st, "queued", wp)
    elif mine:
        mine["beat"] = now
        mine["cli_pid"] = me["cli_pid"]
    st["queue"].sort(key=lambda q: (-q["prio"], q["seq"]))

    def leave():
        if mine in st["queue"] and not enqueue:
            st["queue"].remove(mine)
    pos = st["queue"].index(mine) + 1 if mine in st["queue"] else 0
    if ls:
        leave()
        return "busy", {"owner": {"wp": ls["wp"], "since": ls["since"]}, "position": pos}
    if reserved_other:
        leave()
        return "busy", {"owner": None, "position": pos, "reason": "reserved for %s (slot grant)" % rs["wp"]}
    head_ok = (rs and rs["wp"] == wp) or (st["queue"] and st["queue"][0] is mine)
    if not head_ok:
        leave()
        return "busy", {"owner": None, "position": pos, "reason": "others are queued ahead of you"}
    ok, rep = slot_preconditions(st, allow_running)
    if not ok:
        leave()
        return ("blocked" if enqueue else "refused"), dict(rep, position=pos)
    if mine in st["queue"]:
        st["queue"].remove(mine)
    fp = slot_fingerprint()
    lr = st["last_release"]
    changed = None
    if lr:
        changed = {"since_release_by": lr["wp"], "ini": fp["ini_sha1"] != lr["fp"]["ini_sha1"],
                   "dropzone": fp["dropzone"] != lr["fp"]["dropzone"]}
    st["lease"] = {"wp": wp, "session_pid": sp, "session_t": me["session_t"], "since": now, "beat": now, "cli_pid": me["cli_pid"]}
    st["reserved"] = None if rs and rs["wp"] == wp else st["reserved"]
    _ev(st, "granted", wp)
    return "granted", dict(rep, changed_since_last_release=changed)


def _me(wp, prio=0):
    sp = session_pid()
    return {"wp": wp, "session_pid": sp, "session_t": proc_started(sp) if sp else 0, "cli_pid": os.getpid(), "prio": prio}


def slot_acquire(wp, wait_s, prio, allow_running):
    me = _me(wp, prio)
    t0 = time.time()
    last = None
    while True:
        with _slot_mutex():
            st = slot_load()
            state, info = slot_try(st, me, wait_s > 0, allow_running)
            slot_save(st)
        if state in ("granted", "refused"):
            break
        last = info
        if wait_s <= 0 or time.time() - t0 >= wait_s:
            break
        time.sleep(0.5)
    if state not in ("granted", "refused"):
        with _slot_mutex():                                  # leave the queue on timeout
            st = slot_load()
            st["queue"] = [q for q in st["queue"] if not _same_owner(q, wp, me["session_pid"])]
            _ev(st, "gave_up", wp, "timeout" if wait_s > 0 else "busy")
            slot_save(st)
        state = "timeout" if wait_s > 0 else "busy"
    rep = {"ok": state == "granted", "state": state, "wp": wp, "waited_s": round(time.time() - t0, 1), "session_pid": me["session_pid"]}
    rep.update(info if state != "timeout" else (last or {}))
    return rep


def slot_release(wp, note, force):
    with _slot_mutex():
        st = slot_load()
        _slot_clean(st, time.time())
        ls = st["lease"]
        sp = session_pid()
        if not ls:
            return {"ok": False, "released": False, "error": "the slot is free"}
        if not force and not _same_owner(ls, wp, sp):
            return {"ok": False, "released": False, "error": "%s does not hold the slot (owner: %s)" % (wp, ls["wp"]), "owner": ls["wp"]}
        pid = game_pid()
        st["lease"] = None
        st["last_release"] = {"wp": ls["wp"], "t": round(time.time(), 1), "fp": slot_fingerprint()}
        _ev(st, "force_released" if force else "released", ls["wp"], (note or "") + (" [game still running]" if pid else ""))
        slot_save(st)
    rep = {"ok": True, "released": True, "wp": ls["wp"], "game_running": bool(pid)}
    if pid:
        rep["warning"] = "the game is still running; the next acquire is refused until it is stopped (game.py stop)"
    return rep


def slot_status():
    with _slot_mutex():
        st = slot_load()
        _slot_clean(st, time.time())
        slot_save(st)
    now = time.time()
    ls = st["lease"]
    return {"ok": True, "lease": ls and {"wp": ls["wp"], "session_pid": ls.get("session_pid"), "held_s": round(now - ls["since"]),
                                         "overdue": now - ls["since"] > SLOT_OVERDUE_S},
            "queue": [{"wp": q["wp"], "prio": q["prio"], "waiting_s": round(now - q["since"])} for q in st["queue"]],
            "reserved": st["reserved"] and st["reserved"]["wp"], "frozen": st["frozen"], "enforce": st["enforce"],
            "game_pid": game_pid(), "me": {"session_pid": session_pid()}, "last_events": st["history"][-5:]}


def slot_policy(what, arg):
    with _slot_mutex():
        st = slot_load()
        now = time.time()
        if what == "freeze":
            st["frozen"] = {"reason": arg or "frozen", "t": round(now, 1)}
        elif what == "unfreeze":
            st["frozen"] = None
        elif what == "grant":
            _slot_clean(st, now)
            st["reserved"] = {"wp": arg[0], "t": now, "ttl": arg[1], "by": session_pid()}
        elif what == "ungrant":
            st["reserved"] = None
        elif what == "enforce":
            st["enforce"] = bool(arg)
        _ev(st, what, arg[0] if what == "grant" else "", arg if what in ("freeze", "enforce") else "")
        slot_save(st)
    return {"ok": True, "policy": what}


def slot_gate(cmd, args):
    """`slot enforce on`: start / stop / restart / run need the lease of the calling session (or JC3_SLOT_WP). -> error text or None."""
    if cmd not in SLOT_GATED or "--if-started" in args:              # the SessionEnd hook must always be able to stop
        return None
    if not os.path.exists(SLOT_FILE) or not slot_load()["enforce"]:  # off by default: a plain read, no lock, no file written
        return None
    try:
        with _slot_mutex():
            st = slot_load()
            _slot_clean(st, time.time())
            slot_save(st)
    except (OSError, TimeoutError):
        return None
    if not st["enforce"]:
        return None
    ls, sp, wp = st["lease"], session_pid(), os.environ.get("JC3_SLOT_WP")
    if ls and (wp and ls["wp"] == wp or sp and ls.get("session_pid") == sp):
        return None
    if ls:
        return f"game slot is held by {ls['wp']} (held {time.time() - ls['since']:.0f} s); `game.py slot acquire WP --wait S` first"
    return "game slot enforcement is on and nobody holds the slot: `game.py slot acquire WP` first"


def slot_cmd(args):
    sub = args[0] if args else "status"
    rest = args[1:]
    if sub == "status":
        return out(slot_status())
    if sub == "acquire" and rest:
        wait_s = opt(rest, "--wait", 0.0, float)
        prio = opt(rest, "--priority", 0, int)
        allow = flag(rest, "--allow-running")
        return out(slot_acquire(rest[0], wait_s, prio, allow))
    if sub == "release" and rest:
        note = opt(rest, "--note", "")
        return out(slot_release(rest[0], note, flag(rest, "--force")))
    if sub == "force-release":
        return out(slot_release(os.environ.get("JC3_SLOT_WP", "admin"), " ".join(rest) or "force-release", True))
    if sub == "grant" and rest:
        ttl = opt(rest, "--ttl", float(SLOT_RESERVE_S), float)
        return out(slot_policy("grant", (rest[0], ttl)))
    if sub in ("ungrant", "unfreeze"):
        return out(slot_policy(sub, None))
    if sub == "freeze":
        return out(slot_policy("freeze", " ".join(rest)))
    if sub == "enforce" and rest[:1] in (["on"], ["off"]):
        return out(slot_policy("enforce", rest[0] == "on"))
    print(__doc__)
    return 1


# ---------------------------------------------------------------------------------------------------------------------------
# Saves backup / restore around a test (docs/memories/jc3-saves-backup.md): `start --saves-backup NAME` copies the Saves folder to
# build/rev_backup/saves_<date>_<NAME>/ right before the launch, `stop --saves-restore` puts exactly that copy back once the game
# it was taken for has exited (the post-test saves are archived to saves_after_<...>/ first, nothing is deleted without a copy).
# ---------------------------------------------------------------------------------------------------------------------------
SAVES_BACKUPS = os.environ.get("JC3_SAVES_BACKUP_DIR") or os.path.join(GAME, "workspace", "build", "rev_backup")
SAVES_REC = os.environ.get("JC3_SAVES_RECORD") or os.path.join(GAME, "workspace", "build", "game_saves.json")
SAVES_MAX_AGE_S = 24 * 3600
# Files the game rewrites at every launch (profile, statistics, cooldowns), in whatever folder: Steam Cloud uploads them when the game exits,
# so the copies on disk afterwards ARE the cloud's copies. Putting the pre-test versions back makes the next launch see local changes against
# a remote that also changed -> "SynchronizingCloud cloudconflict" dialog, which blocks every unattended start (2026-10-30, three times).
# A cloud-safe restore leaves them as the game wrote them and says so. Real save games and everything else are restored exactly.
SAVES_PROFILE_FILES = frozenset({"achievements", "brag_scores", "statistics_pending", "default_property_map", "player_save_data",
                                 "CooldownList", "action_hint_data"})


def _file_sha1(path):
    import hashlib
    try:
        with open(path, "rb") as f:
            return hashlib.sha1(f.read()).hexdigest()
    except OSError:
        return None


def saves_dir():
    d = os.environ.get("JC3_SAVES_DIR")
    if d:
        return d
    docs = None
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes
            guid = (ctypes.c_ubyte * 16).from_buffer_copy(bytes.fromhex("D09AD3FD8F23AF46ADB46C85480369C7"))   # FOLDERID_Documents
            ptr = ctypes.c_wchar_p()
            if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(ptr)) == 0:
                docs = ptr.value
                ctypes.windll.ole32.CoTaskMemFree(ptr)
        except Exception:
            docs = None
    docs = docs or os.path.join(os.path.expanduser("~"), "Documents")
    return os.path.join(docs, "Square Enix", "Just Cause 3", "Saves")


def _tree(root):
    t = {}
    for dp, _dn, fn in os.walk(root):
        for f in fn:
            p = os.path.join(dp, f)
            try:
                s = os.stat(p)
            except OSError:
                continue
            t[os.path.relpath(p, root).replace("\\", "/")] = (s.st_size, s.st_mtime_ns)
    return t


def _fresh_dir(base):
    d, n = base, 1
    while os.path.exists(d):
        n += 1
        d = "%s_%d" % (base, n)
    return d


def _json_write(path, obj):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=1)


def _rec_load():
    try:
        with open(SAVES_REC, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def saves_backup(name):
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,60}", name or ""):
        print("saves: NAME must be 1-60 characters of A-Z a-z 0-9 _ . -", file=sys.stderr)
        return None
    src = saves_dir()
    dst = _fresh_dir(os.path.join(SAVES_BACKUPS, "saves_%s_%s" % (time.strftime("%Y%m%d"), name)))
    os.makedirs(SAVES_BACKUPS, exist_ok=True)
    if os.path.isdir(src):
        shutil.copytree(src, dst)
    else:
        os.makedirs(dst)
    tree = _tree(dst)
    rec = {"name": name, "backup": dst, "src": src, "created": time.time(), "files": len(tree), "bytes": sum(v[0] for v in tree.values()),
           "game_pid": None, "restored": False}
    os.makedirs(os.path.dirname(SAVES_REC), exist_ok=True)
    _json_write(SAVES_REC, rec)
    print(f"saves backup: {dst} ({rec['files']} files, {rec['bytes']} bytes)")
    return rec


def saves_note_pid(pid):
    rec = _rec_load()
    if rec and not rec.get("restored") and rec.get("game_pid") is None:
        rec["game_pid"] = pid
        _json_write(SAVES_REC, rec)


def saves_restore(stopped_pid=None, force=False, explicit=False, include_profile=False):
    """Put the recorded backup back. Refuses a backup that is old, already restored, or taken for another game process. A
    `stop --saves-restore` that finds the game already gone cannot tell whether somebody played after the test, so it refuses
    too (explicit=True, the `saves restore` command, is the user's / agent's own decision and skips that check). Only files whose
    content differs from the backup are touched, and the profile files the game rewrites at every launch (SAVES_PROFILE_FILES) are
    left alone unless include_profile: Steam Cloud uploads them at exit, and older copies put back afterwards made the next launch
    show a cloud-conflict dialog."""
    rec = _rec_load()
    if not rec:
        print("saves restore: no backup recorded (start --saves-backup NAME, or saves backup NAME, first)", file=sys.stderr)
        return 1
    age = time.time() - rec["created"]
    if not force:
        why = None
        if rec.get("restored"):
            why = "this backup was already restored"
        elif age > SAVES_MAX_AGE_S:
            why = f"the backup is {age / 3600:.0f} h old: take a fresh one right before each test start"
        elif stopped_pid is not None and rec.get("game_pid") != stopped_pid:
            why = f"the game that was stopped (pid {stopped_pid}) is not the one started with this backup (pid {rec.get('game_pid')})"
        elif stopped_pid is None and not explicit:
            why = "the game was not running, so this stop cannot tell whether somebody played after the test"
        elif game_pid():
            why = "the game is running; stop it first"
        if why:
            print(f"saves restore REFUSED: {why} (saves restore --force overrides)", file=sys.stderr)
            return 1
    src, bak = rec["src"], rec["backup"]
    if not os.path.isdir(bak):
        print(f"saves restore: backup folder {bak} is gone", file=sys.stderr)
        return 1
    after = _fresh_dir(os.path.join(SAVES_BACKUPS, "saves_after_%s" % rec["name"]))
    if os.path.isdir(src):
        shutil.copytree(src, after)                         # the test's own saves stay readable
    want, have = _tree(bak), (_tree(src) if os.path.isdir(src) else {})
    differ = [rel for rel in want if rel not in have or have[rel][0] != want[rel][0] or _file_sha1(os.path.join(src, rel)) != _file_sha1(os.path.join(bak, rel))]
    extra = [rel for rel in have if rel not in want]
    skipped = [] if include_profile else sorted(rel for rel in differ + extra if os.path.basename(rel) in SAVES_PROFILE_FILES)
    to_copy = [rel for rel in differ if rel not in skipped]
    to_remove = [rel for rel in extra if rel not in skipped]
    for rel in to_remove:
        os.remove(os.path.join(src, rel))
    for rel in to_copy:
        dst = os.path.join(src, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(os.path.join(bak, rel), dst)
    now = _tree(src) if os.path.isdir(src) else {}
    ok = all(rel in skipped or (rel in now and _file_sha1(os.path.join(src, rel)) == _file_sha1(os.path.join(bak, rel))) for rel in want) \
        and not any(rel in now and rel not in skipped for rel in extra)
    rec["restored"] = ok
    rec["restored_at"] = time.time()
    rec["skipped"] = [os.path.basename(r) for r in skipped]
    _json_write(SAVES_REC, rec)
    if ok:
        print(f"saves restored from {bak}: {len(to_copy)} files restored, {len(to_remove)} removed, {len(want) - len(differ)} already identical; the test's saves are in {after}")
        if skipped:
            print("saves: left as the game wrote them (it rewrites these at every launch; putting older copies back makes Steam Cloud ask at the next start): "
                  + ", ".join(sorted({os.path.basename(r) for r in skipped})) + " (saves restore --include-profile restores them too)")
    else:
        print("saves restore: folder differs from the backup after the copy", file=sys.stderr)
    return 0 if ok else 1


def saves_cmd(args):
    sub = args[0] if args else "status"
    if sub == "backup" and len(args) == 2:
        return 0 if saves_backup(args[1]) else 1
    if sub == "restore":
        return saves_restore(None, "--force" in args, explicit=True, include_profile="--include-profile" in args)
    if sub == "status":
        rec = _rec_load()
        print(json.dumps({"saves_dir": saves_dir(), "record": rec, "game_pid": game_pid()}))
        return 0
    print(__doc__)
    return 1


# ---------------------------------------------------------------------------------------------------------------------------
# waitfor: block until a regex shows up in a file, replacing `until grep -q ...; do sleep N; done` loops (the harness refuses
# `sleep N; <command>` and each loop iteration was a turn or a blocked call).
# ---------------------------------------------------------------------------------------------------------------------------
def waitfor(path, pattern, fail, timeout, interval, from_end):
    rx, frx = re.compile(pattern), (re.compile(fail) if fail else None)
    end = time.time() + timeout
    pos = os.path.getsize(path) if from_end and os.path.exists(path) else 0
    while True:
        try:
            with open(path, "rb") as f:
                f.seek(pos if from_end else 0)
                text = f.read().decode("utf-8", errors="replace")
        except OSError:
            text = ""
        for line in text.splitlines():
            if frx and frx.search(line):
                return {"ok": False, "why": "fail pattern", "line": line[:300]}
            if rx.search(line):
                return {"ok": True, "line": line[:300]}
        if time.time() >= end:
            return {"ok": False, "why": "timeout", "waited_s": round(timeout, 1), "last": text.splitlines()[-1][:300] if text.splitlines() else ""}
        time.sleep(interval)


def main(argv):
    if not argv or argv[0] == "help" or "-h" in argv or "--help" in argv:   # anywhere: `start --help` must not start the game
        print(__doc__)
        return 0
    cmd, args = argv[0], argv[1:]
    err = slot_gate(cmd, args)
    if err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    try:
        if cmd == "slot":
            return slot_cmd(args)
        if cmd == "saves":
            return saves_cmd(args)
        if cmd == "waitfor" and len(args) >= 2:
            fail, tmo = opt(args, "--fail"), opt(args, "--timeout", 600.0, float)
            iv, fe = opt(args, "--interval", 1.0, float), flag(args, "--from-end")
            return out(waitfor(args[0], args[1], fail, tmo, iv, fe))
        if cmd == "start":
            saves = opt(args, "--saves-backup")
            sw = switch_options(args)
            return start(opt(args, "--timeout", 300.0, float), opt(args, "--autoclose", 10.0, float), sw, saves)
        if cmd == "stop":
            return stop(flag(args, "--force"), opt(args, "--timeout", 60.0, float), flag(args, "--if-started"), flag(args, "--saves-restore"))
        if cmd == "hold":
            return hold(float(args[0]) if args else HOLD_S / 60)
        if cmd == "restart":
            t = opt(args, "--timeout", 300.0, float)
            ac = opt(args, "--autoclose", 10.0, float)
            saves = opt(args, "--saves-backup")
            sw = switch_options(args)
            stop(False, 60)
            return start(t, ac, sw, saves)
        if cmd == "status":
            r = send("status")
            r["game_pid"] = game_pid()
            return out(r)
        if cmd == "tp":
            return tp(args)
        if cmd == "shot":
            scale = opt(args, "--scale")
            path = opt(args, "--out")
            line = "shot" + (f" --scale {scale}" if scale else "") + (f" {os.path.abspath(path)}" if path else "")
            return out(send(line))
        if cmd == "reload" and args and args[0] in ("terrain", "locations"):
            return with_log(f"reload {args[0]}", args[1:])
        if cmd in ("probe", "dump"):
            return with_log(cmd, args)
        if cmd == "spawn" and args:
            return out(send(f"spawn {args[0]}"))
        if cmd == "navprobe":
            return out(send("navprobe"))
        if cmd == "navcut":
            return out(send("navcut"))
        if cmd == "aiprobe":
            # AI traffic state (R4c): zones, obstacle occupants, air splines, the spawner's water roads / points, ambient vehicles
            r = send("aiprobe")
            if args[:1] == ["--pretty"] and r.get("ok"):
                print(json.dumps(r, indent=1))
                return 0
            return out(r)
        if cmd == "fpv":
            return out(send(" ".join(["fpv"] + (args if args else ["status"]))))
        if cmd == "npcs":
            return out(send(" ".join(["npcs"] + args[:1])))
        if cmd == "cam" and args[:1] == ["look"] and len(args) in (7, 8):
            return out(send("cam fixed " + " ".join(f"{v:g}" for v in look_at(*map(float, args[1:])))))
        if cmd in ("ld", "flycam", "marker"):
            return out(send(" ".join([cmd] + (args if args else (["status"] if cmd == "ld" else [])))))
        if cmd in ("sel", "gizmo") or (cmd == "obj" and args[:1] in (["hide"], ["show"], ["scale"], ["damage"])) or cmd == "lt":
            return out(send(" ".join([cmd] + (args if args else (["list"] if cmd == "lt" else ["get"])))))
        if cmd in ("cam", "gravity") and args:
            return out(send(cmd + " " + " ".join(args)))
        if cmd == "time":
            return set_time(args)
        if cmd == "overlay" and args:
            return out(send(f"overlay {args[0]}"))
        if cmd == "map" and args:
            return map_cmd(args)
        if cmd in SWITCHES + ("weather", "heat") and len(args) == 1:
            return out(send(f"{cmd} {args[0]}"))
        if cmd == "mark":
            return out(send("mark " + " ".join(args)))
        if cmd == "log":
            n = opt(args, "--tail", 40, int)
            sys.stdout.write("".join(log_since(0).splitlines(True)[-n:]))
            return 0
        if cmd == "wait":
            frames = opt(args, "--frames", 30, int)
            return out(wait_frames(frames, opt(args, "--timeout", 60.0, float)))
        if cmd == "run" and args:
            return run(args[0], flag(args, "--keep-going"))
        if cmd == "send" and args:
            return out(send(" ".join(args)))
    except Unreachable as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    except TimeoutError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
