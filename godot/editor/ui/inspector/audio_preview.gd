class_name AudioPreview
extends VBoxContainer
## R3-h (plan §R3.4 "Audio preview", guidelines §4b): the music player in the option picker's preview pane: play / pause, a scrub bar
## with the time, jump to the middle, −10 / +10 s, loop, volume; it plays in the editor only and stops when the picker closes (it is a
## child of the picker). The preview of a track is `build/cache/audio/<track>.ogg`, made on first use in the background by
## tools/editor/audio_previews.py (the game's FMOD bank, read only); its sidecar names the sample it plays (a name-based guess:
## shown, so a wrong guess is visible). Tracks without a sample (silence) say so.

const STEP_S := 10.0

var track := ""
var player: AudioStreamPlayer
var play_btn: Button
var scrub: HSlider
var time_label: Label
var sample_label: Label
var loop_btn: Button
var volume: HSlider
var state := "empty"  ## empty | making | ready | none (no preview for this track) | failed
var _thread: Thread
var _scrubbing := false
var _want_play := false


static func cache_dir() -> String:
	return Paths.workspace().path_join("build/cache/audio")


static func cache_path(p_track: String) -> String:
	return cache_dir().path_join(p_track.validate_filename() + ".ogg")


func _init() -> void:
	name = "audio_preview"
	add_theme_constant_override("separation", 4)
	player = AudioStreamPlayer.new()
	player.finished.connect(func() -> void:
		if loop_btn.button_pressed and player.stream != null:
			player.play()
		_sync())
	add_child(player)
	sample_label = Label.new()
	sample_label.theme_type_variation = "SmallLabel"
	sample_label.autowrap_mode = TextServer.AUTOWRAP_ARBITRARY
	sample_label.custom_minimum_size.x = 160
	add_child(sample_label)
	var row := HBoxContainer.new()
	add_child(row)
	play_btn = _btn(row, "play", "Play / pause (Space while the list has the focus)", toggle)
	play_btn.name = "play"
	_btn(row, "", "Back 10 s", func() -> void: seek_by(-STEP_S)).text = "−10 s"
	var mid := _btn(row, "", "Jump to the middle of the track", jump_middle)
	mid.name = "middle"
	mid.text = "Middle"
	_btn(row, "", "Forward 10 s", func() -> void: seek_by(STEP_S)).text = "+10 s"
	scrub = HSlider.new()
	scrub.name = "scrub"
	scrub.step = 0.1
	scrub.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	scrub.drag_started.connect(func() -> void: _scrubbing = true)
	scrub.drag_ended.connect(func(_c: bool) -> void:
		_scrubbing = false
		seek_to(scrub.value))
	add_child(scrub)
	var row2 := HBoxContainer.new()
	add_child(row2)
	time_label = Label.new()
	time_label.theme_type_variation = "SmallLabel"
	time_label.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	row2.add_child(time_label)
	loop_btn = Button.new()
	loop_btn.name = "loop"
	loop_btn.toggle_mode = true
	loop_btn.theme_type_variation = "FlatButton"
	loop_btn.text = "Loop"
	loop_btn.tooltip_text = "Play the track again when it ends"
	row2.add_child(loop_btn)
	volume = HSlider.new()
	volume.name = "volume"
	volume.min_value = 0.0
	volume.max_value = 1.0
	volume.step = 0.01
	volume.value = 0.7
	volume.custom_minimum_size.x = 70
	volume.tooltip_text = "Volume (the editor's own, not the game's)"
	volume.value_changed.connect(func(v: float) -> void: player.volume_db = linear_to_db(maxf(v, 0.0001)))
	player.volume_db = linear_to_db(0.7)
	row2.add_child(volume)
	_sync()


func _btn(row: Control, icon: String, tip: String, cb: Callable) -> Button:
	var b := Button.new()
	b.theme_type_variation = "FlatButton"
	if icon != "":
		b.icon = EditorIcons.icon(icon, EditorIcons.SIZE_SMALL)
	b.tooltip_text = tip
	b.focus_mode = Control.FOCUS_NONE
	b.pressed.connect(cb)
	row.add_child(b)
	return b


