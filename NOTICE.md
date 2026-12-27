# Third-party voices and models

The MIT license covers OpenDive's own code. It does not cover the models OpenDive downloads when you
turn on the mic, or the voices. Each has its own terms, so check them before using a voice
commercially.

**Voice samples** in `opendive/samples` are computer-generated speech:

- `af_*`, `am_*`, `bf_*`, `bm_*`: [Kokoro](https://huggingface.co/hexgrad/Kokoro-82M) voices, Apache 2.0.
- `pocket_*`: [Pocket TTS](https://github.com/kyutai-labs/pocket-tts) with voices from
  [kyutai/tts-voices](https://huggingface.co/kyutai/tts-voices). Most are based on the
  [VCTK corpus](https://datashare.ed.ac.uk/handle/10283/3443) (CC BY 4.0). Javert and Marius are
  donated voices (CC0). See that page for each voice, including Alba.
- `en_US-joe-medium` (CC0) and `en_GB-cori-high` (public domain):
  [Piper](https://huggingface.co/rhasspy/piper-voices) voices.

**Voices without a sample.** These can be chosen in Settings, but their play button is greyed out
because their terms are non-commercial, restricted or unclear: Cosette and Jean (Pocket), and Lessac,
Ryan, Amy and Alan (Piper).

**Listening** uses [Whisper](https://github.com/openai/whisper) through
[faster-whisper](https://github.com/SYSTRAN/faster-whisper), Silero VAD, and
[Smart Turn](https://huggingface.co/pipecat-ai/smart-turn-v3).
