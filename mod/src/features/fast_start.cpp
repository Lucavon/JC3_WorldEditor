// Feature "fast_start": shorter startup. Three independent switches, all in-memory patches applied in DllMain
// before game code runs (docs/startup.md):
//
// skip_intro: retail still contains a developer "quick start" switch, the byte at 0x142f3407a (.bss, never
// written by the exe). When set, the frontend doesn't play the intro video (CIntroUI::OnDeactivate), goes
// straight to BeginLogin instead of waiting on the title screen (FUN_1409fb760), and
// CGameStateFrontend::UpdateLoadWait doesn't wait for the intro. On a new game it also skips the first
// mission's start position (GetSpawnMatrix); existing saves spawn as usual. As in jc3-console-thingy's
// -quickstart, CTitleUI::IsIntroSequenceComplete and IsIntroMovieComplete are also made to return true.
//
// skip_logos: the startup logo screens (publishers, then FMOD/technologies) are the Flash movie of CIntroUI.
// It only deactivates itself (CIntroUI::Update) once the load screen or the HUD is active, and with quick start
// neither happens until the world is loaded, so its last logo stays up the whole time. We replace its Update
// vtable slot: once it is active, deactivate it. Its OnDeactivate then starts the title screen (or nothing
// with quick start), exactly as when the logos end normally.
//
// offline: every frontend login (CGameStateFrontend::BeginLogin) goes through one call to
// CLoginManager::Login(ELoginMode); we pass 1 (offline), the mode the "play offline" buttons use. Offline
// mode still logs in to Steam (COnlinePlatformSystem_Steam::DoLogin), skips the Square Enix/online suite
// calls and the remote data store, and loads the local save store (CLoginDataLoader::OnLogin). We also
// set the "no offline-mode explanation" flag and turn off CAccountManager::TryReconnectOnline, which
// otherwise goes back online when the pause menu opens (the same as the game's -noautoreconnect switch).
#include "features/fast_start.h"

#include <cstdint>

#include "code_patch.h"
#include "config.h"
#include "log.h"

namespace jc3mod::features::fast_start {
namespace {

constexpr uintptr_t kQuickStartFlag = 0x142f3407a;
constexpr uintptr_t kIsIntroSequenceComplete = 0x140f46280;
constexpr uintptr_t kIsIntroMovieComplete = 0x140f46300;

// Both functions start with: push rbx; sub rsp, 0x70
constexpr uint8_t kPrologue[3] = {0x40, 0x53, 0x48};
constexpr uint8_t kReturnTrue[3] = {0xB0, 0x01, 0xC3};  // mov al, 1; ret

constexpr uintptr_t kIntroUIUpdateSlot = 0x1424d9150;  // CIntroUI vftable slot 16
constexpr uintptr_t kIntroUIUpdate = 0x140e314f0;      // void CIntroUI::Update(float, float)
constexpr uintptr_t kUIDeactivate = 0x140ff80d0;       // void CUIBase::Deactivate(CUIBase*, bool)
constexpr size_t kUIState = 0x14;                      // int, 2 = active
constexpr int kUIStateActive = 2;

constexpr uintptr_t kCallLoginInBeginLogin = 0x1409f8543;
constexpr uintptr_t kLoginManagerLogin = 0x140b59520;  // bool CLoginManager::Login(ELoginMode)
constexpr int kLoginModeOffline = 1;
constexpr uintptr_t kSkipOfflineExplanation = 0x142f3407f;  // u8, read by CAccountManager_Steam::OnLoginCompleted
constexpr uintptr_t kNoAutoReconnect = 0x142f36a50;         // u8, "-noautoreconnect" on the command line
constexpr uintptr_t kNoAutoReconnectGuard = 0x142f36a54;    // u32, bit 0 = the above was already computed

using PFN_IntroUpdate = void (*)(void* ui, float dt, float real_dt);
using PFN_UIDeactivate = void (*)(void* ui, bool notify_flash);
using PFN_Login = bool (*)(void* login_manager, int mode);

PFN_IntroUpdate g_origIntroUpdate = nullptr;
PFN_Login g_origLogin = nullptr;

void IntroUpdateHook(void* ui, float dt, float real_dt) {
    if (*reinterpret_cast<int*>(static_cast<uint8_t*>(ui) + kUIState) == kUIStateActive) {
        LOG("fast_start: closing the startup logos");
        reinterpret_cast<PFN_UIDeactivate>(ExeAddress(kUIDeactivate))(ui, true);
        return;
    }
    g_origIntroUpdate(ui, dt, real_dt);
}

bool LoginHook(void* login_manager, int mode) {
    LOG("fast_start: frontend login, mode %d -> %d (offline)", mode, kLoginModeOffline);
    *reinterpret_cast<volatile uint8_t*>(ExeAddress(kSkipOfflineExplanation)) = 1;
    return g_origLogin(login_manager, kLoginModeOffline);
}

void InstallSkipIntro() {
    *reinterpret_cast<volatile uint8_t*>(ExeAddress(kQuickStartFlag)) = 1;
    PatchBytes(kIsIntroSequenceComplete, kPrologue, kReturnTrue, sizeof kReturnTrue);
    PatchBytes(kIsIntroMovieComplete, kPrologue, kReturnTrue, sizeof kReturnTrue);
    LOG("fast_start: quick start on (intro and title screen skipped)");
}

void InstallSkipLogos() {
    const uintptr_t expected = ExeAddress(kIntroUIUpdate);
    const uintptr_t replacement = reinterpret_cast<uintptr_t>(&IntroUpdateHook);
    g_origIntroUpdate = reinterpret_cast<PFN_IntroUpdate>(expected);
    if (PatchBytes(kIntroUIUpdateSlot, &expected, &replacement, sizeof expected))
        LOG("fast_start: startup logos skipped");
}

void InstallOffline() {
    if (!RedirectCall(kCallLoginInBeginLogin, kLoginManagerLogin, reinterpret_cast<void*>(&LoginHook),
                      reinterpret_cast<void**>(&g_origLogin)))
        return;
    *reinterpret_cast<volatile uint8_t*>(ExeAddress(kNoAutoReconnect)) = 1;
    *reinterpret_cast<volatile uint32_t*>(ExeAddress(kNoAutoReconnectGuard)) |= 1;
    LOG("fast_start: offline login on (no auto-reconnect)");
}

}  // namespace

void Install() {
    const auto& c = config::Get().fast_start;
    if (!c.skip_intro && !c.skip_logos && !c.offline) {
        LOG("fast_start: all off");
        return;
    }
    if (!ExeIsKnownBuild()) {
        LOG("fast_start: unknown exe build, not installed");
        return;
    }
    if (c.skip_intro) InstallSkipIntro();
    if (c.skip_logos) InstallSkipLogos();
    if (c.offline) InstallOffline();
}

}  // namespace jc3mod::features::fast_start