## Shows the preview of a track (made in the background the first time); keeps playing if it was playing.
func set_track(p_track: String) -> void:
	if p_track == track:
		return
	_want_play = player.playing
	player.stop()
	player.stream = null
	track = p_track
	if track == "" or track == "none":
		state = "none"
		sample_label.text = "No music"
		_sync()
		return
	if FileAccess.file_exists(cache_path(track)):
		_load()
	else:
		_make()


func _make() -> void:
	if _thread != null:
		return
	state = "making"
	sample_label.text = "Making the preview… (first time only)"
	_sync()
	var t := track
	_thread = Thread.new()
	_thread.start(func() -> int:
		var py := Paths.python()
		return OS.execute(py, ["-X", "utf8", Paths.workspace().path_join("tools/editor/audio_previews.py"), "track", t, cache_path(t)], [], true))
	_poll(t)


func _poll(t: String) -> void:
	if _thread == null:
		return
	if _thread.is_alive():
		get_tree().create_timer(0.2).timeout.connect(_poll.bind(t))
		return
	var rc: int = _thread.wait_to_finish()
	_thread = null
	if t != track:
		_after_switch()
		return
	if rc == 0 and FileAccess.file_exists(cache_path(track)):
		_load()
	else:
		state = "none"
		sample_label.text = "No preview for this track (no sample of it in the game's music banks)"
		_sync()


## The selection moved on while a preview was being made: make / load the current one now.
func _after_switch() -> void:
	var t := track
	track = ""
	set_track(t)


func _load() -> void:
	var s := AudioStreamOggVorbis.load_from_file(cache_path(track))
	if s == null:
		state = "failed"
		sample_label.text = "The preview file does not play"
		_sync()
		return
	player.stream = s
	state = "ready"
	var info = JSON.parse_string(FileAccess.get_file_as_string(cache_path(track) + ".json")) if FileAccess.file_exists(cache_path(track) + ".json") else null
	sample_label.text = "preview: %s (%s)" % [info["sample"], info["bank"]] if info is Dictionary else "preview"
	scrub.max_value = s.get_length()
	scrub.value = 0.0
	if _want_play:
		player.play()
	_sync()


func length() -> float:
	return player.stream.get_length() if player.stream != null else 0.0


func position_s() -> float:
	return player.get_playback_position() if player.playing else scrub.value


func toggle() -> void:
	if state != "ready":
		return
	if player.playing:
		var at := player.get_playback_position()
		player.stop()
		scrub.value = at
	else:
		player.play(scrub.value)
	_sync()


func seek_to(t: float) -> void:
	t = clampf(t, 0.0, maxf(length() - 0.05, 0.0))
	scrub.value = t
	if player.playing:
		player.seek(t)
	_sync()


func seek_by(d: float) -> void:
	seek_to(position_s() + d)


func jump_middle() -> void:
	seek_to(length() * 0.5)
	if state == "ready" and not player.playing:
		player.play(scrub.value)
	_sync()


func stop() -> void:
	player.stop()
	_sync()


static func _clock(t: float) -> String:
	var s := int(t)
	return "%d:%02d" % [s / 60, s % 60]


func _process(_d: float) -> void:
	if player.playing and not _scrubbing:
		scrub.set_value_no_signal(player.get_playback_position())
		time_label.text = "%s / %s" % [_clock(player.get_playback_position()), _clock(length())]


func _sync() -> void:
	var ok := state == "ready"
	DialogReason.set_greyed(play_btn, "" if ok else {"making": "Making the preview...", "none": "This track has no preview",
		"failed": "The preview could not be made"}.get(state, "Pick a track first"))
	play_btn.icon = EditorIcons.icon("pause" if player.playing and EditorIcons.has("pause") else "play", EditorIcons.SIZE_SMALL)
	play_btn.text = "Pause" if player.playing else "Play"
	scrub.editable = ok
	time_label.text = "%s / %s" % [_clock(position_s()), _clock(length())] if ok else ""


func _exit_tree() -> void:
	player.stop()
	if _thread != null:
		_thread.wait_to_finish()
		_thread = null
