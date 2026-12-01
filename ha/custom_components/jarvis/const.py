"""Constants for the Jarvis integration."""

DOMAIN = "jarvis"

CONF_URL = "url"
CONF_KEY = "key"
CONF_IP = "ip"

# Jarvis answers within 50 s (JARVIS_ASK_TIMEOUT_S); a little on top for the network.
TIMEOUT_S = 55
PING_TIMEOUT_S = 10
# The GPU transcribes a sentence in ~0.1 s; 10 s covers loading the model after it was freed.
HEAR_TIMEOUT_S = 10
# Over Tailscale in the LAN a connect takes milliseconds; a PC that is off never answers it.
CONNECT_TIMEOUT_S = 3
# After a failed call the next one within this time goes to the fallback straight away.
DOWN_MEMORY_S = 30
# While the satellite listens, every PROBE_WINDOW_S of audio goes to Jarvis' speaker check; after PROBE_RUNS
# windows in a row that are not the user's voice (TV, video) listening ends at once instead of after up to 15 s.
# One window alone is not enough: on 26.11.2026 the first 2 s were room noise and the user spoke only after that.
# Replayed on that day's clips: both YouTube wake-ups cut after 4 and 6 s (instead of 12 and 15), none of his.
PROBE_WINDOW_S = 2.0
PROBE_RUNS = 2
PROBE_TIMEOUT_S = 3
# Longest utterance passed on (16 kHz 16-bit mono); Jarvis refuses more than 30 s.
MAX_AUDIO_BYTES = 30 * 16000 * 2

# When the PC is off, Home Assistant's own agent still switches lights and sets timers,
FALLBACK_AGENT = "conversation.home_assistant"
# and the Pi's Whisper (pi/voice/compose.yml) still understands what was said.
FALLBACK_STT = "stt.faster_whisper"

# The Voice PE is only the microphone: a satellite never gets speech back; Jarvis answers on the room's speaker.
SATELLITE_SILENT = True
