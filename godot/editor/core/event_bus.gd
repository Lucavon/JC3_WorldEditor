class_name EventBus
extends RefCounted
## The one event bus. The model emits entity_*; views re-read from the model on these and never cache.

signal entity_added(id: String)
signal entity_changed(id: String, props: Array)
signal entity_removed(id: String)
## A bulk change ended (Document.begin_bulk / end_bulk): views that skipped their per-entity refresh while it ran refresh once now.
signal bulk_ended
## An undo stack of a scope changed (command done, undone or redone).
signal undo_changed(scope: String)
## A drag (or brush stroke) starts / ends: one undo step per touched scope. `ids` = the entities the interaction touched so far / in total
## (live consumers: GameFollow holds the camera while it runs, LiveObjects sends the final pose when it ends).
signal interaction_started(label: String, ids: Array)
signal interaction_ended(label: String, ids: Array)
## An undo or redo ran: `text` is what the status bar says ("Undid Move 3 objects in Test island", + "1 of 2 sections undone ...").
signal undo_performed(text: String)
## A scope's history dropped its oldest steps because of the cap (500 steps / 256 MB): `count` steps in `scope`.
signal history_trimmed(scope: String, count: int)
## A frozen (read-only) document refused a change: `what` = what was attempted ("Move House 1").
signal edit_refused(what: String)
## A project.json setting changed (File > Project settings; done, undone or redone): `key` = its dotted name ("build.out", "frozen").
signal project_changed(key: String)
## UI state, not document state (selection is never undone).
signal selection_changed(id: String)
