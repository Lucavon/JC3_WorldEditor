class_name Sculpt3dGround
extends RefCounted
## S3D-E: the ground the game's sculpt kernel starts from (`s3d ground PATH COLS ROWS X0 Z0 STEP NORTH_UP KEY`, S3D-G). The ONE writer is the build's own tool
## `tools/re/terrain_sculpt3d.py ground OUT.raw --heightmap <build>/work/heightmap/heightmap.npy --cell CX CZ` (S3D-B: the bake's ground, raw little-endian float32 from the
## minimum-x / minimum-z corner, KEY = the file's sha1 prefix, the same key the bake and bricks.bin use): this class only runs it (a process, on a thread: LiveSculpt3d) and takes
## the line it prints. CX / CZ = the layer's 4096 m cell indices from the world's minimum corner. No formula of ours.

const SCRIPT := "tools/re/terrain_sculpt3d.py"


## The heightmap file of a build ("" = the project was never built).
static func source_of(build_dir: String) -> String:
	var p := build_dir.path_join("work/heightmap/heightmap.npy")
	return p if build_dir != "" and FileAccess.file_exists(p) else ""


## A cache key of what make() would write (the build's file and the layer's place): same key = same raw file.
static func cache_key(src: String, cell: Vector2i) -> String:
	return "%s|%d|%s" % [src, FileAccess.get_modified_time(src), str(cell)]


## The layer's cell indices from the world's minimum corner; ok false when its origin is not on the 4096 m grid (the tool takes whole cells).
static func cell_of(origin: Vector2, world_min: Vector2) -> Dictionary:
	var c := (origin - world_min) / Placement.CELL
	var ci := Vector2i(roundi(c.x), roundi(c.y))
	return {"ok": absf(c.x - ci.x) < 1.0e-3 and absf(c.y - ci.y) < 1.0e-3, "cell": ci}


## The build's terrain mesh mode from a preview.json ("uniform" = every patch file is the uniform grid, "adaptive" = the adaptive mesher; "" = unknown).
static func mesh_mode(preview_json: String) -> String:
	var d = JSON.parse_string(FileAccess.get_file_as_string(preview_json))
	if d is Dictionary and (d as Dictionary).get("mesh") is Dictionary:
		return str(((d as Dictionary)["mesh"] as Dictionary).get("mode", ""))
	return ""


## s3d-live-terrain: the base ground a `s3d preview PATH` or `s3d ground PATH COLS ROWS X0 Z0 STEP NORTH_UP KEY [VOXEL]` line gives the game's kernel, as the live
## terrain worker reads it: {path, cols, rows, x0, z0, step, north_up}; {} = not a ground line or no readable ground block.
static func ground_spec(line: String) -> Dictionary:
	if line.begins_with("s3d preview "):
		var pj := line.substr("s3d preview ".length()).strip_edges()
		if not FileAccess.file_exists(pj):
			return {}
		var d = JSON.parse_string(FileAccess.get_file_as_string(pj))
		if not (d is Dictionary and (d as Dictionary).get("ground") is Dictionary):
			return {}
		var g: Dictionary = d["ground"]
		var p := str(g.get("path", ""))
		if p.is_relative_path():
			p = pj.get_base_dir().path_join(p)  # (the kernel reads it relative to the json's folder too)
		return {"path": p, "cols": int(g.get("cols", 0)), "rows": int(g.get("rows", 0)), "x0": float(g.get("x0", 0)), "z0": float(g.get("z0", 0)),
			"step": float(g.get("step", 0)), "north_up": int(g.get("north_up", 0))}
	if line.begins_with("s3d ground "):
		var w := line.substr("s3d ground ".length()).strip_edges().split(" ", false)
		var n := 0  # the numbers are the last 7 (or 8 with VOXEL) words; the path before them may hold spaces
		while n < w.size() and n < 8 and w[w.size() - 1 - n].is_valid_float():
			n += 1
		if n < 7 or w.size() <= n:
			return {}
		var f := w.size() - n
		return {"path": " ".join(w.slice(0, f)), "cols": int(w[f]), "rows": int(w[f + 1]), "x0": float(w[f + 2]), "z0": float(w[f + 3]), "step": float(w[f + 4]),
			"north_up": int(w[f + 5])}
	return {}


## S3D-G / S3D-B: the preview file of a build: `terrain_sculpt3d.py preview BUILD_DIR OUT_DIR` writes ground.raw + preview.json (the kernel's ground AND the build's mesher values, so what the game meshes live is what the build bakes)
## and prints the json's path. Returns {ok, line ("s3d preview PATH"), error}. Blocking: call it from a thread.
static func make_preview(build_dir: String, out_dir: String) -> Dictionary:
	DirAccess.make_dir_recursive_absolute(out_dir)
	var script := Paths.workspace().path_join(SCRIPT)
	if not FileAccess.file_exists(script):
		return {"ok": false, "error": "%s is missing" % SCRIPT}
	var output: Array = []
	var code := OS.execute(Paths.python(), ["-X", "utf8", "-E", script, "preview", build_dir, out_dir], output, true)
	var text := str(output[0]) if not output.is_empty() else ""
	for l: String in text.split("\n", false):
		var t := l.strip_edges()
		if t.ends_with("preview.json") and FileAccess.file_exists(t):
			return {"ok": code == 0, "line": "s3d preview " + t, "error": "", "mode": mesh_mode(t)}
	return {"ok": false, "error": "%s said: %s" % [SCRIPT.get_file(), text.strip_edges().right(300)]}


## Runs the tool and returns {ok, line (the `s3d ground ...` line it printed), error}. Blocking: call it from a thread.
static func make(src: String, cell: Vector2i, out: String) -> Dictionary:
	DirAccess.make_dir_recursive_absolute(out.get_base_dir())
	var script := Paths.workspace().path_join(SCRIPT)
	if not FileAccess.file_exists(script):
		return {"ok": false, "error": "%s is missing" % SCRIPT}
	var output: Array = []
	var code := OS.execute(Paths.python(), ["-X", "utf8", "-E", script, "ground", out, "--heightmap", src, "--cell", str(cell.x), str(cell.y)], output, true)
	var text := str(output[0]) if not output.is_empty() else ""
	for l: String in text.split("\n", false):
		if l.strip_edges().begins_with("s3d ground "):
			return {"ok": code == 0, "line": l.strip_edges(), "error": ""}
	return {"ok": false, "error": "%s said: %s" % [SCRIPT.get_file(), text.strip_edges().right(300)]}
