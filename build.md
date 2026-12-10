You are an expert Python desktop-app developer. Build a polished, fully offline text-to-speech desktop app with a GUI around an already-working Kokoro-82M English fine-tune (a custom voice). Give me complete, runnable code for every file, plus step-by-step run instructions. Where you are unsure about an API, say so clearly instead of guessing.

TARGET
- Windows 10/11, Python 3.12, NVIDIA RTX 3060 12 GB (must also run on CPU).
- GUI: PySide6. Playback: sounddevice. File I/O: soundfile.
- Must work with no internet once installed.

FOLDER LAYOUT (relative to the app folder; resolve paths from __file__, never from the working directory)
  app\
    main.py, engine.py, gui.py, settings.py, requirements.txt, run.bat, README.md
    kikiri-tts\kokoro\...      (git clone of the Kokoro fork; the real package is at kikiri-tts\kokoro\kokoro)
    model\kokoro_english_s2.pth
    model\config.json
    voices\*.pt                (voicepacks; default af_rin_mix50.pt)
    outputs\                   (generated WAVs)

HOW THE ENGINE WORKS (verified in my Colab runs; reproduce exactly)
- Do NOT pip-install the stock "kokoro" package. Add the fork to the path first:
    sys.path.insert(0, APP_DIR / "kikiri-tts" / "kokoro")
  then:  from kokoro import KModel, KPipeline
- Load once at startup, not on every click:
    model = KModel(repo_id="hexgrad/Kokoro-82M", config=str(model/config.json),
                   model=str(model/kokoro_english_s2.pth)).to(device).eval()
    pipe = KPipeline(lang_code="a", repo_id="hexgrad/Kokoro-82M", model=model)   # "a" = American English
- Synthesis: for graphemes, phonemes, audio in pipe(text, voice=<path to .pt>, speed=<float>)
  Each yielded audio is a torch tensor. Concatenate chunks with torch.cat and convert to numpy.
  Sample rate is 24000 Hz. Show per-chunk progress, because pipe() is a generator.
- Device: "cuda" if available, else "cpu", with a manual override in Settings.
- Set HF_HUB_OFFLINE=1 and TRANSFORMERS_OFFLINE=1 before importing anything (toggle in Settings).
  If something still tries to download, show a clear error dialog naming it.
- Requirements to install: torch (CUDA build note in README), transformers, phonemizer, misaki,
  num2words, addict, espeakng-loader, loguru, soundfile, sounddevice, spacy (+ en_core_web_sm), PySide6.

VOICEPACK FORMAT
- A voicepack is a torch tensor of shape (510, 1, 256), saved with torch.save.
- The first 128 values per row set timbre. The last 128 set rhythm and pitch.

GUI FEATURES
1. Main tab "Speak": multi-line text box, Generate button, Play/Stop, Save WAV as..., a voice
   dropdown (all .pt files in voices\, with a refresh button), a speed slider 0.5-1.5 (default 1.0),
   a status bar showing device and model load state, and a progress bar during generation.
   Run synthesis in a worker thread (QThread). The UI must never freeze. Stop any playing audio
   before starting new playback.
2. "Blend voices" tab: pick voicepack A (e.g. af_rin_s2.pt) and voicepack B (e.g. a base Kokoro voice
   such as af_heart.pt, which the user adds manually from Hugging Face), choose a weight slider 0-1,
   and a "second half only (rhythm/pitch)" option, on by default. The formula:
     mix = A.clone(); mix[..., 128:] = (1 - w) * A[..., 128:] + w * B[..., 128:]
   Validate that both shapes are identical before blending, and show an error otherwise.
   Buttons: "Preview" (speak a sample sentence with the blend without saving), and "Save as..." into
   voices\. Show the first-half and second-half norms of each voicepack.
3. "Batch" tab: load a .txt file, split it into lines or paragraphs, generate each, join them with a
   configurable silence gap (ms), and save one combined WAV or one WAV per line. Show progress and
   allow cancelling.
4. "History" panel: every clip generated this session, each with play and save buttons.
5. "Add voicepack" button that copies a chosen .pt file into voices\ after validating its shape.
6. Settings dialog saved to settings.json: last voice, speed, output folder, device, offline toggle, theme.
   Include a dark and a light theme.
7. Startup self-check: confirm the model file, config.json, the voices folder, and the kokoro fork path
   exist, and show a friendly dialog listing anything missing.
8. A small "Tips" help panel: punctuation controls pauses and pitch (? ! , ...), keep sentences short,
   and write numbers and abbreviations out in words.

CODE QUALITY
- Separate the engine (no GUI imports) from the GUI so the engine can be used from scripts.
- Type hints, docstrings, and logging to a file.
- Unit tests (pytest) for the blend function: shape validation, and the first half unchanged.
- Package notes: run.bat that activates the venv and launches the app, and an optional PyInstaller section.

ACCEPTANCE CHECKS
- App starts, loads the model once, and generates speech from typed text on GPU and on CPU.
- Blending works and the saved voicepack appears in the dropdown right away.
- Works with the network disabled.
- No cloud APIs, no telemetry, no retraining code.

OFFLINE CONTROL MECHANISM (port of TTS_App — server + queue + ducking)
Beyond the GUI, Kokorotts exposes an HTTP control server so external clients (subtitles, watchers,
externally-triggered playback) can drive playback. Ported from the reference TTS_App mechanism:
- `app/server.py`: stdlib ThreadingHTTPServer on port 8082. GET endpoints: /health, /status,
  /playing, /pause, /resume, /stop, /speak (params: text, voice, speed, volume). Matches the
  TTS_App endpoint contract.
- `app/speech_manager.py`: SpeechManager — non-blocking queue with separate generation and
  playback worker threads. Sentence chunking, per-clip voice/speed/volume resolution, audio
  ducking (temporarily lower system master volume during speech, then restore), and backend
  selection (winsound default; pygame optional).
- Config-driven: `kokorotts_config.json` (port, voices, speed, volume, ducking, backend).
- Audio: engine synthesizes int16 @ 24kHz; backend plays at the same rate. Ducking uses
  pycaw `AudioUtilities.GetSpeakers().volume_percent`.

OUTPUT FORMAT
Give the file tree, then each file in full, then requirements.txt, then the exact commands to set up
and run, then a list of anything you assumed or could not verify.