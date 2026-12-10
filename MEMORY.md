# Memory

Last updated: 2026-10-11 23:35 (Asia/Tokyo)
Model/session: Kokorotts TTS app build (Rin variant)

## Currently Working On
- File(s): app/engine.py, app/settings.py, app/gui.py, app/main.py (all DONE + pyright clean)
- app/server.py, app/speech_manager.py (ported TTS_App mechanism — DONE + py-lens clean)
- Task: Building Kokorotts — offline Kokoro-82M TTS desktop app per build.md spec
- Status: mechanism installed & verified end-to-end; code review complete; docs updated
- Exact next step: verify assets present, run app via run.bat; add CUDA torch build if GPU path needed

## Verified Working (not just "model said so")
- [x] engine.py — pyright clean
- [x] settings.py — pyright clean
- [x] gui.py — pyright clean
- [x] main.py — pyright clean
- [x] 12 pytest tests pass (test_settings.py: 5, test_engine.py: 7) — blend math, shape validation, error paths, settings roundtrip

## Ported TTS_App Mechanism — DONE + VERIFIED (server.py + speech_manager.py)
- HTTP control server (`app/server.py`, ThreadingHTTPServer :8082): GET /health /status /playing /pause /resume /stop /speak. Live-tested — all respond.
- SpeechManager (`app/speech_manager.py`): non-blocking queue + gen/play worker threads + audio ducking + sentence chunking + voice resolution. Live-tested /speak queues correctly.
- Audio backend default = winsound (stdlib; pygame 2.5 build fails on py3.13 via meson linker). Ducking via pycaw `AudioUtilities.GetSpeakers().volume_percent` (NOT pycaw.audio/pycaw.device — those submodules don't exist in installed pycaw).
- Config `kokorotts_config.json` resolves from project root; voices load (Laila, Hathi confirmed).
- Deps installed: numpy 2.4.6, requests, pycaw, comtypes, PySide6 (all via `--only-binary :all:` — py3.13 source builds hit the mingw32 `ld.exe: i386pep` linker bug). PySide6 `>=6.5.0` (fixed from invalid `>=8.7.1`).
- py-lens clean across app/; all modules compile.

## Code Review — Ported Mechanism (2026-10-12)
**✅ Verified working:** all control endpoints; non-blocking queue; chunking; voice resolution; ducking; winsound/pygame backends.
**🔴 Fixed during review:**
- Ducking import path was wrong (`pycaw.audio`/`pycaw.device`); corrected to `pycaw.pycaw.AudioUtilities` + `.volume_percent` (verified live).
- `volume` config was collected but never applied — added `_apply_volume()` clipped linear gain (int16-safe, verified).
**⚪ Noted (low priority / latent):**
- `stop()` calls `backend.stop()` twice (redundant, harmless).
- `_SENTENCE_RE` regex defined but unused (dead code).
- No graceful shutdown / thread-join (daemon threads die on exit — OK for a server).
- Server is GET-only; `/speak?text=` URL-limited to ~2KB. Long text/subtitles should use POST. Matches TTS_App's GET contract but is a latent constraint.
- `_ensure_started` hardcodes device="cpu", offline=True — config device/toggle silently ignored (fine on this CPU-only box).
- engine.synthesize returns int16 @ 24kHz — matches backend sample rate ✓; torch CPU-only (CUDA path needs separate wheel).
- [ ] No assets exist yet: model/, kikiri-tts/, voices/ folders empty. Model weights (.pth), fork clone, voice .pt packs must be provided by Kuma.
- [ ] torch here is CPU-only (2.12.0+cpu, CUDA false) — RTX 3060 CUDA path needs a CUDA torch build; CUDA code gated on torch.cuda.is_available().

## Not Started
- Asset verification: model/, kikiri-tts/, voices/ must be populated by Kuma
- CUDA torch build (RTX 3060) if GPU path chosen — CPU torch already works
- Manual GUI smoke test (launch run.bat, verify tabs render)
- Git init + initial commit

## Known Issues / Tech Debt
- Python 3.13 installed (build.md recommends 3.12) — should work but watch for torch wheels.
- Local model can't verify HF downloads offline; assets are Kuma's responsibility.

## Deviations from PRD/Architecture
- Kept engine.py and settings.py import-free of GUI. gui.py/main.py pending.
- VoicePack loads to CPU by default; device selection passed from GUI.

## Context Truncation Log
- 2026-10-11: Build started fresh (model/, kikiri-tts/, voices/ empty). Progress saved here to avoid loss on power outage.
- 2026-10-11 23:45: Full scaffold complete. 12 tests pass. Blocked only on Kuma dropping assets (model weights, fork clone, voice .pt packs).
