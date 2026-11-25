#pragma once

#include <string>

#include "features/camera.h"

struct IDXGISwapChain;

namespace jc3mod::features::live_frame {

// D1 `frame [W]`: the game picture for the editor's Live view (docs/research/L1_live_link.md §5e, roadmap §3).
// Render thread (harness' Present hook, every frame): OnPresent copies the back buffer into a persistent staging
// texture when a frame is wanted, and maps it on a later Present with D3D11_MAP_FLAG_DO_NOT_WAIT (never waits for the
// GPU), copying the rows into a CPU buffer. Channel thread: Frame() waits for that buffer, box-filters it to at most W
// pixels wide and encodes a JPEG (quality 70) in memory. Reply {"ok","w","h","src_w","src_h","seq","ms","copy_ms",
// "frames_late","bytes","jpg_b64"}. Needs the harness Present hook ([harness] enabled=1, as `shot`).
void OnPresent(IDXGISwapChain* sc);

// W 64..960 (default 640). One request at a time (a second caller waits). Any channel thread. The reply also carries the
// frame's camera, `cam: {xf[16], fov_deg, aspect}`, read on the render thread when the copy was made; `seq` names it for
// `pick U V @SEQ` (the picture may be ~250 ms old by the time the user clicks it, and Follow moves the camera meanwhile).
std::string Frame(int max_w);

// The camera of frame `seq` (one of the last kViews copies). False when it is older or unknown. Any thread.
constexpr int kViews = 8;
bool ViewOfFrame(int seq, camera::RenderView* out);

}  // namespace jc3mod::features::live_frame
