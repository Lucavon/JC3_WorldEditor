# python-fsb5 (third party)

FSB5 sound bank reader by Simon Pinfold, from `https://github.com/HearthSim/python-fsb5`, commit
`5acfaed9b44167eeebbd5f0414745cc23a2104a7` (2017-04-18), files `fsb5/__init__.py`, `fsb5/utils.py`, `fsb5/pcm.py` and
`fsb5/vorbis_headers.py` unchanged. MIT licence: `LICENSE` (Copyright (c) 2016 Simon Pinfold). Downloaded with the user's approval
on 2026-10-29 (UI round 3, decision R3-Q3: music previews).

Not copied: `fsb5/vorbis.py` (it needs the native libogg / libvorbis libraries). The editor rebuilds the Ogg Vorbis files in pure
Python instead (`tools/editor/audio_previews.py`): `fsb5` parses the bank, `vorbis_headers.lookup` gives the Vorbis setup header
FMOD strips from each sample (by its CRC32).
